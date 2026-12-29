"""Terminal Zitouna. Données fictives, sans site, courriel ni service bancaire."""
from datetime import date
from itertools import combinations
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from bank_retenue_sync.bank import classify as C, monetique as M, rules, tpe_zitouna as Z
from bank_retenue_sync.expenses import fees, journal


def credit(cle="C", brut=310, ref="FT-A", jour=28):
    return dict(cle=cle, date=date(2026, 12, jour), operation="REM COMMERCANT NAT 28120000",
                reference=ref, banque="Zitouna", credit=brut, debit=0)


def frais(ref="FT-A", montant=4.651):
    return dict(credit("D", 0, ref), operation="COMMISSION SUR REMISE AC-000001", debit=montant)


def paiement(nom, montant, jour=25):
    return frappe._dict(name=nom, montant=montant, date=date(2026, 12, jour),
                        client="Client", reference="123456-")


LIBRES = [paiement("A", 169), paiement("B", 141, 26), paiement("C", 234, 28)]


class Releve(TestCase):
    def setUp(self):
        self.enterContext(patch.object(frappe, "get_system_settings", return_value=None))

    def test_credit_seul_attend_le_rapprochement(self):
        c, = C.classify([credit()], C.LinkContext())
        self.assertEqual((c.statut, c.regle, c.categorie), (C.STATUT_A_VERIFIER, "remise_tpe", "encaissement"))
        self.assertIsNone(c.document_name)
        self.assertTrue(c.groupe)
        self.assertIn("Cartes", c.raison)

    def test_libelles_encadres(self):
        self.assertEqual(rules.find_rule(dict(credit(), operation=" Rem Commerçant   NAT 0101")).key, "remise_tpe")
        for m in (dict(credit(), banque="BIAT"), dict(credit(), debit=1, credit=0),
                  dict(credit(), operation="REM COMMERCANT INTERNATIONAL"),
                  dict(credit(), operation="VIR REM COMMERCANT NAT 1"), dict(frais(), banque="BIAT")):
            self.assertNotIn(getattr(rules.find_rule(m), "key", None), ("remise_tpe", "com_tpe"))

    def test_commission_par_reference_et_frais_du_mois(self):
        cle = fees.cle_mensuelle(fees.periode_de(credit()["date"]))
        ctx = C.LinkContext(cheque_no_index={cle: "JE-FRAIS"})
        lignes = [credit("autre", 100, "AUTRE"), frais(), credit(),
                  dict(frais("REF", 30), cle="T", operation="COMM TRANSACTION TPE")]
        _, com, _, fixe = C.classify(lignes, ctx)
        self.assertEqual(com.regle, "com_tpe")
        self.assertIn("FT-A", com.raison)
        self.assertIn("1,50 %", com.raison)
        self.assertIn("310,000", com.raison)
        self.assertEqual(fixe.regle, "frais_tpe")
        self.assertNotIn("%", fixe.raison)
        for c in (com, fixe):
            self.assertEqual((c.document_name, c.categorie, c.action),
                             ("JE-FRAIS", "frais_bancaires", rules.ACTION_AGREGAT))
        self.assertEqual(fees.group_daily_fees(lignes)[0].total_commission, 34.651)

    def test_reference_absente_multiple_ou_autre_banque(self):
        for lignes in ([credit(), frais("FT-B")], [credit(ref=""), frais("")],
                       [credit(), frais(), credit("autre")], [credit(), frais(), frais()],
                       [credit(), dict(frais(), banque="BIAT")]):
            self.assertEqual(Z.commissions(lignes), {})

    def test_commission_tardive(self):
        self.assertEqual(Z.commissions([frais(), credit()])["D"]["taux"], 1.5)
        self.assertIsNone(Z.proposer([credit()], LIBRES)[0]["commission"])
        self.assertEqual(Z.proposer([credit(), frais()], LIBRES)[0]["commission"], 4.651)

    def test_statut_de_la_piece_et_controle_du_montant(self):
        for statut, brut, attendu in [(1, 310, C.STATUT_IDENTIFIE), (0, 310, C.STATUT_IDENTIFIE_BROUILLON),
                                      (2, 310, C.STATUT_A_VERIFIER), (1, 310.001, C.STATUT_A_VERIFIER)]:
            fiche = dict(name="F", ecriture="JE", brut=brut, docstatus=statut)
            c = C.classify_one(credit(), C.LinkContext(remises_tpe={"C": fiche}))
            self.assertEqual(c.statut, attendu)
            self.assertEqual(c.document_name, "F" if attendu == C.STATUT_A_VERIFIER else "JE")

    def test_piece_anterieure_protegee(self):
        c = C.classify_one(credit(), C.LinkContext(pieces_cartes={"C": ("Journal Entry", "JE")}))
        self.assertEqual(c.document_name, "JE")
        self.assertFalse(Z.proposer([dict(credit(), document_name="JE")], LIBRES)[0]["choix"])


