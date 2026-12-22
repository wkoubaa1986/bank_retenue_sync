"""Cartes carburant Total : règles pures (verdict, alerte, relevés, consommation). Aucune base ici."""
from __future__ import annotations

import unittest
from datetime import datetime

from bank_retenue_sync.carburant import total as T

A, B = "700000000000000201", "700000000000000300"
MAINTENANT = datetime(2026, 12, 22, 10, 0)
REGLE = {"seuil": 100.0, "montant": 300.0}


def carte(numero=A, solde=139.393, **plus):
    base = {"numero": numero, "name": numero, "suivie": 1, "valide": 1, "etat_portail": "VALID", "solde": solde,
            "solde_le": "2026-12-22 09:20:00", "seuil": 0, "montant_recharge": 0}
    base.update(plus)
    return base


def recharge(numero=A, date="2026-12-21 09:00:00", etat="Déposée", etat_demande="Déposée", montant=300.0, demande="991500"):
    return {"demande": demande, "carte": numero, "date_demande": date, "mode": "Virement", "montant": montant,
            "etat": etat, "etat_demande": etat_demande}


class TestVerdict(unittest.TestCase):
    def test_au_dessus_du_seuil(self):
        self.assertEqual(T.verdict(carte(), REGLE, [], MAINTENANT)["niveau"], "ok")
        self.assertEqual(T.verdict(carte(solde=100.0), REGLE, [], MAINTENANT)["niveau"], "ok")      # au seuil = encore bon

    def test_sous_le_seuil_dit_le_montant(self):
        v = T.verdict(carte(B, solde=3.0), REGLE, [], MAINTENANT)
        self.assertEqual((v["niveau"], v["montant"]), ("a_recharger", 300.0))
        self.assertEqual(v["texte"], "À recharger : 300,000 DT (solde 3,000 DT, seuil 100,000 DT)")
        self.assertEqual(v["titre"], "À recharger : 300,000 DT")

    def test_un_solde_nul_est_un_solde(self):
        self.assertEqual(T.verdict(carte(solde=0.0), REGLE, [], MAINTENANT)["niveau"], "a_recharger")

    def test_une_recharge_en_cours_suspend_l_alerte(self):
        v = T.verdict(carte(B, solde=3.0), REGLE, [recharge(B)], MAINTENANT)
        self.assertEqual((v["niveau"], v["demande"], v["montant"]), ("en_cours", "991500", 300.0))
        self.assertIn("demande 991500", v["texte"])
        # celle d'une AUTRE carte ne compte pas
        self.assertEqual(T.verdict(carte(B, solde=3.0), REGLE, [recharge(A)], MAINTENANT)["niveau"], "a_recharger")

    def test_une_recharge_finie_ou_trop_vieille_ne_suspend_rien(self):
        for etat in ("Rechargée", "Annulée", "Refusée", "Doublon", "Erreur paiement"):
            self.assertEqual(T.verdict(carte(B, solde=3.0), REGLE, [recharge(B, etat=etat)], MAINTENANT)["niveau"],
                             "a_recharger", etat)
            self.assertEqual(T.verdict(carte(B, solde=3.0), REGLE, [recharge(B, etat_demande=etat)], MAINTENANT)["niveau"],
                             "a_recharger", etat)
        vieille = recharge(B, date="2026-09-05 16:23:00")          # paiement par carte abandonné : « Déposée » à jamais
        self.assertEqual(T.verdict(carte(B, solde=3.0), REGLE, [vieille], MAINTENANT)["niveau"], "a_recharger")
        self.assertEqual(T.verdict(carte(B, solde=3.0), REGLE, [recharge(B, date=None)], MAINTENANT)["niveau"], "a_recharger")

    def test_bloquee_inconnue_non_suivie(self):
        v = T.verdict(carte(valide=0, etat_portail="BLACKLISTED PAYMENT METHOD PERMANENT", solde=0.0), REGLE, [], MAINTENANT)
        self.assertEqual(v["niveau"], "bloquee")
        self.assertIn("BLACKLISTED", v["texte"])
        self.assertEqual(T.verdict(carte(solde=None), REGLE, [], MAINTENANT)["niveau"], "inconnu")
        self.assertEqual(T.verdict(carte(solde_le=None), REGLE, [], MAINTENANT)["niveau"], "inconnu")
        self.assertEqual(T.verdict(carte(suivie=0, valide=0, solde=0.0), REGLE, [], MAINTENANT)["niveau"], "non_suivie")

    def test_le_reglage_de_la_carte_passe_avant_celui_par_defaut(self):
        self.assertEqual(T.reglage({"seuil": 0, "montant_recharge": None}, 100, 300), {"seuil": 100.0, "montant": 300.0})
        self.assertEqual(T.reglage({"seuil": 50, "montant_recharge": 200}, 100, 300), {"seuil": 50.0, "montant": 200.0})
        self.assertEqual(T.reglage({}, 0, 0), {"seuil": T.SEUIL_DEFAUT, "montant": T.RECHARGE_DEFAUT})


