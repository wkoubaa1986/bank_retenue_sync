"""Tests de l emission d un certificat de retenue vers TEJ — les fonctions pures.

Ce module declare au fisc et ne peut pas se defaire : un certificat soumis se lit chez le
fournisseur et chez l administration. Il etait pourtant le seul du dossier `tej` sans aucun test.

Le plus important tient en une phrase : `en_analyse` est une REUSSITE. Le job de creation rend
`succeeded` avec un numero de depot et sans reference, et le code qui deduisait le succes de la
seule presence d une reference concluait « non soumis » sur ce cas — qui est le cas nominal.
L ecran annonçait alors qu aucun certificat n avait ete cree alors que le depot existait deja chez
le fisc, et invitait au second clic qui declare en double.
"""
import unittest

from bank_retenue_sync.tej import depot


class TestLectureDeLaCreation(unittest.TestCase):
    """`depot.lire_creation` : ce que le job de creation a VRAIMENT produit."""

    def test_en_analyse_est_reconnu_et_porte_son_numero_de_depot(self):
        r = depot.lire_creation({"cert_create": {
            "statut": "en_analyse", "depot": {"numero": "IN260051"},
            "suivi": {"numero_chez_declarant": "FA-4471"}}})
        self.assertEqual(r["statut"], depot.EN_ANALYSE)
        self.assertEqual(r["depot_numero"], "IN260051")
        self.assertEqual(r["reference"], "")
        self.assertEqual(r["suivi"], {"numero_chez_declarant": "FA-4471"})

    def test_en_analyse_n_est_pas_un_echec_malgre_l_absence_de_reference(self):
        """La regression qui produisait les doubles declarations."""
        r = depot.lire_creation({"cert_create": {
            "statut": "en_analyse", "depot": {"numero": "IN260051"}}})
        self.assertFalse(r["reference"])
        self.assertNotEqual(r["statut"], None)
        self.assertEqual(r["statut"], depot.EN_ANALYSE)

    def test_genere_porte_la_reference(self):
        r = depot.lire_creation({"cert_create": {
            "statut": "genere", "submitted": True, "reference": "9f2c-aa11"}})
        self.assertEqual(r["statut"], depot.GENERE)
        self.assertEqual(r["reference"], "9f2c-aa11")
        self.assertIs(r["submitted"], True)

    def test_dry_run_est_rendu_tel_quel(self):
        r = depot.lire_creation({"cert_create": {"statut": "dry_run"}})
        self.assertEqual(r["statut"], depot.DRY_RUN)
        self.assertEqual(r["depot_numero"], "")

    def test_repli_sans_statut_une_reference_vaut_genere(self):
        """Le service d avant l ajout de `statut` ne doit pas rendre le module aveugle."""
        self.assertEqual(depot.lire_creation({"cert_create": {"reference": "x"}})["statut"],
                         depot.GENERE)

    def test_repli_sans_statut_un_depot_vaut_en_analyse(self):
        self.assertEqual(
            depot.lire_creation({"cert_create": {"depot": {"numero": "IN1"}}})["statut"],
            depot.EN_ANALYSE)

    def test_sans_rien_on_ne_conclut_pas(self):
        """Ni reference ni depot : l inconnu se dit, il ne se devine pas."""
        self.assertIsNone(depot.lire_creation({})["statut"])
        self.assertIsNone(depot.lire_creation({"cert_create": {}})["statut"])
        self.assertIsNone(depot.lire_creation(None)["statut"])

    def test_la_reference_a_la_racine_est_acceptee(self):
        self.assertEqual(depot.lire_creation({"reference": "racine"})["reference"], "racine")


class TestLectureDuStatut(unittest.TestCase):
    """`depot.lire_statut` : le retour du job de suivi, sous `cert_statut`."""

    def test_genere_rend_la_reference(self):
        r = depot.lire_statut({"cert_statut": {"statut": "genere", "reference": "abc"}})
        self.assertEqual(r["statut"], depot.GENERE)
        self.assertEqual(r["reference"], "abc")

    def test_toujours_en_analyse(self):
        r = depot.lire_statut({"cert_statut": {"statut": "en_analyse",
                                               "depot": {"numero": "IN260051"}}})
        self.assertEqual(r["statut"], depot.EN_ANALYSE)
        self.assertEqual(r["depot_numero"], "IN260051")
        self.assertEqual(r["reference"], "")

    def test_une_reference_sans_statut_vaut_genere(self):
        self.assertEqual(depot.lire_statut({"cert_statut": {"reference": "z"}})["statut"],
                         depot.GENERE)

    def test_reponse_vide(self):
        self.assertIsNone(depot.lire_statut({})["statut"])


class TestCorpsDeSuivi(unittest.TestCase):
    """`depot.corps_de_suivi` : ce qu on poste sur la route de statut.

    Le corps verbatim rendu par le service prime toujours : le reconstruire, c est risquer de
    suivre un autre depot que celui qui vient d etre cree.
    """

    #: Ce que le service rend vraiment, releve sur DEP-2026-00235 le 17/08/2026. C'est une
    #: ENVELOPPE `{endpoint, body}` : `CertSuivi` au contrat, et non le corps a poster.
    ENVELOPPE_REELLE = ('{\n "endpoint": "/jobs/tej/certificats-emis/statut",\n "body": {\n'
                        '  "numero_chez_declarant": "26FA01134_V2",\n'
                        '  "beneficiaire": "1802542W",\n'
                        '  "date_paiement": "2026-08-13",\n'
                        '  "numero_depot": "IN260052",\n'
                        '  "exercice": 2026\n }\n}')

    def test_l_enveloppe_du_service_est_deballee(self):
        """Le bug qui rendait tout depot eternellement « en analyse ».

        Postee telle quelle, l'enveloppe n'a pas de `numero_chez_declarant` au premier niveau :
        `interroger` la refusait sans appeler le service, et l'ecran annonçait « c'est normal ».
        """
        corps = depot.corps_de_suivi({"suivi": self.ENVELOPPE_REELLE,
                                      "numero_declarant": "26FA01134"})
        self.assertNotIn("endpoint", corps)
        self.assertNotIn("body", corps)
        self.assertEqual(corps["numero_chez_declarant"], "26FA01134_V2")
        self.assertEqual(corps["numero_depot"], "IN260052")

    def test_l_enveloppe_porte_le_numero_soumis_pas_celui_demande(self):
        """Le `_V2` ne vit que dans le corps du service : la ligne, elle, garde le numero demande."""
        corps = depot.corps_de_suivi({"suivi": self.ENVELOPPE_REELLE,
                                      "numero_declarant": "26FA01134"})
        self.assertEqual(corps["numero_chez_declarant"], "26FA01134_V2")

    def test_le_corps_verbatim_du_service_prime(self):
        ligne = {"suivi": '{"numero_chez_declarant": "FA-1", "numero_depot": "IN9"}',
                 "numero_declarant": "AUTRE", "numero_depot": "IN000"}
        self.assertEqual(depot.corps_de_suivi(ligne),
                         {"numero_chez_declarant": "FA-1", "numero_depot": "IN9"})

    def test_une_enveloppe_sans_numero_retombe_sur_la_reconstruction(self):
        """Un corps inexploitable ne doit pas etre poste : la ligne sait encore quoi dire."""
        ligne = {"suivi": '{"endpoint": "/x", "body": {"numero_depot": "IN9"}}',
                 "numero_declarant": "FA-4471"}
        self.assertEqual(depot.corps_de_suivi(ligne), {"numero_chez_declarant": "FA-4471"})

    def test_un_suivi_qui_n_est_pas_un_objet_ne_fait_rien_tomber(self):
        ligne = {"suivi": '["une", "liste"]', "numero_declarant": "FA-4471"}
        self.assertEqual(depot.corps_de_suivi(ligne)["numero_chez_declarant"], "FA-4471")

    def test_reconstruction_quand_le_service_n_a_rien_rendu(self):
        ligne = {"suivi": "", "numero_declarant": "FA-4471", "beneficiaire": "1234567A/M/000",
                 "date_paiement": "2026-07-31", "numero_depot": "IN260051", "exercice": 2026}
        corps = depot.corps_de_suivi(ligne)
        self.assertEqual(corps["numero_chez_declarant"], "FA-4471")
        self.assertEqual(corps["numero_depot"], "IN260051")
        self.assertEqual(corps["exercice"], 2026)

    def test_le_beneficiaire_part_sous_la_forme_que_le_portail_affiche(self):
        """Constate en prod le 05/09/2026 : avec « 1827548K/P/M/000 », le service repondait
        « la ligne rendue porte le beneficiaire '1827548K' : le filtre n'a pas ete applique »,
        et le depot IN260054 restait eternellement en analyse alors que le certificat existait."""
        ligne = {"suivi": "", "numero_declarant": "FA9260543",
                 "beneficiaire": "1827548K/P/M/000", "numero_depot": "IN260054"}
        self.assertEqual(depot.corps_de_suivi(ligne)["beneficiaire"], "1827548K")

    def test_un_beneficiaire_illisible_part_tel_quel(self):
        """Ne pas deviner : mieux vaut un refus explicite du service qu'un filtre vide."""
        ligne = {"suivi": "", "numero_declarant": "FA-1", "beneficiaire": "???"}
        self.assertEqual(depot.corps_de_suivi(ligne)["beneficiaire"], "???")

    def test_un_suivi_illisible_ne_fait_pas_tomber_le_cron(self):
        ligne = {"suivi": "{ceci n est pas du json", "numero_declarant": "FA-4471"}
        self.assertEqual(depot.corps_de_suivi(ligne)["numero_chez_declarant"], "FA-4471")

    def test_les_champs_vides_ne_sont_pas_envoyes(self):
        ligne = {"suivi": "", "numero_declarant": "FA-1", "beneficiaire": "",
                 "date_paiement": None, "numero_depot": "", "exercice": 0}
        self.assertEqual(depot.corps_de_suivi(ligne), {"numero_chez_declarant": "FA-1"})


class TestNombreDuPortail(unittest.TestCase):
    """`emis._nombre_tej` : le portail rend des CHAINES, avec une espace insecable."""

    def _n(self, v):
        from bank_retenue_sync.tej.emis import _nombre_tej
        return _nombre_tej(v)

    def test_espace_insecable_comme_separateur_de_milliers(self):
        self.assertEqual(self._n("1 099.203"), 1099.203)

    def test_espace_ordinaire(self):
        self.assertEqual(self._n("1 500,000"), 1500.0)

    def test_virgule_decimale(self):
        self.assertEqual(self._n("12,345"), 12.345)

    def test_illisible_rend_none_au_lieu_de_lever(self):
        for v in (None, "", "n/a", "—"):
            self.assertIsNone(self._n(v))


