"""Patch majoration_carte_commande_04964 : SAL-ORD-2026-04964 remise au montant encaissé par carte (11/12/2026)."""
import datetime
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from bank_retenue_sync.patches import majoration_carte_commande_04964 as P

ICI = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def echeance(montant):
    valeurs = {"custom_banque": "", "custom__n_chèque__transaction": "343050"}
    return SimpleNamespace(payment_amount=montant, mode_of_payment="Carte de crédit",
                           due_date=datetime.date(2026, 12, 9), get=valeurs.get)


class TestEmpreinte(unittest.TestCase):
    def test_meme_empreinte_que_le_script_des_paiements(self):
        """L'empreinte que « Generation payement » avait posée sur ACC-PAY-2026-08832 pour l'échéance de 281,000."""
        self.assertEqual(P.empreinte(echeance(281.0)), "06b83d6d4b511606ff994f00e1c918af4926a437ecef8bf62757bcf7653a9a6c")

    def test_elle_suit_le_montant(self):
        self.assertNotEqual(P.empreinte(echeance(286.7)), P.empreinte(echeance(281.0)))


class TestBranchement(unittest.TestCase):
    def test_declare_apres_le_virement_eges_plus(self):
        with open(os.path.join(ICI, "patches.txt"), encoding="utf-8") as f:
            lignes = [l.strip() for l in f if l.strip() and not l.startswith("#")]
        self.assertLess(lignes.index("bank_retenue_sync.patches.virement_eges_plus_20261210"),
                        lignes.index("bank_retenue_sync.patches.majoration_carte_commande_04964"))

    def test_une_erreur_ne_bloque_jamais_la_migration(self):
        with mock.patch.object(P, "corriger", side_effect=RuntimeError("boum")), \
                mock.patch.object(P.frappe, "db", mock.Mock()) as db, \
                mock.patch.object(P.frappe, "log_error") as journal:
            P.execute()
        db.rollback.assert_called_once()
        journal.assert_called_once()

    def test_il_n_agit_que_dans_l_etat_fautif(self):
        with mock.patch.object(P, "etat", return_value="montants inattendus : …"), \
                mock.patch.object(P.frappe, "get_doc") as lire:
            self.assertTrue(P.corriger().startswith("rien de modifié"))
        lire.assert_not_called()
        with mock.patch.object(P, "etat", return_value="corrige"), mock.patch.object(P.frappe, "get_doc") as lire:
            self.assertEqual(P.corriger(), "déjà fait")
        lire.assert_not_called()

    def test_un_ecart_deja_accepte_arrete_le_patch(self):
        """Sinon les 5,700 seraient comptés deux fois : dans l'écart accepté et dans la vente corrigée."""
        import inspect
        source = inspect.getsource(P.etat)
        self.assertLess(source.index('return "corrige"'), source.index('"ecart_accepte": 1'))
        self.assertLess(source.index('"ecart_accepte": 1'), source.index('return "fautif"'))
        self.assertIn('get_value("BRS Remise TPE", REMISE, "ecriture")', source)


class TestSurLeSite(unittest.TestCase):
    def test_l_etat_des_pieces_est_reconnu(self):
        import frappe
        from frappe.utils import flt
        if not getattr(frappe.local, "site", None) or not frappe.db or not frappe.db.exists("Sales Order", P.COMMANDE):
            self.skipTest("commande absente de ce site")
        situation = P.etat()
        self.assertIn(situation, ("fautif", "corrige"))
        if situation == "corrige":
            self.assertEqual(P.corriger(), "déjà fait")
            self.assertAlmostEqual(flt(frappe.db.get_value("Sales Order", P.COMMANDE, "advance_paid")), P.JUSTE, places=3)
            self.assertAlmostEqual(flt(frappe.db.get_value("Sales Invoice", P.FACTURE, "outstanding_amount")), 0, places=3)


if __name__ == "__main__":
    unittest.main()
