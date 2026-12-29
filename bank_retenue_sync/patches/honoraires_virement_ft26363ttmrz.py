"""Virement du comptable du 29/12/2026 (FT26363TTMRZ, 217,580) : le faire reconnaître (demande de Wassim, 30/12/2026).

La note d'honoraires de novembre (`ACC-JV-2026-01261`, 239,000 TTC) attend son virement. Le comptable a été payé
217,580 : la note moins trois retenues de 7,140 (celles d'octobre, de novembre et de décembre, soit 21,420). Le
rapprochement ne cherche qu'un virement du montant exact tant que la règle « Honoraires » des retenues récurrentes
est décochée — elle l'est depuis sa pose (patch `retenues_recurrentes_loyer_honoraires`).

Ce patch fait trois choses, et rien d'autre :
  1. il coche « Actif » sur la règle « Honoraires » (le loyer reste décoché) ;
  2. il règle la note sur ce virement, par la même étape que la vérification bancaire
     (`expenses.reglement.process_reglements`, cycle « honoraire » seulement) :
         banque 217,580 + retenue à déclarer 21,420, charge 201,000 et TVA 38,000 inchangées ;
  3. il reclasse les mouvements du 29/12/2026, pour que le virement apparaisse « Identifié ».
Aucun certificat n'est déclaré : la file TEJ reste un geste de l'utilisateur.

Gardes : état différent de celui lu en prod le 30/12/2026 → rien n'est écrit, le motif est affiché. Une erreur en
cours de route annule tout (point de reprise SQL), règle comprise, et part dans le journal des erreurs.
Rejouable : `bench --site <site> execute bank_retenue_sync.patches.honoraires_virement_ft26363ttmrz.execute`.
"""
import frappe
from frappe.utils import flt

REGLAGES, TABLE, CHAMP = "Bank Retenue Sync Settings", "BRS Retenue Recurrente", "retenues_recurrentes"
NOTE = "ACC-JV-2026-01261"
MOUVEMENT = "170846a2264de14205c9"
REFERENCE = "FT26363TTMRZ"
JOUR = "2026-12-29"
TOTAL, VIRE, RETENUE = 239.000, 217.580, 21.420
TITRE = "Virement du comptable FT26363TTMRZ"


class EtatDifferent(Exception):
    pass


def _exiger(condition, raison):
    if not condition:
        raise EtatDifferent(raison)


def _regle():
    lignes = frappe.get_all(TABLE, filters={"parenttype": REGLAGES, "parentfield": CHAMP, "nature": "Honoraires"},
                            fields=["name", "actif", "motif_virement", "identifiant", "taux", "arrieres_depuis"])
    _exiger(len(lignes) == 1, "règle « Honoraires » absente ou en double")
    r = lignes[0]
    _exiger(r.motif_virement == "NIZAR BELGUITH" and r.identifiant == "1144181A" and flt(r.taux) == 3
            and str(r.arrieres_depuis) == "2026-10-01", "la règle « Honoraires » a été modifiée")
    return r


def _mouvement():
    m = frappe.db.get_value("BRS Bank Movement", MOUVEMENT,
                            ["reference", "debit", "date", "statut", "document_name"], as_dict=True)
    _exiger(m and m.reference == REFERENCE and flt(m.debit, 3) == VIRE and str(m.date) == JOUR,
            "le virement du 29/12/2026 n'est pas dans le registre")
    return m


def _note_en_attente():
    from bank_retenue_sync.expenses import reglement

    compte = reglement.cycle("honoraire")["compte"]
    je = frappe.db.get_value("Journal Entry", NOTE, ["docstatus", "posting_date", "total_debit"], as_dict=True)
    _exiger(je and je.docstatus == 1 and str(je.posting_date) == "2026-12-22" and flt(je.total_debit, 3) == TOTAL,
            f"la note {NOTE} n'est plus la note validée de 239,000")
    attente = frappe.get_all("Journal Entry Account", filters={"parent": NOTE, "account": compte}, pluck="credit")
    _exiger([flt(c, 3) for c in attente] == [TOTAL], f"la note {NOTE} n'attend plus 239,000 sur son compte d'attente")


def _regler():
    from bank_retenue_sync.bank import classify, registry
    from bank_retenue_sync.expenses import reglement
    from bank_retenue_sync.orchestrator import _movements_geres

    regle = _regle()
    mouvement = _mouvement()
    if mouvement.document_name and not frappe.db.exists("Journal Entry", NOTE):
        return "déjà fait : le virement est rattaché à %s" % mouvement.document_name
    _exiger(not mouvement.document_name, "le virement est déjà rattaché à %s" % mouvement.document_name)
    _note_en_attente()

    if not regle.actif:
        # La ligne seule : enregistrer les Réglages (Single) réécrirait tous leurs autres champs.
        frappe.db.set_value(TABLE, regle.name, "actif", 1)
    resultats = reglement.process_reglements(_movements_geres(registry.registry_as_movements()),
                                             insert=True, only="honoraire")
    faits = [r for r in resultats if r.get("status") == "regle"]
    erreurs = [r for r in resultats if r.get("status") == "error"]
    if erreurs or len(faits) != 1 or faits[0].get("je_ancienne") != NOTE \
            or flt(faits[0].get("montant"), 3) != VIRE or faits[0].get("reference") != REFERENCE:
        raise ValueError("Règlement inattendu : %s" % frappe.as_json(resultats)[:900])
    nouvelle = frappe.get_doc("Journal Entry", faits[0]["je"])
    credits = sorted(flt(a.credit, 3) for a in nouvelle.accounts if a.credit)
    debits = sorted(flt(a.debit, 3) for a in nouvelle.accounts if a.debit)
    if nouvelle.docstatus != 1 or str(nouvelle.posting_date) != "2026-12-22" \
            or credits != [RETENUE, VIRE] or flt(sum(debits), 3) != TOTAL or frappe.db.exists("Journal Entry", NOTE):
        raise ValueError("Écriture de règlement inattendue : %s crédits %s débits %s" % (nouvelle.name, credits, debits))

    classify.run(date_from=JOUR, date_to=JOUR, persist=True)
    apres = frappe.db.get_value("BRS Bank Movement", MOUVEMENT, ["statut", "document_name"], as_dict=True)
    if apres.document_name != nouvelle.name:
        raise ValueError("Le virement n'est pas rattaché à %s après le classement (%s, %s)."
                         % (nouvelle.name, apres.statut, apres.document_name))
    return "réglé par %s : banque 217,580 + retenue 21,420 ; virement « %s »" % (nouvelle.name, apres.statut)


def execute():
    frappe.db.savepoint("honoraires_ft26363ttmrz")
    try:
        print(f"{TITRE} — {_regler()}")
    except EtatDifferent as exc:
        frappe.db.rollback(save_point="honoraires_ft26363ttmrz")
        print(f"{TITRE} — rien fait : {exc}")
    except Exception:
        frappe.db.rollback(save_point="honoraires_ft26363ttmrz")
        trace = frappe.get_traceback()
        print(f"{TITRE} — NON appliqué, rien n'a été écrit (voir le journal des erreurs).")
        frappe.log_error(title=f"{TITRE} : NON appliqué", message=trace)
