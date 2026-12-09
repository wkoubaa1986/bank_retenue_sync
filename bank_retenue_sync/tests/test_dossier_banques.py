"""La BIAT dans la Facturation mensuelle : onglet « Mouvements bancaires » et classeur du dossier.

Jusqu'au 09/12/2026, ce volet ne lisait que Zitouna (`registry.filtre_banque()` sans argument) :
remises de cheques, cartes, versements et frais BIAT ne partaient pas chez le comptable, et la
colonne Règlement d'une remise BIAT ne nommait ni les clients ni les factures (les reglements
etaient cherches sur le compte Zitouna).

⚠️ AVEC UN FAUX `frappe`. Ces tests appellent les fonctions pour de vrai et regardent QUELLE banque
est lue et QUELLES feuilles sortent — sans base. A lancer dans le contexte du site (les arrondis
`flt` de Frappe rendent 0 hors site), un module a la fois.
"""
import unittest
from unittest import mock

import frappe

from bank_retenue_sync.api import cloture
from bank_retenue_sync.bank import registry
from bank_retenue_sync.encaissement import pending
from bank_retenue_sync.facturation import dossier, reglement


def _nu(fn):
    """La fonction sous `@frappe.whitelist` (son validateur lit `frappe.local`)."""
    return getattr(fn, "__wrapped__", fn)


def _mvt(banque, jour, cle, statut="Identifie", sens="Credit", montant=100.0):
    return {"banque": banque, "date": jour, "cle": cle, "name": cle, "operation": "op " + cle,
            "reference": "REF" + cle, "debit": montant if sens == "Debit" else 0.0,
            "credit": montant if sens == "Credit" else 0.0, "montant": montant, "sens": sens,
            "statut": statut, "ecart": 0.0}


NOVEMBRE = [
    _mvt("Zitouna", "2026-11-03", "Z1"),
    _mvt("Zitouna", "2026-11-20", "Z2", statut="Orphelin", sens="Debit"),
    _mvt("BIAT", "2026-11-12", "B1"),
    _mvt("BIAT", "2026-11-26", "B2", statut="A verifier", sens="Debit", montant=25.0),
    _mvt("BIAT", "2026-11-27", "B3", statut="Orphelin"),
    _mvt("Zitouna", "2026-10-30", "Z0"),
]


def _retenu(m, filters):
    """Le filtre `get_all` du registre, tel que la base l'appliquerait : mois et banque."""
    for champ, valeur in (filters or {}).items():
        if isinstance(valeur, list) and valeur and valeur[0] == "between":
            debut, fin = valeur[1]
            if not (debut <= m[champ] <= fin):
                return False
        elif m.get(champ) != valeur:
            return False
    return True


class FauxDb:
    def __init__(self, mouvements):
        self.mouvements = mouvements

    def get_all(self, doctype, filters=None, fields=None, pluck=None, **kw):
        lignes = [m for m in self.mouvements if _retenu(m, filters)]
        if pluck:
            return sorted({m["banque"] for m in lignes})
        return [frappe._dict(m) for m in lignes]

    def sql(self, requete, valeurs=None, as_dict=False):
        if "group by banque" in requete:
            debut, fin = valeurs
            par_banque = {}
            for m in self.mouvements:
                if debut <= m["date"] <= fin:
                    c = par_banque.setdefault(m["banque"], {"banque": m["banque"], "total": 0,
                                                            "a_traiter": 0})
                    c["total"] += 1
                    c["a_traiter"] += m["statut"] in ("Orphelin", "A verifier")
            return [frappe._dict(c) for c in par_banque.values()]
        if "max(`date`)" in requete:
            (banque,) = valeurs
            return [[max((m["date"] for m in self.mouvements if m["banque"] == banque),
                         default=None)]]
        raise AssertionError("requete inattendue : %s" % requete)


class FauxFrappe:
    """Ce que touchent `get_banque` et `_feuilles_banque` : la base, les roles, les utilitaires."""

    def __init__(self, mouvements):
        self.db = FauxDb(mouvements)
        self.get_all = self.db.get_all
        self.utils = frappe.utils
        self._dict = frappe._dict

    def only_for(self, roles):
        return None


