"""La file des certificats de retenue à émettre pour les DÉPENSES DE CAISSE facturées.

POURQUOI UNE FILE, ET PAS UNE ÉMISSION AUTOMATIQUE
---------------------------------------------------
⚠️ CE QUI PART SUR TEJ EST DÉCLARATIF ET IRRÉVERSIBLE. Un certificat soumis se lit chez le
fournisseur et chez l'administration ; l'annuler laisse une trace. La retenue, elle, se pose à la
saisie — on ne va pas arrêter la caisse pour une fiche fournisseur incomplète. Les deux gestes
sont donc séparés : la caisse retient, la file déclare, et personne ne déclare sans le vouloir
(décision utilisateur 04/09/2026).

CE QUI BLOQUE UNE ÉMISSION, ET POURQUOI ON L'ACCEPTE QUAND MÊME
---------------------------------------------------------------
Le portail exige un MATRICULE FISCAL. Or une dépense de caisse ne porte qu'un nom de fournisseur
en texte libre — « MS TECHAUTOMATION sarl » n'est rattaché à aucune fiche. La retenue est posée
malgré tout et la ligne entre ici à l'état « Incomplet », avec ce qui lui manque écrit noir sur
blanc. Refuser la retenue aurait fait perdre 1 % au Trésor ; l'émettre sans matricule est
impossible. Il reste la file.

LE PÉRIMÈTRE
------------
⚠️ RIEN AVANT LE 01/09/2026 (décision utilisateur). Les écritures antérieures n'ont pas été
saisies sous cette règle : les rattraper produirait des déclarations que personne n'a préparées.
Et les écritures créées AUTOMATIQUEMENT — Aramex, Total — sont hors sujet : elles n'entrent pas
par la caisse et leurs fournisseurs ne sont pas locaux.
"""
from __future__ import annotations

import re

import frappe
from frappe import _
from frappe.utils import flt, getdate

from bank_retenue_sync.achat import regles
from bank_retenue_sync.achat import retenue_depense as R
from bank_retenue_sync.tej import depot as M_depot
from bank_retenue_sync.tej import recurrentes as REC

DOCTYPE = "BRS Retenue Achat A Emettre"
DEPUIS = "2026-09-01"

#: Ce que la remarque de la dépense écrit — c'est la seule mémoire de la retenue sur l'écriture.
_RETENUE = re.compile(r"Retenue à la source achat\s*:\s*([\d\s.,]+)\s*sur\s*([\d\s.,]+)")
_FOURNISSEUR = re.compile(r"Fournisseur\s*:\s*(.+)")
_FACTURE = re.compile(r"Facture n°\s*(\S+)")

#: Les écritures créées par les flux automatiques : jamais de retenue à déclarer dessus.
PREFIXES_EXCLUS = ("Facture Total", "Facture Aramex", "Frais bancaire", "Dépense à payer —")
#: La note du comptable : elle porte une retenue, mais son certificat se prépare au VIREMENT
#: (retenues récurrentes) dès qu'une règle « Honoraires » est active.
PREFIXE_HONORAIRES = "Note d'honoraire comptable"


def _nombre(txt):
    return flt((txt or "").replace(" ", "").replace(" ", "").replace(",", "."), 3)


def lire_piece(remarque) -> dict:
    """Ce que la remarque d'une dépense dit de sa retenue. Fonction pure.

    La remarque est la seule mémoire : pas de champ dédié sur l'écriture, donc pas de champ à
    migrer et pas de risque que le justificatif et sa trace divergent — même convention que le
    « Chq N° » que l'identification bancaire lit déjà.
    """
    texte = remarque or ""
    m = _RETENUE.search(texte)
    f = _FOURNISSEUR.search(texte)
    n = _FACTURE.search(texte)
    return {
        "retenue": _nombre(m.group(1)) if m else 0.0,
        "ttc": _nombre(m.group(2)) if m else 0.0,
        "fournisseur": (f.group(1).strip().split("\n")[0] if f else ""),
        "numero_facture": (n.group(1).strip() if n else ""),
    }


_NUMERO_NOTE = re.compile(r"Facture n°\s*([^|\n]+)")


def numero_de_note(remarque) -> str:
    """Le numéro d'une note d'honoraires, tel que la comptabilité l'écrit dans la remarque :
    « … | Facture n° NIBEFE-I13-2026-000066 | Réf de paiement : FT… ». Fonction pure.

    Lu jusqu'au séparateur « | » ou la fin de la ligne, espaces internes compris (« AB 012/26 ») —
    `lire_piece` s'arrête au premier espace, ce qui convient aux dépenses de caisse (« Facture n°
    123 du … ») mais coupait un numéro de note en deux.
    """
    m = _NUMERO_NOTE.search(remarque or "")
    return " ".join(m.group(1).split()) if m else ""


def exclue(cheque_no) -> bool:
    """Une écriture des flux automatiques n'a rien à déclarer."""
    libelle = cheque_no or ""
    return any(libelle.startswith(p) for p in PREFIXES_EXCLUS)


def candidates(depuis=None, journal_entry=None) -> list:
    """Les écritures qui portent une retenue d'achat et devraient avoir un certificat
    (ou la seule `journal_entry`, si elle en est)."""
    depuis = depuis or DEPUIS
    une = " AND je.name = %s" if journal_entry else ""
    lignes = frappe.db.sql(
        """SELECT je.name, je.posting_date, je.cheque_no, je.user_remark, je.total_debit,
                  SUM(jea.credit) AS retenue
           FROM `tabJournal Entry Account` jea
           INNER JOIN `tabJournal Entry` je ON je.name = jea.parent
           WHERE je.docstatus = 1 AND je.posting_date >= %s
             AND jea.account = %s AND jea.credit > 0""" + une + """
           GROUP BY je.name""",
        (getdate(depuis), R.compte()) + ((journal_entry,) if journal_entry else ()), as_dict=True)
    honoraires = honoraires_exclus()
    return [l for l in lignes if not exclue(l.cheque_no)
            and not (honoraires and (l.cheque_no or "").startswith(PREFIXE_HONORAIRES))]


def rapatrier_certificats() -> int:
    """Reporte sur la file les certificats que le cron des depots a fait generer. -> nb.

    ⚠️ LA FILE NE SAIT RIEN DU CRON, ET LE CRON NE SAIT RIEN DE LA FILE. `tej/emis.verifier_depots`
    tourne cinq fois par jour, interroge le portail et conclut les depots — mais il travaille sur
    `BRS Depot TEJ`, pas ici. Sans ce report, la ligne resterait « À émettre » alors que le
    certificat existe, et quelqu'un finirait par le redemander : deux fois la meme declaration.
    """
    if not frappe.db.exists("DocType", M_depot.DOCTYPE):
        return 0
    faits = 0
    for d in frappe.get_all(M_depot.DOCTYPE,
                            filters={"piece_type": "Journal Entry",
                                     "statut": M_depot.GENERE},
                            fields=["facture", "reference", "modified"]):
        if not d.reference or not frappe.db.exists(DOCTYPE, d.facture):
            continue
        ligne = frappe.get_doc(DOCTYPE, d.facture)
        if ligne.statut == "Émis" and ligne.certificat == d.reference:
            continue
        ligne.statut = "Émis"
        ligne.certificat = d.reference
        ligne.emis_le = ligne.emis_le or d.modified
        ligne.note = ""
        ligne.flags.ignore_permissions = True
        ligne.save()
        faits += 1
    if faits:
        frappe.db.commit()
    return faits


def synchroniser(depuis=None) -> dict:
    """Remplit la file depuis les écritures. Idempotent : une ligne par écriture, jamais deux.

    Ne touche JAMAIS une ligne déjà émise : la référence du certificat est la preuve d'une
    déclaration partie, et rien ici ne doit pouvoir l'effacer.
    """
    # Ce que le cron a conclu depuis le dernier passage arrive AVANT le reste : une ligne deja
    # certifiee ne doit pas etre reproposee a l'emission le temps d'une boucle.
    rapatries = rapatrier_certificats()
    crees, revus = 0, 0
    # Les virements récurrents d'abord : leur ligne porte une nature, et `_remplir` n'y touche plus.
    for c in mouvements_recurrents():
        fait = _remplir_recurrente(c)
        crees += fait == "creee"
        revus += fait == "revue"
    for c in candidates(depuis):
        fait = _remplir(c)
        crees += fait == "creee"
        revus += fait == "revue"
    frappe.db.commit()
    return {"crees": crees, "revus": revus, "certificats_rapatries": rapatries}


