"""Lecture et comptabilisation d’une note, hors site et sans appel externe."""
import json
import unittest
from unittest.mock import Mock, patch

from bank_retenue_sync.ai import invoice_extract
from bank_retenue_sync.expenses import journal as J
from bank_retenue_sync.expenses import reglement
from bank_retenue_sync.tej import emis_journal


class TestNote(unittest.TestCase):
    def ecriture(self, taux=3, **champs):
        extraction = dict(invoice_date="2026-12-22", invoice_no="054/26", total_ht=200,
                          total_tva=38, timbre_fiscal=1, total_ttc=239, net_a_payer=239)
        extraction.update(champs)
        regle = {"taux": taux} if taux is not None else None
        with patch.object(J, "frappe") as f, patch.object(J.recurrentes, "regle", return_value=regle):
            je = J.create_honoraire_journal_entry(extraction, insert=False)
            self.assertIs(je, f.new_doc.return_value)
            je.insert.assert_not_called()
            lignes = [args[1] for args, _ in je.append.call_args_list]
            return je, {l["account"]: l["credit_in_account_currency"] or -l["debit_in_account_currency"]
                        for l in lignes}

    def test_numero_lu_sans_perdre_le_zero_ni_la_barre(self):
        client = Mock()
        rep = client.chat.completions.create.return_value
        rep.choices = [Mock()]
        rep.choices[0].message.content = json.dumps({"invoice_no": "054/26"})
        with patch.object(invoice_extract, "_get_client_model_temp", return_value=(client, "test", 0)), \
                patch.object(invoice_extract, "pdf_to_text", return_value="Note n° 054/26"):
            self.assertEqual(invoice_extract.extract_honoraire(b"")["invoice_no"], "054/26")
        consigne = client.chat.completions.create.call_args.kwargs["messages"][0]["content"]
        for texte in ("invoice_no", "54/26", "NIBEFE-I13-2026-000066"):
            self.assertIn(texte, consigne)

    def test_numero_relu_par_tej_avant_et_apres_reglement(self):
        for numero in ("54/26", "NIBEFE-I13-2026-000066"):
            je, _ = self.ecriture(invoice_no=numero, retenue_source=7.17)
            for remarque in (je.user_remark, reglement._remarque_reglee(je.user_remark, "FTTEST")):
                self.assertEqual(emis_journal.lire_piece(remarque)["numero_facture"], numero)

    def test_numero_imprime_conserve_sans_injecter_de_texte_dans_la_remarque(self):
        je, _ = self.ecriture(invoice_no="  AB  001-2 / 26  ")
        self.assertTrue(je.user_remark.endswith(" | Facture n° AB  001-2 / 26"))
        for numero in ("néant", "12 | Réf de paiement", "AB\n123", "12\t34", "12.34", "12_34", "1" * 150):
            with self.subTest(numero=numero):
                je, _ = self.ecriture(invoice_no=numero)
                self.assertNotIn("Facture n°", je.user_remark)

    def test_retenue_absente_sur_la_note(self):
        je, lignes = self.ecriture()
        self.assertEqual(lignes, {J.HONORAIRE_CHARGE_ACCOUNT: -201, J.HONORAIRE_TVA_ACCOUNT: -38,
                                  J.HONORAIRE_RS_ACCOUNT: 7.14, J.HONORAIRE_CREDIT_ACCOUNT: 231.86})
        self.assertEqual(je.cheque_no, "Note d'honoraire comptable 11-2026")
        self.assertEqual(je.user_remark, "Note d'honoraire comptable 2026-11 | Facture n° 054/26")

    def test_retenue_differente_signalee_et_taux_regle(self):
        je, lignes = self.ecriture(taux=4, retenue_source=7.14, net_a_payer=231.86)
        self.assertEqual(lignes[J.HONORAIRE_RS_ACCOUNT], 9.52)
        self.assertEqual(lignes[J.HONORAIRE_CREDIT_ACCOUNT], 229.48)
        self.assertIn("indiquée 7,140 DT, retenue calculée 9,520 DT", je.user_remark)

    def test_nouvelle_note_sans_numero_lisible(self):
        je, lignes = self.ecriture(invoice_no=None, total_ht=250, total_tva=47.5, total_ttc=298.5,
                                   retenue_source=8.925, net_a_payer=289.575)
        self.assertEqual(lignes[J.HONORAIRE_RS_ACCOUNT], 8.925)
        self.assertEqual(je.user_remark, "Note d'honoraire comptable 2026-11")

    def test_pas_de_regle_comportement_initial(self):
        je, lignes = self.ecriture(taux=None)
        self.assertNotIn(J.HONORAIRE_RS_ACCOUNT, lignes)
        self.assertEqual(lignes[J.HONORAIRE_CREDIT_ACCOUNT], 239)
        self.assertEqual(je.user_remark, "Note d'honoraire comptable 2026-11")

    def test_un_ttc_incoherent_ne_devient_pas_une_ecriture_equilibree(self):
        with self.assertRaisesRegex(J.UnbalancedEntry, "ne correspond pas"):
            self.ecriture(total_ttc=230)

    def test_ttc_non_lu_refuse_seulement_sous_regle_active(self):
        for valeur in (0, "0.000", None, ""):
            with self.subTest(total=valeur), self.assertRaisesRegex(J.UnbalancedEntry, "(?i)total de la note non lu"):
                self.ecriture(total_ttc=valeur)
        _, lignes = self.ecriture(taux=None, total_ttc=0)
        self.assertEqual(lignes[J.HONORAIRE_CREDIT_ACCOUNT], 239)