class TestMontantsCalculesParTej(unittest.TestCase):
    """`emis.montants_calcules` : ce que le portail a calcule, pour le confronter a la facture."""

    def _m(self, reponse):
        from bank_retenue_sync.tej.emis import montants_calcules
        return montants_calcules(reponse)

    def test_lecture_d_une_operation(self):
        r = self._m({"cert_create": {"operations": [{"computed": {
            "tauxRs": "1", "mantantTva": "190,000", "mantantTTC": "1 190,000",
            "mantantRs": "11,900", "mantantNet": "1 178,100"}}]}})
        self.assertEqual(r["retenue"], 11.9)
        self.assertEqual(r["ttc"], 1190.0)
        self.assertEqual(r["taux"], 1.0)

    def test_plusieurs_operations_les_retenues_se_somment(self):
        r = self._m({"cert_create": {"operations": [
            {"computed": {"mantantRs": "10,000"}}, {"computed": {"mantantRs": "5,500"}}]}})
        self.assertEqual(r["retenue"], 15.5)

    def test_plusieurs_operations_la_TVA_et_le_TTC_se_somment_aussi(self):
        """⚠️ Un certificat multi-taux porte une operation par taux. Lire la TVA et le TTC de la
        PREMIERE seulement affichait, en face de la retenue totale, une base qui ne la justifiait
        pas — et personne n'aurait pu dire d'ou venait l'ecart."""
        r = self._m({"cert_create": {"operations": [
            {"computed": {"tauxRs": "1", "mantantTva": "190,000", "mantantTTC": "1 190,000",
                          "mantantRs": "11,900", "mantantNet": "1 178,100"}},
            {"computed": {"tauxRs": "1", "mantantTva": "35,000", "mantantTTC": "535,000",
                          "mantantRs": "5,350", "mantantNet": "529,650"}}]}})
        self.assertEqual(r["tva"], 225.0)
        self.assertEqual(r["ttc"], 1725.0)
        self.assertEqual(r["retenue"], 17.25)
        self.assertEqual(r["net"], 1707.75)
        # Le taux de retenue est le meme partout : il se lit une fois, il ne se somme pas.
        self.assertEqual(r["taux"], 1.0)

    def test_un_montant_illisible_n_annule_pas_les_autres(self):
        r = self._m({"cert_create": {"operations": [
            {"computed": {"mantantTva": "190,000"}}, {"computed": {"mantantTva": "—"}}]}})
        self.assertEqual(r["tva"], 190.0)
        self.assertIsNone(r["ttc"])

    def test_aucune_operation_rend_un_dict_vide(self):
        self.assertEqual(self._m({"cert_create": {}}), {})
        self.assertEqual(self._m({}), {})


class TestTauxLuSurLeCompte(unittest.TestCase):
    """`regles.taux_tva_du_compte` : le taux vit dans le NOM du compte, pas dans un champ.

    ⚠️ LA VERSION PRECEDENTE CONCATENAIT TOUS LES CHIFFRES DU LIBELLE : « 4366 TVA 19% » rendait
    436619. Sur un plan comptable ou les comptes de TVA sont numerotes, deux comptes du meme taux
    paraissaient porter deux taux differents — et la facture etait refusee « taux non unique »
    alors qu'elle n'avait qu'un seul taux.
    """

    def _t(self, compte):
        from bank_retenue_sync.achat.regles import taux_tva_du_compte
        return taux_tva_du_compte(compte)

    def test_le_compte_reel_de_prod(self):
        self.assertEqual(self._t("TVA 19% - A&S"), 19)

    def test_le_numero_de_compte_ne_pollue_plus_le_taux(self):
        self.assertEqual(self._t("4366 TVA 19% - A&S"), 19)

    def test_les_espaces_et_la_casse_ne_changent_rien(self):
        self.assertEqual(self._t("tva 7 % - A&S"), 7)

    def test_un_compte_sans_tva_ne_rend_rien(self):
        self.assertIsNone(self._t("4366 Achats"))
        self.assertIsNone(self._t(""))
        self.assertIsNone(self._t(None))

    def test_la_retenue_a_la_source_n_est_pas_un_taux_de_tva(self):
        """Elle porte un pourcentage elle aussi : sans ancrage sur « TVA », on lisait 1 %."""
        self.assertIsNone(self._t("Retenue à la source 1% - A&S"))

    def test_un_compte_de_tva_se_reconnait_quelle_que_soit_la_casse(self):
        """⚠️ `tva_facturee` compare deja en minuscules : reconnaitre « TVA 19% » mais pas
        « tva 7 % » faisait diverger la somme de TVA et la ventilation qui la repartit."""
        from bank_retenue_sync.achat.regles import est_compte_tva
        for compte in ("TVA 19% - A&S", "tva 7 % - A&S", "Tva deductible"):
            self.assertTrue(est_compte_tva(compte), compte)
        for compte in ("4366 Achats", "Retenue à la source 1% - A&S", "", None,
                       # Il porte le mot et un pourcentage, mais c'est une retenue : lu comme une
                       # TVA a 25 %, il ferait naitre une base que la facture ne porte pas.
                       "Retenue à la source sur TVA 25% - A&S"):
            self.assertFalse(est_compte_tva(compte), compte)


