"""Cartes carburant TotalEnergies : suivi des soldes, alerte sous le seuil (demande du 22/12/2026).

Le robot du service (`tej-bank-service`, `/jobs/total/cartes`) LIT le portail de recharge deux fois par jour : les
cartes et leur dernier solde connu, les demandes de recharge et leur état. Ici on range cette lecture, on dit pour
chaque carte suivie ce qu'il y a à faire (un seul verdict), et on prévient quand une carte passe sous son seuil.

Ce module NE PAIE RIEN et ne dépose aucune demande chez Total : le virement reste un geste humain (MyBIAT demande
une validation), la comptabilité de la recharge reste celle de l'identification bancaire (« Recharge carte Total »).

Décisions prises par défaut le 22/12/2026, à confirmer par Wassim : seuil 100 DT, recharge 300 DT, rappel tous les
deux jours tant que la carte reste sous le seuil sans demande en cours.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import frappe

DOCTYPE_CARTE = "BRS Carte Carburant"
DOCTYPE_RELEVE = "BRS Releve Carte Carburant"
DOCTYPE_RECHARGE = "BRS Recharge Carte Carburant"
REGLAGES = "Bank Retenue Sync Settings"
CLE_ETAT = "brs_total_cartes_etat"
SUJET_ALERTE = "Cartes carburant Total"

SEUIL_DEFAUT, RECHARGE_DEFAUT = 100.0, 300.0
#: Une recharge n'est plus « en cours » quand le portail la dit dans l'un de ces états.
ETATS_FINIS = ("rechargée", "rechargee", "annulée", "annulee", "refusée", "refusee", "doublon", "erreur paiement")
ETATS_ECHEC = ("annulée", "annulee", "refusée", "refusee", "doublon", "erreur paiement")
#: Une demande restée ouverte plus longtemps que cela n'empêche plus l'alerte (un paiement par carte bancaire
#: abandonné reste « Déposée » pour toujours : demande 973100 du 05/09/2026).
JOURS_DEMANDE_OUVERTE = 10
JOURS_RAPPEL = 2
# Le virement préparé par le robot (`carburant.ordre`) : ce qui retient d'en demander un autre.
MINUTES_PREPARATION = 45                # au-delà, une préparation sans nouvelles est « à vérifier »
JOURS_A_VERIFIER = 5
JOURS_VIREMENT_SANS_RECHARGE = 30       # un virement validé retient tant que la carte n'est pas rechargée
#: Comptes de TotalEnergies Marketing Tunisie pour un virement (page « RIB Bancaire » du portail, lue le 22/12/2026).
RIB_TOTAL = (
    {"banque": "BIAT", "agence": "El Menzah", "rib": "08 008 00067 10 00100 4 68"},
    {"banque": "UBCI", "agence": "Centrale", "rib": "11 000 00012 89 00278 8 29"},
    {"banque": "ATB", "agence": "Saadi", "rib": "01 906 05011 07 00065 1 45"},
    {"banque": "Attijari Bank", "agence": "Centre d’affaires du siège", "rib": "04 135 21700 71 43544 0 33"},
)
MESSAGE_SUSPENDU = ("relevé des cartes carburant suspendu : le portail TotalEnergies a refusé la connexion du robot "
                    "(mot de passe changé, contrôle anti-robot ou compte bloqué). Vérifier l’accès à la main, puis "
                    "Banque › Cartes carburant › « Réessayer »")


# ── Règles pures ─────────────────────────────────────────────────────────────

def _nombre(valeur, defaut=0.0) -> float:
    try:
        return round(float(valeur), 3)
    except (TypeError, ValueError):
        return defaut


def _quand(valeur) -> datetime | None:
    """'2026-12-22T09:20:00', '2026-12-22 09:20:00.000000', datetime -> datetime ; sinon None."""
    if isinstance(valeur, datetime):
        return valeur
    texte = str(valeur or "").strip().replace("T", " ")
    for longueur, forme in ((26, "%Y-%m-%d %H:%M:%S.%f"), (19, "%Y-%m-%d %H:%M:%S"), (16, "%Y-%m-%d %H:%M"), (10, "%Y-%m-%d")):
        try:
            return datetime.strptime(texte[:longueur], forme)
        except ValueError:
            continue
    return None


def heure_du_site(valeur, fuseau: str) -> str | None:
    """L'heure de lecture du robot ('2026-12-22T08:57:16+00:00') à l'heure du site ('2026-12-22 09:57:16').
    Sans décalage écrit, la valeur est prise telle quelle. Illisible -> None."""
    from zoneinfo import ZoneInfo

    texte = str(valeur or "").strip().replace("Z", "+00:00")
    try:
        lu = datetime.fromisoformat(texte)
    except ValueError:
        return None
    if lu.tzinfo is not None:
        lu = lu.astimezone(ZoneInfo(fuseau)).replace(tzinfo=None)
    return lu.strftime("%Y-%m-%d %H:%M:%S")


def dt(montant) -> str:
    """300 -> '300,000' ; 1200.5 -> '1 200,500'."""
    entier, _, dec = ("%.3f" % _nombre(montant)).partition(".")
    signe, entier = ("-", entier[1:]) if entier.startswith("-") else ("", entier)
    groupes = []
    while entier:
        groupes.insert(0, entier[-3:])
        entier = entier[:-3]
    return signe + " ".join(groupes or ["0"]) + "," + dec


def reglage(carte: dict, seuil_defaut: float, recharge_defaut: float) -> dict:
    """Le seuil et le montant de recharge d'une carte : les siens, sinon ceux des réglages."""
    return {"seuil": _nombre(carte.get("seuil")) or _nombre(seuil_defaut) or SEUIL_DEFAUT,
            "montant": _nombre(carte.get("montant_recharge")) or _nombre(recharge_defaut) or RECHARGE_DEFAUT}


