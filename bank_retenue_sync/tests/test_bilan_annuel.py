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
        # Règle du propriétaire (28/12/2026) : l'avoir d'une vente compte comme des espèces.
        c = R.classer_reglement(je("TVA 19% - A&S", "Débiteurs - A&S"))
        self.assertEqual((c["colonne"], c["etat"], c.get("avoir")), ("especes", "encaisse", True))
        c = R.classer_reglement({"type": "Journal Entry", "name": "JV", "comptes": [], "nature": "Credit Note"})
        self.assertEqual((c["colonne"], c.get("avoir")), ("especes", True))            # crédit du client reporté sur la facture
        # La TVA retenue par un organisme public : seuls des comptes de TVA, c'est le libellé qui dit « retenue ».
        tva = {"type": "Journal Entry", "name": "JV", "comptes": ["TVA 7% - A&S", "TVA 19% - A&S"],
               "texte": "TVA 544b TVA retenue à la source — entreprise publique"}
        self.assertEqual(R.classer_reglement(tva)["colonne"], "retenue")
        self.assertNotIn("avoir", R.classer_reglement(tva))
        self.assertEqual(R.classer_reglement(je("Compte Wassim Euros - A&S"))["colonne"], "autre")
        self.assertEqual(R.classer_reglement(je("Prêts garantis - A&S"), achat=True)["colonne"], "ecriture")
        self.assertEqual(R.classer_reglement(je("Retenue a la source achat - A&S"), achat=True)["colonne"], "retenue")
        c = R.classer_reglement({"type": "Sales Invoice", "name": "AV"})
        self.assertEqual((c["colonne"], c.get("avoir")), ("especes", True))
        self.assertEqual(R.classer_reglement({"type": "Purchase Invoice", "name": "AV"}, achat=True)["colonne"], "avoir")
        self.assertNotIn("avoir", R.COLONNES_VENTE)
        self.assertIn("avoir", R.COLONNES_ACHAT)

    def test_les_especes_d_une_vente_suivent_la_caisse(self):
        # Règle du propriétaire (28/12/2026) : « espèces » = ce qui entre dans un compte de caisse, pas le mode saisi.
        col = lambda mode, compte, type_compte=None, **k: R.classer_reglement(
            dict(pe(mode, compte), type_compte=type_compte), **k)["colonne"]
        self.assertEqual(col("Espèces", "Espèces - A&S", "Cash"), "especes")
        self.assertEqual(col("Espèces", "Sabah Espèces - A&S", "Cash"), "especes")
        self.assertEqual(col("Chèque", "Espèces - A&S", "Cash"), "especes")                       # entré en caisse
        self.assertEqual(col("Espèces", "STE430127B - Zitouna - A&S", "Bank"), "virement")        # versé sur la banque
        # espèces encaissées par le partenaire : des espèces (sa règle), en attente tant qu'il ne les a pas rendues
        self.assertEqual(col("Espèces", "Economiq Aqua Solution - A&S", "Bank"), "especes")
        c = R.classer_reglement(dict(pe("Espèces", "Economiq Aqua Solution - A&S", "E"), type_compte="Bank"), {"E"})
        self.assertEqual((c["colonne"], c["etat"]), ("especes", "en_attente"))
        self.assertEqual(col("Chèque", "Economiq Aqua Solution - A&S", "Bank"), "cheque")         # son chèque reste un chèque
        self.assertEqual(col("Espèces", "Cartes à encaisser - A&S", "Bank"), "autre")
        self.assertEqual(col("Dette non payée", "Espèces - A&S", "Cash"), "dette")                # la dette reste une dette
        c = R.classer_reglement(pe("Dette non payée", "Perte de non paiement - A&S"))             # passée en perte : espèces
        self.assertEqual((c["colonne"], c["etat"], c["perte"]), ("especes", "encaisse", True))
        ecriture = {"type": "Journal Entry", "name": "JV", "comptes": ["Espèces - A&S"]}
        self.assertEqual(R.classer_reglement(ecriture)["colonne"], "especes")
        # un achat ne change pas : le mode fait foi
        self.assertEqual(col("Espèces", "STE430127B - Zitouna - A&S", "Bank", achat=True), "especes")
        self.assertEqual(R.classer_reglement(ecriture, achat=True)["colonne"], "ecriture")

    def test_cheque_pas_encore_encaisse_se_lit_a_part(self):
        f = {"ttc": 1000.0, "reglements": [
            {"date": "2026-11-02", "montant": 400.0, "colonne": "cheque", "etat": "encaisse", "perte": False},
            {"date": "2026-12-20", "montant": 350.0, "colonne": "cheque", "etat": "en_attente", "perte": False},
            {"date": "2026-12-22", "montant": 250.0, "colonne": "traite", "etat": "en_attente", "perte": False}]}
        l = R.situer(f, "2026-12-31", R.COLONNES_VENTE)
        self.assertEqual((l["cheque"], l["traite"], l["dette"], l["attente"]), (400.0, 0.0, 600.0, 600.0))
        self.assertEqual(l["attente_modes"], {"cheque": 350.0, "traite": 250.0})
        t = R.cumuler([l, l], R.COLONNES_VENTE)
        self.assertEqual((t["attente"], t["attente_modes"]), (1200.0, {"cheque": 700.0, "traite": 500.0}))

    def test_un_avoir_de_vente_est_compte_dans_les_especes(self):
        f = {"ttc": 100.0, "reglements": [
            {"date": "2026-03-01", "montant": 80.0, "colonne": "virement", "etat": "encaisse", "perte": False},
            {"date": "2026-03-05", "montant": 20.0, **R.classer_reglement({"type": "Sales Invoice", "name": "AV"})}]}
        l = R.situer(f, "2026-12-31", R.COLONNES_VENTE)
        self.assertEqual((l["virement"], l["especes"], l["avoirs"], l["dette"]), (80.0, 20.0, 20.0, 0.0))
        t = R.cumuler([l, l], R.COLONNES_VENTE)
        self.assertEqual((t["especes"], t["avoirs"]), (40.0, 40.0))

    def test_solde_d_attente_attribue_aux_plus_recents(self):
        pieces = [{"name": "A", "date": "2026-01-05", "montant": 100}, {"name": "B", "date": "2026-03-01", "montant": 200},
                  {"name": "C", "date": "2026-06-01", "montant": 300}]
        self.assertEqual(R.en_suspens(pieces, 0), set())
        self.assertEqual(R.en_suspens(pieces, 300), {"C"})
        self.assertEqual(R.en_suspens(pieces, 500), {"C", "B"})
        self.assertEqual(R.en_suspens(pieces, 350), {"C", "B"})                  # un reste partiel garde la pièce en attente
        self.assertEqual(R.en_suspens(pieces, 9999), {"A", "B", "C"})


class TestSituation(unittest.TestCase):
    """La facture vue au 31 décembre de son année : ce qui n'est pas encaissé à cette date est une dette."""

    def facture(self, ttc, *regs):
        return {"ttc": ttc, "reglements": [{"date": d, "montant": m, "colonne": c, "etat": e, "perte": p} for d, m, c, e, p in regs]}

    def test_achat_sans_paiement_tout_est_dette(self):
        l = R.situer(self.facture(500.0), "2025-12-31", R.COLONNES_ACHAT)
        self.assertEqual((l["dette"], l["du"], l["depuis"]), (500.0, 500.0, 0.0))

    def test_vente_la_part_sans_paiement_compte_comme_des_especes(self):
        # son exemple : facture de 100, 90 de paiements rattachés → les 10 sont des espèces
        f = self.facture(100.0, ("2026-03-02", 90.0, "virement", "encaisse", False))
        f["reglements"].append(R.sans_paiement(10.0, "2026-03-01"))
        l = R.situer(f, "2026-12-31", R.COLONNES_VENTE)
        self.assertEqual((l["virement"], l["especes"], l["suppose"], l["dette"]), (90.0, 10.0, 10.0, 0.0))
        # une dette saisie et un chèque en portefeuille restent des dettes
        g = self.facture(100.0, ("2026-03-02", 40.0, "dette", "dette", False), ("2026-12-20", 50.0, "cheque", "en_attente", False))
        g["reglements"].append(R.sans_paiement(10.0, "2026-03-01"))
        l = R.situer(g, "2026-12-31", R.COLONNES_VENTE)
        self.assertEqual((l["especes"], l["dette"], l["attente"]), (10.0, 90.0, 50.0))

    def test_cheque_encaisse_l_annee_suivante(self):
        f = self.facture(1000.0, ("2025-11-02", 400.0, "especes", "encaisse", False),
                         ("2026-01-15", 600.0, "cheque", "encaisse", False))
        l = R.situer(f, "2025-12-31", R.COLONNES_VENTE)
        self.assertEqual((l["especes"], l["cheque"]), (400.0, 0.0))             # le chèque n'est pas un encaissement de 2025
        self.assertEqual((l["dette"], l["depuis"], l["du"]), (600.0, 600.0, 0.0))
        self.assertEqual(l["depuis_modes"], {"cheque|2026": 600.0})             # … mais un encaissement de 2026, par chèque
        self.assertEqual([r["quand"] for r in f["reglements"]], ["annee", "depuis"])

    def test_dette_saisie_et_cheque_en_portefeuille(self):
        f = self.facture(900.0, ("2026-03-01", 300.0, "dette", "dette", False), ("2026-12-24", 200.0, "cheque", "en_attente", False),
                         ("2026-05-01", 100.0, "cheque", "impaye", False), ("2026-02-01", 300.0, "especes", "encaisse", True))
        l = R.situer(f, "2026-12-31", R.COLONNES_VENTE)
        self.assertEqual((l["especes"], l["perte"], l["cheque"]), (300.0, 300.0, 0.0))   # la perte compte comme des espèces
        self.assertEqual((l["dette"], l["du"], l["attente"]), (600.0, 600.0, 200.0))

    def test_acompte_de_l_annee_d_avant(self):
        l = R.situer(self.facture(100.0, ("2024-12-20", 100.0, "virement", "encaisse", False)), "2025-12-31", R.COLONNES_VENTE)
        self.assertEqual((l["virement"], l["dette"]), (100.0, 0.0))

    def test_le_ttc_se_retrouve(self):
        fs = [self.facture(1000.0, ("2025-02-01", 500.0, "especes", "encaisse", False), ("2026-02-01", 300.0, "cheque", "encaisse", False)),
              self.facture(200.0, ("2025-03-01", 50.0, "especes", "encaisse", True), ("2026-03-01", 100.0, "virement", "encaisse", False)),
              self.facture(80.0)]
        t = R.cumuler([R.situer(f, "2025-12-31", R.COLONNES_VENTE) for f in fs], R.COLONNES_VENTE)
        self.assertEqual((t["factures"], t["ttc"], t["especes"], t["perte"]), (3, 1280.0, 550.0, 50.0))
        self.assertEqual((t["dette"], t["depuis"], t["du"]), (730.0, 400.0, 330.0))
        self.assertEqual(t["depuis_modes"], {"cheque|2026": 300.0, "virement|2026": 100.0})
        self.assertAlmostEqual(sum(t[c] for c in R.COLONNES_VENTE) + t["dette"], t["ttc"])

    def test_encaissements_des_annees_d_avant(self):
        t = R.cumuler_encaissements([{"montant": 300.0, "colonne": "cheque"}, {"montant": 100.0, "colonne": "virement"},
                                     {"montant": 50.0, "colonne": "cheque"}], R.COLONNES_VENTE)
        self.assertEqual((t["cheque"], t["virement"], t["especes"], t["total"]), (350.0, 100.0, 0.0, 450.0))


class TestNumero(unittest.TestCase):
    def test_numero_imprime(self):
        from bank_retenue_sync.bilan.lecture import numero_facture
        self.assertEqual(numero_facture("2005", "ACC-SINV-2026-01500"), "Fac-2005")
        self.assertEqual(numero_facture(" 12 ", "ACC-SINV-2025-00012"), "Fac-12")
        self.assertEqual(numero_facture(None, "ACC-PINV-2026-00014"), "ACC-PINV-2026-00014")     # facture d'achat : sa pièce
        self.assertEqual(numero_facture("", "ACC-SINV-2026-00001"), "ACC-SINV-2026-00001")


