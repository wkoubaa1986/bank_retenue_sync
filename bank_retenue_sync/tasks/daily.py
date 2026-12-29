"""Taches planifiees.

Chaque tache est gardee par le coupe-circuit `Bank Retenue Sync Settings.enabled`, isolee par un
try/except global et journalisee : un incident cote service bancaire ne doit jamais faire echouer
le scheduler du site.

Les taches qui pilotent un navigateur via tej-bank-service (verification bancaire, factures
email, carte, certificats RAS) sont en DEUX temps : le tick planifie (`<nom>`) met le vrai
travail (`<nom>_job`) en file sur la queue `long` — cf. `_dispatch` pour le pourquoi.

Aucune tache ne SOUMET quoi que ce soit. Les ecritures restent en brouillon tant que
`auto_submit_journal_entries` n'est pas coche.
"""
from __future__ import annotations

import frappe


def _enabled() -> bool:
    try:
        return bool(frappe.db.get_single_value("Bank Retenue Sync Settings", "enabled"))
    except Exception:
        return False


def _safe(nom, fn):
    if not _enabled():
        return None
    try:
        out = fn()
        frappe.db.commit()
        return out
    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(f"tache {nom} echouee\n{e}", "brs scheduler")
        return None


def _dispatch(nom: str, timeout: int = 3600):
    """Le tick du scheduler ne fait que METTRE EN FILE le vrai travail, sur la queue `long`.

    POURQUOI : les jobs de frequence « Cron » partent sur la queue default de Frappe, tuee a
    300 s (`ScheduledJobType.get_queue_name` ne reserve la queue long qu'aux frequences
    « Long »/« Maintenance »). Or un passage bancaire complet pilote un navigateur a travers
    tej-bank-service : plusieurs minutes des que le portail rame. Constate en prod le
    2026-08-21 : TOUS les passages du jour tues en plein vol (« Task exceeded maximum timeout
    value (300 seconds) »), import parfois commite mais classification et creations jamais
    atteintes. Le tick, lui, revient en quelques millisecondes.

    `job_id` + `deduplicate` : un passage encore en cours ou deja en file n'est pas double par
    le tick suivant — sept crons par jour ne peuvent pas s'empiler quand la banque est lente.
    """
    if not _enabled():
        return None
    frappe.enqueue("bank_retenue_sync.tasks.daily." + nom + "_job",
                   queue="long", timeout=timeout,
                   job_id="brs-" + nom, deduplicate=True)
    return "en file (long)"


def factures_email():
    """Factures recues par email : Total, Aramex, note d'honoraire comptable.

    Chacune est lue sur son PDF (extraction OpenAI) et comptabilisee avec ses montants REELS —
    HT, TVA, timbre, retenue a la source. C'est ce qui la rend superieure a une regle calendaire,
    qui devrait deviner ces composantes. L'idempotence tient au numero de reference periodise
    (« Facture Aramex MM-YYYY »), donc relire la meme boite ne cree rien deux fois.
    """
    return _dispatch("factures_email")


def factures_email_job():
    from bank_retenue_sync import orchestrator

    return _safe("factures_email", lambda: orchestrator.run_email_ingestion())


def paiements_carte():
    """Paiements de la carte technologique, lus au releve de CARTE et non au releve bancaire.

    Une fois par jour suffit : la carte sert a la publicite en ligne, dont les debits arrivent
    par vagues de quelques lignes. L'idempotence tient au numero de paiement, donc un passage
    supplementaire ne cree jamais de doublon.
    """
    return _dispatch("paiements_carte")


def paiements_carte_job():
    from bank_retenue_sync import orchestrator

    return _safe("paiements_carte", lambda: orchestrator.run_cartes())


def cartes_carburant():
    """Cartes carburant TotalEnergies : soldes lus sur le portail de recharge, alerte sous le seuil (22/12/2026).

    Deux passages par jour, dans les creux du robot (6h50, 13h50). Lecture seule : rien n'est paye ni demande.
    """
    return _dispatch("cartes_carburant", timeout=900)