class TestFeuillesDuClasseur(unittest.TestCase):
    """Le classeur « Identification Bancaire » : une feuille par banque."""

    def _feuilles(self, mouvements, mois="2026-11"):
        lues = []

        def details(lignes, banque=None):
            lues.append((banque, sorted(l["cle"] for l in lignes)))
            return {}

        with mock.patch.object(dossier, "frappe", FauxFrappe(mouvements)), \
                mock.patch.object(reglement, "details_par_mouvement", side_effect=details):
            return dossier._feuilles_banque(mois), lues

    def test_zitouna_et_biat_ont_chacune_leur_feuille(self):
        feuilles, _ = self._feuilles(NOVEMBRE)
        self.assertEqual([t for t, _ in feuilles], ["Banque Zitouna", "Banque BIAT"])

    def test_chaque_feuille_ne_porte_que_sa_banque_et_son_mois(self):
        feuilles, _ = self._feuilles(NOVEMBRE)
        par_titre = dict(feuilles)
        self.assertEqual([l[2] for l in par_titre["Banque Zitouna"][1:]], ["REFZ1", "REFZ2"])
        self.assertEqual([l[2] for l in par_titre["Banque BIAT"][1:]],
                         ["REFB1", "REFB2", "REFB3"])

    def test_le_reglement_de_chaque_feuille_est_cherche_dans_sa_banque(self):
        _, lues = self._feuilles(NOVEMBRE)
        self.assertEqual(lues, [("Zitouna", ["Z1", "Z2"]), ("BIAT", ["B1", "B2", "B3"])])

    def test_un_mois_sans_biat_ne_porte_pas_d_onglet_biat_vide(self):
        feuilles, _ = self._feuilles(NOVEMBRE, mois="2026-10")
        self.assertEqual([t for t, _ in feuilles], ["Banque Zitouna"])

    def test_zitouna_garde_sa_feuille_meme_vide(self):
        feuilles, _ = self._feuilles([m for m in NOVEMBRE if m["banque"] == "BIAT"])
        self.assertEqual([t for t, _ in feuilles], ["Banque Zitouna", "Banque BIAT"])
        self.assertEqual(dict(feuilles)["Banque Zitouna"],
                         [["Date", "Libellé", "Référence", "Débit", "Crédit", "Règlement"]])

    def test_les_titres_passent_dans_excel(self):
        for banque in registry.BANQUES:
            titre = dossier.titre_feuille_banque(banque)
            self.assertEqual(dossier._titre_feuille(titre), titre)


class TestOngletBanque(unittest.TestCase):
    """`get_banque` : la banque choisie, et ce que porte chacune sur le mois."""

    def _banque(self, banque=None, mouvements=NOVEMBRE):
        lues = []

        def details(lignes, banque=None):
            lues.append(banque)
            return {}

        with mock.patch.object(cloture, "frappe", FauxFrappe(mouvements)), \
                mock.patch.object(reglement, "details_par_mouvement", side_effect=details), \
                mock.patch("bank_retenue_sync.api.mouvements.seuil_ecart", return_value=5.0):
            return _nu(cloture.get_banque)(mois="2026-11", banque=banque), lues

    def test_zitouna_par_defaut_comme_avant(self):
        d, lues = self._banque()
        self.assertEqual(d["banque"], "Zitouna")
        self.assertEqual(sorted(m["cle"] for m in d["mouvements"]), ["Z1", "Z2"])
        self.assertEqual(lues, ["Zitouna"])

    def test_la_biat_se_lit_en_la_nommant(self):
        d, lues = self._banque("BIAT")
        self.assertEqual(d["banque"], "BIAT")
        self.assertEqual(sorted(m["cle"] for m in d["mouvements"]), ["B1", "B2", "B3"])
        self.assertEqual(d["orphelins_total"], 1)
        self.assertEqual(lues, ["BIAT"])

    def test_le_registre_est_date_pour_la_banque_choisie(self):
        d, _ = self._banque("BIAT")
        self.assertEqual(d["asof"], "2026-11-27")

    def test_chaque_banque_dit_ce_qu_elle_porte_sur_le_mois(self):
        d, _ = self._banque()
        self.assertEqual(d["banques"], [
            {"banque": "Zitouna", "total": 2, "a_traiter": 1},
            {"banque": "BIAT", "total": 3, "a_traiter": 2},
        ])

    def test_une_banque_inconnue_est_refusee(self):
        with self.assertRaises(Exception):
            self._banque("BNA")


