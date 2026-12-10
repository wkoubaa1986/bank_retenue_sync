"""Le tableau de bord du partenaire ECONOMIQ AQUA SOLUTIONS, en lecture seule.

⚠️ LE BILAN N'EST PAS RECALCULE ICI. `customization_app.bilan_vente.get_data` est deja la source
de verite des ventes, achats et benefices des deux societes — c'est ce que la page « Bilan Vente
Economiq Aqua Solution » affiche. Le script externe, lui, scrapait un Script Report devenu
obsolete. On appelle la meme methode : deux ecrans qui montrent un benefice different sur le meme
mois seraient pires que pas d'ecran du tout.

⚠️ CET ONGLET N'ECRIT RIEN. Ni ecriture de journal, ni paiement, ni annulation de piece. Le
portage de ces gestes (le JV du bilan, la logique de dette qui annule des Payment Entry validees)
vient apres, et separement : ce sont eux qui sont irreversibles.
"""
from __future__ import annotations

from collections import defaultdict

import frappe
from frappe.utils import cint, flt

from bank_retenue_sync.facturation import periode
from bank_retenue_sync.partenaire import echeancier

PRECISION = 3

CLIENT = "ECONOMIQ AQUA SOLUTIONS"

# Classification des reglements, reprise telle quelle de `get_economiq_situation.py`.
MODE_DETTE = "Dette non payée"
MODE_PERTE = "Perte de paiement"
COMPTE_DETTES = "Dettes - A&S"


def _bilan(mois: str) -> dict | None:
    """Les deux sections du bilan, ou None si customization_app n'est pas installee.

    ⚠️ AUCUN PARAMETRE DE PERIMETRE N'EST PASSE, ET C'EST VOULU. `get_data` applique alors la
    REGLE ENREGISTREE (Config Bilan Vente : base de comptage, exclusion des taches ouvertes),
    la meme que l'ecran « Bilan Vente ». Forcer ici un perimetre ferait annoncer deux benefices
    differents sur le meme mois par les deux ecrans — et l'ajustement du mois se calculerait sur
    le mauvais chiffre (constate le 03/09/2026 sur aout : 1 321,01 ici contre 654,86 la-bas).
    """
    try:
        get_data = frappe.get_attr("customization_app.bilan_vente.get_data")
    except Exception:
        return None
    try:
        return get_data(month=mois)
    except Exception:
        frappe.log_error(title="Bilan Economiq indisponible", message=frappe.get_traceback())
        return None


def _regle_bilan(bilan: dict) -> dict:
    """La regle qui a produit ces chiffres, pour que l'onglet puisse la DIRE.

    Un ecran qui applique une regle sans l'afficher est un ecran dont on ne peut pas discuter
    les chiffres : on lit le resultat sans savoir sur quel perimetre il a ete calcule.
    """
    base = (bilan or {}).get("base") or "livraison"
    return {
        "base": base,
        "libelle": "date de la tache" if base == "tache" else "date de livraison",
        "exclure_ouvertes": cint((bilan or {}).get("exclure_ouvertes")),
        "ecartees": (bilan or {}).get("ecartees") or [],
        # La regle se change depuis CET onglet aussi ; c'est `bilan_vente` qui dit qui en a le
        # droit, et on relaie sa reponse plutot que de redonder la liste des roles ici.
        "peut_regler": bool((bilan or {}).get("peut_regler")),
    }


def _section(bilan: dict, cle: str) -> dict:
    for s in (bilan or {}).get("sections") or []:
        if s.get("key") == cle:
            t = s.get("totals") or {}
            return {"ventes": flt(t.get("vente"), PRECISION),
                    "achats": flt(t.get("achat"), PRECISION),
                    "benefice": flt(t.get("benefice"), PRECISION),
                    "especes": flt(t.get("especes"), PRECISION),
                    "reste": flt(t.get("reste"), PRECISION)}
    return {"ventes": 0.0, "achats": 0.0, "benefice": 0.0, "especes": 0.0, "reste": 0.0}


