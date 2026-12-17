"""Recherche et copies privées des pièces complémentaires du journal comptable."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from pathlib import Path

import frappe
from frappe import _
from frappe.utils import escape_html

from bank_retenue_sync.facturation import dossier, envois, factures, periode

# Type -> libellé, champs du tiers, référence, montant affiché à la recherche.
# Le montant recherché d'un paiement est ce qui a été réglé. Son TTC au bilan peut être très différent.
TYPES = {
    "Sales Invoice": ("Facture de vente", ("customer_name", "customer"), "custom_numero_facture", "grand_total"),
    "Purchase Invoice": ("Facture d’achat", ("supplier_name", "supplier"), "bill_no", "grand_total"),
    "Payment Entry": ("Paiement", ("party_name", "party"), "reference_no", "paid_amount"),
    "Journal Entry": ("Écriture de journal", ("pay_to_recd_from", "title"), "cheque_no", "total_credit"),
}


def _fiche(dt, doc):
    libelle, tiers, reference, montant = TYPES[dt]
    jour = str(doc.posting_date)[:10]
    ref = str(doc.get(reference) or "")
    if dt == "Sales Invoice":
        ref = factures.nom_de_piece(jour[:7], ref)
    return {"document_type": dt, "document_name": doc.name, "libelle": libelle,
            "date": jour, "tiers": next((doc.get(k) for k in tiers if doc.get(k)), ""),
            "reference": ref, "montant": doc.get(montant)}


def rechercher(texte) -> list:
    """Recherche sur les quatre listes autorisées, tous mois confondus, avec les droits du Desk."""
    q = texte.strip() if isinstance(texte, str) else ""
    if not q or len(q) > 140:
        return []
    numero = re.fullmatch(r"FAC-(0?[1-9]|1[012])-(\d{4})-(\d+)", q, re.I)
    nombre = re.sub(r"\s", "", q).replace(",", ".")
    motif = "%" + q.replace("%", r"\%").replace("_", r"\_") + "%"
    resultat, ventes = [], []
    for dt, (_, tiers, ref, montant) in TYPES.items():
        if not frappe.has_permission(dt, "read"):
            continue
        filtres = {"docstatus": 1}
        recherche = [[k, "like", motif] for k in ("name", *tiers, ref)]
        if dt == "Journal Entry":
            recherche.extend([["user_remark", "like", motif], ["Journal Entry Account", "party", "like", motif]])
        if ventes and dt in ("Journal Entry", "Payment Entry"):
            enfant = "Journal Entry Account" if dt == "Journal Entry" else "Payment Entry Reference"
            recherche.append([enfant, "reference_name", "in", ventes])
        if re.fullmatch(r"-?\d{1,15}(?:\.\d{1,3})?", nombre):
            recherche.append([montant, "=", float(nombre)])
        if numero and dt == "Sales Invoice":
            # « FAC-02-2026-01151 » est stocké sous « 1151 ». La série repart à 1 en janvier.
            mois, annee, n = numero.groups()
            filtres["posting_date"] = ["between", list(periode.bornes(annee + "-" + mois.zfill(2)))]
            filtres[ref] = ["in", [n, n.lstrip("0") or "0", n.zfill(5)]]
            recherche = []
        lignes = frappe.get_list(dt, filters=filtres, or_filters=recherche,
                                 fields=["name", "posting_date", *tiers, ref, montant],
                                 distinct=dt in ("Journal Entry", "Payment Entry"),
                                 order_by=f"`tab{dt}`.posting_date desc, `tab{dt}`.name asc",
                                 limit_page_length=15)
        if numero and dt == "Sales Invoice":
            ventes = [r.name for r in lignes]
        resultat.extend(_fiche(dt, r) for r in lignes)
    return sorted(resultat, key=lambda p: p["date"], reverse=True)


def selection(pieces) -> list:
    """Le navigateur ne désigne que des couples (type, nom). Tout le reste est relu à l'envoi."""
    if pieces is None or pieces == "":
        return []
    if isinstance(pieces, str):
        try:
            pieces = json.loads(pieces)
        except ValueError:
            frappe.throw(_("Sélection de pièces illisible."))
    if not isinstance(pieces, list):
        frappe.throw(_("Sélection de pièces invalide."))
    cles = []
    for p in pieces:
        if not isinstance(p, dict):
            frappe.throw(_("Sélectionnez une pièce comptable valide."))
        dt, nom = p.get("document_type"), p.get("document_name")
        if (not isinstance(dt, str) or dt not in TYPES or not isinstance(nom, str)
                or not nom.strip() or len(nom) > 140):
            frappe.throw(_("Sélectionnez une pièce comptable valide."))
        cles.append((dt, nom))
    return list(dict.fromkeys(cles))


