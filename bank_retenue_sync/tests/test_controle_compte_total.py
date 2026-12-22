"""Cartes carburant Total : vérification mensuelle du compte « Carte Total » — règles pures (22/12/2026)."""
from __future__ import annotations

import unittest
from datetime import date, datetime

from bank_retenue_sync.carburant import controle as K
from bank_retenue_sync.carburant import total as T

C300 = "700000000000000300"
FIN, BORNE = date(2026, 12, 31), datetime(2027, 1, 1, 8, 0)


def releve(quand, solde):
    return {"lu_le": quand, "solde": solde}


def recharge(demande="992706", etat="Rechargée", le=None, montant=300.0, carte=C300, etat_demande=None):
    return {"demande": demande, "carte": carte, "montant": montant, "etat": etat, "etat_demande": etat_demande or etat,
            "rechargee_le": le}


class TestBornesDuMois(unittest.TestCase):
    def test_le_dernier_mois_fini(self):
        self.assertEqual(K.mois_precedent(date(2026, 12, 22)), "2026-11")
        self.assertEqual(K.mois_precedent(date(2027, 1, 2)), "2026-12")
        self.assertEqual(K.mois_precedent(date(2027, 3, 31)), "2027-02")

    def test_les_bornes(self):
        self.assertEqual(K.bornes("2026-12"), (FIN, BORNE))
        self.assertEqual(K.bornes("2028-02"), (date(2028, 2, 29), datetime(2028, 3, 1, 8, 0)))
        self.assertEqual(K.cheque_facture("2026-11"), "Facture Total 11-2026")
        self.assertEqual(K.nom_du_mois("2026-12"), "décembre 2026")


class TestSoldeDeFinDeMois(unittest.TestCase):
    def test_le_releve_du_premier_au_matin_dit_la_fin_du_mois(self):
        releves = [releve("2026-12-30 13:50:00", 80.0), releve("2026-12-31 13:50:00", 60.0), releve("2027-01-01 06:50:00", 41.5),
                   releve("2027-01-01 13:50:00", 341.5)]
        self.assertEqual(K.solde_de_fin(releves, FIN, BORNE, True), {"solde": 41.5, "lu_le": datetime(2027, 1, 1, 6, 50)})

    def test_sinon_celui_du_dernier_jour(self):
        releves = [releve("2026-12-30 13:50:00", 80.0), releve("2026-12-31 13:50:00", 60.0), releve("2027-01-01 13:50:00", 341.5)]
        self.assertEqual(K.solde_de_fin(releves, FIN, BORNE, True)["solde"], 60.0)

    def test_un_releve_trop_ancien_ne_dit_rien(self):
        self.assertIsNone(K.solde_de_fin([releve("2026-12-29 13:50:00", 80.0)], FIN, BORNE, True))
        self.assertIsNone(K.solde_de_fin([], FIN, BORNE, True))
        self.assertIsNone(K.solde_de_fin([releve("2027-01-02 06:50:00", 80.0)], FIN, BORNE, True))

    def test_une_carte_bloquee_ne_bouge_plus(self):
        self.assertEqual(K.solde_de_fin([releve("2026-12-22 09:57:00", 0.0)], FIN, BORNE, False)["solde"], 0.0)


