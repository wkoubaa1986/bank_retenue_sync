"""Reglement des dettes fournisseur : compte d'attente -> banque au virement emis.

Le rapprochement se fait sur le montant sauf si le libellé désigne le comptable.
Ces tests portent donc surtout sur ses REFUS :
une ecriture est annulee et supprimee, un faux positif detruirait une piece comptable.
"""
from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import Mock, patch

from bank_retenue_sync.expenses import reglement as AR


def setUpModule():
    # Sans site, flt(v, 3) renvoie zéro s'il ne peut pas lire le mode d'arrondi.
    unittest.enterModuleContext(patch.object(AR.frappe, "get_system_settings", return_value=None))


def _facture(name, montant, jour=31, mois=7):
    return {"name": name, "posting_date": date(2026, mois, jour), "montant": montant,
            "docstatus": 0, "cheque_no": "Facture Aramex %02d-2026" % mois,
            "user_remark": "Facture Aramex 1900531365 (2026-%02d)" % mois}


def _vir(montant, jour, mois=8, reference="FT26220ABCDE", operation="VIR TN AUTRE BQ"):
    return {"date": date(2026, mois, jour), "operation": operation, "reference": reference,
            "debit": montant, "credit": 0.0}


class TestSelectionDesVirements(unittest.TestCase):
    def test_une_dette_de_meme_montant_ne_prend_pas_le_debit_de_salaire(self):
        m = dict(_vir(700, 29, 12, operation="VIREMENT TN MM BQ LEA MARTIN"), cle="MVT")
        salaire = dict(type_depense="Salaire", date_prevue=m["date"], montant=700, beneficiaire="Léa Martin")
        with patch.object(AR.frappe, "db", Mock()) as db, patch.object(AR, "references_deja_utilisees", return_value=set()), \
                patch.object(AR.recurrentes, "regles", return_value=[]), patch.object(AR, "regler") as regler, \
                patch.object(AR, "pieces_en_attente", return_value=[_facture("JE", 700, 1, 12)]):
            db.get_all.side_effect = lambda dt, **kw: [] if kw.get("pluck") else [salaire]
            AR.process_reglements([m], only="aramex")
            db.get_all.side_effect = lambda dt, **kw: ["MVT"] if kw.get("pluck") else []
            AR.process_reglements([m], only="aramex")
            regler.assert_not_called()
            AR.process_reglements([dict(m, cle="AUTRE", operation="VIR TN MM BQ TIERS")], only="aramex")
            regler.assert_called_once()

    def test_un_credit_n_est_jamais_un_virement_emis(self):
        m = _vir(958.650, 5)
        m["debit"], m["credit"] = 0.0, 958.650
        self.assertEqual(AR.virements_emis([m]), [])

    def test_un_debit_sans_VIR_est_ecarte(self):
        self.assertEqual(AR.virements_emis([_vir(958.650, 5, operation="REGLEMENT CB 0508")]), [])

    def test_le_libelle_ne_nomme_pas_aramex_et_c_est_normal(self):
        """Le releve reel abrege en « VIR TN AUTRE BQ » : exiger 'ARAMEX' ne trouverait rien."""
        self.assertEqual(len(AR.virements_emis([_vir(958.650, 5)])), 1)


