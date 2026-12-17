"""Pièces seules ou en complément du dossier. Hors site, sans file d'e-mail ni accès externe."""
import hashlib
import inspect
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import frappe
import jinja2

from bank_retenue_sync.api import envoi_comptable as E
from bank_retenue_sync.facturation import envois as V
from bank_retenue_sync.facturation import pieces_envoi as P
from bank_retenue_sync.templates.pages import dossier_comptable as page


def piece(nom="PAY", dt="Payment Entry", **kw):
    return dict(document_type=dt, document_name=nom, **kw)


def fiche(nom="PAY", dt="Payment Entry"):
    return piece(nom, dt, date="2026-05-21", tiers="Tiers", reference="Réf",
                 libelle=P.TYPES[dt][0], ttc=500)


def copie(nom="PAY", identifiant="ligne", fichier="F", contenu=b"PDF", impression=1):
    return frappe._dict(**piece(nom), name=identifiant, fichier=fichier, impression=impression,
                        nom_fichier=nom + ".pdf", taille=len(contenu), date_piece="2026-05-21",
                        empreinte=hashlib.sha256(contenu).hexdigest())


class TestSelection(unittest.TestCase):
    def setUp(self):
        self.f = self.enterContext(mock.patch.object(P, "frappe"))
        self.f.throw.side_effect = ValueError
        self.f.get_list.return_value = []

    def test_recherche_gardee_et_limitee_aux_pieces_validees(self):
        self.assertNotIn(E.rechercher_pieces, frappe.guest_methods)
        self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[E.rechercher_pieces], ["POST"])
        self.f.has_permission.side_effect = lambda dt, action: dt != "Sales Invoice"
        with mock.patch.object(E.C, "_guard") as guard:
            inspect.unwrap(E.rechercher_pieces)("Client")
        guard.assert_called_once_with(ecriture=True)
        self.assertEqual({a.args[0] for a in self.f.get_list.call_args_list}, set(P.TYPES) - {"Sales Invoice"})
        for a in self.f.get_list.call_args_list:
            self.assertEqual(a.kwargs["filters"], {"docstatus": 1})
            self.assertIn(["name", "like", "%Client%"], a.kwargs["or_filters"])
            self.assertGreater(len(a.kwargs["or_filters"]), 2)

    def test_montant_avec_millimes_et_espace_insecable(self):
        P.rechercher("1\u202f234,567")
        for a in self.f.get_list.call_args_list:
            self.assertIn([P.TYPES[a.args[0]][3], "=", 1234.567], a.kwargs["or_filters"])

    def test_numero_fac_retrouve_le_mois_et_le_numero_stocke(self):
        def ventes(dt, **kw):
            if dt == "Sales Invoice":
                self.assertIn("1151", kw["filters"]["custom_numero_facture"][1])
                self.assertEqual(kw["filters"]["posting_date"], ["between", ["2026-02-01", "2026-02-28"]])
                return [frappe._dict(name="S", posting_date="2026-02-11", custom_numero_facture="1151")]
            return []
        self.f.get_list.side_effect = ventes
        self.assertEqual(P.rechercher("fac-02-2026-01151")[0]["reference"], "FAC-02-2026-01151")
        paiements = self.f.get_list.call_args_list[2]
        self.assertIn(["Payment Entry Reference", "reference_name", "in", ["S"]], paiements.kwargs["or_filters"])

    def test_selection_unique_sans_fichier_ni_montant_du_navigateur(self):
        p = piece(fichier="étranger", ttc=10)
        self.assertEqual(P.selection(json.dumps([p, p])), [("Payment Entry", "PAY")])
        for valeur in ("[", {}, "null", [None], [piece(dt="File")], [piece(nom={"name": "x"})], [piece("")]):
            with self.subTest(valeur=valeur), self.assertRaises(ValueError):
                P.selection(valeur)

    def test_validation_et_droits_relus_avant_le_pdf(self):
        doc = self.f.get_doc.return_value
        doc.name = "PAY"
        for doc.docstatus in (0, 2):
            with self.assertRaises(ValueError):
                P.preparer(P.selection([piece()]), mock.Mock())
        doc.docstatus = 1
        doc.check_permission.side_effect = [None, PermissionError]
        with self.assertRaises(PermissionError):
            P.preparer(P.selection([piece()]), mock.Mock())
        self.f.get_print.assert_not_called()

    def test_ttc_du_bilan_et_pas_le_montant_paye_un_seul_calcul_par_mois(self):
        self.f.get_doc.side_effect = lambda dt, n: frappe._dict(
            name=n, docstatus=1, posting_date="2026-05-21", paid_amount=5, check_permission=mock.Mock())
        calcul = mock.Mock(return_value=[piece(ttc=500), piece("ZERO", ttc=0)])
        fiches = P.preparer(P.selection([piece(), piece("ZERO"), piece("HORS")]), calcul)
        calcul.assert_called_once_with("2026-05")
        self.assertEqual([x["ttc"] for x in fiches], [500, 0, None])

    def test_pdf_francais_et_retour_a_la_langue_initiale_meme_si_echec(self):
        self.f.local.lang = "ar"
        def rendu(*args, **kwargs):
            self.assertEqual(self.f.local.lang, "fr")
            return b"%PDF-1"
        with mock.patch.object(P.dossier, "_format_disponible", return_value="Format"), \
                mock.patch.object(P.dossier, "_entete_disponible", return_value="Entête"), \
                mock.patch.object(P.dossier, "_pdf", side_effect=rendu) as pdf:
            P._imprimer("Sales Invoice", "S")
            pdf.assert_called_once_with("S", "Format", "Entête")
        self.assertEqual(self.f.local.lang, "ar")
        self.f.get_print.return_value = b"Erreur"
        with self.assertRaises(ValueError):
            P._imprimer("Journal Entry", "J")
        self.assertEqual(self.f.local.lang, "ar")
        self.f.get_print.assert_called_once_with("Journal Entry", "J", as_pdf=True)

    def test_paiement_avec_scan_direct_et_certificat_sur_facture_sans_les_autres_scans(self):
        direct = frappe._dict(attached_to_doctype="Payment Entry", attached_to_name="PAY", file_url="direct")
        cert = frappe._dict(attached_to_doctype="Sales Invoice", attached_to_name="S", file_url="manuel")
        autre = frappe._dict(dict(cert, file_url="autre"))
        facture = frappe._dict(docstatus=1, check_permission=mock.Mock())
        self.f.get_all.side_effect = [["A"], [frappe._dict(pdf_file="manuel"), frappe._dict(pdf_file="direct")],
                                      ["S"], ["B", "C"]]
        self.f.get_doc.side_effect = [direct, cert, facture, autre]
        self.assertEqual(list(P._sources("Payment Entry", "PAY")), [direct, cert])
        self.assertEqual(self.f.get_all.call_args_list[1].kwargs["filters"]["payment_entry"], "PAY")
        self.assertEqual(self.f.get_all.call_args.kwargs["filters"]["file_url"], ["in", ["manuel"]])
        facture.check_permission.assert_called_once_with("read")

    def test_fichier_distant_ou_illisible_refuse(self):
        f = mock.Mock(is_remote_file=True, file_name="annexe.pdf")
        with self.assertRaises(ValueError):
            P._lire_source(f)
        f.get_full_path.assert_not_called()
        f.is_remote_file = False
        f.get_full_path.side_effect = FileNotFoundError
        with self.assertRaises(ValueError):
            P._lire_source(f)
        f.validate_file_path.assert_called_once()

    def test_certificat_annonce_mais_manquant_sur_la_facture(self):
        self.f.get_all.side_effect = [[], [frappe._dict(pdf_file="certificat")], ["S"], []]
        with self.assertRaises(ValueError):
            list(P._sources("Payment Entry", "PAY"))


