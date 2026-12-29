"""API de la page « Facturation mensuelle ».

Un onglet, une methode. Le JS ne calcule aucun montant : il affiche ce que ces methodes rendent,
comme le fait deja `api/mouvements.py` pour l'identification bancaire.

⚠️ AUCUNE METHODE DE CE MODULE N'ECRIT EN COMPTABILITE. Les seules qui touchent a quoi que ce
soit touchent des FICHIERS — `generer_dossier` en produit un, `supprimer_dossier` en efface un —
ou l'etat d'envoi du mois. Les gestes qui touchent aux pieces — l'ecriture de journal du bilan
partenaire, la logique de dette — ne sont pas ici, et c'est delibere : ils sont irreversibles et
meritent leur propre ecran de confirmation.
"""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import getdate

from bank_retenue_sync.facturation import caisse as M_caisse
from bank_retenue_sync.facturation import charges as M_charges
from bank_retenue_sync.facturation import dossier as M_dossier
from bank_retenue_sync.facturation import factures as M_factures
from bank_retenue_sync.facturation import periode
from bank_retenue_sync.facturation import retards as M_retards

ROLES_LECTURE = ["System Manager", "Accounts Manager", "Accounts User"]
ROLES_ECRITURE = ["System Manager", "Accounts Manager"]


def _guard(ecriture: bool = False):
    frappe.only_for(ROLES_ECRITURE if ecriture else ROLES_LECTURE)


def _refuser_mois_en_cours(mois: str) -> None:
    """Un mois en cours se consulte (frais de LC, charges du jour) mais ne se clot pas : le
    dossier serait incomplet et « Envoyé » figerait des rattachements encore mouvants."""
    if periode.est_en_cours(mois):
        frappe.throw(_("{0} est en cours : le dossier se génère et s'envoie une fois le mois "
                       "terminé.").format(periode.libelle(mois)))


@frappe.whitelist()
def get_contexte() -> dict:
    """Ce dont la page a besoin a l'ouverture : les mois offerts et celui propose par defaut."""
    _guard()
    mois = periode.normaliser(None)
    return {
        "mois": mois,
        "libelle": periode.libelle(mois),
        "mois_offerts": periode.derniers(24, avec_courant=True),
        "peut_generer": any(r in frappe.get_roles() for r in ROLES_ECRITURE),
    }


@frappe.whitelist()
def get_caisse(mois=None) -> dict:
    _guard()
    return M_caisse.situation(mois)


def banques_du_mois(debut, fin) -> list:
    """Les banques a proposer, avec ce que chacune porte sur le mois. -> [{banque, total, a_traiter}]

    Zitouna toujours ; une autre banque des que le registre en porte un mouvement, quel que soit
    le mois (meme regle que la page Identification bancaire) : un mois sans mouvement BIAT doit
    le DIRE — « BIAT · 0 » — plutot que faire disparaitre la banque.
    « A traiter » = orphelins + lignes a verifier : ce qui reste a faire avant de remettre le mois.
    """
    from bank_retenue_sync.bank import registry

    presentes = set(frappe.db.get_all(registry.DOCTYPE, fields=["distinct banque as b"],
                                      limit_page_length=0, pluck="b"))
    chiffres = {r.banque: r for r in frappe.db.sql(
        "select banque, count(*) as total, "
        "sum(case when statut in ('Orphelin', 'A verifier') then 1 else 0 end) as a_traiter "
        "from `tab%s` where `date` between %%s and %%s group by banque" % registry.DOCTYPE,
        (debut, fin), as_dict=True)}
    out = []
    for b in registry.BANQUES:
        if b != registry.BANQUE_DEFAUT and b not in presentes:
            continue
        c = chiffres.get(b) or {}
        out.append({"banque": b, "total": frappe.utils.cint(c.get("total")),
                    "a_traiter": frappe.utils.cint(c.get("a_traiter"))})
    return out


@frappe.whitelist()
def get_banque(mois=None, banque=None) -> dict:
    """TOUT le releve du mois d'UNE banque (Zitouna par defaut), plus la couverture et les ecarts.

    ⚠️ PAS D'APERCU TRONQUE ICI. Une premiere version ne servait que quinze lignes, en reprenant
    la pagination de la page « Identification bancaire » — qui, elle, feuillette un registre sans
    fin. Un dossier mensuel, non : il doit montrer le mois ENTIER, sinon on ne peut ni le
    controler ni le remettre. Un mois de releve se compte en dizaines de lignes, pas en milliers.

    Le registre est lu une seule fois ; couverture, orphelins et ecarts se deduisent des memes
    lignes. Aucun rapprochement n'est refait : `BRS Bank Movement` porte deja statut, raison,
    piece liee et ecart, tenus a jour cinq fois par jour.

    ⚠️ UNE BANQUE A LA FOIS, JAMAIS LES DEUX MELANGEES (09/12/2026). Deux releves additionnes ne
    retombent sur aucun solde : l'ecran choisit la banque, `banques` dit ce que porte chacune.
    """
    _guard()
    from bank_retenue_sync.api import mouvements as M
    from bank_retenue_sync.bank import registry

    mois = periode.normaliser(mois)
    debut, fin = periode.bornes(mois)
    filtre = registry.filtre_banque(banque)
    banque = filtre["banque"]

    lignes = frappe.db.get_all(registry.DOCTYPE,
                               filters={"date": ["between", [debut, fin]], **filtre},
                               fields=M._FIELDS, order_by="`date` asc, creation asc",
                               limit_page_length=0)

    kpi = {}
    for l in lignes:
        case = kpi.setdefault(l.get("sens") or "Debit", {}).setdefault(
            l.get("statut") or "Orphelin", {"nb": 0, "montant": 0.0})
        case["nb"] += 1
        case["montant"] = frappe.utils.flt(case["montant"] + frappe.utils.flt(l.get("montant")), 3)

    # ⚠️ « ACC-PAY-2026-00123 » NE DIT PAS CE QUI A ETE REGLE. On rattache a chaque mouvement le
    # detail des factures que son paiement solde — la logique d'enrichissement de l'outil
    # externe, en un lot au lieu d'un appel HTTP par ligne.
    from bank_retenue_sync.facturation import reglement

    details = reglement.details_par_mouvement(lignes, banque)
    for l in lignes:
        l["reglement"] = details.get(l.get("cle"))

    seuil = M.seuil_ecart()
    hors_seuil = [l for l in lignes if abs(frappe.utils.flt(l.get("ecart"), 3)) > seuil]
    orphelins = [l for l in lignes if (l.get("statut") or "") == "Orphelin"]

    return {
        "mois": mois,
        "libelle": periode.libelle(mois),
        "periode": {"debut": debut, "fin": fin},
        "banque": banque,
        "banques": banques_du_mois(debut, fin),
        "kpi": kpi,
        "total": len(lignes),
        # Date du dernier mouvement CONNU du registre pour CETTE banque, tous mois confondus :
        # c'est elle qui dit si le releve du mois affiche est complet ou si l'export bancaire a
        # pris du retard (chaque banque a son robot, donc son propre retard).
        "asof": frappe.db.sql("select max(`date`) from `tab%s` where `banque` = %%s"
                              % registry.DOCTYPE, (banque,))[0][0],
        "ecarts": {"nb": len(hors_seuil),
                   "montant": frappe.utils.flt(
                       sum(abs(frappe.utils.flt(l.get("ecart"), 3)) for l in hors_seuil), 3)},
        "seuil_ecart": seuil,
        "mouvements": lignes,
        "orphelins": orphelins,
        "orphelins_total": len(orphelins),
    }


@frappe.whitelist()
def get_factures(mois=None) -> dict:
    _guard()
    return M_factures.liste(mois)


