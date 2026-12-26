"""Cartes carburant TotalEnergies — le virement BIAT PRÉPARÉ par le robot (22/12/2026).

Demande de Wassim : « le virement est fait automatiquement et préparé, je n'ai qu'à valider via le téléphone ».

Quand une carte suivie passe sous son seuil, ERPNext demande au service bancaire de PRÉPARER le virement de sa
recharge vers TotalEnergies : le robot le saisit dans MyBIAT et le soumet SANS le valider. La validation reste à
Wassim, dans l'application mobile MyBIAT Corporate. Une fois le virement parti, la suite est déjà automatique
(`carburant.depot` : demande de recharge avec l'avis de la banque, puis écriture).

Règles :
  - UN virement par carte, avec le motif qui dit la carte (« Recharge carte 000300 ») ;
  - jamais deux virements pour la même recharge : tant qu'un virement attend sa validation, ou qu'un virement
    validé n'a pas encore rechargé la carte, rien de nouveau n'est préparé (`total.ordre_qui_retient`) ;
  - un virement refusé sur le téléphone n'est pas représenté tout seul : c'est une décision ;
  - une soumission restée sans réponse n'est jamais rejouée : l'écran demande de vérifier dans MyBIAT ;
  - l'état de chaque virement est relu dans MyBIAT à chaque relevé BIAT (`suivre`), y compris pour un virement
    fait à la main avec le bon motif ;
  - le compte bénéficiaire, les plafonds et l'interdiction d'approuver sont tenus par le service lui-même.

Les règles (fonctions pures, en haut) se testent sans site.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

import frappe

from bank_retenue_sync.carburant import depot
from bank_retenue_sync.carburant import total as T

JOURS_REFUS = 5                 # après un refus sur le téléphone : pas de nouveau virement automatique
HEURES_APRES_ERREUR = 20        # après un incident (rien n'est parti) : un seul nouvel essai automatique par jour
VIREMENTS_PAR_PASSAGE = 3
ETATS_MORTS = ("REJECTED", "CANCELLED", "CANCELED", "CANCELLATION_PENDING", "CONFIRMATION_DECLINED", "EXPIRED",
               "DELETED", "DRAFT")
ETATS_PAYES = ("PROCESSED", "ACCEPTED")
BOT_RAVEN = "Banque Bot"
MESSAGE_SANS_SERVICE = ("le service bancaire n’a pas encore le virement préparé par le robot (mise à jour du service "
                        "à installer sur le serveur)")


class ServiceSansOrdres(Exception):
    """Le service bancaire joint ne connaît pas encore les ordres de virement de la BIAT."""


# ---------------------------------------------------------------------------
# Règles pures
# ---------------------------------------------------------------------------

def rib_biat_de_total() -> str:
    """Le compte BIAT de TotalEnergies : un virement BIAT → BIAT, sans délai interbancaire."""
    return depot.chiffres(next(r["rib"] for r in T.RIB_TOTAL if r["banque"] == "BIAT"))


def statut_de(ordre: dict) -> str:
    """L'état d'un ordre de MyBIAT, en un mot : `execute`, `refuse` ou `a_approuver`."""
    statut, banque = str(ordre.get("statut") or "").upper(), str(ordre.get("statut_banque") or "").upper()
    if statut in ETATS_MORTS or banque in ETATS_MORTS:
        return "refuse"
    if statut in ETATS_PAYES:
        return "execute"
    return "a_approuver"


def instant(valeur, fuseau: str) -> datetime | None:
    """'2026-12-22T11:24:30.640524500Z' (MyBIAT, UTC, neuf décimales) -> l'heure du site."""
    texte = re.sub(r"(\.\d{6})\d+", r"\1", str(valeur or "").strip())
    lu = T.heure_du_site(texte, fuseau)
    return T._quand(lu) if lu else None


def ordre_de_la_carte(carte: dict, ordres: list, cartes: list) -> dict | None:
    """Le plus récent ordre de MyBIAT parti vers un compte de Total dont la description désigne CETTE carte —
    préparé par le robot ou fait à la main, peu importe."""
    siens = [o for o in ordres or []
             if depot.chiffres(o.get("compte_beneficiaire")) in depot.RIBS_TOTAL
             and (depot.carte_du_motif(o.get("motif"), cartes) or {}).get("numero") == carte.get("numero")]
    return max(siens, key=lambda o: str(o.get("cree_le") or "")) if siens else None


