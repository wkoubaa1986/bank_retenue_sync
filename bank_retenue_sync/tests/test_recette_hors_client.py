"""Chèque d'un bordereau qui ne vient pas d'un client — « Pas un client » (25/12/2026).

Cas réel : bordereau Zitouna 90029296 crédité 4 480,187 (FT26359Y109S), dont 688 de chèques de
clients et le chèque n° 0072610 de « ZT GENERAL INDEMNISATION », 3 792,187 : le remboursement d'une
assurance. L'écart « Sans pièce » ne savait se résoudre que par le paiement d'un client ; le brouillon
ENC-25-12-2026-00002 restait bloqué. Le geste passe une écriture banque / compte ; l'identification
l'ajoute à ce que l'encaissement porte. Convention : `unittest.TestCase` pur.
"""
from __future__ import annotations

import inspect
import os
import unittest
from datetime import date
from types import SimpleNamespace
from unittest import mock

from bank_retenue_sync.bank import classify as C, rules as R
from bank_retenue_sync.encaissement import ecarts as E, pending as P

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BON, REF, CLIENTS, ASSURANCE = "90029296", "FT26359Y109S", 688.0, 3792.187


def _mouvement():
    return {"date": date(2026, 12, 25), "date_valeur": date(2026, 12, 25), "operation": "ENC CHEQ TN NUM " + BON,
            "reference": REF, "debit": 0.0, "credit": round(CLIENTS + ASSURANCE, 3)}


def _classer(brouillon: bool, hors_client: bool, ecarts_bloquants: int = 0):
    m = _mouvement()
    rule = R.find_rule(m)
    enc = {"docs": {"cheque": {BON: "ENC-25-12-2026-00002"}},
           "etats": {"ENC-25-12-2026-00002": {"docstatus": 0 if brouillon else 1,
                                             "ecarts_bloquants": ecarts_bloquants}},
           "montants_brouillon": {"cheque": {BON: CLIENTS} if brouillon else {}}}
    contexte = C.LinkContext(
        consumed={"cheque": {BON}}, encaissements=enc,
        montants_par_cle={} if brouillon else {BON: CLIENTS},
        recettes_hors_client={BON: {"montant": ASSURANCE, "pieces": ["ACC-JV-2026-01290"]}} if hors_client else {})
    c = C.Classification(cle="x", credit=m["credit"], reference=REF, regle=rule.key)
    C._resoudre_flux(rule, m, R.extract_numero(rule, m), c, contexte)
    return c


class TestLeBordereauCompteLEcriture(unittest.TestCase):
    def test_brouillon_bloque_avant_le_geste(self):
        c = _classer(brouillon=True, hors_client=False, ecarts_bloquants=1)
        self.assertEqual(c.statut, C.STATUT_IDENTIFIE_BROUILLON)
        self.assertAlmostEqual(c.ecart, ASSURANCE, places=3)
        self.assertIn("soumission bloquée", c.raison)

    def test_brouillon_apres_le_geste_plus_d_ecart(self):
        c = _classer(brouillon=True, hors_client=True)
        self.assertEqual(c.statut, C.STATUT_IDENTIFIE_BROUILLON)
        self.assertAlmostEqual(c.montant_document, CLIENTS + ASSURANCE, places=3)
        self.assertAlmostEqual(c.ecart, 0.0, places=3)
        self.assertIn("à soumettre", c.raison)

    def test_soumis_l_ecriture_complete_les_paiements(self):
        c = _classer(brouillon=False, hors_client=True)
        self.assertEqual(c.statut, C.STATUT_IDENTIFIE)
        self.assertAlmostEqual(c.ecart, 0.0, places=3)
        self.assertEqual(c.raison, "")

    def test_soumis_sans_l_ecriture_le_manque_se_dit(self):
        # L'écriture annulée ne compte plus : le bordereau redevient « à vérifier ».
        c = _classer(brouillon=False, hors_client=False)
        self.assertEqual(c.statut, C.STATUT_A_VERIFIER)
        self.assertIn("il manque", c.raison)

    def test_une_traite_ne_prend_pas_le_complement(self):
        m = dict(_mouvement(), operation="Encaissement effet tunisie 011779021079")
        rule = R.find_rule(m)
        self.assertEqual(rule.flux, "traite")
        contexte = C.LinkContext(consumed={"traite": {REF}}, montants_par_cle={REF: m["credit"]},
                                 encaissements={"docs": {"traite": {REF: "ENC-1"}}, "etats": {"ENC-1": {"docstatus": 1}}},
                                 recettes_hors_client={REF: {"montant": 500.0, "pieces": ["ACC-JV-1"]}})
        c = C.Classification(cle="x", credit=m["credit"], reference=REF, regle=rule.key)
        C._resoudre_flux(rule, m, R.extract_numero(rule, m), c, contexte)
        self.assertAlmostEqual(c.ecart, 0.0, places=3)


