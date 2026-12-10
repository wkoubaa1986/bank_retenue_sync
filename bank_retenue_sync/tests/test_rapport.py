"""Tests du rapport mensuel du partenaire — les fonctions pures.

⚠️ CE QUI EST TESTE ICI, C'EST QU'AUCUN CHIFFRE NE PEUT VENIR DU MODELE. Le rapport part chez le
partenaire : il porte l'echeancier qu'on lui reclame. Le rendu doit donc etre reproductible au
millime, et le garde-fou doit rejeter toute phrase citant un montant absent des donnees.

Le jeu de donnees est celui de juin 2026, celui du rapport de reference.
"""
import unittest
from unittest.mock import patch

from bank_retenue_sync.partenaire import rapport


def donnees_juin():
    """Juin 2026, tel que l'ecran le calcule. Aucun appel : c'est une fixture."""
    return {
        "mois": "2026-06",
        "libelle": "Juin 2026",
        "nom_du_mois": "Juin",
        "mois_suivant": "Juillet 2026",
        "periode": {"debut": "2026-06-01", "fin": "2026-06-30"},
        "client": "ECONOMIQ AQUA SOLUTIONS",
        "enregistre": True,
        "valide": True,
        # Les vrais chiffres de cette commande : une part réglée par une pièce de dette, donc
        # jamais encaissée.
        "commandes": [{"sales_order": "SAL-ORD-2026-01980", "date": "2026-06-04",
                       "statut": "Actif", "total": 9183.720, "encaisse": 5723.811,
                       "non_paye": 3070.459, "restant": 3459.909,
                       "reglements": [{"payment_entry": "ACC-PAY-2026-05503",
                                       "montant": 3070.459, "mode": "Dette non payée",
                                       "paye": False, "date": "2026-08-10"},
                                      {"payment_entry": "ACC-PAY-2026-05502", "montant": 1270.0,
                                       "mode": "Espèces", "paye": True, "date": "2026-08-10"}]}],
        "totaux_commandes": {"nombre": 1, "total": 9183.720, "encaisse": 5723.811,
                             "non_paye": 3070.459, "restant": 3459.909},
        "commandes_en_dette": [{"sales_order": "SAL-ORD-2026-01980", "total": 9183.720,
                                "non_paye": 3070.459,
                                "reglements": [{"payment_entry": "ACC-PAY-2026-05503",
                                                "mode": "Dette non payée", "paye": False}]}],
        "total_commandes": 9183.720,
        "tiers": 3061.240,
        "echeancier_brut": [
            {"date": "2026-06-30", "montant": 3061.240, "note": "M (fin du mois)"},
            {"date": "2026-07-31", "montant": 3061.240, "note": "M+1"},
            {"date": "2026-08-31", "montant": 3061.240, "note": "M+2"}],
        "bilan": {"aqua": {"ventes": 678.0, "achats": 479.8, "benefice": 198.2},
                  "partenaire": {"ventes": 352.0, "achats": 293.25, "benefice": 58.75}},
        # Le DocType nomme ce champ `libelle` — c'est ce que `historique.lire` rend.
        "charges_libres": [{"libelle": "Salaire Fatma", "montant": 250.0}],
        "total_charges": 250.0,
        "solde_net": 139.45,
        "ajustement": 389.45,
        "journal_entry": None,
        "echeancier_corrige": [
            {"date": "2026-06-30", "montant": 2671.790, "deduit": 389.45,
             "note": "M (fin du mois) — partiellement absorbée"},
            {"date": "2026-07-31", "montant": 3061.240, "deduit": 0.0, "note": "M+1"},
            {"date": "2026-08-31", "montant": 3061.240, "deduit": 0.0, "note": "M+2"}],
        "report": 0.0,
        "paiements": [],
        "total_paiements": 0.0,
        "echeances_couvertes": [],
        "total_couvert": 0.0,
        "avance": 0.0,
        "consolide": [
            {"date": "2026-06-30", "montant": 4169.252, "paye": 1470.294, "reste": 2698.958,
             "statut": "partiel",
             "detail": "2026-04 M+2 : +292.086  |  2026-05 M+1 : +1205.376"},
            {"date": "2026-07-31", "montant": 4266.616, "paye": None, "reste": 4266.616,
             "statut": "non_payé", "detail": "2026-05 M+2 : +1205.376"}],
    }


class TestMontant(unittest.TestCase):
    """`rapport.montant` : le SEUL endroit ou un nombre devient du texte."""

    def test_le_format_du_rapport(self):
        self.assertEqual(rapport.montant(9183.72), "9 183,720")

    def test_trois_decimales_toujours(self):
        self.assertEqual(rapport.montant(250), "250,000")
        self.assertEqual(rapport.montant(0), "0,000")

    def test_millions_groupes_par_trois(self):
        self.assertEqual(rapport.montant(1234567.891), "1 234 567,891")

    def test_negatif(self):
        self.assertEqual(rapport.montant(-221.515), "-221,515")

    def test_none_vaut_zero(self):
        self.assertEqual(rapport.montant(None), "0,000")

    def test_l_arrondi_est_au_millime(self):
        self.assertEqual(rapport.montant(3061.2400001), "3 061,240")


class TestFranciser(unittest.TestCase):
    """`rapport.franciser` : le detail du consolide est juste, il n'est pas lisible."""

    def test_les_montants_du_detail_sont_reformates(self):
        self.assertEqual(rapport.franciser("2026-05 M+1 : +1205.376"),
                         "2026-05 M+1 : +1 205,376")

    def test_les_dates_ne_sont_pas_touchees(self):
        self.assertIn("2026-04-30", rapport.franciser("2026-04-30 : 97.865"))

    def test_l_abreviation_ajust_survit(self):
        """« ajust. 2026-05 » a un point, mais pas entre deux chiffres."""
        self.assertEqual(rapport.franciser("[ajust. 2026-05 = 191.120]"),
                         "[ajust. 2026-05 = 191,120]")

    def test_plusieurs_montants_dans_la_meme_phrase(self):
        self.assertEqual(rapport.franciser("1205.376 − 191.120 = +1014.256"),
                         "1 205,376 − 191,120 = +1 014,256")

    def test_un_montant_deja_groupe_mais_au_point(self):
        """Ce que le modèle écrit : « 3 021.000 TND ». Découper sur « 021.000 » donnait « 3 21,000 »."""
        self.assertEqual(rapport.franciser("3 021.000 TND"), "3 021,000 TND")

    def test_le_point_decimal_du_modele_devient_une_virgule(self):
        self.assertEqual(rapport.franciser("un ajustement de 894.000 TND"),
                         "un ajustement de 894,000 TND")

    def test_une_reference_de_piece_n_est_pas_touchee(self):
        self.assertEqual(rapport.franciser("ACC-PAY-2026-05502 du 2026-08-10"),
                         "ACC-PAY-2026-05502 du 2026-08-10")

    def test_une_annee_seule_n_est_pas_un_montant(self):
        self.assertEqual(rapport.franciser("les échéances d’Août 2026"),
                         "les échéances d’Août 2026")


