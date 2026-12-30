"""Bilan annuel — écran de l'espace Banque (demande du 27/12/2026).

Pour une année : les factures de vente et ce qui les a réglées, client par client ; la même chose pour les factures
d'achat, plus les dépenses passées par écriture ; et un stock « d'après les factures » (stock initial fourni, entrées
des factures d'achat, sorties des factures de vente, ensembles éclatés en composants).

L'écran ne passe aucune écriture. Il n'enregistre que deux listes par année : le stock initial et, par facture
d'achat, les postes à ne pas compter dans sa valeur (`BRS Bilan Annuel`). Réservé à la direction.
"""
from __future__ import annotations

import json

import frappe
from frappe.utils import cint, flt, getdate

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
    return {"factures": L.par_tiers(annee, vente=False), "depenses": L.depenses(annee)}


@frappe.whitelist()
def resultat(annee):
    """Bénéfice ou perte de l'année : ventes − achats − dépenses + variation de stock. Lecture seule."""
    _acces()
    return L.resultat(annee)


@frappe.whitelist()
def evolution(annee):
    """L'argent sorti pendant l'année, jour par jour et par façon de payer (achats et dépenses). Lecture seule."""
    _acces()
    return L.evolution(annee)


@frappe.whitelist()
def detail_tiers(annee, tiers, vente=1, facture=None):
    """Les factures d'un client (ou d'un fournisseur) avec chaque règlement ; `facture` pour n'en voir qu'une."""
    _acces()
    fs = [f for f in L.factures(annee, vente=bool(cint(vente)), tiers=tiers) if not facture or f["name"] == facture]
    if not cint(vente):
        # Achat : ce qui a réglé la facture, poste par poste, pour cocher ce qui ne doit pas compter.
        choix = L.choix_postes([f["name"] for f in fs])
        for f in fs:
            c = choix.get(f["name"])
            f["postes"] = c["postes"] if c else [dict(p, exclu=False) for p in L.postes(f["name"])]
            f["choisi"] = bool(c and c["choisi"])
    return fs


@frappe.whitelist()
def stock(annee):
    """Le stock d'après les factures, article par article, et les factures d'import à ajuster. Lecture seule."""
    _acces()
    return L.stock(annee)


@frappe.whitelist()
def detail_stock_initial(annee):
    """Le stock initial retenu, article par article (saisi, retiré, ajouté, retenu), pour l'export. Lecture seule."""
    _acces()
    return L.detail_stock_initial(annee)


@frappe.whitelist()
def ecart_erpnext(annee):
    """À la fin de l'année, l'écart en quantité entre le stock du bilan et celui d'ERPNext. Lecture seule."""
    _acces()
    return L.ecart_erpnext(annee)


@frappe.whitelist()
def detail_article(annee, article):
    _acces()
    return L.stock(annee, article=article)["detail"]


@frappe.whitelist()
def lire_stock_initial(annee):
    """La liste enregistrée, au format du collage (pour la corriger et la recoller)."""
    _acces()
    return [{k: v for k, v in l.items() if k != "retire"} for l in L.reglages(annee)["stock_initial"] if not l.get("ajout")]


@frappe.whitelist()
def combler_negatifs(annee, defaire=0):
    """Ajoute au stock initial ce qui manque aux articles finis en négatif (ou retire ces ajouts : `defaire`)."""
    _acces()
    return L.combler_negatifs(annee, defaire=bool(cint(defaire)))


@frappe.whitelist()
def rapprocher_stock_initial(annee, defaire=0, vise=None, annee_visee=None):
    """Recompose le stock initial saisi pour que le bilan finisse l'année près des quantités d'ERPNext, sans changer sa
    valeur totale (ou remet la saisie telle quelle : `defaire`). `vise` : le stock final voulu pour `annee_visee` — seule
    la part du rapprochement qui y mène est appliquée. N'écrit rien dans ERPNext."""
    _acces()
    montant = None
    if not cint(defaire) and str(vise or "").strip():
        montant = R.calculer(str(vise))
        if montant is None or montant <= 0:
            frappe.throw("Stock final visé illisible.")
    return L.rapprocher_initial(annee, defaire=bool(cint(defaire)), vise=montant, annee_visee=annee_visee)