def commandes(mois: str) -> list:
    """Les commandes du partenaire sur le mois, avec leurs reglements classes paye / non paye.

    ⚠️ « DETTE NON PAYEE » NE VEUT PAS DIRE NON PAYE. Le mode sert aussi a enregistrer un
    reglement passe par un tiers (Aramex, par exemple) : c'est le COMPTE credite qui tranche.
    Seul un reglement porte au compte des dettes est une dette reelle.
    """
    debut, fin = periode.bornes(mois)
    ordres = frappe.get_all(
        "Sales Order",
        filters={"customer": CLIENT, "docstatus": 1,
                 "transaction_date": ["between", [debut, fin]]},
        fields=["name", "transaction_date", "status", "grand_total"],
        order_by="transaction_date asc", limit_page_length=0)
    if not ordres:
        return []

    noms = [o.name for o in ordres]
    refs = frappe.get_all("Payment Entry Reference",
                          filters={"reference_doctype": "Sales Order",
                                   "reference_name": ["in", noms], "docstatus": 1},
                          fields=["parent", "reference_name", "allocated_amount"],
                          limit_page_length=0)
    pieces = {}
    if refs:
        pieces = {p.name: p for p in frappe.get_all(
            "Payment Entry", filters={"name": ["in", list({r.parent for r in refs})],
                                      "docstatus": 1},
            fields=["name", "mode_of_payment", "paid_to", "posting_date", "reference_no"],
            limit_page_length=0)}

    def _ligne(pe_nom: str, piece, montant: float, via: str = "") -> dict:
        mode = piece.mode_of_payment or ""
        paye = not (mode == MODE_PERTE
                    or (mode == MODE_DETTE and (piece.paid_to or "") == COMPTE_DETTES))
        return {"payment_entry": pe_nom, "montant": flt(montant, PRECISION),
                "mode": mode, "compte": piece.paid_to or "", "paye": paye,
                "date": str(piece.posting_date or ""), "via": via}

    reglements = defaultdict(list)
    deja = defaultdict(set)     # commande -> PE deja comptees (par la reference directe)
    for r in refs:
        piece = pieces.get(r.parent)
        if not piece:
            continue
        reglements[r.reference_name].append(_ligne(r.parent, piece, r.allocated_amount))
        deja[r.reference_name].add(r.parent)

    # ⚠️ UNE COMMANDE FACTUREE PERD SES REGLEMENTS. A la facturation (auto ou soumission d'un
    # encaissement), la Payment Entry est REALLOUEE a la facture : la reference Sales Order
    # disparait et la commande paraissait « non encaissee » a tort. Decision utilisateur
    # 2026-08-20 : un paiement lie a la facture d'une commande compte comme encaisse sur la
    # commande. Une facture peut couvrir PLUSIEURS commandes (facturation auto groupee) :
    # l'allocation est repartie au prorata du poids des articles de chaque commande.
    items = frappe.get_all("Sales Invoice Item",
                           filters={"sales_order": ["in", noms], "docstatus": 1},
                           fields=["parent", "sales_order", "amount"], limit_page_length=0)
    if items:
        # Une facture peut couvrir plusieurs mois : le dénominateur doit contenir
        # tous ses articles, même ceux d'une commande hors du mois consulté.
        items = frappe.get_all("Sales Invoice Item",
                               filters={"parent": ["in", list({it.parent for it in items})],
                                        "docstatus": 1},
                               fields=["parent", "sales_order", "amount"], limit_page_length=0)
        poids = defaultdict(lambda: defaultdict(float))     # facture -> commande -> montant
        for it in items:
            poids[it.parent][it.sales_order] = flt(
                poids[it.parent][it.sales_order] + flt(it.amount), PRECISION)
        refs_fact = frappe.get_all("Payment Entry Reference",
                                   filters={"reference_doctype": "Sales Invoice",
                                            "reference_name": ["in", list(poids)],
                                            "docstatus": 1},
                                   fields=["parent", "reference_name", "allocated_amount"],
                                   limit_page_length=0)
        pieces_fact = {p.name: p for p in frappe.get_all(
            "Payment Entry", filters={"name": ["in", list({r.parent for r in refs_fact})],
                                      "docstatus": 1},
            fields=["name", "mode_of_payment", "paid_to", "posting_date", "reference_no"],
            limit_page_length=0)} if refs_fact else {}
        for r in refs_fact:
            piece = pieces_fact.get(r.parent)
            if not piece:
                continue
            repartition = poids[r.reference_name]
            total_poids = sum(repartition.values()) or 1.0
            for so, part in repartition.items():
                if so not in noms or r.parent in deja[so]:
                    continue        # deja comptee par sa reference directe a la commande
                montant = flt(flt(r.allocated_amount) * part / total_poids, PRECISION)
                if montant:
                    reglements[so].append(_ligne(r.parent, piece, montant,
                                                 via=r.reference_name))

    # Un avoir n'est pas un ajustement de bilan. Novembre 2026 : le crédit de
    # 78 DT de JV-01111 règle une part de SO-04839 sans encaissement bancaire.
    from bank_retenue_sync.partenaire.ecriture import COMPTE_DEBITEURS, COMPTE_PARTENAIRE

    credits = frappe.get_all("Journal Entry Account",
                            filters={"reference_type": "Sales Order",
                                     "reference_name": ["in", noms], "docstatus": 1,
                                     "account": COMPTE_DEBITEURS, "party": CLIENT,
                                     "credit_in_account_currency": [">", 0]},
                            fields=["parent", "reference_name", "credit_in_account_currency"],
                            limit_page_length=0)
    parents = list({l.parent for l in credits})
    journaux = {j.name: j for j in frappe.get_all(
        "Journal Entry", filters={"name": ["in", parents], "docstatus": 1},
        fields=["name", "mode_of_payment", "posting_date"], limit_page_length=0)} if parents else {}
    bilans = {l.parent for l in frappe.get_all(
        "Journal Entry Account", filters={"parent": ["in", parents], "docstatus": 1,
                                          "account": COMPTE_PARTENAIRE},
        fields=["parent"], limit_page_length=0)} if parents else set()
    credits_par_commande = defaultdict(list)
    for l in credits:
        j = journaux.get(l.parent)
        if not j:
            continue
        nature = "bilan" if l.parent in bilans else (
            "avoir" if j.mode_of_payment == "Avoir client" else "credit")
        credits_par_commande[l.reference_name].append({
            "journal_entry": l.parent, "montant": flt(l.credit_in_account_currency, PRECISION),
            "mode": {"bilan": "Ajustement bilan", "avoir": "Avoir client",
                     "credit": "Crédit comptable"}[nature], "nature": nature,
            "date": str(j.posting_date or ""), "paye": False})

    out = []
    for o in ordres:
        lignes = reglements.get(o.name, [])
        encaisse = flt(sum(l["montant"] for l in lignes if l["paye"]), PRECISION)
        du = flt(sum(l["montant"] for l in lignes if not l["paye"]), PRECISION)
        dette = flt(sum(l["montant"] for l in lignes
                        if l["mode"] == MODE_DETTE and l["compte"] == COMPTE_DETTES), PRECISION)
        pertes = flt(sum(l["montant"] for l in lignes if l["mode"] == MODE_PERTE), PRECISION)
        credits_commande = credits_par_commande[o.name]
        credit_total = flt(sum(l["montant"] for l in credits_commande), PRECISION)
        bilan = [l for l in credits_commande if l["nature"] == "bilan"]
        avoirs = [l for l in credits_commande if l["nature"] == "avoir"]
        out.append({
            "sales_order": o.name,
            "date": str(o.transaction_date or ""),
            "statut": o.status,
            "total": flt(o.grand_total, PRECISION),
            "encaisse": encaisse,
            "non_paye": du,
            "dette": dette,
            "restant": max(0.0, flt(flt(o.grand_total, PRECISION) - encaisse
                                     - credit_total - pertes, PRECISION)),
            "reglements": lignes + credits_commande,
            "diminue_bilan": flt(sum(l["montant"] for l in bilan), PRECISION),
            "pieces_bilan": list(dict.fromkeys(l["journal_entry"] for l in bilan)),
            "avoir_utilise": flt(sum(l["montant"] for l in avoirs), PRECISION),
            "pieces_avoir": list(dict.fromkeys(l["journal_entry"] for l in avoirs)),
        })
    return out


