"""Dépense saisie sur la mauvaise banque (16/12/2026) : bascule depuis le relevé, sorties BIAT, frais de virement,
règlement d'une dette depuis la BIAT. Fonctions pures : aucun site.

Cas réel : ACC-JV-2026-01202 (WinSMS / QualiMaker, 1 667) saisie au crédit de Zitouna, sortie de la BIAT le 15/12 —
« Virement tunisie autre banque MYBT709744859900 », référence « FT26349000409028\\TN1 », et sa commission
« Com TVA Virement REF : MYBT709744859900 » 1,785 de même référence."""
import unittest

from bank_retenue_sync.bank import bascule as B
from bank_retenue_sync.bank import biat
from bank_retenue_sync.bank import classify as C
from bank_retenue_sync.expenses import reglement as AR

REF_BIAT = "FT26349000409028\\TN1"
VIREMENT = "Virement tunisie autre banque MYBT709744859900"
COMMISSION = "Com TVA Virement REF : MYBT709744859900"
REMARQUE_01202 = ("Pack Entreprise WinSMS de 40 000 SMS — QualiMaker — Fact. n°2026.662\nType : Dépense avec facture\n"
                  "Fournisseur : QualiMaker\nFacture n° 2026.662\nRéglé par virement | Réf de paiement : FT26349000409028\n"
                  "Saisie caisse par wassim")
ZITOUNA = "STE430127B - Zitouna - A&S"
COMPTE_BIAT = "BIAT - A&S"


def mouvement(banque="BIAT", debit=1667.0, reference=REF_BIAT, date="2026-12-15", cle="m-biat", categorie="virement_emis",
              statut="A verifier", operation=VIREMENT, **extra):
    return dict({"cle": cle, "banque": banque, "date": date, "debit": debit, "reference": reference, "operation": operation,
                 "categorie": categorie, "statut": statut, "document_name": None, "lien_manuel": 0, "ignore_manuel": 0},
                **extra)


def piece(name="ACC-JV-2026-01202", banque="Zitouna", montant=1667.0, date="2026-12-16", texte=REMARQUE_01202,
          compte=None, doctype="Journal Entry", **extra):
    return dict({"doctype": doctype, "name": name, "banque": banque, "compte": compte or (ZITOUNA if banque == "Zitouna"
                                                                                         else COMPTE_BIAT),
                 "montant": montant, "date": date, "texte": texte.upper(), "corrigee": False, "vue": False}, **extra)


class TestReference(unittest.TestCase):
    def test_suffixe_biat_retire(self):
        self.assertEqual(B.reference_normalisee(REF_BIAT), "FT26349000409028")
        self.assertEqual(B.reference_normalisee(" ft2618214dy4 "), "FT2618214DY4")     # Zitouna : rendue telle quelle
        self.assertEqual(B.reference_normalisee(None), "")
        self.assertEqual(AR.reference_sans_suffixe(REF_BIAT), "FT26349000409028")
        self.assertEqual(AR.reference_sans_suffixe("FT26316P3Z70"), "FT26316P3Z70")

    def test_ecritures_techniques(self):
        self.assertTrue(B.est_technique("BIAT frais bancaires 12-2026"))
        self.assertTrue(B.est_technique("Frais bancaire 12-2026"))
        self.assertTrue(B.est_technique(B.cle_correction("ACC-JV-2026-01202")))
        self.assertFalse(B.est_technique("Dépense caisse — Pack Entreprise WinSMS"))


