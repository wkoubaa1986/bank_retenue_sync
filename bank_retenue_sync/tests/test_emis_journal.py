"""Tests de l emission du certificat de retenue depuis une ECRITURE de journal.

La retenue prelevee en caisse vit sur une ecriture ; sa declaration passe par
`tej/emis_journal`, qui n avait aucun test. Ceux-ci tiennent ce qui a manque le 11/12/2026 sur
ACC-JV-2026-01182 : une premiere soumission restee « a verifier sur le portail » n interdisait
pas la seconde, et l ecran ne disait jamais qu une soumission avait echoue.

Tout est mocke : ni base, ni service TEJ.
"""
import unittest
from unittest import mock

import frappe

from bank_retenue_sync.tej import depot, emis, emis_journal

CTX = {"manques": [], "facture": "ACC-JV-TEST", "matricule": "1486928W", "bill_no": "FV26354",
       "montant_ht": 1491.5, "taux_tva": 19, "operations": []}
LIGNE = frappe._dict(name="ACC-JV-TEST", journal_entry="ACC-JV-TEST", statut="À émettre",
                     certificat=None, emis_le=None)


def _depot(statut, nom="DEP-TEST-1"):
    return {"name": nom, "statut": statut, "numero_depot": "", "reference": "",
            "soumis_le": None, "derniere_verification": None, "verifications": 0,
            "message": "message du depot", "job_creation": "jb_test"}


class TestBarrieresAvantDEmettre(unittest.TestCase):
    """`emis_journal.emettre` : ce qui interdit de mettre une soumission en file."""

    def _emettre(self, en_cours=None, doutes=None, ctx=None, dry_run=False, exige=""):
        appels = {"reserver": 0, "file": 0, "repetition": 0}

        def reserver(_ctx):
            appels["reserver"] += 1
            return "DEP-TEST-9"

        def en_file(*a, **k):
            appels["file"] += 1

        def repeter(*a, **k):
            appels["repetition"] += 1
            return {"statut": "repetition"}

        with mock.patch.object(frappe, "only_for"), \
             mock.patch.object(frappe, "get_doc",
                               side_effect=lambda dt, nom=None: LIGNE if dt == emis_journal.DOCTYPE
                               else frappe._dict(_depot("en_envoi", "DEP-TEST-9"))), \
             mock.patch.object(emis_journal, "contexte", return_value=dict(ctx or CTX)), \
             mock.patch.object(depot, "en_cours", return_value=en_cours), \
             mock.patch.object(depot, "incertains_de", return_value=list(doutes or [])), \
             mock.patch.object(depot, "reserver", side_effect=reserver), \
             mock.patch.object(emis, "coordonnees_exigees", return_value=exige), \
             mock.patch.object(frappe.db, "commit"), \
             mock.patch.object(frappe, "enqueue", side_effect=en_file), \
             mock.patch.object(emis, "emettre", side_effect=repeter):
            res = emis_journal.emettre("ACC-JV-TEST", dry_run=dry_run)
        return res, appels

    def test_une_piece_libre_part_en_file(self):
        res, appels = self._emettre()
        self.assertEqual(res["statut"], "en file")
        self.assertEqual(appels, {"reserver": 1, "file": 1, "repetition": 0})

    def test_un_depot_a_verifier_interdit_une_seconde_emission(self):
        """ACC-JV-2026-01182 : reemise quatre heures apres une premiere soumission sans verdict."""
        res, appels = self._emettre(doutes=[_depot("incertain")])
        self.assertEqual(res["statut"], "a verifier")
        self.assertEqual(res["depot"]["nom"], "DEP-TEST-1")
        self.assertEqual(appels, {"reserver": 0, "file": 0, "repetition": 0})

    def test_un_depot_en_cours_l_interdit_aussi(self):
        res, appels = self._emettre(en_cours=_depot("en_analyse"))
        self.assertEqual(res["statut"], "depot en analyse")
        self.assertEqual(appels["file"], 0)

    def test_une_piece_incomplete_ne_part_pas(self):
        res, appels = self._emettre(ctx=dict(CTX, manques=["le fournisseur n'est pas rattaché"]))
        self.assertEqual(res["statut"], "impossible")
        self.assertEqual(appels, {"reserver": 0, "file": 0, "repetition": 0})

    def test_un_nouveau_beneficiaire_sans_coordonnees_ne_part_pas(self):
        """Le refus connu d'avance se dit au clic : ni reservation, ni robot."""
        res, appels = self._emettre(exige="le portail exige son e-mail et son téléphone")
        self.assertEqual(res["statut"], "impossible")
        self.assertEqual(res["manques"], ["le portail exige son e-mail et son téléphone"])
        self.assertEqual(appels, {"reserver": 0, "file": 0, "repetition": 0})

    def test_la_repetition_ne_reserve_rien(self):
        res, appels = self._emettre(dry_run=True)
        self.assertEqual(res["statut"], "repetition")
        self.assertEqual(appels, {"reserver": 0, "file": 0, "repetition": 1})


