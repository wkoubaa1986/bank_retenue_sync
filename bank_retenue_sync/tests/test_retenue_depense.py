"""Tests de la retenue à la source ACHAT sur les dépenses de caisse facturées.

Convention : `unittest.TestCase` pur. Le modèle est ACC-JV-2026-00698 (04/09/2026) :
1 310,000 TTC — 1 101,000 HT + 209,000 TVA — retenue 13,100, banque 1 296,900.
"""
from __future__ import annotations

import inspect
import unittest

from bank_retenue_sync.achat import retenue_depense as D
from bank_retenue_sync.tej import emis_journal as F


class TestLaRegle(unittest.TestCase):

    def test_l_exemple_de_reference_tombe_juste(self):
        self.assertEqual(D.retenue_due(1310.0), 13.1)
        self.assertEqual(D.net_a_payer(1310.0, 13.1), 1296.9)

    def test_le_seuil_est_inclusif(self):
        self.assertEqual(D.retenue_due(999.0), 0.0)
        self.assertEqual(D.retenue_due(1000.0), 10.0)

    def test_le_MONTANT_SEUL_ne_declenche_pas(self):
        """⚠️ MESURÉ LE 04/09/2026 : sur les quatre écritures de plus de 1 000 DT passées en
        caisse depuis le 01/09, TROIS sont des primes de salariés (1 500, 2 200, 3 000 DT),
        toutes de type « Dépense non facturée ». Y retenir 1 % serait faux — une prime relève de
        l'IRPP et de la CNSS. Le type tranche autant que le montant."""
        self.assertEqual(D.retenue_due(3000.0, 0, "Dépense non facturée"), 0.0)
        self.assertEqual(D.retenue_due(2500.0, 0, "Facture d'achat"), 25.0)
        self.assertEqual(D.retenue_due(1310.0, 0, "Dépense avec facture"), 13.1)

    def test_l_assiette_exclut_le_timbre(self):
        """Même règle que sur les factures d'achat, vérifiée au millime sur 17 factures
        locales de 2026."""
        self.assertEqual(D.retenue_due(1310.0, 1.0), 13.09)

    def test_le_timbre_peut_faire_passer_sous_le_seuil(self):
        self.assertEqual(D.retenue_due(1000.5, 1.0), 0.0)

    def test_les_types_assujettis_sont_ceux_qui_ont_un_fournisseur(self):
        self.assertEqual(D.TYPES_ASSUJETTIS, ("Dépense avec facture", "Facture d'achat"))

    def test_le_seuil_et_le_taux_viennent_des_reglages_des_factures(self):
        """On n'invente pas une seconde règle : c'est la même que pour les factures d'achat."""
        import inspect

        src = inspect.getsource(D)
        self.assertIn("R._seuil()", src)
        self.assertIn("R._taux()", src)


class TestLectureDeLaPiece(unittest.TestCase):
    """La remarque est la SEULE mémoire de la retenue sur l'écriture — pas de champ dédié, donc
    pas de champ à migrer et pas de risque que le justificatif et sa trace divergent."""

    def test_elle_relit_ce_qu_elle_a_ecrit(self):
        lu = F.lire_piece("Achat X\nRetenue à la source achat : 13.1 sur 1310.0\n"
                          "Fournisseur : MS TECHAUTOMATION sarl\nFacture n° FA9260543")
        self.assertEqual(lu["retenue"], 13.1)
        self.assertEqual(lu["ttc"], 1310.0)
        self.assertEqual(lu["fournisseur"], "MS TECHAUTOMATION sarl")
        self.assertEqual(lu["numero_facture"], "FA9260543")

    def test_une_remarque_sans_retenue_ne_leve_pas(self):
        lu = F.lire_piece("Prime 3ème Trimestre · Type : Dépense non facturée")
        self.assertEqual((lu["retenue"], lu["ttc"]), (0.0, 0.0))

    def test_un_montant_a_espaces_est_lu(self):
        """Les montants s'écrivent « 1 310,000 » dans les remarques françaises."""
        self.assertEqual(F.lire_piece("Retenue à la source achat : 13,100 sur 1 310,000")["ttc"],
                         1310.0)


class TestPerimetre(unittest.TestCase):
    """Ce qui n'a jamais de certificat à émettre."""

    def test_les_flux_automatiques_sont_exclus(self):
        """Aramex et Total n'entrent pas par la caisse et leurs fournisseurs ne sont pas
        locaux (décision utilisateur 04/09/2026)."""
        for libelle in ("Facture Total 08-2026", "Facture Aramex 09-2026",
                        "Frais bancaire 09-2026"):
            self.assertTrue(F.exclue(libelle), libelle)

    def test_une_depense_de_caisse_ne_l_est_pas(self):
        self.assertFalse(F.exclue("Dépense caisse — Fac 9260543 - Achat Compteuse"))

    def test_une_depense_A_PAYER_est_exclue(self):
        """Elle n'a encore rien réglé : sa retenue naîtra avec son règlement."""
        self.assertTrue(F.exclue("Dépense à payer — Achat X"))

    def test_rien_avant_le_premier_septembre(self):
        """Les écritures antérieures n'ont pas été saisies sous cette règle : les rattraper
        produirait des déclarations que personne n'a préparées."""
        self.assertEqual(F.DEPUIS, "2026-09-01")


