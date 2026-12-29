"""Paiements par carte de la société, hors site et sans appel au connecteur."""
from datetime import date
from itertools import permutations
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from bank_retenue_sync.api import mouvements
from bank_retenue_sync.bank import biat, classify as C, ecarts, registry, rules as R, solde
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
        self.assertEqual((c.statut, c.document_name), (C.STATUT_IDENTIFIE, "JE-RETOUR"))
        self.assertEqual((c.montant_document, c.ecart), (379, 0))
        self.assertIn("référence", c.raison)

    def test_credit_isole_rattache_ou_seulement_devine(self):
        cle = registry.movement_key(self.credit)
        ctx = C.LinkContext(pieces_cartes={cle: ("Journal Entry", "JE")})
        c, = C.classify([dict(self.credit, document_name="JE")], ctx)
        self.assertEqual((c.statut, c.document_name), (C.STATUT_A_VERIFIER, None))
        self.assertIn("remboursement", c.raison)
        ctx.liens_manuels[cle] = dict(pieces=[dict(doctype="Journal Entry", name="JE", docstatus=1, montant=379)])
        c, = C.classify([self.credit], ctx)
        self.assertEqual((c.statut, c.document_name, c.ecart), (C.STATUT_IDENTIFIE, "JE", 0))

    def test_bouton_creer_sur_un_credit_avec_ou_sans_reference_indexable(self):
        from bank_retenue_sync.encaissement.pending import COMPANY
        from bank_retenue_sync.expenses import journal
        from bank_retenue_sync.facturation import reglement

        compte = frappe._dict(company=COMPANY, root_type="Asset")
        doc = frappe._dict(self.credit, banque="Zitouna", statut=C.STATUT_A_VERIFIER)
        cle = registry.movement_key(doc)
        je = frappe._dict(name="JE", flags=frappe._dict(), insert=Mock(), submit=Mock())
        with patch.object(frappe, "db", Mock()) as db, patch.object(frappe, "get_doc", return_value=doc), \
                patch.object(frappe, "session", frappe._dict(user="test")), \
                patch.object(frappe.utils, "formatdate", return_value="10/12/2026"), \
                patch.object(reglement, "compte_de_la_banque", return_value="Banque"), \
                patch.object(journal, "build_journal_entry", return_value=je) as creer, \
                patch.object(registry, "marquer_lien") as lier:
            db.get_value.return_value = compte
            mouvements.ecrire_sans_piece(cle, "Compte", "Retour carte")
            je.submit.assert_called_once()
            self.assertEqual(creer.call_args.args[2][0], {"account": "Banque", "debit": 379})
            self.assertEqual(creer.call_args.kwargs["cheque_no"], doc.reference)
            lier.assert_not_called()
            ctx = C.LinkContext(je_par_reference={doc.reference: [je.name]}, je_sens_banque={je.name: (379, 0)})
            c, = C.classify([doc], ctx)
            self.assertEqual((c.statut, c.document_name), (C.STATUT_IDENTIFIE, je.name))
            doc.reference = ""
            cle = registry.movement_key(doc)
            mouvements.ecrire_sans_piece(cle, "Compte", "Retour carte")
            lier.assert_called_once_with(cle, [{"doctype": "Journal Entry", "name": je.name}], "Retour carte", "test")

    def test_credit_partiel_ne_prend_pas_l_achat_ni_une_piece_ambigue(self):
        ctx = C.LinkContext(je_par_reference={"FTTEST123": ["ACHAT"]}, je_sens_banque={"ACHAT": (0, 379)})
        credit = carte(11, credit=300)
        _, c = C.classify([self.debit, credit], ctx)
        self.assertEqual((c.statut, c.document_name), (C.STATUT_A_VERIFIER, None))
        ctx.je_par_reference["FTTEST123"].extend(["A", "B"])
        ctx.je_sens_banque.update(A=(300, 0), B=(300, 0))
        c, = C.classify([credit], ctx)
        self.assertEqual(c.statut, C.STATUT_A_VERIFIER)
        self.assertIn("plusieurs", c.raison)

    def test_trois_passages_la_piece_devinee_revient_au_second_essai(self):
        autre = carte(11, debit=379, reference="FTAUTRE")
        piece = dict(voucher_type="Journal Entry", voucher_no="JE", sens="Debit",
                     posting_date=self.debit["date"], montant=379, texte="Dépense carte")
        premier, = C.classify([self.debit], C.LinkContext(pieces=[piece]))
        self.assertEqual((premier.statut, premier.document_name), (C.STATUT_IDENTIFIE, "JE"))
        self.assertIn("montant et la date", premier.raison)
        ancien = {premier.cle: (premier.document_type, premier.document_name)}
        lien = dict(pieces=[dict(doctype="Journal Entry", name="JE", docstatus=1, montant=379)])
        for liens in ({}, {registry.movement_key(autre): lien}):
            ctx = C.LinkContext(pieces=[piece], pieces_cartes=ancien, liens_manuels=liens)
            a, b, retour = C.classify([vars(premier), autre, carte(11, credit=379)], ctx)
            self.assertEqual((b.statut, b.document_name), (C.STATUT_IDENTIFIE, "JE"))
            self.assertIn("à la main" if liens else "montant et la date", b.raison)
            for c in (a, retour):
                self.assertEqual((c.statut, c.document_name), (C.STATUT_IDENTIFIE, None))

    def test_une_reference_citee_cede_devant_le_choix_explicite_d_un_autre_debit(self):
        autre = carte(11, debit=379, reference="FTAUTRE")
        lien = dict(pieces=[dict(doctype="Journal Entry", name="JE", docstatus=1, montant=379)])
        ctx = C.LinkContext(je_par_reference={"FTTEST123": ["JE"]}, je_sens_banque={"JE": (0, 379)},
                            liens_manuels={registry.movement_key(autre): lien})
        a, b, retour = C.classify([self.debit, autre, self.credit], ctx)
        self.assertEqual(b.document_name, "JE")
        for c in (a, retour):
            self.assertEqual((c.statut, c.document_name), (C.STATUT_IDENTIFIE, None))

    def test_paire_prioritaire_sur_un_paiement_du_meme_montant(self):
        ctx = C.LinkContext(pe_bancaires=[
            dict(name="PE", posting_date=self.debit["date"], sens="debit", paid_amount=379)])
        a, b = C.classify([self.debit, self.credit], ctx)
        self.assertEqual((a.document_name, b.document_name, a.statut), (None, None, C.STATUT_IDENTIFIE))

    def test_piece_ou_lien_conserve_alerte_sur_les_deux_lignes(self):
        lien = dict(pieces=[dict(doctype="Journal Entry", name="JE-X", docstatus=1, montant=379)])
        for ctx in (C.LinkContext(liens_manuels={self.cle: lien}),
                    C.LinkContext(je_par_reference={"FTTEST123": ["JE-X"]}, je_brouillons={"JE-X"}),
                    C.LinkContext(je_par_reference={"FTTEST123": ["JE-X"]}, je_sens_banque={"JE-X": (0, 379)})):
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

    def test_confirmation_reserve_les_deux_cles_et_conserve_la_piece(self):
        autre = carte(9, debit=379)
        debit = dict(self.debit, cle="D", arbitrage_cb=dict(decision="confirmer", autre="C", pieces=["JE"]))
        credit = dict(self.credit, cle="C", arbitrage_cb=dict(decision="confirmer", autre="D", pieces=["JE"]))
        lien = dict(pieces=[dict(doctype="Journal Entry", name="JE", docstatus=1, montant=379)])
        ctx = C.LinkContext(liens_manuels={"D": lien})
        a, b, reste = C.classify([debit, credit, autre], ctx)
        self.assertEqual((a.document_name, b.document_name, reste.groupe), ("JE", None, None))
        for ligne in (a, b):
            self.assertEqual((ligne.statut, ligne.groupe), (C.STATUT_IDENTIFIE, R.GROUPE_ANNULATION_CB + "D"))
            self.assertIn("confirmée", ligne.raison)
            self.assertIn("JE", ligne.raison)
        self.assertEqual(C.sans_annulations_carte([debit, credit, autre])[0]["date"], autre["date"])
        lien["pieces"].append(dict(doctype="Journal Entry", name="JE2", docstatus=1, montant=10))
        for ligne in C.classify([debit, credit], ctx):
            self.assertEqual(ligne.statut, C.STATUT_A_VERIFIER)
            self.assertIn("JE2", ligne.raison)

    def test_separation_persistante_meme_sur_un_export_brut(self):
        cle = registry.movement_key(self.credit)
        debit = dict(self.debit, arbitrage_cb=dict(decision="separer", autre=cle))
        credit = dict(self.credit, arbitrage_cb=dict(decision="separer", autre=self.cle))
        self.assertEqual(len(C.sans_annulations_carte([debit, credit])), 2)
        with patch.object(registry, "registry_as_movements", return_value=[debit, credit]), \
                patch.object(C, "build_context", return_value=C.LinkContext()), \
                patch.object(registry, "apply_classifications", return_value={}) as ecrire, \
                patch.object(frappe, "db", Mock()):
            C.run(movements=[self.credit, self.debit])
        a, b = ecrire.call_args.args[0]
        for ligne in (a, b):
            self.assertIsNone(ligne.groupe)
            self.assertEqual(ligne.statut, C.STATUT_A_VERIFIER)
            self.assertEqual(ligne.arbitrage_cb["decision"], "separer")
        self.assertIn("séparé", a.raison)

    def test_classement_ancien_ne_remplace_pas_un_arbitrage_simultane(self):
        a, b = C.classify([self.debit, self.credit], C.LinkContext())
        with patch.object(frappe, "db", Mock()) as db:
            db.get_value.return_value = frappe._dict(arbitrage_cb='{"decision":"separer","autre":"C"}')
            self.assertEqual(registry.apply_classifications([a, b])["ignores"], 2)
            db.set_value.assert_not_called()

    def test_le_filtre_retrouve_une_piece_plus_de_45_jours_avant_le_credit(self):
        credit = dict(self.credit, date=date(2027, 2, 28))
        with patch.object(registry, "registry_as_movements", return_value=[self.debit, credit]), \
                patch.object(C, "build_context", return_value=C.LinkContext()) as contexte:
            C.run(date_from=credit["date"], movements=[credit], persist=False)
        self.assertEqual(contexte.call_args.args[1], self.debit["date"])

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
        ctx = C.LinkContext(pe_par_reference={"FTTEST123": ["PE-X"]})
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
                patch.object(registry, "apply_classifications", return_value={}) as ecrire:
            db.get_all.return_value = rows
            biat.classer_registre(_frais=False)
        a, b = ecrire.call_args.args[0]
        self.assertEqual((a["document_name"], b["document_name"]), ("JE-B", None))
        for c in (a, b):
            self.assertEqual(c["statut"], C.STATUT_A_VERIFIER)
            self.assertIn("JE-B", c["raison"])

    def test_biat_credit_isole_avec_ecriture_de_remboursement(self):
        ligne = dict(self.credit, cle="C", banque="BIAT", sens="Credit")
        ctx = {"ecritures_par_reference": {"FTTEST123": [{"name": "JE", "docstatus": 1}]},
               "ecritures_versement": [dict(name="JE", montant=379)]}
        with patch.object(registry, "liens_manuels", return_value={}):
            biat.contexte_cartes([ligne], ctx)
        c = biat.classer_ligne(ligne, ctx)
        self.assertEqual((c["statut"], c["document_name"]), (C.STATUT_IDENTIFIE, "JE"))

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

    def test_arrete_avant_et_apres_le_retour_de_la_banque(self):
        debut, fin = date(2026, 12, 31), date(2027, 1, 2)
        cs = C.classify([carte(31, debit=379), dict(self.credit, date=fin)], C.LinkContext())
        lignes = [frappe._dict(vars(c), sens="Debit" if c.debit else "Credit", montant=379) for c in cs]

        def lire(dt, filters, **kwargs):
            self.assertEqual(filters["banque"], "Zitouna")
            if "ecart" in filters:
                return []
            self.assertEqual(filters["groupe"][1], R.GROUPE_ANNULATION_CB + "%")
            return lignes if filters["groupe"][0] == "like" else []

        with patch.object(frappe, "db", Mock()) as db, patch.object(solde, "dernier_solde", return_value=None):
            db.get_all.side_effect = lire
            for arrete, montant in ((debut, 379), (date(2027, 1, 1), 379), (fin, 0), (None, 0)):
                db.sql.side_effect = [[(str(debut), str(fin))], [(379 - montant, 379)], [(0, 0)]]
                bilan = solde.decomposition_ecart(date_max=arrete)
                self.assertEqual(bilan["effet_attendu"], montant)
                self.assertEqual([r["cle"] for r in bilan["lignes"]], [cs[0].cle] if montant else [])
                if montant:
                    for texte in ("02/01/2027", "écart de date", "rien à saisir"):
                        self.assertIn(texte, bilan["lignes"][0]["raison"])

    def test_decision_abimee_ne_s_apparie_pas_et_ne_bloque_pas_le_lot(self):
        for valeur in ("{", "null", "[]", {}, {"autre": "C", "decision": "confirmer"},
                       {"autre": "C", "decision": "separer", "le": 123},
                       {"autre": "C", "decision": "confirmer", "pieces": "JE"}):
            debit = dict(self.debit, cle="D", arbitrage_cb=valeur)
            credit = dict(self.credit, cle="C", arbitrage_cb=valeur)
            self.assertFalse(C.apparier_annulations_carte([debit, credit]))
            for c in C.classify([debit, credit], C.LinkContext()):
                self.assertEqual(c.statut, C.STATUT_A_VERIFIER)
                self.assertIn("illisible", c.raison)
            c = biat.classer_ligne(dict(debit, banque="BIAT"), {})
            self.assertEqual(c["statut"], C.STATUT_A_VERIFIER)
            self.assertIn("illisible", c["raison"])

    def test_capture_exacte_ou_recalcul_jusqu_a_la_date_de_l_arrete(self):
        fin = date(2026, 12, 31)
        ancre = frappe._dict(name="S", solde_banque=500, date_solde=fin, derniere_operation=date(2026, 12, 28),
                             creation="2026-12-30 17:00:00")
        with patch.object(frappe, "db", Mock()) as db, patch.object(solde, "dernier_solde", return_value=ancre) as lire, \
                patch.object(solde, "solde_erpnext", return_value=300) as erp, \
                patch.object(solde, "_flux_arrete", return_value={"mouvements": 2, "net": -150}) as flux:
            db.sql.side_effect = [[(date(2026, 12, 1), fin)], [(0, 150)], [(0, 0)]] * 3
            db.get_all.return_value = []
            jour = solde.decomposition_ecart(fin)
            self.assertEqual(jour["ecart"], 50)
            self.assertEqual(jour["source_solde"]["ancre"], "jour")
            self.assertEqual(jour["source_solde"]["solde_calcule"], 350)
            flux.assert_called_once_with(ancre, fin, "jour")
            ancre.date_solde = date(2026, 12, 30)
            estime = solde.decomposition_ecart(fin)
            flux.assert_called_with(ancre, fin, "imports")
            erp.assert_called_with(fin)
            self.assertEqual(estime["source_solde"]["solde_calcule"], 350)
            self.assertEqual(estime["source_solde"]["date_capture"], "2026-12-30")
            self.assertEqual((estime["ecart"], estime["inexplique"]), (50, -200))
            lire.return_value = None
            sans = solde.decomposition_ecart(fin)
            self.assertIsNone(sans["ecart"])
            self.assertIsNone(sans["inexplique"])

    def test_arrete_priorite_des_captures_et_heures_d_import(self):
        import sqlite3

        fin = date(2026, 12, 31)
        base = sqlite3.connect(":memory:")
        self.addCleanup(base.close)
        base.row_factory = sqlite3.Row
        base.executescript("""
            create table `tabBRS Solde Bancaire` (
                name, banque, date_solde, creation, solde_banque, derniere_operation, capture_datetime,
                solde_erpnext, ecart, type_solde, concordance, compte);
            create table `tabBRS Bank Movement` (banque, date, creation, credit, debit);
            insert into `tabBRS Bank Movement` values
                ('Zitouna','2026-12-30','2026-12-30 17:00:00',100,0),
                ('Zitouna','2026-12-30','2026-12-30 17:00:01',1000,0),
                ('Zitouna','2026-12-31','2026-12-31 23:59:59',0,200),
                ('Zitouna','2026-12-31','2027-01-01 00:00:00',99,0),
                ('Zitouna','2027-01-01','2027-01-01 05:00:00',0,12),
                ('Zitouna','2027-01-01','2027-01-01 05:00:01',30,0),
                ('BIAT','2027-01-01','2027-01-01 04:00:00',500,0);
        """)

        def lire(requete, valeurs, as_dict=False):
            rows = base.execute(requete % {k: ":" + k for k in valeurs}, {k: str(v) for k, v in valeurs.items()})
            return [frappe._dict(r) if as_dict else tuple(r) for r in rows]

        def capture(nom, heure, montant, operation=None, banque="Zitouna"):
            base.execute("""insert into `tabBRS Solde Bancaire`
                (name, banque, date_solde, creation, solde_banque, derniere_operation) values (?,?,?,?,?,?)""",
                         (nom, banque, heure[:10], heure, montant, operation))

        with patch.object(frappe, "db", Mock()) as db:
            db.sql.side_effect = lire
            db.get_all.return_value = []
            capture("trop tard", "2027-01-02 07:00:00", 600)
            capture("autre banque", "2026-12-31 20:00:00", 500, banque="BIAT")
            self.assertIsNone(solde.solde_derive(fin))
            capture("avant", "2026-12-30 17:00:00", 300)
            estime = solde.solde_derive(fin)
            self.assertEqual((estime["ancre"], estime["mouvements_ajoutes"], estime["solde_calcule"]),
                             ("imports", 2, 1100))
            capture("tardive", "2027-01-01 07:00:00", 1200)
            capture("matin", "2027-01-01 05:00:00", 1088)
            estime = solde.solde_derive(fin)
            self.assertEqual((estime["ancre"], estime["capture"], estime["net_ajoute"], estime["solde_calcule"]),
                             ("lendemain", "matin", 12, 1100))
            capture("veille incluse", "2027-01-01 04:00:00", 1100, "2026-12-31")
            self.assertEqual(solde.solde_derive(fin)["mouvements_ajoutes"], 0)
            capture("midi", "2026-12-31 12:00:00", 800)
            capture("soir", "2026-12-31 17:00:00", 1100)
            base.execute("insert into `tabBRS Bank Movement` values ('Zitouna','2027-01-04','2027-01-01 04:00:00',80,0)")
            estime = solde.solde_derive(fin)
            self.assertEqual((estime["capture"], estime["solde_calcule"]), ("veille incluse", 1020))
            base.execute("delete from `tabBRS Solde Bancaire` where date_solde > '2026-12-31'")
            estime = solde.solde_derive(fin)
            self.assertEqual((estime["ancre"], estime["capture"], estime["mouvements_ajoutes"], estime["solde_calcule"]),
                             ("jour", "soir", 2, 999))

    def test_api_au_jour_demande_et_non_au_solde_brut_du_lendemain(self):
        import inspect

        ancre = frappe._dict(name="S", solde_banque=500, date_solde=date(2027, 1, 1))
        fin = date(2026, 12, 31)
        source = {"ancre": "lendemain", "solde_capture": 500, "solde_calcule": 400}
        with patch.object(mouvements, "_guard"), patch.object(solde, "dernier_solde", return_value=ancre), \
                patch.object(solde, "solde_erpnext", return_value=300) as erp, patch.object(solde, "flux_registre"), \
                patch.object(solde, "decomposition_ecart", return_value={"source_solde": source}) as decomposer, \
                patch.object(solde, "historique", return_value=[]), patch.object(solde, "ecart_par_categorie"), \
                patch.object(ecarts, "ecart_net", side_effect=lambda v: v), patch.object(ecarts, "ecart_ouverture"), \
                patch.object(ecarts, "projection_ecart"), patch("bank_retenue_sync.bank.monetique.pret", return_value=False):
            bilan = inspect.unwrap(mouvements.get_solde)(date_max=fin)
        erp.assert_called_once_with(fin)
        decomposer.assert_called_once_with(date_max=fin, ancre=ancre)
        self.assertEqual(bilan["banque"], 400)
        self.assertEqual(bilan["ecart"], 100)
        self.assertEqual(bilan["releve"]["solde_banque"], 500)
        self.assertEqual(bilan["derive"], source)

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
