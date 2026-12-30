"""Bilan annuel — lecture de la base (aucune écriture comptable ici ; les règles sont dans `regles`).

Les règlements d'une facture sont lus dans le grand livre des paiements (Payment Ledger Entry) : c'est lui qui dit
ce qui est affecté à quelle facture, que le règlement soit un paiement, une écriture ou un avoir. La somme de ses
lignes pour une facture est exactement le « reste dû » d'ERPNext.
"""
from __future__ import annotations

import json

import frappe
from frappe.utils import cint, flt, getdate

from bank_retenue_sync.bilan import regles as R

DOCTYPE = "BRS Bilan Annuel"
PAYS_LOCAUX = ("", "tunisia", "tunisie")
GROUPE_IMPORT = "Importation"


def bornes(annee) -> tuple:
    annee = cint(annee)
    if annee < 2000 or annee > 2100:
        frappe.throw("Année invalide.")
    return f"{annee}-01-01", f"{annee}-12-31"


def _par_paquets(noms, taille=800):
    noms = [n for n in dict.fromkeys(noms) if n]
    for i in range(0, len(noms), taille):
        yield noms[i:i + taille]


# ───────────────────────────── Réglages de l'année ─────────────────────────────

def reglages(annee) -> dict:
    """Ce que le propriétaire a saisi pour l'année : stock initial et montants retenus des imports."""
    annee = str(cint(annee))
    if not frappe.db.exists(DOCTYPE, annee):
        return {"stock_initial": [], "imports": {}, "transformations": []}
    d = frappe.db.get_value(DOCTYPE, annee, ["stock_initial", "imports", "transformations"], as_dict=True)
    return {"stock_initial": json.loads(d.stock_initial or "[]"), "imports": json.loads(d.imports or "{}"),
            "transformations": json.loads(d.transformations or "[]")}


def correspondances() -> dict:
    """Ce que le propriétaire a déclaré pour les articles trouvés en plus à l'inventaire, toutes années confondues.

    `liste` : les transformations (« avec 1 bidon on fait 25 litres ») — elles valent pour chaque année où l'un manque
    et l'autre est en plus. `valeurs` : {article: valeur unitaire} fixée à la main pour un article qui n'a aucun coût
    (une machine montée). Dans la fiche, une valeur fixée est une ligne sans « de ». `expliques_seuls` : il a choisi de
    ne compter un article trouvé en plus que s'il est expliqué ; `sans_ecarts` : il a choisi de ne pas compter les
    écarts d'inventaire du tout, sauf les transformations (lignes « regle » d'une fiche, voir `poser_regle`)."""
    vues, liste, valeurs, expliques_seuls, sans_ecarts = set(), [], {}, False, False
    for annee in sorted(frappe.get_all(DOCTYPE, pluck="name")):
        for c in reglages(annee)["transformations"]:
            if c.get("regle"):
                expliques_seuls = expliques_seuls or c["regle"] == REGLE_EXPLIQUES_SEULS
                sans_ecarts = sans_ecarts or c["regle"] == REGLE_SANS_ECARTS
                continue
            if c.get("inventaire"):
                continue
            cle = (c.get("de"), c["vers"])
            if cle in vues:
                continue
            vues.add(cle)
            if c.get("de"):
                liste.append(c)
            else:
                valeurs[c["vers"]] = flt(c.get("valeur"))
    return {"liste": liste, "valeurs": valeurs, "expliques_seuls": expliques_seuls, "sans_ecarts": sans_ecarts}


REGLE_EXPLIQUES_SEULS = "trouves_expliques_seuls"
REGLE_SANS_ECARTS = "sans_ecarts"
REGLE_INITIAL_RAPPROCHE = "initial_rapproche"    # la marque d'un stock initial rapproché d'ERPNext, avec son année


REGLE_MODE_ECARTS = "mode_ecarts"
MODES_ECARTS = ("inventaires", "aucun", "erpnext")


def mode_ecarts(annee) -> str:
    """D'où viennent les écarts d'inventaire de l'année (choix du propriétaire, année par année, 30/12/2026) :
    « inventaires » — ceux des inventaires d'ERPNext, réunis en fin d'année (défaut) ; « aucun » — pas d'écart du
    tout, ni en quantité ni en valeur ; « erpnext » — un seul écart de fin d'année, calculé, qui ramène le stock du
    bilan aux quantités d'ERPNext. Les transformations restent à leur date dans les trois cas."""
    c = next((c for c in reglages(annee)["transformations"] if c.get("regle") == REGLE_MODE_ECARTS), None)
    return c["mode"] if c and c.get("mode") in MODES_ECARTS else MODES_ECARTS[0]


def regler_mode_ecarts(annee, mode) -> str:
    """Range le choix dans la fiche de l'année (une ligne « regle ») ; il ne vaut que pour elle."""
    if mode not in MODES_ECARTS:
        frappe.throw("Choix inconnu pour les écarts d'inventaire.")
    liste = [c for c in reglages(annee)["transformations"] if c.get("regle") != REGLE_MODE_ECARTS]
    if mode != MODES_ECARTS[0]:
        liste.append({"regle": REGLE_MODE_ECARTS, "mode": mode})
    enregistrer(annee, transformations=liste)
    return mode


REGLE_ECART_VALIDE = "ecart_valide"


def ecarts_valides(annee) -> dict:
    """Les quantités de fin d'année que le propriétaire a validées lui-même, article par article, pour `annee`
    (sous-onglet « Stock ↔ ERPNext », à la main ou sur proposition de l'IA) : {article: quantité}. Pour ces articles,
    un écart de fin d'année amène le bilan à cette quantité, à la place de l'écart des inventaires d'ERPNext.
    Rangées dans la fiche de l'année : lignes {"regle": "ecart_valide", "article", "qty"}."""
    return {c["article"]: flt(c.get("qty")) for c in reglages(annee)["transformations"]
            if c.get("regle") == REGLE_ECART_VALIDE and c.get("article")}


def valider_ecarts(annee, lignes: list) -> int:
    """Valide la quantité de fin d'année de chaque article de `lignes` ([{"item_code", "qty"}]) ; sans `qty`, celle
    d'ERPNext à la fin de l'année (aujourd'hui pour l'année en cours). Remplace une validation précédente."""
    connus = set(frappe.get_all("Item", filters={"is_stock_item": 1}, pluck="name"))
    erp = None
    nouveaux = {}
    for l in lignes or []:
        code = (l.get("item_code") or "").strip()
        if code not in connus:
            frappe.throw("Article inconnu : %s" % code)
        q = l.get("qty")
        if q in (None, ""):
            if erp is None:
                erp = quantites_erpnext(min(getdate(bornes(annee)[1]), getdate()))
            q = max(flt(erp.get(code)), 0.0)
        if flt(q) < 0:
            frappe.throw("La quantité de fin d'année de %s ne peut pas être négative." % code)
        nouveaux[code] = round(flt(q), 6)
    if not nouveaux:
        return 0
    liste = [c for c in reglages(annee)["transformations"] if not (c.get("regle") == REGLE_ECART_VALIDE and c.get("article") in nouveaux)]
    liste += [{"regle": REGLE_ECART_VALIDE, "article": c, "qty": q} for c, q in sorted(nouveaux.items())]
    enregistrer(annee, transformations=liste)
    return len(nouveaux)


def tenir_validations(annee) -> list:
    """Après une validation dans `annee` : si une année suivante existe, relève les quantités fixées qui feraient
    passer un article en négatif plus tard (`combler_negatifs`, sans toucher au stock initial). Rend ces relèvements."""
    annee = cint(annee)
    derniere = min(max(annees()), getdate().year)
    if derniere <= annee or not stock_initial(derniere)[1]["depart"]:
        return []
    return combler_negatifs(derniere, ajouter=False)["releves"]


REGLE_LIMITE_ECARTS = "limite_ecarts"


def regles_inventaire(annee) -> dict:
    """Les règles que le propriétaire s'est données pour l'inventaire de fin d'année : {"limite" (± DT, ou None),
    "unites", "groupes"} — il accepte de laisser jusqu'à `unites` unités d'écart avec ERPNext par article des groupes
    d'articles `groupes` (« jusqu'à 7 par osmoseur domestique »). Même ligne de la fiche que la limite."""
    c = next((c for c in reglages(annee)["transformations"] if c.get("regle") == REGLE_LIMITE_ECARTS), None) or {}
    groupes = [g for g in c.get("groupes") or [] if g]
    return {"limite": flt(c.get("montant")) if flt(c.get("montant")) > 0 else None,
            "unites": flt(c.get("unites")) if groupes and flt(c.get("unites")) > 0 else 0.0,
            "groupes": groupes if flt(c.get("unites")) > 0 else []}


def laisser_inventaire(annee) -> list:
    """Les règles d'inventaire sous la forme que lit `assistant.proposer` (`laisser`)."""
    r = regles_inventaire(annee)
    return [{"articles": [], "groupes": r["groupes"], "mots": [], "unites": r["unites"]}] if r["groupes"] else []


def regler_inventaire(annee, montant=None, unites=None, groupes=None) -> dict:
    """Enregistre les règles de l'inventaire de fin d'année (`regles_inventaire`) ; montant vide ou 0 : pas de limite."""
    liste = [c for c in reglages(annee)["transformations"] if c.get("regle") != REGLE_LIMITE_ECARTS]
    connus = set(frappe.get_all("Item Group", pluck="name"))
    groupes = [g for g in groupes or [] if g in connus]
    ligne = {"regle": REGLE_LIMITE_ECARTS}
    if flt(montant) > 0:
        ligne["montant"] = round(flt(montant), 3)
    if groupes and flt(unites) > 0:
        ligne.update(unites=round(flt(unites), 3), groupes=sorted(groupes))
    if len(ligne) > 1:
        liste.append(ligne)
    enregistrer(annee, transformations=liste)
    return regles_inventaire(annee)


def essayer_validations(annee, valides: dict) -> dict:
    """Ce que donnerait la validation de ces quantités de fin d'année dans `annee` ({article: quantité}, en plus de
    celles déjà validées) — SANS RIEN ÉCRIRE. C'est le calcul du bilan lui-même, relèvements compris : une quantité
    qui ferait passer l'article en négatif une année suivante est relevée de ce qui manque, comme à la validation.

    Rend {"valides": {article: quantité retenue}, "releves": {article: quantité relevée}, "lignes": {article:
    {"avant", "qty", "ecart", "valeur"}} pour les articles demandés (l'écart d'inventaire constaté et sa valeur au
    coût moyen), "inventaire": {"manquants", "trouves", "net", "articles"} (tous les écarts de l'année), "erpnext"
    (ce qui resterait d'écart avec ERPNext, `regles.comparer_quantites`), "stock_final"}."""
    annee = cint(annee)
    derniere = max(min(max(annees()), getdate().year), annee)
    depart = stock_initial(annee)[1]["depart"]
    if not depart:
        frappe.throw("Saisissez d'abord le stock initial.")
    mouvements = {a: _mouvements(a) for a in range(depart, derniere + 1)}
    mouvements[annee]["valides"] = {**mouvements[annee]["valides"], **{c: round(flt(q), 6) for c, q in (valides or {}).items()}}
    corr = correspondances()
    initial = R.absorber_ajouts(reglages(depart)["stock_initial"])[0]

    def fixee(code, a):
        for b in range(a - 1, depart - 1, -1):
            if code in mouvements[b]["valides"] or mouvements[b].get("cible") is not None:
                return b
        return None

    releves, vues = {}, {}
    for _tour in range(16):
        lignes, agi = initial, False
        for a in range(depart, derniere + 1):
            vues[a] = _valoriser(lignes, mouvements[a], corr)
            for l in vues[a]["lignes"]:
                b = fixee(l["item_code"], a) if l["qty_decouvert"] > 1e-6 else None
                if b is None:
                    continue
                m, c = mouvements[b], l["item_code"]
                q = m["valides"][c] if c in m["valides"] else max(flt((m.get("cible") or {}).get(c)), 0.0)
                m["valides"][c] = round(q + l["qty_decouvert"], 6)
                if b == annee:
                    releves[c] = m["valides"][c]
                agi = True
            if agi:
                break
            lignes = R.reporter(vues[a]["lignes"])
        if not agi:
            break
    v = vues[annee]
    par = {l["item_code"]: l for l in v["lignes"]}
    fin = min(getdate(bornes(annee)[1]), getdate())
    return {
        "valides": dict(mouvements[annee]["valides"]), "releves": releves,
        "lignes": {c: {"avant": x["avant"], "qty": x["qty"], "ecart": round(flt((par.get(c) or {}).get("qty_ecart")), 6),
                       "valeur": round(flt((par.get(c) or {}).get("valeur_ecart")), 3)}
                   for c, x in v["valides"].items() if c in (valides or {})},
        "inventaire": {"manquants": v["totaux"]["manquants"], "trouves": v["totaux"]["trouves"],
                       "net": round(v["totaux"]["trouves"] - v["totaux"]["manquants"], 3),
                       "articles": v["totaux"]["articles_manquants"] + v["totaux"]["articles_trouves"]},
        "erpnext": R.comparer_quantites(v["lignes"], quantites_erpnext(fin))["totaux"],
        "stock_final": v["totaux"]["valeur_finale"],
    }