def preparer_ligne(journal_entry, supplier=None):
    """La ligne de CETTE écriture, tout de suite (la caisse l'appelle à l'enregistrement, 10/12/2026).
    `supplier` : la fiche que la caisse vient de rattacher ou de créer — le nom lu sur la pièce
    peut s'écrire autrement que la fiche, le rapprochement par le nom ne la retrouverait pas.
    Ne commite pas : la transaction de la saisie s'en charge. -> « creee » / « revue » / None."""
    for c in candidates(journal_entry=journal_entry):
        return _remplir(c, supplier=supplier)
    return None


def _remplir(c, supplier=None):
    """Crée ou remet à jour la ligne de l'écriture candidate `c`. Jamais une ligne émise."""
    lu = lire_piece(c.user_remark)
    trouve, _mat, _manque = _fournisseur(lu["fournisseur"])
    if frappe.db.exists(DOCTYPE, c.name):
        doc = frappe.get_doc(DOCTYPE, c.name)
        if doc.statut == "Émis":
            return None
        if _recurrente(doc):               # un loyer, des honoraires : leur ligne vient du virement
            return None
        fait = "revue"
    else:
        doc = frappe.new_doc(DOCTYPE)
        doc.journal_entry = c.name
        fait = "creee"
    doc.date_piece = c.posting_date
    # ⚠️ LES ÉCRITURES D'AVANT CETTE RÈGLE N'ONT PAS LE TTC DANS LEUR REMARQUE. La retenue,
    # elle, se lit toujours sur la ligne comptable. Le total débit de l'écriture EST le TTC
    # pour une dépense de caisse (charge + TVA) : il sert de repli plutôt que d'afficher un
    # zéro qui ferait douter du reste (cas ACC-JV-2026-00698, saisie à la main le 04/09).
    doc.montant_ttc = lu["ttc"] or flt(c.total_debit, 3)
    doc.retenue = flt(c.retenue, 3)
    doc.fournisseur_lu = lu["fournisseur"]
    doc.numero_facture = doc.numero_facture or lu["numero_facture"]
    if supplier and frappe.db.exists("Supplier", supplier):
        doc.supplier = supplier
    elif not doc.supplier:
        doc.supplier = trouve
    doc.matricule = _matricule(doc.supplier)
    manques = _manques(doc)
    doc.note = " · ".join(manques)
    if doc.statut != "Ignoré":
        doc.statut = "Incomplet" if manques else "À émettre"
    doc.flags.ignore_permissions = True
    doc.save()
    return fait


def _fournisseur(nom):
    """(supplier, matricule, manque) pour un nom lu sur la pièce."""
    if not (nom or "").strip():
        return None, "", _("aucun fournisseur nommé sur la pièce")
    exact = frappe.db.get_value("Supplier", {"supplier_name": nom.strip()}, "name")
    return exact, _matricule(exact), ""


def _matricule(supplier):
    return (frappe.db.get_value("Supplier", supplier, "tax_id") or "") if supplier else ""


def _reetat(doc):
    """Remet matricule, manques et statut d'accord avec la réalité. -> la liste des manques."""
    if _recurrente(doc):
        # L'identifiant vit dans les Réglages : il a pu y être complété depuis la dernière lecture.
        regle = REC.regle(doc.nature) or {}
        doc.matricule = REC.identifiant_compact(regle.get("identifiant")) or doc.matricule
    else:
        doc.matricule = _matricule(doc.supplier)
    manques = _manques(doc)
    note = " · ".join(manques)
    statut = doc.statut if doc.statut in ("Émis", "Ignoré") else (
        "Incomplet" if manques else "À émettre")
    if (doc.matricule or "") != (doc.get_db_value("matricule") or "") \
            or note != (doc.note or "") or statut != doc.statut:
        doc.note, doc.statut = note, statut
        doc.flags.ignore_permissions = True
        doc.save()
        frappe.db.commit()
    return manques


def _manques(doc) -> list:
    """Ce qui empêche encore d'émettre. C'est cette liste que l'écran affiche."""
    if _recurrente(doc):
        return _manques_recurrente(doc)
    manques = []
    if not doc.supplier:
        manques.append(_("fournisseur non rattaché (« {0} »)")
                       .format(doc.fournisseur_lu or "?"))
    elif not (doc.matricule or "").strip():
        manques.append(_("le fournisseur {0} n'a pas de matricule fiscal").format(doc.supplier))
    if not (doc.numero_facture or "").strip():
        manques.append(_("n° de facture fournisseur manquant"))
    if flt(doc.retenue) <= 0:
        manques.append(_("aucune retenue sur cette pièce"))
    return manques


# ------------------------------------------------------------------ retenues récurrentes


def honoraires_exclus() -> bool:
    """Les notes d'honoraires sortent-elles de la file des dépenses de caisse ? Oui dès qu'une
    règle « Honoraires » est active : leur ligne vient alors du VIREMENT identifié, pas de
    l'écriture en attente — que le règlement supprime et recrée sous un autre nom."""
    return bool(REC.regle(REC.HONORAIRES))


def mouvements_recurrents(regles_actives=None, journal_entry=None) -> list:
    """Les virements IDENTIFIÉS à la banque qui relèvent d'une retenue récurrente.
    -> [{regle, document_name, date, debit, operation, user_remark, total_debit}].

    ⚠️ LE DÉCLENCHEUR EST LE VIREMENT, PAS L'ÉCRITURE (demande utilisateur 29/12/2026 : « après
    identification du virement »). Un loyer comptabilisé d'avance ou une note en attente ne
    préparent rien : la date du certificat est celle où l'argent est parti, et c'est le relevé
    qui la donne. Une écriture, une ligne : le premier virement qui la désigne.
    """
    # Entre le déploiement et la migration, la file n'a pas encore sa colonne « nature » : rien.
    if not frappe.db.has_column(DOCTYPE, "nature"):
        return []
    regles_actives = REC.regles() if regles_actives is None else regles_actives
    if not regles_actives or not frappe.db.exists("DocType", "BRS Bank Movement"):
        return []
    depuis = min(str(r.get("depuis") or DEPUIS) for r in regles_actives)
    une = " AND m.document_name = %s" if journal_entry else ""
    lignes = frappe.db.sql(
        """SELECT m.name AS mouvement, m.date, m.debit, m.operation, m.document_name,
                  je.user_remark, je.total_debit
           FROM `tabBRS Bank Movement` m
           INNER JOIN `tabJournal Entry` je ON je.name = m.document_name AND je.docstatus = 1
           WHERE m.document_type = 'Journal Entry' AND m.statut = 'Identifie' AND m.debit > 0
             AND m.date >= %s""" + une + """
           ORDER BY m.date, m.name""",
        (getdate(depuis),) + ((journal_entry,) if journal_entry else ()), as_dict=True)
    out, vues = [], set()
    for l in lignes:
        regle = REC.regle_du_virement(l.operation, regles_actives)
        if not regle or l.document_name in vues:
            continue
        if str(l.date) < str(regle.get("depuis") or DEPUIS):
            continue
        vues.add(l.document_name)
        out.append(dict(l, regle=regle))
    return out


def calcul_recurrent(regle: dict, vire, lignes_ecriture, total_debit) -> dict:
    """L'assiette et la retenue du certificat, sur le montant RÉEL. Fonction pure.
    -> {assiette, retenue, taux_tva}.

    Loyer : le virement remonté. Honoraires : HT + TVA de la note, lus sur l'écriture — la TVA
    sur ses comptes de TVA (leur taux est dans leur nom), le total sur son débit. La retenue que
    l'écriture porte ou non n'entre pas en compte : une note payée en entier doit quand même son
    certificat."""
    if regle.get("nature") == REC.LOYER:
        c = REC.loyer(vire, regle.get("taux"))
        return {"assiette": c["base"], "retenue": c["retenue"], "taux_tva": 0}
    tva, taux_tva, plus_grosse = 0.0, 0.0, 0.0
    for a in lignes_ecriture or []:
        compte = a.get("account") or ""
        if not porte_une_base_de_tva(compte):
            continue
        montant = flt(a.get("debit")) - flt(a.get("credit"))
        tva += montant
        if abs(montant) > plus_grosse:
            plus_grosse, taux_tva = abs(montant), flt(regles.taux_tva_du_compte(compte))
    c = REC.honoraire(total_debit, tva, taux_tva or 19.0, regle.get("taux"))
    return {"assiette": c["assiette"], "retenue": c["retenue"], "taux_tva": taux_tva}


