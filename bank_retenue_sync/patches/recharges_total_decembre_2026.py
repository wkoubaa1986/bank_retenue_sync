"""Recharges des cartes Total de decembre 2026 saisies en charge : reportees sur « Carte Total - A&S ».

Trois recharges payees depuis Zitouna ont ete saisies a la caisse comme des depenses, donc en « Frais de
Deplacement » : ACC-JV-2026-01142 (400, 02/12), ACC-JV-2026-01149 (300, 03/12) et ACC-JV-2026-01196 (600, 12/12).
Or une recharge n'est pas une charge : elle remplit la carte. La charge, c'est la facture mensuelle de Total, qui
credite « Carte Total - A&S ». Laissees ainsi, ces 1 300 DT seraient comptes deux fois a la facture de decembre.

Corrige sur le dev le 22/12/2026 a la demande du proprietaire, par le bouton « Corriger » de la page « Cartes
carburant » ; ce patch refait le meme geste en prod (« prepare-la comme en dev et cree un patch pour ca »). Chaque
piece garde son ecriture d'origine intacte ; une ecriture de reclassement s'y ajoute, a la meme date : debit « Carte
Total - A&S », credit « Frais de Deplacement - A&S ».

Prudent : une piece n'est reclassee que si elle est encore exactement celle qu'on a lue (validee, meme date, un seul
debit du montant attendu en « Frais de Deplacement »). Deja corrigee, modifiee ou annulee entre-temps : rien n'est
fait pour elle, et le bouton « Corriger » de la page reste la. Une erreur se journalise sans bloquer la migration.
"""
from __future__ import annotations

import frappe

COMPTE_CHARGE = "Frais de Déplacement - A&S"
# (piece, date, montant) : ce que les pieces disaient le 22/12/2026.
RECHARGES = (
    ("ACC-JV-2026-01142", "2026-12-02", 400.0),
    ("ACC-JV-2026-01149", "2026-12-03", 300.0),
    ("ACC-JV-2026-01196", "2026-12-12", 600.0),
)
PAR = "le patch du 22/12/2026 (demande de Wassim)"
TITRE = "Recharges Total de décembre 2026"


def refus(piece: dict | None, jour: str, montant: float) -> str | None:
    """Pourquoi on ne touche pas a cette piece (None = elle est bien celle qu'on a lue). Pur."""
    if not piece:
        return "introuvable"
    if int(piece.get("docstatus") or 0) != 1:
        return "pas validée"
    if str(piece.get("posting_date")) != jour:
        return "date changée (%s)" % piece.get("posting_date")
    debits = [l for l in piece.get("lignes") or [] if float(l.get("debit") or 0) > 0]
    if len(debits) != 1 or debits[0].get("account") != COMPTE_CHARGE:
        return "n'est plus une seule charge en « %s »" % COMPTE_CHARGE
    if abs(float(debits[0]["debit"]) - montant) > 0.0005:
        return "montant changé (%s)" % debits[0]["debit"]
    return None


def corriger() -> dict:
    from bank_retenue_sync.carburant import virement

    deja = virement._reclassements()
    bilan = {}
    for nom, jour, montant in RECHARGES:
        if nom in deja:
            bilan[nom] = "déjà corrigée par %s" % deja[nom]
            continue
        motif = refus(virement._piece(nom), jour, montant)
        if motif:
            bilan[nom] = "laissée telle quelle : %s" % motif
            continue
        frappe.db.savepoint("recharge_total")
        try:
            bilan[nom] = "corrigée par %s" % virement.reclasser(nom, par=PAR).name
        except Exception:
            frappe.db.rollback(save_point="recharge_total")
            frappe.log_error(title="%s : %s" % (TITRE, nom), message=frappe.get_traceback())
            bilan[nom] = "erreur, voir le journal d'erreurs"
    return bilan


def execute():
    try:
        for nom, issue in corriger().items():
            print("Recharge Total %s : %s" % (nom, issue))
    except Exception:
        frappe.log_error(title=TITRE, message=frappe.get_traceback())
        print("%s : erreur, voir le journal d'erreurs" % TITRE)
