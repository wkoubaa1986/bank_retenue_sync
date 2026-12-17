"""Tests des regles pures de la cloture mensuelle : periode, ventilation TVA, echeancier.

Ces trois modules n'ont besoin ni de site ni de base : ce sont eux qui portent les arrondis et
les regles de repartition, donc eux qui doivent etre couverts. Le reste de la cloture n'est que
de la lecture.
"""
import glob
import json
import os
import re
import unittest
from datetime import date, datetime

from bank_retenue_sync.facturation import periode, tva
from bank_retenue_sync.partenaire import echeancier


class TestGabaritsDePage(unittest.TestCase):
    """Le garde-fou de l'apostrophe : il coute une seconde et a deja sauve deux ecrans.

    `frappe.build.scrub_html_template` pretend echapper le caractere apostrophe mais le remplace
    par lui-meme, puis enveloppe le gabarit dans des apostrophes simples. Une seule suffit a
    fermer la chaine et a casser TOUT le script de la page — qui cesse alors de s afficher, sans
    erreur serveur, sans ligne de log, sans rien. Les commentaires HTML sont retires avant ce
    traitement ; les commentaires CSS, non.
    """

    def test_aucune_apostrophe_dans_les_gabarits(self):
        racine = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                              "bank_retenue_sync", "page")
        gabarits = glob.glob(os.path.join(racine, "*", "*.html"))
        self.assertTrue(gabarits, "aucun gabarit de page trouve : le test ne verifie rien")
        for chemin in gabarits:
            with open(chemin, encoding="utf-8") as f:
                contenu = f.read()
            # Les commentaires HTML sont retires par Frappe AVANT l echappement : une
            # apostrophe qui y vit ne sort jamais dans le gabarit. On applique le meme
            # retrait, sinon le garde-fou signale des lignes parfaitement sures.
            sans_commentaires = re.sub(r"<!--.*?-->", "", contenu, flags=re.S)
            fautives = [n for n, ligne in enumerate(sans_commentaires.splitlines(), 1)
                        if "'" in ligne]
            self.assertFalse(
                fautives,
                "%s : apostrophe(s) ligne(s) %s — le gabarit casserait le script de la page"
                % (os.path.basename(chemin), fautives))


class TestReferenceDePaiement(unittest.TestCase):
    """Séparer le n° de pièce de la référence bancaire — les quatre formes relevées en base."""

    def _decomposer(self, ref):
        from bank_retenue_sync.facturation.reglement import decomposer_reference
        return decomposer_reference(ref)

    def test_cheque_numero_et_banque_emettrice(self):
        self.assertEqual(self._decomposer("9416665 - BNA / BR:90027975"),
                         {"piece": "9416665 - BNA", "banque": "90027975"})

    def test_traite(self):
        self.assertEqual(self._decomposer("11376605424- / RE:FT26198BPZR0"),
                         {"piece": "11376605424", "banque": "FT26198BPZR0"})

    def test_aramex(self):
        self.assertEqual(
            self._decomposer("Aramex N: 48812240514 Virement recu N: FT26189VC29V"),
            {"piece": "Aramex n° 48812240514", "banque": "FT26189VC29V"})

    def test_virement_la_tete_est_la_reference_bancaire(self):
        """Rien à afficher comme pièce : le numéro EST la référence bancaire."""
        self.assertEqual(self._decomposer("FT26211D5NMC - Banque Zitouna"),
                         {"piece": "", "banque": "FT26211D5NMC"})

    def test_vide(self):
        self.assertEqual(self._decomposer(""), {"piece": "", "banque": ""})
        self.assertEqual(self._decomposer(None), {"piece": "", "banque": ""})

    def test_seuls_cheque_traite_virement_portent_un_numero(self):
        from bank_retenue_sync.facturation.factures import _porte_un_numero
        for mode in ("Chèque", "Traite bancaire LC", "Virement", "cheque"):
            self.assertTrue(_porte_un_numero(mode), mode)
        # Pour ceux-ci, `reference_no` porte un nom de document, pas un n° de pièce : les
        # traiter comme un numéro empêchait de sommer les versements d'une même facture.
        for mode in ("Espèces", "Dette non payée", "Retenue a la source vente", "", None):
            self.assertFalse(_porte_un_numero(mode), mode)


class TestEspecesPresumees(unittest.TestCase):
    """Imputer le reste dû en espèces — sans jamais le confondre avec un règlement réel."""

    def _presumer(self, paiements, reste):
        from bank_retenue_sync.facturation.factures import presumer_especes
        return presumer_especes(paiements, reste)

    def _especes(self, montant, nombre=1):
        return {"mode": "Espèces", "piece": "", "banque": "", "montant": montant,
                "nombre": nombre, "date": "", "payment_entry": "ACC-PAY-1"}

    def test_sans_reste_du_rien_ne_change(self):
        depart = [self._especes(100.0)]
        self.assertEqual(self._presumer(depart, 0), depart)
        self.assertEqual(self._presumer(depart, 0.0005), depart)

    def test_facture_sans_especes_recoit_une_ligne_neuve(self):
        r = self._presumer([{"mode": "Chèque", "piece": "123-BNA", "banque": "90028025",
                             "montant": 400.0, "nombre": 1, "date": "",
                             "payment_entry": "ACC-PAY-2"}], 100.0)
        self.assertEqual(len(r), 2)
        ligne = [l for l in r if l["mode"] == "Espèces"][0]
        self.assertEqual(ligne["montant"], 100.0)
        self.assertEqual(ligne["presume"], 100.0)
        # Aucune piece derriere : ni compteur de versements, ni lien.
        self.assertEqual(ligne["nombre"], 0)
        self.assertIsNone(ligne["payment_entry"])

    def test_especes_existantes_la_presomption_s_y_ajoute(self):
        r = self._presumer([self._especes(500.0, nombre=2)], 120.0)
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["montant"], 620.0)
        self.assertEqual(r[0]["presume"], 120.0)
        self.assertEqual(r[0]["nombre"], 2)

    def test_l_original_n_est_pas_modifie(self):
        depart = [self._especes(500.0)]
        self._presumer(depart, 120.0)
        self.assertEqual(depart[0]["montant"], 500.0)
        self.assertNotIn("presume", depart[0])

    def test_le_cheque_ne_capte_jamais_la_presomption(self):
        """Seules des espèces sans pièce absorbent le reste : un chèque a un numéro."""
        r = self._presumer([{"mode": "Chèque", "piece": "123-BNA", "banque": "", "montant": 400.0,
                             "nombre": 1, "date": "", "payment_entry": "ACC-PAY-2"}], 50.0)
        cheque = [l for l in r if l["mode"] == "Chèque"][0]
        self.assertEqual(cheque["montant"], 400.0)
        self.assertNotIn("presume", cheque)


class TestPeriode(unittest.TestCase):
    def test_defaut_est_le_mois_precedent(self):
        self.assertEqual(periode.normaliser(None, date(2026, 8, 13)), "2026-07")
        self.assertEqual(periode.normaliser("", date(2026, 1, 3)), "2025-12")

    def test_cle_illisible_retombe_sur_le_defaut(self):
        self.assertEqual(periode.normaliser("2026-13", date(2026, 8, 13)), "2026-07")
        self.assertEqual(periode.normaliser("juillet", date(2026, 8, 13)), "2026-07")

    def test_bornes_inclusives(self):
        self.assertEqual(periode.bornes("2026-02"), ("2026-02-01", "2026-02-28"))
        self.assertEqual(periode.bornes("2024-02"), ("2024-02-01", "2024-02-29"))
        self.assertEqual(periode.bornes("2026-12"), ("2026-12-01", "2026-12-31"))

    def test_libelle(self):
        self.assertEqual(periode.libelle("2026-07"), "juillet 2026")

    def test_derniers_part_du_mois_clos(self):
        mois = periode.derniers(3, date(2026, 1, 15))
        self.assertEqual([m["cle"] for m in mois], ["2025-12", "2025-11", "2025-10"])


class TestVentilationTVA(unittest.TestCase):
    def test_deux_taux_sur_une_meme_facture(self):
        """Le cas que la division par le taux ne sait pas traiter."""
        lignes = [{"item_code": "A", "net_amount": 100.0},
                  {"item_code": "B", "net_amount": 200.0}]
        taxes = [
            {"rate": 19, "tax_amount": 19.0,
             "item_wise_tax_detail": json.dumps({"A": [19, 19.0]})},
            {"rate": 7, "tax_amount": 14.0,
             "item_wise_tax_detail": json.dumps({"B": [7, 14.0]})},
        ]
        r = tva.ventiler(lignes, taxes, net_total=300.0, total_taxes=33.0)
        self.assertEqual(r["source"], "detail")
        self.assertEqual([(t["taux"], t["base"], t["tva"]) for t in r["taux"]],
                         [(19.0, 100.0, 19.0), (7.0, 200.0, 14.0)])
        self.assertEqual(r["ecart_base"], 0.0)
        self.assertEqual(r["ecart_tva"], 0.0)

    def test_ligne_exoneree_ne_gonfle_aucune_base(self):
        lignes = [{"item_code": "A", "net_amount": 100.0},
                  {"item_code": "EXO", "net_amount": 50.0}]
        taxes = [{"rate": 19, "tax_amount": 19.0,
                  "item_wise_tax_detail": json.dumps({"A": [19, 19.0], "EXO": [0, 0]})}]
        r = tva.ventiler(lignes, taxes, net_total=150.0, total_taxes=19.0)
        self.assertEqual(r["taux"], [{"taux": 19.0, "base": 100.0, "tva": 19.0}])
        self.assertEqual(r["base_exoneree"], 50.0)
        self.assertEqual(r["ecart_base"], 0.0)

    def test_repli_par_division_est_signale(self):
        """Sans detail par article, on divise — mais on le DIT."""
        r = tva.ventiler([{"item_code": "A", "net_amount": 100.0}],
                         [{"rate": 19, "tax_amount": 19.0, "item_wise_tax_detail": ""}],
                         net_total=100.0, total_taxes=19.0)
        self.assertEqual(r["source"], "division")
        self.assertEqual(r["taux"], [{"taux": 19.0, "base": 100.0, "tva": 19.0}])

    def test_timbre_fiscal_n_est_pas_un_ecart(self):
        """Une taxe a montant fixe (timbre) entre dans le total sans se rattacher a une base."""
        lignes = [{"item_code": "A", "net_amount": 100.0}]
        taxes = [
            {"rate": 19, "tax_amount": 19.0,
             "item_wise_tax_detail": json.dumps({"A": [19, 19.0]})},
            {"rate": 0, "tax_amount": 1.0, "description": "Timbre Fiscal",
             "item_wise_tax_detail": json.dumps({"A": [0, 0]})},
        ]
        r = tva.ventiler(lignes, taxes, net_total=100.0, total_taxes=20.0)
        self.assertEqual(r["autres_taxes"], 1.0)
        self.assertEqual(r["autres_taxes_libelles"], ["Timbre Fiscal"])
        self.assertEqual(r["total_tva"], 19.0)
        self.assertEqual(r["ecart_tva"], 0.0)
        self.assertEqual(r["ecart_base"], 0.0)
        self.assertEqual(r["base_exoneree"], 0.0)

    def test_taux_zero_sur_la_ligne_mais_reel_par_article(self):
        """Le cas reel : `rate` vaut 0 sur la ligne, le taux vit dans le detail par article."""
        lignes = [{"item_code": "A", "net_amount": 100.0},
                  {"item_code": "B", "net_amount": 200.0}]
        taxes = [{"rate": 0, "tax_amount": 33.0, "description": "TVA",
                  "item_wise_tax_detail": json.dumps({"A": [19, 19.0], "B": [7, 14.0]})}]
        r = tva.ventiler(lignes, taxes, net_total=300.0, total_taxes=33.0)
        self.assertEqual([(t["taux"], t["base"]) for t in r["taux"]],
                         [(19.0, 100.0), (7.0, 200.0)])
        self.assertEqual(r["autres_taxes"], 0.0)
        self.assertEqual(r["ecart_tva"], 0.0)

    def test_ecart_est_rendu_pas_absorbe(self):
        """Une base qui ne retombe pas sur le HT de la facture doit se voir."""
        lignes = [{"item_code": "A", "net_amount": 100.0}]
        taxes = [{"rate": 19, "tax_amount": 19.0,
                  "item_wise_tax_detail": json.dumps({"A": [19, 19.0]})}]
        r = tva.ventiler(lignes, taxes, net_total=140.0, total_taxes=25.0)
        self.assertEqual(r["ecart_base"], 40.0)
        self.assertEqual(r["ecart_tva"], 6.0)

    def test_detail_illisible_bascule_sans_lever(self):
        r = tva.ventiler([{"item_code": "A", "net_amount": 100.0}],
                         [{"rate": 19, "tax_amount": 19.0,
                           "item_wise_tax_detail": "{ceci n'est pas du json"}])
        self.assertEqual(r["source"], "division")
        self.assertEqual(r["total_tva"], 19.0)

    def test_cumul_compte_les_factures_approchees(self):
        exacte = tva.ventiler([{"item_code": "A", "net_amount": 100.0}],
                              [{"rate": 19, "tax_amount": 19.0,
                                "item_wise_tax_detail": json.dumps({"A": [19, 19.0]})}])
        approchee = tva.ventiler([{"item_code": "B", "net_amount": 200.0}],
                                 [{"rate": 19, "tax_amount": 38.0,
                                   "item_wise_tax_detail": ""}])
        c = tva.cumuler([exacte, approchee])
        self.assertEqual(c["taux"], [{"taux": 19.0, "base": 300.0, "tva": 57.0}])
        self.assertEqual(c["factures_par_division"], 1)


