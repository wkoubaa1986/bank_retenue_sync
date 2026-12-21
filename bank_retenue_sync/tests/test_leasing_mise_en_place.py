"""Mise en place du leasing Jaecoo LD2635200082 (18/12/2026) et cheque FM WATER PLUS 4001112.

Trois defauts reels, chacun avec ses chiffres :
  - un nom de paiement repris par un reglement plus recent passait pour « deja encaisse » ;
  - l'ecriture du deblocage (qui cite « HJLD2635200082 ») passait pour la piece des debits du loyer ;
  - le premier loyer et les frais d'etude, tombes le meme jour, se soldent par UNE ecriture.
Aucun acces a la base : fonctions pures et contexte construit a la main.
"""
import unittest
from datetime import datetime

from bank_retenue_sync.bank import classify as C
from bank_retenue_sync.encaissement import pending
from bank_retenue_sync.patches import leasing_jaecoo_mise_en_place as P

LIGNE = datetime(2026, 12, 16, 13, 27, 42, 739629)       # ligne « Liste Dettes » de ENC-16-12-2026-00003
CHEQUE = datetime(2026, 12, 16, 13, 27, 46, 138151)      # le cheque, ne 4 secondes plus tard sous le meme nom
DETTE = datetime(2026, 12, 16, 13, 20, 0)                # la dette d'origine, creee AVANT la ligne


class TestNomRepris(unittest.TestCase):
    def test_cheque_ne_apres_la_ligne_de_dette_n_est_pas_encaisse(self):
        self.assertTrue(pending.nom_repris("Liste Dettes", 1, LIGNE, CHEQUE))

    def test_dette_anterieure_a_la_ligne_reste_prise(self):
        self.assertFalse(pending.nom_repris("Liste Dettes", 1, LIGNE, DETTE))

    def test_brouillon_garde_sa_dette(self):
        # Sur un brouillon, la dette existe encore : elle est prise, quelle que soit sa date.
        self.assertFalse(pending.nom_repris("Liste Dettes", 0, LIGNE, CHEQUE))

    def test_cheques_traites_aramex_jamais_liberes(self):
        # Une ligne de cheque d'un brouillon peut etre reorientee vers une PE plus recente.
        for table in ("Liste Cheque", "Liste Traite Bancaire", "Liste Aramex"):
            for docstatus in (0, 1):
                self.assertFalse(pending.nom_repris(table, docstatus, LIGNE, CHEQUE))

    def test_dates_inconnues(self):
        self.assertFalse(pending.nom_repris("Liste Dettes", 1, LIGNE, None))   # paiement supprime
        self.assertFalse(pending.nom_repris("Liste Dettes", 1, None, CHEQUE))

    def test_dates_en_texte(self):
        self.assertTrue(pending.nom_repris("Liste Dettes", "1", str(LIGNE), str(CHEQUE)))


class TestDuBonSens(unittest.TestCase):
    """ACC-JV-A fait ENTRER 70 000 (deblocage), ACC-JV-B en fait SORTIR 70 729,298 (premier loyer)."""

    def setUp(self):
        self.ctx = C.LinkContext(je_sens_banque={"ACC-JV-A": (70000.0, 0.0), "ACC-JV-B": (0.0, 70729.298),
                                                "ACC-JV-C": (500.0, 500.0)})
        self.debit = {"debit": 58823.529, "credit": 0.0}
        self.credit = {"debit": 0.0, "credit": 70000.0}

    def test_un_debit_n_est_pas_explique_par_une_entree(self):
        self.assertEqual(C._du_bon_sens(["ACC-JV-A", "ACC-JV-B"], self.debit, self.ctx), ["ACC-JV-B"])

    def test_un_credit_n_est_pas_explique_par_une_sortie(self):
        self.assertEqual(C._du_bon_sens(["ACC-JV-A", "ACC-JV-B"], self.credit, self.ctx), ["ACC-JV-A"])

    def test_deux_sens_ou_sens_inconnu_gardes(self):
        for m in (self.debit, self.credit):
            self.assertEqual(C._du_bon_sens(["ACC-JV-C", "ACC-JV-INCONNUE"], m, self.ctx),
                             ["ACC-JV-C", "ACC-JV-INCONNUE"])

    def test_index_non_charge_ne_change_rien(self):
        self.assertEqual(C._du_bon_sens(["ACC-JV-A"], self.debit, C.LinkContext()), ["ACC-JV-A"])

    def test_journal_citant_ecarte_l_entree_pour_un_debit(self):
        ctx = C.LinkContext(je_par_reference={"LD2635200082": ["ACC-JV-A"]},
                            je_sens_banque={"ACC-JV-A": (70000.0, 0.0)})
        self.assertIsNone(C._journal_citant("LD2635200082", ctx, montant=58823.529, m=self.debit))
        # sans le mouvement (anciens appels) : comportement d'avant
        self.assertEqual(C._journal_citant("LD2635200082", ctx, montant=58823.529)["voucher_no"], "ACC-JV-A")


class TestPremierLoyer(unittest.TestCase):
    BANQUE = "STE430127B - Zitouna - A&S"

    def lignes(self):
        return P.lignes_premier_loyer(P.ATTENDU, self.BANQUE, "Principal - A&S")

    def test_equilibre_et_total_du_groupe(self):
        lignes = self.lignes()
        debit = round(sum(l.get("debit", 0) for l in lignes), 3)
        credit = round(sum(l.get("credit", 0) for l in lignes), 3)
        self.assertEqual((debit, credit), (70729.298, 70729.298))
        # la banque est creditee ligne a ligne, comme au releve : six debits, six credits
        self.assertEqual(sorted(l["credit"] for l in lignes if l["account"] == self.BANQUE),
                         [1.0, 57.0, 300.0, 371.298, 11176.471, 58823.529])

    def test_repartition_par_compte(self):
        par_compte = {}
        for l in self.lignes():
            if l.get("debit"):
                par_compte.setdefault(l["account"], []).append(l["debit"])
        self.assertEqual(par_compte, {
            P.COMPTE_TVA: [11176.471, 57.0],              # TVA du loyer, puis TVA des frais
            P.COMPTE_CHARGE: [372.298],                   # takaful 371,298 + timbre 1
            P.COMPTE_AMORTISSEMENT: [58823.529],          # le principal, etale ensuite par la dotation
            P.COMPTE_FRAIS: [300.0],
        })

    def test_modele_de_mai_changan(self):
        # ACC-JV-2026-00419 : 16 806,723 + 3 193,277 + 222,172 + 1 — sans frais d'etude ce jour-la.
        lignes = P.lignes_premier_loyer({"pret_principal": [16806.723], "tva_bancaire": [3193.277],
                                         "pret_assurance": [222.172], "droit_timbre": [1.0]},
                                        self.BANQUE, None)
        debits = {l["account"]: l["debit"] for l in lignes if l.get("debit")}
        self.assertEqual(debits, {P.COMPTE_TVA: 3193.277, P.COMPTE_CHARGE: 223.172,
                                  P.COMPTE_AMORTISSEMENT: 16806.723})

    def test_dotation(self):
        self.assertEqual(P.dotation_mensuelle(58823.529, 60), 980.392)
        self.assertEqual(P.dotation_mensuelle(16806.723, 60), 280.112)   # Changan, tel qu'en reglage
        self.assertEqual(P.dotation_mensuelle(4201.681, 60), 70.028)     # Cenntro
        self.assertEqual(P.dotation_mensuelle(58823.529, 0), 0.0)


if __name__ == "__main__":
    unittest.main()
