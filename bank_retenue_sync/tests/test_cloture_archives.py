"""Les garde-fous de l API des archives : quel verbe HTTP, quel role, quel fichier.

`supprimer_dossier` efface un ZIP du disque sans retour possible, et ce ZIP a pu etre remis au
comptable. Trois barrieres le protegent, et chacune a deja manque quelque part :

  · le VERBE — `@frappe.whitelist()` sans argument ouvre GET, POST, PUT et DELETE. Une
    destruction atteignable en NAVIGUANT vers une URL part avec la session du gestionnaire, sans
    confirmation, et hors de la protection CSRF que Frappe n applique qu aux requetes non
    idempotentes ;
  · le ROLE — lecture pour tout le monde, ecriture pour les gestionnaires seuls ;
  · le NOM DU FICHIER — sans lui, la methode devient une porte ouverte sur n importe quel fichier
    prive du site.

⚠️ SANS SITE, DONC AVEC UN FAUX `frappe`. Le module `cloture` fait `import frappe` puis
`frappe.db`, `frappe.only_for`, `frappe.delete_doc` : remplacer cet attribut de module suffit a
executer la methode pour de vrai, sans base, et a REGARDER si la suppression a eu lieu. C est ce
qui distingue ces tests d une relecture de source : ils appellent la fonction.
"""
import unittest
from datetime import datetime
from unittest import mock

import frappe

from bank_retenue_sync.api import cloture

ARCHIVE = "Dossier facturation 2026-07 (20260801-1030).zip"

FICHIERS = {
    "F-DOSSIER": {"name": "F-DOSSIER", "file_name": ARCHIVE, "is_private": 1,
                  "creation": "2026-08-01 10:30:00"},
    "F-AOUT": {"name": "F-AOUT", "file_name": "Dossier facturation 2026-08 (20260901-0900).zip",
               "is_private": 1, "creation": "2026-09-01 09:00:00"},
    "F-PAIE": {"name": "F-PAIE", "file_name": "Bulletin de paie juillet.pdf", "is_private": 1,
               "creation": "2026-08-02 08:00:00"},
}


def _nu(fn):
    """La fonction sous le decorateur.

    `@frappe.whitelist` enveloppe la methode dans un validateur de types qui lit `frappe.local` —
    non lie hors site. On appelle donc la fonction enveloppee : ce qu on teste ici est son corps,
    pas la conversion des arguments d une requete HTTP.
    """
    return getattr(fn, "__wrapped__", fn)


class FauxDb:
    def __init__(self, envoyees=()):
        self.commits = 0
        # Les archives qu'un e-mail « Envoyer au comptable » a fait partir (BRS Envoi Comptable).
        self.envoyees = set(envoyees)

    def get_value(self, doctype, name, champs, as_dict=False):
        row = FICHIERS.get(name)
        return frappe._dict(row) if row else None

    def exists(self, doctype, filtres=None):
        if doctype == "BRS Envoi Comptable" and isinstance(filtres, dict):
            return "ENV-1" if filtres.get("fichier") in self.envoyees else None
        return None

    def commit(self):
        self.commits += 1


class FauxFrappe:
    """Juste ce que `supprimer_dossier` touche : les roles, la base, la suppression."""

    def __init__(self, roles, envoyees=()):
        self.roles = set(roles)
        self.db = FauxDb(envoyees)
        self.supprimes = []

    def only_for(self, roles):
        if not self.roles & set(roles):
            raise PermissionError("rôles insuffisants : %s" % sorted(self.roles))

    def throw(self, message, *args, **kwargs):
        raise ValueError(message)

    def delete_doc(self, doctype, name, **kwargs):
        self.supprimes.append((doctype, name, kwargs))


class TestVerbesHttp(unittest.TestCase):
    """Une destruction ne se declenche pas en suivant un lien."""

    def _verbes(self, fn):
        return frappe.allowed_http_methods_for_whitelisted_func[fn]

    def test_supprimer_un_dossier_n_est_atteignable_qu_en_post(self):
        self.assertEqual(self._verbes(cloture.supprimer_dossier), ["POST"])

    def test_get_put_et_delete_sont_refuses_sur_la_suppression(self):
        for verbe in ("GET", "PUT", "DELETE"):
            self.assertNotIn(verbe, self._verbes(cloture.supprimer_dossier))

    def test_le_telechargement_reste_ouvert_au_get(self):
        # Il est servi depuis un <a href> : le fermer au GET casserait le lien de l ecran.
        self.assertIn("GET", self._verbes(cloture.telecharger_dossier))

    def test_la_comparaison_ne_detruit_rien_et_reste_ouverte(self):
        self.assertIn("GET", self._verbes(cloture.comparer_archive))
        self.assertIn("POST", self._verbes(cloture.comparer_archive))