def fini(etat) -> bool:
    return str(etat or "").strip().lower() in ETATS_FINIS


def echec(etat) -> bool:
    return str(etat or "").strip().lower() in ETATS_ECHEC


def recharge_en_cours(carte: str, recharges: list, maintenant: datetime) -> dict | None:
    """La recharge de cette carte que Total n'a pas encore traitée (la plus récente), ou None.
    Une ligne est en cours si ni la ligne ni sa demande ne sont dans un état final, et si elle est récente."""
    limite = maintenant - timedelta(days=JOURS_DEMANDE_OUVERTE)
    ouvertes = []
    for r in recharges or []:
        if r.get("carte") != carte or fini(r.get("etat")) or fini(r.get("etat_demande")):
            continue
        quand = _quand(r.get("date_demande"))
        if quand and quand >= limite:
            ouvertes.append((quand, r))
    return max(ouvertes, key=lambda x: x[0])[1] if ouvertes else None


def ordre_qui_retient(carte: dict, recharges: list, maintenant: datetime) -> dict | None:
    """Le virement déjà préparé (ou validé) pour cette carte, qui interdit d'en demander un autre : un verdict, ou
    None. JAMAIS DEUX VIREMENTS POUR LA MÊME RECHARGE : un virement en attente de validation retient sans limite
    de durée ; un virement validé retient jusqu'à ce que Total ait rechargé la carte."""
    statut, le = carte.get("ordre_statut"), _quand(carte.get("ordre_le"))
    if not statut or le is None:
        return None
    montant, age, jour = _nombre(carte.get("ordre_montant")), maintenant - le, le.strftime("%d-%m")
    if statut == "en_preparation" and age <= timedelta(minutes=MINUTES_PREPARATION):
        return {"niveau": "en_preparation", "montant": montant, "titre": "Virement en préparation",
                "texte": "Le robot prépare le virement de %s DT dans MyBIAT" % dt(montant)}
    if statut in ("en_preparation", "incertain"):
        if age > timedelta(days=JOURS_A_VERIFIER):
            return None
        return {"niveau": "a_verifier", "montant": montant, "titre": "Virement à vérifier dans MyBIAT",
                "texte": "Virement de %s DT du %s : le robot n’a pas eu de réponse. Vérifiez « Suivi des virements » "
                         "dans MyBIAT avant d’en refaire un." % (dt(montant), jour)}
    if statut == "a_approuver":
        return {"niveau": "a_approuver", "montant": montant, "titre": "Virement de %s DT à valider" % dt(montant),
                "texte": "Virement de %s DT préparé le %s : validez-le dans l’application MyBIAT Corporate"
                         % (dt(montant), jour)}
    if statut == "execute":
        if age > timedelta(days=JOURS_VIREMENT_SANS_RECHARGE):
            return None
        numero = carte.get("numero") or carte.get("name")
        for r in recharges or []:
            quand = _quand(r.get("date_demande"))
            if r.get("carte") == numero and quand and quand >= le - timedelta(hours=1) \
                    and str(r.get("etat") or "").lower().startswith("recharg"):
                return None                             # cette recharge-là est faite : la suivante est une autre
        return {"niveau": "virement_parti", "montant": montant, "titre": "Virement de %s DT parti" % dt(montant),
                "texte": "Virement de %s DT validé le %s : %s" % (
                    dt(montant), jour, "la demande de recharge suit au prochain relevé BIAT"
                    if age <= timedelta(days=3) else "carte pas encore rechargée, à voir avec Total")}
    return None                                         # refusé, incident : rien n'est parti


