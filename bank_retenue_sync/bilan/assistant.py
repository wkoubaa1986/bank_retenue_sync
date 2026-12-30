"""L'assistant du sous-onglet « Stock ↔ ERPNext » du bilan annuel.

Le propriétaire dit en mots ce qu'il veut valider (« valide les écarts des cartouches jusqu'à 30 000 DT », « tout ce
qui a été livré sans facture », « la moitié de l'écart des osmoseurs »). Le modèle ne calcule RIEN : il traduit la
demande en critères (`SCHEMA`), et c'est `choisir` — pur, testé — qui retient les articles, calcule la quantité de fin
d'année de chacun et les totaux. Rien n'est écrit : la page montre la proposition, il la valide d'un clic.

Il peut aussi donner des règles d'inventaire : une limite pour l'écart d'inventaire net de l'année (« dans ± 4 000
DT ») et les articles sur lesquels il accepte de laisser un écart (« jusqu'à 7 par osmoseur domestique »). `proposer`
fait alors le vrai calcul du bilan, sans rien écrire (`lecture.essayer_validations`), et `ajuster` laisse juste ce
qu'il faut d'unités pour tenir la limite : la proposition montre la valeur de l'inventaire comme s'il était validé.
"""

import json
import math

SENS = ("plus", "moins", "tous")
MODES = ("erpnext", "part", "quantite")
TRIS = ("valeur", "quantite")

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["reponse", "proposer", "selection", "retenir", "laisser", "limite_nette"],
    "properties": {
        "reponse": {"type": "string"},
        "proposer": {"type": "boolean"},
        "selection": {
            "type": "object", "additionalProperties": False,
            "required": ["sens", "articles", "groupes", "mots", "exclure_articles", "valeur_min", "valeur_max",
                         "seulement_non_facture", "tri", "limite", "plafond_valeur"],
            "properties": {
                "sens": {"type": "string", "enum": list(SENS)},
                "articles": {"type": "array", "items": {"type": "string"}},
                "groupes": {"type": "array", "items": {"type": "string"}},
                "mots": {"type": "array", "items": {"type": "string"}},
                "exclure_articles": {"type": "array", "items": {"type": "string"}},
                "valeur_min": {"type": ["number", "null"]},
                "valeur_max": {"type": ["number", "null"]},
                "seulement_non_facture": {"type": "boolean"},
                "tri": {"type": "string", "enum": list(TRIS)},
                "limite": {"type": ["integer", "null"]},
                "plafond_valeur": {"type": ["number", "null"]},
            },
        },
        "retenir": {
            "type": "object", "additionalProperties": False, "required": ["mode", "part", "quantite"],
            "properties": {"mode": {"type": "string", "enum": list(MODES)},
                           "part": {"type": ["number", "null"]}, "quantite": {"type": ["number", "null"]}},
        },
        "laisser": {
            "type": "array",
            "items": {"type": "object", "additionalProperties": False, "required": ["articles", "groupes", "mots", "unites"],
                      "properties": {"articles": {"type": "array", "items": {"type": "string"}},
                                     "groupes": {"type": "array", "items": {"type": "string"}},
                                     "mots": {"type": "array", "items": {"type": "string"}},
                                     "unites": {"type": "number"}}},
        },
        "limite_nette": {"type": ["number", "null"]},
    },
}

