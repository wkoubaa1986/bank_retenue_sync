"""Analyse du compte « Economiq Aqua Solution - A&S » — l'argent qu'Economiq encaisse pour nous.

LE CIRCUIT, tel que les comptes sont sortis chaque mois :

    debit   Economiq Aqua Solution   chaque reglement qu'Economiq encaisse chez NOS clients,
                                     sur les ventes qu'il realise pour Aqua World (Payment Entry
                                     portee a ce compte)
    credit  Economiq Aqua Solution   « Ventes Economiq MM/AAAA » — la ligne de l'ecriture de
                                     bilan du mois (`ecriture.creer`), egale aux ventes de la
                                     section Economiq du bilan

Une fois l'ecriture du mois passee, tout ce qu'Economiq a encaisse a ete repris : le compte doit
REVENIR A ZERO. La projection le verifie avant meme que l'ecriture existe :

    solde projete = solde du compte aujourd'hui − ventes des mois dont l'ecriture reste a passer

Zero, ou un ecart qu'on explique commande par commande.

⚠️ L'ECRITURE CREDITE LA VENTE DU BILAN, PAS CE QU'ECONOMIQ A ENCAISSE. La « vente » du bilan est
le total des articles : elle ne compte ni le timbre fiscal (1,000 ajoute au total de la commande)
ni la TVA facturee EN SUS d'un prix hors taxe (commandes de societes). Le client, lui, paie le
total de la commande. La difference reste au compte, mois apres mois, sans que rien ne la
signale : 9,700 au 04/11/2026 — quatre timbres (mai, juin, aout ×2) et 5,700 de TVA sur
SAL-ORD-2026-02501 (juillet). C'est de l'argent qu'Economiq detient et que l'ecriture ne lui
reprend pas.

LECTURE SEULE : rien n'est ecrit.
"""
from __future__ import annotations

import re
from collections import defaultdict

PRECISION = 3

#: Le compte analyse — celui que credite l'ecriture de bilan (`ecriture.COMPTE_PARTENAIRE`).
COMPTE = "Economiq Aqua Solution - A&S"

#: Premier mois analyse. ⚠️ CHOISI, PAS DEVINE : c'est le premier mois dont l'ecriture de bilan
#: credite ce compte des « Ventes Economiq » du bilan (ACC-JV-2026-00429, mai 2026), et le compte
#: etait a 0,000 au 30/04/2026 (constate sur la base de prod du 04/11/2026). Avant, les ecritures
#: le soldaient autrement (« Commission », « Balance activité installation ») : les rapprocher
#: commande par commande du bilan d'aujourd'hui n'aurait pas de sens. Ce qui precede est resume
#: dans le solde d'ouverture.
DEBUT = "2026-05"

#: Le debut de la remarque de chaque ligne d'une ecriture qui SOLDE un ecart (`regulariser`) :
#: « Écart compte Economiq — SAL-ORD-2026-01519 — Timbre Fiscal 1,000 ». C'est par elle que
#: l'analyse reconnait la commande soldee ; ne pas la reformuler.
MARQUE = "Écart compte Economiq"
_MARQUE_SO = re.compile(r"^%s — (\S+)" % re.escape(MARQUE))

#: Le compte de charge propose par defaut pour solder un ecart — celui des « Perte de paiement ».
COMPTE_PERTE = "Perte de non paiement - A&S"
SOCIETE = "Aquaworld & Servicing"
CENTRE_DE_COUT = "Principal - A&S"

#: Une piece citee dans la remarque d'une ligne d'ecriture : « … [réf: ACC-PAY-2026-03392] ».
_REF_PIECE = re.compile(r"ACC-PAY-\d{4}-\d+")

# Natures des mouvements hors bilan.
LETTRE = "lettre"
HORS_BILAN = "hors_bilan"
NON_AFFECTE = "non_affecte"
AUTRE = "autre"

# Causes d'ecart d'une commande.
TAXES = "taxes"
TROP_PERCU = "trop_percu"
AILLEURS = "ailleurs"
NON_ENCAISSE = "non_encaisse"
PARTIEL = "partiel"


def _arr(v) -> float:
    return round(float(v or 0), PRECISION)


def montant(v) -> str:
    """1234.5 -> « 1 234,500 ». Le format des ecrans et du rapport."""
    v = _arr(v)
    signe = "-" if v < 0 else ""
    entier, dec = ("%.3f" % abs(v)).split(".")
    groupes = []
    while entier:
        groupes.insert(0, entier[-3:])
        entier = entier[:-3]
    return "%s%s,%s" % (signe, " ".join(groupes), dec)


