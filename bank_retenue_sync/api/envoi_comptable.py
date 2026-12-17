"""Envoyer le dossier du mois au comptable depuis ERPNext — et savoir, a l'ouverture, ce qui est parti.

Demande du proprietaire (17/12/2026) : « envoyer l'e-mail directement de la facturation mensuelle,
comme ca j'ai la tracabilite, et un jour je pourrai l'automatiser » ; et « est-ce que je suis
certain que les pieces sont envoyees ? ».

⚠️ UN LIEN, PAS UNE PIECE JOINTE. Le ZIP d'un mois pese 45 a 55 Mo (les PDF des factures) : Gmail
refuse au-dela de 25 Mo. L'e-mail porte un lien PERSONNEL vers le ZIP fige, valable 30 jours par
defaut, revocable. Le journal conserve seulement l'empreinte de la clé. La file Frappe a besoin
du message jusqu'à son acceptation par SMTP, puis elle en efface le corps.

⚠️ « ENVOYE » = ACCEPTE PAR LE SERVEUR D'E-MAIL. Le mois ne passe a « Envoyé » qu'une fois le
message accepte (Email Queue « Sent »). Un refus laisse le mois tel quel et l'envoi en « Échec ».
L'archive partie est identifiee par son empreinte SHA-256 : le telechargement refuse un ZIP qui
aurait change depuis.

⚠️ UN TELECHARGEMENT N'EST COMPTE QU'EN POST. Les antivirus de messagerie (Outlook, Gmail)
ouvrent les liens des e-mails pour les inspecter : compter ces visites ferait croire que le
comptable a recupere le dossier. Le lien ouvre une page ; c'est son bouton qui telecharge.

⚠️ LE SITE DE DEVELOPPEMENT N'ENVOIE RIEN. Les e-mails y sont coupes (`mute_emails`) : un envoi y
est refuse, sauf si `brs_envoi_comptable_simulation` est pose dans site_config — l'envoi est alors
SIMULE de bout en bout (journal, lien, « Envoyé ») sans qu'aucun e-mail ne soit meme mis en file :
un e-mail en file partirait le jour ou quelqu'un rallumerait les envois sur le dev.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import zipfile

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import (add_days, cint, escape_html, format_datetime, get_datetime, get_url,
                          now_datetime)

from bank_retenue_sync.api import cloture as C
from bank_retenue_sync.facturation import archive as M_archive
from bank_retenue_sync.facturation import charges as M_charges
from bank_retenue_sync.facturation import dossier as M_dossier
from bank_retenue_sync.facturation import envois as M_envois
from bank_retenue_sync.facturation import factures as M_factures
from bank_retenue_sync.facturation import periode

DOCTYPE = "BRS Envoi Comptable"
SETTINGS = "Bank Retenue Sync Settings"
STATUTS_PARTIS = ("Envoyé", "Simulé")
JOURS_PAR_DEFAUT = 30
JOURS_MAX = 90
ROUTE = "dossier-comptable"
CONF_SIMULATION = "brs_envoi_comptable_simulation"

MODE_REEL = "reel"
MODE_SIMULATION = "simulation"
MODE_COUPE = "coupe"

_RX_SEPARATEURS = re.compile(r"[,;\s]+")


# ------------------------------------------------------------------ petites regles


def adresses(texte) -> list:
    """« a@x.tn, b@y.tn » ou une par ligne -> ["a@x.tn", "b@y.tn"], sans doublon, ordre garde."""
    out = []
    for a in _RX_SEPARATEURS.split(str(texte or "")):
        a = a.strip()
        if a and a.lower() not in {x.lower() for x in out}:
            out.append(a)
    return out


def _adresses_valides(texte, champ: str) -> list:
    out = adresses(texte)
    for a in out:
        if frappe.utils.validate_email_address(a) != a:
            frappe.throw(_("{0} : « {1} » n'est pas une adresse e-mail.").format(champ, escape_html(a)))
    return out


def jours_du_lien(valeur=None) -> int:
    """Vide ou 0 -> 30 jours ; jamais plus de 90 : un lien vers la comptabilite ne vit pas un an."""
    jours = cint(valeur) or JOURS_PAR_DEFAUT
    return max(1, min(jours, JOURS_MAX))


def hash_cle(cle: str) -> str:
    return hashlib.sha256((cle or "").encode("utf-8")).hexdigest()


def _sha256_fichier(chemin: str) -> str:
    h = hashlib.sha256()
    with open(chemin, "rb") as f:
        for bloc in iter(lambda: f.read(1024 * 1024), b""):
            h.update(bloc)
    return h.hexdigest()


def mode_envoi() -> str:
    """reel / simulation / coupe. Voir l'en-tete : le dev ne fait partir aucun e-mail."""
    if cint(frappe.conf.get(CONF_SIMULATION)):
        return MODE_SIMULATION
    if frappe.are_emails_muted():
        return MODE_COUPE
    return MODE_REEL


