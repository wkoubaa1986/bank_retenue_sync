"""Avance sur une dépense : l'argent part avant la facture (demande de Wassim, 30/12/2026).

Cas réel : 1 500 DT avancés au commissaire aux comptes, sans facture. Ce n'est pas encore une charge : c'est de
l'argent que le prestataire nous doit en travail. Deux temps :

1. le virement paraît au relevé → Dr « Avances sur dépenses » / Cr banque (`creer`), depuis « ✍️ Créer l'écriture » ;
2. la facture arrive → Dr charge + Dr TVA / Cr retenue à la source / Cr avance / Cr reste à payer (`imputer`).

Rien n'est stocké à côté des écritures. Le bénéficiaire est le champ « Payé à / Reçu de » de l'écriture d'avance, et
la facture cite l'avance par la référence de ligne d'ERPNext (`reference_type` / `reference_name`) : ce qui reste
d'une avance = son montant moins les lignes qui la citent. Les fonctions du haut sont pures (testées sans site).
"""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt, formatdate, getdate

NOM_COMPTE = "Avances sur dépenses"
COMPTE = NOM_COMPTE + " - A&S"
PARENT = "Prêts et avances (actif) - A&S"
COMPTE_TVA = "TVA 19% - A&S"
COMPTE_RETENUE = "Retenue a la source achat - A&S"
#: Là où attend déjà ce qui reste dû sur une facture (honoraires, dépenses à payer).
COMPTE_RESTE = "Compte de découvert bancaire - A&S"
CHARGE_PAR_DEFAUT = "Frais juridiques - A&S"
PRECISION = 3


# ------------------------------------------------------------------------------------------- calcul pur

def repartir(avances: list, a_regler: float) -> tuple[list, float]:
    """`avances` : [{ecriture, reste, date}] ; `a_regler` : ce que la facture demande de payer (TTC - retenue).
    Les plus anciennes d'abord. -> ([(ecriture, montant imputé)], reste à payer)"""
    reste, out = round(float(a_regler), PRECISION), []
    for a in sorted(avances, key=lambda x: (str(x.get("date") or ""), str(x.get("ecriture") or ""))):
        pris = round(min(float(a.get("reste") or 0), reste), PRECISION)
        if pris <= 0:
            continue
        out.append((a["ecriture"], pris))
        reste = round(reste - pris, PRECISION)
    return out, max(reste, 0.0)


def erreur_montants(ttc: float, tva: float, retenue: float) -> str | None:
    """Ce qui empêche la facture d'être écrite, en clair. None si les montants se tiennent."""
    if ttc <= 0:
        return "Le montant TTC de la facture doit être positif."
    if tva < 0 or retenue < 0:
        return "La TVA et la retenue ne peuvent pas être négatives."
    if tva >= ttc:
        return "La TVA ne peut pas atteindre le montant TTC."
    if tva + retenue >= ttc:
        return "La TVA et la retenue dépassent le montant de la facture."
    return None


def lignes_facture(ttc: float, tva: float, retenue: float, imputations: list, reste: float, compte_charge: str,
                   centre: str | None = None) -> list:
    """Les lignes de l'écriture de la facture, équilibrées au millime : la charge porte tout ce qui n'est pas la TVA
    (timbre compris)."""
    lignes = [{"account": compte_charge, "debit": round(ttc - tva, PRECISION), "cost_center": centre}]
    if tva:
        lignes.append({"account": COMPTE_TVA, "debit": round(tva, PRECISION), "cost_center": centre})
    if retenue:
        lignes.append({"account": COMPTE_RETENUE, "credit": round(retenue, PRECISION), "cost_center": centre})
    lignes += [{"account": COMPTE, "credit": m, "avance": e} for e, m in imputations]
    if reste:
        lignes.append({"account": COMPTE_RESTE, "credit": round(reste, PRECISION)})
    return lignes


# ------------------------------------------------------------------------------------------- lecture

def ouvertes(noms: list | None = None) -> list:
    """Les avances qui attendent encore leur facture, de la plus ancienne à la plus récente."""
    lignes = frappe.db.sql("""
        SELECT je.name AS ecriture, je.posting_date AS date, je.pay_to_recd_from AS beneficiaire, je.cheque_no AS reference,
               SUM(a.debit) AS montant
        FROM `tabJournal Entry Account` a JOIN `tabJournal Entry` je ON je.name = a.parent
        WHERE a.account = %s AND je.docstatus = 1 AND a.debit > 0
        GROUP BY je.name ORDER BY je.posting_date, je.name""", (COMPTE,), as_dict=True)
    impute = dict(frappe.db.sql("""
        SELECT reference_name, SUM(credit) FROM `tabJournal Entry Account`
        WHERE account = %s AND docstatus = 1 AND reference_type = 'Journal Entry' AND credit > 0
        GROUP BY reference_name""", (COMPTE,)))
    out = []
    for l in lignes:
        reste = flt(flt(l.montant) - flt(impute.get(l.ecriture)), PRECISION)
        if reste > 0 and (noms is None or l.ecriture in noms):
            out.append(dict(l, montant=flt(l.montant, PRECISION), reste=reste))
    return out


