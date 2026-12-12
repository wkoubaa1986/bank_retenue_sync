"""Régressions du rapport Banque, avec des pièces et des montants fictifs."""
import json
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import frappe

from bank_retenue_sync import install
from bank_retenue_sync.bank_retenue_sync.report.flux_de_tresorerie import flux_de_tresorerie as rapport
from bank_retenue_sync.bank_retenue_sync.report.flux_de_tresorerie import sources as src
from bank_retenue_sync.bank_retenue_sync.report.flux_de_tresorerie import simulation as sim

DEBUT = date(2026, 1, 1)
FIN = date(2026, 3, 31)


def mouvement(montant, compte=src.ZITOUNA, piece="JV1", poste=src.AUTRES):
    return src.Flux(DEBUT, compte, montant, src.JOURNAL, piece, poste, "")


class TestFluxTresorerie(unittest.TestCase):
    def test_formule_carte_et_versements_exclus(self):
        config = {"excluded_versements": [{"versement_ref": "EXCLU"}]}
        donnees = {
            "entrees_detail": [dict(date=DEBUT, montant=501.123, erp_name="SI", client="Client")],
            "sorties_achat": [dict(date=DEBUT, montant=5, invoice_number="PI", supplier="Fournisseur")],
            "sorties_dep": [dict(date=DEBUT, montant=10.001, journal_entry_number="DEP")],
            "versements": [dict(date=DEBUT, montant=100, journal_entry_number=ref) for ref in ("JV1", "EXCLU")],
        }
        lignes, exclus = src.flux_caisse(config, donnees)
        self.assertEqual(exclus, {"EXCLU"})
        self.assertEqual(sum(l.montant for l in lignes), 386122)
        lignes.extend([mouvement(100000, src.BIAT), mouvement(100000, piece="EXCLU")])
        nets = {(DEBUT, src.JOURNAL, piece): -100000 for piece in ("JV1", "EXCLU")}
        lignes = list(src.transferts(lignes, nets, exclus))
        total = rapport._bilan(lignes, 0)
        self.assertEqual(total["entrees"], 501123)
        self.assertEqual(total["hors_carte"], 100000)
        self.assertEqual(total["sorties"], 15001)
        self.assertEqual(total["transferts"], 0)
        self.assertEqual(total["solde"], 586122)
        self.assertEqual(sum(l.poste == src.TRANSFERT for l in lignes), 2)
        detail = rapport._detail(lignes, rapport.DETAIL)[1]
        self.assertEqual(sum(r["entree"] or 0 for r in detail), 501.123)
        self.assertEqual(sum(r["hors_carte"] or 0 for r in detail), 100)
        rows = rapport._transferts(lignes, src.CAISSE)[1]
        self.assertEqual([(r["piece"], r["statut"]) for r in rows],
                         [("JV1", "Inclus dans la carte"), ("EXCLU", "Exclu de la carte")])
        self.assertEqual(sum(r["sortie"] or 0 for r in detail), 15.001)
        self.assertEqual(sum(r["transfert"] or 0 for r in detail), 0)

    def test_transfert_partiel_et_deux_sens_sur_une_meme_banque(self):
        lignes = list(src.transferts([mouvement(-600), mouvement(500, src.BIAT)]))
        self.assertEqual(rapport._bilan(lignes, 0)["sorties"], 100)
        self.assertEqual(rapport._bilan([l for l in lignes if l.compte == src.BIAT], 20)["solde"], 520)
        transfert = rapport._transferts(lignes, src.BIAT)[1]
        self.assertEqual(len(transfert), 1)
        self.assertEqual((transfert[0]["origine"], transfert[0]["destination"]), (src.ZITOUNA, src.BIAT))
        self.assertFalse(rapport._transferts(lignes, src.CAISSE)[1])
        meme_banque = list(src.transferts([mouvement(-400), mouvement(300)]))
        self.assertEqual(rapport._bilan(meme_banque, 0)["entrees"], 300)
        self.assertEqual(rapport._bilan(meme_banque, 0)["sorties"], 400)

    def test_retrait_des_deux_banques_avec_frais_sans_ajout_a_la_carte(self):
        for banque, type_piece in ((src.BIAT, "Payment Entry"), (src.ZITOUNA, src.JOURNAL)):
            with self.subTest(banque=banque):
                retrait = mouvement(-102500, banque)
                retrait.type_piece = type_piece
                lignes = list(src.transferts([retrait], {(DEBUT, type_piece, "JV1"): 100000}))
                bilan = rapport._bilan(lignes, 400000)
                self.assertEqual((bilan["sorties"], bilan["hors_carte"], bilan["solde"]), (2500, -100000, 297500))
                self.assertFalse(any(l.compte == src.CAISSE for l in lignes))
                for compte in (rapport.TOUS, banque, src.CAISSE):
                    _, rows, _, _, resume = rapport.presenter({}, lignes, DEBUT, FIN, compte, rapport.INTERNES)
                    self.assertEqual(len(rows), 1)
                    self.assertEqual((rows[0]["origine"], rows[0]["destination"], rows[0]["montant"]),
                                     (banque, src.CAISSE, 100))
                    self.assertEqual(rows[0]["statut"], "Absent de la carte")
                    self.assertEqual(sum(r["value"] for r in resume), 100)
                detail = rapport._detail(lignes, rapport.DETAIL)[1]
                self.assertEqual(sum(r["sortie"] or 0 for r in detail), 2.5)
                self.assertEqual(sum(r["hors_carte"] or 0 for r in detail), -100)

    def test_versement_reparti_sur_deux_banques(self):
        pieces = [mouvement(-60000, src.CAISSE, poste="Versement"),
                  mouvement(40000, src.ZITOUNA), mouvement(20000, src.BIAT)]
        lignes = list(src.transferts(pieces, {(DEBUT, src.JOURNAL, "JV1"): -60000}))
        self.assertEqual(rapport._bilan(lignes, 0)["variation"], 0)
        self.assertEqual(len(lignes), 4)
        tous = rapport._transferts(lignes, rapport.TOUS)[1]
        self.assertEqual([(r["destination"], r["montant"]) for r in tous], [(src.ZITOUNA, 40), (src.BIAT, 20)])
        self.assertEqual(len(rapport._transferts(lignes, src.BIAT)[1]), 1)
        self.assertEqual(len(rapport._transferts(lignes, src.CAISSE)[1]), 2)

    def test_operation_mixte_sans_retrait_et_contrepartie_autre_piece(self):
        pieces = [mouvement(-18000), mouvement(-5000, src.CAISSE), mouvement(-2000, piece="JV2")]
        nets = {(DEBUT, src.JOURNAL, "JV1"): -5000, (DEBUT, "Payment Entry", "JV2"): 2000,
                (FIN, src.JOURNAL, "JV2"): 2000}
        lignes = list(src.transferts(pieces, nets))
        self.assertEqual(rapport._bilan(lignes, 0)["sorties"], 25000)
        self.assertFalse(rapport._transferts(lignes, rapport.TOUS)[1])

    def test_releve_retire_les_transferts_confirmes_et_les_depots_clients(self):
        retrait = mouvement(-50000)
        lignes = list(src.transferts([retrait], {(DEBUT, src.JOURNAL, "JV1"): 50000}))

        def releve(nom, piece, debit=0, credit=0):
            return frappe._dict(name=nom, banque=src.ZITOUNA, date=DEBUT, debit=debit, credit=credit,
                                document_name=piece, document_type=src.JOURNAL if piece else None)

        banque = [releve("confirmé", "JV1", debit=50), releve("client", "JV2", credit=70),
                  releve("sans pièce", None, credit=60), releve("frais", "JV3", debit=35)]
        with patch.object(frappe, "has_permission", return_value=True), patch.object(frappe, "get_list", return_value=banque):
            rows = rapport._a_verifier(lignes, DEBUT, FIN, src.CAISSE)[1]
            self.assertEqual([(r["releve"], r["montant"]) for r in rows], [("sans pièce", 60), ("frais", 35)])
        with patch.object(frappe, "has_permission", return_value=False), patch.object(frappe, "get_list") as lecture:
            self.assertFalse(rapport._a_verifier(lignes, DEBUT, FIN, rapport.TOUS)[1])
            lecture.assert_not_called()

    def test_pret_capital_et_interets_une_seule_echeance(self):
        ligne = mouvement(-120500)
        src._classer(ligne, {"Prêts garantis - A&S": 100000, "Frais bancaire Emprunt - A&S": 20500},
                     [], "Remboursement 3/10 Prêt A", "")
        self.assertEqual((ligne.poste, ligne.beneficiaire), (src.PRETS, "Prêt A"))
        self.assertEqual(rapport._bilan([ligne], 0)["prets"], 120500)
        tiers = rapport._beneficiaires([ligne], 241000)[1][0]
        self.assertEqual((tiers["capital"], tiers["interets"], tiers["poids"]), (100, 20.5, 50))
        frais = mouvement(-2000)
        src._classer(frais, {"Frais bancaire Emprunt - A&S": 2000}, [], "Frais de mise en place de prêt", "")
        self.assertEqual(frais.poste, src.AUTRES)

    def test_leasing_ttc_reel_sans_avances_ni_entretien(self):
        contrats = [{"reference_bancaire": "REF1", "libelle": "Leasing Fourgon"}]
        debits = {"Charges remboursement véhicules - A&S": 887368}
        mensualite = mouvement(-680232)
        src._classer(mensualite, debits, contrats, "", "REF1\nFourgon")
        self.assertEqual(mensualite.beneficiaire, "Leasing Fourgon")
        reparation = mouvement(-50000)
        src._classer(reparation, debits, contrats, "Réparation véhicule", "")
        avance = mouvement(-500000)
        src._classer(avance, {**debits, "Amortissement Cumulé - A&S": 300000},
                     contrats, "Paiement avance", "REF1")
        self.assertEqual(rapport._bilan([mensualite, reparation, avance], 0)["vehicules"], 680232)

    def test_salaire_et_report_sur_mois_sans_flux(self):
        salaire = mouvement(-1200000)
        src._classer(salaire, {"Salaire - A&S": 1200000}, [], "Salaire Test 01-2026", "")
        self.assertEqual(salaire.beneficiaire, "Test")
        soldes = {src.ZITOUNA: 2200500, src.BIAT: 4000, src.CAISSE: 0}
        _, lignes, _, graphique, _ = rapport.presenter(soldes, [salaire], DEBUT, FIN, src.ZITOUNA, rapport.MENSUEL)
        self.assertEqual(lignes[0]["salaires"], 1200)
        self.assertEqual(lignes[1]["ouverture"], 1000.5)
        self.assertEqual(lignes[-1]["solde"], 1000.5)
        self.assertEqual(len(graphique["data"]["labels"]), 3)

    def test_journalier_solde_reporte_jours_vides_et_transferts(self):
        debut, fin = date(2028, 2, 28), date(2028, 3, 1)
        soldes = {src.ZITOUNA: 100000, src.BIAT: 0, src.CAISSE: 50000}
        depot = mouvement(50000, src.ZITOUNA, poste=src.TRANSFERT)
        caisse = mouvement(-50000, src.CAISSE, poste=src.TRANSFERT)
        entree = mouvement(30000)
        depot.jour = caisse.jour = entree.jour = debut
        salaire = mouvement(-75000, poste=src.SALAIRES)
        exclu = mouvement(20000, poste=src.HORS_CARTE)
        salaire.jour = exclu.jour = fin
        flux = [entree, depot, caisse, salaire, exclu]
        _, jours, _, graphique, resume = rapport.presenter(soldes, flux, debut, fin, rapport.TOUS, rapport.JOURNALIER)
        self.assertEqual([j["groupe"] for j in jours], ["2028-02-28", "2028-02-29", "2028-03-01", "Total période"])
        self.assertEqual([j["variation"] for j in jours], [30, 0, -55, -25])
        self.assertEqual([j["ouverture"] for j in jours], [150, 180, 180, 150])
        self.assertEqual([j["solde"] for j in jours], [180, 180, 125, 125])
        self.assertEqual(resume[-1]["value"], 125)
        self.assertEqual(graphique["data"]["labels"], ["28/02/2028", "29/02/2028", "01/03/2028"])
        self.assertEqual([s["values"] for s in graphique["data"]["datasets"]], [[30, 0, 0], [0, 0, -55]])
        mois = rapport.presenter(soldes, flux, debut, fin, rapport.TOUS, rapport.MENSUEL)[1]
        self.assertEqual(mois[-1], jours[-1])
        banque = rapport.presenter(soldes, flux, debut, fin, src.ZITOUNA, rapport.JOURNALIER)[1]
        self.assertEqual((banque[0]["transferts"], banque[0]["variation"]), (50, 80))
        self.assertEqual((banque[2]["hors_carte"], banque[2]["salaires"]), (20, 75))

    def test_une_journee_et_choix_des_graphiques(self):
        soldes = {src.ZITOUNA: 105000}
        salaire = mouvement(-50125, poste=src.SALAIRES)
        for graphique, valeurs in ((rapport.VARIATION, [0, -50.125]), (rapport.SOLDE, [54.875]),
                                    (rapport.ENTREES_SORTIES, [0, 50.125]), (rapport.CHARGES, [50.125, 0, 0])):
            with self.subTest(graphique=graphique):
                _, rows, _, chart, _ = rapport.presenter(soldes, [salaire], DEBUT, DEBUT, rapport.TOUS,
                                                         rapport.JOURNALIER, graphique)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["solde"], 54.875)
                self.assertEqual(chart["data"]["labels"], ["01/01/2026"])
                self.assertEqual([s["values"][0] for s in chart["data"]["datasets"]], valeurs)
        vide = rapport.presenter(soldes, [], DEBUT, DEBUT, rapport.TOUS, rapport.JOURNALIER)[1]
        self.assertEqual((vide[0]["variation"], vide[0]["solde"]), (0, 105))

    def test_simulation_duree_ou_fin_inclusive_et_apport_unique(self):
        fin = date(2026, 1, 31)
        projets, baisse = sim.lire_scenario(json.dumps({"lignes": [
            dict(type="Pret", debut="2026-02-28", duree=2, mensualite=30),
            dict(type="Leasing", debut="2026-03-05", fin="2026-04-05", mensualite=20, apport=70),
            dict(type="Pret", debut="2027-01-15", duree=2, fin="2027-02-15", mensualite=10.125),
        ]}), fin)
        rows = sim.projeter({src.CAISSE: 0}, [mouvement(100000)], DEBUT, fin, [], {}, projets, baisse)
        self.assertEqual((len(rows), rows[0]["groupe"], rows[-1]["groupe"]), (13, "02/2026", "02/2027"))
        self.assertEqual([r["variation"] for r in rows[:4]], [70000, -20000, 80000, 100000])
        self.assertEqual([r["solde"] for r in rows[:3]], [170000, 150000, 230000])
        self.assertEqual(sum(r["apport"] for r in rows), 70000)
        self.assertEqual(rows[-1]["nouveaux_prets"], 10125)

    def test_simulation_mois_entame_et_remplacement_des_echeances_historiques(self):
        historique = [mouvement(100000), mouvement(-10000, poste=src.SALAIRES),
                      mouvement(-30000, poste=src.PRETS), mouvement(-4000, poste=src.VEHICULES)]
        historique[1].jour = date(2026, 1, 27)
        regle = mouvement(-3000, poste=src.VEHICULES)
        regle.jour = date(2026, 2, 1)
        arrete = date(2026, 2, 12)
        plan = [sim.Financement("Leasing", 0, None, 4000), sim.Financement("Pret", 0, sim._mois(DEBUT), 30000)]
        rows = sim.projeter({}, historique + [regle], DEBUT, arrete, plan, {}, [], 10)
        self.assertEqual((rows[0]["ouverture"], rows[0]["vehicules"], rows[0]["variation"]), (53000, 1000, -11000))
        self.assertEqual((rows[1]["entrees"], rows[1]["salaires"], rows[1]["prets"]), (90000, 10000, 0))
        self.assertEqual(rows[1]["variation"], 76000)
        self.assertEqual(rows[-1]["vehicules"], 4000)

    def test_simulation_transferts_et_avances_dans_le_solde_seulement(self):
        flux = [mouvement(15000, poste=src.HORS_CARTE), mouvement(20000, poste=src.TRANSFERT),
                mouvement(-20000, src.CAISSE, poste=src.TRANSFERT),
                mouvement(-50000, poste="Avances de financement"), mouvement(90000, piece="AV")]
        exclus = {(DEBUT, src.JOURNAL, "AV"): 50000}
        rows = sim.projeter({}, flux, DEBUT, date(2026, 1, 31), [], exclus, [], 0)
        self.assertEqual((rows[0]["ouverture"], rows[0]["avant"]), (55000, 40000))
        self.assertEqual(rows[0]["solde"], 95000)

    def test_simulation_refuse_dates_incoherentes_et_montants_invalides(self):
        projet = dict(type="Pret", debut="2026-04-12", duree=12, mensualite=500)
        with patch.object(frappe, "throw", side_effect=frappe.ValidationError):
            for modif in (dict(debut="2026-03-31"), dict(fin="2026-12-01"), dict(duree=0),
                          dict(duree=2.5), dict(mensualite=-1), dict(apport=-1), dict(mensualite="NaN")):
                with self.subTest(modif=modif), self.assertRaises(frappe.ValidationError):
                    sim.lire_scenario({"lignes": [{**projet, **modif}]}, FIN)
            with self.assertRaises(frappe.ValidationError):
                sim.lire_scenario({"baisse": 105}, FIN)
            with self.assertRaises(frappe.ValidationError):
                sim.projeter({}, [], DEBUT, date(2026, 1, 18), [], {}, [], 0)

    def test_acces_banque_et_raccourci(self):
        with patch.object(frappe, "only_for", side_effect=frappe.PermissionError) as acces:
            with self.assertRaises(frappe.PermissionError):
                rapport.execute({})
            acces.assert_called_once_with("Banque")
        module = Path(rapport.__file__).parents[2]
        doc = json.loads(Path(rapport.__file__).with_suffix(".json").read_text())
        ws = json.loads((module / "workspace/banque/banque.json").read_text())
        self.assertEqual(doc["roles"], [{"role": "Banque"}])
        self.assertEqual(doc["name"], install.REPORT_FLUX)
        self.assertEqual(sum(s["link_to"] == doc["name"] for s in ws["shortcuts"]), 1)
        self.assertEqual(sum(b["data"].get("shortcut_name") == install.LABEL_FLUX
                             for b in json.loads(ws["content"])), 1)