class TestDetection(unittest.TestCase):
    def test_cas_01202_bascule_sure(self):
        d = B.detecter([mouvement()], [piece()])
        self.assertEqual(len(d), 1)
        self.assertEqual(d[0]["mode"], "sure")
        self.assertEqual(d[0]["piece"]["name"], "ACC-JV-2026-01202")

    def test_rien_au_second_passage(self):
        # La correction existe : la pièce est « corrigee », plus rien n'est détecté.
        self.assertEqual(B.detecter([mouvement(statut="Identifie")], [piece(corrigee=True)]), [])

    def test_piece_de_sa_banque_qui_cite_la_reference(self):
        # Un virement Zitouna -> BIAT : l'écriture de transfert crédite Zitouna et cite la référence du débit Zitouna.
        z = mouvement(banque="Zitouna", reference="FT2635000ABC1", cle="m-z", operation="VIR TN AUTRE BQ")
        transfert = piece(name="ACC-JV-T", banque="Zitouna", texte="Transfert vers BIAT FT2635000ABC1")
        dep_biat = piece(name="ACC-JV-X", banque="BIAT", texte="Réf de paiement : FT2635000ABC1")
        self.assertEqual(B.detecter([z], [transfert, dep_biat]), [])

    def test_sens_inverse_saisi_biat_sorti_zitouna(self):
        z = mouvement(banque="Zitouna", reference="FT2635000ABC1", cle="m-z", operation="VIR TN AUTRE BQ")
        d = B.detecter([z], [piece(name="ACC-JV-X", banque="BIAT", texte="Réf de paiement : FT2635000ABC1")])
        self.assertEqual((d[0]["mode"], d[0]["piece"]["name"]), ("sure", "ACC-JV-X"))

    def test_montant_different_jamais_sur(self):
        d = B.detecter([mouvement()], [piece(montant=1667.5)])
        self.assertEqual(d, [])

    def test_carte_par_le_montant_seul_proposition(self):
        m = mouvement(debit=11.4, reference="", operation="Paiement carte", categorie="", cle="m-carte")
        une = B.detecter([m], [piece(name="ACC-JV-00869", montant=11.4, date="2026-12-14", texte="Réglé par carte bancaire")])
        self.assertEqual((une[0]["mode"], [p["name"] for p in une[0]["candidats"]]), ("montant", ["ACC-JV-00869"]))
        deux = B.detecter([m], [piece(name="ACC-JV-00869", montant=11.4, date="2026-12-14", texte="carte"),
                                piece(name="ACC-JV-00873", montant=11.4, date="2026-12-15", texte="carte")])
        self.assertEqual(len(deux[0]["candidats"]), 2)
        self.assertIn("plusieurs pièces", B.texte_proposition(deux[0]))

    def test_pas_de_proposition_pour_une_piece_deja_sortie_de_sa_banque(self):
        m = mouvement(debit=11.4, reference="", categorie="", cle="m-carte")
        self.assertEqual(B.detecter([m], [piece(montant=11.4, texte="carte", vue=True)]), [])

    def test_hors_fenetre_ou_deja_identifie(self):
        m = mouvement(debit=11.4, reference="", categorie="", cle="m-carte")
        self.assertEqual(B.detecter([m], [piece(montant=11.4, texte="carte", date="2026-10-01")]), [])
        self.assertEqual(B.detecter([dict(m, statut="Identifie")], [piece(montant=11.4, texte="carte")]), [])

    def test_frais_et_arbitrages_humains_ignores(self):
        p = [piece()]
        self.assertEqual(B.detecter([mouvement(categorie="frais_bancaires")], p), [])
        self.assertEqual(B.detecter([mouvement(lien_manuel=1)], p), [])
        self.assertEqual(B.detecter([mouvement(ignore_manuel=1)], p), [])

    def test_deux_pieces_citent_la_meme_reference(self):
        d = B.detecter([mouvement()], [piece(), piece(name="ACC-JV-DOUBLE")])
        self.assertEqual(d[0]["mode"], "montant")              # jamais de correction automatique

    def test_piece_vue_sur_son_releve(self):
        p = [piece(name="A", montant=50.0, texte="x"), piece(name="B", montant=70.0, texte="RÉF FT2633000XYZ9"),
             piece(name="C", montant=80.0, texte="y"), piece(name="D", montant=90.0, texte="z")]
        mv = [mouvement(banque="Zitouna", debit=1.0, reference="", document_name="A", cle="1"),
              mouvement(banque="Zitouna", debit=2.0, reference="FT2633000XYZ9", cle="2"),
              mouvement(banque="Zitouna", debit=80.0, reference="", date="2026-12-18", cle="3"),
              mouvement(banque="BIAT", debit=90.0, reference="", cle="4")]       # l'AUTRE banque ne compte pas
        vues = {x["name"]: x["vue"] for x in B.marquer_vues(p, mv)}
        self.assertEqual(vues, {"A": True, "B": True, "C": True, "D": False})


class TestEcritureDeCorrection(unittest.TestCase):
    def test_lignes(self):
        self.assertEqual(B.lignes_correction(1667, ZITOUNA, COMPTE_BIAT),
                         [{"account": ZITOUNA, "debit": 1667.0}, {"account": COMPTE_BIAT, "credit": 1667.0}])

    def test_remarque_cite_la_reference_sans_suffixe(self):
        texte = B.remarque_correction(mouvement(), piece())
        self.assertIn("Réf. bancaire : FT26349000409028", texte)
        self.assertNotIn("\\TN1", texte)
        self.assertTrue(texte.startswith(B.PREFIXE + "ACC-JV-2026-01202"))
        self.assertIn("15/12/2026", texte)
        self.assertIn("automatiquement", texte)
        self.assertIn("par wassim", B.remarque_correction(mouvement(), piece(), par="wassim"))


