"""La dette bilan : un ajustement NEGATIF, du par Economiq, a part de ses achats.

Novembre 2026 : bénéfice Aqua World 2,500 + achats Economiq 227,080 − ventes Economiq 240,000 =
−10,420. Jusqu'au 08/12/2026, `echeancier.ajuster` n'absorbait que du positif : la somme ne
reduisait rien et n'apparaissait nulle part. Elle forme desormais sa propre echeance, au consolide,
au reglement et dans le rapport — jamais fondue dans les echeances des commandes.

Fonctions pures uniquement : ni site, ni base.
"""
import unittest

from bank_retenue_sync.partenaire import echeancier
from bank_retenue_sync.partenaire.echeancier import COMMANDES, DETTE_BILAN


def _mois(cle, echeances, ajustement=0.0, report=0.0):
    return {"mois": cle, "ajustement": ajustement, "report": report, "echeances": echeances}


def _e(date, montant):
    return {"date": date, "montant": montant, "deduit": 0.0, "note": "M+1",
            "statut": "non_payé", "paye": 0.0, "reste": montant}


class TestDetteBilanDuMois(unittest.TestCase):

    def test_un_ajustement_negatif_est_une_dette_bilan(self):
        self.assertEqual(echeancier.dette_bilan(-10.42, "2026-11"),
                         {"mois": "2026-11", "date": "2026-12-31", "montant": 10.42,
                          "libelle": "Dette bilan 11-2026"})

    def test_echeance_a_la_fin_du_mois_suivant_meme_en_decembre(self):
        self.assertEqual(echeancier.dette_bilan(-5, "2026-12")["date"], "2027-01-31")

    def test_un_ajustement_positif_ou_nul_n_en_est_pas_une(self):
        for ajustement in (425.07, 0.0, -0.0004, None):
            self.assertIsNone(echeancier.dette_bilan(ajustement, "2026-11"), ajustement)


class TestDetteBilanAuConsolide(unittest.TestCase):

    def test_une_ligne_a_part_meme_le_jour_d_une_echeance_d_achats(self):
        lignes = echeancier.consolider([
            _mois("2026-10", [_e("2026-12-31", 100.0)]),
            _mois("2026-11", [_e("2026-12-31", 50.0)], ajustement=-10.42),
        ])
        self.assertEqual([(l["date"], l["nature"], l["montant"]) for l in lignes],
                         [("2026-12-31", COMMANDES, 150.0),
                          ("2026-12-31", DETTE_BILAN, 10.42)])
        bilan = lignes[1]
        self.assertEqual((bilan["libelle"], bilan["reste"], bilan["statut"]),
                         ("Dette bilan 11-2026", 10.42, "non_payé"))
        self.assertIn("Dette bilan", bilan["detail"])
        self.assertNotIn("libelle", lignes[0])

    def test_un_mois_positif_ne_cree_aucune_dette_bilan(self):
        lignes = echeancier.consolider([_mois("2026-10", [_e("2026-12-31", 100.0)],
                                              ajustement=425.07)])
        self.assertEqual([l["nature"] for l in lignes], [COMMANDES])

    def test_le_reglement_eteint_la_plus_ancienne_d_abord_puis_la_dette_bilan(self):
        etat = echeancier.etat(
            [_mois("2026-11", [_e("2026-11-30", 30.0), _e("2026-12-31", 30.0)],
                   ajustement=-10.42)],
            [{"payment_entry": "PE-1", "date": "2026-12-05", "montant": 65.0}])
        self.assertEqual([(l["date"], l["nature"], l["paye"], l["reste"], l["statut"])
                          for l in etat["lignes"]],
                         [("2026-11-30", COMMANDES, 30.0, None, "payé"),
                          ("2026-12-31", COMMANDES, 30.0, None, "payé"),
                          ("2026-12-31", DETTE_BILAN, 5.0, 5.42, "partiel")])
        self.assertEqual(etat["reste"], 5.42)
        self.assertEqual(etat["par_nature"], {
            COMMANDES: {"total": 60.0, "paye": 60.0, "reste": 0.0},
            DETTE_BILAN: {"total": 10.42, "paye": 5.0, "reste": 5.42}})

    def test_un_report_du_par_aqua_eteint_aussi_la_dette_bilan(self):
        """Le report d'un mois positif va sur la plus ancienne echeance OUVERTE, quelle qu'elle soit."""
        etat = echeancier.etat([_mois("2026-11", [], ajustement=-10.42),
                                _mois("2026-12", [], report=4.0)], [])
        (bilan,) = etat["lignes"]
        self.assertEqual((bilan["nature"], bilan["montant"], bilan["reste"]),
                         (DETTE_BILAN, 6.42, 6.42))

    def test_la_projection_nomme_la_nouvelle_dette_bilan(self):
        avant = echeancier.consolider([_mois("2026-10", [_e("2026-12-31", 100.0)])])
        apres = echeancier.consolider([_mois("2026-10", [_e("2026-12-31", 100.0)]),
                                       _mois("2026-11", [], ajustement=-10.42)])
        self.assertEqual(echeancier.changements(avant, apres), [
            {"date": "2026-12-31", "nouvelle": True, "montant_avant": 0.0,
             "montant_apres": 10.42, "reste_avant": 0.0, "reste_apres": 10.42,
             "nature": DETTE_BILAN, "libelle": "Dette bilan 11-2026"}])