def _reglages() -> dict:
    s = frappe.get_cached_doc(SETTINGS)
    return {"destinataires": adresses(s.get("comptable_email")),
            "copie": adresses(s.get("comptable_copie")),
            "jours": jours_du_lien(s.get("envoi_lien_jours"))}


def _taille_lisible(octets) -> str:
    octets = cint(octets)
    if octets >= 1024 * 1024:
        return ("%.1f Mo" % (octets / 1024 / 1024)).replace(".", ",")
    return "%d Ko" % max(1, round(octets / 1024))


def _derniere_archive(mois: str, fichier=None):
    """L'archive a envoyer : celle choisie, sinon la plus recente du mois. Jamais un autre fichier."""
    if fichier:
        doc = C._archive_du_mois(mois, fichier)
    else:
        archives = M_dossier.archives(mois)
        if not archives:
            frappe.throw(_("Aucun dossier constitué pour {0} : constituez-le d'abord.").format(
                periode.libelle(mois)))
        doc = C._archive_du_mois(mois, archives[0].name)
    return doc


def _chemin(file_id: str) -> str:
    fichier = frappe.get_doc("File", file_id)
    if not fichier.is_private or fichier.is_remote_file:
        frappe.throw(_("Le dossier doit être une archive privée du site."), frappe.PermissionError)
    fichier.validate_file_path()
    return fichier.get_full_path()


def _societe() -> str:
    return frappe.defaults.get_global_default("company") or "Aqua World"


# ------------------------------------------------------------------ e-mail


def corps_du_message(libelle_mois: str, lien: str, expire_le: str, taille: str, societe: str,
                     note: str = "", renvoi: bool = False) -> tuple[str, str]:
    """(sujet, HTML) de l'e-mail au comptable. Fonction pure (le texte est echappe ici)."""
    sujet = "%s — Dossier de facturation %s%s" % (societe, libelle_mois,
                                                  " (version complétée)" if renvoi else "")
    note_html = ("<p>%s</p>" % escape_html(note).replace("\n", "<br>")) if (note or "").strip() else ""
    complement = ("<p>Cette version remplace la précédente : elle contient en plus les pièces "
                  "arrivées après le premier envoi.</p>") if renvoi else ""
    html = (
        "<p>Bonjour,</p>"
        "<p>Voici le dossier de facturation de <b>%(mois)s</b> : factures de vente (PDF), liste des "
        "charges avec leurs justificatifs, identification bancaire et caisse.</p>"
        "%(complement)s%(note)s"
        "<p style=\"margin:24px 0\"><a href=\"%(lien)s\" style=\"background:#1f6feb;color:#fff;"
        "padding:12px 20px;border-radius:6px;text-decoration:none;font-weight:bold\">"
        "Télécharger le dossier (%(taille)s)</a></p>"
        "<p style=\"color:#666;font-size:13px\">Ce lien est personnel et valable jusqu'au "
        "%(expire)s. S'il ne fonctionne plus, répondez simplement à cet e-mail.<br>"
        "Lien direct : %(lien)s</p>"
        "<p>Cordialement,<br>%(societe)s</p>"
    ) % {"mois": escape_html(libelle_mois), "complement": complement, "note": note_html,
         "lien": escape_html(lien), "taille": escape_html(taille), "expire": escape_html(expire_le),
         "societe": escape_html(societe)}
    return sujet, html


