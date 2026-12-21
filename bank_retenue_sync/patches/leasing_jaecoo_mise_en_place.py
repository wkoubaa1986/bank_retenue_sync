"""Leasing Jaecoo LD2635200082 : mise en place du 18/12/2026, contrat declare, et cheque FM WATER PLUS
de la remise 90029256 (demande utilisateur du 21/12/2026).

CE QUE LA BANQUE A FAIT LE 18/12/2026 — sept lignes, restees « Orphelin » / « À vérifier » :
    credit  70 000,000  DEBLOCAGE HAMECH JEDYA IJARA HJLD2635200082   (l'acompte du 09/12 rendu)
    debit   58 823,529  PAIEMENT PRINCIPAL    } premier loyer : 70 000,000 TTC
    debit   11 176,471  TVA                   }
    debit      371,298  PRIME TAKAFUL
    debit        1,000  DROIT DE TIMBRE
    debit      300,000  FRAIS ETUDE ET MONTAGE
    debit       57,000  TVA (des frais)

Rien de cela n'est automatique : un premier loyer ne ressemble a aucune echeance, et le contrat
n'etait pas declare. En mai 2026 (Changan LD2613900139, Cenntro LD2614000071) l'utilisateur les a
saisis a la main ; ce patch reprend ses ecritures :
  1. le deblocage, au compte du blocage et de l'acompte (ACC-JV-2026-00415) ;
  2. le premier loyer : le principal a « Amortissement Cumulé » — il sera etale chaque mois par la
     dotation du contrat —, la TVA, takaful + timbre en charges vehicules (ACC-JV-2026-00419), et
     les frais d'etude en frais bancaires (ACC-JV-2026-00410). UNE SEULE ecriture : frais et loyer
     sont tombes le MEME jour sous la MEME reference, l'identification bancaire les rapproche donc
     comme un seul groupe (`classify.apparier_echeances`), qu'une seule piece doit solder ;
  3. le contrat dans les reglages, pour que le loyer de janvier se comptabilise seul. Dotation
     mensuelle = principal du premier loyer / duree (Changan 16 806,723 / 60 = 280,112 ; Cenntro
     4 201,681 / 60 = 70,028). Le contrat n'est declare qu'UNE FOIS la mise en place soldee : sinon
     `process_leasings` prendrait le premier loyer pour une echeance ordinaire.

Le cheque : le nom ACC-PAY-2026-09024 avait resservi (cf. `pending.nom_repris`), le cheque 4001112 de
FM WATER PLUS (1 700,500) etait sorti du portefeuille et le brouillon ENC-21-12-2026-00001 restait
bloque « Sans pièce ». Le correctif livre avec ce patch le remet en portefeuille ; ici on relance le
recalcul du brouillon, qui y inscrit le cheque. Le brouillon reste A VALIDER par une personne.

Sans risque s'il passe apres coup : un mouvement qui a deja sa piece (saisie a la main entre-temps,
mis a l'ecart) est laisse tel quel, un contrat deja declare aussi. Une etape qui echoue se
journalise sans bloquer la migration.
"""
from __future__ import annotations

import frappe
from frappe.utils import flt, getdate

REFERENCE = "LD2635200082"
JOUR = "2026-12-18"
DEBLOCAGE = ("FT263522PCZL", JOUR, "Credit", 70000.0)
ORIGINE = "passée par patch à la demande de Wassim le 21/12/2026"

COMPTE_AMORTISSEMENT = "Amortissement Cumulé - A&S"
COMPTE_TVA = "TVA 19% - A&S"
COMPTE_CHARGE = "Charges remboursement véhicules - A&S"
COMPTE_FRAIS = "Frais bancaire - A&S"

#: Les six debits du groupe, tels qu'au releve : regle -> montants attendus.
ATTENDU = {
    "pret_principal": [58823.529],
    "tva_bancaire": [11176.471, 57.0],
    "pret_assurance": [371.298],
    "droit_timbre": [1.0],
    "frais_dossier": [300.0],
}
#: Duree du contrat en mois : celle des deux leasings de mai 2026.
DUREE_MOIS = 60
CONTRAT = {
    "cle": "leasing_jaecoo", "libelle": "Leasing Jaecoo", "type": "Leasing",
    "reference_bancaire": REFERENCE, "tolerance": 0.01,
    "compte_tva": COMPTE_TVA, "compte_charge": COMPTE_CHARGE,
    "compte_amortissement": COMPTE_AMORTISSEMENT,
    "mode_paiement": "Virement",
    "template_reference": "Echeance Leasing Jaecoo {mm}-{yyyy}", "actif": 1,
}
BROUILLON_CHEQUE = "ENC-21-12-2026-00001"


def dotation_mensuelle(principal: float, duree_mois: int) -> float:
    """Le premier loyer hors taxe, etale sur la duree du contrat. Pur."""
    return round(flt(principal) / int(duree_mois), 3) if int(duree_mois or 0) > 0 else 0.0


