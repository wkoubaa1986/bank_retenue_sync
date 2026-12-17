"""/dossier-comptable#cle=… : la page que le lien de l'e-mail ouvre chez le comptable.

⚠️ ELLE NE TELECHARGE RIEN. Les antivirus de messagerie ouvrent les liens des e-mails pour les
inspecter : si l'ouverture telechargeait, chaque inspection compterait comme « le comptable a
recupere le dossier ». La page montre le dossier ; c'est son bouton (un POST) qui telecharge, et
seul ce telechargement est journalise. Voir `api/envoi_comptable.py`.
"""
import frappe
from frappe.utils import format_datetime

from bank_retenue_sync.api import envoi_comptable as E
from bank_retenue_sync.facturation import periode

no_cache = 1
sitemap = 0


def get_context(context):
    context.no_breadcrumbs = 1
    context.title = "Dossier de facturation"
    context.metatags = {"robots": "noindex, nofollow"}
    context.jeton_session = (frappe.session.data or {}).get("csrf_token") or ""
    context.ouvrir_lien = not frappe.form_dict.get("cle")
    envoi, raison = E.envoi_par_cle(frappe.form_dict.get("cle"))
    context.raison = raison
    context.societe = E._societe()
    context.cle = ""
    if envoi and not raison:
        context.cle = frappe.form_dict.get("cle")
        context.libelle = periode.libelle(envoi.mois)
        context.pieces = E.fichiers_des_pieces(envoi)
        if envoi.fichier:
            context.taille = E._taille_lisible(envoi.taille)
            context.constitue_le = format_datetime(envoi.constitue_le, "dd/MM/yyyy HH:mm")
            context.nom_fichier = envoi.nom_fichier
        else:
            context.nom_fichier = ""
        context.expire_le = format_datetime(envoi.expire_le, "dd/MM/yyyy")
        context.action = "/api/method/bank_retenue_sync.api.envoi_comptable.telecharger"
    return context
