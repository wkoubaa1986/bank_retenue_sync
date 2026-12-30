"""Bilan annuel : la prod exactement comme le dev (demande du proprietaire, 30/12/2026).

Le premier patch (`bilan_annuel_saisies_du_dev`, 29/12) ne joue qu'une fois et n'ecrase rien. Depuis, il a travaille
sur le dev : stock initial de 2025 rapproche et complete, inventaire de fin 2025 valide article par article, regles de
cet inventaire, choix « aucun » pour les ecarts d'ERPNext de 2025. Ce patch REMPLACE donc les fiches « BRS Bilan
Annuel » par celles du dev, champ par champ. Rien n'est recalcule ici (pas de « Combler les negatifs ») : ce serait
deja une difference avec le dev.

Garde : si une de ces fiches a ete modifiee en prod par une personne (et pas par un patch), RIEN n'est ecrit, pour
aucune annee — les fiches se lisent ensemble — et une ligne du Journal des erreurs le dit. Pour ecraser quand meme :
    bench --site <site> execute bank_retenue_sync.patches.bilan_annuel_copie_du_dev.execute --kwargs '{"forcer": 1}'
L'ancien contenu reste dans l'historique des versions de la fiche.

Un article, une facture ou un inventaire introuvable en prod est laisse de cote et signale. A la fin, les totaux du
stock sont compares a ceux du dev ; une difference est signalee, jamais corrigee.
"""

import json

import frappe
from frappe.utils import flt

from bank_retenue_sync.bilan import lecture as L
from bank_retenue_sync.patches.bilan_annuel_copie_du_dev_donnees import ATTENDU, FICHES

TITRE = "Bilan annuel : copie du dev"


def _touchee_a_la_main(annee: str) -> str | None:
    """La personne qui a modifie la fiche en prod, ou None (les patchs ecrivent en Administrator)."""
    par = frappe.db.get_value(L.DOCTYPE, annee, "modified_by")
    if par and par != "Administrator":
        return par
    return frappe.db.get_value("Version", {"ref_doctype": L.DOCTYPE, "docname": annee, "owner": ["!=", "Administrator"]}, "owner")


def _adapter(fiche: dict, connus: dict, manques: list) -> dict:
    """La fiche du dev avec les codes d'article de la prod ; ce qui n'y existe pas est note dans `manques`."""
    def code(article):
        trouve = connus.get(str(article).lower())
        if not trouve:
            manques.append("article %s" % article)
        return trouve

    stock = []
    for l in fiche["stock_initial"]:
        c = code(l["item_code"])
        if c:
            stock.append({**l, "item_code": c})

    imports = {}
    for facture, choix in fiche["imports"].items():
        if frappe.db.get_value("Purchase Invoice", facture, "docstatus") != 1:
            manques.append("facture %s" % facture)
            continue
        choix = dict(choix)
        if choix.get("exclus"):
            ids = {p["id"] for p in L.postes(facture)}
            if any(i not in ids for i in choix["exclus"]):
                manques.append("postes coches de %s" % facture)
                choix.pop("exclus")
        if choix:
            imports[facture] = choix

    declare = []
    for c in fiche["transformations"]:
        c, complet = dict(c), True
        for champ in ("article", "de", "vers"):
            if c.get(champ):
                c[champ] = code(c[champ])
                complet = complet and bool(c[champ])
        if c.get("inventaire") and not frappe.db.exists("Stock Reconciliation", c["inventaire"]):
            manques.append("inventaire %s" % c["inventaire"])
            complet = False
        if complet:
            declare.append(c)
    return {"stock_initial": stock, "imports": imports, "transformations": declare}


def _differences() -> list:
    ecarts = []
    for annee, voulu in ATTENDU.items():
        obtenu = L.stock(int(annee))["totaux"]
        ecarts += ["%s %s : dev %s, ici %s" % (annee, k, v, round(flt(obtenu.get(k)), 3))
                   for k, v in voulu.items() if abs(flt(obtenu.get(k)) - flt(v)) > 0.01]
    return ecarts


def _signaler(texte: str):
    print("bilan annuel :", texte)
    frappe.log_error(title=TITRE, message=texte)


def execute(forcer=0):
    if not frappe.db.exists("DocType", L.DOCTYPE):
        return
    voulues, manques = {}, []
    connus = L.articles_connus()
    for annee, fiche in FICHES.items():
        voulues[annee] = _adapter(fiche, connus, manques)
    a_ecrire = {a: v for a, v in voulues.items() if L.reglages(a) != v}
    if not a_ecrire:
        print("bilan annuel : fiches deja identiques a celles du dev")
        return
    if not int(forcer or 0):
        mains = {a: _touchee_a_la_main(a) for a in a_ecrire if frappe.db.exists(L.DOCTYPE, a)}
        mains = {a: p for a, p in mains.items() if p}
        if mains:
            _signaler("rien n'est copie, fiche modifiee ici a la main : " + json.dumps(mains, ensure_ascii=False))
            return
    for annee, fiche in a_ecrire.items():
        L.enregistrer(annee, **fiche)
        print("bilan annuel :", annee, "copiee du dev —", len(fiche["stock_initial"]), "lignes de stock initial,",
              len(fiche["transformations"]), "choix")
    if manques:
        _signaler("introuvable ici, laisse de cote : " + ", ".join(sorted(set(manques))))
    try:
        ecarts = _differences()
    except Exception:
        frappe.log_error(title=TITRE + " (controle)", message=frappe.get_traceback())
        return
    if ecarts:
        _signaler("totaux differents du dev : " + " ; ".join(ecarts))
    else:
        print("bilan annuel : totaux du stock identiques a ceux du dev")
