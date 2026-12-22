"""Cartes carburant TotalEnergies — la vérification mensuelle du compte « Carte Total » (22/12/2026).

Demande de Wassim : « ce qui reste en carte se balance après la facture » — puis « oui, et la correction de la
vérification ».

Le compte « Carte Total - A&S » reçoit les recharges (débit) et la facture mensuelle de Total les en sort (crédit) :
cette facture est la liste des pleins du mois. Une fois la facture du mois M passée, le compte doit donc valoir ce
qui reste RÉELLEMENT sur les cartes à la fin de M, plus les recharges déjà comptabilisées que Total n'avait pas
encore créditées :

    écart = compte à la fin du mois − soldes des cartes à la fin du mois − recharges en route

Un écart dit qu'une recharge a été oubliée ou comptée en charge, ou qu'un plein n'est pas facturé. La vérification
se fait une fois par mois, à l'arrivée de la facture, et la correction est UN geste humain (gestionnaires) : une
écriture de régularisation datée du dernier jour du mois, contre le compte de charge du carburant.

D'où viennent les chiffres :
  - le compte : le grand livre, jusqu'au dernier jour du mois ;
  - les cartes : le relevé du robot le plus proche de minuit (celui du 1er au matin, sinon celui du dernier jour) ;
    sans relevé à cette date, pas de verdict et pas de correction possible ;
  - en route : les virements comptabilisés dont la recharge n'était pas créditée (`rechargee_le` de la recharge).

Les règles (fonctions pures, en haut) se testent sans site.
"""
from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta

import frappe

from bank_retenue_sync.carburant import total as T

TOLERANCE = 1.0                 # DT : en dessous, le compte est « juste » (timbre de la facture, arrondis)
SEUIL_ALERTE = 20.0             # DT : au-dessus, les gestionnaires sont prévenus
HEURE_BORNE = 8                 # le relevé de 6 h 50 du 1er dit le solde de fin de mois
PREFIXE_REGULARISATION = "Régularisation Carte Total "
MOIS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre",
        "décembre")


# ---------------------------------------------------------------------------
# Règles pures
# ---------------------------------------------------------------------------

def mois_precedent(jour: date) -> str:
    """Le dernier mois fini : '2026-11' pour le 22/12/2026."""
    premier = jour.replace(day=1) - timedelta(days=1)
    return "%04d-%02d" % (premier.year, premier.month)


def bornes(periode: str) -> tuple[date, datetime]:
    """'2026-12' -> (31/12/2026, 01/01/2027 08:00) : le dernier jour, et l'heure jusqu'où un relevé dit la fin du mois."""
    annee, mois = int(periode[:4]), int(periode[5:7])
    fin = date(annee, mois, calendar.monthrange(annee, mois)[1])
    lendemain = fin + timedelta(days=1)
    return fin, datetime(lendemain.year, lendemain.month, lendemain.day, HEURE_BORNE)


def nom_du_mois(periode: str) -> str:
    return "%s %s" % (MOIS[int(periode[5:7]) - 1], periode[:4])


def cheque_facture(periode: str) -> str:
    """La référence de l'écriture de la facture mensuelle (`orchestrator`) : « Facture Total 11-2026 »."""
    return "Facture Total %s-%s" % (periode[5:7], periode[:4])


def solde_de_fin(releves: list, fin: date, borne: datetime, utilisable: bool) -> dict | None:
    """Le solde d'UNE carte à la fin du mois : son dernier relevé lu avant la borne. Pour une carte utilisable, ce
    relevé doit dater du dernier jour du mois (ou du 1er au matin) : plus ancien, on ne sait pas. Une carte
    bloquée ne bouge plus : son dernier relevé suffit."""
    avant = [(T._quand(r.get("lu_le")), r) for r in releves or []]
    avant = [(q, r) for q, r in avant if q and q <= borne]
    if not avant:
        return None
    quand, r = max(avant, key=lambda x: x[0])
    if utilisable and quand.date() < fin:
        return None
    return {"solde": round(T._nombre(r.get("solde")), 3), "lu_le": quand}


def creditee(recharge: dict, borne: datetime) -> bool:
    """La recharge était-elle sur la carte à la borne ? `rechargee_le` vide sur une recharge « Rechargée » = elle
    l'était déjà quand le robot l'a vue pour la première fois."""
    if not str(recharge.get("etat") or "").lower().startswith("recharg"):
        return False
    quand = T._quand(recharge.get("rechargee_le"))
    return quand is None or quand <= borne


def en_route(virements: list, recharges: list, fin: date, borne: datetime) -> list:
    """Les recharges par virement DÉJÀ dans le compte à la fin du mois (écriture datée au plus tard de `fin`) que
    Total n'avait pas encore créditées. `virements` : [{demande, piece, date_piece}] ; -> [{demande, carte, montant}]."""
    out = []
    for v in virements or []:
        jour = v.get("date_piece")
        if not v.get("piece") or not jour or jour > fin:
            continue
        for r in recharges or []:
            if str(r.get("demande")) != str(v.get("demande")) or T.echec(r.get("etat")) or T.echec(r.get("etat_demande")):
                continue
            if not creditee(r, borne):
                out.append({"demande": str(v["demande"]), "carte": r.get("carte"), "montant": round(T._nombre(r.get("montant")), 3)})
    return out


