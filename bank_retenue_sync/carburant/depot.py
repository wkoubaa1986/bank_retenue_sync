"""Cartes carburant Total : la demande de recharge se dépose TOUTE SEULE (demande du 22/12/2026).

CE QUI ÉTAIT À LA MAIN
----------------------
Après le virement, il fallait ouvrir le portail de Total, choisir la carte, taper le montant, la référence du
virement, joindre l'avis de la banque et valider. Sans cette demande, Total ne sait pas quelle carte créditer.
« Bien évidemment ça doit se faire automatiquement » (Wassim, 22/12/2026, après le premier virement BIAT).

COMMENT ON SAIT
---------------
Le libellé du relevé ne dit rien (« Virement tunisie meme banque MYBT… »). Mais MyBIAT garde, pour chaque virement
émis, le COMPTE du bénéficiaire et le MOTIF saisi ; le service les rend avec l'avis PDF du mouvement
(`GET /biat/virements/latest`, `GET /biat/avis/{identifiant}`). Donc :
  - un virement vers un des comptes de TotalEnergies Marketing Tunisie est une recharge — par le compte, jamais
    par le montant (300 ou 700 sont aussi des salaires) ;
  - la carte est celle que le motif désigne (« Recharge carte 000300 » : c'est le motif que l'alerte donne à
    recopier, `total.motif_virement`). Motif muet : la seule carte suivie qui attend exactement ce montant ;
    sinon on ne devine pas, l'écran demande de choisir ;
  - la demande déjà déposée (à la main, ou par un passage précédent) se reconnaît à sa carte, son montant et sa
    date : on ne dépose jamais deux fois. Le service refuse lui aussi un doublon.

Une fois la demande déposée, `carburant.virement` trouve « sa » demande pour ce virement et passe l'écriture
Dr Carte Total / Cr banque. Rien n'est payé ici : le virement est déjà parti.

Seule la BIAT dit le bénéficiaire. Un virement Zitouna (« VIR TN AUTRE BQ ») reste à déposer à la main.
"""
from __future__ import annotations

import base64
import re
from datetime import date, datetime, timedelta

import frappe

from bank_retenue_sync.carburant import total as T
from bank_retenue_sync.carburant.virement import ETATS_ECHEC, _jour, _m, _plat, reference_normalisee

#: Un virement plus ancien ne déclenche plus de dépôt tout seul (on ne dépose pas pour l'historique).
JOURS_VIREMENT = 10
#: La demande d'un virement : déposée au plus tôt tant de jours avant lui, au plus tard tant après.
JOURS_AVANT, JOURS_APRES = 2, 12
#: Avant de déposer, le portail doit avoir été lu depuis moins de tant de minutes (une demande faite à la main
#: entre-temps ne doit pas être doublée).
LECTURE_FRAICHE_MIN = 30
TOLERANCE = 0.005


class ServiceSansVirements(RuntimeError):
    """Le service ne connaît pas encore `/biat/virements/latest` (code poussé avant le service), ou n'a pas
    encore fait de relevé BIAT depuis sa mise à jour."""


# ── Règles pures ─────────────────────────────────────────────────────────────

def chiffres(valeur) -> str:
    return re.sub(r"\D", "", str(valeur or ""))


RIBS_TOTAL = frozenset(chiffres(r["rib"]) for r in T.RIB_TOTAL)


def vers_total(virement: dict) -> bool:
    """Le virement est-il parti sur un compte de TotalEnergies ? Par le compte, jamais par le nom ni le montant."""
    return chiffres(virement.get("compte_beneficiaire")) in RIBS_TOTAL


def carte_du_motif(motif: str, cartes: list) -> dict | None:
    """La carte que le motif désigne : « Recharge carte 000300 AQUA WORLD » -> la carte qui finit par 000300.
    Quatre chiffres au moins, et UNE seule carte possible ; sinon None."""
    groupes = re.findall(r"\d{4,}", str(motif or ""))
    trouvees = {str(c.get("numero")): c for c in cartes or [] for g in groupes if str(c.get("numero") or "").endswith(g)}
    return next(iter(trouvees.values())) if len(trouvees) == 1 else None


def carte_qui_attend(montant: float, cartes: list, verdicts: dict) -> dict | None:
    """Motif muet : la SEULE carte suivie dont le verdict est « à recharger » de ce montant exact."""
    possibles = [c for c in cartes or [] if (verdicts.get(str(c.get("numero"))) or {}).get("niveau") == "a_recharger"
                 and abs(_m((verdicts[str(c.get("numero"))]).get("montant")) - _m(montant)) <= TOLERANCE]
    return possibles[0] if len(possibles) == 1 else None


