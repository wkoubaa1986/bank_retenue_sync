"""Ordres de paiement : l'attente entre l'ecriture anticipee et le virement reel.

Les salaires et le loyer sont comptabilises AVANT que la banque ne bouge (2 jours avant la fin du
mois, le 15 tous les deux mois). L'ecriture seule ne prouve donc rien : elle dit ce qu'on doit
payer, pas ce qui est parti. Un ordre de paiement porte cette attente, et le rapprochement
bancaire la solde.

Trois issues, jamais silencieuses :
  - `Vire`      : un debit du bon montant est apparu dans la fenetre attendue ;
  - `Ecart`     : un debit plausible est apparu, mais d'un montant different -> a examiner ;
  - `En attente`: rien n'est parti. Passe la date prevue, c'est une alerte.

UN MOUVEMENT NE CONFIRME QU'UN SEUL ORDRE. Les trois salaires tombent le meme jour, sur le meme
compte, avec des libelles identiques ('VIR TN AUTRE BQ') : sans consommation exclusive, un seul
debit de 1700 pourrait solder les trois.
"""
from __future__ import annotations

from datetime import timedelta

import frappe
from frappe.utils import flt, getdate

DOCTYPE = "BRS Ordre de Paiement"

STATUT_ATTENTE = "En attente"
STATUT_VIRE = "Vire"
STATUT_ECART = "Ecart"

# Fenetre autour de la date prevue : l'ecriture est anticipee de quelques jours, et la banque
# peut executer le virement avec un decalage.
FENETRE_JOURS = 7
# Au-dela, deux montants ne designent plus la meme operation.
TOLERANCE_MONTANT = 0.005


def creer_ordre(libelle, montant, date_prevue, journal_entry=None, type_depense=None,
                beneficiaire=None, compte_banque=None, source_regle=None, periode=None,
                insert: bool = True):
    """Cree l'ordre attache a une ecriture anticipee. Idempotent sur (source_regle, periode)."""
    if source_regle and periode and frappe.db.exists(
            DOCTYPE, {"source_regle": source_regle, "periode": periode,
                      "statut": ["!=", "Annule"]}):
        return None
    doc = frappe.new_doc(DOCTYPE)
    doc.update({
        "libelle": libelle, "montant": flt(montant, 3), "date_prevue": date_prevue,
        "journal_entry": journal_entry, "type_depense": type_depense,
        "beneficiaire": beneficiaire, "compte_banque": compte_banque,
        "source_regle": source_regle, "periode": periode, "statut": STATUT_ATTENTE,
    })
    if insert:
        doc.insert(ignore_permissions=True)
    return doc


def ordres_en_attente(date_max=None) -> list:
    filters = {"statut": STATUT_ATTENTE}
    if date_max:
        filters["date_prevue"] = ["<=", getdate(date_max)]
    return frappe.db.get_all(
        DOCTYPE, filters=filters, limit_page_length=0, order_by="date_prevue asc",
        fields=["name", "libelle", "montant", "date_prevue", "compte_banque", "source_regle",
                "journal_entry", "periode", "type_depense", "beneficiaire"])


def _date_prevue(ordre):
    """Sans échéance, une traite n’a pas de fenêtre. getdate(None) donnerait aujourd’hui."""
    if ordre.get("type_depense") == "Traite bancaire" and not ordre.get("date_prevue"):
        return None
    return getdate(ordre.get("date_prevue"))


def _montant_et_banque_traite(ordre, mouvement):
    """Au millime, sur le compte de l’ordre (Zitouna pour les anciens ordres)."""
    from bank_retenue_sync.expenses import reglement

    return (flt(mouvement["debit"], 3) == flt(ordre.get("montant"), 3)
            and bool(reglement.compte_debit_traite(ordre, mouvement)))


def _debit_compatible(ordre, mouvement):
    """Un lien explicite réserve le débit à sa traite. Le registre ordinaire n’en porte pas."""
    from bank_retenue_sync.bank import registry
    from bank_retenue_sync.expenses import reglement

    cible = mouvement.get("ordre_traite")
    if ordre.get("type_depense") != "Traite bancaire":
        return (not cible and mouvement.get("banque") in (None, "", registry.BANQUE_DEFAUT)
                and mouvement.get("compte_banque") in (None, "", reglement.BANK_ACCOUNT))
    return bool((not cible or cible == ordre.get("name")) and ordre.get("journal_entry")
                and _montant_et_banque_traite(ordre, mouvement))