class TestLibellesDeMois(unittest.TestCase):
    """Le mois dans un titre, et son élision. Le rapport est un document, pas un écran."""

    def test_la_majuscule_du_titre(self):
        self.assertEqual(rapport.maj("juillet 2026"), "Juillet 2026")

    def test_le_reste_de_la_chaine_est_intact(self):
        self.assertEqual(rapport.maj("mai 2026"), "Mai 2026")

    def test_l_elision_devant_une_voyelle(self):
        self.assertEqual(rapport.de("Août 2026"), "d’Août 2026")

    def test_pas_d_elision_devant_une_consonne(self):
        self.assertEqual(rapport.de("Juillet 2026"), "de Juillet 2026")


class TestNombresLus(unittest.TestCase):
    """`rapport.nombres` : ce qu'une phrase AFFIRME, quel qu'en soit le format."""

    def test_le_format_du_rapport_est_reconnu(self):
        self.assertIn(9183.72, rapport.nombres("un total de 9 183,720 TND"))

    def test_le_point_decimal_aussi(self):
        self.assertIn(389.45, rapport.nombres("absorption de 389.450"))

    def test_un_texte_sans_chiffre_ne_dit_rien(self):
        self.assertEqual(rapport.nombres("aucune échéance couverte"), set())

    def test_l_espace_fine_insecable_du_modele_est_comprise(self):
        """Le modèle groupe les milliers avec U+202F : « 3 021,000 » est UN montant, pas deux."""
        self.assertEqual(rapport.nombres("3 021,000 TND"), {3021.0})
        self.assertEqual(rapport.nombres("3 021,000 TND"), {3021.0})

    def test_une_date_n_est_pas_un_montant(self):
        self.assertEqual(rapport.nombres("échéance du 2026-07-31"), set())

    def test_une_reference_de_piece_n_est_pas_un_montant(self):
        self.assertEqual(rapport.nombres("ACC-PAY-2026-05502 du 2026-08-10"), set())

    def test_une_note_d_echeance_n_est_pas_un_montant(self):
        self.assertEqual(rapport.nombres("l’échéance M+1 puis M+2"), set())

    def test_une_annee_seule_n_est_pas_un_montant(self):
        self.assertEqual(rapport.nombres("les échéances d’Août 2026"), set())

    def test_une_reference_bancaire_collee_n_est_pas_un_montant(self):
        """« TT2621295QTD », « Aramex N: 51330111766 » : des références, pas des dinars."""
        self.assertEqual(rapport.nombres("TT2621295QTD"), set())
        self.assertEqual(rapport.nombres("Aramex N: 51330111766 Virement recu N: FT26209ZZCTH"),
                         set())

    def test_un_montant_reste_lu_a_cote_d_une_reference(self):
        self.assertEqual(rapport.nombres("TT2621295QTD pour 3 000,000 TND"), {3000.0})

    def test_un_petit_entier_reste_un_montant_a_justifier(self):
        """⚠️ La faille du 17/08/2026 : « 21 » passait comme jour du mois."""
        self.assertEqual(rapport.nombres("un reste de 21,000 TND"), {21.0})


class TestGardeFouDeLaProse(unittest.TestCase):
    """`rapport.prose_sure` : une phrase qui cite un nombre inexistant est rejetee.

    ⚠️ C'EST LA SEULE CHOSE QUI EMPECHE UN CHIFFRE INVENTE DE PARTIR CHEZ LE PARTENAIRE. Le
    modele ne calcule rien ; s'il calcule quand meme, sa phrase ne doit pas survivre.
    """

    def setUp(self):
        self.d = donnees_juin()
        self.autorises = rapport.valeurs_autorisees(self.d)
        self.secours = rapport.prose_deterministe(self.d)

    def test_une_phrase_juste_est_gardee(self):
        propose = {"absorption": "Les 389,450 TND du bilan ont réduit l’échéance de juin."}
        sure = rapport.prose_sure(propose, self.secours, self.autorises)
        self.assertEqual(sure["absorption"], propose["absorption"])

    def test_un_montant_invente_fait_rejeter_la_phrase(self):
        propose = {"absorption": "Un ajustement de 1 234,567 TND a été absorbé."}
        sure = rapport.prose_sure(propose, self.secours, self.autorises)
        self.assertEqual(sure["absorption"], self.secours["absorption"])

    def test_le_rejet_est_champ_par_champ(self):
        """Une projection fantaisiste ne doit pas emporter une absorption correcte."""
        propose = {"absorption": "Les 389,450 TND ont été absorbés.",
                   "projection": "couvrira les 5 000,000 TND de juillet"}
        sure = rapport.prose_sure(propose, self.secours, self.autorises)
        self.assertEqual(sure["absorption"], "Les 389,450 TND ont été absorbés.")
        self.assertEqual(sure["projection"], self.secours["projection"])

    def test_la_prose_du_modele_est_remise_au_format_du_rapport(self):
        """Le modèle écrit « 389.450 TND » ; le rapport écrit « 389,450 TND ». Un seul format."""
        propose = {"absorption": "Un ajustement de 389.450 TND a été absorbé."}
        sure = rapport.prose_sure(propose, self.secours, self.autorises)
        self.assertEqual(sure["absorption"], "Un ajustement de 389,450 TND a été absorbé.")

    def test_une_phrase_sans_chiffre_passe_toujours(self):
        propose = {"echeances_couvertes": "Aucun règlement n’est parvenu ce mois-ci."}
        sure = rapport.prose_sure(propose, self.secours, self.autorises)
        self.assertEqual(sure["echeances_couvertes"], propose["echeances_couvertes"])

    def test_une_annee_n_est_pas_un_montant_invente(self):
        propose = {"projection": "sera imputée sur les échéances de juillet 2026"}
        sure = rapport.prose_sure(propose, self.secours, self.autorises)
        self.assertEqual(sure["projection"], propose["projection"])

    def test_les_puces_de_lecture_sont_filtrees_une_par_une(self):
        propose = {"lecture": ["Une seule commande sur le mois.",
                               "Un chiffre d’affaires de 99 999,000 TND."]}
        sure = rapport.prose_sure(propose, self.secours, self.autorises)
        self.assertEqual(sure["lecture"], ["Une seule commande sur le mois."])

    def test_le_prefixe_recopie_par_le_modele_est_retire(self):
        """Le cas réel du 17/08/2026 : le montant apparaissait deux fois, dont une au point."""
        propose = {"projection": "Avance Reportée : 0.000 TND — aucune avance disponible "
                                 "à mobiliser sur Août 2026."}
        sure = rapport.prose_sure(propose, self.secours, self.autorises)
        self.assertEqual(sure["projection"],
                         "aucune avance disponible à mobiliser sur Août 2026.")

    def test_une_projection_normale_n_est_pas_amputee(self):
        propose = {"projection": "sera imputée sur la première échéance de juillet"}
        sure = rapport.prose_sure(propose, self.secours, self.autorises)
        self.assertEqual(sure["projection"], propose["projection"])

    def test_le_rejet_est_signale_par_prose_sure_elle_meme(self):
        propose = {"absorption": "Un ajustement de 1 234,567 TND a été absorbé.",
                   "projection": "sera imputée sur juillet"}
        sure = rapport.prose_sure(propose, self.secours, self.autorises)
        self.assertEqual(sure["_rejetes"], ["absorption"])

    def test_un_simple_reformatage_n_est_pas_un_rejet(self):
        """« 389.450 » devient « 389,450 » : la phrase est gardée, pas rejetée."""
        propose = {"absorption": "Un ajustement de 389.450 TND a été absorbé."}
        sure = rapport.prose_sure(propose, self.secours, self.autorises)
        self.assertEqual(sure["_rejetes"], [])
        self.assertIn("389,450", sure["absorption"])

    def test_le_nettoyage_ne_vide_jamais_la_phrase(self):
        self.assertEqual(rapport.sans_prefixe_avance("Avance Reportée : 0,000 TND"),
                         "Avance Reportée : 0,000 TND")

    def test_un_modele_muet_laisse_la_prose_deterministe(self):
        sure = rapport.prose_sure({}, self.secours, self.autorises)
        self.assertEqual(sure["absorption"], self.secours["absorption"])


