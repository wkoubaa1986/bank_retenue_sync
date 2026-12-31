"""Écriture d'un mouvement que rien n'identifie, depuis l'identification bancaire (10/12/2026).

Cas réels : déblocages de provision Zitouna du 09/12 (70 000, FT263433JQ5G) et du 10/12 (30 000,
FT26344VV31P), restés « À vérifier » ; puis l'acompte sur financement du 09/12 (70 000,
FT263434C3YX, débit), resté « Orphelin » — l'ancien bouton le refusait comme « ligne d'échéance »
alors qu'il est seul dans son groupe. Convention : `unittest.TestCase` pur.
"""
from __future__ import annotations

import inspect
import os
import re
import unittest
from datetime import date
from types import SimpleNamespace
from unittest import mock

from bank_retenue_sync.api import mouvements as M


def setUpModule():
    unittest.enterModuleContext(mock.patch.object(M.frappe, "get_system_settings", return_value=None))


PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bank_retenue_sync", "page",
                    "identification_bancaire", "identification_bancaire.js")


def _mvt(**kw):
    base = dict(banque="Zitouna", credit=70000.0, debit=0.0, ignore_manuel=0, lien_manuel=0, statut="A verifier",
                regle="provision_deblocage", categorie="financement", groupe=None, document_name=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _acompte(**kw):
    base = dict(credit=0.0, debit=70000.0, statut="Orphelin", regle="acompte_financement",
                groupe="echeance-FT263434C3YX-09-12-2026")
    base.update(kw)
    return _mvt(**base)


class TestCeQuiSeComptabiliseIci(unittest.TestCase):
    def setUp(self):
        self.throw = mock.patch.object(M.frappe, "throw", side_effect=RuntimeError).start()
        self.db = mock.patch.object(M.frappe, "db", new=mock.MagicMock()).start()
        self.db.count.return_value = 1
        self.addCleanup(mock.patch.stopall)

    def _refuse(self, doc):
        with self.assertRaises(RuntimeError):
            M._sans_piece(doc)
        return self.throw.call_args[0][0]

    def test_le_deblocage_recu_passe(self):
        M._sans_piece(_mvt())
        M._sans_piece(_mvt(statut="Orphelin", regle="versement_especes", categorie="caisse"))
        self.throw.assert_not_called()

    def test_l_acompte_paye_seul_dans_son_groupe_passe(self):
        M._sans_piece(_acompte())
        self.db.count.assert_called_once_with(M.DOCTYPE, {"groupe": "echeance-FT263434C3YX-09-12-2026"})
        self.throw.assert_not_called()

    def test_salaire_reserve_des_l_apercu_et_a_la_validation_y_compris_avance(self):
        doc = _acompte(name="MVT", debit=700, date=date(2026, 12, 29), groupe=None, regle="virement_emis",
                       operation="VIREMENT TN MM BQ JEAN PIERRE MART")
        salaire = dict(type_depense="Salaire", montant=700, date_prevue=doc.date, beneficiaire="Jean Pierre Martin")
        self.db.get_all.return_value = [dict(salaire, type_depense="Loyer"), salaire]
        self.db.get_value.return_value = None
        with mock.patch.object(M.frappe, "get_doc", return_value=doc) as lire:
            self.assertIn("salaire", self._refuse(doc))
            with mock.patch.object(M, "_guard"), mock.patch.object(M.frappe, "only_for"), \
                    self.assertRaises(RuntimeError):
                inspect.unwrap(M.creer_ecriture)(doc.name)
            self.assertIn("salaire", self.throw.call_args.args[0])
            for beneficiaire in (None, "Avance"):
                with self.assertRaises(RuntimeError):
                    M.ecrire_sans_piece(doc.name, "Charge", "Motif", beneficiaire=beneficiaire)
                self.assertIn("salaire", self.throw.call_args.args[0])
                lire.assert_called_with(M.DOCTYPE, doc.name, for_update=True)
            doc.operation = "VIR TN AUTRE BQ"
            self.assertIn("salaire", self._refuse(doc))
            doc.operation = "VIR TN MM BQ JEAN PIERRE DURAND"
            M._sans_piece(doc)
            doc.operation = "VIR TN AUTRE BQ"
            doc.debit = 700.001
            M._sans_piece(doc)
            doc.debit = 700
            doc.date = date(2027, 1, 6)
            M._sans_piece(doc)
            # L'ordre peut déjà avoir basculé, avant même que le reclassement trouve sa pièce.
            self.db.get_all.return_value = []
            self.db.get_value.return_value = SimpleNamespace(type_depense="Salaire")
            self.assertIn("salaire", self._refuse(doc))

    def test_une_ligne_d_une_echeance_a_plusieurs_lignes_est_refusee(self):
        self.db.count.return_value = 4
        msg = self._refuse(_acompte(regle="pret_principal", groupe="echeance-LD2613900139-20-05-2026"))
        self.assertIn("4 lignes", msg)

    def test_la_biat_est_refusee(self):
        self.assertIn("Zitouna", self._refuse(_mvt(banque="BIAT")))

    def test_un_mouvement_sans_montant_est_refuse(self):
        self.assertIn("montant", self._refuse(_mvt(credit=0.0, debit=0.0)))

    def test_un_mouvement_ecarte_ou_deja_identifie_est_refuse(self):
        self.assertIn("réactivez", self._refuse(_mvt(ignore_manuel=1)))
        self.assertIn("ACC-JV", self._refuse(_mvt(statut="Identifie", document_name="ACC-JV-2026-00001")))
        self.assertIn("déjà", self._refuse(_mvt(lien_manuel=1)))
        # « À vérifier » apparié par le montant : il a sa pièce, une écriture le doublerait.
        self.assertIn("ACC-PAY", self._refuse(_mvt(document_name="ACC-PAY-2026-00001")))

    def test_les_mouvements_qui_ont_leur_circuit_sont_refuses(self):
        for regle in ("enc_cheque", "enc_cheque_preavise", "enc_effet", "vir_aramex", "remise_tpe"):
            self.assertIn("Pas d'écriture à la main", self._refuse(_mvt(regle=regle)))
        self.assertIn("chèque impayé", self._refuse(_acompte(regle="cheque_repris", categorie="impaye", groupe=None)))
        self.assertIn("cumul", self._refuse(_acompte(regle="cotisation_carte", categorie="frais_bancaires",
                                                    groupe=None)))
        self.assertIn("LC", self._refuse(_acompte(regle="frais_lc", categorie="frais_lc", groupe=None)))


class TestLesDepensesRecurrentes(unittest.TestCase):
    def test_un_credit_n_en_cherche_pas(self):
        self.assertEqual(M._depenses_recurrentes(_mvt(date=None, date_valeur=None, operation="", reference="")), [])

    def test_un_debit_montre_celle_qui_le_revendique(self):
        doc = _acompte(debit=1700.0, regle="virement_emis", groupe=None, date=None, date_valeur=None,
                       operation="VIR TN AUTRE BQ", reference="FT26344F4B6S")
        with mock.patch("bank_retenue_sync.expenses.engine.find_rules_for",
                        return_value=[{"cle": "salaire_koubaa_nejib", "libelle": "Salaire Koubaâ Néjib"}]) as f:
            self.assertEqual(M._depenses_recurrentes(doc),
                             [{"cle": "salaire_koubaa_nejib", "libelle": "Salaire Koubaâ Néjib"}])
        self.assertEqual(f.call_args[0][0]["debit"], 1700.0)


class TestLaPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(PAGE, encoding="utf-8") as f:
            cls.js = f.read()

    def _liste(self, nom):
        liste = re.search(rf"const {nom} = \[([^\]]*)\]", self.js).group(1)
        return set(re.findall(r'"([^"]+)"', liste))

    def test_les_circuits_dedies_sont_les_memes_des_deux_cotes(self):
        self.assertEqual(self._liste("IB_REGLES_CIRCUIT_DEDIE"), set(M.REGLES_CIRCUIT_DEDIE))
        self.assertEqual(self._liste("IB_CATEGORIES_CIRCUIT_DEDIE"), set(M.CATEGORIES_CIRCUIT_DEDIE))

    def test_un_seul_bouton_pour_les_recus_et_les_payes(self):
        self.assertIn('["Orphelin", "A verifier"].includes(r.statut) && !r.document_name', self.js)
        self.assertIn('data-sans-piece="${esc(r.cle)}"', self.js)
        self.assertIn('this._m("creer_ecriture_sans_piece")', self.js)
        # L'ancien bouton, qui créait le brouillon d'une dépense récurrente sans rien montrer, a disparu ;
        # son brouillon reste à un clic dans la fenêtre.
        self.assertNotIn("data-creer=", self.js)
        self.assertIn("this._creer(cle)", self.js)

    def test_une_ligne_d_echeance_a_plusieurs_lignes_n_a_pas_le_bouton(self):
        self.assertIn('startsWith("echeance-") && this._taille_groupe(r) > 1', self.js)


class TestLEcriture(unittest.TestCase):
    def test_elle_cite_la_reference_est_validee_et_reclasse(self):
        coeur = inspect.getsource(M.ecrire_sans_piece)
        self.assertIn("cheque_no=doc.reference", coeur)
        self.assertIn("Réf. banque {1}", coeur)
        self.assertIn("je.submit()", coeur)
        self.assertIn("_sans_piece(doc)", coeur)
        # Le coeur ne commite pas : le bouton (ou le patch) porte la transaction et le reclassement.
        self.assertNotIn("db.commit", coeur)
        bouton = inspect.getsource(M.creer_ecriture_sans_piece)
        self.assertIn("C.run(persist=True)", bouton)
        self.assertIn('frappe.only_for("Accounts Manager")', bouton)

    def test_le_sens_de_l_ecriture_suit_celui_du_mouvement(self):
        src = inspect.getsource(M.ecrire_sans_piece)
        self.assertIn('{"account": compte, ("credit" if recu else "debit"): montant}', src)
        self.assertIn('{"account": banque, ("debit" if recu else "credit"): montant}', src)

    def test_les_contreparties_proposees_suivent_la_famille(self):
        self.assertEqual(M.REGLES_SOEURS["provision_deblocage"], ["provision_blocage"])
        for soeur in ("provision_blocage", "deblocage_hamech"):
            self.assertIn(soeur, M.REGLES_SOEURS["acompte_financement"])

    def test_l_acompte_rappelle_que_le_premier_loyer_viendra_en_echeance(self):
        self.assertIn("Hamech", M.CONSEILS["acompte_financement"])
        self.assertIn("deux fois", M.CONSEILS["acompte_financement"])


if __name__ == "__main__":
    unittest.main()
