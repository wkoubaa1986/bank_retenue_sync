"""SAL-ORD-2026-04964 remise au montant réellement encaissé par carte (sa demande du 11/12/2026).

NOVATION TECH TUNISIA, 09/12/2026 : 10 sacs de sel S-S25 sous la règle « Réduction 5x sac de sels », payés par carte.
L'écran affichait 286,700 (majoration carte de 2 % comprise), encaissés au terminal, autorisation 343050. À la
validation, ERPNext a ré-appliqué la règle de prix et la majoration n'est pas repassée derrière lui (corrigé dans
customization_app, `majoration_carte._en_saisie`) : commande, bon de livraison, facture et paiement sont restés à
281,000. La remise BIAT n° 0030 (286,700 crédités le 11/12) ne trouve donc pas son paiement.

Ce patch remet les quatre pièces à 286,700 :
  - les lignes reprennent le prix majoré que la commande a gardé en mémoire (`custom_prix_avec_carte`), les totaux
    et les taxes sont recalculés par ERPNext ;
  - les écritures de la facture et du paiement sont régénérées depuis les pièces corrigées ;
  - la remise TPE est rapprochée de nouveau ; son écriture se passe au passage planifié suivant.

Il n'agit que si les pièces sont EXACTEMENT dans l'état fautif connu ; sinon il ne touche à rien et le dit. Rejoué,
il ne fait rien. Il ne bloque jamais une migration : une erreur annule ses propres écritures et se note dans le
journal des erreurs.
"""
import frappe
from frappe.utils import flt, getdate

COMMANDE, BL, FACTURE, PAIEMENT = "SAL-ORD-2026-04964", "MAT-DN-2026-06541", "ACC-SINV-2026-02076", "ACC-PAY-2026-08832"
REMISE = "TPE-BIAT-20261210-01-0030"
FAUX, JUSTE = 281.0, 286.7
TITRE = "Majoration carte rétablie sur SAL-ORD-2026-04964"
MOTIF = ("Majoration carte rétablie : %s → %s, le montant encaissé au terminal (autorisation 343050). La validation "
         "avait ré-appliqué la règle de prix sans la majoration affichée.")
TOL = 0.0005


def execute():
    try:
        print(TITRE, ":", corriger())
    except Exception:
        frappe.db.rollback()
        frappe.log_error(title=TITRE)
        print(TITRE, ": ÉCHEC, rien n'est modifié (voir le journal des erreurs)")


def _egal(a, b) -> bool:
    return abs(flt(a) - flt(b)) < TOL


def empreinte(echeance) -> str:
    """La même empreinte que le Server Script « Generation payement » pose sur le paiement d'une échéance : si elle
    ne suivait pas le nouveau montant, « re-generate payment after sales order » croirait l'échéance modifiée."""
    return frappe.utils.sha256_hash("|".join([
        "%.3f" % flt(echeance.payment_amount, 3),
        echeance.mode_of_payment or "",
        echeance.get("custom_banque") or "",
        echeance.get("custom__n_chèque__transaction") or "",
        str(getdate(echeance.due_date)) if echeance.due_date else "",
    ]))


