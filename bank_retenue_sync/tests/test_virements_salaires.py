"""De la fiche à la banque. Documents et transactions simulés, sans site ni virement réel."""
from copy import deepcopy
from datetime import date
import unittest
from unittest.mock import Mock, patch

import frappe
from frappe.modules import patch_handler

from bank_retenue_sync.bank import registry
from bank_retenue_sync.expenses import calendrier as C, journal, ordres as O, reglement
from bank_retenue_sync.patches import salaires_decembre_2026 as reprise
from customization_app import paie

MOIS = date(2026, 12, 1)
JOUR = date(2026, 12, 29)
ATTENTE = reglement.cycle("calendrier")["compte"]
REGLE = dict(type="Salaire", actif=1, cle="test", declencheur="Calendrier", montant=700,
             libelle="Salaire Léa Martin", template_reference="{libelle} {mm}-{yyyy}",
             compte_charge="Charges", compte_banque=reglement.BANK_ACCOUNT, compte_attente=ATTENTE,
             mode_paiement="Virement", jours_avant_fin_mois=2)


def debit(montant=700, operation="VIR TN AUTRE BQ", ref="TEST", jour=JOUR):
    return dict(date=jour, debit=montant, operation=operation, reference=ref, banque="Zitouna")


def ordre(nom):
    return frappe._dict(name=nom, type_depense="Salaire", beneficiaire=nom,
                        libelle=f"Salaire {nom} 12-2026", montant=700, date_prevue=JOUR, statut="En attente")