class TestEcheancier(unittest.TestCase):
    def test_trois_versements_resomment_au_total(self):
        e = echeancier.brut(1000.0, 2026, 7)
        self.assertEqual([x["date"] for x in e],
                         ["2026-07-31", "2026-08-31", "2026-09-30"])
        self.assertEqual(round(sum(x["montant"] for x in e), 3), 1000.0)

    def test_les_centimes_vont_sur_le_dernier(self):
        e = echeancier.brut(100.0, 2026, 12)
        self.assertEqual([x["montant"] for x in e], [33.333, 33.333, 33.334])
        self.assertEqual([x["date"] for x in e],
                         ["2026-12-31", "2027-01-31", "2027-02-28"])

    def test_ajustement_absorbe_dans_l_ordre(self):
        e = echeancier.brut(300.0, 2026, 7)
        ajuste, report = echeancier.ajuster(e, 150.0)
        self.assertEqual([x["montant"] for x in ajuste], [0.0, 50.0, 100.0])
        self.assertEqual(report, 0.0)

    def test_ajustement_superieur_descend_en_report(self):
        e = echeancier.brut(300.0, 2026, 7)
        ajuste, report = echeancier.ajuster(e, 500.0)
        self.assertEqual([x["montant"] for x in ajuste], [0.0, 0.0, 0.0])
        self.assertEqual(report, 200.0)

    def test_un_mois_sans_commande_n_absorbe_rien(self):
        """Octobre 2026 : aucune commande, trois echeances a 0 — « néant », pas « absorbée »."""
        ajuste, report = echeancier.ajuster(echeancier.brut(0.0, 2026, 10), 425.070)
        self.assertEqual([x["montant"] for x in ajuste], [0.0, 0.0, 0.0])
        self.assertEqual([x["deduit"] for x in ajuste], [0.0, 0.0, 0.0])
        self.assertEqual([x["note"] for x in ajuste],
                         ["M (fin du mois) — néant", "M+1 — néant", "M+2 — néant"])
        self.assertEqual(report, 425.070)

    def test_solde_net_et_ajustement(self):
        """L'ajustement vient EN DÉDUCTION de l'échéancier ; il n'en est pas la base.

        La base, ce sont les COMMANDES du mois. Confondre les deux sortait un échéancier de
        692 DT là où le partenaire en attendait 9 183 — vérifié sur le rapport de juin 2026.
        """
        self.assertEqual(echeancier.solde_net(1000.0, 200.0), 800.0)
        self.assertEqual(echeancier.ajustement(1000.0, 200.0, 50.0), 850.0)
        self.assertEqual(echeancier.ajustement(1000.0, 200.0), 800.0)

    def test_la_chaine_de_juin_2026(self):
        """Rejoue le rapport reçu : commandes 9 183,720 et ajustement 389,450."""
        brut = echeancier.brut(9183.720, 2026, 6)
        self.assertEqual([e["montant"] for e in brut], [3061.24, 3061.24, 3061.24])
        ajuste, report = echeancier.ajuster(brut, 389.450)
        self.assertEqual([e["montant"] for e in ajuste], [2671.79, 3061.24, 3061.24])
        self.assertEqual(report, 0.0)


if __name__ == "__main__":
    unittest.main()


class TestConsolideEconomiq(unittest.TestCase):
    """Le solde inter-mois : ce que le partenaire doit, echeance par echeance."""

    def _mois(self, cle, echeances, report=0.0, ajustement=0.0):
        return {"mois": cle, "report": report, "ajustement": ajustement,
                "echeances": echeances}

    def _e(self, date, montant, **kw):
        return dict({"date": date, "montant": montant, "deduit": 0.0, "note": "",
                     "statut": "non_payé", "paye": 0.0, "reste": montant}, **kw)

    def test_deux_mois_se_cumulent_sur_la_meme_date(self):
        from bank_retenue_sync.partenaire.echeancier import consolider
        r = consolider([
            self._mois("2026-05", [self._e("2026-07-31", 100.0)]),
            self._mois("2026-06", [self._e("2026-07-31", 50.0)]),
        ])
        self.assertEqual([(l["date"], l["montant"]) for l in r], [("2026-07-31", 150.0)])
        self.assertIn("2026-05", r[0]["detail"])
        self.assertIn("2026-06", r[0]["detail"])

    def test_une_echeance_absorbee_ne_compte_pas(self):
        """L'ajustement du mois l'a déjà effacée : la reporter la réclamerait deux fois."""
        from bank_retenue_sync.partenaire.echeancier import consolider
        r = consolider([self._mois("2026-06", [
            self._e("2026-06-30", 0.0, deduit=200.0, statut="absorbé"),
            self._e("2026-07-31", 80.0),
        ])])
        self.assertEqual([l["date"] for l in r], ["2026-07-31"])

    def test_le_report_s_impute_sur_la_plus_ancienne(self):
        from bank_retenue_sync.partenaire.echeancier import etat
        r = etat([
            self._mois("2026-05", [self._e("2026-06-30", 100.0),
                                   self._e("2026-07-31", 100.0)]),
            self._mois("2026-06", [], report=150.0),
        ], [])
        self.assertEqual([(l["date"], l["montant"], l["reste"]) for l in r["lignes"]],
                         [("2026-07-31", 50.0, 50.0)])
        self.assertEqual(r["reste"], 50.0)

    def test_consolider_ne_deduit_plus_le_report(self):
        """Le report se deduit dans `deduire_reports`, plus ici."""
        from bank_retenue_sync.partenaire.echeancier import consolider
        r = consolider([self._mois("2026-05", [self._e("2026-07-31", 100.0)]),
                        self._mois("2026-06", [], report=40.0)])
        self.assertEqual([(l["date"], l["montant"]) for l in r], [("2026-07-31", 100.0)])

    def test_le_report_diminue_l_echeance_de_fin_de_son_mois(self):
        """Octobre 2026 : le report diminue l'echeance du 31/10, pas celle du 31/07 deja payee.

        Sa regle (10/12/2026) : un mois sans commande diminue l'echeance de ce mois ; reecrire au
        partenaire le montant d'une echeance qu'il a deja reglee ferait mentir le rapport suivant.
        """
        from bank_retenue_sync.partenaire.echeancier import etat
        r = etat([self._mois("2026-07", [self._e("2026-07-31", 100.0),
                                         self._e("2026-10-31", 100.0)]),
                  self._mois("2026-10", [], report=30.0)],
                 [{"payment_entry": "PE-1", "date": "2026-08-02", "montant": 100.0}])
        juillet, octobre = r["lignes"]
        self.assertEqual((juillet["montant"], juillet["paye"], juillet["statut"]),
                         (100.0, 100.0, "payé"))
        self.assertNotIn("Ajust. 2026-10", juillet["detail"])
        self.assertEqual((octobre["montant"], octobre["reste"]), (70.0, 70.0))
        self.assertIn("↓ Ajust. 2026-10 (mois sans échéance) : −30.000", octobre["detail"])
        self.assertEqual(r["reste"], 70.0)

    def test_un_report_sans_echeance_a_sa_date_solde_l_ancienne_ouverte_puis_l_excedent(self):
        """Aucune echeance au 31/10 ni apres : le report compense le 31/07 impaye (filet de
        `solder_reports`) ; ce qui depasse est une avance."""
        from bank_retenue_sync.partenaire.echeancier import etat
        r = etat([self._mois("2026-07", [self._e("2026-07-31", 100.0)]),
                  self._mois("2026-10", [], report=150.0)], [])
        self.assertEqual(r["lignes"], [])          # eteinte par le report, rien de paye
        self.assertEqual(r["excedent"], 50.0)      # le surplus n'est pas perdu

    def test_une_echeance_eteinte_par_paiement_et_report_est_payee(self):
        """Aout sans commande ni echeance au 31/08 : le reste du 31/07 s'eteint par le report."""
        from bank_retenue_sync.partenaire.echeancier import etat
        r = etat([self._mois("2026-07", [self._e("2026-07-31", 100.0)]),
                  self._mois("2026-08", [], report=60.0)],
                 [{"payment_entry": "PE-1", "date": "2026-07-31", "montant": 40.0}])
        (l,) = r["lignes"]
        self.assertEqual((l["montant"], l["paye"], l["reste"], l["statut"]),
                         (40.0, 40.0, None, "payé"))

    def test_le_filet_ne_touche_pas_une_echeance_deja_payee(self):
        from bank_retenue_sync.partenaire.echeancier import etat
        r = etat([self._mois("2026-07", [self._e("2026-07-31", 100.0)]),
                  self._mois("2026-10", [], report=30.0)],
                 [{"payment_entry": "PE-1", "date": "2026-08-02", "montant": 100.0}])
        (juillet,) = r["lignes"]
        self.assertEqual((juillet["montant"], juillet["paye"], juillet["statut"]), (100.0, 100.0, "payé"))
        self.assertEqual(r["excedent"], 30.0)

    def test_changements_d_une_projection(self):
        from bank_retenue_sync.partenaire.echeancier import changements
        avant = [{"date": "2026-07-31", "montant": 100.0, "reste": None},
                 {"date": "2026-10-31", "montant": 100.0, "reste": 100.0}]
        apres = [{"date": "2026-07-31", "montant": 100.0, "reste": None},
                 {"date": "2026-10-31", "montant": 70.0, "reste": 70.0},
                 {"date": "2026-11-30", "montant": 20.0, "reste": 20.0}]
        self.assertEqual(changements(avant, apres), [
            {"date": "2026-10-31", "nouvelle": False, "montant_avant": 100.0,
             "montant_apres": 70.0, "reste_avant": 100.0, "reste_apres": 70.0},
            {"date": "2026-11-30", "nouvelle": True, "montant_avant": 0.0,
             "montant_apres": 20.0, "reste_avant": 0.0, "reste_apres": 20.0}])

    def test_statut_selon_le_paiement(self):
        from bank_retenue_sync.partenaire.echeancier import consolider
        r = consolider([self._mois("2026-05", [
            self._e("2026-06-30", 100.0, paye=100.0, reste=0.0, statut="payé"),
            self._e("2026-07-31", 100.0, paye=40.0, reste=60.0, statut="partiel"),
            self._e("2026-08-31", 100.0),
        ])])
        self.assertEqual([l["statut"] for l in r], ["payé", "partiel", "non_payé"])

    def test_historique_vide(self):
        from bank_retenue_sync.partenaire.echeancier import consolider
        self.assertEqual(consolider([]), [])
        self.assertEqual(consolider(None), [])