def etat() -> str:
    """« fautif » : les pièces sont dans l'état connu, le patch peut agir. « corrige » : déjà fait. Sinon la raison
    pour laquelle il ne touche à rien."""
    for doctype, nom in (("Sales Order", COMMANDE), ("Delivery Note", BL), ("Sales Invoice", FACTURE), ("Payment Entry", PAIEMENT)):
        if frappe.db.get_value(doctype, nom, "docstatus") != 1:
            return "%s %s absent ou non validé" % (doctype, nom)
    totaux = [flt(frappe.db.get_value(d, n, "grand_total"), 3) for d, n in
              (("Sales Order", COMMANDE), ("Delivery Note", BL), ("Sales Invoice", FACTURE))]
    paye = flt(frappe.db.get_value("Payment Entry", PAIEMENT, "paid_amount"), 3)
    if all(_egal(t, JUSTE) for t in totaux) and _egal(paye, JUSTE):
        return "corrige"
    if not (all(_egal(t, FAUX) for t in totaux) and _egal(paye, FAUX)):
        return "montants inattendus : commande / BL / facture %s, paiement %s" % (totaux, paye)

    # L'écart de la remise déjà accepté à la main (« Accepter l'écart ») ou la remise déjà passée en écriture : les
    # 5,700 sont comptés ailleurs, corriger les pièces les compterait deux fois.
    if frappe.db.exists("BRS Remise TPE", REMISE):
        if frappe.db.get_value("BRS Remise TPE", REMISE, "ecriture"):
            return "la remise %s est déjà passée en écriture" % REMISE
        if frappe.db.exists("BRS Remise TPE Transaction", {"parent": REMISE, "ecart_accepte": 1}):
            return "l'écart de la remise %s a déjà été accepté" % REMISE

    commande = frappe.get_doc("Sales Order", COMMANDE)
    if not _egal(commande.get("custom_majoration_carte"), JUSTE - FAUX):
        return "la commande ne porte pas la majoration de %s" % flt(JUSTE - FAUX, 3)
    if not all(flt(l.get("custom_prix_avec_carte")) > 0 for l in commande.items):
        return "une ligne de la commande n'a pas gardé son prix majoré"
    echeances = commande.get("payment_schedule") or []
    if len(echeances) != 1 or echeances[0].mode_of_payment != "Carte de crédit":
        return "l'échéancier de la commande n'est pas une seule échéance par carte"

    facture = frappe.get_doc("Sales Invoice", FACTURE)
    avances = [(a.reference_type, a.reference_name, flt(a.allocated_amount, 3)) for a in facture.get("advances") or []]
    if avances != [("Payment Entry", PAIEMENT, FAUX)] or not _egal(facture.outstanding_amount, 0):
        return "la facture n'est pas réglée par ce seul paiement : %s" % avances
    paiement = frappe.get_doc("Payment Entry", PAIEMENT)
    references = [(r.reference_doctype, r.reference_name, flt(r.allocated_amount, 3)) for r in paiement.references]
    if references != [("Sales Invoice", FACTURE, FAUX)]:
        return "le paiement ne règle pas cette seule facture : %s" % references
    if frappe.db.exists("Sales Invoice", {"return_against": FACTURE, "docstatus": 1}) or \
            frappe.db.exists("Delivery Note", {"return_against": BL, "docstatus": 1}):
        return "un retour ou un avoir existe sur ces pièces"
    autres = frappe.get_all("Delivery Note Item", filters={"against_sales_order": COMMANDE, "docstatus": 1,
                                                           "parent": ["!=", BL]}, pluck="parent")
    autres += frappe.get_all("Sales Invoice Item", filters={"sales_order": COMMANDE, "docstatus": 1,
                                                            "parent": ["!=", FACTURE]}, pluck="parent")
    if autres:
        return "d'autres pièces portent cette commande : %s" % sorted(set(autres))
    return "fautif"


def _reprendre_les_prix(doc, prix_majores: dict, champ_ligne_commande: str | None):
    """Les lignes reprennent le prix majoré de leur ligne de commande, posé comme la majoration le pose (remise
    réduite : ERPNext ne le défait pas au recalcul), puis ERPNext refait montants, taxes et totaux."""
    from customization_app.marge_minimale import _relever

    for l in doc.items:
        prix = prix_majores.get(l.get(champ_ligne_commande) if champ_ligne_commande else l.name)
        if not prix:
            frappe.throw("Ligne %s de %s : ligne de commande introuvable" % (l.idx, doc.name))
        entierement_facturee = l.meta.has_field("billed_amt") and _egal(l.get("billed_amt"), l.amount)
        _relever(l, prix)
        l.flags.entierement_facturee = entierement_facturee
    doc.calculate_taxes_and_totals()
    for l in doc.items:
        if l.flags.entierement_facturee:
            l.billed_amt = l.amount
    if not _egal(doc.grand_total, JUSTE):
        frappe.throw("%s recalculé à %s au lieu de %s" % (doc.name, flt(doc.grand_total, 3), JUSTE))
    if hasattr(doc, "set_total_in_words"):
        # Le montant en lettres dans la langue du site (une migration tourne en anglais).
        langue = frappe.local.lang
        frappe.local.lang = frappe.db.get_single_value("System Settings", "language") or langue
        try:
            doc.set_total_in_words()
        finally:
            frappe.local.lang = langue


def _ecrire(doc):
    """Les pièces sont validées : écriture directe, sans repasser par les contrôles d'une saisie."""
    doc.db_update()
    for ligne in doc.get_all_children():
        ligne.db_update()
    doc.add_comment("Info", MOTIF % (_montant(FAUX), _montant(JUSTE)))


def _montant(v) -> str:
    return ("%.3f" % flt(v)).replace(".", ",")