class Sommes(TestCase):
    def test_deux_credits_et_trois_paiements(self):
        a, b = Z.proposer([credit(), credit("C2", 234, "FT-B", 29), frais(), frais("FT-B", 3.511)], LIBRES)
        self.assertEqual((a["choix"], b["choix"]), (["A", "B"], ["C"]))
        self.assertEqual((a["taux"], b["taux"]), (1.5, 1.5))
        self.assertNotIn("C", [p.name for p in a["candidats"]])

    def test_aucun_ou_trop_tard(self):
        for libres in ([], [paiement("X", 310, 28)], [paiement("X", 310, 29)], [paiement("X", 0)]):
            r, = Z.proposer([credit()], libres)
            self.assertFalse(r["choix"])
            self.assertFalse(r["candidats"])

    def test_exact_au_millime(self):
        for v, attendu in ((140.999, []), (141.001, []), (141, ["A", "B"])):
            self.assertEqual(Z.proposer([credit()], [LIBRES[0], paiement("B", v)])[0]["choix"], attendu)
        r, = Z.proposer([credit(brut=0.3)], [paiement("A", 0.1), paiement("B", 0.2)])
        self.assertEqual(r["choix"], ["A", "B"])

    def test_deux_sommes_choix_manuel_recontrole(self):
        r, = Z.proposer([credit()], LIBRES + [paiement("D", 310)])
        self.assertEqual(r["choix"], [])
        self.assertEqual([p.name for p in Z.selection(r, ["D"])], ["D"])
        self.assertEqual([p.name for p in Z.selection(r, ["B", "A"])], ["A", "B"])
        for noms in (None, [], ["X"], ["A"], ["A", "B", "X"], ["D", "D"], "D", [{}]):
            self.assertFalse(Z.selection(r, noms))

    def test_deux_paiements_du_meme_montant(self):
        r, = Z.proposer([credit()], [paiement("D", 310), paiement("E", 310)])
        self.assertFalse(r["choix"])
        self.assertIn("Plusieurs", r["raison"])

    def test_paiements_proposes_dans_deux_blocs_total_revalide(self):
        a, b = Z.proposer([credit(), credit("C2", 234, "FT-B", 29)], LIBRES)
        self.assertEqual(len(Z.selection(a, ["A", "B"])), 2)
        self.assertEqual({p.name for p in b["candidats"]}, {"A", "B", "C"})
        self.assertFalse(Z.selection(b, ["A", "B"]))
        self.assertEqual(Z.selection(b, ["C"]), [LIBRES[2]])

    def test_deux_remises_en_concurrence_meme_si_une_est_ambigue(self):
        for bruts in ([310, 310], [310, 141]):
            for libres in (LIBRES, LIBRES + [paiement("D", 310)]):
                rs = Z.proposer([credit(brut=bruts[0]), credit("C2", bruts[1], "FT-B", 29)], libres)
                self.assertFalse(any(r["choix"] for r in rs))

    def test_pris_par_autre_remise_ou_arbitrage(self):
        self.assertEqual(Z.proposer([credit()], LIBRES, {"B"})[0]["choix"], [])
        for champ in ("lien_manuel", "ignore_manuel", "traite"):
            self.assertFalse(Z.proposer([dict(credit(), **{champ: 1})], LIBRES))
        r, = Z.proposer([credit(ref="")], LIBRES)
        self.assertFalse(Z.selection(r, ["A", "B"]))

    def test_trop_de_sommes_ne_produit_pas_de_fausse_unicite(self):
        libres = [paiement(str(i), 2 ** i) for i in range(18)]
        r, = Z.proposer([credit(brut=2 ** 18 - 1)], libres)
        self.assertFalse(r["choix"])
        self.assertEqual(len(r["candidats"]), 18)

    def test_comparaison_a_toutes_les_parties(self):
        libres = [paiement(str(i), v) for i, v in enumerate([1, 3, 5, 5, 17, 19, 20])]
        for brut in range(1, 75):
            parties = [{p.name for p in choix} for n in range(1, len(libres) + 1)
                       for choix in combinations(libres, n) if sum(p.montant for p in choix) == brut]
            self.assertEqual(Z._combinaisons(libres, brut * 1000), (min(len(parties), 2), set().union(*parties)))


