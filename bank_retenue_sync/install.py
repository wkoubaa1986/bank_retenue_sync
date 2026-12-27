"""Injections dans l'espace de travail ERPNext, rejouees a chaque migration.

POURQUOI UN HOOK ET NON UNE FIXTURE
-----------------------------------
Le workspace `Accounting` appartient a ERPNext : toute modification directe est ECRASEE a la
prochaine mise a jour de l'app. On reinstalle donc le raccourci apres chaque `bench migrate`,
de facon idempotente — c'est le seul moyen de le voir survivre la ou l'utilisateur le demande,
dans l'onglet Comptabilite, plutot que de le reléguer dans un espace a part.

Meme raison pour ne rien supprimer : on ajoute si absent, on ne touche a rien d'autre.
"""
from __future__ import annotations

import json

import frappe

WORKSPACE = "Accounting"
DOCTYPE = "BRS Ordre de Paiement"
LABEL = "Paiements à faire"


REPORT = "Paiements a faire"
# Les TRAITES EMISES ne sont pas des virements a faire : le fournisseur est deja regle, seul le
# debit bancaire attend son echeance (decision utilisateur 16/09/2026). Elles ont leur propre
# rapport, et donc leur propre raccourci — repose ici pour ne pas dependre du seul import du
# workspace, que Frappe saute quand la fiche en base est plus recente que le fichier.
REPORT_A_VENIR = "Paiements a venir"
# ⚠️ SANS ACCENT, comme dans `banque.json` : `_ajouter_bloc` et `_positionner_apres` reperent le
# bloc par son `shortcut_name`, qui est le LIBELLE. Un accent de trop et le migrate ajouterait un
# second bloc pointant un raccourci inexistant.
LABEL_A_VENIR = REPORT_A_VENIR
REPORT_FLUX = "Flux de tresorerie"
LABEL_FLUX = "Flux de trésorerie"
CARTE = "Trésorerie A&S"

# L'espace « Banque » appartient a cette app : c'est la que vivent deja l'identification
# bancaire, le registre des mouvements et la carte technologique. La cloture mensuelle s'y range
# naturellement — c'est le meme geste, le meme mois, et souvent la meme session de travail.
WORKSPACE_BANQUE = "Banque"
PAGE_CLOTURE = "facturation-mensuelle"
LABEL_CLOTURE = "Facturation mensuelle"
ENTETE_CLOTURE = "Clôture mensuelle"

PAGE_PARTENAIRE = "partenaire-economiq"
LABEL_PARTENAIRE = "Economiq Aqua Solution"


def _ajouter_bloc(ws, type_bloc: str, nom: str, col: int = 3) -> bool:
    """Ajoute le bloc de MISE EN PAGE correspondant a un raccourci ou une carte.

    ⚠️ SANS CE BLOC, RIEN NE S'AFFICHE. Depuis Frappe v15 le workspace se rend a partir du champ
    `content` — une liste de blocs facon editeur — et non plus de ses tables enfant. Ajouter une
    ligne dans `shortcuts` ou `links` cree l'objet mais ne le POSE nulle part : il existe en base,
    invisible a l'ecran. C'est exactement ce qui s'est produit ici.

    `col` est la largeur en douziemes de la grille : 3 = un quart de ligne, comme les raccourcis
    existants de l'onglet Comptabilite.
    """
    cle = "shortcut_name" if type_bloc == "shortcut" else "card_name"
    blocs = json.loads(ws.content or "[]")
    if any(b.get("type") == type_bloc and (b.get("data") or {}).get(cle) == nom for b in blocs):
        return False
    blocs.append({"id": frappe.generate_hash(length=10), "type": type_bloc,
                  "data": {cle: nom, "col": col}})
    ws.content = json.dumps(blocs)
    return True


def _ajouter_entete(ws, texte: str) -> bool:
    """Un titre de section dans la mise en page du workspace, pose une seule fois.

    Sans lui, le raccourci de la cloture atterrirait sous le titre « Identification bancaire »
    et passerait pour un ecran du rapprochement — ce qu'il n'est pas.
    """
    blocs = json.loads(ws.content or "[]")
    if any(b.get("type") == "header" and texte in ((b.get("data") or {}).get("text") or "")
           for b in blocs):
        return False
    blocs.append({"id": frappe.generate_hash(length=10), "type": "header",
                  "data": {"text": '<span class="h4"><b>%s</b></span>' % texte, "col": 12}})
    ws.content = json.dumps(blocs)
    return True