class TestSuppressionDUneArchive(unittest.TestCase):
    """Qui peut supprimer, et QUOI. Un refus doit laisser le disque intact."""

    def _supprimer(self, roles, fichier, mois="2026-07", envoyees=()):
        faux = FauxFrappe(roles, envoyees)
        with mock.patch.object(cloture, "frappe", faux), \
                mock.patch.object(cloture, "_", lambda texte: texte):
            try:
                resultat = _nu(cloture.supprimer_dossier)(mois=mois, fichier=fichier)
            except Exception as e:
                return faux, e
        return faux, resultat

    def test_un_gestionnaire_comptable_supprime_l_archive_du_mois(self):
        faux, resultat = self._supprimer(["Accounts Manager"], "F-DOSSIER")
        self.assertEqual([(d, n) for d, n, _ in faux.supprimes], [("File", "F-DOSSIER")])
        self.assertEqual(resultat["nom_fichier"], ARCHIVE)
        self.assertEqual(faux.db.commits, 1)

    def test_la_suppression_passe_outre_les_droits_du_fichier(self):
        # L archive appartient au worker (Administrator) : sans ce drapeau, le gestionnaire qui
        # vient de la demander se voit refuser sa propre archive.
        faux, _resultat = self._supprimer(["System Manager"], "F-DOSSIER")
        self.assertTrue(faux.supprimes[0][2].get("ignore_permissions"))

    def test_un_accounts_user_ne_supprime_rien(self):
        faux, erreur = self._supprimer(["Accounts User"], "F-DOSSIER")
        self.assertIsInstance(erreur, PermissionError)
        self.assertEqual(faux.supprimes, [])
        self.assertEqual(faux.db.commits, 0)

    def test_un_role_quelconque_ne_supprime_rien(self):
        faux, erreur = self._supprimer(["Employee"], "F-DOSSIER")
        self.assertIsInstance(erreur, PermissionError)
        self.assertEqual(faux.supprimes, [])

    def test_le_role_est_verifie_avant_meme_de_lire_le_fichier(self):
        faux, erreur = self._supprimer(["Accounts User"], "F-PAIE")
        self.assertIsInstance(erreur, PermissionError)
        self.assertEqual(faux.supprimes, [])

    def test_un_fichier_hors_motif_est_refuse(self):
        faux, erreur = self._supprimer(["Accounts Manager"], "F-PAIE")
        self.assertIsInstance(erreur, ValueError)
        self.assertIn("Archive introuvable", str(erreur))
        self.assertEqual(faux.supprimes, [])

    def test_l_archive_d_un_autre_mois_est_refusee(self):
        faux, erreur = self._supprimer(["Accounts Manager"], "F-AOUT")
        self.assertIsInstance(erreur, ValueError)
        self.assertEqual(faux.supprimes, [])

    def test_un_fichier_inconnu_ou_absent_est_refuse(self):
        for fichier in ("F-INEXISTANT", None, ""):
            faux, erreur = self._supprimer(["Accounts Manager"], fichier)
            self.assertIsInstance(erreur, ValueError, "fichier %r" % (fichier,))
            self.assertEqual(faux.supprimes, [])

    def test_une_archive_envoyee_par_e_mail_ne_se_supprime_pas(self):
        # Elle est la preuve de ce que le comptable a recu, et son lien peut encore servir.
        faux, erreur = self._supprimer(["Accounts Manager"], "F-DOSSIER", envoyees=["F-DOSSIER"])
        self.assertIsInstance(erreur, ValueError)
        self.assertIn("envoyée au comptable", str(erreur))
        self.assertEqual(faux.supprimes, [])
        self.assertEqual(faux.db.commits, 0)

    def test_les_roles_d_ecriture_excluent_le_simple_utilisateur_comptable(self):
        self.assertNotIn("Accounts User", cloture.ROLES_ECRITURE)
        self.assertIn("Accounts User", cloture.ROLES_LECTURE)


class TestEnregistrerEnvoi(unittest.TestCase):
    def setUp(self):
        self.doc = frappe._dict(statut="Brouillon", retardataires=[], date_envoi=None,
                                envoye_par=None, save=mock.Mock())
        self.doc.remove = self.doc.retardataires.remove
        self.archive = frappe._dict(creation=datetime(2026, 8, 1, 10, 30))
        faux = mock.Mock()
        faux.session.user = "lecteur"
        faux.utils.get_datetime = frappe.utils.get_datetime
        self.enterContext(mock.patch.object(cloture, "frappe", faux))
        self.enterContext(mock.patch.object(cloture, "_dossier_doc", return_value=self.doc))
        self.archives = self.enterContext(mock.patch.object(cloture.M_dossier, "archives",
                                                           return_value=[self.archive]))
        self.automatique = self.enterContext(mock.patch.object(cloture, "rattacher_auto"))

    def test_marquer_deux_fois_ne_change_pas_la_premiere_archive(self):
        _nu(cloture.marquer_envoye)("2026-07")
        self.assertEqual(self.doc.date_envoi, self.archive.creation)
        self.archives.return_value = [frappe._dict(creation=datetime(2026, 9, 1))]
        _nu(cloture.marquer_envoye)("2026-07")
        self.assertEqual(self.doc.date_envoi, self.archive.creation)
        self.doc.save.assert_called_once()

    def test_renvoi_ne_recule_pas_et_detache_uniquement_apres_le_zip(self):
        self.doc.statut = "Envoyé"
        self.doc.date_envoi = datetime(2026, 8, 1)
        for i, t in enumerate([None, self.archive.creation, datetime(2026, 8, 1, 10, 31)]):
            self.doc.retardataires.append(frappe._dict(document_type="Journal Entry",
                                                      document_name=str(i), rattachee_le=t))
        res = cloture.enregistrer_envoi("2026-07", self.archive.creation, envoye_par="auteur")
        self.assertEqual([r["document_name"] for r in res["reportees"]], ["2"])
        self.automatique.assert_called_once_with(force=True)
        for t in (self.archive.creation, datetime(2026, 8, 1)):
            cloture.enregistrer_envoi("2026-07", t)
        self.doc.save.assert_called_once()
        self.assertEqual(self.doc.date_envoi, self.archive.creation)
        self.assertEqual(self.doc.envoye_par, "auteur")

    def test_un_envoi_sans_date_peut_etre_complete_par_une_archive_connue(self):
        self.doc.statut = "Envoyé"
        cloture.enregistrer_envoi("2026-07", self.archive.creation)
        self.assertEqual(self.doc.date_envoi, self.archive.creation)


if __name__ == "__main__":
    unittest.main()
