"""Projection mensuelle des retenues récurrentes, sans site."""
import inspect
import unittest
from datetime import date
from unittest.mock import patch

import frappe

from bank_retenue_sync.api import cloture
from bank_retenue_sync.expenses import reglement
from bank_retenue_sync.facturation import declaration
from bank_retenue_sync.tej import recurrentes


class TestDeclarationRecurrentes(unittest.TestCase):
    def projection(self, **charges):
        hyp = declaration.hypotheses_par_defaut("2026-12")
        estimation = declaration.estimer({"charges": charges}, hyp)
        return {l["cle"]: (l["base"], l["montant"], l["source"]) for l in estimation["retenues"]["lignes"]}

    def test_loyer_change_et_note_payee_sans_retenue(self):
        for vire, base, retenue in [(6050, 3361.111, 336.111), (6655, 3697.222, 369.722)]:
            p = self.projection(loyer={"vire": vire, "date": "2026-12-15", "taux": 10},
                                honoraires={"notes": [{"total": 298.5, "tva": 47.5}]})
            self.assertEqual(p["loyer"], (base, retenue, "exacte"))
            self.assertEqual(p["honoraires"], (297.5, 8.925, "exacte"))

    def test_taux_regles_et_arrondi_par_note(self):
        p = self.projection(loyer={"vire": 1900, "date": "2026-12-15", "taux": 5},
                            honoraires={"notes": [{"total": 100.01, "tva": 0}] * 2, "taux": 4})
        self.assertEqual(p["loyer"], (1000, 50, "exacte"))
        self.assertEqual(p["honoraires"], (200.02, 8, "exacte"))

    def test_sans_piece_hypotheses_et_sans_regle_ancien_calcul(self):
        p = self.projection(honoraires={"notes": []}, honoraires_retenue=21.42)
        self.assertEqual(p["loyer"], (3055.555, 305.555, "hypothese"))
        self.assertEqual(p["honoraires"], (238, 7.14, "hypothese"))
        self.assertEqual(self.projection(honoraires_retenue=21.42)["honoraires"], (714, 21.42, "exacte"))
        with patch.object(recurrentes, "regles", return_value=[]), patch.object(cloture, "frappe") as f, \
                patch.object(reglement, "notes_honoraires") as notes:
            self.assertEqual(cloture._retenues_recurrentes("2026-11-01", "2026-11-30"), {})
            notes.assert_not_called()
            f.get_all.assert_not_called()

    def test_avant_la_regle_les_notes_saisies_au_net_ne_remplacent_pas_l_hypothese(self):
        hon = {"nature": "Honoraires", "depuis": "2026-11-01", "arrieres_depuis": date(2026, 8, 15)}
        with patch.object(recurrentes, "regles", return_value=[hon]), \
                patch.object(reglement, "notes_honoraires") as notes:
            for mois, net, tva, base in (("2026-06", 463.72, 76, 476), ("2026-07", 231.86, 38, 238)):
                notes.return_value = [dict(name="N", total=net, tva=tva, docstatus=1)]
                charges = cloture._retenues_recurrentes(*cloture.periode.bornes(mois))
                hyp = declaration.hypotheses_par_defaut(mois)
                for valeur in (base, base + 10):
                    corrige = declaration.fusionner_hypotheses(hyp, {"honoraires_base": valeur})
                    res = declaration.estimer({"charges": charges}, corrige)
                    ligne = next(l for l in res["retenues"]["lignes"] if l["cle"] == "honoraires")
                    self.assertEqual((ligne["base"], ligne["montant"], ligne["source"]),
                                     (valeur, round(valeur * 0.03, 3), "hypothese"))
            notes.assert_not_called()
            notes.return_value = [dict(name="N", total=239, tva=38, docstatus=1)]
            aout = cloture._retenues_recurrentes("2026-08-01", "2026-08-31")
            self.assertEqual(self.projection(**aout)["honoraires"], (238, 7.14, "exacte"))
            hon["arrieres_depuis"] = None
            self.assertNotIn("honoraires", cloture._retenues_recurrentes("2026-10-01", "2026-10-31"))
            self.assertIn("honoraires", cloture._retenues_recurrentes("2026-11-01", "2026-11-30"))

    @patch("frappe.get_system_settings", new=lambda key: None)
    def test_ecran_dernier_loyer_identifie_et_note_du_mois_sans_tripler_le_rattrapage(self):
        regles = [{"nature": "Loyer", "motif_virement": "bailleur", "taux": 10,
                   "depuis": "2026-12-16", "identifiant": "PRIVE"},
                  {"nature": "Honoraires", "motif_virement": "cabinet", "taux": 3}]
        virements = [{"operation": op, "date": date, "debit": montant} for op, date, montant in (
            ("COM VIR BAILLEUR", "2026-12-15", 2), ("VIR AUTRE", "2026-12-15", 500),
            ("VIR BAILLEUR", "2026-12-15", 6050), ("VIR BAILLEUR", "2026-10-15", 5500))]
        periode = {"debut": "2026-12-01", "fin": "2026-12-31"}
        note = dict(name="N", total=239, tva=38, docstatus=1)
        with patch.object(cloture, "_guard"), patch.object(cloture, "frappe") as f, \
                patch.object(recurrentes, "regles", return_value=regles), \
                patch.object(reglement, "notes_honoraires", return_value=[note, dict(note, docstatus=0)]) as notes, \
                patch.object(cloture.M_factures, "liste", return_value={"periode": periode, "totaux": {}}), \
                patch.object(cloture.M_charges, "liste", return_value={"blocs": []}), \
                patch.object(cloture.M_dossier, "retardataires_du_dossier", return_value=[]):
            f.get_all.return_value = virements
            f.db.sql.return_value = [frappe._dict(voucher_no="N", credit=21.42, remarque=""),
                                     frappe._dict(voucher_no="A", credit=1, remarque="achat")]
            res = inspect.unwrap(cloture.get_declaration)("2026-12", {"loyer_base": 42, "honoraires_base": 27})
        notes.assert_called_once_with(periode["debut"], periode["fin"])
        self.assertEqual(f.get_all.call_args.kwargs["filters"]["date"], ["<=", periode["fin"]])
        self.assertEqual(f.get_all.call_args.kwargs["filters"]["statut"], "Identifie")
        self.assertNotIn("PRIVE", str(res))
        lignes = res["estimation"]["retenues"]["lignes"]
        self.assertEqual([l["montant"] for l in lignes[2:]], [336.111, 7.14, 1])
        self.assertIn("15/12/2026", lignes[2]["note"])
        self.assertIn("hors rattrapages", lignes[3]["note"])
        self.assertEqual(res["estimation"]["recap"]["rs"], round(sum(l["montant"] for l in lignes), 3))
