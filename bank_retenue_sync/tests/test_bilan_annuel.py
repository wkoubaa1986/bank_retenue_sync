"""Bilan annuel : règles pures (classement des règlements, dépenses, stock d'après les factures). Aucune base ici."""
from __future__ import annotations

import unittest

from bank_retenue_sync.bilan import regles as R


def pe(mode, compte, name="PE-1"):
    return {"type": "Payment Entry", "name": name, "mode": mode, "compte": compte}


class TestClassement(unittest.TestCase):
    def test_les_modes_courants(self):
        for mode, compte, colonne in (
            ("Espèces", "Espèces - A&S", "especes"), ("Virement", "STE430127B - Zitouna - A&S", "virement"),
            ("Chèque", "BIAT - A&S", "cheque"), ("Traite bancaire LC", "STE430127B - Zitouna - A&S", "traite"),
            ("Retenue a la source vente", "Avance  impôt société - A&S", "retenue"),
        ):
            c = R.classer_reglement(pe(mode, compte))
            self.assertEqual((c["colonne"], c["etat"], c["perte"]), (colonne, "encaisse", False), mode)

    def test_une_perte_compte_comme_des_especes(self):
        c = R.classer_reglement(pe("Perte de paiement", "Perte de non paiement - A&S"))
        self.assertEqual((c["colonne"], c["etat"], c["perte"]), ("especes", "encaisse", True))

    def test_une_dette_n_est_pas_un_paiement(self):
        self.assertEqual(R.classer_reglement(pe("Dette non payée", "Dettes - A&S"))["etat"], "dette")
        self.assertEqual(R.classer_reglement(pe("Dette non payée", "Livraison Aramex - A&S"))["etat"], "dette")
        # même saisie sous un autre mode, le compte « Dettes » fait foi
        self.assertEqual(R.classer_reglement(pe("Espèces", "Dettes - A&S"))["colonne"], "dette")

    def test_cheque_en_portefeuille_puis_remis(self):
        r = pe("Chèque", "Chèques - A&S", "PE-9")
        self.assertEqual(R.classer_reglement(r, {"PE-9"})["etat"], "en_attente")
        self.assertEqual(R.classer_reglement(r, set())["etat"], "encaisse")       # le compte d'attente a été vidé

    def test_cheque_sans_provision(self):
        r = pe("Chèque", "Chèques sans provision - A&S", "PE-3")
        c = R.classer_reglement(r, {"PE-3"})
        self.assertEqual((c["colonne"], c["etat"]), ("cheque", "impaye"))
        self.assertEqual(R.classer_reglement(r, set())["etat"], "encaisse")       # régularisé depuis

    def test_carte_et_partenaire_en_attente(self):
        self.assertEqual(R.classer_reglement(pe("Carte de crédit", "Cartes à encaisser - A&S", "A"), {"A"})["etat"], "en_attente")
        self.assertEqual(R.classer_reglement(pe("Espèces", "Economiq Aqua Solution - A&S", "B"), {"B"})["etat"], "en_attente")

    def test_ecritures(self):
        je = lambda *comptes: {"type": "Journal Entry", "name": "JV", "comptes": list(comptes)}
        self.assertEqual(R.classer_reglement(je("Perte de non paiement - A&S"))["perte"], True)
        self.assertEqual(R.classer_reglement(je("TVA 19% - A&S", "Débiteurs - A&S"))["colonne"], "avoir")
        self.assertEqual(R.classer_reglement(je("Compte Wassim Euros - A&S"))["colonne"], "autre")
        self.assertEqual(R.classer_reglement(je("Prêts garantis - A&S"), achat=True)["colonne"], "ecriture")
        self.assertEqual(R.classer_reglement(je("Retenue a la source achat - A&S"), achat=True)["colonne"], "retenue")
        self.assertEqual(R.classer_reglement({"type": "Sales Invoice", "name": "AV"})["colonne"], "avoir")

    def test_solde_d_attente_attribue_aux_plus_recents(self):
        pieces = [{"name": "A", "date": "2026-01-05", "montant": 100}, {"name": "B", "date": "2026-03-01", "montant": 200},
                  {"name": "C", "date": "2026-06-01", "montant": 300}]
        self.assertEqual(R.en_suspens(pieces, 0), set())
        self.assertEqual(R.en_suspens(pieces, 300), {"C"})
        self.assertEqual(R.en_suspens(pieces, 500), {"C", "B"})
        self.assertEqual(R.en_suspens(pieces, 350), {"C", "B"})                  # un reste partiel garde la pièce en attente
        self.assertEqual(R.en_suspens(pieces, 9999), {"A", "B", "C"})


class TestCumul(unittest.TestCase):
    def facture(self, ttc, reste, *regs):
        return {"ttc": ttc, "reste": reste,
                "reglements": [{"montant": m, "colonne": c, "etat": e, "perte": p} for m, c, e, p in regs]}

    def test_le_ttc_se_retrouve(self):
        fs = [self.facture(1000, 100, (500, "especes", "encaisse", False), (300, "cheque", "en_attente", False),
                           (100, "dette", "dette", False)),
              self.facture(200, 0, (50, "especes", "encaisse", True), (150, "cheque", "impaye", False))]
        t = R.cumuler(fs, R.COLONNES_VENTE)
        self.assertEqual(t["factures"], 2)
        self.assertEqual((t["especes"], t["cheque"], t["dette"], t["reste"], t["perte"]), (550, 450, 100, 100, 50))
        self.assertEqual((t["encaisse"], t["en_attente"], t["impaye"]), (550, 300, 150))
        self.assertAlmostEqual(sum(t[c] for c in R.COLONNES_VENTE) + t["dette"] + t["reste"], t["ttc"])
        self.assertEqual(R.pas_encore_paye(t), 350)                             # reste 100 + dette 100 + impayé 150


