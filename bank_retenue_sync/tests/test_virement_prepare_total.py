"""Cartes carburant Total : virement BIAT préparé par le robot, validé sur le téléphone — règles pures (22/12/2026)."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from bank_retenue_sync.carburant import ordre as O
from bank_retenue_sync.carburant import total as T

RIB = "08008000671000100468"
C201, C300 = "700000000000000201", "700000000000000300"
MAINTENANT = datetime(2026, 12, 23, 14, 0)
REGLE = {"seuil": 100.0, "montant": 300.0}


def carte(numero=C300, solde=3.0, statut=None, le=None, montant=300.0, ordre=None):
    return {"name": numero, "numero": numero, "valide": 1, "suivie": 1, "etat_portail": "VALID", "solde": solde,
            "solde_le": "2026-12-23 13:50:00", "ordre_statut": statut, "ordre_le": le, "ordre_montant": montant if statut else None,
            "ordre_virement": ordre}


def ordre(ident="o-1", statut="ENTERED", banque="", motif="Recharge carte 000300", cree="2026-12-23T12:51:00.123456789Z",
          compte=RIB, montant=300.0, reference=None):
    return {"ordre": ident, "statut": statut, "statut_banque": banque, "cree_le": cree, "reference": reference,
            "compte_beneficiaire": compte, "montant": montant, "motif": motif, "a_approuver": statut == "ENTERED"}


def recharge(carte=C300, quand="2026-12-23 15:00:00", etat="Rechargée", demande="993000"):
    return {"demande": demande, "carte": carte, "date_demande": quand, "mode": "Virement", "montant": 300.0, "etat": etat,
            "etat_demande": "Traitée" if etat == "Rechargée" else etat}


class TestVerdictAvecVirementPrepare(unittest.TestCase):
    """JAMAIS DEUX VIREMENTS POUR LA MÊME RECHARGE."""

    def niveau(self, c, recharges=(), maintenant=MAINTENANT):
        return T.verdict(c, REGLE, list(recharges), maintenant)["niveau"]

    def test_sans_virement_la_carte_est_a_recharger(self):
        self.assertEqual(self.niveau(carte()), "a_recharger")
        self.assertEqual(self.niveau(carte(solde=150.0)), "ok")

    def test_un_virement_qui_attend_la_validation_retient_sans_limite_de_duree(self):
        c = carte(statut="a_approuver", le=MAINTENANT - timedelta(hours=1))
        v = T.verdict(c, REGLE, [], MAINTENANT)
        self.assertEqual(v["niveau"], "a_approuver")
        self.assertIn("MyBIAT Corporate", v["texte"])
        self.assertEqual(v["montant"], 300.0)
        self.assertEqual(self.niveau(carte(statut="a_approuver", le=MAINTENANT - timedelta(days=40))), "a_approuver")

    def test_un_virement_valide_retient_jusqu_a_la_recharge(self):
        c = carte(statut="execute", le=MAINTENANT - timedelta(hours=2))
        self.assertEqual(self.niveau(c), "virement_parti")
        self.assertIn("prochain relevé", T.verdict(c, REGLE, [], MAINTENANT)["texte"])
        tard = carte(statut="execute", le=MAINTENANT - timedelta(days=6))
        self.assertIn("voir avec Total", T.verdict(tard, REGLE, [], MAINTENANT)["texte"])
        # la demande déposée prend le relais (recharge en cours), puis la recharge faite libère la carte
        self.assertEqual(self.niveau(c, [recharge(etat="Déposée", quand="2026-12-23 13:00:00")]), "en_cours")
        self.assertEqual(self.niveau(c, [recharge(quand="2026-12-23 13:00:00")]), "a_recharger")
        # une recharge d'AVANT ce virement ne compte pas pour lui
        self.assertEqual(self.niveau(c, [recharge(quand="2026-12-12 10:00:00")]), "virement_parti")
        self.assertEqual(self.niveau(c, [recharge(carte=C201, quand="2026-12-23 13:00:00")]), "virement_parti")
        self.assertEqual(self.niveau(carte(statut="execute", le=MAINTENANT - timedelta(days=31))), "a_recharger")

    def test_une_preparation_sans_nouvelles_devient_a_verifier(self):
        self.assertEqual(self.niveau(carte(statut="en_preparation", le=MAINTENANT - timedelta(minutes=5))), "en_preparation")
        self.assertEqual(self.niveau(carte(statut="en_preparation", le=MAINTENANT - timedelta(hours=2))), "a_verifier")
        self.assertEqual(self.niveau(carte(statut="incertain", le=MAINTENANT - timedelta(days=1))), "a_verifier")
        self.assertEqual(self.niveau(carte(statut="incertain", le=MAINTENANT - timedelta(days=6))), "a_recharger")

    def test_un_refus_ou_un_incident_ne_retient_pas(self):
        self.assertEqual(self.niveau(carte(statut="refuse", le=MAINTENANT - timedelta(hours=1))), "a_recharger")
        self.assertEqual(self.niveau(carte(statut="erreur", le=MAINTENANT - timedelta(hours=1))), "a_recharger")

    def test_un_solde_suffisant_efface_tout(self):
        self.assertEqual(self.niveau(carte(solde=303.0, statut="execute", le=MAINTENANT - timedelta(hours=2))), "ok")

    def test_un_virement_a_valider_est_rappele(self):
        self.assertTrue(T.doit_alerter("a_approuver", None, MAINTENANT))
        self.assertFalse(T.doit_alerter("a_approuver", MAINTENANT - timedelta(hours=5), MAINTENANT))
        self.assertTrue(T.doit_alerter("a_approuver", MAINTENANT - timedelta(days=2), MAINTENANT))
        self.assertTrue(T.doit_alerter("a_verifier", None, MAINTENANT))
        self.assertFalse(T.doit_alerter("virement_parti", None, MAINTENANT))
        self.assertFalse(T.doit_alerter("en_preparation", None, MAINTENANT))

    def test_le_titre_de_l_alerte_dit_le_plus_pressant(self):
        self.assertEqual(T.sujet_alerte([{"niveau": "a_recharger", "montant": 300.0}]), "300,000 DT à virer")
        self.assertIn("2 virements", T.sujet_alerte([{"niveau": "a_recharger", "montant": 300.0}, {"niveau": "a_recharger", "montant": 300.0}]))
        self.assertIn("à valider", T.sujet_alerte([{"niveau": "a_approuver", "montant": 300.0}, {"niveau": "bloquee"}]))
        self.assertIn("à vérifier", T.sujet_alerte([{"niveau": "a_verifier", "montant": 300.0}]))
        self.assertEqual(T.sujet_alerte([{"niveau": "bloquee"}]), "carte bloquée")


class TestOrdresDeMyBIAT(unittest.TestCase):
    CARTES = [carte(C201, solde=139.0), carte(C300)]

    def test_le_compte_du_virement_est_le_compte_biat_de_total(self):
        self.assertEqual(O.rib_biat_de_total(), RIB)

    def test_l_etat_d_un_ordre_en_un_mot(self):
        self.assertEqual(O.statut_de(ordre()), "a_approuver")
        self.assertEqual(O.statut_de(ordre(statut="PROCESSED", banque="PROCESSED")), "execute")
        self.assertEqual(O.statut_de(ordre(statut="PROCESSED", banque="ONGOING_TRANSFER")), "execute")
        self.assertEqual(O.statut_de(ordre(statut="REJECTED")), "refuse")
        self.assertEqual(O.statut_de(ordre(statut="CANCELLED")), "refuse")
        self.assertEqual(O.statut_de(ordre(statut="ENTERED", banque="REJECTED")), "refuse")
        self.assertEqual(O.statut_de({}), "a_approuver")           # inconnu : on attend, on ne refait pas

    def test_l_heure_de_mybiat_passe_a_l_heure_du_site(self):
        self.assertEqual(O.instant("2026-12-22T11:24:30.640524500Z", "Africa/Tunis"), datetime(2026, 12, 22, 12, 24, 30))
        self.assertIsNone(O.instant(None, "Africa/Tunis"))
        self.assertIsNone(O.instant("hier", "Africa/Tunis"))

    def test_l_ordre_d_une_carte_se_reconnait_au_compte_et_au_motif(self):
        ordres = [ordre("vieux", "PROCESSED", "PROCESSED", cree="2026-12-12T09:00:00Z"), ordre("neuf"),
                  ordre("autre-carte", motif="Recharge carte 000201 SOCIETE"),
                  ordre("fournisseur", motif="Facture 000300", compte="11022000127700278811"),
                  ordre("muet", motif="Recharge carburant")]
        self.assertEqual(O.ordre_de_la_carte(self.CARTES[1], ordres, self.CARTES)["ordre"], "neuf")
        self.assertEqual(O.ordre_de_la_carte(self.CARTES[0], ordres, self.CARTES)["ordre"], "autre-carte")
        self.assertIsNone(O.ordre_de_la_carte(self.CARTES[1], ordres[3:], self.CARTES))

    def test_ce_qu_on_retient_d_un_ordre(self):
        lu = O.lecture(ordre(statut="PROCESSED", banque="PROCESSED", reference="FT26357000000001"), "Africa/Tunis")
        self.assertEqual((lu["ordre_virement"], lu["ordre_statut"], lu["ordre_montant"]), ("o-1", "execute", 300.0))
        self.assertEqual(lu["ordre_le"], datetime(2026, 12, 23, 13, 51, 0))       # à la seconde
        self.assertIn("FT26357000000001", lu["ordre_detail"])
        self.assertIn("MyBIAT Corporate", O.lecture(ordre(), "Africa/Tunis")["ordre_detail"])

    def test_la_fiche_ne_recule_jamais_vers_un_ordre_plus_ancien(self):
        neuf = O.lecture(ordre(), "Africa/Tunis")                                  # créé à 13:51 (Tunis)
        self.assertTrue(O.a_reprendre(carte(), neuf))                              # fiche vierge
        self.assertTrue(O.a_reprendre(carte(statut="en_preparation", le=datetime(2026, 12, 23, 13, 50)), neuf))
        self.assertFalse(O.a_reprendre(carte(statut="en_preparation", le=datetime(2026, 12, 23, 14, 30)), neuf))
        memes = carte(statut="a_approuver", le=neuf["ordre_le"], ordre="o-1")
        memes["ordre_detail"] = neuf["ordre_detail"]
        self.assertFalse(O.a_reprendre(memes, neuf))                               # rien de neuf
        valide = O.lecture(ordre(statut="PROCESSED", banque="PROCESSED"), "Africa/Tunis")
        self.assertTrue(O.a_reprendre(memes, valide))                              # même ordre, validé depuis
        self.assertFalse(O.a_reprendre(carte(), {**neuf, "ordre_le": None}))

    def test_le_passage_automatique_respecte_un_refus(self):
        self.assertTrue(O.peut_preparer_seul(carte(), MAINTENANT))
        self.assertFalse(O.peut_preparer_seul(carte(statut="refuse", le=MAINTENANT - timedelta(days=1)), MAINTENANT))
        self.assertTrue(O.peut_preparer_seul(carte(statut="refuse", le=MAINTENANT - timedelta(days=6)), MAINTENANT))
        self.assertFalse(O.peut_preparer_seul(carte(statut="erreur", le=MAINTENANT - timedelta(hours=7)), MAINTENANT))
        self.assertTrue(O.peut_preparer_seul(carte(statut="erreur", le=MAINTENANT - timedelta(hours=21)), MAINTENANT))

    def test_un_job_echoue_se_range_en_incident_ou_en_doute(self):
        self.assertEqual(O.issue_du_job("job jb_1 failed : BiatVirementIncertain: soumission partie mais ordre introuvable")[0], "incertain")
        self.assertEqual(O.issue_du_job(TimeoutError("job jb_1 toujours 'running' apres 600s"))[0], "incertain")
        statut, detail = O.issue_du_job("job jb_1 failed : plafond du jour atteint : 1500 DT deja ordonnes")
        self.assertEqual(statut, "erreur")
        self.assertTrue(detail.startswith("Rien n’est parti : plafond du jour"))


class TestMessageRaven(unittest.TestCase):
    """« Lorsque le robot a créé des virements à valider, je peux avoir des notifications sur Raven » (26/12/2026)."""

    @staticmethod
    def ligne(montant=300.0, statut="a_approuver", carte="000300", detail=""):
        return {"carte": carte, "montant": montant, "motif": "Recharge carte %s" % carte, "statut": statut, "detail": detail}

    def test_un_virement_a_valider_le_montant_d_abord(self):
        t = O.texte_raven([self.ligne()], "https://site/app/cartes-carburant")
        self.assertTrue(t.startswith("🏦 **Virement de %s DT à valider**" % T.dt(300.0)))
        self.assertIn("MyBIAT Corporate", t)
        self.assertIn("(https://site/app/cartes-carburant)", t)
        self.assertTrue(O.texte_raven([self.ligne()], "u", rappel=True).startswith("⏳"))

    def test_plusieurs_virements_un_par_carte(self):
        t = O.texte_raven([self.ligne(), self.ligne(200.0, carte="000201")], "u")
        self.assertIn("2 virements à valider", t)
        self.assertEqual(t.count("\n- "), 2)

    def test_incident_et_doute_sont_dits(self):
        self.assertIn("non préparé", O.texte_raven([self.ligne(statut="erreur", detail="Rien n’est parti")], "u"))
        self.assertIn("à vérifier", O.texte_raven([self.ligne(statut="incertain")], "u"))
        self.assertIn("à vérifier", O.texte_raven([self.ligne(statut="a_verifier")], "u"))

    def test_rien_a_faire_pas_de_message(self):
        self.assertEqual(O.texte_raven([self.ligne(statut="execute")], "u"), "")
        self.assertEqual(O.texte_raven([], "u"), "")


if __name__ == "__main__":
    unittest.main()
