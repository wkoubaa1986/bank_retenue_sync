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


TAXES_RNTA = [{"charge_type": "On Net Total", "account_head": "TVA 7% - A&S", "tax_amount": 16.355},
              {"charge_type": "On Net Total", "account_head": "TVA 19% - A&S", "tax_amount": 894.118},
              {"charge_type": "Actual", "account_head": "Timbre Fiscal - A&S", "tax_amount": 1.0}]
CERT = {"etat_depot": "Recue", "retenue_tva": 227.617, "pdf_lu": 1, "customer": "R.N.T.A",
        "sales_invoice": "ACC-SINV-2026-00628"}
FACTURE = {"docstatus": 1, "customer": "R.N.T.A", "outstanding_amount": 0.0, "tva": 910.473}
DETTE = [{"dette_pe": "ACC-PAY-2026-02944", "reste": 227.608}]


class TestComptesDeTva(unittest.TestCase):
    def test_le_timbre_n_est_pas_de_la_tva(self):
        self.assertEqual(T.comptes_tva_de(TAXES_RNTA),
                         [("TVA 7% - A&S", 16.355), ("TVA 19% - A&S", 894.118)])

    def test_la_retenue_se_partage_au_prorata_et_tombe_juste(self):
        parts = T.repartir_sur_comptes(227.608, T.comptes_tva_de(TAXES_RNTA))
        self.assertEqual(parts, [("TVA 7% - A&S", 4.089), ("TVA 19% - A&S", 223.519)])
        self.assertEqual(round(sum(p for _c, p in parts), 3), 227.608)

    def test_une_facture_a_un_seul_taux_prend_tout(self):
        self.assertEqual(T.repartir_sur_comptes(50.0, [("TVA 19% - A&S", 200.0)]),
                         [("TVA 19% - A&S", 50.0)])

    def test_sans_ligne_de_tva_le_compte_par_defaut(self):
        self.assertEqual(T.repartir_sur_comptes(50.0, []), [(T.COMPTE_TVA_DEFAUT, 50.0)])


class TestPlanDePassage(unittest.TestCase):
    """`plan_passage` : ce que l'ecriture de la TVA retenue a le droit de faire."""

    def test_la_dette_est_reprise_et_l_ecriture_prend_sa_place(self):
        """RNTA : facture soldee par 227,608 de « Dette a comprendre ». La dette disparait,
        l'ecriture vaut le reste de la facture, 9 millimes d'ecart avec le certificat."""
        plan = T.plan_passage(CERT, FACTURE, DETTE)
        self.assertTrue(plan["ok"])
        self.assertEqual(plan["a_reprendre"], [{"dette_pe": "ACC-PAY-2026-02944", "montant": 227.608}])
        self.assertEqual((plan["montant"], plan["ecart"]), (227.608, 0.009))

    def test_une_dette_plus_grosse_n_est_diminuee_que_de_la_retenue(self):
        plan = T.plan_passage(CERT, FACTURE, [{"dette_pe": "PE-1", "reste": 500.0}])
        self.assertEqual(plan["a_reprendre"], [{"dette_pe": "PE-1", "montant": 227.617}])
        self.assertEqual((plan["montant"], plan["ecart"]), (227.617, 0.0))

    def test_une_facture_encore_ouverte_ne_touche_a_aucune_dette(self):
        plan = T.plan_passage(CERT, dict(FACTURE, outstanding_amount=300.0), DETTE)
        self.assertEqual((plan["a_reprendre"], plan["montant"]), ([], 227.617))

    def test_l_argent_compte_n_est_jamais_repris(self):
        """Facture soldee par un virement, aucune dette : la retenue n'a pas de place."""
        plan = T.plan_passage(CERT, FACTURE, [])
        self.assertFalse(plan["ok"])
        self.assertIn("argent compté", plan["raison"])

    def test_une_dette_trop_petite_ne_suffit_pas(self):
        plan = T.plan_passage(CERT, FACTURE, [{"dette_pe": "PE-1", "reste": 100.0}])
        self.assertFalse(plan["ok"])

    def test_jamais_deux_fois(self):
        plan = T.plan_passage(dict(CERT, ecriture_tva="ACC-JV-2026-09999"), FACTURE, DETTE)
        self.assertIn("déjà passée", plan["raison"])

    def test_les_refus(self):
        cas = [(dict(CERT, retenue_tva=0), FACTURE, "aucune TVA retenue"),
               (dict(CERT, pdf_lu=0), FACTURE, "aucune TVA retenue"),
               (dict(CERT, sales_invoice=None), FACTURE, "facture non identifiée"),
               (dict(CERT, anomalie=1), FACTURE, "écarté"),
               (dict(CERT, etat_depot="Annule"), FACTURE, "état non exploitable"),
               (CERT, dict(FACTURE, docstatus=2), "non validée"),
               (CERT, dict(FACTURE, customer="AUTRE"), "appartient"),
               (CERT, dict(FACTURE, tva=100.0), "dépasse la TVA de la facture"),
               (CERT, None, "introuvable")]
        for cert, facture, attendu in cas:
            plan = T.plan_passage(cert, facture, DETTE)
            self.assertFalse(plan["ok"], attendu)
            self.assertIn(attendu, plan["raison"])


if __name__ == "__main__":
    unittest.main()