def _actualiser(envoi) -> None:
    """Un envoi « En cours » (ou en echec provisoire) dont la file d'e-mail a avance depuis.

    Les reprises automatiques restent « En cours » tant que Frappe peut réessayer.
    Une relance manuelle peut aussi faire partir un envoi noté « Échec ».
    """
    if envoi.statut not in ("En cours", "Échec") or not envoi.email_queue:
        return
    q = frappe.db.get_value("Email Queue", envoi.email_queue, ["status", "modified"], as_dict=True)
    if not q:
        return
    if q.status == "Sent":
        _finaliser(envoi, "Envoyé", q.modified)
    elif q.status == "Error" and envoi.statut != "Échec":
        envoi.db_set({"statut": "Échec", "erreur": _("Échec de l'envoi. Vérifiez la file d'e-mail.")})


def _finaliser(envoi, statut: str, envoye_le=None) -> None:
    envoi.db_set({"statut": statut, "envoye_le": envoye_le or now_datetime(), "erreur": None})
    # Le mois passe a « Envoyé », date a la constitution de CETTE archive — pas a l'instant de
    # l'e-mail : c'est ce qui separe une piece dans le dossier d'une retardataire.
    C.enregistrer_envoi(envoi.mois, constitue_le=envoi.constitue_le, envoye_par=envoi.envoye_par)


def _expedier(envoi, dests, cc, sujet, html):
    """Lie la file avant le premier essai SMTP. EmailQueue.send() valide ses propres transactions
    et propage les exceptions, y compris si un nouvel essai est déjà prévu par Frappe.
    """
    frappe.db.savepoint("avant_file_comptable")
    try:
        q = frappe.sendmail(recipients=dests, cc=cc, subject=sujet, message=html,
                            reference_doctype=DOCTYPE, reference_name=envoi.name,
                            add_unsubscribe_link=0, expose_recipients="header", now=False,
                            redact_message_after_send=True)
    except Exception as exc:
        # log_error() sans message inclurait les variables locales, donc la clé du lien.
        frappe.db.rollback(save_point="avant_file_comptable")
        frappe.log_error(title="Envoi au comptable : préparation impossible", message=type(exc).__name__,
                         reference_doctype=DOCTYPE, reference_name=envoi.name)
        envoi.db_set({"statut": "Échec", "erreur": _("Vérifiez le compte d'e-mail sortant.")})
        return

    # Frappe écarte les adresses désabonnées. Une copie seule ne suffit pas à prouver l'envoi.
    if not q or not set(dests + cc).issubset({r.recipient for r in q.recipients}):
        frappe.db.rollback(save_point="avant_file_comptable")
        envoi.db_set({"statut": "Échec", "erreur": _("Adresse écartée par Frappe. Vérifiez les "
                                                      "destinataires et les désabonnements.")})
        return
    envoi.db_set({"email_queue": q.name, "message_id": (q.message_id or "")[:140]})
    try:
        q.send()
    except Exception as exc:
        frappe.log_error(title="Envoi au comptable : erreur SMTP", message=type(exc).__name__,
                         reference_doctype=DOCTYPE, reference_name=envoi.name)
    _actualiser(envoi)