class TestAmorcePartenaire(unittest.TestCase):
    """L'etat de depart repris du partenaire — constantes, pas calcul.

    ⚠️ UNE AMORCE QUI DERIVE NE SE VOIT PAS. Elle est ecrite une fois puis gelee ; si ses
    montants changent en meme temps que le code, le consolide reclame autre chose que ce qui a
    ete communique, des mois plus tard et sans le moindre signal.
    """

    def _echeances(self):
        from bank_retenue_sync.partenaire.amorce import ECHEANCES
        return {e["date"]: e["montant"] for e in ECHEANCES}

    def test_montants_communiques(self):
        self.assertEqual(self._echeances(),
                         {"2026-07-31": 4266.616, "2026-08-31": 3061.240})

    def test_somme_egale_le_reste_du(self):
        self.assertAlmostEqual(sum(self._echeances().values()), 7327.856, places=3)

    def test_composition_de_juillet(self):
        # mai M+2 (3 616,128 / 3) + juin M+1 (9 183,720 / 3)
        self.assertAlmostEqual(self._echeances()["2026-07-31"], 1205.376 + 3061.240, places=3)

    def test_avance_du_surpaiement_de_juin(self):
        from bank_retenue_sync.partenaire.amorce import ECHEANCES
        avances = {e["date"]: e["avance"] for e in ECHEANCES}
        # 2 700,000 verses le 14/07 pour une echeance de 2 671,790.
        self.assertAlmostEqual(avances["2026-07-31"], 2700.0 - 2671.790, places=3)
        self.assertEqual(avances["2026-08-31"], 0.0)

    def test_reste_du_apres_avance(self):
        from bank_retenue_sync.partenaire.amorce import ECHEANCES
        reste = sum(e["montant"] - e["avance"] for e in ECHEANCES)
        self.assertAlmostEqual(reste, 7299.646, places=3)

    def test_notes_tiennent_dans_le_champ(self):
        """Note est un Data(140) : au-dela, la sauvegarde entiere echoue, elle ne tronque pas."""
        from bank_retenue_sync.partenaire.amorce import ECHEANCES, NOTE_MAX
        for e in ECHEANCES:
            self.assertLessEqual(len(e["note"]), NOTE_MAX, e["date"])


class TestEcritureDeBilan(unittest.TestCase):
    """La ligne d equilibre de l ecriture de bilan — extraction pure."""

    def _l(self, compte, party="", debit=0.0, credit=0.0):
        return {"account": compte, "party": party, "debit": debit, "credit": credit}

    def test_juin_2026(self):
        from bank_retenue_sync.partenaire.ecriture import (
            CLIENT, COMPTE_CHARGES, COMPTE_DEBITEURS, COMPTE_PARTENAIRE,
            ajustement_des_lignes)
        lignes = [
            self._l(COMPTE_CHARGES, debit=198.200),
            self._l(COMPTE_CHARGES, debit=293.250),
            self._l(COMPTE_CHARGES, debit=250.000),
            self._l(COMPTE_PARTENAIRE, credit=352.000),
            self._l(COMPTE_DEBITEURS, party=CLIENT, credit=389.450),
        ]
        self.assertAlmostEqual(ajustement_des_lignes(lignes), 389.450, places=3)
        # 3 061,240 (9 183,720 / 3) − 389,450 = l echeance annoncee au partenaire.
        self.assertAlmostEqual(3061.240 - ajustement_des_lignes(lignes), 2671.790, places=3)

    def test_plusieurs_lignes_au_debiteur(self):
        """Avril 2026 en porte trois : n en lire qu une sous-estimerait de 123,000."""
        from bank_retenue_sync.partenaire.ecriture import (
            CLIENT, COMPTE_DEBITEURS, ajustement_des_lignes)
        lignes = [self._l(COMPTE_DEBITEURS, party=CLIENT, credit=c)
                  for c in (376.500, 67.925, 55.075)]
        self.assertAlmostEqual(ajustement_des_lignes(lignes), 499.500, places=3)

    def test_ignore_les_autres_tiers_et_comptes(self):
        from bank_retenue_sync.partenaire.ecriture import (
            CLIENT, COMPTE_CHARGES, COMPTE_DEBITEURS, ajustement_des_lignes)
        lignes = [
            self._l(COMPTE_DEBITEURS, party="AUTRE CLIENT", credit=999.0),
            self._l(COMPTE_CHARGES, party=CLIENT, credit=888.0),
            self._l(COMPTE_DEBITEURS, party=CLIENT, credit=10.0),
        ]
        self.assertAlmostEqual(ajustement_des_lignes(lignes), 10.0, places=3)

    def test_sans_ligne(self):
        from bank_retenue_sync.partenaire.ecriture import ajustement_des_lignes
        self.assertEqual(ajustement_des_lignes([]), 0.0)
        self.assertEqual(ajustement_des_lignes(None), 0.0)


class TestImputationDesReglements(unittest.TestCase):
    """L imputation des reglements sur l echeancier consolide — fonction pure."""

    def _l(self, date, montant, paye=None):
        return {"date": date, "montant": montant, "paye": paye, "reste": None,
                "statut": "non_payé", "detail": ""}

    def _v(self, nom, date, montant):
        return {"payment_entry": nom, "date": date, "montant": montant}

    def test_la_plus_ancienne_s_eteint_la_premiere(self):
        lignes, reste = echeancier.imputer(
            [self._l("2026-08-31", 300.0), self._l("2026-07-31", 100.0)],
            [self._v("PE-1", "2026-08-05", 150.0)])
        self.assertEqual([l["date"] for l in lignes], ["2026-07-31", "2026-08-31"])
        self.assertEqual(lignes[0]["statut"], "payé")
        self.assertEqual(lignes[1]["paye"], 50.0)
        self.assertEqual(lignes[1]["reste"], 250.0)
        self.assertEqual(reste, 0.0)

    def test_l_avance_deja_portee_compte(self):
        """L amorce inscrit 28,210 sur le 31/07 : l ignorer les reclamerait deux fois."""
        lignes, _ = echeancier.imputer(
            [self._l("2026-07-31", 4266.616, paye=28.210)], [])
        self.assertAlmostEqual(lignes[0]["paye"], 28.210, places=3)
        self.assertAlmostEqual(lignes[0]["reste"], 4238.406, places=3)
        self.assertEqual(lignes[0]["statut"], "partiel")

    def test_les_pieces_sont_tracees(self):
        lignes, _ = echeancier.imputer(
            [self._l("2026-07-31", 25.0)],
            [self._v("PE-1", "2026-07-29", 10.0), self._v("PE-2", "2026-07-31", 11.0)])
        self.assertEqual([r["payment_entry"] for r in lignes[0]["reglements"]], ["PE-1", "PE-2"])
        self.assertEqual([r["impute"] for r in lignes[0]["reglements"]], [10.0, 11.0])

    def test_un_versement_se_partage_entre_deux_echeances(self):
        lignes, reste = echeancier.imputer(
            [self._l("2026-07-31", 30.0), self._l("2026-08-31", 30.0)],
            [self._v("PE-1", "2026-08-01", 50.0)])
        self.assertEqual([r["impute"] for r in lignes[0]["reglements"]], [30.0])
        self.assertEqual([r["impute"] for r in lignes[1]["reglements"]], [20.0])
        self.assertEqual(reste, 0.0)

    def test_excedent_quand_plus_rien_a_eteindre(self):
        lignes, reste = echeancier.imputer([self._l("2026-07-31", 10.0)],
                                           [self._v("PE-1", "2026-08-01", 40.0)])
        self.assertEqual(lignes[0]["statut"], "payé")
        self.assertEqual(reste, 30.0)

    def test_sans_versement_rien_ne_bouge(self):
        lignes, reste = echeancier.imputer([self._l("2026-07-31", 10.0)], [])
        self.assertEqual(lignes[0]["statut"], "non_payé")
        self.assertIsNone(lignes[0]["paye"])
        self.assertEqual(reste, 0.0)


class TestEquilibreDeLEcriture(unittest.TestCase):
    """La ligne au debiteur du brouillon — fonction pure."""

    def _eq(self, *a):
        from bank_retenue_sync.partenaire.ecriture import equilibre
        return equilibre(*a)

    def test_juin_2026_reconstitue(self):
        # benefice Aqua 198,200 + achats Economiq 293,250 + charges 250 − ventes 352 = 389,450
        self.assertAlmostEqual(self._eq(198.200, 293.250, 250.0, 352.0), 389.450, places=3)

    def test_mai_2026_reconstitue(self):
        self.assertAlmostEqual(self._eq(308.500, 516.620, 261.0, 895.0), 191.120, places=3)

    def test_equivaut_a_solde_net_plus_charges(self):
        """benefice Economiq = ventes − achats, donc les deux formules coincident."""
        benefice_aqua, achats, ventes, charges = 198.200, 293.250, 352.0, 250.0
        self.assertAlmostEqual(
            self._eq(benefice_aqua, achats, charges, ventes),
            echeancier.ajustement(benefice_aqua, ventes - achats, charges), places=3)

    def test_zeros(self):
        self.assertEqual(self._eq(0, 0, 0, 0), 0.0)
        self.assertEqual(self._eq(None, None, None, None), 0.0)