def lecture(ordre: dict, fuseau: str) -> dict:
    """Ce qu'on retient d'un ordre sur la fiche de la carte."""
    statut = statut_de(ordre)
    detail = {"execute": "Virement exécuté par la banque (%s)" % (ordre.get("reference") or "référence à venir"),
              "refuse": "Virement refusé ou annulé dans MyBIAT (%s)" % (ordre.get("statut") or ""),
              "a_approuver": "En attente de validation dans l’application MyBIAT Corporate"}[statut]
    return {"ordre_virement": str(ordre.get("ordre") or "")[:140], "ordre_le": instant(ordre.get("cree_le"), fuseau),
            "ordre_montant": T._nombre(ordre.get("montant")), "ordre_statut": statut, "ordre_detail": detail}


def a_reprendre(carte: dict, nouveau: dict) -> bool:
    """La fiche doit-elle prendre cette lecture ? Oui si c'est le même ordre, ou un ordre au moins aussi récent
    que ce que la fiche connaît. L'heure de la fiche est celle de la DEMANDE au robot, donc antérieure à l'ordre
    qu'il crée : deux minutes de marge pour l'écart d'horloge, pas plus — un ordre plus ancien (refusé, par
    exemple) ne doit jamais effacer une tentative en cours."""
    if not nouveau.get("ordre_le"):
        return False
    if carte.get("ordre_virement") and carte.get("ordre_virement") == nouveau.get("ordre_virement"):
        return any(carte.get(k) != nouveau.get(k) for k in ("ordre_statut", "ordre_detail"))
    connu = T._quand(carte.get("ordre_le"))
    return connu is None or nouveau["ordre_le"] >= connu - timedelta(minutes=2)


def peut_preparer_seul(carte: dict, maintenant: datetime) -> bool:
    """Le passage AUTOMATIQUE peut-il préparer un virement pour cette carte, dont le verdict est « à recharger » ?
    Non juste après un refus (c'est une décision) ; une seule nouvelle tentative par jour après un incident."""
    statut, le = carte.get("ordre_statut"), T._quand(carte.get("ordre_le"))
    if not statut or le is None:
        return True
    age = maintenant - le
    if statut == "refuse":
        return age > timedelta(days=JOURS_REFUS)
    if statut == "erreur":
        return age > timedelta(hours=HEURES_APRES_ERREUR)
    return True                 # le reste est déjà retenu par le verdict (`total.ordre_qui_retient`)


def issue_du_job(erreur: str) -> tuple[str, str]:
    """Un job de virement échoué : (`incertain` | `erreur`, ce qu'on écrit sur la fiche)."""
    texte = str(erreur or "")
    if "Incertain" in texte or "soumission partie" in texte or isinstance(erreur, TimeoutError):
        return "incertain", "Le robot n’a pas eu de réponse de MyBIAT : vérifiez « Suivi des virements » avant d’en refaire un."
    court = re.sub(r"^job \S+ \w+ : ", "", texte)
    return "erreur", ("Rien n’est parti : " + court)[:240]


def texte_raven(lignes: list, url: str, rappel: bool = False) -> str:
    """Le message Raven (markdown) : UN virement par carte à valider, ou à vérifier. `lignes` : [{carte, montant,
    motif, statut, detail}] ; vide s'il n'y a rien à faire. Le montant d'abord : c'est ce que montre le téléphone."""
    valider = [x for x in lignes if x["statut"] == "a_approuver"]
    autres = [x for x in lignes if x["statut"] not in ("a_approuver", "execute")]
    out = []
    if valider:
        un = len(valider) == 1
        out.append("%s **%s**" % ("⏳" if rappel else "🏦", ("Virement de %s DT à valider" % T.dt(valider[0]["montant"])) if un
                                  else "%d virements à valider (%s DT)" % (len(valider), " + ".join(T.dt(x["montant"]) for x in valider))))
        out += ["Carte %s, motif « %s »" % (x["carte"], x["motif"]) if un
                else "- %s DT : carte %s, motif « %s »" % (T.dt(x["montant"]), x["carte"], x["motif"]) for x in valider]
        out.append("👉 Ouvrez l’application **MyBIAT Corporate** pour %s valider." % ("le" if un else "les"))
    for x in autres:
        out.append("⚠️ **Virement de %s DT %s** (carte %s) : %s" % (
            T.dt(x["montant"]), "à vérifier" if x["statut"] in ("incertain", "a_verifier") else "non préparé", x["carte"], x["detail"] or ""))
    return "\n\n".join(out + ["[Cartes carburant](%s)" % url]) if out else ""


# ---------------------------------------------------------------------------
# Site
# ---------------------------------------------------------------------------