def ligne_biat(operation, debit, reference=REF_BIAT, date="2026-12-15", cle="k1"):
    return {"cle": cle, "date": date, "operation": operation, "reference": reference, "debit": debit, "credit": 0.0,
            "montant": debit, "sens": "Debit"}


class TestBiat(unittest.TestCase):
    def test_libelles(self):
        v = biat.detecter(VIREMENT, "Debit")
        self.assertEqual((v["regle"], v["categorie"], v["numero"]), ("virement_emis", "virement_emis", "MYBT709744859900"))
        c = biat.detecter(COMMISSION, "Debit")
        self.assertEqual((c["regle"], c["categorie"], c["numero"]), ("com_virement", "frais_bancaires", "MYBT709744859900"))
        self.assertEqual(biat.detecter(VIREMENT, "Credit")["regle"], "vir_recu")        # un crédit reste un virement reçu
        self.assertEqual(biat.detecter("COM TVA REF REMISE AFF 0010010006", "Debit")["regle"], "com_tpe")

    def test_commission_dans_les_frais_du_mois_entiere(self):
        ctx = {"frais_mensuels": {"2026-12": {"name": "ACC-JV-FRAIS", "docstatus": 1}}}
        out = biat.classer_ligne(ligne_biat(COMMISSION, 1.785), ctx)
        self.assertEqual((out["statut"], out["document_name"], out["groupe"]),
                         (biat.STATUT_IDENTIFIE, "ACC-JV-FRAIS", "virement:MYBT709744859900"))
        self.assertIn("commission du virement MYBT709744859900", out["raison"])
        sans = biat.classer_ligne(ligne_biat(COMMISSION, 1.785), {})
        self.assertEqual(sans["statut"], biat.STATUT_ORPHELIN)
        # Prélevée TVA comprise sur une ligne : entière en frais, rien sur la TVA (comme la commission du terminal).
        lignes = [dict(ligne_biat(COMMISSION, 1.785), categorie="frais_bancaires", regle="com_virement")]
        cumul = biat.cumul_frais(lignes, "2026-12")
        self.assertEqual((cumul["frais"], cumul["tva"], cumul["total"]), (1.785, 0.0, 1.785))

    def test_virement_identifie_par_la_correction(self):
        sorties = [{"doctype": "Journal Entry", "name": "ACC-JV-CORR", "montant": 1667.0, "date": "2026-12-15",
                    "docstatus": 1, "texte": "CORRECTION DE BANQUE — ACC-JV-2026-01202 … RÉF. BANCAIRE : FT26349000409028",
                    "correction": "ACC-JV-2026-01202", "citee": True}]
        out = biat.classer_ligne(ligne_biat(VIREMENT, 1667.0), {"sorties": sorties})
        self.assertEqual((out["statut"], out["document_name"], out["ecart"], out["groupe"]),
                         (biat.STATUT_IDENTIFIE, "ACC-JV-CORR", 0.0, "virement:MYBT709744859900"))
        self.assertIn("ACC-JV-2026-01202", out["raison"])

    def test_virement_identifie_par_sa_depense_biat(self):
        sorties = [{"doctype": "Journal Entry", "name": "ACC-JV-DEP", "montant": 1667.0, "date": "2026-12-16",
                    "docstatus": 1, "texte": REMARQUE_01202.upper(), "correction": None, "citee": True}]
        out = biat.classer_ligne(ligne_biat(VIREMENT, 1667.0), {"sorties": sorties})
        self.assertEqual((out["statut"], out["document_name"]), (biat.STATUT_IDENTIFIE, "ACC-JV-DEP"))

    def test_virement_apparie_par_le_montant_unique(self):
        sorties = [{"doctype": "Payment Entry", "name": "ACC-PAY-1", "montant": 1667.0, "date": "2026-12-14",
                    "docstatus": 1, "texte": "SANS REFERENCE", "correction": None, "citee": False}]
        out = biat.classer_ligne(ligne_biat(VIREMENT, 1667.0), {"sorties": sorties})
        self.assertEqual((out["statut"], out["document_name"]), (biat.STATUT_IDENTIFIE, "ACC-PAY-1"))
        self.assertIn("par le montant", out["raison"])
        # Deux candidats : on ne choisit pas.
        deux = sorties + [dict(sorties[0], name="ACC-PAY-2")]
        self.assertEqual(biat.classer_ligne(ligne_biat(VIREMENT, 1667.0), {"sorties": deux})["statut"],
                         biat.STATUT_A_VERIFIER)

    def test_virement_proposition_de_bascule(self):
        prop = {"mode": "montant", "mouvement": mouvement(cle="k1"),
                "candidats": [piece(name="ACC-JV-ZIT", montant=1667.0)]}
        out = biat.classer_ligne(ligne_biat(VIREMENT, 1667.0, reference=""), {"sorties": [], "bascules": {"k1": prop}})
        self.assertEqual((out["statut"], out["document_name"]), (biat.STATUT_A_VERIFIER, "ACC-JV-ZIT"))
        self.assertTrue(out["raison"].startswith("Saisie sur l’autre banque ?"))         # le bouton s'y accroche

    def test_virement_en_attente_de_sa_correction_sure(self):
        # 01202 sur Zitouna cite la référence : avant le passage qui la corrige, la ligne attend (pas « Orphelin »),
        # et la bascule sûre prime sur une pièce BIAT qui n'aurait que le même montant.
        ligne = ligne_biat(VIREMENT, 1667.0)
        sure = {"mode": "sure", "mouvement": mouvement(cle=ligne["cle"]), "piece": piece()}
        sorties = [{"doctype": "Payment Entry", "name": "ACC-PAY-1", "montant": 1667.0, "date": "2026-12-14",
                    "docstatus": 1, "texte": "SANS REFERENCE", "correction": None, "citee": False}]
        out = biat.classer_ligne(ligne, {"sorties": sorties, "bascules": {ligne["cle"]: sure}})
        self.assertEqual((out["statut"], out["document_name"]), (biat.STATUT_A_VERIFIER, "ACC-JV-2026-01202"))
        self.assertIn("prochain passage", out["raison"])
        self.assertFalse(out["raison"].startswith("Saisie sur l’autre banque ?"))      # pas de bouton : c'est automatique

    def test_carte_biat_au_libelle_inconnu_retrouve_sa_piece(self):
        # La caisse pose désormais une carte « Payé depuis : BIAT » au crédit de la BIAT : son débit, au libellé encore
        # jamais vu, la retrouve par le montant ; sans pièce, il reste « à classer » (A verifier, jamais Orphelin).
        carte = "ACHAT TPE STATION TOTAL 1234"
        sorties = [{"doctype": "Journal Entry", "name": "ACC-JV-CARTE", "montant": 85.5, "date": "2026-12-14",
                    "docstatus": 1, "texte": "RÉGLÉ PAR CARTE BANCAIRE\nPAYÉ DEPUIS : BIAT", "correction": None,
                    "citee": False}]
        out = biat.classer_ligne(ligne_biat(carte, 85.5, reference=""), {"sorties": sorties})
        self.assertEqual((out["statut"], out["document_name"]), (biat.STATUT_IDENTIFIE, "ACC-JV-CARTE"))
        self.assertIn("par le montant", out["raison"])
        rien = biat.classer_ligne(ligne_biat(carte, 85.5, reference=""), {"sorties": []})
        self.assertEqual((rien["statut"], rien["document_name"]), (biat.STATUT_A_VERIFIER, None))
        self.assertIn("libellé BIAT inconnu", rien["raison"])
        # Un crédit inconnu ne cherche jamais de sortie.
        credit = dict(ligne_biat(carte, 85.5, reference=""), sens="Credit", debit=0.0, credit=85.5)
        self.assertIsNone(biat.classer_ligne(credit, {"sorties": sorties})["document_name"])

    def test_virement_orphelin(self):
        out = biat.classer_ligne(ligne_biat(VIREMENT, 1667.0), {"sorties": []})
        self.assertEqual(out["statut"], biat.STATUT_ORPHELIN)
        self.assertIn("FT26349000409028", out["raison"])