# ------------------------------------------------------------------ le rapprochement (pur)

def cause(commande: dict, ecart: float) -> dict:
    """Pourquoi l'encaisse d'une commande ne vaut pas sa vente au bilan. Fonction pure.

    `commande` : {vente, encaisse, total_ttc, taxes_en_sus: [{libelle, montant}], paiements:
    [{compte, mode, montant}] (reglements portes AILLEURS que sur ce compte), en_cours}.
    """
    ecart = _arr(ecart)
    if ecart > 0:
        sur_prix = _arr(_arr(commande.get("total_ttc")) - _arr(commande.get("vente")))
        taxes = [t for t in commande.get("taxes_en_sus") or [] if _arr(t.get("montant"))]
        if taxes and abs(ecart - sur_prix) <= 0.001:
            return {"code": TAXES, "texte": "Taxes en sus du prix, encaissées par Economiq et "
                    "absentes de la vente du bilan : %s" % " + ".join(
                        "%s %s" % (t.get("libelle") or "taxe", montant(t.get("montant")))
                        for t in taxes)}
        return {"code": TROP_PERCU, "texte": "Encaissé au-delà de la vente du bilan "
                "(commande à %s TTC)" % montant(commande.get("total_ttc"))}
    ailleurs = [p for p in commande.get("paiements") or [] if _arr(p.get("montant"))]
    if ailleurs:
        return {"code": AILLEURS, "texte": "Réglée ailleurs que chez Economiq : %s" % ", ".join(
            "%s %s → %s" % (montant(p.get("montant")), p.get("mode") or "?", p.get("compte") or "?")
            for p in ailleurs)}
    if not _arr(commande.get("encaisse")):
        return {"code": NON_ENCAISSE, "texte": "Pas encore encaissée par Economiq"
                if commande.get("en_cours") else "Rien d’encaissé sur ce compte"}
    return {"code": PARTIEL, "texte": "Encaissée en partie"}