class TestChoixDesDettesALiberer(unittest.TestCase):
    """La selection des pieces de dette a detruire — fonction pure, et geste irreversible."""

    def _c(self, nom, montant, date_commande):
        return {"payment_entry": nom, "montant": montant, "date_commande": date_commande,
                "sales_order": "SO-" + nom}

    def _choisir(self, besoin, candidates, mois):
        from bank_retenue_sync.partenaire.dette import choisir
        return choisir(besoin, candidates, mois)

    def test_juillet_2026_une_seule_piece_suffit(self):
        candidates = [self._c("PE-A", 1919.556, "2026-07-06"),
                      self._c("PE-B", 77.0, "2026-07-22"),
                      self._c("PE-C", 45.5, "2026-07-31"),
                      self._c("PE-JUIN", 7340.459, "2026-06-04")]
        retenues, degage = self._choisir(894.0, candidates, "2026-07")
        self.assertEqual([r["payment_entry"] for r in retenues], ["PE-A"])
        self.assertAlmostEqual(degage, 1919.556, places=3)

    def test_la_plus_petite_qui_suffit(self):
        """Detruire la grosse quand une petite suffit multiplie les pieces a recreer."""
        candidates = [self._c("GROSSE", 5000.0, "2026-07-01"),
                      self._c("JUSTE", 900.0, "2026-07-02")]
        retenues, _ = self._choisir(894.0, candidates, "2026-07")
        self.assertEqual([r["payment_entry"] for r in retenues], ["JUSTE"])

    def test_remonte_sur_les_mois_anterieurs_si_le_mois_ne_suffit_pas(self):
        candidates = [self._c("PE-JUIL", 100.0, "2026-07-06"),
                      self._c("PE-JUIN", 500.0, "2026-06-04"),
                      self._c("PE-MAI", 900.0, "2026-05-14")]
        retenues, degage = self._choisir(550.0, candidates, "2026-07")
        self.assertEqual([r["payment_entry"] for r in retenues], ["PE-JUIL", "PE-JUIN"])
        self.assertAlmostEqual(degage, 600.0, places=3)

    def test_le_mois_le_plus_recent_est_pris_en_premier_en_remontant(self):
        candidates = [self._c("PE-MARS", 300.0, "2026-03-01"),
                      self._c("PE-JUIN", 300.0, "2026-06-01")]
        retenues, _ = self._choisir(300.0, candidates, "2026-07")
        self.assertEqual([r["payment_entry"] for r in retenues], ["PE-JUIN"])

    def test_besoin_nul_ne_detruit_rien(self):
        candidates = [self._c("PE-A", 100.0, "2026-07-01")]
        self.assertEqual(self._choisir(0, candidates, "2026-07"), ([], 0.0))
        self.assertEqual(self._choisir(None, candidates, "2026-07"), ([], 0.0))

    def test_sans_candidate_rien_n_est_degage(self):
        retenues, degage = self._choisir(500.0, [], "2026-07")
        self.assertEqual(retenues, [])
        self.assertEqual(degage, 0.0)


class TestDialoguesDePage(unittest.TestCase):
    """Fermer un dialogue avant d y repondre annule silencieusement la reponse.

    `frappe.ui.Dialog.hide()` declenche `onhide`, qui resout la promesse au refus. Ecrire
    `d.hide(); repondre(true)` verrouille donc le drapeau sur le refus : le bouton ne fait plus
    rien, sans erreur, sans log. Deux ecrans en sont deja morts — « Constituer le dossier » puis
    « Supprimer et poursuivre ». Le drapeau ne protege pas de l ordre des appels ; ce test si.
    """

    def _sources(self):
        racine = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                              "bank_retenue_sync", "page")
        return glob.glob(os.path.join(racine, "*", "*.js"))

    def test_aucune_reponse_apres_hide(self):
        sources = self._sources()
        self.assertTrue(sources, "aucun script de page trouve : le test ne verifie rien")
        motif = re.compile(r"\.hide\(\)\s*;\s*(fini|resolve|r)\s*\(")
        for chemin in sources:
            with open(chemin, encoding="utf-8") as f:
                contenu = f.read()
            # Les commentaires DECRIVENT le piege — les scanner ferait echouer le test sur sa
            # propre documentation, et pousserait a effacer l explication pour le faire passer.
            code = re.sub(r"/\*.*?\*/", "", contenu, flags=re.S)
            code = re.sub(r"^\s*//.*$", "", code, flags=re.M)
            fautifs = motif.findall(code)
            self.assertFalse(
                fautifs,
                "%s : reponse donnee APRES hide() — onhide aura deja resolu au refus, le bouton "
                "sera inerte" % os.path.basename(chemin))


class TestSimulationDeLiberation(unittest.TestCase):
    """Verifier AVANT de detruire — la regression qui a coute ACC-PAY-2026-04403."""

    def _sim(self, ordres, detruites):
        from bank_retenue_sync.partenaire.ecriture import simuler_liberation
        return simuler_liberation(ordres, detruites)

    def test_la_commande_liberee_retrouve_sa_capacite(self):
        from bank_retenue_sync.partenaire.ecriture import repartir
        ordres = [{"sales_order": "SO-02304", "date": "2026-07-06", "total": 1919.556,
                   "disponible": 0.0}]
        detruites = [{"sales_order": "SO-02304", "montant": 1919.556}]
        simule = self._sim(ordres, detruites)
        self.assertAlmostEqual(simule[0]["disponible"], 1919.556, places=3)
        plan, non_impute = repartir(894.0, simule)
        self.assertEqual(non_impute, 0.0)
        self.assertAlmostEqual(plan[0]["montant"], 894.0, places=3)

    def test_avant_liberation_rien_ne_passe(self):
        """L etat d avant dit toujours non : c est pour ca qu il ne faut pas s y fier."""
        from bank_retenue_sync.partenaire.ecriture import repartir
        ordres = [{"sales_order": "SO-02304", "date": "2026-07-06", "total": 1919.556,
                   "disponible": 0.0}]
        _, non_impute = repartir(894.0, ordres)
        self.assertAlmostEqual(non_impute, 894.0, places=3)

    def test_plusieurs_pieces_sur_la_meme_commande_s_additionnent(self):
        simule = self._sim([{"sales_order": "SO-1", "disponible": 10.0}],
                           [{"sales_order": "SO-1", "montant": 30.0},
                            {"sales_order": "SO-1", "montant": 5.0}])
        self.assertAlmostEqual(simule[0]["disponible"], 45.0, places=3)

    def test_une_commande_hors_destruction_ne_bouge_pas(self):
        simule = self._sim([{"sales_order": "SO-1", "disponible": 10.0},
                            {"sales_order": "SO-2", "disponible": 0.0}],
                           [{"sales_order": "SO-1", "montant": 30.0}])
        self.assertAlmostEqual(simule[0]["disponible"], 40.0, places=3)
        self.assertAlmostEqual(simule[1]["disponible"], 0.0, places=3)

    def test_sans_destruction_rien_ne_change(self):
        ordres = [{"sales_order": "SO-1", "disponible": 10.0}]
        self.assertEqual(self._sim(ordres, []), ordres)
        self.assertEqual(self._sim(ordres, None), ordres)


class TestOrdreDAffectation(unittest.TestCase):
    """L ordre d affectation d un reglement — il se choisit, il ne se devine pas."""

    def _o(self, nom, date, dispo):
        return {"sales_order": nom, "date": date, "total": dispo, "disponible": dispo}

    def test_anciennes_d_abord_reste_le_defaut(self):
        """Le defaut de `repartir` ne bouge pas : l ajustement du bilan en depend."""
        from bank_retenue_sync.partenaire.ecriture import repartir
        ordres = [self._o("VIEILLE", "2023-11-09", 400.0), self._o("RECENTE", "2026-06-04", 400.0)]
        plan, _ = repartir(300.0, ordres)
        self.assertEqual([p["sales_order"] for p in plan], ["VIEILLE"])

    def test_recentes_d_abord_epargne_les_vieilles_creances(self):
        from bank_retenue_sync.partenaire.ecriture import repartir
        ordres = [self._o("VIEILLE", "2023-11-09", 400.0), self._o("RECENTE", "2026-06-04", 400.0)]
        plan, _ = repartir(300.0, ordres, "recentes")
        self.assertEqual([p["sales_order"] for p in plan], ["RECENTE"])

    def test_le_debordement_suit_le_meme_sens(self):
        from bank_retenue_sync.partenaire.ecriture import repartir
        ordres = [self._o("A", "2026-01-01", 100.0), self._o("B", "2026-02-01", 100.0)]
        plan, reste = repartir(150.0, ordres, "recentes")
        self.assertEqual([(p["sales_order"], p["montant"]) for p in plan], [("B", 100.0),
                                                                           ("A", 50.0)])
        self.assertEqual(reste, 0.0)


class TestReglementSurDettes(unittest.TestCase):
    """Un reglement eteint les plus anciennes dettes de commandes — fonction pure."""

    def _c(self, nom, date, dette):
        return {"sales_order": nom, "date": date, "dette": dette, "pieces": ["PE-" + nom]}

    def _plan(self, montant, cibles):
        from bank_retenue_sync.partenaire.paiement import planifier
        return planifier(montant, cibles)

    def test_la_plus_ancienne_dette_s_eteint_la_premiere(self):
        cibles = [self._c("JUIN", "2026-06-04", 7340.459),
                  self._c("JUILLET", "2026-07-06", 1025.556)]
        plan, avance = self._plan(2700.0, cibles)
        self.assertEqual([p["sales_order"] for p in plan], ["JUIN"])
        self.assertAlmostEqual(plan[0]["dette_apres"], 4640.459, places=3)
        self.assertEqual(avance, 0.0)

    def test_l_invariant_dette_avant_egale_regle_plus_apres(self):
        plan, _ = self._plan(2700.0, [self._c("A", "2026-06-04", 7340.459)])
        p = plan[0]
        self.assertAlmostEqual(p["dette_avant"], p["regle"] + p["dette_apres"], places=3)

    def test_deborde_sur_la_dette_suivante(self):
        cibles = [self._c("A", "2026-06-04", 100.0), self._c("B", "2026-07-06", 500.0)]
        plan, avance = self._plan(300.0, cibles)
        self.assertEqual([(p["sales_order"], p["regle"]) for p in plan], [("A", 100.0),
                                                                          ("B", 200.0)])
        self.assertEqual(plan[0]["dette_apres"], 0.0)
        self.assertEqual(avance, 0.0)

    def test_le_surplus_part_en_avance(self):
        plan, avance = self._plan(500.0, [self._c("A", "2026-06-04", 100.0)])
        self.assertAlmostEqual(avance, 400.0, places=3)
        self.assertEqual(len(plan), 1)

    def test_sans_dette_rien_n_est_touche(self):
        plan, avance = self._plan(500.0, [])
        self.assertEqual(plan, [])
        self.assertAlmostEqual(avance, 500.0, places=3)


