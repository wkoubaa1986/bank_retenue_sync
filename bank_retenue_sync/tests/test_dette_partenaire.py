"""Dette Economiq : avoir utilisé, échéancier et absence de double déduction.

Tests sans site ni écriture. Les pièces de novembre reproduisent le cas signalé
le 01/12/2026 : 3 484,083 TTC, 11 encaissés et 78 d'avoir utilisé.
"""
import copy
import json
import unittest
from contextlib import ExitStack
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from bank_retenue_sync.api import partenaire as api_partenaire
from bank_retenue_sync.partenaire import amorce, economiq, echeancier, ecriture, historique


def montant(v, precision=None):
    n = float(v or 0)
    return round(n, precision) if precision is not None else n


class Pieces:
    """Lecture minimale des pièces, avec les filtres réellement demandés."""

    def __init__(self):
        self.tables = {t: [] for t in ("Sales Order", "Payment Entry Reference", "Payment Entry",
                                      "Sales Invoice Item", "Journal Entry Account", "Journal Entry")}

    def ajouter(self, doctype, **valeurs):
        self.tables[doctype].append(frappe._dict(docstatus=1, **valeurs))

    def get_all(self, doctype, filters=None, **kwargs):
        def correspond(ligne):
            for champ, attendu in (filters or {}).items():
                valeur = ligne.get(champ)
                if isinstance(attendu, list):
                    op, arg = attendu
                    if op == "in" and valeur not in arg:
                        return False
                    if op == ">" and not (valeur is not None and valeur > arg):
                        return False
                    if op == "between" and not (arg[0] <= valeur <= arg[1]):
                        return False
                    if op not in ("in", ">", "between"):
                        raise AssertionError("Filtre de test non géré : " + op)
                elif valeur != attendu:
                    return False
            return True
        return [r for r in self.tables[doctype] if correspond(r)]

    def commande(self, nom, total, date="2026-11-27"):
        self.ajouter("Sales Order", name=nom, transaction_date=date,
                     customer=economiq.CLIENT, status="To Bill", grand_total=total)

    def paiement(self, nom, commande, somme, mode="Dette non payée", compte="Dettes - A&S",
                 reference_doctype="Sales Order"):
        if not any(p.name == nom for p in self.tables["Payment Entry"]):
            self.ajouter("Payment Entry", name=nom, mode_of_payment=mode, paid_to=compte,
                         posting_date="2026-11-27", reference_no="")
        self.ajouter("Payment Entry Reference", parent=nom, reference_name=commande,
                     reference_doctype=reference_doctype, allocated_amount=somme)

    def credit(self, nom, commande, somme, bilan=False):
        self.ajouter("Journal Entry", name=nom, posting_date="2026-11-27",
                     mode_of_payment="" if bilan else "Avoir client")
        self.ajouter("Journal Entry Account", parent=nom, reference_type="Sales Order",
                     reference_name=commande, account=ecriture.COMPTE_DEBITEURS,
                     party=economiq.CLIENT, credit_in_account_currency=somme)
        if bilan:
            self.ajouter("Journal Entry Account", parent=nom, account=ecriture.COMPTE_PARTENAIRE)


def novembre():
    p = Pieces()
    for nom, total in (("SO-1", 1010.5), ("SO-0", 0), ("SO-11", 11), ("SO-AVOIR", 2462.583)):
        p.commande(nom, total)
    p.paiement("PE-D1", "SO-1", 1010.5)
    p.paiement("PE-11", "SO-11", 11, "Virement", "Banque")
    p.paiement("PE-D2", "SO-AVOIR", 2384.583)
    p.credit("JV-AVOIR", "SO-AVOIR", 78)
    return p