class TestCopies(unittest.TestCase):
    def test_isolation_des_copies_avec_le_stockage_file_de_frappe(self):
        """Vraie écriture des octets par File dans un dossier temporaire, sans site ni SQL."""
        from frappe.core.doctype.file import file as stockage
        from pypdf import PdfWriter

        racine = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rep = racine / "private" / "files"
        rep.mkdir(parents=True)
        original = rep / "manuel.pdf"
        pdf = PdfWriter()
        pdf.add_blank_page(width=200, height=300)
        pdf.write(str(original))
        octets = original.read_bytes()
        self.enterContext(mock.patch.object(frappe.local, "site_path", str(racine), create=True))
        self.enterContext(mock.patch.object(stockage, "get_url", return_value="https://exemple.invalid"))
        self.enterContext(mock.patch.object(stockage, "call_hook_method"))
        self.enterContext(mock.patch.object(stockage, "get_hook_method", return_value=None))
        f = self.enterContext(mock.patch.object(stockage, "frappe"))
        self.enterContext(mock.patch.object(P, "frappe", f))
        f.request = None
        f.get_all.return_value = []
        f.get_meta.return_value.max_attachments = 0
        f.form_dict.file_size = None
        fichiers = []

        def creer(data):
            # Éviter la lecture des métadonnées et l'insertion en base uniquement.
            doc = stockage.File.__new__(stockage.File)
            doc.__dict__.update(data, flags=frappe._dict(), file_url=None, is_folder=0, decode=False,
                                attached_to_field=None, thumbnail_url=None,
                                name=str(len(fichiers)), folder="Home", __islocal=True)
            def inserer(ignore_permissions):
                doc.flags.ignore_permissions = ignore_permissions
                doc.before_insert()
                doc.validate()
                fichiers.append(doc)
            doc.insert = inserer
            doc.check_max_file_size = lambda: len(doc._content)
            return doc

        f.get_doc.side_effect = creer
        source = mock.Mock(is_remote_file=False, file_name="manuel.pdf", file_url="/private/files/manuel.pdf")
        source.get_full_path.return_value = original
        envoi = frappe._dict(doctype=E.DOCTYPE, name="ENV", append=mock.Mock())
        with mock.patch.object(P, "_sources", return_value=[source]), \
                mock.patch.object(P, "_imprimer", return_value=octets):
            P.figer(envoi, [fiche()])
        original.write_bytes(b"remplacement")
        self.assertEqual(len(fichiers), 2)
        self.assertEqual(len({d.file_url for d in fichiers}), 2)
        f.get_value.assert_not_called()
        for doc, appel in zip(fichiers, envoi.append.call_args_list):
            self.assertEqual(doc.attached_to_doctype, E.DOCTYPE)
            self.assertEqual(doc.attached_to_name, "ENV")
            self.assertTrue(doc.is_private)
            self.assertEqual(Path(doc.get_full_path()).read_bytes(), octets)
            self.assertEqual(appel.args[1]["empreinte"], hashlib.sha256(octets).hexdigest())
            self.assertEqual(appel.args[1]["mois_piece"], "2026-05")
            self.assertEqual(appel.args[1]["ttc"], 500)
        self.assertEqual([a.args[1]["impression"] for a in envoi.append.call_args_list], [1, 0])
        for appel in f.db.after_rollback.add.call_args_list:
            if not inspect.ismethod(appel.args[0]):
                appel.args[0]()
        self.assertEqual(list(rep.iterdir()), [original])