def retirer_ecarts_valides(annee, articles=None) -> int:
    """Retire les validations de `articles` (toutes si None) : ces articles reprennent le calcul ordinaire."""
    liste = reglages(annee)["transformations"]
    garde = [c for c in liste if not (c.get("regle") == REGLE_ECART_VALIDE and (articles is None or c.get("article") in set(articles)))]
    if len(garde) != len(liste):
        enregistrer(annee, transformations=garde)
    return len(liste) - len(garde)


def choix_inventaires() -> dict:
    """Ce que le propriétaire a dit des inventaires qui ressemblent à une transformation : {pièce: "transformation" |
    "ecart"} (lignes « inventaire » des fiches, toutes années confondues)."""
    choix = {}
    for annee in sorted(frappe.get_all(DOCTYPE, pluck="name")):
        for c in reglages(annee)["transformations"]:
            if c.get("inventaire"):
                choix[c["inventaire"]] = c.get("choix")
    return choix


def decider_inventaire(annee, piece, choix) -> None:
    """Range (ou retire, `choix` vide) la décision sur un inventaire, dans la fiche de l'année."""
    for a in frappe.get_all(DOCTYPE, pluck="name"):
        liste = reglages(a)["transformations"]
        garde = [c for c in liste if c.get("inventaire") != piece]
        if len(garde) != len(liste):
            enregistrer(a, transformations=garde)
    if choix:
        enregistrer(annee, transformations=reglages(annee)["transformations"] + [{"inventaire": piece, "choix": choix}])


def regler_trouves(annee, expliques_seuls: bool) -> bool:
    """Compter les articles trouvés en plus à l'inventaire à leur coût (défaut), ou seulement ceux qui sont expliqués
    (venus d'un autre article, ou de valeur fixée) : le choix vaut pour toutes les années, il est rangé avec les
    déclarations (une ligne « regle » dans la fiche de l'année où il a été fait)."""
    return poser_regle(annee, REGLE_EXPLIQUES_SEULS, expliques_seuls)


def regler_ecarts(annee, compter: bool) -> bool:
    """Compter les écarts d'inventaire (défaut), ou non : seules restent alors les transformations — celles que les
    recettes prouvent, celles qu'il a confirmées et celles qui y ressemblent tant qu'il n'a pas dit « vrai écart ».
    Les quantités suivent toujours l'inventaire (`regles.valoriser`, `ecarts_comptes`). Vaut pour toutes les années."""
    return not poser_regle(annee, REGLE_SANS_ECARTS, not compter)


def poser_regle(annee, regle, active: bool) -> bool:
    """Pose ou retire une règle qui vaut pour toutes les années : une ligne « regle » dans la fiche de l'année où le
    choix a été fait. Les autres règles ne sont pas touchées."""
    for a in frappe.get_all(DOCTYPE, pluck="name"):
        liste = reglages(a)["transformations"]
        garde = [c for c in liste if c.get("regle") != regle]
        if len(garde) != len(liste):
            enregistrer(a, transformations=garde)
    if active:
        enregistrer(annee, transformations=reglages(annee)["transformations"] + [{"regle": regle}])
    return bool(active)


def declarer_correspondance(annee, de, qty_de, vers, qty_vers):
    """Range la correspondance dans la fiche de l'année ; elle remplace celle des mêmes deux articles, où qu'elle soit."""
    retirer_correspondance(de, vers)
    liste = reglages(annee)["transformations"]
    liste.append({"de": de, "qty_de": flt(qty_de, 6), "vers": vers, "qty_vers": flt(qty_vers, 6)})
    enregistrer(annee, transformations=liste)


def fixer_valeur(annee, article, valeur):
    """La valeur unitaire d'un article trouvé à l'inventaire sans aucun coût, dite par le propriétaire."""
    retirer_correspondance(None, article)
    liste = reglages(annee)["transformations"]
    liste.append({"vers": article, "valeur": flt(valeur, 6)})
    enregistrer(annee, transformations=liste)


def retirer_correspondance(de, vers) -> int:
    n = 0
    de = de or None
    for annee in frappe.get_all(DOCTYPE, pluck="name"):
        liste = reglages(annee)["transformations"]
        garde = [c for c in liste if c.get("regle") or c.get("inventaire") or (c.get("de") or None, c["vers"]) != (de, vers)]
        if len(garde) != len(liste):
            enregistrer(annee, transformations=garde)
            n += len(liste) - len(garde)
    return n


def enregistrer(annee, stock_initial=None, imports=None, transformations=None):
    annee = str(cint(annee))
    bornes(annee)
    doc = frappe.get_doc(DOCTYPE, annee) if frappe.db.exists(DOCTYPE, annee) else frappe.new_doc(DOCTYPE)
    doc.annee = annee
    if stock_initial is not None:
        doc.stock_initial = json.dumps(stock_initial, ensure_ascii=False)
    if imports is not None:
        doc.imports = json.dumps(imports, ensure_ascii=False)
    if transformations is not None:
        doc.transformations = json.dumps(transformations, ensure_ascii=False)
    doc.flags.ignore_permissions = True
    doc.save()
    return doc.name


# ───────────────────────────── Ventes et achats ─────────────────────────────

def _suspens() -> set:
    """Les paiements encore sur un compte d'attente ou d'impayés (voir `regles.en_suspens`)."""
    noms = set()
    cibles = R.COMPTES_ATTENTE + R.COMPTES_IMPAYE
    for c in frappe.get_all("Account", filters={"is_group": 0}, pluck="name"):
        if R.nom_compte(c) not in cibles:
            continue
        solde = flt(frappe.db.sql("select sum(debit - credit) from `tabGL Entry` where is_cancelled = 0 and account = %s", c)[0][0])
        if solde <= R.CENTIME:
            continue
        pieces = frappe.db.sql("""select name, posting_date as date, paid_amount as montant from `tabPayment Entry`
            where docstatus = 1 and payment_type = 'Receive' and paid_to = %s""", c, as_dict=True)
        noms |= R.en_suspens(pieces, solde)
    return noms


def _numero_sql(vente: bool, prefixe: str = "") -> str:
    """Le n° imprimé d'une facture de vente (`custom_numero_facture`) ; une facture d'achat garde son n° de pièce."""
    return f"{prefixe}custom_numero_facture" if vente else "''"


def numero_facture(numero, piece: str) -> str:
    """« Fac-2005 » : le numéro que porte la facture imprimée ; à défaut, le n° de pièce d'ERPNext."""
    numero = str(numero or "").strip()
    return f"Fac-{numero}" if numero else piece


def postes(facture) -> list:
    """Ce qui a réglé une facture d'achat, poste par poste : [{"id", "piece", "date", "compte", "libelle", "montant", "tva"}].

    Une écriture donne une ligne par compte (prêt, réalisation de la lettre de crédit, douane, avance du propriétaire…),
    un paiement une seule. C'est là que le propriétaire coche ce qui ne doit pas compter dans la valeur de la facture.
    """
    lignes = []
    regs = frappe.db.sql("""select voucher_type, voucher_no, sum(amount) as montant from `tabPayment Ledger Entry`
        where delinked = 0 and against_voucher_type = 'Purchase Invoice' and against_voucher_no = %s and voucher_no != %s
        group by voucher_type, voucher_no""", (facture, facture), as_dict=True)
    for r in regs:
        if r.voucher_type == "Journal Entry":
            for a in frappe.db.sql("""select a.name, a.account, a.debit, a.credit, a.party, a.reference_name, a.user_remark,
                    je.user_remark as note, je.posting_date from `tabJournal Entry Account` a
                    join `tabJournal Entry` je on je.name = a.parent where a.parent = %s order by a.idx""",
                    r.voucher_no, as_dict=True):
                if a.reference_name == facture:
                    continue  # la ligne qui solde la facture elle-même
                montant = flt(a.credit) - flt(a.debit)
                if abs(montant) <= R.CENTIME:
                    continue
                lignes.append({"id": a.name, "piece": r.voucher_no, "date": str(a.posting_date), "compte": a.account,
                               "libelle": ((a.user_remark or "").strip().splitlines() or [""])[0][:90] or R.nom_compte(a.account),
                               "montant": round(montant, 3), "tva": R.nom_compte(a.account).startswith("tva")})
        else:
            pe = frappe.db.get_value("Payment Entry", r.voucher_no, ["mode_of_payment", "paid_from", "reference_no", "posting_date"], as_dict=True) or {}
            if abs(flt(r.montant)) <= R.CENTIME:
                continue
            lignes.append({"id": r.voucher_no, "piece": r.voucher_no, "date": str(pe.get("posting_date") or ""),
                           "compte": pe.get("paid_from"), "montant": round(-flt(r.montant), 3), "tva": False,
                           "libelle": " ".join(x for x in (pe.get("mode_of_payment"), pe.get("reference_no")) if x)[:90]})
    return lignes


def choix_postes(noms) -> dict:
    """Les factures d'achat dont des postes peuvent être retirés : celles d'un import et celles où il a enregistré un choix.

    Rend {facture: {"postes" (chacun avec "exclu"), "exclus": {id}, "choisi": bool, "import": bool, "retire", "retire_tva"}}.
    Le choix est rangé dans les réglages de l'année de la facture (`regles.postes_exclus` dit ce qui compte).
    """
    infos = {}
    for paquet in _par_paquets(noms):
        for f in frappe.db.sql("""select p.name, year(p.posting_date) as annee, s.country, s.supplier_group
                from `tabPurchase Invoice` p join `tabSupplier` s on s.name = p.supplier where p.name in %s""",
                (tuple(paquet),), as_dict=True):
            infos[f.name] = f
    regl, resultat = {}, {}
    for nom, f in infos.items():
        if f.annee not in regl:
            regl[f.annee] = reglages(f.annee)["imports"]
        choix = (regl[f.annee].get(nom) or {}).get("exclus")
        est_import = _est_import(f.country, f.supplier_group)
        if choix is None and not est_import and not (regl[f.annee].get(nom) or {}).get("stock"):
            continue
        ps = postes(nom)
        ids = R.postes_exclus(ps, choix, est_import)
        for x in ps:
            x["exclu"] = x["id"] in ids
        total, tva = R.retrait(ps, ids)
        resultat[nom] = {"postes": ps, "exclus": ids, "choisi": choix is not None, "import": est_import,
                         "retire": total, "retire_tva": tva, "stock": (regl[f.annee].get(nom) or {}).get("stock") or {},
                         "formules": (regl[f.annee].get(nom) or {}).get("formules") or {}}
    return resultat