class TestVentilationParTaux(unittest.TestCase):
    """`emis.ventiler` : le HT reparti par taux, une operation par taux.

    ⚠️ « UN SEUL TAUX OU RIEN » N'ETAIT PAS UNE REGLE DE TEJ. Le contrat du service
    (`TejCertCreateRequest.operations`, liste sans maximum, « un bloc par taux de TVA ») et le
    scraper, qui clique « + Opération » autant de fois qu'il reçoit d'operations, disent l'inverse.
    Refuser les factures a 19 % et 7 % laissait leur retenue sans certificat.
    """

    def _v(self, lignes, ht):
        from bank_retenue_sync.tej.emis import ventiler
        return ventiler(lignes, ht)

    def _tva(self, compte, montant):
        return {"account_head": compte, "tax_amount": montant, "add_deduct_tax": "Add"}

    def test_deux_taux_donnent_deux_operations_du_plus_fort_au_plus_faible(self):
        r = self._v([self._tva("TVA 19% - A&S", 190.0), self._tva("TVA 7% - A&S", 35.0)], 1500.0)
        self.assertEqual(r["manque"], "")
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 1000.0},
                                           {"taux_tva": 7, "montant_ht": 500.0}])

    def test_le_HT_de_chaque_taux_est_sa_TVA_DIVISEE_par_son_taux(self):
        """La regle, dite par l'utilisateur le 09/09/2026 : « TVA 7 % = 35, alors le HT pour 7 %
        est 35 / 0,07 ; meme logique pour 19 % — lorsqu'on envoie a TEJ, elle a besoin du HT par
        rapport a chaque TVA ». C'est bien ce que fait la ventilation, et ce test l'y attache."""
        lignes = [self._tva("TVA 19% - A&S", 190.0), self._tva("TVA 7% - A&S", 35.0)]
        operations = self._v(lignes, 1500.0)["operations"]
        # `round` au millime, comme la ventilation : 35 / 0,07 vaut 499,999999… en flottant.
        self.assertEqual({o["taux_tva"]: o["montant_ht"] for o in operations},
                         {19: round(190.0 / 0.19, 3), 7: round(35.0 / 0.07, 3)})
        self.assertEqual([o["montant_ht"] for o in operations], [1000.0, 500.0])

    def test_chaque_base_redonne_exactement_la_TVA_de_sa_ligne(self):
        """Le chemin inverse, celui que le portail refera : base × taux = la TVA de la facture."""
        lignes = [self._tva("TVA 19% - A&S", 190.0), self._tva("TVA 7% - A&S", 35.0)]
        rendu = {o["taux_tva"]: round(o["montant_ht"] * o["taux_tva"] / 100.0, 3)
                 for o in self._v(lignes, 1500.0)["operations"]}
        self.assertEqual(rendu, {19: 190.0, 7: 35.0})

    def test_la_base_se_reconstitue_depuis_la_tva_pas_au_prorata(self):
        """Un prorata du HT total se tromperait des que la facture porte une ligne exoneree."""
        r = self._v([self._tva("TVA 19% - A&S", 190.0)], 1000.0)
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 1000.0}])

    def test_deux_lignes_du_MEME_taux_ne_font_qu_une_operation(self):
        r = self._v([self._tva("TVA 19% - A&S", 100.0), self._tva("4366 TVA 19% - A&S", 90.0)],
                    1000.0)
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 1000.0}])

    def test_la_casse_du_compte_ne_fait_pas_disparaitre_un_taux(self):
        """⚠️ LE FILTRE EXIGEAIT « TVA » EN MAJUSCULES, LE LECTEUR DE TAUX NON. « tva 7 % » etait
        donc ecarte sans former de base : ses 500 DT de HT partaient declares a 0 %, sans aucun
        manque pour le dire — une sous-declaration silencieuse."""
        r = self._v([self._tva("TVA 19% - A&S", 190.0), self._tva("tva 7 % - A&S", 35.0)], 1500.0)
        self.assertEqual(r["manque"], "")
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 1000.0},
                                           {"taux_tva": 7, "montant_ht": 500.0}])

    def test_un_mono_taux_tout_en_minuscules_se_ventile(self):
        r = self._v([self._tva("tva 19% - a&s", 190.0)], 1000.0)
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 1000.0}])

    def test_une_ligne_de_TVA_NEGATIVE_corrige_celle_qui_la_precede(self):
        """⚠️ IGNORER LES LIGNES NEGATIVES, C'EST DECLARER LA TVA D'AVANT LA REPRISE. Une facture
        peut porter +190 puis −19 sur le meme taux : la TVA reelle vaut 171, donc 900 de HT. En ne
        gardant que la positive, la base rendait 1 000 face a un HT de 900 et la facture se faisait
        refuser — alors que le parcours mono-taux d'avant la ventilation envoyait bien 900 a 19 %."""
        r = self._v([self._tva("TVA 19% - A&S", 190.0), self._tva("TVA 19% - A&S", -19.0)], 900.0)
        self.assertEqual(r["manque"], "")
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 900.0}])

    def test_une_reprise_de_TVA_en_DEDUCT_corrige_la_ligne_qu_elle_vise(self):
        """⚠️ « DEDUCT » EST LA FAÇON NORMALE D'ECRIRE UNE REPRISE DANS ERPNEXT : le sens de la
        ligne EST son signe. Ecarter les « Deduct » des comptes de TVA revenait a declarer la TVA
        d'avant la reprise — 190 la ou la facture en porte 171, donc 1 000 de base face a 900 de
        HT, et un refus pour incoherence sur une facture que l'ancien parcours mono-taux envoyait
        tres bien a 900."""
        r = self._v([self._tva("TVA 19% - A&S", 190.0),
                     {"account_head": "TVA 19% - A&S", "tax_amount": 19.0,
                      "add_deduct_tax": "Deduct"}], 900.0)
        self.assertEqual(r["manque"], "")
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 900.0}])

    def test_une_reprise_en_DEDUCT_ne_touche_que_son_taux(self):
        r = self._v([self._tva("TVA 19% - A&S", 190.0),
                     {"account_head": "TVA 19% - A&S", "tax_amount": 19.0,
                      "add_deduct_tax": "Deduct"},
                     self._tva("TVA 7% - A&S", 35.0)], 1400.0)
        self.assertEqual(r["manque"], "")
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 900.0},
                                           {"taux_tva": 7, "montant_ht": 500.0}])

    def test_une_retenue_SUR_TVA_n_est_pas_de_la_TVA(self):
        """⚠️ Un compte « Retenue à la source sur TVA 25% » porte le mot ET un pourcentage. Lu
        comme une TVA a 25 % en deduction, il rendrait la TVA nette de ce taux negative et
        bloquerait une facture saine. C'est une retenue, elle a son propre chemin."""
        r = self._v([self._tva("TVA 19% - A&S", 190.0),
                     {"account_head": "Retenue à la source sur TVA 25% - A&S",
                      "tax_amount": 47.5, "add_deduct_tax": "Deduct"}], 1000.0)
        self.assertEqual(r["manque"], "")
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 1000.0}])

    def test_la_correction_ne_touche_que_le_taux_qu_elle_vise(self):
        r = self._v([self._tva("TVA 19% - A&S", 190.0), self._tva("TVA 19% - A&S", -19.0),
                     self._tva("TVA 7% - A&S", 35.0)], 1400.0)
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 900.0},
                                           {"taux_tva": 7, "montant_ht": 500.0}])

    def test_un_taux_dont_les_lignes_s_annulent_declare_son_HT_a_zero_pour_cent(self):
        """La piece porte bien de la TVA, elle n'en doit simplement plus rien : son HT se declare,
        il ne disparait pas."""
        r = self._v([self._tva("TVA 19% - A&S", 190.0), self._tva("TVA 19% - A&S", -190.0)],
                    1000.0)
        self.assertEqual(r["manque"], "")
        self.assertEqual(r["operations"], [{"taux_tva": 0, "montant_ht": 1000.0}])

    def test_une_TVA_nette_negative_est_dite_au_lieu_d_etre_declaree(self):
        """Une base negative n'existe pas sur un certificat : mieux vaut refuser et le nommer."""
        r = self._v([self._tva("TVA 19% - A&S", 100.0), self._tva("TVA 19% - A&S", -120.0)],
                    900.0)
        self.assertEqual(r["operations"], [])
        self.assertIn("négative", r["manque"])
        self.assertIn("19", r["manque"])

    def test_une_ligne_de_modele_restee_a_zero_ne_bloque_rien(self):
        """Un compte de TVA au libelle sans taux (« TVA suspendue »), mais sans montant, n'apprend
        rien : faire refuser la facture pour cette ligne-la serait un faux positif."""
        r = self._v([self._tva("TVA suspendue - A&S", 0.0),
                     self._tva("TVA 19% - A&S", 190.0)], 1000.0)
        self.assertEqual(r["manque"], "")
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 1000.0}])

    def test_le_HT_exonere_part_en_operation_a_zero_pour_cent(self):
        """Sans elle, TEJ calculerait sa retenue sur un TTC ampute de la part exoneree."""
        r = self._v([self._tva("TVA 19% - A&S", 190.0)], 1300.0)
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 1000.0},
                                           {"taux_tva": 0, "montant_ht": 300.0}])

    def test_un_reliquat_d_arrondi_est_absorbe_par_la_plus_grosse_base(self):
        """Un millime ne fait pas une part exoneree : la somme des bases retombe sur le HT.

        C'est le SEUL endroit ou la base d'un taux s'ecarte de « sa TVA divisee par son taux », et
        l'ecart y est borne a 0,05 DT. Sans cette absorption, un arrondi de quelques millimes
        ferait naitre une operation a 0 % de 4 centimes sur le certificat ; et sur une facture
        mono-taux, c'est elle qui garantit que le HT declare reste EXACTEMENT celui de la piece,
        comme avant la ventilation."""
        r = self._v([self._tva("TVA 19% - A&S", 190.0), self._tva("TVA 7% - A&S", 35.0)],
                    1500.04)
        self.assertEqual([o["taux_tva"] for o in r["operations"]], [19, 7])
        self.assertEqual(round(sum(o["montant_ht"] for o in r["operations"]), 3), 1500.04)
        self.assertEqual(r["operations"][0]["montant_ht"], 1000.04)

    def test_un_reliquat_negatif_d_arrondi_est_absorbe_aussi(self):
        r = self._v([self._tva("TVA 19% - A&S", 190.0)], 999.97)
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 999.97}])

    def test_une_tva_incoherente_avec_le_HT_ne_se_ventile_pas(self):
        """Le HT ne couvre pas les bases : declarer au hasard vaudrait moins qu'un refus."""
        r = self._v([self._tva("TVA 19% - A&S", 190.0)], 800.0)
        self.assertEqual(r["operations"], [])
        self.assertIn("TVA ne correspond pas au HT", r["manque"])

    def test_une_exoneration_EXPLICITE_declare_tout_le_HT_a_zero_pour_cent(self):
        """⚠️ NE PAS CONFONDRE « EXONERE » ET « ON N'EN SAIT RIEN ». Une facture portant une ligne
        « TVA 0% » sans montant s'emettait tres bien avant la ventilation — tout le HT a 0 %, un
        taux que le contrat du service accepte. La refuser pour « aucune ligne de TVA » aurait
        bloque une facture que rien n'empeche de declarer."""
        r = self._v([self._tva("TVA 0% - A&S", 0.0)], 1200.0)
        self.assertEqual(r["manque"], "")
        self.assertEqual(r["operations"], [{"taux_tva": 0, "montant_ht": 1200.0}])

    def test_une_exoneration_explicite_sur_un_HT_nul_est_dite(self):
        """Le service exige au moins une operation : un certificat vide ne s'envoie pas."""
        r = self._v([self._tva("TVA 0% - A&S", 0.0)], 0.0)
        self.assertEqual(r["operations"], [])
        self.assertIn("montant HT est nul", r["manque"])

    def test_sans_aucune_ligne_de_tva_rien_ne_se_ventile(self):
        r = self._v([{"account_head": "Retenue à la source - A&S", "tax_amount": 12.0,
                      "add_deduct_tax": "Deduct"}], 1200.0)
        self.assertEqual(r["operations"], [])
        self.assertIn("aucune ligne de TVA", r["manque"])

    def test_un_taux_illisible_est_dit_au_lieu_d_etre_devine(self):
        r = self._v([self._tva("TVA déductible - A&S", 190.0)], 1000.0)
        self.assertEqual(r["operations"], [])
        self.assertIn("TVA déductible - A&S", r["manque"])

    def test_un_taux_illisible_en_minuscules_est_dit_aussi(self):
        """La casse ne doit pas transformer un refus explicite en operation a 0 % muette."""
        r = self._v([self._tva("tva déductible - A&S", 190.0)], 1000.0)
        self.assertEqual(r["operations"], [])
        self.assertIn("tva déductible - A&S", r["manque"])

    def test_la_retenue_et_le_timbre_ne_sont_pas_de_la_tva(self):
        lignes = [self._tva("TVA 19% - A&S", 190.0),
                  self._tva("Timbre fiscal - A&S", 1.0),
                  {"account_head": "Retenue à la source 1% - A&S", "tax_amount": 11.9,
                   "add_deduct_tax": "Deduct"}]
        self.assertEqual(self._v(lignes, 1000.0)["operations"],
                         [{"taux_tva": 19, "montant_ht": 1000.0}])

    def test_la_ventilation_seule_est_accessible(self):
        from bank_retenue_sync.tej.emis import ventilation_tva
        self.assertEqual(ventilation_tva([self._tva("TVA 19% - A&S", 190.0)], 1000.0),
                         [{"taux_tva": 19, "montant_ht": 1000.0}])


class TestRemiseGlobale(unittest.TestCase):
    """⚠️ `tax_amount` EST LA TVA D'AVANT LA REMISE GLOBALE, `net_total` EST LE HT D'APRES.

    Quand la remise porte sur le total, ERPNext la repartit sur le net des articles, recalcule
    `net_total` et `tax_amount_after_discount_amount`, mais LAISSE `tax_amount` a sa valeur
    d'origine. Reconstituer la base sur `tax_amount` rendait 1 000 face a un HT de 900 : une
    facture parfaitement coherente se faisait refuser « la TVA ne correspond pas au HT », la ou
    l'ancien code declarait simplement 900 a 19 %.

    On part de la table des taxes telle que `contexte` la lit — c'est le seul moyen de verifier,
    sans site, que le bon montant arrive jusqu'a la ventilation.
    """

    def taxes(self, *lignes):
        """La table des taxes d'une facture : (compte, tax_amount, apres_remise, sens)."""
        import frappe

        return [frappe._dict(account_head=c, tax_amount=brut,
                             tax_amount_after_discount_amount=apres, add_deduct_tax=sens)
                for c, brut, apres, sens in lignes]

    def _ventiler(self, taxes, net_total):
        from bank_retenue_sync.tej.emis import taxes_lues, ventiler
        return ventiler(taxes_lues(taxes), net_total)

    def test_mono_taux_la_base_suit_le_HT_apres_remise(self):
        """1 000 HT ramenes a 900 : 171 de TVA apres remise, 190 avant."""
        r = self._ventiler(self.taxes(("TVA 19% - A&S", 190.0, 171.0, "Add")), 900.0)
        self.assertEqual(r["manque"], "")
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 900.0}])

    def test_multi_taux_chaque_base_suit_sa_TVA_apres_remise(self):
        """Sans cela, la repartition entre les taux serait fausse en silence."""
        r = self._ventiler(self.taxes(("TVA 19% - A&S", 190.0, 171.0, "Add"),
                                      ("TVA 7% - A&S", 35.0, 31.5, "Add")), 1350.0)
        self.assertEqual(r["manque"], "")
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 900.0},
                                           {"taux_tva": 7, "montant_ht": 450.0}])

    def test_sans_remise_les_deux_montants_sont_egaux_et_rien_ne_change(self):
        r = self._ventiler(self.taxes(("TVA 19% - A&S", 190.0, 190.0, "Add")), 1000.0)
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 1000.0}])

    def test_un_montant_apres_remise_absent_laisse_le_montant_brut_faire_foi(self):
        """Une ecriture de journal n'a pas de remise : la cle n'existe pas chez elle."""
        from bank_retenue_sync.tej.emis import ventiler
        r = ventiler([{"account_head": "TVA 19% - A&S", "tax_amount": 190.0,
                       "add_deduct_tax": "Add"}], 1000.0)
        self.assertEqual(r["operations"], [{"taux_tva": 19, "montant_ht": 1000.0}])

    def test_la_retenue_saisie_continue_de_se_lire_sur_le_montant_BRUT(self):
        """⚠️ LE CALCUL DE LA RETENUE NE BOUGE PAS. Il precede la ventilation et sert de reference
        au controle d'ecart apres repetition : le changer ici deplacerait le garde-fou lui-meme."""
        from bank_retenue_sync.achat import regles
        from bank_retenue_sync.tej.emis import taxes_lues

        lignes = taxes_lues(self.taxes(("TVA 19% - A&S", 190.0, 171.0, "Add"),
                                       ("Retenue à la source 1% - A&S", 11.9, 10.71, "Deduct")))
        self.assertEqual(regles.retenue_saisie(lignes), 11.9)
        self.assertEqual(regles.tva_facturee(lignes), 190.0)