def _remplir_recurrente(c) -> str | None:
    """Crée ou remet à jour la ligne du virement récurrent `c`. Jamais une ligne émise.
    Reprend la ligne qu'une dépense de caisse aurait posée sur la même écriture."""
    regle = c["regle"]
    if frappe.db.exists(DOCTYPE, c["document_name"]):
        doc = frappe.get_doc(DOCTYPE, c["document_name"])
        if doc.statut == "Émis":
            return None
        fait = "revue"
    else:
        doc = frappe.new_doc(DOCTYPE)
        doc.journal_entry = c["document_name"]
        fait = "creee"
    lignes = frappe.get_all("Journal Entry Account", filters={"parent": c["document_name"]},
                            fields=["account", "debit", "credit"])
    calcul = calcul_recurrent(regle, c["debit"], lignes, c["total_debit"])
    doc.nature = regle["nature"]
    doc.date_piece = c["date"]
    doc.montant_ttc = calcul["assiette"]
    doc.retenue = calcul["retenue"]
    doc.fournisseur_lu = regle.get("beneficiaire_nom") or ""
    doc.supplier = None
    doc.matricule = REC.identifiant_compact(regle.get("identifiant"))
    doc.numero_facture = doc.numero_facture or numero_de_note(c.get("user_remark"))
    manques = _manques(doc)
    doc.note = " · ".join(manques)
    if doc.statut != "Ignoré":
        doc.statut = "Incomplet" if manques else "À émettre"
    doc.flags.ignore_permissions = True
    doc.save()
    return fait


def _recurrente(doc) -> bool:
    return (getattr(doc, "nature", None) or "") in REC.NATURES


def _manques_recurrente(doc) -> list:
    """Ce qui empêche encore d'émettre le certificat d'un loyer ou d'une note d'honoraires."""
    manques = []
    regle = REC.regle(doc.nature)
    if not regle:
        manques.append(_("la retenue récurrente « {0} » n'est plus active dans les Réglages")
                       .format(doc.nature))
    else:
        if not REC.identifiant_compact(regle.get("identifiant")):
            manques.append(_("identifiant TEJ du bénéficiaire non réglé (Réglages, retenues récurrentes)"))
        elif REC.identifiant_compact(regle.get("identifiant")).isdigit() \
                and REC.norme(regle.get("type_identifiant") or "Matricule fiscal") == REC.norme("Matricule fiscal"):
            # Un particulier (la propriétaire) est connu de TEJ par sa carte d'identité : huit
            # chiffres, pas de lettre clé. Le présenter comme un matricule fiscal ferait chercher
            # quelqu'un d'autre, ou personne.
            manques.append(_("l'identifiant du bénéficiaire n'a pas de lettre clé : ce n'est pas un matricule "
                             "fiscal — régler le type d'identifiant (Réglages, retenues récurrentes)"))
        if not (regle.get("tej_type_operation") or "").strip() \
                or not (regle.get("tej_operation") or "").strip():
            manques.append(_("libellés TEJ du type d'opération et de l'opération non réglés "
                             "(Réglages, retenues récurrentes)"))
    if not (doc.numero_facture or "").strip():
        manques.append(_("n° du reçu du propriétaire manquant") if doc.nature == REC.LOYER
                       else _("n° de la note d'honoraires manquant"))
    if flt(doc.retenue) <= 0:
        manques.append(_("aucune retenue calculée sur ce virement"))
    return manques


def _contexte_recurrent(doc) -> dict:
    """Le contexte d'émission d'un loyer ou d'une note d'honoraires, dans la forme de `tej.emis`.

    Ce qui diffère d'une dépense de caisse tient en quatre clés que `emis.charge_utile` lit quand
    elles sont là : le type d'opération, l'opération (elle fixe le taux sur le portail), la prise
    en charge et le type d'identifiant. La retenue attendue est celle de la ligne : la répétition
    la compare à ce que le portail calcule, et un libellé mal réglé se voit AVANT tout envoi."""
    regle = REC.regle(doc.nature) or {}
    ident = REC.identifiant_compact(regle.get("identifiant") or doc.matricule)
    manques = _manques_recurrente(doc)
    if doc.statut == "Émis":
        manques.append(_("un certificat a déjà été émis pour cette pièce"))
    if doc.nature == REC.LOYER:
        vire = round(flt(doc.montant_ttc) - flt(doc.retenue), 3)
        saisi = vire if (regle.get("prise_en_charge")
                         and regle.get("saisie_tej") == REC.SAISIE_VIRE) else round(flt(doc.montant_ttc), 3)
        ht, operations = saisi, [{"montant_ht": saisi, "taux_tva": 0}]
    else:
        je = frappe.get_doc("Journal Entry", doc.journal_entry)
        ht, ventilation = _ht_et_ventilation(je, flt(doc.montant_ttc))
        operations = ventilation["operations"]
        if ventilation["manque"]:
            manques.append(ventilation["manque"])
    return {
        "facture": doc.journal_entry,
        "fournisseur": None,
        "fournisseur_nom": doc.fournisseur_lu or "",
        "matricule": ident,
        "matricule_saisi": ident,
        "bill_no": doc.numero_facture or "",
        "date_paiement": str(doc.date_piece or ""),
        "montant_ht": ht,
        "operations": operations,
        "taux_tva": operations[0]["taux_tva"] if len(operations) == 1 else None,
        "retenue_facture": round(flt(doc.retenue), 3),
        "piece_type": "Journal Entry",
        "exercice": getdate(doc.date_piece).year if doc.date_piece else None,
        "deja_emis": doc.certificat or None,
        "manques": manques,
        "email": "", "telephone": "",
        "nature": doc.nature,
        "type_operation": (regle.get("tej_type_operation") or "").strip(),
        "operation": (regle.get("tej_operation") or "").strip(),
        "prise_en_charge": bool(regle.get("prise_en_charge")),
        "type_identifiant": regle.get("type_identifiant") or "Matricule fiscal",
    }


# ------------------------------------------------------------------ l'emission


def contexte(ligne: str) -> dict:
    """Le contexte d'emission d'une ligne de la file, dans la forme que `tej.emis` attend.

    ⚠️ C'EST UN ADAPTATEUR, PAS UNE SECONDE IMPLEMENTATION. `tej/emis.py` sait deja tout faire —
    repetition a blanc, controle du montant calcule par le portail, cle d'idempotence, PDF
    attache. Il ne sait pas lire une ecriture de journal : on lui fournit donc les memes cles
    depuis une autre source. Dupliquer l'emission aurait fait diverger les deux chemins au
    premier changement du portail.

    ⚠️ LE HT SE DEDUIT, IL NE SE LIT PAS. Une ecriture de caisse ne porte pas de « net_total » :
    elle porte le TTC et ses lignes de TVA. Le HT est leur difference, et les bases par taux se
    reconstituent depuis chaque ligne de TVA — une operation par taux, comme le wizard TEJ.
    """
    from bank_retenue_sync.tej import matricule as M

    doc = frappe.get_doc(DOCTYPE, ligne)
    if _recurrente(doc):
        return _contexte_recurrent(doc)
    je = frappe.get_doc("Journal Entry", doc.journal_entry)
    ht, ventilation = _ht_et_ventilation(je, flt(doc.montant_ttc))
    mat = M.normaliser(doc.matricule or "")

    manques = _manques(doc)
    if doc.statut == "Émis":
        manques.append(_("un certificat a déjà été émis pour cette pièce"))
    if not mat:
        manques.append(_("le matricule fiscal {0} n'est pas exploitable")
                       .format(doc.matricule or "?"))
    if ventilation["manque"]:
        manques.append(ventilation["manque"])

    return {
        # `facture` est le nom que `tej.emis` donne a la piece d'origine : ici c'est l'ecriture.
        "facture": doc.journal_entry,
        "fournisseur": doc.supplier,
        "fournisseur_nom": frappe.db.get_value("Supplier", doc.supplier, "supplier_name")
                           if doc.supplier else "",
        "matricule": mat,
        "matricule_saisi": doc.matricule or "",
        "bill_no": doc.numero_facture or "",
        "date_paiement": str(doc.date_piece or ""),
        "montant_ht": ht,
        "operations": ventilation["operations"],
        "taux_tva": (ventilation["operations"][0]["taux_tva"]
                     if len(ventilation["operations"]) == 1 else None),
        "retenue_facture": flt(doc.retenue, 3),
        # La nature de la piece : c'est elle qui permet au depot de pointer une ECRITURE.
        "piece_type": "Journal Entry",
        "exercice": getdate(doc.date_piece).year if doc.date_piece else None,
        "deja_emis": doc.certificat or None,
        "manques": manques,
        # Ce que TEJ exigera sur son premier ecran si ce fournisseur n'a jamais ete declare.
        **_coordonnees(doc.supplier),
    }