def _reglements(lignes: list, vente: bool, suspens: set) -> list:
    """Les lignes du grand livre des paiements (hors la facture elle-même) → règlements classés.

    `lignes` : [{"facture", "voucher_type", "voucher_no", "date", "montant"}]. Rend la même liste, dans l'ordre, sous la
    forme {"facture", "date", "piece", "type", "libelle", "montant", "colonne", "etat", "perte"} (+ "avoir" : True pour
    l'avoir d'une vente, compté en espèces).

    La date d'un chèque ou d'une traite encaissé est sa date BANCAIRE : à l'encaissement, le paiement est annulé puis
    recopié à la date du relevé (server script « Traitement des encaissement »). C'est ce qui permet de dire
    « encaissé en 2026 » pour une facture de 2025.
    """
    pe, je = {}, {}
    # Facture d'achat : les postes à ne pas compter (cochés par le propriétaire, ou payés par lui-même pour un import)
    # sortent à part, colonne « perso », pour être retirés de la valeur de la facture.
    choix = {} if vente else choix_postes({l["facture"] for l in lignes})
    exclus = set().union(*(c["exclus"] for c in choix.values())) if choix else set()
    compte = "paid_to" if vente else "paid_from"
    for paquet in _par_paquets(l["voucher_no"] for l in lignes if l["voucher_type"] == "Payment Entry"):
        for p in frappe.db.sql(f"""select pe.name, pe.mode_of_payment, pe.{compte} as compte, pe.reference_no, a.account_type
                from `tabPayment Entry` pe left join `tabAccount` a on a.name = pe.{compte}
                where pe.name in %s""", (tuple(paquet),), as_dict=True):
            pe[p.name] = p
    partie = "Customer" if vente else "Supplier"
    for paquet in _par_paquets(l["voucher_no"] for l in lignes if l["voucher_type"] == "Journal Entry"):
        for a in frappe.db.sql("""select je.name, je.voucher_type, je.cheque_no, je.user_remark, a.account, a.party_type,
                    a.debit, a.credit, a.reference_type, a.name as ligne
                from `tabJournal Entry` je join `tabJournal Entry Account` a on a.parent = je.name
                where je.name in %s order by a.idx""", (tuple(paquet),), as_dict=True):
            texte = (a.cheque_no or a.user_remark or "").strip()
            x = je.setdefault(a.name, {"libelle": texte.splitlines()[0][:80] if texte else "", "comptes": [], "nature": a.voucher_type,
                                       "texte": "%s %s" % (a.cheque_no or "", a.user_remark or ""), "caisse": 0.0, "traite": 0.0,
                                       "regle": 0.0, "perso": 0.0, "perso_tva": 0.0})
            if a.ligne in exclus:
                x["perso"] += flt(a.credit) - flt(a.debit)           # un poste à ne pas compter
                if R.nom_compte(a.account).startswith("tva"):
                    x["perso_tva"] += flt(a.credit) - flt(a.debit)
            elif R.est_caisse(a.account):
                x["caisse"] += flt(a.credit) - flt(a.debit)          # ce que l'écriture sort de la caisse
            elif R.source_du_compte(a.account, None, textes=(x["texte"],)) == "traite":
                x["traite"] += flt(a.credit) - flt(a.debit)          # traite émise (« Traite N° … » sur le compte de découvert)
            if a.reference_type == "Purchase Invoice":
                x["regle"] += flt(a.debit) - flt(a.credit)           # ce qu'elle règle de factures d'achat
            if a.party_type != partie and a.account not in x["comptes"]:
                x["comptes"].append(a.account)
    resultat = []
    for l in lignes:
        r = {"type": l["voucher_type"], "name": l["voucher_no"]}
        if l["voucher_type"] == "Payment Entry":
            p = pe.get(l["voucher_no"]) or {}
            r.update({"mode": p.get("mode_of_payment"), "compte": p.get("compte"), "type_compte": p.get("account_type")})
            libelle = " ".join(x for x in (p.get("mode_of_payment"), p.get("reference_no")) if x)[:80]
        elif l["voucher_type"] == "Journal Entry":
            x = je.get(l["voucher_no"]) or {}
            r.update({"comptes": x.get("comptes") or [], "nature": x.get("nature"), "texte": x.get("texte")})
            libelle = x.get("libelle") or "Écriture"
        else:
            libelle = "Avoir"
        c = R.classer_reglement(r, suspens, achat=not vente)
        montant = round(-flt(l["montant"]), 3)
        ligne = {"facture": l["facture"], "date": str(l["date"]), "piece": l["voucher_no"], "type": l["voucher_type"], "libelle": libelle}
        total = montant
        if l["voucher_type"] == "Payment Entry" and l["voucher_no"] in (choix.get(l["facture"]) or {}).get("exclus", ()):
            c = {**c, "colonne": "perso"}
        elif l["voucher_type"] == "Journal Entry" and l["facture"] in choix:
            x = je.get(l["voucher_no"]) or {}
            part = min(montant, R.part_especes(total, x.get("perso"), x.get("regle")))
            if part > R.CENTIME:
                tva = round(part * max(x["perso_tva"], 0.0) / x["perso"], 3)
                resultat.append({**ligne, "montant": part, **c, "colonne": "perso", "tva": tva})
                montant = round(montant - part, 3)
                if montant <= R.CENTIME:
                    continue
        if not vente and l["voucher_type"] == "Journal Entry" and c["colonne"] == "ecriture":
            # Une facture d'achat réglée par une écriture qui sort de la caisse : la part en espèces, comme la page
            # Caisse Espèces (au prorata quand l'écriture règle plusieurs factures). Pareil pour une traite émise.
            x = je.get(l["voucher_no"]) or {}
            for colonne, sorti in (("especes", x.get("caisse")), ("traite", x.get("traite"))):
                part = min(montant, R.part_especes(total, sorti, x.get("regle")))
                if part > R.CENTIME:
                    resultat.append({**ligne, "montant": part, **c, "colonne": colonne})
                    montant = round(montant - part, 3)
            if montant <= R.CENTIME:
                continue
        resultat.append({**ligne, "montant": montant, **c})
    return resultat


def factures(annee, vente: bool = True, tiers: str | None = None) -> list:
    """Les factures de l'année, leurs règlements classés, et leur situation au 31 décembre (`regles.situer`).

    Rend [{"name", "date", "tiers", "nom", "ttc", <colonnes>, "dette", "depuis", "du", "depuis_modes", "reglements"}].
    """
    debut, fin = bornes(annee)
    dt = "Sales Invoice" if vente else "Purchase Invoice"
    champ = "customer" if vente else "supplier"
    colonnes = R.COLONNES_VENTE if vente else R.COLONNES_ACHAT
    cond, args = "", [debut, fin]
    if tiers:
        cond, args = f" and {champ} = %s", [debut, fin, tiers]
    fs = frappe.db.sql(f"""select name, posting_date, {champ} as tiers, {champ}_name as nom, {_numero_sql(vente)} as numero,
            base_net_total as ht
        from `tab{dt}` where docstatus = 1 and posting_date between %s and %s{cond} order by posting_date, name""", args, as_dict=True)
    if not fs:
        return []
    par_nom = {f.name: f for f in fs}
    # La TVA de la facture : ses lignes de taxe sur un compte « TVA … » (le timbre et la retenue n'en sont pas).
    taxes, signe = ("Sales Taxes and Charges", "1") if vente else ("Purchase Taxes and Charges", "if(add_deduct_tax = 'Deduct', -1, 1)")
    tvas = {}
    for paquet in _par_paquets(par_nom):
        for t in frappe.db.sql(f"""select parent, sum(base_tax_amount_after_discount_amount * {signe}) as montant from `tab{taxes}`
                where parenttype = %s and account_head like %s and parent in %s group by parent""",
                (dt, "TVA%", tuple(paquet)), as_dict=True):
            tvas[t.parent] = flt(t.montant)

    lignes = []
    for paquet in _par_paquets(par_nom):
        lignes += frappe.db.sql("""select against_voucher_no as facture, voucher_type, voucher_no, min(posting_date) as date,
            sum(amount) as montant from `tabPayment Ledger Entry`
            where delinked = 0 and against_voucher_type = %s and against_voucher_no in %s
            group by against_voucher_no, voucher_type, voucher_no""", (dt, tuple(paquet)), as_dict=True)

    retenues = {}
    if not vente:
        for paquet in _par_paquets(par_nom):
            for t in frappe.db.sql("""select parent, sum(base_tax_amount) as montant from `tabPurchase Taxes and Charges`
                    where parenttype = 'Purchase Invoice' and add_deduct_tax = 'Deduct' and account_head like %s
                    and parent in %s group by parent""", ("%etenue%", tuple(paquet)), as_dict=True):
                retenues[t.parent] = flt(t.montant)

    for f in fs:
        f.update({"date": str(f.pop("posting_date")), "ttc": None, "reste": 0.0, "reglements": [], "numero": numero_facture(f.numero, f.name),
                  "ht": round(flt(f.ht), 3), "tva": round(tvas.get(f.name, 0.0), 3)})
    autres = []
    for l in lignes:
        f = par_nom[l.facture]
        f["reste"] += flt(l.montant)
        if l.voucher_no == l.facture and l.voucher_type == dt:
            f["ttc"] = flt(f["ttc"]) + flt(l.montant)
        else:
            autres.append(l)
    for r in _reglements(autres, vente, _suspens() if vente else set()):
        par_nom[r.pop("facture")]["reglements"].append(r)

    resultat = []
    for f in fs:
        if f["ttc"] is None:
            continue  # un avoir rattaché à une autre facture : il y figure comme règlement
        if retenues.get(f.name):
            # La retenue est déduite du net à payer de la facture d'achat : on la remet dans le TTC et dans sa colonne.
            f["ttc"] += retenues[f.name]
            f["reglements"].append({"date": f["date"], "piece": f.name, "type": "Retenue", "montant": round(retenues[f.name], 3),
                                    "libelle": "Retenue à la source (sur la facture)", "colonne": "retenue",
                                    "etat": "encaisse", "perte": False})
        # Les postes à ne pas compter sortent de la valeur de la facture : du hors taxe, sauf un poste de TVA.
        retires = [r for r in f["reglements"] if r["colonne"] == "perso"]
        f["perso"] = round(sum(r["montant"] for r in retires), 3)
        if retires:
            tva = min(sum(r.get("tva") or 0.0 for r in retires), f["perso"])
            f["reglements"] = [r for r in f["reglements"] if r["colonne"] != "perso"]
            f["ttc"] -= f["perso"]
            f["tva"] = round(f["tva"] - tva, 3)
            f["ht"] = round(f["ht"] - (f["perso"] - tva), 3)
        f["ttc"], f["reste"] = round(f["ttc"], 3), round(f["reste"], 3)
        if vente and f["reste"] > R.CENTIME:
            f["reglements"].append(R.sans_paiement(f["reste"], f["date"]))
        f["reglements"].sort(key=lambda r: (r["date"], r["piece"]))
        f.update(R.situer(f, fin, colonnes))
        resultat.append(dict(f))
    return resultat


def anterieurs(annee, vente: bool = True) -> list:
    """Ce qui a été encaissé (ou payé) PENDANT l'année sur des factures des années précédentes.

    Rend [{"name", "date" (de la facture), "tiers", "nom", <colonnes>, "total"}], une ligne par facture.
    """
    debut, fin = bornes(annee)
    dt = "Sales Invoice" if vente else "Purchase Invoice"
    champ = "customer" if vente else "supplier"
    colonnes = R.COLONNES_VENTE if vente else R.COLONNES_ACHAT
    lignes = frappe.db.sql(f"""select p.against_voucher_no as facture, p.voucher_type, p.voucher_no, min(p.posting_date) as date,
            sum(p.amount) as montant, f.posting_date as date_facture, f.{champ} as tiers, f.{champ}_name as nom,
            {_numero_sql(vente, "f.")} as numero
        from `tabPayment Ledger Entry` p join `tab{dt}` f on f.name = p.against_voucher_no
        where p.delinked = 0 and p.against_voucher_type = %s and f.docstatus = 1 and f.posting_date < %s
            and p.posting_date between %s and %s and p.voucher_no != p.against_voucher_no
        group by p.against_voucher_no, p.voucher_type, p.voucher_no""", (dt, debut, debut, fin), as_dict=True)
    infos = {l.facture: l for l in lignes}
    par_facture = {}
    for r in _reglements(lignes, vente, _suspens() if vente else set()):
        if r["etat"] == "encaisse" and r["colonne"] != "perso":
            par_facture.setdefault(r["facture"], []).append(r)
    resultat = []
    for nom, regs in par_facture.items():
        i = infos[nom]
        c = R.cumuler_encaissements(regs, colonnes)
        if abs(c["total"]) <= R.CENTIME:
            continue
        resultat.append({"name": nom, "numero": numero_facture(i.numero, nom), "date": str(i.date_facture), "tiers": i.tiers,
                         "nom": i.nom or i.tiers, **c})
    resultat.sort(key=lambda x: (x["date"], x["name"]))
    return resultat


def _grouper(lignes: list, cumul) -> list:
    groupes, noms = {}, {}
    for l in lignes:
        groupes.setdefault(l["tiers"], []).append(l)
        noms[l["tiers"]] = l["nom"] or l["tiers"]
    resultat = []
    for t, liste in groupes.items():
        c = cumul(liste)
        c.update({"tiers": t, "nom": noms[t]})
        resultat.append(c)
    return resultat


def par_tiers(annee, vente: bool = True) -> dict:
    """Tout l'onglet : factures de l'année (par tiers et une à une) et encaissements de l'année sur les années d'avant."""
    colonnes = R.COLONNES_VENTE if vente else R.COLONNES_ACHAT
    fs = factures(annee, vente)
    lignes = _grouper(fs, lambda liste: R.cumuler(liste, colonnes))
    lignes.sort(key=lambda x: -x["ttc"])
    totaux = R.cumuler(fs, colonnes)
    totaux["tiers"] = len(lignes)
    for f in fs:
        f.pop("reglements", None)
        f.pop("reste", None)
    if vente:
        # Facture par facture, dans l'ordre des numéros imprimés (Fac-1, Fac-2…), comme le facturier.
        fs.sort(key=lambda f: (cint(f["numero"][4:]) if f["numero"].startswith("Fac-") else 10 ** 9, f["date"], f["name"]))

    def somme(liste):
        t = {c: round(sum(l[c] for l in liste), 3) for c in colonnes + ("total",)}
        t["factures"] = len(liste)
        return t

    avant = anterieurs(annee, vente)
    avant_tiers = _grouper(avant, somme)
    avant_tiers.sort(key=lambda x: -x["total"])
    return {"colonnes": list(colonnes), "totaux": totaux, "lignes": lignes, "factures": fs,
            "avant": {"totaux": {**somme(avant), "tiers": len(avant_tiers)}, "lignes": avant_tiers, "factures": avant}}