class TestDepenses(unittest.TestCase):
    def test_source(self):
        self.assertEqual(R.source_du_compte("Espèces - A&S", "Cash"), "especes")
        self.assertEqual(R.source_du_compte("STE430127B - Zitouna - A&S", "Bank"), "banque")
        self.assertEqual(R.source_du_compte("Carte technologique - A&S", "Bank"), "carte")
        self.assertEqual(R.source_du_compte("Créditeurs - A&S", "Payable"), "a_payer")
        self.assertEqual(R.source_du_compte("Dettes - A&S", "Bank"), "autre")
        self.assertEqual(R.source_du_compte("TVA 19% - A&S", "Tax"), "autre")

    def test_repartition_au_prorata(self):
        r = R.repartir_depense({"Loyer": 900.0, "Timbre": 100.0}, {"banque": 750.0, "especes": 250.0, "autre": -5.0})
        self.assertEqual(r["Loyer"], {"banque": 675.0, "especes": 225.0})
        self.assertEqual(r["Timbre"], {"banque": 75.0, "especes": 25.0})
        self.assertEqual(R.repartir_depense({"Loyer": 10.0}, {}), {"Loyer": {"autre": 10.0}})


class TestStock(unittest.TestCase):
    def test_nombre(self):
        self.assertEqual(R.nombre("1 234,500"), 1234.5)
        self.assertEqual(R.nombre("1.234,5"), 1234.5)
        self.assertEqual(R.nombre("1,234.5"), 1234.5)
        self.assertEqual(R.nombre("12.5"), 12.5)
        self.assertIsNone(R.nombre("abc"))
        self.assertIsNone(R.nombre(""))

    def test_collage_du_stock_initial(self):
        texte = "Code\tQuantité\tValeur\nA-1\t10\t2,500\na-1\t10\t3,500\nB-2;4;1.250\nINCONNU\t1\t1\nC-3\t-2\t5\nD-4\tx\t5\nseul"
        lu = R.lire_stock_initial(texte, {"a-1": "A-1", "b-2": "B-2", "c-3": "C-3", "d-4": "D-4"})
        self.assertEqual(lu["lignes"], [{"item_code": "A-1", "qty": 20.0, "valeur": 3.0}, {"item_code": "B-2", "qty": 4.0, "valeur": 1.25}])
        self.assertEqual([(r["ligne"], r["motif"]) for r in lu["refus"]], [
            (5, "code article inconnu"), (6, "quantité ou valeur négative"), (7, "quantité ou valeur illisible"),
            (8, "il faut trois colonnes : code, quantité, valeur unitaire")])

    def test_coefficient_d_import(self):
        self.assertEqual(R.coefficient_import(200000, 150000), 0.75)             # l'exemple du propriétaire
        self.assertEqual(R.coefficient_import(200000, None), 1.0)                # rien de retenu = valeur de la facture
        self.assertEqual(R.coefficient_import(0, 1000), 1.0)
        self.assertEqual(R.coefficient_import(1000, 0), 0.0)

    def test_un_ensemble_sort_par_ses_composants(self):
        # 3 ensembles facturés ; la commande en portait 2, avec 2 filtres et 4 cartouches
        c = R.composants(3, [{"item_code": "FILTRE", "qty": 2}, {"item_code": "CART", "qty": 4}], pour=2)
        self.assertEqual(c, [{"item_code": "FILTRE", "qty": 3.0}, {"item_code": "CART", "qty": 6.0}])
        self.assertEqual(R.composants(2, [{"item_code": "X", "qty": 5}]), [{"item_code": "X", "qty": 10.0}])
        self.assertEqual(R.composants(2, [{"item_code": "X", "qty": 5}], pour=0), [])

    def test_valorisation_au_cout_moyen(self):
        v = R.valoriser(
            [{"item_code": "A", "qty": 10, "valeur": 4.0}],
            [{"item_code": "A", "qty": 10, "montant": 60.0}, {"item_code": "B", "qty": 5, "montant": 50.0}],
            [{"item_code": "A", "qty": 15}, {"item_code": "B", "qty": 7}, {"item_code": "C", "qty": 1}])
        a, b, c = v["lignes"]
        self.assertEqual((a["cout_moyen"], a["qty_finale"], a["cout_sorties"], a["valeur_finale"], a["alertes"]), (5.0, 5.0, 75.0, 25.0, []))
        self.assertEqual((b["qty_finale"], b["valeur_finale"], b["alertes"]), (-2.0, 0.0, ["negatif"]))
        self.assertEqual((c["cout_moyen"], c["alertes"]), (None, ["sans_valeur", "negatif"]))
        t = v["totaux"]
        self.assertEqual((t["valeur_initiale"], t["valeur_entree"], t["valeur_finale"], t["sans_valeur"], t["negatifs"]), (40.0, 110.0, 25.0, 1, 2))

    def test_import_ramene_au_montant_retenu(self):
        k = R.coefficient_import(200.0, 150.0)
        entrees = [{"item_code": "A", "qty": 10, "montant": 120.0 * k}, {"item_code": "B", "qty": 4, "montant": 80.0 * k}]
        v = R.valoriser([], entrees, [])
        self.assertEqual(v["totaux"]["valeur_entree"], 150.0)
        self.assertEqual([l["cout_moyen"] for l in v["lignes"]], [9.0, 15.0])     # 12 et 20, multipliés par 0,75


if __name__ == "__main__":
    unittest.main()