class TestCommandesEtBase(unittest.TestCase):
    def setUp(self):
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        self.context.enter_context(patch.object(economiq, "flt", montant))

    def lire(self, pieces, mois="2026-11"):
        with patch.object(frappe, "get_all", pieces.get_all):
            return economiq.commandes(mois)

    def tableau(self, pieces, enregistre=None, piece_bilan=None):
        with patch.object(frappe, "get_all", pieces.get_all), \
                patch.object(economiq, "_bilan", return_value={"sections": []}), \
                patch.object(historique, "lire", return_value=enregistre), \
                patch.object(historique, "continuite", return_value=""), \
                patch.object(ecriture, "lire", return_value=piece_bilan):
            return economiq.tableau("2026-11")

    def test_novembre_etale_la_dette_apres_avoir_et_virement(self):
        d = self.tableau(novembre())
        self.assertEqual(d["total_commandes"], 3484.083)
        self.assertTrue(d["base_sur_dette"])
        self.assertEqual(d["base_echeancier"], 3395.083)
        self.assertEqual([e["montant"] for e in d["echeancier"]], [1131.694, 1131.694, 1131.695])
        self.assertEqual(d["reglements_deduits"], [{"payment_entry": "PE-11", "montant": 11}])
        self.assertEqual(d["totaux_commandes"]["restant"], 3395.083)
        # La projection doit déjà préserver l'exclusion, avant tout enregistrement.
        projection = historique.projete(d)
        consolide = echeancier.etat([projection], [{"payment_entry": "PE-11", "montant": 11}])
        self.assertEqual((consolide["total"], consolide["paye"], consolide["reste"]),
                         (3395.083, 0, 3395.083))

    def test_avoir_visible_et_distinct_d_un_bilan(self):
        c = next(c for c in self.lire(novembre()) if c["sales_order"] == "SO-AVOIR")
        self.assertEqual((c["avoir_utilise"], c["diminue_bilan"], c["dette"], c["restant"]),
                         (78, 0, 2384.583, 2384.583))
        self.assertEqual(c["pieces_avoir"], ["JV-AVOIR"])
        self.assertEqual(c["pieces_bilan"], [])
        avoir = next(r for r in c["reglements"] if r.get("journal_entry") == "JV-AVOIR")
        self.assertEqual((avoir["mode"], avoir["montant"]), ("Avoir client", 78))

    def test_bilan_deja_passe_ne_reduit_pas_deux_fois_la_dette(self):
        p = Pieces()
        p.commande("SO-BILAN", 100)
        p.paiement("PE-DETTE", "SO-BILAN", 60)
        p.credit("JV-BILAN", "SO-BILAN", 40, bilan=True)
        d = self.tableau(p, piece_bilan={"ajustement": 40})
        c = d["commandes"][0]
        self.assertEqual((c["dette"], c["restant"], c["diminue_bilan"], c["avoir_utilise"]), (60, 60, 40, 0))
        self.assertEqual(d["base_echeancier"], 100)
        self.assertAlmostEqual(sum(e["montant"] for e in d["echeancier"]), 60, places=3)

    def test_perte_de_paiement_et_dette_payee_par_un_tiers_ne_sont_pas_a_etaler(self):
        p = Pieces()
        p.commande("SO", 100)
        p.paiement("PE-DETTE", "SO", 60)
        p.paiement("PE-PERTE", "SO", 30, "Perte de paiement", "Pertes")
        p.paiement("PE-TIERS", "SO", 10, "Dette non payée", "Aramex")
        c = self.lire(p)[0]
        base = economiq.base_dette([c])
        self.assertEqual((c["dette"], c["restant"], base["base_echeancier"]), (60, 60, 60))
        self.assertEqual(base["reglements_deduits"], [{"payment_entry": "PE-TIERS", "montant": 10}])

    def test_facture_groupee_sur_deux_mois_repartit_sur_tous_les_articles(self):
        p = Pieces()
        p.commande("SO-NOV", 100)
        p.commande("SO-OCT", 300, "2026-10-10")
        for nom, somme in (("SO-NOV", 100), ("SO-OCT", 300)):
            p.ajouter("Sales Invoice Item", parent="SINV", sales_order=nom, amount=somme)
        p.paiement("PE-FACTURE", "SINV", 80, "Virement", "Banque", "Sales Invoice")
        nov, oct_ = self.lire(p), self.lire(p, "2026-10")
        self.assertEqual((nov[0]["encaisse"], oct_[0]["encaisse"]), (20, 60))
        self.assertEqual(nov[0]["reglements"][0]["via"], "SINV")
        self.assertEqual(economiq.base_dette(nov)["reglements_deduits"],
                         [{"payment_entry": "PE-FACTURE", "montant": 20}])

    def test_prepaiement_anterieur_a_l_ancrage_ne_cree_pas_d_exclusion_absente(self):
        avant = str(date.fromisoformat(amorce.DEPUIS) - timedelta(days=1))
        for jour in (avant, amorce.DEPUIS):
            with self.subTest(date_paiement=jour):
                p = Pieces()
                p.commande("SO", 100)
                p.paiement("PE-DETTE", "SO", 60)
                p.paiement("PE-AVANCE", "SO", 40, "Virement", "Banque")
                next(r for r in p.tables["Payment Entry"] if r.name == "PE-AVANCE").posting_date = jour
                base = economiq.base_dette(self.lire(p))
                self.assertEqual(base["base_echeancier"], 60)
                versements = [] if jour == avant else [{"payment_entry": "PE-AVANCE", "montant": 40}]
                self.assertEqual(base["reglements_deduits"], versements)
                # L'ancien versement est déjà dans la dette restante mais ne fait
                # pas partie du flux d'encaissements du consolidé depuis l'ancrage.
                m = mois_sauve("2026-11", base["base_echeancier"], base["reglements_deduits"])
                d = echeancier.etat([m], versements)
                self.assertEqual((d["paye"], d["reste"]), (0, 60))

    def test_un_mois_enregistre_garde_sa_base_et_ses_exclusions(self):
        # Les commandes courantes peuvent avoir de nouveaux paiements ; le mois déjà
        # établi garde les échéances et les allocations qui ont servi à les établir.
        enregistre = mois_sauve("2026-11", 500, [{"payment_entry": "PE-AVANT", "montant": 20}])
        enregistre.update(total_commandes=900, solde_net=0, charges=[], valide=False)
        d = self.tableau(novembre(), enregistre=enregistre)
        self.assertEqual(d["base_echeancier"], 500)
        self.assertEqual(d["reglements_deduits"], [{"payment_entry": "PE-AVANT", "montant": 20}])
        self.assertAlmostEqual(sum(e["montant"] for e in d["echeancier"]), 500, places=3)

    def test_ancien_mois_enregistre_conserve_la_base_ttc(self):
        ancien = mois_sauve("2026-11", 900, sur_dette=False)
        ancien.update(total_commandes=900, solde_net=0, charges=[], valide=False)
        ancien.pop("base_echeancier")
        d = self.tableau(novembre(), enregistre=ancien)
        self.assertFalse(d["base_sur_dette"])
        self.assertEqual(d["base_echeancier"], 900)
        self.assertEqual([e["montant"] for e in d["echeancier"]], [300, 300, 300])
        self.assertEqual(d["reglements_deduits"], [])