class TestLIndexDesRecettes(unittest.TestCase):
    def test_la_reference_suit_la_convention_des_cheques(self):
        ref = P.reference_hors_client(" 0072610 ", BON)
        self.assertEqual(ref, "0072610 / BR:90029296")
        self.assertEqual(P._RX_BON.findall(ref), [BON])

    def test_les_ecritures_sont_cumulees_par_bon(self):
        lignes = [SimpleNamespace(name="ACC-JV-1", cheque_no="0072610 / BR:90029296", montant=3792.187),
                  SimpleNamespace(name="ACC-JV-2", cheque_no="0000011 / BR:90029296", montant=100.0),
                  SimpleNamespace(name="ACC-JV-3", cheque_no="0000012 / BR:90011111", montant=50.0)]
        with mock.patch.object(P.frappe, "db", new=mock.MagicMock()) as db:
            db.sql.return_value = lignes
            index = P.recettes_hors_client_par_cle()
        self.assertEqual(index[BON], {"montant": 3892.187, "pieces": ["ACC-JV-1", "ACC-JV-2"]})
        self.assertEqual(index["90011111"]["montant"], 50.0)
        requete = db.sql.call_args[0][0]
        self.assertIn("je.docstatus = 1", requete)       # une écriture annulée ne compte plus
        self.assertIn("a.account = %(c)s", requete)      # sur le compte de la banque seulement
        self.assertEqual(db.sql.call_args[0][1]["c"], P.BANK_ACCOUNT)


def _ecart(**kw):
    base = dict(name="tudpmk1jk3", type_ecart="Sans pièce", flux="cheque", bon=BON, suivi="0072610",
                reference_bancaire=REF, montant_advice=ASSURANCE, encaissement="ENC-25-12-2026-00002",
                client="ZT GENERAL INDEMNISATION", statut="À traiter")
    base.update(kw)
    e = SimpleNamespace(**base)
    e.get = lambda k, d=None: getattr(e, k, d)
    return e


class TestCeQuiSeResoutIci(unittest.TestCase):
    def setUp(self):
        self.throw = mock.patch.object(E.frappe, "throw", side_effect=RuntimeError).start()
        self.deja = mock.patch.object(E, "_ecriture_hors_client", return_value=None).start()
        self.credit = mock.patch.object(E, "_credit_du_bordereau", return_value={
            "banque": "Zitouna", "date": date(2026, 12, 25), "credit": 4480.187, "deja": CLIENTS,
            "reste": ASSURANCE}).start()
        self.addCleanup(mock.patch.stopall)

    def _refuse(self, e):
        with self.assertRaises(RuntimeError):
            E._hors_client_valide(e)
        return self.throw.call_args[0][0]

    def test_le_cheque_de_l_assurance_passe(self):
        self.assertEqual(E._hors_client_valide(_ecart())["reste"], ASSURANCE)
        self.throw.assert_not_called()

    def test_seul_un_cheque_de_bordereau_sans_piece(self):
        self.assertIn("chèque de bordereau", self._refuse(_ecart(type_ecart="Delta paiement")))
        self.assertIn("chèque de bordereau", self._refuse(_ecart(flux="aramex")))
        self.assertIn("chèque de bordereau", self._refuse(_ecart(bon="")))

    def test_un_cheque_deja_passe_est_refuse(self):
        self.deja.return_value = "ACC-JV-2026-01290"
        self.assertIn("ACC-JV-2026-01290", self._refuse(_ecart()))

    def test_plus_que_ce_qui_manque_au_bordereau_est_refuse(self):
        self.credit.return_value = dict(self.credit.return_value, deja=4480.187, reste=0.0)
        self.assertIn("il ne manque que", self._refuse(_ecart()))

    def test_la_biat_est_refusee(self):
        self.credit.return_value = dict(self.credit.return_value, banque="BIAT")
        self.assertIn("Zitouna", self._refuse(_ecart()))

    def test_le_cheque_deja_passe_se_reconnait_a_sa_reference(self):
        mock.patch.stopall()
        with mock.patch.object(E.frappe, "db", new=mock.MagicMock()) as db:
            db.get_value.return_value = "ACC-JV-2026-01290"
            self.assertEqual(E._ecriture_hors_client({"flux": "cheque", "sous_type": "Sans pièce",
                                                      "suivi": "0072610", "bon": BON}), "ACC-JV-2026-01290")
            self.assertEqual(db.get_value.call_args[0][1], {"docstatus": 1, "cheque_no": "0072610 / BR:90029296"})
            db.get_value.reset_mock()
            self.assertIsNone(E._ecriture_hors_client({"flux": "aramex", "sous_type": "Sans pièce",
                                                       "suivi": "5133", "bon": ""}))
            db.get_value.assert_not_called()


