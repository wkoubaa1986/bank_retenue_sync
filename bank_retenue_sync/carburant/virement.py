"""Cartes carburant Total : le lien avec l'identification bancaire (demande du 22/12/2026).

CONSTAT
-------
Tant que la recharge se payait par carte Zitouna sur le portail, le relevé disait « PAIEMENT INTERNET … TOTAL
TUNISI » et la dépense récurrente `recharge_carte_total` la passait seule sur « Carte Total - A&S », que la facture
mensuelle de Total vient ensuite vider. En décembre 2026 le mode de paiement a changé et le relevé ne dit plus
« TOTAL » : « VIR TN AUTRE BQ » (virement Zitouna du 12/12, 600), « Virement tunisie autre banque MYBT… » (BIAT),
« REGLEMENT CB … STE ALMERIA » (carte à la station, 400 et 300). Les trois recharges ont été saisies à la main en
dépense de caisse, donc en « Frais de Déplacement » : le carburant sera compté une seconde fois à la facture.

CE QUE FAIT CE MODULE
---------------------
1. UN VIREMENT ÉMIS EST UNE RECHARGE QUAND LE PORTAIL LE DIT. La preuve est la demande de recharge « Virement »
   déposée chez Total : même montant au millime, virement sorti dans les jours autour de la demande (le virement
   précède la demande, la banque le date parfois deux jours après). Un seul virement candidat pour la demande et une
   seule demande pour le virement, sinon on ne tranche pas. Alors, pour les DEUX banques :
       Dr  Carte Total - A&S        montant
       Cr  la banque débitée        montant
   L'écriture cite la référence bancaire : c'est par elle que la classification de Zitouna comme celle de la BIAT
   la rattachent au mouvement au passage suivant. Jamais par le montant seul : 300 ou 700 sont aussi des salaires.
2. UNE RECHARGE DÉJÀ SAISIE EN CHARGE SE CORRIGE D'UN GESTE. Repérée par la demande du portail (son virement est
   rattaché à une pièce qui ne touche pas « Carte Total ») ou par les mots de la dépense de caisse (« recharge /
   charge carte … Total »). La pièce d'origine reste INTACTE (pièces jointes, lien au relevé) ; l'écriture de
   reclassement défait ses débits et les porte sur « Carte Total - A&S ». Geste humain, jamais automatique.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta

import frappe

COMPTE_CARTE = "Carte Total - A&S"
#: Référence (`cheque_no`) de l'écriture d'une recharge : le gabarit de la dépense récurrente `recharge_carte_total`.
PREFIXE_RECHARGE = "Recharge Carte Total "
#: Référence de l'écriture de reclassement, suivie du nom de la pièce corrigée : n'existe qu'une fois par pièce.
PREFIXE_RECLASSEMENT = "Recharge Total reclassée — "
#: Le virement sort au plus tôt tant de jours AVANT la demande du portail, et paraît au relevé au plus tard tant APRÈS.
JOURS_AVANT, JOURS_APRES = 7, 5
TOLERANCE = 0.005
#: Profondeur de recherche des recharges saisies en charge.
PROFONDEUR_JOURS = 120
ETATS_ECHEC = ("annulee", "refusee", "doublon", "erreur paiement")


def _m(valeur) -> float:
    try:
        return round(float(valeur or 0), 3)
    except (TypeError, ValueError):
        return 0.0


def _jour(valeur) -> date | None:
    if isinstance(valeur, datetime):
        return valeur.date()
    if isinstance(valeur, date):
        return valeur
    try:
        return datetime.strptime(str(valeur or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _plat(texte) -> str:
    """Minuscules sans accents, pour comparer des mots saisis à la main."""
    brut = unicodedata.normalize("NFKD", str(texte or ""))
    return "".join(c for c in brut if not unicodedata.combining(c)).lower()


def reference_normalisee(reference) -> str:
    """« FT26349000409028\\TN1 » (BIAT) -> « FT26349000409028 ». Même règle que `bank.bascule`."""
    return re.split(r"[\\/|\s]", str(reference or "").strip().upper(), maxsplit=1)[0]


# ── Règles pures ─────────────────────────────────────────────────────────────

def demandes_par_virement(recharges: list) -> list:
    """Les demandes de recharge payées par VIREMENT, une ligne par demande. `recharges` : lignes de
    `BRS Recharge Carte Carburant`. Une demande refusée ou annulée n'attend aucun virement."""
    par_demande = {}
    for r in recharges or []:
        if "virement" not in _plat(r.get("mode")) or not r.get("demande"):
            continue
        if _plat(r.get("etat_demande")) in ETATS_ECHEC:
            continue
        d = par_demande.setdefault(str(r["demande"]), {"demande": str(r["demande"]), "date": _jour(r.get("date_demande")),
                                                        "total": 0.0, "annonce": _m(r.get("total_demande")), "cartes": []})
        d["total"] = _m(d["total"] + _m(r.get("montant")))
        d["cartes"].append(str(r.get("carte") or ""))
    for d in par_demande.values():
        # Le total PAYÉ fait foi quand le portail le donne (il porte les frais éventuels).
        d["total"] = d.pop("annonce") or d["total"]
    return sorted((d for d in par_demande.values() if d["date"] and d["total"] > 0), key=lambda d: d["date"])