class TestAdaptateurDEmission(unittest.TestCase):
    """L'émission depuis une ÉCRITURE, sans dupliquer `tej/emis`.

    ⚠️ C'EST UN ADAPTATEUR, PAS UNE SECONDE IMPLÉMENTATION. `tej/emis` porte les quatre barrières
    anti-doublon, la clé d'idempotence, le contrôle du montant calculé par le portail et le PDF
    attaché. Une seconde émission aurait divergé de celle-ci au premier changement du portail.
    """

    def source(self, fn):
        import inspect

        return inspect.getsource(fn)

    def test_le_contexte_rend_les_memes_cles_que_pour_une_facture(self):
        from bank_retenue_sync.tej import emis as E

        attendues = set(E.contexte.__doc__ and [] or [])  # documentation seulement
        src = self.source(F.contexte)
        for cle in ("facture", "matricule", "bill_no", "date_paiement", "montant_ht",
                    "taux_tva", "exercice", "manques"):
            self.assertIn('"%s"' % cle, src, cle)

    def test_l_emission_partagee_accepte_un_contexte(self):
        """Sans ce paramètre, il aurait fallu réécrire `emettre` — et les barrières avec."""
        import inspect

        from bank_retenue_sync.tej import emis as E

        self.assertIn("ctx", inspect.signature(E.emettre).parameters)
        self.assertIn("ctx = ctx or contexte(facture)", inspect.getsource(E.emettre))

    def ecriture(self, *comptes):
        """Une écriture de journal en mémoire : (compte, débit[, crédit]) — sans site."""
        import frappe

        return frappe._dict(accounts=[
            frappe._dict(account=l[0], debit=l[1], credit=(l[2] if len(l) > 2 else 0))
            for l in comptes])

    def test_une_TVA_reprise_AU_CREDIT_corrige_celle_du_debit(self):
        """⚠️ NE GARDER QUE LES DÉBITS, C'EST DÉCLARER LA TVA D'AVANT LA REPRISE. Une TVA reprise
        passe au crédit du même compte : 190 débités puis 19 crédités font 171 de TVA réelle, donc
        900 de HT. Le montant lu est donc signé, débit moins crédit — même règle que la somme par
        taux des factures."""
        je = self.ecriture(("Achats - A&S", 900.0), ("TVA 19% - A&S", 190.0),
                           ("TVA 19% - A&S", 0.0, 19.0))
        ht, ventilation = F._ht_et_ventilation(je, 1071.0)
        self.assertEqual(ht, 900.0)
        self.assertEqual(ventilation["manque"], "")
        self.assertEqual(ventilation["operations"], [{"taux_tva": 19, "montant_ht": 900.0}])

    def test_le_HT_se_deduit_du_TTC_et_de_la_TVA(self):
        """Une écriture de caisse ne porte pas de « net_total » : elle porte le TTC et la ligne
        de TVA. Sur ACC-JV-2026-00698 : 1 310,000 − 209,000 = 1 101,000."""
        je = self.ecriture(("Achats - A&S", 1101.0), ("TVA 19% - A&S", 209.0))
        ht, ventilation = F._ht_et_ventilation(je, 1310.0)
        self.assertEqual(ht, 1101.0)
        self.assertEqual(ventilation["manque"], "")
        # 209 de TVA à 19 % couvrent 1 100 : le dinar qui reste est le TIMBRE FISCAL, qui ne
        # supporte pas la TVA. Il part en opération à 0 % — le TTC que TEJ recalcule reste celui
        # de la pièce (1 100 × 1,19 + 1 = 1 310), et la retenue qu'il en tire aussi.
        self.assertEqual(ventilation["operations"], [{"taux_tva": 19, "montant_ht": 1100.0},
                                                     {"taux_tva": 0, "montant_ht": 1.0}])

    def test_deux_taux_de_TVA_donnent_DEUX_operations(self):
        """⚠️ « UN SEUL TAUX OU RIEN » N'ÉTAIT PAS UNE RÈGLE DE TEJ. Le portail accepte une
        opération par taux — le service clique « + Opération » autant de fois qu'il en reçoit.
        Bloquer ces écritures laissait leur retenue sans certificat, donc non imputable par le
        fournisseur."""
        je = self.ecriture(("Achats - A&S", 1000.0), ("TVA 19% - A&S", 190.0),
                           ("Achats - A&S", 500.0), ("TVA 7% - A&S", 35.0))
        ht, ventilation = F._ht_et_ventilation(je, 1725.0)
        self.assertEqual(ht, 1500.0)
        self.assertEqual(ventilation["operations"], [{"taux_tva": 19, "montant_ht": 1000.0},
                                                     {"taux_tva": 7, "montant_ht": 500.0}])

    def test_la_casse_du_compte_de_TVA_ne_change_rien(self):
        """⚠️ LES DEUX ETAPES DOIVENT RECONNAITRE LA MEME TVA. Le HT déduisait « tva 7 % » du TTC
        pendant que la ventilation l'écartait : ses 500 DT partaient déclarés à 0 %, sans manque
        pour le dire. Et une écriture entièrement en minuscules, jusque-là parfaitement lue,
        serait devenue une pièce sans TVA du tout."""
        je = self.ecriture(("Achats - A&S", 1000.0), ("TVA 19% - A&S", 190.0),
                           ("Achats - A&S", 500.0), ("tva 7 % - A&S", 35.0))
        ht, ventilation = F._ht_et_ventilation(je, 1725.0)
        self.assertEqual(ht, 1500.0)
        self.assertEqual(ventilation["manque"], "")
        self.assertEqual(ventilation["operations"], [{"taux_tva": 19, "montant_ht": 1000.0},
                                                     {"taux_tva": 7, "montant_ht": 500.0}])

    def test_un_mono_taux_tout_en_minuscules_reste_emettable(self):
        je = self.ecriture(("achats - a&s", 1000.0), ("tva 19% - a&s", 190.0))
        ht, ventilation = F._ht_et_ventilation(je, 1190.0)
        self.assertEqual(ht, 1000.0)
        self.assertEqual(ventilation["operations"], [{"taux_tva": 19, "montant_ht": 1000.0}])

    def test_une_retenue_SUR_TVA_creditee_ne_change_ni_le_HT_ni_les_operations(self):
        """⚠️ UN COMPTE « Retenue à la source sur TVA 25% » PORTE LE MOT ET UN POURCENTAGE. Le
        calcul du HT le reconnaissait comme de la TVA alors que la ventilation, elle, l'écartait :
        les 47,500 crédités étaient rendus au HT, qui passait à 1 047,500, et la ventilation
        ajoutait aux 1 000 à 19 % une opération FANTÔME de 47,500 à 0 %. Les deux étapes doivent
        reconnaître la même TVA — c'est `porte_une_base_de_tva` qui le dit, pour les deux."""
        je = self.ecriture(("Achats - A&S", 1000.0), ("TVA 19% - A&S", 190.0),
                           ("Retenue à la source sur TVA 25% - A&S", 0.0, 47.5))
        ht, ventilation = F._ht_et_ventilation(je, 1190.0)
        self.assertEqual(ht, 1000.0)
        self.assertEqual(ventilation["manque"], "")
        self.assertEqual(ventilation["operations"], [{"taux_tva": 19, "montant_ht": 1000.0}])

    def test_ce_qui_forme_une_base_est_dit_une_fois_pour_les_deux_etapes(self):
        """La retenue à la source, sur TVA ou non, n'est jamais de la TVA."""
        self.assertTrue(F.porte_une_base_de_tva("TVA 19% - A&S"))
        self.assertTrue(F.porte_une_base_de_tva("tva 7 % - A&S"))
        for compte in ("Retenue à la source sur TVA 25% - A&S", "Retenue à la source 1% - A&S",
                       "TVA 0% - A&S", "TVA suspendue - A&S", "Achats - A&S", ""):
            self.assertFalse(F.porte_une_base_de_tva(compte), compte)

    def test_une_ecriture_sans_ligne_de_TVA_reste_bloquee(self):
        """Sans TVA, rien ne dit comment répartir le HT : mieux vaut le dire que déclarer au
        hasard."""
        _, ventilation = F._ht_et_ventilation(self.ecriture(("Achats - A&S", 1310.0)), 1310.0)
        self.assertEqual(ventilation["operations"], [])
        self.assertIn("aucune ligne de TVA", ventilation["manque"])

    def test_rien_ne_part_sans_dry_run_explicite(self):
        import inspect

        self.assertIs(inspect.signature(F.emettre).parameters["dry_run"].default, True)

    def test_l_etat_ne_bascule_qu_avec_une_reference(self):
        """Sans elle, rien ne prouve qu'une déclaration est partie — et marquer « Émis » ferait
        perdre la ligne de vue pour toujours. La bascule vit dans la tâche de fond."""
        self.assertIn("if reference:", self.source(F.executer_soumission))