def _coordonnees(supplier) -> dict:
    from bank_retenue_sync.tej import emis as E

    return E.coordonnees_fournisseur(supplier)


def _lignes_comme_taxes(je) -> list:
    """Les lignes de l'ecriture, dans la forme des taxes d'une facture. -> [dict].

    Toutes, pas seulement celles de TVA : c'est `emis.ventiler` qui reconnait la TVA, et une seule
    lecture pour les deux chemins vaut mieux que deux qui divergeront. Les comptes de TVA
    deductible de la caisse portent leur taux dans leur NOM (« TVA 19% - A&S »), pas dans un champ.

    ⚠️ LE MONTANT EST SIGNE : debit MOINS credit. Une TVA reprise passe au credit du meme compte,
    et ne garder que les debits la ferait disparaitre — le HT reconstitue serait celui d'avant la
    reprise, comme il l'etait sur les factures avant la somme par taux.
    """
    return [{"account_head": a.account or "",
             "tax_amount": round(flt(a.debit) - flt(a.credit), 3),
             "add_deduct_tax": "Add"}
            for a in (je.accounts or [])]


def porte_une_base_de_tva(compte) -> bool:
    """Ce compte formera-t-il une base dans `emis.ventiler` ? Fonction pure.

    ⚠️ LA SEULE DEFINITION, POUR LES DEUX ETAPES. Le HT se deduit de ce que la ventilation saura
    repartir : tout ce que l'un reconnait et pas l'autre finit en operation fantome a 0 %, ou en
    HT gonfle. Les deux conditions sont donc dites une fois et lues deux fois — un compte de TVA
    (`est_compte_tva`, qui ecarte les retenues SUR TVA) portant un taux lisible et non nul.
    """
    return regles.est_compte_tva(compte) and bool(regles.taux_tva_du_compte(compte))


def _ht_et_ventilation(je, ttc):
    """(HT, ventilation par taux) d'une ecriture de depense. -> (float, dict).

    Le TTC est celui de la piece — retenue comprise, puisqu'elle en est deduite et non ajoutee.
    Le HT est le TTC moins TOUTES les lignes de TVA : une depense a 19 % et 7 % en porte deux, et
    n'en soustraire qu'une gonflerait le HT declare.

    ⚠️ LES DEUX ETAPES RECONNAISSENT LA MEME TVA, ET UNE SEULE FONCTION LE DIT. Cette exigence a
    ete prise en defaut deux fois : sur la casse du libelle, puis sur la retenue SUR TVA — un
    compte « Retenue à la source sur TVA 25% » credite de 47,500 etait soustrait du TTC ici, mais
    refuse par la ventilation la-bas, qui rendait alors une operation fantome de 47,500 a 0 % a
    cote des 1 000 a 19 %. `porte_une_base_de_tva` est desormais le seul juge.
    """
    from bank_retenue_sync.tej import emis as E

    lignes = _lignes_comme_taxes(je)
    tva = sum(l["tax_amount"] for l in lignes if porte_une_base_de_tva(l["account_head"]))
    ht = round(flt(ttc) - tva, 3)
    return ht, E.ventiler(lignes, ht)


@frappe.whitelist()
def emettre(ligne: str, dry_run: bool = True) -> dict:
    """Repete (synchrone) ou LANCE la soumission en tache de fond. -> dict.

    ⚠️ LA SOUMISSION NE SE FAIT PAS DANS LA REQUETE DESK, ET C'EST LE POINT LE PLUS IMPORTANT
    DE CETTE FONCTION. La creation pilote un NAVIGATEUR sur le portail — regeneration de
    l'export, puis remplissage du formulaire — sur un service a worker unique. Attendre dans la
    requete, c'est bloquer l'ecran plusieurs minutes puis, le plus souvent, se faire couper par
    le proxy AVANT toute reponse : la declaration part, et personne ne le sait. C'est exactement
    ce que faisait cette fonction jusqu'au 04/09/2026, et l'utilisateur l'a vu tourner dans le
    vide sur ACC-JV-2026-00698.

    `tej/emis.soumettre` reglait deja le probleme pour les factures d'achat ; on applique ici la
    meme mecanique — reservation d'un `BRS Depot TEJ`, mise en file, et suivi par `suivre()`.

    La REPETITION reste synchrone : elle ne declare rien, et son resultat n'a d'interet que
    tout de suite, sous les yeux de celui qui compare les montants.
    """
    frappe.only_for(["System Manager", "Accounts Manager"])
    from bank_retenue_sync.tej import emis as E

    doc = frappe.get_doc(DOCTYPE, ligne)
    ctx = contexte(ligne)
    if ctx["manques"]:
        return {"statut": "impossible", **ctx}

    if frappe.utils.cint(dry_run):
        return E.emettre(doc.journal_entry, dry_run=True, ctx=ctx)

    # Les controles locaux restent synchrones : ils sont instantanes, et un refus doit se voir
    # tout de suite plutot que d'arriver par une notification trois minutes plus tard.
    en_cours = M_depot.en_cours(doc.journal_entry, piece_type="Journal Entry")
    if en_cours:
        return {"statut": "depot en analyse", "depot": M_depot.vue(en_cours), **ctx}
    # ⚠️ UN DEPOT « A VERIFIER » BLOQUE AUTANT QU'UN DEPOT EN COURS. Il ne bloquait rien ici : le
    # 11/12/2026, ACC-JV-2026-01182 a ete emise une seconde fois quatre heures apres une premiere
    # soumission restee sans verdict. Rien n'etait parti ; avec un vrai doute, c'etait un doublon.
    doutes = M_depot.incertains_de(doc.journal_entry, piece_type="Journal Entry")
    if doutes:
        return {"statut": "a verifier", "depot": M_depot.vue(doutes[0]), **ctx}
    # Le refus connu d'avance se dit tout de suite, pas trois minutes plus tard dans le bandeau.
    manque = E.coordonnees_exigees(ctx)
    if manque:
        return {"statut": "impossible", **ctx, "manques": [manque]}

    nom = M_depot.reserver(ctx)
    frappe.db.commit()
    frappe.enqueue("bank_retenue_sync.tej.emis_journal.executer_soumission",
                   queue="long", timeout=2400, ligne=ligne, depot_nom=nom)
    return {"statut": "en file",
            "depot": M_depot.vue(frappe.get_doc(M_depot.DOCTYPE, nom)), **ctx}