def mois_sauve(mois, base, exclusions=None, sur_dette=True):
    annee, numero = map(int, mois.split("-"))
    return {"mois": mois, "ajustement": 0, "report": 0, "base_sur_dette": sur_dette,
            "base_echeancier": base, "reglements_deduits": exclusions or [],
            "echeances": [{**e, "deduit": 0, "statut": "non_payé", "paye": 0, "reste": e["montant"]}
                          for e in echeancier.brut(base, annee, numero)]}


class TestConsolideDette(unittest.TestCase):
    def test_paiement_partage_deux_mois_ne_reduit_que_sa_part_non_deja_deduite(self):
        mois = [mois_sauve("2026-11", 200, [{"payment_entry": "PE-PARTAGE", "montant": 30}]),
                mois_sauve("2026-12", 300, [{"payment_entry": "PE-PARTAGE", "montant": 20}])]
        versements = [{"payment_entry": "PE-PARTAGE", "montant": 100, "date": "2026-11-20"}]
        original = copy.deepcopy((mois, versements))
        d = echeancier.etat(mois, versements)
        self.assertEqual((d["total"], d["paye"], d["reste"]), (500, 50, 450))
        self.assertEqual(sum(v["montant"] for v in d["versements_a_imputer"]), 50)
        self.assertEqual((mois, versements), original)

    def test_paiement_recu_apres_etablissement_reduit_encore_le_solde(self):
        mois = mois_sauve("2026-11", 200, [{"payment_entry": "PE-AVANT", "montant": 11}])
        d = echeancier.etat([mois], [{"payment_entry": "PE-AVANT", "montant": 11},
                                    {"payment_entry": "PE-APRES", "montant": 50}])
        self.assertEqual((d["total"], d["paye"], d["reste"]), (200, 50, 150))
        self.assertEqual([v["payment_entry"] for v in d["versements_a_imputer"]], ["PE-APRES"])

    def test_anciens_mois_conservent_toute_l_imputation_des_versements(self):
        ancien = mois_sauve("2026-10", 300, sur_dette=False)
        d = echeancier.etat([ancien], [{"payment_entry": "PE", "montant": 70}])
        self.assertEqual((d["total"], d["paye"], d["reste"]), (300, 70, 230))
        self.assertEqual(d["reglements_deja_deduits"], [])

    def test_reglement_diminue_depuis_l_etablissement_invalide_la_base(self):
        mois = mois_sauve("2026-11", 200, [{"payment_entry": "PE", "montant": 100}])
        with self.assertRaisesRegex(echeancier.BaseDetteInvalide, "PE"):
            echeancier.etat([mois], [{"payment_entry": "PE", "montant": 80}])

    def test_reglement_annule_ou_remplace_invalide_la_base_sauvee(self):
        mois = mois_sauve("2026-11", 200, [{"payment_entry": "PE-ORIGINAL", "montant": 100}])
        for versements in ([], [{"payment_entry": "PE-REMPLACANT", "montant": 100}]):
            with self.subTest(versements=versements):
                avant = copy.deepcopy((mois, versements))
                with self.assertRaisesRegex(echeancier.BaseDetteInvalide, "PE-ORIGINAL"):
                    echeancier.etat([mois], versements)
                self.assertEqual((mois, versements), avant)


