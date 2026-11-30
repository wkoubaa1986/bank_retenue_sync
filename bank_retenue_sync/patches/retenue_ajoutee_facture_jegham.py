"""Retire la ligne de retenue saisie en « Ajouter » sur la facture JEGHAM FA-2026-0166 (ACC-PINV-2026-00123).

CE QUI S'EST PASSE
------------------
Le 05/11/2026 a 10:31, la facture est creee avec, en plus de la TVA, une ligne tapee a la main sur le compte
« Retenue a la source achat » : « Sur le total net », 1 %, restee sur AJOUTER. Une retenue ne fait que deduire.
`achat.retenue` ne reconnait comme retenue qu'une ligne en deduction : il a donc cru qu'il en manquait une et a pose
la sienne — 1 % d'un total deja gonfle par la ligne fautive.

    HT 4 152,240 + TVA 788,709                         = 4 940,949   (le vrai TTC)
    + 41,522  ligne fautive (1 % du HT, AJOUTEE)       = 4 982,471
    - 49,825  retenue posee par l'app (1 % de 4 982,471) = 4 932,646  (total enregistre)

La retenue juste est 1 % du TTC : 49,409, et le fournisseur doit recevoir 4 891,540 — exactement le virement fait le
27/11/2026 (ACC-PAY-2026-08667). La facture affichait donc un « reste a payer » de 41,106 qui n'est du a personne, et
figurait a tort dans « Factures a payer » de la caisse.

CE QU'IL FAIT
-------------
  - retire la ligne fautive ; la retenue en deduction est ramenee a ce qui est du (`retenue.corriger_ligne`) ;
  - recalcule les totaux et l'echeancier de la facture ;
  - refait ses ecritures par la routine de repost d'ERPNext : les anciennes sont gardees, marquees annulees.
Le virement, son identification bancaire et le mouvement de stock ne sont pas touches.

⚠️ CE PATCH NE CORRIGE QUE CETTE FACTURE — la seule facture d'achat validee portant une retenue en « Ajouter » au
30/11/2026. Rien n'empeche encore de resaisir une telle ligne.

Idempotent : sans ligne de retenue en « Ajouter », il ne fait rien. Il ne leve jamais : un cas inattendu (facture deja
modifiee, paiements superieurs au nouveau total) est journalise et laisse en l'etat, la migration continue.
"""

import frappe
from frappe.utils import flt, money_in_words

FACTURE = "ACC-PINV-2026-00123"
TOLERANCE = 0.005


def lignes_fautives(doc) -> list:
    """Les lignes posees sur le compte de retenue qui ne sont pas une deduction."""
    from bank_retenue_sync.achat import regles

    return [t for t in (doc.get("taxes") or [])
            if regles.MOT_RETENUE in (t.account_head or "") and t.add_deduct_tax != "Deduct"]


def deja_regle(facture: str) -> float:
    """Ce que les paiements ont deja affecte a la facture (livre des paiements, hors la facture elle-meme)."""
    return -flt(frappe.db.sql("""select coalesce(sum(amount), 0) from `tabPayment Ledger Entry`
                                 where against_voucher_type = 'Purchase Invoice' and against_voucher_no = %s
                                   and not (voucher_type = 'Purchase Invoice' and voucher_no = %s)
                                   and delinked = 0""", (facture, facture))[0][0], 3)