class TestBanquesDuMois(unittest.TestCase):

    def _banques(self, mouvements, debut="2026-10-01", fin="2026-10-31"):
        with mock.patch.object(cloture, "frappe", FauxFrappe(mouvements)):
            return cloture.banques_du_mois(debut, fin)

    def test_la_biat_reste_proposee_un_mois_ou_elle_n_a_rien(self):
        self.assertEqual(self._banques(NOVEMBRE), [
            {"banque": "Zitouna", "total": 1, "a_traiter": 0},
            {"banque": "BIAT", "total": 0, "a_traiter": 0},
        ])

    def test_une_banque_absente_du_registre_n_est_pas_proposee(self):
        zitouna = [m for m in NOVEMBRE if m["banque"] == "Zitouna"]
        self.assertEqual([b["banque"] for b in self._banques(zitouna)], ["Zitouna"])


class TestCompteDeLaBanque(unittest.TestCase):
    """Les reglements d'une remise se cherchent sur le compte de SA banque."""

    def test_zitouna(self):
        self.assertEqual(reglement.compte_de_la_banque(None), pending.BANK_ACCOUNT)
        self.assertEqual(reglement.compte_de_la_banque("Zitouna"), pending.BANK_ACCOUNT)

    def test_biat(self):
        with mock.patch("bank_retenue_sync.bank.biat.compte", return_value="BIAT - A&S"):
            self.assertEqual(reglement.compte_de_la_banque("BIAT"), "BIAT - A&S")

    def test_les_paiements_sont_lus_sur_le_compte_demande(self):
        vus = []

        def sql(requete, valeurs=None, as_dict=False):
            vus.append(valeurs["c"])
            return [frappe._dict(name="ACC-PAY-1", reference_no="4001767-Banque Zitouna / BR:7473685")]

        faux = mock.Mock()
        faux.db.sql.side_effect = sql
        with mock.patch.object(pending, "frappe", faux):
            par_cle = pending.paiements_par_cle_bancaire("BIAT - A&S")
            pending.paiements_par_cle_bancaire()
        self.assertEqual(vus, ["BIAT - A&S", pending.BANK_ACCOUNT])
        self.assertEqual(par_cle.get("7473685"), ["ACC-PAY-1"])

    def test_une_remise_biat_nomme_ses_cheques(self):
        """Le cas reel du 12/11/2026 : bordereau 7473685, trois cheques sur le compte BIAT."""
        mouvement = {"cle": "B1", "regle": "enc_cheque", "operation":
                     "Credit Divers Chq Telec A Enc Cre Global/borde : 7473685",
                     "reference": "FT26316013070285", "credit": 3010.127, "debit": 0.0,
                     "document_type": "Encaissement Paiement",
                     "document_name": "ENC-16-11-2026-00002"}
        comptes = []

        def paiements(compte=None):
            comptes.append(compte)
            return {"7473685": ["PE-1"]} if compte == "BIAT - A&S" else {}

        detail_pe = {("Payment Entry", "PE-1"): {"lignes": [
            {"libelle": "Facture 1", "total": 270.0, "alloue": 270.0,
             "document_type": "Sales Invoice", "document_name": "SI-1"}]}}
        entete = [frappe._dict(name="PE-1", party_name="Ideale eau", party="C-1",
                               paid_amount=270.0, reference_no="4001767-Banque Zitouna / BR:7473685")]
        with mock.patch.object(pending, "documents_par_cle_bancaire", return_value={}), \
                mock.patch.object(pending, "paiements_par_cle_bancaire", side_effect=paiements), \
                mock.patch("bank_retenue_sync.bank.biat.compte", return_value="BIAT - A&S"), \
                mock.patch.object(reglement, "_paiements", return_value=detail_pe), \
                mock.patch.object(reglement.frappe, "get_all", return_value=entete):
            out = reglement._encaissements([mouvement], "BIAT")
        self.assertEqual(comptes, ["BIAT - A&S"])
        self.assertEqual(out["B1"]["bordereau"], "ENC-16-11-2026-00002")
        self.assertEqual([(l["tiers"], l["document_name"]) for l in out["B1"]["lignes"]],
                         [("Ideale eau", "SI-1")])


if __name__ == "__main__":
    unittest.main()