def demande_du_virement(virement: dict, carte: str, recharges: list, prises: set) -> dict | None:
    """La demande « Virement » déjà déposée pour CE virement : même carte, même montant, autour de sa date, pas
    refusée, et pas déjà prise par un autre virement (deux recharges de 300 de la même carte en dix jours)."""
    jour = _jour(virement.get("date"))
    if not jour:
        return None
    possibles = []
    for r in recharges or []:
        if str(r.get("carte")) != str(carte) or "virement" not in _plat(r.get("mode")):
            continue
        if _plat(r.get("etat")) in ETATS_ECHEC or _plat(r.get("etat_demande")) in ETATS_ECHEC:
            continue
        cle = (str(r.get("demande")), str(r.get("carte")))
        quand = _jour(r.get("date_demande"))
        if cle in prises or not quand or abs(_m(r.get("montant")) - _m(virement.get("montant"))) > TOLERANCE:
            continue
        if jour - timedelta(days=JOURS_AVANT) <= quand <= jour + timedelta(days=JOURS_APRES):
            possibles.append((abs((quand - jour).days), str(r.get("demande")), r))
    return min(possibles, key=lambda x: x[:2])[2] if possibles else None


def decider(virements: list, cartes: list, recharges: list, verdicts: dict, aujourd_hui: date) -> list:
    """Chaque virement parti chez Total, et ce qu'il reste à faire pour lui. Pur.
    -> [{virement, statut, carte?, demande?, raison?, deduite?}] dans l'ordre des dates.
    statuts : `deposee` (la demande existe), `a_deposer`, `a_choisir` (carte non désignée), `carte_bloquee`,
    `sans_avis` (l'avis PDF n'est pas encore là), `ancien` (trop vieux pour un dépôt automatique)."""
    out, prises = [], set()
    for v in sorted((x for x in virements or [] if vers_total(x)), key=lambda x: (str(x.get("date")), str(x.get("reference")))):
        ligne = {"virement": v, "statut": "a_deposer"}
        carte = carte_du_motif(v.get("motif"), cartes)
        if not carte:
            carte = carte_qui_attend(v.get("montant"), cartes, verdicts)
            ligne["deduite"] = bool(carte)
        if not carte:
            ligne.update(statut="a_choisir", raison="le motif « %s » ne désigne aucune carte" % (v.get("motif") or ""))
            out.append(ligne)
            continue
        ligne["carte"] = str(carte.get("numero"))
        deja = demande_du_virement(v, ligne["carte"], recharges, prises)
        jour = _jour(v.get("date"))
        if deja:
            prises.add((str(deja.get("demande")), str(deja.get("carte"))))
            ligne.update(statut="deposee", demande=str(deja.get("demande")),
                         etat=deja.get("etat_demande") or deja.get("etat"))
        elif not jour or (aujourd_hui - jour).days > JOURS_VIREMENT:
            ligne.update(statut="ancien", raison="virement de plus de %d jours : demande à déposer à la main" % JOURS_VIREMENT)
        elif not carte.get("valide"):
            ligne.update(statut="carte_bloquee", raison="carte bloquée chez Total (%s)" % (carte.get("etat_portail") or "état inconnu"))
        elif _m(v.get("montant")) < 1 or len(reference_normalisee(v.get("reference"))) < 6:
            ligne.update(statut="a_choisir", raison="montant ou référence du virement illisible")
        elif not v.get("avis"):
            ligne.update(statut="sans_avis", raison="avis de la banque pas encore téléchargé : au prochain relevé")
        out.append(ligne)
    return out


def textes_du_depot(virement: dict, carte: str) -> dict:
    """Ce que le robot tape sur le portail : le numéro de pièce est la référence bancaire du virement."""
    ref = reference_normalisee(virement.get("reference"))
    jour = _jour(virement.get("date"))
    quand = jour.strftime("%d/%m/%Y") if jour else ""
    return {
        "numero_piece": ref,
        "titre": ("Avis de virement BIAT %s" % quand.replace("/", "-")).strip(),
        "description": "Virement BIAT du %s - %s DT - ref %s - recharge carte %s" % (
            quand, ("%.3f" % _m(virement.get("montant"))).replace(".", ","), ref, carte),
        "fichier_nom": "Avis-virement-BIAT-%s.pdf" % ref,
    }


