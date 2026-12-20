"""Confirmation d'une traite sur factures d'achat, sans site ni appel bancaire."""
from datetime import date
import unittest
from unittest.mock import Mock, patch

import frappe

from bank_retenue_sync.bank import registry
from bank_retenue_sync.bank_retenue_sync.report.paiements_a_venir import paiements_a_venir
from bank_retenue_sync.expenses import journal, ordres, reglement


class TestTraiteFournisseur(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(frappe, "get_system_settings", return_value=None))
        self.ordre = frappe._dict(name="OP-1", journal_entry="JE-1", type_depense="Traite bancaire",
                                  libelle="Traite test", montant=124.321, date_prevue=date(2026, 12, 21),
                                  statut=ordres.STATUT_ATTENTE, compte_banque=reglement.BANK_ACCOUNT)
        self.mouvement = dict(date=date(2026, 12, 22), debit=124.321, reference="TEST103", ordre_traite="OP-1")
        self.decouvert = reglement.cycle("traite")["compte"]
        self.source = frappe._dict(name="JE-1", docstatus=1, company="Test", cheque_no="012345",
                                   posting_date=date(2026, 12, 10), cancel=Mock(), accounts=[
            frappe._dict(account="Créditeurs", reference_type="Purchase Invoice", reference_name="PI-1",
                         party="Test", party_type="Supplier", debit_in_account_currency=124.321),
            frappe._dict(account=self.decouvert, credit_in_account_currency=124.321),
        ])
        self.transfert = frappe._dict(name="JE-2", accounts=[], insert=Mock(), submit=Mock())
        self.transfert.append = lambda champ, ligne: self.transfert[champ].append(frappe._dict(ligne))
        self.db = self.enterContext(patch.object(frappe, "db", Mock()))
        self.db.get_all.return_value = []
        self.db.get_value.return_value = "BIAT - A&S"
        self.db.exists.return_value = True
        self.db.set_value.side_effect = lambda dt, nom, champs: self.ordre.update(champs)
        self.enterContext(patch.object(ordres, "ordres_en_attente", side_effect=lambda: (
            [frappe._dict(self.ordre)] if self.ordre.statut == ordres.STATUT_ATTENTE else [])))
        self.enterContext(patch.object(frappe, "get_doc", side_effect=lambda dt, nom, **kw: (
            self.ordre if dt == ordres.DOCTYPE else self.source)))
        self.enterContext(patch.object(frappe, "new_doc", return_value=self.transfert))
        self.racine = self.enterContext(patch.object(frappe, "get_cached_value", return_value="Liability"))
        self.auto = self.enterContext(patch.object(journal, "_auto_submit_enabled", return_value=True))
        self.supprimer = self.enterContext(patch.object(frappe, "delete_doc"))

    def confirmer(self):
        return ordres.confirmer_par_banque([self.mouvement])

    def test_le_transfert_ne_rouvre_pas_la_facture_et_ne_se_repete_pas(self):
        avant = [dict(l) for l in self.source.accounts]
        res = self.confirmer()
        self.assertEqual(res["vires"], 1, res)
        self.assertEqual(res["detail"][0]["je_anticipee"], self.source.name)
        self.assertEqual(self.ordre.journal_entry, self.transfert.name)
        self.assertEqual(self.ordre.mouvement, registry.movement_key(self.mouvement))
        self.assertEqual(self.ordre.date_virement, self.mouvement["date"])
        self.assertEqual(self.transfert.posting_date, self.mouvement["date"])
        self.assertEqual(self.transfert.mode_of_payment, "Traite bancaire LC")
        debit, credit = self.transfert.accounts
        self.assertEqual((debit.account, debit.debit_in_account_currency), (self.decouvert, 124.321))
        self.assertEqual((debit.reference_type, debit.reference_name), ("Journal Entry", self.source.name))
        self.assertEqual((credit.account, credit.credit_in_account_currency), (reglement.BANK_ACCOUNT, 124.321))
        for lien in (self.source.name, self.ordre.name, "Réf de paiement : TEST103"):
            self.assertIn(lien, self.transfert.user_remark)
        self.assertEqual(self.confirmer()["vires"], 0)
        self.transfert.insert.assert_called_once()
        self.transfert.submit.assert_called_once()
        self.assertEqual(self.source.accounts, avant)
        self.source.cancel.assert_not_called()
        self.supprimer.assert_not_called()

    def test_banque_du_debit_et_reglage_de_relecture(self):
        self.ordre.compte_banque = "BIAT - A&S"
        self.mouvement.update(banque="BIAT", compte_banque="BIAT - A&S")
        self.auto.return_value = False
        self.racine.return_value = "Asset"
        self.assertEqual(self.confirmer()["vires"], 1)
        self.assertEqual(self.transfert.accounts[1].account, "BIAT - A&S")
        self.assertIsNone(self.transfert.accounts[0].reference_type)
        self.assertIn(self.source.name, self.transfert.user_remark)
        self.transfert.submit.assert_not_called()

    def test_banque_nomme_seule_sur_le_mouvement(self):
        self.ordre.compte_banque = "BIAT - A&S"
        ligne = frappe._dict(date=self.mouvement["date"], debit=124.321, reference="TEST105")
        with patch.object(self.db, "get_all", return_value=[ligne]) as lecture:
            mouvement, = registry.registry_as_movements(banque="BIAT")
            self.assertEqual(lecture.call_args.kwargs["filters"], {"banque": "BIAT"})
        self.assertEqual(mouvement["banque"], "BIAT")
        self.assertEqual(ordres.confirmer_par_banque([mouvement])["en_attente"], 1)
        self.mouvement = dict(mouvement, ordre_traite=self.ordre.name)
        self.assertEqual(self.confirmer()["vires"], 1)
        self.assertEqual(self.transfert.accounts[1].account, "BIAT - A&S")
        self.assertEqual(self.ordre.mouvement, registry.movement_key(self.mouvement, "BIAT"))

    def test_paiements_a_venir_porte_la_banque_de_chaque_ordre(self):
        autre = frappe._dict(self.ordre, name="OP-2", compte_banque="BIAT - A&S")
        self.db.get_all.return_value = [self.ordre, autre]
        with patch.object(paiements_a_venir, "nowdate", return_value="2026-12-15"), \
                patch.object(paiements_a_venir, "_", side_effect=str):
            colonnes, lignes, *_ = paiements_a_venir.execute()
        self.assertIn("compte_banque", self.db.get_all.call_args.kwargs["fields"])
        self.assertIn("compte_banque", [c["fieldname"] for c in colonnes])
        self.assertEqual([l["compte_banque"] for l in lignes], [reglement.BANK_ACCOUNT, "BIAT - A&S"])

    def test_pas_de_confirmation_par_montant_date_ni_sur_une_autre_banque(self):
        for compte, autre in ((reglement.BANK_ACCOUNT, "BIAT"), ("BIAT - A&S", "Zitouna")):
            self.ordre.compte_banque = compte
            banque = "BIAT" if autre == "Zitouna" else "Zitouna"
            for m in (dict(self.mouvement, banque=banque, ordre_traite=None),
                      dict(self.mouvement, banque=banque, ordre_traite="OP-2"),
                      dict(self.mouvement, banque=autre),
                      dict(self.mouvement, banque=banque, compte_banque="Autre")):
                self.assertIsNone(ordres.ordre_en_attente_pour(m, [self.ordre]))
                self.assertEqual(ordres.confirmer_par_banque([m])["en_attente"], 1)
            self.assertIs(ordres.ordre_en_attente_pour(dict(self.mouvement, banque=banque), [self.ordre]), self.ordre)
        self.assertEqual(self.confirmer()["en_attente"], 1)  # registre sans banque = Zitouna
        self.db.set_value.assert_not_called()
        self.transfert.insert.assert_not_called()

    def test_ancienne_traite_et_ordre_sans_banque(self):
        self.ordre.compte_banque = None
        self.mouvement["banque"] = "BIAT"
        self.assertEqual(self.confirmer()["en_attente"], 1)
        self.mouvement["banque"] = "Zitouna"
        self.assertEqual(self.confirmer()["vires"], 1)
        self.assertEqual(self.transfert.accounts[1].account, reglement.BANK_ACCOUNT)

    def test_banque_changee_au_verrouillage(self):
        attente = frappe._dict(self.ordre)
        self.ordre.compte_banque = "BIAT - A&S"
        with patch.object(ordres, "ordres_en_attente", return_value=[attente]):
            self.assertEqual(self.confirmer()["en_attente"], 1)
        self.db.set_value.assert_not_called()
        self.transfert.insert.assert_not_called()

    def test_echec_du_transfert_annule_le_brouillon_et_permet_la_reprise(self):
        self.transfert.submit.side_effect = ValueError("Échec simulé")
        res = self.confirmer()
        self.assertEqual((res["vires"], res["en_attente"]), (0, 1))
        self.assertIn("Échec simulé", res["detail"][0]["erreur_reglement"])
        self.db.rollback.assert_called_once_with(save_point="traite_fournisseur")
        self.db.set_value.assert_not_called()
        self.source.cancel.assert_not_called()
        self.supprimer.assert_not_called()
        self.transfert.submit.side_effect = None
        self.transfert.accounts.clear()
        self.assertEqual(self.confirmer()["vires"], 1)

    def test_source_annulee_ou_montant_modifie_aucun_transfert(self):
        self.source.docstatus = 2
        self.assertEqual(self.confirmer()["en_attente"], 1)
        self.source.docstatus = 1
        self.source.accounts[-1].credit_in_account_currency = 120
        self.assertEqual(self.confirmer()["en_attente"], 1)
        self.transfert.insert.assert_not_called()
        self.db.set_value.assert_not_called()

    def test_un_debit_consomme_ne_solde_pas_un_second_ordre(self):
        self.db.get_all.return_value = [registry.movement_key(self.mouvement)]
        self.assertEqual(self.confirmer()["en_attente"], 1)
        self.transfert.insert.assert_not_called()

    def test_le_montant_exact_prime_sur_un_debit_voisin_a_l_echeance(self):
        autre = dict(self.mouvement, date=self.ordre.date_prevue, debit=124.322)
        self.assertEqual(ordres.confirmer_par_banque([autre])["en_attente"], 1)
        self.assertEqual(ordres.confirmer_par_banque([autre, self.mouvement])["vires"], 1)
        self.assertEqual(self.ordre.date_virement, self.mouvement["date"])

    def test_ordre_deja_confirme_pendant_le_verrouillage(self):
        attente = frappe._dict(self.ordre)
        self.ordre.statut = ordres.STATUT_VIRE
        with patch.object(ordres, "ordres_en_attente", return_value=[attente]):
            self.assertEqual(self.confirmer()["vires"], 0)
        self.db.set_value.assert_not_called()
        self.transfert.insert.assert_not_called()

    def test_aucun_cycle_ne_peut_detruire_le_reglement(self):
        for cle in ("traite", "honoraire", "calendrier"):
            with self.assertRaisesRegex(ValueError, "facture"):
                reglement.regler({"name": "JE-1", "montant": 124.321}, self.mouvement, cle=cle)
        self.source.cancel.assert_not_called()
        self.supprimer.assert_not_called()

    def test_la_traite_de_depense_garde_son_chemin(self):
        self.source.accounts[0].reference_type = None
        self.ordre.compte_banque = "BIAT - A&S"
        self.mouvement["banque"] = "BIAT"
        with patch.object(reglement, "regler", return_value={"je": "JE-R", "je_ancienne": "JE-1"}) as regler:
            self.assertEqual(self.confirmer()["vires"], 1)
        self.assertEqual(regler.call_args.kwargs["cle"], "traite")
        self.assertEqual(regler.call_args.args[1]["compte_banque"], self.ordre.compte_banque)
        self.transfert.insert.assert_not_called()

    def test_depense_fractionnee_ne_supprime_pas_la_seconde_echeance(self):
        self.source.accounts[0].reference_type = None
        self.source.accounts[0].debit_in_account_currency = 200
        self.source.accounts.append(frappe._dict(account=self.decouvert, credit_in_account_currency=75.679))
        self.ordre.periode = "JE-1|001056"
        self.assertEqual(self.confirmer()["vires"], 1)
        self.assertEqual(self.transfert.cheque_no, "001056")
        self.assertEqual(self.transfert.accounts[0].debit_in_account_currency, 124.321)
        self.source.cancel.assert_not_called()
        self.supprimer.assert_not_called()