class TestChargeUtile(unittest.TestCase):
    """`emis.charge_utile` : le corps envoye au service, une operation par taux.

    ⚠️ UNE PIECE MONO-TAUX DOIT PRODUIRE EXACTEMENT LE CORPS D'AVANT LA VENTILATION. Ce qui part
    au portail est declaratif et irreversible : le changement ne doit rien deplacer pour les
    factures qui passaient deja.
    """

    CTX = {"matricule": "1802542W", "date_paiement": "2026-08-13", "bill_no": "26FA01134",
           "exercice": 2026, "montant_ht": 1000.0, "taux_tva": 19,
           "operations": [{"taux_tva": 19, "montant_ht": 1000.0}]}

    def _c(self, ctx, date_paiement=None):
        from unittest import mock

        from bank_retenue_sync.tej import emis
        with mock.patch.object(emis, "type_operation", return_value="Honoraires"), \
             mock.patch.object(emis, "operation", return_value="soumis à l'IS au taux de 15%"):
            return emis.charge_utile(ctx, date_paiement)

    def test_une_operation_le_corps_est_celui_d_avant(self):
        self.assertEqual(self._c(self.CTX), {
            "beneficiaire": {"type_identifiant": "Matricule fiscal", "identifiant": "1802542W"},
            "date_paiement": "2026-08-13",
            "numero_chez_declarant": "26FA01134",
            "operations": [{"exercice": 2026, "type_operation": "Honoraires",
                            "operation": "soumis à l'IS au taux de 15%",
                            "prise_en_charge": False, "convention": False,
                            "montant_ht": 1000.0, "taux_tva": 19}]})

    def test_deux_taux_donnent_deux_operations_de_meme_nature(self):
        """Une facture ne se declare pas moitie en honoraires et moitie en marchandises : seuls
        le HT et le taux changent d'une operation a l'autre."""
        corps = self._c(dict(self.CTX, taux_tva=None,
                             operations=[{"taux_tva": 19, "montant_ht": 1000.0},
                                         {"taux_tva": 7, "montant_ht": 500.0}]))
        ops = corps["operations"]
        self.assertEqual(len(ops), 2)
        self.assertEqual([o["taux_tva"] for o in ops], [19, 7])
        self.assertEqual([o["montant_ht"] for o in ops], [1000.0, 500.0])
        for o in ops:
            self.assertEqual(o["exercice"], 2026)
            self.assertEqual(o["type_operation"], "Honoraires")
            self.assertEqual(o["operation"], "soumis à l'IS au taux de 15%")

    def test_ce_qui_part_a_TEJ_porte_le_HT_DE_CHAQUE_TAUX(self):
        """De la table des taxes jusqu'au corps envoye, sans rien deviner au passage.

        C'est ce dont le portail a besoin : un bloc par taux, chacun avec SON HT. Une facture a
        1 000 HT a 19 % et 500 a 7 % part donc en deux operations de 1 000 et 500 — et le portail,
        qui recalcule la TVA de chaque bloc, retrouve les 190 et 35 de la facture."""
        from bank_retenue_sync.tej.emis import taxes_lues, ventiler

        import frappe

        taxes = [frappe._dict(account_head=c, tax_amount=m,
                              tax_amount_after_discount_amount=m, add_deduct_tax="Add")
                 for c, m in (("TVA 19% - A&S", 190.0), ("TVA 7% - A&S", 35.0))]
        ventilation = ventiler(taxes_lues(taxes), 1500.0)
        corps = self._c(dict(self.CTX, taux_tva=None, montant_ht=1500.0,
                             operations=ventilation["operations"]))
        self.assertEqual([(o["montant_ht"], o["taux_tva"]) for o in corps["operations"]],
                         [(1000.0, 19), (500.0, 7)])
        self.assertEqual(sum(o["montant_ht"] for o in corps["operations"]), 1500.0)
        self.assertEqual([round(o["montant_ht"] * o["taux_tva"] / 100.0, 3)
                          for o in corps["operations"]], [190.0, 35.0])

    def test_le_taux_part_en_entier(self):
        """Le contrat du service veut un `int` : « 19.0 » ferait echouer la validation."""
        corps = self._c(dict(self.CTX, operations=[{"taux_tva": 19.0, "montant_ht": 1000.0}]))
        self.assertIsInstance(corps["operations"][0]["taux_tva"], int)

    def test_un_contexte_sans_ventilation_reste_emettable(self):
        """Repli sur `montant_ht`/`taux_tva` : un appelant d'avant le changement ne casse pas."""
        ctx = {k: v for k, v in self.CTX.items() if k != "operations"}
        self.assertEqual(self._c(ctx)["operations"][0]["montant_ht"], 1000.0)

    def test_la_date_declaree_prime_sur_celle_de_la_piece(self):
        self.assertEqual(self._c(self.CTX, "2026-09-01")["date_paiement"], "2026-09-01")


class TestCleIdempotence(unittest.TestCase):
    """`emis.cle_idempotence` : la repetition ne doit JAMAIS porter la cle de la soumission."""

    def _c(self, dry_run):
        from bank_retenue_sync.tej.emis import cle_idempotence
        return cle_idempotence({"facture": "ACC-PINV-2026-00093"}, dry_run)

    def test_la_repetition_part_sans_cle(self):
        self.assertIsNone(self._c(True))

    def test_la_soumission_porte_la_facture(self):
        self.assertEqual(self._c(False), "PINV-ACC-PINV-2026-00093")

    def test_les_deux_cles_different(self):
        """La panne du 13/08/2026 : cle commune -> le « soumettre » rendait le job du dry_run."""
        self.assertNotEqual(self._c(True), self._c(False))


class TestFraicheurDeLExport(unittest.TestCase):
    """`emis.est_aveugle` : le controle anti-doublon voit-il quelque chose ?

    ⚠️ LA QUESTION EST « QUAND L EXPORT A-T-IL ETE GENERE », PAS « QUE CONTIENT-IL ». L export du
    portail est toujours complet ; son angle mort est ce qui a ete emis DEPUIS sa generation.
    La version precedente comparait la date des lignes a celle de la facture : comme rien n avait
    ete emis depuis le 20/07/2026, elle alertait sur toute facture posterieure — donc toujours.
    """

    def _f(self):
        from bank_retenue_sync.tej.emis import est_aveugle
        return est_aveugle

    def test_un_export_regenere_a_l_instant_voit_tout(self):
        from datetime import datetime
        maintenant = datetime(2026, 8, 15, 14, 30)
        genere = datetime(2026, 8, 15, 14, 29, 50)
        self.assertFalse(self._f()(genere, maintenant))

    def test_un_export_vieux_de_deux_jours_a_un_angle_mort(self):
        from datetime import datetime
        self.assertTrue(self._f()(datetime(2026, 8, 13, 14, 11),
                                  datetime(2026, 8, 15, 14, 30)))

    def test_le_seuil_est_respecte(self):
        from datetime import datetime, timedelta
        maintenant = datetime(2026, 8, 15, 14, 30)
        self.assertFalse(self._f()(maintenant - timedelta(minutes=14), maintenant))
        self.assertTrue(self._f()(maintenant - timedelta(minutes=16), maintenant))

    def test_sans_date_on_avoue_l_ignorance(self):
        """Un garde-fou qui ne sait pas doit le dire, jamais rassurer."""
        from datetime import datetime
        self.assertTrue(self._f()(None, datetime(2026, 8, 15)))
        self.assertTrue(self._f()(datetime(2026, 8, 15), None))

    def test_une_emission_ancienne_ne_declenche_plus_rien(self):
        """Le faux positif du 15/08/2026 : derniere emission au 20/07, export frais."""
        from datetime import datetime
        genere = datetime(2026, 8, 15, 14, 25)
        self.assertFalse(self._f()(genere, datetime(2026, 8, 15, 14, 30)))


class TestRefusDuPortail(unittest.TestCase):
    """`emis.est_un_refus` : distinguer un refus de TEJ d une panne.

    ⚠️ LA DIFFERENCE DECIDE SI LA FACTURE RESTE BLOQUEE. Un refus signifie que TEJ a examine la
    saisie et l a rejetee : rien n est parti, la facture peut etre reprise. Toute autre erreur
    laisse le doute — le clic « Valider » a pu aboutir avant la panne — et la facture doit rester
    bloquee jusqu a verification sur le portail.
    """

    def _f(self):
        from bank_retenue_sync.tej.emis import est_un_refus
        return est_un_refus

    def test_le_refus_reel_du_15_08_2026(self):
        msg = ("job jb_7dc0ef967f6c481a failed : CertCreateError: Soumission refusee par TEJ : "
               "['Un certificat existe avec ce meme contenu']")
        self.assertTrue(self._f()(msg))

    def test_le_refus_accentue_est_reconnu_aussi(self):
        self.assertTrue(self._f()("CertCreateError: Soumission refusée par TEJ : ['doublon']"))

    def test_un_timeout_n_est_pas_un_refus(self):
        self.assertFalse(self._f()("job jb_x toujours 'running' apres 900s (etape : soumission)"))

    def test_une_coupure_reseau_n_est_pas_un_refus(self):
        self.assertFalse(self._f()("ConnectionError: Max retries exceeded"))

    def test_un_worker_tue_n_est_pas_un_refus(self):
        self.assertFalse(self._f()("job jb_x cancelled : sans detail"))

    def test_message_vide(self):
        self.assertFalse(self._f()(None))
        self.assertFalse(self._f()(""))


class TestCertificatManuel(unittest.TestCase):
    """⚠️ LA BARRIERE NE VOYAIT QUE SA PROPRE CONVENTION (`certificat_ras_*`). Au 26/08/2026,
    treize factures 2026 portent un certificat attache a la main, invisible pour elle ET pour
    l'export du portail (ere papier) : rien ne barrait une seconde declaration de la meme
    retenue."""

    def _f(self):
        from bank_retenue_sync.tej.emis import nom_de_certificat_manuel
        return nom_de_certificat_manuel

    def test_les_noms_reels_sont_reconnus(self):
        """Tels qu'ils sont en base — accents, tirets, ordre des mots variables."""
        for nom in ("Retenue à la source -JEGHAM INDUSTRIES - FA N° 2026-0012 du 05-02-2026.pdf",
                    "Retenue a la source Jgham industrie.pdf",
                    "retenue à la source 2503747.pdf",
                    "Fac N° 2403029-AQUA SERVICE-retenue à la source.pdf"):
            self.assertTrue(self._f()(nom), nom)

    def test_le_scan_de_la_facture_n_est_pas_un_certificat(self):
        for nom in ("Erectroquip.pdf", "Fac N°  FA-2026-0012-JEGHAM Industries.pdf",
                    "SOCIÉTÉ TRITECHace8dd.pdf"):
            self.assertFalse(self._f()(nom), nom)

    def test_seul_un_pdf_compte(self):
        """Meme doctrine que la piece justificative d'achat : un JPG ne se lit ni ne s'imprime
        pareil au controle."""
        self.assertFalse(self._f()("retenue à la source.jpg"))

    def test_le_vide_ne_prouve_rien(self):
        self.assertFalse(self._f()(None))
        self.assertFalse(self._f()(""))