def verdict(carte: dict, regle: dict, recharges: list, maintenant: datetime) -> dict:
    """CE QU'IL Y A À FAIRE pour une carte. -> {niveau, texte, montant?}
    niveaux : `ok`, `a_recharger`, `en_cours`, `bloquee`, `inconnu`, `non_suivie`, et, quand un virement a été
    préparé par le robot : `en_preparation`, `a_approuver`, `a_verifier`, `virement_parti`."""
    if not carte.get("suivie"):
        return {"niveau": "non_suivie", "texte": "Carte non suivie" if carte.get("valide")
                else "Carte bloquée chez Total, non suivie"}
    if not carte.get("valide"):
        return {"niveau": "bloquee", "titre": "Carte bloquée chez Total",
                "texte": "Carte bloquée chez Total : %s" % (carte.get("etat_portail") or "état inconnu")}
    if carte.get("solde") is None or not carte.get("solde_le"):
        return {"niveau": "inconnu", "texte": "Solde pas encore lu"}
    solde = _nombre(carte.get("solde"))
    cours = recharge_en_cours(carte.get("numero") or carte.get("name"), recharges, maintenant)
    if cours:
        return {"niveau": "en_cours", "demande": cours.get("demande"), "montant": _nombre(cours.get("montant")),
                "titre": "Recharge de %s DT en cours" % dt(cours.get("montant")),
                "texte": "Recharge de %s DT en cours chez Total (demande %s, %s)" % (
                    dt(cours.get("montant")), cours.get("demande"),
                    (cours.get("etat_demande") or cours.get("etat") or "déposée").lower())}
    if solde < regle["seuil"]:
        retenu = ordre_qui_retient(carte, recharges, maintenant)
        if retenu:
            return retenu
        return {"niveau": "a_recharger", "montant": regle["montant"],
                "titre": "À recharger : %s DT" % dt(regle["montant"]),
                "texte": "À recharger : %s DT (solde %s DT, seuil %s DT)" % (
                    dt(regle["montant"]), dt(solde), dt(regle["seuil"]))}
    return {"niveau": "ok", "texte": "Solde suffisant"}