# ───────────────────────────── Dépenses ─────────────────────────────

def _a_payer_regle(fin) -> dict:
    """Ce qui a été posé « à payer » sur le compte de découvert et réglé depuis, jusqu'à `fin` (`regles.solder_a_payer`).

    La part « pas payé » d'une dépense crédite ce compte ; l'écriture de règlement le débite et crédite la banque ou
    la caisse : c'est elle qui dit comment la dépense a fini par être payée.
    """
    comptes = [c for c in frappe.get_all("Account", filters={"is_group": 0}, pluck="name") if R.nom_compte(c).startswith(R.COMPTE_A_PAYER)]
    if not comptes:
        return {}
    nets = {}
    for r in frappe.db.sql("""select je.name, je.posting_date, sum(a.credit - a.debit) as net
            from `tabJournal Entry` je join `tabJournal Entry Account` a on a.parent = je.name
            where je.docstatus = 1 and a.account in %s and je.posting_date <= %s group by je.name""", (tuple(comptes), fin), as_dict=True):
        nets[r.name] = r
    regles = [n for n, r in nets.items() if flt(r.net) < -R.CENTIME]
    modes = {}
    for paquet in _par_paquets(regles):
        for a in frappe.db.sql("""select a.parent, a.account, a.credit, a.user_remark as note, je.cheque_no, je.user_remark,
                acc.account_type, acc.root_type
            from `tabJournal Entry Account` a join `tabJournal Entry` je on je.name = a.parent
            join `tabAccount` acc on acc.name = a.account
            where a.parent in %s and a.credit > 0 and a.account not in %s order by a.credit desc""",
                (tuple(paquet), tuple(comptes)), as_dict=True):
            if a.parent not in modes:          # la plus grosse ligne de crédit : ce qui a payé
                nom = R.nom_compte(a.account)
                modes[a.parent] = "retenue" if "retenue" in nom else R.source_du_compte(
                    a.account, a.account_type, a.root_type, textes=(a.note, "%s %s" % (a.cheque_no or "", a.user_remark or "")))
    poses = [{"piece": n, "date": str(r.posting_date), "montant": flt(r.net)} for n, r in nets.items() if flt(r.net) > R.CENTIME]
    payes = [{"piece": n, "date": str(nets[n].posting_date), "montant": -flt(nets[n].net), "mode": modes.get(n, "ecriture")} for n in regles]
    return R.solder_a_payer(poses, payes)


def _ecritures_de_charge(annee) -> list:
    """Les écritures de l'année qui touchent un compte de charge : [{"name", "date", "libelle", "charges", "sources", "tva"}].

    Règles du propriétaire : les comptes « Dépenses non déclarées », « TVA collectee » et « Timbre Fiscal » (la TVA et
    le timbre reversés à l'État) n'entrent pas dans les dépenses du bilan (`regles.COMPTES_HORS_DEPENSES`).
    """
    debut, fin = bornes(annee)
    rows = frappe.db.sql("""select je.name, je.posting_date, je.cheque_no, je.user_remark, a.account, a.debit, a.credit,
            a.user_remark as note, acc.account_type, acc.root_type
        from `tabJournal Entry` je join `tabJournal Entry Account` a on a.parent = je.name
        join `tabAccount` acc on acc.name = a.account
        where je.docstatus = 1 and je.posting_date between %s and %s order by je.posting_date, je.name, a.idx""",
        (debut, fin), as_dict=True)
    par_je = {}
    for r in rows:
        e = par_je.setdefault(r.name, {"name": r.name, "date": str(r.posting_date), "charges": {}, "sources": {}, "tva": 0.0,
                                       "libelle": ((r.cheque_no or r.user_remark or "").strip().splitlines() or [""])[0][:90]})
        if r.root_type == "Expense" and "retenue" in R.nom_compte(r.account):
            # « Retenue a la source achat » est rangé dans les charges du plan comptable, mais ce n'est pas une
            # dépense : créditée, c'est la part de la dépense payée par retenue (reversée ensuite à l'État) ; débitée
            # à la déclaration mensuelle, c'est ce reversement — déjà compté dans le TTC de la dépense d'origine.
            e["sources"]["retenue"] = e["sources"].get("retenue", 0.0) + flt(r.credit) - flt(r.debit)
        elif r.root_type == "Expense":
            if R.nom_compte(r.account) in R.COMPTES_HORS_DEPENSES:
                continue
            e["charges"][r.account] = e["charges"].get(r.account, 0.0) + flt(r.debit) - flt(r.credit)
        elif R.nom_compte(r.account).startswith("tva"):
            e["tva"] += flt(r.debit) - flt(r.credit)        # la TVA de la dépense : ni une charge, ni ce qui la paie
        else:
            s = "perso" if R.est_personnel(r.account) else R.source_du_compte(
                r.account, r.account_type, r.root_type, textes=(r.note, "%s %s" % (r.cheque_no or "", r.user_remark or "")))
            e["sources"][s] = e["sources"].get(s, 0.0) + flt(r.credit) - flt(r.debit)
    # Une part posée « à payer » puis réglée avant la fin de l'année n'est plus à payer : elle prend le mode de son
    # règlement. Réglée l'année suivante, elle reste « à payer » au 31 décembre.
    regle = _a_payer_regle(fin)
    for e in par_je.values():
        for r in regle.get(e["name"], []):
            m = min(r["montant"], e["sources"].get("a_payer", 0.0))
            if m > R.CENTIME and r["mode"] != "a_payer":
                e["sources"]["a_payer"] -= m
                e["sources"][r["mode"]] = e["sources"].get(r["mode"], 0.0) + m
    return [e for e in par_je.values() if any(abs(m) > R.CENTIME for m in e["charges"].values())]


def depenses(annee) -> dict:
    """Les dépenses passées par écriture : par compte de charge et écriture par écriture, selon ce qui les a payées.

    Chaque ligne porte son hors taxe (la charge), sa TVA (celle de l'écriture, au prorata) et son TTC ; les colonnes
    « qui a payé » répartissent le TTC : c'est l'argent réellement sorti de la caisse ou de la banque.
    Ce que le propriétaire a payé lui-même (compte en euros, Revolut) n'est pas compté : `totaux["perso"]` dit combien.
    """
    comptes, ecritures, retire, lignes_retirees = {}, [], 0.0, 0
    montants = ("ht", "tva", "ttc")
    for e in _ecritures_de_charge(annee):
        tvas = R.tva_de_la_charge(e["charges"], e["tva"])
        ttc = {c: m + tvas[c] for c, m in e["charges"].items()}
        for c, parts in R.repartir_depense(ttc, e["sources"]).items():
            montant, tva = e["charges"][c], tvas[c]
            if abs(montant) <= R.CENTIME:
                continue
            if montant < 0:
                parts = {"ecriture": round(ttc[c], 3)}
            else:
                montant, tva, parts, perso = R.retirer_personnel(montant, tva, parts)
                retire += perso
                if perso and montant + tva <= R.CENTIME:
                    lignes_retirees += 1
                    continue                                  # payée en entier par le propriétaire : pas une dépense
            x = comptes.setdefault(c, {"compte": c, "ecritures": 0, **{k: 0.0 for k in montants + R.SOURCES_DEPENSE}})
            x["ecritures"] += 1
            x["ht"] += montant
            x["tva"] += tva
            x["ttc"] += montant + tva
            for s, m in parts.items():
                x[s] += m
            ecritures.append({"date": e["date"], "piece": e["name"], "libelle": e["libelle"], "compte": c,
                              "ht": round(montant, 3), "tva": round(tva, 3), "ttc": round(montant + tva, 3),
                              **{s: round(parts.get(s, 0.0), 3) for s in R.SOURCES_DEPENSE}})
    lignes = sorted(comptes.values(), key=lambda x: -x["ht"])
    totaux = {"ecritures": 0, **{k: 0.0 for k in montants + R.SOURCES_DEPENSE}}
    for x in lignes:
        for k in totaux:
            totaux[k] += x[k]
        for k in montants + R.SOURCES_DEPENSE:
            x[k] = round(x[k], 3)
    totaux = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in totaux.items()}
    totaux.update({"perso": round(retire, 3), "perso_lignes": lignes_retirees})
    return {"sources": list(R.SOURCES_DEPENSE), "lignes": lignes, "totaux": totaux, "ecritures": ecritures}


MODES_SORTIE = ("especes", "cheque", "virement", "traite", "carte")


def evolution(annee) -> dict:
    """L'argent sorti pendant l'année, jour par jour : paiements des factures d'achat et dépenses par écriture.

    Rend {"modes", "lignes": [{"date", "type" (« achat » | « depense »), "mode", "montant"}]}, une ligne par jour, type
    et mode. Achats : tout paiement DATÉ de l'année sur une facture d'achat, quelle que soit l'année de la facture
    (les postes à ne pas compter n'y sont pas). Dépenses : à la date de l'écriture, lignes d'annulation comprises
    quand elles portent un mode. C'est la courbe de la page Caisse Espèces, pour chaque façon de payer.
    """
    debut, fin = bornes(annee)
    cumul = {}

    def ajouter(date, type_, mode, montant):
        if mode in MODES_SORTIE and abs(montant) > R.CENTIME:
            cle = (str(date)[:10], type_, mode)
            cumul[cle] = cumul.get(cle, 0.0) + montant

    lignes = frappe.db.sql("""select p.against_voucher_no as facture, p.voucher_type, p.voucher_no, min(p.posting_date) as date,
            sum(p.amount) as montant
        from `tabPayment Ledger Entry` p join `tabPurchase Invoice` f on f.name = p.against_voucher_no
        where p.delinked = 0 and p.against_voucher_type = 'Purchase Invoice' and f.docstatus = 1
            and p.posting_date between %s and %s and p.voucher_no != p.against_voucher_no
        group by p.against_voucher_no, p.voucher_type, p.voucher_no""", (debut, fin), as_dict=True)
    for r in _reglements(lignes, False, set()):
        if r["etat"] == "encaisse":
            ajouter(r["date"], "achat", r["colonne"], r["montant"])
    for e in depenses(annee)["ecritures"]:
        for mode in MODES_SORTIE:
            ajouter(e["date"], "depense", mode, e.get(mode) or 0.0)
    return {"modes": list(MODES_SORTIE),
            "lignes": [{"date": d, "type": t, "mode": m, "montant": round(v, 3)} for (d, t, m), v in sorted(cumul.items())]}


# ───────────────────────────── Stock d'après les factures ─────────────────────────────

def _est_import(pays, groupe) -> bool:
    return (R.sans_accent(pays) not in PAYS_LOCAUX) or (groupe == GROUPE_IMPORT)


def imports(annee) -> list:
    """Les factures d'achat de l'année dont la valeur est ajustée : les imports, et celles où il a coché des postes.

    La valeur des articles = le hors taxe moins les postes à ne pas compter ; toutes les lignes de la facture prennent
    le même coefficient (200 000 HT, 50 000 retirés → prix × 0,75). Si la valeur du comptable est saisie pour le stock
    (`regles.LIGNES_STOCK_IMPORT` : valeur en douane, transports, transitaire, droits de douane, frais locaux), c'est
    elle qui vaut pour le stock ; les achats, eux, ne bougent pas.
    """
    debut, fin = bornes(annee)
    fs = frappe.db.sql("""select p.name, p.posting_date, p.supplier, p.supplier_name, p.base_net_total, p.base_grand_total,
            p.base_total_taxes_and_charges,
            (select count(*) from `tabPurchase Invoice Item` i where i.parent = p.name) as lignes
        from `tabPurchase Invoice` p
        where p.docstatus = 1 and p.is_return = 0 and p.posting_date between %s and %s order by p.posting_date, p.name""",
        (debut, fin), as_dict=True)
    choix = choix_postes([f.name for f in fs])
    resultat = []
    for f in fs:
        c = choix.get(f.name)
        if not c:
            continue
        ht = flt(f.base_net_total)
        retire = c["retire"] - c["retire_tva"]
        valeur = max(ht - retire, 0.0)
        comptable = R.valeur_stock_import(c["stock"])
        if comptable is not None:
            valeur, retire = comptable, ht - comptable      # la règle du comptable l'emporte, pour le stock seulement
        resultat.append({"facture": f.name, "date": str(f.posting_date), "fournisseur": f.supplier_name or f.supplier,
                         "ht": round(ht, 3), "tva": round(flt(f.base_total_taxes_and_charges), 3),
                         "ttc": round(flt(f.base_grand_total), 3), "articles": cint(f.lignes), "lignes": c["postes"],
                         "perso": c["retire"], "choisi": c["choisi"], "import": c["import"],
                         "stock": c["stock"], "formules": c["formules"], "comptable": comptable, "propose": R.proposer_stock_import(c["postes"]),
                         "coefficient": round(R.coefficient_import(ht, valeur) if abs(retire) > R.CENTIME else 1.0, 6),
                         "valeur": round(valeur if abs(retire) > R.CENTIME else ht, 3)})
    return resultat


