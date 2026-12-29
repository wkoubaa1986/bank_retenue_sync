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
    def test_solde_des_deux_banques_et_banque_inconnue(self):
        affectes = [{"banque": "BIAT", "montant": 32.99}, {"banque": "Zitouna", "montant": 1.01}]
        v = M.ventiler_attente(LIBRES, affectes, 578)
        self.assertEqual(v["par_banque"], {"BIAT": 32.99, "Zitouna": 1.01, "inconnue": 544})
        self.assertEqual((v["total"], v["ecart"]), (578, 0))

    def test_credit_en_brouillon_ne_masque_pas_le_solde_comptable(self):
        self.assertEqual(M.ventiler_attente([], [], 310)["ecart"], 310)
        r = {"etat": M.ETAT_CREDITEE, "ecriture": "JE", "soumise": False}
        self.assertEqual(M.resume_remises([r])["non_comptabilisees"], 1)

    def test_bandeau_biat_sans_attribution_des_cartes_non_rapprochees(self):
        db = Mock()
        db.get_all.return_value = []
        with patch.object(frappe, "db", db), patch.object(M, "_debut_suivi", return_value="2026-10-01"), \
                patch.object(M, "paiements_sans_releve", return_value=LIBRES) as libres:
            self.assertEqual(M.resume()["sans_releve"]["nb"], 0)
            libres.assert_not_called()
            self.assertEqual(db.get_all.call_args.kwargs["filters"]["banque"], "BIAT")

    def test_choix_explicite_autorise_seulement(self):
        import inspect
        from bank_retenue_sync.api import mouvements as api

        choisir = inspect.unwrap(api.choisir_remise_zitouna)
        with patch.object(api, "_guard") as garde, patch.object(frappe, "only_for") as roles, \
                patch.object(frappe, "throw", side_effect=ValueError), patch.object(Z, "traiter") as traiter:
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
