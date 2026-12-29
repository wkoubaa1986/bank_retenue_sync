"""Paiements par carte de la société, hors site et sans appel au connecteur."""
from datetime import date
from itertools import permutations
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from bank_retenue_sync.api import mouvements
from bank_retenue_sync.bank import biat, classify as C, ecarts, registry, rules as R
from bank_retenue_sync.expenses import audit, engine, fees, pertes


def carte(jour=10, debit=0.0, credit=0.0, **kw):
    return dict({"date": date(2026, 12, jour), "operation": "REGLEMENT CB 1012BOUTIQUE",
                 "reference": "FTTEST123", "debit": debit, "credit": credit}, **kw)


class TestAnnulationCarte(TestCase):
    def setUp(self):
        self.enterContext(patch.object(frappe, "get_system_settings", return_value=None))
        self.debit = carte(debit=379.0)
        self.credit = carte(credit=379.0)
        self.cle = registry.movement_key(self.debit)

    def test_paire_du_jour_visible_sans_piece_ni_ecart(self):
        lignes = [self.debit, self.credit]
        for c in C.classify(lignes, C.LinkContext()):
            self.assertEqual((c.statut, c.document_name, c.document_type, c.ecart),
                             (C.STATUT_IDENTIFIE, None, None, 0))
            self.assertEqual(c.groupe, R.GROUPE_ANNULATION_CB + self.cle)
            self.assertIn("recrédité" if c.debit else "débit", c.raison)
            for texte in ("379,000", "10/12/2026", "FTTEST123", "Rien à comptabiliser"):
                self.assertIn(texte, c.raison)
        self.assertEqual(self.debit, carte(debit=379.0))

    def test_rejeu_et_credit_plus_tard_quel_que_soit_l_ordre(self):
        ctx = C.LinkContext()
        self.assertEqual(C.classify([self.debit], ctx)[0].statut, C.STATUT_A_VERIFIER)
        credit = carte(22, credit=379.0, operation="Règlement C.B. commerçant", reference=" fttest123 ")
        autre = carte(9, debit=379.0, reference="FTAUTRE")
        for lignes in permutations([self.debit, autre, credit]):
            cs = {c.cle: c for c in C.classify(lignes, ctx)}
            self.assertEqual(cs[registry.movement_key(autre)].statut, C.STATUT_A_VERIFIER)
            self.assertIn("22/12/2026", cs[self.cle].raison)
            self.assertIn("10/12/2026", cs[registry.movement_key(credit)].raison)
            self.assertEqual(sum(c.statut == C.STATUT_IDENTIFIE for c in cs.values()), 2)

    def test_un_debit_une_seule_fois_et_le_plus_ancien_d_abord(self):
        autre = carte(11, debit=379.0)
        premier = carte(12, credit=379.0)
        suivant = carte(13, credit=379.0)
        for liste in ([autre, premier, self.debit], [suivant, premier, self.debit]):
            a, b, d = C.classify(liste, C.LinkContext())
            self.assertEqual((a.statut, b.statut, d.statut),
                             (C.STATUT_A_VERIFIER, C.STATUT_IDENTIFIE, C.STATUT_IDENTIFIE))
            self.assertEqual(b.groupe, d.groupe)

    def test_deux_debits_identiques_du_meme_jour(self):
        a, b, c = C.classify([self.debit, dict(self.debit), self.credit], C.LinkContext())
        self.assertEqual(b.cle, self.cle + "-2")
        self.assertEqual(a.groupe, c.groupe)
        self.assertEqual(b.statut, C.STATUT_A_VERIFIER)

    def test_refus_au_millime_pres_et_sans_reference(self):
        for modif in (dict(credit=378.999), dict(credit=379.001), dict(credit=200.0),
                      dict(reference="FTTEST124"), dict(banque="BIAT"), dict(date=date(2026, 12, 9))):
            with self.subTest(modif=modif):
                cs = C.classify([self.debit, dict(self.credit, **modif)], C.LinkContext())
                self.assertTrue(all(c.statut == C.STATUT_A_VERIFIER for c in cs))
                self.assertIn("remboursement", cs[1].raison)
        for modif in (dict(reference="  "), dict(date=None)):
            self.assertFalse(C.apparier_annulations_carte([dict(m, **modif) for m in (self.debit, self.credit)]))

    def test_les_deux_libelles_doivent_etre_des_reglements_cb(self):
        for op in ("VIR TN", "COMMISSION REGLEMENT CB", "REM COMMERCANT NAT", "REGLEMENT CHEQUE 1234567"):
            self.assertFalse(C.apparier_annulations_carte([self.debit, dict(self.credit, operation=op)]))
            self.assertFalse(C.apparier_annulations_carte([dict(self.debit, operation=op), self.credit]))

    def test_credit_seul_sans_rapprochement_par_montant(self):
        ctx = C.LinkContext(
            pe_bancaires=[dict(sens="credit", name="PE", posting_date=self.credit["date"], paid_amount=379)],
            pieces=[dict(sens="Credit", voucher_no="JE", voucher_type="Journal Entry",
                         posting_date=self.credit["date"], montant=379, texte="")])
        c, = C.classify([self.credit], ctx)
        self.assertEqual((c.statut, c.regle, c.document_name), (C.STATUT_A_VERIFIER, R.REGLE_CREDIT_CB, None))
        self.assertIn("remboursement", c.raison)
        self.assertNotIn("inconnu", c.raison)

    def test_credit_isole_avec_piece_de_remboursement_ici_seulement(self):
        ctx = C.LinkContext(je_par_reference={"FTTEST123": ["JE-ACHAT", "JE-RETOUR"]},
                            je_sens_banque={"JE-ACHAT": (0, 379), "JE-RETOUR": (379, 0)})
        c, = C.classify([self.credit], ctx)
        self.assertEqual((c.statut, c.document_name), (C.STATUT_A_VERIFIER, "JE-RETOUR"))

    def test_paire_prioritaire_sur_un_paiement_du_meme_montant(self):
        ctx = C.LinkContext(pe_bancaires=[
            dict(name="PE", posting_date=self.debit["date"], sens="debit", paid_amount=379)])
        a, b = C.classify([self.debit, self.credit], ctx)
        self.assertEqual((a.document_name, b.document_name, a.statut), (None, None, C.STATUT_IDENTIFIE))

    def test_piece_ou_lien_conserve_alerte_sur_les_deux_lignes(self):
        lien = dict(pieces=[dict(doctype="Journal Entry", name="JE-X", docstatus=1, montant=379)])
        for ctx in (C.LinkContext(liens_manuels={self.cle: lien}),
                    C.LinkContext(je_par_reference={"FTTEST123": ["JE-X"]}, je_brouillons={"JE-X"}),
                    C.LinkContext(pieces_cartes={self.cle: ("Journal Entry", "JE-X")})):
            a, b = C.classify([self.debit, self.credit], ctx)
            self.assertEqual((a.document_name, b.document_name), ("JE-X", None))
            for c in (a, b):
                self.assertEqual((c.statut, c.ecart), (C.STATUT_A_VERIFIER, 0))
                self.assertIn("JE-X", c.raison)
                self.assertIn("annuler", c.raison)
                self.assertNotIn("Rien à comptabiliser", c.raison)
        self.assertEqual(lien["pieces"][0]["docstatus"], 1)

    def test_ancienne_piece_conservee_seulement_si_active(self):
        row = frappe._dict(name=self.cle, document_name="JE-X", document_type="Journal Entry")
        with patch.object(frappe, "db", Mock()) as db, patch.object(frappe, "get_all") as pieces:
            db.get_all.return_value = [row]
            pieces.return_value = ["JE-X"]
            self.assertEqual(C.pieces_cartes([self.cle]), {self.cle: ("Journal Entry", "JE-X")})
            self.assertEqual(pieces.call_args.kwargs["filters"]["docstatus"], ["<", 2])
            pieces.return_value = []
            self.assertEqual(C.pieces_cartes([self.cle]), {})

    def test_un_lien_perime_se_detache_a_la_main(self):
        lien = dict(pieces=[dict(doctype="Journal Entry", name="JE-X", docstatus=2)])
        ctx = C.LinkContext(liens_manuels={self.cle: lien})
        for c in C.classify([self.debit, self.credit], ctx):
            self.assertEqual(c.statut, C.STATUT_A_VERIFIER)
            self.assertIn("détacher", c.raison)
            self.assertNotIn("à annuler", c.raison)

    def test_paiement_reference_sur_le_debit(self):
        pe = dict(name="PE-X", reference_no="FTTEST123", sens="debit", paid_amount=379)
        ctx = C.LinkContext(pe_bancaires=[pe])
        a, b = C.classify([self.debit, self.credit], ctx)
        self.assertEqual((a.document_name, b.document_name), ("PE-X", None))
        self.assertEqual((a.statut, b.statut), (C.STATUT_A_VERIFIER, C.STATUT_A_VERIFIER))

    def test_la_fenetre_du_credit_reclasse_aussi_son_debit_et_lui_seul(self):
        credit = carte(26, credit=379.0)
        tous = [self.debit, carte(11, debit=379.0, reference="AUTRE"), credit]
        with patch.object(registry, "registry_as_movements", side_effect=[[credit], tous]), \
                patch.object(C, "build_context", return_value=C.LinkContext()), \
                patch.object(registry, "apply_classifications", return_value={}) as ecrire, \
                patch.object(frappe, "db", Mock()):
            C.run(date_from=credit["date"])
        cs = ecrire.call_args.args[0]
        self.assertEqual({c.cle for c in cs}, {self.cle, registry.movement_key(credit)})
        self.assertTrue(all(c.statut == C.STATUT_IDENTIFIE for c in cs))

    def test_la_fenetre_ne_reutilise_pas_un_debit_deja_annule(self):
        second = carte(26, credit=379.0)
        with patch.object(registry, "registry_as_movements", return_value=[self.debit, self.credit, second]), \
                patch.object(C, "build_context", return_value=C.LinkContext()):
            bilan = C.run(date_from=second["date"], movements=[second], persist=False)
        self.assertEqual(bilan["mouvements"], 1)
        self.assertIn(C.STATUT_A_VERIFIER, bilan["kpi"]["credit"])

    def test_export_incremental_credit_hors_registre_et_debit_deja_lie(self):
        ctx = C.LinkContext(pieces_cartes={self.cle: ("Payment Entry", "PE-X")})
        with patch.object(registry, "registry_as_movements", return_value=[self.debit]), \
                patch.object(C, "build_context", return_value=ctx), \
                patch.object(registry, "apply_classifications", return_value={}) as ecrire, \
                patch.object(frappe, "db", Mock()):
            C.run(movements=[carte(26, credit=379.0)])
        cs = ecrire.call_args.args[0]
        self.assertEqual(len(cs), 2)
        self.assertTrue(all(c.statut == C.STATUT_A_VERIFIER and "PE-X" in c.raison for c in cs))

    def test_biat_reclasse_aussi_la_paire_et_preserve_la_piece(self):
        rows = [frappe._dict(m, cle=k, banque="BIAT", sens=sens) for m, k, sens in (
            (self.debit, "D", "Debit"), (self.credit, "C", "Credit"))]
        ctx = {"ecritures_par_reference": {"FTTEST123": [{"name": "JE-B"}]}}
        with patch.object(frappe, "db", Mock()) as db, patch.object(biat, "charger_contexte", return_value=ctx), \
                patch.object(registry, "liens_manuels", return_value={}), \
                patch.object(C, "pieces_cartes", return_value={}), \
                patch.object(registry, "apply_classifications", return_value={}) as ecrire:
            db.get_all.return_value = rows
            biat.classer_registre(_frais=False)
        a, b = ecrire.call_args.args[0]
        self.assertEqual((a["document_name"], b["document_name"]), ("JE-B", None))
        for c in (a, b):
            self.assertEqual(c["statut"], C.STATUT_A_VERIFIER)
            self.assertIn("JE-B", c["raison"])

    def test_aucun_frais_ni_depense_ni_ecart_artificiel(self):
        lignes = [self.debit, self.credit]
        ctx = C.LinkContext()
        cs = C.classify(lignes, ctx)
        self.assertEqual(len(ecarts._groupes_de_rapprochement([vars(c) for c in cs], [])), 1)
        self.assertEqual(sum(c.credit - c.debit for c in cs), 0)
        self.assertFalse(fees.group_daily_fees(lignes))
        self.assertFalse(pertes.ecarts_du_releve(lignes, pe_finder=lambda ref: {"paid_amount": 380}))
        self.assertFalse(any(audit.audit_depenses(lignes, ctx, rows=[]).values()))
        with patch.object(engine, "load_rules", return_value=[{"cle": "CB", "montant": 379}]), \
                patch.object(engine, "process_rule", return_value=[]) as traiter:
            engine.process_all_rules(lignes, context=ctx)
            self.assertEqual(traiter.call_args.args[1], [])
        self.assertEqual(C.sans_annulations_carte([vars(cs[0])]), [])

    def test_credit_de_paire_avec_piece_interdit_une_nouvelle_ecriture(self):
        ctx = C.LinkContext(je_par_reference={"FTTEST123": ["JE-X"]})
        _, c = C.classify([self.debit, self.credit], ctx)
        with patch.object(frappe, "throw", side_effect=ValueError) as refus, self.assertRaises(ValueError):
            mouvements._sans_piece(frappe._dict(vars(c)))
        self.assertIn("annulé", refus.call_args.args[0])

    def test_les_banques_ne_partagent_ni_paire_ni_piece(self):
        debit = dict(self.debit, banque="BIAT", cle="b1")
        credit = dict(self.credit, banque="BIAT", cle="b2")
        lignes = [self.debit, credit, debit, self.credit]
        paires = C.apparier_annulations_carte(lignes)
        self.assertEqual(paires["b1"]["cle"], "b2")
        self.assertEqual(paires[self.cle]["cle"], registry.movement_key(self.credit))
        self.assertFalse(biat.candidats_tpe([credit]))
        for m in (debit, credit):
            c = biat.classer_ligne(m, {"annulations_cb": paires})
            self.assertEqual((c["statut"], c["document_name"]), (C.STATUT_IDENTIFIE, None))