def _retenues_recurrentes(debut, fin):
    """Les données du mois seulement. Aucun identifiant de bénéficiaire ne sort vers l'écran."""
    from bank_retenue_sync.expenses import reglement
    from bank_retenue_sync.tej import recurrentes

    regles = recurrentes.regles()
    sources = {}
    if any(r["nature"] == recurrentes.LOYER for r in regles):
        # La borne de création des certificats n'est pas une borne comptable.
        mouvements = frappe.get_all(
            "BRS Bank Movement",
            filters={"date": ["<=", fin], "statut": "Identifie", "ignore_manuel": 0,
                     "debit": [">", 0], "document_type": "Journal Entry"},
            fields=["date", "debit", "operation"], order_by="date desc, creation desc")
        for m in reglement.virements_emis(mouvements):
            regle = recurrentes.regle_du_virement(m["operation"], regles)
            if regle and regle["nature"] == recurrentes.LOYER:
                sources["loyer"] = {"vire": m["debit"], "date": str(m["date"]), "taux": regle.get("taux")}
                break

    hon = next((r for r in regles if r["nature"] == recurrentes.HONORAIRES), None)
    # Les anciennes notes saisies au net ne donnent pas le TTC. Avant le mois
    # de début des reprises, conserver la lecture historique et son hypothèse.
    depuis = hon and (hon.get("arrieres_depuis") or hon.get("depuis"))
    if hon and (not depuis or getdate(fin) >= getdate(depuis)):
        notes = [n for n in reglement.notes_honoraires(debut, fin) if n["docstatus"] == 1 and n["total"] > 0]
        sources["honoraires"] = {"taux": hon.get("taux"),
                                 "notes": [{"name": n["name"], "total": n["total"], "tva": n["tva"]}
                                           for n in notes]}
    return sources


@frappe.whitelist()
def get_declaration(mois=None, hypotheses=None) -> dict:
    """L'estimation de la déclaration mensuelle du mois, ligne par ligne, avec ses sources.

    `hypotheses` : corrections de l'écran (JSON) par-dessus les défauts repris de la dernière
    déclaration connue. Rien n'est persisté : c'est une projection, pas une pièce.
    """
    from bank_retenue_sync.facturation import declaration as M_decl
    _guard()
    mois = periode.normaliser(mois)
    if isinstance(hypotheses, str):
        hypotheses = frappe.parse_json(hypotheses) if hypotheses else {}
    defauts = M_decl.hypotheses_par_defaut(mois)
    hyp = M_decl.fusionner_hypotheses(defauts, hypotheses or {})

    f = M_factures.liste(mois)
    t = f["totaux"]
    ch = M_charges.liste(mois)
    blocs = {b["cle"]: b for b in ch["blocs"]}
    # Retenues que NOUS opérons : ce qui a été crédité au compte de retenue d'achat dans le mois,
    # pièce par pièce. La note d'honoraires du comptable (3 %) se reconnaît à son libellé ; tout
    # le reste est du marché à 1 %.
    retenues = frappe.db.sql(
        """SELECT gl.voucher_no, SUM(gl.credit) AS credit, COALESCE(je.user_remark, '') AS remarque
           FROM `tabGL Entry` gl LEFT JOIN `tabJournal Entry` je ON je.name = gl.voucher_no
           WHERE gl.is_cancelled = 0 AND gl.account = %s AND gl.posting_date BETWEEN %s AND %s
           GROUP BY gl.voucher_no, je.user_remark""",
        (M_charges.COMPTE_RAS_ACHAT, f["periode"]["debut"], f["periode"]["fin"]), as_dict=True)
    sources = _retenues_recurrentes(f["periode"]["debut"], f["periode"]["fin"])
    noms_notes = {n["name"] for n in sources.get("honoraires", {}).get("notes", [])}
    honoraires = [r for r in retenues if r.voucher_no in noms_notes or "honorair" in (r.remarque or "").lower()]
    marche_retenue = sum(r.credit for r in retenues if r not in honoraires)
    donnees = {
        "ventes": {"taux": t.get("taux") or [], "base_exoneree": t.get("base_exoneree"), "nombre": t.get("nombre"),
                   "total_base": t.get("total_base"), "total_tva": t.get("total_tva")},
        "charges": {"tva_achats": (blocs.get("achats") or {}).get("totaux", {}).get("tva"),
                    **sources,
                    "tva_depenses": (blocs.get("depenses") or {}).get("totaux", {}).get("tva"),
                    "marche_retenue": marche_retenue,
                    "honoraires_retenue": sum(r.credit for r in honoraires) if honoraires else None,
                    # Les retardataires rattachées partent avec ce dossier : elles se déclarent avec lui.
                    "retards": [{"mois": g["mois"], "nombre": g["totaux"].get("nombre"), "tva": g["totaux"].get("tva"),
                                 "retenue": g["totaux"].get("retenue")}
                                for g in M_dossier.retardataires_du_dossier(mois)]},
    }
    estimation = M_decl.estimer(donnees, hyp)
    declare = M_decl.DECLARATIONS_CONNUES.get(mois)
    return {
        "mois": mois, "libelle": periode.libelle(mois), "periode": f["periode"],
        "hypotheses": hyp, "defauts": defauts, "donnees": donnees,
        "estimation": estimation,
        "declare": declare, "comparaison": M_decl.comparer(estimation, declare),
    }


@frappe.whitelist()
def get_charges(mois=None) -> dict:
    """Les charges du mois, enrichies des controles DEJA passes — aucun PDF n'est relu ici.

    S'y ajoutent les charges RATTRAPEES : celles d'un mois anterieur rattachees a ce dossier.
    Elles sortent a part, groupees par mois d'origine et avec leur propre sous-total, exactement
    comme dans le classeur — jamais fondues dans les blocs ni dans le total du mois.
    """
    _guard()
    from bank_retenue_sync.facturation import controle

    mois = periode.normaliser(mois)
    rattacher_auto()
    donnees = controle.attacher_aux_lignes(M_charges.liste(mois))
    donnees["envoi"] = _etat_envoi(_dossier_doc(mois))
    # Ce que le dossier a recu TOUT SEUL (pieces anciennes saisies apres l'envoi de leur mois) : l'ecran
    # le dit en tete des charges, et marque chaque ligne dans son sous-bloc « Retards ».
    donnees["ajouts_auto"] = _ajouts_automatiques(mois)
    donnees["peut_rattacher"] = any(r in frappe.get_roles() for r in ROLES_ECRITURE)
    donnees["retards"] = [{"mois": g["mois"], "libelle": _libelle_mois(g["mois"]),
                           "totaux": g["totaux"], "lignes": g["lignes"]}
                          for g in M_dossier.retardataires_du_dossier(mois)]
    return donnees


@frappe.whitelist()
def controler_justificatif(mois=None, document_type=None, document_name=None, file_url=None,
                           force=0) -> dict:
    """Lit UN justificatif avec le modele et le confronte a l'ecriture. Appel payant."""
    _guard(ecriture=True)
    from bank_retenue_sync.facturation import controle

    return controle.verifier(mois, document_type, document_name, file_url,
                             force=bool(frappe.utils.cint(force)))


@frappe.whitelist()
def controler_le_mois(mois=None) -> dict:
    """Met en file le controle de toutes les pieces non encore lues du mois."""
    _guard(ecriture=True)
    from bank_retenue_sync.facturation import controle

    mois = periode.normaliser(mois)
    frappe.enqueue("bank_retenue_sync.facturation.controle.verifier_le_mois",
                   queue="long", timeout=3600, mois=mois)
    return {"mois": mois,
            "message": _("Contrôle lancé pour {0}. Rechargez l'onglet dans quelques minutes.")
            .format(periode.libelle(mois))}


@frappe.whitelist()
def get_dossier(mois=None) -> dict:
    """L'etat de constitution du dossier, et les archives deja produites pour ce mois."""
    _guard()
    mois = periode.normaliser(mois)
    etat = M_dossier.lire_etat(mois)

    # ⚠️ UN ETAT SURVIT A SON ARCHIVE. L'etat vit dans le cache six heures, le fichier dans la
    # base : supprimer l'archive laissait le bandeau annoncer « Dossier constitué — 48 pieces,
    # 12,6 Mo » alors que la seule archive listee en pesait 24,5 et datait d'une heure plus tot.
    # Deux chiffres qui se contredisent valent moins que pas de chiffre du tout.
    if etat.get("statut") == "termine":
        fichier = etat.get("fichier_id")
        existe = frappe.db.exists("File", fichier) if fichier else \
            frappe.db.exists("File", {"file_url": etat.get("fichier")})
        if not existe:
            etat = {}

    return {"mois": mois, "etat": etat, "archives": M_dossier.archives(mois)}