def cartes_carburant_job(manuel: int = 0):
    """`manuel` : demande par le bouton « Actualiser » de la page — lit meme si le passage automatique est decoche.
    Dans tous les cas la page cesse d'attendre a la fin (`en_cours` retombe), reussite ou non."""
    from bank_retenue_sync.carburant import total

    def travail():
        if manuel:
            try:
                return {"statut": "lu", "lecture": total.rafraichir(), "depots": total.deposer_demandes(),
                        "virements": total.comptabiliser_virements(), "ordres": total.preparer_virements(),
                        "alerte": total.alerter(), "controle": total.controler_le_compte()}
            except total.ServiceSansRobot:
                return {"statut": "service pas a jour"}
        return total.passage()

    try:
        return _safe("cartes_carburant", travail)
    finally:
        try:
            total._noter_passage(en_cours=0)
            frappe.db.commit()
        except Exception:
            pass


def verification_bancaire():
    """Passage de verification : releve + solde + identification + ecritures qui en decoulent.

    Tourne SEPT fois par jour — 5h, 7h, 9h, 11h, 13h, 15h et 17h (5h et 7h ajoutees le
    2026-08-21). Chaque passage est complet et idempotent : l'import n'insere que l'inconnu,
    la classification reprend tout le registre, et
    l'ecriture mensuelle de frais est recalculee depuis zero puis refaite seulement si son total
    a change. Un passage sans nouveaute ne laisse aucune trace comptable.
    """
    # un passage precedent reste « en cours » trop longtemps a ete tue : on le dit avant d'en lancer un autre
    if _enabled():
        try:
            from bank_retenue_sync.tasks import passages
            passages.surveiller()
        except Exception as e:
            frappe.log_error(f"surveillance des passages echouee\n{e}", "brs verification")
    return _dispatch("verification_bancaire")


def verification_bancaire_job(declencheur: str = "planifié"):
    """Le vrai passage, sur la queue `long` — journalise dans `BRS Sync Run` (14/10/2026 : le passage
    de 15h s'etait arrete sans laisser aucune trace, cf. tasks/passages).

    Zitouna, PUIS la BIAT (releve si le robot est actif, encaissement des remises et des virements,
    classement), dans la MEME fiche de passage : une connexion refusee par le portail BIAT, un code SMS
    redemande ou un encaissement non soumis y apparaissent comme une etape en erreur, et declenchent la meme
    notification. La BIAT passe meme si Zitouna a echoue ; son echec ne touche pas au passage Zitouna."""
    from bank_retenue_sync import orchestrator
    from bank_retenue_sync.tasks import passages

    if not _enabled():
        return None
    try:
        nom = passages.ouvrir(declencheur)
    except Exception as e:
        frappe.log_error(f"ouverture du journal de passage echouee\n{e}", "brs verification")
        out = _safe("verification_bancaire", lambda: orchestrator.run_verification_bancaire())
        biat = _passage_biat()
        if out is not None:
            out["tpe_zitouna"] = _passage_tpe_zitouna(biat)
        return out
    try:
        out = orchestrator.run_verification_bancaire()
        frappe.db.commit()
    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(f"tache verification_bancaire echouee\n{e}", "brs scheduler")
        biat = _passage_biat()
        # La BIAT peut avoir rouvert une remise même si l'import Zitouna a échoué.
        passages.fermer(nom, out={"biat": biat}, exception=e)
        return None
    out["biat"] = _passage_biat()
    out["tpe_zitouna"] = _passage_tpe_zitouna(out["biat"])
    passages.fermer(nom, out=out)
    _demander_recharges_total()
    return out


def _passage_tpe_zitouna(biat):
    """Les autorisations du relevé BIAT ont priorité sur les rapprochements par somme."""
    from bank_retenue_sync.bank import tpe_zitouna

    if biat.get("cartes_non_lues") or (biat.get("erreur") and "cartes" not in biat):
        return "Rapprochement différé, relevé monétique BIAT indisponible."
    try:
        out = tpe_zitouna.traiter()
        frappe.db.commit()
        return out
    except tpe_zitouna.BaseIndisponible as exc:
        return {"erreur": str(exc)}
    except Exception:
        frappe.db.rollback()
        frappe.log_error(title="Cartes Zitouna", message=frappe.get_traceback())
        return {"erreur": "Échec du rapprochement des cartes Zitouna. Consulter le journal des erreurs."}