def resume(ligne: dict) -> dict:
    """Une décision, réduite à ce que l'écran affiche et que l'état garde (pas l'identifiant bancaire brut)."""
    v = ligne["virement"]
    return {k: x for k, x in {
        "identifiant": v.get("identifiant"), "reference": reference_normalisee(v.get("reference")),
        "date": str(v.get("date") or ""), "montant": _m(v.get("montant")), "motif": v.get("motif"),
        "statut": ligne["statut"], "carte": ligne.get("carte"), "demande": ligne.get("demande"),
        "etat": ligne.get("etat"), "raison": ligne.get("raison"), "deduite": ligne.get("deduite") or None,
    }.items() if x not in (None, "")}


# ── Avec le site ─────────────────────────────────────────────────────────────

def actif() -> bool:
    lus = frappe.db.get_value(T.REGLAGES, T.REGLAGES, ["total_cartes_actif", "total_depot_auto"], as_dict=True) or {}
    return bool(frappe.utils.cint(lus.get("total_cartes_actif")) and frappe.utils.cint(lus.get("total_depot_auto")))


def _virements_du_service() -> list:
    import requests

    from bank_retenue_sync.bank import movements as mv

    r = requests.get(mv._base_url() + "/biat/virements/latest", headers=mv._headers(), timeout=60)
    if r.status_code == 404:
        raise ServiceSansVirements("le service bancaire ne rend pas encore les virements émis de la BIAT")
    r.raise_for_status()
    return list((r.json() or {}).get("virements") or [])


def _avis(identifiant: str) -> bytes:
    import requests

    from bank_retenue_sync.bank import movements as mv

    r = requests.get(mv._base_url() + "/biat/avis/" + str(identifiant), headers=mv._headers(), timeout=60)
    r.raise_for_status()
    if r.content[:5] != b"%PDF-":
        raise RuntimeError("l'avis rendu par le service n'est pas un PDF")
    return r.content


def _decisions(virements: list, maintenant: datetime) -> list:
    regl = T.reglages()
    cartes = T._cartes()
    recharges = T._recharges(maintenant - timedelta(days=JOURS_VIREMENT + JOURS_APRES + JOURS_AVANT + 5))
    verdicts = {str(c["numero"]): T.verdict(c, T.reglage(c, regl["seuil"], regl["recharge"]), recharges, maintenant)
                for c in cartes}
    return decider(virements, cartes, recharges, verdicts, maintenant.date())


def _lecture_fraiche(maintenant: datetime) -> bool:
    lu = T._quand(T.etat_passage().get("dernier_succes"))
    return bool(lu and maintenant - lu <= timedelta(minutes=LECTURE_FRAICHE_MIN))


def _inscrire(demande: str, carte: str, montant: float, etat: str, maintenant: datetime):
    """La demande que le robot vient de déposer, rangée comme le portail la rendra à la prochaine lecture
    (même clé) : le passage suivant la voit sans attendre, et ne redépose pas."""
    cle = "%s-%s" % (demande, carte)
    if frappe.db.exists(T.DOCTYPE_RECHARGE, cle):
        return
    frappe.get_doc({"doctype": T.DOCTYPE_RECHARGE, "cle": cle, "demande": demande, "carte": carte,
                    "date_demande": maintenant, "mode": "Virement", "montant": _m(montant), "etat": etat or "Déposée",
                    "etat_demande": etat or "Déposée", "montant_demande": _m(montant), "frais_demande": 0,
                    "total_demande": _m(montant)}).insert(ignore_permissions=True)


def deposer(ligne: dict, maintenant: datetime, timeout: int = 900) -> dict:
    """Fait déposer par le robot la demande d'UN virement (statut `a_deposer`). -> la ligne mise à jour."""
    from bank_retenue_sync.bank import movements as mv

    v, carte = ligne["virement"], ligne["carte"]
    contenu = _avis(v["identifiant"])
    corps = {"carte": carte, "montant": _m(v["montant"]), **textes_du_depot(v, carte),
             "fichier_b64": base64.b64encode(contenu).decode(),
             "idempotency_key": "recharge-total-%s-%s" % (reference_normalisee(v.get("reference")), carte)}
    job = mv.wait_job(mv.start_job("/jobs/total/recharge", corps), timeout=timeout)
    details = ((job.get("result") or {}).get("details")) or {}
    demande = str(details.get("demande") or "").strip()
    if not demande:
        raise RuntimeError("le robot n'a pas rendu le numéro de la demande : vérifier « Suivi Demandes » sur le portail")
    _inscrire(demande, carte, v["montant"], details.get("etat"), maintenant)
    ligne.update(statut="deposee", demande=demande, etat=details.get("etat") or "Déposée",
                 nouvelle=not details.get("deja"))
    return ligne