class TestReglementDepuisLaBiat(unittest.TestCase):
    """La facture Aramex de novembre, ACC-JV-2026-01203 (456,820), payée depuis la BIAT."""

    ANCIENNES = [
        {"account": "Créditeurs - A&S", "credit_in_account_currency": 456.82, "debit_in_account_currency": 0,
         "party_type": "Supplier", "party": "ARAMEX"},
        {"account": "TVA 7% - A&S", "debit_in_account_currency": 29.82, "credit_in_account_currency": 0,
         "cost_center": "Principal - A&S"},
        {"account": "Frais de Fret et d'Expédition - A&S", "debit_in_account_currency": 427.0,
         "credit_in_account_currency": 0, "cost_center": "Principal - A&S"},
    ]
    FACTURE = {"name": "ACC-JV-2026-01203", "posting_date": "2026-11-30", "montant": 456.82}

    def test_recreee_sur_la_biat(self):
        lignes = AR.lignes_de_reglement(self.ANCIENNES, 456.82, AR.cycle("aramex"), compte_banque=COMPTE_BIAT)
        self.assertEqual(lignes[0], {"account": COMPTE_BIAT, "credit": 456.82})
        self.assertNotIn("Créditeurs - A&S", [x["account"] for x in lignes])
        self.assertEqual(round(sum(x.get("debit", 0) for x in lignes), 3), round(sum(x.get("credit", 0) for x in lignes), 3))

    def test_zitouna_inchange(self):
        lignes = AR.lignes_de_reglement(self.ANCIENNES, 456.82, AR.cycle("aramex"))
        self.assertEqual(lignes[0], {"account": AR.BANK_ACCOUNT, "credit": 456.82})

    def test_apparie_un_virement_biat(self):
        m = {"date": "2026-12-20", "operation": "Virement tunisie autre banque MYBT700000000001",
             "reference": "FT26354000000001\\TN1", "debit": 456.82, "credit": 0, "compte_banque": COMPTE_BIAT}
        paires, _diag = AR.apparier([self.FACTURE], [m], consommes=set())
        self.assertEqual(len(paires), 1)
        # Déjà citée par une pièce (« Réf de paiement : FT26354000000001 ») : consommée, malgré le suffixe.
        paires, _diag = AR.apparier([self.FACTURE], [m], consommes={"FT26354000000001"})
        self.assertEqual(paires, [])

    def test_une_commission_n_est_jamais_un_virement(self):
        c = {"date": "2026-12-20", "operation": COMMISSION, "reference": REF_BIAT, "debit": 1.785, "credit": 0}
        z = {"date": "2026-12-20", "operation": "COM VIR TN AUTRE BQ", "reference": "FT1", "debit": 1.785, "credit": 0}
        self.assertEqual(AR.virements_emis([c, z]), [])


