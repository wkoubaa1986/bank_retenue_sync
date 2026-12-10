"""Les relevés PDF du dossier mensuel : la Zitouna toujours, la BIAT des qu'elle a bouge dans le mois (10/12/2026).

Avant, seule la Zitouna partait en PDF ; la BIAT n'avait que sa feuille du classeur. Tout passe par des
doublures : aucun appel au service, aucune connexion a une banque. Dans le site, un module a la fois.
"""
from __future__ import annotations

import unittest
from unittest import mock

from bank_retenue_sync.bank import biat
from bank_retenue_sync.facturation import dossier


class TestRelevesDuDossier(unittest.TestCase):
    def _releves(self, biat_active=True, zitouna=b"%PDF-zit", biat_pdf=b"%PDF-biat"):
        def donne(x):
            def f(*a, **k):
                if isinstance(x, Exception):
                    raise x
                return x
            return f
        with mock.patch.object(dossier, "_banque_active", lambda mois, b: biat_active and b == "BIAT"), \
             mock.patch("bank_retenue_sync.bank.movements.releve_pdf", donne(zitouna)), \
             mock.patch.object(biat, "releve_mensuel_pdf", donne(biat_pdf)):
            return dossier._releves_bancaires("2026-11")

    def test_les_deux_banques(self):
        pieces, erreurs = self._releves()
        self.assertEqual(pieces, [("Relevé bancaire/releve_2026-11.pdf", b"%PDF-zit"),
                                  ("Relevé bancaire/releve_BIAT_2026-11.pdf", b"%PDF-biat")])
        self.assertEqual(erreurs, [])

    def test_une_banque_en_echec_n_empeche_pas_l_autre(self):
        pieces, erreurs = self._releves(zitouna=RuntimeError("portail Zitouna muet"))
        self.assertEqual([p[0] for p in pieces], ["Relevé bancaire/releve_BIAT_2026-11.pdf"])
        self.assertEqual(erreurs, ["relevé bancaire Zitouna : portail Zitouna muet"])
        pieces, erreurs = self._releves(biat_pdf=RuntimeError("Releve BIAT 2026-11 introuvable"))
        self.assertEqual([p[0] for p in pieces], ["Relevé bancaire/releve_2026-11.pdf"])
        self.assertEqual(erreurs, ["relevé bancaire BIAT : Releve BIAT 2026-11 introuvable"])

    def test_sans_mouvement_biat_pas_de_releve_biat(self):
        pieces, erreurs = self._releves(biat_active=False, biat_pdf=AssertionError("ne doit pas etre appele"))
        self.assertEqual([p[0] for p in pieces], ["Relevé bancaire/releve_2026-11.pdf"])
        self.assertEqual(erreurs, [])


class _Reponse:
    def __init__(self, json_=None, content=b""):
        self._json, self.content = json_, content

    def raise_for_status(self):
        pass

    def json(self):
        return self._json


class TestReleveMensuelBiat(unittest.TestCase):
    def _appel(self, etat=None, archives=(), job=None):
        appels = {"jobs": [], "notes": []}

        def get(url, **k):
            if url.endswith("/biat/releves"):
                return _Reponse([{"periode": p} for p in archives])
            return _Reponse(content=b"%PDF-biat")

        def start_job(chemin, corps=None):
            appels["jobs"].append((chemin, corps))
            if isinstance(job, Exception):
                raise job
            return "jb"

        with mock.patch.object(biat, "dernier_releve", lambda: etat or {}), \
             mock.patch.object(biat, "_noter_releve", lambda ok, e=None: appels["notes"].append((ok, e))), \
             mock.patch("requests.get", get), \
             mock.patch("bank_retenue_sync.bank.movements._base_url", lambda: "http://service"), \
             mock.patch("bank_retenue_sync.bank.movements._headers", lambda: {}), \
             mock.patch("bank_retenue_sync.bank.movements.start_job", start_job), \
             mock.patch("bank_retenue_sync.bank.movements.wait_job", lambda *a, **k: {}):
            try:
                return biat.releve_mensuel_pdf("2026-11"), appels
            except Exception as e:
                return e, appels

    def test_un_mois_deja_archive_ne_relance_pas_le_robot(self):
        pdf, appels = self._appel(archives=("2026-11",))
        self.assertEqual((pdf, appels["jobs"]), (b"%PDF-biat", []))

    def test_sinon_le_robot_passe_par_l_ecran(self):
        pdf, appels = self._appel(archives=("2026-10",))
        self.assertEqual(pdf, b"%PDF-biat")
        self.assertEqual(appels["jobs"], [("/jobs/biat/releve/pdf",
                                           {"periode": "2026-11", "idempotency_key": "biat-releve-2026-11"})])

    def test_robot_suspendu_aucune_connexion(self):
        erreur, appels = self._appel(etat={"ok": False, "validation_requise": True, "motif": "code"})
        self.assertIsInstance(erreur, RuntimeError)
        self.assertIn("validation", str(erreur))
        self.assertEqual(appels["jobs"], [])

    def test_un_sms_redemande_suspend_le_robot_un_autre_echec_non(self):
        _, appels = self._appel(job=RuntimeError("BiatCodeRequis : le portail redemande un code SMS"))
        self.assertEqual([ok for ok, _ in appels["notes"]], [False])
        _, appels = self._appel(job=RuntimeError("Releve BIAT 2026-11 introuvable : l'ecran n'a liste aucun releve"))
        self.assertEqual(appels["notes"], [])


if __name__ == "__main__":
    unittest.main()