def _actualiser_reprises(mois=None):
    """Le bandeau doit aussi voir les reprises, même sans ouvrir l'historique du mois."""
    filtres = {"statut": ["in", ["En cours", "Échec"]], "email_queue": ["is", "set"]}
    if mois:
        filtres["mois"] = mois
    for nom in frappe.get_all(DOCTYPE, filters=filtres, pluck="name", limit_page_length=0):
        _actualiser(frappe.get_doc(DOCTYPE, nom, for_update=True))


# ------------------------------------------------------------------ methodes de la page


def _vue_envoi(e) -> dict:
    expire = get_datetime(e.expire_le) if e.expire_le else None
    return {
        "name": e.name, "statut": e.statut, "mois": e.mois,
        "destinataires": adresses(e.destinataires), "copie": adresses(e.copie),
        "envoye_le": format_datetime(e.envoye_le) if e.envoye_le else None,
        "envoye_par": e.envoye_par, "nom_fichier": e.nom_fichier,
        "taille": _taille_lisible(e.taille), "constitue_le": format_datetime(e.constitue_le)
        if e.constitue_le else None,
        "empreinte": (e.empreinte_zip or "")[:12],
        "expire_le": format_datetime(e.expire_le) if e.expire_le else None,
        "lien_actif": bool(e.statut in STATUTS_PARTIS and not e.lien_revoque
                           and expire and expire > now_datetime()),
        "lien_revoque": bool(e.lien_revoque),
        "nb_telechargements": cint(e.nb_telechargements),
        "premier_telechargement": format_datetime(e.premier_telechargement)
        if e.premier_telechargement else None,
        "dernier_telechargement": format_datetime(e.dernier_telechargement)
        if e.dernier_telechargement else None,
        "erreur": (e.erreur or "")[-300:],
    }


@frappe.whitelist(methods=["POST"])
def get_envois(mois=None) -> dict:
    """Ce que la fenetre « Envoyer au comptable » et l'historique du mois affichent."""
    C._guard()
    mois = periode.normaliser(mois)
    _actualiser_reprises(mois)
    envois = [frappe.get_doc(DOCTYPE, n) for n in frappe.get_all(
        DOCTYPE, filters={"mois": mois}, order_by="creation desc", pluck="name",
        limit_page_length=20)]
    archives = M_dossier.archives(mois)
    a = archives[0] if archives else None
    deja = frappe.db.get_value("BRS Dossier Mensuel", mois, "statut") == "Envoyé"
    return {
        "mois": mois,
        "libelle": periode.libelle(mois),
        "mode": mode_envoi(),
        "reglages": _reglages(),
        "deja_envoye": deja,
        "archive": {"name": a.name, "nom_fichier": a.file_name,
                    "creation": format_datetime(a.creation),
                    "taille": _taille_lisible(a.file_size)} if a else None,
        "envois": [_vue_envoi(e) for e in envois],
        "peut_envoyer": any(r in frappe.get_roles() for r in C.ROLES_ECRITURE),
        "en_cours": periode.est_en_cours(mois),
    }