class TestZitouna(unittest.TestCase):
    """La classification de Zitouna face à une dépense saisie sur la BIAT."""

    def _resoudre(self, context, reference="FT2635000ABC1"):
        m = {"date": "2026-12-15", "operation": "VIR TN AUTRE BQ", "reference": reference, "debit": 500.0, "credit": 0}
        ctx = C.Classification(cle="m-z", reference=reference, debit=500.0)
        C._resoudre_journal(None, m, ctx, context)
        return ctx

    def test_correction_identifie(self):
        ctx = self._resoudre(C.LinkContext(je_par_reference={"FT2635000ABC1": ["ACC-JV-X", "ACC-JV-CORR"]},
                                           corrections={"ACC-JV-CORR": "ACC-JV-X"}))
        self.assertEqual((ctx.statut, ctx.document_name), (C.STATUT_IDENTIFIE, "ACC-JV-CORR"))
        self.assertIn("ACC-JV-X", ctx.raison)

    def test_bascule_sure_en_attente(self):
        d = {"mode": "sure", "mouvement": mouvement(banque="Zitouna", cle="m-z"),
             "piece": piece(name="ACC-JV-X", banque="BIAT", montant=500.0)}
        ctx = self._resoudre(C.LinkContext(je_par_reference={"FT2635000ABC1": ["ACC-JV-X"]}, bascules={"m-z": d}))
        self.assertEqual((ctx.statut, ctx.document_name), (C.STATUT_A_VERIFIER, "ACC-JV-X"))
        self.assertIn("saisi sur la BIAT", ctx.raison)

    def test_proposition_par_le_montant(self):
        d = {"mode": "montant", "mouvement": mouvement(banque="Zitouna", cle="m-z"),
             "candidats": [piece(name="ACC-JV-Y", banque="BIAT", montant=500.0)]}
        ctx = self._resoudre(C.LinkContext(bascules={"m-z": d}), reference="")
        self.assertEqual((ctx.statut, ctx.document_name), (C.STATUT_A_VERIFIER, "ACC-JV-Y"))
        self.assertTrue(ctx.raison.startswith("Saisie sur l’autre banque ?"))

    def test_sans_bascule_rien_ne_change(self):
        ctx = self._resoudre(C.LinkContext(), reference="")
        self.assertEqual(ctx.statut, C.STATUT_ORPHELIN)


if __name__ == "__main__":
    unittest.main()