def bilan(compte: float, cartes: float, route: float) -> dict:
    """-> {ecart, niveau} : `juste`, `ecart` (à corriger, sans urgence) ou `alerte`."""
    ecart = round(T._nombre(compte) - T._nombre(cartes) - T._nombre(route), 3)
    niveau = "juste" if abs(ecart) < TOLERANCE else ("alerte" if abs(ecart) > SEUIL_ALERTE else "ecart")
    return {"ecart": ecart, "niveau": niveau}


def lignes_regularisation(ecart: float, compte_carte: str, compte_charge: str) -> list:
    """L'écriture qui remet le compte au solde réel. Compte trop HAUT (écart > 0) : du carburant consommé n'est pas
    passé en charge. Compte trop BAS : une recharge n'y est jamais entrée (ou a été comptée en charge)."""
    montant = round(abs(T._nombre(ecart)), 3)
    if montant < 0.001:
        raise ValueError("aucun écart à régulariser")
    if ecart > 0:
        return [{"account": compte_charge, "debit": montant}, {"account": compte_carte, "credit": montant}]
    return [{"account": compte_carte, "debit": montant}, {"account": compte_charge, "credit": montant}]


def phrase(v: dict) -> str:
    """Le verdict en une phrase, pour l'écran et l'alerte."""
    mois = nom_du_mois(v["periode"])
    if v["statut"] == "sans_facture":
        return "Facture de %s pas encore enregistrée : la vérification se fera à son arrivée." % mois
    if v["statut"] == "sans_releve":
        return ("Soldes des cartes non relevés à la fin de %s : pas de vérification possible pour ce mois." % mois)
    if v["niveau"] == "juste":
        return "Fin %s : le compte « Carte Total » correspond aux cartes." % mois
    sens = "de plus que" if v["ecart"] > 0 else "de moins que"
    return "Fin %s : le compte « Carte Total » porte %s DT %s les cartes." % (mois, T.dt(abs(v["ecart"])), sens)


# ---------------------------------------------------------------------------
# Site
# ---------------------------------------------------------------------------

def _comptes() -> tuple[str, str]:
    from bank_retenue_sync.expenses import journal
    return journal.TOTAL_PAYMENT_ACCOUNT, journal.TOTAL_CHARGE_ACCOUNT


def _compte_au(fin: date | None = None) -> float:
    carte = _comptes()[0]
    if fin:
        lu = frappe.db.sql("select coalesce(sum(debit - credit), 0) from `tabGL Entry` where account=%s and is_cancelled=0 "
                           "and posting_date <= %s", (carte, fin))
    else:
        lu = frappe.db.sql("select coalesce(sum(debit - credit), 0) from `tabGL Entry` where account=%s and is_cancelled=0", carte)
    return round(float(lu[0][0] or 0), 3)


def _facture(periode: str) -> str | None:
    return frappe.db.get_value("Journal Entry", {"docstatus": 1, "cheque_no": ["like", cheque_facture(periode) + "%"]}, "name")


def _regularisation(periode: str) -> str | None:
    return frappe.db.get_value("Journal Entry", {"docstatus": 1, "cheque_no": PREFIXE_REGULARISATION + periode}, "name")


def _virements_comptabilises() -> list:
    from bank_retenue_sync.carburant import virement
    out = []
    for v in virement.situation()["virements"]:
        if v.get("statut") == "comptabilisee" and v.get("piece"):
            out.append({"demande": v["demande"], "piece": v["piece"],
                        "date_piece": frappe.db.get_value("Journal Entry", v["piece"], "posting_date")})
    return out


