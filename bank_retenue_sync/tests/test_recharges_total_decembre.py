"""Patch des recharges Total de décembre 2026 : une pièce n'est reclassée que si elle est restée la même."""
from __future__ import annotations

import unittest
from datetime import date

from bank_retenue_sync.patches import recharges_total_decembre_2026 as P

BANQUE = "STE430127B - Zitouna - A&S"


def piece(montant=400.0, compte=P.COMPTE_CHARGE, docstatus=1, jour=date(2026, 12, 2), autres=()):
    return {"name": "ACC-JV-2026-01142", "docstatus": docstatus, "posting_date": jour,
            "lignes": [{"account": BANQUE, "debit": 0.0, "credit": montant},
                       {"account": compte, "debit": montant, "credit": 0.0}, *autres]}


class TestRefus(unittest.TestCase):
    def test_la_piece_lue_le_22_12_passe(self):
        self.assertIsNone(P.refus(piece(), "2026-12-02", 400.0))

    def test_les_trois_pieces_font_1300(self):
        self.assertEqual(sum(m for _n, _j, m in P.RECHARGES), 1300.0)
        self.assertEqual(len({n for n, _j, _m in P.RECHARGES}), 3)

    def test_introuvable_annulee_ou_brouillon(self):
        self.assertEqual(P.refus(None, "2026-12-02", 400.0), "introuvable")
        self.assertEqual(P.refus(piece(docstatus=2), "2026-12-02", 400.0), "pas validée")
        self.assertEqual(P.refus(piece(docstatus=0), "2026-12-02", 400.0), "pas validée")

    def test_date_ou_montant_changes(self):
        self.assertIn("date", P.refus(piece(jour=date(2026, 12, 4)), "2026-12-02", 400.0))
        self.assertIn("montant", P.refus(piece(montant=450.0), "2026-12-02", 400.0))

    def test_autre_compte_ou_plusieurs_debits(self):
        self.assertIn("seule charge", P.refus(piece(compte="Carte Total - A&S"), "2026-12-02", 400.0))
        tva = {"account": "TVA déductible - A&S", "debit": 10.0, "credit": 0.0}
        self.assertIn("seule charge", P.refus(piece(autres=(tva,)), "2026-12-02", 400.0))


if __name__ == "__main__":
    unittest.main()