@frappe.whitelist()
def enregistrer_stock_initial(annee, texte, essai=0):
    """Remplace le stock initial de l'année par la liste collée (code, quantité, valeur unitaire HT).

    Les ajouts faits pour combler les négatifs partent avec l'ancienne liste : ils étaient calculés pour elle.

    `essai` : ne rien enregistrer, dire seulement ce qui serait gardé et ce qui est refusé.
    """
    _acces()
    lu = R.lire_stock_initial(texte, L.articles_connus())
    valeur = round(sum(l["qty"] * l["valeur"] for l in lu["lignes"]), 3)
    if not cint(essai):
        # une nouvelle liste : le rapprochement d'ERPNext calculé pour l'ancienne part avec elle
        L.enregistrer(annee, stock_initial=lu["lignes"],
                      transformations=[c for c in L.reglages(annee)["transformations"] if c.get("regle") != L.REGLE_INITIAL_RAPPROCHE])
    return {"articles": len(lu["lignes"]), "valeur": valeur, "refus": lu["refus"], "enregistre": not cint(essai)}


@frappe.whitelist()
def exclure_postes(facture, exclus=None, defaire=0):
    """Enregistre les postes d'une facture d'achat à ne pas compter dans sa valeur (achats et stock).

    `exclus` : les identifiants cochés (liste, même vide : « tout compte »). `defaire` : oublier ce choix et revenir à
    la règle automatique (import : ce que le propriétaire a payé lui-même). Rangé dans l'année de la facture.
    """
    _acces()
    date = frappe.db.get_value("Purchase Invoice", {"name": facture, "docstatus": 1}, "posting_date")
    if not date:
        frappe.throw("Facture d'achat introuvable.")
    annee = getdate(date).year
    exclus = json.loads(exclus) if isinstance(exclus, str) else (exclus or [])
    imp = L.reglages(annee)["imports"]
    choix = imp.get(facture) or {}
    if cint(defaire):
        choix.pop("exclus", None)
    else:
        connus = {p["id"] for p in L.postes(facture)}
        inconnus = [x for x in exclus if str(x) not in connus]
        if inconnus:
            frappe.throw("Ces postes ne sont plus sur la facture : rechargez la page.")
        choix["exclus"] = [str(x) for x in exclus]
    _ranger_choix(imp, facture, choix)
    L.enregistrer(annee, imports=imp)
    return True


def _ranger_choix(imp: dict, facture: str, choix: dict):
    """Garde le choix d'une facture (postes exclus, valeur pour le stock) ; plus rien dedans → la facture est oubliée."""
    choix = {k: v for k, v in choix.items() if k in ("exclus", "stock", "formules") and (k == "exclus" or v)}
    if not choix.get("stock"):
        choix.pop("formules", None)
    if choix:
        imp[facture] = choix
    else:
        imp.pop(facture, None)


@frappe.whitelist()
def valoriser_import(facture, valeurs=None, defaire=0):
    """La valeur d'une facture d'import POUR LE STOCK, selon la règle du comptable (`regles.LIGNES_STOCK_IMPORT`).

    `valeurs` : {"douane", "maritime", "transitaire", "transport", "dd", "locaux"} en DT hors taxe, tapés par le
    propriétaire — un montant ou une formule (« 46 765,484 + 80 000 », `regles.calculer`), gardée pour la relire ;
    leur somme devient la valeur des articles (prix × coefficient). `defaire` : revenir à la valeur
    tirée de la facture. Les achats ne bougent pas. Rangé dans l'année de la facture.
    """
    _acces()
    date = frappe.db.get_value("Purchase Invoice", {"name": facture, "docstatus": 1}, "posting_date")
    if not date:
        frappe.throw("Facture d'achat introuvable.")
    annee = getdate(date).year
    valeurs = json.loads(valeurs) if isinstance(valeurs, str) else (valeurs or {})
    imp = L.reglages(annee)["imports"]
    choix = imp.get(facture) or {}
    if cint(defaire):
        choix.pop("stock", None)
        choix.pop("formules", None)
    else:
        stock, formules = {}, {}
        for cle, nom in R.LIGNES_STOCK_IMPORT:
            texte = str(valeurs.get(cle) or "").strip()
            if not texte:
                continue
            montant = R.calculer(texte)
            if montant is None or montant < 0:
                frappe.throw("« %s » : montant ou formule illisible, ou résultat négatif." % nom)
            stock[cle] = round(montant, 3)
            if R.nombre(texte) is None:
                formules[cle] = texte[:200]             # une vraie formule : on la garde pour la relire
        if not R.valeur_stock_import(stock):
            frappe.throw("Tapez au moins la valeur en douane.")
        choix["stock"], choix["formules"] = stock, formules
    _ranger_choix(imp, facture, choix)
    L.enregistrer(annee, imports=imp)
    return True