class TestAppariement(unittest.TestCase):
    def test_montant_exact_et_posterieur_est_apparie(self):
        paires, diag = AR.apparier([_facture("JV-1", 958.650)], [_vir(958.650, 5)])
        self.assertEqual(len(paires), 1)
        self.assertEqual(paires[0]["facture"]["name"], "JV-1")
        self.assertEqual(diag, [])

    def test_un_millime_d_ecart_suffit_a_refuser(self):
        """Le montant est le seul critere : il ne souffre aucune tolerance metier."""
        paires, diag = AR.apparier([_facture("JV-1", 958.650)], [_vir(958.700, 5)])
        self.assertEqual(paires, [])
        self.assertEqual(diag[0]["status"], "en attente")

    def test_un_virement_anterieur_a_la_facture_ne_la_regle_pas(self):
        paires, diag = AR.apparier([_facture("JV-1", 958.650)], [_vir(958.650, 15, mois=7)])
        self.assertEqual(paires, [])

    def test_un_virement_trop_lointain_est_une_coincidence(self):
        paires, _ = AR.apparier([_facture("JV-1", 958.650, mois=1)], [_vir(958.650, 5, mois=8)])
        self.assertEqual(paires, [])

    def test_deux_virements_du_meme_montant_ne_sont_pas_tranches(self):
        paires, diag = AR.apparier(
            [_facture("JV-1", 958.650)],
            [_vir(958.650, 5, reference="FT-A"), _vir(958.650, 6, reference="FT-B")])
        self.assertEqual(paires, [])
        self.assertEqual(diag[0]["status"], "ambigu")

    def test_deux_factures_du_meme_montant_ne_sont_pas_tranchees(self):
        """Sinon le virement solderait arbitrairement l'une des deux, et l'autre serait perdue."""
        paires, diag = AR.apparier(
            [_facture("JV-1", 958.650, mois=6, jour=30), _facture("JV-2", 958.650)],
            [_vir(958.650, 5)])
        self.assertEqual(paires, [])
        self.assertTrue(all(d["status"] == "ambigu" for d in diag))

    def test_une_reference_deja_consommee_est_ignoree(self):
        paires, _ = AR.apparier([_facture("JV-1", 958.650)], [_vir(958.650, 5, reference="FT-X")],
                                consommes={"FT-X"})
        self.assertEqual(paires, [])

    def test_une_reference_consommee_en_minuscules_est_aussi_ignoree(self):
        paires, _ = AR.apparier([_facture("JV-1", 958.650)], [_vir(958.650, 5, reference="FT-X")],
                                consommes={"ft-x"})
        self.assertEqual(paires, [])

    def test_deux_factures_de_montants_distincts_se_reglent_chacune(self):
        paires, _ = AR.apparier(
            [_facture("JV-1", 958.650), _facture("JV-2", 945.280, mois=6, jour=30)],
            [_vir(958.650, 5, reference="FT-A"), _vir(945.280, 9, mois=7, reference="FT-B")])
        self.assertEqual({p["facture"]["name"] for p in paires}, {"JV-1", "JV-2"})


class TestLibelleDeReglement(unittest.TestCase):
    def test_la_reference_bancaire_est_ajoutee(self):
        """Format des saisies reelles : « Fac ARAMEX au 30-06-2026 | Réf de paiement :FT... »."""
        r = AR._remarque_reglee("Fac ARAMEX au 30-06-2026", "FT26189PFRLK")
        self.assertIn("Fac ARAMEX au 30-06-2026", r)
        self.assertIn("FT26189PFRLK", r)

    def test_une_reference_deja_presente_n_est_pas_dupliquee(self):
        base = "Fac ARAMEX au 30-06-2026 | Réf de paiement : FT26189PFRLK"
        self.assertEqual(AR._remarque_reglee(base, "FT26189PFRLK"), base)

    def test_une_remarque_vide_ne_laisse_pas_de_separateur_orphelin(self):
        self.assertFalse(AR._remarque_reglee("", "FT-X").startswith("|"))


class TestReferencesDejaUtilisees(unittest.TestCase):
    """Le vivier des references consommees vient des libelles « Réf de paiement : FT... »
    (decision 2026-08-19) : sans lui, un virement ayant regle la note du mois M pourrait regler
    celle du mois M+1 au meme montant — la premiere piece a quitte le vivier, le controle des
    rivales ne la voit plus."""

    def test_extraction_des_references_dans_les_libelles(self):
        remarks = [("Fac ARAMEX au 30-06-2026 | Réf de paiement :FT26189PFRLK",),
                   ("Note d'honoraire comptable 2026-05 | Réf de paiement : ft26210ftjjh",),
                   ("Facture sans reglement",)]
        with patch.object(AR.frappe, "db", Mock()) as db:
            db.sql.return_value = remarks
            refs = AR.references_deja_utilisees()
        self.assertEqual(refs, {"FT26189PFRLK", "FT26210FTJJH"})


class TestDeuxCycles(unittest.TestCase):
    """Aramex et note d'honoraire suivent le MEME cycle, sur deux comptes d'attente distincts."""

    def test_les_deux_cycles_sont_declares(self):
        # Seuls les cycles AUTOMATIQUES (apparies par le montant) ; « calendrier » et
        # « traite » passent par un ordre de paiement (cf. TestCyclesParOrdreDePaiement).
        self.assertEqual({c["cle"] for c in AR.CYCLES if c.get("auto", True)},
                         {"aramex", "honoraire"})

    def test_chaque_cycle_a_son_compte_d_attente(self):
        self.assertEqual(AR.cycle("aramex")["compte"], "Créditeurs - A&S")
        self.assertEqual(AR.cycle("honoraire")["compte"], "Compte de découvert bancaire - A&S")

    def test_aramex_se_distingue_par_le_TIERS(self):
        """`Créditeurs` porte tous les fournisseurs : sans le tiers, on reglerait n'importe lequel."""
        self.assertEqual(AR.cycle("aramex")["party"], "ARAMEX")

    def test_l_honoraire_se_distingue_par_le_LIBELLE(self):
        """Le compte de decouvert porte aussi les transitaires (SUNLINE, Frotec, Elestar) et
        aucune de ces lignes n'a de tiers : seul le libelle les separe."""
        cyc = AR.cycle("honoraire")
        self.assertIsNone(cyc["party"])
        self.assertEqual(cyc["marqueur"], "honoraire")

    def test_un_cycle_inconnu_echoue_bruyamment(self):
        with self.assertRaises(ValueError):
            AR.cycle("inexistant")

    def test_le_flux_est_nomme_par_son_cycle(self):
        _, diag = AR.apparier([_facture("JV-1", 463.720)], [], cle="honoraire")
        self.assertEqual(diag[0]["flux"], "reglement_honoraire")