def _archive_du_mois(mois: str, fichier: str):
    """Le fichier d'une archive de CE mois, ou une erreur claire. Jamais autre chose.

    ⚠️ ON NE TOUCHE QUE DES DOSSIERS. Le nom du fichier est verifie contre celui qu'une
    constitution produit : sans ce controle, les methodes qui s'appuient dessus deviendraient une
    porte ouverte sur n'importe quel fichier prive du site — servi, ou supprime. La regle de nom
    elle-meme vit dans `archive.est_archive_du_mois`, ou elle est testee sans site.
    """
    from bank_retenue_sync.facturation import archive as M_archive

    doc = frappe.db.get_value("File", fichier,
                              ["name", "file_name", "is_private", "creation"], as_dict=True) \
        if fichier else None
    if not doc or not M_archive.est_archive_du_mois(doc.file_name, mois):
        frappe.throw(_("Archive introuvable pour {0}.").format(mois))
    return doc


@frappe.whitelist()
def telecharger_dossier(mois=None, fichier=None):
    """Sert l'archive du mois, avec les droits de la PAGE et non ceux du fichier.

    ⚠️ UN FICHIER PRIVE SANS PIECE JOINTE N'APPARTIENT QU'A SON AUTEUR. L'archive est creee par
    le worker — donc par Administrator — et ne s'accroche a aucun document : Frappe la refuse
    alors a tout autre utilisateur, y compris le gestionnaire comptable qui vient de la demander.
    Le lien direct rendait « 403 Forbidden ». On la sert donc ici, sous la meme regle que le
    reste de l'ecran.
    """
    _guard()
    mois = periode.normaliser(mois)
    doc = _archive_du_mois(mois, fichier)

    frappe.response["filecontent"] = frappe.get_doc("File", doc.name).get_content()
    frappe.response["filename"] = doc.file_name
    frappe.response["type"] = "binary"


@frappe.whitelist(methods=["POST"])
def supprimer_dossier(mois=None, fichier=None) -> dict:
    """Supprime UNE archive du mois. Irreversible : le fichier physique part avec le document.

    ⚠️ C'EST LA SEULE METHODE DESTRUCTRICE DE CET ECRAN. `File.on_trash` efface le fichier de
    `private/files` : une archive supprimee n'est pas recuperable, et c'est une piece qui a pu
    etre remise au comptable. D'ou les droits d'ecriture, la confirmation cote ecran, et le meme
    controle de nom que le telechargement — on ne supprime jamais qu'un dossier de CE mois, un a
    la fois.

    ⚠️ ET EN POST SEULEMENT. `@frappe.whitelist()` sans argument ouvre GET, POST, PUT et DELETE :
    une destruction definitive devenait alors atteignable en NAVIGUANT vers une URL. Une image
    distante, un lien colle dans un message, un onglet reouvert — et l'archive partait avec la
    session du gestionnaire, sans confirmation et hors de la protection CSRF que Frappe
    n'applique qu'aux requetes non idempotentes.

    L'etat en cache n'est pas touche : `get_dossier` efface deja de lui-meme un etat « terminé »
    dont le fichier a disparu, et deux endroits qui oublient la meme chose finissent par diverger.
    """
    _guard(ecriture=True)
    mois = periode.normaliser(mois)
    doc = _archive_du_mois(mois, fichier)
    # ⚠️ UNE ARCHIVE ENVOYEE PAR E-MAIL EST UNE PREUVE (17/12/2026). C'est son contenu qui dit ce que
    # le comptable a recu, et son lien peut encore servir : la supprimer ferait passer le mois en
    # « archive perdue » et casserait le lien du comptable. On refuse ; revoquer le lien suffit.
    if frappe.db.exists("BRS Envoi Comptable", {"fichier": doc.name,
                                                "statut": ["in", ["Envoyé", "Simulé"]]}):
        frappe.throw(_("Cette archive a été envoyée au comptable : elle est la preuve de ce qu'il a "
                       "reçu et ne se supprime pas."))
    nom = doc.file_name
    frappe.delete_doc("File", doc.name, ignore_permissions=True)
    frappe.db.commit()
    return {"mois": mois, "fichier": doc.name, "nom_fichier": nom,
            "message": _("Archive {0} supprimée.").format(nom)}


@frappe.whitelist()
def comparer_archive(mois=None, fichier=None) -> dict:
    """Ce que cette archive N'A PAS des charges du mois — et ce qu'elle a en trop.

    ⚠️ LA QUESTION QU'UN GEL EMPECHE DE POSER. Le ZIP remis au comptable fige un etat ; les
    charges, elles, continuent d'arriver. Six semaines plus tard, personne ne peut plus dire ce
    qui manquait a l'envoi : reconstituer le mois rend une AUTRE liste, forcement plus longue.
    On confronte donc le contenu reel de l'archive choisie aux charges d'aujourd'hui.

    ⚠️ « MANQUANTE » N'EST PAS « A RATTRAPER ». Une charge de ce mois rattachee au dossier d'un
    mois POSTERIEUR est bien absente de cette archive-ci, et pourtant deja chez le comptable :
    chaque ligne porte donc son mois porteur, s'il y en a un. Aucun rattachement n'est fait ici —
    cette methode ne fait que lire.
    """
    _guard()
    from bank_retenue_sync.facturation import archive as M_archive
    from bank_retenue_sync.facturation import controle

    mois = periode.normaliser(mois)
    doc = _archive_du_mois(mois, fichier)
    try:
        octets = frappe.get_doc("File", doc.name).get_content()
    except Exception as e:
        frappe.throw(_("Archive illisible : {0}").format(str(e)[:200]))

    try:
        # ⚠️ CE QUE LE DOSSIER CONTIENT VRAIMENT — POUR DESIGNER, PAS POUR CONCLURE. Les
        # justificatifs sont physiquement dans le ZIP, sous « Dépenses/ ». Retrouver le fichier
        # d'une charge manquante ne prouve pas qu'elle a ete envoyee (deux ecritures peuvent
        # porter chacune leur « scan.pdf »), mais designe une ligne a verifier a la main.
        pieces = M_archive.pieces_de_l_archive(octets)
        manifeste = M_archive.lire_manifeste(octets)
        # ⚠️ ON NE SE FIE PAS A UN MANIFESTE QU'ON N'A PAS VERIFIE. Un JSON valide mais incomplet
        # — un `{"version": 1}` — se lirait comme « archive sans aucune charge », et TOUTES les
        # charges du mois ressortiraient manquantes : l'ecran enverrait rattraper un dossier
        # complet. Un manifeste douteux vaut donc un manifeste absent, et on retombe sur le
        # classeur, qui est de la donnee et non une promesse de structure.
        defaut = M_archive.defaut_du_manifeste(manifeste, mois)
        if not defaut:
            methode = M_archive.METHODE_MANIFESTE
            entrees = M_archive.entrees_du_manifeste(manifeste)
        else:
            # Repli pour les archives constituees avant le manifeste : le classeur des charges,
            # que tous les dossiers portent depuis toujours.
            entrees = M_archive.lire_classeur_charges(octets)
            methode = M_archive.METHODE_EMPREINTE
    except Exception as e:
        frappe.throw(_("Archive illisible : {0}").format(str(e)[:200]))

    if entrees is None:
        frappe.throw(_message_archive_incomparable(defaut))

    # Les charges d'AUJOURD'HUI, enrichies des controles DEJA passes — comme la constitution le
    # fait. Aucun PDF n'est relu, aucun appel payant n'est declenche : c'est du cache. Sans cette
    # etape, la reference d'export d'une ecriture de journal s'affiche sans le n° de facture lu
    # dans le justificatif, et ne ressemble plus a ce que le classeur du ZIP porte — on ne peut
    # alors plus comparer les deux a l'oeil.
    donnees = controle.attacher_aux_lignes(M_charges.liste(mois))
    lignes_mois = M_archive.entrees_des_blocs(donnees)
    resultat = M_archive.comparer(lignes_mois, entrees, methode, pieces_archive=pieces)

    # Ou sont parties les manquantes, si elles sont parties quelque part : une piece rattachee au
    # dossier d'un autre mois est deja chez le comptable, elle n'est pas a rattraper.
    manquantes = resultat["manquantes"]
    porteurs = _rattachements_des_pieces([(e["document_type"], e["document_name"])
                                          for e in manquantes if e.get("document_name")])
    detail = {(l.get("document_type"), l.get("document_name")): l
              for bloc in donnees["blocs"] for l in bloc["lignes"]}

    return {
        "mois": mois,
        "libelle": periode.libelle(mois),
        "fichier": doc.name,
        "nom_fichier": doc.file_name,
        "creation": str(doc.creation) if doc.creation else None,
        "methode": resultat["methode"],
        # Pourquoi le manifeste n'a pas servi, quand il n'a pas servi : « sans manifeste » et
        # « manifeste refuse » ne se lisent pas de la meme facon devant une liste de manquantes.
        "manifeste_defaut": defaut,
        "manifeste_message": _message_manifeste(defaut) if defaut else "",
        "manquantes": [_vue_manquante(e, detail, porteurs, mois) for e in manquantes],
        "disparues": resultat["disparues"],
        # Combien de manquantes portent un justificatif qu'on retrouve dans l'archive : autant de
        # lignes a verifier a la main. Ce n'est pas un verdict — voir `archive.comparer`.
        "avec_indice_piece": resultat["avec_indice_piece"],
        "totaux_manquantes": resultat["totaux_manquantes"],
        "totaux_disparues": resultat["totaux_disparues"],
        "nb_mois": resultat["nb_mois"],
        "nb_archive": resultat["nb_archive"],
    }