def _prevenir(deposees: list):
    lignes = ["Demande de recharge déposée chez Total par le robot, avec l’avis de la banque :"]
    for l in deposees:
        lignes.append("• carte …%s : %s DT (virement %s, demande n° %s)%s" % (
            l["carte"][-6:], T.dt(l["virement"].get("montant")), reference_normalisee(l["virement"].get("reference")),
            l["demande"], " — carte déduite du montant, le motif ne la disait pas" if l.get("deduite") else ""))
    lignes.append("Rien à faire : le solde montera quand Total aura traité la demande.")
    sujet = "%s — demande de recharge déposée" % T.SUJET_ALERTE
    for user in T._destinataires():
        T._poser_notification(user, sujet, "\n".join(lignes))


def passage(maintenant: datetime | None = None, virements: list | None = None) -> dict:
    """Le passage automatique, après chaque relevé BIAT : dépose la demande de recharge de chaque virement parti
    chez Total qui n'en a pas. Ne lève pas pour un incident de dépôt (il est noté et visible à l'écran)."""
    if not actif():
        return {"statut": "désactivé"}
    if T.etat_passage().get("suspendu"):
        return {"statut": "suspendu"}
    maintenant = maintenant or frappe.utils.now_datetime()
    try:
        virements = _virements_du_service() if virements is None else virements
    except ServiceSansVirements:
        return {"statut": "service pas à jour"}
    if not any(vers_total(v) for v in virements):
        T._noter_passage(depots=[], depots_le=str(maintenant)[:19])
        return {"statut": "aucun virement vers Total"}
    decisions = _decisions(virements, maintenant)
    if any(d["statut"] == "a_deposer" for d in decisions) and not _lecture_fraiche(maintenant):
        # Une demande faite à la main depuis la dernière lecture ne doit pas être doublée : on relit d'abord.
        try:
            T.rafraichir()
        except T.ServiceSansRobot:
            return {"statut": "service pas à jour"}
        frappe.db.commit()
        decisions = _decisions(virements, maintenant)
    deposees, erreurs = [], []
    for d in decisions:
        if d["statut"] != "a_deposer":
            continue
        try:
            deposer(d, maintenant)
            frappe.db.commit()                          # une demande déposée chez Total ne se perd pas sur un rollback
            if d.get("nouvelle"):
                deposees.append(d)
        except Exception as e:
            frappe.db.rollback()
            d.update(statut="erreur", raison=str(e)[:240])
            erreurs.append(str(e)[:240])
            frappe.log_error(title="Recharge Total : dépôt de la demande", message=frappe.get_traceback())
            if T.refus_de_connexion(e):
                T._noter_passage(suspendu=1, motif=str(e)[:300])
                break
    ecritures = T.comptabiliser_virements() if any(d["statut"] == "deposee" for d in decisions) else []
    if deposees:
        _prevenir(deposees)
    T._noter_passage(depots=[resume(d) for d in decisions], depots_le=str(maintenant)[:19])
    return {"statut": "fait", "deposees": [d["demande"] for d in deposees], "erreurs": erreurs,
            "ecritures": ecritures, "virements": len(decisions)}


def deposer_pour(identifiant: str, carte: str, par: str | None = None) -> dict:
    """Le geste « Choisir la carte » de l'écran : dépose la demande d'UN virement vers Total pour la carte dite.
    Mêmes garde-fous que le passage : virement vers un compte de Total, pas de demande déjà là, avis présent."""
    maintenant = frappe.utils.now_datetime()
    v = next((x for x in _virements_du_service() if str(x.get("identifiant")) == str(identifiant)), None)
    if not v or not vers_total(v):
        frappe.throw("Ce virement n'est pas (ou plus) un virement vers TotalEnergies.")
    fiche = next((c for c in T._cartes() if str(c["numero"]) == str(carte)), None)
    if not fiche or not fiche.get("valide"):
        frappe.throw("Carte inconnue ou bloquée chez Total.")
    if not _lecture_fraiche(maintenant):
        T.rafraichir()
    recharges = T._recharges(maintenant - timedelta(days=JOURS_VIREMENT + JOURS_APRES + JOURS_AVANT + 5))
    deja = demande_du_virement(v, carte, recharges, set())
    if deja:
        frappe.throw("La demande n° %s existe déjà pour cette carte et ce montant." % deja.get("demande"))
    if not v.get("avis"):
        frappe.throw("L'avis de la banque n'est pas encore téléchargé : réessayez après le prochain relevé.")
    ligne = deposer({"virement": v, "statut": "a_deposer", "carte": str(carte)}, maintenant)
    frappe.db.commit()
    T.comptabiliser_virements()
    if par:
        frappe.logger("brs").info("Recharge Total : demande %s déposée pour la carte %s à la demande de %s",
                                  ligne["demande"], carte, par)
    return resume(ligne)
