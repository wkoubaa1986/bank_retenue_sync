"""Envois au comptable : ERPNext aligné sur la boîte aquaworld.servicing@gmail.com (17/12/2026).

Jusqu'en novembre 2026, le dossier mensuel partait À LA MAIN. Le ZIP d'ERPNext était recompressé
en RAR et déposé sur Google Drive. Le lien partait vers le comptable, Ayman Belghith, depuis
aquaworld.servicing@gmail.com. ERPNext n'en gardait aucune trace, hors un « Marquer envoyé »
cliqué pour août et septembre. La boîte a été relue le 17/12/2026, par Codex et en lecture seule.
Le rapport est dans echanges-codex/pieces/2026-12-17-verification-gmail/rapport.md. Ce patch
inscrit ce que la boîte prouve, et rien d'autre :

- chaque dossier parti : juillet le 20/08, août le 09/09, septembre le 07/10, octobre le 10/11
  (« Bien reçu » du comptable le 11/11). Juillet et octobre deviennent « Envoyé » ; août et
  septembre l'étaient déjà ;
- l'envoi à part du 10/09/2026 à 09:37 (« Re: Facturation 08-2026 ») : AQUA SERVICE 2605205
  (ACC-PINV-2026-00097), avec son certificat de retenue, et 2605194 (ACC-PINV-2026-00098). Les trois
  pièces jointes sont les fichiers de ces factures : mêmes noms, mêmes tailles ;
- l'adresse du comptable (choix de Wassim, 17/12/2026), si aucune n'est réglée.

Novembre n'est pas parti : il reste en brouillon. Ce que la boîte ne prouve pas reste à envoyer :
7 certificats et SCPS FT26080301.

⚠️ LE CONTENU DES RAR N'A PAS PU ÊTRE COMPARÉ AU ZIP. Drive est hors de portée. Chaque envoi est
inscrit avec le ZIP constitué juste avant lui, minutes ou heures avant l'e-mail. Le bilan pièce
par pièce suppose que le RAR reprend ce ZIP.

⚠️ JUILLET N'A PAS DE MANIFESTE. Son ZIP précède le manifeste, donc le bilan ne peut pas
reconnaître ses pièces par leur nom. Cinq charges de juillet ont été ressaisies après le ZIP :
deux leasings refaits le 30/10 sous de nouvelles écritures, et trois pièces recréées sous le même
nom. Elles passaient pour « retardataires » et seraient reparties en double avec novembre. Or
elles sont dans la « Liste des Charges 2026-07.xlsx » de ce ZIP (vérifié le 17/12/2026, ligne par
ligne : montant, date, référence). Elles sont donc inscrites parties avec juillet, et écartées du
rattachement automatique.

⚠️ UN ENVOI MANUEL EST INSCRIT AU JOURNAL DES ENVOIS. Il prend la forme d'un BRS Envoi Comptable
« Envoyé », SANS LIEN : sa clé est tirée au hasard puis jetée, et le lien est révoqué d'office.
C'est dans ce journal que le bandeau lit les preuves.

Idempotent. Une archive, une pièce ou un fichier introuvable : l'étape est sautée et dite.
"""
import hashlib
import secrets

import frappe
from frappe.utils import escape_html, get_datetime, now_datetime

COMPTABLE = "belghithayman@gmail.com"
REGLAGES = "Bank Retenue Sync Settings"
DOSSIER = "BRS Dossier Mensuel"
MARQUE = "Aligné sur la boîte aquaworld.servicing le 17/12/2026"
LISTE_JUILLET = "Liste des Charges 2026-07.xlsx"

