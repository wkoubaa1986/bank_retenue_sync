"""Le patch qui retire une ligne de retenue saisie en « Ajouter » ne vise que cette ligne-là."""

import unittest
from types import SimpleNamespace

from bank_retenue_sync.patches import retenue_ajoutee_facture_jegham as P


def ligne(compte, sens, type_="Actual", montant=0.0):
    return SimpleNamespace(account_head=compte, add_deduct_tax=sens, charge_type=type_, tax_amount=montant)


class TestLignesFautives(unittest.TestCase):
    RETENUE, TVA = "Retenue a la source achat - A&S", "TVA 19% - A&S"

    def facture(self, *lignes):
        return {"taxes": list(lignes)}

    def test_la_retenue_ajoutee_est_la_seule_ligne_fautive(self):
        # Le cas du 05/11/2026 : TVA, une retenue « Sur le total net » restee sur Ajouter, puis la deduction de l'app.
        fautive = ligne(self.RETENUE, "Add", "On Net Total", 41.522)
        doc = self.facture(ligne(self.TVA, "Add", montant=788.709), fautive, ligne(self.RETENUE, "Deduct", montant=49.825))
        self.assertEqual(P.lignes_fautives(doc), [fautive])

    def test_une_facture_normale_n_a_rien_a_corriger(self):
        doc = self.facture(ligne(self.TVA, "Add", montant=733.499), ligne(self.RETENUE, "Deduct", montant=45.951))
        self.assertEqual(P.lignes_fautives(doc), [])
        self.assertEqual(P.lignes_fautives(self.facture()), [])
        self.assertEqual(P.lignes_fautives({}), [])

    def test_la_tva_ajoutee_n_est_jamais_touchee(self):
        doc = self.facture(ligne(self.TVA, "Add", montant=100), ligne("Timbre fiscal - A&S", "Add", montant=1))
        self.assertEqual(P.lignes_fautives(doc), [])