def actif() -> bool:
    lus = frappe.db.get_value(T.REGLAGES, T.REGLAGES, ["total_cartes_actif", "total_virement_auto"], as_dict=True) or {}
    return bool(frappe.utils.cint(lus.get("total_cartes_actif")) and frappe.utils.cint(lus.get("total_virement_auto")))


def _ordres_du_service() -> list:
    import requests

    from bank_retenue_sync.bank import movements as mv

    r = requests.get(mv._base_url() + "/biat/ordres/latest", headers=mv._headers(), timeout=60)
    if r.status_code == 404:
        raise ServiceSansOrdres(MESSAGE_SANS_SERVICE)
    r.raise_for_status()
    return list((r.json() or {}).get("ordres") or [])


def _ecrire(numero: str, valeurs: dict):
    frappe.db.set_value(T.DOCTYPE_CARTE, numero, valeurs, update_modified=False)


def suivre(ordres: list | None = None) -> dict:
    """Relit dans MyBIAT (dernière lecture du service) où en est le virement de chaque carte. Jamais fatal."""
    try:
        ordres = _ordres_du_service() if ordres is None else ordres
    except ServiceSansOrdres:
        return {"statut": "service pas à jour"}
    except Exception as e:
        return {"statut": "erreur", "erreur": str(e)[:200]}
    fuseau, cartes, changees = frappe.utils.get_system_timezone(), T._cartes(), []
    for c in cartes:
        o = ordre_de_la_carte(c, ordres, cartes)
        if not o:
            continue
        nouveau = lecture(o, fuseau)
        if a_reprendre(c, nouveau):
            _ecrire(c["name"], nouveau)
            changees.append({"carte": c["numero"], "statut": nouveau["ordre_statut"]})
    return {"statut": "lu", "ordres": len(ordres), "changees": changees}


def prevenir_raven(lignes: list, rappel: bool = False) -> dict | None:
    """Le même avis sur Raven (demande du 26/12/2026 : « lorsque le robot a créé des virements à valider »), en message
    direct à celui qui valide (réglage `total_virement_raven`). Son téléphone sonne si Raven y est autorisé. Jamais
    fatal : la notification d'ERPNext est posée à part, avant."""
    from bank_retenue_sync.tej import notification as N

    try:
        qui = N.lire_utilisateurs(frappe.db.get_single_value(T.REGLAGES, "total_virement_raven"))
        texte = texte_raven(lignes, frappe.utils.get_url("/app/cartes-carburant"), rappel)
        if not qui or not texte:
            return None
        res = N.envoyer(texte, qui, N._bot(BOT_RAVEN, "Virements préparés par le robot, à valider — bank_retenue_sync"))
        if res["erreurs"]:
            frappe.log_error(title="Virement Total : message Raven", message="\n".join(res["erreurs"]))
        return res
    except Exception:
        frappe.log_error(title="Virement Total : message Raven", message=frappe.get_traceback())
        return None


def _prevenir(carte: dict, montant: float, statut: str, detail: str):
    court = T.nom_court(carte)
    if statut == "a_approuver":
        sujet = "%s — virement de %s DT à valider" % (T.SUJET_ALERTE, T.dt(montant))
        message = ("Le robot a préparé un virement BIAT de <b>%s DT</b> vers TotalEnergies pour la carte <b>%s</b> "
                   "(motif « %s »).<br><b>Validez-le dans l’application MyBIAT Corporate.</b><br>Après votre "
                   "validation, la demande de recharge est déposée chez Total toute seule, au relevé suivant."
                   % (T.dt(montant), court, T.motif_virement(carte)))
    elif statut == "execute":
        return
    else:
        sujet = "%s — virement de %s DT non préparé" % (T.SUJET_ALERTE, T.dt(montant))
        message = "Carte <b>%s</b> : %s" % (court, frappe.utils.escape_html(detail or ""))
    for user in T._destinataires():
        T._poser_notification(user, sujet, message)
    frappe.db.commit()
    prevenir_raven([{"carte": court, "montant": montant, "motif": T.motif_virement(carte), "statut": statut, "detail": detail}])