def executer_soumission(ligne: str, depot_nom: str = None) -> dict:
    """La soumission reelle, hors requete desk. Appelee par `frappe.enqueue`.

    ⚠️ UN ECHEC LAISSE LE DEPOT `incertain`, JAMAIS LIBRE — SAUF QUAND ON SAIT. Une erreur ici ne
    prouve pas que rien n'est parti : le clic « Valider » a pu aboutir avant la panne, et rendre
    la piece reemettable serait le geste qui declare en double. Deux cas font exception, parce
    que rien n'a pu partir : un refus du portail, et un arret AVANT « Valider » (le service dit
    a quelle etape il s'est arrete — cf. `emis.classer_echec`).
    """
    from bank_retenue_sync.tej import emis as E

    doc = frappe.get_doc(DOCTYPE, ligne)
    try:
        res = E.emettre(doc.journal_entry, dry_run=False, ctx=contexte(ligne),
                        depot_reserve=depot_nom)
    except Exception as e:
        E.classer_echec(depot_nom, e)
        frappe.db.commit()
        raise

    # Revenue sans rien deposer (barriere locale, coordonnees manquantes, reponse muette) : la
    # reservation ne doit pas rester `en_envoi` trois quarts d'heure puis passer « a verifier ».
    E.conclure_resultat(depot_nom, res)
    frappe.db.commit()

    reference = res.get("reference") or res.get("certificat")
    if reference:
        # L'etat ne bascule QU'AVEC une reference : sans elle, rien ne prouve qu'une declaration
        # est partie, et marquer « Émis » ferait perdre la ligne de vue pour toujours.
        doc.statut = "Émis"
        doc.certificat = reference
        doc.emis_le = frappe.utils.now_datetime()
        doc.flags.ignore_permissions = True
        doc.save()
        frappe.db.commit()
    if res.get("statut") == "soumis" and reference:
        # ⚠️ LE PDF NE VIENT PAS TOUT SEUL QUAND TEJ GENERE SUR-LE-CHAMP. Le cron des depots ne
        # relit que les lignes `en_analyse` et `incertain` : un depot conclu `genere` a la
        # soumission n'est jamais reexamine, et le certificat resterait chez TEJ — l'ecriture sans
        # justificatif. `tej/emis.executer_soumission` le fait pour les factures ; on le fait ici
        # pour l'ECRITURE, en le disant. Un echec ici ne remet rien en cause : la reference est en
        # base, le PDF se reprend.
        try:
            res["pdf"] = E.attacher_pdf(doc.journal_entry, reference, "Journal Entry")
        except Exception:
            res["pdf"] = {"statut": "echec"}
            frappe.log_error(title="PDF du certificat TEJ %s" % doc.journal_entry,
                             message=frappe.get_traceback())
        frappe.db.commit()
    return res


def reconstituer_depot(journal_entry: str, numero_depot: str, soumis_le=None,
                        suivre: bool = True) -> dict:
    """Pose la ligne `BRS Depot TEJ` qu'une soumission coupee n'a jamais enregistree. -> dict.

    ⚠️ LE CAS REEL : ACC-JV-2026-00698, le 04/09/2026. La soumission synchrone d'alors a ete
    coupee par le proxy APRES le clic « Valider » sur le portail : le depot IN260054 existait
    chez TEJ, rien ne le disait ici. Le correctif manuel a note le numero sur la ligne de file —
    mais le cron ne lit que `BRS Depot TEJ`, et la file ne sait rien des depots : le certificat,
    pourtant genere, n'est jamais revenu sur l'ecriture.

    Cette fonction fait ce que la reservation aurait fait, depuis ce que la ligne de file sait
    deja, puis laisse le circuit nominal conclure (suivi en lecture seule, PDF, rapatriement).
    Elle ne SOUMET rien. Une ligne de depot existante la rend inutile : on la rend telle quelle.

        bench --site <site> execute bank_retenue_sync.tej.emis_journal.reconstituer_depot \\
            --kwargs '{"journal_entry": "ACC-JV-2026-00698", "numero_depot": "IN260054"}'
    """
    from bank_retenue_sync.tej import emis as E
    from bank_retenue_sync.tej import matricule as M

    doc = frappe.get_doc(DOCTYPE, journal_entry)
    existants = frappe.get_all(M_depot.DOCTYPE,
                               filters={"facture": journal_entry, "piece_type": "Journal Entry"},
                               pluck="name")
    if existants:
        nom, cree = existants[0], False
    else:
        depot = frappe.new_doc(M_depot.DOCTYPE)
        depot.piece_type = "Journal Entry"
        depot.facture = journal_entry
        depot.fournisseur = doc.supplier
        depot.beneficiaire = M.normaliser(doc.matricule or "") or ""
        depot.numero_declarant = doc.numero_facture or ""
        depot.date_paiement = doc.date_piece or None
        depot.exercice = getdate(doc.date_piece).year if doc.date_piece else None
        depot.numero_depot = numero_depot
        depot.statut = M_depot.EN_ANALYSE
        depot.soumis_le = soumis_le or frappe.utils.now_datetime()
        depot.message = ("ligne reconstituée : la soumission avait été coupée avant "
                         "d'enregistrer le dépôt %s, constaté sur le portail" % numero_depot)
        depot.flags.ignore_permissions = True
        depot.insert()
        frappe.db.commit()
        nom, cree = depot.name, True

    out = {"depot": nom, "cree": cree}
    if suivre:
        out["suivi"] = E.suivre_depot(frappe.get_doc(M_depot.DOCTYPE, nom))
        frappe.db.commit()
        out["rapatries"] = rapatrier_certificats()
        out["ligne"] = frappe.db.get_value(DOCTYPE, journal_entry, ["statut", "certificat"],
                                           as_dict=True)
    return out


@frappe.whitelist()
def suivre(ligne: str) -> dict:
    """Ou en est la soumission lancee en file. -> dict. L'ecran interroge, il n'attend pas."""
    frappe.only_for(["System Manager", "Accounts Manager", "Accounts User"])
    # Le cron a pu conclure entre deux interrogations de l'ecran : on regarde d'abord ce qu'il a
    # rapporte, sinon la fenetre tournerait indefiniment sur un certificat deja genere.
    rapatrier_certificats()
    doc = frappe.get_doc(DOCTYPE, ligne)
    # ⚠️ LE DERNIER DEPOT, PAS SEULEMENT CELUI QUI EST EN COURS. Ne rendre que `en_cours` faisait
    # disparaitre le depot au moment precis ou il se concluait mal : l'ecran continuait
    # d'afficher « Ne relancez pas » sans jamais dire que la soumission avait echoue.
    depot = _depot_affiche(doc.journal_entry)
    en_envoi = bool(depot) and depot["statut"] == M_depot.EN_ENVOI
    return {
        "statut": doc.statut,
        "certificat": doc.certificat,
        "emis_le": str(doc.emis_le or ""),
        "depot": M_depot.vue(depot) if depot else None,
        # La progression ne se demande au service que pendant l'envoi : apres, le job est fini.
        "progression": E_progression(depot) if en_envoi else None,
        "termine": doc.statut == "Émis" or not depot
                   or depot["statut"] not in M_depot.EN_COURS,
    }


def _depot_affiche(journal_entry):
    """Le depot dont l'ecran doit parler : celui qui bloque, sinon le dernier. -> dict | None."""
    bloquant = M_depot.bloquant(journal_entry, piece_type="Journal Entry")
    if bloquant:
        return bloquant if isinstance(bloquant, dict) else bloquant.as_dict()
    return M_depot.dernier(journal_entry, piece_type="Journal Entry")


#: « Vérifier maintenant » : au plus tant de depots relus sur le portail par clic.
MAX_SUIVIS_PAR_CLIC = 3


@frappe.whitelist()
def verifier(journal_entry: str) -> dict:
    """« Vérifier maintenant » : relit le portail pour le depot qui bloque cette ecriture."""
    frappe.only_for(["System Manager", "Accounts Manager"])
    from bank_retenue_sync.tej import emis as E

    depot = M_depot.bloquant(journal_entry, piece_type="Journal Entry")
    if not depot:
        return etat(journal_entry)
    # ⚠️ TOUS LES DOUTES DE LA PIECE, PAS SEULEMENT LE PLUS RECENT. N'importe lequel bloque
    # (`depot.incertains_de`) : ACC-JV-2026-01182 en portait deux, et un clic qui n'en levait
    # qu'un laissait l'ecran dire « à vérifier » sans que rien n'ait change a l'oeil. Borne :
    # chaque suivi est un passage du robot sur le portail.
    vus = set()
    for _tour in range(MAX_SUIVIS_PAR_CLIC):
        nom = depot.get("name")
        if nom in vus or depot.get("statut") == M_depot.EN_ENVOI:
            # Rien a demander au portail tant que la tache de fond n'a pas fini : il n'y a pas
            # encore de depot a suivre.
            break
        vus.add(nom)
        E.suivre_depot(depot if isinstance(depot, dict) else depot.as_dict())
        frappe.db.commit()
        depot = M_depot.bloquant(journal_entry, piece_type="Journal Entry")
        if not depot or depot.get("statut") != M_depot.INCERTAIN:
            break
    rapatrier_certificats()
    return etat(journal_entry)