def doit_alerter(niveau: str, alerte_le, maintenant: datetime) -> bool:
    """Une alerte à l'entrée sous le seuil (ou au blocage), puis un rappel tous les JOURS_RAPPEL jours. Un virement
    préparé qui attend sa validation (ou une vérification) est rappelé de la même façon."""
    if niveau not in ("a_recharger", "bloquee", "a_approuver", "a_verifier"):
        return False
    derniere = _quand(alerte_le)
    return derniere is None or maintenant - derniere >= timedelta(days=JOURS_RAPPEL)


def vient_d_etre_rechargee(etat_avant, etat, deja_datee) -> bool:
    """La recharge vient-elle de passer à « Rechargée » entre deux lectures ?"""
    rechargee = lambda e: str(e or "").lower().startswith("recharg")  # noqa: E731
    return rechargee(etat) and not rechargee(etat_avant) and not deja_datee


def releve_a_garder(dernier: dict | None, solde, etat, lu_le) -> bool:
    """Un relevé par changement de solde ou d'état, et au moins un par jour (la courbe reste lisible)."""
    if solde is None:
        return False
    if not dernier:
        return True
    if abs(_nombre(dernier.get("solde")) - _nombre(solde)) > 0.0005 or (dernier.get("etat") or "") != (etat or ""):
        return True
    avant, maintenant = _quand(dernier.get("lu_le")), _quand(lu_le)
    return bool(avant and maintenant and avant.date() != maintenant.date())


def consommation(releves: list, recharges: list, debut: datetime, fin: datetime) -> float:
    """Ce que la carte a dépensé entre `debut` et `fin`, d'après ses relevés de solde.

    Une BAISSE entre deux relevés est une dépense. Une HAUSSE est une recharge créditée : la dépense du même
    intervalle vaut alors (recharges créditées) − (hausse). Les recharges « Rechargée » sont consommées dans l'ordre,
    une fois chacune ; une hausse sans recharge connue compte pour zéro (on ne devine pas).
    Le portail ne donne pas les pleins : deux relevés par jour, donc une précision à la demi-journée."""
    points = sorted(((_quand(r.get("lu_le")), _nombre(r.get("solde"))) for r in releves or []
                     if _quand(r.get("lu_le")) and r.get("solde") is not None), key=lambda x: x[0])
    if len(points) < 2:
        return 0.0
    creditees = sorted(((_quand(r.get("date_demande")), _nombre(r.get("montant"))) for r in recharges or []
                        if str(r.get("etat") or "").strip().lower() in ("rechargée", "rechargee")
                        and _quand(r.get("date_demande")) and _quand(r.get("date_demande")) >= points[0][0] - timedelta(days=5)),
                       key=lambda x: x[0])
    total, i = 0.0, 0
    for (t0, s0), (t1, s1) in zip(points, points[1:]):
        depense = 0.0
        if s1 < s0:
            depense = s0 - s1
        elif s1 > s0:
            hausse, credit = s1 - s0, 0.0
            while i < len(creditees) and creditees[i][0] <= t1 and credit < hausse - 0.0005:
                credit += creditees[i][1]
                i += 1
            depense = max(credit - hausse, 0.0)
        if debut < t1 <= fin:
            total += depense
    return round(total, 3)


def nom_court(carte: dict) -> str:
    """« …000300 · Partner » : les six derniers chiffres, puis le véhicule (ou le matricule du portail)."""
    matricule = carte.get("matricule") if str(carte.get("matricule") or "").upper() != "HORS PARC" else ""
    return " · ".join(p for p in ("…" + str(carte.get("numero") or "")[-6:], carte.get("vehicule") or matricule) if p)


def motif_virement(carte: dict) -> str:
    """Le motif à écrire sur le virement : il dit la carte, puisqu'on vire CARTE PAR CARTE (décision du 22/12/2026)."""
    return "Recharge carte " + str(carte.get("numero") or "")[-6:]