def rapprocher(ouverture: float, mois: list, mouvements: list,
               hors_commandes: dict | None = None, regularisations: dict | None = None) -> dict:
    """Le compte, mois par mois et commande par commande, et sa projection. Fonction pure.

    `mois` : [{mois, libelle, en_cours, ventes, ecritures: [noms des ecritures de bilan du
    mois], commandes: [{sales_order, customer, vente, total_ttc, taxes_en_sus, paiements}],
    aqua_world: [commandes comptees cote Aqua World], ecartees: [commandes ecartees]}].

    `mouvements` : les lignes du compte depuis `DEBUT`, [{date, voucher_type, voucher_no, debit,
    credit, remarque, commandes: [{sales_order, montant}] (reglement ventile par commande),
    non_affecte}].

    L'IDENTITE QUI REND LE CHIFFRE VERIFIABLE :

        solde projete = ouverture + Σ ecarts des mois + Σ mouvements hors bilan

    ou l'ecart d'un mois vaut encaisse − credite (ecriture passee) ou encaisse − ventes (ecriture
    a passer). `coherent` dit si elle tient au millime ; si elle ne tient pas, un mouvement a
    echappe au classement et le chiffre ne doit pas etre presente comme explique.

    `hors_commandes` : {commande: {mois, total_ttc, taxes_en_sus, customer}} pour les commandes
    reglees sur ce compte mais absentes des ventes Economiq du bilan recalcule.

    `regularisations` : {ecriture: {date, compte, lignes: [{sales_order, montant}]}} — les
    ecritures qui SOLDENT un ecart (`regulariser`). Leur credit s'impute sur l'ecart de chaque
    commande citee : le mois et la commande montrent alors l'ecart, ce qui en a ete solde et ce
    qu'il en reste. Sans elles, l'ecart solde reapparaissait en « Écriture hors bilan ».

    ⚠️ UNE COMMANDE QUE L'ECRITURE A REPRISE SE RAPPROCHE DANS SON MOIS, MEME SI LE BILAN
    RECALCULE LA CLASSE AILLEURS. Les ecritures de juin et juillet 2026 ont credite 352 et 118 ;
    le bilan d'aujourd'hui dit 277 et 88, parce qu'il ne compte plus SAL-ORD-2026-01973 (75,000)
    dans les ventes Economiq et range SAL-ORD-2026-02501 (30,000 HT) cote Aqua World. Leurs
    reglements tombaient alors « hors bilan » et l'ecran affichait −74 et −30 d'ecart, compenses
    plus bas par +75 et +35,700 : des ecarts qui n'en etaient pas (signale par l'utilisateur le
    08/12/2026). Quand ce que l'ecriture credite EN PLUS du bilan recalcule vaut exactement la
    vente de ces commandes (total − taxes en sus), on les rattache a leur mois : l'ecart du mois
    redevient le vrai — un timbre en juin, 5,700 de TVA en juillet.
    """
    ouverture = _arr(ouverture)
    mouvements = list(mouvements or [])
    du_mois = {}                      # commande -> mois de bilan
    for m in mois or []:
        for c in m.get("commandes") or []:
            du_mois[c["sales_order"]] = m["mois"]
    bilan_de = {je: m["mois"] for m in mois or [] for je in m.get("ecritures") or []}
    cote_aqua = {so: m["mois"] for m in mois or [] for so in m.get("aqua_world") or []}
    ecartees = {so for m in mois or [] for so in m.get("ecartees") or []}

    # 1. Lettrage : une ligne d'ecriture qui cite un reglement porte a ce compte le reprend.
    #    (mai 2026 : « Remboursement paiement … [réf: ACC-PAY-2026-03392] », 211,000.)
    regles = {mv["voucher_no"] for mv in mouvements
              if mv.get("voucher_type") == "Payment Entry" and _arr(mv.get("debit"))}
    lettres = set()
    for mv in mouvements:
        if mv.get("voucher_type") == "Journal Entry" and _arr(mv.get("credit")):
            lettres.update(r for r in _REF_PIECE.findall(mv.get("remarque") or "") if r in regles)

    encaisse = defaultdict(float)
    pieces = defaultdict(list)
    credite = defaultdict(float)
    hors = []
    infos = hors_commandes or {}
    connus = {m["mois"] for m in mois or []}
    candidats = defaultdict(list)     # mois -> lignes hors bilan qu'une ecriture a pu reprendre
    regul = regularisations or {}
    regul_total = defaultdict(float)  # ecriture de regularisation -> credit net au compte

    def hors_bilan(mv, montant_signe, nature, texte, sales_order=None):
        hors.append({"date": mv.get("date"), "voucher_type": mv.get("voucher_type"),
                     "voucher_no": mv.get("voucher_no"), "montant": _arr(montant_signe),
                     "nature": nature, "texte": texte, "sales_order": sales_order})

    for mv in mouvements:
        debit, credit = _arr(mv.get("debit")), _arr(mv.get("credit"))
        nom, genre = mv.get("voucher_no"), mv.get("voucher_type")
        if genre == "Journal Entry":
            cites = [r for r in _REF_PIECE.findall(mv.get("remarque") or "") if r in lettres]
            if cites and credit:
                hors_bilan(mv, debit - credit, LETTRE, "Reprend %s" % ", ".join(cites))
            elif nom in bilan_de:
                credite[bilan_de[nom]] = _arr(credite[bilan_de[nom]] + credit - debit)
            elif nom in regul:
                regul_total[nom] = _arr(regul_total[nom] + credit - debit)
            else:
                hors_bilan(mv, debit - credit, AUTRE, "Écriture hors bilan du partenaire")
            continue
        if genre == "Payment Entry" and debit:
            if nom in lettres:
                so = next((p.get("sales_order") for p in mv.get("commandes") or []
                           if p.get("sales_order")), None)
                hors_bilan(mv, debit, LETTRE, "Repris par une écriture qui le cite", so)
                continue
            for part in mv.get("commandes") or []:
                so, m = part.get("sales_order"), _arr(part.get("montant"))
                if so in du_mois:
                    encaisse[so] = _arr(encaisse[so] + m)
                    pieces[so].append({"payment_entry": nom, "date": mv.get("date"), "montant": m})
                    continue
                if so in cote_aqua:
                    hors_bilan(mv, m, HORS_BILAN, "Commande comptée côté Aqua World (%s) : "
                               "l’écriture ne reprend pas ce règlement" % cote_aqua[so], so)
                elif so in ecartees:
                    hors_bilan(mv, m, HORS_BILAN, "Commande écartée du bilan (tâche ouverte)", so)
                else:
                    hors_bilan(mv, m, HORS_BILAN, "Commande hors des ventes Economiq du bilan", so)
                cle = cote_aqua.get(so) or (infos.get(so) or {}).get("mois")
                if cle in connus:
                    candidats[cle].append(hors[-1])
            reste = _arr(mv.get("non_affecte"))
            if reste:
                hors_bilan(mv, reste, NON_AFFECTE, "Règlement non affecté à une commande")
            continue
        hors_bilan(mv, debit - credit, AUTRE, "Mouvement hors bilan du partenaire")

    # Les ecarts soldes, commande par commande. Ce qui ne se rattache a aucune commande connue
    # reste visible hors bilan, avec son montant : rien ne disparait.
    regul_mois = defaultdict(float)
    regul_so = defaultdict(list)
    for nom in sorted(regul_total):
        r = regul[nom]
        reste = regul_total[nom]
        for l in r.get("lignes") or []:
            so, m = l.get("sales_order"), _arr(l.get("montant"))
            cle = du_mois.get(so) or cote_aqua.get(so) or (infos.get(so) or {}).get("mois")
            if cle not in connus or m <= 0.0005 or reste <= 0.0005:
                continue
            pris = _arr(min(m, reste))
            regul_mois[cle] = _arr(regul_mois[cle] + pris)
            regul_so[so].append({"journal_entry": nom, "date": r.get("date"), "montant": pris,
                                 "compte": r.get("compte")})
            reste = _arr(reste - pris)
        if abs(reste) > 0.0005:
            hors.append({"date": r.get("date"), "voucher_type": "Journal Entry",
                         "voucher_no": nom, "montant": _arr(-reste), "nature": AUTRE,
                         "texte": "Écart soldé sans commande reconnue", "sales_order": None})

    lignes_mois, commandes = [], []
    for m in mois or []:
        ventes = _arr(m.get("ventes"))
        enc = _arr(sum(encaisse[c["sales_order"]] for c in m.get("commandes") or []))
        a_passer = not (m.get("ecritures") or [])
        cred = 0.0 if a_passer else _arr(credite[m["mois"]])
        reprises = [] if a_passer else _reprises(candidats.get(m["mois"]), infos, _arr(cred - ventes))
        for r in reprises:
            for h in r["lignes"]:
                hors.remove(h)
        enc_reprises = _arr(sum(r["encaisse"] for r in reprises))
        ligne = {
            "mois": m["mois"], "libelle": m.get("libelle") or m["mois"],
            "en_cours": bool(m.get("en_cours")), "ventes": ventes,
            "encaisse": _arr(enc + enc_reprises),
            "credite": None if a_passer else cred, "ecritures": m.get("ecritures") or [],
            "a_passer": a_passer and bool(ventes or enc),
            "ecart": _arr(enc + enc_reprises - (ventes if a_passer else cred)
                         - regul_mois[m["mois"]]),
            "regularise": regul_mois[m["mois"]],
            "ecart_ecriture": 0.0 if a_passer else _arr(ventes - cred),
            "reprises": [{k: r[k] for k in ("sales_order", "vente", "encaisse", "texte")}
                         for r in reprises],
            "explication": []}
        lignes_mois.append(ligne)
        a_rapprocher = [(c, encaisse[c["sales_order"]], pieces[c["sales_order"]], None)
                        for c in m.get("commandes") or []]
        a_rapprocher += [({"sales_order": r["sales_order"], "customer": r["customer"],
                           "vente": r["vente"], "total_ttc": r["total_ttc"],
                           "taxes_en_sus": r["taxes_en_sus"], "paiements": []},
                          r["encaisse"], r["pieces"], r["texte"]) for r in reprises]
        for c, enc_c, pieces_c, note in a_rapprocher:
            e = _arr(enc_c - _arr(c.get("vente")))
            soldes = regul_so.get(c["sales_order"]) or []
            solde = _arr(sum(x["montant"] for x in soldes))
            if note:
                ligne["explication"].append(
                    "%s : %s au bilan recalculé, mais reprise par l’écriture (%s)%s"
                    % (c["sales_order"], note, montant(c.get("vente")),
                       "" if abs(e) > 0.001 else " et encaissée — sans écart"))
            if abs(e) <= 0.001 and solde <= 0.001:
                continue
            raison = cause({**c, "encaisse": enc_c, "en_cours": m.get("en_cours")}, e)
            court = _court(c, raison)
            commandes.append({
                "sales_order": c["sales_order"], "customer": c.get("customer"),
                "mois": m["mois"], "libelle": m.get("libelle") or m["mois"],
                "vente": _arr(c.get("vente")), "encaisse": _arr(enc_c),
                "ecart": e, "regularise": solde, "restant": _arr(e - solde),
                "regularisations": soldes, "court": court,
                "pieces": pieces_c, "cause": raison,
                "note": ("%s au bilan recalculé, reprise par l’écriture" % note) if note else None})
            ligne["explication"].append("%s — %s%s" % (
                court, c["sales_order"],
                " — soldé par %s" % ", ".join("%s (%s)" % (x["journal_entry"],
                                                          (x.get("compte") or "").rsplit(" - ", 1)[0])
                                              for x in soldes) if soldes else ""))

    solde = _arr(ouverture + sum(_arr(mv.get("debit")) - _arr(mv.get("credit"))
                                 for mv in mouvements))
    a_crediter = _arr(sum(l["ventes"] for l in lignes_mois if l["a_passer"]))
    projete = _arr(solde - a_crediter)
    explique = _arr(ouverture + sum(l["ecart"] for l in lignes_mois)
                    + sum(h["montant"] for h in hors))

    par_cause = defaultdict(float)
    for c in commandes:
        if abs(c["restant"]) > 0.001:           # un ecart solde n'explique plus rien du solde
            par_cause[c["cause"]["code"]] = _arr(par_cause[c["cause"]["code"]] + c["restant"])
    # Ce que les reprises ont rattache n'est plus un ecart d'ecriture : leurs commandes
    # l'expliquent ligne a ligne.
    ecriture = _arr(sum(l["ecart_ecriture"] + sum(r["vente"] for r in l["reprises"])
                        for l in lignes_mois))
    if ecriture:
        par_cause["ecriture"] = ecriture
    hors_total = _arr(sum(h["montant"] for h in hors))
    if hors_total:
        par_cause["hors_bilan"] = hors_total
    if ouverture:
        par_cause["ouverture"] = ouverture

    return {
        "ouverture": ouverture,
        "mois": lignes_mois,
        "commandes": commandes,
        "hors_bilan": hors,
        "solde": solde,
        "a_crediter": a_crediter,
        "a_passer": [{"mois": l["mois"], "libelle": l["libelle"], "ventes": l["ventes"],
                      "en_cours": l["en_cours"]} for l in lignes_mois if l["a_passer"]],
        "projete": projete,
        "explique": explique,
        "coherent": abs(projete - explique) <= 0.001,
        "par_cause": dict(par_cause),
    }