def verification(periode: str | None = None, maintenant: datetime | None = None) -> dict:
    """La vérification d'UN mois fini (par défaut le dernier). Lecture seule.
    -> {periode, fin, statut: pret | sans_facture | sans_releve, facture, compte, cartes: [...], total_cartes,
        route: [...], total_route, ecart, niveau, regularisation, texte}"""
    maintenant = maintenant or frappe.utils.now_datetime()
    periode = periode or mois_precedent(maintenant.date())
    fin, borne = bornes(periode)
    v = {"periode": periode, "mois": nom_du_mois(periode), "fin": str(fin), "facture": _facture(periode),
         "regularisation": _regularisation(periode), "cartes": [], "route": [], "niveau": None, "ecart": None}
    depuis = datetime(fin.year, fin.month, 1) - timedelta(days=62)
    manque = []
    for c in T._cartes():
        releves = frappe.get_all(T.DOCTYPE_RELEVE, filters={"carte": c["name"], "lu_le": ["between", [depuis, borne]]},
                                 fields=["lu_le", "solde"], order_by="lu_le asc", limit_page_length=500)
        s = solde_de_fin(releves, fin, borne, bool(c.get("valide")))
        if s is None:
            if c.get("valide") or releves:
                manque.append(c["numero"])
            continue
        v["cartes"].append({"numero": c["numero"], "court": "…" + c["numero"][-6:], "vehicule": c.get("vehicule"),
                            "solde": s["solde"], "lu_le": str(s["lu_le"])[:16]})
    if not v["facture"]:
        v["statut"] = "sans_facture"
    elif manque or not v["cartes"]:
        v["statut"] = "sans_releve"
    else:
        v["statut"] = "pret"
        recharges = T._recharges(datetime(fin.year, fin.month, 1) - timedelta(days=40))
        v["route"] = en_route(_virements_comptabilises(), recharges, fin, borne)
        v["compte"] = _compte_au(fin)
        v["total_cartes"] = round(sum(x["solde"] for x in v["cartes"]), 3)
        v["total_route"] = round(sum(x["montant"] for x in v["route"]), 3)
        v.update(bilan(v["compte"], v["total_cartes"], v["total_route"]))
    v["texte"] = phrase(v)
    return v


def aujourd_hui() -> dict:
    """Où en est le compte à l'instant : ce qu'il porte, ce que les cartes ont, et la différence — le carburant du
    mois que Total n'a pas encore facturé (plus un éventuel écart ancien). Simple repère, pas un verdict."""
    cartes = round(sum(T._nombre(c.get("solde")) for c in T._cartes() if c.get("solde") is not None), 3)
    compte = _compte_au()
    return {"compte": compte, "cartes": cartes, "reste": round(compte - cartes, 3)}


def regulariser(periode: str, par: str | None = None):
    """Le bouton « Corriger l'écart » : l'écriture qui remet le compte au solde réel des cartes à la fin du mois.
    Une seule par mois ; refusée tant que la facture ou le relevé de fin de mois manque."""
    from bank_retenue_sync.expenses import journal

    deja = _regularisation(periode)
    if deja:
        return frappe.get_doc("Journal Entry", deja)
    v = verification(periode)
    if v["statut"] != "pret":
        frappe.throw(v["texte"])
    if abs(v["ecart"]) < TOLERANCE:
        frappe.throw("Le compte correspond déjà aux cartes : rien à corriger.")
    carte, charge = _comptes()
    fin, _borne = bornes(periode)
    cle = PREFIXE_REGULARISATION + periode
    remarque = ("%s\nCompte « %s » au %s : %s DT. Soldes réels des cartes : %s DT%s. Écart régularisé : %s DT "
                "(%s).%s" % (
                    cle, carte, fin.strftime("%d-%m-%Y"), T.dt(v["compte"]), T.dt(v["total_cartes"]),
                    (" ; recharges en route : %s DT" % T.dt(v["total_route"])) if v["total_route"] else "",
                    T.dt(abs(v["ecart"])),
                    "carburant consommé non passé en charge" if v["ecart"] > 0
                    else "recharges jamais entrées dans le compte, ou comptées en charge",
                    ("\nCorrigé par " + par) if par else ""))
    je = journal.build_journal_entry(frappe.db.get_value("Account", carte, "company"), fin,
                                     lignes_regularisation(v["ecart"], carte, charge), remark=remarque,
                                     cheque_no=cle, cheque_date=fin)
    je.insert(ignore_permissions=True)
    je.submit()                                         # geste humain : validée tout de suite
    return je


def alerter(maintenant: datetime | None = None) -> dict:
    """Une fois par mois, à l'arrivée de la facture : prévient les gestionnaires si l'écart dépasse le seuil."""
    v = verification(maintenant=maintenant)
    if v["statut"] != "pret" or v["niveau"] != "alerte" or v["regularisation"]:
        return {"statut": "rien à dire", "periode": v["periode"], "verification": v["statut"]}
    if T.etat_passage().get("controle_alerte") == v["periode"]:
        return {"statut": "déjà dit", "periode": v["periode"]}
    message = ("%s<br>Compte : <b>%s DT</b> · cartes : <b>%s DT</b>%s.<br>Une recharge a pu être oubliée ou comptée en "
               "dépense, ou un plein n’est pas facturé. À voir dans Banque › Cartes carburant (« Corriger l’écart »)."
               % (v["texte"], T.dt(v["compte"]), T.dt(v["total_cartes"]),
                  (" · en route : <b>%s DT</b>" % T.dt(v["total_route"])) if v["total_route"] else ""))
    for user in T._destinataires():
        T._poser_notification(user, "%s — écart de %s DT sur le compte" % (T.SUJET_ALERTE, T.dt(abs(v["ecart"]))), message)
    T._noter_passage(controle_alerte=v["periode"])
    return {"statut": "alerte posée", "periode": v["periode"], "ecart": v["ecart"]}