class TestRendu(unittest.TestCase):
    """`rapport.rendre` : le format demandé, au millime, sans base ni reseau."""

    def setUp(self):
        self.d = donnees_juin()
        self.texte = rapport.rendre(self.d)

    def test_le_titre_porte_le_mois(self):
        self.assertTrue(self.texte.startswith("# Rapport Financier Mensuel — Juin 2026"))

    def test_les_six_sections_sont_la_dans_l_ordre(self):
        positions = [self.texte.find("## %d." % n) for n in range(1, 7)]
        self.assertNotIn(-1, positions)
        self.assertEqual(positions, sorted(positions))

    def test_la_commande_porte_l_encaisse_le_non_paye_et_le_restant(self):
        """⚠️ Le total seul cachait 3 070,459 TND jamais encaissés."""
        self.assertIn("| SAL-ORD-2026-01980 | 2026-06-04 | Actif | 9 183,720 | 5 723,811 "
                      "| 3 070,459 | 3 459,909 |", self.texte)

    def test_la_ligne_de_total_ferme_le_tableau(self):
        self.assertIn("| **1 commande(s)** |  |  | **9 183,720** | **5 723,811** | **3 070,459** "
                      "| **3 459,909** |", self.texte)

    def test_la_dette_non_payee_est_expliquee_et_pas_seulement_chiffree(self):
        """« Non payé » n'est pas « en retard » : aucune pièce ne constate d'encaissement."""
        self.assertIn("*Dette non payée* : 1 commande(s) sur 1 sont réglées par une pièce qui ne "
                      "constate aucun encaissement", self.texte)
        self.assertIn("3 070,459 TND au total.", self.texte)

    def test_chaque_commande_en_dette_est_nommee_avec_son_mode(self):
        self.assertIn("- SAL-ORD-2026-01980 : 3 070,459 TND non encaissés sur 9 183,720 TND "
                      "— Dette non payée", self.texte)

    def test_sans_dette_aucune_mention(self):
        d = donnees_juin()
        d["commandes_en_dette"] = []
        self.assertNotIn("*Dette non payée*", rapport.rendre(d))

    def test_la_division_par_trois(self):
        self.assertIn("9 183,720 ÷ 3 = 3 061,240 TND", self.texte)

    def test_le_solde_net_est_pose_comme_une_soustraction(self):
        self.assertIn("198,200 - 58,750 = 139,450 TND", self.texte)

    def test_le_total_ajustement(self):
        self.assertIn("139,450 + 250,000 = 389,450 TND", self.texte)

    def test_la_charge_porte_son_libelle(self):
        """Le champ s'appelle `libelle` : chercher `label` laissait la colonne vide."""
        self.assertIn("| Salaire Fatma | 250,000 |", self.texte)

    def test_l_echeance_partiellement_absorbee(self):
        self.assertIn("| 2026-06-30 | 2 671,790 | M (fin du mois) — partiellement absorbée "
                      "| 389,450 |", self.texte)

    def test_le_detail_du_consolide_est_francise(self):
        self.assertIn("2026-05 M+1 : +1 205,376", self.texte)
        self.assertNotIn("1205.376", self.texte)

    def test_les_pipes_du_detail_sont_echappes(self):
        """Sans échappement, le séparateur du détail décale toute la ligne du tableau."""
        ligne = next(l for l in self.texte.splitlines() if l.startswith("| 2026-06-30 | 4 169,252"))
        self.assertIn("\\|", ligne)
        # Six colonnes annoncées par l'en-tête, six colonnes réelles. On ne coupe que sur les
        # pipes NON échappés — c'est justement ce que fait le rendu Markdown.
        import re
        self.assertEqual(len(re.split(r"(?<!\\)\|", ligne.strip().strip("|"))), 6)

    def test_les_valeurs_absentes_du_consolide_restent_null(self):
        """Le format du rapport de reference porte « null », ce n'est pas un oubli de rendu."""
        self.assertIn("| 2026-07-31 | 4 266,616 | null | 4 266,616 | non_payé |", self.texte)

    def test_l_absence_de_paiement_se_dit(self):
        self.assertIn("(Aucun paiement reçu ce mois-ci)", self.texte)
        self.assertIn("Aucune échéance couverte ce mois-ci.", self.texte)

    def test_la_formule_de_l_avance(self):
        self.assertIn("0,000 - 0,000 = 0,000 TND", self.texte)
        self.assertIn("*Avance Reportée : 0,000 TND*", self.texte)

    def test_sans_avance_le_rapport_ne_promet_rien(self):
        """« Sera utilisée en priorité… » sous un montant nul est une promesse vide."""
        self.assertIn("aucune avance à reporter", self.texte)
        self.assertNotIn("sera utilisée en priorité", self.texte)

    def test_une_avance_disponible_nomme_le_mois_suivant(self):
        d = donnees_juin()
        d["avance"] = 28.21
        self.assertIn("de Juillet 2026", rapport.rendre(d))

    def test_aucune_section_avance_future_quand_il_n_y_en_a_pas(self):
        self.assertNotIn("5. *", self.texte)

    def test_aucune_section_lecture_sans_prose_du_modele(self):
        self.assertNotIn("## 7.", self.texte)

    def test_la_lecture_du_modele_devient_la_section_sept(self):
        prose = dict(rapport.prose_deterministe(self.d), lecture=["Une seule commande."])
        self.assertIn("## 7.", rapport.rendre(self.d, prose))

    def test_le_rendu_est_reproductible(self):
        self.assertEqual(rapport.rendre(donnees_juin()), rapport.rendre(donnees_juin()))

    def test_tous_les_nombres_du_rapport_viennent_des_donnees(self):
        """⚠️ LE TEST QUI COMPTE : le rendu n'invente aucun montant.

        Les nombres du rapport sont confrontes aux valeurs autorisees par les donnees. Un rendu
        qui calculerait quelque chose au passage — un total, un pourcentage — se ferait prendre
        ici, avant le partenaire.
        """
        import re
        autorises = rapport.valeurs_autorisees(self.d)
        # La numérotation du document (« ## 3. », « 4. *Avance… ») est de la structure, pas de
        # l'arithmétique : on l'enlève avant de confronter. Les dates et références, elles, sont
        # déjà écartées par `nombres()`.
        propre = "\n".join(re.sub(r"^(?:#+\s*)?\d+\.\s", "", l.strip())
                           for l in self.texte.splitlines())
        inconnus = rapport.nombres(propre) - autorises
        self.assertEqual(inconnus, set(), "montants sans source : %s" % sorted(inconnus))


