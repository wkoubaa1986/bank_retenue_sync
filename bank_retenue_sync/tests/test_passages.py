"""Journal des passages de vérification bancaire (14/10/2026) — résumé et détection des interruptions, sans base."""
import json
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

from bank_retenue_sync.tasks import passages as P


class TestResume(unittest.TestCase):
    def test_les_incidents_cartes_sont_visibles_sans_deuxieme_notification(self):
        avis = ["Z1 — Écriture annulée", "Z2 — Écriture refusée"]
        out = {"biat": {"alertes_cartes": avis[:1]}, "tpe_zitouna": {"alertes_cartes": avis[1:]}}
        with patch.object(P, "frappe", Mock()) as site, patch.object(P, "alerter") as alerter:
            bilan = P.fermer("passage", out)
            self.assertEqual(bilan["statut"], "Partial")
            self.assertFalse(bilan["etapes"][-1]["ok"])
            for texte in avis:
                self.assertIn(texte, bilan["etapes"][-1]["detail"])
                self.assertIn(texte, site.db.set_value.call_args.args[2]["error_log"])
            alerter.assert_not_called()
            out["solde"] = {"erreur": "Échec de lecture"}
            P.fermer("suivant", out)
            alerter.assert_called_once_with("suivant", "Partial", ["Capture du solde — Échec de lecture"])
            bilan = P.fermer("import en panne", {"biat": out["biat"]}, exception=ValueError("Export indisponible"))
            self.assertEqual(bilan["statut"], "Failed")
            self.assertEqual(bilan["alertes_cartes"], avis[:1])

    def test_passage_reussi(self):
        out = {"refresh": "ok", "crees": 8, "revus": 920, "solde": {"solde_banque": 195092.851},
               "reglements": [{"flux": "reglement_aramex", "status": "regle", "je": "ACC-JV-1"},
                              {"flux": "reglement_honoraire", "status": "en attente"}],
               "ecritures": [{"periode": "10-2026"}]}
        r = P.resume(out)
        self.assertEqual(r["statut"], "Success")
        self.assertEqual(r["erreurs"], [])
        etapes = {e["cle"]: e for e in r["etapes"]}
        self.assertIn("8 nouveau(x)", etapes["refresh"]["detail"])
        self.assertEqual(etapes["reglements"]["detail"], "1 réglée(s), 1 en attente")
        self.assertNotIn("crees", etapes)               # les compteurs ne sont pas des étapes

    def test_etape_en_erreur_rend_le_passage_partiel(self):
        r = P.resume({"refresh": "ok", "declarations": {"erreur": "boîte mail injoignable"}})
        self.assertEqual(r["statut"], "Partial")
        self.assertEqual(r["erreurs"], ["Déclaration fiscale — boîte mail injoignable"])

    def test_ordre_vire_avec_echec_comptable_sans_divulguer_le_libelle(self):
        detail = [{"ordre": "OP-1", "statut": "Vire", "libelle": "confidentiel",
                   "erreur_reglement": "détail confidentiel"},
                  {"ordre": "OP-2", "statut": "En attente", "raison": "pas de débit"}]
        r = P.resume({"ordres": {"vires": 1, "en_attente": 1, "detail": detail}})
        self.assertEqual(r["statut"], "Partial")
        self.assertFalse(r["etapes"][0]["ok"])
        self.assertIn("OP-1", r["erreurs"][0])
        self.assertNotIn("OP-2", str(r))
        self.assertNotIn("confidentiel", str(r))

    def test_reglement_en_echec(self):
        """Un règlement qui lève (rendu en status « error » par process_reglements) ne passe plus inaperçu."""
        r = P.resume({"reglements": [{"flux": "reglement_aramex", "je": "ACC-JV-2026-00858", "status": "error",
                                      "error": "Cannot cancel"}]})
        self.assertEqual(r["statut"], "Partial")
        self.assertIn("ACC-JV-2026-00858 : Cannot cancel", r["erreurs"][0])

    def test_export_illisible(self):
        r = P.resume({"refresh": "export illisible : timeout"})
        self.assertEqual(r["statut"], "Partial")
        self.assertIn("illisible", r["etapes"][0]["detail"])

    def test_panne_des_deux_exports_diagnostic_separe_de_la_notification(self):
        diag = [{"type": "refresh", "source": "mouvements", "reason": "aucune fenetre d'export n'a abouti (27, 13)"},
                {"type": "refresh", "source": "remises", "reason": "job exemple failed : TimeoutError"}]
        with patch.object(P, "frappe", Mock()) as site, patch.object(P, "alerter") as alerter:
            site.db.get_value.return_value = '{"declencheur": "test"}'
            r = P.fermer("RUN", {"refresh": diag, "revus": 5, "solde": {"erreur": "Solde indisponible"}})
        self.assertEqual(r["statut"], "Partial")
        self.assertEqual([e["ok"] for e in r["etapes"]], [False, False])
        self.assertIn("La banque n'a pas répondu", r["etapes"][0]["detail"])
        self.assertIn("mouvements et remises non relevés", r["etapes"][0]["detail"].lower())
        self.assertEqual(len(r["erreurs"]), 2)
        alerter.assert_called_once_with("RUN", "Partial", r["erreurs"])
        valeurs = site.db.set_value.call_args.args[2]
        payload = json.loads(valeurs["payload"])
        self.assertEqual(payload["declencheur"], "test")
        self.assertEqual(payload["diagnostics_export"], diag)
        self.assertNotIn("job exemple", str(r) + valeurs["error_log"])

    def test_export_partiel_ne_signale_que_la_source_en_echec(self):
        for source, autre in (("mouvements", "remises"), ("remises", "mouvements")):
            diag = [{"type": "refresh", "source": source, "reason": "timeout"},
                    {"type": "refresh", "source": autre, "reason": "rien de nouveau"}]
            r = P.resume({"refresh": diag})
            self.assertEqual(r["statut"], "Partial")
            self.assertFalse(r["etapes"][0]["ok"])
            self.assertIn(source, r["erreurs"][0].lower())
            self.assertNotIn(autre, r["erreurs"][0].lower())

    def test_informations_et_compteurs_ne_signalent_pas_de_panne(self):
        diag = [{"type": "refresh", "source": "mouvements", "reason": "aucun nouveau mouvement"},
                {"type": "refresh", "source": "remises", "reason": "Import terminé sans erreur"},
                {"type": "info", "reason": "délai de timeout ajusté"},
                {"type": "refresh", "source": "remises", "status": "ok", "reason": "aucune erreur"}]
        r = P.resume({"refresh": diag, "revus": 5})
        self.assertEqual(r["statut"], "Success")
        self.assertTrue(r["etapes"][0]["ok"])
        self.assertIn("5 revu(s)", r["etapes"][0]["detail"])
        self.assertNotIn("reason", r["etapes"][0]["detail"])

    def test_etape_non_lancee(self):
        r = P.resume({"refresh": "ok", "carte": None})
        self.assertEqual({e["cle"]: e["detail"] for e in r["etapes"]}["carte"], "non lancée")


class TestInterrompus(unittest.TestCase):
    def test_reste_en_cours_trop_longtemps(self):
        maintenant = datetime(2026, 10, 14, 17, 0)
        passages = [{"name": "A", "status": "Running", "started_at": datetime(2026, 10, 14, 15, 0)},
                    {"name": "B", "status": "Running", "started_at": datetime(2026, 10, 14, 16, 50)},
                    {"name": "C", "status": "Success", "started_at": datetime(2026, 10, 14, 13, 0)}]
        self.assertEqual(P.interrompus(passages, maintenant), ["A"])
        self.assertEqual(P.interrompus(passages, maintenant, delai_min=5), ["A", "B"])
        self.assertEqual(P.interrompus([], maintenant + timedelta(days=1)), [])


if __name__ == "__main__":
    unittest.main()
