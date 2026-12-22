"""Cartes carburant Total : dépôt automatique de la demande de recharge — règles pures (22/12/2026)."""
from __future__ import annotations

import unittest
from datetime import date

from bank_retenue_sync.carburant import depot as D

RIB_TOTAL_BIAT = "08008000671000100468"
C201, C300, C102 = "700000000000000201", "700000000000000300", "700000000000000102"


def carte(numero, valide=1, suivie=1, etat="VALID"):
    return {"name": numero, "numero": numero, "valide": valide, "suivie": suivie, "etat_portail": etat}


CARTES = [carte(C102, valide=0, suivie=0, etat="BLACKLISTED"), carte(C201), carte(C300)]


def virement(ident="8a03848ea2997c7e01a29db106480070", montant=300.0, jour="2026-12-22", motif="Recharge carte 000300 SOCIETE",
             compte=RIB_TOTAL_BIAT, reference="FT26356753657995\\TN1", avis=True):
    return {"identifiant": ident, "reference": reference, "date": jour, "montant": montant, "motif": motif,
            "beneficiaire": "TotalEnergies Marketing Tunisie", "compte_beneficiaire": compte, "avis": avis}


def recharge(demande="992706", carte=C300, montant=300.0, quand="2026-12-22 13:33:00", mode="Virement", etat="Déposée"):
    return {"demande": demande, "carte": carte, "date_demande": quand, "mode": mode, "montant": montant, "etat": etat,
            "etat_demande": etat}


AUJOURD_HUI = date(2026, 12, 22)


def statuts(virements, recharges=(), verdicts=None, jour=AUJOURD_HUI, cartes=CARTES):
    return [(d["statut"], d.get("carte"), d.get("demande")) for d in D.decider(virements, cartes, list(recharges), verdicts or {}, jour)]


class TestQuiEstTotal(unittest.TestCase):
    def test_par_le_compte_du_beneficiaire_jamais_par_le_montant(self):
        self.assertTrue(D.vers_total(virement()))
        self.assertTrue(D.vers_total(virement(compte="08 008 00067 10 00100 4 68")))
        self.assertTrue(D.vers_total(virement(compte="11000000128900278829")))            # UBCI de Total
        self.assertFalse(D.vers_total(virement(compte="11022000127700278811")))           # un fournisseur, même montant
        self.assertFalse(D.vers_total(virement(compte="")))
        self.assertEqual(statuts([virement(compte="11022000127700278811")]), [])          # un salaire de 300 : ignoré


class TestCarte(unittest.TestCase):
    def test_le_motif_designe_la_carte_par_ses_derniers_chiffres(self):
        self.assertEqual(D.carte_du_motif("Recharge carte 000300 AQUA WORLD", CARTES)["numero"], C300)
        self.assertEqual(D.carte_du_motif("recharge 700000000000000201", CARTES)["numero"], C201)
        self.assertEqual(D.carte_du_motif("carte 0201", CARTES)["numero"], C201)

    def test_un_motif_muet_ou_ambigu_ne_designe_rien(self):
        for motif in ("", None, "Recharge cartes carburant", "carte 300", "Recharge carte 000300 et 000201", "facture 2026"):
            self.assertIsNone(D.carte_du_motif(motif, CARTES), motif)
        self.assertIsNone(D.carte_du_motif("carte 0000", CARTES))                        # aucune carte ne finit ainsi

    def test_motif_muet_la_seule_carte_qui_attend_ce_montant(self):
        verdicts = {C300: {"niveau": "a_recharger", "montant": 300.0}, C201: {"niveau": "ok"}}
        self.assertEqual(statuts([virement(motif="Recharge carburant")], verdicts=verdicts), [("a_deposer", C300, None)])
        d = D.decider([virement(motif="Recharge carburant")], CARTES, [], verdicts, AUJOURD_HUI)[0]
        self.assertTrue(d["deduite"])
        # deux cartes attendent 300, ou aucune, ou un autre montant : on ne devine pas
        deux = {C300: {"niveau": "a_recharger", "montant": 300.0}, C201: {"niveau": "a_recharger", "montant": 300.0}}
        self.assertEqual(statuts([virement(motif="x")], verdicts=deux), [("a_choisir", None, None)])
        self.assertEqual(statuts([virement(motif="x")]), [("a_choisir", None, None)])
        self.assertEqual(statuts([virement(motif="x", montant=250.0)], verdicts=verdicts), [("a_choisir", None, None)])