def sujet_alerte(verdicts: list) -> str:
    """Le titre de l'alerte : ce qu'il y a de plus pressant à faire."""
    niveaux = [v["niveau"] for v in verdicts]
    montants = [_nombre(v.get("montant")) for v in verdicts if v["niveau"] == "a_recharger"]
    if montants:
        return ("%s DT à virer" % dt(sum(montants))) if len(montants) == 1 \
            else "%d virements à faire (%s DT)" % (len(montants), dt(sum(montants)))
    if "a_approuver" in niveaux:
        return "virement à valider dans l’application MyBIAT"
    if "a_verifier" in niveaux:
        return "virement à vérifier dans MyBIAT"
    return "carte bloquée"


def message_alerte(lignes: list) -> str:
    """Le texte de l'alerte (HTML court) pour les cartes à recharger ou bloquées. `lignes` : [{carte, verdict}].
    UN VIREMENT PAR CARTE (décision du 22/12/2026) : jamais de total à virer en une fois."""
    a_virer = [x for x in lignes if x["verdict"]["niveau"] == "a_recharger"]
    texte = "<br>".join("<b>%s</b> : %s" % (nom_court(x["carte"]), x["verdict"]["texte"]) for x in lignes)
    if a_virer:
        biat = RIB_TOTAL[0]
        texte += "<br><br>" + ("Un virement PAR CARTE à TotalEnergies Marketing Tunisie :" if len(a_virer) > 1
                               else "Virement à faire à TotalEnergies Marketing Tunisie :")
        texte += "".join("<br>• <b>%s DT</b> — motif « %s »" % (dt(x["verdict"]["montant"]), motif_virement(x["carte"]))
                         for x in a_virer)
        texte += ("<br>%s %s : <b>%s</b>"
                  "<br>Ne saisissez pas de dépense pour ce virement : une fois la demande de recharge déposée sur le "
                  "portail, il est comptabilisé tout seul (Banque › Cartes carburant)."
                  % (biat["banque"], biat["agence"], biat["rib"]))
    return texte


MESSAGE_SANS_ROBOT = ("le service bancaire n’a pas encore le robot des cartes carburant (mise à jour du service à "
                      "installer sur le serveur)")


class ServiceSansRobot(RuntimeError):
    """Le service répond, mais ne connaît pas encore `/jobs/total/cartes` (code poussé avant le service)."""


def refus_de_connexion(erreur) -> bool:
    """L'échec vient-il du portail qui a REFUSÉ la connexion du robot ? Pur."""
    return "connexion refusee" in str(erreur or "").lower() or "TotalConnexionRefusee" in str(erreur or "")


# ── Ce qui touche Frappe ─────────────────────────────────────────────────────

def reglages() -> dict:
    lus = frappe.db.get_value(REGLAGES, REGLAGES, ["total_cartes_actif", "total_seuil_defaut", "total_recharge_defaut"],
                              as_dict=True) or {}
    return {"actif": bool(frappe.utils.cint(lus.get("total_cartes_actif"))),
            "seuil": _nombre(lus.get("total_seuil_defaut")) or SEUIL_DEFAUT,
            "recharge": _nombre(lus.get("total_recharge_defaut")) or RECHARGE_DEFAUT}


def etat_passage() -> dict:
    """La trace du dernier passage, lue EN BASE (comme `bank.biat.dernier_releve`) : le cache des valeurs par défaut
    survit à un rollback et rendrait une suspension qui n'a jamais été enregistrée."""
    try:
        brut = frappe.db.sql("select defvalue from `tabDefaultValue` where parent = '__global' and defkey = %s limit 1",
                             CLE_ETAT)
        return json.loads((brut[0][0] if brut else None) or "{}")
    except Exception:
        return {}


def _noter_passage(**valeurs) -> dict:
    etat = {**etat_passage(), **valeurs}
    frappe.db.set_global(CLE_ETAT, json.dumps(etat, ensure_ascii=False, default=str))
    return etat


def lever_suspension() -> dict:
    return _noter_passage(suspendu=0, motif="")


