"""Le consolide du partenaire, vu par reglement (10/12/2026).

Le cas reel : octobre 2026 sans commande reporte 425,070 ; Economiq paie 3 415,000 le 07/12 (ce
qu'il devait, report deduit) puis 11,000 le 09/12 pour une commande de DECEMBRE. Avant : les 11 DT
eteignaient le 30/11 et le reste du report apparaissait sur le 31/12 (« −10,716 »).

Fonctions pures — a lancer DANS le site comme les autres (un module a la fois).
"""
from __future__ import annotations

import unittest

from bank_retenue_sync.partenaire import echeancier as E


def historique():
    """Septembre (reste du 31/10, M+2 au 30/11), octobre sans commande (report 425,070), novembre."""
    return [
        {"mois": "2026-09", "ajustement": 0.0, "report": 0.0,
         "echeances": [{"date": "2026-10-31", "montant": 423.036, "deduit": 0.0, "note": "M+1 (reste)"},
                       {"date": "2026-11-30", "montant": 2285.624, "deduit": 0.0, "note": "M+2"}]},
        {"mois": "2026-10", "ajustement": 425.070, "report": 425.070,
         "echeances": [{"date": "2026-10-31", "montant": 0.0, "deduit": 0.0, "note": "M — néant"}]},
        {"mois": "2026-11", "ajustement": 0.0, "report": 0.0,
         "echeances": [{"date": "2026-11-30", "montant": 1131.694, "deduit": 0.0, "note": "M"},
                       {"date": "2026-12-31", "montant": 1131.694, "deduit": 0.0, "note": "M+1"}]},
    ]


VERSEMENTS = [
    {"payment_entry": "PE-3415", "date": "2026-12-07", "montant": 3415.0, "mode": "Espèces", "reference": "TT"},
    {"payment_entry": "PE-11", "date": "2026-12-09", "montant": 11.0, "mode": "Virement", "reference": "Aramex"},
]

ATTENTE = {"PE-11": {"montant": 11.0, "commandes": ["SAL-ORD-DEC"], "mois": ["2026-12"]}}


def ligne(etat, date):
    return next(l for l in etat["lignes"] if l["date"] == date and l.get("nature") == E.COMMANDES)


class TestReglementMisDeCote(unittest.TestCase):
    def test_avant_les_11_dt_eteignaient_le_30_11(self):
        e = E.etat(historique(), VERSEMENTS)
        self.assertIsNone(ligne(e, "2026-11-30")["reste"])
        self.assertEqual(ligne(e, "2026-12-31")["montant"], 1120.978)          # le « −10,716 »

    def test_mis_de_cote_le_30_11_garde_ses_0_284(self):
        e = E.etat(historique(), VERSEMENTS, ATTENTE)
        nov = ligne(e, "2026-11-30")
        self.assertEqual((nov["montant"], nov["paye"], nov["reste"]), (2992.248, 2991.964, 0.284))
        self.assertEqual(nov["reports"], [{"mois": "2026-10", "montant": 425.07}])
        self.assertEqual(ligne(e, "2026-12-31")["montant"], 1131.694)
        self.assertNotIn("reports", ligne(e, "2026-12-31"))
        self.assertEqual([(a["payment_entry"], a["montant"], a["commandes"]) for a in e["reglements_en_attente"]],
                         [("PE-11", 11.0, ["SAL-ORD-DEC"])])

    def test_mettre_de_cote_ne_prend_que_sa_part(self):
        restants, de_cote = E.mettre_de_cote([{"payment_entry": "A", "montant": 100.0}],
                                             {"A": {"montant": 30.0, "commandes": ["SO"]}})
        self.assertEqual([r["montant"] for r in restants], [70.0])
        self.assertEqual([d["montant"] for d in de_cote], [30.0])
        self.assertEqual(E.mettre_de_cote([{"payment_entry": "A", "montant": 5.0}], None),
                         ([{"payment_entry": "A", "montant": 5.0}], []))


class TestParReglement(unittest.TestCase):
    def test_chaque_reglement_entier(self):
        e = E.etat(historique(), VERSEMENTS, ATTENTE)
        regs = {r["payment_entry"]: r for r in e["reglements"]}
        self.assertEqual([r["payment_entry"] for r in e["reglements"]], ["PE-11", "PE-3415"])   # récent d'abord
        p3415 = regs["PE-3415"]
        self.assertEqual([(p["type"], p["date"], p["montant"]) for p in p3415["parts"]],
                         [("echeance", "2026-10-31", 423.036), ("echeance", "2026-11-30", 2991.964)])
        self.assertEqual(p3415["excedent"], 0.0)
        self.assertEqual([(p["type"], p["montant"], p["commandes"]) for p in regs["PE-11"]["parts"]],
                         [("attente", 11.0, ["SAL-ORD-DEC"])])

    def test_paye_a_la_commande_et_excedent(self):
        hist = [{"mois": "2026-11", "ajustement": 0.0, "report": 0.0, "base_sur_dette": True,
                 "reglements_deduits": [{"payment_entry": "PE-B", "montant": 11.0}],
                 "echeances": [{"date": "2026-11-30", "montant": 100.0, "deduit": 0.0, "note": "M"}]}]
        versements = [{"payment_entry": "PE-B", "date": "2026-11-18", "montant": 11.0},
                      {"payment_entry": "PE-C", "date": "2026-11-20", "montant": 150.0}]
        e = E.etat(hist, versements)
        regs = {r["payment_entry"]: r for r in e["reglements"]}
        self.assertEqual([(p["type"], p["mois"], p["montant"]) for p in regs["PE-B"]["parts"]],
                         [("base", "2026-11", 11.0)])
        self.assertEqual(([p["montant"] for p in regs["PE-C"]["parts"]], regs["PE-C"]["excedent"]), ([100.0], 50.0))
        self.assertEqual(e["excedent"], 50.0)

    def test_tout_l_argent_est_explique(self):
        e = E.etat(historique(), VERSEMENTS, ATTENTE)
        for r in e["reglements"]:
            self.assertAlmostEqual(sum(p["montant"] for p in r["parts"]) + r["excedent"], r["montant"], places=3)