CONSIGNE = """Vous aidez le propriétaire d'une société de traitement d'eau à rapprocher le stock de son bilan (calculé
d'après les factures) du stock d'ERPNext (ce qui est réellement en dépôt), pour une année donnée.

Pour chaque article, « écart » = quantité du bilan − quantité d'ERPNext. Écart positif : le bilan garde des unités
qu'ERPNext n'a plus (le plus souvent livrées sans facture). Écart négatif : ERPNext en a que le bilan ne connaît pas.
« Valider » un article, c'est décider de sa quantité de fin d'année dans le bilan : le bilan constate alors un écart
d'inventaire en fin d'année pour y arriver, au coût moyen pondéré de l'article.

Vous répondez en français simple, en vouvoyant, en trois phrases au plus, sans jargon comptable ni informatique.

Deux cas :
1. Il pose une question (combien, quels articles, pourquoi) : répondez à partir du tableau fourni, `proposer` = false.
2. Il demande de valider, proposer, choisir, ramener, corriger : `proposer` = true et remplissez `selection` et
   `retenir`. NE CALCULEZ PAS les quantités ni les totaux de la proposition : le logiciel les calcule et les affiche
   sous votre réponse. Dans `reponse`, dites seulement en une phrase ce que vous avez retenu comme critères.

`selection` :
- `sens` : "plus" (bilan au-dessus d'ERPNext), "moins" (bilan en dessous) ou "tous". Par défaut "plus".
- `articles` : codes EXACTS du tableau s'il nomme des articles ; sinon liste vide. N'inventez jamais un code.
- `groupes` : noms EXACTS de groupes du tableau s'il parle d'une famille d'articles ; sinon liste vide.
- `mots` : mots à trouver dans le code ou le nom (« membrane », « cartouche ») ; sinon liste vide.
- `exclure_articles` : codes à laisser de côté.
- `valeur_min`, `valeur_max` : bornes sur la valeur absolue de l'écart d'un article, en dinars ; null sinon.
- `seulement_non_facture` : true s'il ne veut que ce qui s'explique par des livraisons sans facture.
- `tri` : "valeur" (les plus gros écarts en dinars d'abord) ou "quantite".
- `limite` : nombre maximal d'articles ; null sinon.
- `plafond_valeur` : total maximal en dinars de ce qui est validé (« jusqu'à 30 000 DT ») ; null sinon.
`retenir` :
- "erpnext" : l'article finit à la quantité d'ERPNext (tout l'écart est validé). C'est le défaut.
- "part" : seule une part de l'écart est validée ; `part` entre 0 et 1 (« la moitié » = 0.5).
- "quantite" : il donne lui-même la quantité de fin d'année d'UN article ; `quantite` = ce nombre.
`limite_nette` : s'il dit que l'écart d'inventaire de l'année doit rester dans une limite (« dans ± 4 000 dinars »,
« pas plus de 4 000 DT d'écart »), ce montant, positif ; sinon null (le logiciel prend alors la limite déjà fixée pour
l'année, donnée en tête du tableau). C'est le logiciel qui tient la limite, en laissant le moins d'unités possible.
`laisser` : les articles sur lesquels il accepte qu'il reste un écart avec ERPNext, et jusqu'à combien d'unités par
article (« on peut accepter jusqu'à 7 par osmoseur domestique », « 2 par appareil commercial ») — une règle par
famille : `groupes` (noms EXACTS du tableau), `mots` ou `articles`, et `unites`. Liste vide s'il n'en parle pas. Avec
une limite, le logiciel ne laisse des unités que là, et seulement ce qu'il faut ; sans limite, il laisse ces unités.
S'il demande de minimiser les écarts, de rapprocher au mieux, ou de créer / préparer l'inventaire de fin d'année :
`sens` = "tous", `retenir` = "erpnext", sans autre filtre que ceux qu'il donne.
Les champs qui ne servent pas valent null (ou liste vide, ou false)."""


def _mots(texte) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", str(texte or "").lower()) if unicodedata.category(c) != "Mn")