class TestAlerte(unittest.TestCase):
    def test_premiere_alerte_puis_rappel_tous_les_deux_jours(self):
        self.assertTrue(T.doit_alerter("a_recharger", None, MAINTENANT))
        self.assertFalse(T.doit_alerter("a_recharger", "2026-12-22 08:00:00", MAINTENANT))
        self.assertFalse(T.doit_alerter("a_recharger", datetime(2026, 12, 20, 10, 1), MAINTENANT))
        self.assertTrue(T.doit_alerter("a_recharger", "2026-12-20 10:00:00", MAINTENANT))
        self.assertTrue(T.doit_alerter("bloquee", None, MAINTENANT))

    def test_rien_a_dire_dans_les_autres_cas(self):
        for niveau in ("ok", "en_cours", "inconnu", "non_suivie"):
            self.assertFalse(T.doit_alerter(niveau, None, MAINTENANT), niveau)

    def test_le_message_liste_un_virement_par_carte(self):
        """Décision du 22/12/2026 : « on va faire carte par carte » — jamais de total à virer en une fois."""
        lignes = [{"carte": carte(B, solde=3.0, vehicule="Partner 121"), "verdict": T.verdict(carte(B, solde=3.0), REGLE, [], MAINTENANT)},
                  {"carte": carte(A, solde=40.0, matricule="HORS PARC"), "verdict": T.verdict(carte(A, solde=40.0), {"seuil": 100.0, "montant": 250.0}, [], MAINTENANT)}]
        m = T.message_alerte(lignes)
        self.assertIn("…000300 · Partner 121", m)
        self.assertIn("<b>…000201</b>", m)                      # « HORS PARC » n'est pas un nom de véhicule
        self.assertIn("Un virement PAR CARTE", m)
        self.assertIn("• <b>300,000 DT</b> — motif « Recharge carte 000300 »", m)
        self.assertIn("• <b>250,000 DT</b> — motif « Recharge carte 000201 »", m)
        self.assertNotIn("550,000", m)
        self.assertIn("08 008 00067 10 00100 4 68", m)
        une = T.message_alerte(lignes[:1])
        self.assertIn("Virement à faire à TotalEnergies", une)
        self.assertNotIn("PAR CARTE", une)
        seule = T.message_alerte([{"carte": carte(valide=0), "verdict": {"niveau": "bloquee", "texte": "Carte bloquée chez Total : X"}}])
        self.assertNotIn("Virement", seule)

    def test_refus_de_connexion_reconnu(self):
        self.assertTrue(T.refus_de_connexion("job failed: Portail Total : connexion refusee (mot de passe ?)"))
        self.assertTrue(T.refus_de_connexion("TotalConnexionRefusee: x"))
        self.assertFalse(T.refus_de_connexion("Timeout 30000ms exceeded"))
        self.assertFalse(T.refus_de_connexion(None))