class TestEmpreinteDuPlan(unittest.TestCase):
    """L empreinte du plan d affectation — ce que l utilisateur a confirme, nommement.

    L ecran nomme les pieces de dette qui vont etre detruites, puis le serveur recalcule le plan
    de son cote. Entre les deux, un reglement saisi ailleurs peut avoir change les dettes : sans
    empreinte, on detruirait des pieces que personne n a vues, derriere une confirmation qui en
    nommait d autres.
    """

    def _ligne(self, nom, avant, regle, pieces):
        return {"sales_order": nom, "dette_avant": avant, "regle": regle,
                "dette_apres": round(avant - regle, 3), "pieces": list(pieces)}

    def _f(self):
        from bank_retenue_sync.partenaire.paiement import concorde, empreinte
        return empreinte, concorde

    def test_le_meme_plan_donne_la_meme_empreinte(self):
        empreinte, _ = self._f()
        a = [self._ligne("JUIN", 7340.459, 2700.0, ["ACC-PAY-1"])]
        b = [self._ligne("JUIN", 7340.459, 2700.0, ["ACC-PAY-1"])]
        self.assertEqual(empreinte(a), empreinte(b))

    def test_l_ordre_des_pieces_d_une_ligne_n_influe_pas(self):
        """`cibles` les obtient par group_concat : MariaDB n en garantit pas l ordre."""
        empreinte, _ = self._f()
        a = [self._ligne("JUIN", 100.0, 60.0, ["ACC-PAY-1", "ACC-PAY-2"])]
        b = [self._ligne("JUIN", 100.0, 60.0, ["ACC-PAY-2", "ACC-PAY-1"])]
        self.assertEqual(empreinte(a), empreinte(b))

    def test_une_dette_qui_a_bouge_change_l_empreinte(self):
        empreinte, _ = self._f()
        avant = [self._ligne("JUIN", 7340.459, 2700.0, ["ACC-PAY-1"])]
        apres = [self._ligne("JUIN", 6000.000, 2700.0, ["ACC-PAY-1"])]
        self.assertNotEqual(empreinte(avant), empreinte(apres))

    def test_une_piece_de_dette_remplacee_change_l_empreinte(self):
        empreinte, _ = self._f()
        avant = [self._ligne("JUIN", 100.0, 60.0, ["ACC-PAY-1"])]
        apres = [self._ligne("JUIN", 100.0, 60.0, ["ACC-PAY-9"])]
        self.assertNotEqual(empreinte(avant), empreinte(apres))

    def test_une_commande_disparue_change_l_empreinte(self):
        empreinte, _ = self._f()
        avant = [self._ligne("A", 100.0, 100.0, ["PE-A"]),
                 self._ligne("B", 500.0, 200.0, ["PE-B"])]
        apres = [self._ligne("A", 100.0, 100.0, ["PE-A"])]
        self.assertNotEqual(empreinte(avant), empreinte(apres))

    def test_le_plan_vide_a_une_empreinte_stable(self):
        empreinte, concorde = self._f()
        self.assertEqual(empreinte([]), empreinte([]))
        self.assertTrue(concorde([], empreinte([])))

    def test_une_empreinte_absente_vaut_accord(self):
        """Console et scripts de reprise n ont rien confirme a l ecran, donc rien a contredire."""
        _, concorde = self._f()
        plan = [self._ligne("A", 100.0, 100.0, ["PE-A"])]
        self.assertTrue(concorde(plan, None))
        self.assertTrue(concorde(plan, ""))

    def test_le_plan_qui_a_bouge_ne_concorde_plus(self):
        """Le cas reel : un reglement saisi ailleurs entre l apercu et le clic."""
        from bank_retenue_sync.partenaire.paiement import planifier
        empreinte, concorde = self._f()
        cible = {"sales_order": "JUIN", "date": "2026-06-04", "dette": 7340.459,
                 "pieces": ["ACC-PAY-1"]}
        vue, _ = planifier(2700.0, [cible])
        confirmee = empreinte(vue)
        # Entre-temps, une autre piece a reduit la dette de la meme commande.
        cible_apres = dict(cible, dette=3000.0, pieces=["ACC-PAY-7"])
        recalcule, _ = planifier(2700.0, [cible_apres])
        self.assertFalse(concorde(recalcule, confirmee))


class TestRetardataires(unittest.TestCase):
    """Le rattrapage des charges en retard : creation vs date d-envoi, en fonctions pures.

    C-est le coeur de la fonctionnalite — la seule regle qui decide qu-une charge manque au
    comptable — et elle ne touche ni frappe ni base : elle se teste donc directement.
    """

    def _ligne(self, dt, dn, mois, creation, **extra):
        base = {"document_type": dt, "document_name": dn, "mois_origine": mois,
                "creation": creation}
        base.update(extra)
        return base

    # ---- est_en_retard ---------------------------------------------------

    def test_saisie_apres_envoi_est_en_retard(self):
        from bank_retenue_sync.facturation.retards import est_en_retard
        self.assertTrue(est_en_retard(datetime(2026, 8, 3, 9, 0),
                                      datetime(2026, 8, 1, 18, 0)))

    def test_saisie_avant_envoi_ne_lest_pas(self):
        from bank_retenue_sync.facturation.retards import est_en_retard
        self.assertFalse(est_en_retard(datetime(2026, 7, 20, 9, 0),
                                       datetime(2026, 8, 1, 18, 0)))

    def test_saisie_pile_a_lenvoi_ne_lest_pas(self):
        """Egalite stricte : une piece posee a la seconde de l-envoi etait dans le dossier."""
        from bank_retenue_sync.facturation.retards import est_en_retard
        instant = datetime(2026, 8, 1, 18, 0, 0)
        self.assertFalse(est_en_retard(instant, instant))

    def test_dates_illisibles_ne_font_pas_de_retard(self):
        from bank_retenue_sync.facturation.retards import est_en_retard
        self.assertFalse(est_en_retard(None, datetime(2026, 8, 1)))
        self.assertFalse(est_en_retard(datetime(2026, 8, 1), None))
        self.assertFalse(est_en_retard("pas une date", datetime(2026, 8, 1)))

    def test_est_en_retard_lit_les_chaines_iso(self):
        """Frappe rend des datetime, mais le cache ou un test peut passer une chaine."""
        from bank_retenue_sync.facturation.retards import est_en_retard
        self.assertTrue(est_en_retard("2026-08-03 09:00:00.000000",
                                      "2026-08-01 18:00:00"))
        self.assertFalse(est_en_retard("2026-07-31", "2026-08-01 18:00:00"))

    # ---- cle_voucher -----------------------------------------------------

    def test_cle_voucher_identifie_la_piece(self):
        from bank_retenue_sync.facturation.retards import cle_voucher
        self.assertEqual(cle_voucher("Purchase Invoice", "ACC-PINV-0001"),
                         "Purchase Invoice|ACC-PINV-0001")
        self.assertEqual(cle_voucher(None, None), "|")

    # ---- detecter_retardataires -----------------------------------------

    def _envois(self):
        return {"2026-07": datetime(2026, 8, 1, 18, 0)}

    def test_detecte_une_vraie_retardataire(self):
        from bank_retenue_sync.facturation.retards import detecter_retardataires
        c = [self._ligne("Purchase Invoice", "PI-1", "2026-07", datetime(2026, 8, 3, 9, 0))]
        out = detecter_retardataires(c, self._envois(), set())
        self.assertEqual([l["document_name"] for l in out], ["PI-1"])

    def test_mois_non_envoye_jamais_retardataire(self):
        """Une charge de juin saisie tard, mais juin pas encore envoye : rien a rattraper."""
        from bank_retenue_sync.facturation.retards import detecter_retardataires
        c = [self._ligne("Journal Entry", "JV-9", "2026-06", datetime(2026, 8, 3, 9, 0))]
        out = detecter_retardataires(c, self._envois(), set())
        self.assertEqual(out, [])

    def test_saisie_avant_envoi_exclue(self):
        from bank_retenue_sync.facturation.retards import detecter_retardataires
        c = [self._ligne("Purchase Invoice", "PI-2", "2026-07", datetime(2026, 7, 15, 9, 0))]
        self.assertEqual(detecter_retardataires(c, self._envois(), set()), [])

    def test_deja_rattachee_ailleurs_exclue(self):
        from bank_retenue_sync.facturation.retards import cle_voucher, detecter_retardataires
        c = [self._ligne("Purchase Invoice", "PI-3", "2026-07", datetime(2026, 8, 3, 9, 0))]
        deja = {cle_voucher("Purchase Invoice", "PI-3")}
        self.assertEqual(detecter_retardataires(c, self._envois(), deja), [])

    def test_ordre_dentree_conserve(self):
        from bank_retenue_sync.facturation.retards import detecter_retardataires
        c = [self._ligne("Purchase Invoice", "PI-B", "2026-07", datetime(2026, 8, 4, 9, 0)),
             self._ligne("Purchase Invoice", "PI-A", "2026-07", datetime(2026, 8, 3, 9, 0))]
        out = detecter_retardataires(c, self._envois(), set())
        self.assertEqual([l["document_name"] for l in out], ["PI-B", "PI-A"])

    # ---- grouper_par_mois_origine & sous_total ---------------------------

    def test_groupe_par_mois_avec_sous_total(self):
        from bank_retenue_sync.facturation.retards import grouper_par_mois_origine
        retards = [
            self._ligne("Purchase Invoice", "PI-1", "2026-07", None,
                        ht=100.0, tva=19.0, ttc=119.0, retenue=0.0,
                        justificatif_requis=True, justificatifs=[{"file_name": "f.pdf"}]),
            self._ligne("Journal Entry", "JV-1", "2026-06", None,
                        ht=50.0, tva=0.0, ttc=50.0, retenue=0.0,
                        justificatif_requis=True, justificatifs=[]),
            self._ligne("Purchase Invoice", "PI-2", "2026-07", None,
                        ht=200.0, tva=38.0, ttc=238.0, retenue=0.0,
                        justificatif_requis=True, justificatifs=[]),
        ]
        groupes = grouper_par_mois_origine(retards)
        # Trie du plus ancien au plus recent : juin avant juillet.
        self.assertEqual([g["mois"] for g in groupes], ["2026-06", "2026-07"])
        juillet = groupes[1]
        self.assertEqual(juillet["totaux"]["nombre"], 2)
        self.assertAlmostEqual(juillet["totaux"]["ht"], 300.0, places=3)
        self.assertAlmostEqual(juillet["totaux"]["ttc"], 357.0, places=3)
        # Un seul justificatif present, une seule ligne exigible sans piece.
        self.assertEqual(juillet["totaux"]["avec_justificatif"], 1)
        self.assertEqual(juillet["totaux"]["sans_justificatif"], 1)

    def test_sous_total_liste_vide(self):
        from bank_retenue_sync.facturation.retards import sous_total
        t = sous_total([])
        self.assertEqual(t["nombre"], 0)
        self.assertEqual(t["ttc"], 0.0)
        self.assertEqual(t["sans_justificatif"], 0)

    # ---- raison_de_refus : la regle de rattachement -----------------------

    def _refus(self, origine, mois, envoi, creation):
        from bank_retenue_sync.facturation.retards import raison_de_refus
        return raison_de_refus(origine, mois, envoi, creation)

    def test_rattachement_nominal_accepte(self):
        """Juillet envoye le 1er aout, piece saisie le 3 : elle se rattrape sur aout."""
        self.assertIsNone(self._refus("2026-07", "2026-08",
                                      datetime(2026, 8, 1, 18, 0),
                                      datetime(2026, 8, 3, 9, 0)))

    def test_refus_si_le_mois_dorigine_nest_pas_anterieur(self):
        """Une charge ne se rattrape jamais sur son propre mois, ni sur un mois plus ancien."""
        from bank_retenue_sync.facturation import retards as R
        envoi, creation = datetime(2026, 8, 1, 18, 0), datetime(2026, 8, 3, 9, 0)
        self.assertEqual(self._refus("2026-08", "2026-08", envoi, creation),
                         R.REFUS_PAS_ANTERIEUR)
        self.assertEqual(self._refus("2026-09", "2026-08", envoi, creation),
                         R.REFUS_PAS_ANTERIEUR)

    def test_refus_si_le_mois_dorigine_nest_pas_envoye(self):
        from bank_retenue_sync.facturation import retards as R
        self.assertEqual(self._refus("2026-07", "2026-08", None, datetime(2026, 8, 3)),
                         R.REFUS_MOIS_NON_ENVOYE)

    def test_refus_si_la_piece_est_anterieure_a_lenvoi(self):
        """Elle etait deja dans le dossier de son mois : la rattraper la doublerait."""
        from bank_retenue_sync.facturation import retards as R
        self.assertEqual(self._refus("2026-07", "2026-08",
                                     datetime(2026, 8, 1, 18, 0),
                                     datetime(2026, 7, 15, 9, 0)),
                         R.REFUS_SAISIE_AVANT_ENVOI)

    def test_refus_si_le_mois_dorigine_est_inconnu(self):
        from bank_retenue_sync.facturation import retards as R
        envoi, creation = datetime(2026, 8, 1), datetime(2026, 8, 3)
        self.assertEqual(self._refus("", "2026-08", envoi, creation),
                         R.REFUS_ORIGINE_INCONNUE)
        self.assertEqual(self._refus("2026-07", "", envoi, creation),
                         R.REFUS_ORIGINE_INCONNUE)