def _message_manifeste(defaut: str) -> str:
    """Pourquoi le manifeste de l'archive n'a pas servi. Les cles viennent de `archive.py`."""
    from bank_retenue_sync.facturation import archive as M_archive

    return {
        M_archive.DEFAUT_ABSENT:
            _("cette archive a été constituée avant le manifeste"),
        M_archive.DEFAUT_VERSION:
            _("son manifeste porte une version que cette page ne sait pas lire"),
        M_archive.DEFAUT_MOIS:
            _("son manifeste ne porte pas le mois affiché"),
        M_archive.DEFAUT_CHARGES:
            _("son manifeste n'a pas de liste de charges exploitable"),
        M_archive.DEFAUT_PIECES:
            _("son manifeste ne nomme pas les pièces qu'il liste"),
    }.get(defaut) or _("son manifeste est inexploitable")


def _message_archive_incomparable(defaut: str) -> str:
    """Ni manifeste utilisable, ni classeur : on dit ce qui manque plutot qu'une erreur 500."""
    return _("Cette archive ne peut pas être comparée : {0}, et elle ne porte pas de "
             "« Liste des Charges ».").format(_message_manifeste(defaut))


def _vue_manquante(e: dict, detail: dict, porteurs: dict, mois: str) -> dict:
    """Une charge absente de l'archive, avec de quoi la juger : sa piece, et ou elle est partie."""
    cle = (e.get("document_type"), e.get("document_name"))
    ligne = detail.get(cle) or {}
    porteur = porteurs.get(cle)
    return dict(e,
                justificatifs=ligne.get("justificatifs") or [],
                exemption=ligne.get("exemption") or "",
                avec_justificatif=bool(ligne.get("justificatifs")),
                rattachee_a=porteur,
                libelle_porteur=_libelle_mois(porteur) if porteur else "",
                # Rattachee au dossier d'un AUTRE mois : deja remise, rien a faire. Sinon, elle
                # se rattrape depuis le mois suivant, onglet Charges.
                deja_remise=bool(porteur and porteur != mois))


@frappe.whitelist()
def generer_dossier(mois=None, avec_pdf=1, avec_releve=0) -> dict:
    """Met en file la constitution de l'archive du mois. Ne bloque pas la requete.

    `avec_releve` fait telecharger le releve de la banque par le service TEJ : c'est la seule
    piece qui sort du bench, elle prend plusieurs minutes et peut echouer sans que le dossier
    en patisse.
    """
    _guard(ecriture=True)
    mois = periode.normaliser(mois)
    _refuser_mois_en_cours(mois)
    rattacher_auto(force=True)             # le dossier part avec tout ce qui manque au comptable
    etat = M_dossier.lancer(mois, avec_pdf=bool(frappe.utils.cint(avec_pdf)),
                            avec_releve=bool(frappe.utils.cint(avec_releve)))
    return {"mois": mois, "etat": etat,
            "message": _("Constitution lancée pour {0}.").format(periode.libelle(mois))}


# ------------------------------------------------------------------ envoi au comptable & retards
#
# ⚠️ CE BLOC EST LE SEUL A ECRIRE EN BASE — ET JAMAIS EN COMPTABILITE. Il touche `BRS Dossier
# Mensuel` (l'etat d'envoi du mois) et sa table enfant (les retardataires rattachees), rien
# d'autre. Aucune ecriture, aucun paiement, aucune retenue n'est cree ni modifie ici.

DOCTYPE_MENSUEL = "BRS Dossier Mensuel"
NB_MOIS_RETARDS = 12


def _dossier_doc(mois: str, creer: bool = False):
    """La fiche mensuelle du mois, ou None. `creer=True` la fabrique (non enregistree) si absente."""
    if frappe.db.exists(DOCTYPE_MENSUEL, mois):
        return frappe.get_doc(DOCTYPE_MENSUEL, mois)
    if not creer:
        return None
    return frappe.get_doc({"doctype": DOCTYPE_MENSUEL, "mois": mois,
                           "libelle": periode.libelle(mois), "statut": "Brouillon"})


def _etat_envoi(doc) -> dict:
    """L'etat d'envoi tel que l'ecran le montre.

    `date_envoi` reste brute — c'est elle qui sert aux comparaisons — mais la banniere affiche
    `date_envoi_libelle`, au format de l'utilisateur : « 07-09-2026 10:32:15 » plutot que
    « 2026-09-07 10:32:15.482913 », dont les microsecondes n'apprennent rien a personne.
    """
    if not doc:
        return {"statut": "Brouillon", "date_envoi": None, "date_envoi_libelle": None,
                "envoye_par": None}
    return {"statut": doc.statut or "Brouillon",
            "date_envoi": str(doc.date_envoi) if doc.date_envoi else None,
            "date_envoi_libelle": frappe.utils.format_datetime(doc.date_envoi)
            if doc.date_envoi else None,
            "envoye_par": doc.envoye_par}


def _envois_map(nb_mois: int | None = None) -> dict:
    """{ mois -> date d'envoi } des mois marques « Envoyé », bornes aux N derniers mois clos."""
    rows = frappe.get_all(DOCTYPE_MENSUEL, filters={"statut": "Envoyé"},
                          fields=["mois", "date_envoi"], limit_page_length=0)
    envois = {r.mois: r.date_envoi for r in rows if r.date_envoi}
    if nb_mois:
        fenetre = {m["cle"] for m in periode.derniers(nb_mois)}
        envois = {m: d for m, d in envois.items() if m in fenetre}
    return envois


def _rattachees_globales(sauf_mois: str | None = None) -> set:
    """Les cles de toutes les pieces deja rattachees a un dossier — hors celui de `sauf_mois`."""
    filtres = {}
    if sauf_mois:
        filtres["parent"] = ["!=", sauf_mois]
    rows = frappe.get_all("BRS Dossier Retardataire", filters=filtres,
                          fields=["document_type", "document_name"], limit_page_length=0)
    return {M_retards.cle_voucher(r.document_type, r.document_name) for r in rows}