def entrees(annee, coefficients: dict | None = None) -> dict:
    """Les lignes d'articles de stock des factures d'achat de l'année (montant HT, ajusté pour un import)."""
    debut, fin = bornes(annee)
    coefficients = coefficients or {}
    rows = frappe.db.sql("""select i.parent, p.posting_date, p.supplier_name, i.item_code, i.qty, i.stock_qty, i.base_net_amount,
            it.is_stock_item
        from `tabPurchase Invoice Item` i join `tabPurchase Invoice` p on p.name = i.parent
        left join `tabItem` it on it.name = i.item_code
        where p.docstatus = 1 and p.posting_date between %s and %s order by p.posting_date, p.name, i.idx""",
        (debut, fin), as_dict=True)
    lignes, hors_stock = [], 0
    for r in rows:
        if not cint(r.is_stock_item):
            hors_stock += 1
            continue
        k = coefficients.get(r.parent, 1.0)
        lignes.append({"item_code": r.item_code, "qty": flt(r.stock_qty) or flt(r.qty), "montant": flt(r.base_net_amount) * k,
                       "piece": r.parent, "date": str(r.posting_date), "tiers": r.supplier_name, "coefficient": k})
    return {"lignes": lignes, "hors_stock": hors_stock}


def achats_avances(annee) -> dict:
    """Ce qui est acheté par une facture SAISIE au plus tard à la fin de `annee` mais DATÉE après (le fournisseur a
    daté sa facture de l'année suivante, la marchandise est déjà là). Par article : {"qty", "prix", "date", "piece",
    "tiers"}. La facture reste dans son année ; un article vendu avant elle finit `annee` en négatif d'autant, sans
    ajout au stock initial (choix du propriétaire, 30/12/2026 ; `regles.valoriser`, `avances`)."""
    fin = bornes(annee)[1]
    res = {}
    for r in frappe.db.sql("""select i.parent, p.posting_date, p.supplier_name, i.item_code, i.qty, i.stock_qty, i.base_net_amount
        from `tabPurchase Invoice Item` i join `tabPurchase Invoice` p on p.name = i.parent
        join `tabItem` it on it.name = i.item_code and it.is_stock_item = 1
        where p.docstatus = 1 and p.posting_date > %s and date(p.creation) <= %s order by p.posting_date, p.name, i.idx""",
            (fin, fin), as_dict=True):
        x = res.setdefault(r.item_code, {"qty": 0.0, "montant": 0.0, "date": str(r.posting_date), "piece": r.parent,
                                         "tiers": r.supplier_name})
        x["qty"] += flt(r.stock_qty) or flt(r.qty)
        x["montant"] += flt(r.base_net_amount)
    for x in res.values():
        x["prix"] = round(x["montant"] / x["qty"], 6) if x["qty"] > 1e-9 else 0.0
    return res


SOURCES_COMPOSITION = ("facture", "livraison", "commande", "commande_entete", "composition_actuelle")


def sorties(annee) -> dict:
    """Les lignes d'articles des factures de vente de l'année ; un ensemble sort par ses composants.

    La composition d'un ensemble est prise, dans l'ordre : sur la facture, sur le bon de livraison de la ligne, sur la
    ligne de commande, sur la commande citée par la facture, sinon dans la composition actuelle de l'ensemble.
    """
    debut, fin = bornes(annee)
    rows = frappe.db.sql("""select i.name, i.parent, s.posting_date, s.customer_name, s.custom_numero_facture, i.item_code, i.qty,
            i.stock_qty, i.dn_detail, i.so_detail, i.sales_order, it.is_stock_item
        from `tabSales Invoice Item` i join `tabSales Invoice` s on s.name = i.parent
        left join `tabItem` it on it.name = i.item_code
        where s.docstatus = 1 and s.posting_date between %s and %s order by s.posting_date, s.name, i.idx""",
        (debut, fin), as_dict=True)
    ensembles = {b.new_item_code: b.name for b in frappe.get_all("Product Bundle", fields=["name", "new_item_code"])}
    lignes_ens = [r for r in rows if r.item_code in ensembles]

    def emballes(type_parent, champ, valeurs):
        d = {}
        for paquet in _par_paquets(valeurs):
            for p in frappe.db.sql(f"""select {champ} as cle, parent_item, item_code, sum(qty) as qty from `tabPacked Item`
                    where parenttype = %s and {champ} in %s group by {champ}, parent_item, item_code""",
                    (type_parent, tuple(paquet)), as_dict=True):
                d.setdefault(p.cle, []).append(p)
        return d

    def quantites(table, noms):
        d = {}
        for paquet in _par_paquets(noms):
            d.update(dict(frappe.db.sql(f"select name, qty from `tab{table}` where name in %s", (tuple(paquet),))))
        return d

    sur_facture = emballes("Sales Invoice", "parent_detail_docname", [r.name for r in lignes_ens])
    sur_bl = emballes("Delivery Note", "parent_detail_docname", [r.dn_detail for r in lignes_ens])
    qty_bl = quantites("Delivery Note Item", sur_bl)
    sur_cmd = emballes("Sales Order", "parent_detail_docname", [r.so_detail for r in lignes_ens])
    qty_cmd = quantites("Sales Order Item", sur_cmd)
    entete = emballes("Sales Order", "parent", [r.sales_order for r in lignes_ens])
    qty_entete = {}
    for paquet in _par_paquets(r.sales_order for r in lignes_ens):
        for q in frappe.db.sql("""select parent, item_code, sum(qty) as qty from `tabSales Order Item` where parent in %s
                group by parent, item_code""", (tuple(paquet),), as_dict=True):
            qty_entete[(q.parent, q.item_code)] = flt(q.qty)
    actuelle = {}
    for c in frappe.db.sql("select parent, item_code, qty from `tabProduct Bundle Item` order by parent, idx", as_dict=True):
        actuelle.setdefault(c.parent, []).append({"item_code": c.item_code, "qty": flt(c.qty)})
    de_stock = set(frappe.get_all("Item", filters={"is_stock_item": 1}, pluck="name"))

    lignes = []
    info = {"lignes_stock": 0, "lignes_ensemble": 0, "hors_stock": 0, "composants_hors_stock": 0,
            "par_source": {s: 0 for s in SOURCES_COMPOSITION}, "sans_composition": []}
    for r in rows:
        base = {"piece": r.parent, "numero": numero_facture(r.custom_numero_facture, r.parent), "date": str(r.posting_date),
                "tiers": r.customer_name}
        if r.item_code not in ensembles:
            if not cint(r.is_stock_item):
                info["hors_stock"] += 1
                continue
            info["lignes_stock"] += 1
            lignes.append({"item_code": r.item_code, "qty": flt(r.stock_qty) or flt(r.qty), "ensemble": None, **base})
            continue
        info["lignes_ensemble"] += 1
        qty = flt(r.qty)
        source, compo, pour = None, [], 1.0
        if sur_facture.get(r.name):
            source, compo, pour = "facture", sur_facture[r.name], qty
        elif r.dn_detail and sur_bl.get(r.dn_detail) and flt(qty_bl.get(r.dn_detail)):
            source, compo, pour = "livraison", sur_bl[r.dn_detail], flt(qty_bl[r.dn_detail])
        elif r.so_detail and sur_cmd.get(r.so_detail) and flt(qty_cmd.get(r.so_detail)):
            source, compo, pour = "commande", sur_cmd[r.so_detail], flt(qty_cmd[r.so_detail])
        else:
            de_la_cmd = [p for p in entete.get(r.sales_order, []) if p.parent_item == r.item_code] if r.sales_order else []
            if de_la_cmd and qty_entete.get((r.sales_order, r.item_code)):
                source, compo, pour = "commande_entete", de_la_cmd, qty_entete[(r.sales_order, r.item_code)]
            elif actuelle.get(ensembles[r.item_code]):
                source, compo, pour = "composition_actuelle", actuelle[ensembles[r.item_code]], 1.0
        if not source:
            info["sans_composition"].append({"piece": r.parent, "item_code": r.item_code, "qty": qty})
            continue
        info["par_source"][source] += 1
        for c in R.composants(qty, compo, pour):
            if c["item_code"] not in de_stock:
                info["composants_hors_stock"] += 1
                continue
            lignes.append({"item_code": c["item_code"], "qty": c["qty"], "ensemble": r.item_code, "source": source, **base})
    return {"lignes": lignes, "info": info}


def transformations(annee) -> list:
    """Ce qui a changé d'article dans le stock sans achat ni vente, d'après ERPNext : chaque « Reconditionnement »
    (écriture de stock qui n'est pas un transfert) est une transformation — ce qui sort, ce qui entre. Une sortie
    seule (mise au rebut) est une perte. Un transfert entre dépôts ne change rien : le stock du bilan est celui de
    TOUS les dépôts ensemble."""
    debut, fin = bornes(annee)
    de_stock = set(frappe.get_all("Item", filters={"is_stock_item": 1}, pluck="name"))
    par_piece = {}
    for r in frappe.db.sql("""select se.name, se.posting_date, se.stock_entry_type, d.item_code, d.s_warehouse, d.t_warehouse,
            d.transfer_qty, d.basic_amount
        from `tabStock Entry Detail` d join `tabStock Entry` se on se.name = d.parent
        where se.docstatus = 1 and se.purpose <> 'Material Transfer' and se.posting_date between %s and %s
        order by se.posting_date, se.name, d.idx""", (debut, fin), as_dict=True):
        if r.item_code not in de_stock or bool(r.s_warehouse) == bool(r.t_warehouse):
            continue
        t = par_piece.setdefault(r.name, {"piece": r.name, "date": str(r.posting_date), "type": r.stock_entry_type, "lignes": []})
        sens = 1.0 if r.t_warehouse else -1.0
        t["lignes"].append({"item_code": r.item_code, "qty": sens * flt(r.transfer_qty),
                            "poids": flt(r.basic_amount) if sens > 0 else 0.0})
    return list(par_piece.values())


def inventaires(annee) -> list:
    """Les inventaires de l'année, pièce par pièce : l'écart de chaque article (compté − système), tous dépôts réunis."""
    debut, fin = bornes(annee)
    de_stock = set(frappe.get_all("Item", filters={"is_stock_item": 1}, pluck="name"))
    par_piece = {}
    for r in frappe.db.sql("""select i.parent, r.posting_date, i.item_code, sum(cast(i.quantity_difference as decimal(18,6))) as qty,
            sum(i.amount_difference) as montant
        from `tabStock Reconciliation Item` i join `tabStock Reconciliation` r on r.name = i.parent
        where r.docstatus = 1 and r.purpose = 'Stock Reconciliation' and r.posting_date between %s and %s
        group by i.parent, r.posting_date, i.item_code order by r.posting_date, i.parent, i.item_code""", (debut, fin), as_dict=True):
        if r.item_code not in de_stock or abs(flt(r.qty)) <= 1e-6:
            continue
        par_piece.setdefault(r.parent, {"piece": r.parent, "date": str(r.posting_date), "lignes": []})["lignes"].append(
            {"item_code": r.item_code, "qty": flt(r.qty), "montant": flt(r.montant)})
    return list(par_piece.values())


def recettes() -> dict:
    """Les recettes des reconditionnements d'ERPNext, toutes années confondues (`regles.recettes`) : une recette vue en
    2026 vaut pour un inventaire de 2025. Gardé le temps de la requête."""
    if getattr(frappe.local, "brs_bilan_recettes", None) is None:
        ans = sorted({getdate(d).year for d in frappe.get_all("Stock Entry", filters={"docstatus": 1}, pluck="posting_date")})
        frappe.local.brs_bilan_recettes = R.recettes([t for a in ans for t in transformations(a)])
    return frappe.local.brs_bilan_recettes


def est_defectueux(depot) -> bool:
    return "defectueux" in R.sans_accent(depot or "").lower()