PAGE_RAPPROCHEMENT = "rapprochement-client"
LABEL_RAPPROCHEMENT = "Rapprochement client"
PAGE_DEPENSES_EUROS = "depenses-euros"
LABEL_DEPENSES_EUROS = "Dépenses en euros"
ENTETE_DEPENSES = "Dépenses"
PAGE_CARTES_CARBURANT = "cartes-carburant"
LABEL_CARTES_CARBURANT = "Cartes carburant"
PAGE_BILAN_ANNUEL = "bilan-annuel"
LABEL_BILAN_ANNUEL = "Bilan annuel"
ENTETE_ANNUEL = "Clôture annuelle"


def _ajouter_raccourci_a_venir():
    """Raccourci « Paiements à venir » (traites émises), juste après « Paiements a faire »."""
    if not frappe.db.exists("Workspace", WORKSPACE_BANQUE) or not frappe.db.exists(
            "Report", REPORT_A_VENIR):
        return None
    ws = frappe.get_doc("Workspace", WORKSPACE_BANQUE)
    modifie = False
    if not any(s.link_to == REPORT_A_VENIR for s in (ws.shortcuts or [])):
        ws.append("shortcuts", {"type": "Report", "link_to": REPORT_A_VENIR,
                                "label": LABEL_A_VENIR, "color": "Blue",
                                "report_ref_doctype": DOCTYPE})
        modifie = True
    modifie = _ajouter_bloc(ws, "shortcut", LABEL_A_VENIR, col=4) or modifie
    # L'ancre est le LIBELLE du bloc voisin, soit « Paiements a faire » (REPORT), pas LABEL.
    modifie = _positionner_apres(ws, LABEL_A_VENIR, REPORT) or modifie
    if modifie:
        ws.flags.ignore_permissions = True
        ws.flags.ignore_links = True
        ws.save()
        frappe.db.commit()
    return LABEL_A_VENIR


def _ajouter_raccourci_flux():
    """Compléter aussi les espaces Banque personnalisés dont Frappe saute l’import."""
    if not frappe.db.exists("Workspace", WORKSPACE_BANQUE) or not frappe.db.exists("Report", REPORT_FLUX):
        return
    ws = frappe.get_doc("Workspace", WORKSPACE_BANQUE)
    raccourci = next((s for s in ws.shortcuts if s.link_to == REPORT_FLUX), None)
    if not raccourci:
        ws.append("shortcuts", {"type": "Report", "link_to": REPORT_FLUX, "label": LABEL_FLUX,
                                "report_ref_doctype": "Journal Entry", "color": "Green"})
    label = raccourci.label if raccourci else LABEL_FLUX
    ajoute = _ajouter_bloc(ws, "shortcut", label, col=4)
    if ajoute:
        _positionner_apres(ws, label, LABEL_A_VENIR)
    if ajoute or not raccourci:
        ws.save(ignore_permissions=True)


def _ajouter_raccourci_partenaire():
    """Raccourci « Economiq Aqua Solution » dans l espace Banque.

    Le tableau de bord du partenaire etait un onglet de « Facturation mensuelle ». Il n y avait
    pas sa place : le dossier mensuel est une remise au comptable, ponctuelle et datee ; le compte
    du partenaire se suit toute l annee. Deux gestes differents, deux ecrans.
    """
    return _poser_raccourci(PAGE_PARTENAIRE, LABEL_PARTENAIRE, ENTETE_CLOTURE, "Purple")


def _ajouter_raccourci_rapprochement():
    """Raccourci « Rapprochement client » dans l espace Banque.

    L ecran repond a une question qu aucun autre ne pose : pour CE client, est-ce que ses
    commandes, ses bons de livraison et ses reglements se repondent ? Les 108 clients en ecart
    du 04/09/2026 n etaient visibles nulle part — il fallait ouvrir chaque fiche.
    """
    return _poser_raccourci(PAGE_RAPPROCHEMENT, LABEL_RAPPROCHEMENT, ENTETE_CLOTURE, "Blue")


def _ajouter_raccourci_depenses_euros():
    """Raccourci « Dépenses en euros » (api.depenses_euros) : pub Google et autres réglées depuis le compte en euros,
    saisies en lot au taux du jour, une écriture multi-devises par ligne (02/11/2026)."""
    return _poser_raccourci(PAGE_DEPENSES_EUROS, LABEL_DEPENSES_EUROS, ENTETE_DEPENSES, "Orange")


def _ajouter_raccourci_cartes_carburant():
    """Raccourci « Cartes carburant » (api.cartes_carburant) : soldes des cartes Total, alerte sous le seuil,
    virement de recharge a faire (22/12/2026)."""
    return _poser_raccourci(PAGE_CARTES_CARBURANT, LABEL_CARTES_CARBURANT, ENTETE_DEPENSES, "Red")


def _ajouter_raccourci_bilan_annuel():
    """Raccourci « Bilan annuel » (api.bilan_annuel) : pour une annee, factures et reglements par client et par
    fournisseur, depenses, stock d apres les factures (27/12/2026). La page est reservee a la direction."""
    return _poser_raccourci(PAGE_BILAN_ANNUEL, LABEL_BILAN_ANNUEL, ENTETE_ANNUEL, "Blue")