def _pool_retardataires(nb_mois: int = NB_MOIS_RETARDS) -> list:
    """Les charges retardataires du moment : mois envoye, saisie apres l'envoi, non rattachees.

    Le vivier est le meme pour la pastille, la section « À rattraper » et le controle global —
    une seule source, donc des compteurs qui ne se contredisent pas d'un ecran a l'autre.
    """
    envois = _envois_map(nb_mois)
    if not envois:
        return []
    rattachees = _rattachees_globales()
    # Le plan comptable ne change pas d'un mois a l'autre : on le resout une fois pour toute la
    # fenetre plutot qu'a chaque tour de boucle.
    comptes = M_charges.comptes_charges()
    candidats = []
    for mois, envoi in envois.items():
        vouchers = M_charges.vouchers_charges_du_mois(mois, comptes=comptes)
        if not vouchers:
            continue
        creations = M_charges.creations_des_vouchers(vouchers)

        # ⚠️ ON TRIE AVANT DE LIRE, PAS APRES. La date de saisie suffit a ecarter la quasi-totalite
        # des pieces d'un mois, et elle est deja la : lire les lignes completes de TOUT le mois —
        # justificatifs, comptes de journal, contrats de leasing — pour n'en garder ensuite qu'une
        # poignee coutait douze mois de lecture inutile a chaque ouverture de la page.
        tardifs = [v for v in vouchers
                   if M_retards.est_en_retard(creations.get(v), envoi)
                   and M_retards.cle_voucher(*v) not in rattachees]
        if not tardifs:
            continue
        for l in M_charges.lignes_par_vouchers(tardifs):
            l["mois_origine"] = mois
            l["creation"] = creations.get((l["document_type"], l["document_name"]))
            candidats.append(l)

    # La regle reste portee par la fonction pure — ce filtre amont n'est qu'une optimisation, et
    # `detecter_retardataires` doit rester le seul endroit ou « qu'est-ce qu'une retardataire »
    # se decide. Sur les lignes deja triees, c'est un passe-plat ; s'il cessait de l'etre, c'est
    # le filtre amont qui aurait tort.
    retards = M_retards.detecter_retardataires(candidats, envois, rattachees)

    # ⚠️ SAISIE APRES L'ENVOI NE VEUT PAS DIRE ABSENTE DU DOSSIER. Une ecriture refaite apres
    # l'envoi (compte change, ressaisie) est une retardataire a la lettre, mais la charge est
    # deja chez le comptable sous l'ancienne piece, dans l'archive remise (octobre 2026 : six
    # candidates sur sept). On le lit dans le manifeste de l'archive envoyee et on le DIT ; la
    # ligne reste visible, decochee, et ne compte plus comme manque.
    entrees_par_mois = {}
    journal = _pieces_du_journal() if retards else {}
    for l in retards:
        mois = l.get("mois_origine")
        if mois not in entrees_par_mois:
            entrees_par_mois[mois] = _entrees_archive_envoyee(mois, envois.get(mois))
        # Partie sous une autre pièce (manifeste), ou elle-même par le journal des envois (17/12/2026).
        l["deja_envoyee"] = (M_retards.deja_remise(l, entrees_par_mois[mois])
                             or M_retards.deja_partie_au_journal(l, journal))
    return retards


def _pieces_du_journal() -> dict:
    """{ cle_voucher -> {envoi, le} } des pièces portées par un envoi accepté au comptable : une
    « pièce en plus », ou une ligne d'envoi manuel inscrite d'après la boîte mail. Voir
    `retards.deja_partie_au_journal`. Illisible : rien, on ne prétend jamais qu'une pièce est partie."""
    from bank_retenue_sync.api.envoi_comptable import DOCTYPE, STATUTS_PARTIS

    try:
        lignes = frappe.db.sql("""
            SELECT p.document_type, p.document_name, e.name AS envoi, e.envoye_le AS le
              FROM `tabBRS Envoi Piece` p
              JOIN `tabBRS Envoi Comptable` e ON e.name = p.parent
             WHERE p.parenttype = %s AND p.parentfield = 'pieces' AND e.statut IN %s
             ORDER BY e.envoye_le
        """, (DOCTYPE, STATUTS_PARTIS), as_dict=True)
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Facturation mensuelle : journal des envois illisible")
        return {}
    out = {}
    for r in lignes:
        out.setdefault(M_retards.cle_voucher(r.document_type, r.document_name),
                       {"envoi": r.envoi, "le": str(r.le) if r.le else None})
    return out


def _entrees_archive_envoyee(mois: str, date_envoi) -> list:
    """Les entrees du manifeste de l'archive REMISE pour ce mois : la derniere constituee avant
    l'envoi, sinon la plus recente. Sans archive ou sans manifeste fiable : rien — on ne
    pretend jamais qu'une piece est partie sur une donnee qu'on ne sait pas lire."""
    from bank_retenue_sync.facturation import archive as M_archive
    try:
        archives = M_dossier.archives(mois)
        avant = [a for a in archives if date_envoi and a.creation and a.creation <= date_envoi]
        choix = (avant or archives)[:1]
        if not choix:
            return []
        manifeste = M_archive.lire_manifeste(frappe.get_doc("File", choix[0].name).get_content())
        if M_archive.defaut_du_manifeste(manifeste, mois):
            return []
        return M_archive.entrees_du_manifeste(manifeste)
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Facturation mensuelle : archive envoyée illisible")
        return []


def _vue_pool(l: dict) -> dict:
    """Une ligne du vivier, reduite a ce que l'ecran montre d'une retardataire."""
    mois = l.get("mois_origine")
    return {
        "mois_origine": mois,
        "libelle_origine": periode.libelle(mois) if mois else "",
        "document_type": l.get("document_type"),
        "document_name": l.get("document_name"),
        "tiers": l.get("tiers"),
        "reference": l.get("reference_export") or l.get("ref"),
        "montant": l.get("ttc"),
        "avec_justificatif": bool(l.get("justificatifs")),
        # La piece de l'archive remise sous laquelle la charge est deja partie (ecriture refaite).
        "deja_envoyee": l.get("deja_envoyee"),
    }


def _vue_child(r) -> dict:
    """Une retardataire deja rattachee, lue depuis la table enfant (instantane du rattachement)."""
    return {
        "automatique": bool(r.get("automatique")),
        "mois_origine": r.mois_origine,
        "libelle_origine": periode.libelle(r.mois_origine) if r.mois_origine else "",
        "document_type": r.document_type,
        "document_name": r.document_name,
        "tiers": r.tiers,
        "reference": r.reference,
        "montant": r.montant,
        "avec_justificatif": bool(r.avec_justificatif),
    }


@frappe.whitelist()
def get_dossier_mensuel(mois=None, nb_mois=NB_MOIS_RETARDS) -> dict:
    """L'etat d'envoi du mois, ses retardataires rattachees, et le vivier a rattacher.

    ⚠️ LE VIVIER EST GLOBAL, LES CANDIDATES NE LE SONT PAS. Une charge ne se rattrape que sur un
    mois POSTERIEUR au sien : proposer une piece d'aout dans l'ecran de juillet, c'est offrir une
    case que `rattacher` refusera — et gonfler la pastille de pieces que ce mois-ci ne peut pas
    prendre. Le controle global, lui, garde la vue complete.
    """
    _guard()
    mois = periode.normaliser(mois)
    nb_mois = frappe.utils.cint(nb_mois) or NB_MOIS_RETARDS
    rattacher_auto()
    doc = _dossier_doc(mois)
    candidats = [_vue_pool(l) for l in _pool_retardataires(nb_mois)
                 if (l.get("mois_origine") or "") < mois]
    rattaches = [_vue_child(r) for r in (doc.retardataires if doc else [])]
    # Une piece rattachee a la main peut, elle aussi, etre une ecriture refaite deja partie sous
    # l'ancienne piece (Aramex 09-2026, rattachee a octobre alors que septembre la portait) : on
    # le dit sur la ligne cochee, le geste de detacher reste a l'utilisateur.
    envois = _envois_map()
    entrees_par_mois = {}
    for r in rattaches:
        mois_origine = r.get("mois_origine")
        if mois_origine not in entrees_par_mois:
            entrees_par_mois[mois_origine] = _entrees_archive_envoyee(mois_origine, envois.get(mois_origine))
        r["deja_envoyee"] = M_retards.deja_remise(
            {"document_type": r["document_type"], "document_name": r["document_name"],
             "reference": r.get("reference"), "ttc": r.get("montant")}, entrees_par_mois[mois_origine])
    return {
        "mois": mois,
        "libelle": periode.libelle(mois),
        "envoi": _etat_envoi(doc),
        "peut_envoyer": any(r in frappe.get_roles() for r in ROLES_ECRITURE),
        "candidats": candidats,
        "rattaches": rattaches,
        # Ne comptent que les charges qui MANQUENT au comptable ; les refaites restent listees.
        "nb_candidats": sum(1 for c in candidats if not c.get("deja_envoyee")),
        "nb_deja_envoyees": sum(1 for c in candidats if c.get("deja_envoyee")),
        "nb_rattaches": len(rattaches),
    }