class TestSuiviDesDepotsIncertains(unittest.TestCase):
    """`emis.suivre_depot` sur une ligne `incertain` : la route de statut peut conclure seule.

    Le cas fondateur est DEP-2026-00323 (prod, 26/08/2026) : la confirmation post-Valider du
    service a rendu une erreur alors que le certificat etait GENERE. La ligne est passee
    `incertain` — et le cron, qui ne relisait que `en_analyse`, laissait la facture « a
    verifier sur le portail » pour toujours. La route de statut, elle, est en lecture seule :
    la rappeler ne risque rien et rend la verite.
    """

    LIGNE = {"name": "DEP-TEST-1", "facture": "ACC-PINV-TEST", "statut": "incertain",
             "numero_depot": "", "numero_declarant": "2605094", "suivi": "",
             "verifications": 3}

    def _suivre(self, vu, ligne=None, certs=None):
        """`suivre_depot` sous mocks. `certs` : ce que l'export du portail porterait.

        L'export est TOUJOURS mocké, jamais lu : le repli du suivi (cf.
        `TestRepliSurLExportDesCertificatsEmis`) passe par lui, et un test qui parlerait au
        service TEJ ne serait plus un test.
        """
        from unittest import mock

        from bank_retenue_sync.tej import emis
        appels = {}
        with mock.patch.object(depot, "interroger", return_value=vu), \
             mock.patch.object(emis, "certificats_emis", return_value=list(certs or [])), \
             mock.patch.object(depot, "conclure",
                               side_effect=lambda *a, **k: appels.setdefault("conclure", (a, k))), \
             mock.patch.object(depot, "toucher",
                               side_effect=lambda *a, **k: appels.setdefault("toucher", (a, k))), \
             mock.patch.object(emis, "attacher_pdf",
                               side_effect=lambda *a, **k: appels.setdefault("pdf", (a, k)) or {}):
            resultat = emis.suivre_depot(dict(ligne or self.LIGNE))
        return resultat, appels

    def test_un_incertain_que_le_portail_dit_genere_est_conclu_et_son_pdf_attache(self):
        resultat, appels = self._suivre({"statut": depot.GENERE, "reference": "2f8fbad3-x",
                                         "depot_numero": "IN260099", "message": ""})
        self.assertEqual(resultat["statut"], depot.GENERE)
        a, k = appels["conclure"]
        self.assertEqual(a[1], depot.GENERE)
        self.assertEqual(a[2], "2f8fbad3-x")
        # Le numero de depot appris par le suivi est conserve : la conclusion prematuree en
        # `incertain` n'avait jamais pu l'enregistrer.
        self.assertEqual(k.get("numero"), "IN260099")
        self.assertIn("pdf", appels)

    def test_un_incertain_que_le_portail_dit_en_analyse_reprend_le_circuit_nominal(self):
        """Depot identifie PAR SON NUMERO : l'attribution est sure, la ligne reprend le circuit."""
        resultat, appels = self._suivre({"statut": depot.EN_ANALYSE, "reference": "",
                                         "depot_numero": "IN260099", "depot_source": "numero",
                                         "message": "patienter"})
        self.assertEqual(resultat["statut"], depot.EN_ANALYSE)
        a, k = appels["conclure"]
        self.assertEqual(a[1], depot.EN_ANALYSE)
        self.assertEqual(k.get("numero"), "IN260099")
        self.assertNotIn("toucher", appels)

    def test_un_incertain_ne_s_approprie_pas_un_depot_retrouve_par_la_seule_periode(self):
        """09/11/2026 : deux soumissions le meme soir, le suivi de la premiere (sans numero) avait adopte
        le depot de la seconde. Retrouve par la periode — ou par un service qui ne dit pas d'ou il vient —
        le depot n'est pas adopte : la ligne reste a verifier et le dit, l'export tranchera."""
        for source in ("periode", ""):
            resultat, appels = self._suivre({"statut": depot.EN_ANALYSE, "reference": "",
                                             "depot_numero": "IN260068", "depot_source": source,
                                             "message": "Depot IN260068 encore 'Envoye a l'analyse'"})
            self.assertEqual(resultat["statut"], depot.INCERTAIN, source)
            self.assertNotIn("conclure", appels, source)
            self.assertIn("toucher", appels, source)
            self.assertIn("IN260068", resultat["message"])
            self.assertIn("rien ne prouve", resultat["message"])

    def test_un_introuvable_avec_plusieurs_depots_laisse_la_ligne_incertaine_et_nomme_les_candidats(self):
        """« introuvable » n'existe pas comme statut de ligne (l'ecran refusait l'enregistrement, 09/11/2026) :
        la ligne reste incertaine, l'export est consulte, et les depots de la periode sont nommes."""
        resultat, appels = self._suivre({"statut": "introuvable", "reference": "", "depot_numero": "",
                                         "depot_source": "periode", "candidats": ["IN260068", "IN260067"],
                                         "message": "2 depots pour Novembre 2026"})
        self.assertEqual(resultat["statut"], depot.INCERTAIN)
        self.assertNotIn("conclure", appels)
        self.assertIn("toucher", appels)
        self.assertIn("IN260068, IN260067", resultat["message"])
        self.assertEqual(resultat["candidats"], ["IN260068", "IN260067"])

    def test_lire_statut_porte_la_source_du_depot_et_les_candidats(self):
        r = depot.lire_statut({"cert_statut": {"statut": "introuvable", "depot": None, "depot_source": "periode",
                                               "candidats": [{"numero": "IN260068"}, {"numero": "IN260067"}]}})
        self.assertEqual((r["depot_source"], r["candidats"], r["depot_numero"]), ("periode", ["IN260068", "IN260067"], ""))
        self.assertEqual(depot.lire_statut({"cert_statut": {"statut": "en_analyse", "depot": {"numero": "IN1"}}})["depot_source"], "")

    def test_un_en_analyse_toujours_en_analyse_est_seulement_touche(self):
        ligne = dict(self.LIGNE, statut="en_analyse")
        resultat, appels = self._suivre({"statut": depot.EN_ANALYSE, "reference": "",
                                         "depot_numero": "", "message": ""}, ligne)
        self.assertEqual(resultat["statut"], depot.EN_ANALYSE)
        self.assertIn("toucher", appels)
        self.assertNotIn("conclure", appels)

    def test_un_incertain_sans_reponse_exploitable_le_reste(self):
        """Ni la route de statut, ni l'export : le doute reste entier, et il se DIT."""
        resultat, appels = self._suivre({"statut": None, "reference": "",
                                         "depot_numero": "", "message": "portail muet"})
        self.assertIn("toucher", appels)
        self.assertNotIn("conclure", appels)
        # ⚠️ ET LA LIGNE NE SE DIT PLUS « EN ANALYSE ». Elle ne l'est pas : aucun depot n'a jamais
        # ete constate. L'ecran repondait « TEJ n'a pas encore analyse le depot — c'est normal »
        # sur une soumission dont on ne sait rien, ce qui est exactement l'inverse de la verite.
        self.assertEqual(resultat["statut"], depot.INCERTAIN)