@frappe.whitelist()
def lever_doute(journal_entry: str) -> dict:
    """« J'ai vérifié sur le portail : il n'y a rien » — rend la piece reemettable, apres relecture."""
    frappe.only_for(["System Manager", "Accounts Manager"])
    from bank_retenue_sync.tej import emis as E

    res = E.lever_doute(journal_entry, piece_type="Journal Entry")
    rapatrier_certificats()
    return {"resultat": res, **etat(journal_entry)}


def E_progression(depot):
    from bank_retenue_sync.tej import emis as E

    try:
        return E.progression(depot)
    except Exception:
        return None


@frappe.whitelist()
def rafraichir(depuis=None) -> dict:
    """Bouton « Actualiser la file »."""
    frappe.only_for(["System Manager", "Accounts Manager"])
    return synchroniser(depuis)


#: Vocabulaire de la pastille en vue liste, par-dessus celui de `BRS Depot TEJ` : les trois
#: etats propres a la file. Une ecriture « Ignoré » ne dit rien — c'est le choix de l'utilisateur.
A_EMETTRE, INCOMPLET, EMIS = "a_emettre", "incomplet", "emis"


def _vues(lignes: list, depots: list, fichiers: list) -> dict:
    """Compose, sans base, l'etat par ecriture. -> {journal_entry: vue}.

    Priorite, du moins au plus sur :
    1. la ligne de file (« À émettre », « Incomplet », « Émis ») — ce que l'ecriture attend ;
    2. le DERNIER depot (en envoi, en analyse, incertain, refuse…) — ce qui est parti ;
    3. le PDF `certificat_ras_*` attache a l'ecriture — il est la memoire du certificat : s'il
       est la, le certificat existe, quel qu'ait ete le sort des depots qui l'ont precede.
    Meme doctrine que `tej.emis.etats` pour les factures.
    """
    out = {}
    for l in lignes:
        if l["statut"] == "Émis":
            out[l["journal_entry"]] = {"statut": EMIS, "reference": l.get("certificat") or "",
                                       "message": ""}
        elif l["statut"] == "Incomplet":
            out[l["journal_entry"]] = {"statut": INCOMPLET, "message": l.get("note") or ""}
        elif l["statut"] == "À émettre":
            out[l["journal_entry"]] = {"statut": A_EMETTRE, "message": ""}
    # Du plus ancien au plus recent, et le dernier ecrase : une ecriture refusee puis
    # resoumise porte deux depots, et seul le dernier dit ou on en est.
    for d in depots:
        out[d["facture"]] = M_depot.vue(d)
    for f in fichiers:
        ref = (f["file_name"] or "").replace("certificat_ras_", "").rsplit(".pdf", 1)[0]
        out[f["attached_to_name"]] = {"statut": EMIS, "reference": ref,
                                      "file_url": f["file_url"], "message": ""}
    return out


@frappe.whitelist()
def etats(ecritures) -> dict:
    """L'etat du certificat de plusieurs ecritures d'un coup. -> {journal_entry: vue}. Vue liste.

    ⚠️ TROIS REQUETES, PAS UNE PAR LIGNE, ET RIEN N'EST DEMANDE AU SERVICE TEJ : la liste en
    affiche vingt et se rafraichit a chaque filtre. Lecture locale seulement — l'ecran doit
    s'afficher tout de suite, et une decoration ne recalcule pas les statuts (c'est `etat`, a
    l'ouverture de la fiche, qui remet la ligne d'accord avec la fiche fournisseur).

    Ne dit rien des ecritures hors file (pas de retenue, hors perimetre, flux automatiques,
    « Ignoré ») : un badge « rien a signaler » sur chaque ligne serait du bruit.
    """
    if not frappe.has_permission("Journal Entry", "read"):
        return {}
    noms = frappe.parse_json(ecritures) if isinstance(ecritures, str) else ecritures
    noms = [n for n in (noms or []) if n]
    if not noms:
        return {}
    lignes = frappe.get_all(DOCTYPE, filters={"journal_entry": ["in", noms]},
                            fields=["journal_entry", "statut", "certificat", "note"])
    depots = frappe.get_all(M_depot.DOCTYPE,
                            filters={"facture": ["in", noms], "piece_type": "Journal Entry"},
                            fields=["name", "facture", "statut", "numero_depot", "reference",
                                    "soumis_le", "derniere_verification", "verifications",
                                    "message"],
                            order_by="creation asc") if frappe.db.exists(
                                "DocType", M_depot.DOCTYPE) else []
    fichiers = frappe.get_all("File", filters={"attached_to_doctype": "Journal Entry",
                                               "attached_to_name": ["in", noms],
                                               "file_name": ["like", "certificat_ras_%"]},
                              fields=["attached_to_name", "file_name", "file_url"])
    return _vues(lignes, depots, fichiers)


@frappe.whitelist()
def etat(journal_entry: str) -> dict:
    """L'etat de la retenue d'une ecriture, pour le bouton pose sur sa fiche. -> dict.

    Cree la ligne de file si elle manque : l'utilisateur qui ouvre l'ecriture ne devrait pas
    avoir a lancer une synchronisation pour voir ou il en est.
    """
    frappe.only_for(["System Manager", "Accounts Manager", "Accounts User"])
    je = frappe.db.get_value("Journal Entry", journal_entry,
                             ["posting_date", "cheque_no", "docstatus"], as_dict=True)
    if not je:
        return {"concernee": False, "raison": _("écriture introuvable")}
    if je.docstatus != 1:
        return {"concernee": False, "raison": _("l'écriture n'est pas validée")}
    recurrents = mouvements_recurrents(journal_entry=journal_entry)
    if recurrents:
        _remplir_recurrente(recurrents[0])
        frappe.db.commit()
    recurrente = bool(recurrents) or (frappe.db.has_column(DOCTYPE, "nature") and (
        frappe.db.get_value(DOCTYPE, journal_entry, "nature") or "") in REC.NATURES)
    if recurrente:
        pass                                   # loyer, honoraires : c'est le virement qui fait la ligne
    elif exclue(je.cheque_no):
        return {"concernee": False, "raison": _("écriture d'un flux automatique")}
    elif str(je.posting_date) < DEPUIS:
        return {"concernee": False,
                "raison": _("écriture antérieure au {0} : hors du périmètre").format(DEPUIS)}
    elif not any(c.name == journal_entry for c in candidates()):
        return {"concernee": False, "raison": _("aucune retenue à la source sur cette écriture")}

    if not frappe.db.exists(DOCTYPE, journal_entry):
        synchroniser()
    if not frappe.db.exists(DOCTYPE, journal_entry):
        return {"concernee": False, "raison": _("la file n'a pas pu être alimentée")}

    doc = frappe.get_doc(DOCTYPE, journal_entry)
    # ⚠️ L'ÉTAT SE RECALCULE À LA LECTURE. Le matricule vit sur la fiche du fournisseur et le
    # rattachement peut avoir été défait ailleurs : afficher un statut mémorisé ferait annoncer
    # « À émettre » sur une ligne à laquelle il manque son fournisseur — vu en test.
    _reetat(doc)
    ctx = contexte(journal_entry)
    depot = None if doc.statut == "Émis" else _depot_affiche(journal_entry)
    bloque = bool(depot) and depot["statut"] in M_depot.EN_COURS + (M_depot.INCERTAIN,)
    return {
        "depot": M_depot.vue(depot) if depot else None,
        # Un depot en cours ou « a verifier » interdit une nouvelle emission : l'ecran le dit au
        # lieu de reproposer le bouton rouge.
        "bloque": bloque,
        "email": ctx.get("email") or "", "telephone": ctx.get("telephone") or "",
        "concernee": True, "ligne": doc.name, "statut": doc.statut, "nature": getattr(doc, "nature", None) or "",
        "retenue": flt(doc.retenue, 3), "montant_ttc": flt(doc.montant_ttc, 3),
        "fournisseur_lu": doc.fournisseur_lu, "supplier": doc.supplier,
        "matricule": doc.matricule, "numero_facture": doc.numero_facture,
        "certificat": doc.certificat, "emis_le": str(doc.emis_le or ""),
        "montant_ht": ctx["montant_ht"], "taux_tva": ctx["taux_tva"],
        "operations": ctx["operations"],
        "manques": ctx["manques"],
        "peut_emettre": not ctx["manques"] and doc.statut != "Émis" and not bloque,
    }