class TestSoumissionEnTacheDeFond(unittest.TestCase):
    """⚠️ LA SOUMISSION NE SE FAIT PAS DANS LA REQUÊTE DESK.

    La création pilote un NAVIGATEUR sur le portail — régénération de l'export puis remplissage
    du formulaire — sur un service à worker unique. Attendre dans la requête bloque l'écran
    plusieurs minutes puis se fait couper par le proxy AVANT toute réponse : la déclaration part
    et personne ne le sait. C'est ce que faisait cette fonction jusqu'au 04/09/2026, et
    l'utilisateur l'a vu tourner dans le vide sur ACC-JV-2026-00698 en production.

    `tej/emis.soumettre` réglait déjà le problème pour les factures d'achat ; on applique ici la
    même mécanique.
    """

    def source(self, fn):
        import inspect

        return inspect.getsource(fn)

    def test_la_soumission_est_mise_en_file(self):
        src = self.source(F.emettre)
        self.assertIn("frappe.enqueue(", src)
        self.assertIn('queue="long"', src)
        self.assertIn('"statut": "en file"', src)

    def test_un_depot_est_reserve_AVANT_la_mise_en_file(self):
        """Sans réservation, deux clics lanceraient deux déclarations — et c'est entre l'envoi
        et la réponse qu'un second clic coûte le plus cher."""
        src = self.source(F.emettre)
        self.assertIn("M_depot.reserver(ctx)", src)
        self.assertLess(src.index("M_depot.reserver"), src.index("frappe.enqueue"))

    def test_un_depot_en_analyse_bloque_un_second_envoi(self):
        self.assertIn("M_depot.en_cours(doc.journal_entry", self.source(F.emettre))

    def test_la_REPETITION_reste_synchrone(self):
        """Elle ne déclare rien, et son résultat n'a d'intérêt que tout de suite, sous les yeux
        de celui qui compare les montants."""
        self.assertIn("if frappe.utils.cint(dry_run):", self.source(F.emettre))

    def test_tout_echec_laisse_le_depot_incertain_jamais_libre(self):
        """⚠️ Une erreur ne prouve pas que rien n'est parti : le clic « Valider » a pu aboutir
        avant la panne. Rendre la pièce réémettable serait le geste qui déclare en double."""
        from bank_retenue_sync.tej import emis as E

        # Le classement est commun aux factures et aux écritures depuis le 12/12/2026
        # (`emis.classer_echec`) : l'écriture le délègue, puis laisse remonter l'erreur.
        src = self.source(F.executer_soumission)
        self.assertIn("E.classer_echec(depot_nom, e)", src)
        self.assertIn("raise", src)
        classement = self.source(E.classer_echec)
        self.assertIn("est_un_refus(erreur)", classement)
        # INCERTAIN est le DERNIER recours : il vient après le refus et après la preuve que rien
        # n'a été soumis, jamais avant.
        self.assertLess(classement.index("M_depot.ECHEC"), classement.rindex("M_depot.INCERTAIN"))

    def test_un_refus_du_portail_n_est_pas_une_panne(self):
        """TEJ a examiné la saisie et l'a rejetée : rien n'est parti, et laisser la pièce
        bloquée sur un « incertain » ferait courir l'utilisateur au portail pour rien."""
        from bank_retenue_sync.tej import emis as E

        self.assertIn("M_depot.REFUSE", self.source(E.classer_echec))

    def test_l_ecran_interroge_au_lieu_d_attendre(self):
        import inspect

        self.assertIn("ligne", inspect.signature(F.suivre).parameters)
        src = self.source(F.suivre)
        self.assertIn('"progression"', src)
        self.assertIn('"depot"', src)

    def test_la_synchronisation_ne_touche_jamais_une_ligne_emise(self):
        """La référence du certificat est la preuve d'une déclaration partie."""
        # Chaque ligne passe par `_remplir` (la synchronisation, et la caisse à l'enregistrement).
        self.assertIn("_remplir(c)", self.source(F.synchroniser))
        self.assertIn('if doc.statut == "Émis":', self.source(F._remplir))


