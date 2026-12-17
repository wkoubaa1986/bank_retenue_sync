"""Ce qui est parti chez le comptable, et l'envoi par e-mail qui le prouve (17/12/2026).

`facturation/envois.py` est pur : ces tests lui donnent des pieces, des envois et des contenus de
ZIP sous forme de listes, sans site. Chaque cas est un angle mort constate le 17/12/2026 sur la
copie de la prod, ou un faux positif qu'il ne faut pas fabriquer :

  · une piece saisie AVANT le clic « Marquer envoyé » mais absente du ZIP (angle mort n° 2) ;
  · un certificat de retenue ou une facture de vente jamais partis (n° 3) ;
  · une piece rattachee a un dossier qui n'est pas parti, ou rattachee APRES son ZIP (n° 4) ;
  · un mois jamais marque (n° 1) ;
  · et a l'inverse : une piece partie avec les retards d'un autre mois est PARTIE.
"""
import io
import os
import tempfile
import unittest
import zipfile

import frappe

from bank_retenue_sync.api import envoi_comptable as E
from bank_retenue_sync.facturation import archive as A
from bank_retenue_sync.facturation import envois as V


def _p(nom, mois="2026-08", famille=V.FAMILLE_CHARGE, ttc=100.0, dt=None, tiers="Sté ALPHA",
       jour="10", **extra):
    dt = dt or {V.FAMILLE_CHARGE: "Purchase Invoice", V.FAMILLE_CERTIFICAT: "Payment Entry",
                V.FAMILLE_FACTURE: "Sales Invoice"}[famille]
    p = {"famille": famille, "document_type": dt, "document_name": nom,
         "date": "%s-%s" % (mois, jour), "tiers": tiers, "reference": nom, "ttc": ttc}
    p.update(extra)
    return p


def _e(nom, ttc=100.0, dt="Purchase Invoice", bloc="achats", date="2026-08-10",
       tiers="Sté ALPHA", **extra):
    e = {"document_type": dt, "document_name": nom, "bloc": bloc, "date": date, "tiers": tiers,
         "ttc": ttc}
    e.update(extra)
    return e


def _contenu(creation, charges=(), retards=(), factures=(), pdfs=(), methode=V.METHODE_MANIFESTE):
    return {"creation": creation, "methode": methode, "charges": list(charges),
            "retards": list(retards), "factures": list(factures), "pdfs": set(pdfs)}


def _envoi(*archives, preuve="email"):
    return {"archives": list(archives), "preuve": preuve, "date_envoi": None}


