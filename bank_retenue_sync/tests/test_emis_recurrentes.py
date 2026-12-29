"""La file des certificats TEJ pour un loyer et une note d'honoraires (retenues récurrentes).

Ce que ces tests tiennent : la retenue du certificat vient du montant RÉEL (virement, note), les
quatre clés propres à ces certificats arrivent jusqu'au corps envoyé au service, une dépense de
caisse part exactement comme avant, et un bénéficiaire sans lettre clé (le propriétaire) a enfin
une identité dans l'export. Tout est mocké : ni base, ni service TEJ.
"""
import unittest
from unittest import mock

import frappe

from bank_retenue_sync.tej import emis, emis_journal as J, recurrentes as R

LOYER = {"nature": R.LOYER, "taux": 10.0, "prise_en_charge": 1, "saisie_tej": R.SAISIE_BRUT,
         "identifiant": "0740 9774", "type_identifiant": "CIN",
         "beneficiaire_nom": "Ines Guizani", "tej_type_operation": "Loyers",
         "tej_operation": "Loyers servis aux résidents"}
HONORAIRES = {"nature": R.HONORAIRES, "taux": 3.0, "prise_en_charge": 0, "saisie_tej": R.SAISIE_BRUT,
              "identifiant": "1144181A", "type_identifiant": "Matricule fiscal",
              "beneficiaire_nom": "NIZAR BELGUITH", "tej_type_operation": "Honoraires",
              "tej_operation": "régime réel"}
NOTE = [{"account": "STE430127B - Zitouna - A&S", "debit": 0, "credit": 239.0},
        {"account": "TVA 19% - A&S", "debit": 38.0, "credit": 0},
        {"account": "Charges Diverses - A&S", "debit": 201.0, "credit": 0}]


def _ligne(**k):
    base = {"name": "ACC-JV-TEST", "journal_entry": "ACC-JV-TEST", "statut": "À émettre",
            "certificat": None, "numero_facture": "076/26", "date_piece": "2026-12-15",
            "fournisseur_lu": "Ines Guizani", "matricule": "07409774"}
    return frappe._dict(base, **k)


class TestCalcul(unittest.TestCase):
    def test_loyer_sur_le_virement(self):
        self.assertEqual(J.calcul_recurrent(LOYER, 6050, [], 6050),
                         {"assiette": 6722.222, "retenue": 672.222, "taux_tva": 0})

    def test_le_loyer_augmente(self):
        self.assertEqual(J.calcul_recurrent(LOYER, 6655, [], 6655)["retenue"], 739.444)

    def test_honoraires_sur_la_note_meme_payee_en_entier(self):
        c = J.calcul_recurrent(HONORAIRES, 239, NOTE, 239)
        self.assertEqual((c["assiette"], c["retenue"], c["taux_tva"]), (238.0, 7.14, 19.0))

    def test_honoraires_avec_une_ligne_de_retenue_deja_passee(self):
        lignes = [{"account": "STE430127B - Zitouna - A&S", "debit": 0, "credit": 217.58},
                  {"account": "Retenue a la source achat - A&S", "debit": 0, "credit": 21.42}] + NOTE[1:]
        c = J.calcul_recurrent(HONORAIRES, 217.58, lignes, 239)
        self.assertEqual((c["assiette"], c["retenue"]), (238.0, 7.14))      # UNE note, UNE retenue


class TestManques(unittest.TestCase):
    def test_rien_ne_manque(self):
        with mock.patch.object(R, "regle", return_value=LOYER):
            self.assertEqual(J._manques_recurrente(_ligne(nature=R.LOYER, retenue=672.222)), [])

    def test_recu_identifiant_et_libelles(self):
        regle = dict(LOYER, identifiant="", tej_operation="")
        with mock.patch.object(R, "regle", return_value=regle):
            m = J._manques_recurrente(_ligne(nature=R.LOYER, retenue=672.222, numero_facture=""))
        self.assertEqual(len(m), 3)
        self.assertIn("reçu du propriétaire", m[2])

    def test_une_carte_d_identite_n_est_pas_un_matricule(self):
        regle = dict(LOYER, type_identifiant="Matricule fiscal")
        with mock.patch.object(R, "regle", return_value=regle):
            m = J._manques_recurrente(_ligne(nature=R.LOYER, retenue=672.222))
        self.assertEqual(len(m), 1)
        self.assertIn("pas de lettre clé", m[0])

    def test_regle_eteinte(self):
        with mock.patch.object(R, "regle", return_value=None):
            m = J._manques_recurrente(_ligne(nature=R.HONORAIRES, retenue=7.14, numero_facture="60/26"))
        self.assertEqual(len(m), 1)
        self.assertIn("plus active", m[0])