class DeuxTerminaux(TestCase):
    def test_nom_de_fiche_distinct(self):
        self.assertEqual(M.nom_remise("2026-12-28", "", "FT-A", Z.BANQUE), "TPE-Zitouna-20261228-00-FT-A")
        self.assertEqual(M.nom_remise("2026-12-28", "", "FT-A"), "TPE-BIAT-20261228-00-FT-A")

    def test_biat_sans_prise_par_le_montant_seul(self):
        t = dict(autorisation="123456", montant=100, date_achat="2026-12-24")
        p = dict(paiement("P", 100), carte=True)
        for candidats, pris, nom in [([p], set(), "P"), ([p], {"P"}, None),
                                     ([dict(p, reference="999999")], set(), None),
                                     ([p, dict(p, name="P2")], set(), None)]:
            reponse, = M.rapprocher_transactions([t], candidats, pris, deux_terminaux=True)
            self.assertEqual(reponse["paiement"], nom)

    def test_autorisation_biat_en_attente(self):
        db = Mock()
        db.sql.side_effect = [[frappe._dict(autorisation="0123456", date_achat=LIBRES[0].date)], []]
        with patch.object(frappe, "db", db):
            r, = Z.a_rapprocher([credit()], {}, LIBRES)
        self.assertFalse(r["choix"])
        self.assertFalse(r["candidats"])

    def test_avis_ou_transaction_biat_sans_paiement(self):
        avis = frappe._dict(brut=310, date_traitement=date(2026, 12, 27))
        t = frappe._dict(autorisation="999999", date_achat=LIBRES[0].date, montant=169)
        for lignes in (([t], []), ([], [avis])):
            db = Mock()
            db.sql.side_effect = lignes
            with patch.object(frappe, "db", db):
                r, = Z.a_rapprocher([credit()], {}, LIBRES)
            self.assertFalse(r["choix"])
            self.assertIn("BIAT", r["raison"])

    def test_collecte_biat_indisponible_ou_ecriture_en_echec(self):
        from bank_retenue_sync.tasks import daily

        with patch.object(Z, "traiter", side_effect=ValueError), patch.object(daily, "frappe", Mock()) as site:
            self.assertIn("différé", daily._passage_tpe_zitouna({"cartes_non_lues": "illisible"}))
            Z.traiter.assert_not_called()
            self.assertIn("erreur", daily._passage_tpe_zitouna({"cartes": 1}))
            site.db.rollback.assert_called_once()
            site.db.commit.assert_not_called()

    def test_relecture_sous_verrou(self):
        r, = Z.proposer([credit()], LIBRES)
        db = Mock()
        db.get_value.return_value = frappe._dict(credit())
        actuels = [frappe._dict(name=p.name, docstatus=1, company=Z.COMPANY, payment_type="Receive",
                                paid_to="Attente", received_amount=p.montant, posting_date=p.date,
                                reference_no=p.reference, mode_of_payment="Carte") for p in LIBRES[:2]]
        with patch.object(frappe, "db", db), patch.object(M, "verrouiller_paiements", return_value=actuels), \
                patch.object(M, "_pris_ailleurs", return_value=set()) as pris:
            self.assertTrue(Z._controler(r, LIBRES[:2], "Attente"))
            pris.return_value = {"A"}
            self.assertFalse(Z._controler(r, LIBRES[:2], "Attente"))
            pris.return_value = set()
            for champ, valeur in (("paid_to", "Autre"), ("docstatus", 2), ("mode_of_payment", "Chèque"),
                                  ("payment_type", "Pay"), ("received_amount", 169.001)):
                with patch.dict(actuels[0], {champ: valeur}):
                    self.assertFalse(Z._controler(r, LIBRES[:2], "Attente"))

    def test_ecriture_par_paiement_commission_hors_remise(self):
        class Doc(frappe._dict):
            def insert(self, ignore_permissions=False):
                self.name = "JE" if self.get("accounts") else "F"

            def append(self, key, value):
                self.setdefault(key, []).append(value)

            def submit(self):
                self.docstatus = 1

        fiche, je = Doc(), Doc(docstatus=0)
        r, = Z.proposer([credit(), frais()], LIBRES)
        with patch.object(frappe, "new_doc", side_effect=[fiche, je]), patch.object(frappe, "db", Mock()) as db, \
                patch.object(journal, "_auto_submit_enabled", return_value=True), patch.object(fees, "date_ecriture"):
            db.exists.return_value = False
            res = Z._enregistrer(r, LIBRES[:2], "Attente", False)
        self.assertEqual((fiche.banque, fiche.commission, fiche.net), ("Zitouna", 4.651, 305.349))
        self.assertEqual([t["paiement"] for t in fiche.transactions], ["A", "B"])
        self.assertTrue(res["soumise"])
        self.assertEqual(je.cheque_no, fiche.name)
        self.assertEqual([(a["account"], a["debit_in_account_currency"], a["credit_in_account_currency"])
                          for a in je.accounts], [(Z.BANK_ACCOUNT, 310, 0), ("Attente", 0, 169), ("Attente", 0, 141)])