def reglements_payes(commandes_: list) -> list:
    """[(payment_entry, commande, montant)] : l'argent RECU sur ces commandes depuis l'ancrage.

    C'est ce que l'enregistrement du mois retire de sa base (`base_dette`), et ce que le consolide
    met de cote tant que le mois n'est pas enregistre (`en_attente`) : une seule regle pour les deux.
    """
    from bank_retenue_sync.partenaire.amorce import DEPUIS

    out = []
    for c in commandes_ or []:
        for r in c.get("reglements") or []:
            if (r.get("paye") and r.get("payment_entry")
                    and (not r.get("date") or r["date"] >= DEPUIS)):
                out.append((r["payment_entry"], c.get("sales_order"), flt(r["montant"])))
    return out


def en_attente(apres: str, jusqu_a: str | None = None) -> dict:
    """L'argent recu pour des commandes de mois PAS ENCORE ENREGISTRES (apres `apres`, jusqu'au
    mois courant). -> {payment_entry: {"montant", "commandes": [...], "mois": [...]}}.

    ⚠️ SANS CELA, IL ERRE SUR LES VIEILLES ECHEANCES. Le consolide impute tout reglement sur la
    plus ancienne echeance ouverte ; un reglement de commande du mois en cours (11 DT d'un envoi
    Aramex le 09/12/2026) eteignait donc une echeance de novembre — et le reste d'un report y
    apparaissait (« −10,716 ») — jusqu'a l'enregistrement de decembre, qui le retire de sa base.
    Mis de cote des maintenant, il ne bouge plus quand le mois s'enregistre.
    """
    fin = periode.normaliser(jusqu_a) if jusqu_a else periode.courant()
    out = {}
    if not apres or apres >= fin:
        return out
    mois = apres
    while mois < fin:
        mois = periode.cle(*periode.suivant(*periode.eclater(mois)))
        for nom, commande, montant in reglements_payes(commandes(mois)):
            e = out.setdefault(nom, {"montant": 0.0, "commandes": [], "mois": []})
            e["montant"] = flt(e["montant"] + montant, PRECISION)
            if commande not in e["commandes"]:
                e["commandes"].append(commande)
            if mois not in e["mois"]:
                e["mois"].append(mois)
    return out