def tableau(lignes: list, annee, date, limite: int = 700, inventaire: dict | None = None) -> str:
    """Ce que le modèle voit : les totaux, les groupes, puis chaque article en écart (ou déjà validé). `inventaire` :
    {"net", "limite"} — l'écart d'inventaire net de l'année aujourd'hui et la limite que le propriétaire s'est donnée."""
    vues = [l for l in lignes if abs(l["ecart"]) > 1e-6 or l.get("valide")]
    groupes = {}
    for l in vues:
        g = groupes.setdefault(l.get("groupe") or "(sans groupe)", [0, 0.0, 0.0])
        g[0] += 1
        g[1] += l["ecart"]
        g[2] += l.get("valeur") or 0.0
    plus = [l for l in vues if l["ecart"] > 0]
    moins = [l for l in vues if l["ecart"] < 0]
    t = ["Année %s, stock au %s." % (annee, date),
         "Bilan au-dessus d'ERPNext : %d articles, %s unités, %s DT. Bilan en dessous : %d articles, %s unités, %s DT. Déjà validés : %d articles." % (
             len(plus), _n(sum(l["ecart"] for l in plus)), _n(sum(l.get("valeur") or 0 for l in plus)),
             len(moins), _n(-sum(l["ecart"] for l in moins)), _n(-sum(l.get("valeur") or 0 for l in moins)),
             sum(1 for l in vues if l.get("valide"))),
         *(["Écart d'inventaire net de l'année aujourd'hui : %s DT. Limite fixée pour l'année : %s. Unités qu'il accepte déjà de laisser : %s." % (
             _n(inventaire.get("net")), ("± %s DT" % _n(inventaire["limite"])) if inventaire.get("limite") else "aucune",
             ("jusqu'à %s par article des groupes %s (repris si `laisser` est vide)" % (_n(inventaire.get("unites")), ", ".join(inventaire["groupes"])))
             if inventaire.get("groupes") else "aucune")]
           if inventaire else []),
         "", "GROUPES (groupe | articles | écart en unités | valeur de l'écart en DT)"]
    t += ["%s | %d | %s | %s" % (g, x[0], _n(x[1]), _n(x[2])) for g, x in sorted(groupes.items(), key=lambda kv: -abs(kv[1][2]))]
    t += ["", "ARTICLES (code | nom | groupe | bilan | ERPNext | écart | valeur de l'écart en DT | livré sans facture dans l'année | validé)"]
    for l in vues[:limite]:
        t.append(" | ".join([l["item_code"], (l.get("nom") or "")[:60], l.get("groupe") or "", _n(l["qty_bilan"]), _n(l["qty_erpnext"]),
                             _n(l["ecart"]), _n(l.get("valeur")), _n(l.get("non_facture")),
                             ("oui, fin d'année à %s" % _n(l["valide"]["qty"])) if l.get("valide") else "non"]))
    if len(vues) > limite:
        t.append("… et %d autres articles, plus petits." % (len(vues) - limite))
    return "\n".join(t)


def _n(x) -> str:
    if x is None:
        return "-"
    x = round(float(x), 3)
    return str(int(x)) if x == int(x) else ("%.3f" % x).rstrip("0")


def marge(l: dict, laisser: list | None):
    """Le nombre d'unités d'écart que le propriétaire accepte de laisser sur cet article (`laisser` : [{"articles",
    "groupes", "mots", "unites"}], une règle sans critère vaut pour tous) ; None si aucune règle ne le concerne."""
    trouve = None
    for r in laisser or []:
        articles = {a for a in r.get("articles") or [] if a}
        groupes = {_mots(g) for g in r.get("groupes") or [] if g}
        mots = [_mots(m) for m in r.get("mots") or [] if m]
        if articles and l["item_code"] not in articles:
            continue
        if groupes and _mots(l.get("groupe")) not in groupes:
            continue
        if mots and not any(m in _mots(l["item_code"] + " " + (l.get("nom") or "")) for m in mots):
            continue
        trouve = max(trouve or 0.0, max(float(r.get("unites") or 0), 0.0))
    return trouve