class Suivi(TestCase):
    def test_notification_persistante_et_commentaire_sans_gestionnaire_connecte(self):
        doc = frappe._dict(name="F", a_signaler="Écriture refusée <motif>", add_comment=Mock())
        with patch("bank_retenue_sync.bank.cartes._destinataires", return_value=["A", "B"]), \
                patch.object(frappe, "get_doc") as creer:
            Z.alerter(doc)
        doc.add_comment.assert_called_once()
        self.assertIn("&lt;motif&gt;", doc.add_comment.call_args.args[1])
        self.assertEqual(creer.return_value.insert.call_count, 2)
        for appel, user in zip(creer.call_args_list, ["A", "B"]):
            avis = appel.args[0]
            self.assertEqual((avis["doctype"], avis["for_user"], avis["document_type"], avis["document_name"]),
                             ("Notification Log", user, M.DOCTYPE, "F"))
            self.assertIn("Écriture refusée", avis["subject"])

    def test_bandeau_orange_jusqua_la_reprise_y_compris_si_piece_validee(self):
        db = Mock()
        fiche = dict(banque="Zitouna", etat=M.ETAT_CREDITEE, controle=M.BON, ecriture="JE", a_signaler="Refus")
        db.get_all.side_effect = [[fiche], [], [dict(fiche, controle=M.A_SIGNALER, ecriture=None)], [], [], []]
        with patch.object(frappe, "db", db), patch.object(M, "_debut_suivi"), \
                patch.object(M, "paiements_sans_releve", return_value=[]), patch.object(frappe.utils, "getdate"):
            for _ in range(2):
                bilan = M.resume()
                self.assertEqual(bilan["a_signaler"], 1)
                self.assertIn("1 chez Zitouna", bilan["phrase"])
            self.assertFalse(M.resume()["a_signaler"])
        self.assertNotIn("date_traitement", db.get_all.call_args_list[0].kwargs["filters"])

    def test_solde_des_deux_banques_et_banque_inconnue(self):
        affectes = [{"banque": "BIAT", "montant": 32.99}, {"banque": "Zitouna", "montant": 1.01}]
        v = M.ventiler_attente(LIBRES, affectes, 578)
        self.assertEqual(v["par_banque"], {"BIAT": 32.99, "Zitouna": 1.01, "inconnue": 544})
        self.assertEqual((v["total"], v["ecart"]), (578, 0))

    def test_credit_en_brouillon_ne_masque_pas_le_solde_comptable(self):
        self.assertEqual(M.ventiler_attente([], [], 310)["ecart"], 310)
        r = {"etat": M.ETAT_CREDITEE, "ecriture": "JE", "soumise": False}
        self.assertEqual(M.resume_remises([r])["non_comptabilisees"], 1)

    def test_bandeau_biat_compte_les_cartes_libres_des_deux_comptes(self):
        from bank_retenue_sync.bank import biat

        db = Mock()
        db.get_all.return_value = []
        db.sql.return_value = [frappe._dict(paiement("P", 10, 10), mode="Carte", compte="BIAT")]
        with patch.object(frappe, "db", db), patch.object(M, "_debut_suivi", return_value="2026-10-01"), \
                patch.object(M, "compte_attente", return_value="Attente"), patch.object(biat, "compte", return_value="BIAT"), \
                patch.object(Z, "paiements_libres", return_value=LIBRES), \
                patch.object(frappe.utils, "getdate", side_effect=lambda *v: date.fromisoformat(v[0]) if v else date(2026, 12, 29)):
            self.assertEqual([p["banque"] for p in M.paiements_sans_releve()], ["inconnue"] * 3 + ["BIAT"])
            bilan = M.resume()
            self.assertEqual(bilan["sans_releve"], dict(nb=4, montant=554, en_retard=1))
            self.assertIn("4 paiement(s) par carte pas encore", bilan["phrase"])
            self.assertEqual(db.get_all.call_args.kwargs["filters"]["banque"], "BIAT")

    def test_choix_explicite_autorise_seulement(self):
        import inspect
        from bank_retenue_sync.api import mouvements as api

        choisir = inspect.unwrap(api.choisir_remise_zitouna)
        with patch.object(api, "_guard") as garde, patch.object(frappe, "only_for") as roles, \
                patch.object(frappe, "throw", side_effect=ValueError), patch.object(Z, "traiter") as traiter, \
                patch.object(api, "_", str):
            with self.assertRaises(ValueError):
                choisir("C", "ACC-PAY")
            self.assertRegex(frappe.throw.call_args.args[0], "Sélection.*illisible")
            for cle, paiements in ((None, ["A"]), ("", ["A"]), ("C", []), ("C", '{}')):
                with self.assertRaises(ValueError):
                    choisir(cle, paiements)
            traiter.assert_not_called()
            traiter.return_value = {"ecritures": [{"remise": "F"}]}
            self.assertEqual(choisir("C", '["A","B"]'), {"remise": "F"})
            garde.assert_called_with(write=True)
            roles.assert_called_with(("System Manager", "Accounts Manager"))
            traiter.assert_called_once_with("C", ["A", "B"])
            roles.side_effect = frappe.PermissionError
            with self.assertRaises(frappe.PermissionError):
                choisir("C", ["A", "B"])
            traiter.assert_called_once()

    def test_rejeu_et_commission_tardive_sans_nouvelle_ecriture(self):
        db = Mock()
        fiche = frappe._dict(name="F", brut=310, frais_preleves=0)
        with patch.object(frappe, "db", db), patch.object(M, "compte_attente", return_value="Attente"), \
                patch.object(Z, "_mouvements", return_value=[credit(), frais()]), \
                patch.object(Z, "fiches", return_value={"C": fiche}), \
                patch.object(Z, "paiements_libres", return_value=[]), patch.object(Z, "_enregistrer") as creer:
            self.assertEqual(Z.traiter()["ecritures"], [])
            creer.assert_not_called()
            db.set_value.assert_called_once_with(M.DOCTYPE, "F", {"commission": 4.651, "frais_preleves": 4.651,
                                                                  "net": 305.349, "taux_frais": 1.5})