class TestCycleAnticipe(unittest.TestCase):
    """Salaires et loyer : l'ecriture est creee AVANT le virement, sur un compte d'attente, puis
    recreee sur la banque quand le releve le confirme."""

    def test_les_regles_calendaires_ont_un_compte_d_attente(self):
        """Sans lui, l'ecriture anticipee crediterait la banque alors que rien n'en est sorti."""
        from bank_retenue_sync.expenses import defaults

        calendaires = [r for r in defaults.DEFAULTS if r.get("declencheur") == "Calendrier"]
        # 4 salaires, le loyer et l'honoraire comptable. On verifie la PRESENCE des flux plutot
        # qu'un compte : ajouter une regle calendaire ne doit pas casser un test dont le sujet
        # est le compte d'attente.
        self.assertEqual({r["cle"] for r in calendaires} >= {"loyer_bureau", "honoraire_comptable"},
                         True)
        self.assertGreaterEqual(len(calendaires), 6)
        for r in calendaires:
            self.assertEqual(r.get("compte_attente"), "Compte de découvert bancaire - A&S", r["cle"])

    def test_l_anticipation_credite_l_attente_et_non_la_banque(self):
        from bank_retenue_sync.expenses import engine

        row = {"compte_banque": "STE430127B - Zitouna - A&S",
               "compte_attente": "Compte de découvert bancaire - A&S",
               "compte_charge": "Salaire - A&S"}
        anticipee = dict(row, compte_banque=row["compte_attente"])
        with patch.object(AR.frappe, "db", Mock()) as db:
            db.get_value.return_value = None
            lignes = engine.build_lines(anticipee, 1700.0)
        self.assertEqual(lignes[0]["account"], "Compte de découvert bancaire - A&S")
        self.assertEqual(lignes[0]["credit"], 1700.0)

    def test_les_salaires_ne_sont_pas_repris_par_le_cycle_honoraire(self):
        """Les deux vivent sur le compte de decouvert : seul le marqueur de libelle les separe."""
        marqueur = AR.cycle("honoraire")["marqueur"]
        self.assertNotIn(marqueur.upper(), "SALAIRE KOUBAÂ NÉJIB 07-2026".upper())