class TestAvanceDejaImputee(unittest.TestCase):
    """§6 : une avance POSEE sur une échéance à venir n'est pas dans la formule.

    ⚠️ LE CAS REEL DU 17/08/2026. Le §5 montrait 52,594 payés sur l'échéance du 31/08 pendant que
    le §6 annonçait « Avance Reportée : 0,000 TND » et promettait de la mobiliser en août. Les deux
    sections du même rapport se contredisaient : `imputer` ne rend en excédent que ce qui n'a trouvé
    AUCUNE échéance, alors qu'un règlement qui déborde sur une échéance future est déjà imputé.
    """

    def setUp(self):
        self.d = donnees_juin()
        self.d["avances_futures"] = [{
            "date": "2026-08-31", "montant": 52.594, "echeance": 3542.610, "reste": 3490.016,
            "reglements": [{"payment_entry": "ACC-PAY-2026-05502", "date": "2026-08-10",
                            "impute": 52.594}]}]
        self.d["total_avances_futures"] = 52.594
        self.texte = rapport.rendre(self.d)

    def test_l_avance_deja_imputee_est_ecrite(self):
        self.assertIn("5. *Avance déjà imputée sur les échéances à venir (à ce jour)* : 52,594 TND",
                      self.texte)

    def test_l_echeance_visee_et_le_reste_sont_dits(self):
        self.assertIn("échéance du 2026-08-31 : 52,594 TND déjà réglés sur 3 542,610 TND",
                      self.texte)

    def test_la_piece_et_sa_date_sont_nommees(self):
        """Dans un rapport de juillet, l'avance peut venir d'un versement d'août : il faut le dire."""
        self.assertIn("ACC-PAY-2026-05502 du 2026-08-10 pour 52,594 TND", self.texte)

    def test_la_projection_ne_promet_plus_de_mobiliser_une_avance_nulle(self):
        self.assertIn("aucun excédent ne reste disponible", self.texte)
        self.assertIn("52,594", self.texte)
        self.assertNotIn("sera utilisée en priorité", self.texte)

    def test_ces_montants_restent_des_montants_autorises(self):
        """Le garde-fou ne doit pas rejeter une phrase qui cite l'avance déjà imputée."""
        self.assertIn(52.594, rapport.valeurs_autorisees(self.d))


class TestBilanCroise(unittest.TestCase):
    """§2 : un bénéfice n'appartient pas à la société qui le dégage.

    Chaque section est l'activité réalisée POUR L'AUTRE : le bénéfice qu'elle montre est DÛ à
    l'autre. C'est ce qui explique qu'il vienne en déduction de ce que le partenaire doit.
    """

    def setUp(self):
        self.texte = rapport.rendre(donnees_juin())

    def test_l_activite_aqua_est_dite_realisee_pour_le_partenaire(self):
        self.assertIn("Tableau Bilan Aqua World — activité réalisée pour ECONOMIQ AQUA SOLUTIONS",
                      self.texte)

    def test_l_activite_du_partenaire_est_dite_realisee_pour_aqua(self):
        self.assertIn("Tableau Bilan Economiq — activité réalisée pour AQUA WORLD", self.texte)

    def test_le_benefice_aqua_est_du_au_partenaire(self):
        self.assertIn("Bénéfice dû à ECONOMIQ AQUA SOLUTIONS : 198,200 TND.", self.texte)

    def test_le_benefice_du_partenaire_est_du_a_aqua(self):
        self.assertIn("Bénéfice dû à AQUA WORLD : 58,750 TND.", self.texte)

    def test_le_solde_net_est_relu_dans_ce_sens(self):
        self.assertIn("Soit le bénéfice dû à ECONOMIQ AQUA SOLUTIONS moins le bénéfice dû à "
                      "AQUA WORLD.", self.texte)

    def test_la_formule_chiffree_est_inchangee(self):
        """Le wording change, l'arithmétique non : ce sont les mêmes nombres, dans le même ordre."""
        self.assertIn("= 198,200 - 58,750 = 139,450 TND", self.texte)


class TestReserves(unittest.TestCase):
    """Un mois de reprise n'est pas un mois mesuré, et le rapport doit le dire en tête.

    ⚠️ C'EST LE CAS DE JUIN 2026 EN BASE. L'amorce l'a enregistré avec un bilan et un total de
    commandes nuls, alors qu'une commande de 9 183,720 TND y figure. Imprimer des zéros sans un mot
    ferait passer une reprise pour un mois sans activité.
    """

    def test_la_reserve_apparait_avant_tout_le_reste(self):
        d = donnees_juin()
        d["reserves"] = ["Le mois enregistré porte un total de commandes nul."]
        texte = rapport.rendre(d)
        self.assertLess(texte.find("> ⚠️"), texte.find("## 1."))

    def test_sans_reserve_aucun_bandeau(self):
        self.assertNotIn("> ⚠️", rapport.rendre(donnees_juin()))

    def test_un_mois_non_enregistre_le_dit_sous_le_consolide(self):
        self.assertNotIn("*Projection*", rapport.rendre(donnees_juin()))
        d = donnees_juin()
        d["projete"] = True
        self.assertIn("*Projection* : ce mois n’est pas encore enregistré", rapport.rendre(d))