def _candidat(demande: dict, m: dict) -> bool:
    jour = _jour(m.get("date"))
    return bool(jour and abs(_m(m.get("debit")) - demande["total"]) <= TOLERANCE
                and demande["date"] - timedelta(days=JOURS_AVANT) <= jour <= demande["date"] + timedelta(days=JOURS_APRES))


def apparier(demandes: list, mouvements: list) -> list:
    """Chaque demande face aux virements émis des deux banques. -> [{demande, statut, mouvement?, candidats?}]
    statuts : `apparie`, `attend` (aucun virement vu), `ambigu` (on ne tranche pas).

    ON VIRE CARTE PAR CARTE (décision du 22/12/2026) : deux cartes rechargées de 300 le même jour donnent deux
    demandes et deux virements du même montant. Chacun pourrait répondre à l'autre, mais l'écriture est la même
    quel que soit le couple (Dr Carte Total / Cr banque, par virement) : autant de virements que de demandes dans le
    groupe, on les marie dans l'ordre des dates. Un virement de plus ou de moins (un salaire du même montant, une
    demande sans son virement) et tout le groupe reste `ambigu`."""
    demandes, mouvements = list(demandes or []), list(mouvements or [])
    possibles = {d["demande"]: [m for m in mouvements if _candidat(d, m)] for d in demandes}
    # Groupes reliés par au moins une candidature (une demande et un virement qui peuvent se répondre).
    groupe_de, groupes = {}, []
    for d in demandes:
        if not possibles[d["demande"]]:
            continue
        cles = {("d", d["demande"])} | {("m", m["cle"]) for m in possibles[d["demande"]]}
        touches = [g for g in groupes if g & cles]
        fusion = set(cles).union(*touches) if touches else set(cles)
        groupes = [g for g in groupes if g not in touches] + [fusion]
    for g in groupes:
        for cle in g:
            groupe_de[cle] = g
    par_cle = {m["cle"]: m for m in mouvements}
    maries = {}
    for g in groupes:
        ds = sorted((d for d in demandes if ("d", d["demande"]) in g), key=lambda d: (d["date"], d["demande"]))
        ms = sorted((par_cle[c] for t, c in g if t == "m"), key=lambda m: (str(m.get("date")), str(m["cle"])))
        if len(ds) == len(ms) and all(_candidat(d, m) for d, m in zip(ds, ms)):
            maries.update({d["demande"]: m for d, m in zip(ds, ms)})
    out = []
    for d in demandes:
        if not possibles[d["demande"]]:
            out.append({"demande": d, "statut": "attend"})
        elif d["demande"] in maries:
            out.append({"demande": d, "statut": "apparie", "mouvement": maries[d["demande"]]})
        else:
            out.append({"demande": d, "statut": "ambigu",
                        "candidats": sorted(c for t, c in groupe_de[("d", d["demande"])] if t == "m")})
    return out


def est_candidat(mouvement: dict, piece: dict | None) -> bool:
    """Un virement déjà expliqué par AUTRE CHOSE (un salaire, un ordre de paiement, un fournisseur) ne répond à
    aucune demande de recharge. Restent candidats : le virement sans pièce, celui dont la pièce touche « Carte
    Total », et celui qu'une dépense de caisse explique (c'est là qu'une recharge se saisit par erreur)."""
    if not mouvement.get("document_name"):
        return True
    if mouvement.get("document_type") != "Journal Entry" or not piece:
        return False
    return touche_la_carte(piece) or str(piece.get("cheque_no") or "").startswith(("Dépense caisse — ", PREFIXE_RECHARGE))