class TestRattachementManuel(unittest.TestCase):
    """Le rattrapage CHOISI a la main : ce qui tombe, et ce qui tient quand meme.

    La detection automatique repond a « cette charge manque au comptable sans que personne le
    sache ». Le mode manuel repond a autre chose : « celle-ci n-est jamais partie, je la joins au
    mois courant ». Les deux conditions de detection — mois d-origine envoye, piece saisie apres
    l-envoi — n-ont donc plus lieu d-etre. La chronologie, elle, reste : elle seule protege du
    double comptage, puisque le sous-bloc « Retards » ne compte le montant nulle part ailleurs.
    """

    def _refus(self, origine, mois, envoi=None, creation=None, manuel=True):
        from bank_retenue_sync.facturation.retards import raison_de_refus
        return raison_de_refus(origine, mois, envoi, creation, manuel=manuel)

    def test_mois_dorigine_jamais_envoye_est_accepte(self):
        """Le cas du ticket : juin n-a jamais ete marque envoye, ses factures dorment."""
        self.assertIsNone(self._refus("2026-06", "2026-08"))

    def test_piece_saisie_avant_lenvoi_est_acceptee(self):
        """Saisie a temps mais absente de l-archive remise : l-utilisateur seul peut le savoir."""
        self.assertIsNone(self._refus("2026-07", "2026-08",
                                      envoi=datetime(2026, 8, 1, 18, 0),
                                      creation=datetime(2026, 7, 15, 9, 0)))

    def test_le_meme_mois_reste_refuse(self):
        from bank_retenue_sync.facturation import retards as R
        self.assertEqual(self._refus("2026-08", "2026-08"), R.REFUS_PAS_ANTERIEUR)

    def test_un_mois_posterieur_reste_refuse(self):
        """Rattacher aout au dossier de juillet le ferait sortir dans les deux."""
        from bank_retenue_sync.facturation import retards as R
        self.assertEqual(self._refus("2026-09", "2026-08"), R.REFUS_PAS_ANTERIEUR)

    def test_origine_vide_reste_refusee(self):
        from bank_retenue_sync.facturation import retards as R
        self.assertEqual(self._refus("", "2026-08"), R.REFUS_ORIGINE_INCONNUE)
        self.assertEqual(self._refus("2026-07", ""), R.REFUS_ORIGINE_INCONNUE)

    def test_sans_le_drapeau_la_regle_automatique_est_intacte(self):
        """Le garde-fou de non-regression : `manuel` par defaut ne change rien a rien."""
        from bank_retenue_sync.facturation import retards as R
        envoi, tot = datetime(2026, 8, 1, 18, 0), datetime(2026, 7, 15, 9, 0)
        tard = datetime(2026, 8, 3, 9, 0)
        self.assertEqual(self._refus("2026-06", "2026-08", manuel=False),
                         R.REFUS_MOIS_NON_ENVOYE)
        self.assertEqual(self._refus("2026-07", "2026-08", envoi, tot, manuel=False),
                         R.REFUS_SAISIE_AVANT_ENVOI)
        self.assertIsNone(self._refus("2026-07", "2026-08", envoi, tard, manuel=False))


class TestDedoublonnageDesAchats(unittest.TestCase):
    """Une facture presente dans « Dépenses » ET dans « Achats » ne reste que dans « Achats ».

    Les deux blocs se lisent au grand livre, chacun sur sa racine de comptes : une facture d-achat
    dont l-ecriture touche a la fois « Charges Indirectes » et « Stock Existant » remontait dans
    les deux, et le TOTAL GENERAL l-additionnait deux fois. Fonctions pures : ni frappe, ni base.
    """

    def _l(self, dt, dn, ht, tva, ttc, justificatifs=(), exemption=""):
        return {"document_type": dt, "document_name": dn, "ht": ht, "tva": tva, "ttc": ttc,
                "retenue": 0.0, "justificatifs": list(justificatifs), "exemption": exemption,
                "manque": not exemption and not justificatifs}

    def _bloc(self, cle, titre, lignes):
        from bank_retenue_sync.facturation.charges import totaux_du_bloc
        return {"cle": cle, "titre": titre, "lignes": list(lignes),
                "totaux": totaux_du_bloc(lignes)}

    def _blocs(self):
        """La facture PI-1 est dans les deux blocs ; JV-1 et PI-2 n-y sont qu-une fois."""
        doublon = self._l("Purchase Invoice", "PI-1", 100.0, 19.0, 119.0,
                          justificatifs=[{"file_name": "a.pdf"}])
        return [
            self._bloc("depenses", "Dépenses", [
                self._l("Journal Entry", "JV-1", 50.0, 0.0, 50.0),
                dict(doublon),
            ]),
            self._bloc("achats", "Achats", [
                dict(doublon),
                self._l("Purchase Invoice", "PI-2", 200.0, 38.0, 238.0,
                        justificatifs=[{"file_name": "b.pdf"}]),
            ]),
            self._bloc("retenues", "Retenues / Ventes", []),
        ]

    def _sans_doublons(self, blocs):
        from bank_retenue_sync.facturation.charges import sans_doublons_achats
        return sans_doublons_achats(blocs)

    def test_la_piece_ne_reste_que_dans_achats(self):
        blocs = self._sans_doublons(self._blocs())
        depenses, achats = blocs[0], blocs[1]
        self.assertEqual([l["document_name"] for l in depenses["lignes"]], ["JV-1"])
        self.assertEqual([l["document_name"] for l in achats["lignes"]], ["PI-1", "PI-2"])

    def test_les_totaux_du_bloc_depenses_sont_recalcules(self):
        """C-est tout l-enjeu : le total doit suivre la ligne retiree, sinon il ment."""
        depenses = self._sans_doublons(self._blocs())[0]
        t = depenses["totaux"]
        self.assertEqual(t["nombre"], 1)
        self.assertAlmostEqual(t["ht"], 50.0, places=3)
        self.assertAlmostEqual(t["tva"], 0.0, places=3)
        self.assertAlmostEqual(t["ttc"], 50.0, places=3)
        # Le justificatif de la piece retiree ne compte plus non plus.
        self.assertEqual(t["avec_justificatif"], 0)
        self.assertEqual(t["sans_justificatif"], 1)

    def test_le_bloc_achats_nest_pas_touche(self):
        achats = self._sans_doublons(self._blocs())[1]
        self.assertEqual(achats["totaux"]["nombre"], 2)
        self.assertAlmostEqual(achats["totaux"]["ttc"], 357.0, places=3)

    def test_le_total_general_ne_compte_plus_deux_fois(self):
        blocs = self._sans_doublons(self._blocs())
        self.assertAlmostEqual(sum(b["totaux"]["ttc"] for b in blocs), 407.0, places=3)
        # Avant dedoublonnage, la meme somme valait 119 de trop.
        self.assertAlmostEqual(sum(b["totaux"]["ttc"] for b in self._blocs()), 526.0, places=3)

    def test_sans_doublon_rien_ne_bouge(self):
        blocs = [self._bloc("depenses", "Dépenses",
                            [self._l("Journal Entry", "JV-1", 50.0, 0.0, 50.0)]),
                 self._bloc("achats", "Achats",
                            [self._l("Purchase Invoice", "PI-2", 200.0, 38.0, 238.0)])]
        self.assertEqual(self._sans_doublons(blocs), blocs)

    def test_sans_bloc_achats_rien_nest_retire(self):
        """Compte « Stock Existant » introuvable : le bloc est vide, les depenses restent entieres."""
        blocs = [self._bloc("depenses", "Dépenses",
                            [self._l("Purchase Invoice", "PI-1", 100.0, 19.0, 119.0)]),
                 self._bloc("achats", "Achats", [])]
        self.assertEqual(self._sans_doublons(blocs), blocs)

    def test_lentree_nest_pas_modifiee_en_place(self):
        """`liste` sert l-ecran ET le classeur : une mutation en place se paierait ailleurs."""
        depart = self._blocs()
        self._sans_doublons(depart)
        self.assertEqual(len(depart[0]["lignes"]), 2)
        self.assertAlmostEqual(depart[0]["totaux"]["ttc"], 169.0, places=3)

    def test_totaux_du_bloc_sur_une_liste_vide(self):
        from bank_retenue_sync.facturation.charges import totaux_du_bloc
        t = totaux_du_bloc([])
        self.assertEqual(t["nombre"], 0)
        self.assertEqual(t["ttc"], 0.0)
        self.assertEqual(t["exemptes"], 0)

    def test_totaux_du_bloc_compte_les_exemptions(self):
        from bank_retenue_sync.facturation.charges import totaux_du_bloc
        t = totaux_du_bloc([
            self._l("Journal Entry", "JV-1", 50.0, 0.0, 50.0,
                    exemption="frais bancaires : la preuve est le relevé"),
            self._l("Purchase Invoice", "PI-2", 200.0, 38.0, 238.0,
                    justificatifs=[{"file_name": "b.pdf"}]),
            self._l("Journal Entry", "JV-2", 10.0, 0.0, 10.0),
        ])
        self.assertEqual(t["nombre"], 3)
        self.assertEqual(t["exemptes"], 1)
        self.assertEqual(t["avec_justificatif"], 1)
        self.assertEqual(t["sans_justificatif"], 1)
        self.assertAlmostEqual(t["ht"], 260.0, places=3)
        self.assertAlmostEqual(t["tva"], 38.0, places=3)
        self.assertAlmostEqual(t["ttc"], 298.0, places=3)