@frappe.whitelist()
def marquer_envoye(mois=None) -> dict:
    """Fige le mois comme envoye au comptable. Idempotent : deja envoye -> aucune modification."""
    _guard(ecriture=True)
    mois = periode.normaliser(mois)
    _refuser_mois_en_cours(mois)
    return enregistrer_envoi(mois)


def enregistrer_envoi(mois: str, constitue_le=None, envoye_par=None) -> dict:
    """Passe le mois a « Envoyé », date a la constitution de l'archive partie. Sans controle de role :
    l'appelant l'a fait (`marquer_envoye`, ou l'envoi par e-mail de `api/envoi_comptable.py`).

    `constitue_le` : la creation de l'archive REELLEMENT partie (envoi par e-mail). Absent, c'est la
    derniere archive du mois (« Marquer envoyé » a la main), et sans archive l'instant du clic.

    ⚠️ UN RENVOI PLUS RECENT AVANCE LA DATE (17/12/2026). Un mois deja envoye peut etre refait et
    renvoye — pour y joindre des pieces arrivees apres (certificats d'aout crees le 22/10). Tout ce
    qui a ete saisi avant la nouvelle archive y est : la date d'envoi avance donc jusqu'a elle,
    sinon ces pieces resteraient « retardataires » et repartiraient une seconde fois avec le
    dossier suivant. Une archive plus ANCIENNE ne recule jamais la date.
    """
    doc = _dossier_doc(mois, creer=True)
    reportees = []
    deja = (doc.statut or "Brouillon") == "Envoyé"
    plus_recente = constitue_le and (
        not doc.date_envoi or frappe.utils.get_datetime(constitue_le) > frappe.utils.get_datetime(doc.date_envoi)
    )
    if deja and not plus_recente:
        return {"mois": mois, "envoi": _etat_envoi(doc), "reportees": [], "deja_parties": [],
                "date_archive": False}
    # ⚠️ CE QUI EST PARTI, C'EST L'ARCHIVE — PAS L'INSTANT DU CLIC (27/11/2026). Le dossier d'octobre a
    # ete constitue le 10/11 et n'etait toujours pas marque envoye le 27 : dater l'envoi du clic
    # aurait declare « dans le dossier » dix-sept jours de pieces que le ZIP ne contient pas. La
    # date d'envoi est donc celle de la derniere archive constituee ; sans archive, celle du clic.
    if not constitue_le:
        archives = M_dossier.archives(mois)
        constitue_le = archives[0].creation if archives else None
    if constitue_le:
        # Meme raison : une retardataire rattachee APRES cette archive n'y est pas. La figer ici
        # la ferait disparaitre sans qu'elle soit jamais transmise ; detachee, elle repart d'elle-meme
        # avec le prochain dossier (`rattacher_auto`).
        # ⚠️ `rattachee_le`, PAS `creation` : Frappe recopie sur chaque ligne enfant la date de creation
        # du dossier. Une ligne d'avant ce champ n'a pas de date : on ne la deplace pas.
        for r in list(doc.retardataires):
            if r.get("rattachee_le") and frappe.utils.get_datetime(r.rattachee_le) > frappe.utils.get_datetime(constitue_le):
                reportees.append({"document_type": r.document_type, "document_name": r.document_name})
                doc.remove(r)
    doc.statut = "Envoyé"
    doc.date_envoi = constitue_le or frappe.utils.now_datetime()
    # Une reprise SMTP peut être constatée à l'ouverture par un autre utilisateur.
    doc.envoye_par = envoye_par or frappe.session.user
    doc.libelle = periode.libelle(mois)
    doc.save(ignore_permissions=True)
    frappe.db.commit()
    deja_parties = _detacher_des_brouillons(mois, constitue_le) if constitue_le else []
    if deja_parties:
        frappe.db.commit()
    if reportees:
        rattacher_auto(force=True)
    return {"mois": mois, "envoi": _etat_envoi(doc), "reportees": reportees,
            "deja_parties": deja_parties, "date_archive": bool(constitue_le)}


def _detacher_des_brouillons(mois: str, constitue_le) -> list:
    """Choix A du proprietaire (17/12/2026) : ce que le ZIP de `mois` porte ne repart pas avec le
    brouillon d'un autre mois. La preuve est le manifeste de L'ARCHIVE PARTIE (celle dont la creation
    est `constitue_le`) ; sans manifeste exploitable, rien n'est detache. Voir
    `retards.deja_parties_avec_le_renvoi`. -> [{document_type, document_name, dossier}]
    """
    from bank_retenue_sync.facturation import archive as M_archive

    cible = frappe.utils.get_datetime(constitue_le)
    archive = next((a for a in M_dossier.archives(mois, limite=0)
                    if frappe.utils.get_datetime(a.creation) == cible), None)
    if not archive:
        return []
    try:
        manifeste = M_archive.lire_manifeste(frappe.get_doc("File", archive.name).get_full_path())
    except Exception:
        return []
    if M_archive.defaut_du_manifeste(manifeste, mois):
        return []
    cles = [(e.get("document_type"), e.get("document_name")) for e in manifeste.get("charges") or []]
    lignes = frappe.get_all("BRS Dossier Retardataire",
                            filters={"mois_origine": mois, "parent": ["!=", mois]},
                            fields=["name", "parent", "document_type", "document_name", "mois_origine"],
                            limit_page_length=0)
    envoyes = frappe.get_all(DOCTYPE_MENSUEL, filters={"statut": "Envoyé"}, pluck="name",
                             limit_page_length=0)
    a_detacher = M_retards.deja_parties_avec_le_renvoi(lignes, mois, cles, envoyes)
    par_dossier = {}
    for l in a_detacher:
        par_dossier.setdefault(l["parent"], set()).add(l["name"])
    detachees = []
    for parent, noms in par_dossier.items():
        d = frappe.get_doc(DOCTYPE_MENSUEL, parent)
        for r in list(d.retardataires):
            if r.name in noms:
                detachees.append({"document_type": r.document_type,
                                  "document_name": r.document_name, "dossier": parent})
                d.remove(r)
        d.save(ignore_permissions=True)
    return detachees


@frappe.whitelist()
def annuler_envoi(mois=None) -> dict:
    """Remet le mois en brouillon. Le contraire strict de `marquer_envoye`, tout aussi idempotent.

    ⚠️ ANNULER UN ENVOI NE RAPPELLE PAS CE QUI EST DEJA PARTI. Des charges de ce mois ont pu etre
    rattrapees par le dossier d'un mois posterieur : elles sont chez le comptable, et le
    rattachement les tient hors du vivier. Repasser le mois en brouillon ne defait rien de tout
    cela — on ne refuse donc pas l'annulation, mais on rend le compte de ces pieces pour que
    l'ecran le dise au lieu de laisser croire que le mois repart d'une page blanche.
    """
    _guard(ecriture=True)
    mois = periode.normaliser(mois)
    doc = _dossier_doc(mois)
    if doc and doc.statut == "Envoyé":
        doc.statut = "Brouillon"
        doc.date_envoi = None
        doc.envoye_par = None
        doc.save(ignore_permissions=True)
        frappe.db.commit()
    return {"mois": mois, "envoi": _etat_envoi(doc),
            "parties_ailleurs": len(M_dossier.deja_remises_ailleurs(mois))}