class TestNom(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(frappe, "get_system_settings", return_value=None))
        self.ordres = [ordre("Salaire Léa Martin"), ordre("Paul Dupont")]

    def test_le_nom_departage_et_le_tiers_est_exclu(self):
        for libelle, attendu in [("VIREMENT TN MM BQ PAUL DUPONT", 1), ("VIR TN AUTRE BQ", 0),
                                 ("VIREMENT TUNISIE MEME BANQUE MARTIN LEA", 0)]:
            self.assertIs(O.ordre_en_attente_pour(debit(operation=libelle), self.ordres), self.ordres[attendu])
        for operation in ("VIREMENT TN MM BQ LEO MARTIN", "VIR TN AUTRE BQ MARTIN",
                          "COM VIR TN AUTRE BQ", "REGLEMENT CB", "VIR TIERS"):
            self.assertIsNone(O.ordre_en_attente_pour(debit(operation=operation), self.ordres))

    def test_un_nom_plus_complet_d_un_cote(self):
        # Vrais libellés : « Salaire Akram » a été viré à « AKRAM MORCHEDI » en août et en septembre 2026.
        for employe, libelle, attendu in (
                ("Salaire Akram", "AKRAM MORCHEDI", True), ("Sadok Bouziri", "SADOK BEN ALI BOUZIRI", True),
                ("MOHAMED AMINE FERCHICHI", "AMINE FERCHICHI", True), ("Salaire Koubaâ Néjib", "WASSIM KOUBAA", False),
                ("MOHAMED AMINE FERCHICHI", "MOHAMED BEJAOUI", False), ("MOHAMED AMINE FERCHICHI", "MOHAMED", False),
                ("Salma Ben Saïd", "NIZAR BELGUITH", False)):
            m = debit(operation="VIREMENT TN MM BQ " + libelle)
            self.assertIs(O._salaire_compatible(ordre(employe), m), attendu, (employe, libelle))

    def test_nom_coupe_par_la_banque(self):
        # La Zitouna coupe le nom à 16 caractères (vrais libellés : « HEITHEM BEN AHME », « Mr COLOMBINI MAU »).
        for employe, libelle, attendu in (
                ("MOHAMED AMINE FERCHICHI", "MOHAMED AMINE FE", True), ("MOHAMED AMINE FERCHICHI", "FERCHICHI MOHAME", True),
                ("MOHAMED AMINE FERCHICHI", "MR MOHAMED AMINE", True), ("MOHAMED AMINE FERCHICHI", "MED AMINE FERCHI", True),
                ("MOHAMED AMINE FERCHICHI", "MED AMINE FERCHICHI", True),
                ("MOHAMED AMINE FERCHICHI", "MOHAMED AMINE BE", False), ("MOHAMED AMINE FERCHICHI", "FERCHICHI MOLKA", False),
                ("MOHAMED AMINE FERCHICHI", "MOHAMED FE", False), ("MOHAMED AMINE FERCHICHI", "MED", False),
                ("Salaire Koubaâ Néjib", "WASSIM KOUBAA", False), ("Salaire Koubaâ Néjib", "MR KOUBAA", False)):
            m = debit(operation="VIREMENT TN MM BQ " + libelle)
            self.assertIs(O._salaire_compatible(ordre(employe), m), attendu, (employe, libelle))

    def test_millime_et_fenetre_inclusifs(self):
        self.assertIsNone(O.ordre_en_attente_pour(debit(700.001), self.ordres))
        self.assertIsNone(O.ordre_en_attente_pour(debit(jour=date(2027, 1, 6)), self.ordres))
        self.assertIsNotNone(O.ordre_en_attente_pour(debit(jour=date(2027, 1, 5)), self.ordres))
        self.assertIsNone(O.ordre_en_attente_pour(debit(), [dict(self.ordres[0], date_prevue=None)]))
        self.assertIsNone(O.ordre_en_attente_pour(debit(operation="VIR TN AUTRE BQ أحمد"), self.ordres))

    def test_deux_prenoms_patronyme_ou_libelle_trop_court(self):
        for employe, nom in (("Jean Paul Martin", "JEAN PAUL"), ("Nora Ben Ali", "BEN ALI"),
                             ("Salaire Ali", "SAMIR ALI"), ("Salaire A", "A MARTIN"),
                             ("Jean Paul Martin", "JEAN PAUL MARTINE"),
                             ("Jean Pierre Martin", "JEAN PIERRE MARTI")):
            with self.subTest(nom=nom):
                self.assertFalse(O._salaire_compatible(ordre(employe), debit(operation="VIR TN MM BQ " + nom)))
        # Le libellé abrégé des réglages ne doit pas contredire le bénéficiaire complet de la fiche.
        o = dict(ordre("Lina Martin"), libelle="Salaire Lina 12-2026")
        self.assertFalse(O._salaire_compatible(o, debit(operation="VIR TN MM BQ LINA DURAND")))
        self.assertTrue(O._salaire_compatible(o, debit(operation="VIR TN MM BQ MARTIN LINA")))
        o = dict(ordre("Lina Martin"), beneficiaire="Lina")
        self.assertFalse(O._salaire_compatible(o, debit(operation="VIR TN MM BQ LINA DURAND")))

    def test_nominatif_avant_anonyme_meme_plus_lointain(self):
        m = debit(operation="VIR TN AUTRE BQ LEA MARTIN", ref="SPECIAL", jour=date(2026, 12, 31))
        with patch.object(frappe, "db", Mock(**{"get_value.return_value": None})):
            choix, _ = O._choisir_debit(self.ordres[0], [debit(), m], set(), 7)
            self.assertEqual(choix[0], m)


class TestDebutDuSuivi(unittest.TestCase):
    def test_une_fiche_de_novembre_2026_ne_fait_pas_de_virement(self):
        # Hedi, novembre 2026 : fiche de 135 DT sans ordre, salaire déjà complété en espèces le 30/11.
        s = C._Salaire("E", "Hedi", dict(REGLE), dict(fiche="F", docstatus=1, a_payer=135, modifie_le="2026-11-30"), montant=135)
        with patch.object(C, "_salaires", return_value=[s]), patch.object(C, "_appliquer") as appliquer:
            self.assertEqual(C._traiter_mois(date(2026, 11, 1), date(2026, 12, 30), insert=False), [])
            appliquer.assert_not_called()
            C._traiter_mois(MOIS, date(2027, 1, 5), insert=False)     # décembre : rattrapé en janvier
        self.assertEqual(C._etat(s, date(2026, 11, 28), JOUR), ("Sans ordre de virement", 0))