def ecarts_inventaire(annee) -> list:
    """L'écart d'inventaire net de l'année par article, tous dépôts confondus (compté − système), d'après les
    corrections d'inventaire d'ERPNext. `valeur` : ce qu'ERPNext a donné à l'unité trouvée en plus. `defectueux` :
    la part de l'écart qui vient du dépôt des articles défectueux (une mise au rebut est un écart négatif là-bas).
    `date` : la fin de l'année — tous les écarts d'un article sont réunis et constatés ce jour-là (choix du
    propriétaire, 30/12/2026)."""
    debut, fin = bornes(annee)
    de_stock = set(frappe.get_all("Item", filters={"is_stock_item": 1}, pluck="name"))
    net = {}
    for r in frappe.db.sql("""select i.item_code, i.warehouse, sum(cast(i.quantity_difference as decimal(18,6))) as qty,
            sum(i.amount_difference) as montant
        from `tabStock Reconciliation Item` i join `tabStock Reconciliation` r on r.name = i.parent
        where r.docstatus = 1 and r.purpose = 'Stock Reconciliation' and r.posting_date between %s and %s
        group by i.item_code, i.warehouse""", (debut, fin), as_dict=True):
        if r.item_code not in de_stock:
            continue
        x = net.setdefault(r.item_code, {"item_code": r.item_code, "qty": 0.0, "montant": 0.0, "defectueux": 0.0})
        x["qty"] += flt(r.qty)
        x["montant"] += flt(r.montant)
        if est_defectueux(r.warehouse):
            x["defectueux"] += flt(r.qty)
    res = []
    for code in sorted(net):
        x = net[code]
        if abs(x["qty"]) <= 1e-6 and abs(x["defectueux"]) <= 1e-6:
            continue
        valeur = x["montant"] / x["qty"] if x["qty"] > 1e-6 and x["montant"] > 1e-9 else 0.0
        if x["qty"] > 1e-6 and valeur <= 1e-9:
            valeur = valeur_erpnext(code, debut)
        res.append({"item_code": code, "qty": round(x["qty"], 6), "valeur": round(valeur, 6), "defectueux": round(x["defectueux"], 6),
                    "date": str(fin)})
    return res


def stock_defectueux(annee) -> dict:
    """Ce qui est au dépôt des articles défectueux à la fin de l'année, d'après ERPNext : {article: quantité}."""
    fin = bornes(annee)[1]
    depots = [d for d in frappe.get_all("Warehouse", pluck="name") if est_defectueux(d)]
    if not depots:
        return {}
    res = {}
    for r in frappe.db.sql("""select s.item_code, s.qty_after_transaction as qty from `tabStock Ledger Entry` s
        where s.warehouse in %(d)s and s.is_cancelled = 0 and s.posting_date <= %(fin)s and not exists (
            select 1 from `tabStock Ledger Entry` t where t.item_code = s.item_code and t.warehouse = s.warehouse
              and t.is_cancelled = 0 and t.posting_date <= %(fin)s
              and (t.posting_datetime > s.posting_datetime or (t.posting_datetime = s.posting_datetime and t.creation > s.creation)))""",
            {"d": tuple(depots), "fin": fin}, as_dict=True):
        if abs(flt(r.qty)) > 1e-6:
            res[r.item_code] = res.get(r.item_code, 0.0) + flt(r.qty)
    return res


def _mouvements(annee, mode: str | None = None) -> dict:
    """Les factures d'import, les entrées, les sorties, les transformations et les écarts d'inventaire d'une année.
    `mode` : pour calculer avec un autre choix d'écarts que celui de la fiche (`mode_ecarts`)."""
    mode = mode or mode_ecarts(annee)
    imp = imports(annee)
    groupes = dict(frappe.db.sql("select name, item_group from `tabItem`"))
    debut = bornes(annee)[0]
    # Avant les reconditionnements, une transformation se saisissait par un inventaire : on la retire des écarts.
    inv = R.transformations_d_inventaire(inventaires(annee), recettes(), groupes, choix_inventaires(),
                                         presque=correspondances()["sans_ecarts"])
    ecarts = R.retirer_des_ecarts(ecarts_inventaire(annee), inv["retire"])
    if mode != "inventaires":
        ecarts = []                 # aucun écart, ou un seul, calculé en fin d'année (`_valoriser`)
    for e in ecarts:
        e["date"] = str(bornes(annee)[1])
        if e["qty"] > 1e-6 and flt(e.get("valeur")) <= 1e-9:
            e["valeur"] = round(valeur_erpnext(e["item_code"], debut), 6)
    plus = {"mode_ecarts": mode, "annee": cint(annee), "valides": ecarts_valides(annee)}
    if mode == "erpnext":
        plus["cible"] = quantites_erpnext(min(getdate(bornes(annee)[1]), getdate()))
    return {**plus, "imports": imp, "entrees": entrees(annee, {i["facture"]: i["coefficient"] for i in imp}), "sorties": sorties(annee),
            "transformations": transformations(annee) + inv["pieces"], "ecarts": ecarts, "inventaires": inv,
            "prix": prix_de_vente(annee), "groupes": groupes, "avances": achats_avances(annee)}


TVA_TARIF = 1.19        # les listes de prix sont TTC ; les factures donnent le prix HT directement


def prix_de_vente(annee) -> dict:
    """Le prix de vente HT d'une unité de stock, par article : la moyenne facturée dans l'année ; sinon la moyenne
    de toutes ses ventes facturées ; sinon le plus bas tarif de vente de sa fiche, ramené hors taxe."""
    debut, fin = bornes(annee)
    moyenne = """select i.item_code, sum(i.base_net_amount) / nullif(sum(i.stock_qty), 0)
        from `tabSales Invoice Item` i join `tabSales Invoice` s on s.name = i.parent
        where s.docstatus = 1 and s.is_return = 0 and i.stock_qty > 0 and i.base_net_amount > 0 and {periode}
        group by i.item_code"""
    prix = {}
    for code, p in frappe.db.sql("""select item_code, min(price_list_rate) from `tabItem Price`
            where selling = 1 and price_list_rate > 0 group by item_code"""):
        prix[code] = flt(p) / TVA_TARIF
    for sql, args in ((moyenne.format(periode="1 = 1"), ()),
                      (moyenne.format(periode="s.posting_date between %s and %s"), (debut, fin))):
        for code, p in frappe.db.sql(sql, args):
            if flt(p) > 0:
                prix[code] = flt(p)
    return prix


def _valoriser(lignes, m: dict, corr: dict, suivre: str | None = None) -> dict:
    """`regles.valoriser` sur les mouvements d'une année. Un article trouvé en plus sans aucun coût prend une valeur
    estimée d'après son prix de vente (`regles.estimer_valeurs`) plutôt que celle d'ERPNext, souvent sans rapport
    avec ce prix : d'où un second passage, une fois les coûts des autres articles connus."""
    def passer(ecarts):
        return R.valoriser(lignes, m["entrees"]["lignes"], m["sorties"]["lignes"], m["transformations"], ecarts,
                           corr["liste"], corr["valeurs"], gains=not corr.get("expliques_seuls"),
                           ecarts_comptes=not corr.get("sans_ecarts"), suivre=suivre, avances=m.get("avances"))

    ecarts, valides, retenus = m["ecarts"], m.get("valides") or {}, {}
    if m.get("cible") is not None or valides:
        debut, fin = bornes(m["annee"])
        if m.get("cible") is not None:
            # Un seul écart, en fin d'année : ce qui sépare le stock du bilan (calculé sans écart) de celui d'ERPNext.
            # Une quantité validée par le propriétaire passe avant celle d'ERPNext.
            base, sans = [], passer([])["lignes"]
            plus = (R.ecarts_vers_cible([l for l in sans if l["item_code"] not in valides],
                                        {c: q for c, q in m["cible"].items() if c not in valides}, fin)
                    + R.ecarts_vers_cible(sans, valides, fin, seulement=valides))
        else:
            # Les articles dont il a validé la quantité de fin d'année : leur écart est celui qui y mène, à la place
            # de celui des inventaires d'ERPNext ; les autres articles ne changent pas.
            base = [e for e in ecarts if e["item_code"] not in valides]
            sans = passer(base)["lignes"]
            plus = R.ecarts_vers_cible(sans, valides, fin, seulement=valides)
        avant = {l["item_code"]: l["qty_finale"] for l in sans}
        retenus = {c: {"qty": q, "avant": round(flt(avant.get(c)), 6), "ecart": round(q - flt(avant.get(c)), 6)} for c, q in valides.items()}
        connues = getattr(frappe.local, "brs_bilan_valeurs", None)
        if connues is None:
            connues = frappe.local.brs_bilan_valeurs = {}
        for e in plus:
            if e["sans_cout"]:
                if (e["item_code"], debut) not in connues:
                    connues[(e["item_code"], debut)] = round(valeur_erpnext(e["item_code"], debut), 6)
                e["valeur"] = connues[(e["item_code"], debut)]
        ecarts = base + plus
    v = passer(ecarts)
    est = R.estimer_valeurs([x["item_code"] for x in v["sans_cout"]], v["lignes"], m.get("prix") or {}, m.get("groupes") or {})
    if est:
        erpnext = {e["item_code"]: e["valeur"] for e in ecarts}
        v = passer([dict(e, valeur=est[e["item_code"]]["valeur"]) if e["item_code"] in est else e for e in ecarts])
        for x in v["sans_cout"]:
            if x["item_code"] in est:
                x["estimation"] = dict(est[x["item_code"]], erpnext=erpnext.get(x["item_code"], 0.0))
    v["valides"] = retenus
    return v


def resultat(annee) -> dict:
    """Bénéfice ou perte de l'année d'après le bilan : ventes HT − achats HT − dépenses HT + variation de stock.

    `stock["connu"]` : faux tant que le stock initial n'est ni saisi ni repris d'une année saisie — la variation ne
    vaut alors rien, seul le résultat avant stock se lit.
    """
    v = par_tiers(annee, vente=True)["totaux"]
    a = par_tiers(annee, vente=False)["totaux"]
    d = depenses(annee)["totaux"]
    s = stock(annee)
    t = s["totaux"]
    return {"ventes_ht": v["ht"], "achats_ht": a["ht"], "depenses_ht": d["ht"],
            **R.resultat(v["ht"], a["ht"], d["ht"], t["valeur_initiale"], t["valeur_finale"], t.get("ecarts_hors_resultat") or 0.0),
            "stock": {"initial": t["valeur_initiale"], "final": t["valeur_finale"], "connu": s["initial"]["type"] != "aucun",
                      "origine": s["initial"]["type"], "sans_valeur": t["sans_valeur"], "negatifs": t["negatifs"]},
            "retire": {"postes": a.get("perso") or 0.0, "depenses": d.get("perso") or 0.0}}


def stock_initial(annee) -> tuple:
    """Le stock initial d'une année et d'où il vient.

    Saisi pour l'année → celui-là. Sinon, on part de la dernière année antérieure dont le stock initial est saisi et
    on enchaîne : le stock final calculé d'une année est le stock initial de la suivante (`regles.reporter`).
    Rend (lignes, {"type": "saisi" | "report" | "aucun", "depart": année de départ}). Les lignes ajoutées pour combler
    les négatifs sont absorbées par les lignes saisies (`regles.absorber_ajouts`) : le total reste celui de l'inventaire.
    """
    annee = cint(annee)
    saisi = reglages(annee)["stock_initial"]
    if saisi:
        return R.absorber_ajouts(saisi)[0], {"type": "saisi", "depart": annee}
    avant = sorted((cint(n) for n in frappe.get_all(DOCTYPE, pluck="name") if cint(n) < annee), reverse=True)
    depart = next((a for a in avant if reglages(a)["stock_initial"]), None)
    if not depart:
        return [], {"type": "aucun", "depart": None}
    lignes = R.absorber_ajouts(reglages(depart)["stock_initial"])[0]
    corr = correspondances()
    for a in range(depart, annee):
        lignes = R.reporter(_valoriser(lignes, _mouvements(a), corr)["lignes"])
    return lignes, {"type": "report", "depart": depart}


def valeur_erpnext(code, avant) -> float:
    """La valeur unitaire qu'ERPNext donne à l'article : sa dernière valorisation avant `avant`, sinon la première
    après, sinon la valorisation ou le dernier prix d'achat de sa fiche. 0 si ERPNext n'en connaît aucune."""
    for sql in ("""select valuation_rate from `tabStock Ledger Entry` where item_code = %s and is_cancelled = 0
                and valuation_rate > 0 and posting_date < %s order by posting_date desc, posting_time desc, creation desc limit 1""",
                """select valuation_rate from `tabStock Ledger Entry` where item_code = %s and is_cancelled = 0
                and valuation_rate > 0 and posting_date >= %s order by posting_date, posting_time, creation limit 1"""):
        r = frappe.db.sql(sql, (code, avant))
        if r and flt(r[0][0]) > 0:
            return flt(r[0][0])
    it = frappe.db.get_value("Item", code, ["valuation_rate", "last_purchase_rate"], as_dict=True) or {}
    return flt(it.get("valuation_rate")) or flt(it.get("last_purchase_rate")) or 0.0


def ajouts_initiaux(depart) -> list:
    """Ce qui a été ajouté au stock initial saisi pour combler les négatifs (lignes marquées « ajout »)."""
    return [l for l in reglages(depart)["stock_initial"] if l.get("ajout")] if depart else []