def touche_la_carte(piece: dict) -> bool:
    return any(l.get("account") == COMPTE_CARTE for l in piece.get("lignes") or [])


def parle_d_une_recharge(piece: dict) -> bool:
    """Les mots d'une dépense de caisse qui est en fait une recharge de carte Total : « Recharge de carte carburant
    TotalEnergies », « Charge carte TOTAL », « Chargement carte Total ». Un plein payé à la station n'en parle pas."""
    texte = _plat((piece.get("cheque_no") or "") + " " + (piece.get("remark") or ""))
    return bool(re.search(r"\btotal(energies)?\b", texte)) and bool(re.search(
        r"\b(re)?charge(ment)?s?\s+(?:(?:de|des|du|la|les)\s+)*cartes?\b(?!\s+(grise|technologique|bancaire))", texte))


def lignes_recharge(montant: float, compte_banque: str, centre: str = None) -> list:
    return [{"account": compte_banque, "credit": _m(montant)},
            {"account": COMPTE_CARTE, "debit": _m(montant), "cost_center": centre}]


def lignes_reclassement(piece: dict, comptes_banque: list) -> list:
    """Défait les DÉBITS de la pièce (charge, TVA éventuelle : une recharge n'a ni l'une ni l'autre) et porte leur
    total sur « Carte Total ». Le crédit de la banque n'est pas touché. Refuse une pièce qui n'est pas une simple
    sortie de banque."""
    lignes = piece.get("lignes") or []
    debits = [l for l in lignes if _m(l.get("debit")) > 0]
    credits = [l for l in lignes if _m(l.get("credit")) > 0]
    if not debits or len(credits) != 1 or credits[0].get("account") not in comptes_banque:
        raise ValueError("%s n'est pas une sortie de banque simple : à corriger à la main" % piece.get("name"))
    if touche_la_carte(piece) or any(l.get("account") in comptes_banque for l in debits):
        raise ValueError("%s touche déjà « Carte Total » ou débite une banque : rien à reclasser" % piece.get("name"))
    total = _m(sum(_m(l["debit"]) for l in debits))
    return ([{"account": COMPTE_CARTE, "debit": total, "cost_center": debits[0].get("cost_center")}]
            + [{"account": l["account"], "credit": _m(l["debit"]), "cost_center": l.get("cost_center")} for l in debits])


# ── Avec le site ─────────────────────────────────────────────────────────────

def _comptes() -> dict:
    from bank_retenue_sync.bank import bascule
    return bascule.comptes()


def _mouvements(depuis) -> list:
    """Les virements émis des deux banques (règle `virement_emis`), depuis `depuis`."""
    return frappe.get_all("BRS Bank Movement",
                          filters={"debit": [">", 0], "regle": "virement_emis", "date": [">=", depuis]},
                          fields=["name as cle", "banque", "date", "reference", "debit", "operation", "statut",
                                  "document_type", "document_name", "ignore_manuel"],
                          order_by="date asc", limit_page_length=0)


def _virements_candidats(depuis) -> list:
    """Les virements émis qui peuvent répondre à une demande de recharge (`est_candidat`)."""
    out = []
    for m in _mouvements(depuis):
        piece = _piece(m["document_name"]) if m.get("document_type") == "Journal Entry" and m.get("document_name") else None
        if est_candidat(m, piece):
            out.append(m)
    return out


def _demandes(depuis) -> list:
    return demandes_par_virement(frappe.get_all(
        "BRS Recharge Carte Carburant", filters={"date_demande": [">=", depuis]},
        fields=["demande", "carte", "date_demande", "mode", "montant", "etat", "etat_demande", "total_demande"],
        limit_page_length=0))


def _piece(nom: str) -> dict | None:
    je = frappe.db.get_value("Journal Entry", nom, ["name", "posting_date", "docstatus", "cheque_no", "user_remark",
                                                    "company"], as_dict=True)
    if not je:
        return None
    je["remark"] = je.pop("user_remark")
    je["lignes"] = frappe.get_all("Journal Entry Account", filters={"parent": nom},
                                  fields=["account", "debit", "credit", "cost_center"], order_by="idx")
    return je