class TestBilan(unittest.TestCase):

    def test_un_mois_complet_est_vert(self):
        b = V.bilan(["2026-08", "2026-09"],
                    {"2026-08": [_p("PI-1"), _p("PE-1", famille=V.FAMILLE_CERTIFICAT, ttc=12.5)]},
                    {"2026-08": _envoi("Z8")},
                    {"Z8": _contenu("2026-09-08 21:05:38",
                                    [_e("PI-1"), _e("PE-1", 12.5, "Payment Entry", "retenues")])})
        self.assertEqual(b["mois"][0]["statut"], V.MOIS_PARTI)
        self.assertEqual(b["mois"][1]["statut"], V.MOIS_A_ENVOYER)
        self.assertTrue(b["vert"])
        self.assertEqual(b["tout_parti_jusqua"], "2026-08")
        self.assertEqual(b["mois_a_envoyer"], ["2026-09"])
        self.assertEqual(b["nb_a_regulariser"], 0)

    def test_une_piece_absente_du_zip_manque_quelle_que_soit_sa_date_de_saisie(self):
        # Angle mort n° 2 : saisie avant le clic « Envoyé » (07/10), apres le ZIP (08/09).
        # La date ne compte plus : seul le contenu du ZIP compte.
        b = V.bilan(["2026-08", "2026-09"], {"2026-08": [_p("PI-1"), _p("PI-97", ttc=3525.397)]},
                    {"2026-08": _envoi("Z8", preuve="marque")},
                    {"Z8": _contenu("2026-09-08 21:05:38", [_e("PI-1")])})
        m = b["mois"][0]
        self.assertEqual(m["statut"], V.MOIS_A_REGULARISER)
        self.assertEqual([(l["document_name"], l["etat"]) for l in m["lignes"]],
                         [("PI-97", V.PIECE_MANQUANTE)])
        self.assertFalse(b["vert"])
        self.assertIsNone(b["tout_parti_jusqua"])

    def test_un_certificat_et_une_facture_sont_surveilles(self):
        # Angle mort n° 3 : certificats crees le 22/10 pour aout ; facture absente des PDF.
        pieces = {"2026-08": [
            _p("PE-7992", famille=V.FAMILLE_CERTIFICAT),
            _p("SI-1", famille=V.FAMILLE_FACTURE, prefixe_pdf="FAC-08-2026-01500 - "),
            _p("SI-2", famille=V.FAMILLE_FACTURE, prefixe_pdf="FAC-08-2026-01501 - "),
        ]}
        b = V.bilan(["2026-08", "2026-09"], pieces, {"2026-08": _envoi("Z8")},
                    {"Z8": _contenu("2026-09-08", pdfs=["FAC-08-2026-01500 - Client.pdf"])})
        etats = {l["document_name"]: (l["famille"], l["etat"]) for l in b["mois"][0]["lignes"]}
        self.assertEqual(etats, {"PE-7992": (V.FAMILLE_CERTIFICAT, V.PIECE_MANQUANTE),
                                 "SI-2": (V.FAMILLE_FACTURE, V.PIECE_MANQUANTE)})
        self.assertEqual(b["par_famille"], {V.FAMILLE_CHARGE: 0, V.FAMILLE_CERTIFICAT: 1,
                                            V.FAMILLE_FACTURE: 1})

    def test_le_prefixe_d_une_facture_ne_reconnait_pas_un_autre_numero(self):
        self.assertFalse(V.facture_dans_les_pdf("FAC-08-2026-0150 - ",
                                                ["FAC-08-2026-01500 - Client.pdf"]))
        self.assertTrue(V.facture_dans_les_pdf("FAC-08-2026-01500 - ",
                                               ["FAC-08-2026-01500 - Client.pdf"]))
        self.assertFalse(V.facture_dans_les_pdf("", ["x.pdf"]))

    def test_une_piece_partie_avec_les_retards_d_un_autre_mois_est_partie(self):
        b = V.bilan(["2026-08", "2026-09", "2026-10"],
                    {"2026-08": [_p("PI-1"), _p("PI-97")], "2026-09": [_p("PI-9", "2026-09")]},
                    {"2026-08": _envoi("Z8"), "2026-09": _envoi("Z9")},
                    {"Z8": _contenu("2026-09-08", [_e("PI-1")]),
                     "Z9": _contenu("2026-10-07", [_e("PI-9", date="2026-09-10")],
                                    retards=[_e("PI-97", mois_origine="2026-08")])})
        self.assertEqual([m["statut"] for m in b["mois"]],
                         [V.MOIS_PARTI, V.MOIS_PARTI, V.MOIS_A_ENVOYER])
        self.assertEqual(b["tout_parti_jusqua"], "2026-09")

    def test_les_retards_d_un_zip_qui_n_est_pas_parti_ne_comptent_pas(self):
        # Angle mort n° 4 : rattachee a novembre, pas encore envoye -> « prevue », pas « partie ».
        b = V.bilan(["2026-08", "2026-09"], {"2026-08": [_p("PI-1"), _p("PI-97")]},
                    {"2026-08": _envoi("Z8")}, {"Z8": _contenu("2026-09-08", [_e("PI-1")])},
                    rattachements={("Purchase Invoice", "PI-97"): "2026-09"})
        m = b["mois"][0]
        self.assertEqual(m["statut"], V.MOIS_EN_ATTENTE)
        self.assertEqual([(l["etat"], l["mois_dossier"]) for l in m["lignes"]],
                         [(V.PIECE_PREVUE, "2026-09")])
        # Prevue n'est pas une anomalie a regulariser : c'est le circuit normal.
        self.assertTrue(b["vert"])
        self.assertEqual(b["nb_prevues"], 1)
        self.assertIsNone(b["tout_parti_jusqua"])

    def test_rattachee_a_un_dossier_parti_mais_absente_de_son_zip_manque(self):
        # Rattachee a septembre APRES la constitution du ZIP de septembre : pas dedans.
        b = V.bilan(["2026-08", "2026-09", "2026-10"],
                    {"2026-08": [_p("PI-97")], "2026-09": []},
                    {"2026-08": _envoi("Z8"), "2026-09": _envoi("Z9")},
                    {"Z8": _contenu("2026-09-08"), "Z9": _contenu("2026-10-07")},
                    rattachements={("Purchase Invoice", "PI-97"): "2026-09"})
        self.assertEqual([(l["etat"], l["mois_dossier"]) for l in b["mois"][0]["lignes"]],
                         [(V.PIECE_MANQUANTE, "2026-09")])

    def test_un_montant_change_depuis_l_envoi_est_signale(self):
        b = V.bilan(["2026-08", "2026-09"],
                    {"2026-08": [_p("PE-1", famille=V.FAMILLE_CERTIFICAT, ttc=16.62),
                                 _p("SI-1", famille=V.FAMILLE_FACTURE, ttc=150.0,
                                    prefixe_pdf="FAC-08-2026-00001 - ")]},
                    {"2026-08": _envoi("Z8")},
                    {"Z8": _contenu("2026-09-08",
                                    [_e("PE-1", 11641.7, "Payment Entry", "retenues")],
                                    factures=[_e("SI-1", 140.0, "Sales Invoice")])})
        lignes = {l["document_name"]: l for l in b["mois"][0]["lignes"]}
        self.assertEqual(lignes["PE-1"]["etat"], V.PIECE_MODIFIEE)
        self.assertEqual(lignes["PE-1"]["ttc_envoye"], 11641.7)
        self.assertEqual(lignes["SI-1"]["etat"], V.PIECE_MODIFIEE)
        self.assertAlmostEqual(lignes["SI-1"]["ecart"], 10.0)

    def test_un_arrondi_n_est_pas_une_modification(self):
        b = V.bilan(["2026-08", "2026-09"], {"2026-08": [_p("PI-1", ttc=100.0004)]},
                    {"2026-08": _envoi("Z8")}, {"Z8": _contenu("2026-09-08", [_e("PI-1", 100.0)])})
        self.assertEqual(b["mois"][0]["lignes"], [])

    def test_le_plus_recent_des_envois_fait_foi_pour_le_montant(self):
        b = V.bilan(["2026-08", "2026-09"], {"2026-08": [_p("PI-1", ttc=120.0)]},
                    {"2026-08": _envoi("Z8a", "Z8b")},
                    {"Z8a": _contenu("2026-09-08", [_e("PI-1", 100.0)]),
                     "Z8b": _contenu("2026-10-22", [_e("PI-1", 120.0)])})
        self.assertEqual(b["mois"][0]["statut"], V.MOIS_PARTI)

    def test_une_piece_partie_puis_annulee_est_disparue(self):
        b = V.bilan(["2026-08", "2026-09"], {"2026-08": [_p("PI-1")]},
                    {"2026-08": _envoi("Z8")},
                    {"Z8": _contenu("2026-09-08", [_e("PI-1"), _e("PI-ANNULEE", 50.0)])})
        self.assertEqual([(l["document_name"], l["etat"]) for l in b["mois"][0]["lignes"]],
                         [("PI-ANNULEE", V.PIECE_DISPARUE)])
        self.assertEqual(b["nb_disparues"], 1)

    def test_une_piece_redatee_dans_un_autre_mois_n_est_pas_disparue(self):
        b = V.bilan(["2026-08", "2026-09", "2026-10"],
                    {"2026-08": [_p("PI-1")], "2026-09": [_p("PI-2", "2026-09")]},
                    {"2026-08": _envoi("Z8"), "2026-09": _envoi("Z9")},
                    {"Z8": _contenu("2026-09-08", [_e("PI-1"), _e("PI-2")]),
                     "Z9": _contenu("2026-10-07")})
        self.assertEqual(b["mois"][0]["lignes"], [])
        # Partie dans le ZIP d'aout, elle compte comme partie dans son nouveau mois.
        self.assertEqual(b["mois"][1]["statut"], V.MOIS_PARTI)

    def test_sans_manifeste_le_rapprochement_se_fait_en_multi_ensemble(self):
        # Juillet : archive d'avant le manifeste, classeur relu. Deux lignes identiques cote mois,
        # une seule cote classeur -> une manquante, pas zero.
        b = V.bilan(["2026-07", "2026-08"],
                    {"2026-07": [_p("JE-1", "2026-07", ttc=50.0), _p("JE-2", "2026-07", ttc=50.0)]},
                    {"2026-07": _envoi("Z7", preuve="marque")},
                    {"Z7": _contenu("2026-08-20", [_e("", 50.0, "", "", "2026-07-10")],
                                    methode=V.METHODE_EMPREINTE)})
        m = b["mois"][0]
        self.assertEqual(m["methode"], V.METHODE_EMPREINTE)
        self.assertEqual(len([l for l in m["lignes"] if l["etat"] == V.PIECE_MANQUANTE]), 1)

    def test_une_ecriture_refaite_apres_l_envoi_n_est_pas_jamais_partie(self):
        # Leasing d'aout annule et recree le 30/10 sur un autre compte : le comptable a l'ancien.
        b = V.bilan(["2026-08", "2026-09"],
                    {"2026-08": [_p("JE-963", dt="Journal Entry", ttc=960.344, jour="19",
                                    tiers="Zitouna")]},
                    {"2026-08": _envoi("Z8")},
                    {"Z8": _contenu("2026-09-08", [_e("JE-614", 960.344, "Journal Entry",
                                                      "depenses", "2026-08-19",
                                                      "Amortissement Cumulé")])},
                    statuts={("Journal Entry", "JE-614"): 2})
        m = b["mois"][0]
        self.assertEqual([(l["document_name"], l["etat"], l.get("remplace")) for l in m["lignes"]],
                         [("JE-963", V.PIECE_REFAITE, "JE-614")])
        self.assertEqual(m["statut"], V.MOIS_PARTI)
        self.assertEqual(b["nb_refaites"], 1)
        self.assertEqual(b["nb_a_regulariser"], 0)
        self.assertTrue(b["vert"])

    def test_l_appariement_est_un_a_un_et_exige_le_meme_type(self):
        b = V.bilan(["2026-08", "2026-09"],
                    {"2026-08": [_p("JE-A", dt="Journal Entry", ttc=50.0),
                                 _p("JE-B", dt="Journal Entry", ttc=50.0),
                                 _p("PI-C", ttc=70.0)]},
                    {"2026-08": _envoi("Z8")},
                    {"Z8": _contenu("2026-09-08", [_e("JE-OLD", 50.0, "Journal Entry"),
                                                   _e("JE-OLD2", 70.0, "Journal Entry")])})
        etats = sorted((l["document_name"], l["etat"]) for l in b["mois"][0]["lignes"])
        self.assertEqual(etats, [("JE-A", V.PIECE_REFAITE), ("JE-B", V.PIECE_MANQUANTE),
                                 ("JE-OLD2", V.PIECE_DISPARUE), ("PI-C", V.PIECE_MANQUANTE)])

    def test_une_piece_toujours_validee_mais_sortie_du_dossier_n_a_pas_disparu(self):
        b = V.bilan(["2026-08", "2026-09"], {"2026-08": []}, {"2026-08": _envoi("Z8")},
                    {"Z8": _contenu("2026-09-08", [_e("JE-607", 620.338, "Journal Entry")])},
                    statuts={("Journal Entry", "JE-607"): 1})
        self.assertEqual([l["etat"] for l in b["mois"][0]["lignes"]], [V.PIECE_HORS_DOSSIER])
        self.assertEqual(b["mois"][0]["statut"], V.MOIS_PARTI)
        self.assertEqual(b["nb_hors_dossier"], 1)
        self.assertEqual(b["nb_a_regulariser"], 0)

    def test_un_mois_ancien_jamais_marque_est_sans_preuve(self):
        # Angle mort n° 1 : juillet n'etait regarde par personne.
        b = V.bilan(["2026-07", "2026-08", "2026-09"],
                    {"2026-07": [_p("JE-1", "2026-07")], "2026-08": [_p("PI-1")]},
                    {"2026-08": _envoi("Z8")}, {"Z8": _contenu("2026-09-08", [_e("PI-1")])})
        self.assertEqual([m["statut"] for m in b["mois"]],
                         [V.MOIS_SANS_PREUVE, V.MOIS_PARTI, V.MOIS_A_ENVOYER])
        self.assertEqual(b["mois_a_verifier"], ["2026-07"])
        self.assertFalse(b["vert"])
        # Un trou en tete interdit « tout est parti jusqu'a aout ».
        self.assertIsNone(b["tout_parti_jusqua"])
        # Ses pieces ne sont pas comptees une a une : c'est le MOIS qui est a verifier.
        self.assertEqual(b["nb_a_regulariser"], 0)

    def test_marque_envoye_sans_archive_est_archive_perdue(self):
        b = V.bilan(["2026-08", "2026-09"], {"2026-08": [_p("PI-1")]},
                    {"2026-08": _envoi(preuve="marque")}, {})
        self.assertEqual(b["mois"][0]["statut"], V.MOIS_ARCHIVE_PERDUE)
        self.assertEqual(b["mois_a_verifier"], ["2026-08"])

    def test_aucun_mois_a_controler(self):
        b = V.bilan([], {}, {}, {})
        self.assertTrue(b["vert"])
        self.assertEqual(b["mois"], [])