def ordre_en_attente_pour(m: dict, ordres: list = None, fenetre: int = FENETRE_JOURS):
    """L'ordre « En attente » que ce debit viendra confirmer, ou None.

    Meme critere que `confirmer_par_banque` (montant exact, date dans la fenetre autour de la
    date prevue) : c'est ce qui permet au moteur des depenses recurrentes de LAISSER ce mouvement
    a la confirmation des ordres au lieu de le comptabiliser une seconde fois.

    ⚠️ Pourquoi : le 01/10/2026, trois salaires de septembre debites par la banque le 1er
    octobre ont ete comptabilises deux fois. Le moteur nomme l'ecriture d'apres la date du
    mouvement (« Salaire X 10-2026 »), ne retrouve donc pas l'ecriture anticipee « 09-2026 »,
    et cree une ecriture d'octobre ; une seconde plus tard la confirmation rattache le meme
    virement a l'ordre de septembre. Les virements du 30/09 (Sadok, Akram), eux, portaient le
    bon mois et avaient ete reconnus. `ordres` est injectable (tests) ; sans lui, lecture en base.
    """
    debit = flt((m or {}).get("debit"), 3)
    if not debit or not (m or {}).get("date"):
        return None
    jour = getdate(m["date"])
    for o in (ordres if ordres is not None else ordres_en_attente()):
        if abs(flt(o.get("montant"), 3) - debit) > TOLERANCE_MONTANT:
            continue
        prevue = _date_prevue(o)
        if prevue and abs((jour - prevue).days) <= fenetre and _debit_compatible(o, m):
            return o
    return None


def _confirmer_traite(ordre, mouvement, valeurs, detail):
    """Transfert et confirmation en une transaction, même si deux passages se croisent."""
    from bank_retenue_sync.expenses import reglement

    actuel = frappe.get_doc(DOCTYPE, ordre.name, for_update=True)
    if actuel.statut != STATUT_ATTENTE:
        return False
    frappe.db.savepoint("traite_fournisseur")
    try:
        if (actuel.journal_entry != ordre.journal_entry or actuel.date_prevue != ordre.date_prevue
                or actuel.type_depense != ordre.type_depense or actuel.compte_banque != ordre.compte_banque
                or not _debit_compatible(actuel, mouvement)):
            raise ValueError("Ordre modifié pendant le rapprochement.")
        je = reglement.regler_traite(actuel, mouvement)
        frappe.db.set_value(DOCTYPE, ordre.name, dict(valeurs, journal_entry=je))
        detail.update(je=je, je_anticipee=ordre.journal_entry)
    except Exception as exc:
        frappe.db.rollback(save_point="traite_fournisseur")
        detail.update(statut=STATUT_ATTENTE, erreur_reglement=str(exc)[:160])
    return True


def _choisir_debit(ordre, debits, consommes, fenetre):
    """Retourne le débit disponible le plus proche de l’échéance ou le motif d’attente."""
    from bank_retenue_sync.bank import registry

    prevue = _date_prevue(ordre)
    if not prevue:
        return None, "échéance absente de l’ordre"
    debut, fin = prevue - timedelta(days=fenetre), prevue + timedelta(days=fenetre)
    candidats = [
        m for m in debits
        if debut <= getdate(m["date"]) <= fin
        and abs(flt(m["debit"], 3) - flt(ordre.montant, 3)) <= TOLERANCE_MONTANT
    ]
    compatibles = [m for m in candidats if _debit_compatible(ordre, m)]
    libres = [m for m in compatibles if registry.movement_key(m, m.get("banque")) not in consommes]
    if libres:
        return min(libres, key=lambda m: abs((getdate(m["date"]) - prevue).days)), None
    if ordre.type_depense != "Traite bancaire":
        return None, "aucun debit du montant attendu dans la fenetre"
    if compatibles:
        return None, "débit déjà consommé par un autre ordre"
    if not any(_montant_et_banque_traite(ordre, m) for m in candidats):
        return None, "aucun débit identifié pour cette traite sur sa banque"
    if not ordre.journal_entry:
        return None, "écriture de la traite absente de l’ordre"
    return None, "débit réservé à un autre ordre"