@frappe.whitelist(methods=["POST"])
def envoyer_au_comptable(mois=None, fichier=None, destinataires=None, copie=None, jours=None,
                         note=None, memoriser=0) -> dict:
    """Envoie au comptable un e-mail portant un lien vers l'archive du mois, puis marque le mois.

    ⚠️ EN POST SEULEMENT, comme `supprimer_dossier` : un e-mail qui part vers l'exterieur ne doit
    pas etre atteignable en naviguant vers une URL.
    """
    C._guard(ecriture=True)
    mois = periode.normaliser(mois)
    C._refuser_mois_en_cours(mois)
    mode = mode_envoi()
    if mode == MODE_COUPE:
        frappe.throw(_("Les e-mails sont coupés sur ce site : rien ne partirait. "
                       "(Sur le site de développement, c'est voulu.)"))

    reglages = _reglages()
    dests = _adresses_valides(destinataires if destinataires is not None
                              else "\n".join(reglages["destinataires"]), _("Destinataire"))
    if not dests:
        frappe.throw(_("Indiquez l'adresse e-mail du comptable."))
    if len(dests) > 100:
        # QueueBuilder crée plusieurs files au-delà de 100 destinataires et ne les retourne pas.
        frappe.throw(_("Cet envoi accepte au maximum 100 destinataires."))
    cc = _adresses_valides(copie if copie is not None else "\n".join(reglages["copie"]),
                           _("Copie"))
    jours = jours_du_lien(jours if cint(jours) else reglages["jours"])
    if cint(memoriser):
        # Les adresses deviennent celles proposees au prochain envoi (Bank Retenue Sync Settings).
        frappe.db.set_single_value(SETTINGS, {"comptable_email": "\n".join(dests),
                                              "comptable_copie": "\n".join(cc)})
        frappe.clear_document_cache(SETTINGS, SETTINGS)

    archive = _derniere_archive(mois, fichier)
    chemin = _chemin(archive.name)
    try:
        _contenu({"name": archive.name, "creation": archive.creation}, mois, chemin=chemin)
        taille = os.path.getsize(chemin)
        empreinte = _sha256_fichier(chemin)
    except (OSError, ValueError, zipfile.BadZipFile):
        frappe.throw(_("Le dossier est illisible ou ne correspond pas au mois. Reconstituez-le."))
    renvoi = bool(frappe.db.exists(DOCTYPE, {"mois": mois, "statut": ["in", list(STATUTS_PARTIS)]}))

    cle = secrets.token_urlsafe(32)
    expire_le = add_days(now_datetime(), jours)
    # Le fragment reste dans le navigateur, hors des journaux des requêtes GET.
    lien = get_url("/%s#cle=%s" % (ROUTE, cle), allow_header_override=mode == MODE_SIMULATION)
    if mode == MODE_REEL and not lien.startswith("https://"):
        frappe.throw(_("Configurez l'adresse HTTPS du site avant d'envoyer le dossier."))
    sujet, html = corps_du_message(periode.libelle(mois), lien,
                                   format_datetime(expire_le, "dd/MM/yyyy"),
                                   _taille_lisible(taille), _societe(), note or "", renvoi)

    envoi = frappe.get_doc({
        "doctype": DOCTYPE, "mois": mois, "libelle": ("%s — %s" % (periode.libelle(mois),
                                                                  ", ".join(dests)))[:140],
        "statut": "En cours", "destinataires": "\n".join(dests), "copie": "\n".join(cc),
        "envoye_par": frappe.session.user, "sujet": sujet,
        "fichier": archive.name, "nom_fichier": archive.file_name, "taille": taille,
        "constitue_le": archive.creation, "empreinte_zip": empreinte,
        "expire_le": expire_le, "cle_hash": hash_cle(cle), "nb_telechargements": 0,
        # Le lien est retire du message conserve : la fiche ne doit pas donner acces au dossier.
        "message": html.replace(escape_html(lien), "[lien personnel]").replace(lien, "[lien personnel]"),
    }).insert(ignore_permissions=True)
    frappe.db.commit()

    if mode == MODE_SIMULATION:
        _finaliser(envoi, "Simulé")
        frappe.db.commit()
        return {"envoi": _vue_envoi(frappe.get_doc(DOCTYPE, envoi.name)), "mode": mode,
                # Sur le dev SEULEMENT : le lien est rendu a l'ecran pour pouvoir l'essayer.
                "lien_essai": lien,
                "message": _("Simulation : aucun e-mail n'est parti. Le mois est marqué envoyé "
                             "et le lien fonctionne sur ce site.")}

    _expedier(envoi, dests, cc, sujet, html)
    frappe.db.commit()
    envoi = frappe.get_doc(DOCTYPE, envoi.name)
    if envoi.statut == "Envoyé":
        message = _("E-mail envoyé à {0}. Le mois est marqué envoyé.").format(", ".join(dests))
    elif envoi.statut == "En cours":
        message = _("Envoi en attente ou partiel. Frappe peut réessayer. Vérifiez la file avant de renvoyer.")
    else:
        message = envoi.erreur or _("Échec de l'envoi.")
    return {"envoi": _vue_envoi(envoi), "mode": mode, "message": message}