def combler_negatifs(annee, defaire: bool = False, ajouter: bool = True) -> dict:
    """Complète le stock initial saisi pour qu'aucun article ne passe en négatif, à aucune date, jusqu'à `annee`.

    Un article dont la quantité de fin d'année est FIXÉE dans une année d'avant (validée par le propriétaire, ou
    année finie aux quantités d'ERPNext) ne peut pas être réparé par le stock initial : cette fin d'année-là ne bouge
    pas. C'est donc elle qu'on relève, de ce qui manque l'année suivante (ce qui a été livré une année et facturé la
    suivante doit rester au bilan jusqu'à sa facture) — `releves` : [{"annee", "item_code", "qty"}].
    `ajouter` faux : seulement ces relèvements, sans toucher au stock initial (après une validation).

    Là où il manque du stock, on rend d'abord ce que le rapprochement avait ôté (`retire`), puis on ajoute le reste.
    Les ajouts sont rangés à part de l'inventaire saisi (lignes « ajout » de la fiche de l'année de départ) : on les
    voit, on peut les retirer (`defaire`). Un ajout prend la valeur unitaire saisie pour l'article, sinon son coût
    moyen, sinon la valeur d'ERPNext. Le total du stock initial ne change pas (`regles.absorber_ajouts`).
    """
    annee = cint(annee)
    _lignes, origine = stock_initial(annee)
    depart = origine["depart"]
    if not depart:
        frappe.throw("Saisissez d'abord le stock initial : il n'y a rien à compléter.")
    saisi = reglages(depart)["stock_initial"]
    base = [l for l in saisi if not l.get("ajout")]
    if defaire:
        enregistrer(depart, stock_initial=base)
        return {"depart": depart, "articles": 0, "valeur": 0.0, "sans_valeur": [], "retire": len(saisi) - len(base)}
    ajouts = {l["item_code"]: dict(l) for l in saisi if l.get("ajout")}
    avant = len(ajouts)
    mouvements = {a: _mouvements(a) for a in range(depart, annee + 1)}
    # Vendu avant un achat déjà saisi, daté de l'année suivante : l'ajout fait pour lui n'a plus lieu d'être ; ce qui
    # manquerait quand même est rajouté plus bas.
    repris = ({c: ajouts.pop(c) for a in mouvements for c in mouvements[a].get("avances") or {} if c in ajouts}
              if ajouter else {})
    corr = correspondances()
    debut = bornes(depart)[0]
    valeurs, rendus = {}, {}
    saisies = {l["item_code"]: flt(l["valeur"]) for l in base if flt(l.get("valeur")) > 1e-9}

    def valeur_de(code):
        if code not in valeurs:
            valeurs[code] = valeur_erpnext(code, debut)
        return valeurs[code]

    def fixee(code, a):
        """L'année d'avant `a` la plus proche où la quantité de fin d'année de l'article est fixée, ou None."""
        for b in range(a - 1, depart - 1, -1):
            if code in mouvements[b]["valides"] or mouvements[b].get("cible") is not None:
                return b
        return None

    restants, releves = 0, {}
    for _tour in range(16):
        lignes, agi, restants = R.absorber_ajouts(base + list(ajouts.values()))[0], False, 0
        for a in range(depart, annee + 1):
            v = _valoriser(lignes, mouvements[a], corr)
            manques = [l for l in v["lignes"] if l["qty_decouvert"] > 1e-6]
            tenus = [(l, fixee(l["item_code"], a)) for l in manques]
            for l, b in tenus:
                if b is None:
                    continue
                m, c = mouvements[b], l["item_code"]
                q = m["valides"][c] if c in m["valides"] else max(flt((m.get("cible") or {}).get(c)), 0.0)
                m["valides"][c] = releves[(b, c)] = round(q + l["qty_decouvert"], 6)
                agi = True
            if agi:                            # l'année la plus ancienne d'abord : les suivantes en dépendent
                break
            libres = [l for l, b in tenus if b is None]
            if libres and ajouter:
                base, reste, rendu = R.rendre_retraits(base, {l["item_code"]: l["qty_decouvert"] for l in libres})
                for c, q in rendu.items():
                    rendus[c] = round(rendus.get(c, 0.0) + q, 6)
                R.combler(ajouts, [dict(l, qty_decouvert=reste[l["item_code"]]) for l in libres if l["item_code"] in reste],
                          valeur_de, saisies)
                agi = True
                break
            restants += len(libres)
            lignes = R.reporter(v["lignes"])
        if not agi:
            break
    if ajouter:
        enregistrer(depart, stock_initial=base + [ajouts[c] for c in sorted(ajouts)])
    for b in sorted({b for b, _c in releves}):
        valider_ecarts(b, [{"item_code": c, "qty": q} for (bb, c), q in releves.items() if bb == b])
    return {"depart": depart, "articles": len(ajouts), "nouveaux": max(len(ajouts) - avant, 0),
            "repris": sorted(c for c in repris if c not in ajouts),
            "valeur": round(sum(x["qty"] * x["valeur"] for x in ajouts.values()), 3),
            "rendus": {"articles": len(rendus), "qty": round(sum(rendus.values()), 3)}, "restants": restants,
            "releves": [{"annee": b, "item_code": c, "qty": q} for (b, c), q in sorted(releves.items())],
            "sans_valeur": sorted(c for c, x in ajouts.items() if x["valeur"] <= 1e-9)}


def quantites_erpnext(fin) -> dict:
    """La quantité de chaque article dans ERPNext à la fin du jour `fin`, tous dépôts réunis : la dernière quantité
    connue de chaque article dans chaque dépôt (un inventaire n'y laisse pas de mouvement à additionner)."""
    return {c: flt(q) for c, q in frappe.db.sql("""select s.item_code, sum(s.qty_after_transaction)
        from `tabStock Ledger Entry` s
        join (select item_code, warehouse, max(concat(posting_date, ' ', lpad(posting_time, 15, '0'), ' ', creation)) as cle
              from `tabStock Ledger Entry` where is_cancelled = 0 and posting_date <= %s group by item_code, warehouse) d
          on d.item_code = s.item_code and d.warehouse = s.warehouse
             and concat(s.posting_date, ' ', lpad(s.posting_time, 15, '0'), ' ', s.creation) = d.cle
        where s.is_cancelled = 0 group by s.item_code""", (fin,))}


def detail_stock_initial(annee) -> dict:
    """Le stock initial retenu pour `annee`, article par article, pour l'exporter. Année saisie : ce qui a été saisi,
    retiré, ajouté et retenu (`regles.detail_initial`). Année reportée : le stock final calculé de l'année d'avant."""
    annee = cint(annee)
    lignes, origine = stock_initial(annee)
    if origine["type"] == "saisi":
        res = R.detail_initial(reglages(annee)["stock_initial"])
    else:
        res = [{"item_code": l["item_code"], "qty_saisie": None, "valeur_saisie": None, "total_saisi": None, "retire": 0.0, "ajoute": 0.0,
                "valeur_ajout": None, "qty": round(flt(l["qty"]), 6), "valeur": round(flt(l["valeur"]), 6),
                "total": round(flt(l["qty"]) * flt(l["valeur"]), 3)} for l in sorted(lignes, key=lambda l: l["item_code"])]
    fiches = {}
    for paquet in _par_paquets([l["item_code"] for l in res]):
        for it in frappe.db.sql("select name, item_name, stock_uom from `tabItem` where name in %s", (tuple(paquet),), as_dict=True):
            fiches[it.name] = it
    for l in res:
        it = fiches.get(l["item_code"]) or {}
        l["nom"], l["unite"] = it.get("item_name") or "", it.get("stock_uom") or ""
    return {"lignes": res, **origine, "total": round(sum(l["total"] for l in res), 3)}


def ecart_erpnext(annee) -> dict:
    """À la fin de l'année (aujourd'hui pour l'année en cours), l'écart en quantité entre le stock du bilan et celui
    d'ERPNext, article par article, tous dépôts réunis (`regles.comparer_quantites`)."""
    annee = cint(annee)
    fin = min(getdate(bornes(annee)[1]), getdate())
    s = stock(annee, interne=True)
    cible = quantites_erpnext(fin)
    connus = {l["item_code"] for l in s["lignes"]}
    fiches = {}
    for paquet in _par_paquets([c for c, q in cible.items() if c not in connus and abs(q) > 1e-6]):
        for it in frappe.db.sql("select name, item_name, stock_uom from `tabItem` where name in %s", (tuple(paquet),), as_dict=True):
            fiches[it.name] = {"nom": it.item_name or "", "unite": it.stock_uom or ""}
    res = R.comparer_quantites(s["lignes"], cible, fiches, garder=set(s["valides"]))
    res["date"] = str(fin)
    res["en_cours"] = fin < getdate(bornes(annee)[1])
    res["stock_final"] = s["totaux"]["valeur_finale"]
    res["initial_connu"] = s["initial"]["type"] != "aucun"
    res["mode"] = s["ecarts"]["mode"]
    res["decouverts"] = s["totaux"]["decouverts"] + s["totaux"]["negatifs"]
    # Ce qui aide à décider : le groupe de l'article, ce qui a été livré dans l'année sans être facturé (bons de
    # livraison − factures de vente, par article), et la quantité de fin d'année déjà validée.
    debut = bornes(annee)[0]
    livre = {c: -flt(q) for c, q in frappe.db.sql("""select item_code, sum(actual_qty) from `tabStock Ledger Entry`
        where is_cancelled = 0 and voucher_type in ('Delivery Note', 'Sales Invoice') and posting_date between %s and %s
        group by item_code""", (debut, fin))}
    facture = {}
    for l in s.pop("sorties_lignes"):
        facture[l["item_code"]] = facture.get(l["item_code"], 0.0) + flt(l["qty"])
    groupes, valides = s.pop("groupes"), s["valides"]
    for l in res["lignes"]:
        c = l["item_code"]
        l["groupe"] = groupes.get(c) or ""
        l["non_facture"] = round(flt(livre.get(c)) - flt(facture.get(c)), 6)
        if c in valides:
            l["valide"] = dict(valides[c], valeur=round(valides[c]["ecart"] * l["cout"], 3) if l["cout"] is not None else None)
    res["totaux"]["valides"] = {"articles": len(valides),
                                "valeur": round(sum((l.get("valide") or {}).get("valeur") or 0.0 for l in res["lignes"]), 3)}
    # Jusqu'où la quantité de fin d'année peut descendre sans que l'article passe en négatif l'année suivante : ce
    # qu'il a aujourd'hui, moins le point le plus bas de son stock l'année suivante (`plancher`).
    suivante = annee + 1
    res["suivante"] = suivante if suivante <= min(max(annees()), getdate().year) else None
    if res["suivante"]:
        minis = {l["item_code"]: l["qty_mini"] for l in
                 _valoriser(R.reporter(s["lignes"]), _mouvements(suivante), correspondances())["lignes"]}
        for l in res["lignes"]:
            m = minis.get(l["item_code"])
            l["plancher"] = round(max(l["qty_bilan"] - max(flt(m), 0.0), 0.0), 6) if m is not None else 0.0
    # L'inventaire de fin d'année tel que le bilan le compte aujourd'hui : tous les écarts de l'année, au coût moyen.
    ec = s["ecarts"]
    res["inventaire"] = {"net": ec["net"], "manquants": ec["manquants"]["valeur"], "trouves": ec["trouves"]["valeur"],
                         "articles": ec["manquants"]["articles"] + ec["trouves"]["articles"], **regles_inventaire(annee)}
    return res


def initial_rapproche(depart, detail: bool = False):
    """L'année sur laquelle le stock initial de `depart` a été rapproché d'ERPNext, ou None. `detail` : la marque
    entière ({"annee", "part", "vise", "annee_visee"})."""
    if not depart:
        return None
    marque = next((c for c in reglages(depart)["transformations"] if c.get("regle") == REGLE_INITIAL_RAPPROCHE), None)
    if detail or not marque:
        return marque
    return cint(marque.get("annee"))


