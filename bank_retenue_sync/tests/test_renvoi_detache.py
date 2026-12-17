"""Choix A du proprietaire (17/12/2026) : un mois refait et renvoye emporte ses charges en retard ;
elles ne repartent pas une seconde fois avec le brouillon du mois suivant.

`retards.deja_parties_avec_le_renvoi` est pur : ni site ni base.
"""
import unittest

from bank_retenue_sync.facturation import retards as R


def _l(nom, parent, dn, origine="2026-08", dt="Purchase Invoice"):
    return {"name": nom, "parent": parent, "document_type": dt, "document_name": dn,
            "mois_origine": origine}


class TestDejaPartiesAvecLeRenvoi(unittest.TestCase):

    def test_la_piece_du_zip_renvoye_quitte_le_brouillon(self):
        # SCPS d'aout jointe au brouillon de novembre ; aout est refait et renvoye avec elle.
        lignes = [_l("r1", "2026-11", "ACC-PINV-2026-00134")]
        out = R.deja_parties_avec_le_renvoi(lignes, "2026-08",
                                            [("Purchase Invoice", "ACC-PINV-2026-00134")],
                                            envoyes={"2026-08", "2026-09", "2026-10"})
        self.assertEqual([l["name"] for l in out], ["r1"])

    def test_jamais_d_un_dossier_deja_parti(self):
        # Jointe a octobre, et octobre est parti : elle est chez le comptable par octobre.
        lignes = [_l("r1", "2026-10", "ACC-PINV-2026-00134")]
        out = R.deja_parties_avec_le_renvoi(lignes, "2026-08",
                                            [("Purchase Invoice", "ACC-PINV-2026-00134")],
                                            envoyes={"2026-08", "2026-10"})
        self.assertEqual(out, [])

    def test_seulement_sur_preuve_du_manifeste(self):
        lignes = [_l("r1", "2026-11", "ACC-PINV-2026-00134"),
                  _l("r2", "2026-11", "ACC-JV-2026-00900", dt="Journal Entry")]
        out = R.deja_parties_avec_le_renvoi(lignes, "2026-08",
                                            [("Journal Entry", "ACC-JV-2026-00900")], envoyes=set())
        self.assertEqual([l["name"] for l in out], ["r2"])

    def test_ni_les_pieces_d_un_autre_mois_ni_celles_du_mois_lui_meme(self):
        lignes = [_l("r1", "2026-11", "X", origine="2026-09"),
                  _l("r2", "2026-08", "Y", origine="2026-07")]
        out = R.deja_parties_avec_le_renvoi(lignes, "2026-08",
                                            [("Purchase Invoice", "X"), ("Purchase Invoice", "Y")],
                                            envoyes=set())
        self.assertEqual(out, [])

    def test_sans_cles_rien_ne_bouge(self):
        self.assertEqual(R.deja_parties_avec_le_renvoi([_l("r1", "2026-11", "X")], "2026-08",
                                                       None, None), [])


if __name__ == "__main__":
    unittest.main()