class TestReconstructionDesLignes(unittest.TestCase):
    """Le passage attente -> banque doit reprendre TOUTE l'ecriture, pas seulement ses debits.

    Cas reel du 31/08/2026 : la note d'honoraire 07-2026 porte une retenue a la source de 7,140
    au CREDIT. En ne recopiant que les debits, l'ecriture recreee valait Dr=239,000 contre
    Cr=231,860 — refusee comme desequilibree, donc jamais basculee sur la banque, et le virement
    du comptable est reste orphelin au releve.
    """

    HONORAIRE = ({"account": "Charges Diverses - A&S", "debit_in_account_currency": 201.0,
                  "credit_in_account_currency": 0.0, "cost_center": "Principal - A&S"},
                 {"account": "TVA 19% - A&S", "debit_in_account_currency": 38.0,
                  "credit_in_account_currency": 0.0, "cost_center": "Principal - A&S"},
                 {"account": "Retenue a la source achat - A&S", "debit_in_account_currency": 0.0,
                  "credit_in_account_currency": 7.14, "cost_center": "Principal - A&S"},
                 {"account": "Compte de découvert bancaire - A&S",
                  "debit_in_account_currency": 0.0, "credit_in_account_currency": 231.86,
                  "cost_center": "Principal - A&S"})

    def _lignes(self, anciennes, montant, cle="honoraire"):
        return AR.lignes_de_reglement(anciennes, montant, AR.cycle(cle))

    def test_l_ecriture_recreee_est_equilibree_malgre_la_retenue(self):
        lignes = self._lignes(self.HONORAIRE, 231.86)
        debits = round(sum(l.get("debit") or 0 for l in lignes), 3)
        credits = round(sum(l.get("credit") or 0 for l in lignes), 3)
        self.assertEqual((debits, credits), (239.0, 239.0))

    def test_la_retenue_reste_au_credit_et_a_son_compte(self):
        """Elle est une DETTE jusqu'a sa declaration : ni passee au debit, ni absorbee."""
        lignes = self._lignes(self.HONORAIRE, 231.86)
        retenue = [l for l in lignes if l["account"] == "Retenue a la source achat - A&S"]
        self.assertEqual(len(retenue), 1)
        self.assertEqual(retenue[0]["credit"], 7.14)
        self.assertIsNone(retenue[0].get("debit"))

    def test_le_compte_d_attente_disparait_au_profit_de_la_banque(self):
        lignes = self._lignes(self.HONORAIRE, 231.86)
        comptes = [l["account"] for l in lignes]
        self.assertNotIn("Compte de découvert bancaire - A&S", comptes)
        banque = [l for l in lignes if l["account"] == AR.BANK_ACCOUNT]
        self.assertEqual((len(banque), banque[0]["credit"]), (1, 231.86))

    def test_charge_et_tva_sont_reprises_a_l_identique(self):
        lignes = self._lignes(self.HONORAIRE, 231.86)
        debits = {l["account"]: l["debit"] for l in lignes if l.get("debit")}
        self.assertEqual(debits, {"Charges Diverses - A&S": 201.0, "TVA 19% - A&S": 38.0})

    def test_une_note_sans_retenue_se_regle_comme_avant(self):
        """Non-regression : les notes anterieures n'avaient que des debits et une contrepartie."""
        anciennes = ({"account": "Charges Diverses - A&S", "debit_in_account_currency": 387.72,
                      "credit_in_account_currency": 0.0, "cost_center": None},
                     {"account": "TVA 19% - A&S", "debit_in_account_currency": 76.0,
                      "credit_in_account_currency": 0.0, "cost_center": None},
                     {"account": "Compte de découvert bancaire - A&S",
                      "debit_in_account_currency": 0.0, "credit_in_account_currency": 463.72,
                      "cost_center": None})
        lignes = self._lignes(anciennes, 463.72)
        self.assertEqual(len(lignes), 3)
        self.assertEqual(round(sum(l.get("debit") or 0 for l in lignes), 3), 463.72)
        self.assertEqual(round(sum(l.get("credit") or 0 for l in lignes), 3), 463.72)

    def test_le_tiers_du_cycle_aramex_designe_la_dette_a_remplacer(self):
        """`Crediteurs` porte tous les fournisseurs : seule la ligne ARAMEX devient la banque,
        la dette d'un autre fournisseur presente sur la meme ecriture doit survivre."""
        anciennes = ({"account": "Frais de transport - A&S", "debit_in_account_currency": 1000.0,
                      "credit_in_account_currency": 0.0, "cost_center": None},
                     {"account": "Créditeurs - A&S", "debit_in_account_currency": 0.0,
                      "credit_in_account_currency": 600.0, "party_type": "Supplier",
                      "party": "ARAMEX", "cost_center": None},
                     {"account": "Créditeurs - A&S", "debit_in_account_currency": 0.0,
                      "credit_in_account_currency": 400.0, "party_type": "Supplier",
                      "party": "SUNLINE", "cost_center": None})
        lignes = self._lignes(anciennes, 600.0, cle="aramex")
        survivante = [l for l in lignes if l.get("party") == "SUNLINE"]
        self.assertEqual(len(survivante), 1)
        self.assertEqual(survivante[0]["credit"], 400.0)
        self.assertEqual(round(sum(l.get("credit") or 0 for l in lignes), 3), 1000.0)

    def test_les_lignes_documents_frappe_sont_lues_comme_les_dicts(self):
        """`regler` passe de vrais objets Frappe : l'acces par attribut doit marcher aussi."""
        class _L:
            def __init__(self, **kw):
                self.__dict__.update(kw)
        anciennes = [_L(account=d["account"],
                        debit_in_account_currency=d["debit_in_account_currency"],
                        credit_in_account_currency=d["credit_in_account_currency"],
                        cost_center=d.get("cost_center"), party_type=None, party=None)
                     for d in self.HONORAIRE]
        lignes = self._lignes(anciennes, 231.86)
        self.assertEqual(round(sum(l.get("credit") or 0 for l in lignes), 3), 239.0)