@frappe.whitelist()
def rattacher(mois=None, document_type=None, document_name=None, attacher=1, manuel=0) -> dict:
    """Rattache (ou detache) une charge retardataire au dossier du mois. Persiste, idempotent.

    ⚠️ ON NE RATTACHE QU'UNE CHARGE, ET NULLE PART AILLEURS. Le type est borne aux deux familles de
    charge, et une piece deja rattachee a un AUTRE mois est refusee : sans quoi la meme facture
    partirait dans deux dossiers, et serait comptee deux fois.

    ⚠️ ET PAS SUR UN MOIS DEJA ENVOYE. Rattacher a un dossier deja parti fait DISPARAITRE la piece
    du vivier — pastille, section, controle des non-envoyees — sans qu'elle ait jamais ete
    transmise : le trou meme que ce ticket vient boucher. Il faut annuler l'envoi d'abord.

    `manuel=1` est le rattrapage CHOISI depuis l'onglet Charges : l'utilisateur designe lui-meme
    une piece d'un mois anterieur qui n'est jamais partie. La regle de detection automatique
    (mois d'origine envoye, saisie apres l'envoi) ne s'y applique pas ; tous les autres garde-fous,
    si. Sans ce drapeau, le comportement est celui d'avant, au detail pres.
    """
    _guard(ecriture=True)
    mois = periode.normaliser(mois)
    attacher = bool(frappe.utils.cint(attacher))
    manuel = bool(frappe.utils.cint(manuel))
    if document_type not in M_charges.TYPES_CHARGE:
        frappe.throw(_("Type de pièce non éligible au rattrapage : {0}.").format(document_type))

    doc = _dossier_doc(mois, creer=True)
    if (doc.statut or "Brouillon") == "Envoyé":
        frappe.throw(_("Ce mois est déjà envoyé : annulez l'envoi avant de modifier "
                       "ses rattachements."))
    existe = next((r for r in doc.retardataires
                   if r.document_type == document_type and r.document_name == document_name), None)

    if attacher and not existe:
        cle = M_retards.cle_voucher(document_type, document_name)
        if cle in _rattachees_globales(sauf_mois=mois):
            frappe.throw(_("Cette pièce est déjà rattachée au dossier d'un autre mois."))
        desc = _decrire_voucher(document_type, document_name)
        _exiger_retardataire(desc, mois, manuel=manuel)
        doc.append("retardataires", {**desc, "rattachee_le": frappe.utils.now_datetime()})
        doc.save(ignore_permissions=True)
        _noter_refus_auto(cle, False)          # recochee a la main : elle n'est plus « refusee »
        frappe.db.commit()
    elif not attacher and existe:
        doc.remove(existe)
        doc.save(ignore_permissions=True)
        # Detachee A LA MAIN : le rattachement automatique ne la remettra pas (cf. `rattacher_auto`).
        _noter_refus_auto(M_retards.cle_voucher(document_type, document_name), True)
        frappe.db.commit()

    return {"mois": mois, "attache": attacher, "nb_rattaches": len(doc.retardataires)}


# ------------------------------------------------------------------ rattachement automatique
#
# Demande du 27/11/2026 : « hier j'ai ajouté des achats et des dépenses anciennes ; comment être certain
# que ces factures qui n'étaient pas déjà envoyées au comptable sont automatiquement dans le mois en
# cours ; est-ce que dans Charges tu peux ajouter ça d'une façon automatique et visible ».
#
# Jusque-la une retardataire attendait qu'on la COCHE dans « À rattraper ». Elle est maintenant jointe
# d'elle-meme au PROCHAIN DOSSIER A PARTIR (`retards.prochain_dossier`), des que la page s'ouvre et
# avant chaque constitution d'archive. Memes garde-fous que le geste a la main (`_exiger_retardataire`) ;
# une piece deja partie sous une autre ecriture (`deja_envoyee`) n'est pas jointe ; une piece qu'une
# personne a DETACHEE ne l'est plus jamais d'office. La ligne porte « automatique » : l'ecran le montre.

CLE_REFUS_AUTO = "brs_retards_refus_auto"
CLE_PASSAGE_AUTO = "brs_retards_auto_passage"
DELAI_PASSAGE_AUTO = 60          # secondes : la page appelle trois lectures d'affilee, une seule detecte


def _refus_auto() -> set:
    import json

    try:
        brut = frappe.db.sql("select defvalue from `tabDefaultValue` where parent = '__global' and defkey = %s limit 1",
                             CLE_REFUS_AUTO)
        return set(json.loads((brut[0][0] if brut else None) or "[]"))
    except Exception:
        return set()


def _noter_refus_auto(cle: str, refuse: bool) -> None:
    import json

    refus = _refus_auto()
    if refuse == (cle in refus):
        return
    refus = (refus | {cle}) if refuse else (refus - {cle})
    frappe.db.set_global(CLE_REFUS_AUTO, json.dumps(sorted(refus), ensure_ascii=False))


def rattacher_auto(force: bool = False) -> list:
    """Joint chaque retardataire du vivier au prochain dossier a partir. Idempotent, ne leve jamais.
    -> [{mois, document_type, document_name}] des pieces jointes par CET appel."""
    try:
        if not force and frappe.cache.get_value(CLE_PASSAGE_AUTO):
            return []
        frappe.cache.set_value(CLE_PASSAGE_AUTO, 1, expires_in_sec=DELAI_PASSAGE_AUTO)
        vivier = [l for l in _pool_retardataires() if not l.get("deja_envoyee")]
        if not vivier:
            return []
        refus = _refus_auto()
        envoyes = set(_envois_map())
        courant = periode.courant()
        faits, docs = [], {}
        for l in vivier:
            cle = M_retards.cle_voucher(l["document_type"], l["document_name"])
            mois = M_retards.prochain_dossier(l.get("mois_origine"), envoyes, courant)
            if not mois or cle in refus:
                continue
            desc = _decrire_voucher(l["document_type"], l["document_name"])
            try:
                _exiger_retardataire(desc, mois)
            except Exception:
                continue                       # pas une vraie retardataire pour ce mois : a une personne
            doc = docs.get(mois) or _dossier_doc(mois, creer=True)
            docs[mois] = doc
            if any(r.document_type == l["document_type"] and r.document_name == l["document_name"]
                   for r in doc.retardataires):
                continue
            doc.append("retardataires", {**desc, "automatique": 1, "rattachee_le": frappe.utils.now_datetime()})
            faits.append({"mois": mois, "document_type": l["document_type"], "document_name": l["document_name"]})
        for doc in docs.values():
            doc.save(ignore_permissions=True)
        if faits:
            frappe.db.commit()
        return faits
    except Exception:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "Facturation mensuelle : rattachement automatique")
        return []


def _ajouts_automatiques(mois: str) -> list:
    """Les pieces que ce dossier a recues toutes seules, les plus recentes d'abord."""
    if not frappe.db.exists(DOCTYPE_MENSUEL, mois) or not frappe.db.has_column("BRS Dossier Retardataire", "automatique"):
        return []
    rows = frappe.get_all("BRS Dossier Retardataire", filters={"parent": mois, "automatique": 1},
                          fields=["mois_origine", "document_type", "document_name", "tiers", "reference", "montant",
                                  "rattachee_le"], order_by="rattachee_le desc", limit_page_length=0)
    return [{"mois_origine": r.mois_origine, "libelle_origine": _libelle_mois(r.mois_origine),
             "document_type": r.document_type, "document_name": r.document_name, "tiers": r.tiers,
             "reference": r.reference, "montant": r.montant,
             "ajoutee_le": frappe.utils.format_datetime(r.rattachee_le, "dd/MM/yyyy HH:mm") if r.rattachee_le else ""}
            for r in rows]


def _exiger_retardataire(desc: dict, mois: str, manuel: bool = False) -> None:
    """Refuse tout ce qui n'est pas une VRAIE retardataire d'un mois anterieur deja envoye.

    ⚠️ L'ECRAN NE PROPOSE QUE DES CANDIDATES — L'API, ELLE, EST OUVERTE. Rattacher une piece de
    juin au dossier d'aout alors que juin n'est pas envoye la ferait sortir DEUX fois : dans le
    dossier de juin a sa place normale, et dans le sous-bloc « Retards de juin » d'aout. Double
    comptage cote comptable, et la piece quitte le vivier pour toujours via `_rattachees_globales`.

    ⚠️ EN MODE MANUEL, C'EST PRECISEMENT CE CAS QUE L'UTILISATEUR DEMANDE — et il l'assume. Le
    montant, lui, ne double jamais : le sous-bloc « Retards » reste hors du total du mois porteur,
    et reconstituer le mois d'origine marquera sa ligne « DÉJÀ REMISE ». On ne lit donc ni envoi
    ni date de saisie : la regle pure ne les regarde pas, et deux requetes de moins.
    """
    origine = desc.get("mois_origine") or ""
    cle = (desc["document_type"], desc["document_name"])
    envoi = None if manuel else _envois_map().get(origine)
    creation = None if manuel else M_charges.creations_des_vouchers([cle]).get(cle)

    # La regle elle-meme vit dans le module pur, ou elle est testee : ici on ne fait que lire ce
    # dont elle a besoin, et traduire son verdict.
    raison = M_retards.raison_de_refus(origine, mois, envoi, creation, manuel=manuel)
    if raison:
        frappe.throw(_message_refus(raison, origine))

    # ⚠️ ET C'EST BIEN UNE CHARGE DU DOSSIER. Une ecriture de journal validee n'est pas forcement
    # une depense : un virement de caisse a banque en est une, et rien dans son entete ne le dit.
    # Rattachee par appel direct, elle sortirait dans le ZIP comme une charge, avec son
    # `total_credit` en guise de TTC. Le grand livre du mois d'origine tranche : si la piece ne
    # touche aucun compte de charge du dossier, elle n'a rien a y faire.
    if cle not in set(M_charges.vouchers_charges_du_mois(origine)):
        frappe.throw(_("Cette pièce n'est pas une charge du dossier de {0} : elle ne touche aucun "
                       "compte de dépense ni d'achat.").format(_libelle_mois(origine)))