class TestDetteBilanEnComptabilite(unittest.TestCase):

    def test_la_ligne_au_debit_donne_un_ajustement_negatif(self):
        from bank_retenue_sync.partenaire.ecriture import (
            CLIENT, COMPTE_DEBITEURS, ajustement_des_lignes)
        lignes = [{"account": COMPTE_DEBITEURS, "party": CLIENT, "debit": 10.42, "credit": 0.0}]
        self.assertAlmostEqual(ajustement_des_lignes(lignes), -10.42, places=3)

    def test_l_equilibre_de_novembre(self):
        from bank_retenue_sync.partenaire.ecriture import equilibre
        self.assertAlmostEqual(equilibre(2.5, 227.08, 0.0, 240.0), -10.42, places=3)


class TestDetteBilanAuReglement(unittest.TestCase):

    def _commande(self, nom, date, dette):
        return {"sales_order": nom, "date": date, "dette": dette, "pieces": ["PE-" + nom]}

    def _bilan(self, je, date, dette):
        return {"sales_order": None, "journal_entry": je, "nature": DETTE_BILAN,
                "libelle": "Dette bilan 11-2026", "date": date, "dette": dette, "pieces": []}

    def test_ordre_par_date_puis_commandes_avant_la_dette_bilan(self):
        from bank_retenue_sync.partenaire.paiement import ordonner
        cibles = ordonner([self._bilan("JE-1", "2026-11-30", 10.42),
                           self._commande("SO-DEC", "2026-12-02", 50.0),
                           self._commande("SO-NOV", "2026-11-30", 20.0)])
        self.assertEqual([c.get("sales_order") or c.get("journal_entry") for c in cibles],
                         ["SO-NOV", "JE-1", "SO-DEC"])

    def test_le_plan_regle_l_ecriture_sans_piece_a_remplacer(self):
        from bank_retenue_sync.partenaire.paiement import planifier
        plan, avance = planifier(25.0, [self._commande("SO-NOV", "2026-11-03", 20.0),
                                        self._bilan("JE-1", "2026-11-30", 10.42)])
        self.assertEqual(avance, 0.0)
        commande, bilan = plan
        self.assertNotIn("journal_entry", commande)
        self.assertEqual((bilan["journal_entry"], bilan["libelle"], bilan["regle"],
                          bilan["dette_apres"], bilan["pieces"]),
                         ("JE-1", "Dette bilan 11-2026", 5.0, 5.42, []))

    def test_l_empreinte_distingue_les_ecritures(self):
        from bank_retenue_sync.partenaire.paiement import empreinte, planifier
        a, _ = planifier(5.0, [self._bilan("JE-1", "2026-11-30", 10.42)])
        b, _ = planifier(5.0, [self._bilan("JE-2", "2026-11-30", 10.42)])
        self.assertNotEqual(empreinte(a), empreinte(b))