def preparer(cles, pieces_du_mois) -> list:
    """Revalide les pièces. Un TTC inconnu (hors bilan) reste distinct d'un TTC nul."""
    pieces, bilans = [], {}
    for dt, nom in cles:
        doc = frappe.get_doc(dt, nom)
        doc.check_permission("read")
        doc.check_permission("print")
        if doc.docstatus != 1 or doc.name != nom:
            frappe.throw(_("La pièce {0} doit être validée.").format(escape_html(nom)))
        p = _fiche(dt, doc)
        mois = p["date"][:7]
        if mois not in bilans:
            bilans[mois] = {envois.cle(l): l for l in pieces_du_mois(mois)}
        p["ttc"] = bilans[mois].get((dt, nom), {}).get("ttc")
        pieces.append(p)
    return pieces


def _imprimer(dt, nom) -> bytes:
    langue = frappe.local.lang
    frappe.local.lang = dossier.LANGUE
    try:
        if dt == "Sales Invoice":
            pdf = dossier._pdf(nom, dossier._format_disponible(), dossier._entete_disponible())
        else:
            pdf = frappe.get_print(dt, nom, as_pdf=True)
    finally:
        frappe.local.lang = langue
    if not pdf or not pdf.startswith(b"%PDF"):
        frappe.throw(_("Impression PDF impossible pour {0}.").format(escape_html(nom)))
    return pdf


def _sources(dt, nom):
    """Fichiers directs et, pour une retenue, son certificat déposé sur la facture par tej.pdf.

    Un même PDF peut être référencé des deux côtés. Le lien du certificat et l'imputation
    du paiement doivent tous deux désigner la facture. Aucun autre scan de celle-ci ne part.
    """
    filtres = {"attached_to_doctype": dt, "attached_to_name": nom, "is_folder": 0}
    vus = set()
    for identifiant in frappe.get_all("File", filters=filtres, pluck="name", order_by="creation asc",
                                     limit_page_length=0):
        fichier = frappe.get_doc("File", identifiant)
        if (fichier.attached_to_doctype, fichier.attached_to_name) != (dt, nom):
            frappe.throw(_("La pièce jointe a changé. Recommencez l’envoi."))
        vus.add(fichier.file_url)
        yield fichier
    if dt != "Payment Entry":
        return
    certificats = frappe.get_all("Retenue Certificate", filters={"payment_entry": nom, "pdf_file": ["is", "set"]},
                                 fields=["pdf_file"], limit_page_length=0)
    urls = {c.pdf_file for c in certificats if c.pdf_file} - vus
    if not urls:
        return
    factures_liees = frappe.get_all("Payment Entry Reference", filters={
        "parent": nom, "parenttype": dt, "reference_doctype": "Sales Invoice",
    }, pluck="reference_name", limit_page_length=0)
    if not factures_liees:
        return
    for identifiant in frappe.get_all("File", filters={
            "attached_to_doctype": "Sales Invoice", "attached_to_name": ["in", factures_liees],
            "file_url": ["in", sorted(urls)], "is_folder": 0}, pluck="name", limit_page_length=0):
        fichier = frappe.get_doc("File", identifiant)
        if (fichier.attached_to_doctype == "Sales Invoice" and fichier.attached_to_name in factures_liees
                and fichier.file_url in urls):
            facture = frappe.get_doc("Sales Invoice", fichier.attached_to_name)
            facture.check_permission("read")
            if facture.docstatus != 1:
                frappe.throw(_("La facture du certificat n’est plus validée."))
            urls.remove(fichier.file_url)
            yield fichier
    if urls:
        frappe.throw(_("Certificat introuvable sur le paiement {0} ou ses factures. "
                       "Vérifiez le rattachement du PDF.").format(escape_html(nom)))


