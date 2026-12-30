"""Avance sur une dépense, depuis l'identification bancaire (30/12/2026).

Cas réel : 1 500 DT avancés au commissaire aux comptes avant sa facture. Convention : `unittest.TestCase` pur.
"""
from __future__ import annotations

import inspect
import os
import unittest
from unittest import mock

from bank_retenue_sync.api import mouvements as M
from bank_retenue_sync.expenses import avances as A

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bank_retenue_sync", "page",
                    "identification_bancaire")


def _solde(lignes, compte):
    return round(sum(l.get("debit", 0) - l.get("credit", 0) for l in lignes if l["account"] == compte), 3)


class TestRepartir(unittest.TestCase):
    def test_la_facture_depasse_l_avance(self):
        self.assertEqual(A.repartir([{"ecriture": "J1", "reste": 1500, "date": "2026-12-30"}], 4236.42),
                         ([("J1", 1500)], 2736.42))

    def test_la_facture_est_plus_petite_que_l_avance(self):
        self.assertEqual(A.repartir([{"ecriture": "J1", "reste": 1500, "date": "2026-12-30"}], 900), ([("J1", 900)], 0.0))

    def test_plusieurs_avances_la_plus_ancienne_d_abord(self):
        av = [{"ecriture": "J2", "reste": 1000, "date": "2027-02-01"}, {"ecriture": "J1", "reste": 1500, "date": "2026-12-30"}]
        self.assertEqual(A.repartir(av, 2000), ([("J1", 1500), ("J2", 500)], 0.0))
        self.assertEqual(A.repartir(av, 1500), ([("J1", 1500)], 0.0))

    def test_au_millime(self):
        self.assertEqual(A.repartir([{"ecriture": "J1", "reste": 0.3, "date": "x"}], 0.1 + 0.2), ([("J1", 0.3)], 0.0))


class TestLEcritureDeLaFacture(unittest.TestCase):
    def _lignes(self, ttc, tva, retenue, avance):
        imputations, reste = A.repartir([{"ecriture": "J1", "reste": avance, "date": "2026-12-30"}], ttc - retenue)
        lignes = A.lignes_facture(ttc, tva, retenue, imputations, reste, "Frais juridiques - A&S", "CC")
        self.assertAlmostEqual(sum(l.get("debit", 0) for l in lignes), sum(l.get("credit", 0) for l in lignes), places=3)
        return lignes

    def test_la_facture_2024_du_commissaire_avec_1500_d_avance(self):
        # Montants de sa facture passée le 03/12/2025 : TTC 4 366,412, TVA 697,158, retenue 129,992.
        lignes = self._lignes(4366.412, 697.158, 129.992, 1500)
        self.assertEqual(_solde(lignes, "Frais juridiques - A&S"), 3669.254)
        self.assertEqual(_solde(lignes, A.COMPTE_TVA), 697.158)
        self.assertEqual(_solde(lignes, A.COMPTE_RETENUE), -129.992)
        self.assertEqual(_solde(lignes, A.COMPTE), -1500)
        self.assertEqual(_solde(lignes, A.COMPTE_RESTE), -2736.42)

    def test_ni_tva_ni_retenue_ni_reste_pas_de_ligne_vide(self):
        lignes = self._lignes(1500, 0, 0, 1500)
        self.assertEqual([l["account"] for l in lignes], ["Frais juridiques - A&S", A.COMPTE])

    def test_les_montants_impossibles_sont_refuses(self):
        for ttc, tva, ret in ((0, 0, 0), (-5, 0, 0), (100, 100, 0), (100, -1, 0), (100, 0, -1), (100, 60, 40)):
            self.assertTrue(A.erreur_montants(ttc, tva, ret), (ttc, tva, ret))
        self.assertIsNone(A.erreur_montants(4366.412, 697.158, 129.992))


class TestLesGardes(unittest.TestCase):
    def setUp(self):
        # Sans site : `frappe.whitelist` lit `local.flags`, et `flt` rend 0.
        mock.patch.object(M.frappe.local, "flags", M.frappe._dict(in_test=False), create=True).start()
        mock.patch.object(M, "_guard").start()
        mock.patch.object(M.frappe, "only_for").start()
        mock.patch.object(M, "_", side_effect=lambda t: t).start()
        mock.patch.object(M, "flt", side_effect=lambda v, p=3: round(float(v or 0), p)).start()
        self.db = mock.patch.object(M.frappe, "db", new=mock.MagicMock()).start()
        self.throw = mock.patch.object(M.frappe, "throw", side_effect=RuntimeError).start()
        self.addCleanup(mock.patch.stopall)

    def test_pas_d_avance_sans_beneficiaire_ni_sur_un_mouvement_recu(self):
        with self.assertRaises(RuntimeError):
            M.creer_avance("C", "  ")
        self.assertIn("à qui", self.throw.call_args[0][0])
        self.db.get_value.return_value = 0
        with self.assertRaises(RuntimeError):
            M.creer_avance("C", "Commissaire aux comptes")
        self.assertIn("payé", self.throw.call_args[0][0])

    def test_la_facture_ne_recopie_pas_la_reference_bancaire(self):
        # Sinon la classification la prendrait pour la pièce du virement de l'avance.
        src = inspect.getsource(A.imputer)
        self.assertNotIn('["reference"]', src)
        self.assertNotIn(".reference,", src)
        self.assertIn("for_update=True", src)


class TestLaPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(PAGE, "identification_bancaire.js"), encoding="utf-8") as f:
            cls.js = f.read()
        with open(os.path.join(PAGE, "identification_bancaire.html"), encoding="utf-8") as f:
            cls.html = f.read()

    def test_la_case_le_bandeau_et_la_facture_sont_branches(self):
        for appel in ("creer_avance", "avances_en_attente", "imputer_avance"):
            self.assertIn('this._m("%s")' % appel, self.js)
            self.assertTrue(callable(getattr(M, appel)))
        self.assertIn('data-role="avances"', self.html)
        self.assertIn(A.COMPTE, self.js)


if __name__ == "__main__":
    unittest.main()