class TestRepliSurLExportDesCertificatsEmis(unittest.TestCase):
    """`emis.suivre_depot` : quand la route de statut ne conclut pas, l'export du portail tranche.

    ⚠️ LE CAS DU TICKET #11 : la pastille rouge « TEJ : à vérifier sur le portail » restait rouge
    A VIE alors que le certificat existait bel et bien sur le portail. Le suivi n'avait qu'une
    source — la route de statut — et elle peut echouer pour de bonnes raisons : numero incremente
    par TEJ (`_V2`), date de paiement qui ne correspond a aucun depot, service qui repond a cote.
    Chaque passage se contentait alors d'un `toucher`, et rien ne pouvait plus conclure.

    L'export des certificats EMIS est la meme preuve que celle de la troisieme barriere
    anti-doublon, lue dans l'autre sens : le couple « numero chez le declarant + matricule », etat
    vivant. S'il porte le certificat, la declaration etait partie — on conclut `genere` et le PDF
    revient sur la piece.
    """

    #: L'enveloppe rendue par le service, avec le numero REELLEMENT soumis (`_V2`) : c'est celui
    #: que l'export affiche, et la ligne, elle, garde le numero demande.
    ENVELOPPE = ('{"endpoint": "/jobs/tej/certificats-emis/statut", "body": '
                 '{"numero_chez_declarant": "26FA01134_V2", "beneficiaire": "1802542W", '
                 '"date_paiement": "2026-08-13", "exercice": 2026}}')

    LIGNE = {"name": "DEP-TEST-11", "facture": "ACC-PINV-TEST", "piece_type": "Purchase Invoice",
             "statut": "incertain", "numero_depot": "", "numero_declarant": "26FA01134",
             "beneficiaire": "1802542W", "suivi": ENVELOPPE, "verifications": 7}

    def cert(self, **kw):
        """Une ligne d'export du portail, telle que `certificats_emis` la rend."""
        return dict({"numero": "26FA01134_V2", "beneficiaire": "1802542W", "etat": "VALIDÉE",
                     "reference": "2f8fbad3-cert", "beneficiaire_nom": "JEGHAM INDUSTRIES",
                     "retenue": 11.9, "cree": "13-08-2026", "date_paiement": "13-08-2026"}, **kw)

    def _suivre(self, vu, ligne=None, certs=None, export_leve=False):
        """`suivre_depot` sous mocks : la route de statut ET l'export sont simulés."""
        from unittest import mock

        from bank_retenue_sync.tej import emis
        appels = {}
        interroger = ({"side_effect": vu} if isinstance(vu, Exception) else {"return_value": vu})
        export = ({"side_effect": RuntimeError("service TEJ injoignable")} if export_leve
                  else {"return_value": list(certs or [])})
        with mock.patch.object(depot, "interroger", **interroger), \
             mock.patch.object(emis, "certificats_emis", **export), \
             mock.patch.object(emis.frappe, "clear_last_message", lambda: None), \
             mock.patch.object(depot, "conclure",
                               side_effect=lambda *a, **k: appels.setdefault("conclure", (a, k))), \
             mock.patch.object(depot, "toucher",
                               side_effect=lambda *a, **k: appels.setdefault("toucher", (a, k))), \
             mock.patch.object(emis, "attacher_pdf",
                               side_effect=lambda *a, **k: appels.setdefault("pdf", (a, k)) or {}):
            resultat = emis.suivre_depot(dict(ligne or self.LIGNE))
        return resultat, appels

    MUET = {"statut": None, "reference": "", "depot_numero": "", "message": "portail muet"}

    def test_le_portail_muet_et_le_certificat_dans_l_export_concluent_la_ligne(self):
        resultat, appels = self._suivre(self.MUET, certs=[self.cert()])
        self.assertEqual(resultat["statut"], depot.GENERE)
        self.assertEqual(resultat["reference"], "2f8fbad3-cert")
        self.assertEqual(resultat["source"], "export")
        a, k = appels["conclure"]
        self.assertEqual(a[1], depot.GENERE)
        self.assertEqual(a[2], "2f8fbad3-cert")
        self.assertIn("export", a[3], "la ligne doit dire D'OÙ vient la conclusion")
        self.assertNotIn("toucher", appels)

    def test_le_pdf_revient_sur_la_facture(self):
        """C'est lui qui fait passer la pastille de liste à « Certificat TEJ ✓ » : le PDF attaché
        EST la mémoire du certificat, et la seule chose qui prime sur toute ligne de dépôt."""
        _, appels = self._suivre(self.MUET, certs=[self.cert()])
        self.assertEqual(appels["pdf"][0],
                         ("ACC-PINV-TEST", "2f8fbad3-cert", "Purchase Invoice"))

    def test_un_suivi_qui_LEVE_n_empeche_pas_l_export_de_conclure(self):
        """Le service injoignable sur la route de statut ne dit rien du certificat lui-même."""
        resultat, appels = self._suivre(RuntimeError("job jb_x cancelled"),
                                       certs=[self.cert()])
        self.assertEqual(resultat["statut"], depot.GENERE)
        self.assertIn("conclure", appels)
        self.assertNotIn("toucher", appels)

    def test_le_certificat_se_retrouve_aussi_sur_le_numero_DEMANDE(self):
        """Sans corps verbatim, la ligne ne connaît que le numéro demandé — et c'est souvent
        celui que le portail a gardé."""
        ligne = dict(self.LIGNE, suivi="")
        resultat, _ = self._suivre(self.MUET, ligne=ligne,
                                   certs=[self.cert(numero="26FA01134")])
        self.assertEqual(resultat["statut"], depot.GENERE)

    def test_le_certificat_part_sur_la_piece_du_depot(self):
        """Une retenue prélevée en caisse est portée par une ÉCRITURE : y poser le certificat sur
        une facture d'achat qui n'existe pas laisserait l'écriture sans justificatif."""
        ligne = dict(self.LIGNE, piece_type="Journal Entry", facture="ACC-JV-2026-00698")
        _, appels = self._suivre(self.MUET, ligne=ligne, certs=[self.cert()])
        self.assertEqual(appels["pdf"][0][2], "Journal Entry")

    def test_un_export_sans_correspondance_ne_conclut_rien(self):
        resultat, appels = self._suivre(self.MUET, certs=[self.cert(numero="AUTRE-FACTURE")])
        self.assertIn("toucher", appels)
        self.assertNotIn("conclure", appels)
        self.assertEqual(resultat["statut"], depot.INCERTAIN)

    def test_un_autre_matricule_au_meme_numero_ne_conclut_rien(self):
        """« 108 » ou « 30/2026 » sont des numéros de facture : deux fournisseurs en émettent
        chaque année. Le couple fait la clé, jamais le numéro seul."""
        _, appels = self._suivre(self.MUET, certs=[self.cert(beneficiaire="1234567A")])
        self.assertNotIn("conclure", appels)

    def test_un_certificat_ANNULE_ne_conclut_rien(self):
        """Un annulé ne prouve aucune déclaration vivante — c'est justement pour cela qu'on
        l'annule."""
        _, appels = self._suivre(self.MUET, certs=[self.cert(etat="ANNULE")])
        self.assertNotIn("conclure", appels)

    def test_un_certificat_sans_reference_ne_conclut_rien(self):
        """Sans référence, ni PDF ni preuve : la ligne reste incertaine plutôt que faussement
        conclue."""
        _, appels = self._suivre(self.MUET, certs=[self.cert(reference="")])
        self.assertNotIn("conclure", appels)

    def test_le_message_de_la_ligne_dit_que_l_export_a_ete_consulte(self):
        """C'est ce message que la fiche affiche. « portail muet » tout seul ne disait pas que le
        certificat avait aussi été cherché dans l'export, ni sur quelle clé — et l'utilisateur qui
        voit le certificat sur le portail ne pouvait pas comprendre pourquoi rien ne bougeait."""
        _, appels = self._suivre(self.MUET, certs=[])
        message = appels["toucher"][0][1]
        self.assertIn("portail muet", message)
        self.assertIn("export des certificats émis", message)
        self.assertIn("matricule", message)

    def test_un_en_analyse_ne_recoit_pas_ce_message(self):
        """Il n'y a aucun doute sur lui : le dépôt existe, TEJ l'analyse."""
        ligne = dict(self.LIGNE, statut="en_analyse")
        _, appels = self._suivre({"statut": depot.EN_ANALYSE, "reference": "", "depot_numero": "",
                                  "message": "patienter"}, ligne=ligne)
        self.assertEqual(appels["toucher"][0][1], "patienter")

    def test_un_export_injoignable_ne_fait_pas_tomber_le_suivi(self):
        """⚠️ LE SUIVI DES `en_analyse` NE DOIT PAS DÉPENDRE DE L'EXPORT. Une lecture qui échoue
        laisse la ligne incertaine et le cron continue ; lever ici arrêterait le passage entier."""
        resultat, appels = self._suivre(self.MUET, export_leve=True)
        self.assertEqual(resultat["statut"], depot.INCERTAIN)
        self.assertIn("toucher", appels)
        self.assertNotIn("conclure", appels)

    def test_un_en_analyse_n_est_JAMAIS_conclu_par_l_export(self):
        """Il est dans son état nominal : TEJ analyse. Le conclure sur une ligne d'export
        remplacerait un fait par une déduction — et le numéro de dépôt existe, lui."""
        ligne = dict(self.LIGNE, statut="en_analyse")
        resultat, appels = self._suivre({"statut": depot.EN_ANALYSE, "reference": "",
                                         "depot_numero": "IN260052", "message": "patienter"},
                                        ligne=ligne, certs=[self.cert()])
        self.assertEqual(resultat["statut"], depot.EN_ANALYSE)
        self.assertIn("toucher", appels)
        self.assertNotIn("conclure", appels)

    def test_l_export_ne_se_lit_qu_une_fois_par_passage(self):
        """⚠️ UNE LECTURE PAR PASSAGE, PAS UNE PAR DÉPÔT. Le cron examine jusqu'à quarante lignes
        et l'export est un classeur servi par un service à worker unique."""
        from unittest import mock

        from bank_retenue_sync.tej import emis
        with mock.patch.object(emis, "certificats_emis", return_value=[]) as lecture:
            lire = emis.export_du_passage()
            self.assertEqual(lire(), [])
            self.assertEqual(lire(), [])
        self.assertEqual(lecture.call_count, 1)

    def test_l_export_n_est_pas_lu_du_tout_sans_ligne_incertaine(self):
        """Un passage qui ne suit que des `en_analyse` ne doit rien demander au service."""
        from unittest import mock

        from bank_retenue_sync.tej import emis
        with mock.patch.object(emis, "certificats_emis", return_value=[]) as lecture:
            emis.export_du_passage()
        self.assertEqual(lecture.call_count, 0)

    def test_le_repli_ne_rafraichit_JAMAIS_l_export(self):
        """Régénérer l'export pilote une session sur le portail : c'est le prix d'une soumission
        réelle, pas celui d'un suivi qui tourne cinq fois par jour."""
        from unittest import mock

        from bank_retenue_sync.tej import emis
        with mock.patch.object(emis, "certificats_emis", return_value=[]) as lecture:
            emis.export_du_passage()()
        self.assertEqual(lecture.call_args.kwargs.get("rafraichir", False), False)
        self.assertEqual(lecture.call_args.args, ())


class TestCertificatDuPortailPourUnDepot(unittest.TestCase):
    """`emis.certificat_du_portail` : la clé du rapprochement, sans base ni réseau."""

    def _c(self, ligne, certs):
        from bank_retenue_sync.tej.emis import certificat_du_portail
        return certificat_du_portail(ligne, certs)

    def cert(self, numero, mat="1802542W", etat="VALIDÉE", reference="ref-1"):
        return {"numero": numero, "beneficiaire": mat, "etat": etat, "reference": reference}

    def test_le_numero_SOUMIS_du_corps_verbatim_prime(self):
        """`26FA01134` annulé puis resoumis en `26FA01134_V2` : l'export porte le second."""
        ligne = {"suivi": '{"numero_chez_declarant": "26FA01134_V2"}',
                 "numero_declarant": "26FA01134", "beneficiaire": "1802542W"}
        self.assertEqual(self._c(ligne, [self.cert("26FA01134_V2")])["numero"], "26FA01134_V2")

    def test_sans_matricule_on_ne_rapproche_rien(self):
        """Le numéro seul n'identifie pas un certificat : on préfère ne pas conclure."""
        ligne = {"suivi": "", "numero_declarant": "26FA01134", "beneficiaire": ""}
        self.assertIsNone(self._c(ligne, [self.cert("26FA01134")]))

    def test_le_matricule_long_de_la_fiche_rejoint_celui_du_portail(self):
        """« 1827548K/P/M/000 » côté ERPNext, « 1827548K » côté portail : la normalisation est la
        seule clé exacte du flux."""
        ligne = {"suivi": "", "numero_declarant": "FA9260543",
                 "beneficiaire": "1827548K/P/M/000"}
        self.assertIsNotNone(self._c(ligne, [self.cert("FA9260543", mat="1827548K")]))

    def test_un_export_vide_ne_rend_rien(self):
        ligne = {"suivi": "", "numero_declarant": "FA-1", "beneficiaire": "1802542W"}
        self.assertIsNone(self._c(ligne, []))
        self.assertIsNone(self._c(ligne, None))


class TestDateDeLaLigneDeDepot(unittest.TestCase):
    """`emis.contexte_reserve` : la ligne porte la date DÉCLARÉE, pas celle de comptabilisation.

    ⚠️ LA RÉSERVATION GARDAIT `posting_date`. Le dialogue demande pourtant la date que portera le
    certificat, et c'est elle qui part au portail (`charge_utile`) : le corps de suivi reconstruit
    (`depot.corps_de_suivi`) partait donc avec une date que TEJ n'associe à aucun dépôt, et la
    ligne restait « à vérifier sur le portail » sans que rien ne puisse la conclure.
    """

    CTX = {"facture": "ACC-PINV-2026-00093", "date_paiement": "2026-08-01", "bill_no": "26FA01134"}

    def _r(self, date_paiement=None):
        from bank_retenue_sync.tej.emis import contexte_reserve
        return contexte_reserve(self.CTX, date_paiement)

    def test_la_date_declaree_est_celle_de_la_ligne(self):
        self.assertEqual(self._r("2026-08-13")["date_paiement"], "2026-08-13")

    def test_sans_date_declaree_celle_de_la_piece_reste(self):
        self.assertEqual(self._r()["date_paiement"], "2026-08-01")

    def test_le_contexte_d_origine_n_est_pas_modifie(self):
        """Le même contexte sert ensuite à la charge utile et à l'écran : le muter en place ferait
        diverger silencieusement ce qui est affiché de ce qui est envoyé."""
        self._r("2026-08-13")
        self.assertEqual(self.CTX["date_paiement"], "2026-08-01")

    def test_le_reste_du_contexte_voyage_intact(self):
        self.assertEqual(self._r("2026-08-13")["bill_no"], "26FA01134")