class TestSoumissionEnTacheDeFond(unittest.TestCase):
    """`emis_journal.executer_soumission` : la ligne reservee est TOUJOURS conclue."""

    def _executer(self, rendu=None, erreur=None):
        ligne = mock.MagicMock()
        ligne.journal_entry = "ACC-JV-TEST"
        ligne.statut = "À émettre"

        def emettre(*a, **k):
            if erreur:
                raise erreur
            return rendu

        with mock.patch.object(frappe, "get_doc", return_value=ligne), \
             mock.patch.object(emis_journal, "contexte", return_value=dict(CTX)), \
             mock.patch.object(emis, "emettre", side_effect=emettre), \
             mock.patch.object(emis, "classer_echec") as classer, \
             mock.patch.object(emis, "conclure_resultat") as conclure, \
             mock.patch.object(emis, "attacher_pdf", return_value={"statut": "attache"}), \
             mock.patch.object(frappe.db, "commit"):
            try:
                res = emis_journal.executer_soumission("ACC-JV-TEST", "DEP-TEST-1")
            except RuntimeError as e:
                res = e
        return res, ligne, classer, conclure

    def test_une_panne_est_classee_puis_relancee(self):
        """Le classement decide entre « rien n'a ete soumis » et « a verifier » ; l'erreur
        remonte quand meme, pour le journal des taches de fond."""
        panne = RuntimeError("job jb_1 failed : CertCreateError")
        res, ligne, classer, conclure = self._executer(erreur=panne)
        self.assertIs(res, panne)
        classer.assert_called_once_with("DEP-TEST-1", panne)
        conclure.assert_not_called()
        ligne.save.assert_not_called()

    def test_un_retour_sans_depot_conclut_la_reservation(self):
        rendu = {"statut": "impossible", "manques": ["le portail exige son e-mail"]}
        res, ligne, classer, conclure = self._executer(rendu=rendu)
        conclure.assert_called_once_with("DEP-TEST-1", rendu)
        classer.assert_not_called()
        ligne.save.assert_not_called()
        self.assertEqual(ligne.statut, "À émettre")

    def test_un_depot_en_analyse_ne_marque_pas_emis(self):
        """Sans reference, rien ne prouve qu'un certificat existe : la ligne reste a suivre."""
        res, ligne, _, _ = self._executer(rendu={"statut": "depot en analyse"})
        ligne.save.assert_not_called()
        self.assertEqual(ligne.statut, "À émettre")

    def test_une_reference_marque_emis(self):
        res, ligne, _, _ = self._executer(rendu={"statut": "soumis", "reference": "9f2c-aa11"})
        self.assertEqual(ligne.statut, "Émis")
        self.assertEqual(ligne.certificat, "9f2c-aa11")
        ligne.save.assert_called_once()
        self.assertEqual(res["pdf"], {"statut": "attache"})