def ajuster(reels: dict, net: float, limite: float, marges: dict | None = None, deja: dict | None = None) -> dict:
    """Ce qu'il faut laisser d'unités pour que l'écart d'inventaire net de l'année tienne dans ± `limite`.

    `reels` : {article: {"ecart", "valeur"}} — l'écart d'inventaire que le bilan constaterait pour chaque article
    proposé et sa valeur (calcul du bilan, `lecture.essayer_validations`) ; `net` : celui de toute l'année.
    Si le net sort de la limite, on renonce à une partie des écarts du côté trop lourd (les manquants si le net est
    trop bas, les trouvés s'il est trop haut), en commençant par les articles les plus chers à l'unité : c'est ce qui
    laisse le moins d'unités d'écart avec ERPNext. `marges` : {article: unités qu'on accepte de laisser} — seuls ces
    articles peuvent garder un écart, dans cette limite (None : tous, sans limite) ; `deja` : ce qui leur est déjà laissé.
    Rend {"laisser": {article: unités de plus à laisser}, "manque": dinars qu'on n'a pas pu rattraper}."""
    limite, deja = abs(float(limite)), deja or {}
    reste = abs(float(net)) - limite
    if reste <= 1e-6:
        return {"laisser": {}, "manque": 0.0}
    sens = -1.0 if net < 0 else 1.0
    candidats = []
    for c, x in reels.items():
        e, v = float(x["ecart"]), float(x["valeur"] or 0.0)
        if e * sens <= 1e-6 or v * sens <= 1e-6:
            continue
        if marges is not None and marges.get(c) is None:
            continue
        libre = abs(e) if marges is None else min(abs(e), max(float(marges[c]) - float(deja.get(c) or 0), 0.0))
        if libre > 1e-6:
            candidats.append((v / e, c, libre, e == int(e)))
    laisser = {}
    for cout, c, libre, entier in sorted(candidats, key=lambda t: (-t[0], t[1])):
        if reste <= 1e-6:
            break
        k = reste / cout
        if entier:
            k = float(math.ceil(k - 1e-9))
        k = min(k, libre)
        laisser[c] = round(k, 6)
        reste -= k * cout
    return {"laisser": laisser, "manque": round(max(reste, 0.0), 3)}