class TestReglesSimples(unittest.TestCase):

    def test_mois_a_controler_passe_l_annee(self):
        self.assertEqual(V.mois_a_controler("2027-01", "2026-11"), ["2026-11", "2026-12", "2027-01"])
        self.assertEqual(V.mois_a_controler("2026-06"), [])
        self.assertEqual(V.mois_a_controler("2026-07")[0], V.DEBUT_CONTROLE)

    def test_archive_du_marquage_prend_la_derniere_avant_l_envoi(self):
        archives = [{"name": "A", "creation": "2026-09-08 21:05:38"},
                    {"name": "B", "creation": "2026-10-07 15:13:45"},
                    {"name": "C", "creation": "2026-10-20 10:00:00"}]
        # Envoi date a la constitution (depuis le 27/11) : l'egalite est le cas normal.
        self.assertEqual(V.archive_du_marquage(archives, "2026-10-07 15:13:45.787559")["name"], "B")
        # Envoi date du clic (avant le 27/11) : la derniere anterieure.
        self.assertEqual(V.archive_du_marquage(archives, "2026-10-07 15:22:00")["name"], "B")
        self.assertIsNone(V.archive_du_marquage(archives, "2026-09-01 00:00:00"))
        self.assertIsNone(V.archive_du_marquage(archives, None))

    def test_famille_du_bloc(self):
        self.assertEqual(V.famille_du_bloc("retenues"), V.FAMILLE_CERTIFICAT)
        self.assertEqual(V.famille_du_bloc("achats"), V.FAMILLE_CHARGE)
        self.assertEqual(V.famille_du_bloc("depenses"), V.FAMILLE_CHARGE)