def _reprises(lignes: list, infos: dict, surplus: float) -> list:
    """Les commandes hors bilan recalcule que l'ecriture du mois a reprises. Fonction pure.

    -> [{sales_order, customer, vente, total_ttc, taxes_en_sus, encaisse, pieces, texte,
    lignes}] ; vide si le surplus credite ne s'explique pas EXACTEMENT par ces commandes.

    ⚠️ TOUT OU RIEN, AU MILLIME. On ne rattache que si la somme de leurs ventes (total − taxes
    en sus) vaut ce que l'ecriture a credite au-dela du bilan recalcule. Un rattachement
    approximatif fabriquerait un ecart « explique » qui ne l'est pas ; on laisse alors les
    lignes hors bilan, ou elles restent visibles.
    """
    if not lignes or surplus <= 0.001:
        return []
    par_so = {}
    for h in lignes:
        so = h["sales_order"]
        info = infos.get(so) or {}
        r = par_so.setdefault(so, {
            "sales_order": so, "customer": info.get("customer"),
            "total_ttc": _arr(info.get("total_ttc")),
            "taxes_en_sus": info.get("taxes_en_sus") or [],
            "encaisse": 0.0, "pieces": [], "lignes": [],
            "texte": ("comptée côté Aqua World" if "Aqua World" in (h.get("texte") or "")
                      else "écartée" if "écartée" in (h.get("texte") or "")
                      else "hors des ventes Economiq")})
        r["encaisse"] = _arr(r["encaisse"] + _arr(h.get("montant")))
        r["pieces"].append({"payment_entry": h.get("voucher_no"), "date": h.get("date"),
                            "montant": _arr(h.get("montant"))})
        r["lignes"].append(h)
    for r in par_so.values():
        r["vente"] = _arr(r["total_ttc"] - sum(_arr(t.get("montant")) for t in r["taxes_en_sus"]))
    if abs(sum(r["vente"] for r in par_so.values()) - surplus) > 0.001:
        return []
    return list(par_so.values())