class TestBoutonSurLEcriture(unittest.TestCase):
    """Le geste depuis la fiche de l'écriture — « appuyer sur le bouton et lancer l'émission »."""

    def source(self, fn):
        import inspect

        return inspect.getsource(fn)

    def test_l_etat_se_recalcule_a_la_lecture(self):
        """⚠️ Le matricule vit sur la fiche du fournisseur et le rattachement peut avoir été
        défait ailleurs. Afficher un statut mémorisé faisait annoncer « À émettre » sur une
        ligne à laquelle il manquait son fournisseur — vu en test le 04/09/2026."""
        self.assertIn("_reetat(doc)", self.source(F.etat))

    def test_une_ecriture_non_validee_n_est_pas_concernee(self):
        """Avant validation, ni le montant ni la date de la retenue ne sont définitifs."""
        self.assertIn("je.docstatus != 1", self.source(F.etat))

    def test_les_flux_automatiques_et_l_anterieur_sont_ecartes(self):
        src = self.source(F.etat)
        self.assertIn("exclue(je.cheque_no)", src)
        self.assertIn("< DEPUIS", src)

    def test_l_ecran_ne_recopie_PAS_le_matricule(self):
        """Il se corrige sur la fiche du fournisseur : deux endroits pour la même donnée
        finiraient par se contredire."""
        src = self.source(F.completer)
        self.assertNotIn("matricule=", src.split("def completer")[1].split("doc.save")[0]
                         .replace("_matricule(supplier)", ""))

    def test_completer_refuse_une_ligne_deja_emise(self):
        self.assertIn('if doc.statut == "Émis":', self.source(F.completer))

    def test_un_statut_humain_n_est_pas_ecrase(self):
        """« Ignoré » est une décision : le recalcul ne doit pas la défaire."""
        self.assertIn('doc.statut if doc.statut in ("Émis", "Ignoré")', self.source(F._reetat))


class TestLectureDeLaFacture(unittest.TestCase):
    """Extraire le fournisseur ET son matricule du scan déjà attaché à l'écriture."""

    def source(self, fn):
        import inspect

        return inspect.getsource(fn)

    def test_la_lecture_ne_cree_rien(self):
        """⚠️ Un doublon de fournisseur se paie longtemps : ses factures se répartissent sur
        deux fiches et aucun solde ne veut plus rien dire. La lecture propose, la création est
        un second geste."""
        src = self.source(F.lire_facture)
        self.assertNotIn("_supplier(", src)
        self.assertIn("ON NE CREE RIEN ICI", src)

    def test_la_creation_garde_le_garde_fou_du_doute(self):
        """`caisse_depenses._supplier` refuse quand des fiches proches existent. On ne le
        contourne pas."""
        self.assertIn("from customization_app.caisse_depenses import _supplier",
                      self.source(F.creer_fournisseur))

    def test_une_ligne_deja_emise_refuse_la_creation(self):
        self.assertIn('if doc.statut == "Émis":', self.source(F.creer_fournisseur))

    def test_fichier_ABSENT_et_AUCUN_fichier_sont_deux_messages(self):
        """⚠️ Un bench restauré depuis une sauvegarde de BASE SEULE connaît les fichiers sans
        les avoir sur disque (constaté en dev le 04/09/2026). Dire « aucune pièce jointe »
        enverrait chercher une photo qui existe pourtant."""
        src = self.source(F.lire_facture)
        self.assertIn("aucune pièce jointe sur cette écriture", src)
        self.assertIn("son fichier est introuvable", src)

    def test_le_pdf_et_l_image_sont_tous_deux_acceptes(self):
        """Les fournisseurs envoient les deux ; le lecteur sait lire l'un et l'autre."""
        src = self.source(F._scan_de)
        self.assertIn("application/pdf", src)
        self.assertIn("image/png", src)

    def test_la_longueur_du_retour_de_decrire_n_est_pas_supposee(self):
        """`_decrire` a rendu selon les versions un couple ou un tuple plus long : indexer en
        dur casserait à la prochaine évolution de la caisse."""
        self.assertIn("len(lu) > 1", self.source(F.lire_facture))