class TestReleves(unittest.TestCase):
    def test_un_releve_par_changement_et_un_par_jour(self):
        dernier = {"solde": 139.393, "etat": "VALID", "lu_le": "2026-12-22 07:50:00"}
        self.assertTrue(T.releve_a_garder(None, 139.393, "VALID", "2026-12-22 07:50:00"))
        self.assertFalse(T.releve_a_garder(dernier, 139.393, "VALID", "2026-12-22 13:50:00"))
        self.assertTrue(T.releve_a_garder(dernier, 99.393, "VALID", "2026-12-22 13:50:00"))
        self.assertTrue(T.releve_a_garder(dernier, 139.393, "BLACKLISTED", "2026-12-22 13:50:00"))
        self.assertTrue(T.releve_a_garder(dernier, 139.393, "VALID", "2026-12-23 07:50:00"))
        self.assertFalse(T.releve_a_garder(dernier, None, "VALID", "2026-12-23 07:50:00"))

    def test_consommation_baisses_simples(self):
        releves = [{"lu_le": "2026-12-20 08:00:00", "solde": 200.0}, {"lu_le": "2026-12-21 08:00:00", "solde": 150.0},
                   {"lu_le": "2026-12-22 08:00:00", "solde": 150.0}, {"lu_le": "2026-12-23 08:00:00", "solde": 90.5}]
        self.assertEqual(T.consommation(releves, [], datetime(2026, 12, 1), datetime(2026, 12, 31)), 109.5)
        # la fenêtre ne garde que les intervalles qui s'y terminent
        self.assertEqual(T.consommation(releves, [], datetime(2026, 12, 22), datetime(2026, 12, 31)), 59.5)
        self.assertEqual(T.consommation(releves[:1], [], datetime(2026, 12, 1), datetime(2026, 12, 31)), 0.0)

    def test_consommation_a_travers_une_recharge(self):
        # 40 DT avant, +300 crédités, relevé suivant à 290 : 50 DT dépensés dans l'intervalle.
        releves = [{"lu_le": "2026-12-11 08:00:00", "solde": 40.0}, {"lu_le": "2026-12-12 14:00:00", "solde": 290.0},
                   {"lu_le": "2026-12-13 08:00:00", "solde": 260.0}]
        recharges = [recharge(date="2026-12-12 09:58:00", etat="Rechargée", etat_demande="Rechargée", montant=300.0)]
        self.assertEqual(T.consommation(releves, recharges, datetime(2026, 12, 1), datetime(2026, 12, 31)), 80.0)
        # une recharge pas encore créditée, ou une hausse sans recharge connue, ne fabrique aucune dépense
        self.assertEqual(T.consommation(releves, [recharge(date="2026-12-12 09:58:00")], datetime(2026, 12, 1), datetime(2026, 12, 31)), 30.0)
        self.assertEqual(T.consommation(releves, [], datetime(2026, 12, 1), datetime(2026, 12, 31)), 30.0)

    def test_une_recharge_ne_sert_qu_une_fois(self):
        releves = [{"lu_le": "2026-12-11 08:00:00", "solde": 40.0}, {"lu_le": "2026-12-12 14:00:00", "solde": 340.0},
                   {"lu_le": "2026-12-13 08:00:00", "solde": 300.0}, {"lu_le": "2026-12-14 08:00:00", "solde": 310.0}]
        recharges = [recharge(date="2026-12-12 09:58:00", etat="Rechargée", montant=300.0)]
        self.assertEqual(T.consommation(releves, recharges, datetime(2026, 12, 1), datetime(2026, 12, 31)), 40.0)

    def test_l_heure_du_robot_devient_celle_du_site(self):
        self.assertEqual(T.heure_du_site("2026-12-22T08:57:16+00:00", "Africa/Tunis"), "2026-12-22 09:57:16")
        self.assertEqual(T.heure_du_site("2026-12-31T23:30:00Z", "Africa/Tunis"), "2027-01-01 00:30:00")
        self.assertEqual(T.heure_du_site("2026-12-22T08:57:16", "Africa/Tunis"), "2026-12-22 08:57:16")
        self.assertIsNone(T.heure_du_site("", "Africa/Tunis"))
        self.assertIsNone(T.heure_du_site("hier", "Africa/Tunis"))

    def test_ecriture_des_montants(self):
        self.assertEqual(T.dt(300), "300,000")
        self.assertEqual(T.dt(1200.5), "1 200,500")
        self.assertEqual(T.dt(None), "0,000")
        self.assertEqual(T.dt(-1234567.892), "-1 234 567,892")


if __name__ == "__main__":
    unittest.main()