def choisir(lignes: list, selection: dict, retenir: dict, laisser: list | None = None) -> dict:
    """Les articles que les critères retiennent, et la quantité de fin d'année proposée pour chacun.

    `lignes` : celles de `lecture.ecart_erpnext` (écart = bilan − ERPNext, `valeur`, `groupe`, `non_facture`).
    Rend {"lignes": [{"item_code", "nom", "unite", "qty_bilan", "qty_erpnext", "qty" (fin d'année proposée), "ecart"
    (ce qui serait constaté : qty − bilan), "valeur"}], "totaux": {"articles", "qty", "valeur", "en_moins", "en_plus"},
    "inconnus": [codes demandés mais absents]}. Une quantité entière des deux côtés reste entière.
    `laisser` : règles de `marge` — ces articles gardent ce nombre d'unités d'écart avec ERPNext."""
    selection, retenir = selection or {}, retenir or {}
    sens = selection.get("sens") if selection.get("sens") in SENS else "plus"
    articles = {a for a in selection.get("articles") or [] if a}
    exclus = set(selection.get("exclure_articles") or [])
    groupes = {_mots(g) for g in selection.get("groupes") or [] if g}
    mots = [_mots(m) for m in selection.get("mots") or [] if m]
    mode = retenir.get("mode") if retenir.get("mode") in MODES else "erpnext"
    part = min(max(float(retenir.get("part") if retenir.get("part") is not None else 1.0), 0.0), 1.0)
    connus = {l["item_code"] for l in lignes}
    retenus = []
    for l in lignes:
        e, c = float(l["ecart"]), l["item_code"]
        if c in exclus or (articles and c not in articles):
            continue
        if mode != "quantite" and abs(e) <= 1e-6:
            continue
        if not articles and ((sens == "plus" and e < 0) or (sens == "moins" and e > 0)):
            continue
        if groupes and _mots(l.get("groupe")) not in groupes:
            continue
        if mots and not any(m in _mots(c + " " + (l.get("nom") or "")) for m in mots):
            continue
        v = abs(float(l.get("valeur") or 0.0))
        if selection.get("valeur_min") is not None and v < float(selection["valeur_min"]):
            continue
        if selection.get("valeur_max") is not None and v > float(selection["valeur_max"]):
            continue
        if selection.get("seulement_non_facture") and float(l.get("non_facture") or 0) <= 1e-6:
            continue
        retenus.append(l)
    cle = (lambda l: -abs(float(l["ecart"]))) if selection.get("tri") == "quantite" else (lambda l: -abs(float(l.get("valeur") or 0.0)))
    retenus.sort(key=lambda l: (cle(l), l["item_code"]))
    plafond, limite = selection.get("plafond_valeur"), selection.get("limite")
    res, cumul = [], 0.0
    for l in retenus:
        if limite is not None and len(res) >= int(limite):
            break
        b, q = float(l["qty_bilan"]), max(float(l["qty_erpnext"]), 0.0)
        if mode == "quantite":
            if retenir.get("quantite") is None or len(retenus) != 1:
                continue
            fin = max(float(retenir["quantite"]), 0.0)
        elif mode == "part":
            fin = b - part * (b - q)
            if b == int(b) and q == int(q):
                fin = float(round(fin))
        else:
            fin = q
        m = marge(l, laisser)
        if m and mode != "quantite":
            fin = b if abs(b - q) <= m else q + (m if b > q else -m)
        ecart = fin - b
        if abs(ecart) <= 1e-6:
            continue
        cout = l.get("cout")
        valeur = round(ecart * cout, 3) if cout is not None else None
        if plafond is not None and cumul + abs(valeur or 0.0) > float(plafond) + 1e-6:
            continue
        cumul += abs(valeur or 0.0)
        res.append({"item_code": l["item_code"], "nom": l.get("nom") or "", "unite": l.get("unite") or "", "cout": cout, "qty_bilan": round(b, 6),
                    "qty_erpnext": round(float(l["qty_erpnext"]), 6), "qty": round(fin, 6), "ecart": round(ecart, 6), "valeur": valeur})
    tot = {"articles": len(res), "qty": round(sum(x["ecart"] for x in res), 3), "valeur": round(sum(x["valeur"] or 0.0 for x in res), 3),
           "en_moins": sum(1 for x in res if x["ecart"] < 0), "en_plus": sum(1 for x in res if x["ecart"] > 0)}
    return {"lignes": res, "totaux": tot, "inconnus": sorted(articles - connus)}


def messages(tableau_texte: str, question: str, discussion: list | None = None) -> list:
    msgs = [{"role": "system", "content": CONSIGNE}, {"role": "system", "content": "Tableau du jour :\n" + tableau_texte}]
    for m in (discussion or [])[-6:]:
        if m.get("role") in ("user", "assistant") and m.get("content"):
            msgs.append({"role": m["role"], "content": str(m["content"])[:1500]})
    msgs.append({"role": "user", "content": str(question)[:1500]})
    return msgs


