"""Vérification bancaire sans site. Un commit invalide tous les points de la transaction."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe
from frappe.utils import CallbackManager
from rq.timeouts import JobTimeoutException

from bank_retenue_sync import orchestrator as O
from bank_retenue_sync.bank import classify, registry, solde
from bank_retenue_sync.encaissement import impayes
from bank_retenue_sync.expenses import fees, ordres, reglement
from bank_retenue_sync.tasks import passages


class BaseSimulee:
    def __init__(self):
        self.etat = {}
        self.valide = {}
        self.points = {}
        self.annulations = []
        self.after_commit = CallbackManager()
        self.get_single_value = Mock(return_value=1)

    def count(self, dt, filtres):
        if dt == "BRS Bank Movement":
            return 1
        return int(filtres["encaissement"] == "ENC-BLOQUE")

    def savepoint(self, point):
        self.points[point] = self.etat.copy()

    def rollback(self, *, save_point=None):
        self.annulations.append(save_point)
        if save_point:
            self.etat = self.points[save_point].copy()
        else:
            self.etat = self.valide.copy()
            self.points.clear()
            self.after_commit.reset()

    def commit(self):
        self.valide = self.etat.copy()
        self.points.clear()
        self.after_commit.run()


class TestVerificationBancaire(unittest.TestCase):
    def setUp(self):
        self.db = BaseSimulee()
        self.nettoyages = []
        self.frappe = Mock(db=self.db)
        self.frappe.utils.cint = int
        self.frappe.get_doc.side_effect = lambda dt, nom: SimpleNamespace(submit=lambda: self.soumettre(nom))
        # Le décorateur whitelist consulte ce drapeau même sans requête.
        self.enterContext(patch.object(frappe.local, "flags", frappe._dict(in_test=False), create=True))
        self.enterContext(patch.object(O, "frappe", self.frappe))
        self.identifier = O.run_identification
        self.identification = self.remplacer(O, "run_identification", {"refresh": "ok", "revus": 1})
        self.capture = self.remplacer(solde, "capturer_solde", {})
        self.derive = self.remplacer(solde, "solde_derive", {})
        self.creation = self.remplacer(O, "process_encaissements", {"brouillons": []})
        self.especes = self.remplacer(O, "process_versements_especes", {})
        self.declarations = self.remplacer(O, "process_declarations", [])
        self.cnss = self.remplacer(O, "process_cnss", [])
        self.geres = self.remplacer(O, "_movements_geres", [])
        self.registre = self.remplacer(registry, "registry_as_movements", [])
        self.ordres = self.remplacer(ordres, "confirmer_par_banque", {})
        self.remplacer(O, "run_depenses_recurrentes", [])
        self.remplacer(O, "run_contrats", [])
        self.impayes = self.remplacer(impayes, "process_impayes", [])
        self.reglements = self.remplacer(reglement, "process_reglements", [])
        self.remplacer(O, "_recharge_carte_importee", True)
        self.carte = self.remplacer(O, "run_cartes", {})
        self.frais = self.remplacer(fees, "process_fees", [])
        self.marquer = O._marquer_synchro
        self.remplacer(O, "_marquer_synchro", None)

    def remplacer(self, module, nom, retour):
        return self.enterContext(patch.object(module, nom, return_value=retour))

    def test_seuls_les_ordres_recoivent_les_deux_registres(self):
        zitouna = dict(banque="Zitouna", debit=120)
        biat = dict(banque="BIAT", debit=120)
        ancien = dict(banque="BIAT", debit=130)
        self.registre.side_effect = lambda banque=None, **kw: [biat, ancien] if banque == "BIAT" else [zitouna]
        self.geres.side_effect = lambda lignes: [m for m in lignes if m != ancien]
        O.run_verification_bancaire()
        self.ordres.assert_called_once_with([zitouna, biat])
        for traitement in (self.impayes, self.reglements, self.frais):
            traitement.assert_called_once_with([zitouna], insert=True)

    def test_verification_des_ordres_meme_si_seule_la_biat_a_des_mouvements(self):
        self.db.count = lambda dt, filtres: int(filtres["banque"] == "BIAT")
        biat = dict(banque="BIAT", debit=125)
        self.registre.side_effect = lambda banque=None, **kw: [biat] if banque == "BIAT" else []
        self.geres.side_effect = lambda lignes: lignes
        out = O.run_verification_bancaire()
        self.ordres.assert_called_once_with([biat])
        self.assertIn("ordres", out)
        for traitement in (self.creation, self.impayes, self.reglements, self.frais):
            traitement.assert_not_called()

    def test_passage_dedie_aux_ordres_lit_aussi_la_biat(self):
        self.remplacer(ordres, "alertes", [])
        self.registre.side_effect = lambda banque=None, **kw: [dict(banque=banque, debit=1)]
        O.run_ordres()
        self.ordres.assert_called_once_with([dict(banque="Zitouna", debit=1), dict(banque="BIAT", debit=1)])

    def soumettre(self, nom):
        self.db.etat[nom] = "soumis"
        self.db.etat["original-" + nom] = "annulé"
        # delete_doc planifie la suppression des liens de l'ancien paiement.
        self.db.after_commit.add(lambda: self.nettoyages.append(nom))
        self.db.etat["copie-" + nom] = "brouillon"
        if nom == "ENC-B":
            raise RuntimeError("commande déjà facturée")
        self.db.etat["copie-" + nom] = "soumise"

    def test_le_bordereau_refuse_reste_intact_entre_deux_soumissions(self):
        noms = ["ENC-A", "ENC-B", "ENC-BLOQUE", "ENC-C"]

        def creer(**kwargs):
            for nom in noms:
                self.db.etat[nom] = "brouillon"
                self.db.etat["original-" + nom] = "soumis"
            self.db.commit()
            return {"brouillons": noms}

        self.creation.side_effect = creer
        self.especes.side_effect = lambda **kw: self.db.commit()
        out = O.run_verification_bancaire()
        self.assertEqual(len(self.db.annulations), 1)
        self.assertIsNotNone(self.db.annulations[0])
        self.assertEqual(self.nettoyages, ["ENC-A", "ENC-C"])
        for nom in ("ENC-B", "ENC-BLOQUE"):
            self.assertEqual(self.db.valide[nom], "brouillon")
            self.assertEqual(self.db.valide["original-" + nom], "soumis")
            self.assertNotIn("copie-" + nom, self.db.valide)
        for nom in ("ENC-A", "ENC-C"):
            self.assertEqual(self.db.valide[nom], "soumis")
            self.assertEqual(self.db.valide["copie-" + nom], "soumise")
        bilan = "2 soumis automatiquement · échec : ENC-B (commande déjà facturée)"
        self.assertEqual(out["encaissements"]["soumission"], bilan + " · bloqué(s) : ENC-BLOQUE (1 écart(s))")
        journal = Mock()
        journal.db.get_value.return_value = "{}"
        with patch.object(passages, "frappe", journal), patch.object(passages, "alerter"):
            passages.fermer("RUN", out=out)
        valeurs = journal.db.set_value.call_args.args[2]
        self.assertEqual(valeurs["status"], "Partial")
        self.assertEqual(valeurs["error_log"], "Encaissements — " + bilan)

    def test_option_desactivee_ou_essai_sans_soumission(self):
        self.db.get_single_value.return_value = 0
        self.assertIsNone(O._auto_submit_encaissement({"brouillons": ["(dry-run)"]}))
        self.db.get_single_value.assert_not_called()
        self.assertIn("désactivée", O._auto_submit_encaissement({"encaissement": "ENC-A"}))
        self.frappe.get_doc.assert_not_called()

    def test_echec_des_especes_ne_defait_pas_la_soumission_qui_precede(self):
        self.creation.return_value = {"brouillons": ["ENC-A", "ENC-BLOQUE"]}
        self.especes.side_effect = self.echec
        out = O.run_verification_bancaire()
        self.assertNotIn("erreur", out["encaissements"])
        self.assertEqual(out["especes"]["erreur"], "incident")
        self.assertNotIn("inachevé", self.db.valide)
        self.assertEqual(self.db.valide["ENC-A"], "soumis")
        self.assertEqual(self.nettoyages, ["ENC-A"])

    def test_exception_sans_message_et_ancien_format(self):
        self.frappe.get_doc.side_effect = ValueError()
        resultat = {"encaissement": "ENC-A"}
        self.assertEqual(O._auto_submit_encaissement(resultat), "0 soumis automatiquement · échec : ENC-A (ValueError)")

    def echec(self, *args, **kwargs):
        self.db.etat["inachevé"] = True
        raise RuntimeError("incident")

    def test_exception_d_export_sans_mot_cle(self):
        diagnostics = []
        with patch.object(O, "_LAST_REFRESH", None), patch.object(O.mv, "refresh_movements"), \
                patch.object(O.mv, "refresh_remises", side_effect=ValueError("Champ introuvable")):
            self.assertFalse(O._ensure_fresh_bank_data(diagnostics))
        self.assertEqual(diagnostics[0]["status"], "error")
        r = passages.resume({"refresh": diagnostics})
        self.assertEqual(r["statut"], "Partial")
        self.assertIn("remises", r["erreurs"][0].lower())
        self.assertNotIn("Champ introuvable", str(r))

    def test_import_interrompu_annule_avant_que_le_classement_valide(self):
        self.remplacer(O, "_ensure_fresh_bank_data", True)
        self.remplacer(O, "fetch_latest_movements", [])
        self.remplacer(registry, "upsert_movements", None).side_effect = self.echec

        def classer(**kwargs):
            self.db.etat["classement"] = True
            self.db.commit()
            return {}

        self.remplacer(classify, "run", None).side_effect = classer
        out = self.identifier(refresh=True)
        self.assertEqual(out["refresh"], "export illisible : incident")
        self.assertEqual(self.db.valide, {"classement": True})

    def test_annulation_avant_chaque_etape_suivante_sans_perdre_la_precedente(self):
        vus = []
        self.capture.side_effect = self.echec
        self.derive.side_effect = lambda: vus.append(self.db.etat.copy())
        self.creation.side_effect = self.echec
        self.especes.side_effect = lambda **kw: vus.append(self.db.etat.copy())
        self.declarations.side_effect = lambda **kw: self.db.etat.update(declaration=True)
        self.cnss.side_effect = self.echec
        self.ordres.side_effect = lambda *a: vus.append(self.db.etat.copy())
        self.carte.side_effect = self.echec
        self.frais.side_effect = self.echec
        out = O.run_verification_bancaire()
        self.assertEqual(vus, [{}, {}, {"declaration": True}])
        self.assertEqual(self.db.valide, {"declaration": True})
        self.assertNotIn(None, self.db.annulations)
        for cle in ("solde", "encaissements", "cnss", "carte", "ecritures"):
            self.assertEqual(out[cle]["erreur"], "incident")

    def test_echec_apres_commit_interne_annule_la_nouvelle_transaction(self):
        def archiver():
            self.db.etat["archive"] = True
            self.db.commit()
            self.echec()

        self.capture.side_effect = archiver
        out = O.run_verification_bancaire()
        self.assertEqual(out["solde"]["erreur"], "incident")
        self.assertEqual(self.db.annulations, [None])
        self.assertEqual(self.db.valide, {"archive": True})

    def test_echec_sur_l_option_apres_creation_garde_le_brouillon(self):
        def creer(**kwargs):
            self.db.etat["ENC-A"] = "brouillon"
            self.db.commit()
            return {"brouillons": ["ENC-A"]}

        self.creation.side_effect = creer
        self.db.get_single_value.side_effect = self.echec
        out = O.run_verification_bancaire()
        self.assertEqual(out["encaissements"]["erreur"], "incident")
        self.assertEqual(self.db.valide, {"ENC-A": "brouillon"})
        self.assertNotIn(None, self.db.annulations)

    def test_les_deux_reclassifications_sont_isolees(self):
        self.identification.side_effect = lambda refresh: {"refresh": "ok"} if refresh else self.echec()
        self.frais.return_value = [{"statut": "cree"}]
        out = O.run_verification_bancaire()
        for cle in ("reclassification", "reclassification_frais"):
            self.assertEqual(out[cle], {"erreur": "incident"})
        self.assertEqual(self.db.valide, {})

    def test_marqueur_de_synchro_annule_avant_le_commit_final(self):
        self.db.set_single_value = self.echec
        self.marquer(refresh_ok=True)
        self.db.commit()
        self.assertEqual(self.db.valide, {})
        self.frappe.log_error.assert_called_once()

    def test_si_la_base_refuse_le_rollback_on_ne_continue_pas(self):
        self.creation.side_effect = self.echec
        self.db.rollback = Mock(side_effect=RuntimeError("transaction perdue"))
        with self.assertRaisesRegex(RuntimeError, "transaction perdue"):
            O.run_verification_bancaire()
        self.especes.assert_not_called()

    def test_un_timeout_du_scheduler_remonte_apres_annulation(self):
        self.frappe.get_doc.side_effect = JobTimeoutException("timeout")
        with self.assertRaises(JobTimeoutException):
            O._auto_submit_encaissement({"brouillons": ["ENC-A", "ENC-B"]})
        self.assertEqual(len(self.db.annulations), 1)
        self.frappe.get_doc.assert_called_once()