class TestReglementHonoraire(unittest.TestCase):
    REGLE = {"nature": "Honoraires", "motif_virement": "Cabinet TEST", "taux": 3,
             "arrieres_depuis": "2026-10-01"}
    OP = "VIREMENT TN MM BQ CÁBINET-TEST"

    def setUp(self):
        self.note = dict(name="JV-12", posting_date=date(2026, 12, 22), docstatus=1,
                         total=239, tva=38, attente=239, passee=0, banque=0)
        self.oct = dict(self.note, name="JV-10", posting_date=date(2026, 10, 20), banque=239, attente=0)
        self.nov = dict(self.oct, name="JV-11", posting_date=date(2026, 11, 19))
        self.facture = dict(self.note, montant=239)
        self.vir = _vir(217.58, 29, 12, operation=self.OP)
        self.anciennes = [dict(l) for l in TestReconstructionDesLignes.HONORAIRE]

    def apparier(self, mouvements=None, pieces=None, notes=None, **kw):
        return AR.apparier(pieces or [self.facture], mouvements or [self.vir], cle="honoraire",
                           regles=[self.REGLE], notes=notes or [self.oct, self.nov, self.note], **kw)

    def test_quatre_reglements_avec_ou_sans_retenue_sur_la_piece_initiale(self):
        for rs in (0, 7.14):
            self.note.update(attente=239 - rs, passee=rs)
            self.facture.update(montant=239 - rs)
            self.anciennes[-1]["credit_in_account_currency"] = 239 - rs
            self.anciennes[-2]["credit_in_account_currency"] = rs
            for vire, retenue, repris in ((231.86, 7.14, 0), (239, 0, 0), (224.72, 14.28, 1),
                                           (217.58, 21.42, 2)):
                with self.subTest(rs=rs, vire=vire):
                    [paire], diag = self.apparier([dict(self.vir, debit=vire)])
                    self.assertFalse(diag)
                    self.assertEqual(paire["decision"]["notes_reprises"], repris)
                    lignes = AR.lignes_de_reglement(self.anciennes, vire, AR.cycle("honoraire"),
                                                    decision=paire["decision"])
                    self.assertEqual([l["credit"] for l in lignes if "credit" in l],
                                     [vire, retenue] if retenue else [vire])
                    self.assertEqual({l["account"]: l["debit"] for l in lignes if "debit" in l},
                                     {AR.journal.HONORAIRE_CHARGE_ACCOUNT: 201, AR.journal.HONORAIRE_TVA_ACCOUNT: 38})
                    self.assertEqual(round(sum(l.get("credit", 0) for l in lignes), 3), 239)
                    if retenue:
                        self.assertEqual(lignes[-1]["account"], AR.journal.HONORAIRE_RS_ACCOUNT)

    def test_paiement_entier_puis_rattrapage_le_mois_suivant_puis_dette_eteinte(self):
        [p], _ = self.apparier([dict(self.vir, debit=239)], notes=[self.note])
        self.assertEqual(p["decision"]["non_prelevee"], 7.14)
        payee = dict(self.note, banque=239, attente=0)
        janvier = dict(self.note, name="JV-01", posting_date=date(2027, 1, 21))
        v = dict(self.vir, date=date(2027, 1, 29), debit=224.72)
        [p], _ = self.apparier([v], [dict(janvier, montant=239)], [payee, janvier])
        self.assertEqual(p["decision"]["retenue"], 14.28)
        janvier.update(banque=224.72, attente=0, passee=14.28)
        fevrier = dict(self.note, name="JV-02", posting_date=date(2027, 2, 20))
        paires, [d] = self.apparier([dict(v, date=date(2027, 2, 25))], [dict(fevrier, montant=239)],
                                   [payee, janvier, fevrier])
        self.assertFalse(paires)
        self.assertEqual(d["status"], "en attente")
        self.assertIn("14.280", d["raison"])

    def test_arrieres_limites_aux_notes_payees_dans_la_periode(self):
        for exclue in (dict(self.oct, posting_date=date(2026, 9, 30)), dict(self.oct, docstatus=0),
                       dict(self.oct, attente=239, banque=0), dict(self.oct, passee=7.14, banque=231.86)):
            paires, [d] = self.apparier(notes=[exclue, self.nov, self.note])
            self.assertFalse(paires)
            self.assertIn("ni un rattrapage", d["raison"])

    def test_sans_date_de_reprise_ou_sans_reference(self):
        with patch.dict(self.REGLE, arrieres_depuis=None):
            self.assertFalse(self.apparier()[0])
            self.assertTrue(self.apparier([dict(self.vir, debit=231.86)])[0])
        paires, [d] = self.apparier([dict(self.vir, reference="")])
        self.assertFalse(paires)
        self.assertEqual(d["status"], "en attente")
        self.assertIn("Référence", d["raison"])

    def test_la_note_ou_le_montant_modifie_depuis_la_lecture_ne_bascule_pas(self):
        [p], _ = self.apparier()
        anciennes = self.anciennes[:2] + [dict(self.anciennes[-1], credit_in_account_currency=239)]
        for lignes, montant in [(anciennes, 231.86), (self.anciennes, 217.58),
                                (anciennes + [dict(account="Autre", credit_in_account_currency=3)], 217.58)]:
            with self.assertRaises(ValueError):
                AR.lignes_de_reglement(lignes, montant, AR.cycle("honoraire"), decision=p["decision"])

    def test_deux_notes_ou_deux_virements_meme_de_montants_differents(self):
        autre = dict(self.nov, attente=231.86, banque=0, passee=7.14)
        paires, diag = self.apparier(pieces=[dict(autre, montant=231.86), self.facture], notes=[autre, self.note])
        self.assertFalse(paires)
        self.assertEqual([d["status"] for d in diag], ["ambigu", "ambigu"])
        for concurrent in (dict(self.vir, debit=231.86), _vir(239, 28, 12)):
            paires, [d] = self.apparier([self.vir, concurrent])
            self.assertFalse(paires)
            self.assertEqual(d["status"], "ambigu")

    def deux_notes(self, **champs):
        autre = dict(self.note, name="JV-13", posting_date=date(2026, 12, 28), attente=231.86, passee=7.14)
        autre.update(champs)
        pieces = [dict(autre, montant=autre["attente"]), self.facture]
        notes = [self.oct, self.nov, self.note, autre]
        virement = dict(self.vir, debit=231.86, date=date(2026, 12, 30), reference="FTAUTRE")
        return pieces, notes, virement

    def test_deux_notes_reglees_dans_l_ordre_avec_reprise_une_seule_fois(self):
        pieces, notes, autre = self.deux_notes()
        avant = [n.copy() for n in notes]
        juridique = dict(self.facture, name="JUR", montant=217.58)
        paires, [d] = self.apparier([autre, self.vir], [juridique, *pieces], notes)
        self.assertEqual((d["je"], d["status"]), ("JUR", "en attente"))
        self.assertEqual([(p["facture"]["name"], p["mouvement"]["debit"], p["decision"]["retenue"],
                           p["decision"]["notes_reprises"]) for p in paires],
                         [("JV-12", 217.58, 21.42, 2), ("JV-13", 231.86, 7.14, 0)])
        self.assertEqual(notes, avant)
        # Le second ne peut pas reprendre encore un des deux arriérés déjà soldés.
        paires, diag = self.apparier([self.vir, dict(autre, debit=224.72)], pieces, notes)
        self.assertFalse(paires)
        self.assertEqual([d["status"] for d in diag], ["ambigu", "ambigu"])

    def test_deux_virements_le_meme_jour_un_seul_ordre_possible_par_les_montants(self):
        pieces, notes, autre = self.deux_notes(total=298.5, tva=47.5, attente=289.575, passee=8.925)
        # Le premier est payé en entier, le second reprend sa retenue, sans dette antérieure.
        premier = dict(self.vir, debit=239)
        second = dict(autre, debit=282.435, date=premier["date"])
        paires, diag = self.apparier([second, premier], pieces, notes[2:])
        self.assertFalse(diag)
        self.assertEqual([p["mouvement"] for p in paires], [premier, second])
        self.assertEqual([p["decision"]["retenue"] for p in paires], [0, 16.065])

    def test_deux_notes_du_meme_jour_ne_peuvent_pas_reprendre_les_memes_arrieres(self):
        pieces, notes, autre = self.deux_notes(posting_date=self.note["posting_date"], total=298.5,
                                               tva=47.5, attente=289.575, passee=8.925)
        paires, diag = self.apparier([self.vir, dict(autre, debit=282.435)], pieces, notes)
        self.assertFalse(paires)
        self.assertEqual([d["status"] for d in diag], ["ambigu", "ambigu"])
        paires, diag = self.apparier([self.vir, dict(autre, debit=289.575)], pieces, notes)
        self.assertFalse(diag)
        self.assertEqual([p["decision"]["notes_reprises"] for p in paires], [2, 0])

    def test_a_date_de_note_egale_un_rattrapage_ne_precede_pas_le_paiement_entier(self):
        pieces, notes, autre = self.deux_notes(posting_date=self.note["posting_date"], total=298.5,
                                               tva=47.5, attente=289.575, passee=8.925)
        paires, diag = self.apparier([dict(self.vir, debit=282.435), dict(autre, debit=239)], pieces, notes[2:])
        self.assertFalse(paires)
        self.assertEqual([d["status"] for d in diag], ["ambigu", "ambigu"])
        paires, diag = self.apparier([dict(self.vir, debit=298.5), dict(autre, debit=222.935)], pieces, notes[2:])
        self.assertFalse(diag)
        self.assertEqual([p["facture"]["name"] for p in paires], ["JV-13", "JV-12"])

    def test_deux_notes_aucun_choix_sur_une_affectation_incomplete_ou_incertaine(self):
        pieces, notes, autre = self.deux_notes()
        for virements in (
                [self.vir, dict(autre, date=self.vir["date"])],  # les deux ordres sont possibles
                [dict(self.vir, debit=231.86), autre],
                [self.vir, dict(autre, debit=231.861)],  # le socle seul tolère quelques millimes
                [self.vir, dict(autre, debit=230)],
                [self.vir, dict(autre, reference="")],
                [self.vir, dict(autre, reference=self.vir["reference"].lower() + "\\TN1")],
                [self.vir, dict(autre, operation="VIR AUTRE")],
                [self.vir, autre, dict(autre, reference="FT-TROIS")],
                [self.vir, autre, _vir(239, 30, 12, reference="FT-TROIS")],
                [self.vir, dict(autre, date=date(2027, 6, 1))]):
            with self.subTest(virements=virements):
                paires, diag = self.apparier(virements, pieces, notes)
                self.assertFalse(paires)
                self.assertEqual([d["status"] for d in diag], ["ambigu", "ambigu"])
        self.assertFalse(self.apparier([self.vir, autre], pieces, notes, consommes={"FTAUTRE"})[0])

    def test_deux_reglements_conservent_chacun_dates_piece_et_credits(self):
        pieces, notes, autre = self.deux_notes()
        anciennes = []
        for n in notes[2:]:
            lignes = [dict(l) for l in self.anciennes]
            lignes[-1]["credit_in_account_currency"] = n["attente"]
            lignes[-2]["credit_in_account_currency"] = n["passee"]
            ancienne = Mock(posting_date=n["posting_date"], docstatus=1, user_remark="Note " + n["name"], accounts=lignes)
            ancienne.name = n["name"]
            anciennes.append(ancienne)
        with patch.object(AR.recurrentes, "regles", return_value=[self.REGLE]), \
                patch.object(AR, "pieces_en_attente", return_value=pieces), \
                patch.object(AR, "notes_honoraires", return_value=notes), patch.object(AR, "frappe") as f, \
                patch.object(AR, "_fichiers_de", side_effect=lambda nom: [nom + ".pdf"]), \
                patch.object(AR.journal, "_attach") as joindre, \
                patch.object(AR.journal, "_auto_submit_enabled", return_value=True), \
                patch.object(AR.journal, "build_journal_entry", side_effect=[Mock(), Mock()]) as creer:
            f.get_doc.side_effect = anciennes
            res = AR.process_reglements([autre, self.vir], consommes=set(), only="honoraire")
        self.assertEqual([d["status"] for d in res], ["regle", "regle"], res)
        f.db.rollback.assert_not_called()
        for i, (vir, rs) in enumerate(((self.vir, 21.42), (autre, 7.14))):
            appel = creer.call_args_list[i]
            self.assertEqual(appel.args[1], notes[i + 2]["posting_date"])
            self.assertEqual(appel.kwargs["cheque_date"], vir["date"])
            self.assertIn(vir["reference"], appel.kwargs["remark"])
            self.assertEqual([l["credit"] for l in appel.args[2] if "credit" in l], [vir["debit"], rs])
            self.assertEqual(joindre.call_args_list[i].args[1], [notes[i + 2]["name"] + ".pdf"])

    def test_les_deux_reglements_dependent_l_un_de_l_autre(self):
        pieces, notes, autre = self.deux_notes()
        with patch.object(AR.recurrentes, "regles", return_value=[self.REGLE]), \
                patch.object(AR, "pieces_en_attente", return_value=pieces), \
                patch.object(AR, "notes_honoraires", return_value=notes), patch.object(AR, "frappe") as f, \
                patch.object(AR, "regler") as regler:
            for effets in ([ValueError("1")], [{"status": "regle"}, ValueError("2")]):
                regler.reset_mock()
                f.db.reset_mock()
                regler.side_effect = effets
                res = AR.process_reglements([autre, self.vir], consommes=set(), only="honoraire")
                self.assertEqual([d["status"] for d in res], ["error", "error"])
                self.assertEqual(regler.call_count, len(effets))
                f.db.savepoint.assert_called_once_with("reglement_honoraire")
                f.db.rollback.assert_called_once_with(save_point="reglement_honoraire")

    def test_les_honoraires_juridiques_au_decouvert_ne_sont_pas_la_note_du_comptable(self):
        autre = dict(self.facture, name="AUTRE", montant=217.58)
        [paire], [d] = self.apparier(pieces=[autre, self.facture])
        self.assertEqual((paire["facture"]["name"], d["je"]), ("JV-12", "AUTRE"))
        self.assertFalse(AR.apparier([autre], [self.vir], regles=[self.REGLE])[0])

    def test_libelle_inconnu_ou_regle_absente_montant_exact_seulement(self):
        autre = dict(self.vir, operation="VIR TN AUTRE BQ")
        self.assertFalse(self.apparier([autre])[0])
        [paire], _ = self.apparier([dict(autre, debit=239)])
        self.assertNotIn("decision", paire)
        self.assertFalse(AR.apparier([self.facture], [self.vir], cle="honoraire")[0])
        self.assertFalse(self.apparier(consommes={self.vir["reference"]})[0])
        self.assertFalse(self.apparier([dict(self.vir, operation="COM " + self.OP)])[0])
        self.assertFalse(self.apparier([dict(self.vir, date=date(2026, 12, 21))])[0])

    def test_refus_sans_annulation_et_rollback_si_insertion_impossible(self):
        with patch.object(AR.recurrentes, "regles", return_value=[self.REGLE]), \
                patch.object(AR, "pieces_en_attente", return_value=[self.facture]), \
                patch.object(AR, "notes_honoraires", return_value=[self.oct, self.nov, self.note]), \
                patch.object(AR, "frappe") as f, patch.object(AR, "_fichiers_de", return_value=[]), \
                patch.object(AR.journal, "build_journal_entry") as construire:
            [d] = AR.process_reglements([dict(self.vir, debit=230)], consommes=set(), only="honoraire")
            self.assertIn("9.000", d["raison"])
            f.get_doc.assert_not_called()
            ancienne = f.get_doc.return_value
            ancienne.posting_date, ancienne.docstatus = self.note["posting_date"], 1
            ancienne.user_remark = "Facture n° 54/26"
            ancienne.accounts = self.anciennes[:2] + [dict(self.anciennes[-1], credit_in_account_currency=239)]
            construire.return_value.insert.side_effect = ValueError("Échec")
            [d] = AR.process_reglements([self.vir], consommes=set(), only="honoraire")
            self.assertEqual(d["status"], "error")
            f.db.rollback.assert_called_once_with(save_point="reglement_honoraire")
            self.assertEqual(construire.call_args.args[2][0]["credit"], 217.58)
            self.assertIn("Facture n° 54/26", construire.call_args.kwargs["remark"])
            self.assertEqual(construire.call_args.args[1], self.note["posting_date"])