def _demander_recharges_total():
    """Apres le releve BIAT : un virement parti chez TotalEnergies recoit sa demande de recharge (22/12/2026).
    Mis en file a part : le robot du portail Total prend son temps, et son incident ne touche pas au passage."""
    try:
        frappe.enqueue("bank_retenue_sync.tasks.daily.recharges_total_job", queue="long", timeout=1800,
                       job_id="brs-recharges_total", deduplicate=True)
    except Exception as e:
        frappe.log_error(f"mise en file des recharges Total echouee\n{e}", "brs scheduler")


def recharges_total_job():
    from bank_retenue_sync.carburant import depot, ordre

    def travail():
        # D'abord l'etat des virements prepares (valide ? refuse ?), relu avec le releve ; puis les demandes.
        return {"ordres": ordre.suivre(), "depots": depot.passage()}

    return _safe("recharges_total", travail)


def _passage_biat() -> dict:
    """Le passage BIAT, resume pour le journal. Ne leve jamais."""
    from bank_retenue_sync.bank.tpe_zitouna import BaseIndisponible

    try:
        from bank_retenue_sync.bank import biat

        out = biat.passage(valider_import=True) or {}
        frappe.db.commit()
        return biat.resume_passage(out)
    except BaseIndisponible as exc:
        return {"erreur": str(exc)}
    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(f"passage BIAT echoue\n{frappe.get_traceback()}", "brs scheduler")
        return {"erreur": str(e)[:300]}


def sync_bancaire():
    """Export bancaire -> registre -> classification. Ne cree aucune ecriture."""
    from bank_retenue_sync import orchestrator
    return _safe("sync_bancaire", lambda: orchestrator.run_identification(refresh=True))


def depenses_recurrentes():
    """Depenses parametrees declenchees par le releve, en brouillon."""
    from bank_retenue_sync import orchestrator
    return _safe("depenses_recurrentes", lambda: orchestrator.run_depenses_recurrentes())


def depenses_calendaires():
    """Salaires et loyer : ecritures anticipees a date fixe, avec leur ordre de paiement."""
    from bank_retenue_sync import orchestrator
    return _safe("depenses_calendaires", lambda: orchestrator.run_calendrier())


def contrats_financement():
    """Echeances de pret et de leasing detectees au releve."""
    from bank_retenue_sync import orchestrator
    return _safe("contrats_financement", lambda: orchestrator.run_contrats())


def confirmation_ordres():
    """Confirme par la banque les ordres de paiement en attente."""
    from bank_retenue_sync import orchestrator
    return _safe("confirmation_ordres", lambda: orchestrator.run_ordres())


def audit_quotidien():
    """Rapport des depenses sans ecriture. Constat pur."""
    from bank_retenue_sync import orchestrator
    return _safe("audit_quotidien", lambda: orchestrator.run_audit_depenses())


def depots_tej():
    """Depots de certificats EMIS que TEJ n'a pas encore analyses.

    ⚠️ C'EST LA SECONDE MOITIE DE L'EMISSION, ET ELLE NE PEUT PAS ETRE SYNCHRONE. Le clic sur
    « Valider » enregistre un depot ; le certificat et sa reference n'existent que lorsque TEJ
    l'analyse, quand il veut. Faire attendre le job de creation bloquerait le worker unique du
    service pour tous les autres flux — le contrat le dit explicitement et rend, pour cette
    raison, un corps de suivi tout pret.

    Lecture seule : la route de statut ne resoumet rien, la rappeler est sans risque. Plusieurs
    passages par jour, parce qu'un fournisseur attend son certificat et qu'un depot analyse le
    matin n'a aucune raison d'attendre le lendemain.
    """
    from bank_retenue_sync.tej import emis, emis_journal

    def _suivre():
        res = emis.verifier_depots()
        # La file des retenues de caisse ne sait rien des depots : sans ce report, une ligne
        # resterait « À émettre » (ou sur un numero de depot) alors que le certificat existe —
        # jusqu'a ce que quelqu'un ouvre l'ecran, seul autre endroit qui rapatrie.
        res["rapatries"] = emis_journal.rapatrier_certificats()
        return res

    return _safe("depots_tej", _suivre)