def _libelle_mois(mois: str) -> str:
    """« 2026-07 » -> « juillet 2026 ». Rend la cle telle quelle si elle est illisible."""
    try:
        return periode.libelle(mois)
    except Exception:
        return mois or "—"


def _message_refus(raison: str, origine: str) -> str:
    """Le motif de refus, en une phrase pour l'utilisateur. Les cles viennent de `retards.py`."""
    lib = _libelle_mois(origine)
    return {
        M_retards.REFUS_ORIGINE_INCONNUE:
            _("Le mois de comptabilisation de cette pièce est illisible."),
        M_retards.REFUS_PAS_ANTERIEUR:
            _("Une charge ne se rattrape que sur un mois postérieur au sien."),
        M_retards.REFUS_MOIS_NON_ENVOYE:
            _("{0} n'est pas encore marqué comme envoyé : cette charge partira avec le dossier "
              "de son propre mois.").format(lib),
        M_retards.REFUS_SAISIE_AVANT_ENVOI:
            _("Cette pièce a été saisie avant l'envoi de {0} : elle est déjà partie avec le "
              "dossier de son mois.").format(lib),
    }.get(raison) or _("Cette pièce n'est pas une retardataire d'un mois envoyé.")


def _decrire_voucher(document_type: str, document_name: str) -> dict:
    """L'instantane d'une piece a rattacher : mois d'origine, tiers, reference, montant, piece."""
    lignes = M_charges.lignes_par_vouchers([(document_type, document_name)])
    if not lignes:
        frappe.throw(_("Pièce introuvable ou sans charge : {0} {1}.")
                     .format(document_type, document_name))
    l = lignes[0]
    return {
        "mois_origine": (l.get("date") or "")[:7],
        "document_type": document_type,
        "document_name": document_name,
        "tiers": l.get("tiers"),
        "reference": l.get("reference_export") or l.get("ref"),
        "montant": l.get("ttc"),
        "avec_justificatif": 1 if l.get("justificatifs") else 0,
    }


def _rattachements_des_pieces(vouchers) -> dict:
    """{ (document_type, nom) -> mois porteur } pour les pieces donnees, en une requete."""
    noms = [dn for _, dn in vouchers]
    if not noms:
        return {}
    rows = frappe.get_all("BRS Dossier Retardataire",
                          filters={"document_name": ["in", noms]},
                          fields=["document_type", "document_name", "parent"],
                          limit_page_length=0)
    return {(r.document_type, r.document_name): r.parent for r in rows}


@frappe.whitelist()
def get_charges_anterieures(mois=None, mois_origine=None) -> dict:
    """Les depenses et achats d'un mois ANTERIEUR, pour un rattrapage choisi a la main.

    ⚠️ CE N'EST PAS LE VIVIER AUTOMATIQUE, ET C'EST TOUT L'INTERET. « À rattraper » ne propose que
    les charges d'un mois envoye saisies APRES cet envoi — celles dont on peut prouver qu'elles
    manquent. Restent celles qu'aucune regle ne trouve : un mois jamais marque envoye, une piece
    saisie avant l'envoi mais absente de l'archive effectivement remise. L'utilisateur, lui, sait
    lesquelles ; cet ecran lui rend le mois entier et le laisse designer.

    Chaque ligne dit ou elle en est : deja rattachee a ce mois-ci, rattachee au dossier d'un autre
    mois (donc verrouillee), ou candidate automatique. Rien n'est filtre — c'est un choix, pas une
    detection —, et rien n'est ecrit : cette methode ne fait que lire.
    """
    _guard()
    mois = periode.normaliser(mois)
    # ⚠️ `normaliser` RETOMBE SUR LE MOIS PRECEDENT QUAND LA CLE EST ILLISIBLE. Lister en silence
    # un autre mois que celui demande, sur un ecran qui sert a rattacher des pieces, c'est inviter
    # au geste de trop : on refuse plutot que de deviner. La cle rendue doit etre celle recue.
    origine = periode.normaliser(mois_origine)
    if origine != (mois_origine or "").strip() or origine >= mois:
        frappe.throw(_("Choisissez un mois strictement antérieur à {0}.")
                     .format(_libelle_mois(mois)))

    vouchers = M_charges.vouchers_charges_du_mois(origine)
    lignes = M_charges.lignes_par_vouchers(vouchers)
    creations = M_charges.creations_des_vouchers(vouchers)
    porteurs = _rattachements_des_pieces(vouchers)
    envoi = _envois_map().get(origine)

    out = []
    for l in lignes:
        cle = (l.get("document_type"), l.get("document_name"))
        porteur = porteurs.get(cle)
        out.append({
            "document_type": cle[0],
            "document_name": cle[1],
            "date": l.get("date"),
            "tiers": l.get("tiers"),
            "categorie": l.get("categorie"),
            "reference": l.get("reference_export") or l.get("ref"),
            "montant": l.get("ttc"),
            "justificatifs": l.get("justificatifs") or [],
            "exemption": l.get("exemption") or "",
            "avec_justificatif": bool(l.get("justificatifs")),
            # Rattachee ici, ailleurs, ou nulle part : c'est ce qui decide de l'etat de la case.
            "rattachee_a": porteur,
            "libelle_porteur": _libelle_mois(porteur) if porteur else "",
            "rattachee_ici": porteur == mois,
            # Le badge « saisie après l'envoi » : cette piece est DEJA une candidate automatique,
            # la cocher ici ne fait que devancer l'onglet Dossier.
            "saisie_apres_envoi": M_retards.est_en_retard(creations.get(cle), envoi),
        })

    doc = _dossier_doc(mois)
    return {
        "mois": mois,
        "libelle": periode.libelle(mois),
        "mois_origine": origine,
        "libelle_origine": periode.libelle(origine),
        "origine_envoyee": bool(envoi),
        "envoi": _etat_envoi(doc),
        "peut_rattacher": any(r in frappe.get_roles() for r in ROLES_ECRITURE),
        "lignes": out,
        "nb": len(out),
        "nb_rattachees_ici": sum(1 for l in out if l["rattachee_ici"]),
    }


@frappe.whitelist()
def verifier_non_envoyees(nb_mois=NB_MOIS_RETARDS) -> dict:
    """Toutes les charges des mois envoyes saisies apres l'envoi et non encore rattachees.

    Le meme vivier que « À rattraper », mais groupe par mois d'origine et vu sur N mois d'un coup :
    de quoi ne pas devoir ouvrir mois par mois pour trouver ce qui manque au comptable.
    """
    _guard()
    nb_mois = frappe.utils.cint(nb_mois) or NB_MOIS_RETARDS
    pool = _pool_retardataires(nb_mois)
    groupes = M_retards.grouper_par_mois_origine(pool)
    return {
        "nb": sum(1 for l in pool if not l.get("deja_envoyee")),
        "nb_deja_envoyees": sum(1 for l in pool if l.get("deja_envoyee")),
        "nb_mois": nb_mois,
        "groupes": [{"mois": g["mois"],
                     "libelle": periode.libelle(g["mois"]) if g["mois"] else "",
                     "totaux": g["totaux"],
                     "lignes": [_vue_pool(l) for l in g["lignes"]]}
                    for g in groupes],
    }