def _reclassements() -> dict:
    """{pièce corrigée: écriture de reclassement} (brouillon ou validée)."""
    return {e.cheque_no[len(PREFIXE_RECLASSEMENT):]: e.name
            for e in frappe.get_all("Journal Entry", filters={"cheque_no": ["like", PREFIXE_RECLASSEMENT + "%"],
                                                              "docstatus": ["<", 2]}, fields=["name", "cheque_no"])}


def situation(maintenant: datetime | None = None) -> dict:
    """Où en est chaque recharge par virement, et les recharges comptées en charge. Lecture seule.
    -> {"virements": [{demande, date, total, statut, banque?, mouvement?, piece?}], "a_reclasser": [{piece, date,
        montant, compte, libelle, source}]}"""
    maintenant = maintenant or frappe.utils.now_datetime()
    depuis = (maintenant - timedelta(days=PROFONDEUR_JOURS)).date()
    reclasses = _reclassements()
    virements, a_reclasser, vues = [], [], set()
    for a in apparier(_demandes(depuis), _virements_candidats(depuis - timedelta(days=JOURS_AVANT))):
        d, m = a["demande"], a.get("mouvement")
        ligne = {"demande": d["demande"], "date": d["date"], "total": d["total"], "statut": a["statut"]}
        if m:
            ligne.update(banque=m["banque"], mouvement=m["cle"], reference=m["reference"], date_banque=m["date"])
            piece = _piece(m["document_name"]) if m.get("document_type") == "Journal Entry" and m.get("document_name") else None
            if not m.get("document_name"):
                # L'écriture peut exister depuis le dernier passage sans que la banque l'ait encore rattachée.
                faite = frappe.db.get_value("Journal Entry", {"docstatus": ["<", 2],
                                            "cheque_no": PREFIXE_RECHARGE + reference_normalisee(m["reference"])}, "name")
                ligne.update(statut="comptabilisee", piece=faite) if faite else ligne.update(statut="a_comptabiliser")
            elif piece and (touche_la_carte(piece) or piece["name"] in reclasses):
                ligne.update(statut="comptabilisee", piece=reclasses.get(piece["name"]) or piece["name"])
            elif piece:
                ligne.update(statut="en_charge", piece=piece["name"])
                a_reclasser.append(_a_reclasser(piece, "la demande %s du portail (virement %s)" % (d["demande"], m["banque"])))
                vues.add(piece["name"])
            else:
                ligne.update(statut="autre_piece", piece=m["document_name"])
        virements.append(ligne)
    # Les recharges faites à la station (carte bancaire) n'ont pas de demande sur le portail : les mots de la dépense.
    for nom in frappe.get_all("Journal Entry", pluck="name", limit_page_length=0, order_by="posting_date asc", filters={
            "docstatus": 1, "posting_date": [">=", depuis], "cheque_no": ["like", "Dépense caisse — %"],
            "user_remark": ["like", "%total%"]}):
        if nom in vues or nom in reclasses:
            continue
        piece = _piece(nom)
        if piece and parle_d_une_recharge(piece) and not touche_la_carte(piece):
            a_reclasser.append(_a_reclasser(piece, "les mots de la dépense"))
    a_reclasser.sort(key=lambda x: str(x["date"]))
    return {"virements": virements, "a_reclasser": a_reclasser}


def _a_reclasser(piece: dict, source: str) -> dict:
    debits = [l for l in piece["lignes"] if _m(l.get("debit")) > 0]
    return {"piece": piece["name"], "date": piece["posting_date"], "montant": _m(sum(_m(l["debit"]) for l in debits)),
            "compte": ", ".join(sorted({l["account"] for l in debits})), "source": source,
            "libelle": (piece.get("remark") or "").split("\n")[0][:120]}


