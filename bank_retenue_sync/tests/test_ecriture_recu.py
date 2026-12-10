"""Écriture d'un mouvement REÇU que rien n'identifie, depuis l'identification bancaire (10/12/2026).

Cas réel : déblocages de provision Zitouna du 09/12 (70 000, FT263433JQ5G) et du 10/12 (30 000,
FT26344VV31P), restés « À vérifier » faute d'automatisation. Convention : `unittest.TestCase` pur.
"""
from __future__ import annotations

import inspect
import os
import re
import unittest
from types import SimpleNamespace
from unittest import mock

from bank_retenue_sync.api import mouvements as M

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bank_retenue_sync", "page",
                    "identification_bancaire", "identification_bancaire.js")


def _mvt(**kw):
    base = dict(banque="Zitouna", credit=70000.0, ignore_manuel=0, lien_manuel=0, statut="A verifier",
                regle="provision_deblocage", document_name=None)
    base.update(kw)
    return SimpleNamespace(**base)


class TestCeQuiSeComptabiliseIci(unittest.TestCase):
    def setUp(self):
        self.throw = mock.patch.object(M.frappe, "throw", side_effect=RuntimeError).start()
        self.addCleanup(mock.patch.stopall)

    def _refuse(self, **kw):
        with self.assertRaises(RuntimeError):
            M._recu_sans_piece(_mvt(**kw))
        return self.throw.call_args[0][0]

    def test_le_deblocage_a_verifier_passe(self):
        M._recu_sans_piece(_mvt())
        M._recu_sans_piece(_mvt(statut="Orphelin", regle="versement_especes"))
        self.throw.assert_not_called()

    def test_un_debit_est_refuse(self):
        self.assertIn("reçu", self._refuse(credit=0))

    def test_la_biat_est_refusee(self):
        self.assertIn("Zitouna", self._refuse(banque="BIAT"))

    def test_un_mouvement_ecarte_ou_deja_identifie_est_refuse(self):
        self.assertIn("réactivez", self._refuse(ignore_manuel=1))
        self.assertIn("ACC-JV", self._refuse(statut="Identifie", document_name="ACC-JV-2026-00001"))
        self.assertIn("déjà", self._refuse(lien_manuel=1))

    def test_les_credits_qui_ont_leur_circuit_sont_refuses(self):
        for regle in ("enc_cheque", "enc_cheque_preavise", "enc_effet", "vir_aramex", "remise_tpe"):
            self.assertIn("Pas d'écriture à la main", self._refuse(regle=regle))


class TestLaPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(PAGE, encoding="utf-8") as f:
            cls.js = f.read()

    def test_les_regles_a_circuit_dedie_sont_les_memes_des_deux_cotes(self):
        liste = re.search(r"const IB_REGLES_CIRCUIT_DEDIE = \[([^\]]*)\]", self.js).group(1)
        self.assertEqual(set(re.findall(r'"([^"]+)"', liste)), set(M.REGLES_CIRCUIT_DEDIE))

    def test_le_bouton_vise_les_credits_sans_piece(self):
        self.assertIn('r.sens === "Credit" && ["Orphelin", "A verifier"].includes(r.statut)', self.js)
        self.assertIn('data-recu="${esc(r.cle)}"', self.js)
        self.assertIn('this._m("creer_ecriture_recu")', self.js)

    def test_l_ancien_bouton_des_depenses_recurrentes_ne_vise_plus_les_credits(self):
        self.assertIn('r.categorie !== "frais_bancaires" && r.sens !== "Credit"', self.js)


class TestLEcriture(unittest.TestCase):
    def test_elle_cite_la_reference_est_validee_et_reclasse(self):
        src = inspect.getsource(M.creer_ecriture_recu)
        self.assertIn("cheque_no=doc.reference", src)
        self.assertIn("Réf. banque {0}", src)
        self.assertIn("je.submit()", src)
        self.assertIn("C.run(persist=True)", src)
        self.assertIn('frappe.only_for("Accounts Manager")', src)

    def test_un_deblocage_propose_la_contrepartie_du_blocage(self):
        self.assertEqual(M.REGLES_SOEURS["provision_deblocage"], ["provision_blocage"])


if __name__ == "__main__":
    unittest.main()
