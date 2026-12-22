"""Cartes carburant TotalEnergies — écran de l'espace Banque (demande du 22/12/2026).

Une tuile par carte, avec UN verdict : solde suffisant, à recharger (et combien), recharge en cours, carte bloquée.
Le calcul est dans `carburant.total` ; ici seulement la lecture pour l'écran et les gestes : actualiser, régler une
carte (véhicule, conducteur, seuil, montant), relancer le robot après un refus de connexion, corriger une recharge
saisie en dépense, choisir la carte d'un virement parti chez Total dont le motif ne la dit pas.
"""
from __future__ import annotations

import re
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime

from bank_retenue_sync.carburant import total as T

ROLES = ("System Manager", "Accounts Manager", "Banque")
ROLES_REGLAGE = ("System Manager", "Accounts Manager")
HISTORIQUE = 30


def _acces(reglage: bool = False):
    frappe.only_for(ROLES_REGLAGE if reglage else ROLES)


@frappe.whitelist()
def situation():
    """Tout ce que l'écran affiche. Lecture seule."""
    _acces()
    maintenant = now_datetime()
    regl = T.reglages()
    recharges = T._recharges()
    debut_mois = maintenant.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    conducteurs = {}
    cartes, a_virer = [], 0.0
    for c in T._cartes():
        regle = T.reglage(c, regl["seuil"], regl["recharge"])
        v = T.verdict(c, regle, recharges, maintenant)
        if v["niveau"] == "a_recharger":
            a_virer += v["montant"]
        releves = frappe.get_all(T.DOCTYPE_RELEVE, filters={"carte": c["name"], "lu_le": [">=", maintenant - timedelta(days=62)]},
                                 fields=["lu_le", "solde"], order_by="lu_le asc", limit_page_length=400)
        siennes = [r for r in recharges if r["carte"] == c["name"]]
        if c.get("conducteur") and c["conducteur"] not in conducteurs:
            conducteurs[c["conducteur"]] = frappe.db.get_value("Employee", c["conducteur"], "employee_name")
        cartes.append({
            "numero": c["numero"], "court": "…" + c["numero"][-6:], "matricule": c.get("matricule"),
            "vehicule": c.get("vehicule"), "conducteur": c.get("conducteur"),
            "conducteur_nom": conducteurs.get(c.get("conducteur")), "suivie": cint(c.get("suivie")),
            "valide": cint(c.get("valide")), "etat_portail": c.get("etat_portail"),
            "solde": c.get("solde"), "solde_le": c.get("solde_le"), "lu_le": c.get("lu_le"),
            "seuil": regle["seuil"], "montant": regle["montant"],
            "seuil_propre": flt(c.get("seuil")), "montant_propre": flt(c.get("montant_recharge")),
            "verdict": v,
            "ordre_statut": c.get("ordre_statut"), "ordre_detail": c.get("ordre_detail"), "ordre_le": c.get("ordre_le"),
            "conso_30j": T.consommation(releves, siennes, maintenant - timedelta(days=30), maintenant),
            "conso_mois": T.consommation(releves, siennes, debut_mois, maintenant),
            "releves": len(releves),
            "derniere_recharge": next(({"date": r["date_demande"], "montant": r["montant"], "mode": r["mode"]}
                                       for r in siennes if str(r.get("etat") or "").lower().startswith("recharg")), None),
        })
    ordre = {"a_verifier": 0, "a_approuver": 0, "a_recharger": 0, "en_preparation": 1, "bloquee": 1, "virement_parti": 2,
             "en_cours": 2, "inconnu": 3, "ok": 4, "non_suivie": 5}
    cartes.sort(key=lambda x: (ordre.get(x["verdict"]["niveau"], 9), x["numero"]))
    etat = T.etat_passage()
    try:
        from bank_retenue_sync.carburant import virement
        compta = virement.situation(maintenant)
    except Exception:
        frappe.log_error(title="Cartes carburant : lien bancaire", message=frappe.get_traceback())
        compta = {"virements": [], "a_reclasser": []}
    par_demande = {v["demande"]: v for v in compta["virements"]}
    try:
        from bank_retenue_sync.carburant import depot
        depot_auto = depot.actif()
    except Exception:
        depot_auto = False
    try:
        from bank_retenue_sync.carburant import ordre as O
        virement_auto = O.actif()
    except Exception:
        virement_auto = False
    return {
        "a_reclasser": compta["a_reclasser"], "total_a_reclasser": flt(sum(x["montant"] for x in compta["a_reclasser"]), 3),
        "cartes": cartes, "a_virer": flt(a_virer, 3), "rib": list(T.RIB_TOTAL),
        # Un virement PAR CARTE (décision du 22/12/2026) : l'écran les liste, il n'additionne pas.
        "virements_a_faire": [{"numero": c["numero"], "court": c["court"], "vehicule": c["vehicule"],
                               "montant": c["verdict"]["montant"], "motif": T.motif_virement(c),
                               # pourquoi le robot ne l'a pas préparé (refus sur le téléphone, incident)
                               "incident": c.get("ordre_detail") if c.get("ordre_statut") in ("refuse", "erreur") else None}
                              for c in cartes if c["verdict"]["niveau"] == "a_recharger"],
        "recharges": [{**r, "court": "…" + str(r["carte"])[-6:], "echec": T.echec(r.get("etat")) or T.echec(r.get("etat_demande")),
                       "compta": par_demande.get(str(r["demande"])),
                       "finie": T.fini(r.get("etat")) or T.fini(r.get("etat_demande"))} for r in recharges[:HISTORIQUE]],
        # Les virements BIAT partis chez Total, et où en est leur demande de recharge (dernier passage).
        "depots": [{**x, "court": ("…" + str(x["carte"])[-6:]) if x.get("carte") else ""} for x in etat.get("depots") or []],
        "depots_le": etat.get("depots_le"), "depot_auto": depot_auto, "virement_auto": virement_auto,
        "controle": _controle(),
        # Les virements que le robot a préparés (ou tenté) et qui demandent un geste : valider, vérifier.
        "virements_prepares": [{"numero": c["numero"], "court": c["court"], "vehicule": c["vehicule"],
                                "niveau": c["verdict"]["niveau"], "montant": c["verdict"].get("montant"),
                                "texte": c["verdict"]["texte"], "le": c.get("ordre_le")}
                               for c in cartes if c["verdict"]["niveau"] in ("a_approuver", "a_verifier", "en_preparation")],
        "cartes_valides": [{"numero": c["numero"], "libelle": " · ".join(p for p in (c["court"], c.get("vehicule")) if p)}
                           for c in cartes if c["valide"]],
        "reglages": regl, "peut_regler": any(r in frappe.get_roles() for r in ROLES_REGLAGE),
        "vehicules": _vehicules(),
        "passage": {"dernier_succes": etat.get("dernier_succes"), "dernier_essai": etat.get("dernier_essai"),
                    "reussi": cint(etat.get("reussi")), "erreur": etat.get("erreur"), "suspendu": cint(etat.get("suspendu")),
                    "en_cours": cint(etat.get("en_cours")), "demande_le": etat.get("demande_le")},
    }


