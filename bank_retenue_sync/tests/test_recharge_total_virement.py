"""Recharges Total et identification bancaire : règles pures (appariement, mots d'une dépense, écritures)."""
from __future__ import annotations

import unittest
from datetime import date

from bank_retenue_sync.carburant import virement as V

ZITOUNA, BIAT = "STE430127B - Zitouna - A&S", "BIAT - A&S"
BANQUES = [ZITOUNA, BIAT]


def recharge(demande="991233", carte="700000000000000201", montant=300.0, date_demande="2026-12-12 09:58:00",
             mode="Virement", etat_demande="Rechargée", total=600.0):
    return {"demande": demande, "carte": carte, "date_demande": date_demande, "mode": mode, "montant": montant,
            "etat": etat_demande, "etat_demande": etat_demande, "total_demande": total}


def mouvement(cle="m1", debit=600.0, jour="2026-12-14", banque="Zitouna", reference="FT26348CD91L", document=None):
    return {"cle": cle, "banque": banque, "date": jour, "debit": debit, "reference": reference,
            "operation": "VIR TN AUTRE BQ", "document_type": "Journal Entry" if document else None, "document_name": document}


def piece(nom="ACC-JV-2026-01196", montant=600.0, charge="Frais de Déplacement - A&S", banque=ZITOUNA,
          remark="Recharge de cartes carburant TotalEnergies — TotalEnergies\nType : Dépense avec facture",
          cheque_no="Dépense caisse — Recharge de cartes carburant TotalEnergies — TotalEnergies"):
    return {"name": nom, "cheque_no": cheque_no, "remark": remark, "lignes": [
        {"account": banque, "debit": 0, "credit": montant, "cost_center": None},
        {"account": charge, "debit": montant, "credit": 0, "cost_center": "Principal - A&S"}]}


class TestDemandes(unittest.TestCase):
    def test_une_ligne_par_demande_au_total_paye(self):
        d = V.demandes_par_virement([recharge(), recharge(carte="700000000000000300")])
        self.assertEqual(len(d), 1)
        self.assertEqual((d[0]["demande"], d[0]["total"], d[0]["date"]), ("991233", 600.0, date(2026, 12, 12)))
        self.assertEqual(len(d[0]["cartes"]), 2)

    def test_sans_total_du_portail_la_somme_des_cartes(self):
        d = V.demandes_par_virement([recharge(total=0), recharge(carte="x", montant=250.5, total=0)])
        self.assertEqual(d[0]["total"], 550.5)

    def test_ni_la_carte_bancaire_ni_une_demande_refusee(self):
        self.assertEqual(V.demandes_par_virement([recharge(mode="Carte Bancaire")]), [])
        for etat in ("Refusée", "Annulée", "Doublon", "Erreur paiement"):
            self.assertEqual(V.demandes_par_virement([recharge(etat_demande=etat)]), [], etat)
        self.assertEqual(len(V.demandes_par_virement([recharge(etat_demande="Déposée")])), 1)
        self.assertEqual(V.demandes_par_virement([recharge(date_demande=None)]), [])


class TestAppariement(unittest.TestCase):
    def setUp(self):
        self.demandes = V.demandes_par_virement([recharge(), recharge(carte="700000000000000300")])

    def test_le_virement_du_12_date_du_14_par_la_banque(self):
        a = V.apparier(self.demandes, [mouvement(), mouvement("m2", 1667.0, "2026-12-15", "BIAT")])
        self.assertEqual((a[0]["statut"], a[0]["mouvement"]["cle"]), ("apparie", "m1"))

    def test_la_biat_comme_zitouna(self):
        a = V.apparier(self.demandes, [mouvement(banque="BIAT", reference="FT26349000409028\\TN1", jour="2026-12-11")])
        self.assertEqual(a[0]["statut"], "apparie")

    def test_montant_au_millime_et_fenetre_de_dates(self):
        self.assertEqual(V.apparier(self.demandes, [mouvement(debit=600.5)])[0]["statut"], "attend")
        self.assertEqual(V.apparier(self.demandes, [mouvement(jour="2026-12-04")])[0]["statut"], "attend")    # 8 j avant
        self.assertEqual(V.apparier(self.demandes, [mouvement(jour="2026-12-05")])[0]["statut"], "apparie")   # 7 j avant
        self.assertEqual(V.apparier(self.demandes, [mouvement(jour="2026-12-17")])[0]["statut"], "apparie")   # 5 j après
        self.assertEqual(V.apparier(self.demandes, [mouvement(jour="2026-12-18")])[0]["statut"], "attend")
        self.assertEqual(V.apparier(self.demandes, [])[0]["statut"], "attend")

    def test_deux_virements_du_meme_montant_on_ne_tranche_pas(self):
        a = V.apparier(self.demandes, [mouvement(), mouvement("m2", jour="2026-12-13", banque="BIAT")])
        self.assertEqual((a[0]["statut"], sorted(a[0]["candidats"])), ("ambigu", ["m1", "m2"]))

    def test_un_virement_pour_deux_demandes_on_ne_tranche_pas(self):
        demandes = V.demandes_par_virement([recharge(), recharge(demande="991300", date_demande="2026-12-15 10:00:00")])
        a = V.apparier(demandes, [mouvement()])
        self.assertEqual([x["statut"] for x in a], ["ambigu", "ambigu"])

    def test_carte_par_carte_deux_virements_de_300_le_meme_jour(self):
        """Décision du 22/12/2026 : un virement et une demande par carte. Autant de virements que de demandes du même
        montant : mariés dans l'ordre, l'écriture étant la même quel que soit le couple."""
        demandes = V.demandes_par_virement([
            recharge("991500", "700000000000000201", total=300.0, date_demande="2026-12-22 10:00:00"),
            recharge("991501", "700000000000000300", total=300.0, date_demande="2026-12-22 10:05:00")])
        ms = [mouvement("b2", 300.0, "2026-12-22", "BIAT", "FT2635600000002\\TN1"),
              mouvement("b1", 300.0, "2026-12-22", "BIAT", "FT2635600000001\\TN1")]
        a = V.apparier(demandes, ms)
        self.assertEqual([(x["demande"]["demande"], x["statut"], x["mouvement"]["cle"]) for x in a],
                         [("991500", "apparie", "b1"), ("991501", "apparie", "b2")])
        # un troisième virement de 300 (un salaire) : plus rien ne passe tout seul
        a = V.apparier(demandes, ms + [mouvement("z9", 300.0, "2026-12-23")])
        self.assertEqual([x["statut"] for x in a], ["ambigu", "ambigu"])
        self.assertEqual(a[0]["candidats"], ["b1", "b2", "z9"])
        # un seul virement vu pour l'instant : on attend le second
        self.assertEqual([x["statut"] for x in V.apparier(demandes, ms[:1])], ["ambigu", "ambigu"])
        # un groupe ambigu n'empêche pas une autre demande, d'un autre montant, de passer
        autres = demandes + V.demandes_par_virement([recharge("991502", "x", total=450.0, date_demande="2026-12-22 11:00:00")])
        a = V.apparier(autres, ms[:1] + [mouvement("b3", 450.0, "2026-12-22", "BIAT")])
        self.assertEqual({x["demande"]["demande"]: x["statut"] for x in a},
                         {"991500": "ambigu", "991501": "ambigu", "991502": "apparie"})

    def test_un_virement_deja_explique_par_autre_chose_n_est_pas_candidat(self):
        salaire = {"name": "ACC-JV-1", "cheque_no": "Salaire Untel 12-2026", "lignes": [{"account": "Salaire - A&S"}]}
        self.assertTrue(V.est_candidat(mouvement(), None))
        self.assertFalse(V.est_candidat(mouvement(document="ACC-JV-1"), salaire))
        self.assertTrue(V.est_candidat(mouvement(document="ACC-JV-2026-01196"), piece()))
        self.assertTrue(V.est_candidat(mouvement(document="ACC-JV-2"), piece(charge=V.COMPTE_CARTE, cheque_no="x")))
        paiement = dict(mouvement(document="ACC-PAY-1"), document_type="Payment Entry")
        self.assertFalse(V.est_candidat(paiement, None))


