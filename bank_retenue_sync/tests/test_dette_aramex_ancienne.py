"""Une dette restee sur le compte Aramex depuis longtemps, que le client regle lui-meme par virement.

Cas reel du 10/12/2026 : Sté EGES-PLUS vire 471,600 (« VIR TN AUTRE BQ STE E G E S-PLUS ») pour le
colis 51330109106 du 11/03/2026 qu'Aramex n'a jamais remis (ACC-PAY-2026-01141, toujours sur
'Livraison Aramex - A&S'). La PE portant un n° de suivi, le robot la croyait en attente d'Aramex : le
client n'avait aucune dette a ses yeux, et le virement est parti sur FM WATER PLUS (mot commun « PLUS »).

Decision du proprietaire (11/12/2026) : la PE ne change pas de compte ; le robot doit seulement la voir.
"""
import unittest
from datetime import date
from unittest import mock

from bank_retenue_sync.encaissement import builder, matching, pending

AUJOURD_HUI = date(2026, 12, 10)
LIBELLE = "VIR TN AUTRE BQ STE E G E S-PLUS"


def _pe_aramex(name, party_name, montant, depuis, suivi="51330109106"):
    """Ligne telle que la rend `pending._pending_pes` pour le compte Aramex."""
    return {"name": name, "party": party_name, "paid_amount": montant,
            "reference_no": ("Aramex N: %s" % suivi) if suivi else "WEB1-007803",
            "numero": suivi, "posting_date": depuis, "reference_date": depuis,
            "payment_type": "Receive", "paid_from": "Débiteurs - A&S"}


def _dettes_aramex(pes):
    with mock.patch.object(pending, "_pending_pes", return_value=pes):
        return pending.get_pending_dettes_aramex(exclude=set(), aujourd_hui=AUJOURD_HUI)


def _ok(sales_order, valeur):
    return True


class TestViviersDesDettesAramex(unittest.TestCase):

    def test_une_dette_aramex_de_neuf_mois_est_vue(self):
        dettes = _dettes_aramex([_pe_aramex("ACC-PAY-2026-01141", "Sté EGES-PLUS", 471.6, date(2026, 3, 11))])
        self.assertEqual([d["name"] for d in dettes], ["ACC-PAY-2026-01141"])
        self.assertEqual(dettes[0]["origine_compte"], pending.ARAMEX_ACCOUNT)
        self.assertIsNone(dettes[0]["sales_order"])
        self.assertEqual(dettes[0]["aramex_ancienne"], 1)

    def test_un_colis_recent_attend_toujours_la_remise_d_aramex(self):
        dettes = _dettes_aramex([_pe_aramex("ACC-PAY-2026-08847", "Sté EGES-PLUS", 58.0, date(2026, 12, 9))])
        self.assertEqual(dettes, [])

    def test_la_limite_est_de_30_jours_pile(self):
        self.assertEqual(pending.ARAMEX_DELAI_DETTE_JOURS, 30)
        dettes = _dettes_aramex([
            _pe_aramex("PE-30J", "X", 10.0, date(2026, 11, 10)),
            _pe_aramex("PE-29J", "X", 10.0, date(2026, 11, 11)),
        ])
        self.assertEqual([d["name"] for d in dettes], ["PE-30J"])

    def test_sans_date_la_piece_n_est_pas_prise(self):
        pe = _pe_aramex("PE-SANS-DATE", "X", 10.0, None)
        self.assertEqual(_dettes_aramex([pe]), [])

    def test_le_reliquat_sans_suivi_reste_vu_quel_que_soit_son_age(self):
        dettes = _dettes_aramex([_pe_aramex("ACC-PAY-2026-04820", "Mohamed Bejaoui", 40.0,
                                            date(2026, 12, 9), suivi=None)])
        self.assertEqual([d["name"] for d in dettes], ["ACC-PAY-2026-04820"])
        self.assertNotIn("aramex_ancienne", dettes[0])

    def test_la_piece_reste_aussi_dans_le_vivier_aramex(self):
        """Elle ne change pas de compte : si Aramex la remettait malgre tout, son flux la trouve."""
        pe = _pe_aramex("ACC-PAY-2026-01141", "Sté EGES-PLUS", 471.6, date(2026, 3, 11))
        with mock.patch.object(pending, "_pending_pes", return_value=[dict(pe)]) as appel:
            self.assertEqual([p["name"] for p in pending.get_pending_aramex(exclude=set())],
                             ["ACC-PAY-2026-01141"])
        self.assertEqual(appel.call_args.args[0], pending.ARAMEX_ACCOUNT)


class TestVirementEgesPlus(unittest.TestCase):
    """Le passage du 10/12/2026 17:01, rejoue avec la dette Aramex ancienne visible."""

    def _dettes(self):
        fm = [{"name": "ACC-PAY-2026-08654", "party": "FM WATER PLUS", "paid_amount": 167.5,
               "reference_no": "SAL-ORD-2026-04827", "sales_order": "SAL-ORD-2026-04827",
               "posting_date": date(2026, 12, 1)},
              {"name": "ACC-PAY-2026-08732", "party": "FM WATER PLUS", "paid_amount": 608.2,
               "reference_no": "SAL-ORD-2026-04886", "sales_order": "SAL-ORD-2026-04886",
               "posting_date": date(2026, 12, 5)}]
        eges = _dettes_aramex([_pe_aramex("ACC-PAY-2026-01141", "Sté EGES-PLUS", 471.6, date(2026, 3, 11))])
        return fm + eges

    def _lots(self):
        credit = {"date": AUJOURD_HUI, "date_valeur": AUJOURD_HUI, "operation": LIBELLE,
                  "reference": "FT26344PF5YF", "debit": 0.0, "credit": 471.6}
        return matching.match_virements([credit], self._dettes(), consumed=set(), booked=set(),
                                        aliases={}, schedule_check=_ok)

    def test_le_virement_va_a_eges_plus_sur_sa_dette_aramex(self):
        lots, _ = self._lots()
        self.assertEqual(len(lots), 1)
        self.assertEqual(lots[0]["client"], "Sté EGES-PLUS")
        self.assertEqual([l["ref_paiement"] for l in lots[0]["lignes"]], ["ACC-PAY-2026-01141"])
        self.assertEqual(lots[0]["total"], 471.6)

    def test_ni_bl_ni_table_aramex_comme_pour_un_reliquat(self):
        lots, _ = self._lots()
        doc = builder.build_encaissement(virement_lots=lots, insert=False)
        self.assertEqual(doc.get("livraison_aramex_a_encaisser"), [])
        detail = doc.get("dettes_a_encaisser")
        self.assertEqual(len(detail), 1)
        self.assertFalse(detail[0].get("bl"))
        self.assertEqual(detail[0].get("emmeteur"), "Sté EGES-PLUS")


class TestRemiseEtVirementDansLeMemePassage(unittest.TestCase):

    def test_une_piece_prise_par_la_remise_aramex_sort_du_vivier_des_virements(self):
        dettes = [{"name": "ACC-PAY-2026-01141"}, {"name": "ACC-PAY-2026-08654"}]
        reste = pending.sans_pieces_prises(dettes, [{"ref_paiement": "ACC-PAY-2026-01141"}])
        self.assertEqual([d["name"] for d in reste], ["ACC-PAY-2026-08654"])

    def test_sans_ligne_aramex_rien_ne_sort(self):
        dettes = [{"name": "A"}, {"name": "B"}]
        self.assertEqual(pending.sans_pieces_prises(dettes, []), dettes)


if __name__ == "__main__":
    unittest.main()