def ranger(lu: dict) -> dict:
    """Range une lecture du service (`GET /total/cartes/latest`). Idempotent : relire la même lecture ne crée rien.
    Une carte nouvelle est suivie d'office si elle est utilisable. -> compteurs."""
    lu_le = heure_du_site(lu.get("lu_le"), frappe.utils.get_system_timezone()) or frappe.utils.now()
    out = {"cartes": 0, "nouvelles": 0, "releves": 0, "recharges": 0, "lu_le": lu_le}
    demandes = {str(d.get("demande")): d for d in lu.get("demandes") or []}
    for c in lu.get("cartes") or []:
        numero = str(c.get("numero") or "").strip()
        if not numero:
            continue
        out["cartes"] += 1
        valeurs = {"nom_portail": c.get("nom"), "matricule": c.get("matricule"), "ancien_numero": c.get("ancien_numero"),
                   "etat_portail": c.get("etat"), "valide": 1 if c.get("valide") else 0, "lu_le": lu_le}
        if c.get("solde") is not None and c.get("solde_le"):
            valeurs.update(solde=_nombre(c.get("solde")), solde_le=str(c.get("solde_le")).replace("T", " "))
        if frappe.db.exists(DOCTYPE_CARTE, numero):
            frappe.db.set_value(DOCTYPE_CARTE, numero, valeurs, update_modified=False)
        else:
            frappe.get_doc({"doctype": DOCTYPE_CARTE, "numero": numero, "suivie": 1 if c.get("valide") else 0,
                            **valeurs}).insert(ignore_permissions=True)
            out["nouvelles"] += 1
        dernier = frappe.db.get_value(DOCTYPE_RELEVE, {"carte": numero}, ["solde", "etat", "lu_le"], as_dict=True,
                                      order_by="lu_le desc")
        if releve_a_garder(dernier, valeurs.get("solde") if "solde" in valeurs else None, c.get("etat"), lu_le) \
                and not frappe.db.exists(DOCTYPE_RELEVE, {"carte": numero, "lu_le": lu_le}):
            frappe.get_doc({"doctype": DOCTYPE_RELEVE, "carte": numero, "lu_le": lu_le, "solde": valeurs["solde"],
                            "etat": c.get("etat")}).insert(ignore_permissions=True)
            out["releves"] += 1
    for r in lu.get("recharges") or []:
        demande, carte = str(r.get("demande") or "").strip(), str(r.get("carte") or "").strip()
        if not demande or not carte or not frappe.db.exists(DOCTYPE_CARTE, carte):
            continue
        d = demandes.get(demande) or {}
        valeurs = {"demande": demande, "carte": carte, "date_demande": str(r.get("date") or d.get("date") or "").replace("T", " ") or None,
                   "mode": r.get("mode") or d.get("mode"), "montant": _nombre(r.get("montant")), "etat": r.get("etat"),
                   "etat_demande": d.get("etat"), "montant_demande": _nombre(d.get("montant")),
                   "frais_demande": _nombre(d.get("frais")), "total_demande": _nombre(d.get("total")), "motif": d.get("motif")}
        cle = "%s-%s" % (demande, carte)
        if frappe.db.exists(DOCTYPE_RECHARGE, cle):
            # Le moment où Total crédite la carte : la vérification mensuelle du compte en a besoin (`carburant.controle`).
            # Seul un PASSAGE à « Rechargée » est daté : une recharge déjà faite à sa première lecture reste sans date.
            avant = frappe.db.get_value(DOCTYPE_RECHARGE, cle, ["etat", "rechargee_le"], as_dict=True) or {}
            if vient_d_etre_rechargee(avant.get("etat"), valeurs["etat"], avant.get("rechargee_le")):
                valeurs["rechargee_le"] = lu_le
            frappe.db.set_value(DOCTYPE_RECHARGE, cle, valeurs, update_modified=False)
        else:
            frappe.get_doc({"doctype": DOCTYPE_RECHARGE, "cle": cle, **valeurs}).insert(ignore_permissions=True)
            out["recharges"] += 1
    return out