class TestSousBlocRetards(unittest.TestCase):
    """Le sous-bloc « Retards » du classeur : visible, chiffre, et JAMAIS dans le total general.

    C-est le critere qui protege du double comptage entre deux mois — une charge de juillet qui
    part avec le dossier d-aout ne doit pas gonfler le total d-aout, sans quoi le comptable
    additionne deux fois la meme piece. `_feuille_charges` ne touche ni frappe ni base.
    """

    # Colonnes du classeur : 5 = HT, 8 = TVA, 9 = TTC, 10 = retenue.
    HT, TVA, TTC = 5, 8, 9

    # La ligne du mois, identifiee comme dans le vrai flux.
    PIECE = ("Purchase Invoice", "ACC-PINV-0001")

    def _donnees(self):
        """Un mois minimal : un bloc, une ligne a 119 TTC."""
        totaux = {"nombre": 1, "ht": 100.0, "tva": 19.0, "ttc": 119.0, "retenue": 0.0,
                  "sans_justificatif": 0, "exemptes": 0, "avec_justificatif": 1}
        ligne = {"reference_export": "Fournisseur A 001", "date": "2026-08-05",
                 "tiers": "Fournisseur A", "categorie": "Achat", "mode": "",
                 "document_type": self.PIECE[0], "document_name": self.PIECE[1],
                 "ht": 100.0, "tva7": 0.0, "tva19": 19.0, "tva": 19.0, "ttc": 119.0,
                 "retenue": 0.0, "justificatifs": [{"file_name": "a.pdf"}], "exemption": ""}
        return {"blocs": [{"cle": "achats", "titre": "Achats", "lignes": [ligne],
                           "totaux": dict(totaux)}],
                "totaux": dict(totaux)}

    def _retards(self):
        """Une retardataire de juillet a 238 TTC, rattachee au dossier d-aout."""
        ligne = {"reference_export": "Fournisseur B 002", "date": "2026-07-28",
                 "tiers": "Fournisseur B", "categorie": "Achat", "mode": "",
                 "ht": 200.0, "tva7": 0.0, "tva19": 38.0, "tva": 38.0, "ttc": 238.0,
                 "retenue": 0.0, "justificatifs": [], "exemption": ""}
        return [{"mois": "2026-07", "lignes": [ligne],
                 "totaux": {"nombre": 1, "ht": 200.0, "tva": 38.0, "ttc": 238.0,
                            "retenue": 0.0, "sans_justificatif": 1, "avec_justificatif": 0}}]

    def _lignes(self, avec_retards=True, deja_remises=None):
        from bank_retenue_sync.facturation.dossier import _feuille_charges
        return _feuille_charges(self._donnees(), self._retards() if avec_retards else None,
                                deja_remises)

    def _trouver(self, lignes, prefixe):
        for i, l in enumerate(lignes):
            if l and str(l[0] or "").startswith(prefixe):
                return i, l
        return -1, None

    def test_le_total_general_ignore_les_retards(self):
        """Le coeur du garde-fou : 119, et surtout PAS 119 + 238."""
        _, total = self._trouver(self._lignes(), "TOTAL GÉNÉRAL")
        self.assertIsNotNone(total)
        self.assertEqual(total[self.TTC], 119.0)
        self.assertEqual(total[self.HT], 100.0)
        self.assertEqual(total[self.TVA], 19.0)

    def test_le_sous_total_des_retards_porte_son_montant(self):
        i, sous = self._trouver(self._lignes(), "SOUS-TOTAL RETARDS")
        self.assertNotEqual(i, -1, "le sous-total des retards est absent du classeur")
        self.assertEqual(sous[0], "SOUS-TOTAL RETARDS juillet 2026")
        self.assertEqual(sous[self.TTC], 238.0)
        self.assertEqual(sous[self.HT], 200.0)

    def test_le_sous_bloc_vient_apres_le_total_general(self):
        """Sous le total, jamais dedans : l-ordre de lecture dit deja que ce n-est pas du mois."""
        lignes = self._lignes()
        total_i, _ = self._trouver(lignes, "TOTAL GÉNÉRAL")
        entete_i, _ = self._trouver(lignes, "RETARDS DE JUILLET")
        sous_i, _ = self._trouver(lignes, "SOUS-TOTAL RETARDS")
        self.assertLess(total_i, entete_i)
        self.assertLess(entete_i, sous_i)

    def test_la_ligne_retardataire_figure_au_classeur(self):
        """Isolee du total, mais bien remise : le comptable doit voir la piece."""
        refs = [l[0] for l in self._lignes() if l]
        self.assertIn("Fournisseur B 002", refs)

    def test_le_sous_bloc_est_etiquete_de_son_mois_dorigine(self):
        _, entete = self._trouver(self._lignes(), "RETARDS DE")
        self.assertEqual(entete[0], "RETARDS DE JUILLET 2026")
        self.assertIn("hors total du mois", entete[1])

    def test_sans_rattachement_le_classeur_est_inchange(self):
        lignes = self._lignes(avec_retards=False)
        self.assertEqual(self._trouver(lignes, "SOUS-TOTAL RETARDS")[0], -1)
        self.assertEqual(self._trouver(lignes, "RETARDS DE")[0], -1)
        _, total = self._trouver(lignes, "TOTAL GÉNÉRAL")
        self.assertEqual(total[self.TTC], 119.0)

    # ---- charges de ce mois deja parties avec un dossier posterieur ------

    def test_une_charge_deja_remise_ailleurs_est_signalee(self):
        """Le cas « dossier = gel » : reconstituer juillet apres qu-aout l-a emportee.

        La piece reste dans son bloc et dans son total — elle appartient bien a ce mois — mais sa
        colonne Justificatifs dit qu-elle est deja chez le comptable, sans quoi il la traite deux
        fois sans le savoir.
        """
        lignes = self._lignes(deja_remises={self.PIECE: "2026-09"})
        _, ligne = self._trouver(lignes, "Fournisseur A 001")
        self.assertIsNotNone(ligne)
        self.assertIn("DÉJÀ REMISE", ligne[-1])
        self.assertIn("septembre 2026", ligne[-1])
        # Le nom du justificatif reste lisible : la mention s-ajoute, elle ne remplace pas.
        self.assertIn("a.pdf", ligne[-1])

    def test_une_charge_deja_remise_reste_dans_le_total(self):
        """Le montant, lui, n-est compte qu-une fois : le mois porteur ne l-a jamais additionne."""
        lignes = self._lignes(deja_remises={self.PIECE: "2026-09"})
        _, total = self._trouver(lignes, "TOTAL GÉNÉRAL")
        self.assertEqual(total[self.TTC], 119.0)
        self.assertEqual(total[self.HT], 100.0)

    def test_sans_remise_ailleurs_aucune_mention(self):
        _, ligne = self._trouver(self._lignes(), "Fournisseur A 001")
        self.assertNotIn("DÉJÀ REMISE", ligne[-1])

    def test_seule_la_piece_concernee_est_marquee(self):
        """Une autre pièce partie ailleurs ne doit pas tacher la ligne de celle-ci."""
        lignes = self._lignes(deja_remises={("Purchase Invoice", "ACC-PINV-9999"): "2026-09"})
        _, ligne = self._trouver(lignes, "Fournisseur A 001")
        self.assertNotIn("DÉJÀ REMISE", ligne[-1])


class TestNumerotation(unittest.TestCase):
    """Octobre 2026 : 52 « trous » qui etaient des numeros du 30/09, 19 doublons invisibles."""

    def setUp(self):
        from bank_retenue_sync.facturation.factures import numerotation
        self.numerotation = numerotation

    def test_vide(self):
        n = self.numerotation([])
        self.assertEqual((n["premier"], n["trous"], n["doublons"], n["hors_mois"]), (None, [], [], []))

    def test_serie_continue(self):
        n = self.numerotation([3, 1, 2])
        self.assertEqual((n["premier"], n["dernier"], n["trous_total"], n["doublons"]), (1, 3, 0, []))

    def test_un_numero_d_un_autre_mois_n_est_pas_un_trou(self):
        n = self.numerotation([2397, 2398, 2405], {2399: ["2026-09-30"], 2400: ["2026-09-30"]})
        self.assertEqual(n["hors_mois"], [2399, 2400])
        self.assertEqual(n["trous"], [2401, 2402, 2403, 2404])
        self.assertEqual(n["trous_total"], 4)
        self.assertEqual(n["doublons"], [])

    def test_un_numero_du_mois_porte_ailleurs_est_un_doublon_date(self):
        n = self.numerotation([2397, 2398], {2397: ["2026-09-30"]})
        self.assertEqual(n["doublons"], [2397])
        self.assertEqual(n["doublons_detail"]["2397"], {"dans_le_mois": 1, "ailleurs": ["2026-09-30"]})

    def test_deux_fois_dans_le_mois(self):
        n = self.numerotation([5, 5, 6])
        self.assertEqual(n["doublons"], [5])
        self.assertEqual(n["doublons_detail"]["5"], {"dans_le_mois": 2, "ailleurs": []})

    def test_numeros_ailleurs_de_la_meme_annee_seulement(self):
        """La série repart à 1 chaque 1er janvier (17/12/2026) : le n° 12 de janvier 2027 ne double pas
        le n° 12 de janvier 2025 ; janvier 2026 (1024 -> 1115) montrait 1024-1071 en doublons (2024)."""
        from unittest import mock
        from bank_retenue_sync.facturation import factures
        appels = []

        def sql(q, params, as_dict=False):
            appels.append((q, params))
            return []
        with mock.patch.object(factures.frappe, "db", mock.MagicMock(sql=sql)):
            self.assertEqual(factures._numeros_ailleurs("2027-01-01", "2027-01-31", [1, 2, 12]), {})
        q, params = appels[0]
        self.assertIn("YEAR(posting_date) = YEAR(%s)", q)
        self.assertEqual(params, ("2027-01-01", "2027-01-31", "2027-01-01", 1, 12))