def rapprocher_initial(annee, defaire: bool = False, vise=None, annee_visee=None) -> dict:
    """Recompose le stock initial saisi pour que le bilan finisse `annee` près des quantités d'ERPNext, sans changer
    son total (`regles.rapprocher_initial`, `regles.absorber_ajouts`). La saisie n'est pas perdue : chaque ligne garde
    sa quantité et porte seulement ce qu'on lui ôte (`retire`) ; `defaire` retire ces marques.

    `vise` : le stock final voulu pour `annee_visee` (une année de la chaîne, par défaut `annee`) — on n'applique alors
    que la part du rapprochement qui y mène (`regles.doser`), cherchée par dichotomie ; hors d'atteinte, la part est
    0 ou 1 et le compte rendu dit ce qui est atteint."""
    annee = cint(annee)
    _lignes, origine = stock_initial(annee)
    depart = origine["depart"]
    if not depart:
        frappe.throw("Saisissez d'abord le stock initial : il n'y a rien à rapprocher.")
    saisi = [{k: v for k, v in l.items() if k != "retire"} for l in reglages(depart)["stock_initial"]]
    marques = [c for c in reglages(depart)["transformations"] if c.get("regle") != REGLE_INITIAL_RAPPROCHE]
    if defaire:
        enregistrer(depart, stock_initial=saisi, transformations=marques)
        return {"depart": depart, "defait": True}
    corr = correspondances()
    mouvements = {a: _mouvements(a) for a in range(depart, annee + 1)}
    # Une année alignée sur ERPNext en fin d'année finit toujours à ses quantités : le surplus à retirer du stock
    # initial se mesure sans cet alignement.
    mesure = {a: (_mouvements(a, "aucun") if m["mode_ecarts"] == "erpnext" else m) for a, m in mouvements.items()}

    def chaine(liste, jusqu, mv=None):
        lignes, res = R.absorber_ajouts(liste)[0], []
        for a in range(depart, jusqu + 1):
            res.append(_valoriser(lignes, (mv or mouvements)[a], corr))
            lignes = R.reporter(res[-1]["lignes"])
        return res

    sans = chaine(saisi, annee, mesure)
    finales = [{l["item_code"]: l["qty_finale"] for l in v["lignes"]} for v in sans]
    marges = [{l["item_code"]: l["qty_mini"] for l in v["lignes"]} for v in sans]     # rien ne doit passer en négatif
    fin = min(getdate(bornes(annee)[1]), getdate())
    cible = quantites_erpnext(fin)
    plein = R.rapprocher_initial(saisi, finales, cible, marges)
    part, marque = 1.0, {"regle": REGLE_INITIAL_RAPPROCHE, "annee": annee}
    if vise is not None:
        vise, annee_visee = flt(vise), cint(annee_visee or annee)
        if not depart <= annee_visee <= annee:
            frappe.throw("L'année visée doit être entre %s et %s." % (depart, annee))

        def final(p):
            return chaine(R.poser_retraits(saisi, R.doser(plein, p)), annee_visee)[-1]["totaux"]["valeur_finale"]

        bas, haut = 1.0, 0.0                      # plus la part est grande, plus le stock final est bas
        if vise >= final(haut):
            part = haut
        elif vise <= final(bas):
            part = bas
        else:
            for _tour in range(22):
                milieu = (bas + haut) / 2
                if final(milieu) > vise:
                    haut = milieu
                else:
                    bas = milieu
            part = min((bas, haut), key=lambda p: abs(final(p) - vise))
        marque.update(part=round(part, 6), vise=round(vise, 3), annee_visee=annee_visee)
    nouveau = R.poser_retraits(saisi, R.doser(plein, part))
    info = R.absorber_ajouts(nouveau)[1]
    enregistrer(depart, stock_initial=nouveau, transformations=marques + [marque])
    apres = chaine(nouveau, annee)
    combles = len({l["item_code"] for v in apres for l in v["lignes"] if l["qty_decouvert"] > 1e-6})
    if combles:
        # un rapprochement ne laisse aucun article passer en négatif : les retraits d'avant, qu'on vient d'effacer,
        # pouvaient en couvrir un — on complète le stock initial (le total ne change pas)
        combler_negatifs(annee)
        nouveau = reglages(depart)["stock_initial"]
        info = R.absorber_ajouts(nouveau)[1]
        apres = chaine(nouveau, annee)
    return {"depart": depart, "annee": annee, "date": str(fin), **info, "part": round(part, 6),
            "vise": marque.get("vise"), "annee_visee": marque.get("annee_visee"),
            "atteint": apres[marque["annee_visee"] - depart]["totaux"]["valeur_finale"] if marque.get("annee_visee") else None,
            "finals": {str(depart + i): v["totaux"]["valeur_finale"] for i, v in enumerate(apres)},
            "avant": round(sum(max(q, 0.0) for q in finales[-1].values()), 3),
            "apres": round(sum(max(l["qty_finale"], 0.0) for l in apres[-1]["lignes"]), 3),
            "erpnext": round(sum(max(q, 0.0) for q in cible.values()), 3), "negatifs": apres[-1]["totaux"]["negatifs"],
            "decouverts": sum(1 for v in apres for l in v["lignes"] if l["qty_decouvert"] > 1e-6), "combles": combles}


def stock(annee, article: str | None = None, interne: bool = False) -> dict:
    """`interne` : rend aussi ce dont `ecart_erpnext` a besoin (groupes d'articles, lignes de vente), jamais envoyé à la page."""
    initial, origine = stock_initial(annee)
    ajouts = ajouts_initiaux(origine["depart"])
    m = _mouvements(annee)
    imp, e, s, tr, ec = m["imports"], m["entrees"], m["sorties"], m["transformations"], m["ecarts"]
    corr = correspondances()
    v = _valoriser(initial, m, corr, suivre=article)
    defect = stock_defectueux(annee)
    inv = m["inventaires"]
    codes = ([l["item_code"] for l in v["lignes"]] + [c for x in corr["liste"] for c in (x["de"], x["vers"])] + list(defect)
             + list(corr["valeurs"]) + [l["item_code"] for k in ("probables", "confirmes", "refuses") for x in inv[k] for l in x["lignes"]])
    noms = {}
    for paquet in _par_paquets(codes):
        for it in frappe.db.sql("select name, item_name, stock_uom from `tabItem` where name in %s", (tuple(paquet),), as_dict=True):
            noms[it.name] = it
    for l in v["lignes"]:
        it = noms.get(l["item_code"]) or {}
        l["nom"], l["unite"] = it.get("item_name") or "", it.get("stock_uom") or ""
    par = {l["item_code"]: l for l in v["lignes"]}

    def nom(code):
        return (noms.get(code) or {}).get("item_name") or ""

    def cout(code):
        """Le coût de l'article dans le bilan ; pour un article tout sorti, son coût d'avant."""
        l = par.get(code) or {}
        if l.get("cout_moyen") is not None:
            return l["cout_moyen"]
        base = flt(l.get("qty_initiale")) + flt(l.get("qty_entree"))
        return (flt(l.get("valeur_initiale")) + flt(l.get("valeur_entree"))) / base if base > 1e-9 else 0.0

    def inventaires_dits(liste):
        return [{**x, "lignes": [{**l, "nom": nom(l["item_code"]), "valeur": round(abs(l["qty"]) * cout(l["item_code"]), 3)} for l in x["lignes"]],
                 "valeur": round(sum(abs(l["qty"]) * cout(l["item_code"]) for l in x["lignes"]), 3)} for x in liste]

    appliquees = {(c["de"], c["vers"]): c for c in v["correspondances"]}
    rebut = [x for x in ec if x["defectueux"] < -1e-6]
    ecarts = {
        "manquants": {"articles": v["totaux"]["articles_manquants"], "valeur": v["totaux"]["manquants"]},
        "trouves": {"articles": v["totaux"]["articles_trouves"], "valeur": v["totaux"]["trouves"]},
        "expliques_seuls": bool(corr.get("expliques_seuls")),
        "sans_ecarts": bool(corr.get("sans_ecarts")),
        "mode": m["mode_ecarts"],
        "gardes": {"articles": v["totaux"]["articles_manquants_gardes"], "valeur": v["totaux"]["manquants_gardes"]},
        "perdus": {"articles": v["totaux"]["articles_perdus"], "valeur": round(sum(x["montant"] for x in v["perdus"]), 3),
                   "lignes": sorted(({**x, "nom": nom(x["item_code"])} for x in v["perdus"]), key=lambda x: -x["montant"])[:200]},
        "inventaires": {"probables": sorted(inventaires_dits(inv["probables"]), key=lambda x: -x["valeur"]),
                        "confirmes": inventaires_dits(inv["confirmes"]), "refuses": inventaires_dits(inv["refuses"])},
        "non_comptes": {"articles": v["totaux"]["articles_non_comptes"], "valeur": v["totaux"]["trouves_non_comptes"],
                        "lignes": sorted(({**x, "nom": nom(x["item_code"])} for x in v["non_comptes"]),
                                         key=lambda x: -x["montant"])[:200]},
        "net": round(v["totaux"]["trouves"] - v["totaux"]["manquants"], 3),
        "hors_resultat": v["totaux"]["ecarts_hors_resultat"],
        "sans_cout": [{**x, "nom": nom(x["item_code"]), "unite": (noms.get(x["item_code"]) or {}).get("stock_uom") or ""}
                      for x in v["sans_cout"]],
        "valeur_sans_cout": v["totaux"]["trouves_sans_cout"],
        "fixees": [{"item_code": c, "nom": nom(c), "valeur": val,
                    "applique": next((x for x in v["fixees"] if x["item_code"] == c), None)}
                   for c, val in sorted(corr["valeurs"].items())],
        "correspondances": [{**c, "nom_de": nom(c["de"]), "nom_vers": nom(c["vers"]),
                             "applique": appliquees.get((c["de"], c["vers"]))} for c in corr["liste"]],
        "defectueux": {
            "articles": len(defect), "qty": round(sum(defect.values()), 3),
            "valeur": round(sum(q * cout(c) for c, q in defect.items()), 3),
            "lignes": sorted(({"item_code": c, "nom": nom(c), "qty": round(q, 3), "valeur": round(q * cout(c), 3)}
                              for c, q in defect.items()), key=lambda x: -x["valeur"]),
            "rebut": {"articles": len(rebut), "qty": round(-sum(x["defectueux"] for x in rebut), 3),
                      "valeur": round(-sum(x["defectueux"] * cout(x["item_code"]) for x in rebut), 3)},
        },
    }
    resultat = {
        "totaux": v["totaux"], "lignes": v["lignes"], "imports": imp,
        "initial": {"articles": len({l["item_code"] for l in initial}),
                    "valeur": round(sum(flt(l["qty"]) * flt(l["valeur"]) for l in initial), 3), **origine,
                    "rapproche": initial_rapproche(origine["depart"]),
                    "rapproche_detail": initial_rapproche(origine["depart"], detail=True),
                    "ajouts": {"articles": len(ajouts), "valeur": round(sum(flt(l["qty"]) * flt(l["valeur"]) for l in ajouts), 3),
                               **({k: v for k, v in R.absorber_ajouts(reglages(origine["depart"])["stock_initial"])[1].items() if k != "ajouts"}
                                  if origine["depart"] else {})}},
        "entrees": {"lignes": len(e["lignes"]), "hors_stock": e["hors_stock"]},
        "erpnext": {"date": str(min(getdate(bornes(annee)[1]), getdate())), "valides": len(v["valides"]),
                    **R.comparer_quantites(v["lignes"], quantites_erpnext(min(getdate(bornes(annee)[1]), getdate())))["totaux"]},
        "valides": v["valides"],
        "sorties": s["info"],
        "ecarts": ecarts,
        "transformations": {
            "pieces": sum(1 for t in tr if t["type"] != R.TYPE_INVENTAIRE), "declarees": len(v["correspondances"]),
            "inventaires": sum(1 for t in tr if t["type"] == R.TYPE_INVENTAIRE), "prouvees": inv["prouvees"],
            "consommes": sum(1 for l in v["lignes"] if l["qty_transfo"] < -1e-6),
            "produits": sum(1 for l in v["lignes"] if l["qty_transfo"] > 1e-6),
            "valeur": round(sum(l["valeur_transfo"] for l in v["lignes"] if l["valeur_transfo"] > 0), 3),
            "pertes": v["totaux"]["pertes"],
        },
    }
    if interne:
        resultat.update(groupes=m["groupes"], sorties_lignes=s["lignes"])
    if article:
        resultat["detail"] = {
            "evolution": R.resumer_journal(v["journal"]),
            "ligne": par.get(article),
            "avance": m["avances"].get(article),
            "transformations": [{"date": t["date"], "piece": t["piece"], "type": t["type"], "qty": round(l["qty"], 3)}
                                for t in tr for l in t["lignes"] if l["item_code"] == article],
            "ajout": next(({"qty": l["qty"], "valeur": l["valeur"], "annee": origine["depart"]} for l in ajouts if l["item_code"] == article), None),
            "transfo": next(({"qty": l["qty_transfo"], "valeur": l["valeur_transfo"]} for l in v["lignes"] if l["item_code"] == article), None),
            "ecart": next(({"qty": l["qty_ecart"], "valeur": l["valeur_ecart"], "a_verifier": "a_verifier" in l["alertes"]}
                           for l in v["lignes"] if l["item_code"] == article and abs(l["qty_ecart"]) > 1e-6), None),
            "correspondances": [c for c in v["correspondances"] if article in (c["de"], c["vers"])],
            "entrees": [{**l, "qty": round(l["qty"], 3), "montant": round(l["montant"], 3)} for l in e["lignes"] if l["item_code"] == article],
            "sorties": [{**l, "qty": round(l["qty"], 3)} for l in s["lignes"] if l["item_code"] == article],
        }
        resultat.pop("lignes")
    return resultat


def articles_connus() -> dict:
    return {n.lower(): n for n in frappe.get_all("Item", pluck="name")}


def annees() -> list:
    ans = sorted({getdate(d).year for d in frappe.get_all("Fiscal Year", pluck="year_start_date")}, reverse=True)
    return ans or [getdate().year]