class TestPieces(unittest.TestCase):
    def test_les_mots_d_une_recharge(self):
        for texte in ("Recharge de carte carburant TotalEnergies — TotalEnergies",
                      "Charge carte TOTAL — TotalEnergies — Fact. n°14310",
                      "Recharge de cartes carburant TotalEnergies", "Chargement carte Total"):
            self.assertTrue(V.parle_d_une_recharge({"cheque_no": "Dépense caisse — " + texte, "remark": ""}), texte)

    def test_un_plein_ou_une_autre_carte_n_en_sont_pas(self):
        for texte in ("Carburant TotalEnergies — plein Partner", "Facture Total FP26/729842 (2026-11)",
                      "Recharge carte technologique", "Recharge téléphone Wassim", "Total des charges de la carte grise"):
            self.assertFalse(V.parle_d_une_recharge({"cheque_no": texte, "remark": ""}), texte)

    def test_ecriture_d_une_recharge(self):
        self.assertEqual(V.lignes_recharge(600, BIAT, "Principal - A&S"), [
            {"account": BIAT, "credit": 600.0},
            {"account": V.COMPTE_CARTE, "debit": 600.0, "cost_center": "Principal - A&S"}])

    def test_reclassement_defait_les_debits_sans_toucher_la_banque(self):
        lignes = V.lignes_reclassement(piece(), BANQUES)
        self.assertEqual(lignes, [
            {"account": V.COMPTE_CARTE, "debit": 600.0, "cost_center": "Principal - A&S"},
            {"account": "Frais de Déplacement - A&S", "credit": 600.0, "cost_center": "Principal - A&S"}])
        avec_tva = piece(montant=119.0)
        avec_tva["lignes"] = [{"account": ZITOUNA, "debit": 0, "credit": 119.0},
                              {"account": "TVA 19% - A&S", "debit": 19.0, "credit": 0},
                              {"account": "Frais de Déplacement - A&S", "debit": 100.0, "credit": 0}]
        lignes = V.lignes_reclassement(avec_tva, BANQUES)
        self.assertEqual(lignes[0]["debit"], 119.0)
        self.assertEqual(sorted(l["credit"] for l in lignes[1:]), [19.0, 100.0])
        self.assertEqual(round(sum(l.get("debit", 0) for l in lignes) - sum(l.get("credit", 0) for l in lignes), 3), 0)

    def test_reclassement_refuse_ce_qui_n_est_pas_une_sortie_simple(self):
        deja = piece(charge=V.COMPTE_CARTE)
        with self.assertRaises(ValueError):
            V.lignes_reclassement(deja, BANQUES)
        caisse = piece(banque="Espèces - A&S")                       # payée en espèces : pas une sortie de banque
        with self.assertRaises(ValueError):
            V.lignes_reclassement(caisse, BANQUES)
        entre_banques = piece(charge=BIAT)
        with self.assertRaises(ValueError):
            V.lignes_reclassement(entre_banques, BANQUES)

    def test_reference_de_la_biat(self):
        self.assertEqual(V.reference_normalisee("FT26349000409028\\TN1"), "FT26349000409028")
        self.assertEqual(V.reference_normalisee(" ft26348cd91l "), "FT26348CD91L")
        self.assertEqual(V.reference_normalisee(None), "")


if __name__ == "__main__":
    unittest.main()