def _zip(membres):
    flux = io.BytesIO()
    with zipfile.ZipFile(flux, "w") as z:
        for nom, contenu in membres.items():
            z.writestr(nom, contenu)
    return flux.getvalue()


class TestManifesteEtArchive(unittest.TestCase):

    def _factures(self):
        return {"factures": [{"facture": "ACC-SINV-1", "nom_dossier": "FAC-10-2026-02468",
                              "date": "2026-10-03", "client_nom": "Parfiona", "ttc": 150.5}]}

    def test_le_manifeste_nomme_les_factures_de_vente(self):
        m = A.manifeste("2026-12", {"blocs": []}, None, "2027-01-05",
                        donnees_factures=self._factures())
        self.assertEqual(m["factures"], [{"document_type": "Sales Invoice",
                                          "document_name": "ACC-SINV-1",
                                          "nom": "FAC-10-2026-02468", "date": "2026-10-03",
                                          "tiers": "Parfiona", "ttc": 150.5}])
        # Sans changer de version : un manifeste avec factures reste exploitable.
        self.assertIsNone(A.defaut_du_manifeste(m, "2026-12"))

    def test_sans_factures_le_manifeste_reste_celui_d_avant(self):
        m = A.manifeste("2026-12", {"blocs": []})
        self.assertNotIn("factures", m)

    def test_pdf_des_factures_depuis_des_octets_ou_un_chemin(self):
        octets = _zip({
            "2026-10/Chiffre D'affaire Facturé/FAC-10-2026-02468 - Parfiona.pdf": b"%PDF",
            "2026-10/Dépenses/facture.pdf": b"%PDF",
            "2026-10/manifeste.json": b'{"version": 1}',
        })
        self.assertEqual(A.pdf_des_factures(octets), {"FAC-10-2026-02468 - Parfiona.pdf"})
        with tempfile.TemporaryDirectory() as d:
            chemin = os.path.join(d, "Dossier facturation 2026-10 (20261110-1709).zip")
            with open(chemin, "wb") as f:
                f.write(octets)
            self.assertEqual(A.pdf_des_factures(chemin), {"FAC-10-2026-02468 - Parfiona.pdf"})
            self.assertEqual(A.lire_manifeste(chemin), {"version": 1})
            self.assertEqual(A.pieces_de_l_archive(chemin), {"facture.pdf"})

    def test_le_nom_du_dossier_pdf_est_celui_de_la_constitution(self):
        from bank_retenue_sync.facturation import dossier as D

        self.assertEqual(D.DOSSIER_PDF, A.DOSSIER_PDF_FACTURES)