def proposer(lignes: list, selection: dict, retenir: dict, laisser: list | None, limite, essayer) -> dict:
    """La proposition, calculée par le bilan comme si elle était validée.

    `essayer` : fonction({article: quantité}) → le résultat de `lecture.essayer_validations` (rien n'est écrit).
    Sans `limite` : les critères seuls (`choisir`, règles `laisser` appliquées telles quelles). Avec une limite (± DT
    pour l'écart d'inventaire net de l'année) : tout l'écart d'abord, puis `ajuster` laisse ce qu'il faut d'unités —
    sur les articles des règles `laisser` s'il y en a, sinon là où cela en laisse le moins.
    Chaque ligne porte la quantité réellement retenue (`qty`), l'écart constaté et sa valeur ; `releve` : gardé plus
    haut que demandé parce que facturé l'année suivante ; `laisse` : unités laissées pour tenir la limite.
    `essai` : {"net", "manquants", "trouves", "limite", "tenue", "manque", "releves", "laisses", "reste", "stock_final"}."""
    limite = abs(float(limite)) if limite else None
    p = choisir(lignes, selection, retenir, None if limite else laisser)
    if not p["lignes"]:
        return p
    par = {l["item_code"]: l for l in lignes}
    cibles = {l["item_code"]: l["qty"] for l in p["lignes"]}
    marges = None
    if limite and laisser:
        marges = {c: marge(par[c], laisser) for c in cibles}
    laisses, manque, r = {}, 0.0, essayer(cibles)
    if limite:
        for _tour in range(6):
            a = ajuster(r["lignes"], r["inventaire"]["net"], limite, marges, laisses)
            manque = a["manque"]
            if not a["laisser"]:
                break
            for c, k in a["laisser"].items():
                x = r["lignes"][c]
                cibles[c] = round(x["qty"] + (k if x["ecart"] < 0 else -k), 6)
                laisses[c] = round(laisses.get(c, 0.0) + k, 6)
            r = essayer(cibles)
    res = []
    for l in p["lignes"]:
        x = r["lignes"].get(l["item_code"])
        if not x:
            continue
        res.append(dict(l, qty=x["qty"], ecart=x["ecart"], valeur=x["valeur"], releve=l["item_code"] in r["releves"],
                        laisse=laisses.get(l["item_code"], 0.0)))
    res.sort(key=lambda x: (-abs(x["valeur"] or 0.0), -abs(x["ecart"]), x["item_code"]))
    inv = r["inventaire"]
    p["lignes"] = res
    p["totaux"] = {"articles": len(res), "qty": round(sum(x["ecart"] for x in res), 3), "valeur": round(sum(x["valeur"] or 0.0 for x in res), 3),
                   "en_moins": sum(1 for x in res if x["ecart"] < -1e-6), "en_plus": sum(1 for x in res if x["ecart"] > 1e-6)}
    p["essai"] = {"net": inv["net"], "manquants": inv["manquants"], "trouves": inv["trouves"], "limite": limite,
                  "tenue": limite is None or abs(inv["net"]) <= limite + 0.01, "manque": manque if limite else 0.0,
                  "releves": len(r["releves"]),
                  "laisses": {"articles": sum(1 for q in laisses.values() if q > 1e-6), "qty": round(sum(laisses.values()), 3)},
                  "reste": r["erpnext"], "stock_final": r["stock_final"]}
    return p


def demander(annee, question: str, discussion: list | None = None) -> dict:
    """La réponse de l'assistant à `question`, et sa proposition s'il y en a une. N'écrit rien."""
    import frappe
    from bank_retenue_sync.ai.invoice_extract import _get_client_model_temp
    from bank_retenue_sync.bilan import lecture as L

    question = (question or "").strip()
    if not question:
        frappe.throw("Écrivez votre demande.")
    d = L.ecart_erpnext(annee)
    client, modele, _temperature = _get_client_model_temp()
    try:
        res = client.with_options(timeout=90.0, max_retries=1).chat.completions.create(
            model=modele, messages=messages(tableau(d["lignes"], annee, d["date"], inventaire=d.get("inventaire")), question, discussion),
            response_format={"type": "json_schema", "json_schema": {"name": "ecarts_stock", "strict": True, "schema": SCHEMA}})
        data = json.loads(res.choices[0].message.content)
    except Exception as e:
        frappe.log_error(title="Bilan annuel : assistant des écarts", message=frappe.get_traceback())
        frappe.throw("L'assistant n'a pas pu répondre (%s). Réessayez, ou validez à la main." % type(e).__name__)
    out = {"reponse": (data.get("reponse") or "").strip(), "proposition": None}
    if data.get("proposer"):
        limite = data.get("limite_nette") or (d.get("inventaire") or {}).get("limite")
        laisser = data.get("laisser") or L.laisser_inventaire(annee)
        out["proposition"] = proposer(d["lignes"], data.get("selection"), data.get("retenir"), laisser, limite,
                                      lambda cibles: L.essayer_validations(annee, cibles))
        out["proposition"]["criteres"] = {"selection": data.get("selection"), "retenir": data.get("retenir"),
                                          "laisser": laisser, "limite_nette": limite}
    return out