class TestCyclesParOrdreDePaiement(unittest.TestCase):
    """Les cycles « calendrier » et « traite » ne sont jamais parcourus par le seul montant
    (`auto` faux) : un ORDRE DE PAIEMENT les rapproche. Ils disent seulement quelle ligne du
    compte d'attente la banque remplace, et sous quel moyen de paiement. Avant le 16/09/2026,
    `ordres.confirmer_par_banque` appelait `regler(cle="calendrier")` sur un cycle inexistant."""

    def test_les_cycles_existent(self):
        self.assertEqual(AR.cycle("calendrier")["compte"], "Compte de découvert bancaire - A&S")
        self.assertEqual(AR.cycle("traite")["compte"], "Compte de découvert bancaire - A&S")
        self.assertEqual(AR.cycle("traite")["mode_paiement"], "Traite bancaire LC")
        self.assertFalse(AR.cycle("traite").get("auto", True))
        self.assertFalse(AR.cycle("calendrier").get("auto", True))

    def test_les_cycles_historiques_restent_automatiques(self):
        self.assertTrue(AR.cycle("aramex").get("auto", True))
        self.assertTrue(AR.cycle("honoraire").get("auto", True))

    def test_la_traite_remplace_la_ligne_du_decouvert_par_la_banque(self):
        anciennes = [
            {"account": "Charges Diverses - A&S", "debit_in_account_currency": 1250.5,
             "credit_in_account_currency": 0, "cost_center": "Principal - A&S"},
            {"account": "Compte de découvert bancaire - A&S", "debit_in_account_currency": 0,
             "credit_in_account_currency": 1250.5, "cost_center": "Principal - A&S"},
        ]
        lignes = AR.lignes_de_reglement(anciennes, 1250.5, AR.cycle("traite"))
        self.assertEqual(lignes[0], {"account": AR.BANK_ACCOUNT, "credit": 1250.5})
        self.assertEqual([l["account"] for l in lignes[1:]], ["Charges Diverses - A&S"])
