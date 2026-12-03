"""Lecture des Payment Advice Aramex (piece jointe « .xls » qui est en fait du texte tabule).

Cas reel du 01/12/2026 : texte ASCII suivi d'un remplissage d'octets NUL. Il passait pour de
l'UTF-16 sans BOM, le net lu valait 0 et le virement Aramex de 473,430 restait « Orphelin ».
Donnees fictives, au format reel.
"""
import unittest

from bank_retenue_sync.mail.aramex_advice import parse_advice

ENTETE = "Document Number\tReference\tPayment Date\tCurrency\tInvoice Amount\tWithholding Tax\tDescription\r\n"
LIGNES = (
    "2600000001\t24NOV26TRFREVENU\t01.12.2026\tTND\t3.570-\t0.000\t24NOV26TRFREVENUE\r\n"
    "2600000002\t55000000001\t01.12.2026\tTND\t1.000\t0.000\tCASH ON DELIVERY COLLECTION\r\n"
    "2600000003\t55000000002\t01.12.2026\tTND\t476.000\t0.000\tCASH ON DELIVERY COLLECTION\r\n"
)
TEXTE = ENTETE + LIGNES


class TestLectureAdvice(unittest.TestCase):
    def _verifier(self, adv):
        self.assertEqual(len(adv.lines), 3)
        self.assertEqual(adv.net_total, 473.43)
        self.assertEqual(adv.currency, "TND")
        self.assertEqual([l.reference for l in adv.lines], ["24NOV26TRFREVENU", "55000000001", "55000000002"])

    def test_ascii(self):
        self._verifier(parse_advice(TEXTE.encode("ascii")))

    def test_ascii_suivi_de_remplissage_nul(self):
        # 01/12/2026 : 190 NUL pour ~320 octets de texte (510 au total), plus d'un quart du fichier.
        # La longueur PAIRE est le piege : le decodage UTF-16 reussit alors et rend des ideogrammes
        # (une longueur impaire le fait echouer et retombait par chance sur l'UTF-8).
        brut = TEXTE.encode("ascii")
        for total in (len(brut) + 190, len(brut) + 191):
            with self.subTest(octets=total):
                self._verifier(parse_advice(brut + b"\x00" * (total - len(brut))))

    def test_utf16_avec_bom(self):
        self._verifier(parse_advice(TEXTE.encode("utf-16")))

    def test_utf16_le_sans_bom(self):
        self._verifier(parse_advice(TEXTE.encode("utf-16-le")))

    def test_utf16_le_sans_bom_suivi_de_remplissage_nul(self):
        self._verifier(parse_advice(TEXTE.encode("utf-16-le") + b"\x00" * 64))


if __name__ == "__main__":
    unittest.main()