class TestProseDeterministe(unittest.TestCase):
    """La prose de secours : celle qui part si OpenAI est muet."""

    def test_l_absorption_nomme_l_echeance_touchee(self):
        p = rapport.prose_deterministe(donnees_juin())
        self.assertIn("389,450", p["absorption"])
        self.assertIn("2026-06-30", p["absorption"])

    def test_sans_absorption_on_le_dit(self):
        d = donnees_juin()
        d["ajustement"] = 0.0
        d["echeancier_corrige"] = [{**e, "deduit": 0.0} for e in d["echeancier_corrige"]]
        self.assertIn("Aucune absorption", rapport.prose_deterministe(d)["absorption"])

    def test_un_mois_sans_commande_reporte_et_ne_dit_pas_nul(self):
        """Octobre 2026 : « l’ajustement est nul » sous « Ajustement retenu : 425,070 TND »."""
        d = donnees_juin()
        d.update(ajustement=425.07, report=425.07, echeancier_corrige=[
            {"date": "2026-10-31", "montant": 0.0, "deduit": 0.0, "note": "M (fin du mois) — néant"},
            {"date": "2026-11-30", "montant": 0.0, "deduit": 0.0, "note": "M+1 — néant"},
            {"date": "2026-12-31", "montant": 0.0, "deduit": 0.0, "note": "M+2 — néant"}])
        texte = rapport.prose_deterministe(d)["absorption"]
        self.assertNotIn("nul", texte)
        self.assertIn("425,070", texte)
        self.assertIn("AQUA WORLD", texte)
        # 10/12/2026 : il diminue l'echeance de fin de ce mois, puis les suivantes.
        self.assertIn("diminuent l’échéance de fin de mois", texte)
        self.assertNotIn("de la plus ancienne", texte)

    def test_absorption_partielle_et_report(self):
        d = donnees_juin()
        d.update(ajustement=500.0, report=100.0, echeancier_corrige=[
            {"date": "2026-06-30", "montant": 0.0, "deduit": 400.0, "note": "M — absorbée"}])
        texte = rapport.prose_deterministe(d)["absorption"]
        self.assertIn("400,000 TND ont été absorbés", texte)
        self.assertIn("surplus de 100,000 TND", texte)

    def test_un_ajustement_non_nul_sans_absorption_ne_se_dit_pas_nul(self):
        d = donnees_juin()
        d["echeancier_corrige"] = [{**e, "deduit": 0.0} for e in d["echeancier_corrige"]]
        self.assertEqual(rapport.prose_deterministe(d)["absorption"],
                         "Aucune absorption ce mois-ci.")

    def test_les_echeances_couvertes_sont_enumerees(self):
        d = donnees_juin()
        d["echeances_couvertes"] = [{"date": "2026-06-30", "montant": 4169.252,
                                     "impute": 1470.294, "statut": "partiel"}]
        p = rapport.prose_deterministe(d)
        self.assertIn("2026-06-30", p["echeances_couvertes"])
        self.assertIn("1 470,294", p["echeances_couvertes"])


class TestPaiementsEntreEcheances(unittest.TestCase):
    """§4 : les paiements reçus fenêtre par fenêtre, entre deux échéances.

    Le tableau du mois répond à « qu'a-t-on reçu ce mois-ci ? » ; le partenaire, lui, demande
    « qu'a-t-on reçu entre deux échéances ? » à chaque date de versement. Les fenêtres doivent
    couvrir TOUS les versements — un paiement hors fenêtre serait un paiement que le rapport tait.
    """

    def setUp(self):
        self.d = donnees_juin()
        self.d["depuis"] = "2026-07-15"
        self.d["paiements_entre_echeances"] = [
            {"de": "2026-07-15", "a": "2026-07-31", "echeance": 4266.616,
             "paiements": [{"payment_entry": "ACC-PAY-2026-04654", "date": "2026-07-14",
                            "montant": 2700.0, "mode": "Espèces", "reference": "TT26195XXX"}],
             "total": 2700.0},
            {"de": "2026-08-01", "a": "2026-08-31", "echeance": 3061.240,
             "paiements": [], "total": 0.0},
        ]
        self.d["total_recu"] = 2700.0
        self.texte = rapport.rendre(self.d)

    def test_la_section_existe_sous_les_paiements_du_mois(self):
        self.assertIn("### Paiements reçus entre les échéances", self.texte)
        self.assertLess(self.texte.find("### Tableau des Paiements Reçus"),
                        self.texte.find("### Paiements reçus entre les échéances"))

    def test_la_fenetre_nomme_ses_bornes_et_son_echeance(self):
        self.assertIn("**Du 2026-07-15 au 2026-07-31 — échéance du 2026-07-31** — "
                      "1 paiement(s), total 2 700,000 TND :", self.texte)

    def test_le_paiement_de_la_fenetre_est_liste(self):
        self.assertIn("| TT26195XXX | Espèces | 2 700,000 | 2026-07-14 |", self.texte)

    def test_une_fenetre_vide_se_dit(self):
        self.assertIn("**Du 2026-08-01 au 2026-08-31 — échéance du 2026-08-31** : "
                      "aucun paiement reçu.", self.texte)

    def test_le_total_depuis_l_ancrage(self):
        self.assertIn("- *Total reçu depuis l’ancrage du 2026-07-15* : 2 700,000 TND", self.texte)

    def test_la_fenetre_ouverte_apres_la_derniere_echeance(self):
        self.d["paiements_entre_echeances"].append(
            {"de": "2026-09-01", "a": None, "echeance": None,
             "paiements": [{"payment_entry": "ACC-PAY-2026-09001", "date": "2026-09-03",
                            "montant": 11.0, "mode": "Virement", "reference": ""}],
             "total": 11.0})
        texte = rapport.rendre(self.d)
        self.assertIn("**Depuis le 2026-09-01 — après la dernière échéance** — "
                      "1 paiement(s), total 11,000 TND :", texte)

    def test_ces_montants_sont_des_montants_autorises(self):
        autorises = rapport.valeurs_autorisees(self.d)
        for v in (2700.0, 4266.616, 0.0):
            self.assertIn(v, autorises)

    def test_sans_fenetres_le_rapport_d_avant_est_intact(self):
        d = donnees_juin()
        self.assertNotIn("Paiements reçus entre les échéances", rapport.rendre(d))

    def test_aucun_nombre_du_rendu_n_est_sans_source(self):
        import re
        autorises = rapport.valeurs_autorisees(self.d)
        propre = "\n".join(re.sub(r"^(?:#+\s*)?\d+\.\s", "", l.strip())
                           for l in self.texte.splitlines())
        # « 1 paiement(s) » : le décompte est de la structure, pas de l'arithmétique.
        propre = re.sub(r"\d+ paiement\(s\)", "", propre)
        inconnus = rapport.nombres(propre) - autorises
        self.assertEqual(inconnus, set(), "montants sans source : %s" % sorted(inconnus))