def rafraichir(timeout: int = 600, force: bool = False) -> dict:
    """Demande au robot de lire le portail, puis range la lecture. Un refus de connexion SUSPEND les passages
    automatiques (un compte se verrouille à force d'essais) jusqu'à « Réessayer » sur la page."""
    import requests

    from bank_retenue_sync.bank import movements as mv

    etat = etat_passage()
    if etat.get("suspendu") and not force:
        raise RuntimeError(MESSAGE_SUSPENDU)
    try:
        try:
            job = mv.start_job("/jobs/total/cartes", {})
        except requests.HTTPError as e:
            if getattr(e.response, "status_code", None) == 404:
                raise ServiceSansRobot(MESSAGE_SANS_ROBOT) from e
            raise
        mv.wait_job(job, timeout=timeout)
        r = requests.get(mv._base_url() + "/total/cartes/latest", headers=mv._headers(), timeout=60)
        r.raise_for_status()
        out = ranger(r.json() or {})
    except Exception as e:
        _noter_passage(dernier_essai=frappe.utils.now(), reussi=0, erreur=str(e)[:300],
                       **({"suspendu": 1, "motif": str(e)[:300]} if refus_de_connexion(e) else {}))
        frappe.db.commit()
        raise
    _noter_passage(dernier_essai=frappe.utils.now(), dernier_succes=frappe.utils.now(), reussi=1, erreur="",
                   suspendu=0, motif="")
    return out


def _cartes() -> list:
    return frappe.get_all(DOCTYPE_CARTE, fields=["name", "numero", "nom_portail", "matricule", "suivie", "vehicule",
                                                 "conducteur", "seuil", "montant_recharge", "etat_portail", "valide",
                                                 "solde", "solde_le", "lu_le", "alerte_le", "ordre_virement",
                                                 "ordre_le", "ordre_montant", "ordre_statut", "ordre_detail"],
                          order_by="numero")


def _recharges(depuis=None) -> list:
    filtres = {"date_demande": [">=", depuis]} if depuis else {}
    return frappe.get_all(DOCTYPE_RECHARGE, filters=filtres, fields=["demande", "carte", "date_demande", "mode", "montant",
                                                                    "etat", "etat_demande", "frais_demande", "motif",
                                                                    "rechargee_le"],
                          order_by="date_demande desc", limit_page_length=500)


def _destinataires() -> list:
    from bank_retenue_sync.bank.cartes import _destinataires as gestionnaires
    return gestionnaires()


def _poser_notification(user: str, sujet: str, message: str):
    frappe.get_doc({"doctype": "Notification Log", "for_user": user, "type": "Alert", "subject": sujet,
                    "email_content": message}).insert(ignore_permissions=True)


def alerter(maintenant: datetime | None = None) -> dict:
    """Prévient les gestionnaires pour les cartes suivies passées sous leur seuil (ou bloquées). Une alerte à
    l'entrée, un rappel tous les deux jours, plus rien dès qu'une recharge est en cours ou créditée."""
    maintenant = maintenant or frappe.utils.now_datetime()
    regl = reglages()
    recharges = _recharges(maintenant - timedelta(days=JOURS_VIREMENT_SANS_RECHARGE + 2))
    a_dire, calmes = [], []
    for c in _cartes():
        v = verdict(c, reglage(c, regl["seuil"], regl["recharge"]), recharges, maintenant)
        if doit_alerter(v["niveau"], c.get("alerte_le"), maintenant):
            a_dire.append({"carte": c, "verdict": v})
        elif v["niveau"] in ("ok", "en_cours", "non_suivie") and c.get("alerte_le"):
            calmes.append(c["name"])
    for nom in calmes:                                  # la prochaine baisse redonnera une alerte immédiate
        frappe.db.set_value(DOCTYPE_CARTE, nom, "alerte_le", None, update_modified=False)
    if not a_dire:
        return {"statut": "rien à dire", "cartes": 0}
    montants = [_nombre(x["verdict"].get("montant")) for x in a_dire if x["verdict"]["niveau"] == "a_recharger"]
    a_virer = sum(montants)
    sujet = "%s — %s" % (SUJET_ALERTE, sujet_alerte([x["verdict"] for x in a_dire]))
    message = message_alerte(a_dire)
    destinataires = _destinataires()
    for user in destinataires:
        _poser_notification(user, sujet, message)
    for x in a_dire:
        frappe.db.set_value(DOCTYPE_CARTE, x["carte"]["name"], "alerte_le", maintenant, update_modified=False)
    oublies = [x for x in a_dire if x["verdict"]["niveau"] in ("a_approuver", "a_verifier")]
    if oublies:                                         # le rappel d'un virement oublié passe aussi sur Raven
        from bank_retenue_sync.carburant import ordre
        ordre.prevenir_raven([{"carte": nom_court(x["carte"]), "montant": x["verdict"].get("montant"), "motif": motif_virement(x["carte"]),
                               "statut": x["verdict"]["niveau"], "detail": x["verdict"].get("texte")} for x in oublies], rappel=True)
    return {"statut": "alerte posée", "cartes": len(a_dire), "a_virer": a_virer, "destinataires": destinataires}