class TestDecision(unittest.TestCase):
    def test_un_virement_vers_total_sans_demande_est_a_deposer(self):
        self.assertEqual(statuts([virement()]), [("a_deposer", C300, None)])

    def test_la_demande_deja_la_n_est_jamais_redeposee(self):
        # le cas du 22/12/2026 : demande 992706 faite à la main le jour du virement
        self.assertEqual(statuts([virement()], [recharge()]), [("deposee", C300, "992706")])
        self.assertEqual(statuts([virement()], [recharge(etat="Rechargée")]), [("deposee", C300, "992706")])
        self.assertEqual(statuts([virement()], [recharge(quand="2026-12-24 09:00:00")]), [("deposee", C300, "992706")])

    def test_une_demande_d_une_autre_carte_d_un_autre_montant_ou_refusee_ne_compte_pas(self):
        for autre in (recharge(carte=C201), recharge(montant=600.0), recharge(etat="Refusée"), recharge(etat="Annulée"),
                      recharge(mode="Carte bancaire"), recharge(quand="2026-12-12 09:58:00"), recharge(quand="2027-01-10 09:00:00")):
            self.assertEqual(statuts([virement()], [autre]), [("a_deposer", C300, None)], autre)

    def test_deux_virements_de_la_meme_carte_veulent_deux_demandes(self):
        v1, v2 = virement(ident="a" * 32, jour="2026-12-20", reference="FT1111111111"), virement(ident="b" * 32)
        self.assertEqual(statuts([v2, v1], [recharge(quand="2026-12-20 10:00:00")]),
                         [("deposee", C300, "992706"), ("a_deposer", C300, None)])
        self.assertEqual(statuts([v1, v2], [recharge(quand="2026-12-20 10:00:00"), recharge(demande="992800")]),
                         [("deposee", C300, "992706"), ("deposee", C300, "992800")])

    def test_ce_qui_retient_un_depot_est_dit(self):
        self.assertEqual(statuts([virement(avis=False)])[0][0], "sans_avis")
        self.assertEqual(statuts([virement(jour="2026-12-05")])[0][0], "ancien")
        self.assertEqual(statuts([virement(motif="Recharge carte 000102")])[0][0], "carte_bloquee")
        self.assertEqual(statuts([virement(reference="")])[0][0], "a_choisir")
        self.assertEqual(statuts([virement(montant=0)])[0][0], "a_choisir")
        # un vieux virement qui a sa demande reste « déposée »
        self.assertEqual(statuts([virement(jour="2026-12-05")], [recharge(quand="2026-12-05 11:00:00")])[0][0], "deposee")

    def test_les_virements_sortent_dans_l_ordre_des_dates(self):
        v = [virement(ident="b" * 32, jour="2026-12-22"), virement(ident="a" * 32, jour="2026-12-18", motif="carte 000201")]
        self.assertEqual([d["virement"]["date"] for d in D.decider(v, CARTES, [], {}, AUJOURD_HUI)], ["2026-12-18", "2026-12-22"])


class TestTextes(unittest.TestCase):
    def test_le_numero_de_piece_est_la_reference_du_virement(self):
        t = D.textes_du_depot(virement(), C300)
        self.assertEqual(t["numero_piece"], "FT26356753657995")
        self.assertEqual(t["titre"], "Avis de virement BIAT 22-12-2026")
        self.assertEqual(t["fichier_nom"], "Avis-virement-BIAT-FT26356753657995.pdf")
        self.assertIn("300,000 DT", t["description"])
        self.assertIn(C300, t["description"])

    def test_le_resume_ne_garde_que_l_utile(self):
        d = D.decider([virement()], CARTES, [recharge()], {}, AUJOURD_HUI)[0]
        self.assertEqual(D.resume(d), {"identifiant": "8a03848ea2997c7e01a29db106480070", "reference": "FT26356753657995",
                                       "date": "2026-12-22", "montant": 300.0, "motif": "Recharge carte 000300 SOCIETE",
                                       "statut": "deposee", "carte": C300, "demande": "992706", "etat": "Déposée"})


if __name__ == "__main__":
    unittest.main()