class TestReenregistrementAPI(unittest.TestCase):
    def setUp(self):
        contexte = patch.object(frappe, "flags", frappe._dict(in_test=False), create=True)
        contexte.start()
        self.addCleanup(contexte.stop)

    def tableau(self, sur_dette):
        return {"disponible": True, "enregistre": True, "valide": False,
                "bilan": {"aqua": {}, "partenaire": {}},
                "total_commandes": 500, "base_sur_dette": sur_dette,
                "base_echeancier": 450 if sur_dette else 500,
                "reglements_deduits": [{"payment_entry": "PE-ANCIEN", "montant": 50}] if sur_dette else [],
                "commandes": [{"total": 550, "dette": 350, "diminue_bilan": 0,
                               "reglements": [{"payment_entry": "PE-ACTUEL", "montant": 200,
                                                "paye": True, "date": "2026-11-30"}]}]}

    def test_reenregistrer_recalcule_base_et_exclusions_depuis_les_commandes_actuelles(self):
        tableau = self.tableau(True)
        with patch.object(api_partenaire, "_guard_ecriture") as guard, \
                patch.object(economiq, "flt", montant), \
                patch.object(economiq, "tableau", return_value=tableau), \
                patch.object(historique, "enregistrer", return_value={"enregistre": True}) as sauver:
            resultat = api_partenaire.enregistrer("2026-11", charges=[])
        guard.assert_called_once_with()
        self.assertEqual(resultat, {"enregistre": True})
        self.assertEqual(sauver.call_args.kwargs["total_commandes"], 550)
        self.assertEqual(sauver.call_args.kwargs["base"], {
            "base_sur_dette": True, "base_echeancier": 350,
            "reglements_deduits": [{"payment_entry": "PE-ACTUEL", "montant": 200}],
        })

    def test_reenregistrer_un_ancien_mois_conserve_la_base_historique(self):
        tableau = self.tableau(False)
        with patch.object(api_partenaire, "_guard_ecriture"), \
                patch.object(economiq, "tableau", return_value=tableau), \
                patch.object(economiq, "base_dette") as recalcul, \
                patch.object(historique, "enregistrer") as sauver:
            api_partenaire.enregistrer("2026-11", charges=[])
        recalcul.assert_not_called()
        self.assertEqual(sauver.call_args.kwargs["total_commandes"], 500)
        base = sauver.call_args.kwargs["base"]
        self.assertFalse(base["base_sur_dette"])
        self.assertEqual((base["base_echeancier"], base["reglements_deduits"]), (500, []))