class TestDejaRemise(unittest.TestCase):
    """Octobre 2026 : six candidates sur sept étaient des écritures refaites, déjà chez le comptable."""

    ARCHIVE = [
        {"document_type": "Journal Entry", "document_name": "ACC-JV-2026-00757", "reference": "Echeance Leasing Changan 09-2026", "ttc": 960.344, "pieces": []},
        {"document_type": "Journal Entry", "document_name": "ACC-JV-2026-00858", "reference": "Facture Aramex 09-2026", "ttc": 710.41, "pieces": ["ARAMEX E-INV NO: 1900540919.PDF"]},
        {"document_type": "Purchase Invoice", "document_name": "ACC-PINV-2026-00100", "reference": "JEGHAM industries FA-2026-0142", "ttc": 2470.955, "pieces": ["facture-0142.pdf"]},
    ]

    def setUp(self):
        from bank_retenue_sync.facturation.retards import deja_remise
        self.deja = deja_remise

    def test_ecriture_refaite_meme_reference_meme_montant(self):
        d = self.deja({"document_type": "Journal Entry", "document_name": "ACC-JV-2026-00964",
                       "reference_export": "Echeance Leasing Changan 09-2026", "ttc": 960.344}, self.ARCHIVE)
        self.assertEqual((d["document_name"], d["par"]), ("ACC-JV-2026-00757", "ligne"))

    def test_ressaisie_reconnue_au_justificatif(self):
        d = self.deja({"document_type": "Journal Entry", "document_name": "ACC-JV-2026-00882", "ref": "Aramex septembre",
                       "ttc": 710.41, "justificatifs": [{"file_name": "ARAMEX E-INV NO: 1900540919.PDF"}]}, self.ARCHIVE)
        self.assertEqual((d["document_name"], d["par"]), ("ACC-JV-2026-00858", "justificatif"))

    def test_vraie_retardataire(self):
        self.assertIsNone(self.deja({"document_type": "Purchase Invoice", "document_name": "ACC-PINV-2026-00112",
                                     "reference_export": "JEGHAM industries FA-2026-0143", "ttc": 383.825,
                                     "justificatifs": [{"file_name": "facture-0143.pdf"}]}, self.ARCHIVE))

    def test_meme_montant_autre_reference_ne_suffit_pas(self):
        self.assertIsNone(self.deja({"document_type": "Journal Entry", "document_name": "X",
                                     "reference_export": "Echeance Leasing Cenntro 09-2026", "ttc": 960.344}, self.ARCHIVE))

    def test_la_piece_elle_meme_ne_se_designe_pas(self):
        self.assertIsNone(self.deja({"document_type": "Journal Entry", "document_name": "ACC-JV-2026-00757",
                                     "reference_export": "Echeance Leasing Changan 09-2026", "ttc": 960.344}, self.ARCHIVE))
        self.assertIsNone(self.deja({"document_type": "Journal Entry", "document_name": "X", "ttc": 0}, []))


class TestDeclaration(unittest.TestCase):
    """L'estimation de la déclaration mensuelle, confrontée au projet du comptable de septembre 2026."""

    SEPT = {"ventes": {"taux": [{"taux": 19.0, "base": 65724.049, "tva": 12487.594}, {"taux": 7.0, "base": 9455.295, "tva": 661.87}],
                       "base_exoneree": 11346.133, "nombre": 305, "total_base": 86525.477, "total_tva": 13149.464},
            "charges": {"tva_achats": 2058.846, "tva_depenses": 1437.186, "marche_retenue": 117.541, "honoraires_retenue": 7.14}}

    def setUp(self):
        from bank_retenue_sync.facturation import declaration as D
        self.D = D

    def test_les_hypotheses_viennent_de_la_derniere_declaration_connue(self):
        h = self.D.hypotheses_par_defaut("2026-10")
        self.assertEqual(h["origine"], "2026-09")
        self.assertEqual(h["salaires_bruts"], 6674.863)
        self.assertAlmostEqual(h["taux_irpp"], 12.558, places=3)
        self.assertEqual(self.D.hypotheses_par_defaut("2026-09")["origine"], "2026-09")   # le mois lui-même
        self.assertIsNone(self.D.hypotheses_par_defaut("2025-01")["origine"])

    def test_corrections_de_l_ecran(self):
        h = self.D.fusionner_hypotheses(self.D.hypotheses_par_defaut("2026-10"), {"salaires_bruts": "7000", "report": "abc", "origine": "x", "inconnu": 1})
        self.assertEqual((h["salaires_bruts"], h["report"], h["origine"]), (7000.0, 0.0, "2026-09"))
        self.assertNotIn("inconnu", h)

    def test_septembre_retrouve_le_projet_du_comptable(self):
        e = self.D.estimer(self.SEPT, self.D.hypotheses_par_defaut("2026-09"))
        c = self.D.comparer(e, self.D.DECLARATIONS_CONNUES["2026-09"])
        self.assertEqual(c["timbre"]["ecart"], 0.0)                       # 305 factures
        self.assertAlmostEqual(c["marche"]["ecart"], 0.0, delta=0.002)     # le 1 % retenu, lu au compte
        self.assertAlmostEqual(c["honoraires"]["ecart"], 0.0, delta=0.001)
        self.assertAlmostEqual(c["loyer"]["ecart"], 0.0, delta=0.001)
        self.assertAlmostEqual(c["irpp"]["ecart"], 0.0, delta=0.05)
        self.assertAlmostEqual(c["ventes_suspension"]["ecart"], 1.0, delta=0.001)   # lecture manuscrite
        self.assertAlmostEqual(c["tva_collectee_total"]["ecart"], -10.467, delta=0.001)  # la retardataire d'août
        self.assertLess(abs(c["tva_recuperable"]["ecart"]), 140)          # approchée : immobilisations non isolées
        self.assertLess(abs(c["total"]["ecart"]), 130)

    def test_les_sources_sont_dites(self):
        e = self.D.estimer(self.SEPT, self.D.hypotheses_par_defaut("2026-09"))
        sources = {l["cle"]: l["source"] for l in e["retenues"]["lignes"]}
        self.assertEqual(sources["marche"], "exacte")
        self.assertEqual(sources["honoraires"], "exacte")
        self.assertEqual(sources["irpp"], "hypothese")
        self.assertEqual(e["tva"]["recuperable"][0]["source"], "approchee")
        sans_note = dict(self.SEPT, charges=dict(self.SEPT["charges"], honoraires_retenue=None))
        self.assertEqual(self.D.estimer(sans_note, self.D.hypotheses_par_defaut("2026-09"))["retenues"]["lignes"][3]["source"], "hypothese")

    def test_credit_de_tva(self):
        e = self.D.estimer({"ventes": {"taux": [{"taux": 19.0, "base": 100, "tva": 19}], "nombre": 1, "total_base": 100, "total_tva": 19},
                            "charges": {"tva_achats": 30, "tva_depenses": 0, "marche_retenue": 0}},
                           {"salaires_bruts": 0, "taux_irpp": 0, "taux_css": 0, "loyer_base": 0, "honoraires_base": 0, "report": 5})
        self.assertEqual((e["tva"]["solde"], e["tva"]["a_payer"], e["tva"]["credit"]), (-16.0, 0.0, 16.0))
        self.assertEqual(e["recap"]["total"], 1.0 + 0.238)   # timbre + TCL

    def test_les_retardataires_rattachees_se_declarent_avec_le_mois(self):
        charges = dict(self.SEPT["charges"], retards=[{"mois": "2026-08", "nombre": 1, "tva": 201.625, "retenue": 0.0},
                                                       {"mois": "2026-07", "nombre": 1, "tva": 0.0, "retenue": 5.0}])
        e = self.D.estimer(dict(self.SEPT, charges=charges), self.D.hypotheses_par_defaut("2026-09"))
        ligne = next(l for l in e["tva"]["recuperable"] if l["cle"] == "tva_retards")
        self.assertEqual((ligne["montant"], ligne["source"]), (201.625, "exacte"))
        self.assertIn("2026-07, 2026-08", ligne["note"])
        self.assertEqual(e["tva"]["recuperable_total"], round(2058.846 + 1437.186 + 201.625, 3))
        self.assertEqual(e["retenues"]["lignes"][4]["montant"], round(117.541 + 5.0, 3))
        sans = self.D.estimer(self.SEPT, self.D.hypotheses_par_defaut("2026-09"))
        self.assertFalse([l for l in sans["tva"]["recuperable"] if l["cle"] == "tva_retards"])


class TestExtractionHorsParts(unittest.TestCase):
    """Facture mensuelle couvrant des BL dont une part est partie en dépense à la caisse."""

    def test_deduit_les_parts(self):
        from bank_retenue_sync.achat.regles import extraction_hors_parts
        e = extraction_hors_parts({"total_ht": 1000.0, "total_tva": 190.0, "total_ttc": 1191.0, "coherent": 1}, 100, 19, 119)
        self.assertEqual((e["total_ht"], e["total_tva"], e["total_ttc"], e["coherent"]), (900.0, 171.0, 1072.0, 1))

    def test_sans_part_rien_ne_change(self):
        from bank_retenue_sync.achat.regles import extraction_hors_parts
        src = {"total_ht": 1.0, "total_ttc": None}
        self.assertIs(extraction_hors_parts(src), src)
        self.assertIsNone(extraction_hors_parts(None, 1, 1, 1))
        self.assertEqual(extraction_hors_parts(src, 0.5)["total_ttc"], None)


class TestFinancementStock(unittest.TestCase):
    """L'écriture « le compte de charge finance la commande » d'une part stock : ligne négative, jamais écartée."""

    def setUp(self):
        from bank_retenue_sync.facturation import charges
        self.C = charges

    def test_ligne_negative(self):
        l = {"document_type": "Journal Entry", "document_name": "JV-1", "ht": 0.0, "tva": 0.0, "ttc": 65.0,
             "comptes_credites": ["Charges Diverses - A&S"], "categorie": "", "tiers": "Charges Diverses - A&S", "justificatifs": []}
        f = self.C.ligne_financement_stock(l, -65.0, "PUR-ORD-1")
        self.assertEqual((f["ht"], f["tva"], f["ttc"], f["categorie"], f["financement_stock"]), (-65.0, 0.0, -65.0, "Charges Diverses - A&S", "PUR-ORD-1"))
        self.assertEqual((f["exemption"], f["manque"]), (self.C.EXEMPTION_FINANCEMENT_STOCK, False))
        self.assertEqual(l["ttc"], 65.0)   # l'original n'est pas modifié

    def test_jamais_ecartee_et_le_bloc_se_nette(self):
        depense = {"document_type": "Journal Entry", "document_name": "JV-0", "ht": 252.1, "tva": 47.9, "ttc": 300.0, "comptes_credites": ["Espèces - A&S"], "justificatifs": [1], "manque": False, "exemption": ""}
        fin = self.C.ligne_financement_stock({"document_type": "Journal Entry", "document_name": "JV-1", "comptes_credites": ["Charges Diverses - A&S"], "justificatifs": []}, -65.0, "PUR-ORD-1")
        nets = {("Journal Entry", "JV-0"): 252.1, ("Journal Entry", "JV-1"): -65.0}
        gardees, ecartees = self.C.ecarter([depense, fin], nets, set(), sorties=True)
        self.assertEqual([l["document_name"] for l in gardees], ["JV-0", "JV-1"])
        self.assertEqual(ecartees, [])
        t = self.C.totaux_du_bloc(gardees)
        self.assertEqual((t["ht"], t["tva"], t["ttc"]), (187.1, 47.9, 235.0))
        # sans le marquage, la même écriture serait une sortie de charge écartée
        brute = {"document_type": "Journal Entry", "document_name": "JV-1", "comptes_credites": ["Charges Diverses - A&S"]}
        self.assertEqual(self.C.raison_hors_dossier(brute, -65.0, set(), True), self.C.RAISON_SORTIE)