@frappe.whitelist()
def completer(journal_entry: str, supplier=None, numero_facture=None,
              email=None, telephone=None) -> dict:
    """Rattache le fournisseur et le n° de facture depuis la fiche de l'ecriture.

    C'est le seul geste que l'ecran peut faire pour debloquer une emission : le matricule, lui,
    se corrige sur la fiche du fournisseur — on ne le recopie pas ici, sinon deux verites.

    `email` / `telephone` : ce que TEJ exige d'un beneficiaire declare pour la premiere fois.
    Ils s'ecrivent sur la FICHE du fournisseur, jamais sur la ligne — meme regle.
    """
    frappe.only_for(["System Manager", "Accounts Manager"])
    if not frappe.db.exists(DOCTYPE, journal_entry):
        synchroniser()
    doc = frappe.get_doc(DOCTYPE, journal_entry)
    if doc.statut == "Émis":
        frappe.throw(_("Un certificat a déjà été émis pour cette écriture."))
    if supplier and not _recurrente(doc):
        doc.supplier = supplier
        doc.matricule = _matricule(supplier)
    if numero_facture is not None:
        doc.numero_facture = (numero_facture or "").strip()
    if doc.supplier and ((email or "").strip() or (telephone or "").strip()):
        from bank_retenue_sync.tej import emis as E

        E.enregistrer_coordonnees(doc.supplier, email, telephone)
    manques = _manques(doc)
    doc.note = " · ".join(manques)
    doc.statut = "Incomplet" if manques else "À émettre"
    doc.flags.ignore_permissions = True
    doc.save()
    frappe.db.commit()
    return etat(journal_entry)


# ------------------------------------------------------------------ lire la facture


#: Les extensions que le modele sait lire. Un .docx n'est ni une image ni un PDF : le lui
#: envoyer ne rend rien, et il y en a dans les pieces jointes reelles (« DETAIL DE VIREMENT.docx »).
_LISIBLES = (".pdf", ".png", ".jpg", ".jpeg", ".webp")

#: Ce qui DESIGNE une facture, et ce qui designe autre chose. Mesure sur les 16 ecritures de
#: depense a pieces multiples : on y trouve des pages d'une meme facture (« -p1 », « -p2 »), mais
#: aussi des documents de PAIEMENT — « DETAIL DE VIREMENT.docx », « Notification de paiement.pdf »,
#: « Bon de paiement.pdf ». Prendre la premiere piece venue lisait l'avis de virement au lieu de
#: la facture (04/09/2026).
_MOTS_FACTURE = ("fac", "facture", "invoice")
_MOTS_AUTRES = ("paiement", "virement", "notification", "bon de", "chq", "cheque", "chèque",
                "recu", "reçu", "bordereau")


def score_piece(nom) -> int:
    """A quel point ce nom de fichier ressemble a une FACTURE. Fonction pure, plus haut = mieux.

    Rend -1 pour ce qu'on ne sait pas lire : autant l'ecarter que d'envoyer un .docx au modele.
    """
    n = (nom or "").lower()
    if not n.endswith(_LISIBLES):
        return -1
    score = 0
    if any(n.startswith(m) or (" " + m) in n or n.startswith("facture-") for m in _MOTS_FACTURE):
        score += 10
    if any(m in n for m in _MOTS_AUTRES):
        score -= 8
    # ⚠️ LA PAGE 1 PORTE L'EN-TETE, donc le matricule fiscal. Sur une facture de trois pages,
    # lire la page 2 ne rend ni le nom ni le matricule.
    if "-p1" in n or " p1" in n:
        score += 4
    elif any(("-p%d" % i) in n or (" p%d" % i) in n for i in range(2, 10)):
        score -= 4
    return score


def pieces_jointes(journal_entry: str) -> list:
    """Les pieces jointes de l'ecriture, la plus probable en premier. -> [{nom, score, lisible}]."""
    fichiers = frappe.get_all(
        "File", filters={"attached_to_doctype": "Journal Entry",
                         "attached_to_name": journal_entry},
        fields=["name", "file_name"], order_by="creation")
    out = [{"fichier": f.name, "nom": f.file_name or "",
            "score": score_piece(f.file_name), "lisible": score_piece(f.file_name) >= 0}
           for f in fichiers]
    return sorted(out, key=lambda x: -x["score"])


def _scan_de(journal_entry: str, fichier: str = None):
    """La photo de facture attachee a l'ecriture. -> (contenu, mimetype, nom) | None.

    ⚠️ « LA PREMIERE PIECE JOINTE » N'EST PAS « LA FACTURE ». Seize ecritures de depense en
    portent plusieurs : des pages d'une meme facture, mais aussi des avis de virement, des
    notifications de paiement, des bons de paiement — et des .docx que le modele ne sait pas
    lire. On classe donc par ressemblance a une facture (`score_piece`) au lieu de prendre la
    premiere venue, et `fichier` permet a l'utilisateur de trancher lui-meme.
    """
    classees = pieces_jointes(journal_entry)
    if fichier:
        classees = [p for p in classees if p["fichier"] == fichier]
    else:
        classees = [p for p in classees if p["lisible"]]
    absents = []
    for p in classees:
        f = frappe._dict({"name": p["fichier"], "file_name": p["nom"]})
        try:
            doc = frappe.get_doc("File", f.name)
            contenu = doc.get_content()
        except Exception as e:
            # ⚠️ « PIÈCE JOINTE ABSENTE » N'EST PAS « AUCUNE PIÈCE JOINTE ». Un bench restauré
            # depuis une sauvegarde de BASE SEULE connaît les fichiers sans les avoir sur disque
            # (constaté le 04/09/2026 en dev). Dire « aucune pièce jointe » enverrait chercher
            # une photo qui existe pourtant.
            absents.append("%s (%s)" % (f.file_name, type(e).__name__))
            continue
        if not contenu:
            absents.append("%s (vide)" % f.file_name)
            continue
        nom = (f.file_name or "").lower()
        mime = ("application/pdf" if nom.endswith(".pdf")
                else "image/png" if nom.endswith(".png") else "image/jpeg")
        return contenu, mime, f.file_name
    return {"absents": absents} if absents else None


@frappe.whitelist()
def lire_facture(journal_entry: str, fichier: str = None) -> dict:
    """Relit le scan de la facture pour en tirer le fournisseur et son MATRICULE FISCAL.

    ⚠️ ON NE CREE RIEN ICI. La lecture propose ; la creation d'une fiche fournisseur est un
    second geste (`creer_fournisseur`), parce qu'un doublon de fournisseur se paie longtemps :
    les factures se repartissent alors sur deux fiches et aucun solde ne veut plus rien dire.

    ⚠️ ET LE MATRICULE DU FOURNISSEUR, JAMAIS LE NOTRE. Une facture porte les deux ; la consigne
    envoyee au modele l'exclut explicitement (cf. `caisse_depenses._consigne_matricule`).
    """
    frappe.only_for(["System Manager", "Accounts Manager"])
    pieces = pieces_jointes(journal_entry)
    scan = _scan_de(journal_entry, fichier)
    if not scan:
        return {"lu": False, "pieces": pieces,
                "raison": _("aucune pièce jointe sur cette écriture")}
    if isinstance(scan, dict):
        return {"lu": False, "pieces": pieces,
                "raison": _("la pièce jointe est référencée mais son fichier est introuvable "
                            "sur ce serveur : {0}").format(", ".join(scan["absents"]))}
    contenu, mime, nom_fichier = scan
    try:
        from customization_app.caisse_depenses import _decrire
    except Exception:
        return {"lu": False, "raison": _("le module de lecture (customization_app) est absent")}

    try:
        lu = _decrire(contenu, mime)
    except Exception as e:
        return {"lu": False, "raison": str(e)[:200]}
    # `_decrire` a rendu selon les versions (description, matricule) ou un tuple plus long :
    # on ne prend que ce dont on a besoin, sans supposer sa longueur.
    description = lu[0] if len(lu) > 0 else ""
    mat = (lu[1] if len(lu) > 1 else "") or ""

    fournisseur = frappe.db.get_value(DOCTYPE, journal_entry, "fournisseur_lu") or ""
    candidats = []
    try:
        from customization_app.caisse_depenses import _rapprocher_fournisseur

        r = _rapprocher_fournisseur(fournisseur, mat)
        candidats = r.get("candidats") or []
        certain = r.get("certain")
    except Exception:
        certain = None

    return {"lu": True, "fichier": nom_fichier, "pieces": pieces, "description": description,
            "fournisseur": fournisseur, "matricule": mat.strip(),
            "candidat_certain": certain, "candidats": candidats}