class TestEnvoiParEmail(unittest.TestCase):

    def test_adresses(self):
        self.assertEqual(E.adresses("a@x.tn, b@y.tn;\nA@x.tn  c@z.tn"),
                         ["a@x.tn", "b@y.tn", "c@z.tn"])
        self.assertEqual(E.adresses(None), [])

    def test_validite_du_lien(self):
        self.assertEqual(E.jours_du_lien(None), 30)
        self.assertEqual(E.jours_du_lien(0), 30)
        self.assertEqual(E.jours_du_lien(7), 7)
        self.assertEqual(E.jours_du_lien(400), E.JOURS_MAX)
        self.assertEqual(E.jours_du_lien(-5), 1)

    def test_la_cle_n_est_jamais_conservee_telle_quelle(self):
        self.assertEqual(E.hash_cle("abc"), E.hash_cle("abc"))
        self.assertNotEqual(E.hash_cle("abc"), "abc")
        self.assertEqual(len(E.hash_cle("abc")), 64)

    def test_le_message_echappe_le_mot_libre_et_porte_le_lien(self):
        sujet, html = E.corps_du_message("octobre 2026", "https://x/dossier-comptable?cle=K",
                                         "16/01/2027", "50,3 Mo", "Aqua World & Servicing",
                                         note="<script>alert(1)</script>")
        self.assertEqual(sujet, "Aqua World & Servicing — Dossier de facturation octobre 2026")
        self.assertIn("https://x/dossier-comptable?cle=K", html)
        self.assertIn("16/01/2027", html)
        self.assertNotIn("<script>", html)

    def test_un_renvoi_se_dit(self):
        sujet, html = E.corps_du_message("août 2026", "L", "E", "T", "S", renvoi=True)
        self.assertIn("version complétée", sujet)
        self.assertIn("remplace la précédente", html)

    def test_la_page_du_lien_existe_sous_la_route_de_l_e_mail(self):
        # 17/12/2026 : « dossier_comptable.html » rendait une 404 sur /dossier-comptable. Frappe
        # cherche le gabarit sous le nom de la route (tiret) et le controleur avec un tiret bas.
        import bank_retenue_sync

        pages = os.path.join(os.path.dirname(bank_retenue_sync.__file__), "templates", "pages")
        self.assertTrue(os.path.exists(os.path.join(pages, E.ROUTE + ".html")))
        self.assertTrue(os.path.exists(os.path.join(pages, E.ROUTE.replace("-", "_") + ".py")))

    def test_verbes_et_acces(self):
        verbes = frappe.allowed_http_methods_for_whitelisted_func
        # Un e-mail vers l'exterieur ne part pas en suivant un lien.
        self.assertEqual(verbes[E.envoyer_au_comptable], ["POST"])
        self.assertEqual(verbes[E.revoquer_lien], ["POST"])
        # Le comptable n'a pas de compte : le telechargement est ouvert aux invites, en POST
        # seulement (les antivirus de messagerie suivent les liens en GET).
        self.assertEqual(verbes[E.telecharger], ["POST"])
        self.assertIn(E.telecharger, frappe.guest_methods)
        for fn in (E.envoyer_au_comptable, E.revoquer_lien, E.get_envois, E.etat_des_envois):
            self.assertNotIn(fn, frappe.guest_methods)


if __name__ == "__main__":
    unittest.main()