@frappe.whitelist()
def declarer_transformation(annee, de, qty_de, vers, qty_vers):
    """« Avec `qty_de` de l'article `de`, on fait `qty_vers` de l'article `vers` » : dit par le propriétaire pour les
    transformations d'avant les reconditionnements, que l'inventaire seul a enregistrées (l'un manque, l'autre est en
    plus). La valeur du premier passe alors au second, chaque année où c'est le cas. N'écrit rien dans le stock."""
    _acces()
    for code in (de, vers):
        if not frappe.db.exists("Item", code):
            frappe.throw("Article introuvable : %s" % code)
    if de == vers:
        frappe.throw("Les deux articles sont le même.")
    q_de, q_vers = R.calculer(str(qty_de)), R.calculer(str(qty_vers))
    if not q_de or not q_vers or q_de <= 0 or q_vers <= 0:
        frappe.throw("Les deux quantités doivent être des nombres plus grands que zéro.")
    L.declarer_correspondance(annee, de, q_de, vers, q_vers)
    return True


@frappe.whitelist()
def fixer_valeur_article(annee, article, valeur):
    """La valeur unitaire HT d'un article trouvé à l'inventaire sans aucun coût connu (une machine montée, jamais
    achetée) : un montant ou une formule. Elle remplace la valeur d'ERPNext pour cet article, chaque année."""
    _acces()
    if not frappe.db.exists("Item", article):
        frappe.throw("Article introuvable : %s" % article)
    montant = R.calculer(str(valeur))
    if montant is None or montant < 0:
        frappe.throw("Montant ou formule illisible, ou résultat négatif.")
    L.fixer_valeur(annee, article, montant)
    return True


@frappe.whitelist()
def retirer_transformation(vers, de=None):
    """Retire une transformation déclarée (`de` → `vers`) ou, sans `de`, la valeur fixée de l'article `vers`."""
    _acces()
    return L.retirer_correspondance(de, vers)


@frappe.whitelist()
def compter_trouves(annee, expliques_seuls):
    """Le choix du propriétaire pour les articles trouvés en plus à l'inventaire : les compter à leur coût (0), ou ne
    compter que ceux qui sont expliqués — venus d'un autre article ou de valeur fixée (1). Vaut pour toutes les années."""
    _acces()
    return L.regler_trouves(annee, bool(cint(expliques_seuls)))


@frappe.whitelist()
def valider_ecarts(annee, lignes):
    """Le propriétaire valide la quantité de fin d'année d'articles (`lignes` : [{"item_code", "qty"}] ; sans `qty`,
    celle d'ERPNext) : le bilan constate pour eux un écart d'inventaire de fin d'année. Si une quantité validée
    faisait passer l'article en négatif l'année suivante (livré une année, facturé la suivante), elle est relevée de ce
    qui manque (`releves`). N'écrit rien dans ERPNext."""
    _acces()
    n = L.valider_ecarts(annee, frappe.parse_json(lignes) or [])
    return {"valides": n, "releves": L.tenir_validations(annee) if n else []}


@frappe.whitelist()
def essayer_ecarts(annee, lignes):
    """Ce que donnerait la validation de ces articles, calculé par le bilan sans rien écrire : l'écart d'inventaire
    de fin d'année (manquants, trouvés, net), ce qui resterait d'écart avec ERPNext, le stock final."""
    _acces()
    connus = L.articles_connus()
    erp, cibles = None, {}
    for l in frappe.parse_json(lignes) or []:
        code = connus.get((l.get("item_code") or "").strip().lower())
        if not code:
            continue
        q = l.get("qty")
        if q in (None, ""):
            if erp is None:
                erp = L.quantites_erpnext(min(frappe.utils.getdate(L.bornes(annee)[1]), frappe.utils.getdate()))
            q = max(flt(erp.get(code)), 0.0)
        cibles[code] = max(flt(q), 0.0)
    r = L.essayer_validations(annee, cibles)
    limite = L.regles_inventaire(annee)["limite"]
    return {"articles": len(cibles), "releves": len(r["releves"]), "inventaire": r["inventaire"], "reste": r["erpnext"],
            "stock_final": r["stock_final"], "limite": limite,
            "tenue": limite is None or abs(r["inventaire"]["net"]) <= limite + 0.01}