def beneficiaires() -> list:
    """Les bénéficiaires déjà servis, pour ne pas écrire deux fois le même nom de deux façons."""
    return [n for (n,) in frappe.db.sql("""
        SELECT je.pay_to_recd_from FROM `tabJournal Entry` je JOIN `tabJournal Entry Account` a ON a.parent = je.name
        WHERE a.account = %s AND je.docstatus = 1 AND a.debit > 0 AND IFNULL(je.pay_to_recd_from, '') != ''
        GROUP BY je.pay_to_recd_from ORDER BY MAX(je.posting_date) DESC LIMIT 20""", (COMPTE,))]


# ------------------------------------------------------------------------------------------- écriture

def assurer_compte() -> str:
    """Le compte d'avance (actif), créé à la première avance."""
    if frappe.db.exists("Account", COMPTE):
        return COMPTE
    from bank_retenue_sync.encaissement.pending import COMPANY

    if not frappe.db.exists("Account", PARENT):
        frappe.throw(_("Le groupe de comptes {0} n'existe pas : créez-y d'abord « {1} ».").format(PARENT, NOM_COMPTE))
    doc = frappe.get_doc({"doctype": "Account", "account_name": NOM_COMPTE, "parent_account": PARENT,
                          "company": COMPANY, "is_group": 0})
    doc.flags.ignore_permissions = True
    doc.insert()
    return doc.name


def imputer(avances: list, numero: str, date, ttc: float, tva: float = 0, retenue: float = 0,
            compte_charge: str | None = None):
    """La facture est arrivée : charge et TVA, moins la retenue, moins l'avance ; le reste attend son paiement.
    Ni rôle ni commit : l'appelant les porte. -> (Journal Entry soumise, reste à payer)"""
    from bank_retenue_sync.encaissement.pending import COMPANY
    from bank_retenue_sync.expenses import journal as J

    ttc, tva, retenue = (flt(x, PRECISION) for x in (ttc, tva, retenue))
    numero = " ".join(str(numero or "").split())
    if not numero:
        frappe.throw(_("Donnez le numéro de la facture."))
    if not date:
        frappe.throw(_("Donnez la date de la facture."))
    refus = erreur_montants(ttc, tva, retenue)
    if refus:
        frappe.throw(_(refus))
    compte_charge = compte_charge or CHARGE_PAR_DEFAUT
    acc = frappe.db.get_value("Account", compte_charge, ["is_group", "disabled", "company", "root_type"], as_dict=True)
    if not acc or acc.is_group or acc.disabled or acc.company != COMPANY or acc.root_type != "Expense":
        frappe.throw(_("Choisissez un compte de charge de {0}.").format(COMPANY))

    # Deux clics, ou deux personnes : les avances sont verrouillées avant de relire ce qu'il en reste.
    for nom in sorted(set(avances)):
        frappe.db.get_value("Journal Entry", nom, "name", for_update=True)
    choisies = ouvertes(list(avances))
    if not choisies or len(choisies) != len(set(avances)):
        frappe.throw(_("Une de ces avances n'est plus en attente. Actualisez la page."))
    noms = {" ".join((a["beneficiaire"] or "").split()).casefold() for a in choisies}
    if len(noms) > 1:
        frappe.throw(_("Ces avances n'ont pas le même bénéficiaire : une facture n'en solde qu'un."))
    beneficiaire = choisies[0]["beneficiaire"] or ""
    piece = ("Facture n° %s — %s" % (numero, beneficiaire))[:140]
    deja = frappe.db.get_value("Journal Entry", {"cheque_no": piece, "docstatus": 1}, "name")
    if deja:
        frappe.throw(_("Cette facture est déjà enregistrée ({0}).").format(deja))

    imputations, reste = repartir(choisies, flt(ttc - retenue, PRECISION))
    centre = frappe.get_cached_value("Company", COMPANY, "cost_center")
    lignes = lignes_facture(ttc, tva, retenue, imputations, reste, compte_charge, centre)
    # La référence bancaire de l'avance n'est PAS recopiée ici : la classification prendrait cette facture pour la
    # pièce du virement.
    remarque = _("Facture n° {0} du {1} — {2} — avance imputée : {3}{4}.").format(
        numero, formatdate(date), beneficiaire, ", ".join("%s (%.3f)" % (e, m) for e, m in imputations),
        _(" — reste à payer : {0}").format("%.3f" % reste) if reste else "")
    je = J.build_journal_entry(COMPANY, getdate(date), lignes, remark=remarque, cheque_no=piece, cheque_date=getdate(date))
    je.pay_to_recd_from = beneficiaire
    cites = [l["avance"] for l in lignes if l.get("avance")]
    for ligne in je.accounts:
        if ligne.account == COMPTE:
            ligne.reference_type, ligne.reference_name = "Journal Entry", cites.pop(0)
    je.flags.ignore_permissions = True
    je.insert()
    je.submit()
    return je, reste