class TestDiminutionParLeBilan(unittest.TestCase):
    """§1 : une commande diminuée par l'écriture de bilan doit le dire, sous le tableau.

    ⚠️ LE CAS REEL DE JUILLET 2026. SAL-ORD-2026-02304 affichait 1 506,926 non payés sur
    1 919,556, sans dire que les 412,630 d'écart étaient absorbés par l'écriture de bilan :
    le lecteur additionnait Encaissé + Non payé, ne retombait pas sur le Total, et concluait
    à une erreur.
    """

    def setUp(self):
        self.d = donnees_juin()
        self.d["commandes"][0]["diminue_bilan"] = 412.630
        self.d["commandes"][0]["pieces_bilan"] = ["ACC-JV-2026-00500"]
        self.texte = rapport.rendre(self.d)

    def test_la_diminution_est_annoncee(self):
        self.assertIn("*Diminution par le bilan* : 1 commande(s) ont une part absorbée par "
                      "l’écriture de bilan d’activité", self.texte)

    def test_la_commande_le_montant_et_la_piece_sont_nommes(self):
        self.assertIn("SAL-ORD-2026-01980 : diminuée de 412,630 TND sur 9 183,720 TND — "
                      "écriture ACC-JV-2026-00500", self.texte)

    def test_le_montant_est_autorise(self):
        self.assertIn(412.63, rapport.valeurs_autorisees(self.d))

    def test_sans_diminution_aucune_mention(self):
        self.assertNotIn("Diminution par le bilan", rapport.rendre(donnees_juin()))


class TestRapportCourt(unittest.TestCase):
    """Le rapport COURT — celui qui part vraiment chez le partenaire.

    Le rapport complet fait 5 900 caracteres, 139 lignes et six tableaux, et il deroule ses
    propres calculs (« Division par 3 : 5 572,578 / 3 = 1 857,526 ») pour finalement dire au
    partenaire ce qu'il doit. C'est un justificatif, pas un message (demande utilisateur
    03/09/2026) : le complet reste a l'ecran, le court est envoye.
    """

    def court(self, **modifs):
        d = donnees_juin()
        d.update(modifs)
        return rapport.rendre_court(d)

    def test_il_est_beaucoup_plus_court_que_le_complet(self):
        d = donnees_juin()
        self.assertLess(len(rapport.rendre_court(d)), len(rapport.rendre(d)) / 2)

    def test_la_conclusion_est_en_tete(self):
        """Le partenaire ouvre le message pour savoir ce qu'il doit. Le lui faire deduire de
        deux benefices et d'un solde net etait le principal defaut du rapport long."""
        lignes = [l for l in self.court().splitlines() if l.strip()]
        self.assertTrue(lignes[1].startswith("**"), lignes[1])
        self.assertIn("doit", lignes[1])

    def test_le_sens_de_la_dette_suit_le_signe_du_solde(self):
        """Solde net positif = benefice Aqua World (du a Economiq) > benefice Economiq : c'est
        AQUA WORLD qui doit, et c'est pour cela que l'echeancier du partenaire est reduit.

        La premiere version inversait : les rapports d'aout et de septembre 2026 annonçaient
        « ECONOMIQ doit 147,640 TND à AQUA WORLD » (signale le 04/11/2026)."""
        tete = lambda texte: [l for l in texte.splitlines() if l.strip()][1]  # noqa: E731
        positif = tete(self.court(solde_net=147.64))
        self.assertTrue(positif.startswith("**AQUA WORLD doit 147,640 TND à %s**"
                                           % rapport.CLIENT), positif)
        negatif = tete(self.court(solde_net=-147.64))
        self.assertTrue(negatif.startswith("**%s doit 147,640 TND à AQUA WORLD**"
                                           % rapport.CLIENT), negatif)

    def test_un_solde_nul_ne_reclame_rien(self):
        """Annoncer « doit 0,000 TND » serait une reclamation vide."""
        texte = self.court(solde_net=0.0)
        self.assertIn("s’équilibrent", texte)
        self.assertNotIn("doit", texte.splitlines()[2])

    def test_les_echeances_y_sont_toujours(self):
        """C'est la seule partie sur laquelle le partenaire a quelque chose A FAIRE."""
        self.assertIn("## Échéances", self.court())

    def test_les_impayes_sont_signales_meme_en_version_courte(self):
        """⚠️ Une commande soldee par une piece qui ne constate aucun encaissement est le point
        qui coute de l'argent : le rapport de juillet 2026 les taisait et 1 148,056 TND passaient
        inapercus. Raccourcir ne doit pas les faire disparaitre."""
        texte = self.court(
            commandes_en_dette=[{"sales_order": "SAL-ORD-1", "non_paye": 1148.056}],
            commandes=[{"sales_order": "SAL-ORD-1"}, {"sales_order": "SAL-ORD-2"}])
        self.assertIn("À signaler", texte)
        self.assertIn("1 148,056", texte)
        self.assertIn("aucun encaissement", texte)

    def test_sans_impaye_la_section_disparait(self):
        self.assertNotIn("À signaler", self.court(commandes_en_dette=[]))

    def test_le_libelle_de_charge_est_lu_des_deux_cotes(self):
        """Le champ est `libelle` cote DocType, `label` cote ecran. Ne lire que `label`
        affichait « Charges du mois : 250,000 TND () »."""
        for champ in ("libelle", "label"):
            texte = self.court(charges_libres=[{champ: "Salaire Fatma", "montant": 250.0}],
                               total_charges=250.0)
            self.assertIn("Salaire Fatma", texte, champ)
        muet = self.court(charges_libres=[{"montant": 250.0}], total_charges=250.0)
        self.assertIn("sans libellé", muet)

    def test_sans_reglement_on_le_dit_au_lieu_de_se_taire(self):
        texte = self.court(consolide=[])
        self.assertIn("Aucun règlement imputé", texte)

    def test_les_reserves_restent_en_tete(self):
        """Elles disent comment lire tout le reste : les perdre serait grave."""
        self.assertIn("⚠️ Prix d’achat manquants", self.court(
            reserves=["Prix d’achat manquants en base"]))

    def test_il_renvoie_vers_le_detail(self):
        """Le partenaire doit savoir que le justificatif existe."""
        self.assertIn("consultables", self.court())

    def test_le_rendu_est_une_fonction_pure(self):
        """Deux appels sur les memes donnees donnent le meme texte, au millime."""
        d = donnees_juin()
        self.assertEqual(rapport.rendre_court(d), rapport.rendre_court(d))