@frappe.whitelist()
def regler_inventaire(annee, montant=None, unites=None, groupes=None):
    """Les règles que le propriétaire se donne pour l'inventaire de fin d'année : l'écart net dans ± `montant` DT, et
    jusqu'à `unites` unités d'écart avec ERPNext laissées par article des groupes d'articles `groupes`."""
    _acces()
    return L.regler_inventaire(annee, flt(montant), flt(unites), frappe.parse_json(groupes) if groupes else [])


@frappe.whitelist()
def preparer_inventaire(annee):
    """L'inventaire de fin d'année proposé d'après ses règles, sans l'assistant et SANS RIEN ÉCRIRE : chaque article
    en écart est ramené à la quantité d'ERPNext, sauf ce qui doit rester pour l'année suivante (facturé plus tard) et
    les unités laissées pour tenir la limite. Calculé par le bilan (`assistant.proposer`)."""
    _acces()
    from bank_retenue_sync.bilan import assistant
    d = L.ecart_erpnext(annee)
    p = assistant.proposer(d["lignes"], {"sens": "tous"}, {"mode": "erpnext"}, L.laisser_inventaire(annee), d["inventaire"]["limite"],
                           lambda cibles: L.essayer_validations(annee, cibles))
    p["avant"] = {"stock_final": d["stock_final"], "identiques": d["totaux"]["identiques"], "articles": d["totaux"]["articles"]}
    return p


@frappe.whitelist()
def retirer_ecarts(annee, articles=None):
    """Retire la validation de ces articles (toutes, sans `articles`) : ils reprennent le calcul ordinaire."""
    _acces()
    articles = frappe.parse_json(articles) if articles else None
    return L.retirer_ecarts_valides(annee, articles)


@frappe.whitelist(methods=["POST"])
def assistant_ecarts(annee, question, discussion=None):
    """L'assistant du sous-onglet « Stock ↔ ERPNext » : il répond, ou propose des articles à valider d'après la
    demande. Rien n'est écrit : la proposition se valide ensuite par `valider_ecarts`. 40 demandes par heure."""
    _acces()
    cle = "brs_bilan_assistant:%s:%s" % (frappe.session.user, frappe.utils.now_datetime().strftime("%Y%m%d%H"))
    n = cint(frappe.cache().get_value(cle)) + 1
    if n > 40:
        frappe.throw("Vous avez posé 40 questions à l'assistant cette heure-ci. Réessayez un peu plus tard.")
    frappe.cache().set_value(cle, n, expires_in_sec=3700)
    from bank_retenue_sync.bilan import assistant
    return assistant.demander(annee, question, frappe.parse_json(discussion) if discussion else None)


@frappe.whitelist()
def choisir_ecarts(annee, mode):
    """Le choix du propriétaire pour les écarts d'inventaire de CETTE année : « inventaires » (ceux d'ERPNext),
    « aucun », ou « erpnext » (un écart de fin d'année qui ramène le bilan aux quantités d'ERPNext). N'écrit rien dans
    le stock d'ERPNext."""
    _acces()
    return L.regler_mode_ecarts(annee, mode)


@frappe.whitelist()
def compter_ecarts(annee, compter):
    """Le choix du propriétaire pour les écarts d'inventaire : les compter (1) — un manquant est une perte, un trouvé
    en plus un gain — ou non (0) : il ne reste que les transformations, prouvées ou qui y ressemblent ; les quantités
    suivent toujours l'inventaire, la valeur ne bouge plus. Vaut pour toutes les années. N'écrit rien dans le stock."""
    _acces()
    return L.regler_ecarts(annee, bool(cint(compter)))


@frappe.whitelist()
def decider_inventaire(annee, piece, choix=None):
    """Ce que le propriétaire dit d'un petit inventaire où un article baisse et un autre monte : « transformation » (la
    valeur de ce qui baisse passe à ce qui monte), « ecart » (une perte et un gain, comme avant), ou rien : la
    question est reposée. N'écrit rien dans le stock."""
    _acces()
    if not frappe.db.exists("Stock Reconciliation", piece):
        frappe.throw("Inventaire introuvable : %s" % piece)
    if choix not in (None, "", "transformation", "ecart"):
        frappe.throw("Choix inconnu.")
    L.decider_inventaire(annee, piece, choix or None)
    return True