class TestDepenses(unittest.TestCase):
    def test_source(self):
        self.assertEqual(R.source_du_compte("Espèces - A&S", "Cash"), "especes")
        self.assertEqual(R.source_du_compte("STE430127B - Zitouna - A&S", "Bank"), "virement")
        zitouna = lambda *textes: R.source_du_compte("STE430127B - Zitouna - A&S", "Bank", textes=textes)
        self.assertEqual(zitouna(None, "Fac SOGEC du 14-08-2026 Dépense divers\nChq N° 4001011 Bq Zitouna"), "cheque")
        self.assertEqual(zitouna("", "Achat fournitures — chèque 4000918"), "cheque")
        self.assertEqual(zitouna("", "Traite N° 0001243 échéance 30/11"), "traite")
        self.assertEqual(zitouna("", "Echeance leasing Fiat 12-2026 LD2227700127"), "virement")       # prélèvement
        self.assertEqual(zitouna("Virement FT260688PHTL", "Espèce 5000 / Chèque N 4000918 : 10000"), "virement")  # la ligne d'abord
        self.assertEqual(R.source_du_compte("Compte de découvert bancaire - A&S", "", textes=("", "Dépense à payer — BL n°283045")), "a_payer")
        self.assertEqual(R.source_du_compte("Compte de découvert bancaire - A&S", "", textes=("", "Traite N° 12 du 05/01")), "traite")
        self.assertEqual(R.source_du_compte("Retenue a la source achat - A&S", "Tax"), "retenue")
        # les colonnes des dépenses sont celles des factures d'achat (l'avoir en moins, le reste à payer en plus)
        self.assertEqual(set(R.SOURCES_DEPENSE) - {"a_payer"}, set(R.COLONNES_ACHAT) - {"avoir"})
        self.assertEqual(R.source_du_compte("Carte technologique - A&S", "Bank"), "carte")
        self.assertEqual(R.source_du_compte("Créditeurs - A&S", "Payable"), "a_payer")
        self.assertEqual(R.source_du_compte("Dettes - A&S", "Bank"), "ecriture")
        self.assertEqual(R.source_du_compte("TVA 19% - A&S", "Tax"), "ecriture")

    def test_repartition_au_prorata(self):
        r = R.repartir_depense({"Loyer": 900.0, "Timbre": 100.0}, {"virement": 750.0, "especes": 250.0, "ecriture": -5.0})
        self.assertEqual(r["Loyer"], {"virement": 675.0, "especes": 225.0})
        self.assertEqual(r["Timbre"], {"virement": 75.0, "especes": 25.0})
        self.assertEqual(R.repartir_depense({"Loyer": 10.0}, {}), {"Loyer": {"ecriture": 10.0}})

    def test_part_en_especes_d_un_achat_regle_par_ecriture(self):
        self.assertEqual(R.part_especes(87.537, 87.537, 87.537), 87.537)             # toute l'écriture sort de la caisse
        self.assertEqual(R.part_especes(1000.0, 300.0, 3000.0), 100.0)               # au prorata des factures réglées
        self.assertEqual(R.part_especes(50.0, 300.0, 100.0), 50.0)                   # jamais plus que la facture
        self.assertEqual(R.part_especes(500.0, 0.0, 500.0), 0.0)                     # rien ne sort de la caisse
        self.assertEqual(R.part_especes(500.0, 120.0, 0.0), 120.0)                   # facture réglée sans référence de ligne

    def test_une_part_a_payer_reglee_depuis_prend_le_mode_du_reglement(self):
        poses = [{"piece": "A", "date": "2026-02-24", "montant": 1905.113}, {"piece": "B", "date": "2026-02-24", "montant": 1721.84},
                 {"piece": "C", "date": "2025-12-04", "montant": 1401.43}, {"piece": "D", "date": "2026-12-11", "montant": 58.136}]
        payes = [{"piece": "R1", "date": "2026-03-19", "montant": 1905.113, "mode": "virement"},       # le même montant
                 {"piece": "R2", "date": "2026-04-30", "montant": 1728.84, "mode": "virement"},        # 7 DT de frais en plus
                 {"piece": "R3", "date": "2026-01-02", "montant": 700.0, "mode": "cheque"},            # payé en deux tranches
                 {"piece": "R4", "date": "2026-02-03", "montant": 700.0, "mode": "cheque"}]
        r = R.solder_a_payer(poses, payes)
        self.assertEqual(r["A"], [{"date": "2026-03-19", "montant": 1905.113, "mode": "virement", "piece": "R1"}])
        self.assertEqual((r["B"][0]["montant"], r["B"][0]["piece"]), (1721.84, "R2"))
        self.assertEqual([(x["montant"], x["piece"]) for x in r["C"]], [(700.0, "R3"), (700.0, "R4")])
        self.assertNotIn("D", r)                                                                       # toujours à payer
        # un règlement ne solde jamais une pose plus récente que lui
        self.assertEqual(R.solder_a_payer([{"piece": "X", "date": "2026-06-01", "montant": 50.0}],
                                          [{"piece": "R", "date": "2026-05-01", "montant": 50.0, "mode": "especes"}]), {})

    def test_ce_que_le_proprietaire_paie_lui_meme_n_est_pas_une_depense(self):
        self.assertTrue(R.est_personnel("Compte Wassim Euros - A&S"))
        self.assertTrue(R.est_personnel("Revolut - A&S"))
        self.assertFalse(R.est_personnel("Espèces euros - A&S"))
        # … et les euros en espèces ne sont pas la caisse en dinars : la dépense reste, hors de la colonne Espèces
        self.assertTrue(R.est_caisse("Sabah Espèces - A&S"))
        self.assertFalse(R.est_caisse("Espèces euros - A&S"))
        self.assertEqual(R.source_du_compte("Espèces euros - A&S", "Cash"), "ecriture")
        self.assertEqual(R.source_du_compte("Espèces - A&S", "Cash"), "especes")
        self.assertFalse(R.est_personnel("STE430127B - Zitouna - A&S"))
        # payée en entier de son compte en euros : il ne reste rien
        self.assertEqual(R.retirer_personnel(503.017, 0.0, {"perso": 503.017}), (0.0, 0.0, {}, 503.017))
        # payée à moitié : hors taxe et TVA baissent dans la même proportion
        self.assertEqual(R.retirer_personnel(100.0, 19.0, {"perso": 59.5, "virement": 59.5}), (50.0, 9.5, {"virement": 59.5}, 59.5))
        # rien de personnel : rien ne bouge
        self.assertEqual(R.retirer_personnel(100.0, 19.0, {"cheque": 119.0}), (100.0, 19.0, {"cheque": 119.0}, 0.0))

    def test_les_postes_a_ne_pas_compter_d_une_facture_d_achat(self):
        postes = [{"id": "a", "compte": "Prêts garantis - A&S", "montant": 80000.0, "tva": False},
                  {"id": "b", "compte": "Compte Wassim Euros - A&S", "montant": 58371.945, "tva": False},
                  {"id": "c", "compte": "TVA 19% - A&S", "montant": 79.672, "tva": True}]
        # rien d'enregistré : un import perd ce que le propriétaire a payé lui-même, une facture locale rien
        self.assertEqual(R.postes_exclus(postes, None, True), {"b"})
        self.assertEqual(R.postes_exclus(postes, None, False), set())
        # son choix enregistré fait foi, même vide ; un poste disparu de la facture est oublié
        self.assertEqual(R.postes_exclus(postes, ["a", "c", "zzz"], True), {"a", "c"})
        self.assertEqual(R.postes_exclus(postes, [], True), set())
        self.assertEqual(R.retrait(postes, {"a", "c"}), (80079.672, 79.672))      # total retiré, dont TVA
        self.assertEqual(R.retrait(postes, set()), (0.0, 0.0))

    def test_le_resultat_de_l_annee(self):
        self.assertIn("tva collectee", R.COMPTES_HORS_DEPENSES)                    # reversée à l'État : pas une charge
        self.assertIn(R.nom_compte("Timbre Fiscal - A&S"), R.COMPTES_HORS_DEPENSES)   # le timbre des factures, pareil
        # le stock a monté de 30 000 : des achats pas encore vendus, le résultat monte d'autant
        self.assertEqual(R.resultat(200000, 100000, 60000, 20000, 50000),
                         {"avant_stock": 40000.0, "variation": 30000.0, "resultat": 70000.0, "ecarts_hors_resultat": 0.0})
        # le stock a baissé : le résultat baisse, jusqu'à la perte
        self.assertEqual(R.resultat(200000, 100000, 60000, 50000, 5000),
                         {"avant_stock": 40000.0, "variation": -45000.0, "resultat": -5000.0, "ecarts_hors_resultat": 0.0})
        # écarts d'inventaire non comptés : 2 000 de manquants de plus que de trouvés, sortis du stock au coût moyen —
        # le stock final les a perdus, le résultat ne les compte pas
        self.assertEqual(R.resultat(200000, 100000, 60000, 20000, 48000, -2000),
                         {"avant_stock": 40000.0, "variation": 30000.0, "resultat": 70000.0, "ecarts_hors_resultat": -2000.0})

    def test_la_tva_d_une_depense_suit_le_hors_taxe(self):
        self.assertEqual(R.tva_de_la_charge({"Fournitures": 300.0, "Entretien": 100.0}, 76.0), {"Fournitures": 57.0, "Entretien": 19.0})
        self.assertEqual(R.tva_de_la_charge({"Loyer": 900.0}, 0), {"Loyer": 0.0})
        self.assertEqual(R.tva_de_la_charge({"Charges": -52.096}, -9.898), {"Charges": -9.898})     # reclassement : la TVA sort aussi
        self.assertEqual(R.tva_de_la_charge({"A": 50.0, "B": -50.0}, 19.0), {"A": 0.0, "B": 0.0})

    def test_le_cumul_additionne_ht_et_tva_des_factures(self):
        l = R.situer({"ttc": 120.0, "reglements": []}, "2026-12-31", R.COLONNES_ACHAT)
        t = R.cumuler([dict(l, ht=100.0, tva=19.0), dict(l, ht=100.0, tva=19.0), l], R.COLONNES_ACHAT)
        self.assertEqual((t["ht"], t["tva"], t["ttc"]), (200.0, 38.0, 360.0))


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

    def test_la_valeur_d_un_import_pour_le_stock_selon_le_comptable(self):
        # valeur en douane + transports + transitaire + droits de douane + frais locaux, rien d'autre
        saisie = {"douane": 126765.484, "maritime": 26509.15, "transitaire": 2534.34, "transport": 691.0, "dd": 2875.0, "locaux": 991.925}
        self.assertEqual(R.valeur_stock_import(saisie), 160366.899)
        self.assertEqual(R.valeur_stock_import({"douane": 1000.0, "dd": ""}), 1000.0)
        self.assertIsNone(R.valeur_stock_import({}))                                # rien de saisi : la facture fait foi
        self.assertIsNone(R.valeur_stock_import(None))
        postes = [{"libelle": "Facture Transport MAritime et emagasinage", "montant": 26509.15, "tva": False},
                  {"libelle": "TVA transport MAritime", "montant": 451.44, "tva": True},
                  {"libelle": "Facture Transitaire 1", "montant": 1644.566, "tva": False},
                  {"libelle": "Facture transitaire 2", "montant": 889.774, "tva": False},
                  {"libelle": "Facture Transport terrestre", "montant": 691.0, "tva": False},
                  {"libelle": "Douane Frotec", "montant": 28298.542, "tva": False},       # droits et TVA mêlés : pas proposé
                  {"libelle": "Pret Garantie", "montant": 80000.0, "tva": False}]
        self.assertEqual(R.proposer_stock_import(postes), {"maritime": 26509.15, "transitaire": 2534.34, "transport": 691.0})

    def test_un_montant_tape_comme_une_formule(self):
        self.assertEqual(R.calculer("46 765,484 + 80 000"), 126765.484)
        self.assertEqual(R.calculer("= 8800 * 3,39"), 29832.0)
        self.assertEqual(R.calculer("8800 x 3,39"), 29832.0)                        # « x » et « × » pour multiplier
        self.assertEqual(R.calculer("(1200 + 300) / 2 - 50"), 700.0)
        self.assertEqual(R.calculer("2 + 3 * 4"), 14.0)                             # la multiplication d'abord
        self.assertEqual(R.calculer("1 234,500"), 1234.5)                           # un nombre seul marche toujours
        self.assertEqual(R.calculer("-5 + 20"), 15.0)
        for illisible in ("", None, "abc", "12 +", "(3 + 4", "5 / 0", "2 ** 3", "__import__('os')", "3 4)"):
            self.assertIsNone(R.calculer(illisible), illisible)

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
        self.assertEqual((b["qty_finale"], b["valeur_finale"], b["alertes"]), (-2.0, 0.0, ["negatif", "decouvert"]))
        self.assertEqual((c["cout_moyen"], c["alertes"]), (None, ["sans_valeur", "negatif", "decouvert"]))
        t = v["totaux"]
        self.assertEqual((t["valeur_initiale"], t["valeur_entree"], t["valeur_finale"], t["sans_valeur"], t["negatifs"]), (40.0, 110.0, 25.0, 1, 2))

    def test_le_stock_final_devient_le_stock_initial(self):
        v1 = R.valoriser([{"item_code": "A", "qty": 10, "valeur": 4.0}, {"item_code": "B", "qty": 2, "valeur": 9.0}],
                         [{"item_code": "A", "qty": 10, "montant": 60.0}],
                         [{"item_code": "A", "qty": 15}, {"item_code": "B", "qty": 3}, {"item_code": "C", "qty": 1}])
        suite = R.reporter(v1["lignes"])
        self.assertEqual(suite, [{"item_code": "A", "qty": 5.0, "valeur": 5.0}])  # B fini en négatif et C sans valeur repartent de zéro
        v2 = R.valoriser(suite, [{"item_code": "A", "qty": 5, "montant": 35.0}], [{"item_code": "A", "qty": 4}])
        self.assertEqual(v2["totaux"]["valeur_initiale"], v1["totaux"]["valeur_finale"])   # 25 : rien ne se perd d'une année à l'autre
        self.assertEqual((v2["lignes"][0]["cout_moyen"], v2["lignes"][0]["valeur_finale"]), (6.0, 36.0))

    def test_import_ramene_au_montant_retenu(self):
        k = R.coefficient_import(200.0, 150.0)
        entrees = [{"item_code": "A", "qty": 10, "montant": 120.0 * k}, {"item_code": "B", "qty": 4, "montant": 80.0 * k}]
        v = R.valoriser([], entrees, [])
        self.assertEqual(v["totaux"]["valeur_entree"], 150.0)
        self.assertEqual([l["cout_moyen"] for l in v["lignes"]], [9.0, 15.0])     # 12 et 20, multipliés par 0,75

    def test_transformation_deplace_la_valeur_sans_en_creer(self):
        # un bidon de 25 kg (250 DT) devient 25 bouteilles d'un litre : la valeur suit, rien ne se crée
        v = R.valoriser([{"item_code": "BIDON", "qty": 2, "valeur": 250.0}], [], [{"item_code": "LITRE", "qty": 10}],
                        [{"lignes": [{"item_code": "BIDON", "qty": -1, "poids": 0}, {"item_code": "LITRE", "qty": 25, "poids": 875.0}]}])
        par = {l["item_code"]: l for l in v["lignes"]}
        self.assertAlmostEqual(par["LITRE"]["cout_moyen"], 10.0)
        self.assertAlmostEqual(par["LITRE"]["cout_sorties"], 100.0)
        self.assertAlmostEqual(par["LITRE"]["valeur_finale"], 150.0)
        self.assertAlmostEqual(par["BIDON"]["valeur_finale"], 250.0)
        self.assertEqual(par["LITRE"]["alertes"], [])
        self.assertAlmostEqual(v["totaux"]["valeur_transfo"], 0.0)
        self.assertAlmostEqual(v["totaux"]["pertes"], 0.0)
        # initial 500 − coût des ventes 100 = final 400
        self.assertAlmostEqual(v["totaux"]["valeur_finale"], 400.0)

    def test_transformation_repartie_selon_le_poids_et_limitee_au_stock(self):
        # 3 consommés pour 2 en stock : seule la valeur de 2 part ; deux produits se la partagent selon leur poids
        v = R.valoriser([{"item_code": "A", "qty": 2, "valeur": 30.0}], [], [],
                        [{"lignes": [{"item_code": "A", "qty": -3}, {"item_code": "B", "qty": 1, "poids": 3.0},
                                     {"item_code": "C", "qty": 4, "poids": 1.0}]}])
        par = {l["item_code"]: l for l in v["lignes"]}
        self.assertAlmostEqual(par["A"]["valeur_transfo"], -60.0)
        self.assertAlmostEqual(par["B"]["valeur_transfo"], 45.0)
        self.assertAlmostEqual(par["C"]["valeur_transfo"], 15.0)
        self.assertIn("negatif", par["A"]["alertes"])
        self.assertAlmostEqual(par["A"]["valeur_finale"], 0.0)

    def test_consomme_sans_rien_produire_est_une_perte(self):
        v = R.valoriser([{"item_code": "A", "qty": 4, "valeur": 5.0}], [], [], [{"lignes": [{"item_code": "A", "qty": -1}]}])
        self.assertAlmostEqual(v["totaux"]["pertes"], 5.0)
        self.assertAlmostEqual(v["totaux"]["valeur_finale"], 15.0)

    def test_ecart_d_inventaire_perte_et_gain(self):
        # A : 10 à 10 DT, il en manque 3 → perte de 30 ; B : 4 à 5 DT, 2 trouvés en plus → gain de 10 à SON coût,
        # la valeur d'ERPNext (99) ne sert pas quand l'article a un coût
        v = R.valoriser([{"item_code": "A", "qty": 10, "valeur": 10.0}, {"item_code": "B", "qty": 4, "valeur": 5.0}], [],
                        [{"item_code": "B", "qty": 3}],
                        ecarts=[{"item_code": "A", "qty": -3, "valeur": 0}, {"item_code": "B", "qty": 2, "valeur": 99.0}])
        par = {l["item_code"]: l for l in v["lignes"]}
        t = v["totaux"]
        self.assertEqual((par["A"]["qty_ecart"], par["A"]["valeur_ecart"], par["A"]["qty_finale"], par["A"]["valeur_finale"]), (-3.0, -30.0, 7.0, 70.0))
        self.assertEqual((par["B"]["qty_ecart"], par["B"]["valeur_ecart"], par["B"]["cout_moyen"], par["B"]["valeur_finale"]), (2.0, 10.0, 5.0, 15.0))
        self.assertEqual((t["manquants"], t["trouves"], t["articles_manquants"], t["articles_trouves"], t["valeur_ecart"]), (30.0, 10.0, 1, 1, -20.0))
        self.assertEqual((v["sans_cout"], par["A"]["alertes"], par["B"]["alertes"]), ([], [], []))
        # le total se tient : initial + écarts − coût des ventes = final
        self.assertAlmostEqual(t["valeur_initiale"] + t["valeur_ecart"] - t["cout_sorties"], t["valeur_finale"])

    def test_manquant_au_dela_du_stock(self):
        # 5 manquants pour 2 connus : seule la valeur des 2 part, l'article finit en négatif (à combler)
        v = R.valoriser([{"item_code": "A", "qty": 2, "valeur": 10.0}], [], [], ecarts=[{"item_code": "A", "qty": -5}])
        a = v["lignes"][0]
        self.assertEqual((a["valeur_ecart"], a["qty_finale"], a["valeur_finale"], a["alertes"]), (-20.0, -3.0, 0.0, ["negatif", "decouvert"]))
        self.assertEqual(v["totaux"]["manquants"], 20.0)

    def test_trouve_sans_cout_prend_la_valeur_erpnext_et_reste_a_verifier(self):
        v = R.valoriser([], [], [{"item_code": "M", "qty": 1}], ecarts=[{"item_code": "M", "qty": 2, "valeur": 350.0}])
        m = v["lignes"][0]
        self.assertEqual((m["cout_moyen"], m["cout_sorties"], m["valeur_finale"], m["alertes"]), (350.0, 350.0, 350.0, ["a_verifier"]))
        self.assertEqual(v["sans_cout"], [{"item_code": "M", "qty": 2.0, "valeur": 350.0, "montant": 700.0, "compte": True}])
        self.assertEqual(v["totaux"]["trouves_sans_cout"], 700.0)
        # le propriétaire fixe sa valeur : plus rien à vérifier, ERPNext ne sert plus
        v = R.valoriser([], [], [], ecarts=[{"item_code": "M", "qty": 2, "valeur": 350.0}], valeurs={"M": 120.0})
        self.assertEqual((v["lignes"][0]["valeur_finale"], v["lignes"][0]["alertes"], v["sans_cout"]), (240.0, [], []))
        self.assertEqual(v["fixees"], [{"item_code": "M", "qty": 2.0, "valeur": 120.0, "montant": 240.0}])
        # une valeur fixée ne remplace jamais le coût d'un article qui en a un
        v = R.valoriser([{"item_code": "M", "qty": 1, "valeur": 80.0}], [], [], ecarts=[{"item_code": "M", "qty": 2, "valeur": 350.0}], valeurs={"M": 120.0})
        self.assertEqual((v["lignes"][0]["cout_moyen"], v["fixees"]), (80.0, []))

    def test_recettes_des_reconditionnements(self):
        pieces = [{"lignes": [{"item_code": "PP", "qty": -10}, {"item_code": "UDF", "qty": -10}, {"item_code": "PACK", "qty": 10}]},
                  {"lignes": [{"item_code": "PP", "qty": -3}, {"item_code": "UDF", "qty": -3}, {"item_code": "PACK", "qty": 3}]},
                  {"lignes": [{"item_code": "PP", "qty": -2}, {"item_code": "PACK", "qty": 1}]},
                  {"lignes": [{"item_code": "BIDON", "qty": -1}, {"item_code": "LITRE", "qty": 25}]},
                  {"lignes": [{"item_code": "X", "qty": -1}]},                                    # mise au rebut : pas une recette
                  {"lignes": [{"item_code": "A", "qty": -1}, {"item_code": "B", "qty": 1}, {"item_code": "C", "qty": 1}]}]  # deux produits
        r = R.recettes(pieces)
        self.assertEqual(sorted(r), ["LITRE", "PACK"])
        self.assertEqual(r["PACK"], [{"PP": 1.0, "UDF": 1.0}, {"PP": 2.0}], "la plus fréquente d'abord")
        self.assertEqual(r["LITRE"], [{"BIDON": 0.04}])

    def test_cmp_recalcule_a_chaque_achat(self):
        """Règle du propriétaire : CMP = (stock avant × coût + quantité achetée × prix d'achat) ÷ quantité totale ;
        chaque vente sort au CMP du jour."""
        v = R.valoriser(
            [{"item_code": "A", "qty": 10, "valeur": 10.0}],
            [{"item_code": "A", "qty": 10, "montant": 200.0, "date": "2025-03-01"},     # 10 à 20 → CMP 15
             {"item_code": "A", "qty": 30, "montant": 150.0, "date": "2025-11-01"}],    # 30 à 5 → (10 × 15 + 150) ÷ 40 = 7,5
            [{"item_code": "A", "qty": 4, "date": "2025-02-01"},                        # avant tout achat : 4 × 10
             {"item_code": "A", "qty": 6, "date": "2025-06-01"},                        # (6 × 10 + 200) ÷ 16 = 16,25
             {"item_code": "A", "qty": 5, "date": "2025-12-01"}],                       # (10 × 16,25 + 150) ÷ 40 = 7,8125
            suivre="A")
        a = v["lignes"][0]
        self.assertAlmostEqual(a["cout_sorties"], 4 * 10 + 6 * 16.25 + 5 * 7.8125, places=2)
        self.assertEqual((a["qty_finale"], a["cout_moyen"]), (35.0, 7.8125))
        self.assertAlmostEqual(a["valeur_finale"], 35 * 7.8125, places=2)
        self.assertEqual(a["cout_sortie"], round(a["cout_sorties"] / 15, 6), "coût moyen des ventes de l'année")
        self.assertEqual(a["alertes"], [])
        self.assertAlmostEqual(a["valeur_initiale"] + a["valeur_entree"] - a["cout_sorties"], a["valeur_finale"], places=2)
        # la fiche de stock : le CMP après chaque mouvement
        self.assertEqual([(l["type"], l["date"], l["stock"], l["cmp"]) for l in v["journal"]],
                         [("initial", None, 10.0, 10.0), ("vente", "2025-02-01", 6.0, 10.0), ("achat", "2025-03-01", 16.0, 16.25),
                          ("vente", "2025-06-01", 10.0, 16.25), ("achat", "2025-11-01", 40.0, 7.8125), ("vente", "2025-12-01", 35.0, 7.8125)])
        # le même jour, l'achat passe avant la vente
        j = R.valoriser([], [{"item_code": "A", "qty": 2, "montant": 20.0, "date": "2025-05-05"}], [{"item_code": "A", "qty": 1, "date": "2025-05-05"}])
        self.assertEqual((j["lignes"][0]["cout_sorties"], j["lignes"][0]["alertes"]), (10.0, []))

    def test_sans_date_un_seul_cout_moyen(self):
        # sans date, tous les achats comptent avant toutes les ventes : le coût moyen de l'année
        v = R.valoriser([{"item_code": "A", "qty": 10, "valeur": 10.0}], [{"item_code": "A", "qty": 30, "montant": 150.0}],
                        [{"item_code": "A", "qty": 20}])
        a = v["lignes"][0]
        self.assertEqual((a["cout_moyen"], a["cout_sorties"], a["valeur_finale"]), (6.25, 125.0, 125.0))

    def test_vente_sans_stock_prend_le_prix_de_l_achat_qui_la_couvre(self):
        v = R.valoriser(
            [{"item_code": "A", "qty": 2, "valeur": 10.0}],
            [{"item_code": "A", "qty": 4, "montant": 48.0, "date": "2025-04-01"},       # 12 : couvre 3 des 5 à découvert
             {"item_code": "A", "qty": 10, "montant": 200.0, "date": "2025-08-01"}],    # 20 : couvre les 3 qui restent
            [{"item_code": "A", "qty": 7, "date": "2025-02-01"},                        # 2 en stock, 5 sans stock, à 10 en attendant
             {"item_code": "A", "qty": 2, "date": "2025-05-01"}],                       # encore sans stock : au dernier prix, 12
            suivre="A")
        a = v["lignes"][0]
        # 2 × 10 (stock) + 4 × 12 (couverts le 01/04) + 3 × 20 (couverts le 01/08 : 1 de février, 2 de mai)
        self.assertEqual(a["cout_sorties"], 2 * 10 + 4 * 12 + 3 * 20.0)
        self.assertEqual((a["qty_finale"], a["cout_moyen"], a["valeur_finale"]), (7.0, 20.0, 140.0))
        self.assertEqual((a["alertes"], a["qty_decouvert"], v["totaux"]["decouverts"]), (["decouvert"], 5.0, 1))
        self.assertAlmostEqual(a["valeur_initiale"] + a["valeur_entree"] - a["cout_sorties"], a["valeur_finale"], places=3)
        self.assertEqual([l["valeur"] for l in v["journal"] if l["type"] == "regularisation"], [-8.0, -26.0])
        # un avoir (quantité négative) rentre au CMP du jour : le coût des ventes baisse d'autant, le CMP ne bouge pas
        r = R.valoriser([{"item_code": "A", "qty": 5, "valeur": 10.0}], [], [{"item_code": "A", "qty": 3, "date": "2025-02-01"},
                                                                            {"item_code": "A", "qty": -1, "date": "2025-03-01"}])
        self.assertEqual((r["lignes"][0]["cout_sorties"], r["lignes"][0]["cout_moyen"], r["lignes"][0]["valeur_finale"]), (20.0, 10.0, 30.0))

    def test_ecart_d_inventaire_au_jour_de_l_inventaire(self):
        entrees = [{"item_code": "A", "qty": 10, "montant": 100.0, "date": "2025-01-10"}]
        sorties = [{"item_code": "A", "qty": 2, "date": "2025-03-01"}, {"item_code": "A", "qty": 2, "date": "2025-09-01"}]
        ecart = [{"item_code": "A", "qty": -2, "valeur": 0, "date": "2025-06-30"}]
        # compté : les 2 manquants sortent au CMP du 30/06, c'est une perte
        v = R.valoriser([], entrees, sorties, ecarts=ecart)
        self.assertEqual((v["totaux"]["manquants"], v["lignes"][0]["cout_sorties"], v["lignes"][0]["valeur_finale"]), (20.0, 40.0, 40.0))
        self.assertEqual((v["lignes"][0]["cout_moyen"], v["totaux"]["ecarts_hors_resultat"]), (10.0, 0.0), "le coût moyen ne bouge pas")
        # non compté : même stock, même coût moyen ; seule la perte de 20 est tenue hors du résultat
        n = R.valoriser([], entrees, sorties, ecarts=ecart, ecarts_comptes=False)
        self.assertEqual(n["lignes"], v["lignes"])
        self.assertEqual((n["totaux"]["manquants"], n["totaux"]["ecarts_hors_resultat"]), (20.0, -20.0))

    def test_ecart_date_passe_apres_les_ventes_du_jour(self):
        """Son choix : tous les écarts d'un article réunis et sortis à la fin de l'année, après la dernière vente."""
        v = R.valoriser([{"item_code": "A", "qty": 10, "valeur": 10.0}], [],
                        [{"item_code": "A", "qty": 4, "date": "2025-12-31"}],
                        ecarts=[{"item_code": "A", "qty": -8, "valeur": 0, "date": "2025-12-31"}], suivre="A")
        a = v["lignes"][0]
        self.assertEqual([l["type"] for l in v["journal"]], ["initial", "vente", "inventaire"])
        # la vente d'abord (4 × 10) ; il ne reste que 6 des 8 manquants : 60 sortent, le stock finit à −2
        self.assertEqual((a["cout_sorties"], a["valeur_ecart"], a["qty_finale"], a["qty_mini"], a["qty_decouvert"]), (40.0, -60.0, -2.0, -2.0, 2.0))
        self.assertEqual(a["alertes"], ["negatif", "decouvert"])

    def test_stock_le_plus_bas_de_l_annee(self):
        v = R.valoriser([{"item_code": "A", "qty": 5, "valeur": 10.0}, {"item_code": "B", "qty": 5, "valeur": 10.0}],
                        [{"item_code": "A", "qty": 20, "montant": 200.0, "date": "2025-06-01"}],
                        [{"item_code": "A", "qty": 8, "date": "2025-03-01"}, {"item_code": "A", "qty": 2, "date": "2025-09-01"},
                         {"item_code": "B", "qty": 2, "date": "2025-03-01"}])
        a, b = v["lignes"]
        self.assertEqual((a["qty_mini"], a["qty_decouvert"], a["qty_finale"], a["alertes"]), (-3.0, 3.0, 15.0, ["decouvert"]))
        self.assertEqual((b["qty_mini"], b["qty_decouvert"], b["alertes"]), (3.0, 0.0, []))
        self.assertEqual(v["totaux"]["decouverts"], 1)
        # on complète le stock initial de ce qui a manqué à une date quelconque : plus aucun passage en négatif
        ajouts = {}
        self.assertEqual(R.combler(ajouts, v["lignes"], lambda code: 7.0, {"A": 12.0}), 1)
        self.assertEqual(ajouts, {"A": {"item_code": "A", "qty": 3.0, "valeur": 12.0, "ajout": True}}, "à la valeur saisie pour l'article")
        w = R.valoriser([{"item_code": "A", "qty": 5, "valeur": 10.0}, {"item_code": "B", "qty": 5, "valeur": 10.0}] + list(ajouts.values()),
                        [{"item_code": "A", "qty": 20, "montant": 200.0, "date": "2025-06-01"}],
                        [{"item_code": "A", "qty": 8, "date": "2025-03-01"}, {"item_code": "A", "qty": 2, "date": "2025-09-01"}])
        self.assertEqual((w["lignes"][0]["qty_mini"], w["totaux"]["decouverts"]), (0.0, 0))

    def test_rendre_les_retraits_avant_d_ajouter(self):
        """Là où il manque du stock, on rend d'abord ce que le rapprochement avait ôté ; le reste seulement s'ajoute."""
        lignes = [{"item_code": "A", "qty": 448, "valeur": 11.0, "retire": 304.0}, {"item_code": "B", "qty": 10, "valeur": 5.0, "retire": 4.0},
                  {"item_code": "C", "qty": 3, "valeur": 2.0}, {"item_code": "D", "qty": 1, "valeur": 9.0, "ajout": True}]
        res, reste, rendus = R.rendre_retraits(lignes, {"A": 94.0, "B": 6.0, "C": 2.0, "D": 1.0})
        self.assertEqual([(l["item_code"], l.get("retire")) for l in res], [("A", 210.0), ("B", None), ("C", None), ("D", None)])
        self.assertEqual((reste, rendus), ({"B": 2.0, "C": 2.0, "D": 1.0}, {"A": 94.0, "B": 4.0}))
        self.assertEqual(lignes[0]["retire"], 304.0, "la liste d'origine n'est pas touchée")

    def test_rapprochement_borne_par_le_stock_le_plus_bas(self):
        saisi = [{"item_code": "A", "qty": 100, "valeur": 10}]
        # fin d'année 80 puis 70 ; ERPNext 10 : surplus 60 — mais en cours d'année le stock est descendu à 25
        r = R.rapprocher_initial(saisi, [{"A": 80}, {"A": 70}], {"A": 10}, [{"A": 25}, {"A": 40}])
        self.assertEqual(r, {"A": 25.0})
        self.assertEqual(R.rapprocher_initial(saisi, [{"A": 80}, {"A": 70}], {"A": 10}), {"A": 60.0})

    def test_ecart_en_quantite_avec_erpnext(self):
        """Sa demande : à la fin de chaque année, l'écart en quantité entre le stock du bilan et celui d'ERPNext."""
        lignes = [{"item_code": "A", "qty_finale": 10.0, "cout_moyen": 5.0, "nom": "Article A", "unite": "Pièce"},
                  {"item_code": "B", "qty_finale": 3.0, "cout_moyen": 20.0, "nom": "Article B", "unite": "Pièce"},
                  {"item_code": "C", "qty_finale": 4.0, "cout_moyen": None, "nom": "Article C", "unite": "Kg"},
                  {"item_code": "Z", "qty_finale": 0.0, "cout_moyen": 1.0, "nom": "Rien", "unite": "Pièce"}]
        r = R.comparer_quantites(lignes, {"A": 4, "B": 8, "C": 4, "E": 2, "Z": 0}, {"E": {"nom": "Que dans ERPNext", "unite": "Litre"}})
        self.assertEqual([(l["item_code"], l["qty_bilan"], l["qty_erpnext"], l["ecart"], l["valeur"]) for l in r["lignes"]],
                         [("B", 3.0, 8.0, -5.0, -100.0), ("A", 10.0, 4.0, 6.0, 30.0), ("E", 0.0, 2.0, -2.0, None), ("C", 4.0, 4.0, 0.0, None)])
        e = r["lignes"][2]
        self.assertEqual((e["nom"], e["unite"], e["au_bilan"]), ("Que dans ERPNext", "Litre", False))
        t = r["totaux"]
        self.assertEqual((t["articles"], t["identiques"], t["qty_bilan"], t["qty_erpnext"]), (4, 1, 17.0, 18.0))
        self.assertEqual(t["en_plus"], {"articles": 1, "qty": 6.0, "valeur": 30.0})
        self.assertEqual(t["en_moins"], {"articles": 2, "qty": 7.0, "valeur": 100.0})

    def test_detail_du_stock_initial_pour_l_export(self):
        fiche = [{"item_code": "A", "qty": 100, "valeur": 10.0, "retire": 40.0}, {"item_code": "B", "qty": 50, "valeur": 8.0},
                 {"item_code": "A", "qty": 5, "valeur": 10.0, "ajout": True}, {"item_code": "N", "qty": 2, "valeur": 75.0, "ajout": True}]
        d = {l["item_code"]: l for l in R.detail_initial(fiche)}
        self.assertEqual((d["A"]["qty_saisie"], d["A"]["valeur_saisie"], d["A"]["total_saisi"], d["A"]["retire"], d["A"]["ajoute"]), (100.0, 10.0, 1000.0, 40.0, 5.0))
        self.assertEqual((d["A"]["qty"], d["B"]["qty"], d["N"]["qty"]), (65.0, 50.0, 2.0))
        self.assertEqual((d["N"]["qty_saisie"], d["N"]["valeur_saisie"], d["N"]["valeur_ajout"], d["N"]["total"]), (0.0, None, 75.0, 150.0))
        # le total retenu est celui de l'inventaire saisi : 1 000 + 400
        self.assertAlmostEqual(sum(l["total"] for l in d.values()), 1400.0, places=2)
        # les lignes saisies portent le reste : (1 400 − 50 − 150) réparti sur 60 × 10 + 50 × 8
        self.assertAlmostEqual(d["B"]["valeur"], 8.0 * 1200 / 1000, places=5)

    def test_detail_du_stock_initial_les_colonnes_se_recoupent(self):
        fiche = [{"item_code": "A", "qty": 100, "valeur": 10.0, "retire": 30.0}, {"item_code": "B", "qty": 10, "valeur": 4.0},
                 {"item_code": "B", "qty": 6, "valeur": 4.0, "ajout": True, "retire": -2.0}]
        for l in R.detail_initial(fiche):
            self.assertAlmostEqual(l["qty_saisie"] - l["retire"] + l["ajoute"], l["qty"], places=6)
        self.assertEqual({l["item_code"]: l["ajoute"] for l in R.detail_initial(fiche)}, {"A": 0.0, "B": 8.0})

    def test_vendu_avant_un_achat_date_de_l_annee_suivante(self):
        avances = {"N": {"qty": 10, "prix": 193.253, "date": "2027-01-02", "piece": "FA-1", "tiers": "VODA"}}
        v = R.valoriser([], [], [{"item_code": "N", "qty": 1, "date": "2026-12-29"}], avances=avances)
        l = v["lignes"][0]
        self.assertEqual((l["qty_finale"], l["qty_avance"], l["qty_decouvert"], l["alertes"]), (-1.0, 1.0, 0.0, ["avance"]))
        self.assertEqual((l["cout_sorties"], l["valeur_finale"], l["cout_moyen"]), (193.253, -193.253, 193.253))
        self.assertEqual((v["totaux"]["negatifs"], v["totaux"]["decouverts"], v["totaux"]["avances"], v["totaux"]["sans_valeur"]), (0, 0, 1, 0))
        # rien ne se perd : initial + achats − coût des ventes − final = 0
        self.assertAlmostEqual(0 + 0 - v["totaux"]["cout_sorties"] - v["totaux"]["valeur_finale"], 0.0, places=3)
        # l'année suivante repart de −1 ; l'achat du 02/01 le couvre, sans coût en double
        report = R.reporter(v["lignes"])
        self.assertEqual(report, [{"item_code": "N", "qty": -1.0, "valeur": 193.253, "avance": True}])
        s = R.valoriser(report, [{"item_code": "N", "qty": 10, "montant": 1932.53, "date": "2027-01-02"}], [])["lignes"][0]
        self.assertEqual((s["qty_finale"], s["valeur_finale"], s["cout_sorties"], s["qty_decouvert"], s["alertes"]), (9.0, 1739.277, 0.0, 0.0, []))

    def test_avance_ne_couvre_que_la_fin_d_annee(self):
        avances = {"N": {"qty": 1, "prix": 50.0}}
        # sans la facture de l'an prochain : négatif ordinaire
        l = R.valoriser([], [], [{"item_code": "N", "qty": 1, "date": "2026-12-29"}])["lignes"][0]
        self.assertEqual((l["alertes"], l["qty_decouvert"], l["valeur_finale"]), (["sans_valeur", "negatif", "decouvert"], 1.0, 0.0))
        # vendu 3, l'achat de l'an prochain n'en couvre qu'un : il en manque encore deux
        l = R.valoriser([], [], [{"item_code": "N", "qty": 3, "date": "2026-12-29"}], avances=avances)["lignes"][0]
        self.assertEqual((l["qty_avance"], l["qty_decouvert"], "negatif" in l["alertes"]), (1.0, 2.0, True))
        # un découvert en cours d'année, couvert par un achat de l'année, n'est pas excusé par l'achat de l'an prochain
        l = R.valoriser([], [{"item_code": "N", "qty": 2, "montant": 80.0, "date": "2026-06-01"}],
                        [{"item_code": "N", "qty": 2, "date": "2026-03-01"}, {"item_code": "N", "qty": 1, "date": "2026-12-29"}], avances=avances)["lignes"][0]
        self.assertEqual((l["qty_finale"], l["qty_avance"], l["qty_decouvert"]), (-1.0, 1.0, 2.0))

    def test_ecart_de_fin_d_annee_vers_erpnext(self):
        initial = [{"item_code": "A", "qty": 10, "valeur": 5.0}, {"item_code": "B", "qty": 4, "valeur": 20.0}]
        ventes = [{"item_code": "A", "qty": 3, "date": "2026-05-01"}]
        sans = R.valoriser(initial, [], ventes)
        cible = {"A": 4.0, "B": 6.0, "C": 2.0, "D": -3.0}            # ERPNext : livré sans facture, trouvé, inconnu, négatif
        ecarts = R.ecarts_vers_cible(sans["lignes"], cible, "2026-12-31")
        self.assertEqual([(e["item_code"], e["qty"], e["sans_cout"]) for e in ecarts], [("A", -3.0, False), ("B", 2.0, False), ("C", 2.0, True)])
        v = R.valoriser(initial, [], ventes, ecarts=ecarts)
        fin = {l["item_code"]: l for l in v["lignes"]}
        self.assertEqual({c: l["qty_finale"] for c, l in fin.items()}, {"A": 4.0, "B": 6.0, "C": 2.0})
        # au coût moyen pondéré, qui ne bouge pas
        self.assertEqual((fin["A"]["cout_moyen"], fin["A"]["valeur_finale"], fin["B"]["cout_moyen"], fin["B"]["valeur_finale"]), (5.0, 20.0, 20.0, 120.0))
        self.assertEqual((v["totaux"]["manquants"], v["totaux"]["trouves"]), (15.0, 40.0))

    def test_ecart_vers_erpnext_laisse_le_vendu_avant_l_achat(self):
        avances = {"N": {"qty": 10, "prix": 100.0}}
        sans = R.valoriser([], [], [{"item_code": "N", "qty": 1, "date": "2026-12-29"}], avances=avances)
        self.assertEqual(R.ecarts_vers_cible(sans["lignes"], {"N": -1.0}), [])
        # déjà identique : rien
        self.assertEqual(R.ecarts_vers_cible([{"item_code": "A", "qty_finale": 5.0, "cout_moyen": 1.0}], {"A": 5.0}), [])

    def test_ecart_valide_pour_quelques_articles_seulement(self):
        sans = R.valoriser([{"item_code": "A", "qty": 10, "valeur": 5.0}, {"item_code": "B", "qty": 4, "valeur": 20.0}], [], [])
        ecarts = R.ecarts_vers_cible(sans["lignes"], {"A": 6.0}, "2026-12-31", seulement={"A": 6.0})
        self.assertEqual([(e["item_code"], e["qty"]) for e in ecarts], [("A", -4.0)])
        # sa décision passe avant « vendu avant l'achat » ; une quantité égale ne donne aucun écart
        avance = [{"item_code": "N", "qty_finale": -1.0, "qty_avance": 1.0, "cout_moyen": 9.0}]
        self.assertEqual(R.ecarts_vers_cible(avance, {"N": 0.0}, None, seulement={"N"})[0]["qty"], 1.0)
        self.assertEqual(R.ecarts_vers_cible(sans["lignes"], {"B": 4.0}, None, seulement={"B"}), [])

    def test_assistant_choisit_d_apres_les_criteres(self):
        from bank_retenue_sync.bilan import assistant as A
        lignes = [
            {"item_code": "C-1", "nom": "Cartouche 10 pouces", "unite": "Pièce", "groupe": "Cartouches", "qty_bilan": 100.0, "qty_erpnext": 40.0, "ecart": 60.0, "cout": 2.0, "valeur": 120.0, "non_facture": 55.0},
            {"item_code": "M-1", "nom": "Membrane 75 GPD", "unite": "Pièce", "groupe": "Membranes", "qty_bilan": 30.0, "qty_erpnext": 10.0, "ecart": 20.0, "cout": 8.0, "valeur": 160.0, "non_facture": 0.0},
            {"item_code": "S-1", "nom": "Sel 25 kg", "unite": "Sac", "groupe": "Sel", "qty_bilan": 5.0, "qty_erpnext": 9.0, "ecart": -4.0, "cout": 15.0, "valeur": -60.0, "non_facture": 0.0},
            {"item_code": "Z-1", "nom": "Identique", "unite": "Pièce", "groupe": "Sel", "qty_bilan": 3.0, "qty_erpnext": 3.0, "ecart": 0.0, "cout": 1.0, "valeur": 0.0, "non_facture": 0.0}]
        base = {"sens": "plus", "articles": [], "groupes": [], "mots": [], "exclure_articles": [], "valeur_min": None, "valeur_max": None,
                "seulement_non_facture": False, "tri": "valeur", "limite": None, "plafond_valeur": None}
        tout = A.choisir(lignes, base, {"mode": "erpnext", "part": None, "quantite": None})
        self.assertEqual([(l["item_code"], l["qty"], l["ecart"], l["valeur"]) for l in tout["lignes"]], [("M-1", 10.0, -20.0, -160.0), ("C-1", 40.0, -60.0, -120.0)])
        self.assertEqual(tout["totaux"], {"articles": 2, "qty": -80.0, "valeur": -280.0, "en_moins": 2, "en_plus": 0})
        # « les cartouches » (mot, sans accent ni majuscule), « ce qui est livré sans facture », un plafond en dinars
        self.assertEqual([l["item_code"] for l in A.choisir(lignes, dict(base, mots=["CARTOUCHE"]), {})["lignes"]], ["C-1"])
        self.assertEqual([l["item_code"] for l in A.choisir(lignes, dict(base, seulement_non_facture=True), {})["lignes"]], ["C-1"])
        self.assertEqual([l["item_code"] for l in A.choisir(lignes, dict(base, plafond_valeur=130.0), {})["lignes"]], ["C-1"])
        self.assertEqual([l["item_code"] for l in A.choisir(lignes, dict(base, groupes=["membranes"]), {})["lignes"]], ["M-1"])
        # la moitié de l'écart, en unités entières ; le bilan en dessous d'ERPNext ; une quantité dite pour un article
        self.assertEqual(A.choisir(lignes, dict(base, articles=["C-1"]), {"mode": "part", "part": 0.5, "quantite": None})["lignes"][0]["qty"], 70.0)
        self.assertEqual([(l["item_code"], l["ecart"]) for l in A.choisir(lignes, dict(base, sens="moins"), {})["lignes"]], [("S-1", 4.0)])
        un = A.choisir(lignes, dict(base, articles=["Z-1", "X-9"]), {"mode": "quantite", "part": None, "quantite": 1})
        self.assertEqual(([(l["item_code"], l["qty"], l["ecart"]) for l in un["lignes"]], un["inconnus"]), ([("Z-1", 1.0, -2.0)], ["X-9"]))
        # le tableau donné au modèle nomme les groupes et les articles en écart, pas les identiques
        t = A.tableau(lignes, 2026, "2026-12-30")
        self.assertIn("C-1 | Cartouche 10 pouces | Cartouches | 100 | 40 | 60 | 120 | 55 | non", t)
        self.assertNotIn("Z-1", t)

    def test_fiche_de_stock_ventes_reunies(self):
        v = R.valoriser([{"item_code": "A", "qty": 10, "valeur": 10.0}], [{"item_code": "A", "qty": 10, "montant": 200.0, "date": "2025-03-01"}],
                        [{"item_code": "A", "qty": 1, "date": "2025-01-05", "piece": "F1"}, {"item_code": "A", "qty": 2, "date": "2025-02-05", "piece": "F2"},
                         {"item_code": "A", "qty": 3, "date": "2025-04-05", "piece": "F3"}, {"item_code": "B", "qty": 1, "date": "2025-04-05"}], suivre="A")
        f = R.resumer_journal(v["journal"])
        self.assertEqual([(l["type"], l.get("date"), l.get("au"), l.get("n"), l["qty"], l["stock"]) for l in f],
                         [("initial", None, None, None, 10.0, 10.0), ("vente", "2025-01-05", "2025-02-05", 2, -3.0, 7.0),
                          ("achat", "2025-03-01", None, None, 10.0, 17.0), ("vente", "2025-04-05", "2025-04-05", 1, -3.0, 14.0)])
        self.assertEqual((f[1]["valeur"], f[1]["prix"], "piece" in f[1]), (-30.0, 10.0, False))
        self.assertEqual(R.valoriser([], [], [])["journal"], [])

    def test_inventaire_qui_etait_une_transformation(self):
        """Avant les reconditionnements : −100 cartouches de chaque, +100 packs dans le même inventaire."""
        recettes = {"PACK": [{"PP": 1.0, "UDF": 1.0}]}
        inv = [{"piece": "INV-1", "date": "2025-05-15", "lignes": [{"item_code": "PP", "qty": -100}, {"item_code": "UDF", "qty": -104},
                                                                   {"item_code": "PACK", "qty": 100}, {"item_code": "Z", "qty": 3}]},
               {"piece": "INV-2", "date": "2025-06-01", "lignes": [{"item_code": "PACK", "qty": -2}, {"item_code": "PP", "qty": 2}, {"item_code": "UDF", "qty": 5}]},
               {"piece": "INV-3", "date": "2025-07-01", "lignes": [{"item_code": "PACK", "qty": 7}]}]
        t = R.transformations_d_inventaire(inv, recettes, {})
        self.assertEqual(t["prouvees"], 2)
        self.assertEqual(t["retire"], {"PACK": 98.0, "PP": -98.0, "UDF": -98.0}, "100 montés le 15/05, 2 démontés le 01/06")
        self.assertEqual([(p["piece"], p["type"], sorted((l["item_code"], l["qty"]) for l in p["lignes"])) for p in t["pieces"]],
                         [("INV-1", R.TYPE_INVENTAIRE, [("PACK", 100.0), ("PP", -100.0), ("UDF", -100.0)]),
                          ("INV-2", R.TYPE_INVENTAIRE, [("PACK", -2.0), ("PP", 2.0), ("UDF", 2.0)])])
        ecarts = R.retirer_des_ecarts([{"item_code": "PACK", "qty": 105, "valeur": 9, "defectueux": 0}, {"item_code": "PP", "qty": -98, "valeur": 0, "defectueux": 0},
                                       {"item_code": "UDF", "qty": -99, "valeur": 0, "defectueux": 0}, {"item_code": "Z", "qty": 3, "valeur": 1, "defectueux": 0}], t["retire"])
        self.assertEqual([(e["item_code"], e["qty"]) for e in ecarts], [("PACK", 7.0), ("UDF", -1.0), ("Z", 3.0)], "le vrai écart qui reste")
        # la valeur des cartouches suit le pack : ni perte ni gain
        v = R.valoriser([{"item_code": "PP", "qty": 200, "valeur": 1}, {"item_code": "UDF", "qty": 200, "valeur": 2}], [], [], t["pieces"], ecarts)
        par = {l["item_code"]: l for l in v["lignes"]}
        # 100 packs montés le 15/05 prennent 100 × (1 + 2) = 3 le pack ; les 2 démontés le 01/06 sortent à ce coût
        # du jour et rendent 6 aux cartouches, moitié-moitié. Rien n'est créé ni perdu.
        self.assertEqual((par["PACK"]["qty_transfo"], par["PACK"]["valeur_transfo"]), (98.0, 294.0))
        self.assertEqual((par["PP"]["qty_transfo"], par["PP"]["valeur_transfo"]), (-98.0, -97.0))
        self.assertEqual(v["totaux"]["valeur_transfo"], 0.0)
        self.assertEqual(par["PACK"]["qty_ecart"], 7.0)
        self.assertAlmostEqual(par["PACK"]["valeur_ecart"], 7 * 3.0, places=3, msg="7 packs vraiment en plus, au coût du pack")
        self.assertEqual(v["totaux"]["manquants"], 1.99, "une seule cartouche UDF vraiment manquante, à son coût du jour (203 ÷ 102)")

    def test_inventaire_probable_il_tranche(self):
        groupes = {"AP-5": "Osmoseurs", "SP-5": "Osmoseurs", "X": "Autre"}
        inv = [{"piece": "INV-1", "date": "2025-10-27", "lignes": [{"item_code": "AP-5", "qty": -12, "montant": -1200}, {"item_code": "SP-5", "qty": 14, "montant": 1100}]},
               {"piece": "INV-2", "date": "2025-10-28", "lignes": [{"item_code": "AP-5", "qty": -1}, {"item_code": "X", "qty": 1}]},        # deux groupes
               {"piece": "INV-3", "date": "2025-10-29", "lignes": [{"item_code": "AP-5", "qty": -1}, {"item_code": "SP-5", "qty": -1}]}]   # rien ne monte
        t = R.transformations_d_inventaire(inv, {}, groupes)
        self.assertEqual(([x["piece"] for x in t["probables"]], t["pieces"], t["retire"]), (["INV-1"], [], {}), "sans son avis, cela reste un écart")
        t = R.transformations_d_inventaire(inv, {}, groupes, {"INV-1": "transformation"})
        self.assertEqual((t["retire"], [x["piece"] for x in t["confirmes"]], t["probables"]), ({"AP-5": -12.0, "SP-5": 14.0}, ["INV-1"], []))
        v = R.valoriser([{"item_code": "AP-5", "qty": 20, "valeur": 100}], [], [], t["pieces"], [])
        par = {l["item_code"]: l for l in v["lignes"]}
        self.assertEqual((par["SP-5"]["qty_transfo"], par["SP-5"]["valeur_transfo"], par["AP-5"]["valeur_transfo"]), (14.0, 1200.0, -1200.0))
        t = R.transformations_d_inventaire(inv, {}, groupes, {"INV-1": "ecart"})
        self.assertEqual((t["retire"], [x["piece"] for x in t["refuses"]], t["probables"], t["pieces"]), ({}, ["INV-1"], [], []))

    def test_ecarts_non_comptes_sortent_au_cout_moyen_hors_resultat(self):
        """Sa règle : un inventaire ne change pas le coût moyen pondéré, ce qui sort ou entre le fait à ce coût. Son
        choix « ne pas compter les écarts » ne touche que le résultat (`ecarts_hors_resultat`)."""
        initial = [{"item_code": "A", "qty": 10, "valeur": 100}, {"item_code": "B", "qty": 4, "valeur": 50},
                   {"item_code": "C", "qty": 5, "valeur": 20}]
        ecarts = [{"item_code": "A", "qty": -4, "valeur": 100}, {"item_code": "B", "qty": -4, "valeur": 50},
                  {"item_code": "C", "qty": 5, "valeur": 20}, {"item_code": "N", "qty": 2, "valeur": 70}]
        v = R.valoriser(initial, [], [{"item_code": "A", "qty": 3}, {"item_code": "C", "qty": 10}, {"item_code": "N", "qty": 1}],
                        ecarts=ecarts, ecarts_comptes=False)
        par = {l["item_code"]: l for l in v["lignes"]}
        t = v["totaux"]
        self.assertEqual((par["A"]["qty_finale"], par["A"]["valeur_ecart"], par["A"]["cout_moyen"]), (3.0, -400.0, 100.0),
                         "les 4 manquants sortent à 100, le coût moyen reste 100")
        self.assertEqual((par["A"]["cout_sorties"], par["A"]["valeur_finale"]), (300.0, 300.0))
        self.assertEqual((par["B"]["qty_finale"], par["B"]["valeur_ecart"]), (0.0, -200.0))
        self.assertEqual((par["C"]["qty_finale"], par["C"]["cout_moyen"], par["C"]["valeur_ecart"], par["C"]["cout_sorties"]),
                         (0.0, 20.0, 100.0, 200.0), "les 5 trouvés entrent à 20, le coût moyen reste 20")
        # N n'a aucun coût à préserver : non compté, il entre sans valeur
        self.assertEqual((par["N"]["qty_finale"], par["N"]["valeur_finale"], par["N"]["alertes"]), (1.0, 0.0, ["a_verifier"]))
        self.assertEqual((t["manquants"], t["trouves"], t["negatifs"], t["sans_valeur"]), (600.0, 100.0, 0, 0))
        self.assertEqual((t["manquants_gardes"], t["articles_manquants_gardes"], t["articles_perdus"]), (600.0, 2, 0))
        self.assertEqual((t["trouves_non_comptes"], t["articles_non_comptes"]), (240.0, 2))
        self.assertEqual(t["ecarts_hors_resultat"], 100.0 - 600.0, "C entré pour 100, A et B sortis pour 600 : rien de cela au résultat")
        self.assertEqual(v["perdus"], [])
        self.assertAlmostEqual(t["valeur_initiale"] + t["valeur_ecart"] - t["cout_sorties"] - t["valeur_finale"], 0.0, places=2)
        # écarts comptés : mêmes valeurs dans le stock, et tout va au résultat (perte et gain)
        d = R.valoriser(initial, [], [], ecarts=ecarts)["totaux"]
        self.assertEqual((d["manquants"], d["trouves"], d["manquants_gardes"], d["ecarts_hors_resultat"]), (600.0, 240.0, 0, 0.0))

    def test_ecarts_non_comptes_ce_qui_est_explique_compte(self):
        """Une transformation déclarée et une valeur fixée restent comptées quand les écarts ne le sont plus."""
        v = R.valoriser([{"item_code": "BIDON", "qty": 2, "valeur": 250}], [], [],
                        ecarts=[{"item_code": "BIDON", "qty": -1, "valeur": 250}, {"item_code": "LITRE", "qty": 25, "valeur": 9},
                                {"item_code": "F", "qty": 1, "valeur": 0}],
                        correspondances=[{"de": "BIDON", "qty_de": 1, "vers": "LITRE", "qty_vers": 25}], valeurs={"F": 300},
                        ecarts_comptes=False)
        par = {l["item_code"]: l for l in v["lignes"]}
        self.assertEqual((par["LITRE"]["valeur_transfo"], par["BIDON"]["valeur_transfo"]), (250.0, -250.0))
        self.assertEqual((v["totaux"]["trouves"], v["totaux"]["manquants"], v["totaux"]["articles_non_comptes"]), (300.0, 0.0, 0))

    def test_inventaire_presque_une_transformation(self):
        """Écarts non comptés : un petit inventaire qui y ressemble est une transformation tant qu'il n'a pas dit non."""
        inv = [{"piece": "INV-1", "date": "2025-10-27", "lignes": [{"item_code": "AP-5", "qty": -12, "montant": -600},
                                                                 {"item_code": "SP-5", "qty": 14, "montant": 700}]}]
        groupes = {"AP-5": "Pompes", "SP-5": "Pompes"}
        t = R.transformations_d_inventaire(inv, {}, groupes, presque=True)
        self.assertEqual(([p["source"] for p in t["pieces"]], t["retire"]), (["presque"], {"AP-5": -12.0, "SP-5": 14.0}))
        self.assertEqual([(x["piece"], x.get("appliquee")) for x in t["probables"]], [("INV-1", True)], "toujours proposé")
        t = R.transformations_d_inventaire(inv, {}, groupes, {"INV-1": "ecart"}, presque=True)
        self.assertEqual((t["pieces"], t["retire"], len(t["refuses"])), ([], {}, 1), "« vrai écart » : il a tranché")
        t = R.transformations_d_inventaire(inv, {}, groupes, {"INV-1": "transformation"}, presque=True)
        self.assertEqual(([p["source"] for p in t["pieces"]], len(t["confirmes"]), t["probables"]), (["confirme"], 1, []))

    def test_grand_inventaire_jamais_devine(self):
        g = dict.fromkeys("ABCDE", "G")
        inv = [{"piece": "INV", "date": "2026-10-28", "lignes": [{"item_code": c, "qty": q} for c, q in zip("ABCDE", (-1, 2, -3, 4, -5))]}]
        t = R.transformations_d_inventaire(inv, {}, g)
        self.assertEqual((t["probables"], t["pieces"]), ([], []))

    def test_ajouts_absorbes_le_total_du_stock_initial_ne_change_pas(self):
        """Son choix du 29/12 : les articles ajoutés pour les négatifs restent, les autres baissent pour les absorber."""
        saisi = [{"item_code": "A", "qty": 10, "valeur": 60}, {"item_code": "B", "qty": 4, "valeur": 100}]
        ajouts = [{"item_code": "A", "qty": 2, "valeur": 50, "ajout": True}, {"item_code": "C", "qty": 1, "valeur": 0, "ajout": True}]
        lignes, info = R.absorber_ajouts(saisi + ajouts)
        self.assertEqual({k: info[k] for k in ("taux", "coefficient", "saisi", "ajouts", "retire_articles")},
                         {"taux": 0.1, "coefficient": 0.9, "saisi": 1000.0, "ajouts": 100.0, "retire_articles": 0})
        self.assertAlmostEqual(sum(l["qty"] * l["valeur"] for l in lignes), 1000.0, places=6)
        par = {(l["item_code"], bool(l.get("ajout"))): l for l in lignes}
        self.assertAlmostEqual(par[("A", False)]["valeur"], 54.0)
        self.assertAlmostEqual(par[("B", False)]["valeur"], 90.0)
        self.assertEqual((par[("A", False)]["valeur_saisie"], par[("A", True)]["valeur"], par[("A", True)]["qty"]), (60, 50, 2))
        v = R.valoriser(lignes, [], [])
        self.assertEqual(v["totaux"]["valeur_initiale"], 1000.0)
        self.assertEqual([l["qty_initiale"] for l in v["lignes"]], [12.0, 4.0, 1.0], "les quantités, elles, sont bien ajoutées")

    def test_sans_ajout_rien_ne_bouge(self):
        saisi = [{"item_code": "A", "qty": 10, "valeur": 60}]
        lignes, info = R.absorber_ajouts(saisi)
        self.assertIs(lignes, saisi)
        self.assertEqual(info["taux"], 0.0)

    def test_stock_initial_rapproche_meme_valeur(self):
        """Son choix : ôter du stock initial ce que le bilan garde en trop face à ERPNext, sans changer le total."""
        saisi = [{"item_code": "A", "qty": 100, "valeur": 10}, {"item_code": "B", "qty": 50, "valeur": 20},
                 {"item_code": "C", "qty": 10, "valeur": 5}, {"item_code": "D", "qty": 4, "valeur": 25}]
        finales = [{"A": 80, "B": 10, "C": 10, "D": 4, "N": 30}, {"A": 70, "B": 40, "C": 2, "D": 4, "N": 30}]
        r = R.rapprocher_initial(saisi, finales, {"A": 10, "B": 5, "C": 6, "D": 4, "N": 0})
        self.assertEqual(r, {"A": 60.0, "B": 10.0, "C": -4.0},
                         "A : tout le surplus ; B : borné par la fin de la 1re année ; C : il en manque, on ajoute ; N : absent du stock initial")
        pose = R.poser_retraits(saisi, r)
        self.assertEqual([(l["qty"], l.get("retire")) for l in pose], [(100, 60.0), (50, 10.0), (10, -4.0), (4, None)])
        lignes, info = R.absorber_ajouts(pose)
        self.assertAlmostEqual(sum(l["qty"] * l["valeur"] for l in lignes), 2150.0, places=6, msg="le total saisi ne change pas")
        self.assertEqual([(l["item_code"], l["qty"], l.get("qty_saisie")) for l in lignes],
                         [("A", 40.0, 100), ("B", 40.0, 50), ("C", 14.0, 10), ("D", 4, None)])
        self.assertEqual((info["retire_qty"], info["retire_valeur"], info["retire_articles"], info["saisi"]), (66.0, 780.0, 3, 2150.0))
        self.assertAlmostEqual(info["coefficient"], 2150 / 1370, places=5)
        self.assertTrue(all("retire" not in l for l in lignes))
        # défaire : les quantités saisies n'ont jamais bougé
        self.assertEqual(R.poser_retraits(pose, {}), saisi)
        self.assertEqual(R.absorber_ajouts(saisi), (saisi, {"taux": 0.0, "coefficient": 1.0, "saisi": 2150.0, "ajouts": 0.0,
                                                            "retire_qty": 0.0, "retire_valeur": 0.0, "retire_articles": 0}))

    def test_rapprochement_dose(self):
        """Viser un stock final : une part seulement des retraits, en unités entières quand le retrait l'est."""
        plein = {"A": 60.0, "B": 10.0, "C": -4.0, "M": 12.5, "P": 1.0}
        self.assertEqual(R.doser(plein, 1), plein)
        self.assertEqual(R.doser(plein, 0), {})
        d = R.doser(plein, 0.84)
        self.assertEqual(d["M"], 10.5, "une quantité à virgule suit la part")
        self.assertTrue(all(d[c] == int(d[c]) and abs(d[c] - plein[c] * 0.84) < 1 for c in "ABC"), d)
        gros = {"X%d" % i: 3.0 for i in range(600)}
        sommes = [sum(R.doser(gros, p / 100).values()) for p in range(0, 101)]
        self.assertEqual(sommes, sorted(sommes), "plus la part monte, plus on retire")
        self.assertLess(max(y - x for x, y in zip(sommes, sommes[1:])), 60, "sans à-coup : 600 articles de 3 ne basculent pas ensemble")
        self.assertLess(abs(sommes[84] - 1800 * 0.84), 40)
        self.assertEqual(R.doser(plein, 7), plein, "jamais plus que tout le rapprochement")

    def test_stock_initial_rapproche_article_vide(self):
        """Un article entièrement retiré quitte la liste ; ajouts et retraits tiennent ensemble dans le même total."""
        lignes, info = R.absorber_ajouts([{"item_code": "A", "qty": 10, "valeur": 10, "retire": 10.0},
                                          {"item_code": "B", "qty": 10, "valeur": 10}, {"item_code": "X", "qty": 2, "valeur": 10, "ajout": True}])
        self.assertEqual([(l["item_code"], l["qty"], round(l["valeur"], 6)) for l in lignes], [("B", 10, 18.0), ("X", 2, 10)])
        self.assertEqual((info["saisi"], info["ajouts"], info["coefficient"]), (200.0, 20.0, 1.8))

    def test_ajouts_plus_gros_que_l_inventaire(self):
        lignes, info = R.absorber_ajouts([{"item_code": "A", "qty": 1, "valeur": 10}, {"item_code": "B", "qty": 1, "valeur": 30, "ajout": True}])
        self.assertEqual((info["taux"], lignes[0]["valeur"]), (1.0, 0.0))

    def test_trouves_non_expliques_hors_resultat(self):
        """Son choix « ne compter que ce qui est expliqué » : le trouvé entre au coût moyen de l'article, qui ne bouge
        pas, mais son gain n'est pas compté au résultat. Un article sans aucun coût entre sans valeur."""
        v = R.valoriser([{"item_code": "A", "qty": 10, "valeur": 20}], [], [{"item_code": "A", "qty": 5}],
                        ecarts=[{"item_code": "A", "qty": 10, "valeur": 0}, {"item_code": "M", "qty": 1, "valeur": 900},
                                {"item_code": "F", "qty": 2, "valeur": 50}],
                        valeurs={"F": 300}, gains=False)
        par = {l["item_code"]: l for l in v["lignes"]}
        self.assertEqual((par["A"]["qty_ecart"], par["A"]["valeur_ecart"], par["A"]["cout_moyen"]), (10.0, 200.0, 20.0))
        self.assertEqual((par["A"]["cout_sorties"], par["A"]["valeur_finale"]), (100.0, 300.0))
        self.assertEqual((par["M"]["qty_finale"], par["M"]["valeur_finale"], par["M"]["alertes"]), (1.0, 0.0, ["a_verifier"]))
        self.assertEqual(par["F"]["valeur_ecart"], 600.0, "une valeur qu'il a fixée est une explication : elle compte")
        t = v["totaux"]
        self.assertEqual((t["trouves"], t["trouves_non_comptes"], t["articles_non_comptes"], t["trouves_sans_cout"]), (800.0, 1100.0, 2, 0.0))
        self.assertEqual(t["ecarts_hors_resultat"], 200.0, "les 10 de A, entrés au coût moyen ; M n'est pas entré en valeur")
        self.assertEqual([(x["item_code"], x["entre"]) for x in v["non_comptes"]], [("A", True), ("M", False)])
        self.assertEqual((t["negatifs"], t["sans_valeur"]), (0, 0))

    def test_correspondance_compte_meme_si_les_gains_ne_comptent_pas(self):
        v = R.valoriser([{"item_code": "BIDON", "qty": 2, "valeur": 250}], [], [],
                        ecarts=[{"item_code": "BIDON", "qty": -1, "valeur": 0}, {"item_code": "LITRE", "qty": 30, "valeur": 35}],
                        correspondances=[{"de": "BIDON", "qty_de": 1, "vers": "LITRE", "qty_vers": 25}], gains=False)
        par = {l["item_code"]: l for l in v["lignes"]}
        self.assertEqual((par["LITRE"]["qty_transfo"], par["LITRE"]["valeur_transfo"]), (25.0, 250.0))
        self.assertEqual((par["LITRE"]["qty_ecart"], par["LITRE"]["valeur_ecart"], par["LITRE"]["cout_moyen"]), (5.0, 50.0, 10.0),
                         "les 5 litres de trop entrent au coût moyen venu du bidon, qui ne bouge pas")
        self.assertEqual(par["LITRE"]["valeur_finale"], 300.0)
        self.assertEqual((v["totaux"]["trouves_non_comptes"], v["totaux"]["ecarts_hors_resultat"]), (50.0, 50.0), "mais pas dans le résultat")

    def test_valeur_estimee_d_apres_le_prix_de_vente(self):
        """Un article sans coût : prix de vente HT × la part du coût dans le prix, de son groupe s'il compte assez d'articles."""
        lignes = [{"item_code": c, "cout_moyen": cout, "qty_sortie": q, "alertes": al}
                  for c, cout, q, al in (("G1", 40, 10, []), ("G2", 50, 10, []), ("G3", 30, 20, []), ("X1", 10, 100, []),
                                         ("X2", 500, 1, ["a_verifier"]), ("X3", None, 5, []), ("X4", 20, 0, []))]
        prix = {"G1": 100, "G2": 100, "G3": 100, "X1": 100, "X2": 100, "X3": 100, "X4": 100, "M1": 1000, "M2": 2000, "M3": 0}
        groupes = {"G1": "Filtres", "G2": "Filtres", "G3": "Filtres", "X1": "Raccords", "M1": "Filtres", "M2": "Machines"}
        t = R.taux_de_cout(lignes, prix, groupes)
        self.assertEqual(t["groupes"], {"Filtres": 0.375}, "(400 + 500 + 600) / 4 000 ; un groupe d'un seul article ne dit rien")
        self.assertEqual((t["ensemble"], t["articles"]), (0.1786, 4), "(1 500 + 1 000) / 14 000 ; ni l'article à vérifier, ni le sans coût, ni l'invendu")
        e = R.estimer_valeurs(["M1", "M2", "M3", "M4"], lignes, prix, groupes)
        self.assertEqual((e["M1"]["valeur"], e["M1"]["base"]), (375.0, "groupe"))
        self.assertEqual((e["M2"]["valeur"], e["M2"]["base"]), (357.2, "ensemble"))
        self.assertEqual(sorted(e), ["M1", "M2"], "sans prix de vente, pas d'estimation : l'article garde la valeur d'ERPNext")

    def test_taux_de_cout_plafonne_au_prix_de_vente(self):
        lignes = [{"item_code": c, "cout_moyen": 150, "qty_sortie": 1, "alertes": []} for c in ("A", "B", "C")]
        t = R.taux_de_cout(lignes, {"A": 100, "B": 100, "C": 100}, {"A": "G", "B": "G", "C": "G"})
        self.assertEqual((t["ensemble"], t["groupes"]["G"]), (1.0, 1.0))

    def test_trouve_apres_tout_transforme_garde_son_cout_d_avant(self):
        v = R.valoriser([{"item_code": "A", "qty": 3, "valeur": 10.0}], [], [],
                        [{"lignes": [{"item_code": "A", "qty": -3}, {"item_code": "B", "qty": 1}]}],
                        ecarts=[{"item_code": "A", "qty": 2, "valeur": 77.0}])
        par = {l["item_code"]: l for l in v["lignes"]}
        self.assertEqual((par["A"]["valeur_ecart"], par["A"]["valeur_finale"], par["A"]["alertes"]), (20.0, 20.0, []))

    def test_correspondance_declaree_la_valeur_suit(self):
        # il manque 1 bidon (250 DT), 25 litres sont en plus : « 1 bidon → 25 litres » → 10 DT le litre, ni perte ni gain
        initial = [{"item_code": "BIDON", "qty": 2, "valeur": 250.0}]
        ecarts = [{"item_code": "BIDON", "qty": -1}, {"item_code": "LITRE", "qty": 25, "valeur": 35.0}]
        corr = [{"de": "BIDON", "qty_de": 1, "vers": "LITRE", "qty_vers": 25}]
        v = R.valoriser(initial, [], [{"item_code": "LITRE", "qty": 10}], ecarts=ecarts, correspondances=corr)
        par = {l["item_code"]: l for l in v["lignes"]}
        t = v["totaux"]
        self.assertAlmostEqual(par["LITRE"]["cout_moyen"], 10.0)
        self.assertEqual((par["LITRE"]["qty_transfo"], par["LITRE"]["qty_ecart"], par["BIDON"]["qty_transfo"], par["BIDON"]["qty_ecart"]), (25.0, 0.0, -1.0, 0.0))
        self.assertEqual((t["manquants"], t["trouves"], v["sans_cout"]), (0.0, 0.0, []))
        self.assertEqual(v["correspondances"], [{"de": "BIDON", "vers": "LITRE", "qty_de": 1.0, "qty_vers": 25.0, "valeur": 250.0}])
        self.assertAlmostEqual(t["valeur_finale"], 400.0)       # 500 − 100 de coût des ventes : rien de créé
        # sans la déclaration : perte de 250 et gain à la valeur d'ERPNext, à vérifier
        v = R.valoriser(initial, [], [], ecarts=ecarts)
        self.assertEqual((v["totaux"]["manquants"], v["totaux"]["trouves"], len(v["sans_cout"])), (250.0, 875.0, 1))

    def test_correspondance_limitee_a_ce_que_l_inventaire_montre(self):
        # 2 bidons manquent, 52 litres en plus : 2 bidons font 50 litres, les 2 litres de trop sont un gain au coût du litre
        v = R.valoriser([{"item_code": "BIDON", "qty": 3, "valeur": 250.0}], [], [],
                        ecarts=[{"item_code": "BIDON", "qty": -2}, {"item_code": "LITRE", "qty": 52, "valeur": 35.0}],
                        correspondances=[{"de": "BIDON", "qty_de": 1, "vers": "LITRE", "qty_vers": 25}])
        par = {l["item_code"]: l for l in v["lignes"]}
        self.assertEqual((par["LITRE"]["qty_transfo"], par["LITRE"]["qty_ecart"], par["LITRE"]["cout_moyen"]), (50.0, 2.0, 10.0))
        self.assertEqual((v["totaux"]["manquants"], v["totaux"]["trouves"], v["sans_cout"]), (0.0, 20.0, []))
        # rien ne manque du côté du bidon : la correspondance ne s'applique pas, elle n'invente pas de transformation
        v = R.valoriser([{"item_code": "BIDON", "qty": 3, "valeur": 250.0}], [], [], ecarts=[{"item_code": "LITRE", "qty": 5, "valeur": 35.0}],
                        correspondances=[{"de": "BIDON", "qty_de": 1, "vers": "LITRE", "qty_vers": 25}])
        self.assertEqual((v["correspondances"], len(v["sans_cout"])), ([], 1))

    def test_article_ramene_a_zero_reste_visible(self):
        lignes = [{"item_code": "A", "qty_finale": 0.0, "cout_moyen": 10.0}, {"item_code": "B", "qty_finale": 0.0, "cout_moyen": 5.0},
                  {"item_code": "C", "qty_finale": 3.0, "cout_moyen": 2.0}]
        r = R.comparer_quantites(lignes, {"C": 3.0}, garder={"A"})
        # A, validé à zéro, est listé ; B, à zéro des deux côtés, ne l'est pas ; les totaux ne comptent que C
        self.assertEqual(sorted(l["item_code"] for l in r["lignes"]), ["A", "C"])
        self.assertEqual((r["totaux"]["articles"], r["totaux"]["identiques"]), (1, 1))

    def test_assistant_tient_la_limite_de_l_ecart(self):
        from bank_retenue_sync.bilan import assistant as A
        # le net sort de la limite par le bas : on renonce aux manquants les plus chers à l'unité, juste ce qu'il faut
        reels = {"OSMO": {"ecart": -10.0, "valeur": -2000.0}, "CART": {"ecart": -100.0, "valeur": -500.0},
                 "POMPE": {"ecart": 20.0, "valeur": 400.0}}
        a = A.ajuster(reels, -2100.0, 1500.0)
        self.assertEqual(a, {"laisser": {"OSMO": 3.0}, "manque": 0.0})
        # seuls les articles qu'il a désignés peuvent garder un écart, dans la limite qu'il a dite
        a = A.ajuster(reels, -2100.0, 1500.0, {"OSMO": 2.0, "CART": None, "POMPE": None})
        self.assertEqual(a, {"laisser": {"OSMO": 2.0}, "manque": 200.0})
        a = A.ajuster(reels, -2100.0, 1500.0, {"OSMO": 2.0}, {"OSMO": 2.0})
        self.assertEqual(a, {"laisser": {}, "manque": 600.0})
        # trop haut : ce sont les trouvés qu'on réduit ; dans la limite : rien à faire
        self.assertEqual(A.ajuster(reels, 350.0, 100.0)["laisser"], {"POMPE": 13.0})
        self.assertEqual(A.ajuster(reels, -900.0, 1000.0), {"laisser": {}, "manque": 0.0})
        # une quantité au poids n'est pas arrondie à l'unité
        self.assertEqual(A.ajuster({"SEL": {"ecart": -10.5, "valeur": -105.0}}, -105.0, 80.0)["laisser"], {"SEL": 2.5})

    def test_assistant_unites_laissees(self):
        from bank_retenue_sync.bilan import assistant as A
        l = {"item_code": "AP-M", "nom": "Osmoseur domestique", "groupe": "RO domestique avec pompe"}
        regles = [{"articles": [], "groupes": ["RO domestique avec pompe"], "mots": [], "unites": 7},
                  {"articles": ["AP-M"], "groupes": [], "mots": [], "unites": 3}, {"articles": [], "groupes": [], "mots": ["pompe booster"], "unites": 50}]
        self.assertEqual(A.marge(l, regles), 7.0)
        self.assertIsNone(A.marge({"item_code": "C-10", "nom": "Cartouche", "groupe": "Cartouches"}, regles))
        self.assertIsNone(A.marge(l, []))
        lignes = [{"item_code": "AP-M", "nom": "Osmoseur", "groupe": "RO domestique avec pompe", "qty_bilan": 719.0, "qty_erpnext": 672.0, "ecart": 47.0, "cout": 65.0, "valeur": 3055.0},
                  {"item_code": "AP-P", "nom": "Osmoseur", "groupe": "RO domestique avec pompe", "qty_bilan": 286.0, "qty_erpnext": 280.0, "ecart": 6.0, "cout": 72.0, "valeur": 432.0},
                  {"item_code": "PO-75", "nom": "Pompe", "groupe": "Pompes", "qty_bilan": 0.0, "qty_erpnext": 101.0, "ecart": -101.0, "cout": 21.0, "valeur": -2121.0}]
        p = A.choisir(lignes, {"sens": "tous"}, {"mode": "erpnext"}, regles[:1])
        # AP-M garde 7 unités d'écart ; AP-P, à 6 d'écart, n'est pas touché ; la pompe, hors règle, va à ERPNext
        self.assertEqual({x["item_code"]: x["qty"] for x in p["lignes"]}, {"AP-M": 679.0, "PO-75": 101.0})

    def test_assistant_propose_d_apres_le_calcul_du_bilan(self):
        from bank_retenue_sync.bilan import assistant as A
        lignes = [{"item_code": "OSMO", "nom": "Osmoseur", "groupe": "Osmoseurs", "qty_bilan": 20.0, "qty_erpnext": 10.0, "ecart": 10.0, "cout": 200.0, "valeur": 2000.0},
                  {"item_code": "CART", "nom": "Cartouche", "groupe": "Cartouches", "qty_bilan": 300.0, "qty_erpnext": 200.0, "ecart": 100.0, "cout": 5.0, "valeur": 500.0},
                  {"item_code": "POMPE", "nom": "Pompe", "groupe": "Pompes", "qty_bilan": 0.0, "qty_erpnext": 20.0, "ecart": -20.0, "cout": 20.0, "valeur": -400.0}]
        couts, bilan, appels = {"OSMO": 200.0, "CART": 5.0, "POMPE": 20.0}, {"OSMO": 20.0, "CART": 300.0, "POMPE": 0.0}, []

        def essayer(cibles):
            """Le bilan : la cartouche est facturée l'année suivante, il en garde 250 au lieu de 200."""
            appels.append(dict(cibles))
            retenu = {c: (max(q, 250.0) if c == "CART" else q) for c, q in cibles.items()}
            ls = {c: {"avant": bilan[c], "qty": q, "ecart": q - bilan[c], "valeur": (q - bilan[c]) * couts[c]} for c, q in retenu.items()}
            manquants = -sum(x["valeur"] for x in ls.values() if x["valeur"] < 0)
            trouves = sum(x["valeur"] for x in ls.values() if x["valeur"] > 0)
            return {"lignes": ls, "releves": {c: q for c, q in retenu.items() if q != cibles[c]},
                    "inventaire": {"manquants": manquants, "trouves": trouves, "net": trouves - manquants, "articles": len(ls)},
                    "erpnext": {"identiques": 0}, "stock_final": 0.0}

        tout, regle = {"sens": "tous"}, [{"articles": [], "groupes": ["Osmoseurs"], "mots": [], "unites": 7}]
        # sans limite : les quantités d'ERPNext, la valeur est celle du bilan (relèvement compris), pas celle du tableau
        p = A.proposer(lignes, tout, {"mode": "erpnext"}, None, None, essayer)
        self.assertEqual((p["essai"]["net"], p["essai"]["releves"], p["essai"]["tenue"], len(appels)), (-1850.0, 1, True, 1))
        self.assertEqual({x["item_code"]: (x["qty"], x["ecart"], x["releve"]) for x in p["lignes"]},
                         {"OSMO": (10.0, -10.0, False), "CART": (250.0, -50.0, True), "POMPE": (20.0, 20.0, False)})
        # limite ± 1 000 : il faut laisser 850 DT de manquants — 5 osmoseurs (le plus cher à l'unité)
        p = A.proposer(lignes, tout, {"mode": "erpnext"}, regle, 1000, essayer)
        self.assertEqual((p["essai"]["net"], p["essai"]["tenue"], p["essai"]["laisses"]), (-850.0, True, {"articles": 1, "qty": 5.0}))
        self.assertEqual(next(x for x in p["lignes"] if x["item_code"] == "OSMO")["qty"], 15.0)
        # limite ± 200 avec 7 osmoseurs au plus : elle ne peut pas être tenue, et la proposition le dit
        p = A.proposer(lignes, tout, {"mode": "erpnext"}, regle, 200, essayer)
        self.assertEqual((p["essai"]["net"], p["essai"]["tenue"], p["essai"]["manque"]), (-450.0, False, 250.0))
        # sans limite, la règle s'applique telle quelle : 7 unités laissées sur l'osmoseur
        p = A.proposer(lignes, tout, {"mode": "erpnext"}, regle, None, essayer)
        self.assertEqual(next(x for x in p["lignes"] if x["item_code"] == "OSMO")["qty"], 17.0)

    def test_combler_les_negatifs(self):
        initial = [{"item_code": "A", "qty": 2, "valeur": 10.0}]
        sorties = [{"item_code": "A", "qty": 5}, {"item_code": "B", "qty": 4}]
        v = R.valoriser(initial, [], sorties)
        ajouts = {}
        self.assertEqual(R.combler(ajouts, v["lignes"], lambda code: 7.0), 2)
        # A garde son coût moyen ; B, sans coût, prend la valeur d'ERPNext
        self.assertEqual(ajouts["A"], {"item_code": "A", "qty": 3.0, "valeur": 10.0, "ajout": True})
        self.assertEqual(ajouts["B"], {"item_code": "B", "qty": 4.0, "valeur": 7.0, "ajout": True})
        v = R.valoriser(initial + list(ajouts.values()), [], sorties)
        self.assertEqual((v["totaux"]["negatifs"], v["totaux"]["sans_valeur"]), (0, 0))
        self.assertAlmostEqual(v["totaux"]["cout_sorties"], 78.0)
        self.assertAlmostEqual(v["totaux"]["valeur_finale"], 0.0)
        # rien ne manque : rien n'est ajouté ; un second manque s'ajoute au premier, valeur moyenne
        self.assertEqual(R.combler(ajouts, v["lignes"], lambda code: 7.0), 0)
        R.combler(ajouts, [{"item_code": "B", "qty_finale": -4.0, "cout_moyen": None}], lambda code: 9.0)
        self.assertEqual((ajouts["B"]["qty"], ajouts["B"]["valeur"]), (8.0, 8.0))


if __name__ == "__main__":
    unittest.main()