def confirmer_par_banque(movements: list, fenetre: int = FENETRE_JOURS,
                         regler_ecritures: bool = True) -> dict:
    """Confronte les ordres en attente aux debits du releve.

    `movements` : mouvements au format dict nu (registre ou export).

    `regler_ecritures=True` : quand un ordre passe a « Vire », son ecriture ANTICIPEE — posee sur
    le compte d'attente — est annulee, supprimee, et recreee sur la BANQUE avec la reference du
    virement, a date de comptabilisation inchangee. Meme cycle que les factures Aramex et les
    notes d'honoraire (cf. expenses/reglement.py), a une difference pres qui le rend plus sur :
    ici le rapprochement est deja fait (l'ordre porte le lien vers l'ecriture ET vers le
    mouvement), la ou `reglement` doit le retrouver par le seul montant.
    Pour une traite, le montant exact et la date sur sa banque suffisent, sauf si le
    débit est déjà consommé ou explicitement réservé à un autre ordre.
    Un transfert distinct préserve les factures et les autres échéances d'une dépense.
    Le passer a False rend a cette fonction son ancien contrat : ne toucher qu'aux statuts.
    """
    from bank_retenue_sync.bank import registry
    from bank_retenue_sync.expenses import reglement

    debits = [m for m in (movements or []) if flt(m.get("debit"), 3) and m.get("date")]
    ordres = ordres_en_attente()
    out = {"vires": 0, "ecarts": 0, "en_attente": 0, "detail": []}
    # Au passage suivant, un débit déjà confirmé ne doit pas solder un second ordre.
    consommes = set()
    if ordres and debits:
        consommes.update(frappe.db.get_all(
            DOCTYPE, filters={"statut": STATUT_VIRE, "mouvement": ["is", "set"]},
            pluck="mouvement", limit_page_length=0))

    for o in ordres:
        m, raison = _choisir_debit(o, debits, consommes, fenetre)
        if m:
            cle = registry.movement_key(m, m.get("banque"))
            consommes.add(cle)
            valeurs = {
                "statut": STATUT_VIRE,
                "mouvement": cle if frappe.db.exists("BRS Bank Movement", cle) else None,
                "date_virement": m["date"], "montant_virement": flt(m["debit"], 3), "ecart": 0,
            }
            detail = {"ordre": o.name, "statut": STATUT_VIRE,
                      "libelle": o.libelle, "date": str(m["date"])}
            if regler_ecritures and o.type_depense == "Traite bancaire":
                if _confirmer_traite(o, m, valeurs, detail):
                    out["vires" if detail["statut"] == STATUT_VIRE else "en_attente"] += 1
                    out["detail"].append(detail)
                continue
            frappe.db.set_value(DOCTYPE, o.name, valeurs)
            out["vires"] += 1
            if regler_ecritures and o.journal_entry and frappe.db.exists(
                    "Journal Entry", o.journal_entry):
                try:
                    res = reglement.regler(
                        {"name": o.journal_entry, "montant": flt(o.montant, 3)}, m,
                        insert=True, cle="calendrier")
                    detail["je"] = res.get("je")
                    detail["je_anticipee"] = res.get("je_ancienne")
                    frappe.db.set_value(DOCTYPE, o.name, "journal_entry", res.get("je"))
                except Exception as e:
                    # Le statut « Vire » est acquis : l'argent est bien parti. Un echec de
                    # recreation ne doit pas le remettre en cause, mais il doit se voir.
                    detail["erreur_reglement"] = str(e)[:160]
            out["detail"].append(detail)
            continue

        out["en_attente"] += 1
        out["detail"].append({"ordre": o.name, "statut": STATUT_ATTENTE, "libelle": o.libelle,
                              "date_prevue": str(o.date_prevue or ""), "raison": raison})
    return out


def alertes(jour=None) -> list:
    """Ordres dont la date prevue est passee sans confirmation bancaire."""
    jour = getdate(jour or frappe.utils.nowdate())
    return [o for o in ordres_en_attente(date_max=jour - timedelta(days=FENETRE_JOURS))]