@frappe.whitelist(methods=["POST"])
def revoquer_lien(envoi=None) -> dict:
    """Coupe le lien d'un envoi. L'envoi reste au journal ; le mois reste « Envoyé »."""
    C._guard(ecriture=True)
    doc = frappe.get_doc(DOCTYPE, envoi)
    if not doc.lien_revoque:
        doc.db_set({"lien_revoque": 1, "revoque_le": now_datetime(),
                    "revoque_par": frappe.session.user})
        frappe.db.commit()
    return {"envoi": _vue_envoi(frappe.get_doc(DOCTYPE, doc.name))}


# ------------------------------------------------------------------ le lien du comptable


def envoi_par_cle(cle, *, for_update=False) -> tuple:
    """(envoi, None) si le lien est bon, (None ou envoi, raison) sinon. Ne dit jamais pourquoi a
    quelqu'un qui n'a pas de cle valable : « lien inconnu » couvre la cle fausse."""
    cle = cle.strip() if isinstance(cle, str) else ""
    if not cle or len(cle) > 200:
        return None, "inconnu"
    nom = frappe.db.get_value(DOCTYPE, {"cle_hash": hash_cle(cle)}, "name")
    if not nom:
        return None, "inconnu"
    envoi = frappe.get_doc(DOCTYPE, nom, for_update=for_update)
    if envoi.statut not in STATUTS_PARTIS:
        # Le comptable peut ouvrir le lien après une reprise SMTP, avant l'équipe.
        # Cette lecture invitée ne change jamais le statut comptable.
        if not envoi.email_queue or frappe.db.get_value("Email Queue", envoi.email_queue, "status") != "Sent":
            return envoi, "inconnu"
    if envoi.lien_revoque:
        return envoi, "revoque"
    if not envoi.expire_le or get_datetime(envoi.expire_le) <= now_datetime():
        return envoi, "expire"
    if not envoi.fichier or not frappe.db.exists("File", envoi.fichier):
        return envoi, "archive"
    return envoi, None


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=30, seconds=3600)
def telecharger(cle=None):
    """Le telechargement du dossier par le comptable. Journalise, puis sert le ZIP.

    ⚠️ LE ZIP SERVI EST CELUI QUI EST PARTI. Son empreinte est recalculee et comparee a celle de
    l'envoi : un fichier remplace ou abime depuis est refuse plutot que servi sous le meme nom.
    """
    envoi, raison = envoi_par_cle(cle, for_update=True)
    if raison:
        frappe.throw(_("Ce lien n'est plus valable. Demandez un nouvel envoi."),
                     frappe.PermissionError)
    # Une seule lecture, avant le journal. Ce sont ces mêmes octets qui seront servis.
    try:
        with open(_chemin(envoi.fichier), "rb") as f:
            contenu = f.read()
    except (OSError, frappe.DoesNotExistError):
        frappe.throw(_("Le dossier est indisponible. Demandez un nouvel envoi."), frappe.PermissionError)
    if hashlib.sha256(contenu).hexdigest() != envoi.empreinte_zip:
        frappe.throw(_("Le dossier a changé depuis l'envoi : il n'est plus servi par ce lien. "
                       "Demandez un nouvel envoi."), frappe.PermissionError)

    maintenant = now_datetime()
    ligne = envoi.append("telechargements", {
        "telecharge_le": maintenant,
        "adresse_ip": (getattr(frappe.local, "request_ip", None) or "")[:60],
        "navigateur": (frappe.get_request_header("User-Agent") or "")[:300],
    })
    # Ne pas réenregistrer tout l'historique ni revalider la file qui peut être purgée à J+30.
    ligne.insert(ignore_permissions=True)
    envoi.db_set({"nb_telechargements": cint(envoi.nb_telechargements) + 1,
                  "premier_telechargement": envoi.premier_telechargement or maintenant,
                  "dernier_telechargement": maintenant})
    frappe.db.commit()

    frappe.local.response.filecontent = contenu
    frappe.local.response.filename = envoi.nom_fichier
    frappe.local.response.type = "download"