def passage() -> dict:
    """Le passage planifié : lecture du portail puis alerte. Ne fait rien si le réglage est décoché ou si le
    robot est suspendu (un refus de connexion ne se retente pas tout seul)."""
    if not reglages()["actif"]:
        return {"statut": "désactivé"}
    if etat_passage().get("suspendu"):
        return {"statut": "suspendu"}
    try:
        lecture = rafraichir()
    except ServiceSansRobot:
        return {"statut": "service pas à jour"}             # ni erreur ni bruit : l'écran le dit
    return {"statut": "lu", "lecture": lecture, "depots": deposer_demandes(), "virements": comptabiliser_virements(),
            "ordres": preparer_virements(), "alerte": alerter(), "controle": controler_le_compte()}


def deposer_demandes() -> dict:
    """Les virements BIAT partis chez Total qui n'ont pas encore leur demande de recharge (`carburant.depot`).
    Jamais fatal : un incident de dépôt ne doit ni cacher la lecture des soldes ni retenir l'alerte."""
    try:
        from bank_retenue_sync.carburant import depot
        return depot.passage()
    except Exception as e:
        frappe.log_error(title="Recharges Total : dépôt des demandes", message=frappe.get_traceback())
        return {"statut": "erreur", "erreur": str(e)[:200]}


def preparer_virements() -> dict:
    """Le virement BIAT de chaque carte passée sous son seuil, préparé par le robot et laissé à valider
    (`carburant.ordre`). AVANT l'alerte : elle dira « à valider » plutôt que « à faire ». Jamais fatal."""
    try:
        from bank_retenue_sync.carburant import ordre
        return ordre.passage()
    except Exception as e:
        frappe.log_error(title="Recharges Total : virement préparé", message=frappe.get_traceback())
        return {"statut": "erreur", "erreur": str(e)[:200]}


def controler_le_compte() -> dict:
    """La vérification mensuelle du compte « Carte Total » contre les soldes réels (`carburant.controle`) : prévient
    une fois si l'écart dépasse le seuil. Jamais fatal."""
    try:
        from bank_retenue_sync.carburant import controle
        return controle.alerter()
    except Exception as e:
        frappe.log_error(title="Recharges Total : vérification du compte", message=frappe.get_traceback())
        return {"statut": "erreur", "erreur": str(e)[:200]}


def comptabiliser_virements() -> list:
    """Les virements émis que le portail désigne comme des recharges (`carburant.virement`). Jamais fatal : un
    incident de comptabilisation ne doit ni cacher la lecture des soldes ni retenir l'alerte."""
    try:
        from bank_retenue_sync.carburant import virement
        return virement.comptabiliser()
    except Exception:
        frappe.log_error(title="Recharges Total : virements", message=frappe.get_traceback())
        return []