def _court(commande: dict, raison: dict) -> str:
    """La cause d'un ecart en quelques mots, pour la ligne du mois."""
    if raison.get("code") == TAXES:
        return " + ".join("%s %s" % (t.get("libelle") or "taxe", montant(t.get("montant")))
                          for t in commande.get("taxes_en_sus") or [] if _arr(t.get("montant")))
    return raison.get("texte") or ""


# ------------------------------------------------------------------ lecture de la base

def _ventilation(debits: dict) -> dict:
    """Chaque reglement porte a ce compte, ventile par commande. -> {piece: [{sales_order, montant}]}

    Une reference a une facture est rapportee a ses commandes au prorata des articles — la meme
    regle que `economiq.commandes`, pour la meme raison : a la facturation, le reglement est
    realloue a la facture et perd sa reference a la commande.
    """
    import frappe
    from frappe.utils import flt

    if not debits:
        return {}
    refs = frappe.get_all("Payment Entry Reference",
                          filters={"parent": ["in", list(debits)], "docstatus": 1},
                          fields=["parent", "reference_doctype", "reference_name",
                                  "allocated_amount"], limit_page_length=0)
    factures = {r.reference_name for r in refs if r.reference_doctype == "Sales Invoice"}
    poids = defaultdict(lambda: defaultdict(float))
    if factures:
        for it in frappe.get_all("Sales Invoice Item",
                                 filters={"parent": ["in", list(factures)], "docstatus": 1},
                                 fields=["parent", "sales_order", "amount"],
                                 limit_page_length=0):
            if it.sales_order:
                poids[it.parent][it.sales_order] += flt(it.amount)
    out = defaultdict(list)
    for r in refs:
        alloue = _arr(r.allocated_amount)
        if r.reference_doctype == "Sales Order":
            out[r.parent].append({"sales_order": r.reference_name, "montant": alloue})
        elif r.reference_doctype == "Sales Invoice" and poids.get(r.reference_name):
            total = sum(poids[r.reference_name].values()) or 1.0
            for so, part in poids[r.reference_name].items():
                out[r.parent].append({"sales_order": so, "montant": _arr(alloue * part / total)})
        else:
            out[r.parent].append({"sales_order": None, "montant": alloue})
    return out