def corriger(facture: str) -> dict:
    """Corrige UNE facture d'achat validee. -> {"statut": ..., avant / apres}. N'ecrit rien si un garde-fou refuse."""
    from erpnext.accounts.doctype.repost_accounting_ledger.repost_accounting_ledger import _repost_invoices

    from bank_retenue_sync.achat import regles, retenue

    doc = frappe.get_doc("Purchase Invoice", facture)
    if doc.docstatus != 1:
        return {"statut": "facture non validee"}
    fautives = lignes_fautives(doc)
    if not fautives:
        return {"statut": "rien a corriger"}
    avant = {"total": flt(doc.grand_total, 3), "reste": flt(doc.outstanding_amount, 3),
             "lignes": [(t.charge_type, t.add_deduct_tax, flt(t.tax_amount, 3)) for t in doc.taxes]}

    # 1. la table des taxes, en memoire : la ligne fautive sort, la deduction revient au du
    noms_retires = [t.name for t in fautives]
    retire = round(sum(flt(t.tax_amount) for t in fautives), 3)
    for t in fautives:
        doc.remove(t)
    for i, t in enumerate(doc.taxes, start=1):
        t.idx = i
    doc.calculate_taxes_and_totals()
    # La deduction posee par l'app avait ete calculee sur le total gonfle : elle revient au du EXACT (1 % du TTC),
    # meme si l'ecart restant est sous la tolerance du controle — sinon le total ne tomberait pas sur le virement.
    du = retenue.controle(doc)["due"]
    deductions = [t for t in doc.taxes if regles.MOT_RETENUE in (t.account_head or "") and t.add_deduct_tax == "Deduct"]
    for i, t in enumerate(deductions):
        t.charge_type, t.rate, t.tax_amount = "Actual", 0, (du if i == 0 else 0)
    doc.calculate_taxes_and_totals()
    controle = retenue.controle(doc)
    regle = deja_regle(facture)
    apres = {"total": flt(doc.grand_total, 3), "retenue": controle["saisie"], "deja_regle": regle,
             "reste": round(flt(doc.grand_total, 3) - regle, 3)}

    # 2. garde-fous, AVANT toute ecriture
    if controle["verdict"] != "conforme":
        return {"statut": "retenue non conforme apres correction", "avant": avant, "apres": apres, "controle": controle}
    if apres["reste"] < -TOLERANCE:
        # Le fournisseur aurait recu plus que le nouveau total : ce n'est plus le cas decrit plus haut.
        return {"statut": "paiements superieurs au nouveau total", "avant": avant, "apres": apres}

    # 3. ecriture — la facture est validee : colonnes posees directement, puis ecritures refaites par ERPNext
    frappe.db.savepoint("retenue_ajoutee")
    try:
        frappe.db.delete("Purchase Taxes and Charges", {"name": ["in", noms_retires], "parent": facture})
        for t in doc.taxes:
            t.db_update()
        for echeance in doc.get("payment_schedule") or []:
            if len(doc.payment_schedule) == 1:
                echeance.payment_amount = echeance.base_payment_amount = doc.grand_total
                echeance.outstanding = round(flt(doc.grand_total) - flt(echeance.paid_amount), 3)
                echeance.db_update()
        # Le montant en lettres dans la langue de la facture : une migration tourne en anglais.
        langue = frappe.local.lang
        frappe.local.lang = doc.get("language") or "fr"
        try:
            doc.in_words = money_in_words(doc.rounded_total or doc.grand_total, doc.currency)
            doc.base_in_words = money_in_words(doc.base_rounded_total or doc.base_grand_total,
                                               frappe.get_cached_value("Company", doc.company, "default_currency"))
        finally:
            frappe.local.lang = langue
        doc.db_update()

        frais = frappe.get_doc("Purchase Invoice", facture)
        frappe.flags.through_repost_accounting_ledger = True
        try:
            _repost_invoices(frais, delete_cancelled_entries=False)
        finally:
            frappe.flags.through_repost_accounting_ledger = False
        frais = frappe.get_doc("Purchase Invoice", facture)
        frais.set_status(update=True)

        # 4. le resultat doit etre celui annonce, sinon rien n'est garde
        reste = flt(frappe.db.get_value("Purchase Invoice", facture, "outstanding_amount"), 3)
        ecritures = frappe.db.sql("""select coalesce(sum(debit), 0), coalesce(sum(credit), 0) from `tabGL Entry`
                                     where voucher_type = 'Purchase Invoice' and voucher_no = %s and is_cancelled = 0""",
                                  facture)[0]
        if abs(reste - apres["reste"]) > TOLERANCE or abs(flt(ecritures[0]) - flt(ecritures[1])) > TOLERANCE:
            frappe.db.rollback(save_point="retenue_ajoutee")
            return {"statut": "resultat inattendu, rien n'est garde", "avant": avant, "apres": apres,
                    "reste_obtenu": reste, "ecritures": [flt(ecritures[0], 3), flt(ecritures[1], 3)]}
    except Exception:
        frappe.db.rollback(save_point="retenue_ajoutee")
        frappe.log_error(title="Retenue ajoutee : correction de %s" % facture, message=frappe.get_traceback())
        return {"statut": "erreur, rien n'est garde", "avant": avant}

    frais.add_comment("Info", (
        "Ligne de retenue saisie en « Ajouter » retirée (%.3f) : la retenue ne fait que déduire. Retenue ramenée à "
        "%.3f (1 %% du TTC), total %.3f → %.3f, reste à payer %.3f → %.3f. Écritures refaites, les anciennes sont "
        "marquées annulées." % (retire, apres["retenue"], avant["total"], apres["total"], avant["reste"], reste)))
    return {"statut": "corrigee", "avant": avant, "apres": dict(apres, reste=reste)}


def execute():
    if not frappe.db.exists("Purchase Invoice", FACTURE):
        return
    resultat = corriger(FACTURE)
    if resultat["statut"] not in ("corrigee", "rien a corriger"):
        frappe.log_error(title="Retenue ajoutee : %s non corrigee" % FACTURE, message=frappe.as_json(resultat))