def comptabiliser(insert: bool = True, maintenant: datetime | None = None) -> list:
    """Le passage automatique : chaque virement émis qu'une demande « Virement » du portail désigne, et qu'aucune
    pièce n'explique encore, reçoit son écriture Dr Carte Total / Cr banque. -> bilan [{demande, statut, je?}]."""
    from bank_retenue_sync.expenses import engine, journal, ordres

    maintenant = maintenant or frappe.utils.now_datetime()
    depuis = (maintenant - timedelta(days=PROFONDEUR_JOURS)).date()
    comptes, bilan = _comptes(), []
    regles = engine.load_rules()
    en_attente = ordres.ordres_en_attente()
    for a in apparier(_demandes(depuis), _virements_candidats(depuis - timedelta(days=JOURS_AVANT))):
        m, d = a.get("mouvement"), a["demande"]
        if a["statut"] != "apparie" or m.get("document_name") or m.get("ignore_manuel"):
            continue
        ref = reference_normalisee(m["reference"])
        cle = PREFIXE_RECHARGE + ref
        ligne = {"demande": d["demande"], "mouvement": m["cle"], "banque": m["banque"], "montant": _m(m["debit"])}
        try:
            if len(ref) < 6 or not comptes.get(m["banque"]):
                bilan.append({**ligne, "statut": "ignore", "raison": "référence bancaire ou compte de banque manquant"})
                continue
            deja = frappe.db.get_value("Journal Entry", {"cheque_no": cle, "docstatus": ["<", 2]}, "name")
            if deja:
                bilan.append({**ligne, "statut": "deja", "je": deja})
                continue
            reserve = ordres.ordre_en_attente_pour(m, ordres=en_attente)
            concurrentes = [r["cle"] for r in regles if engine.rule_matches(r, m)[0]] if m["banque"] == "Zitouna" else []
            if reserve or concurrentes:
                # Un salaire de 700 par virement a le même visage : ni l'un ni l'autre ne passe tout seul.
                bilan.append({**ligne, "statut": "ambigu", "raison": "attendu aussi par " + (
                    "l'ordre de paiement %s" % reserve.get("name") if reserve else ", ".join(concurrentes))})
                continue
            societe = journal._company_of(COMPTE_CARTE)
            centre = frappe.db.get_value("Company", societe, "cost_center")
            je = journal.build_journal_entry(
                societe, m["date"], lignes_recharge(m["debit"], comptes[m["banque"]], centre),
                remark="%s\nRéf. banque %s\nDemande de recharge n° %s du portail TotalEnergies (virement %s)" % (
                    cle, ref, d["demande"], m["banque"]),
                cheque_no=cle, cheque_date=m["date"], mode_of_payment="Virement")
            if insert:
                je.insert(ignore_permissions=True)
                if journal._auto_submit_enabled():
                    je.submit()
            bilan.append({**ligne, "statut": "cree", "je": je.name if insert else "(essai)"})
        except Exception:
            frappe.log_error(title="Recharge Total : virement %s" % m["cle"], message=frappe.get_traceback())
            bilan.append({**ligne, "statut": "erreur"})
    return bilan


def reclasser(nom: str, par: str = None, insert: bool = True):
    """Le bouton « Corriger » : l'écriture de reclassement d'UNE dépense qui était une recharge. Idempotente."""
    from bank_retenue_sync.expenses import journal

    cle = PREFIXE_RECLASSEMENT + nom
    deja = frappe.db.get_value("Journal Entry", {"cheque_no": cle, "docstatus": ["<", 2]}, "name")
    if deja:
        return frappe.get_doc("Journal Entry", deja)
    piece = _piece(nom)
    if not piece or int(piece["docstatus"]) != 1:
        frappe.throw("%s n'est pas une écriture validée." % nom)
    try:
        lignes = lignes_reclassement(piece, list(_comptes().values()))
    except ValueError as e:
        frappe.throw(str(e))
    remarque = ("%s\nRecharge de carte carburant Total saisie en charge : portée sur « %s », que la facture mensuelle "
                "de Total vient solder. La pièce %s reste intacte.%s" % (cle, COMPTE_CARTE, nom,
                                                                         ("\nCorrigé par " + par) if par else ""))
    je = journal.build_journal_entry(piece["company"], piece["posting_date"], lignes, remark=remarque,
                                     cheque_no=cle, cheque_date=piece["posting_date"])
    if insert:
        je.insert(ignore_permissions=True)
        je.submit()                                     # geste humain : validée tout de suite
        frappe.get_doc("Journal Entry", nom).add_comment(
            "Comment", "Recharge de carte Total : charge reclassée sur « %s » par %s." % (COMPTE_CARTE, je.name))
    return je