def _taxes_en_sus(commandes: list) -> dict:
    """Les taxes AJOUTEES au prix des commandes : timbre fiscal, TVA d'un prix hors taxe."""
    import frappe

    if not commandes:
        return {}
    out = defaultdict(list)
    for t in frappe.get_all("Sales Taxes and Charges",
                            filters={"parenttype": "Sales Order", "parent": ["in", commandes]},
                            fields=["parent", "account_head", "description", "tax_amount",
                                    "included_in_print_rate"],
                            order_by="idx asc", limit_page_length=0):
        if t.included_in_print_rate or not _arr(t.tax_amount):
            continue
        libelle = (t.account_head or t.description or "taxe").rsplit(" - ", 1)[0]
        out[t.parent].append({"libelle": libelle, "montant": _arr(t.tax_amount)})
    return out


def _regularisations(docstatus: int = 1, commandes: list | None = None) -> dict:
    """Les ecritures qui soldent un ecart du compte, reconnues a la remarque de leurs lignes.

    -> {ecriture: {date, compte, lignes: [{sales_order, montant}]}}. `docstatus=0` : les
    brouillons, pour refuser d'en poser un second sur la meme commande.
    """
    import frappe

    lignes = frappe.db.sql("""
        select je.name, je.posting_date, a.user_remark, a.credit_in_account_currency credit,
               a.debit_in_account_currency debit
        from `tabJournal Entry` je
        join `tabJournal Entry Account` a on a.parent = je.name
        where je.docstatus = %s and a.account = %s and a.user_remark like %s
        order by je.posting_date, je.name, a.idx
    """, (docstatus, COMPTE, MARQUE + " — %"), as_dict=True)
    out = {}
    for l in lignes:
        trouve = _MARQUE_SO.match((l.user_remark or "").strip())
        if not trouve or (commandes is not None and trouve.group(1) not in commandes):
            continue
        r = out.setdefault(l.name, {"date": str(l.posting_date or ""), "compte": None,
                                    "lignes": []})
        r["lignes"].append({"sales_order": trouve.group(1),
                            "montant": _arr(_arr(l.credit) - _arr(l.debit))})
    if out:
        for c in frappe.get_all("Journal Entry Account",
                                filters={"parent": ["in", list(out)], "account": ["!=", COMPTE]},
                                fields=["parent", "account"], order_by="idx asc",
                                limit_page_length=0):
            out[c.parent]["compte"] = out[c.parent]["compte"] or c.account
    return out