# ------------------------------------------------------------------ ce qui est parti


def _pieces_du_mois(mois: str) -> list:
    """Les pieces du mois telles qu'aujourd'hui : charges, certificats, factures de vente."""
    out = []
    for bloc in M_charges.liste(mois).get("blocs") or []:
        for ligne in bloc.get("lignes") or []:
            e = M_archive.entree(ligne, bloc.get("cle") or "", bloc.get("titre") or "")
            e["famille"] = M_envois.famille_du_bloc(bloc.get("cle"))
            out.append(e)
    for f in M_factures.liste(mois).get("factures") or []:
        out.append({"famille": M_envois.FAMILLE_FACTURE, "document_type": "Sales Invoice",
                    "document_name": f.get("facture"), "date": str(f.get("date") or "")[:10],
                    "tiers": f.get("client_nom") or f.get("client"),
                    "reference": f.get("nom_dossier"), "ttc": f.get("ttc"),
                    "prefixe_pdf": M_dossier._nettoyer(f.get("nom_dossier")) + " - "})
    return out


def _contenu(fichier: dict, mois: str, *, chemin=None) -> dict:
    """Vérifie l'empreinte enregistrée à l'envoi avant de se fier au contenu du ZIP."""
    chemin = chemin or _chemin(fichier["name"])
    empreintes = fichier.get("empreintes")
    if empreintes and empreintes != {_sha256_fichier(chemin)}:
        raise ValueError("Le ZIP a changé depuis l'envoi.")
    manifeste = M_archive.lire_manifeste(chemin)
    defaut = M_archive.defaut_du_manifeste(manifeste, mois)
    c = {"name": fichier["name"], "creation": str(fichier["creation"]),
         "pdfs": M_archive.pdf_des_factures(chemin)}
    if not defaut:
        c.update(methode=M_envois.METHODE_MANIFESTE, charges=manifeste.get("charges") or [],
                 retards=manifeste.get("retards") or [], factures=manifeste.get("factures") or [])
    else:
        if manifeste is not None:
            raise ValueError("Manifeste non exploitable pour ce mois.")
        charges = M_archive.lire_classeur_charges(chemin)
        if charges is None:
            raise ValueError("Classeur de charges absent ou illisible.")
        c.update(methode=M_envois.METHODE_EMPREINTE, retards=[], factures=[], charges=charges)
    return c


def _envois_prouves(mois_controles: list) -> tuple[dict, dict]:
    """({ mois -> envoi prouve }, { nom d'archive -> fiche File }) pour les mois controles."""
    par_mois, fichiers = {}, {}
    for mois in mois_controles:
        archives = M_dossier.archives(mois, limite=0)
        noms, preuves, empreintes = [], [], {}
        for e in frappe.get_all(DOCTYPE, filters={"mois": mois, "statut": ["in", list(STATUTS_PARTIS)]},
                                fields=["fichier", "statut", "empreinte_zip"], limit_page_length=0):
            empreintes.setdefault(e.fichier, set()).add(e.empreinte_zip)
            if e.fichier and e.fichier not in noms:
                noms.append(e.fichier)
                preuves.append("simulation" if e.statut == "Simulé" else "email")
        dossier = frappe.db.get_value("BRS Dossier Mensuel", mois, ["statut", "date_envoi"],
                                      as_dict=True)
        if dossier and dossier.statut == "Envoyé":
            a = M_envois.archive_du_marquage([dict(name=x.name, creation=x.creation)
                                              for x in archives], dossier.date_envoi)
            if a and a["name"] not in noms:
                noms.append(a["name"])
            if not noms or (a and a["name"] not in empreintes):
                preuves.append("marque")
        if not preuves:
            continue
        creations = [x.creation for x in archives if x.name in noms]
        par_mois[mois] = {"archives": noms, "preuve": preuves[0] if len(set(preuves)) == 1
                          else "+".join(sorted(set(preuves))),
                          "archive_du": str(max(creations)) if creations else None,
                          "date_envoi": str(dossier.date_envoi) if dossier and dossier.date_envoi
                          else None}
        for a in archives:
            if a.name in noms:
                fichiers[a.name] = {"name": a.name, "creation": a.creation, "mois": mois,
                                    "empreintes": empreintes.get(a.name)}
    return par_mois, fichiers