class TestArretAvantValider(unittest.TestCase):
    """`emis.arret_avant_valider` : ou le robot s'est arrete, quand c'est AVANT « Valider ».

    Le cas fondateur est ACC-JV-2026-01182 (prod, 11/12/2026) : deux jobs en echec a l'etape
    « beneficiaire », 30 %, classes « a verifier sur le portail ». Rien n'avait pu partir : TEJ
    n'enregistre une declaration qu'au clic sur « Valider », annonce a 95 %.
    """

    def _a(self, job):
        from bank_retenue_sync.tej.emis import arret_avant_valider
        return arret_avant_valider(job)

    def test_un_echec_a_l_etape_du_beneficiaire_n_a_rien_soumis(self):
        self.assertEqual(self._a({"status": "failed",
                                  "progress": {"step": "beneficiaire", "pct": 30}}),
                         "beneficiaire")

    def test_un_echec_pendant_les_operations_n_a_rien_soumis(self):
        self.assertEqual(self._a({"status": "failed",
                                  "progress": {"step": "operation 2/2", "pct": 80}}),
                         "operation 2/2")

    def test_un_echec_a_l_etape_de_soumission_laisse_le_doute(self):
        """95 % s'annonce JUSTE AVANT le clic : a partir de la, il a pu aboutir."""
        self.assertEqual(self._a({"status": "failed",
                                  "progress": {"step": "soumission", "pct": 95}}), "")
        self.assertEqual(self._a({"status": "failed",
                                  "progress": {"step": "confirmation", "pct": 97}}), "")

    def test_le_mot_soumission_suffit_meme_sous_95(self):
        self.assertEqual(self._a({"status": "failed",
                                  "progress": {"step": "Soumission du depot", "pct": 90}}), "")

    def test_un_job_qui_n_a_pas_echoue_ne_prouve_rien(self):
        for statut in ("running", "queued", "succeeded", "", None):
            self.assertEqual(self._a({"status": statut,
                                      "progress": {"step": "beneficiaire", "pct": 30}}), "")

    def test_sans_progression_on_ne_conclut_pas(self):
        self.assertEqual(self._a({"status": "failed"}), "")
        self.assertEqual(self._a({"status": "failed", "progress": {"step": "", "pct": 30}}), "")
        self.assertEqual(self._a({"status": "failed",
                                  "progress": {"step": "beneficiaire", "pct": None}}), "")
        self.assertEqual(self._a({"status": "failed",
                                  "progress": {"step": "beneficiaire", "pct": "?"}}), "")
        self.assertEqual(self._a(None), "")
        self.assertEqual(self._a({}), "")


class TestMotifNonSoumis(unittest.TestCase):
    """`emis.motif_non_soumis` : la preuve que rien n'est parti, en clair."""

    JOB = {"status": "failed", "progress": {"step": "beneficiaire", "pct": 30}}

    def _m(self, erreur, job=None):
        from bank_retenue_sync.tej.emis import motif_non_soumis
        return motif_non_soumis(erreur, job)

    def test_le_service_le_dit_lui_meme(self):
        motif = self._m("job jb_1 failed : CertCreateError: Rien n'a ete soumis a TEJ : le "
                        "beneficiaire 1486928W est declare pour la premiere fois")
        self.assertTrue(motif.startswith("CertCreateError: Rien n'a ete soumis a TEJ"))

    def test_l_ancien_message_du_service_est_explique(self):
        """« non resolu par TEJ » accusait le matricule ; le portail l'avait reconnu et
        attendait un e-mail et un telephone."""
        motif = self._m("CertCreateError: Beneficiaire '1486928W' non resolu par TEJ "
                        "(Continuer reste desactive)", self.JOB)
        self.assertIn("« beneficiaire »", motif)
        self.assertIn("e-mail", motif)
        self.assertIn("téléphone", motif)

    def test_un_autre_arret_avant_valider_porte_l_erreur_du_service(self):
        motif = self._m("TimeoutError: wizard introuvable",
                        {"status": "failed", "progress": {"step": "ouverture du wizard",
                                                          "pct": 20}})
        self.assertIn("« ouverture du wizard »", motif)
        self.assertIn("wizard introuvable", motif)

    def test_sans_preuve_pas_de_motif(self):
        self.assertEqual(self._m("TimeoutError: confirmation illisible",
                                 {"status": "failed",
                                  "progress": {"step": "soumission", "pct": 95}}), "")
        self.assertEqual(self._m("ConnectionError: service injoignable"), "")
        self.assertEqual(self._m(None, None), "")


class TestBeneficiaireNouveau(unittest.TestCase):
    """`emis.beneficiaire_nouveau` et `coordonnees_manquantes` : ce que TEJ exige la premiere fois."""

    CERTS = [{"beneficiaire": "1802542W", "numero": "26FA01134", "etat": "VALIDÉE"},
             {"beneficiaire": "0974450N", "numero": "108", "etat": "ANNULÉE"}]

    def test_un_matricule_absent_de_l_export_est_nouveau(self):
        from bank_retenue_sync.tej.emis import beneficiaire_nouveau
        self.assertTrue(beneficiaire_nouveau("1486928W", self.CERTS))
        self.assertTrue(beneficiaire_nouveau("1486928W", []))

    def test_un_matricule_deja_declare_ne_l_est_pas_meme_annule(self):
        """Le portail connait le beneficiaire des qu'un certificat a existe, quel que soit son
        etat : il ne redemandera pas ses coordonnees."""
        from bank_retenue_sync.tej.emis import beneficiaire_nouveau
        self.assertFalse(beneficiaire_nouveau("1802542W", self.CERTS))
        self.assertFalse(beneficiaire_nouveau("974450 / N / A / C / 000", self.CERTS))

    def test_sans_matricule_lisible_on_ne_dit_pas_nouveau(self):
        from bank_retenue_sync.tej.emis import beneficiaire_nouveau
        self.assertFalse(beneficiaire_nouveau("", self.CERTS))
        self.assertFalse(beneficiaire_nouveau(None, self.CERTS))

    def test_les_deux_coordonnees_manquent(self):
        from bank_retenue_sync.tej.emis import coordonnees_manquantes
        texte = coordonnees_manquantes({"fournisseur_nom": "LA TOLERIE MODERNE"})
        self.assertIn("LA TOLERIE MODERNE", texte)
        self.assertIn("e-mail", texte)
        self.assertIn("téléphone", texte)

    def test_une_seule_coordonnee_manque(self):
        from bank_retenue_sync.tej.emis import coordonnees_manquantes
        texte = coordonnees_manquantes({"email": "compta@tolerie.tn", "telephone": "  "})
        self.assertNotIn("e-mail", texte)
        self.assertIn("téléphone", texte)

    def test_rien_ne_manque(self):
        from bank_retenue_sync.tej.emis import coordonnees_manquantes
        self.assertEqual(coordonnees_manquantes({"email": "a@b.tn", "telephone": "71234567"}), "")


class TestCoordonneesDansLaChargeUtile(unittest.TestCase):
    """`emis.charge_utile` : l'e-mail et le telephone ne partent que si on les a."""

    CTX = TestChargeUtile.CTX

    def _c(self, ctx):
        from unittest import mock

        from bank_retenue_sync.tej import emis
        with mock.patch.object(emis, "type_operation", return_value="Honoraires"), \
             mock.patch.object(emis, "operation", return_value="soumis à l'IS au taux de 15%"):
            return emis.charge_utile(ctx)

    def test_sans_coordonnees_le_beneficiaire_est_celui_d_avant(self):
        for ctx in (self.CTX, dict(self.CTX, email="", telephone=None),
                    dict(self.CTX, email="   ")):
            self.assertEqual(self._c(ctx)["beneficiaire"],
                             {"type_identifiant": "Matricule fiscal", "identifiant": "1802542W"})

    def test_les_coordonnees_connues_partent_nettoyees(self):
        ben = self._c(dict(self.CTX, email=" compta@tolerie.tn ",
                           telephone="71 234 567"))["beneficiaire"]
        self.assertEqual(ben["email"], "compta@tolerie.tn")
        self.assertEqual(ben["telephone"], "71 234 567")
        self.assertEqual(ben["identifiant"], "1802542W")


class TestClassementDUnEchec(unittest.TestCase):
    """`emis.classer_echec` et `conclure_resultat` : ce que devient la ligne reservee.

    Trois issues, et la prudence en dernier recours : on ne libere la piece que sur une PREUVE.
    """

    def _classer(self, erreur, job=None):
        from unittest import mock

        import frappe

        from bank_retenue_sync.tej import emis
        poses = []
        with mock.patch.object(depot, "marquer", side_effect=lambda *a: poses.append(a)), \
             mock.patch.object(emis, "lire_job", return_value=job or {}), \
             mock.patch.object(frappe.db, "get_value", return_value="jb_test"):
            statut = emis.classer_echec("DEP-TEST-1", erreur)
        return statut, poses

    def test_un_refus_du_portail_reste_un_refus(self):
        statut, poses = self._classer("Soumission refusee par TEJ : montant incoherent")
        self.assertEqual(statut, depot.REFUSE)
        self.assertEqual(poses[0][1], depot.REFUSE)

    def test_un_arret_avant_valider_libere_la_piece(self):
        statut, poses = self._classer(
            "job jb_1 failed : CertCreateError: Beneficiaire '1486928W' non resolu par TEJ",
            {"status": "failed", "progress": {"step": "beneficiaire", "pct": 30}})
        self.assertEqual(statut, depot.ECHEC)
        self.assertEqual(poses[0][1], depot.ECHEC)
        self.assertTrue(poses[0][2].startswith("rien n'a été soumis à TEJ"))

    def test_le_message_du_service_suffit_sans_job_lisible(self):
        statut, _ = self._classer("CertCreateError: Rien n'a ete soumis a TEJ (arret a l'etape "
                                  "« en-tete », avant « Valider ») : champ introuvable")
        self.assertEqual(statut, depot.ECHEC)

    def test_tout_le_reste_garde_le_doute(self):
        """Le clic a pu aboutir avant la panne : la piece reste bloquee."""
        for erreur, job in (
                ("TimeoutError: confirmation illisible",
                 {"status": "failed", "progress": {"step": "soumission", "pct": 95}}),
                ("ConnectionError: service injoignable", {}),
                ("job jb_2 failed : worker tue", {"status": "failed"})):
            statut, poses = self._classer(erreur, job)
            self.assertEqual(statut, depot.INCERTAIN, erreur)
            self.assertIn("vérifier sur le portail", poses[0][2])

    def test_sans_ligne_reservee_rien_ne_se_pose(self):
        from bank_retenue_sync.tej import emis
        self.assertEqual(emis.classer_echec(None, "peu importe"), "")

    def _conclure(self, res):
        from unittest import mock

        from bank_retenue_sync.tej import emis
        poses = []
        with mock.patch.object(depot, "marquer", side_effect=lambda *a: poses.append(a)):
            emis.conclure_resultat("DEP-TEST-1", res)
        return poses

    def test_une_soumission_reussie_en_analyse_n_est_jamais_touchee(self):
        """⚠️ LE CAS NOMINAL. « depot en analyse » est ce que rend une declaration PARTIE dont
        TEJ n'a pas fini l'analyse : la marquer « rien n'a ete soumis » rendrait la piece
        reemettable alors que le depot existe chez le fisc."""
        for res in ({"statut": "depot en analyse", "depot": {"numero": "IN260076"}},
                    {"statut": "soumis", "reference": "9f2c-aa11"},
                    {"statut": "repetition"}, {}, None):
            self.assertEqual(self._conclure(res), [], res)

    def test_une_barriere_locale_libere_la_reservation(self):
        for statut in ("impossible", "deja emis", "deja chez tej", "a verifier"):
            poses = self._conclure({"statut": statut})
            self.assertEqual(poses[0][1], depot.ECHEC, statut)

    def test_les_manques_se_lisent_sur_la_ligne(self):
        poses = self._conclure({"statut": "impossible",
                                "manques": ["le portail exige son e-mail et son téléphone"]})
        self.assertIn("exige son e-mail", poses[0][2])

    def test_une_reponse_inexploitable_garde_le_doute(self):
        self.assertEqual(self._conclure({"statut": "incertain"})[0][1], depot.INCERTAIN)

    def test_sans_ligne_reservee_rien_ne_se_pose_non_plus(self):
        from unittest import mock

        from bank_retenue_sync.tej import emis
        with mock.patch.object(depot, "marquer") as marquer:
            emis.conclure_resultat(None, {"statut": "impossible"})
        marquer.assert_not_called()


