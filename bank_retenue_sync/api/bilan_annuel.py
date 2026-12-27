"""Bilan annuel — écran de l'espace Banque (demande du 27/12/2026).

Pour une année : les factures de vente et ce qui les a réglées, client par client ; la même chose pour les factures
d'achat, plus les dépenses passées par écriture ; et un stock « d'après les factures » (stock initial fourni, entrées
des factures d'achat, sorties des factures de vente, ensembles éclatés en composants).

L'écran ne passe aucune écriture. Il n'enregistre que deux listes par année : le stock initial et le montant retenu
de chaque facture d'import (`BRS Bilan Annuel`). Réservé à la direction.
"""
from __future__ import annotations

import json

import frappe
from frappe.utils import cint, flt

from bank_retenue_sync.bilan import lecture as L
from bank_retenue_sync.bilan import regles as R

ROLES = ("System Manager",)


def _acces():
    frappe.only_for(ROLES)


@frappe.whitelist()
def annees():
    _acces()
    return L.annees()


@frappe.whitelist()
def ventes(annee):
    """Les factures de vente de l'année, client par client, règlements classés. Lecture seule."""
    _acces()
    return L.par_tiers(annee, vente=True)


@frappe.whitelist()
def achats(annee):
    """Les factures d'achat de l'année, fournisseur par fournisseur, et les dépenses par compte. Lecture seule."""
    _acces()
    d = L.depenses(annee)
    d.pop("detail", None)
    return {"factures": L.par_tiers(annee, vente=False), "depenses": d}


@frappe.whitelist()
def detail_tiers(annee, tiers, vente=1):
    """Les factures d'un client (ou d'un fournisseur) avec chaque règlement."""
    _acces()
    return L.factures(annee, vente=bool(cint(vente)), tiers=tiers)


@frappe.whitelist()
def detail_depense(annee, compte):
    _acces()
    return L.depenses(annee, compte=compte)["detail"]


@frappe.whitelist()
def stock(annee):
    """Le stock d'après les factures, article par article, et les factures d'import à ajuster. Lecture seule."""
    _acces()
    return L.stock(annee)


@frappe.whitelist()
def detail_article(annee, article):
    _acces()
    return L.stock(annee, article=article)["detail"]


@frappe.whitelist()
def lire_stock_initial(annee):
    """La liste enregistrée, au format du collage (pour la corriger et la recoller)."""
    _acces()
    return L.reglages(annee)["stock_initial"]


@frappe.whitelist()
def enregistrer_stock_initial(annee, texte, essai=0):
    """Remplace le stock initial de l'année par la liste collée (code, quantité, valeur unitaire HT).

    `essai` : ne rien enregistrer, dire seulement ce qui serait gardé et ce qui est refusé.
    """
    _acces()
    lu = R.lire_stock_initial(texte, L.articles_connus())
    valeur = round(sum(l["qty"] * l["valeur"] for l in lu["lignes"]), 3)
    if not cint(essai):
        L.enregistrer(annee, stock_initial=lu["lignes"])
    return {"articles": len(lu["lignes"]), "valeur": valeur, "refus": lu["refus"], "enregistre": not cint(essai)}


@frappe.whitelist()
def retenir_import(annee, facture, retenu=None, lignes=None):
    """Le montant retenu pour une facture d'import (vide = la valeur HT de la facture) et les lignes cochées."""
    _acces()
    if not frappe.db.exists("Purchase Invoice", {"name": facture, "docstatus": 1}):
        frappe.throw("Facture d'achat introuvable.")
    lignes = json.loads(lignes) if isinstance(lignes, str) else (lignes or [])
    montant = R.nombre(retenu) if retenu not in (None, "") else None
    if retenu not in (None, "") and montant is None:
        frappe.throw("Montant retenu illisible.")
    if montant is not None and montant < 0:
        frappe.throw("Le montant retenu ne peut pas être négatif.")
    imp = L.reglages(annee)["imports"]
    choix = imp.get(facture) or {}
    choix.update({"retenu": montant, "lignes": [str(x) for x in lignes]})
    imp[facture] = choix
    L.enregistrer(annee, imports=imp)
    return next((i for i in L.imports(annee, imp) if i["facture"] == facture), None)


@frappe.whitelist()
def marquer_import(annee, facture, est_import=1):
    """Traiter une facture d'achat comme un import (ou cesser de le faire) quand le fournisseur ne le dit pas."""
    _acces()
    if not frappe.db.exists("Purchase Invoice", {"name": facture, "docstatus": 1}):
        frappe.throw("Facture d'achat introuvable.")
    imp = L.reglages(annee)["imports"]
    choix = imp.get(facture) or {}
    if cint(est_import):
        choix.update({"manuel": True, "exclu": False})
    else:
        choix.update({"manuel": False, "exclu": True, "retenu": None, "lignes": []})
    imp[facture] = choix
    L.enregistrer(annee, imports=imp)
    return True