def regulariser(lignes: list, compte: str = None, date: str = None, valider=None) -> dict:
    """Solde des ecarts du compte en charge : credit du compte Economiq, debit d'un compte de charge.

    `lignes` : [{sales_order, montant}] — des ecarts POSITIFS (de l'argent qu'Economiq a encaisse
    et que l'ecriture de bilan ne reprend pas : timbres, TVA), au plus ce qu'il en reste.

    ⚠️ LE MONTANT EST VERIFIE CONTRE L'ANALYSE DU MOMENT, PAS CONTRE L'ECRAN. Entre l'affichage et
    le clic, une ecriture peut etre passee ; solder un ecart deja solde, ou plus qu'il n'en reste,
    ferait passer le compte en dessous de zero sans que rien ne le signale.

    ⚠️ UNE LIGNE PAR COMMANDE, REMARQUE NORMEE (`MARQUE`). C'est elle qui permet a l'analyse de
    dire « soldé par ACC-JV-… » sur la bonne commande ; sans elle, l'ecriture tomberait en
    « hors bilan » et l'ecart semblerait toujours la.

    ⚠️ ET AUCUNE LIGNE AU DEBITEUR DU PARTENAIRE. `ecriture.lire` reconnait l'ecriture de bilan
    d'un mois a une ligne au debiteur plus une ligne sur ce compte : en poser une ici la ferait
    prendre pour l'ecriture de bilan du mois.
    """
    import frappe
    from frappe.utils import cint, nowdate
    from frappe.utils.synchronization import filelock

    from bank_retenue_sync.partenaire import dette as M_dette

    compte = compte or COMPTE_PERTE
    date = date or nowdate()
    info = frappe.db.get_value("Account", compte, ["root_type", "is_group", "company", "disabled"],
                               as_dict=True)
    if not info or info.root_type != "Expense" or info.is_group or info.disabled \
            or info.company != SOCIETE:
        frappe.throw("{0} n’est pas un compte de charge utilisable de {1}.".format(compte, SOCIETE))

    demandes = {}
    for l in lignes or []:
        so, m = (l.get("sales_order") or "").strip(), _arr(l.get("montant"))
        if so and m > 0.0005:
            demandes[so] = _arr(demandes.get(so, 0) + m)
    if not demandes:
        frappe.throw("Aucun écart choisi.")

    with filelock("brs_ecarts_economiq", timeout=30):
        a = analyse()
        if not a.get("disponible"):
            frappe.throw(a.get("message") or "Analyse du compte indisponible.")
        ouverts = {c["sales_order"]: c for c in a.get("commandes") or []}
        for so, m in demandes.items():
            c = ouverts.get(so)
            if not c or _arr(c.get("restant")) < m - 0.001:
                frappe.throw("L’écart de {0} n’est plus de {1} (reste {2}) : rien n’a été écrit. "
                             "Recharge l’analyse.".format(
                                 so, montant(m), montant((c or {}).get("restant"))))
        brouillons = _regularisations(docstatus=0, commandes=list(demandes))
        if brouillons:
            frappe.throw("Un brouillon solde déjà ces écarts : {0}. Valide-le ou supprime-le "
                         "avant d’en créer un autre.".format(", ".join(sorted(brouillons))))

        libelle = (compte or "").rsplit(" - ", 1)[0]
        doc = frappe.new_doc("Journal Entry")
        doc.voucher_type = "Journal Entry"
        doc.company = SOCIETE
        doc.posting_date = date
        doc.user_remark = "Écarts du compte Economiq Aqua Solution soldés en « {0} » : {1}".format(
            libelle, ", ".join(sorted(demandes)))
        total = _arr(sum(demandes.values()))
        for so, m in sorted(demandes.items()):
            doc.append("accounts", {
                "account": COMPTE, "cost_center": CENTRE_DE_COUT,
                "debit_in_account_currency": 0.0, "credit_in_account_currency": m,
                "user_remark": "%s — %s — %s" % (MARQUE, so, ouverts[so].get("court") or "")})
        doc.append("accounts", {
            "account": compte, "cost_center": CENTRE_DE_COUT,
            "debit_in_account_currency": total, "credit_in_account_currency": 0.0,
            "user_remark": "Écarts encaissés par Economiq, non repris — %d commande(s)"
                           % len(demandes)})
        doc.flags.ignore_permissions = True
        doc.insert()
        valider = M_dette.auto_validation() if valider is None else bool(cint(valider))
        if valider:
            doc.submit()
        frappe.db.commit()

    return {"journal_entry": doc.name, "montant": total, "compte": compte,
            "validee": bool(valider), "commandes": sorted(demandes)}


def _mois_de(debut: str, fin: str) -> list:
    from bank_retenue_sync.facturation import periode

    annee, numero = periode.eclater(debut)
    out = []
    while periode.cle(annee, numero) <= fin and len(out) < 60:
        out.append(periode.cle(annee, numero))
        annee, numero = periode.suivant(annee, numero)
    return out