class TestBaseDetteEtAvoir(unittest.TestCase):
    """Novembre : 78 TND d'avoir et 11 TND encaisses ne sont plus a etaler."""

    def donnees(self):
        d = donnees_juin()
        d.update({
            "mois": "2026-11", "libelle": "Novembre 2026", "nom_du_mois": "Novembre",
            "mois_suivant": "Décembre 2026", "enregistre": False, "valide": False,
            "periode": {"debut": "2026-11-01", "fin": "2026-11-30"},
            "total_commandes": 3484.083, "base_echeancier": 3395.083,
            "base_sur_dette": True, "tiers": 1131.694,
            "reglements_deduits": [{"payment_entry": "ACC-PAY-2026-08533", "montant": 11}],
            "reglements_deja_deduits": [{"payment_entry": "ACC-PAY-2026-08533", "montant": 11}],
            "charges_libres": [], "total_charges": 0, "ajustement": -10.42,
            "solde_net": -10.42, "report": 0, "consolide": [],
        })
        d["commandes"] = [
            {"sales_order": "SAL-ORD-1", "date": "2026-11-01", "statut": "Actif",
             "total": 1010.5, "encaisse": 0, "non_paye": 1010.5, "restant": 1010.5},
            {"sales_order": "SAL-ORD-2", "date": "2026-11-02", "statut": "Actif",
             "total": 0, "encaisse": 0, "non_paye": 0, "restant": 0},
            {"sales_order": "SAL-ORD-2026-04672", "date": "2026-11-03", "statut": "Actif",
             "total": 11, "encaisse": 11, "non_paye": 0, "restant": 0},
            {"sales_order": "SAL-ORD-2026-04839", "date": "2026-11-04", "statut": "Actif",
             "total": 2462.583, "encaisse": 0, "non_paye": 2384.583, "restant": 2384.583,
             "avoir_utilise": 78, "pieces_avoir": ["ACC-JV-2026-01111"], "diminue_bilan": 0,
             "reglements": [{"mode": "Dette non payée", "paye": False},
                            {"mode": "Avoir client", "paye": False,
                             "journal_entry": "ACC-JV-2026-01111", "montant": 78}]},
        ]
        d["commandes_en_dette"] = [c for c in d["commandes"] if c["non_paye"]]
        d["totaux_commandes"] = {"nombre": 4, "total": 3484.083, "encaisse": 11,
                                 "non_paye": 3395.083, "restant": 3395.083,
                                 "dette": 3395.083, "avoir_utilise": 78}
        d["echeancier_brut"] = rapport.echeancier.brut(3395.083, 2026, 11)
        d["echeancier_corrige"] = d["echeancier_brut"]
        return d

    def test_le_detail_divise_la_dette_et_conserve_le_total_des_commandes(self):
        texte = rapport.rendre(self.donnees())
        self.assertIn("Total des commandes : 3 484,083 TND", texte)
        self.assertIn("Dette retenue avant ajustement du bilan : 3 395,083 TND", texte)
        self.assertIn("3 395,083 ÷ 3 = 1 131,694 TND", texte)
        self.assertIn("2027-01-31 | 1 131,695", texte)
        self.assertNotIn("3 484,083 ÷ 3", texte)

    def test_l_avoir_est_explique_avec_sa_piece_et_ne_devient_pas_un_bilan(self):
        texte = rapport.rendre(self.donnees())
        self.assertIn("SAL-ORD-2026-04839 : avoir utilisé de 78,000 TND — écriture ACC-JV-2026-01111", texte)
        self.assertNotIn("Diminution par le bilan", texte)
        self.assertIn("2 384,583 TND non encaissés sur 2 462,583 TND — Dette non payée", texte)

    def test_le_court_montre_la_base_l_avoir_et_le_reglement_deja_deduit(self):
        texte = rapport.rendre_court(self.donnees())
        self.assertIn("Base retenue avant ajustement du bilan : **3 395,083 TND**", texte)
        self.assertIn("Avoirs utilisés sur les commandes : **78,000 TND**", texte)
        self.assertIn("ACC-PAY-2026-08533 : 11,000 TND déjà déduits", texte)
        self.assertIn("ne sont pas imputés une seconde fois", texte)

    def test_l_avance_ne_reintroduit_pas_le_reglement_deja_deduit(self):
        texte = rapport.rendre(self.donnees())
        section = texte.split("## 6.", 1)[1]
        self.assertIn("pris en compte une seule fois", section)
        self.assertIn("Avance reportée après ces imputations : **0,000 TND**", section)
        self.assertNotIn("Total paiements - somme des échéances couvertes", section)

    def test_les_nouveaux_montants_sont_autorises_dans_la_prose(self):
        valeurs = rapport.valeurs_autorisees(self.donnees())
        self.assertTrue({3395.083, 78.0, 11.0, 1131.695}.issubset(valeurs))

    def test_la_lecture_du_rapport_utilise_la_base_serveur_y_compris_zero(self):
        for base, attendu in ((3395.083, [1131.694, 1131.694, 1131.695]),
                              (0, [0.0, 0.0, 0.0])):
            with self.subTest(base=base):
                t = self.donnees()
                t.update(disponible=True, base_echeancier=base,
                         echeancier=rapport.echeancier.brut(base, 2026, 11))
                etat = {"lignes": [], "excedent": 0,
                        "reglements_deja_deduits": t["reglements_deja_deduits"]}
                with patch.object(rapport.M_economiq, "tableau", return_value=t), \
                     patch.object(rapport.encaissements, "recus", return_value=[]), \
                     patch.object(rapport.historique, "pour_le_consolide", return_value=([], None)), \
                     patch.object(rapport.echeancier, "etat", return_value=etat), \
                     patch("frappe.get_system_settings", return_value="Banker's Rounding"):
                    d = rapport.donnees("2026-11")
                self.assertEqual(d["total_commandes"], 3484.083)
                self.assertEqual([e["montant"] for e in d["echeancier_brut"]], attendu)
                self.assertEqual(d["reglements_deja_deduits"], t["reglements_deja_deduits"])