def depots_tej_recents():
    """Le verdict d'une emission qu'on vient de lancer, sans attendre le passage regulier.

    Toutes les cinq minutes, et pour rien la plupart du temps : une seule requete locale dit
    s'il y a un depot soumis depuis moins de deux heures que TEJ n'a pas encore tranche et dont
    c'est le tour (cinq minutes la premiere demi-heure, un quart d'heure ensuite). S'il y en a
    un, on relit le portail (lecture seule) — c'est ce qui fait passer le bandeau de l'ecriture
    de « dépôt en analyse » a « certificat émis » pendant qu'on est encore devant.
    """
    from bank_retenue_sync.tej import depot

    if not _enabled() or not depot.recents_a_suivre():
        return None
    # Sur la queue `long`, comme tout ce qui pilote le navigateur du service : chaque lecture
    # peut prendre trois minutes, et le tick du scheduler est tue a 300 s.
    return _dispatch("depots_tej_recents", timeout=1500)


def depots_tej_recents_job():
    from bank_retenue_sync.tej import emis, emis_journal

    def _suivre():
        res = emis.verifier_depots_recents()
        res["rapatries"] = emis_journal.rapatrier_certificats()
        return res

    return _safe("depots_tej_recents", _suivre)


def export_emis():
    """L'export des certificats EMIS, regenere une fois par jour sur le portail.

    Le recap des retenues d'achat lit le dernier export que le service detient : un certificat
    cree A LA MAIN sur le portail n'y apparaissait qu'a la prochaine soumission reelle depuis
    l'app — c'est-a-dire jamais, tant que personne n'emettait. Un passage quotidien suffit :
    les certificats manuels se comptent par mois, et chaque regeneration coute un job
    Playwright sur le worker unique du service.
    """
    return _dispatch("export_emis")


def export_emis_job():
    from bank_retenue_sync.tej import emis

    return _safe("export_emis", lambda: emis.certificats_emis(rafraichir=True))


def certificats_ras():
    """Certificats de retenue a la source recus du portail TEJ.

    Une fois par jour, et sans demander de nouveau scraping : le portail est alimente par nos
    CLIENTS, quelques fois par mois. L'empreinte du fichier fait le reste — un export identique a
    celui de la veille s'arrete avant tout traitement. Le rapprochement, lui, est rejoue a chaque
    passage : une facture saisie hier peut expliquer un certificat d'avant-hier.
    """
    return _dispatch("certificats_ras")


def certificats_ras_job():
    from bank_retenue_sync import orchestrator

    return _safe("certificats_ras", lambda: orchestrator.run_certificats_ras())


def certificats_ras_refresh():
    """Un NOUVEL export du portail, demande tout seul (15/10/2026).

    Le passage quotidien ne relit que l'export que le service detient deja ; un nouvel export ne
    partait que du bouton « Demander un nouveau releve » — clique trois fois en tout, la derniere
    le 8 septembre : au 15 octobre, le dernier certificat connu datait du 24 aout et toute retenue
    posterieure passait « sans certificat » a tort. Chaque nuit a 04:00, quand la plateforme est
    au calme (decision utilisateur). Un scraping dure des minutes : queue longue, comme les
    passages banque.
    """
    return _dispatch("certificats_ras_refresh", timeout=3600)


def certificats_ras_refresh_job():
    from bank_retenue_sync import orchestrator
    from bank_retenue_sync.tej import notification

    out = _safe("certificats_ras_refresh", lambda: orchestrator.run_certificats_ras(refresh=1))
    # Bilan Raven du passage de nuit (09/11/2026) : termine ou echoue (`out` vaut None quand la tache a
    # leve, _safe l'a journalise), nouveaux certificats, sans ecriture, relais TEJ. Jamais fatal.
    notification.notifier_passage(out)
    return out


def bilan_ras_hebdo():
    """Lundi 09:00 (heure de Tunis) : le bilan de la retenue a la source vente par e-mail aux System
    Managers (cf. tej/bilan_hebdo). Les appels aux clients, eux, se font le mardi depuis la page
    (onglet « A reclamer »), pas par une liste. Rapide : lecture seule, pas de portail."""
    from bank_retenue_sync.tej import bilan_hebdo

    return _safe("bilan_ras_hebdo", bilan_hebdo.envoyer)