def analyse() -> dict:
    """Le compte du partenaire, depuis `DEBUT`, rapproche du bilan, avec sa projection."""
    import frappe
    from frappe.utils import nowdate

    from bank_retenue_sync.facturation import periode
    from bank_retenue_sync.partenaire import ecriture, economiq

    if not frappe.db.exists("Account", COMPTE):
        return {"disponible": False, "compte": COMPTE,
                "message": "Le compte {0} n’existe pas sur ce site.".format(COMPTE)}

    debut = periode.bornes(DEBUT)[0]
    cles = _mois_de(DEBUT, periode.courant())
    ouverture = _arr(frappe.db.sql(
        """select sum(debit) - sum(credit) from `tabGL Entry`
           where account = %s and is_cancelled = 0 and posting_date < %s""",
        (COMPTE, debut))[0][0])
    gl = frappe.db.sql(
        """select posting_date, voucher_type, voucher_no, debit, credit, remarks
           from `tabGL Entry` where account = %s and is_cancelled = 0 and posting_date >= %s
           order by posting_date asc, creation asc""", (COMPTE, debut), as_dict=True)

    debits = {g.voucher_no for g in gl if g.voucher_type == "Payment Entry" and _arr(g.debit)}
    ventilation = _ventilation(debits)
    mouvements = []
    for g in gl:
        mv = {"date": str(g.posting_date), "voucher_type": g.voucher_type,
              "voucher_no": g.voucher_no, "debit": _arr(g.debit), "credit": _arr(g.credit),
              "remarque": g.remarks or "", "commandes": [], "non_affecte": 0.0}
        if g.voucher_no in debits and mv["debit"]:
            parts = ventilation.get(g.voucher_no) or []
            mv["commandes"] = [p for p in parts if p["sales_order"]]
            mv["non_affecte"] = max(0.0, _arr(mv["debit"] - sum(p["montant"]
                                                                  for p in mv["commandes"])))
        mouvements.append(mv)

    mois = []
    for cle in cles:
        bilan = economiq._bilan(cle)
        if bilan is None:
            return {"disponible": False, "compte": COMPTE,
                    "message": "Le bilan de {0} est indisponible : l’analyse ne peut pas "
                               "rapprocher le compte.".format(periode.libelle(cle))}
        sections = {s.get("key"): s for s in bilan.get("sections") or []}
        eco = sections.get("economiq") or {}
        piece = ecriture.lire(cle)
        mois.append({
            "mois": cle, "libelle": periode.libelle(cle), "en_cours": periode.est_en_cours(cle),
            "ventes": _arr((eco.get("totals") or {}).get("vente")),
            "ecritures": ([piece["journal_entry"]] + list(piece.get("autres") or []))
            if piece else [],
            "commandes": [{
                "sales_order": o["name"], "customer": o.get("customer"),
                "vente": _arr((o.get("totals") or {}).get("vente")),
                "total_ttc": _arr(o.get("total_ttc")),
                "paiements": [{"compte": p.get("paid_to"), "mode": p.get("mode"),
                               "montant": _arr(p.get("amount"))}
                              for p in o.get("payments") or [] if p.get("paid_to") != COMPTE],
            } for o in eco.get("orders") or []],
            "aqua_world": [o["name"] for o in (sections.get("aqua_world") or {}).get("orders")
                           or []],
            "ecartees": list(bilan.get("ecartees") or []),
        })

    taxes = _taxes_en_sus([c["sales_order"] for m in mois for c in m["commandes"]])
    for m in mois:
        for c in m["commandes"]:
            c["taxes_en_sus"] = taxes.get(c["sales_order"]) or []

    # Les commandes reglees sur ce compte mais absentes des ventes Economiq du bilan recalcule :
    # leur mois et leur vente servent a reconnaitre celles qu'une ecriture a reprises.
    du_bilan = {c["sales_order"] for m in mois for c in m["commandes"]}
    autres = sorted({p["sales_order"] for mv in mouvements for p in mv["commandes"]} - du_bilan)
    hors_commandes = {}
    if autres:
        taxes_hors = _taxes_en_sus(autres)
        for so in frappe.get_all("Sales Order", filters={"name": ["in", autres]},
                                 fields=["name", "transaction_date", "grand_total", "customer"],
                                 limit_page_length=0):
            hors_commandes[so.name] = {
                "mois": str(so.transaction_date)[:7] if so.transaction_date else None,
                "total_ttc": _arr(so.grand_total), "customer": so.customer,
                "taxes_en_sus": taxes_hors.get(so.name) or []}

    out = rapprocher(ouverture, mois, mouvements, hors_commandes, _regularisations())
    out.update({"disponible": True, "compte": COMPTE, "debut": debut,
                "debut_libelle": periode.libelle(DEBUT), "date": nowdate()})
    return out
