"""Rejoue en prod les ecritures passees sur le DEV le 10/12/2026 depuis « ✍️ Créer l'écriture » de
l'identification bancaire (demande utilisateur du 10/12/2026), puis refait le cumul des frais de
decembre : frais Aramex du 02/12 et millimes d'aout-novembre rattrapes, l'ecart Zitouna revient a
zero (hors mouvements encore a saisir).

Les deux deblocages de la provision BLOCAVANCE (100 000 bloques le 04/05/2026, au debit
d'« Amortissement Cumulé - A&S ») et l'acompte du financement Jaeco IS2634300015 — que la banque
rendra (« Déblocage Hamech Jedya ») avant de prelever le premier loyer en echeance, comme en mai :
tous au compte du blocage.

Sans risque s'il passe apres coup : un mouvement qui a deja sa piece en prod (saisie a la main
entre-temps, ecriture citant deja la reference, mis a l'ecart) est laisse tel quel. Une ecriture
qui echoue se journalise sans bloquer la migration — le bouton reste la pour la passer.
"""
from __future__ import annotations

import frappe
from frappe.utils import flt, getdate

COMPTE = "Amortissement Cumulé - A&S"
ORIGINE = "saisie sur le dev le 10/12/2026, rejouée au déploiement"
DECEMBRE = "2026-12"

#: (reference bancaire, date, sens, montant, ce que c'est) — telles que saisies sur le dev.
ECRITURES = (
    ("FT263433JQ5G", "2026-12-09", "Credit", 70000.0, "Déblocage avance"),
    ("FT26344VV31P", "2026-12-10", "Credit", 30000.0, "remboursement avance non utilisé"),
    ("FT263434C3YX", "2026-12-09", "Debit", 70000.0, "acompte sur le financement Jaeco"),
)


def mouvement(reference: str, jour: str, sens: str, montant: float) -> str | None:
    """La cle du mouvement du registre : meme reference, meme jour, meme sens, meme montant."""
    from bank_retenue_sync.bank import registry

    for r in frappe.get_all(registry.DOCTYPE, filters={"reference": reference, "date": getdate(jour)},
                            fields=["name", "debit", "credit"]):
        valeur = flt(r.credit, 3) if sens == "Credit" else flt(r.debit, 3)
        if abs(valeur - flt(montant, 3)) < 0.0005:
            return r.name
    return None


def deja_fait(cle: str, reference: str) -> str | None:
    """Pourquoi ne rien faire (le mouvement a deja sa piece en prod), ou None."""
    from bank_retenue_sync.api import mouvements as M

    if frappe.db.exists("Journal Entry", {"cheque_no": reference, "docstatus": 1}):
        return f"une écriture cite déjà {reference}"
    m = frappe.db.get_value(M.DOCTYPE, cle, ["statut", "document_name", "lien_manuel", "ignore_manuel"],
                            as_dict=True)
    if m.ignore_manuel:
        return "mouvement mis à l'écart"
    if m.lien_manuel or m.document_name or m.statut not in M.STATUTS_SANS_PIECE:
        return f"mouvement déjà identifié ({m.document_name or m.statut})"
    return None


def execute():
    from bank_retenue_sync.api import mouvements as M
    from bank_retenue_sync.bank import classify as C

    for reference, jour, sens, montant, motif in ECRITURES:
        try:
            cle = mouvement(reference, jour, sens, montant)
            if not cle:
                print(f"identification dev 10/12 : {reference} introuvable au registre, rien fait")
                continue
            raison = deja_fait(cle, reference)
            if raison:
                print(f"identification dev 10/12 : {reference} laissé tel quel — {raison}")
                continue
            je = M.ecrire_sans_piece(cle, COMPTE, motif, origine=ORIGINE)
            print(f"identification dev 10/12 : {reference} → {je.name}")
        except Exception:
            frappe.log_error(title=f"Patch identification dev 10/12 : {reference}",
                             message=frappe.get_traceback())

    # Le cumul des frais de decembre, avec le correctif Aramex et les millimes rattrapes. Le
    # reglage « Comptabiliser les frais bancaires » est respecte ; le robot le referait de toute
    # facon a son prochain passage.
    try:
        from bank_retenue_sync.bank import registry
        from bank_retenue_sync.expenses import fees

        print("identification dev 10/12 : frais de décembre —",
              fees.sync_ecriture_mensuelle(registry.registry_as_movements(), DECEMBRE))
    except Exception:
        frappe.log_error(title="Patch identification dev 10/12 : frais de décembre",
                         message=frappe.get_traceback())
    try:
        C.run(persist=True)
    except Exception:
        frappe.log_error(title="Patch identification dev 10/12 : reclassement",
                         message=frappe.get_traceback())