class TestChoixDeLaPieceJointe(unittest.TestCase):
    """⚠️ « LA PREMIÈRE PIÈCE JOINTE » N'EST PAS « LA FACTURE ».

    Seize écritures de dépense en portent plusieurs. Mesuré le 04/09/2026 :
      - des PAGES d'une même facture (« -p1 », « -p2 », « -p3 ») ;
      - des documents de PAIEMENT : « DETAIL DE VIREMENT.docx », « Notification de
        paiement.pdf », « Bon de paiement.pdf », « Chq de paiement » ;
      - des .docx que le modèle ne sait pas lire.

    Prendre la première venue faisait lire l'avis de virement au lieu de la facture.
    """

    def test_une_facture_bat_un_document_de_paiement(self):
        self.assertGreater(F.score_piece("Fac N° 35301-SOGEQ.pdf"),
                           F.score_piece("Fac SONEDE-Notification de paiement.pdf"))
        self.assertGreater(F.score_piece("Fac N° 00402-Patisserie TULIPE.pdf"),
                           F.score_piece("Fac Patisserie TULIP - Bon de paiement.pdf"))

    def test_la_page_1_bat_les_suivantes(self):
        """L'en-tête porte le matricule fiscal : lire la page 2 ne rend ni le nom ni le
        matricule."""
        self.assertGreater(F.score_piece("Fac N°36355-SOGEQ-p1.pdf"),
                           F.score_piece("Fac N°36355-SOGEQ-p2.pdf"))
        self.assertGreater(F.score_piece("Fac N°36355-SOGEQ-p1.pdf"),
                           F.score_piece("Fac N°36355-SOGEQ-p3.pdf"))

    def test_ce_qu_on_ne_sait_pas_lire_est_ecarte(self):
        """Envoyer un .docx au modèle ne rend rien."""
        self.assertEqual(F.score_piece("DETAIL DE VIREMENT-SOGEQ.docx"), -1)
        self.assertEqual(F.score_piece("note.txt"), -1)

    def test_les_formats_lisibles_sont_acceptes(self):
        for nom in ("facture.pdf", "facture.PNG", "facture.jpg", "facture.jpeg"):
            self.assertGreaterEqual(F.score_piece(nom), 0, nom)

    def test_le_cheque_ne_gagne_jamais(self):
        """Sur ACC-JV-2026-00698 : « facture-… » bat « …-Chq de paiement »."""
        self.assertGreater(F.score_piece("facture-ACC-JV-2026-00693877c30.pdf"),
                           F.score_piece("Fac N° 9260543 -MS TechAutomation-Chq de paiement.pdf"))

    def test_l_utilisateur_peut_trancher_lui_meme(self):
        """Le classement est une proposition, pas un verdict : l'écran laisse essayer une autre
        pièce."""
        import inspect

        self.assertIn("fichier", inspect.signature(F.lire_facture).parameters)
        self.assertIn('"pieces": pieces', inspect.getsource(F.lire_facture))


class TestDepotPourUneEcriture(unittest.TestCase):
    """⚠️ LE DÉPÔT DOIT POUVOIR POINTER UNE ÉCRITURE, PAS SEULEMENT UNE FACTURE.

    `BRS Depot TEJ.facture` était un lien vers « Purchase Invoice » et rien d'autre. Or une
    retenue se prélève aussi sur une dépense de caisse, qui ne produit pas de facture mais une
    écriture de journal. La réservation levait alors :

        LinkValidationError : Impossible de trouver Facture d'achat : ACC-JV-2026-00698

    Découvert le 05/09/2026 en voulant enregistrer, à la main, le dépôt IN260054 déjà parti sur
    le portail. La soumission asynchrone depuis une écriture n'aurait donc même pas pu commencer.
    """

    def source(self, fn):
        return inspect.getsource(fn)

    def test_le_champ_est_un_lien_dynamique(self):
        import frappe

        champ = frappe.get_meta("BRS Depot TEJ").get_field("facture")
        self.assertEqual(champ.fieldtype, "Dynamic Link")
        self.assertEqual(champ.options, "piece_type")

    def test_les_deux_natures_de_piece_sont_offertes(self):
        import frappe

        champ = frappe.get_meta("BRS Depot TEJ").get_field("piece_type")
        self.assertEqual(set((champ.options or "").split("\n")),
                         {"Purchase Invoice", "Journal Entry"})

    def test_la_reservation_declare_la_nature(self):
        """Le champ est obligatoire : sans lui, plus aucune réservation ne passerait — pas même
        celles des factures d'achat."""
        from bank_retenue_sync.tej import depot as D

        src = inspect.getsource(D)
        self.assertEqual(src.count('doc.piece_type = ctx.get("piece_type")'), 2)

    def test_le_defaut_reste_la_facture_d_achat(self):
        """Tout le code existant passe un contexte sans `piece_type` : il doit continuer de
        marcher exactement comme avant."""
        from bank_retenue_sync.tej import depot as D

        self.assertIn('ctx.get("piece_type") or "Purchase Invoice"', inspect.getsource(D))

    def test_le_contexte_d_une_ecriture_annonce_sa_nature(self):
        self.assertIn('"piece_type": "Journal Entry"', self.source(F.contexte))

    def test_la_barriere_anti_doublon_distingue_les_natures(self):
        src = self.source(F.emettre)
        self.assertIn('piece_type="Journal Entry"', src)

    def test_les_lignes_anciennes_sont_rattrapees(self):
        """Un lien dynamique sans son champ de type ne valide plus rien : les lignes déjà en
        base seraient devenues invalides au premier enregistrement."""
        import frappe

        self.assertEqual(frappe.db.count("BRS Depot TEJ",
                                         {"piece_type": ["in", ["", None]]}), 0)


class TestRapatriementDesCertificats(unittest.TestCase):
    """⚠️ LA FILE NE SAIT RIEN DU CRON, ET LE CRON NE SAIT RIEN DE LA FILE.

    `tej/emis.verifier_depots` tourne cinq fois par jour, interroge le portail et conclut les
    dépôts — mais il travaille sur `BRS Depot TEJ`, pas sur la file. Sans report, la ligne
    resterait « À émettre » alors que le certificat existe, et quelqu'un finirait par le
    redemander : deux fois la même déclaration.
    """

    def source(self, fn):
        return inspect.getsource(fn)

    def test_seuls_les_depots_d_ECRITURE_sont_rapatries(self):
        """Ceux des factures d'achat ont leur propre chemin ; les toucher ici les écraserait."""
        src = self.source(F.rapatrier_certificats)
        self.assertIn('"piece_type": "Journal Entry"', src)
        self.assertIn("M_depot.GENERE", src)

    def test_une_ligne_deja_a_jour_n_est_pas_reecrite(self):
        self.assertIn('ligne.certificat == d.reference', self.source(F.rapatrier_certificats))

    def test_rien_ne_bascule_sans_reference(self):
        """Sans elle, rien ne prouve qu'un certificat existe."""
        self.assertIn("if not d.reference", self.source(F.rapatrier_certificats))

    def test_le_rapatriement_precede_la_synchronisation(self):
        """Une ligne déjà certifiée ne doit pas être reproposée à l'émission le temps d'une
        boucle."""
        src = self.source(F.synchroniser)
        self.assertLess(src.index("rapatrier_certificats()"), src.index("for c in candidates"))

    def test_l_ecran_le_fait_aussi_avant_de_repondre(self):
        """Le cron a pu conclure entre deux interrogations : sinon la fenêtre tournerait
        indéfiniment sur un certificat déjà généré."""
        self.assertIn("rapatrier_certificats()", self.source(F.suivre))