def _statuts_des_absentes(contenus: dict, pieces: dict) -> dict:
    """{ cle -> docstatus (None si supprimee) } des pieces parties qu'aucun mois ne liste plus."""
    du_jour = {M_envois.cle(p) for liste in pieces.values() for p in liste}
    absentes = {}
    for c in contenus.values():
        if c.get("methode") != M_envois.METHODE_MANIFESTE:
            continue
        for e in M_envois.entrees(c):
            k = M_envois.cle(e)
            if k[0] and k[1] and k not in du_jour:
                absentes.setdefault(k[0], set()).add(k[1])
    statuts = {}
    for doctype, noms in absentes.items():
        if doctype not in ("Journal Entry", "Purchase Invoice", "Payment Entry", "Sales Invoice"):
            continue
        trouves = {r.name: r.docstatus for r in frappe.get_all(
            doctype, filters={"name": ["in", sorted(noms)]}, fields=["name", "docstatus"],
            limit_page_length=0)}
        for n in noms:
            statuts[(doctype, n)] = trouves.get(n)
    return statuts


@frappe.whitelist(methods=["POST"])
def etat_des_envois() -> dict:
    """Le bandeau de la page : tout est-il parti chez le comptable, depuis juillet 2026 ?"""
    C._guard()
    dernier_clos = periode.normaliser(None)
    mois_controles = M_envois.mois_a_controler(dernier_clos)
    _actualiser_reprises()
    envois, fichiers = _envois_prouves(mois_controles)
    contenus = {}
    for nom, f in fichiers.items():
        try:
            contenus[nom] = _contenu(f, f["mois"])
        except Exception:
            frappe.log_error(title="Bilan des envois : archive illisible", message=frappe.get_traceback(),
                             reference_doctype="File",
                             reference_name=nom)
    pieces = {m: _pieces_du_mois(m) for m in mois_controles}
    rattachements = {(r.document_type, r.document_name): r.parent for r in frappe.get_all(
        "BRS Dossier Retardataire", fields=["document_type", "document_name", "parent"],
        limit_page_length=0)}
    res = M_envois.bilan(mois_controles, pieces, envois, contenus, rattachements,
                         statuts=_statuts_des_absentes(contenus, pieces))
    for m in res["mois"]:
        m["libelle"] = periode.libelle(m["mois"])
        if m.get("date_envoi"):
            m["date_envoi_libelle"] = format_datetime(m["date_envoi"])
        if m.get("archive_du"):
            m["archive_du_libelle"] = format_datetime(m["archive_du"])
        for l in m["lignes"]:
            if l.get("mois_dossier"):
                l["libelle_dossier"] = periode.libelle(l["mois_dossier"])
    res["libelle_debut"] = periode.libelle(res["debut"])
    if res.get("tout_parti_jusqua"):
        res["libelle_tout_parti"] = periode.libelle(res["tout_parti_jusqua"])
    res["libelles_a_verifier"] = [periode.libelle(m) for m in res["mois_a_verifier"]]
    res["libelles_a_envoyer"] = [periode.libelle(m) for m in res["mois_a_envoyer"]]
    res["mode"] = mode_envoi()
    return res