class TestDetteBilanAuRapport(unittest.TestCase):

    def _novembre(self):
        from bank_retenue_sync.tests.test_rapport import donnees_juin
        d = donnees_juin()
        d.update({
            "mois": "2026-11", "libelle": "Novembre 2026", "nom_du_mois": "Novembre",
            "mois_suivant": "Décembre 2026", "enregistre": True, "valide": False,
            "bilan": {"aqua": {"ventes": 10.0, "achats": 7.5, "benefice": 2.5},
                      "partenaire": {"ventes": 240.0, "achats": 227.08, "benefice": 12.92}},
            "charges_libres": [], "total_charges": 0.0, "solde_net": -10.42,
            "ajustement": -10.42, "report": 0.0,
            "echeancier_corrige": [
                {"date": "2026-11-30", "montant": 3061.24, "deduit": 0.0, "note": "M (fin du mois)"},
                {"date": "2026-12-31", "montant": 3061.24, "deduit": 0.0, "note": "M+1"},
                {"date": "2027-01-31", "montant": 3061.24, "deduit": 0.0, "note": "M+2"}],
            "dette_bilan": echeancier.dette_bilan(-10.42, "2026-11"),
            "reste_par_nature": {COMMANDES: {"total": 6122.48, "paye": 0.0, "reste": 6122.48},
                                 DETTE_BILAN: {"total": 10.42, "paye": 0.0, "reste": 10.42}},
            "consolide": [
                {"date": "2026-11-30", "nature": COMMANDES, "montant": 3061.24, "paye": None,
                 "reste": 3061.24, "statut": "non_payé", "detail": "2026-11 M : +3061.240"},
                {"date": "2026-12-31", "nature": COMMANDES, "montant": 3061.24, "paye": None,
                 "reste": 3061.24, "statut": "non_payé", "detail": "2026-11 M+1 : +3061.240"},
                {"date": "2026-12-31", "nature": DETTE_BILAN, "libelle": "Dette bilan 11-2026",
                 "montant": 10.42, "paye": None, "reste": 10.42, "statut": "non_payé",
                 "detail": "2026-11 Dette bilan (ajustement −10.420) : +10.420"}],
        })
        return d

    def test_la_prose_dit_que_la_dette_augmente(self):
        from bank_retenue_sync.partenaire import rapport
        texte = rapport.prose_deterministe(self._novembre())["absorption"]
        self.assertIn("dette bilan", texte)
        self.assertIn("10,420", texte)
        self.assertIn("2026-12-31", texte)
        self.assertNotIn("Aucune absorption", texte)

    def test_le_rapport_court_la_montre_a_part_des_achats(self):
        from bank_retenue_sync.partenaire import rapport
        texte = rapport.rendre_court(self._novembre())
        self.assertIn("## Dette bilan", texte)
        self.assertLess(texte.index("## Échéances"), texte.index("## Dette bilan"))
        self.assertIn("| 2026-12-31 | 10,420 | Dette bilan 11-2026 |", texte)
        self.assertIn("- achats : 6 122,480 TND", texte)
        self.assertIn("- dette bilan : 10,420 TND (Dette bilan 11-2026, le 2026-12-31 : 10,420)",
                      texte)

    def test_le_rapport_long_la_montre_au_paragraphe_3(self):
        from bank_retenue_sync.partenaire import rapport
        texte = rapport.rendre(self._novembre())
        self.assertIn("### Dette bilan", texte)
        self.assertLess(texte.index("## 3."), texte.index("### Dette bilan"))
        self.assertLess(texte.index("### Dette bilan"), texte.index("## 4."))

    def test_le_garde_fou_autorise_le_montant_de_la_dette_bilan(self):
        from bank_retenue_sync.partenaire import rapport
        self.assertIn(10.42, rapport.valeurs_autorisees(self._novembre()))

    def test_un_mois_positif_n_a_pas_de_section_dette_bilan(self):
        from bank_retenue_sync.tests.test_rapport import donnees_juin
        from bank_retenue_sync.partenaire import rapport
        self.assertNotIn("Dette bilan", rapport.rendre_court(donnees_juin()))


if __name__ == "__main__":
    unittest.main()
