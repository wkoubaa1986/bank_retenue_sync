"""Le consolide du partenaire, vu par reglement (10/12/2026).

Le cas reel : octobre 2026 sans commande reporte 425,070 (du par Aqua World). Sa regle : un mois sans
commande DIMINUE L'ECHEANCE de fin de ce mois (31/10), le surplus passe a la suivante. Economiq a paye
1,113 le 08/10, 3 719,000 le 09/11 (31/10 diminue, 2,034 de trop), 3 415,000 le 07/12 (30/11 moins ces
2,034), puis 11,000 le 09/12 pour une commande de DECEMBRE, mise de cote tant que decembre n'est pas
enregistre.

Fonctions pures — a lancer DANS le site comme les autres (un module a la fois).
"""
from __future__ import annotations

import unittest

from bank_retenue_sync.partenaire import echeancier as E


def historique():
    """31/10 (M+2 d'aout + M+1 de septembre), octobre sans commande (report 425,070), novembre."""
    return [
        {"mois": "2026-09", "ajustement": 0.0, "report": 0.0,
         "echeances": [{"date": "2026-10-31", "montant": 4143.149, "deduit": 0.0, "note": "M+1"},
                       {"date": "2026-11-30", "montant": 2285.624, "deduit": 0.0, "note": "M+2"}]},
        {"mois": "2026-10", "ajustement": 425.070, "report": 425.070,
         "echeances": [{"date": "2026-10-31", "montant": 0.0, "deduit": 0.0, "note": "M — néant"}]},
        {"mois": "2026-11", "ajustement": 0.0, "report": 0.0,
         "echeances": [{"date": "2026-11-30", "montant": 1131.694, "deduit": 0.0, "note": "M"},
                       {"date": "2026-12-31", "montant": 1131.694, "deduit": 0.0, "note": "M+1"}]},
    ]


VERSEMENTS = [
    {"payment_entry": "PE-1", "date": "2026-10-08", "montant": 1.113, "mode": "Espèces", "reference": ""},
    {"payment_entry": "PE-3719", "date": "2026-11-09", "montant": 3719.0, "mode": "Espèces", "reference": ""},
    {"payment_entry": "PE-3415", "date": "2026-12-07", "montant": 3415.0, "mode": "Espèces", "reference": "TT"},
    {"payment_entry": "PE-11", "date": "2026-12-09", "montant": 11.0, "mode": "Virement", "reference": "Aramex"},
]

ATTENTE = {"PE-11": {"montant": 11.0, "commandes": ["SAL-ORD-DEC"], "mois": ["2026-12"]}}


def ligne(etat, date):
    return next(l for l in etat["lignes"] if l["date"] == date and l.get("nature") == E.COMMANDES)


class TestMoisSansCommande(unittest.TestCase):
    def test_l_echeance_d_octobre_est_diminuee(self):
        e = E.etat(historique(), VERSEMENTS, ATTENTE)
        octobre = ligne(e, "2026-10-31")
        self.assertEqual((octobre["montant"], octobre["paye"], octobre["reste"]), (3718.079, 3718.079, None))
        self.assertEqual(octobre["reports"], [{"mois": "2026-10", "montant": 425.07}])
        novembre = ligne(e, "2026-11-30")
        self.assertEqual((novembre["montant"], novembre["paye"], novembre["reste"]), (3417.318, 3417.034, 0.284))
        self.assertNotIn("reports", novembre)
        self.assertEqual(ligne(e, "2026-12-31")["montant"], 1131.694)
        self.assertEqual(e["reste"], 1131.978)

    def test_le_surplus_passe_a_l_echeance_suivante_jamais_avant(self):
        hist = [{"mois": "2026-09", "ajustement": 0.0, "report": 0.0,
                 "echeances": [{"date": "2026-09-30", "montant": 50.0, "deduit": 0.0, "note": "M"},
                               {"date": "2026-10-31", "montant": 100.0, "deduit": 0.0, "note": "M+1"},
                               {"date": "2026-11-30", "montant": 100.0, "deduit": 0.0, "note": "M+2"}]},
                {"mois": "2026-10", "ajustement": 130.0, "report": 130.0, "echeances": []}]
        e = E.etat(hist, [])
        self.assertEqual([(l["date"], l["montant"]) for l in e["lignes"]],
                         [("2026-09-30", 50.0), ("2026-11-30", 70.0)])      # 31/10 éteinte, 30 sur le 30/11
        self.assertEqual(E.etat([dict(hist[1], report=500.0)], [])["excedent"], 500.0)   # rien à diminuer : avance

    def test_sans_mise_de_cote_les_11_dt_eteignaient_novembre(self):
        e = E.etat(historique(), VERSEMENTS)
        self.assertIsNone(ligne(e, "2026-11-30")["reste"])
        self.assertEqual(ligne(e, "2026-12-31")["reste"], 1120.978)
        self.assertEqual([(a["payment_entry"], a["montant"], a["commandes"])
                          for a in E.etat(historique(), VERSEMENTS, ATTENTE)["reglements_en_attente"]],
                         [("PE-11", 11.0, ["SAL-ORD-DEC"])])

    def test_mettre_de_cote_ne_prend_que_sa_part(self):
        restants, de_cote = E.mettre_de_cote([{"payment_entry": "A", "montant": 100.0}],
                                             {"A": {"montant": 30.0, "commandes": ["SO"]}})
        self.assertEqual([r["montant"] for r in restants], [70.0])
        self.assertEqual([d["montant"] for d in de_cote], [30.0])
        self.assertEqual(E.mettre_de_cote([{"payment_entry": "A", "montant": 5.0}], None),
                         ([{"payment_entry": "A", "montant": 5.0}], []))