# Heures de Tunis, celles du site. Dans l'ordre des envois.
ENVOIS = (
    {"mois": "2026-07", "envoye_le": "2026-08-20 08:34:56", "sujet": "Facturation 07-2026",
     "archive": "Dossier facturation 2026-07 (20260820-0825).zip", "parti": "2026-07.rar par Google Drive",
     "marquer": True,
     # Pièces ressaisies après le ZIP, mais présentes dans sa liste des charges (voir plus haut).
     "dans_la_liste": (
         ("Purchase Invoice", "ACC-PINV-2026-00078", "ligne « AQUA SERVICE 2605049 », 1 121,032"),
         ("Purchase Invoice", "ACC-PINV-2026-00091", "ligne « AQUA SERVICE ACC-PINV-2026-00091 », 1 966,023"),
         ("Journal Entry", "ACC-JV-2026-00623", "ligne « Facture Aramex 07-2026 », 958,650"),
         ("Journal Entry", "ACC-JV-2026-00967",
          "ligne « Leasing Cenntro Logistar 100 LD2614000071 », 928,446, sous l'écriture ACC-JV-2026-00506"),
         ("Journal Entry", "ACC-JV-2026-00962",
          "ligne « Leasing Changan New Star Van LD2613900139 », 960,344, sous l'écriture ACC-JV-2026-00507"),
     )},
    {"mois": "2026-08", "envoye_le": "2026-09-09 07:00:00", "sujet": "Facturation 08-2026",
     "archive": "Dossier facturation 2026-08 (20260908-2102).zip", "parti": "2026-08.rar par Google Drive"},
    {"mois": "2026-08", "envoye_le": "2026-09-10 09:37:00", "sujet": "Re: Facturation 08-2026",
     "pieces_jointes": (
         ("Purchase Invoice", "ACC-PINV-2026-00097",
          ("facture-FAS-049840bf6e.pdf", "certificat_ras_30241cd9-2b61-4530-bfcb-f7c766263531e6f95a.pdf")),
         ("Purchase Invoice", "ACC-PINV-2026-00098", ("facture-FAS-0497f195d4.pdf",)),
     )},
    {"mois": "2026-09", "envoye_le": "2026-10-07 15:22:41", "sujet": "Facturation 09-2026",
     "archive": "Dossier facturation 2026-09 (20261007-1509).zip", "parti": "2026-09.rar par Google Drive"},
    {"mois": "2026-10", "envoye_le": "2026-11-10 17:43:28",
     "sujet": "Aqua World – Dossier comptable et salaires d’octobre 2026",
     "archive": "Dossier facturation 2026-10 (20261110-1709).zip", "parti": "2026-10.rar par Google Drive",
     "marquer": True, "note": "« Bien reçu » du comptable le 11/11/2026."},
)


def execute():
    _regler_comptable()
    for e in ENVOIS:
        _inscrire(e)


def _regler_comptable():
    if (frappe.db.get_single_value(REGLAGES, "comptable_email") or "").strip():
        return
    frappe.db.set_single_value(REGLAGES, "comptable_email", COMPTABLE)
    frappe.clear_document_cache(REGLAGES, REGLAGES)
    print("Envoi au comptable : adresse réglée sur %s" % COMPTABLE)


def _inscrire(e):
    from bank_retenue_sync.api import cloture as C
    from bank_retenue_sync.api import envoi_comptable as E
    from bank_retenue_sync.facturation import retards as M_retards

    archive = None
    if e.get("archive"):
        archive = frappe.db.get_value("File", {"file_name": e["archive"], "is_private": 1},
                                      ["name", "file_name", "creation", "file_size"], as_dict=True)
        if not archive:
            print("Envoi au comptable : %s non inscrit, archive introuvable (%s)" % (e["mois"], e["archive"]))
            return
    quand = get_datetime(e["envoye_le"]).strftime("%d/%m/%Y à %H:%M")

    if e.get("marquer"):
        # La date d'envoi est celle de l'archive partie ; enregistrer_envoi ne la recule jamais.
        C.enregistrer_envoi(e["mois"], constitue_le=archive.creation, envoye_par="Administrator")
        if not frappe.db.exists("Comment", {"reference_doctype": DOSSIER, "reference_name": e["mois"],
                                            "content": ["like", "%" + MARQUE + "%"]}):
            frappe.get_doc(DOSSIER, e["mois"]).add_comment("Comment", text=(
                "%s : envoyé au comptable par l'e-mail du %s, objet « %s », %s, d'après l'archive %s. %s"
                % (MARQUE, quand, e["sujet"], e["parti"], archive.file_name, e.get("note") or "")).strip())
    # La liste des charges de juillet fait foi : ses pièces ressaisies ne repartent pas avec un autre dossier.
    for dt, nom, _ligne in e.get("dans_la_liste") or ():
        C._noter_refus_auto(M_retards.cle_voucher(dt, nom), True)

    if frappe.db.exists(E.DOCTYPE, {"mois": e["mois"], "sujet": e["sujet"], "envoye_le": e["envoye_le"]}):
        return
    lignes = _lignes(e, archive)
    if not archive and not lignes:
        return
    empreinte = _sha256(archive.name) if archive else None
    if archive:
        joint = "%s, fait à partir de l’archive %s (constituée le %s)" % (
            e["parti"], archive.file_name, get_datetime(archive.creation).strftime("%d/%m/%Y à %H:%M"))
    else:
        joint = "pièces jointes : " + ", ".join(sorted({l["nom_fichier"] for l in lignes}))
    message = ("<p>Envoi fait à la main depuis aquaworld.servicing@gmail.com le %s, objet « %s », retrouvé "
               "dans la boîte le 17/12/2026 : %s. Aucun lien de téléchargement.</p>"
               % (quand, escape_html(e["sujet"]), escape_html(joint)))
    if archive:
        message += "<p>Le contenu du RAR n’a pas pu être comparé à l’archive.</p>"
    if e.get("dans_la_liste"):
        message += "<p>Pièces de la liste des charges ressaisies depuis : %s.</p>" % escape_html(
            " ; ".join("%s (%s)" % (nom, ligne) for _dt, nom, ligne in e["dans_la_liste"]))
    if e.get("note"):
        message += "<p>%s</p>" % escape_html(e["note"])
    envoi = frappe.get_doc({
        "doctype": E.DOCTYPE, "mois": e["mois"], "statut": "Envoyé",
        "libelle": ("Envoi manuel du %s — %s" % (quand[:10], COMPTABLE))[:140],
        "destinataires": COMPTABLE, "envoye_par": "Administrator", "envoye_le": e["envoye_le"],
        "sujet": e["sujet"][:140],
        "fichier": archive.name if archive else None, "nom_fichier": archive.file_name if archive else None,
        "taille": archive.file_size if archive else 0, "constitue_le": archive.creation if archive else None,
        "empreinte_zip": empreinte, "expire_le": e["envoye_le"],
        "cle_hash": E.hash_cle(secrets.token_urlsafe(32)), "lien_revoque": 1,
        "revoque_le": now_datetime(), "revoque_par": "Administrator", "nb_telechargements": 0,
        "message": message, "pieces": lignes,
    }).insert(ignore_permissions=True)
    # Le bandeau date une pièce partie par la création de sa ligne : celle de l'e-mail.
    frappe.db.sql("update `tabBRS Envoi Piece` set creation = %s where parent = %s",
                  (e["envoye_le"], envoi.name))
    print("Envoi au comptable : envoi manuel du %s inscrit (%s, %s, %s pièce(s) à part)"
          % (e["envoye_le"], envoi.name, e["mois"], len({l["document_name"] for l in lignes})))