def _controle() -> dict | None:
    """La vérification mensuelle du compte « Carte Total » et le repère du jour. Jamais fatal pour l'écran."""
    try:
        from bank_retenue_sync.carburant import controle
        return {"mois": controle.verification(), "jour": controle.aujourd_hui(), "tolerance": controle.TOLERANCE}
    except Exception:
        frappe.log_error(title="Cartes carburant : vérification du compte", message=frappe.get_traceback())
        return None


def _vehicules() -> list:
    """Les véhicules d'ERPNext (fiches « Vehicle »), pour le choix dans « Régler » : « plaque · modèle ».
    Simple aide à la saisie : le champ de la carte reste un texte libre."""
    try:
        lus = frappe.get_all("Vehicle", fields=["license_plate", "model"], order_by="license_plate asc", limit_page_length=300)
    except Exception:
        return []
    return [" · ".join(x for x in ((v.license_plate or "").strip(), (v.model or "").strip()) if x and x != "0")
            for v in lus if (v.license_plate or "").strip()]


@frappe.whitelist()
def actualiser(reessayer: int = 0):
    """Demande une lecture du portail tout de suite (queue longue : le robot du service n'a qu'un navigateur, la
    lecture attend son tour). `reessayer` lève la suspension posée par un refus de connexion — geste HUMAIN,
    réservé aux gestionnaires : on vérifie d'abord à la main que le compte Total s'ouvre."""
    _acces(reglage=bool(cint(reessayer)))
    if cint(reessayer):
        T.lever_suspension()
    elif T.etat_passage().get("suspendu"):
        frappe.throw(_("Le robot est suspendu après un refus de connexion. Vérifiez l’accès au portail, puis « Réessayer »."))
    T._noter_passage(en_cours=1, demande_le=frappe.utils.now())
    frappe.enqueue("bank_retenue_sync.tasks.daily.cartes_carburant_job", queue="long", timeout=900,
                   job_id="brs-cartes_carburant", deduplicate=True, manuel=1)
    return {"en_file": 1}


@frappe.whitelist()
def regler_carte(numero: str, vehicule: str = "", conducteur: str = "", seuil=0, montant_recharge=0, suivie=1):
    """Les quatre réglages d'une carte. Seuil / montant à 0 = ceux par défaut des réglages."""
    _acces(reglage=True)
    if not frappe.db.exists(T.DOCTYPE_CARTE, numero):
        frappe.throw(_("Carte inconnue."))
    seuil, montant = flt(seuil, 3), flt(montant_recharge, 3)
    if seuil < 0 or montant < 0:
        frappe.throw(_("Le seuil et le montant ne peuvent pas être négatifs."))
    if conducteur and not frappe.db.exists("Employee", conducteur):
        frappe.throw(_("Conducteur inconnu."))
    doc = frappe.get_doc(T.DOCTYPE_CARTE, numero)
    doc.update({"vehicule": (vehicule or "").strip()[:140], "conducteur": conducteur or None, "seuil": seuil,
                "montant_recharge": montant, "suivie": 1 if cint(suivie) else 0})
    doc.save(ignore_permissions=True)
    return {"ok": 1}


