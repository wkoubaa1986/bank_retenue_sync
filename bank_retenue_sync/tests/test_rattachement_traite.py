"""Identification bancaire, de la fenêtre au transfert et à son annulation, sans site."""
from datetime import timedelta
from inspect import unwrap
import json
from unittest.mock import Mock, patch

import frappe

from bank_retenue_sync.api import mouvements as api
from bank_retenue_sync.bank import biat, registry
from bank_retenue_sync.expenses import lookup, ordres, reglement
from bank_retenue_sync.tests.test_traite_fournisseur import BaseTraite


class TestRattachementTraite(BaseTraite):
    def setUp(self):
        super().setUp()
        self.ordre.update(periode="JE-1|012345", beneficiaire="Fournisseur fictif")
        self.doc = frappe._dict(self.mouvement, montant=self.ordre.montant, credit=0,
                                operation="Débit test", sens="Debit", statut="Orphelin")
        self.banque("Zitouna")
        self.transfert.update(docstatus=1, cancel=Mock(), flags=frappe._dict())
        self.piece = dict(doctype=ordres.DOCTYPE, name=self.ordre.name)
        self.autre = dict(doctype="Journal Entry", name="JE-X")
        self.enterContext(patch.object(frappe, "session", frappe._dict(user="test")))
        self.droits = self.enterContext(patch.object(frappe, "has_permission", return_value=True))
        self.enterContext(patch.object(api, "_", str))
        self.enterContext(patch.object(registry, "now_datetime", return_value="2026-12-22 12:00:00"))
        self.enterContext(patch.object(frappe, "throw", side_effect=self.refus))
        self.enterContext(patch.object(frappe, "get_doc", side_effect=self.document))
        self.reclassement = self.enterContext(patch.object(api.C, "run"))
        self.pieces = self.enterContext(patch.object(lookup, "pieces_bancaires", return_value=[]))
        self.db.get_value.side_effect = self.valeur
        self.db.set_value.side_effect = self.ecrire

    def banque(self, banque):
        self.doc.banque = banque
        self.doc.name = registry.movement_key(self.doc, banque)
        self.ordre.compte_banque = reglement.BANK_ACCOUNT if banque == "Zitouna" else "BIAT - A&S"

    @staticmethod
    def refus(message, exc=frappe.ValidationError):
        raise exc(message)

    def document(self, dt, nom, **kw):
        return {registry.DOCTYPE: self.doc, ordres.DOCTYPE: self.ordre,
                "Journal Entry": self.source if nom == self.source.name else self.transfert}[dt]

    def valeur(self, dt, nom, champs, **kw):
        if dt == "Bank Account":
            return "BIAT - A&S"
        if dt == ordres.DOCTYPE:
            return self.ordre if self.ordre.mouvement == nom["mouvement"] and self.ordre.statut == "Vire" else None
        if dt == "Journal Entry" and champs == "cheque_no":
            return self.source.cheque_no
        if dt == "Journal Entry" and champs == "docstatus":
            return self.transfert.docstatus
        return self.doc

    def ecrire(self, dt, nom, valeurs, **kw):
        doc = self.document(dt, nom)
        self.assertEqual(nom, doc.name)
        doc.update(valeurs)

    def rattacher(self, pieces=None, motif="  Avis   de débit "):
        return unwrap(api.rattacher)(self.doc.name, json.dumps(pieces or [self.piece]), motif)

    def detacher(self):
        return unwrap(api.detacher)(self.doc.name)

    def candidats(self):
        return unwrap(api.candidats_rattachement)(self.doc.name)

    def test_suggestions_du_compte_montant_exact_en_tete_et_anciens_ordres(self):
        proche = frappe._dict(self.ordre, name="OP-2", montant=124.322)
        biat = frappe._dict(self.ordre, name="OP-3", compte_banque="BIAT - A&S")
        autre = frappe._dict(self.ordre, name="OP-4", type_depense="Salaire")
        self.ordre.compte_banque = None
        with patch.object(ordres, "ordres_en_attente", return_value=[proche, biat, autre, self.ordre]):
            resultat = self.candidats()
            self.droits.assert_called_with(registry.DOCTYPE, "read")
            self.assertEqual([(t["name"], t["exact"]) for t in resultat["traites"]],
                             [("OP-1", True), ("OP-2", False)])
            self.assertEqual(resultat["traites"][0]["texte"], "Traite n° 012345 — Fournisseur fictif")
            self.assertEqual(resultat["traites"][0]["date"], self.ordre.date_prevue)
            self.doc.banque = "BIAT"
            resultat = self.candidats()
            self.assertEqual([t["name"] for t in resultat["traites"]], ["OP-3"])
            self.assertFalse(resultat["candidats"])
            self.pieces.assert_called_once()

    def verifier_transfert(self, banque):
        self.banque(banque)
        avant = [dict(l) for l in self.source.accounts]
        with patch.object(reglement, "regler_traite", wraps=reglement.regler_traite) as regler:
            res = self.rattacher()
            self.assertEqual(regler.call_args.args[1]["ordre_traite"], "OP-1")
        self.droits.assert_called_with(registry.DOCTYPE, "write")
        self.assertEqual((self.ordre.statut, self.ordre.mouvement), ("Vire", self.doc.name))
        self.assertEqual((res["statut"], self.doc.statut, self.doc.ecart), ("Identifie", "Identifie", 0))
        self.assertEqual(self.doc.raison, "Traite n° 012345 — Fournisseur fictif")
        self.assertEqual((self.doc.document_name, self.ordre.journal_entry), ("JE-2", "JE-2"))
        self.assertEqual((self.doc.lien_manuel, self.doc.lien_motif, self.doc.lien_par), (1, "Avis de débit", "test"))
        self.assertEqual(registry.pieces_du_lien(self.doc.lien_pieces), [dict(doctype="Journal Entry", name="JE-2")])
        debit, credit = self.transfert.accounts
        self.assertEqual((debit.account, debit.debit_in_account_currency), (self.decouvert, self.doc.montant))
        self.assertEqual((credit.account, credit.credit_in_account_currency),
                         (self.ordre.compte_banque, self.doc.montant))
        self.assertEqual([dict(l) for l in self.source.accounts], avant)
        self.source.cancel.assert_not_called()
        self.assertFalse(self.candidats()["traites"])
        self.db.get_all.return_value = [self.doc.name]
        autre = frappe._dict(self.ordre, name="OP-2", statut="En attente", journal_entry="JE-1")
        with patch.object(ordres, "ordres_en_attente", return_value=[autre]):
            self.assertEqual(ordres.confirmer_par_banque([self.doc])["vires"], 0)
        self.transfert.insert.assert_called_once()
        self.transfert.submit.assert_called_once()
        self.db.commit.assert_not_called()
        self.reclassement.assert_not_called()

    def test_rattacher_zitouna(self):
        self.verifier_transfert("Zitouna")

    def test_rattacher_biat(self):
        self.verifier_transfert("BIAT")

    def test_choix_explicite_hors_fenetre_et_cle_suffixee(self):
        self.ordre.date_prevue -= timedelta(days=30)
        self.doc.name += "-2"
        self.assertEqual(ordres.confirmer_par_banque([self.doc])["vires"], 0)
        self.rattacher()
        self.assertEqual(self.ordre.mouvement, self.doc.name)

    def test_debit_arbitre_a_la_main_salaire_confirme_traite_en_attente(self):
        for champ in ("lien_manuel", "ignore_manuel"):
            with patch.dict(self.doc, {champ: 1}):
                # Traite : jamais de transfert automatique sur un débit rattaché ou ignoré à la main.
                self.assertEqual(ordres.confirmer_par_banque([self.doc])["vires"], 0)
                self.assertEqual(self.ordre.statut, "En attente")
                # Salaire, loyer : l'ordre est confirmé comme avant le rattachement des traites.
                with patch.dict(self.ordre, type_depense="Salaire"), patch.dict(self.doc, operation="VIR TN AUTRE BQ"):
                    self.assertEqual(ordres.confirmer_par_banque([self.doc])["vires"], 1)
                    self.assertEqual((self.ordre.statut, self.ordre.mouvement), ("Vire", self.doc.name))
                self.ordre.update(statut="En attente", mouvement=None)

    def test_refus_ordre_deja_vire_annule_ou_non_traite(self):
        for statut, nature in (("Annule", ordres.TYPE_TRAITE), ("Vire", ordres.TYPE_TRAITE),
                               ("En attente", "Salaire")):
            self.ordre.update(statut=statut, type_depense=nature)
            with self.assertRaisesRegex(frappe.ValidationError, "en attente"):
                self.rattacher()
        self.db.set_value.assert_not_called()

    def test_refus_mauvaise_banque_et_un_millime(self):
        for origine, autre in (("BIAT", "Zitouna"), ("Zitouna", "BIAT")):
            self.banque(origine)
            self.doc.banque = autre
            with self.assertRaisesRegex(frappe.ValidationError, "banque"):
                self.rattacher()
            self.doc.banque = origine
            with patch.dict(self.ordre, montant=124.322), self.assertRaisesRegex(frappe.ValidationError, "millime"):
                self.rattacher()
        self.transfert.insert.assert_not_called()

    def test_refus_credit_ignore_ou_deja_affecte(self):
        for champs in (dict(sens="Credit"), dict(credit=1), dict(statut="Identifie"), dict(ignore_manuel=1),
                       dict(lien_manuel=1), dict(document_name="JE-X"), dict(statut="Ignore")):
            with patch.dict(self.doc, champs), self.assertRaises(frappe.ValidationError):
                self.rattacher()
        self.db.set_value.assert_not_called()

    def test_refus_melange_motif_et_autres_pieces_biat(self):
        for pieces in ([self.autre, self.piece], [self.piece, self.piece]):
            with self.assertRaisesRegex(frappe.ValidationError, "seule traite"):
                self.rattacher(pieces)
        with self.assertRaisesRegex(frappe.ValidationError, "pourquoi"):
            self.rattacher(motif="ok")
        self.banque("BIAT")
        for action in (lambda: self.rattacher([self.autre]), self.detacher):
            with self.assertRaises(frappe.ValidationError):
                action()
        self.db.set_value.assert_not_called()

    def test_pieces_ordinaires_zitouna_gardent_leur_reclassement(self):
        pieces = [self.autre, dict(doctype="Payment Entry", name="PE-A")]
        self.rattacher(pieces)
        self.assertEqual(registry.pieces_du_lien(self.doc.lien_pieces), pieces)
        self.reclassement.assert_called_once_with(persist=True)
        self.detacher()
        self.assertFalse(self.doc.lien_manuel)
        self.assertEqual(self.reclassement.call_count, 2)
        self.transfert.insert.assert_not_called()

    def test_affichage_ordre_anterieur_avec_son_ecriture(self):
        ligne = frappe._dict(self.doc, cle=self.doc.name, document_type="Journal Entry",
                             document_name="JE-2", statut="Identifie")
        ordre = frappe._dict(self.ordre, mouvement=self.doc.name, statut="Vire", journal_entry="JE-2")
        self.db.get_all.side_effect = [[ligne], [ordre], [], []]
        self.db.sql.return_value = [(self.doc.date,)]
        resultat = unwrap(api.get_data)()
        affiche, = resultat["rows"]
        self.assertEqual((affiche.ordre_traite, affiche.document_name, affiche.raison),
                         ("OP-1", "JE-2", "Traite n° 012345 — Fournisseur fictif"))
        self.db.set_value.assert_not_called()

    def test_droits_de_la_page(self):
        self.droits.return_value = False
        for action in (self.candidats, self.rattacher, self.detacher):
            with self.assertRaises(frappe.PermissionError):
                action()
        self.db.set_value.assert_not_called()

    def test_echec_du_transfert_pas_de_lien(self):
        self.transfert.submit.side_effect = ValueError("Échec simulé")
        with self.assertRaisesRegex(frappe.ValidationError, "Confirmation impossible"):
            self.rattacher()
        self.db.rollback.assert_called_once_with(save_point="traite_fournisseur")
        self.db.set_value.assert_not_called()

    def test_echec_enregistrement_du_motif_annule_aussi_le_transfert(self):
        with patch.object(registry, "marquer_lien", side_effect=ValueError("test")):
            with self.assertRaisesRegex(frappe.ValidationError, "Confirmation impossible"):
                self.rattacher()
        self.transfert.submit.assert_called_once()
        self.db.rollback.assert_called_once_with(save_point="traite_fournisseur")

    def test_biat_suit_la_validation_du_brouillon_sans_perdre_le_motif(self):
        self.banque("BIAT")
        self.auto.return_value = False
        self.transfert.docstatus = 0
        self.rattacher()
        self.transfert.submit.assert_not_called()
        self.assertEqual(self.doc.statut, "Identifie non comptabilise")
        self.transfert.docstatus = 1
        self.db.get_all.return_value = [frappe._dict(self.doc, cle=self.doc.name)]
        with patch.object(biat, "charger_contexte", return_value={}):
            res = biat.classer_registre(_frais=False)
        self.assertEqual(res["kpi"]["Debit"]["Identifie"]["nb"], 1)
        self.assertEqual((self.doc.statut, self.doc.lien_motif), ("Identifie", "Avis de débit"))
        self.assertNotIn("brouillon", self.doc.raison)

    def test_ordre_confirme_entre_lecture_et_verrouillage(self):
        with patch.object(ordres, "ordre_vire", return_value=frappe._dict(name="OP-2")):
            self.assertEqual(ordres.confirmer_par_banque([self.doc])["vires"], 0)
            with self.assertRaisesRegex(frappe.ValidationError, "affecté"):
                self.rattacher()
        self.transfert.insert.assert_not_called()

    def test_le_debit_deja_affecte_ne_cache_pas_un_autre_debit_disponible(self):
        premier = dict(self.doc, reference="Réservé", date=self.ordre.date_prevue)
        with patch.object(ordres, "ordre_vire", side_effect=[frappe._dict(name="OP-2"), None]):
            self.assertEqual(ordres.confirmer_par_banque([premier, self.doc])["vires"], 1)
        self.assertEqual(self.ordre.mouvement, self.doc.name)

    def test_automatique_et_reclassement_conservent_la_traite(self):
        self.banque("BIAT")
        self.assertEqual(ordres.confirmer_par_banque([self.doc])["vires"], 1)
        self.assertFalse(self.doc.lien_manuel)
        self.assertEqual(self.doc.raison, "Traite n° 012345 — Fournisseur fictif")
        registry.apply_classifications([dict(cle=self.doc.name, statut="A verifier", raison="inconnu")])
        self.assertEqual((self.doc.statut, self.doc.raison), ("Identifie", "Traite n° 012345 — Fournisseur fictif"))
        self.detacher()
        self.transfert.cancel.assert_called_once()
        self.assertEqual(self.ordre.statut, "En attente")

    def test_detacher_annule_seulement_le_transfert_et_retablit_la_source(self):
        self.rattacher()
        with self.assertRaisesRegex(frappe.ValidationError, "Détachez"):
            self.rattacher([self.autre])
        with self.assertRaisesRegex(frappe.ValidationError, "Détachez"):
            unwrap(api.ignorer)(self.doc.name)
        self.detacher()
        self.transfert.cancel.assert_called_once()
        self.source.cancel.assert_not_called()
        self.assertEqual((self.ordre.statut, self.ordre.journal_entry, self.ordre.mouvement,
                          self.ordre.date_virement, self.ordre.montant_virement), ("En attente", "JE-1", None, None, 0))
        self.assertEqual((self.doc.lien_manuel, self.doc.document_name, self.doc.statut), (0, None, "A verifier"))
        self.db.commit.assert_not_called()

    def test_un_classement_biat_perime_ne_retablit_pas_la_traite_detachee(self):
        self.banque("BIAT")
        classement = self.rattacher()
        self.detacher()
        registry.apply_classifications([dict(classement, cle=self.doc.name)])
        self.assertEqual((self.doc.regle, self.doc.document_name, self.doc.statut), (None, None, "A verifier"))

    def test_refus_si_transfert_modifie_brouillon_ou_source_remplacee(self):
        self.rattacher()
        for cible, champs in ((self.transfert, dict(docstatus=0)), (self.transfert, dict(user_remark="Autre")),
                              (self.ordre, dict(periode="JE-2|012345")), (self.source, dict(docstatus=2)),
                              (self.transfert.accounts[1], dict(credit_in_account_currency=124.322))):
            with patch.dict(cible, champs), self.assertRaisesRegex(frappe.ValidationError, "Détachement refusé"):
                self.detacher()
        self.transfert.cancel.assert_not_called()
        self.assertEqual((self.ordre.statut, self.doc.lien_manuel), ("Vire", 1))

    def test_echec_annulation_rollback(self):
        self.rattacher()
        self.transfert.cancel.side_effect = ValueError("Période fermée")
        with self.assertRaisesRegex(ValueError, "Période fermée"):
            self.detacher()
        self.db.rollback.assert_called_once_with(save_point="detacher_traite")