def _poser_raccourci(page: str, label: str, entete: str, couleur: str):
    """Un raccourci de Page dans l espace Banque, sous son en-tete de section.

    ⚠️ UN RACCOURCI SANS SON BLOC N EXISTE PAS A L ECRAN. Depuis la v15 c est `content` qui rend
    le workspace : la ligne dans `shortcuts` cree l objet, le bloc le POSE. Les deux, ou rien.
    """
    if not frappe.db.exists("Workspace", WORKSPACE_BANQUE):
        return None
    if not frappe.db.exists("Page", page):
        return None

    ws = frappe.get_doc("Workspace", WORKSPACE_BANQUE)
    modifie = False
    if not any(s.link_to == page for s in (ws.shortcuts or [])):
        ws.append("shortcuts", {"type": "Page", "link_to": page, "label": label,
                                "color": couleur})
        modifie = True
    modifie = _ajouter_entete(ws, entete) or modifie
    modifie = _ajouter_bloc(ws, "shortcut", label, col=4) or modifie

    if modifie:
        ws.flags.ignore_permissions = True
        ws.flags.ignore_links = True
        ws.save()
        frappe.db.commit()
    return label


def _ajouter_raccourci_cloture():
    """Raccourci « Facturation mensuelle » dans l espace Banque."""
    return _poser_raccourci(PAGE_CLOTURE, LABEL_CLOTURE, ENTETE_CLOTURE, "Green")


# L'onglet « Banque » ne regarde pas tout le monde : releves, soldes, retenues, paiements a
# faire. Il n'est visible que des porteurs du role « Banque » (demande utilisateur 23/09/2026).
# ⚠️ FRAPPE MONTRE UN ESPACE A TOUS TANT QU'IL N'A AUCUN ROLE, et « Workspace Manager » voit
# tout quoi qu'il arrive (desktop.get_workspace_sidebar_items). Le role est pose ici, a chaque
# migrate, parce que l'import de `banque.json` est SAUTE des que la fiche en base est plus
# recente que le fichier — ce qui est le cas partout ou ce hook a deja ajoute un raccourci.
# Les utilisateurs qui le portent sont une DONNEE : attribues une fois par le patch
# `restreindre_onglet_banque`, puis geres dans la fiche User, jamais re-imposes ici.
ROLE_BANQUE = "Banque"


def _restreindre_onglet_banque() -> bool:
    """Cree le role « Banque » s'il manque et l'attache a l'espace du meme nom. Idempotent."""
    if not frappe.db.exists("Role", ROLE_BANQUE):
        frappe.get_doc({"doctype": "Role", "role_name": ROLE_BANQUE, "desk_access": 1}).insert(
            ignore_permissions=True)
    if not frappe.db.exists("Workspace", WORKSPACE_BANQUE):
        return False
    ws = frappe.get_doc("Workspace", WORKSPACE_BANQUE)
    if any(r.role == ROLE_BANQUE for r in ws.roles):
        return False
    ws.append("roles", {"role": ROLE_BANQUE})
    ws.flags.ignore_permissions = True
    ws.save()
    # La liste des espaces est mise en cache PAR UTILISATEUR : sans ce vidage, l'onglet
    # resterait visible jusqu'a la prochaine connexion.
    frappe.clear_cache()
    return True


def after_migrate():
    _champ_sans_retenue()
    _restreindre_onglet_banque()
    _ajouter_raccourci_paiements()
    _ajouter_raccourci_a_venir()
    _ajouter_raccourci_flux()
    _ajouter_carte_tresorerie()
    _ajouter_raccourci_cloture()
    _ajouter_raccourci_partenaire()
    _ajouter_raccourci_rapprochement()
    _ajouter_raccourci_depenses_euros()
    _ajouter_raccourci_cartes_carburant()
    _ajouter_raccourci_bilan_annuel()


def _champ_sans_retenue():
    """La case « Sans retenue a la source » de la facture d'achat (cf. `achat.facture.sans_retenue`).

    Creee ici plutot qu'en fixture, pour la raison donnee dans hooks.py : les Custom Field de
    customization_app passent deja par ses fixtures, et ce champ-ci appartient a ce module.
    `no_copy` : une facture dupliquee ou amendee doit refaire la preuve du paiement.
    """
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

    create_custom_fields({"Purchase Invoice": [{
        "fieldname": "custom_sans_retenue",
        "label": "Sans retenue à la source (déjà payée intégralement)",
        "fieldtype": "Check",
        "insert_after": "taxes_and_charges",
        "no_copy": 1,
        "print_hide": 1,
        "module": "Bank Retenue Sync",
        "description": "Le fournisseur a déjà reçu tout le TTC (caisse, avance) : rien n'a été "
                       "retenu, la retenue n'est donc ni posée ni exigée. Refusée tant qu'il "
                       "reste de quoi la prélever.",
    }]}, update=True)