# ------------------------------------------------------------------ lire les coordonnees


_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

#: Les premiers chiffres d'un numero MOBILE tunisien (8 chiffres). TEJ demande « un numero de
#: telephone » : celui qu'on decroche est le portable, pas le standard ni le fax.
_DEBUTS_MOBILE = "2459"


def _national(numero) -> str:
    """Les 8 chiffres nationaux d'un numero tunisien, ou tous ses chiffres. Fonction pure."""
    chiffres = re.sub(r"\D", "", str(numero or ""))
    for prefixe in ("00216", "216"):
        if chiffres.startswith(prefixe) and len(chiffres) == len(prefixe) + 8:
            return chiffres[len(prefixe):]
    return chiffres


def telephone_prefere(telephones) -> str:
    """Le numero a donner a TEJ parmi ceux que porte la facture, ou "". Fonction pure.

    `telephones` : [{libelle, numero}] ou [numero]. Le portable d'abord (libelle GSM / mobile,
    ou numero national commençant par 2, 4, 5 ou 9), sinon le premier numero complet. Un FAX
    n'est jamais retenu : personne n'y repond.
    """
    retenus = []
    for t in telephones or []:
        libelle, numero = ((t.get("libelle") or ""), (t.get("numero") or "")) \
            if isinstance(t, dict) else ("", t)
        numero = " ".join(str(numero or "").split())
        if "fax" in str(libelle).lower() or len(_national(numero)) < 8:
            continue
        mobile = any(m in str(libelle).lower() for m in ("gsm", "mob", "port")) \
            or (len(_national(numero)) == 8 and _national(numero)[0] in _DEBUTS_MOBILE)
        retenus.append((0 if mobile else 1, numero))
    return sorted(retenus, key=lambda r: r[0])[0][1] if retenus else ""


def coordonnees_lues(lu, nos_emails=()) -> dict:
    """Ce qu'on garde de la reponse du modele. -> {email, telephone}. Fonction pure.

    ⚠️ ON NE CROIT PAS LE MODELE SUR LA FORME. L'e-mail doit en etre un, et ne jamais etre le
    NOTRE : une facture porte les coordonnees de l'emetteur ET parfois celles du client. Rendre
    notre adresse comme celle du fournisseur la declarerait a TEJ sous son matricule.
    """
    lu = lu if isinstance(lu, dict) else {}
    nos = {str(e or "").strip().lower() for e in nos_emails or () if e}
    trouve = _EMAIL.search(str(lu.get("email") or ""))
    email = trouve.group(0).lower() if trouve else ""
    if email in nos:
        email = ""
    return {"email": email, "telephone": telephone_prefere(lu.get("telephones"))}


def _nos_emails() -> list:
    from customization_app.caisse_depenses import COMPANY

    return [frappe.db.get_value("Company", COMPANY, "email")]


def _lire_coordonnees_du_scan(contenu, mime) -> dict:
    """Demande au modele l'e-mail et les telephones de l'EMETTEUR du document. -> dict brut."""
    import json

    from customization_app.caisse_depenses import COMPANY, _bloc_document

    from bank_retenue_sync.ai.invoice_extract import _get_client_model_temp

    client, model, _t = _get_client_model_temp()
    res = client.responses.create(
        model=model,
        instructions=(
            "Tu lis une facture d'achat tunisienne. Réponds STRICTEMENT en JSON : "
            "{\"email\": <l'adresse e-mail de l'ÉMETTEUR de la facture (le fournisseur : "
            "en-tête, pied de page ou cachet), telle qu'écrite ; null si absente>, "
            "\"telephones\": [{\"libelle\": <le mot qui précède le numéro : Tél, GSM, Mobile, "
            "Fax… ; null s'il n'y en a pas>, \"numero\": <le numéro tel qu'écrit>}]}. "
            "Tous les numéros de l'émetteur, dans l'ordre du document. N'invente rien : une "
            "valeur illisible vaut null. Jamais les coordonnées du CLIENT destinataire (%s)."
            % COMPANY),
        input=[{"role": "user", "content": [
            _bloc_document(contenu, mime),
            {"type": "input_text",
             "text": "Lis l'e-mail et les numéros de téléphone du fournisseur."}]}])
    texte = (res.output_text or "").strip().strip("`")
    if texte.lower().startswith("json"):
        texte = texte.split("\n", 1)[1]
    try:
        return json.loads(texte)
    except Exception:
        return {}


@frappe.whitelist()
def lire_coordonnees(journal_entry: str, fichier: str = None) -> dict:
    """Lit sur la facture jointe l'e-mail et le telephone du fournisseur. NE LES ENREGISTRE PAS.

    TEJ les exige d'un beneficiaire declare pour la premiere fois, et ils sont presque toujours
    imprimes dans l'en-tete de sa facture (LA TOLERIE MODERNE, FV26354). La lecture PROPOSE :
    l'ecran remplit les deux cases, l'utilisateur les relit, et c'est `completer` qui les ecrit
    sur la fiche du fournisseur.
    """
    frappe.only_for(["System Manager", "Accounts Manager"])
    scan = _scan_de(journal_entry, fichier)
    if not scan:
        return {"lu": False, "raison": _("aucune pièce jointe sur cette écriture")}
    if isinstance(scan, dict):
        return {"lu": False,
                "raison": _("la pièce jointe est référencée mais son fichier est introuvable "
                            "sur ce serveur : {0}").format(", ".join(scan["absents"]))}
    contenu, mime, nom_fichier = scan
    try:
        coord = coordonnees_lues(_lire_coordonnees_du_scan(contenu, mime), _nos_emails())
    except Exception as e:
        return {"lu": False, "raison": str(e)[:200]}
    if not coord["email"] and not coord["telephone"]:
        return {"lu": False, "fichier": nom_fichier,
                "raison": _("ni e-mail ni téléphone lisibles sur « {0} »").format(nom_fichier)}
    return {"lu": True, "fichier": nom_fichier, **coord}


@frappe.whitelist()
def creer_fournisseur(journal_entry: str, nom=None, matricule=None) -> dict:
    """Cree (ou retrouve) la fiche fournisseur et la rattache a la ligne.

    ⚠️ EN CAS DE DOUTE ON REFUSE, ON NE CREE PAS. `caisse_depenses._supplier` porte deja cette
    regle : si des fiches proches existent, il leve et l'ecran demande de choisir. On ne la
    contourne pas — un doublon de fournisseur eparpille ses factures sur deux soldes.
    """
    frappe.only_for(["System Manager", "Accounts Manager"])
    from customization_app.caisse_depenses import _supplier

    doc = frappe.get_doc(DOCTYPE, journal_entry)
    if doc.statut == "Émis":
        frappe.throw(_("Un certificat a déjà été émis pour cette écriture."))
    nom = (nom or doc.fournisseur_lu or "").strip()
    if not nom:
        frappe.throw(_("Aucun nom de fournisseur à créer."))
    supplier = _supplier(nom, matricule=matricule)
    if not supplier:
        frappe.throw(_("La fiche fournisseur n'a pas pu être créée."))
    frappe.db.commit()
    return completer(journal_entry, supplier=supplier)