class TestRechargesEnRoute(unittest.TestCase):
    VIREMENT = {"demande": "992706", "piece": "ACC-JV-1", "date_piece": date(2026, 12, 30)}

    def test_le_moment_du_credit(self):
        self.assertTrue(T.vient_d_etre_rechargee("Déposée", "Rechargée", None))
        self.assertTrue(T.vient_d_etre_rechargee("Traitement en cours", "rechargée", None))
        self.assertFalse(T.vient_d_etre_rechargee("Rechargée", "Rechargée", None))
        self.assertFalse(T.vient_d_etre_rechargee("Déposée", "Traitée", None))
        self.assertFalse(T.vient_d_etre_rechargee("Déposée", "Rechargée", datetime(2026, 12, 23, 6, 50)))

    def test_creditee_a_la_borne(self):
        self.assertTrue(K.creditee(recharge(), BORNE))                                        # déjà faite à sa 1re lecture
        self.assertTrue(K.creditee(recharge(le="2026-12-31 13:50:00"), BORNE))
        self.assertFalse(K.creditee(recharge(le="2027-01-02 06:50:00"), BORNE))
        self.assertFalse(K.creditee(recharge(etat="Déposée"), BORNE))

    def test_un_virement_comptabilise_pas_encore_credite_est_en_route(self):
        self.assertEqual(K.en_route([self.VIREMENT], [recharge(etat="Déposée")], FIN, BORNE),
                         [{"demande": "992706", "carte": C300, "montant": 300.0}])
        self.assertEqual(K.en_route([self.VIREMENT], [recharge(le="2027-01-02 13:50:00")], FIN, BORNE)[0]["montant"], 300.0)
        self.assertEqual(K.en_route([self.VIREMENT], [recharge(le="2026-12-31 13:50:00")], FIN, BORNE), [])
        self.assertEqual(K.en_route([self.VIREMENT], [recharge()], FIN, BORNE), [])

    def test_ce_qui_n_est_pas_dans_le_compte_n_est_pas_en_route(self):
        janvier = {**self.VIREMENT, "date_piece": date(2027, 1, 2)}
        self.assertEqual(K.en_route([janvier], [recharge(etat="Déposée")], FIN, BORNE), [])       # écriture de janvier
        self.assertEqual(K.en_route([{**self.VIREMENT, "piece": None}], [recharge(etat="Déposée")], FIN, BORNE), [])
        self.assertEqual(K.en_route([self.VIREMENT], [recharge(demande="111", etat="Déposée")], FIN, BORNE), [])
        self.assertEqual(K.en_route([self.VIREMENT], [recharge(etat="Refusée")], FIN, BORNE), [])


class TestBilanEtRegularisation(unittest.TestCase):
    def test_le_bilan(self):
        self.assertEqual(K.bilan(442.393, 142.393, 300.0), {"ecart": 0.0, "niveau": "juste"})
        self.assertEqual(K.bilan(143.0, 142.393, 0), {"ecart": 0.607, "niveau": "juste"})         # timbre, arrondis
        self.assertEqual(K.bilan(150.0, 142.393, 0)["niveau"], "ecart")
        self.assertEqual(K.bilan(-241.452, 142.393, 0), {"ecart": -383.845, "niveau": "alerte"})
        self.assertEqual(K.bilan(1442.393, 142.393, 0)["niveau"], "alerte")

    def test_compte_trop_bas_on_remet_sur_le_compte(self):
        self.assertEqual(K.lignes_regularisation(-383.845, "Carte", "Charge"),
                         [{"account": "Carte", "debit": 383.845}, {"account": "Charge", "credit": 383.845}])

    def test_compte_trop_haut_on_passe_en_charge(self):
        self.assertEqual(K.lignes_regularisation(50.0, "Carte", "Charge"),
                         [{"account": "Charge", "debit": 50.0}, {"account": "Carte", "credit": 50.0}])
        with self.assertRaises(ValueError):
            K.lignes_regularisation(0, "Carte", "Charge")

    def test_la_phrase(self):
        base = {"periode": "2026-12", "statut": "pret", "niveau": "alerte", "ecart": -383.845}
        self.assertIn("383,845 DT de moins que les cartes", K.phrase(base))
        self.assertIn("de plus que", K.phrase({**base, "ecart": 50.0}))
        self.assertIn("correspond aux cartes", K.phrase({**base, "niveau": "juste", "ecart": 0.2}))
        self.assertIn("pas encore enregistrée", K.phrase({**base, "statut": "sans_facture"}))
        self.assertIn("non relevés", K.phrase({**base, "statut": "sans_releve"}))


if __name__ == "__main__":
    unittest.main()