class TestReglementsImputes(unittest.TestCase):
    """TOUS les règlements qui paient le tableau doivent figurer au rapport.

    ⚠️ LES REGLEMENTS DU MOIS NE SONT PAS LES REGLEMENTS QUI PAIENT LE MOIS. La version courte
    n'annonçait que les pièces DATÉES du mois — 1 292,000 TND sur août 2026 — quand le tableau
    consolidé en imputait 8 290,210 : deux versements de juillet et un règlement du 2 septembre
    coupé entre deux échéances n'apparaissaient nulle part. Le partenaire lisait un total qui ne
    correspondait à aucune de ses lignes (signalé par l'utilisateur le 03/09/2026).
    """

    def consolide(self):
        return [
            {"date": "2026-07-31", "montant": 4541.671, "paye": 4541.671, "reste": None,
             "statut": "payé", "reglements": [
                 {"payment_entry": "ACC-PAY-1", "date": "2026-07-29", "montant": 10.0,
                  "mode": "Virement", "impute": 10.0},
                 {"payment_entry": "ACC-PAY-2", "date": "2026-07-31", "montant": 3000.0,
                  "mode": "Espèces", "impute": 3000.0},
                 # La somme des imputations vaut EXACTEMENT `paye` : la fixture ne porte
                 # aucune avance, c'est le test dédié qui en ajoute une.
                 {"payment_entry": "ACC-PAY-9", "date": "2026-09-02", "montant": 3960.0,
                  "mode": "Espèces", "impute": 1531.671},
             ]},
            {"date": "2026-08-31", "montant": 5208.811, "paye": 2456.539, "reste": 2752.272,
             "statut": "partiel", "reglements": [
                 {"payment_entry": "ACC-PAY-9", "date": "2026-09-02", "montant": 2456.539,
                  "mode": "Espèces", "impute": 2456.539},
             ]},
            {"date": "2026-09-30", "montant": 2545.212, "paye": None, "reste": 2545.212,
             "statut": "non_payé", "reglements": []},
        ]

    def court(self, **modifs):
        d = donnees_juin()
        d["consolide"] = self.consolide()
        d.update(modifs)
        return rapport.rendre_court(d)

    def test_chaque_piece_du_tableau_est_citee(self):
        texte = self.court()
        for piece in ("ACC-PAY-1", "ACC-PAY-2", "ACC-PAY-9"):
            self.assertIn(piece, texte, piece)

    def test_les_reglements_hors_du_mois_y_sont_aussi(self):
        """Le règlement du 2 septembre paie une échéance de juillet : c'est précisément celui
        qui manquait."""
        self.assertIn("2026-09-02", self.court())

    def test_un_reglement_partage_le_dit(self):
        """Sans cette mention, la même pièce paraît comptée deux fois pour deux montants
        différents (1 503,461 puis 2 456,539 sur ACC-PAY-9)."""
        texte = self.court()
        self.assertIn("part d’un règlement de 3 960,000", texte)

    def test_un_reglement_entier_ne_porte_pas_la_mention(self):
        self.assertNotIn("part d’un règlement de 3 000,000", self.court())

    def test_le_total_est_celui_de_la_colonne_PAYE_de_l_ecran(self):
        """⚠️ Le rapport et l'écran doivent annoncer le MÊME total, sinon le partenaire
        constate un écart qu'il ne peut pas expliquer."""
        self.assertIn("**6 998,210 TND** au total", self.court())

    def test_une_avance_reportee_apparait_au_lieu_de_creuser_un_ecart(self):
        """« Payé » peut dépasser la somme des pièces : une avance d'un mois antérieur à
        l'ancrage couvre une échéance sans pièce de ce cycle (28,210 TND sur juillet 2026).
        La passer sous silence donnait 8 262,000 au rapport contre 8 290,210 à l'écran."""
        c = self.consolide()
        c[0]["paye"] = 4541.671 + 28.21
        texte = self.court(consolide=c)
        self.assertIn("28,210 TND d’avance reportée", texte)
        self.assertIn("avance reportée des mois précédents", texte)
        self.assertIn("**7 026,420 TND** au total", texte)

    def test_une_echeance_non_payee_n_est_pas_listee(self):
        """Rien à reconnaître : elle figure déjà au tableau des échéances."""
        i = self.court().find("## Règlements imputés")
        self.assertNotIn("2026-09-30", self.court()[i:])

    def test_sans_aucun_reglement_on_le_dit(self):
        self.assertIn("Aucun règlement imputé", self.court(consolide=[]))


class TestReleveAuRapport(unittest.TestCase):
    """Le releve au rapport court (10/12/2026) : ce qui passe d'une echeance a l'autre se dit."""

    def releve(self):
        return [
            {"date": "2026-10-31", "nature": "commandes", "montant": 3718.079, "du": 3716.966,
             "paye": 3719.0, "reste": None, "statut": "payé",
             "report_entrant": {"date": "2026-09-30", "montant": -1.113},
             "reporte": {"date": "2026-11-30", "montant": -2.034},
             "reglements": [{"payment_entry": "ACC-PAY-2026-08346", "date": "2026-11-09",
                             "montant": 3719.0, "mode": "Espèces", "impute": 3719.0}]},
            {"date": "2026-11-30", "nature": "commandes", "montant": 3417.318, "du": 3415.284,
             "paye": 3415.0, "reste": None, "statut": "reporté",
             "report_entrant": {"date": "2026-10-31", "montant": -2.034},
             "reporte": {"date": "2026-12-31", "montant": 0.284},
             "reglements": [{"payment_entry": "ACC-PAY-2026-08845", "date": "2026-12-07",
                             "montant": 3415.0, "mode": "Espèces", "impute": 3415.0}]},
            {"date": "2026-12-31", "nature": "commandes", "montant": 1142.114, "du": 1142.398,
             "dette_bilan": 10.42, "libelle_dette_bilan": "Dette bilan 11-2026",
             "paye": None, "reste": 1142.398, "statut": "non_payé",
             "report_entrant": {"date": "2026-11-30", "montant": 0.284}, "reporte": None,
             "reglements": []},
        ]

    def court(self):
        d = donnees_juin()
        d["consolide"] = self.releve()
        return rapport.rendre_court(d)

    def test_le_trop_paye_diminue_la_suivante(self):
        texte = self.court()
        self.assertIn("Échéance du 2026-11-30 — dû 3 415,284 TND (2,034 TND payés en trop sur "
                      "l’échéance du 2026-10-31), payé 3 415,000 TND :", texte)
        self.assertIn("2,034 TND payés en trop : ils diminuent l’échéance du 2026-11-30", texte)
        self.assertNotIn("part d’un règlement", texte)       # chaque reglement entier

    def test_le_reste_passe_a_la_suivante_et_la_dette_bilan_s_y_lit(self):
        texte = self.court()
        self.assertIn("0,284 TND restant dus : reportés sur l’échéance du 2026-12-31", texte)
        self.assertIn("2026-12-31 : 1 142,398 (dont Dette bilan 11-2026 : 10,420 ; 0,284 TND "
                      "restant dus de l’échéance du 2026-11-30)", texte)

    def test_le_tableau_du_complet_est_le_releve(self):
        d = donnees_juin()
        d["consolide"] = self.releve()
        section = rapport.rendre(d).split("## 5.", 1)[1].split("## 6.", 1)[0]
        self.assertIn("| 2026-11-30 | 3 415,284 | 3 415,000 | 0,284 TND restant dus : reportés "
                      "sur l’échéance du 2026-12-31 | reporté |", section)

    def test_les_nombres_du_releve_sont_autorises(self):
        d = donnees_juin()
        d["consolide"] = self.releve()
        self.assertTrue({3415.284, 2.034, 0.284, 10.42, 3719.0}.issubset(rapport.valeurs_autorisees(d)))