def _lignes(e, archive) -> list:
    """Lignes du journal : fichiers joints à l'e-mail, ou pièces de juillet portées par le ZIP."""
    from bank_retenue_sync.api import envoi_comptable as E
    from bank_retenue_sync.facturation import envois as M_envois
    from bank_retenue_sync.facturation import pieces_envoi as P

    demandes = [(dt, nom, fichiers) for dt, nom, fichiers in e.get("pieces_jointes") or ()]
    demandes += [(dt, nom, None) for dt, nom, _ligne in e.get("dans_la_liste") or ()]
    if not demandes:
        return []
    ttc = {M_envois.cle(l): l.get("ttc") for l in E._pieces_du_mois(e["mois"])}
    lignes = []
    for dt, nom, fichiers in demandes:
        if frappe.db.get_value(dt, nom, "docstatus") != 1:
            print("Envoi au comptable : %s %s absente ou non validée, sautée" % (dt, nom))
            continue
        fiche = P._fiche(dt, frappe.get_doc(dt, nom))
        prix = ttc.get((dt, nom))
        commun = {
            "document_type": dt, "document_name": nom, "mois_piece": fiche["date"][:7],
            "date_piece": fiche["date"], "tiers": (fiche["tiers"] or "")[:140],
            "reference": (fiche["reference"] or "")[:140], "ttc_connu": int(prix is not None), "ttc": prix,
        }
        if fichiers is None:
            # Partie DANS le ZIP de juillet : la ligne pointe l'archive et sa liste des charges.
            lignes.append({**commun, "impression": 1, "nom_fichier": LISTE_JUILLET, "fichier": archive.name,
                           "taille": archive.file_size, "empreinte": _sha256(archive.name)})
            continue
        for i, nom_fichier in enumerate(fichiers):
            f = frappe.db.get_value("File", {"attached_to_doctype": dt, "attached_to_name": nom,
                                             "file_name": nom_fichier}, "name")
            if not f:
                print("Envoi au comptable : fichier %s de %s introuvable, sauté" % (nom_fichier, nom))
                continue
            contenu = frappe.get_doc("File", f).get_content()
            if isinstance(contenu, str):
                contenu = contenu.encode()
            # Le bandeau compte une pièce partie par sa ligne « impression » : ici, le premier
            # fichier de la pièce, celui de la facture.
            lignes.append({**commun, "impression": int(i == 0), "nom_fichier": nom_fichier, "fichier": f,
                           "taille": len(contenu), "empreinte": hashlib.sha256(contenu).hexdigest()})
    return lignes


_EMPREINTES = {}


def _sha256(file_id: str) -> str:
    if file_id not in _EMPREINTES:
        h = hashlib.sha256()
        with open(frappe.get_doc("File", file_id).get_full_path(), "rb") as f:
            for bloc in iter(lambda: f.read(1 << 20), b""):
                h.update(bloc)
        _EMPREINTES[file_id] = h.hexdigest()
    return _EMPREINTES[file_id]