class TestCertificatPoseSurLaBonnePiece(unittest.TestCase):
    """⚠️ LE DOCTYPE ÉTAIT ÉCRIT EN DUR DANS L'ATTACHEMENT DU PDF.

    Pour une retenue prélevée en caisse, le certificat serait parti se poser sur une facture
    d'achat qui n'existe pas — et l'écriture serait restée sans justificatif, le seul document
    qui prouve la retenue au contrôle fiscal.
    """

    def test_l_attachement_accepte_la_nature_de_la_piece(self):
        from bank_retenue_sync.tej import emis as E

        self.assertIn("piece_type", inspect.signature(E.attacher_pdf).parameters)
        self.assertIn("pdf.attacher({\"reference\": reference}, contenu, piece_type, facture)",
                      inspect.getsource(E.attacher_pdf))

    def test_la_recherche_du_certificat_aussi(self):
        """Chercher au mauvais endroit le déclarerait absent et inviterait à le réémettre."""
        from bank_retenue_sync.tej import emis as E

        self.assertIn("piece_type", inspect.signature(E._certificat_attache).parameters)

    def test_le_suivi_transmet_la_nature_du_depot(self):
        """Deux chemins concluent désormais un dépôt `genere` — la route de statut et le repli sur
        l'export du portail — et un seul attachement les sert : la nature de la pièce traverse le
        suivi jusqu'à lui, sinon le certificat se poserait sur une facture qui n'existe pas."""
        from bank_retenue_sync.tej import emis as E

        self.assertIn("_conclure_genere(nom, facture, piece_type,",
                      inspect.getsource(E._suivre_depot))
        # `suivre_depot` enveloppe ce suivi (sortie d'un doute prouvé sans objet) et lui passe
        # la ligne entière, nature de la pièce comprise.
        self.assertIn("_suivre_depot(ligne, lire_export)", inspect.getsource(E.suivre_depot))
        self.assertIn("attacher_pdf(facture, reference, piece_type)",
                      inspect.getsource(E._conclure_genere))
        self.assertIn('ligne.get("piece_type") or "Purchase Invoice"',
                      inspect.getsource(E._repli_export))

    def test_le_cron_lit_la_nature_de_la_piece_sur_le_depot(self):
        """⚠️ ABSENTE DES CHAMPS LUS, ELLE VALAIT « Purchase Invoice » PAR DÉFAUT : le PDF d'une
        retenue prélevée en caisse partait se poser sur une facture d'achat inexistante, et
        l'écriture restait sans justificatif."""
        from bank_retenue_sync.tej import depot as M_depot

        for fn in (M_depot.ouverts, M_depot.incertains):
            self.assertIn('"piece_type"', inspect.getsource(fn), fn.__name__)

    def test_le_defaut_reste_la_facture_d_achat(self):
        from bank_retenue_sync.tej import emis as E

        self.assertEqual(inspect.signature(E.attacher_pdf).parameters["piece_type"].default,
                         "Purchase Invoice")

    def test_un_certificat_genere_sur_le_champ_ramene_son_pdf_sur_l_ecriture(self):
        """Le cron ne relit que les dépôts `en_analyse` et `incertain` : un dépôt conclu
        `genere` à la soumission n'est jamais réexaminé, et le certificat resterait chez TEJ.
        `tej/emis.executer_soumission` le fait pour les factures ; l'écriture y a droit aussi."""
        src = inspect.getsource(F.executer_soumission)
        self.assertIn('E.attacher_pdf(doc.journal_entry, reference, "Journal Entry")', src)
        self.assertIn('if res.get("statut") == "soumis" and reference:', src)

    def test_un_pdf_manque_ne_remet_pas_la_reference_en_cause(self):
        """Le certificat EXISTE chez TEJ : échouer sur le PDF ne doit pas laisser croire le
        contraire. La bascule « Émis » précède l'attachement."""
        src = inspect.getsource(F.executer_soumission)
        self.assertLess(src.index('doc.statut = "Émis"'), src.index("E.attacher_pdf("))
        self.assertIn("frappe.log_error(", src)


class TestLeCronRapatrieAussi(unittest.TestCase):
    """La file ne sait rien des dépôts. Sans report depuis le cron, une ligne restait sur un
    numéro de dépôt jusqu'à ce que quelqu'un ouvre l'écran — seul autre endroit qui rapatrie."""

    def test_le_cron_des_depots_rapatrie_la_file(self):
        from bank_retenue_sync.tasks import daily

        src = inspect.getsource(daily.depots_tej)
        self.assertIn("emis_journal.rapatrier_certificats()", src)
        self.assertLess(src.index("emis.verifier_depots()"),
                        src.index("emis_journal.rapatrier_certificats()"))


class TestReconstitutionDUnDepot(unittest.TestCase):
    """Le cas ACC-JV-2026-00698 : dépôt IN260054 chez TEJ, rien en base, certificat jamais revenu."""

    def source(self):
        return inspect.getsource(F.reconstituer_depot)

    def test_rien_n_est_soumis(self):
        src = self.source()
        self.assertNotIn("emettre(", src)
        self.assertNotIn("enqueue", src)

    def test_le_depot_dit_sa_nature_et_son_numero(self):
        src = self.source()
        self.assertIn('depot.piece_type = "Journal Entry"', src)
        self.assertIn("depot.numero_depot = numero_depot", src)
        self.assertIn("depot.statut = M_depot.EN_ANALYSE", src)

    def test_le_beneficiaire_est_normalise(self):
        self.assertIn("M.normaliser(doc.matricule", self.source())

    def test_un_depot_existant_n_est_pas_double(self):
        src = self.source()
        self.assertIn("if existants:", src)
        self.assertLess(src.index("if existants:"), src.index("frappe.new_doc("))

    def test_le_circuit_nominal_conclut(self):
        src = self.source()
        self.assertIn("E.suivre_depot(", src)
        self.assertIn("rapatrier_certificats()", src)
        self.assertLess(src.index("E.suivre_depot("), src.index("rapatrier_certificats()"))