class TestLeGeste(unittest.TestCase):
    def test_l_ecriture_est_validee_a_la_date_du_credit_et_cite_le_bordereau(self):
        src = inspect.getsource(E.resoudre_hors_client)
        self.assertIn('[{"account": banque, "debit": montant}, contrepartie]', src)
        self.assertIn('contrepartie = {"account": compte, "credit": montant}', src)
        self.assertIn("cheque_no=pending.reference_hors_client(e.suivi, e.bon)", src)
        self.assertIn('J.build_journal_entry(pending.COMPANY, x["date"]', src)
        self.assertIn("je.submit()", src)
        self.assertIn("_resoudre(e, RESOLUTION_HORS_CLIENT, [je.name]", src)
        self.assertIn('frappe.only_for(("System Manager", "Accounts Manager"))', src)

    def test_un_compte_client_est_renvoye_vers_l_ajustement(self):
        src = inspect.getsource(E.resoudre_hors_client)
        self.assertIn('if party_type == "Customer":', src)
        self.assertIn("« Ajustement »", src)

    def test_le_brouillon_refait_ne_rebloque_pas(self):
        src = inspect.getsource(E.persister)
        self.assertIn('deja = _ecriture_hors_client(e) if e.get("bloquant") else None', src)
        self.assertIn('"statut": "Résolu" if deja else', src)

    def test_la_resolution_est_dans_la_liste_du_champ(self):
        with open(os.path.join(RACINE, "bank_retenue_sync", "doctype", "brs_ecart_encaissement",
                               "brs_ecart_encaissement.json"), encoding="utf-8") as f:
            self.assertIn(E.RESOLUTION_HORS_CLIENT, f.read())


class TestLeBouton(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(RACINE, "public", "js", "encaissement_paiement.js"), encoding="utf-8") as f:
            cls.js = f.read()

    def test_le_bouton_n_apparait_que_sur_un_cheque_de_bordereau(self):
        self.assertIn("if (e.hors_client) {", self.js)
        self.assertIn('data-action="hors-client"', self.js)
        src = inspect.getsource(E.liste)
        self.assertIn('r.type_ecart == "Sans pièce" and (r.flux or "") == "cheque" and r.bon', src)

    def test_la_fenetre_appelle_les_deux_methodes(self):
        self.assertIn("bank_retenue_sync.encaissement.ecarts.preparer_hors_client", self.js)
        self.assertIn("bank_retenue_sync.encaissement.ecarts.resoudre_hors_client", self.js)

    def test_la_version_du_script_a_change(self):
        with open(os.path.join(RACINE, "hooks.py"), encoding="utf-8") as f:
            self.assertIn("encaissement_paiement.js?v=6", f.read())


if __name__ == "__main__":
    unittest.main()