def base_dette(commandes_: list) -> dict:
    """La dette à étaler avant bilan et les règlements qu'elle a déjà déduits.

    Les crédits de bilan sont réintégrés car l'ajustement vient ensuite. Les
    avoirs commerciaux restent déduits. Les versements seront exclus une seule
    fois du consolidé, à hauteur de leur allocation sur ces commandes.
    """
    deduits = defaultdict(float)
    for nom, _commande, montant in reglements_payes(commandes_):
        deduits[nom] += montant
    return {
        "base_sur_dette": True,
        "base_echeancier": flt(sum(flt(c.get("dette")) + flt(c.get("diminue_bilan"))
                                    for c in commandes_), PRECISION),
        "reglements_deduits": [{"payment_entry": nom, "montant": flt(montant, PRECISION)}
                                for nom, montant in sorted(deduits.items())],
    }


def tableau(mois: str) -> dict:
    """Tout ce que l'onglet affiche pour un mois. -> dict."""
    mois = periode.normaliser(mois)
    debut, fin = periode.bornes(mois)
    annee, numero = periode.eclater(mois)

    bilan = _bilan(mois)
    if bilan is None:
        return {"mois": mois, "libelle": periode.libelle(mois),
                "periode": {"debut": debut, "fin": fin}, "disponible": False,
                "message": "Le bilan (customization_app.bilan_vente) n'est pas disponible sur ce bench."}

    aqua = _section(bilan, "aqua_world")
    partenaire = _section(bilan, "economiq")

    # ⚠️ LE MOIS ENREGISTRE FAIT FOI SUR LE BILAN RECALCULE. Une fois le mois arrete, son
    # echeancier a ete communique au partenaire : le recalculer parce qu'une piece est arrivee
    # depuis changerait un montant deja annonce. On lit donc ce qui est en base et on ne
    # recalcule que ce qui ne l'est pas encore.
    from bank_retenue_sync.partenaire import historique

    enregistre = historique.lire(mois)
    charges_libres = (enregistre or {}).get("charges") or []
    total_charges = flt(sum(c["montant"] for c in charges_libres), PRECISION)

    if enregistre and enregistre["valide"]:
        aqua, partenaire = enregistre["bilan"]["aqua"], enregistre["bilan"]["partenaire"]

    liste_commandes = commandes(mois)
    total_commandes = flt(sum(c["total"] for c in liste_commandes), PRECISION)
    base = base_dette(liste_commandes)
    solde = echeancier.solde_net(aqua["benefice"], partenaire["benefice"])
    ajustement = echeancier.ajustement(aqua["benefice"], partenaire["benefice"], total_charges)

    # ⚠️ L'ECRITURE DE BILAN PRIME SUR LE CALCUL. Sa ligne d'equilibre au debiteur est le meme
    # ajustement, mais assise sur les achats reels ; le calcul, lui, repose sur des achats
    # sous-evalues tant que `tabItem Price` est vide. Juin 2026 : 389,450 contre 652,000.
    from bank_retenue_sync.partenaire import ecriture as M_ecriture

    piece = M_ecriture.lire(mois)
    ajustement_calcule = ajustement
    if piece:
        ajustement = piece["ajustement"]

    if enregistre:
        total_commandes = enregistre["total_commandes"]
        base = {"base_sur_dette": bool(enregistre.get("base_sur_dette")),
                "base_echeancier": enregistre.get("base_echeancier", total_commandes),
                "reglements_deduits": enregistre.get("reglements_deduits") or []}
        solde = enregistre["solde_net"]
        ajustement = enregistre["ajustement"]
    if enregistre:
        versements = [{"date": e["date"], "montant": e["montant"], "note": e["note"],
                       "deduit": e["deduit"], "statut": e["statut"], "paye": e["paye"],
                       "reste": e["reste"]} for e in enregistre["echeances"]]
        report = enregistre["report"]
    else:
        versements, report = echeancier.ajuster(
            echeancier.brut(base["base_echeancier"], annee, numero), ajustement)

    return {
        "mois": mois,
        "libelle": periode.libelle(mois),
        "periode": {"debut": debut, "fin": fin},
        "disponible": True,
        "client": CLIENT,
        "bilan": {"aqua": aqua, "partenaire": partenaire},
        "charges_libres": charges_libres,
        "total_charges": total_charges,
        "total_commandes": total_commandes,
        **base,
        "solde_net": solde,
        "ajustement": ajustement,
        "ajustement_calcule": ajustement_calcule,
        "ecriture": piece,
        "echeancier": versements,
        "report": report,
        # Un ajustement negatif ne reduit pas l'echeancier : il forme la DETTE BILAN, une echeance
        # a part, due par Economiq a la fin du mois suivant (`echeancier.dette_bilan`).
        "dette_bilan": echeancier.dette_bilan(ajustement, mois),
        "regle_bilan": _regle_bilan(bilan),
        "enregistre": bool(enregistre),
        "valide": bool((enregistre or {}).get("valide")),
        "journal_entry": (enregistre or {}).get("journal_entry"),
        "manquants": historique.continuite(mois),
        "commandes": liste_commandes,
        "totaux_commandes": {
            "nombre": len(liste_commandes),
            "total": flt(sum(c["total"] for c in liste_commandes), PRECISION),
            "encaisse": flt(sum(c["encaisse"] for c in liste_commandes), PRECISION),
            "non_paye": flt(sum(c["non_paye"] for c in liste_commandes), PRECISION),
            "dette": flt(sum(c["dette"] for c in liste_commandes), PRECISION),
            "avoir_utilise": flt(sum(c["avoir_utilise"] for c in liste_commandes), PRECISION),
            "diminue_bilan": flt(sum(c["diminue_bilan"] for c in liste_commandes), PRECISION),
            "restant": flt(sum(c["restant"] for c in liste_commandes), PRECISION),
        },
    }