def _lire_source(fichier) -> bytes:
    fichier.check_permission("read")
    if fichier.is_remote_file or not fichier.file_url:
        frappe.throw(_("Impossible de figer le fichier distant {0}.").format(escape_html(fichier.file_name)))
    fichier.validate_file_path()
    try:
        contenu = Path(fichier.get_full_path()).read_bytes()
    except OSError:
        contenu = None
    if not contenu:
        frappe.throw(_("Fichier vide ou introuvable · {0}").format(escape_html(fichier.file_name)))
    return contenu


def _copier(envoi, piece, nom, contenu, impression=False):
    """Un fichier physique distinct, même si Frappe connaît déjà une source privée identique."""
    nom = dossier._nettoyer(nom)
    if len(nom) > 140:
        suffixe = Path(nom).suffix[:12]
        nom = nom[:140 - len(suffixe)] + suffixe
    empreinte = hashlib.sha256(contenu).hexdigest()
    copie = frappe.get_doc({
        "doctype": "File", "attached_to_doctype": envoi.doctype, "attached_to_name": envoi.name,
        "is_private": 1, "content": contenu,
        "file_name": "BRS-" + secrets.token_hex(12) + Path(nom).suffix[:12],
    })
    # Un insert ordinaire réutiliserait l'URL de la pièce vivante par dédoublonnage.
    # Écrire une fois puis laisser File valider et attacher le fichier déjà enregistré.
    copie.flags.new_file = True
    copie.set_file_type()
    copie.save_file(content=contenu, ignore_existing_file_check=True)
    copie.validate_file_path()
    chemin = Path(copie.get_full_path())
    # File.on_rollback préserve les fichiers dont le contenu existe ailleurs, même sous
    # une autre URL. Celle-ci vient d'être créée exclusivement pour cet envoi.
    frappe.db.after_rollback.add(lambda: chemin.unlink(missing_ok=True))
    copie.flags.copy_from_existing_file = True
    copie.insert(ignore_permissions=True)
    if (not copie.is_private or copie.is_remote_file or Path(copie.get_full_path()) != chemin
            or hashlib.sha256(chemin.read_bytes()).hexdigest() != empreinte):
        frappe.throw(_("La copie privée de {0} ne correspond pas à l’original.").format(escape_html(nom)))
    envoi.append("pieces", {
        "document_type": piece["document_type"], "document_name": piece["document_name"],
        "mois_piece": piece["date"][:7], "date_piece": piece["date"],
        "tiers": piece["tiers"][:140], "reference": piece["reference"][:140],
        "ttc_connu": int(piece["ttc"] is not None), "ttc": piece["ttc"],
        "impression": int(impression), "nom_fichier": nom, "fichier": copie.name,
        "taille": len(contenu), "empreinte": empreinte,
    }).insert(ignore_permissions=True)


def figer(envoi, pieces):
    """L'impression et tous les justificatifs doivent réussir avant le premier commit ou SMTP."""
    for p in pieces:
        dt, nom = envois.cle(p)
        titre = p["reference"] if dt == "Sales Invoice" else nom
        _copier(envoi, p, titre + ".pdf", _imprimer(dt, nom), impression=True)
        for source in _sources(dt, nom):
            _copier(envoi, p, source.file_name, _lire_source(source))