def preparer(carte: dict, montant: float, maintenant: datetime | None = None, par: str | None = None,
             timeout: int = 600) -> dict:
    """Fait préparer par le robot LE virement de recharge d'une carte. Écrit l'état sur la fiche AVANT d'appeler le
    service (un incident ne doit jamais faire redemander le même virement) et valide chaque étape en base."""
    import requests

    from bank_retenue_sync.bank import movements as mv

    maintenant = maintenant or frappe.utils.now_datetime()
    numero, montant = carte["numero"], T._nombre(montant)
    _ecrire(numero, {"ordre_statut": "en_preparation", "ordre_le": maintenant, "ordre_montant": montant,
                     "ordre_virement": None, "ordre_detail": "Demandé par %s" % (par or "le passage automatique")})
    frappe.db.commit()
    corps = {"compte_beneficiaire": rib_biat_de_total(), "montant": montant, "motif": T.motif_virement(carte)}
    try:
        job = mv.wait_job(mv.start_job("/jobs/biat/virement", corps), timeout=timeout)
        details = ((job.get("result") or {}).get("details")) or {}
        if not details.get("ordre"):
            raise RuntimeError("soumission partie : le robot n'a pas rendu l'ordre")
        valeurs = lecture(details, frappe.utils.get_system_timezone())
        valeurs["ordre_le"] = valeurs["ordre_le"] or maintenant
        if details.get("deja"):
            valeurs["ordre_detail"] = "Ce virement existait déjà dans MyBIAT : rien de nouveau n’a été soumis. " + valeurs["ordre_detail"]
    except requests.HTTPError as e:
        code = e.response.status_code if e.response is not None else 0
        if code in (404, 405):
            detail = MESSAGE_SANS_SERVICE
        else:
            try:
                detail = str((e.response.json() or {}).get("detail") or e)
            except Exception:
                detail = str(e)
        valeurs = {"ordre_statut": "erreur", "ordre_detail": ("Rien n’est parti : " + detail)[:240]}
    except TimeoutError as e:
        valeurs = dict(zip(("ordre_statut", "ordre_detail"), issue_du_job(e)))
    except Exception as e:
        valeurs = dict(zip(("ordre_statut", "ordre_detail"), issue_du_job(str(e))))
    _ecrire(numero, {**valeurs, "alerte_le": maintenant})
    frappe.db.commit()
    try:
        _prevenir(carte, montant, valeurs["ordre_statut"], valeurs.get("ordre_detail"))
        frappe.db.commit()
    except Exception:
        frappe.log_error(title="Virement Total : notification", message=frappe.get_traceback())
    frappe.logger("brs").info("Virement Total : carte %s, %s DT, %s (%s)", numero, montant, valeurs["ordre_statut"],
                              par or "automatique")
    return {"carte": numero, "montant": montant, "statut": valeurs["ordre_statut"], "detail": valeurs.get("ordre_detail"),
            "ordre": valeurs.get("ordre_virement")}


def _a_recharger(maintenant: datetime) -> list:
    """Les cartes dont le verdict, à l'instant, est « à recharger » : [(carte, montant)]."""
    regl, recharges, out = T.reglages(), T._recharges(maintenant - timedelta(days=T.JOURS_VIREMENT_SANS_RECHARGE + 2)), []
    for c in T._cartes():
        v = T.verdict(c, T.reglage(c, regl["seuil"], regl["recharge"]), recharges, maintenant)
        if v["niveau"] == "a_recharger":
            out.append((c, v["montant"]))
    return out


def passage(maintenant: datetime | None = None) -> dict:
    """Après la lecture des cartes : relit l'état des virements, puis — si le réglage est coché — prépare celui de
    chaque carte passée sous son seuil. Ne lève jamais : un incident est écrit sur la fiche et visible à l'écran."""
    maintenant = maintenant or frappe.utils.now_datetime()
    suivi = suivre()
    frappe.db.commit()
    if not actif():
        return {"statut": "désactivé", "suivi": suivi}
    if suivi.get("statut") != "lu":
        return {"statut": suivi.get("statut"), "suivi": suivi}       # sans l'état des ordres, on ne prépare rien
    prepares = []
    for carte, montant in _a_recharger(maintenant)[:VIREMENTS_PAR_PASSAGE]:
        if not peut_preparer_seul(carte, maintenant):
            continue
        prepares.append(preparer(carte, montant, maintenant))
    return {"statut": "fait", "suivi": suivi, "prepares": prepares}


def preparer_pour(numero: str, par: str | None = None) -> dict:
    """Le bouton « Préparer le virement » : mêmes règles que le passage, pour UNE carte dont le verdict est
    « à recharger ». Un refus ou un incident précédent ne retient pas un geste humain."""
    maintenant = frappe.utils.now_datetime()
    suivre()
    frappe.db.commit()
    trouve = next(((c, m) for c, m in _a_recharger(maintenant) if str(c["numero"]) == str(numero)), None)
    if not trouve:
        frappe.throw("Cette carte n’attend pas (ou plus) de virement.")
    return preparer(trouve[0], trouve[1], maintenant, par=par)