class TestPastilleEnVueListe(unittest.TestCase):
    """La pastille de la liste des écritures : l'état se lit sans ouvrir (05/09/2026)."""

    def test_la_ligne_de_file_donne_les_trois_etats_propres(self):
        lignes = [{"journal_entry": "JE-1", "statut": "À émettre", "certificat": "", "note": ""},
                  {"journal_entry": "JE-2", "statut": "Incomplet", "certificat": "",
                   "note": "fournisseur non rattaché"},
                  {"journal_entry": "JE-3", "statut": "Émis", "certificat": "REF-3", "note": ""},
                  {"journal_entry": "JE-4", "statut": "Ignoré", "certificat": "", "note": ""}]
        vues = F._vues(lignes, [], [])
        self.assertEqual(vues["JE-1"]["statut"], "a_emettre")
        self.assertEqual(vues["JE-2"]["statut"], "incomplet")
        self.assertEqual(vues["JE-2"]["message"], "fournisseur non rattaché")
        self.assertEqual(vues["JE-3"], {"statut": "emis", "reference": "REF-3", "message": ""})
        self.assertNotIn("JE-4", vues, "une écriture ignorée ne dit rien : c'est un choix")

    def test_le_dernier_depot_l_emporte_sur_la_ligne(self):
        """Le cas ACC-JV-2026-00698 : la ligne disait « Émis » sur un numéro de dépôt, alors
        que ce qui comptait était le dépôt en analyse."""
        lignes = [{"journal_entry": "JE-1", "statut": "À émettre", "certificat": "", "note": ""}]
        depots = [{"name": "DEP-1", "facture": "JE-1", "statut": "refuse", "numero_depot": "",
                   "reference": "", "message": "refusé"},
                  {"name": "DEP-2", "facture": "JE-1", "statut": "en_analyse",
                   "numero_depot": "IN260054", "reference": "", "message": ""}]
        vue = F._vues(lignes, depots, [])["JE-1"]
        self.assertEqual(vue["statut"], "en_analyse")
        self.assertEqual(vue["numero"], "IN260054")

    def test_le_pdf_attache_prime_sur_tout(self):
        """Il est la mémoire du certificat : s'il est là, le certificat existe."""
        depots = [{"name": "DEP-1", "facture": "JE-1", "statut": "incertain",
                   "numero_depot": "", "reference": "", "message": "?"}]
        fichiers = [{"attached_to_name": "JE-1", "file_url": "/private/files/x.pdf",
                     "file_name": "certificat_ras_66112962-a981-4f4c-9a53-233c466fe0d747ffd1.pdf"}]
        vue = F._vues([], depots, fichiers)["JE-1"]
        self.assertEqual(vue["statut"], "emis")
        self.assertEqual(vue["reference"], "66112962-a981-4f4c-9a53-233c466fe0d747ffd1")

    def test_la_liste_lit_localement_et_en_lot(self):
        src = inspect.getsource(F.etats)
        self.assertIn('frappe.has_permission("Journal Entry", "read")', src)
        self.assertIn('"piece_type": "Journal Entry"', src)
        self.assertNotIn("start_job", src)
        self.assertNotIn("interroger", src)
        self.assertNotIn("_reetat", src, "une décoration ne recalcule pas les statuts")

    def test_la_liste_des_ecritures_est_branchee(self):
        from bank_retenue_sync import hooks

        self.assertEqual(hooks.doctype_list_js.get("Journal Entry"),
                         "public/js/journal_entry_list.js")


