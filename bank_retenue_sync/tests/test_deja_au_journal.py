"""Une retardataire déjà partie par le journal des envois ne repart pas (17/12/2026).

Cas réel : cinq charges de juillet 2026 ressaisies après le ZIP, présentes dans sa liste des
charges, inscrites à l'envoi manuel du 20/08 (ENV-2026-07-01). Le dossier de novembre les
proposait encore à « À rattraper ».
"""
import unittest

from bank_retenue_sync.facturation import retards as R


JOURNAL = {
    "Purchase Invoice|ACC-PINV-2026-00078": {"envoi": "ENV-2026-07-01", "le": "2026-08-20 08:34:56"},
    "Journal Entry|ACC-JV-2026-00967": {"envoi": "ENV-2026-07-01", "le": "2026-08-20 08:34:56"},
}


class TestDejaAuJournal(unittest.TestCase):
    def test_piece_du_journal_reconnue(self):
        c = {"document_type": "Purchase Invoice", "document_name": "ACC-PINV-2026-00078",
             "reference_export": "AQUA SERVICE 2605049", "ttc": 1121.032}
        d = R.deja_partie_au_journal(c, JOURNAL)
        self.assertEqual(d["par"], "journal")
        self.assertEqual(d["envoi"], "ENV-2026-07-01")
        self.assertEqual(d["document_name"], "ACC-PINV-2026-00078")
        self.assertEqual(d["reference"], "AQUA SERVICE 2605049")

    def test_autre_piece_non_reconnue(self):
        c = {"document_type": "Purchase Invoice", "document_name": "ACC-PINV-2026-00091"}
        self.assertIsNone(R.deja_partie_au_journal(c, JOURNAL))

    def test_meme_nom_autre_type_non_reconnu(self):
        # La clé porte le type : un nom identique d'un autre type n'est pas la même pièce.
        c = {"document_type": "Journal Entry", "document_name": "ACC-PINV-2026-00078"}
        self.assertIsNone(R.deja_partie_au_journal(c, JOURNAL))

    def test_journal_vide_ou_absent(self):
        c = {"document_type": "Journal Entry", "document_name": "ACC-JV-2026-00967"}
        self.assertIsNone(R.deja_partie_au_journal(c, {}))
        self.assertIsNone(R.deja_partie_au_journal(c, None))

    def test_la_ligne_ecartee_ne_compte_plus_comme_candidate(self):
        # Même règle que `get_dossier_mensuel` : une ligne « deja_envoyee » sort du compte.
        lignes = [{"document_type": "Journal Entry", "document_name": "ACC-JV-2026-00967"},
                  {"document_type": "Purchase Invoice", "document_name": "ACC-PINV-2026-00091"}]
        for l in lignes:
            l["deja_envoyee"] = R.deja_partie_au_journal(l, JOURNAL)
        self.assertEqual(sum(1 for l in lignes if not l["deja_envoyee"]), 1)


if __name__ == "__main__":
    unittest.main()