class TestContexteEtCorps(unittest.TestCase):
    def _ctx(self, regle, **k):
        with mock.patch.object(R, "regle", return_value=regle):
            return J._contexte_recurrent(_ligne(nature=regle["nature"], **k))

    def test_loyer_montant_brut_pris_en_charge(self):
        ctx = self._ctx(LOYER, montant_ttc=6722.222, retenue=672.222)
        self.assertEqual(ctx["manques"], [])
        corps = emis.charge_utile(ctx)
        self.assertEqual(corps["beneficiaire"], {"type_identifiant": "CIN", "identifiant": "07409774"})
        self.assertEqual(corps["numero_chez_declarant"], "076/26")
        self.assertEqual(corps["date_paiement"], "2026-12-15")
        (op,) = corps["operations"]
        self.assertEqual((op["type_operation"], op["operation"], op["prise_en_charge"], op["montant_ht"],
                          op["taux_tva"], op["exercice"]),
                         ("Loyers", "Loyers servis aux résidents", True, 6722.222, 0, 2026))
        self.assertEqual(ctx["retenue_facture"], 672.222)

    def test_loyer_montant_vire(self):
        ctx = self._ctx(dict(LOYER, saisie_tej=R.SAISIE_VIRE), montant_ttc=6722.222, retenue=672.222)
        self.assertEqual(emis.charge_utile(ctx)["operations"][0]["montant_ht"], 6050.0)
        self.assertEqual(ctx["retenue_facture"], 672.222)

    def test_honoraires(self):
        je = frappe._dict(accounts=[frappe._dict(a) for a in NOTE])
        with mock.patch.object(frappe, "get_doc", return_value=je):
            ctx = self._ctx(HONORAIRES, montant_ttc=238.0, retenue=7.14, numero_facture="60/26",
                            date_piece="2026-12-29", matricule="1144181A")
        self.assertEqual(ctx["manques"], [])
        (op,) = emis.charge_utile(ctx)["operations"]
        self.assertEqual((op["type_operation"], op["prise_en_charge"], op["montant_ht"], op["taux_tva"]),
                         ("Honoraires", False, 200.0, 19))

    def test_une_depense_de_caisse_part_comme_avant(self):
        ctx = {"matricule": "1486928W", "bill_no": "FV26354", "date_paiement": "2026-12-11",
               "exercice": 2026, "montant_ht": 1491.5, "taux_tva": 19, "operations": []}
        with mock.patch.object(emis, "type_operation", return_value="Acquisitions"), \
                mock.patch.object(emis, "operation", return_value="IS au taux de 15%"):
            corps = emis.charge_utile(ctx)
        self.assertEqual(corps["beneficiaire"], {"type_identifiant": "Matricule fiscal", "identifiant": "1486928W"})
        self.assertEqual(corps["operations"], [{"exercice": 2026, "type_operation": "Acquisitions",
                                                "operation": "IS au taux de 15%", "prise_en_charge": False,
                                                "convention": False, "montant_ht": 1491.5, "taux_tva": 19}])


class TestNumeroDeNote(unittest.TestCase):
    def test_les_deux_formats(self):
        base = "Note d'honoraire comptable 2026-11 | Facture n° %s"
        for numero in ("54/26", "NIBEFE-I13-2026-000066", "AB 012/26"):
            self.assertEqual(J.numero_de_note(base % numero), numero)
            self.assertEqual(J.numero_de_note(base % numero + " | Réf de paiement : FT26363TTMRZ"), numero)

    def test_sans_numero(self):
        self.assertEqual(J.numero_de_note("Note d'honoraire comptable 2026-11 | Réf de paiement : FT1"), "")
        self.assertEqual(J.numero_de_note(None), "")

    def test_une_depense_de_caisse_se_lit_comme_avant(self):
        self.assertEqual(J.lire_piece("Fournisseur : X\nFacture n° 123 du 12/12")["numero_facture"], "123")


class TestIdentifiant(unittest.TestCase):
    def test_un_matricule_reste_un_matricule(self):
        self.assertEqual(emis.identifiant_tej("1144181A"), "1144181A")
        self.assertEqual(emis.identifiant_tej("974450 / N / A / C / 000"), "0974450N")

    def test_un_identifiant_sans_lettre_cle(self):
        self.assertEqual(emis.identifiant_tej("07409774"), "07409774")
        self.assertEqual(emis.identifiant_tej(" 0740 9774 "), "07409774")

    def test_le_reste_n_est_pas_un_identifiant(self):
        for valeur in (None, "", "123", "abc", "1234567890123"):
            self.assertIsNone(emis.identifiant_tej(valeur), valeur)

    def test_le_doublon_du_proprietaire_se_voit(self):
        certs = [{"numero": "076/26", "beneficiaire": emis.identifiant_tej("07409774"), "etat": "REÇUE"}]
        vivant = sorted(emis.ETATS_VIVANTS)[0]
        certs[0]["etat"] = vivant
        self.assertIsNotNone(emis.certificat_vivant("076/26", "0740 9774", certs))
        self.assertIsNone(emis.certificat_vivant("077/27", "07409774", certs))
        self.assertFalse(emis.beneficiaire_nouveau("07409774", certs))


if __name__ == "__main__":
    unittest.main()