JOUR = "2026-12-10"


def releve(etat, date):
    return next(l for l in etat["releve"] if l["date"] == date)


class TestReleve(unittest.TestCase):
    """Sa demande du 10/12/2026 : la dette bilan dans l'echeance du meme jour ; le reste d'une
    echeance passe a la suivante, son trop-paye la diminue."""

    def _ligne(self, l):
        return (l["du"], l["paye"], l["reste"], (l["reporte"] or {}).get("montant"), l["statut"])

    def test_le_cas_reel(self):
        e = E.etat(historique(), VERSEMENTS, ATTENTE, JOUR)
        octobre, novembre, decembre = e["releve"]
        self.assertEqual(self._ligne(octobre), (3718.079, 3720.113, None, -2.034, "payé"))
        self.assertEqual([r["payment_entry"] for r in octobre["reglements"]], ["PE-1", "PE-3719"])
        self.assertEqual(novembre["report_entrant"], {"date": "2026-10-31", "montant": -2.034})
        self.assertEqual(self._ligne(novembre), (3415.284, 3415.0, None, 0.284, "reporté"))
        self.assertEqual(decembre["report_entrant"], {"date": "2026-11-30", "montant": 0.284})
        self.assertEqual(self._ligne(decembre), (1131.978, None, 1131.978, None, "non_payé"))
        self.assertEqual(e["reste"], 1131.978)

    def test_le_reste_du_est_celui_de_l_imputation(self):
        for jour in ("2026-12-03", JOUR, "2027-01-05"):
            for versements in (VERSEMENTS, VERSEMENTS[:2], []):
                with self.subTest(jour=jour, n=len(versements)):
                    e = E.etat(historique(), versements, ATTENTE, jour)
                    self.assertEqual(e["reste"], E._arr(sum(E._arr(l.get("reste")) for l in e["lignes"])))

    def test_la_dette_bilan_s_ajoute_a_l_echeance_du_meme_jour(self):
        hist = historique() + [{"mois": "2026-12", "ajustement": -10.42, "report": 0.0, "echeances": []}]
        e = E.etat(hist, VERSEMENTS, ATTENTE, JOUR)
        janvier = releve(e, "2027-01-31")
        self.assertEqual((janvier["montant"], janvier["dette_bilan"], janvier["nature"]),
                         (10.42, 10.42, E.DETTE_BILAN))         # seule : sa propre ligne
        hist[-1]["ajustement"] = 0.0
        hist[2]["ajustement"] = -10.42                          # novembre : due le 31/12
        decembre = releve(E.etat(hist, VERSEMENTS, ATTENTE, JOUR), "2026-12-31")
        self.assertEqual((decembre["montant"], decembre["dette_bilan"], decembre["nature"], decembre["du"]),
                         (1142.114, 10.42, E.COMMANDES, 1142.398))
        self.assertNotIn("libelle", decembre)                   # pas une ligne de dette bilan seule
        self.assertEqual(decembre["libelle_dette_bilan"], "Dette bilan 11-2026")

    def test_une_echeance_attendue_ne_se_reporte_pas_avant_son_reglement(self):
        """Le 03/12, le 30/11 n'est pas encore paye : il reste sur le 30/11."""
        e = E.etat(historique(), VERSEMENTS[:2], ATTENTE, "2026-12-03")
        self.assertEqual(self._ligne(releve(e, "2026-11-30")), (3415.284, None, 3415.284, None, "non_payé"))
        self.assertEqual(releve(e, "2026-12-31")["du"], 1131.694)

    def test_une_echeance_jamais_payee_passe_a_la_suivante_quand_celle_ci_tombe(self):
        e = E.etat(historique(), VERSEMENTS[:2], ATTENTE, "2027-01-05")
        self.assertEqual(self._ligne(releve(e, "2026-11-30")), (3415.284, None, None, 3415.284, "reporté"))
        self.assertEqual(releve(e, "2026-12-31")["du"], 4546.978)

    def test_un_reglement_en_avance_compte_pour_l_echeance_suivante(self):
        """Le 31/10 deja couvert, 100,000 le 25/11 sont pour le 30/11, pas un trop-paye du 31/10."""
        versements = VERSEMENTS[:2] + [{"payment_entry": "PE-AV", "date": "2026-11-25", "montant": 100.0}]
        e = E.etat(historique(), versements, ATTENTE, JOUR)
        self.assertEqual([r["payment_entry"] for r in releve(e, "2026-11-30")["reglements"]], ["PE-AV"])
        self.assertEqual(releve(e, "2026-10-31")["reporte"], {"date": "2026-11-30", "montant": -2.034})

    def test_un_report_sans_echeance_a_sa_date_compte_comme_un_reglement(self):
        hist = [{"mois": "2026-07", "ajustement": 0.0, "report": 0.0,
                 "echeances": [{"date": "2026-07-31", "montant": 100.0, "deduit": 0.0, "note": "M"}]},
                {"mois": "2026-10", "ajustement": 150.0, "report": 150.0, "echeances": []}]
        e = E.etat(hist, [], None, JOUR)
        (juillet,) = e["releve"]
        self.assertEqual((juillet["paye"], juillet["reste"], juillet["reglements"][0]["reference"]),
                         (150.0, None, "Ajust. 2026-10 (mois sans échéance)"))
        self.assertEqual((e["reste"], e["excedent"]), (0.0, 50.0))