def lignes_premier_loyer(par_regle: dict, banque: str, centre: str | None) -> list:
    """Les lignes de l'ecriture de mise en place, d'apres les debits du releve. Pur.

    `par_regle` : {cle de regle -> [montants]}. La TVA des frais d'etude est celle qui vaut 19 % des
    frais ; le reste de la TVA est celle du loyer. La banque est creditee LIGNE A LIGNE, comme dans
    les saisies de mai et comme au releve."""
    principal = round(sum(par_regle.get("pret_principal") or []), 3)
    charges = round(sum((par_regle.get("pret_assurance") or []) + (par_regle.get("droit_timbre") or [])
                        + (par_regle.get("pret_profit") or [])), 3)
    frais = round(sum(par_regle.get("frais_dossier") or []), 3)
    tvas = [round(flt(v), 3) for v in (par_regle.get("tva_bancaire") or [])]
    tva_frais = next((v for v in tvas if frais and abs(v - round(frais * 0.19, 3)) < 0.002), 0.0)
    tva_loyer = round(sum(tvas) - tva_frais, 3)
    lignes = [{"account": banque, "credit": round(flt(v), 3)}
              for cle in ("droit_timbre", "pret_assurance", "pret_profit", "tva_bancaire", "pret_principal",
                          "frais_dossier")
              for v in (par_regle.get(cle) or [])]
    lignes += [
        {"account": COMPTE_TVA, "debit": tva_loyer, "cost_center": centre},
        {"account": COMPTE_CHARGE, "debit": charges, "cost_center": centre},
        {"account": COMPTE_AMORTISSEMENT, "debit": principal},
        {"account": COMPTE_TVA, "debit": tva_frais, "cost_center": centre},
        {"account": COMPTE_FRAIS, "debit": frais, "cost_center": centre},
    ]
    return [l for l in lignes if flt(l.get("debit")) or flt(l.get("credit"))]


def _groupe() -> list:
    """Les debits du registre pour ce contrat, ce jour-la."""
    from bank_retenue_sync.bank import registry

    return frappe.get_all(
        registry.DOCTYPE, filters={"reference": REFERENCE, "date": getdate(JOUR), "debit": [">", 0]},
        fields=["name", "debit", "regle", "statut", "document_name", "lien_manuel", "ignore_manuel", "banque"])


def _conforme(groupe: list) -> bool:
    """Le groupe est exactement celui qu'on a lu : memes regles, memes montants."""
    vu: dict = {}
    for m in groupe:
        vu.setdefault(m.regle, []).append(round(flt(m.debit), 3))
    return ({k: sorted(v) for k, v in vu.items()} == {k: sorted(v) for k, v in ATTENDU.items()})


def _deblocage() -> None:
    from bank_retenue_sync.api import mouvements as M
    from bank_retenue_sync.patches.identification_dev_2026_12_10 import deja_fait, mouvement

    reference = DEBLOCAGE[0]
    cle = mouvement(*DEBLOCAGE)
    if not cle:
        print(f"leasing Jaecoo : déblocage {reference} introuvable au registre, rien fait")
        return
    raison = deja_fait(cle, reference)
    if raison:
        print(f"leasing Jaecoo : déblocage {reference} laissé tel quel — {raison}")
        return
    je = M.ecrire_sans_piece(cle, COMPTE_AMORTISSEMENT,
                             f"Déblocage Hamech Jedya : acompte du leasing Jaecoo {REFERENCE} rendu avant le premier loyer",
                             origine=ORIGINE)
    print(f"leasing Jaecoo : déblocage {reference} → {je.name}")