class TestHistoriqueDette(unittest.TestCase):
    def setUp(self):
        self.documents = {}
        documents = self.documents

        class Document(frappe._dict):
            def __init__(self):
                super().__init__(flags=frappe._dict(), charges=[], echeancier=[])

            def set(self, champ, valeur):
                self[champ] = valeur

            def append(self, champ, ligne):
                self[champ].append(frappe._dict(ligne))

            def save(self):
                documents[self.mois] = copy.deepcopy(self)

        self.db = SimpleNamespace(
            exists=lambda dt, nom: nom in documents,
            get_value=lambda dt, nom, champ: documents[nom].get(champ),
            commit=Mock(),
        )
        contexte = ExitStack()
        self.addCleanup(contexte.close)
        contexte.enter_context(patch.object(historique, "flt", montant))
        contexte.enter_context(patch.object(frappe, "db", self.db, create=True))
        contexte.enter_context(patch.object(frappe, "new_doc", lambda dt: Document()))
        contexte.enter_context(patch.object(frappe, "get_doc", lambda dt, nom: documents[nom]))
        contexte.enter_context(patch.object(frappe, "get_meta", return_value=SimpleNamespace(
            has_field=lambda nom: nom in ("base_sur_dette", "base_echeancier", "reglements_deduits"))))

    def test_enregistrement_et_relecture_conservent_base_et_allocations_ensemble(self):
        base = {"base_sur_dette": True, "base_echeancier": 3395.083,
                "reglements_deduits": [{"payment_entry": "PE-11", "montant": 11}]}
        relu = historique.enregistrer("2026-11", {}, [], total_commandes=3484.083, base=base)
        sauve = self.documents["2026-11"]
        self.assertEqual((sauve.base_sur_dette, sauve.base_echeancier, sauve.total_commandes),
                         (1, 3395.083, 3484.083))
        self.assertIsInstance(sauve.reglements_deduits, str)
        self.assertEqual(json.loads(sauve.reglements_deduits), base["reglements_deduits"])
        self.assertEqual({k: relu[k] for k in base}, base)
        self.assertEqual([e["montant"] for e in relu["echeances"]], [1131.694, 1131.694, 1131.695])
        # La relecture conserve l'exclusion et n'utilise pas à nouveau les 11 DT.
        consolide = echeancier.etat([historique.lire("2026-11")],
                                    [{"payment_entry": "PE-11", "montant": 11}])
        self.assertEqual((consolide["total"], consolide["reste"], consolide["paye"]),
                         (3395.083, 3395.083, 0))
        self.db.commit.assert_called_once_with()

    def test_relecture_ancien_mois_sans_champs_nouveaux_utilise_le_ttc(self):
        historique.enregistrer("2026-10", {}, [], total_commandes=900)
        ancien = self.documents["2026-10"]
        for champ in ("base_sur_dette", "base_echeancier", "reglements_deduits"):
            ancien.pop(champ, None)
        relu = historique.lire("2026-10")
        self.assertFalse(relu["base_sur_dette"])
        self.assertEqual((relu["base_echeancier"], relu["reglements_deduits"]), (900, []))
        self.assertEqual([e["montant"] for e in relu["echeances"]], [300, 300, 300])
        d = echeancier.etat([relu], [{"payment_entry": "PE", "montant": 11}])
        self.assertEqual((d["paye"], d["reste"]), (11, 889))
        # Après migration, les colonnes peuvent exister avec des valeurs par défaut.
        ancien.update(base_sur_dette=0, base_echeancier=0, reglements_deduits="[]")
        self.assertEqual(historique.lire("2026-10")["base_echeancier"], 900)


if __name__ == "__main__":
    unittest.main()