def _regenerer_les_ecritures(doctype: str, nom: str):
    """Comme la reprise comptable d'ERPNext (« Repost Accounting Ledger », écritures supprimées) : les écritures de
    la pièce sont refaites depuis la pièce corrigée."""
    for table in ("GL Entry", "Payment Ledger Entry", "Advance Payment Ledger Entry"):
        frappe.db.delete(table, {"voucher_type": doctype, "voucher_no": nom})
    frappe.get_doc(doctype, nom).make_gl_entries()


def corriger() -> str:
    situation = etat()
    if situation == "corrige":
        return "déjà fait"
    if situation != "fautif":
        return "rien de modifié — " + situation

    commande = frappe.get_doc("Sales Order", COMMANDE)
    prix_majores = {l.name: flt(l.get("custom_prix_avec_carte"), 3) for l in commande.items}

    # 1. La commande : prix, totaux, échéance par carte, avance reçue.
    _reprendre_les_prix(commande, prix_majores, None)
    echeance = commande.payment_schedule[0]
    echeance.payment_amount = echeance.base_payment_amount = echeance.outstanding = JUSTE
    if echeance.meta.has_field("base_outstanding"):
        echeance.base_outstanding = JUSTE
    commande.advance_paid = JUSTE
    _ecrire(commande)

    # 2. Le bon de livraison (la valeur du stock sorti ne dépend pas du prix de vente : rien d'autre à refaire).
    bl = frappe.get_doc("Delivery Note", BL)
    _reprendre_les_prix(bl, prix_majores, "so_detail")
    _ecrire(bl)

    # 3. La facture, réglée par l'avance.
    facture = frappe.get_doc("Sales Invoice", FACTURE)
    avance = facture.advances[0]
    avance.advance_amount = avance.allocated_amount = JUSTE
    _reprendre_les_prix(facture, prix_majores, "so_detail")
    facture.total_advance = facture.base_total_advance = JUSTE
    facture.outstanding_amount = 0
    _ecrire(facture)

    # 4. Le paiement : le montant passé au terminal, et l'empreinte de son échéance.
    paiement = frappe.get_doc("Payment Entry", PAIEMENT)
    for champ in ("paid_amount", "received_amount", "base_paid_amount", "base_received_amount",
                  "total_allocated_amount", "base_total_allocated_amount"):
        paiement.set(champ, JUSTE)
    if paiement.meta.has_field("paid_amount_after_tax"):
        paiement.paid_amount_after_tax = paiement.base_paid_amount_after_tax = JUSTE
        paiement.received_amount_after_tax = paiement.base_received_amount_after_tax = JUSTE
    paiement.unallocated_amount = paiement.difference_amount = 0
    reference = paiement.references[0]
    reference.total_amount = reference.outstanding_amount = reference.allocated_amount = JUSTE
    paiement.remarks = (paiement.remarks or "").replace("TND 281.0 ", "TND 286.7 ")
    if paiement.meta.has_field("custom_source_fingerprint") and paiement.get("custom_source_fingerprint"):
        paiement.custom_source_fingerprint = empreinte(echeance)
    _ecrire(paiement)

    # 5. Les écritures, refaites depuis les pièces corrigées : la facture d'abord, puis son règlement.
    _regenerer_les_ecritures("Sales Invoice", FACTURE)
    _regenerer_les_ecritures("Payment Entry", PAIEMENT)
    reste = flt(frappe.db.get_value("Sales Invoice", FACTURE, "outstanding_amount"), 3)
    if not _egal(reste, 0):
        frappe.throw("Facture %s : reste dû %s après correction" % (FACTURE, reste))
    avance_recue = flt(frappe.db.get_value("Sales Order", COMMANDE, "advance_paid"), 3)
    if not _egal(avance_recue, JUSTE):
        frappe.throw("Commande %s : avance reçue %s après correction" % (COMMANDE, avance_recue))

    # 6. La remise TPE retrouve son paiement ; son écriture se passe au passage planifié de la banque.
    suite = ""
    try:
        if frappe.db.exists("BRS Remise TPE", REMISE):
            from bank_retenue_sync.bank import monetique
            suite = " ; remise %s : %s" % (REMISE, monetique.rapprocher(REMISE).get("controle"))
    except Exception:
        frappe.log_error(title=TITRE + " : rapprochement de la remise")
        suite = " ; remise %s : à rapprocher au prochain passage" % REMISE
    return "commande, bon de livraison, facture et paiement remis à %s%s" % (_montant(JUSTE), suite)