def _premier_loyer() -> bool:
    """Cree l'ecriture de mise en place. -> True si le groupe est solde (par elle ou deja avant)."""
    from bank_retenue_sync.api import mouvements as M
    from bank_retenue_sync.encaissement.pending import COMPANY
    from bank_retenue_sync.expenses import journal as J
    from bank_retenue_sync.facturation.reglement import compte_de_la_banque

    groupe = _groupe()
    if not groupe:
        print("leasing Jaecoo : premier loyer introuvable au registre, rien fait")
        return False
    if all(m.document_name and m.statut not in M.STATUTS_SANS_PIECE for m in groupe):
        print(f"leasing Jaecoo : premier loyer déjà comptabilisé ({groupe[0].document_name})")
        return True
    if not _conforme(groupe):
        print("leasing Jaecoo : les lignes du 18/12 ne sont plus celles lues le 21/12, rien fait")
        return False
    if any(m.document_name or m.lien_manuel or m.ignore_manuel or m.statut not in M.STATUTS_SANS_PIECE
           for m in groupe):
        print("leasing Jaecoo : une partie du premier loyer a déjà été traitée à la main, rien fait")
        return False
    banque = compte_de_la_banque(groupe[0].banque)
    # Une ecriture qui cite le contrat ET sort de l'argent de la banque autour du 18/12 : saisie a la
    # main entre-temps. Celle du deblocage le cite aussi (« HJLD… ») mais fait ENTRER l'argent.
    deja = frappe.db.sql(
        """select je.name from `tabJournal Entry` je
           join `tabJournal Entry Account` l on l.parent = je.name
           where je.docstatus = 1 and je.posting_date between %s and %s
             and (ifnull(je.user_remark, '') like %s or ifnull(je.cheque_no, '') like %s)
             and l.account = %s and l.credit > 0 limit 1""",
        (frappe.utils.add_days(JOUR, -4), frappe.utils.add_days(JOUR, 4), f"%{REFERENCE}%", f"%{REFERENCE}%",
         banque))
    if deja:
        print(f"leasing Jaecoo : une écriture cite déjà {REFERENCE} autour du 18/12 ({deja[0][0]}), rien fait")
        return False

    par_regle: dict = {}
    for m in groupe:
        par_regle.setdefault(m.regle, []).append(round(flt(m.debit), 3))
    centre = frappe.get_cached_value("Company", COMPANY, "cost_center")
    total = round(sum(flt(m.debit, 3) for m in groupe), 3)
    remarque = (f"{REFERENCE}\nLeasing Jaecoo — mise en place du contrat : premier loyer "
                f"(principal + TVA, payé avec l'acompte rendu le même jour), Takaful, timbre, frais d'étude et "
                f"de montage et leur TVA — {total} prélevés le {frappe.utils.formatdate(JOUR)} "
                f"({ORIGINE}).")
    je = J.build_journal_entry(COMPANY, getdate(JOUR), lignes_premier_loyer(par_regle, banque, centre),
                               remark=remarque, cheque_no="Echeance Leasing Jaecoo 12-2026",
                               cheque_date=getdate(JOUR), mode_of_payment="Virement")
    je.flags.ignore_permissions = True
    je.insert()
    je.submit()
    print(f"leasing Jaecoo : premier loyer → {je.name} ({total})")
    return True


def _contrat() -> None:
    """Declare le contrat dans les reglages (une seule fois)."""
    from bank_retenue_sync.expenses import contrats as K
    from bank_retenue_sync.facturation.reglement import compte_de_la_banque

    doc = frappe.get_doc(K.SETTINGS)
    for row in doc.get(K.TABLE_FIELD) or []:
        if row.cle == CONTRAT["cle"] or (row.reference_bancaire or "").strip().upper() == REFERENCE:
            print(f"leasing Jaecoo : contrat déjà déclaré ({row.cle})")
            return
    principal = ATTENDU["pret_principal"][0]
    dotation = dotation_mensuelle(principal, DUREE_MOIS)
    doc.append(K.TABLE_FIELD, dict(
        CONTRAT, compte_banque=compte_de_la_banque("Zitouna"), montant_amortissement=dotation,
        notes=(f"Premier loyer du 18/12/2026 : principal {principal} au débit d'« Amortissement Cumulé », "
               f"étalé sur {DUREE_MOIS} mois (dotation {dotation}). Durée à confirmer par l'utilisateur.")))
    doc.flags.ignore_permissions = True
    doc.save()
    print(f"leasing Jaecoo : contrat déclaré, dotation mensuelle {dotation}")


def _cheque_fm_water_plus() -> None:
    """Le brouillon de la remise 90029256 : le cheque 4001112 y entre par le recalcul des ecarts."""
    from bank_retenue_sync.encaissement import ecarts

    if frappe.db.get_value("Encaissement Paiement", BROUILLON_CHEQUE, "docstatus") != 0:
        print(f"remise 90029256 : {BROUILLON_CHEQUE} n'est plus un brouillon, rien fait")
        return
    if not frappe.db.exists(ecarts.DOCTYPE, {"encaissement": BROUILLON_CHEQUE, "statut": "À traiter",
                                             "type_ecart": "Sans pièce"}):
        print(f"remise 90029256 : plus d'écart « Sans pièce » sur {BROUILLON_CHEQUE}, rien fait")
        return
    print(f"remise 90029256 : recalcul de {BROUILLON_CHEQUE} —", ecarts.recalculer(BROUILLON_CHEQUE))


def _etape(titre: str, etape):
    """Joue une etape ; si elle echoue, elle seule est defaite (point de reprise) et journalisee."""
    point = "leasing_jaecoo"
    frappe.db.savepoint(point)
    try:
        return etape()
    except Exception:
        frappe.db.rollback(save_point=point)
        frappe.log_error(title=f"Patch leasing Jaecoo : {titre}", message=frappe.get_traceback())
        print(f"leasing Jaecoo : étape « {titre} » en échec, voir le journal des erreurs")
        return None


def execute():
    from bank_retenue_sync.bank import classify as C

    _etape("déblocage", _deblocage)
    if _etape("premier loyer", _premier_loyer):
        _etape("contrat", _contrat)
    else:
        print("leasing Jaecoo : contrat NON déclaré tant que le premier loyer n'est pas comptabilisé")
    _etape("chèque FM WATER PLUS", _cheque_fm_water_plus)
    try:
        C.run(persist=True)
    except Exception:
        frappe.log_error(title="Patch leasing Jaecoo : reclassement", message=frappe.get_traceback())