@frappe.whitelist()
def corriger_recharge(piece: str):
    """« Corriger » : une recharge saisie en dépense (donc en charge) est reportée sur « Carte Total - A&S ».
    La pièce doit figurer dans la liste que l'écran vient d'afficher : on ne reclasse pas n'importe quelle écriture."""
    _acces(reglage=True)
    from bank_retenue_sync.carburant import virement

    if piece not in {x["piece"] for x in virement.situation()["a_reclasser"]}:
        frappe.throw(_("Cette écriture n’est pas (ou plus) une recharge à corriger."))
    je = virement.reclasser(piece, par=frappe.session.user)
    return {"je": je.name, "piece": piece}


@frappe.whitelist()
def deposer_demande(identifiant: str, carte: str):
    """« Choisir la carte » : un virement parti chez Total dont le motif ne dit pas la carte. Le robot dépose la
    demande pour la carte choisie (file longue : le portail prend son temps). Geste réservé aux gestionnaires."""
    _acces(reglage=True)
    if not frappe.db.exists(T.DOCTYPE_CARTE, carte):
        frappe.throw(_("Carte inconnue."))
    if identifiant not in {x.get("identifiant") for x in T.etat_passage().get("depots") or [] if x.get("statut") == "a_choisir"}:
        frappe.throw(_("Ce virement n’attend pas (ou plus) le choix d’une carte."))
    T._noter_passage(en_cours=1, demande_le=frappe.utils.now())
    frappe.enqueue("bank_retenue_sync.api.cartes_carburant.deposer_demande_job", queue="long", timeout=1800,
                   job_id="brs-recharge_total_choix", deduplicate=True,
                   identifiant=identifiant, carte=carte, par=frappe.session.user)
    return {"en_file": 1}


def deposer_demande_job(identifiant: str, carte: str, par: str = None):
    from bank_retenue_sync.carburant import depot

    try:
        depot.deposer_pour(identifiant, carte, par=par)
        frappe.db.commit()
        depot.passage()                                 # l'écran relit l'état des virements
        frappe.db.commit()
    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(title="Recharge Total : dépôt choisi à la main", message=frappe.get_traceback())
        T._noter_passage(erreur_depot=str(e)[:300])
    finally:
        T._noter_passage(en_cours=0)
        frappe.db.commit()


@frappe.whitelist()
def preparer_virement(numero: str):
    """« Préparer le virement » : le robot saisit dans MyBIAT le virement de recharge de CETTE carte et le soumet
    sans le valider — la validation se fait dans l'application MyBIAT Corporate. Geste réservé aux gestionnaires ;
    le service bancaire tient lui-même le compte bénéficiaire, les plafonds et l'absence de doublon."""
    _acces(reglage=True)
    if not frappe.db.exists(T.DOCTYPE_CARTE, numero):
        frappe.throw(_("Carte inconnue."))
    carte = next((c for c in situation()["virements_a_faire"] if c["numero"] == numero), None)
    if not carte:
        frappe.throw(_("Cette carte n’attend pas (ou plus) de virement."))
    T._noter_passage(en_cours=1, demande_le=frappe.utils.now())
    frappe.enqueue("bank_retenue_sync.api.cartes_carburant.preparer_virement_job", queue="long", timeout=1200,
                   job_id="brs-virement_total-%s" % numero, deduplicate=True, numero=numero, par=frappe.session.user)
    return {"demande": 1, "montant": carte["montant"]}


def preparer_virement_job(numero: str, par: str | None = None):
    from bank_retenue_sync.carburant import ordre

    try:
        return ordre.preparer_pour(numero, par=par)
    except Exception:
        frappe.log_error(title="Cartes carburant : virement préparé", message=frappe.get_traceback())
        raise
    finally:
        try:
            T._noter_passage(en_cours=0)
            frappe.db.commit()
        except Exception:
            pass


@frappe.whitelist()
def corriger_ecart(periode: str):
    """« Corriger l’écart » : remet le compte « Carte Total » au solde réel des cartes à la fin du mois, par une
    écriture de régularisation contre la charge de carburant. Geste réservé aux gestionnaires, une fois par mois."""
    _acces(reglage=True)
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(periode or "")):
        frappe.throw(_("Mois invalide."))
    from bank_retenue_sync.carburant import controle

    je = controle.regulariser(periode, par=frappe.session.user)
    return {"je": je.name, "periode": periode}
