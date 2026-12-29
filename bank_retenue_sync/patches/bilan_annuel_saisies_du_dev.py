"""Bilan annuel : ce que le proprietaire a saisi sur le dev, reporte en prod (29/12/2026).

Ses fiches « BRS Bilan Annuel » du dev, telles qu'il les a laissees :
- le stock initial de 2025 : son etat de stock au 31/12/2024, cumule par article (codes d'aujourd'hui), avec ce qui
  a ete ajoute pour les negatifs (lignes « ajout ») et ce que le rapprochement d'ERPNext ote a chaque ligne
  (« retire ») — le total saisi ne change pas ;
- sur les factures d'achat d'import : les postes qu'il a coches « a ne pas compter » ;
- sur ces memes factures : la valeur pour le stock selon son comptable (valeur en douane, transport maritime,
  transitaire, droits de douane, frais locaux), avec les formules qu'il a tapees ;
- pour les articles trouves en plus a l'inventaire sans aucun cout : d'ou ils viennent (« 1 bidon -> 25 litres ») ou
  la valeur qu'il leur a fixee ;
- ses choix : les inventaires qui etaient des transformations, « ne pas compter les ecarts d'inventaire », le
  stock final vise par le rapprochement.

Rien n'ecrase ce qui serait deja saisi en prod : un stock initial deja la est garde, une facture qui a deja un choix
aussi. Un article ou une facture introuvable est laisse de cote et signale. Les postes sont reconnus par leur
identifiant : si l'un d'eux n'existe plus sur la facture, les postes coches de cette facture ne sont pas reportes
(le choix automatique reste), le reste si.

Pour finir, les articles finis en negatif sont combles par le stock initial, comme le bouton « Combler les negatifs »
de l'onglet Stock : le calcul se fait sur les factures de la prod, pas sur celles du dev. S'il echoue, la migration
continue : le bouton reste la.
"""

import frappe

from bank_retenue_sync.bilan import lecture as L
from bank_retenue_sync.patches.bilan_annuel_saisies_du_dev_donnees import DONNEES


def _stock(lignes: list, connus: dict) -> list:
    garde = []
    for l in lignes:
        code = connus.get(str(l["item_code"]).lower())
        if not code:
            print("bilan annuel : article introuvable, laisse de cote :", l["item_code"], l["qty"], l["valeur"])
            continue
        garde.append({"item_code": code, "qty": l["qty"], "valeur": l["valeur"],
                      **{k: l[k] for k in ("ajout", "retire") if l.get(k)}})
    return garde


def _choix(facture: str, choix: dict) -> dict:
    choix = dict(choix)
    if "exclus" in choix:
        ids = {p["id"] for p in L.postes(facture)}
        if any(i not in ids for i in choix["exclus"]):
            print("bilan annuel : postes introuvables sur", facture, ": postes coches non reportes")
            choix.pop("exclus")
    return choix


def execute():
    if not frappe.db.exists("DocType", L.DOCTYPE):
        return
    connus = L.articles_connus()
    faites = []
    for annee in sorted(DONNEES):
        try:
            L.bornes(annee)
        except Exception:
            print("bilan annuel : pas d'exercice", annee, ": rien de reporte pour cette annee")
            continue
        voulu, actuel = DONNEES[annee], L.reglages(annee)
        stock = None
        if voulu.get("stock_initial") and not [l for l in actuel["stock_initial"] if not l.get("ajout")]:
            stock = _stock(voulu["stock_initial"], connus)
        imports, change = dict(actuel["imports"]), False
        for facture, choix in (voulu.get("imports") or {}).items():
            if facture in imports:
                continue
            if frappe.db.get_value("Purchase Invoice", facture, "docstatus") != 1:
                print("bilan annuel : facture introuvable ou non validee, laissee de cote :", facture)
                continue
            choix = _choix(facture, choix)
            if choix:
                imports[facture] = choix
                change = True
        declare = None
        if voulu.get("transformations") and not actuel["transformations"]:
            declare = [c for c in voulu["transformations"] if all(frappe.db.exists("Item", a) for a in (c.get("de"), c.get("vers")) if a)
                       and (not c.get("inventaire") or frappe.db.exists("Stock Reconciliation", c["inventaire"]))]
            if len(declare) != len(voulu["transformations"]):
                print("bilan annuel :", len(voulu["transformations"]) - len(declare), "declaration(s) sur un article ou un inventaire introuvable, laissee(s) de cote")
        if stock or change or declare:
            L.enregistrer(annee, stock_initial=stock or None, imports=imports if change else None, transformations=declare or None)
        faites.append(int(annee))
    if not faites:
        return
    try:
        r = L.combler_negatifs(max(faites))
        print("bilan annuel : negatifs combles —", r["articles"], "articles,", r["valeur"])
    except Exception:
        frappe.log_error(title="Bilan annuel : combler les negatifs (patch)", message=frappe.get_traceback())