class Reprise(TestCase):
    def setUp(self):
        self.db = self.enterContext(patch.object(frappe, "db", Mock()))
        self.enterContext(patch.object(frappe, "throw", side_effect=ValueError))
        self.enterContext(patch.object(M, "compte_attente", return_value="Attente"))
        self.alerte = self.enterContext(patch.object(Z, "alerter"))
        self.erreur = self.enterContext(patch.object(frappe, "log_error"))
        self.reclasse = self.enterContext(patch.object(Z, "_reclasser"))
        self.enterContext(patch.object(frappe, "get_doc", side_effect=lambda dt, *a, **k:
                                       self.je if dt == "Journal Entry" else self.fiche))
        self.db.exists.return_value = False

    def remise(self, pieces, statut=1):
        total = sum(p.montant for p in pieces)
        self.db.get_value.return_value = frappe._dict(credit(brut=total), document_name="JE")
        self.fiche = frappe._dict(name="F", banque="Zitouna", mouvement="C", remise="FT-A", ecriture="JE",
                                  nombre=len(pieces), brut=total, save=Mock(), controle=M.BON,
                                  transactions=[frappe._dict(paiement=p.name, montant=p.montant) for p in pieces])
        self.fiche.set = self.fiche.__setitem__
        self.fiche.append = lambda k, v: self.fiche[k].append(v)
        self.je = frappe._dict(name="JE", company=Z.COMPANY, docstatus=statut, cancel=Mock(), cheque_no="F", add_comment=Mock(),
                               user_remark="F — Somme unique sans relevé monétique.",
                               accounts=[frappe._dict(account=Z.BANK_ACCOUNT, debit_in_account_currency=total)]
                               + [frappe._dict(account="Attente", credit_in_account_currency=p.montant) for p in pieces])
        self.db.sql.side_effect = lambda *a, **k: [
            frappe._dict(paiement=p.name, name="F", ecriture="JE", montant=p.montant,
                         a_signaler=self.fiche.a_signaler, essais_automatiques=self.fiche.essais_automatiques)
            for p in pieces]

    def test_autorisation_avant_ou_apres_remise_simple_ou_groupee(self):
        a, b = LIBRES[0], frappe._dict(LIBRES[1], reference="777777")
        t = frappe._dict(date_achat=a.date, autorisation="0123456", montant=a.montant)
        for pieces in ([a], [a, b]):
            m = credit(brut=sum(p.montant for p in pieces))
            with patch.object(self.db, "sql", side_effect=[[t], []]):
                r, = Z.a_rapprocher([m], {}, pieces)
                self.assertFalse(r["choix"])
                self.assertFalse(Z.selection(r, [p.name for p in pieces]))
            self.assertEqual(Z.proposer([m], pieces)[0]["choix"], [p.name for p in pieces])
            self.remise(pieces)
            alertes = []
            reponse, = Z.rendre_a_biat([t], pieces, {p.name for p in pieces}, alertes)
            self.je.cancel.assert_called_once()
            self.assertEqual(alertes, [self.fiche])
            self.assertIn("BIAT", self.fiche.a_signaler)
            self.assertFalse(self.fiche.transactions)
            self.assertEqual(self.fiche.controle, M.A_SIGNALER)
            self.assertEqual(reponse["paiement"], a.name)

    def test_pas_de_reprise_par_montant_ou_autorisation_ambigue(self):
        self.remise(LIBRES[:1])
        alertes = []
        for ref, candidats in [("999999", LIBRES), ("123456", LIBRES + [paiement("X", 169)]),
                               ("0000", [dict(LIBRES[0], reference="0000")])]:
            t = dict(autorisation=ref, date_achat=LIBRES[0].date, montant=169)
            reponse, = Z.rendre_a_biat([t], candidats, {"A"}, alertes)
            self.assertIsNone(reponse["paiement"])
        self.je.cancel.assert_not_called()
        self.assertFalse(alertes)

    def test_annulation_impossible_conserve_les_paiements_et_signale_une_fois(self):
        self.remise(LIBRES[:1])
        self.je.cheque_no = "une autre remise"
        alertes = []
        for _ in range(2):
            t = dict(autorisation="123456", montant=169, date_achat=LIBRES[0].date)
            reponse, = Z.rendre_a_biat([t], LIBRES, {"A"}, alertes)
            self.assertIsNone(reponse["paiement"])
            self.assertEqual(reponse["paiement_retenu"], "A")
        self.je.cancel.assert_not_called()
        self.db.savepoint.assert_called_once()
        self.assertEqual(self.fiche.controle, M.BON)
        self.assertEqual(self.fiche.ecriture, "JE")
        c = C.classify_one(credit(brut=169), C.LinkContext(remises_tpe={"C": dict(self.fiche, docstatus=1)}))
        self.assertEqual((c.statut, c.document_name), (C.STATUT_IDENTIFIE, "JE"))
        self.assertIn("à la main", c.raison)
        self.assertEqual(alertes, [self.fiche])
        self.assertIn("impossible", self.fiche.a_signaler)
        self.assertEqual(self.fiche.transactions[0].paiement, "A")

    def test_meme_numero_montant_ou_date_incompatibles(self):
        self.remise(LIBRES[2:])
        for jour, montant, motif in [(14, 57.5, "montant différent"), (28, 234.002, "montant différent"),
                                      (22, 234, "date"), (None, 234, "date")]:
            t = dict(autorisation="123456", montant=montant, date_achat=date(2026, 12, jour) if jour else None)
            alertes = []
            r, = Z.rendre_a_biat([t], LIBRES[2:], {"C"}, alertes)
            self.assertIsNone(r["paiement"])
            self.assertEqual(M.verdict([dict(t, **r)])["controle"], M.A_SIGNALER)
            self.assertIn(motif, r["remarque"])
            self.assertFalse(alertes)
        self.je.cancel.assert_not_called()

    def test_limites_acceptees_et_choix_manuel_trace_sur_les_deux_pieces(self):
        self.remise(LIBRES[2:])
        self.fiche.transactions[0].remarque = "Choix manuel sans relevé monétique."
        t = dict(autorisation="0123456", montant=234.001, date_achat=date(2026, 12, 23))
        alertes = []
        r, = Z.rendre_a_biat([t], LIBRES[2:], {"C"}, alertes)
        self.assertEqual(r["paiement"], "C")
        self.je.cancel.assert_called_once()
        self.assertIn("choisi ce paiement à la main", self.je.add_comment.call_args.args[1])
        self.assertIn("choisi ce paiement à la main", alertes[0].a_signaler)

    def test_ecriture_pointee_jamais_annulee_automatiquement(self):
        self.remise(LIBRES[:1])
        self.je.clearance_date = date(2026, 12, 29)
        t = dict(autorisation="123456", montant=169, date_achat=LIBRES[0].date)
        r, = Z.rendre_a_biat([t], LIBRES[:1], {"A"}, [])
        self.je.cancel.assert_not_called()
        self.assertEqual((r["paiement"], r["paiement_retenu"]), (None, "A"))
        self.assertIn("pointée", frappe.throw.call_args.args[0])

    def test_coupure_lors_de_l_annulation_puis_plafond(self):
        self.remise(LIBRES[:1])
        t = dict(autorisation="123456", montant=169, date_achat=LIBRES[0].date)
        alertes = []
        with patch.object(Z, "defaire", side_effect=ConnectionError("Coupure")) as defaire:
            for passage in range(1, 5):
                r, = Z.rendre_a_biat([t], LIBRES[:1], {"A"}, alertes)
                self.assertIsNone(r["paiement"])
                self.assertEqual(r["paiement_retenu"], "A" if passage >= 3 else None)
                self.assertEqual(self.fiche.controle, M.BON)
            self.assertEqual(defaire.call_count, 3)
            self.assertEqual(self.erreur.call_count, 3)
            self.assertEqual(len(alertes), 2)

    def test_montant_modifie_pendant_la_prise_du_verrou(self):
        a = LIBRES[0]
        t = dict(autorisation="123456", montant=a.montant, date_achat=a.date)
        doc = frappe._dict(banque=M.BANQUE, transactions=[frappe._dict(as_dict=lambda: t)])
        self.db.exists.return_value = True
        actuel = frappe._dict(name=a.name, posting_date=a.date, reference_no=a.reference, docstatus=1,
                              payment_type="Receive", paid_amount=a.montant + 1)
        with patch.object(frappe, "get_doc", return_value=doc), patch.object(Z, "defaire") as defaire, \
                patch.object(M, "_paiements", return_value=[dict(a, carte=True, docstatus=1)]), \
                patch.object(M, "verrouiller_paiements", return_value=[actuel]), self.assertRaises(ValueError):
            M.rapprocher("BIAT")
        defaire.assert_not_called()
        self.db.rollback.assert_called_once_with(save_point="rapprochement_biat")

    def test_releve_biat_tardif_repris_par_le_passage_normal(self):
        self.remise(LIBRES[:2])
        a = LIBRES[0]
        t = frappe._dict(montant=a.montant, autorisation="123456", date_achat=a.date)
        t.as_dict = lambda: dict(t)
        biat = frappe._dict(name="BIAT", banque=M.BANQUE, transactions=[t], flags=frappe._dict(), save=Mock())
        self.db.exists.return_value = True
        ouvrir = frappe.get_doc.side_effect
        frappe.get_doc.side_effect = lambda dt, nom, **kw: biat if nom == "BIAT" else ouvrir(dt, nom, **kw)
        actuel = frappe._dict(name=a.name, posting_date=a.date, reference_no=a.reference, docstatus=1,
                              payment_type="Receive", paid_amount=a.montant)
        with patch.object(M, "_paiements", return_value=[dict(a, carte=True, docstatus=1)]), \
                patch.object(M, "verrouiller_paiements", return_value=[actuel]), \
                patch.object(M, "_pris_ailleurs", return_value={"A", "B"}):
            bilan = M.rapprocher("BIAT")
        self.assertIn("Écriture annulée", bilan["alertes_cartes"][0])
        biat.save.assert_called_once()
        self.assertEqual(bilan["controle"], M.BON)
        self.assertEqual(t.paiement, "A")
        self.assertFalse(self.fiche.transactions)
        self.je.cancel.assert_called_once()
        self.alerte.assert_called_once_with(self.fiche)

    def test_defaire_puis_rechoisir_apres_annulation(self):
        self.remise(LIBRES[:2], statut=2)
        with self.assertRaises(ValueError):
            Z.defaire("F", "JE-périmée")
        with self.assertRaises(ValueError):
            Z.defaire("F", "JE", statut_attendu=1)
        self.assertEqual(Z.defaire("F", "JE", statut_attendu=2).mouvement, "C")
        self.je.cancel.assert_not_called()
        self.alerte.assert_not_called()
        with patch.object(Z, "_attendus_biat", return_value=(set(), set())):
            r, = Z.a_rapprocher([dict(credit(), document_name="F")], {"C": self.fiche}, LIBRES)
        self.assertFalse(r["choix"])
        self.assertEqual(r["reprise"], "F")
        nouvelle = frappe._dict(name="JE2", docstatus=1, insert=Mock(), submit=Mock())
        with patch.object(journal, "build_journal_entry", return_value=nouvelle), \
                patch.object(journal, "_auto_submit_enabled", return_value=True), patch.object(fees, "date_ecriture"):
            out = Z._enregistrer(r, Z.selection(r, ["A", "B"]), "Attente", True)
        self.assertEqual(out, dict(remise="F", je="JE2", soumise=True))
        self.assertEqual(self.fiche.controle, M.BON)
        self.assertEqual(len(self.fiche.transactions), 2)
        self.assertFalse(self.fiche.a_signaler)

    def test_geste_reserve_aux_responsables_et_retrait_du_brouillon(self):
        import inspect
        from bank_retenue_sync.api import mouvements as api

        self.remise(LIBRES[:2], statut=0)
        defaire = inspect.unwrap(api.defaire_remise_zitouna)
        with patch.object(api, "_guard") as garde, patch.object(frappe, "only_for") as roles, \
                patch.object(frappe, "delete_doc") as retrait:
            roles.side_effect = frappe.PermissionError
            with self.assertRaises(frappe.PermissionError):
                defaire("F", "JE", 0)
            retrait.assert_not_called()
            garde.assert_called_once_with(write=True)
            roles.assert_called_once_with(("System Manager", "Accounts Manager"))
            roles.side_effect = None
            self.assertEqual(defaire("F", "JE", "0"), {"cle": "C"})
            retrait.assert_called_once_with("Journal Entry", "JE")
            self.je.cancel.assert_not_called()

    def test_erreur_en_sauvant_la_biat_annule_la_reprise_sans_alerte(self):
        def echec(nom, alertes):
            alertes.append("F")
            raise ValueError("Échec")

        with patch.object(M, "_rapprocher", side_effect=echec), self.assertRaises(ValueError):
            M.rapprocher("BIAT")
        self.db.rollback.assert_called_once_with(save_point="rapprochement_biat")
        self.alerte.assert_not_called()

    def test_refus_isole_meme_entre_deux_reussites_sans_repetition(self):
        lignes = [credit("A", 169), credit("B", 141, "FT-B"), credit("C", 234, "FT-C", 29)]
        incident = frappe._dict(name="F", insert=Mock())
        self.db.exists.return_value = True
        with patch.object(Z, "_mouvements", return_value=lignes), patch.object(Z, "fiches", return_value={}) as fiches, \
                patch.object(Z, "paiements_libres", return_value=LIBRES), patch.object(Z, "_controler", return_value=True), \
                patch.object(Z, "_attendus_biat", return_value=(set(), set())), patch.object(frappe, "new_doc", return_value=incident), \
                patch.object(Z, "_enregistrer", side_effect=[{"remise": "A"}, ValueError("Période gelée"), {"remise": "C"}]) as creer:
            out = Z.traiter()
            self.assertIn("Écriture refusée", out.pop("alertes_cartes")[0])
            self.assertEqual(out, dict(ecritures=[{"remise": "A"}, {"remise": "C"}], a_verifier=1))
            self.db.rollback.assert_called_once_with(save_point="remise_zitouna")
            incident.insert.assert_called_once()
            self.assertIn("Période gelée", incident.a_signaler)
            self.assertFalse(incident.transactions)
            fiches.return_value = {"A": dict(ecriture="JA"), "B": incident, "C": dict(ecriture="JC")}
            lignes[:] = [lignes[1]]
            self.assertEqual(Z.traiter(), dict(ecritures=[], a_verifier=1))
            self.assertEqual(creer.call_count, 3)
            self.alerte.assert_called_once()
            self.db.commit.assert_not_called()

    def test_verrou_retente_une_fois_par_passage_puis_succes_ou_bascule_manuelle(self):
        for guerison in (True, False):
            self.alerte.reset_mock()
            self.erreur.reset_mock()
            incident = self.fiche = frappe._dict(name="F", insert=Mock(), save=Mock())
            erreur = frappe.QueryTimeoutError(1205, "Lock wait timeout exceeded")
            effets = [erreur, {"remise": "F"}] if guerison else [erreur] * 3
            self.db.exists.return_value = True
            with patch.object(Z, "_mouvements", return_value=[credit()]), patch.object(Z, "fiches", return_value={}) as fiches, \
                    patch.object(Z, "paiements_libres", return_value=LIBRES), patch.object(Z, "_controler", return_value=True), \
                    patch.object(Z, "_attendus_biat", return_value=(set(), set())), patch.object(frappe, "new_doc", return_value=incident), \
                    patch.object(Z, "_enregistrer", side_effect=effets) as creer:
                self.assertIn("prochain passage", Z.traiter()["alertes_cartes"][0])
                self.assertEqual(creer.call_count, 1)
                fiches.return_value = {"C": incident}
                if guerison:
                    self.assertEqual(Z.traiter()["ecritures"], [{"remise": "F"}])
                    self.assertEqual(creer.call_args.args[0]["reprise"], "F")
                    self.erreur.assert_called_once()
                    self.alerte.assert_called_once()
                else:
                    for _ in range(4):
                        self.assertEqual(Z.traiter()["a_verifier"], 1)
                    self.assertEqual(creer.call_count, 3)
                    self.assertEqual(self.erreur.call_count, 3)
                    self.assertEqual(self.alerte.call_count, 2)
                    self.assertIn("manuelle", incident.a_signaler)
                incident.insert.assert_called_once()