class TestPeriode(unittest.TestCase):
    def test_gel_et_periode_fermee(self):
        from erpnext.accounts.general_ledger import ClosedAccountingPeriod

        with patch.object(frappe, "db", Mock()) as db, patch.object(frappe, "throw", side_effect=ClosedAccountingPeriod) as refus:
            db.get_single_value.return_value = JOUR
            with self.assertRaises(ClosedAccountingPeriod):
                C._periode_ouverte(REGLE, JOUR)
            self.assertIn("gelée", refus.call_args.args[0])
            db.get_single_value.return_value = None
            db.sql.return_value = [frappe._dict(name="Fermée")]
            with self.assertRaises(ClosedAccountingPeriod):
                C._periode_ouverte(REGLE, JOUR)
            self.assertEqual(db.sql.call_args.args[1]["voucher_type"], "Journal Entry")


class Document(frappe._dict):
    def append(self, champ, ligne):
        self.setdefault(champ, []).append(frappe._dict(ligne))

    def submit(self):
        self.docstatus = 1

    def cancel(self):
        self.docstatus = 2


class TestCalendrier(unittest.TestCase):
    def setUp(self):
        self.regles = [REGLE.copy()]
        self.employes = [frappe._dict(name="E", employee_name="Léa Martin", status="Active")]
        self.fiches = [frappe._dict(employee="E", employee_name="Léa Martin", name="F", docstatus=0,
                                    start_date=MOIS, rounded_total=546, net_pay=546.154, modified=JOUR)]
        self.docs = {"Journal Entry": {}, O.DOCTYPE: {}, registry.DOCTYPE: {}}
        self.sauvegardes = {}
        self.numero = 0
        self.db = self.enterContext(patch.object(frappe, "db", Mock()))
        self.db.get_values.side_effect = self.valeurs
        self.db.get_value.side_effect = self.valeur
        self.db.exists.side_effect = self.existe
        self.db.set_value.side_effect = self.ecrire
        self.db.get_all.side_effect = self.liste
        self.db.get_single_value.return_value = None
        self.db.savepoint.side_effect = lambda point: self.sauvegardes.update({point: deepcopy(self.docs)})
        self.db.rollback.side_effect = lambda save_point: setattr(self, "docs", self.sauvegardes[save_point])
        self.enterContext(patch.object(frappe, "get_system_settings", return_value=None))
        self.enterContext(patch.object(frappe, "get_single", side_effect=lambda dt: dict(depenses_recurrentes=self.regles)))
        self.enterContext(patch.object(frappe, "get_all", side_effect=lambda dt, **kw: self.employes if dt == "Employee" else []))
        self.enterContext(patch.object(frappe, "get_doc", side_effect=lambda dt, nom, **kw: self.docs[dt][nom]))
        self.enterContext(patch.object(frappe, "new_doc", side_effect=self.nouveau))
        self.enterContext(patch.object(frappe, "delete_doc", side_effect=lambda dt, nom, **kw: self.docs[dt].pop(nom)))
        self.log = self.enterContext(patch.object(frappe, "log_error"))
        self.enterContext(patch.object(frappe.utils, "nowdate", return_value=str(JOUR)))
        self.enterContext(patch.object(frappe, "session", frappe._dict(user="Administrator")))
        self.avances = self.enterContext(patch.object(C, "avances_retenues", return_value=80))
        self.auto = self.enterContext(patch.object(journal, "_auto_submit_enabled", return_value=True))
        self.enterContext(patch.object(C.engine, "load_rules", return_value=self.regles))
        self.ouverte = self.enterContext(patch.object(C, "_periode_ouverte"))

    @property
    def ordres(self):
        return list(self.docs[O.DOCTYPE].values())

    def vivantes(self):
        return [r for r in self.docs["Journal Entry"].values() if r.docstatus < 2]

    def nouveau(self, dt):
        self.numero += 1
        doc = Document(name=str(self.numero), doctype=dt, docstatus=0, flags=frappe._dict())
        def inserer(ignore_permissions=False):
            self.assertTrue(ignore_permissions)
            self.docs[dt][doc.name] = doc
            return doc
        doc.insert = inserer
        return doc

    def valeurs(self, dt, filtres, champs, **kw):
        if dt == "Salary Slip":
            return [r for r in self.fiches if r.start_date == filtres["start_date"]]
        self.assertEqual(dt, O.DOCTYPE)
        return [r for r in self.ordres if r.periode == filtres["periode"]]

    def valeur(self, dt, nom, champs, **kw):
        if dt in ("Account", "Company"):
            return "Test"
        if dt == O.DOCTYPE:
            return next((o for o in self.ordres if o.mouvement == nom["mouvement"]), None)
        return self.docs[dt].get(nom)

    def ecrire(self, dt, nom, champs, *args):
        self.docs[dt][nom].update({champs: args[0]} if args else champs)

    def existe(self, dt, filtres):
        if isinstance(filtres, str):
            return filtres in self.docs[dt]
        if dt == "Journal Entry":
            return any(r.cheque_no in filtres["cheque_no"][1] and r.name != filtres.get("name", [0, None])[1]
                       and ("docstatus" not in filtres or r.docstatus < 2) for r in self.docs[dt].values())
        if dt == O.DOCTYPE:
            return any(o.statut != "Annule" and o.source_regle == filtres["source_regle"]
                       and o.periode == filtres["periode"] for o in self.ordres)
        self.assertEqual(dt, registry.DOCTYPE)
        debut, fin = filtres["date"][1]
        return any((m.document_name if "document_name" in filtres else m.lien_manuel)
                   and m.debit == filtres["debit"] and debut <= m.date <= fin
                   for m in self.docs[dt].values())

    def liste(self, dt, filters, **kw):
        self.assertEqual(dt, O.DOCTYPE)
        if kw.get("pluck"):
            return [o.mouvement for o in self.ordres if o.statut == "Vire" and o.mouvement]
        return [frappe._dict(o) for o in self.ordres if o.statut == "En attente"]

    def test_montant_fiche_sans_double_retenue_ni_doublon(self):
        self.assertFalse(C.process_calendrier(MOIS))
        self.assertEqual(C.virements_du_controle(MOIS, MOIS)["E"]["texte"], "Prévu le 29/12")
        C.process_calendrier(JOUR)
        C.process_calendrier(JOUR)
        self.assertEqual([o.montant for o in self.ordres], [546])
        self.assertEqual(len(self.vivantes()), 1)
        self.avances.assert_not_called()
        self.assertIn("546 DT", C.virements_du_controle(MOIS, JOUR)["E"]["texte"])

    def test_sans_fiche_puis_fiche_tardive(self):
        f = self.fiches.pop()
        C.process_calendrier(JOUR)
        self.assertEqual(self.ordres[0].montant, 620)
        self.fiches.append(f)
        C.synchroniser_fiche("E", MOIS)
        self.assertEqual([o.montant for o in self.ordres], [546])
        self.assertEqual(len(self.vivantes()), 1)
        self.assertEqual(self.vivantes()[0].cheque_no, "Salaire Léa Martin 12-2026")

    def test_mois_suivant_en_janvier_mais_pas_fevrier(self):
        self.fiches[0].modified = date(2027, 1, 31)
        C.process_calendrier(date(2027, 2, 1))
        self.assertFalse(self.ordres)
        C.process_calendrier(date(2027, 1, 31))
        self.assertEqual(self.ordres[0].date_prevue, JOUR)

    def test_le_mois_precedent_ne_recree_pas_un_ancien_salaire(self):
        self.fiches[0].modified = date(2026, 12, 27)
        C.process_calendrier(date(2027, 1, 2))
        self.assertFalse(self.ordres)

    def test_sans_droit_pas_de_repli_au_fixe(self):
        with patch.object(paie, "_exiger_responsable", side_effect=frappe.PermissionError), \
                self.assertRaises(frappe.PermissionError):
            C.synchroniser_fiche("E", MOIS)
        self.avances.assert_not_called()
        self.assertFalse(self.ordres)

    def test_employe_sans_regle_et_regle_desactivee(self):
        self.regles[0].update(libelle="Salaire Autre", actif=0)
        self.regles.append(dict(REGLE, cle="x", libelle="Salaire Exemple"))
        self.fiches[0].employee_name = self.employes[0].employee_name = "Anne Leroy"
        C.synchroniser_fiche("E", MOIS)
        o, = self.ordres
        self.assertEqual((o.beneficiaire, o.libelle, o.source_regle), ("Anne Leroy", "Salaire Anne Leroy 12-2026", "salaire_E"))
        self.assertEqual(len(self.regles), 2)
        self.regles.append(dict(REGLE, cle="y", libelle="Salaire Anne Leroy", actif=0))
        C.synchroniser_fiche("E", MOIS)
        self.assertEqual(o.statut, "Annule")
        self.assertIn("désactivée", C.virements_du_controle(MOIS, JOUR)["E"]["texte"])

    def test_depart_sans_regle(self):
        self.employes[0].status = "Left"
        self.regles.clear()
        C.synchroniser_fiche("E", MOIS)
        self.assertFalse(self.ordres)
        self.assertIn("parti", C.virements_du_controle(MOIS, JOUR)["E"]["texte"])

    def test_ligne_desactivee_patch_et_calendrier(self):
        self.regles[0]["actif"] = 0
        C._traiter_mois(MOIS, JOUR, patch=True)
        C.process_calendrier(JOUR)
        self.assertFalse(self.ordres)
        self.assertFalse(self.vivantes())

    def test_sans_ligne_comptes_incompatibles(self):
        self.regles.append(dict(REGLE, libelle="Salaire Autre", cle="autre", compte_charge="Autre"))
        self.fiches[0].employee_name = "Anne Leroy"
        with self.assertRaisesRegex(ValueError, "Comptes"):
            C.synchroniser_fiche("E", MOIS)
        self.assertFalse(self.ordres)

    def test_ambiguite_dans_les_deux_sens(self):
        self.regles.append(dict(REGLE, cle="doublon"))
        self.assertEqual(C.process_calendrier(JOUR)[0]["status"], "error")
        self.regles.pop()
        self.fiches.append(frappe._dict(self.fiches[0], name="F2", employee="E2"))
        self.assertEqual([r["status"] for r in C.process_calendrier(JOUR)], ["error", "error"])
        self.assertFalse(self.ordres)
        self.assertFalse(self.vivantes())
        self.log.assert_called()

    def test_annulation_correction_et_net_a_zero(self):
        C.process_calendrier(JOUR)
        self.fiches[0].docstatus = 2
        C.synchroniser_fiche("E", MOIS)
        C.process_calendrier(JOUR)
        self.assertEqual([o.statut for o in self.ordres], ["Annule"])
        self.assertFalse(self.vivantes())
        self.fiches.append(frappe._dict(self.fiches[0], name="F2", docstatus=0, rounded_total=580))
        self.auto.return_value = False
        C.synchroniser_fiche("E", MOIS)
        self.assertEqual(len(self.vivantes()), 1)
        self.assertEqual(self.ordres[-1].montant, 580)
        self.fiches[-1].update(rounded_total=0, net_pay=0)
        C.synchroniser_fiche("E", MOIS)
        self.assertFalse(self.vivantes())
        self.assertEqual(self.ordres[-1].statut, "Annule")

    def test_refus_et_echec_apres_annulation_retablissent_les_deux_pieces(self):
        C.process_calendrier(JOUR)
        self.fiches[0].rounded_total = 600
        for methode in (self.ouverte, self.auto):
            methode.side_effect = ValueError("refus")
            with self.assertRaisesRegex(ValueError, "refus"):
                C.synchroniser_fiche("E", MOIS)
            methode.side_effect = None
            self.assertEqual(self.ordres[0].montant, 546)
            self.assertEqual([r.name for r in self.vivantes()], [self.ordres[0].journal_entry])

    def test_ordre_annule_a_la_main_pas_de_recreation(self):
        C.process_calendrier(JOUR)
        self.ordres[0].statut = "Annule"
        self.docs["Journal Entry"].clear()
        C.process_calendrier(JOUR)
        self.assertFalse(self.vivantes())
        self.assertEqual(len(self.ordres), 1)
        self.assertIn("annulé manuellement", C.virements_du_controle(MOIS, JOUR)["E"]["texte"])

    def test_debit_nominatif_et_anonyme_de_meme_montant(self):
        for nom in ("Léa Martin", "Paul Dupont"):
            self.docs[O.DOCTYPE][nom] = ordre(nom)
        anonyme = debit(ref="1")
        nominatif = debit(operation="VIREMENT TN MM BQ LEA MARTIN", ref="2")
        for m in (anonyme, nominatif):
            self.docs[registry.DOCTYPE][registry.movement_key(m)] = frappe._dict(m)
        resultat = O.confirmer_par_banque([anonyme, nominatif])
        self.assertEqual(resultat["vires"], 2)
        self.assertEqual(self.ordres[0].mouvement, registry.movement_key(nominatif))
        self.assertEqual(self.ordres[1].mouvement, registry.movement_key(anonyme))

    def test_ordre_modifie_en_cours_de_confirmation(self):
        C.process_calendrier(JOUR)
        lu = frappe._dict(self.ordres[0])
        self.ordres[0].montant = 540
        with patch.object(O, "ordres_en_attente", return_value=[lu]):
            self.assertEqual(O.confirmer_par_banque([debit(546)])["vires"], 0)
        self.assertEqual(self.ordres[0].statut, "En attente")

    def test_nom_coupe_commun_a_deux_ordres_ne_departage_pas_les_salaires(self):
        for nom in ("Jean Pierre Martin", "Jean Pierre Martel"):
            self.docs[O.DOCTYPE][nom] = ordre(nom)
        m = debit(operation="VIR TN MM BQ JEAN PIERRE MART")
        for o in self.ordres:
            self.assertTrue(O._salaire_compatible(o, m))
        resultat = O.confirmer_par_banque([m])
        self.assertEqual((resultat["vires"], resultat["en_attente"]), (0, 2))
        self.assertTrue(all("autre ordre" in d["raison"] for d in resultat["detail"]))

    def test_un_loyer_ne_prend_pas_un_virement_nominatif_de_salaire(self):
        self.docs[O.DOCTYPE]["Loyer"] = frappe._dict(ordre("Loyer"), type_depense="Loyer")
        self.docs[O.DOCTYPE]["Léa Martin"] = ordre("Léa Martin")
        m = debit(operation="VIREMENT TN MM BQ LEA MARTIN")
        self.docs[registry.DOCTYPE][registry.movement_key(m)] = frappe._dict(m)
        self.assertEqual(O.confirmer_par_banque([m])["vires"], 1)
        self.assertEqual([o.statut for o in self.ordres], ["En attente", "Vire"])

    def test_echec_du_reglement_signale_sans_remettre_le_salaire_a_payer(self):
        from bank_retenue_sync.tasks import passages

        C.process_calendrier(JOUR)
        m = debit(546)
        self.docs[registry.DOCTYPE][registry.movement_key(m)] = frappe._dict(m)
        with patch.object(reglement, "regler", side_effect=ValueError("détail confidentiel")):
            resultat = O.confirmer_par_banque([m])
        self.assertEqual(self.ordres[0].statut, "Vire")
        self.assertEqual(len(self.vivantes()), 1)
        self.assertEqual(O.confirmer_par_banque([m])["vires"], 0)
        self.assertEqual(passages.resume({"ordres": resultat})["statut"], "Partial")

    def test_ordre_sans_ecriture_signale(self):
        self.docs[O.DOCTYPE]["Léa Martin"] = ordre("Léa Martin")
        resultat = O.confirmer_par_banque([debit()])
        self.assertIn("erreur_reglement", resultat["detail"][0])

    def test_rapport_nom_de_l_ordre_et_virement_deja_parti(self):
        with patch.object(frappe, "_", str):
            from bank_retenue_sync.bank_retenue_sync.report.paiements_a_faire import paiements_a_faire as rapport

        C.process_calendrier(JOUR)
        o, = self.ordres
        self.db.sql.return_value = [frappe._dict(name=o.journal_entry, posting_date=JOUR, cheque_no=o.libelle,
                                                docstatus=1, account=ATTENTE, montant=o.montant)]
        with patch.object(rapport, "_comptes_de_tresorerie", return_value=["Banque"]), \
                patch.object(rapport, "nowdate", return_value=str(JOUR)), patch.object(self.db, "get_all", return_value=[o]):
            self.assertEqual(rapport._virements_a_faire({})[0]["beneficiaire"], "Léa Martin")
            o.statut = "Vire"
            self.assertFalse(rapport._virements_a_faire({}))

    def test_confirmation_et_correction_apres_virement(self):
        C.process_calendrier(JOUR)
        m = debit(546)
        cle = registry.movement_key(m)
        self.docs[registry.DOCTYPE][cle] = frappe._dict(m)
        self.assertEqual(O.confirmer_par_banque([debit(546, "VIREMENT TN MM BQ AUTRE NOM")])["vires"], 0)
        resultat = O.confirmer_par_banque([m])
        self.assertNotIn("erreur_reglement", resultat["detail"][0])
        self.assertEqual((resultat["vires"], self.ordres[0].mouvement), (1, cle))
        je, = self.vivantes()
        self.assertEqual({a.account for a in je.accounts}, {"Charges", reglement.BANK_ACCOUNT})
        self.assertEqual(sum(a.debit_in_account_currency - a.credit_in_account_currency for a in je.accounts), 0)
        self.assertEqual(C.virements_du_controle(MOIS, JOUR)["E"]["texte"], "Viré le 29/12")
        self.fiches[0].rounded_total = 600
        C.synchroniser_fiche("E", MOIS)
        self.assertEqual(self.ordres[0].journal_entry, je.name)
        self.assertEqual(C.virements_du_controle(MOIS, JOUR)["E"]["texte"], "Viré 546 DT, la fiche dit 600 DT")

    def test_patch_execute_deux_fois_sous_in_patch(self):
        self.enterContext(patch.object(frappe, "get_installed_apps", return_value=["bank_retenue_sync", "customization_app"]))
        self.enterContext(patch.object(reprise, "nowdate", return_value="2026-12-30"))
        self.enterContext(patch.object(patch_handler, "update_patch_log"))
        self.enterContext(patch.object(frappe.local, "flags", frappe._dict(), create=True))
        self.enterContext(patch.object(frappe.local, "site", "essai", create=True))
        self.ouverte.side_effect = lambda *a: self.assertTrue(frappe.flags.in_patch)
        for _ in range(2):
            patch_handler.execute_patch(reprise.__name__)
        self.assertEqual(len(self.ordres), 1)
        self.assertEqual(len(self.vivantes()), 1)

    def test_gardes_du_patch(self):
        self.docs[registry.DOCTYPE]["m"] = frappe._dict(debit(546), document_name="Manuel")
        C._traiter_mois(MOIS, JOUR, patch=True)
        self.log.assert_called_once()
        C.process_calendrier(JOUR)
        self.assertFalse(self.ordres)
        self.docs[registry.DOCTYPE]["m"].update(document_name=None, lien_manuel=1)
        C._traiter_mois(MOIS, JOUR, patch=True)
        self.assertFalse(self.ordres)
        self.docs[registry.DOCTYPE].clear()
        self.docs["Journal Entry"]["X"] = frappe._dict(name="X", cheque_no="Salaire Léa Martin 12-2026", docstatus=2)
        C._traiter_mois(MOIS, JOUR, patch=True)
        self.assertFalse(self.ordres)
        self.docs["Journal Entry"].clear()
        C._traiter_mois(MOIS, JOUR, patch=True)
        self.fiches[0].rounded_total = 400
        C._traiter_mois(MOIS, JOUR, patch=True)
        self.assertEqual(self.ordres[0].montant, 546)