class TestEnvoi(unittest.TestCase):
    def setUp(self):
        self.f = self.enterContext(mock.patch.object(E, "frappe"))
        self.f.throw.side_effect = ValueError
        self.f.utils.validate_email_address.side_effect = lambda x: x
        self.f.session.user = "Auteur"
        self.f.db.exists.return_value = False
        self.enterContext(mock.patch.object(E.C, "_guard"))
        self.marquer = self.enterContext(mock.patch.object(E.C, "enregistrer_envoi", return_value={
            "deja_parties": [{"dossier": "2026-11"}]}))
        for nom, valeur in dict(_reglages={"jours": 30, "copie": []}, _societe="Société",
                                get_url="https://exemple.invalid", format_datetime="date",
                                mode_envoi=E.MODE_SIMULATION, now_datetime=datetime(2026, 12, 1)).items():
            self.enterContext(mock.patch.object(E, nom, return_value=valeur))
        self.preparer = self.enterContext(mock.patch.object(P, "preparer", return_value=[fiche()]))
        self.figer = self.enterContext(mock.patch.object(P, "figer"))
        self.archive = self.enterContext(mock.patch.object(E, "_derniere_archive", return_value=frappe._dict(
            name="ZIP", file_name="Dossier.zip", creation=datetime(2026, 9, 1))))
        self.doc = frappe._dict()
        def charger(data, *args):
            if isinstance(data, dict):
                self.doc.update(data)
                self.doc.update(name="ENV", insert=mock.Mock(return_value=self.doc), db_set=self.doc.update)
            return self.doc
        self.f.get_doc.side_effect = charger

    def envoyer(self, avec_dossier="0", pieces=None):
        return inspect.unwrap(E.envoyer_au_comptable)(
            "2026-08", fichier="ZIP", avec_dossier=avec_dossier,
            pieces=[piece()] if pieces is None else pieces, note="Question <b> ?", destinataires="a@example.invalid")

    def test_sans_zip_pas_de_marquage_et_aucune_file(self):
        r = self.envoyer()
        self.assertEqual(r["envoi"]["statut"], "Simulé")
        self.assertIn("Aucun mois", r["message"])
        self.assertEqual(r["deja_parties"], [])
        self.assertEqual(self.doc.mois, "2026-08")
        self.assertIsNone(self.doc.fichier)
        self.assertIsNone(self.doc.constitue_le)
        self.assertEqual(self.doc.sujet, "Société — Pièces complémentaires")
        self.assertNotIn("août", self.doc.message)
        self.assertIn("Question &lt;b&gt;", self.doc.message)
        self.assertIn("PAY", self.doc.message)
        self.archive.assert_not_called()
        self.figer.assert_called_once()
        self.marquer.assert_not_called()
        self.f.sendmail.assert_not_called()

    def test_reprise_smtp_sans_zip_ne_marque_pas_le_mois(self):
        self.doc.update(statut="En cours", fichier=None, email_queue="File")
        self.doc.db_set = self.doc.update
        self.f.db.get_value.return_value = frappe._dict(status="Sent", modified=datetime(2026, 12, 1))
        E._actualiser(self.doc)
        self.assertEqual(self.doc.statut, "Envoyé")
        self.marquer.assert_not_called()

    def test_avec_zip_seul_le_mois_du_dossier_est_marque(self):
        with mock.patch.object(E, "_chemin", return_value=__file__), mock.patch.object(E, "_contenu"):
            r = self.envoyer("1")
        self.marquer.assert_called_once_with("2026-08", constitue_le=datetime(2026, 9, 1), envoye_par="Auteur")
        self.assertEqual(r["deja_parties"], [{"dossier": "2026-11"}])
        self.assertEqual(self.doc.fichier, "ZIP")
        self.assertIn("août", self.doc.sujet)
        self.assertIn("PAY", self.doc.message)
        self.assertEqual(self.f.db.exists.call_args.args[1]["fichier"], ["is", "set"])
        self.f.sendmail.assert_not_called()

    def test_aucun_envoi_vide_ou_incomplet(self):
        with self.assertRaises(ValueError):
            self.envoyer(pieces=[])
        self.f.get_doc.assert_not_called()
        self.figer.side_effect = OSError
        with self.assertRaises(OSError):
            self.envoyer()
        self.f.db.commit.assert_not_called()
        self.f.sendmail.assert_not_called()
        self.marquer.assert_not_called()