class TestDouteQuiNEnEtaitPasUn(unittest.TestCase):
    """`emis.suivre_depot` : un `incertain` dont le job s'est arrete avant « Valider ».

    DEP-2026-02304 et DEP-2026-02312 (ACC-JV-2026-01182) : le portail ne porte rien, l'export
    non plus, et le job de creation dit « beneficiaire, 30 % ». Le suivi les sort du doute.
    """

    LIGNE = {"name": "DEP-TEST-2", "facture": "ACC-JV-TEST", "piece_type": "Journal Entry",
             "statut": "incertain", "job_creation": "jb_test"}

    def _suivre(self, rendu, job):
        from unittest import mock

        from bank_retenue_sync.tej import emis
        poses = []
        with mock.patch.object(emis, "_suivre_depot", return_value=rendu), \
             mock.patch.object(emis, "lire_job", return_value=job) as lire, \
             mock.patch.object(depot, "marquer", side_effect=lambda *a: poses.append(a)):
            res = emis.suivre_depot(dict(self.LIGNE))
        return res, poses, lire

    def test_le_job_arrete_au_beneficiaire_conclut_rien_n_a_ete_soumis(self):
        res, poses, _ = self._suivre(
            {"depot": "DEP-TEST-2", "statut": "incertain"},
            {"status": "failed", "progress": {"step": "beneficiaire", "pct": 30},
             "error": "CertCreateError: Beneficiaire '1486928W' non resolu par TEJ"})
        self.assertEqual(res["statut"], depot.ECHEC)
        self.assertEqual(poses[0][:2], ("DEP-TEST-2", depot.ECHEC))
        self.assertIn("avant « Valider »", poses[0][2])

    def test_un_certificat_retrouve_passe_avant_la_lecture_du_job(self):
        """Le portail et l'export sont interroges D'ABORD : un certificat cree a la main
        entre-temps conclut `genere`, et le job n'est meme pas relu."""
        res, poses, lire = self._suivre(
            {"depot": "DEP-TEST-2", "statut": "genere", "reference": "9f2c-aa11"},
            {"status": "failed", "progress": {"step": "beneficiaire", "pct": 30}})
        self.assertEqual(res["statut"], depot.GENERE)
        self.assertEqual(poses, [])
        lire.assert_not_called()

    def test_un_job_arrive_a_la_soumission_garde_le_doute(self):
        res, poses, _ = self._suivre(
            {"depot": "DEP-TEST-2", "statut": "incertain"},
            {"status": "failed", "progress": {"step": "soumission", "pct": 95},
             "error": "TimeoutError"})
        self.assertEqual(res["statut"], depot.INCERTAIN)
        self.assertEqual(poses, [])

    def test_un_job_illisible_garde_le_doute(self):
        res, poses, _ = self._suivre({"depot": "DEP-TEST-2", "statut": "incertain"}, {})
        self.assertEqual(res["statut"], depot.INCERTAIN)
        self.assertEqual(poses, [])

    def test_un_suivi_en_erreur_n_empeche_pas_de_lire_la_preuve(self):
        """12/12/2026 : la route de statut a rendu « 5 certificats portent ce numero » (filtre du
        portail non applique). Le suivi etait « erreur », la piece restait bloquee, alors que le
        job de creation prouvait toujours l'arret avant « Valider »."""
        res, poses, _ = self._suivre(
            {"depot": "DEP-TEST-2", "statut": "erreur",
             "erreur": "job jb_x failed : CertCreateError: Numero 'FV26354' ambigu"},
            {"status": "failed", "progress": {"step": "beneficiaire", "pct": 30},
             "error": "CertCreateError: Beneficiaire '1486928W' non resolu par TEJ"})
        self.assertEqual(res["statut"], depot.ECHEC)
        self.assertEqual(poses[0][:2], ("DEP-TEST-2", depot.ECHEC))

    def test_un_suivi_en_erreur_sans_preuve_reste_une_erreur(self):
        rendu = {"depot": "DEP-TEST-2", "statut": "erreur", "erreur": "service injoignable"}
        res, poses, _ = self._suivre(
            rendu, {"status": "failed", "progress": {"step": "soumission", "pct": 95}})
        self.assertEqual(res, rendu)
        self.assertEqual(poses, [])

    def test_un_suivi_en_erreur_d_un_depot_en_analyse_ne_relit_pas_le_job(self):
        """Un depot `en_analyse` est PARTI : son job n'a rien a prouver, et une panne du suivi
        ne doit jamais le faire passer pour « rien n'a ete soumis »."""
        from unittest import mock

        from bank_retenue_sync.tej import emis
        rendu = {"depot": "DEP-TEST-2", "statut": "erreur", "erreur": "service injoignable"}
        with mock.patch.object(emis, "_suivre_depot", return_value=rendu), \
             mock.patch.object(emis, "lire_job") as lire, \
             mock.patch.object(depot, "marquer") as marquer:
            res = emis.suivre_depot(dict(self.LIGNE, statut="en_analyse"))
        self.assertEqual(res, rendu)
        lire.assert_not_called()
        marquer.assert_not_called()


class TestCoordonneesExigeesAvantLeRobot(unittest.TestCase):
    """`emis.coordonnees_exigees` : dire au clic ce que TEJ refusera, sans session sur le portail."""

    CTX = {"matricule": "1486928W", "fournisseur_nom": "LA TOLERIE MODERNE"}
    CERTS = [{"beneficiaire": "1802542W", "etat": "VALIDÉE"}]

    def _e(self, ctx, certs=None, panne=False):
        from unittest import mock

        from bank_retenue_sync.tej import emis

        def lire(*a, **k):
            if panne:
                raise RuntimeError("service injoignable")
            return list(self.CERTS if certs is None else certs)

        with mock.patch.object(emis, "certificats_emis", side_effect=lire) as export:
            return emis.coordonnees_exigees(ctx), export

    def test_un_nouveau_beneficiaire_sans_coordonnees_est_arrete(self):
        manque, _ = self._e(self.CTX)
        self.assertIn("LA TOLERIE MODERNE", manque)
        self.assertIn("e-mail", manque)

    def test_un_beneficiaire_deja_declare_passe_sans_coordonnees(self):
        manque, _ = self._e(dict(self.CTX, matricule="1802542W"))
        self.assertEqual(manque, "")

    def test_avec_ses_coordonnees_l_export_n_est_meme_pas_lu(self):
        manque, export = self._e(dict(self.CTX, email="compta@tolerie.tn", telephone="71234567"))
        self.assertEqual(manque, "")
        export.assert_not_called()

    def test_l_export_n_est_jamais_regenere_ici(self):
        """Regenerer ouvre une session sur le portail : c'est le travail de la tache de fond."""
        _, export = self._e(self.CTX)
        export.assert_called_once_with()

    def test_un_service_injoignable_ne_bloque_pas(self):
        """Le controle qui fait foi reste celui d'`emettre`, sur l'export frais."""
        manque, _ = self._e(self.CTX, panne=True)
        self.assertEqual(manque, "")


class TestDepotsRecentsASuivre(unittest.TestCase):
    """`depot.recents_a_suivre` : qui la tache de fond de cinq minutes relit, et a quelle cadence."""

    MAINTENANT = "2026-12-12 10:00:00"

    def _recents(self, lignes):
        import datetime
        from unittest import mock

        import frappe

        def dt(v):
            return datetime.datetime.strptime(v, "%Y-%m-%d %H:%M:%S") if v else None

        rendu = [dict(l, soumis_le=dt(l["soumis_le"]),
                      derniere_verification=dt(l.get("derniere_verification"))) for l in lignes]
        with mock.patch.object(frappe.utils, "now_datetime", return_value=dt(self.MAINTENANT)), \
             mock.patch.object(frappe, "get_all", return_value=rendu):
            return [l["name"] for l in depot.recents_a_suivre()]

    def test_un_depot_jeune_est_relu_toutes_les_cinq_minutes(self):
        self.assertEqual(self._recents([
            {"name": "A", "statut": "en_analyse", "soumis_le": "2026-12-12 09:50:00",
             "derniere_verification": "2026-12-12 09:55:00"},
            {"name": "B", "statut": "en_analyse", "soumis_le": "2026-12-12 09:50:00",
             "derniere_verification": "2026-12-12 09:58:00"},
            {"name": "C", "statut": "en_analyse", "soumis_le": "2026-12-12 09:58:00",
             "derniere_verification": None}]), ["A", "C"])

    def test_passe_la_demi_heure_la_cadence_tombe_au_quart_d_heure(self):
        """Chaque lecture ouvre une session sur le portail, sur le worker que la banque partage."""
        self.assertEqual(self._recents([
            {"name": "A", "statut": "en_analyse", "soumis_le": "2026-12-12 09:00:00",
             "derniere_verification": "2026-12-12 09:55:00"},
            {"name": "B", "statut": "en_analyse", "soumis_le": "2026-12-12 09:00:00",
             "derniere_verification": "2026-12-12 09:45:00"}]), ["B"])

    def test_un_doute_n_est_relu_de_pres_qu_une_demi_heure(self):
        self.assertEqual(self._recents([
            {"name": "A", "statut": "incertain", "soumis_le": "2026-12-12 09:40:00",
             "derniere_verification": None},
            {"name": "B", "statut": "incertain", "soumis_le": "2026-12-12 09:10:00",
             "derniere_verification": None}]), ["A"])
