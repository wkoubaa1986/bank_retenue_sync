"""La retenue de TVA lue dans le PDF d'un certificat reçu, et l'extension des fichiers joints.

Certificat de la RNTA n° 55/05/26 (21/05/2026) : 58,499 de retenue d'impot dans l'export du
portail, et 227,617 de retenue de TVA que seul le PDF porte. Tout est pur : ni base, ni fichier.
"""
import unittest

from bank_retenue_sync import fichiers
from bank_retenue_sync.tej import retenue_tva as T

RNTA = """Montants égaux ou supérieurs à 1.000 D y
compris la TVA
233.645 16.355 250.000 4088 1.0 2.500 243.412
de 15%
4 705.882 894.117 5 599.999 223529 1.0 55.999 5 320.471
Total 5 849.999 58.499 5 563.883
"""
PRIVE = """de 15%
1 000.000 190.000 1 190.000 0 1.0 11.900 1 178.100
Total 1 190.000 11.900 1 178.100
"""
CERT_RNTA = {"total_brut": 5849.999, "total_tva": 910.472, "montant_retenue": 58.499}


class TestLectureDuTotal(unittest.TestCase):
    def test_la_retenue_de_tva_est_ce_qui_manque_au_total(self):
        lu = T.lire_total(RNTA)
        self.assertEqual((lu["brut"], lu["retenue"], lu["servi"]), (5849.999, 58.499, 5563.883))
        self.assertEqual(lu["retenue_tva"], 227.617)

    def test_un_certificat_prive_n_en_porte_pas(self):
        self.assertEqual(T.lire_total(PRIVE)["retenue_tva"], 0.0)

    def test_un_millime_d_arrondi_n_est_pas_une_retenue(self):
        self.assertEqual(T.lire_total("Total 1 190.000 11.900 1 178.099")["retenue_tva"], 0.0)

    def test_un_total_sans_decimales_est_illisible(self):
        """UBCI, 06/08/2026 : « Total 62.999 629 62.370 ». On ne devine pas la virgule."""
        self.assertIsNone(T.lire_total("52.941 10.058 62.999 0 1.0 629 62.370\nTotal 62.999 629 62.370\n"))

    def test_un_texte_vide_ou_sans_total_est_illisible(self):
        self.assertIsNone(T.lire_total(None))
        self.assertIsNone(T.lire_total("scan sans couche texte"))

    def test_deux_totaux_ne_prouvent_rien(self):
        self.assertIsNone(T.lire_total(PRIVE + PRIVE))


class TestControleContreLeCertificat(unittest.TestCase):
    def test_le_pdf_de_la_rnta_est_bien_le_sien(self):
        self.assertEqual(T.controler(CERT_RNTA, T.lire_total(RNTA)), "")

    def test_le_pdf_d_un_autre_certificat_est_refuse(self):
        self.assertIn("TTC", T.controler(CERT_RNTA, T.lire_total(PRIVE)))

    def test_une_retenue_qui_ne_correspond_pas_est_refusee(self):
        cert = dict(CERT_RNTA, montant_retenue=585.0)
        self.assertIn("retenue du PDF", T.controler(cert, T.lire_total(RNTA)))

    def test_une_retenue_de_tva_superieure_a_la_tva_est_refusee(self):
        cert = dict(CERT_RNTA, total_tva=100.0)
        self.assertIn("dépasse la TVA", T.controler(cert, T.lire_total(RNTA)))

    def test_un_montant_servi_trop_grand_est_refuse(self):
        lu = T.lire_total("Total 1 190.000 11.900 1 190.000")
        self.assertIn("servi", T.controler({"total_brut": 1190.0, "total_tva": 190.0,
                                            "montant_retenue": 11.9}, lu))

    def test_un_pdf_illisible_n_ecrit_rien(self):
        self.assertTrue(T.controler(CERT_RNTA, None))


class TestExtensionDUnPdf(unittest.TestCase):
    NOM = "Retenue à la source du 21-05-2026 -FAC-02-2026-01151 - Sté R.N.T.A"

    def test_un_pdf_sans_extension_la_reçoit(self):
        self.assertEqual(fichiers.nom_avec_extension(self.NOM, b"%PDF-1.7"), self.NOM + ".pdf")

    def test_un_pdf_deja_nomme_ne_change_pas(self):
        self.assertEqual(fichiers.nom_avec_extension("certificat.PDF", b"%PDF-1.7"), "")

    def test_un_fichier_qui_n_est_pas_un_pdf_ne_change_pas(self):
        self.assertEqual(fichiers.nom_avec_extension("photo", b"\x89PNG\r"), "")
        self.assertEqual(fichiers.nom_avec_extension("note.txt", b"Bonjo"), "")

    def test_sans_nom_ou_sans_contenu_rien(self):
        self.assertEqual(fichiers.nom_avec_extension("", b"%PDF-"), "")
        self.assertEqual(fichiers.nom_avec_extension("x", b""), "")


if __name__ == "__main__":
    unittest.main()