class TestControleSaisie(unittest.TestCase):
    """Partir du PAIEMENT (30/10/2026). Modèle : chèque 4001060, Ste HEDI RIAHI — facture
    4 713,400 TTC, chèque émis à 4 666,266 (net de 1 %), écriture passée au brut faute de
    retenue proposée ; écart −47,134 à l'identification bancaire."""

    def test_la_retenue_se_deduit_du_montant_paye(self):
        self.assertEqual(D.retenue_deduite(4713.4, 4666.266), 47.134)

    def test_un_paiement_qui_n_est_pas_un_net_ne_deduit_rien(self):
        self.assertIsNone(D.retenue_deduite(100.0, 100.0))
        self.assertIsNone(D.retenue_deduite(100.0, 150.0))
        self.assertIsNone(D.retenue_deduite(100.0, 0))

    def test_plausible_sur_le_ttc_hors_timbre_ou_brut(self):
        self.assertTrue(D.retenue_plausible(4713.4, 47.134))
        # Chèque 4001053 (SOUTD) : 16,129 sur 1 613,969 TTC avec timbre de 1 DT.
        self.assertTrue(D.retenue_plausible(1613.969, 16.129, timbre=1.0))
        # Timbre présent sur la facture mais non lu : l'assiette TTC − 1 reste admise.
        self.assertTrue(D.retenue_plausible(1613.969, 16.13))

    def test_pas_plausible_quand_ce_n_est_pas_le_taux(self):
        self.assertFalse(D.retenue_plausible(4891.0, 4049.9))      # chèque 4001056 : 841,100 payés
        self.assertFalse(D.retenue_plausible(1613.969, 17.131))
        self.assertFalse(D.retenue_plausible(1613.969, 0))

    def test_le_paiement_net_donne_la_retenue_sans_alerte(self):
        c = D.controle("Facture d'achat", 4713.4, paye=4666.266)
        self.assertEqual((c["retenue"], c["net"], c["origine"]), (47.134, 4666.266, "paiement"))
        self.assertTrue(c["assujettie"])
        self.assertFalse(c["alerte_sans_retenue"])
        self.assertEqual(c["avertissements"], [])

    def test_le_paiement_prime_sur_la_retenue_saisie(self):
        c = D.controle("Facture d'achat", 4713.4, retenue=10.0, paye=4666.266)
        self.assertEqual(c["retenue"], 47.134)

    def test_sans_rien_c_est_la_proposition(self):
        c = D.controle("Facture d'achat", 4713.4)
        self.assertEqual((c["retenue"], c["origine"]), (47.134, "proposition"))

    def test_assujettie_sans_retenue_declenche_l_alerte(self):
        """C'est exactement le cas 4001060 : « 0 » envoyé par défaut, écriture au brut."""
        c = D.controle("Facture d'achat", 4713.4, retenue=0)
        self.assertTrue(c["alerte_sans_retenue"])
        self.assertEqual(c["retenue"], 0.0)
        self.assertEqual(len(c["avertissements"]), 1)
        self.assertIn("aucune retenue", c["avertissements"][0])

    def test_un_paiement_qui_n_est_pas_un_pour_cent_est_signale_sans_bloquer(self):
        """Chèque 4001056 (MAYAR) : 841,100 payés sur 4 891,000 — ce n'est pas une retenue."""
        c = D.controle("Dépense avec facture", 4891.0, paye=841.1)
        self.assertEqual(c["retenue"], 4049.9)
        self.assertFalse(c["alerte_sans_retenue"])
        self.assertEqual(len(c["avertissements"]), 1)
        self.assertIn("n'est pas", c["avertissements"][0])

    def test_un_paiement_superieur_au_ttc_est_signale(self):
        c = D.controle("Facture d'achat", 100.0, paye=150.0)
        self.assertEqual(c["retenue"], 0.0)
        self.assertFalse(c["alerte_sans_retenue"])          # 100 DT : sous le seuil
        self.assertIn("dépasse", c["avertissements"][0])

    def test_une_depense_non_facturee_n_est_jamais_alertee(self):
        c = D.controle("Dépense non facturée", 3000.0)
        self.assertEqual(c["retenue"], 0.0)
        self.assertFalse(c["assujettie"])
        self.assertFalse(c["alerte_sans_retenue"])
        self.assertEqual(c["avertissements"], [])

    def test_le_timbre_sort_de_l_assiette_de_la_proposition(self):
        c = D.controle("Facture d'achat", 4595.022, timbre=1.0)
        self.assertEqual(c["retenue"], 45.94)      # JEGHAM FA-2026-0153


class TestLignePrepareeALEnregistrement(unittest.TestCase):
    """La caisse prépare la ligne du certificat dès l'enregistrement, fournisseur rattaché (10/12/2026).
    Cas réel : LA TOLERIE MODERNE — sans fiche, la ligne attendait « Incomplet »."""

    def setUp(self):
        from types import SimpleNamespace
        from unittest import mock

        self.mock = mock
        self.c = SimpleNamespace(name="ACC-JV-2026-09999", posting_date="2026-12-10", cheque_no="",
                                 total_debit=1775.885, retenue=17.749,
                                 user_remark="Tôlerie\nFournisseur : LA TOLERIE MODERNE\nFacture n° 125\n"
                                             "Retenue à la source achat : 17.749 sur 1775.885 TTC")
        self.doc = SimpleNamespace(supplier=None, numero_facture=None, statut="Incomplet", flags=SimpleNamespace(),
                                   save=mock.Mock())
        mock.patch.object(F.frappe, "new_doc", return_value=self.doc, create=True).start()
        mock.patch.object(F, "_matricule", side_effect=lambda s: "1234567A/M/000" if s else "").start()
        self.addCleanup(mock.patch.stopall)

    def _existe(self, supplier_existe=True):
        return self.mock.patch.object(F.frappe.db, "exists", create=True,
                                      side_effect=lambda dt, nom=None: dt == "Supplier" and supplier_existe)

    def test_la_fiche_de_la_caisse_est_rattachee_et_la_ligne_est_a_emettre(self):
        with self._existe(), self.mock.patch.object(F, "candidates", return_value=[self.c]) as cand, \
                self.mock.patch.object(F, "_fournisseur", return_value=(None, "", "")):
            self.assertEqual(F.preparer_ligne(self.c.name, supplier="TOLERIE MODERNE SARL"), "creee")
        cand.assert_called_once_with(journal_entry=self.c.name)
        self.assertEqual(self.doc.supplier, "TOLERIE MODERNE SARL")
        self.assertEqual(self.doc.numero_facture, "125")
        self.assertEqual(self.doc.statut, "À émettre")
        self.doc.save.assert_called_once()

    def test_sans_fiche_la_ligne_reste_incomplete(self):
        with self._existe(False), self.mock.patch.object(F, "candidates", return_value=[self.c]), \
                self.mock.patch.object(F, "_fournisseur", return_value=(None, "", "")):
            F.preparer_ligne(self.c.name, supplier=None)
        self.assertIsNone(self.doc.supplier)
        self.assertEqual(self.doc.statut, "Incomplet")

    def test_une_ecriture_sans_retenue_n_a_pas_de_ligne(self):
        with self.mock.patch.object(F, "candidates", return_value=[]):
            self.assertIsNone(F.preparer_ligne("ACC-JV-2026-00001", supplier="X"))
        self.doc.save.assert_not_called()

    def test_la_synchronisation_ne_commite_qu_elle(self):
        self.assertNotIn("db.commit", inspect.getsource(F.preparer_ligne))
        self.assertNotIn("db.commit", inspect.getsource(F._remplir))
        self.assertIn("frappe.db.commit()", inspect.getsource(F.synchroniser))