class TestPageEtTelechargement(unittest.TestCase):
    def setUp(self):
        self.f = self.enterContext(mock.patch.object(E, "frappe"))
        self.f.throw.side_effect = PermissionError
        self.f.PermissionError = PermissionError
        self.f.DoesNotExistError = FileNotFoundError
        self.f.local.response = frappe._dict()
        self.f.db.get_value.return_value = "ENV"
        self.f.get_request_header.return_value = "Agent"
        self.enterContext(mock.patch.object(E, "now_datetime", return_value=datetime(2026, 12, 1)))
        self.doc = frappe._dict(name="ENV", mois="2026-08", statut="Simulé", expire_le=datetime(2027, 1, 1),
                                pieces=[copie(), copie("PJ", "scan", "S", b"scan", 0)], append=mock.Mock())
        self.doc.db_set = self.doc.update
        self.rep = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pj = self.rep / "S"
        self.pj.write_bytes(b"scan")
        self.fichier = mock.Mock(attached_to_doctype=E.DOCTYPE, attached_to_name="ENV", is_private=1,
                                 is_remote_file=False)
        self.fichier.get_full_path.return_value = self.pj
        self.f.get_doc.side_effect = lambda dt, n, **kw: self.doc if dt == E.DOCTYPE else self.fichier

    def telecharger(self, identifiant=None):
        inspect.unwrap(E.telecharger)("cle", identifiant)

    def test_une_copie_un_post_un_telechargement_journalise(self):
        self.telecharger("scan")
        self.f.get_doc.assert_called_with("File", "S")
        self.assertEqual(self.f.local.response.filecontent, b"scan")
        self.assertEqual(self.f.local.response.filename, "PJ.pdf")
        self.assertEqual(self.doc.nb_telechargements, 1)
        self.assertEqual(self.doc.append.call_args.args[1]["piece"], "scan")
        self.assertEqual(self.doc.append.call_args.args[1]["nom_fichier"], "PJ.pdf")

    def test_pas_de_zip_ni_de_file_arbitraire_ni_de_ligne_d_un_autre_envoi(self):
        for identifiant in (None, "", "S", "ligne-etrangere", ["scan"]):
            with self.assertRaises(PermissionError):
                self.telecharger(identifiant)
        self.fichier.get_full_path.assert_not_called()
        self.doc.append.assert_not_called()

    def test_copie_deplacee_publique_modifiee_ou_absente(self):
        self.fichier.attached_to_name = "AUTRE"
        with self.assertRaises(PermissionError):
            self.telecharger("scan")
        self.fichier.attached_to_name = "ENV"
        self.fichier.is_private = 0
        with self.assertRaises(PermissionError):
            self.telecharger("scan")
        self.fichier.get_full_path.assert_not_called()
        self.fichier.is_private = 1
        self.pj.write_bytes(b"scan remplace")
        with self.assertRaises(PermissionError):
            self.telecharger("scan")
        self.fichier.get_full_path.return_value = self.rep / "absent"
        with self.assertRaises(PermissionError):
            self.telecharger("scan")
        self.doc.append.assert_not_called()
        self.assertFalse(self.f.local.response)

    def test_page_des_pieces_avec_et_sans_zip(self):
        source = (Path(page.__file__).parent / "dossier-comptable.html").read_text()
        env = jinja2.Environment(loader=jinja2.DictLoader({
            "templates/web.html": "{% block page_content %}{% endblock %}", "page": source}))
        self.doc.pieces[1].nom_fichier = "<scan>.pdf"
        self.doc.pieces[1].document_name = self.doc.pieces[0].document_name
        with mock.patch.object(page, "frappe", self.f), mock.patch.object(E, "_societe", return_value="S"), \
                mock.patch.object(page, "format_datetime", return_value="Date"):
            self.f.form_dict = {"cle": "cle"}
            self.f.session.data = {}
            for archive in (False, True):
                self.doc.fichier = "ZIP" if archive else None
                self.doc.nom_fichier = "Archive.zip" if archive else None
                ctx = frappe._dict()
                page.get_context(ctx)
                html = env.get_template("page").render(**ctx)
                self.assertEqual(html.count('method="POST"'), 2 + int(archive))
                self.assertEqual(html.count('name="piece"'), 2)
                self.assertEqual("Télécharger le dossier" in html, archive)
                if archive:
                    self.assertLess(html.index("Archive.zip"), html.index("PAY.pdf"))
                self.assertIn("&lt;scan&gt;", html)
                self.assertNotIn("private/files", html)
                self.assertNotIn("empreinte", html)
        self.doc.append.assert_not_called()