class TestSuiviPourLeBandeau(unittest.TestCase):
    """`emis_journal.suivre` : ce que le bandeau de l'ecriture interroge toutes les 5 secondes."""

    def _suivre(self, affiche, statut_ligne="À émettre"):
        ligne = frappe._dict(LIGNE, statut=statut_ligne)
        with mock.patch.object(frappe, "only_for"), \
             mock.patch.object(emis_journal, "rapatrier_certificats", return_value=0), \
             mock.patch.object(frappe, "get_doc", return_value=ligne), \
             mock.patch.object(emis_journal, "_depot_affiche", return_value=affiche), \
             mock.patch.object(emis_journal, "E_progression",
                               return_value={"pct": 30, "step": "beneficiaire"}) as prog:
            res = emis_journal.suivre("ACC-JV-TEST")
        return res, prog

    def test_pendant_l_envoi_l_etape_du_robot_est_rendue(self):
        res, prog = self._suivre(_depot("en_envoi"))
        self.assertEqual(res["progression"], {"pct": 30, "step": "beneficiaire"})
        self.assertFalse(res["termine"])
        self.assertEqual(res["depot"]["statut"], "en_envoi")

    def test_en_analyse_le_service_n_est_plus_interroge(self):
        res, prog = self._suivre(_depot("en_analyse"))
        self.assertIsNone(res["progression"])
        self.assertFalse(res["termine"])
        prog.assert_not_called()

    def test_un_echec_se_dit_au_lieu_de_tourner_sans_fin(self):
        """Le depot disparaissait de la reponse au moment ou il se concluait mal : la fenetre
        restait sur « Ne relancez pas » pour toujours."""
        for statut in ("echec", "incertain", "refuse"):
            res, _ = self._suivre(_depot(statut))
            self.assertTrue(res["termine"], statut)
            self.assertEqual(res["depot"]["statut"], statut)
            self.assertEqual(res["depot"]["message"], "message du depot")

    def test_sans_depot_le_suivi_est_termine(self):
        res, _ = self._suivre(None)
        self.assertTrue(res["termine"])
        self.assertIsNone(res["depot"])

    def test_emis_termine_le_suivi(self):
        res, _ = self._suivre(_depot("genere"), statut_ligne="Émis")
        self.assertTrue(res["termine"])


class TestVerifierMaintenant(unittest.TestCase):
    """`emis_journal.verifier` : un clic relit TOUS les doutes de la piece, dans la limite prevue.

    ACC-JV-2026-01182 portait deux depots « a verifier » : n'importe lequel bloque, et un clic
    qui n'en relisait qu'un laissait l'ecran inchange.
    """

    def _verifier(self, file_des_bloquants, issue="echec"):
        suivis = []
        bloquants = list(file_des_bloquants)

        def bloquant(*a, **k):
            return bloquants[0] if bloquants else None

        def suivre(ligne):
            suivis.append(ligne["name"])
            if issue == "echec" and bloquants and bloquants[0]["name"] == ligne["name"]:
                bloquants.pop(0)                      # le doute est leve : le suivant bloque
            return {"depot": ligne["name"], "statut": issue}

        with mock.patch.object(frappe, "only_for"), \
             mock.patch.object(depot, "bloquant", side_effect=bloquant), \
             mock.patch.object(emis, "suivre_depot", side_effect=suivre), \
             mock.patch.object(frappe.db, "commit"), \
             mock.patch.object(emis_journal, "rapatrier_certificats"), \
             mock.patch.object(emis_journal, "etat", return_value={"ok": True}):
            emis_journal.verifier("ACC-JV-TEST")
        return suivis

    def test_les_deux_doutes_sont_relus_d_un_seul_clic(self):
        suivis = self._verifier([_depot("incertain", "DEP-B"), _depot("incertain", "DEP-A")])
        self.assertEqual(suivis, ["DEP-B", "DEP-A"])

    def test_un_doute_qui_reste_n_est_pas_relu_en_boucle(self):
        suivis = self._verifier([_depot("incertain", "DEP-B"), _depot("incertain", "DEP-A")],
                                issue="incertain")
        self.assertEqual(suivis, ["DEP-B"])

    def test_le_nombre_de_passages_sur_le_portail_est_borne(self):
        suivis = self._verifier([_depot("incertain", "DEP-%d" % i) for i in range(6)])
        self.assertEqual(len(suivis), emis_journal.MAX_SUIVIS_PAR_CLIC)

    def test_un_depot_en_envoi_n_est_pas_interroge(self):
        self.assertEqual(self._verifier([_depot("en_envoi")]), [])

    def test_un_depot_en_analyse_est_relu_une_fois(self):
        suivis = self._verifier([_depot("en_analyse")], issue="en_analyse")
        self.assertEqual(suivis, ["DEP-TEST-1"])


