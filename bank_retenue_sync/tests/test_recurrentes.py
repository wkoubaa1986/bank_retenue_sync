"""Retenues récurrentes : les calculs purs du loyer et des honoraires (tej/recurrentes.py).

Chiffres de référence : les certificats saisis à la main sur TEJ jusqu'au 29/12/2026 (export des
émis) et les virements du relevé Zitouna."""
import unittest

from bank_retenue_sync.tej import recurrentes as R


class TestLoyer(unittest.TestCase):
    def test_loyer_actuel_comme_le_certificat_du_portail(self):
        self.assertEqual(R.loyer(6050), {"vire": 6050.0, "base": 6722.222, "retenue": 672.222, "taux": 10.0})

    def test_ancien_loyer(self):
        c = R.loyer(5500)
        self.assertEqual((c["base"], c["retenue"]), (6111.111, 611.111))

    def test_le_loyer_augmente_la_retenue_suit(self):
        c = R.loyer(6655)                      # + 10 %
        self.assertEqual((c["base"], c["retenue"]), (7394.444, 739.444))
        self.assertAlmostEqual(c["base"] - c["retenue"], 6655, places=3)

    def test_rien_sans_virement(self):
        self.assertEqual(R.loyer(0)["retenue"], 0.0)


class TestHonoraire(unittest.TestCase):
    def test_note_actuelle(self):
        c = R.honoraire(239, 38)
        self.assertEqual((c["ht"], c["timbre"], c["assiette"], c["retenue"], c["net"]),
                         (200.0, 1.0, 238.0, 7.14, 231.86))

    def test_la_note_augmente_la_retenue_suit(self):
        c = R.honoraire(298.5, 47.5)           # 250 HT + 47,5 TVA + 1 timbre
        self.assertEqual((c["ht"], c["assiette"], c["retenue"], c["net"]), (250.0, 297.5, 8.925, 289.575))

    def test_sans_tva_l_assiette_est_le_total(self):
        c = R.honoraire(200, 0)
        self.assertEqual((c["assiette"], c["retenue"]), (200.0, 6.0))

    def test_tva_incoherente_on_ne_devine_pas(self):
        c = R.honoraire(100, 38)               # 38 de TVA à 19 % supposerait 200 de HT
        self.assertEqual((c["assiette"], c["retenue"]), (100.0, 3.0))


class TestVirement(unittest.TestCase):
    def test_cas_normal(self):
        r = R.retenue_du_virement(239, 7.14, 231.86)
        self.assertTrue(r["accepte"])
        self.assertEqual((r["retenue"], r["notes_reprises"]), (7.14, 0))

    def test_note_payee_en_entier(self):
        r = R.retenue_du_virement(239, 7.14, 239)
        self.assertTrue(r["accepte"])
        self.assertEqual((r["retenue"], r["non_prelevee"]), (0.0, 7.14))

    def test_rattrapage_du_29_12_2026(self):
        r = R.retenue_du_virement(239, 7.14, 217.58, [7.14, 7.14])
        self.assertTrue(r["accepte"])
        self.assertEqual((r["retenue"], r["notes_reprises"]), (21.42, 2))

    def test_rattrapage_partiel(self):
        r = R.retenue_du_virement(239, 7.14, 224.72, [7.14, 7.14])
        self.assertEqual((r["accepte"], r["retenue"], r["notes_reprises"]), (True, 14.28, 1))

    def test_pas_de_rattrapage_sans_arriere(self):
        self.assertFalse(R.retenue_du_virement(239, 7.14, 217.58)["accepte"])

    def test_un_ecart_quelconque_n_est_pas_une_retenue(self):
        r = R.retenue_du_virement(239, 7.14, 230, [7.14])
        self.assertFalse(r["accepte"])
        self.assertIn("9.000", r["raison"])

    def test_arrieres_de_montants_differents(self):
        r = R.retenue_du_virement(298.5, 8.925, 275.295, [7.14, 7.14])
        self.assertEqual((r["accepte"], r["retenue"], r["notes_reprises"]), (True, 23.205, 2))


class TestArrieres(unittest.TestCase):
    def test_deux_notes_payees_en_entier(self):
        self.assertEqual(R.arrieres([{"due": 7.14, "passee": 7.14}, {"due": 7.14, "passee": 0},
                                     {"due": 7.14, "passee": 0}]), [7.14, 7.14])

    def test_le_rattrapage_eteint_les_arrieres(self):
        self.assertEqual(R.arrieres([{"due": 7.14, "passee": 0}, {"due": 7.14, "passee": 0},
                                     {"due": 7.14, "passee": 21.42}]), [])

    def test_rattrapage_partiel_le_plus_ancien_d_abord(self):
        self.assertEqual(R.arrieres([{"due": 7.14, "passee": 0}, {"due": 8.925, "passee": 0},
                                     {"due": 7.14, "passee": 14.28}]), [8.925])


class TestRegles(unittest.TestCase):
    REGLES = [{"nature": R.LOYER, "motif_virement": "Habib Guizani"},
              {"nature": R.HONORAIRES, "motif_virement": "NIZAR BELGUITH"},
              {"nature": R.HONORAIRES, "motif_virement": ""}]

    def test_le_libelle_bancaire_designe_la_regle(self):
        self.assertEqual(R.regle_du_virement("VIREMENT TN MM BQ NIZAR BELGUITH", self.REGLES)["nature"], R.HONORAIRES)
        self.assertEqual(R.regle_du_virement("VIREMENT TN MM BQ HABIB GUIZANI", self.REGLES)["nature"], R.LOYER)

    def test_un_texte_vide_ne_reconnait_rien(self):
        self.assertIsNone(R.regle_du_virement("VIREMENT TN MM BQ STE JEGHAM", self.REGLES))
        self.assertIsNone(R.regle_du_virement("VIREMENT", [{"nature": R.LOYER, "motif_virement": " "}]))

    def test_identifiant_compact(self):
        self.assertEqual(R.identifiant_compact(" 0740 9774 "), "07409774")
        self.assertEqual(R.identifiant_compact("1144181a/m/000"), "1144181AM000")


if __name__ == "__main__":
    unittest.main()