def _ajouter_carte_tresorerie():
    """Carte « Trésorerie A&S » dans l'onglet Comptabilite : le rapport et la liste des ordres.

    Un raccourci est un bouton ; une carte est une SECTION du sommaire, ou l'on cherche un
    rapport quand on ne se souvient plus de son nom. Les deux se completent, et c'est la carte
    qui rend le tableau de bord trouvable sans le connaitre.
    """
    if not frappe.db.exists("Workspace", WORKSPACE):
        return None
    ws = frappe.get_doc("Workspace", WORKSPACE)
    if any((l.label or "") == CARTE for l in (ws.links or [])):
        if _ajouter_bloc(ws, "card", CARTE, col=4):
            ws.flags.ignore_permissions = True
            ws.flags.ignore_links = True
            ws.save()
            frappe.db.commit()
        return None

    entrees = [
        {"type": "Card Break", "label": CARTE, "link_count": 2, "hidden": 0, "onboard": 0},
        {"type": "Link", "label": "Paiements à faire", "link_type": "Report",
         "link_to": REPORT, "is_query_report": 1, "dependencies": "BRS Ordre de Paiement",
         "hidden": 0, "onboard": 0},
        {"type": "Link", "label": "Ordres de paiement", "link_type": "DocType",
         "link_to": "BRS Ordre de Paiement", "hidden": 0, "onboard": 0},
    ]
    for e in entrees:
        if e["type"] == "Link" and not frappe.db.exists(
                "Report" if e.get("link_type") == "Report" else "DocType", e["link_to"]):
            return None
    for e in entrees:
        ws.append("links", e)
    _ajouter_bloc(ws, "card", CARTE, col=4)
    ws.flags.ignore_permissions = True
    ws.flags.ignore_links = True
    ws.save()
    frappe.db.commit()
    return CARTE


def _positionner_apres(ws, label: str, apres: str) -> bool:
    """Deplace le bloc `shortcut` de `label` juste APRES celui de `apres`.

    `_ajouter_bloc` ajoute en FIN de contenu : le raccourci se rendait alors sous les cartes,
    hors de la grille « Vos raccourcis » (constate le 19/08 — la grille suit l'ordre des blocs).
    """
    blocs = json.loads(ws.content or "[]")

    def idx(nom):
        for i, b in enumerate(blocs):
            if b.get("type") == "shortcut" and (b.get("data") or {}).get("shortcut_name") == nom:
                return i
        return None

    i_moi, i_ref = idx(label), idx(apres)
    if i_moi is None or i_ref is None or i_moi == i_ref + 1:
        return False
    bloc = blocs.pop(i_moi)
    blocs.insert(idx(apres) + 1, bloc)
    ws.content = json.dumps(blocs)
    return True


def _ajouter_raccourci_paiements():
    """Raccourci « Paiements à faire » dans l'onglet Comptabilite -> le RAPPORT du meme nom.

    Demande utilisateur (19/08) : le raccourci ouvre le rapport « Paiements a faire » (les
    virements que l'outil prepare), pas la liste des ordres. L'ancienne cible (liste
    `BRS Ordre de Paiement` filtree « En attente ») est RETARGETEE en place si elle existe —
    et son bloc de mise en page est repose s'il manque (sans bloc, rien ne s'affiche).
    """
    if not frappe.db.exists("Workspace", WORKSPACE) or not frappe.db.exists("Report", REPORT):
        return None
    ws = frappe.get_doc("Workspace", WORKSPACE)
    modifie = False
    existant = next((s for s in (ws.shortcuts or []) if s.label == LABEL
                     or s.link_to in (DOCTYPE, REPORT)), None)
    if existant is None:
        ws.append("shortcuts", {"type": "Report", "link_to": REPORT, "label": LABEL,
                                "color": "Orange"})
        modifie = True
    elif existant.type != "Report" or existant.link_to != REPORT:
        existant.type = "Report"
        existant.link_to = REPORT
        existant.label = LABEL
        existant.doc_view = ""
        existant.stats_filter = None
        modifie = True
    modifie = _ajouter_bloc(ws, "shortcut", LABEL) or modifie
    # Dans la grille « Vos raccourcis », juste apres « Facturation Auto » (demande utilisateur).
    modifie = _positionner_apres(ws, LABEL, "Facturation Auto") or modifie
    if modifie:
        ws.flags.ignore_permissions = True
        ws.flags.ignore_links = True
        ws.save()
        frappe.db.commit()
    return LABEL