class TestDepotAffiche(unittest.TestCase):
    """`emis_journal._depot_affiche` : le depot qui bloque passe avant le dernier."""

    def test_le_depot_qui_bloque_est_affiche(self):
        with mock.patch.object(depot, "bloquant", return_value=_depot("incertain", "DEP-A")), \
             mock.patch.object(depot, "dernier", return_value=_depot("echec", "DEP-B")):
            self.assertEqual(emis_journal._depot_affiche("ACC-JV-TEST")["name"], "DEP-A")

    def test_sinon_le_dernier(self):
        with mock.patch.object(depot, "bloquant", return_value=None), \
             mock.patch.object(depot, "dernier", return_value=_depot("echec", "DEP-B")):
            self.assertEqual(emis_journal._depot_affiche("ACC-JV-TEST")["name"], "DEP-B")

    def test_rien_si_la_piece_n_a_jamais_ete_soumise(self):
        with mock.patch.object(depot, "bloquant", return_value=None), \
             mock.patch.object(depot, "dernier", return_value=None):
            self.assertIsNone(emis_journal._depot_affiche("ACC-JV-TEST"))


class TestCoordonneesLuesSurLaFacture(unittest.TestCase):
    """`emis_journal.telephone_prefere` et `coordonnees_lues` : ce qu'on garde de la lecture.

    L'en-tete de LA TOLERIE MODERNE (FV26354) porte « Tél : +216 31 510 261 - Gsm : +216 56 661
    061 - E-mail : … » : TEJ veut UN numero, et c'est le portable.
    """

    ENTETE = [{"libelle": "Tél", "numero": "+216 31 510 261"},
              {"libelle": "Gsm", "numero": "+216 56 661 061"}]

    def test_le_portable_passe_avant_le_fixe(self):
        self.assertEqual(emis_journal.telephone_prefere(self.ENTETE), "+216 56 661 061")

    def test_sans_libelle_le_portable_se_reconnait_a_son_premier_chiffre(self):
        self.assertEqual(emis_journal.telephone_prefere(["71 234 567", "98 765 432"]),
                         "98 765 432")
        self.assertEqual(emis_journal.telephone_prefere(["0021671234567", "+21622333444"]),
                         "+21622333444")

    def test_a_defaut_de_portable_le_fixe(self):
        self.assertEqual(emis_journal.telephone_prefere(
            [{"libelle": "Tél", "numero": "71 234 567"}]), "71 234 567")

    def test_un_fax_n_est_jamais_retenu(self):
        self.assertEqual(emis_journal.telephone_prefere(
            [{"libelle": "Fax", "numero": "98 765 432"},
             {"libelle": "Tél", "numero": "71 234 567"}]), "71 234 567")
        self.assertEqual(emis_journal.telephone_prefere(
            [{"libelle": "Fax", "numero": "71 234 568"}]), "")

    def test_un_numero_incomplet_est_ecarte(self):
        self.assertEqual(emis_journal.telephone_prefere(["56 661", None, ""]), "")
        self.assertEqual(emis_journal.telephone_prefere(None), "")

    def test_la_lecture_de_l_entete(self):
        self.assertEqual(
            emis_journal.coordonnees_lues({"email": "E-mail : LaTolerie@Gmail.com",
                                           "telephones": self.ENTETE}),
            {"email": "latolerie@gmail.com", "telephone": "+216 56 661 061"})

    def test_notre_adresse_n_est_jamais_celle_du_fournisseur(self):
        """Une facture porte parfois les coordonnees du client : les declarer a TEJ sous le
        matricule du fournisseur serait faux."""
        lu = emis_journal.coordonnees_lues({"email": "Contact@Nous.tn", "telephones": []},
                                           nos_emails=["contact@nous.tn", None])
        self.assertEqual(lu, {"email": "", "telephone": ""})

    def test_une_reponse_inexploitable_ne_rend_rien(self):
        for lu in (None, {}, [], {"email": "pas une adresse", "telephones": "?"},
                   {"email": None, "telephones": None}):
            self.assertEqual(emis_journal.coordonnees_lues(lu),
                             {"email": "", "telephone": ""}, lu)