class TestParReglement(unittest.TestCase):
    def test_chaque_reglement_entier(self):
        e = E.etat(historique(), VERSEMENTS, ATTENTE)
        regs = {r["payment_entry"]: r for r in e["reglements"]}
        self.assertEqual([r["payment_entry"] for r in e["reglements"]], ["PE-11", "PE-3415", "PE-3719", "PE-1"])
        # 3 415,000 paie novembre d'un bloc ; 3 719,000 paie le 31/10, dont 2,034 de trop qui
        # diminuent le 30/11 (le releve, 10/12/2026).
        self.assertEqual([(p["type"], p["date"], p["montant"]) for p in regs["PE-3415"]["parts"]],
                         [("echeance", "2026-11-30", 3415.0)])
        self.assertEqual([(p["date"], p["montant"], p.get("trop_paye"), p.get("vers"))
                          for p in regs["PE-3719"]["parts"]],
                         [("2026-10-31", 3719.0, 2.034, "2026-11-30")])
        self.assertEqual(regs["PE-3415"]["excedent"], 0.0)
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
        (part,) = regs["PE-C"]["parts"]
        self.assertEqual((part["montant"], part["trop_paye"], part["vers"]), (150.0, 50.0, None))
        self.assertEqual(e["excedent"], 50.0)      # plus d'echeance : une avance

    def test_tout_l_argent_est_explique(self):
        e = E.etat(historique(), VERSEMENTS, ATTENTE)
        for r in e["reglements"]:
            self.assertAlmostEqual(sum(p["montant"] for p in r["parts"]) + r["excedent"], r["montant"], places=3)
