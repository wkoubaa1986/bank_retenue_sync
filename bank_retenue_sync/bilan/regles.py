"""Bilan annuel — règles pures (demande du 27/12/2026). Aucune base ici : tout se teste hors site.

Trois sujets, un par onglet de l'écran :

* VENTES / ACHATS : chaque règlement rattaché à une facture est rangé dans une colonne (espèces, chèque, traite,
  virement, carte, retenue à la source, avoir, écriture) et reçoit un état — encaissé, en attente, impayé, dette.
  Règles du propriétaire : une perte de non-paiement se lit comme des espèces ; une « dette non payée » n'est pas
  un paiement.
* DÉPENSES : une écriture de charge est répartie selon le compte qui l'a payée (espèces, banque, carte, à payer).
* STOCK : un stock « d'après les factures » — stock initial fourni, entrées = lignes des factures d'achat, sorties =
  lignes des factures de vente (un ensemble sort par ses composants), valeur au coût moyen des factures d'achat.
  Une facture d'import peut être ramenée à un montant retenu : toutes ses lignes prennent le même coefficient.
"""
from __future__ import annotations

import math
import re
import unicodedata
import zlib

# Règle du propriétaire (28/12/2026) : dans une VENTE un avoir compte comme des espèces — pas de colonne « avoir ».
COLONNES_VENTE = ("especes", "cheque", "traite", "virement", "carte", "retenue", "autre")
COLONNES_ACHAT = ("especes", "cheque", "traite", "virement", "carte", "retenue", "avoir", "ecriture")
# Les mêmes colonnes, dans le même ordre, que les factures d'achat (demande du propriétaire, 28/12/2026).
SOURCES_DEPENSE = ("virement", "cheque", "especes", "traite", "retenue", "ecriture", "carte", "a_payer")
ETATS = ("encaisse", "en_attente", "impaye", "dette")

# Comptes reconnus par leur nom, sans le suffixe de la société (« Chèques - A&S » → « cheques »).
COMPTES_DETTE = ("dettes", "livraison aramex")
COMPTES_ATTENTE = ("cheques", "traite bancaire", "cartes a encaisser", "economiq aqua solution")
# Règle du propriétaire (28/12/2026) : des espèces encaissées par le partenaire sont des espèces, ici comme dans la
# page Caisse Espèces.
COMPTE_PARTENAIRE = "economiq aqua solution"
COMPTES_IMPAYE = ("cheques sans provision", "traite bancaire sans provision")
COMPTES_PERTE = ("perte de non paiement",)
COMPTES_CARTE = ("carte technologique", "carte total")
# Règles du propriétaire : ces comptes de charge n'entrent pas dans les dépenses du bilan. « Dépenses non déclarées »
# (28/12/2026) ; « TVA collectee » et « Timbre Fiscal » (29/12/2026) : la TVA et le timbre encaissés sur les factures
# puis reversés à l'État à la déclaration mensuelle ne sont pas des charges, ventes et achats étant comptés hors taxe.
COMPTES_HORS_DEPENSES = ("depenses non declarees", "tva collectee", "timbre fiscal")


def resultat(ventes_ht: float, achats_ht: float, depenses_ht: float, stock_initial: float, stock_final: float,
             ecarts_hors_resultat: float = 0.0) -> dict:
    """Bénéfice ou perte de l'année : ventes − achats − dépenses + variation de stock (stock final − stock initial).

    Un stock qui monte : des achats pas encore vendus, le résultat monte d'autant ; un stock qui baisse : l'inverse.
    `ecarts_hors_resultat` : la part des écarts d'inventaire (trouvés − manquants, au coût moyen) que le propriétaire
    a choisi de ne pas compter — elle est dans le stock final, on la retire de la variation.
    """
    avant = float(ventes_ht) - float(achats_ht) - float(depenses_ht)
    hors = float(ecarts_hors_resultat or 0)
    variation = float(stock_final) - float(stock_initial) - hors
    return {"avant_stock": round(avant, 3), "variation": round(variation, 3), "resultat": round(avant + variation, 3),
            "ecarts_hors_resultat": round(hors, 3)}

CENTIME = 0.0005


def sans_accent(texte) -> str:
    t = unicodedata.normalize("NFKD", str(texte or ""))
    return "".join(c for c in t if not unicodedata.combining(c)).lower().strip()


def nom_compte(compte) -> str:
    """« Chèques sans provision - A&S » → « cheques sans provision » (espaces réduits)."""
    nom = str(compte or "").rsplit(" - ", 1)[0] if " - " in str(compte or "") else str(compte or "")
    return re.sub(r"\s+", " ", sans_accent(nom))


# Règle du propriétaire (28/12/2026) : ce qu'il paie lui-même, de son compte en euros ou de Revolut, n'est pas de
# l'argent sorti de la société — retiré des dépenses, et de la valeur d'une facture d'import tant qu'il n'a pas coché
# lui-même les postes à ne pas compter (`postes_exclus`).
COMPTES_PERSONNELS = ("compte wassim euros", "revolut")


def est_personnel(compte) -> bool:
    """Un compte du propriétaire lui-même : « Compte Wassim Euros - A&S », « Revolut - A&S »."""
    return nom_compte(compte) in COMPTES_PERSONNELS


def postes_exclus(postes: list, choix, est_import: bool) -> set:
    """Les postes d'une facture d'achat qui ne comptent pas dans sa valeur : {id}.

    `postes` : [{"id", "compte", "montant", "tva"}] — ce qui a réglé la facture, ligne par ligne. `choix` : la liste
    que le propriétaire a cochée et enregistrée (elle fait foi, même vide), ou None s'il n'a rien enregistré : alors,
    pour une facture d'import seulement, ce qu'il a payé lui-même (`est_personnel`).
    """
    if choix is not None:
        return {str(i) for i in choix} & {p["id"] for p in postes}
    if not est_import:
        return set()
    return {p["id"] for p in postes if est_personnel(p.get("compte"))}


def retrait(postes: list, ids) -> tuple:
    """Ce que les postes exclus retirent de la facture : (total, dont TVA)."""
    total = sum(float(p["montant"]) for p in postes if p["id"] in ids)
    tva = sum(float(p["montant"]) for p in postes if p["id"] in ids and p.get("tva"))
    total = max(total, 0.0)
    return round(total, 3), round(max(min(tva, total), 0.0), 3)


def retirer_personnel(ht: float, tva: float, parts: dict) -> tuple:
    """Retire d'une dépense la part payée par le propriétaire lui-même : (ht, tva, parts sans « perso », retiré).

    `parts` : {source: montant} du TTC de la dépense. Le hors taxe et la TVA baissent dans la même proportion.
    """
    ht, tva = float(ht or 0), float(tva or 0)
    reste = {s: m for s, m in parts.items() if s != "perso"}
    retire, ttc = float(parts.get("perso") or 0), ht + tva
    if retire <= CENTIME or ttc <= CENTIME:
        return ht, tva, reste, 0.0
    retire = min(retire, ttc)
    garde = (ttc - retire) / ttc
    return round(ht * garde, 3), round(tva * garde, 3), reste, round(retire, 3)


def est_caisse(compte) -> bool:
    """La caisse en dinars, celle de la page Caisse Espèces : « Espèces - A&S », « Sabah Espèces - A&S ».

    « Espèces euros - A&S » (les euros d'une allocation de voyage) n'en est pas : la page Caisse Espèces l'ignore.
    """
    nom = nom_compte(compte)
    return "especes" in nom and "euro" not in nom


def colonne_du_mode(mode) -> str:
    """Le mode de paiement d'ERPNext → la colonne du bilan. « perte » et « dette » sont traités par l'appelant."""
    m = sans_accent(mode)
    if "dette" in m:
        return "dette"
    if "perte" in m:
        return "perte"
    if "retenue" in m:
        return "retenue"
    if "avoir" in m:
        return "avoir"
    if "espece" in m or "cash" in m:
        return "especes"
    if "cheque" in m:
        return "cheque"
    if "traite" in m or "effet" in m:
        return "traite"
    if "virement" in m or "transfer" in m:
        return "virement"
    if "carte" in m or "tpe" in m:
        return "carte"
    return "autre"


def en_suspens(pieces: list, solde: float) -> set:
    """Les pièces encore « sur » un compte d'attente, d'après son solde : les plus récentes d'abord.

    Un compte d'attente (chèques en portefeuille, cartes à encaisser…) reçoit les paiements puis est vidé par la
    remise en banque. Son solde dit combien attend encore ; on l'attribue aux pièces les plus récentes.
    `pieces` : [{"name", "date", "montant"}].
    """
    reste, noms = float(solde or 0), set()
    for p in sorted(pieces, key=lambda x: (str(x.get("date") or ""), str(x.get("name") or "")), reverse=True):
        if reste <= CENTIME:
            break
        noms.add(p["name"])
        reste -= float(p.get("montant") or 0)
    return noms


def classer_reglement(r: dict, suspens: set | None = None, achat: bool = False) -> dict:
    """Range un règlement : {"colonne", "etat", "perte"}.

    `r` : {"type": "Payment Entry" | "Journal Entry" | facture d'avoir, "name", "mode", "compte" (paid_to /
    paid_from), "comptes" (contreparties d'une écriture), "nature" (voucher_type d'une écriture), "texte" (son
    libellé et sa remarque)}. `suspens` : pièces encore sur un compte d'attente.

    Règle du propriétaire (28/12/2026) : dans une VENTE, un avoir compte comme des espèces reçues (`avoir` : True le
    signale, comme `perte`). Dans un achat il garde sa colonne.

    Règle du propriétaire (28/12/2026) : l'entrée d'espèces d'une VENTE suit la page CAISSE ESPÈCES (Server Script
    « get caisse situation api » : paid_to dans Espèces / Sabah Espèces / Perte de non paiement) — est « espèces » ce qui entre
    dans un compte de caisse (`est_caisse`), quel que soit le mode saisi, et les espèces encaissées par le partenaire
    (`COMPTE_PARTENAIRE`) ; des espèces saisies sur un autre compte n'en sont pas : sur une banque (`type_compte`
    « Bank ») c'est un versement, rangé avec les virements ; ailleurs, « autre ».
    """
    suspens = suspens or set()
    autre = "ecriture" if achat else "autre"
    avoir = ({"colonne": "avoir", "etat": "encaisse", "perte": False} if achat
             else {"colonne": "especes", "etat": "encaisse", "perte": False, "avoir": True})
    if r.get("type") in ("Sales Invoice", "Purchase Invoice"):
        return avoir
    if r.get("type") == "Journal Entry":
        noms = [nom_compte(c) for c in (r.get("comptes") or [])]
        if any(n in COMPTES_PERTE for n in noms) and not achat:
            return {"colonne": "especes", "etat": "encaisse", "perte": True}
        # La TVA retenue par un organisme public passe par les seuls comptes de TVA : c'est son libellé qui la nomme.
        if any("retenue" in n for n in noms) or "retenue a la source" in sans_accent(r.get("texte")):
            return {"colonne": "retenue", "etat": "encaisse", "perte": False}
        if not achat and (r.get("nature") == "Credit Note"
                          or (noms and all(n.startswith("tva") or "debiteur" in n or "vente" in n for n in noms))):
            return avoir
        if not achat and any(est_caisse(n) for n in noms):
            return {"colonne": "especes", "etat": "encaisse", "perte": False}
        return {"colonne": autre, "etat": "encaisse", "perte": False}

    colonne = colonne_du_mode(r.get("mode"))
    compte = nom_compte(r.get("compte"))
    if not achat and compte in COMPTES_PERTE:
        # Le compte fait foi, comme dans la page Caisse Espèces : une « dette non payée » passée au compte de perte
        # est une perte, donc des espèces.
        return {"colonne": "especes", "etat": "encaisse", "perte": True}
    if colonne == "dette" or compte in COMPTES_DETTE:
        return {"colonne": "dette", "etat": "dette", "perte": False}
    if colonne == "perte" or compte in COMPTES_PERTE:
        # Règle du propriétaire : une perte de non-paiement compte comme des espèces reçues.
        return {"colonne": autre if achat else "especes", "etat": "encaisse", "perte": True}
    if colonne == "avoir" and not achat:
        return avoir
    if not achat:
        if est_caisse(compte):
            colonne = "especes"
        elif colonne == "especes" and compte != COMPTE_PARTENAIRE:
            colonne = "virement" if r.get("type_compte") == "Bank" and compte not in COMPTES_ATTENTE else "autre"
    if colonne == "autre":
        colonne = autre
    if compte in COMPTES_IMPAYE:
        return {"colonne": colonne, "etat": "impaye" if r.get("name") in suspens else "encaisse", "perte": False}
    if compte in COMPTES_ATTENTE:
        return {"colonne": colonne, "etat": "en_attente" if r.get("name") in suspens else "encaisse", "perte": False}
    return {"colonne": colonne, "etat": "encaisse", "perte": False}


def sans_paiement(reste: float, date: str) -> dict:
    """La part d'une facture de VENTE sans aucun paiement rattaché : comptée comme des espèces reçues à la date de la
    facture, comme une perte de non-paiement (règle du propriétaire, 28/12/2026 : facture de 100, 90 de paiements
    rattachés → 10 en espèces). Les dettes restent ce qui est SAISI comme dette et ce qui n'est pas encore encaissé.
    """
    return {"date": str(date)[:10], "piece": "", "type": "Sans paiement", "montant": round(float(reste), 3),
            "libelle": "Aucun paiement rattaché : compté comme espèces", "colonne": "especes", "etat": "encaisse",
            "perte": False, "suppose": True}


def situer(facture: dict, fin: str, colonnes) -> dict:
    """La facture vue au 31 décembre de son année (`fin`, « AAAA-12-31 »).

    Règles du propriétaire (28/12/2026) : ce qui n'est pas encaissé à la fin de l'année est une DETTE de cette année —
    « dette non payée », chèque encore en portefeuille, chèque encaissé l'année suivante (et, pour un ACHAT, la facture
    sans paiement ; pour une VENTE la part sans paiement arrive ici déjà comptée en espèces, voir `sans_paiement`). Un
    encaissement d'une année suivante reste dans la dette et se lit à part, avec son type (`depuis_modes`).
    Chaque règlement reçoit `quand` : « annee » (encaissé dans l'année ou avant), « depuis » (encaissé après), « du ».
    """
    l = {c: 0.0 for c in colonnes}
    l.update({"ttc": float(facture["ttc"]), "perte": 0.0, "suppose": 0.0, "avoirs": 0.0, "depuis": 0.0, "attente": 0.0})
    depuis, attente, paye = {}, {}, 0.0
    for r in facture["reglements"]:
        m = float(r["montant"])
        if r["etat"] == "encaisse" and str(r["date"])[:10] <= fin:
            r["quand"] = "annee"
            l[r["colonne"]] += m
            paye += m
            if r.get("perte"):
                l["perte"] += m
            if r.get("suppose"):
                l["suppose"] += m
            if r.get("avoir"):
                l["avoirs"] += m
        elif r["etat"] == "encaisse":
            r["quand"] = "depuis"
            l["depuis"] += m
            cle = "%s|%s" % (r["colonne"], str(r["date"])[:4])
            depuis[cle] = depuis.get(cle, 0.0) + m
        else:
            r["quand"] = "du"
            if r["etat"] == "en_attente":
                l["attente"] += m
                attente[r["colonne"]] = attente.get(r["colonne"], 0.0) + m
    l["dette"] = l["ttc"] - paye
    l["du"] = l["dette"] - l["depuis"]
    l = {k: round(v, 3) for k, v in l.items()}
    l["depuis_modes"] = {k: round(v, 3) for k, v in depuis.items()}
    l["attente_modes"] = {k: round(v, 3) for k, v in attente.items()}     # pas encore encaissé, par type : {"cheque": …}
    return l


def cumuler(lignes: list, colonnes) -> dict:
    """Additionne des factures déjà situées (`situer`) : un client, un fournisseur ou toute l'année."""
    t = {c: 0.0 for c in colonnes}
    t.update({"factures": 0, "ht": 0.0, "tva": 0.0, "ttc": 0.0, "perte": 0.0, "suppose": 0.0, "avoirs": 0.0, "depuis": 0.0,
              "attente": 0.0, "dette": 0.0, "du": 0.0, "perso": 0.0})
    depuis, attente = {}, {}
    for l in lignes:
        t["factures"] += 1
        for k in t:
            if k != "factures":
                t[k] += l.get(k) or 0.0        # « ht » et « tva » viennent de la facture, pas de `situer`
        for k, v in (l.get("depuis_modes") or {}).items():
            depuis[k] = depuis.get(k, 0.0) + v
        for k, v in (l.get("attente_modes") or {}).items():
            attente[k] = attente.get(k, 0.0) + v
    t = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in t.items()}
    t["depuis_modes"] = {k: round(v, 3) for k, v in depuis.items()}
    t["attente_modes"] = {k: round(v, 3) for k, v in attente.items()}
    return t


def cumuler_encaissements(reglements: list, colonnes) -> dict:
    """Additionne des encaissements par colonne : [{"montant", "colonne"}] → {colonne: somme, "total"}."""
    t = {c: 0.0 for c in colonnes}
    t["total"] = 0.0
    for r in reglements:
        t[r["colonne"]] += float(r["montant"])
        t["total"] += float(r["montant"])
    return {k: round(v, 3) for k, v in t.items()}


# ───────────────────────────── Dépenses ─────────────────────────────

def mode_bancaire(*textes) -> str:
    """Une sortie de banque lue sur le libellé de l'écriture : « traite », « cheque », sinon « virement ».

    Une écriture n'a pas de mode de paiement : la saisie écrit « Chq N° … » pour un chèque et « Traite N° … » pour une
    traite ; tout le reste d'une sortie de banque est un virement ou un prélèvement (échéance, frais, salaire viré).
    Les textes sont lus dans l'ordre (la ligne d'abord, l'écriture ensuite) : le premier qui le dit l'emporte.
    """
    for texte in textes:
        t = sans_accent(texte)
        if "traite" in t or "lettre de change" in t:
            return "traite"
        if re.search(r"\bchq\b|\bcheques?\b", t):
            return "cheque"
        if re.search(r"\bvirements?\b|\bvir\b|\bprelevements?\b", t):
            return "virement"
    return "virement"


def source_du_compte(compte, type_compte: str | None, racine: str | None = None, textes: tuple = ()) -> str:
    """Le compte crédité par une dépense → ce qui l'a payée, dans les colonnes des factures d'achat.

    `textes` : le libellé de la ligne puis celui de l'écriture, pour distinguer chèque, traite et virement.
    """
    nom = nom_compte(compte)
    if nom in COMPTES_CARTE or nom.startswith("carte"):
        return "carte"
    if type_compte == "Cash":
        return "especes" if est_caisse(compte) else "ecriture"      # des espèces en devises : hors de la caisse
    if "retenue" in nom:
        return "retenue"
    if type_compte == "Payable" or "crediteur" in nom:
        return "a_payer"
    if nom.startswith(COMPTE_A_PAYER):
        # La part « pas payé » d'une dépense y attend ; une traite émise y passe aussi (« Traite N° … »).
        return "traite" if mode_bancaire(*textes) == "traite" else "a_payer"
    if type_compte == "Bank" and nom not in COMPTES_DETTE + COMPTES_ATTENTE + COMPTES_IMPAYE + COMPTES_PERTE:
        return mode_bancaire(*textes)
    return "ecriture"


def tva_de_la_charge(charges: dict, tva: float) -> dict:
    """La TVA d'une écriture répartie sur ses comptes de charge, au prorata du hors taxe : {compte: tva}."""
    total = sum(charges.values())
    if abs(total) <= CENTIME:
        return {c: 0.0 for c in charges}
    return {c: round(float(tva or 0) * m / total, 3) for c, m in charges.items()}


# La part « pas payé » d'une dépense attend sur ce compte, puis une écriture de règlement l'en sort.
COMPTE_A_PAYER = "compte de decouvert bancaire"


def solder_a_payer(poses: list, reglements: list) -> dict:
    """Rapproche ce qui a été posé « à payer » de ce qui l'a réglé ensuite : {pièce posée: [{"date", "montant", "mode", "piece"}]}.

    `poses` : [{"piece", "date", "montant"}] (crédits du compte d'attente). `reglements` : [{"piece", "date", "montant",
    "mode"}] (ses débits). Un règlement solde d'abord la pose du même montant, sinon une pose entière très proche
    (1 DT ou 1 % : frais, arrondi), sinon les plus anciennes encore ouvertes (paiement en plusieurs tranches).
    """
    ouvertes = [dict(p, reste=float(p["montant"])) for p in sorted(poses, key=lambda x: (str(x["date"]), str(x["piece"])))]
    resultat = {}

    def affecter(pose, r, montant):
        pose["reste"] = round(pose["reste"] - montant, 3)
        resultat.setdefault(pose["piece"], []).append(
            {"date": str(r["date"]), "montant": round(montant, 3), "mode": r["mode"], "piece": r["piece"]})

    for r in sorted(reglements, key=lambda x: (str(x["date"]), str(x["piece"]))):
        m = float(r["montant"])
        candidates = [p for p in ouvertes if p["reste"] > CENTIME and str(p["date"]) <= str(r["date"])]
        pose = next((p for p in candidates if abs(p["reste"] - m) <= 0.0015), None) \
            or next((p for p in candidates if abs(p["reste"] - float(p["montant"])) <= CENTIME      # pas encore entamée
                     and abs(p["reste"] - m) <= max(1.0, 0.01 * p["reste"])), None)
        if pose:
            affecter(pose, r, pose["reste"])
            continue
        for p in candidates:
            part = min(m, p["reste"])
            affecter(p, r, part)
            m = round(m - part, 3)
            if m <= CENTIME:
                break
    return resultat


def part_especes(montant: float, caisse: float, regle: float) -> float:
    """La part en espèces d'une facture d'ACHAT réglée par une écriture, comme la page Caisse Espèces la compte.

    `montant` : ce que l'écriture règle de cette facture ; `caisse` : ce que l'écriture sort de la caisse (net) ;
    `regle` : tout ce qu'elle règle de factures d'achat. La sortie de caisse se répartit au prorata, sans dépasser.
    """
    montant, caisse, regle = float(montant or 0), float(caisse or 0), float(regle or 0)
    if montant <= CENTIME or caisse <= CENTIME:
        return 0.0
    part = caisse * montant / regle if regle > CENTIME else caisse
    return round(min(montant, part), 3)


def repartir_depense(charges: dict, sources: dict) -> dict:
    """Répartit les charges d'une écriture selon ce qui l'a payée.

    `charges` : {compte de charge: montant net}. `sources` : {source: montant crédité}. Rend
    {compte: {source: montant}} — au prorata quand l'écriture a plusieurs sources ; sans source connue, « ecriture ».
    """
    positives = {s: m for s, m in sources.items() if m > CENTIME}
    total = sum(positives.values())
    resultat = {}
    for compte, montant in charges.items():
        if not total:
            resultat[compte] = {"ecriture": round(montant, 3)}
            continue
        resultat[compte] = {s: round(montant * m / total, 3) for s, m in positives.items()}
    return resultat


# ───────────────────────────── Stock ─────────────────────────────

def nombre(texte):
    """« 1 234,500 » ou « 1234.5 » → 1234.5 ; vide ou illisible → None."""
    t = str(texte if texte is not None else "").replace("\u202f", "").replace("\xa0", "").replace(" ", "").strip()
    if not t:
        return None
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    else:
        t = t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def lire_stock_initial(texte: str, connus=None) -> dict:
    """Lit un collage d'Excel : code article, quantité, valeur unitaire HT (tabulation ou point-virgule).

    Rend {"lignes": [{"item_code", "qty", "valeur"}], "refus": [{"ligne", "texte", "motif"}]}. Un code répété est
    additionné (valeur unitaire moyenne pondérée). `connus` : {code en minuscules: code exact} pour refuser un code
    inconnu ; None = tout accepter.
    """
    cumul, ordre, refus = {}, [], []
    for n, brut in enumerate(str(texte or "").splitlines(), start=1):
        if not brut.strip():
            continue
        cases = [c.strip() for c in (brut.split("\t") if "\t" in brut else brut.split(";"))]
        if len(cases) < 3:
            refus.append({"ligne": n, "texte": brut.strip()[:80], "motif": "il faut trois colonnes : code, quantité, valeur unitaire"})
            continue
        code, qty, valeur = cases[0], nombre(cases[1]), nombre(cases[2])
        if qty is None or valeur is None:
            if n == 1:
                continue  # ligne de titres
            refus.append({"ligne": n, "texte": brut.strip()[:80], "motif": "quantité ou valeur illisible"})
            continue
        if connus is not None:
            exact = connus.get(code.lower())
            if not exact:
                refus.append({"ligne": n, "texte": brut.strip()[:80], "motif": "code article inconnu"})
                continue
            code = exact
        if qty < 0 or valeur < 0:
            refus.append({"ligne": n, "texte": brut.strip()[:80], "motif": "quantité ou valeur négative"})
            continue
        if code not in cumul:
            cumul[code] = [0.0, 0.0]
            ordre.append(code)
        cumul[code][0] += qty
        cumul[code][1] += qty * valeur
    lignes = [{"item_code": c, "qty": round(cumul[c][0], 6),
               "valeur": round(cumul[c][1] / cumul[c][0], 6) if cumul[c][0] else 0.0} for c in ordre]
    return {"lignes": lignes, "refus": refus}


def calculer(texte):
    """Un montant tapé comme une formule : « 46 765,484 + 80 000 », « = 8800 * 3,39 », « (1200 + 300) / 2 ».

    Additions, soustractions, multiplications (*, x, ×), divisions (/, ÷) et parenthèses ; un nombre seul marche
    aussi. Rend le résultat, ou None si le texte est vide ou illisible. Rien n'est exécuté : la formule est lue
    signe par signe.
    """
    t = str(texte if texte is not None else "").replace("\u202f", "").replace("\xa0", "").replace(" ", "").lstrip("=")
    for a, b in (("×", "*"), ("x", "*"), ("X", "*"), ("÷", "/"), ("−", "-"), ("–", "-")):
        t = t.replace(a, b)
    jetons = re.findall(r"\d[\d.,]*|[-+*/()]", t)
    if not jetons or "".join(jetons) != t:
        return None
    i = 0

    def facteur():
        nonlocal i
        if i >= len(jetons):
            raise ValueError
        j = jetons[i]
        i += 1
        if j == "-":
            return -facteur()
        if j == "+":
            return facteur()
        if j == "(":
            v = somme()
            if i >= len(jetons) or jetons[i] != ")":
                raise ValueError
            i += 1
            return v
        v = nombre(j)
        if v is None:
            raise ValueError
        return v

    def produit():
        nonlocal i
        v = facteur()
        while i < len(jetons) and jetons[i] in "*/":
            op = jetons[i]
            i += 1
            d = facteur()
            v = v * d if op == "*" else v / d
        return v

    def somme():
        nonlocal i
        v = produit()
        while i < len(jetons) and jetons[i] in "+-":
            op = jetons[i]
            i += 1
            d = produit()
            v = v + d if op == "+" else v - d
        return v

    try:
        v = somme()
    except (ValueError, ZeroDivisionError):
        return None
    return round(v, 3) if i == len(jetons) else None


# Règle du comptable (29/12/2026) : pour le STOCK, un import vaut ce que la douane a retenu, plus le transport
# maritime, le transitaire, le transport, les droits de douane et les frais locaux — rien d'autre.
LIGNES_STOCK_IMPORT = (("douane", "Valeur en douane"), ("maritime", "Transport maritime"), ("transitaire", "Transitaire"),
                       ("transport", "Transport"), ("dd", "Droits de douane (DD)"), ("locaux", "Frais locaux"))


def valeur_stock_import(saisie) -> float | None:
    """La valeur d'un import pour le stock : la somme des lignes saisies, ou None si rien n'est saisi."""
    cles = [c for c, _ in LIGNES_STOCK_IMPORT]
    montants = [float(saisie[c]) for c in cles if (saisie or {}).get(c) not in (None, "")]
    return round(sum(montants), 3) if montants else None


def proposer_stock_import(postes: list) -> dict:
    """Ce que les postes de la facture laissent deviner, hors TVA : {"maritime", "transitaire", "transport"}.

    La valeur en douane et les droits de douane ne s'y lisent pas (le poste « douane » mêle droits et TVA) : ils
    viennent de la déclaration en douane, c'est le propriétaire qui les tape.
    """
    resultat = {}
    for p in postes:
        if p.get("tva") or float(p["montant"]) <= CENTIME:
            continue
        t = sans_accent(p.get("libelle"))
        cle = "maritime" if "maritime" in t else "transitaire" if "transitaire" in t else "transport" if "transport" in t else None
        if cle:
            resultat[cle] = round(resultat.get(cle, 0.0) + float(p["montant"]), 3)
    return resultat


def coefficient_import(ht: float, retenu) -> float:
    """Facture d'import ramenée à un montant retenu : 200 000 HT, 150 000 retenus → 0,75 sur chaque ligne."""
    if retenu is None or not ht or ht <= 0:
        return 1.0
    return max(float(retenu), 0.0) / float(ht)


def composants(qty: float, composition: list, pour: float = 1.0) -> list:
    """Éclate une ligne d'ensemble. `composition` : [{"item_code", "qty"}] valable pour `pour` ensembles."""
    if not pour:
        return []
    return [{"item_code": c["item_code"], "qty": float(c["qty"]) * float(qty) / float(pour)} for c in composition]


def valoriser(initial: list, entrees: list, sorties: list, transformations: list | None = None,
              ecarts: list | None = None, correspondances: list | None = None, valeurs: dict | None = None,
              gains: bool = True, ecarts_comptes: bool = True, suivre: str | None = None,
              avances: dict | None = None) -> dict:
    """Le stock d'après les factures, article par article, au coût moyen pondéré (CMP) suivi dans l'ordre des dates.

    `initial` : [{"item_code", "qty", "valeur" (unitaire)}] ; `entrees` : [{"item_code", "qty", "montant", "date"}]
    (lignes de factures d'achat, montant HT déjà ajusté) ; `sorties` : [{"item_code", "qty", "date"}] (lignes de
    factures de vente, ensembles déjà éclatés).

    Règle du propriétaire (30/12/2026) : à chaque entrée,
        CMP = (stock avant l'entrée × son coût + quantité achetée × prix d'achat) ÷ quantité totale ;
    chaque vente sort au CMP du jour (`cout_sorties`), le stock final vaut ce qui reste, au dernier CMP
    (`cout_moyen`). Le même jour : les achats d'abord, puis les transformations, les ventes, et en dernier les écarts
    d'inventaire. Des lignes sans date sont rangées achats, transformations, écarts, ventes : tous les achats comptent
    alors avant toutes les ventes (un seul coût moyen pour l'année).

    Vente sans stock (plus de factures de vente que de stock connu à cette date) : elle sort au dernier coût connu ;
    l'entrée suivante la couvre, et les unités qu'elle couvre prennent alors le prix de cette entrée (la différence
    corrige `cout_sorties`) — ce qui reste à découvert attend l'entrée d'après. L'article est signalé (alerte « decouvert », `qty_decouvert` : le plus grand
    découvert de l'année).

    `transformations` : [{"date", "lignes": [{"item_code", "qty", "poids"}]}] — un article consommé (qty < 0) quitte
    le stock au CMP du jour, dans la limite de ce qu'il y a ; cette valeur passe aux articles produits (qty > 0),
    répartie selon leur `poids` (la valeur qu'ERPNext leur a donnée, sinon la quantité) : elle entre dans leur CMP
    comme un achat. Une transformation ne crée donc jamais de valeur ; ce qui est consommé sans rien produire est une
    perte (`totaux["pertes"]`).

    `ecarts` : [{"item_code", "qty", "valeur", "date"}] — l'écart d'inventaire net de l'année par article (compté −
    système), `valeur` = ce qu'ERPNext donne à l'unité, `date` = le jour où il est constaté : la fin de l'année
    (choix du propriétaire, 30/12/2026 : « tous les écarts, les sommer et les sortir à la fin, par article » ; une
    transformation, elle, reste à sa date). Un écart daté passe après les ventes de son jour. `correspondances` : [{"de", "qty_de", "vers", "qty_vers"}] — ce que le propriétaire a déclaré (« avec
    1 bidon on fait 25 litres ») : tant que `de` manque et que `vers` est trouvé en plus, l'écart est une
    transformation, la valeur du manquant passe au trouvé. Le reste des écarts, règle du propriétaire (30/12/2026) :
    un inventaire ne change JAMAIS le coût moyen pondéré —
    - manquant : sort au CMP du jour (`totaux["manquants"]`) ;
    - trouvé en plus : entre au CMP du jour (`totaux["trouves"]`) ; un article qui n'a aucun coût (une machine
      montée, jamais achetée) prend la valeur que le propriétaire lui a fixée (`valeurs` : {article: valeur
      unitaire}), sinon celle d'ERPNext — il est alors signalé (alerte « a_verifier », liste `sans_cout`) tant qu'on
      n'a dit ni d'où il vient ni ce qu'il vaut.

    Ce qui compte dans le RÉSULTAT est une autre question : `totaux["ecarts_hors_resultat"]` rend la part des écarts
    (trouvés − manquants, au CMP) que le propriétaire a choisi de ne pas compter — à retirer de la variation de stock.
    - `gains` faux (« ne compter un article trouvé en plus que s'il est expliqué ») : les trouvés qu'une
      correspondance n'explique pas et dont il n'a pas fixé la valeur (`non_comptes`, `totaux["trouves_non_comptes"]`) ;
    - `ecarts_comptes` faux (« ne pas compter les écarts d'inventaire ») : ceux-là et les manquants
      (`manquants_gardes`, `totaux["manquants_gardes"]`).
    Dans les deux cas un trouvé SANS aucun coût et sans valeur fixée entre en quantité seulement, sans valeur. Ce que
    les correspondances expliquent et les valeurs qu'il a fixées comptent toujours.

    `qty_mini` : le stock le plus bas de l'article dans l'année (au départ, ou après un mouvement) ; négatif, il
    a été vendu ou consommé sans stock à cette date : `qty_decouvert` = ce qu'il manquait, alerte « decouvert ».

    `avances` : {article: {"qty", "prix", "date", "piece", "tiers"}} — ce qui est acheté par une facture déjà saisie
    mais DATÉE de l'année suivante. Choix du propriétaire (30/12/2026) : la facture reste dans son année ; l'article
    vendu avant elle finit l'année en négatif, dans la limite de ce que cet achat couvre, sans rien ajouter au stock
    initial. Ces unités (`qty_avance`) sortent au prix de cet achat (« le prix de l'achat qui les couvre ») : le coût
    de la vente reste dans l'année de la vente, la valeur finale de l'article est négative d'autant, et l'année
    suivante repart de là (`reporter`, ligne « avance »). Alerte « avance » au lieu de « negatif » ; `qty_decouvert`
    ne compte pas ces unités si le point le plus bas de l'année est sa fin.

    `suivre` : un article dont on veut la fiche de stock (`journal` : chaque mouvement, le stock et le CMP après lui).
    """
    art, etat, journal = {}, {}, []

    def a(code):
        return art.setdefault(code, {"item_code": code, "qty_initiale": 0.0, "valeur_initiale": 0.0, "qty_entree": 0.0,
                                     "valeur_entree": 0.0, "qty_sortie": 0.0, "qty_transfo": 0.0, "valeur_transfo": 0.0,
                                     "qty_ecart": 0.0, "valeur_ecart": 0.0, "cout_sorties": 0.0, "qty_decouvert": 0.0})

    def e(code):
        """Où en est l'article : quantité, valeur, dernier coût moyen connu (None : il n'a jamais eu de coût)."""
        return etat.setdefault(code, {"q": 0.0, "v": 0.0, "cmp": None, "mini": 0.0})

    def noter(code, date, type_, qty, valeur, source=None):
        s = e(code)
        s["mini"] = min(s["mini"], s["q"])
        if code != suivre:
            return
        source = source or {}
        journal.append({"date": date or None, "type": type_, "qty": round(qty, 6), "valeur": round(valeur, 3),
                        "prix": round(abs(valeur / qty), 6) if abs(qty) > 1e-9 else None, "stock": round(s["q"], 6),
                        "cmp": round(s["cmp"], 6) if s["cmp"] is not None else None, "valeur_stock": round(s["v"], 3),
                        **{k: source[k] for k in ("piece", "numero", "tiers", "ensemble") if source.get(k)}})

    def entrer(code, qty, valeur, date, type_, source=None):
        """Une entrée et sa valeur : le CMP devient (valeur d'avant + valeur entrée) ÷ quantité totale. Si l'article
        était à découvert, l'entrée le couvre d'abord : ce qui était vendu sans stock prend son prix."""
        s, x = e(code), a(code)
        if qty > 1e-9 and s["q"] < -1e-9:
            prix = valeur / qty
            couvert = min(-s["q"], qty)                 # les unités vendues sans stock que cette entrée couvre
            provisoire = s["v"] * couvert / s["q"]      # ce qu'elles avaient coûté en attendant (v et q négatifs)
            regul = couvert * prix - provisoire
            s["v"] += valeur - regul
            s["q"] += qty
            if abs(s["q"]) <= 1e-9:
                s["q"], s["v"] = 0.0, 0.0
            if s["q"] > -1e-9 or prix > 1e-9:           # encore à découvert après une entrée sans valeur : coût gardé
                s["cmp"] = prix
            noter(code, date, type_, qty, valeur, source)
            if abs(regul) > 1e-9:
                x["cout_sorties"] += regul
                noter(code, date, "regularisation", 0.0, -regul, source)
            return
        s["q"] += qty
        s["v"] += valeur
        if s["q"] > 1e-9:
            s["cmp"] = max(s["v"], 0.0) / s["q"]
        noter(code, date, type_, qty, valeur, source)

    def sortir(code, qty, date, type_, source=None, limite=True):
        """`qty` unités quittent le stock au CMP du jour ; `limite` : seulement pour ce qu'il y a (transformation,
        inventaire). Rend la valeur sortie."""
        s = e(code)
        cout = s["cmp"] or 0.0
        v = (min(qty, max(s["q"], 0.0)) if limite else qty) * cout
        s["q"] -= qty
        s["v"] -= v
        if abs(s["q"]) <= 1e-9:
            s["q"] = 0.0
            if not limite:
                s["v"] = 0.0
        noter(code, date, type_, -qty, -v, source)
        return v

    reports = {}        # vendu l'an dernier avant un achat daté de cette année : le stock repart en négatif
    for l in initial:
        x, s = a(l["item_code"]), e(l["item_code"])
        q, v = float(l["qty"] or 0), float(l["qty"] or 0) * float(l["valeur"] or 0)
        x["qty_initiale"] += q
        x["valeur_initiale"] += v
        s["q"] += q
        s["v"] += v
        if l.get("avance") and q < -1e-9:
            reports[l["item_code"]] = reports.get(l["item_code"], 0.0) - q
            s["cmp"] = float(l["valeur"] or 0)
    for code, s in etat.items():
        s["mini"] = s["q"]
        if s["q"] > 1e-9:
            s["cmp"] = max(s["v"], 0.0) / s["q"]
    if suivre in etat:
        noter(suivre, None, "initial", etat[suivre]["q"], etat[suivre]["v"])

    # Les mouvements dans l'ordre des dates ; le même jour : achats, transformations, inventaires, ventes.
    mouvements = []

    def poser(date, rang, type_, donnees):
        mouvements.append((str(date or ""), rang, len(mouvements), type_, donnees))

    for l in entrees:
        x = a(l["item_code"])
        x["qty_entree"] += float(l["qty"] or 0)
        x["valeur_entree"] += float(l["montant"] or 0)
        poser(l.get("date"), 0, "achat", l)
    for l in sorties:
        a(l["item_code"])["qty_sortie"] += float(l["qty"] or 0)
        poser(l.get("date"), 3, "vente", l)
    for t in transformations or []:
        poser(t.get("date"), 1, "transformation", t)

    # Écarts d'inventaire : d'abord ce que les correspondances déclarées expliquent, puis perte ou gain.
    # Un écart sans date est constaté au dernier jour connu des mouvements.
    reste, valeur_erp, jour, date_dite = {}, {}, {}, set()
    dernier = max((m[0] for m in mouvements), default="")
    for l in ecarts or []:
        code = l["item_code"]
        reste[code] = reste.get(code, 0.0) + float(l["qty"] or 0)
        valeur_erp[code] = max(float(l.get("valeur") or 0), 0.0)
        jour[code] = max(jour.get(code, ""), str(l.get("date") or dernier))
        if l.get("date"):
            date_dite.add(code)

    def rang_ecart(*codes):
        """Un écart daté passe après les ventes de son jour ; sans date, avant les ventes (un seul coût pour l'année)."""
        return 4 if any(c in date_dite for c in codes) else 2

    for c in correspondances or []:
        q_de, q_vers = float(c.get("qty_de") or 0), float(c.get("qty_vers") or 0)
        if q_de <= 1e-9 or q_vers <= 1e-9 or c["de"] == c["vers"]:
            continue
        fois = min(-reste.get(c["de"], 0.0) / q_de, reste.get(c["vers"], 0.0) / q_vers)
        if fois <= 1e-9:
            continue
        reste[c["de"]] += fois * q_de
        reste[c["vers"]] -= fois * q_vers
        poser(max(jour.get(c["de"], ""), jour.get(c["vers"], "")), rang_ecart(c["de"], c["vers"]), "declare",
              {"de": c["de"], "vers": c["vers"], "qty_de": fois * q_de, "qty_vers": fois * q_vers})
    for code in sorted(reste):
        if -reste[code] > 1e-6:
            poser(jour.get(code), rang_ecart(code), "manquant", {"item_code": code, "qty": -reste[code]})
    for code in sorted(reste):
        if reste[code] > 1e-6:
            poser(jour.get(code), rang_ecart(code), "trouve", {"item_code": code, "qty": reste[code]})

    pertes = manquants = trouves = 0.0
    n_manquants = n_trouves = 0
    appliquees, sans_cout, fixees, non_comptes, manquants_gardes, a_verifier = [], [], [], [], [], set()
    for date, _rang, _n, type_, d in sorted(mouvements, key=lambda m: m[:3]):
        if type_ == "achat":
            entrer(d["item_code"], float(d["qty"] or 0), float(d["montant"] or 0), date, "achat", d)
        elif type_ == "vente":
            code, q = d["item_code"], float(d["qty"] or 0)
            x = a(code)
            x["cout_sorties"] += sortir(code, q, date, "vente", d, limite=False)
        elif type_ == "transformation":
            pool = 0.0
            for l in d["lignes"]:
                q = -float(l["qty"] or 0)
                if q <= 1e-9:
                    continue
                v = sortir(l["item_code"], q, date, "transformation", d)
                x = a(l["item_code"])
                x["qty_transfo"] -= q
                x["valeur_transfo"] -= v
                pool += v
            produits = [l for l in d["lignes"] if float(l["qty"] or 0) > 1e-9]
            poids = [max(float(l.get("poids") or 0), 0.0) for l in produits]
            if produits and sum(poids) <= 1e-9:
                poids = [float(l["qty"]) for l in produits]
            total = sum(poids)
            for l, w in zip(produits, poids):
                v = pool * w / total if total > 1e-9 else 0.0
                x = a(l["item_code"])
                x["qty_transfo"] += float(l["qty"])
                x["valeur_transfo"] += v
                entrer(l["item_code"], float(l["qty"]), v, date, "transformation", d)
            if not produits:
                pertes += pool
        elif type_ == "declare":
            v = sortir(d["de"], d["qty_de"], date, "transformation")
            x, y = a(d["de"]), a(d["vers"])
            x["qty_transfo"] -= d["qty_de"]
            x["valeur_transfo"] -= v
            y["qty_transfo"] += d["qty_vers"]
            y["valeur_transfo"] += v
            entrer(d["vers"], d["qty_vers"], v, date, "transformation")
            appliquees.append({"de": d["de"], "vers": d["vers"], "qty_de": round(d["qty_de"], 6),
                               "qty_vers": round(d["qty_vers"], 6), "valeur": round(v, 3)})
        elif type_ == "manquant":
            code, q = d["item_code"], d["qty"]
            x = a(code)
            v = sortir(code, q, date, "inventaire")     # au CMP du jour, qui ne bouge pas
            x["qty_ecart"] -= q
            x["valeur_ecart"] -= v
            n_manquants += 1
            manquants += v
            if not ecarts_comptes:
                manquants_gardes.append({"item_code": code, "qty": round(q, 6), "montant": round(v, 3)})
        elif type_ == "trouve":
            code, q = d["item_code"], d["qty"]
            x, s = a(code), e(code)
            compte = gains and ecarts_comptes
            if (s["cmp"] or 0.0) > 1e-9:
                cout, connu = s["cmp"], True            # au CMP du jour, qui ne bouge pas
            elif code in (valeurs or {}):
                cout, connu = max(float(valeurs[code] or 0), 0.0), False
                compte = True          # il a dit ce que l'article vaut : c'est une explication
                fixees.append({"item_code": code, "qty": round(q, 6), "valeur": round(cout, 6), "montant": round(q * cout, 3)})
            else:
                cout, connu = valeur_erp.get(code, 0.0), False
                a_verifier.add(code)
                sans_cout.append({"item_code": code, "qty": round(q, 6), "valeur": round(cout, 6), "montant": round(q * cout, 3),
                                  "compte": compte})
            x["qty_ecart"] += q
            n_trouves += 1
            if not compte:
                non_comptes.append({"item_code": code, "qty": round(q, 6), "valeur": round(cout, 6), "montant": round(q * cout, 3),
                                    "entre": connu})
                if not connu:                           # aucun coût à préserver : il entre sans valeur
                    entrer(code, q, 0.0, date, "inventaire")
                    continue
            entrer(code, q, q * cout, date, "inventaire")
            x["valeur_ecart"] += q * cout
            trouves += q * cout

    lignes = []
    tot = {"valeur_initiale": 0.0, "valeur_entree": 0.0, "valeur_transfo": 0.0, "valeur_ecart": 0.0, "cout_sorties": 0.0,
           "valeur_finale": 0.0, "sans_valeur": 0, "negatifs": 0, "decouverts": 0, "avances": 0, "articles": 0}
    for code in sorted(art):
        x, s = art[code], e(code)
        finale = x["qty_initiale"] + x["qty_entree"] + x["qty_transfo"] + x["qty_ecart"] - x["qty_sortie"]
        # Vendu avant un achat déjà saisi, daté de l'année suivante : ces unités prennent le prix de cet achat.
        av, x["qty_avance"], prix_avance = (avances or {}).get(code), 0.0, 0.0
        if av and finale < -1e-6 and s["q"] < -1e-9:
            couvert, prix_avance = min(-s["q"], float(av.get("qty") or 0)), float(av.get("prix") or 0)
            if couvert > 1e-9:
                regul = couvert * prix_avance - s["v"] * couvert / s["q"]
                x["cout_sorties"] += regul
                s["v"] -= regul
                if prix_avance > 1e-9:
                    s["cmp"] = prix_avance
                x["qty_avance"] = round(couvert, 6)
                noter(code, av.get("date"), "avance", 0.0, -regul, av)
        tolere = x["qty_avance"] if s["mini"] >= s["q"] - 1e-6 else 0.0      # seulement si le plus bas est la fin d'année
        x["qty_mini"] = round(s["mini"], 6)
        x["qty_decouvert"] = max(-s["mini"] - max(tolere, reports.get(code, 0.0)), 0.0)
        x["cout_moyen"] = round(s["cmp"], 6) if s["cmp"] is not None else None
        x["qty_finale"] = round(finale, 6)
        x["cout_sorties"] = round(x["cout_sorties"], 3)
        x["cout_sortie"] = round(x["cout_sorties"] / x["qty_sortie"], 6) if abs(x["qty_sortie"]) > 1e-9 else None
        x["valeur_finale"] = round(max(s["v"], 0.0), 3) if finale > 1e-6 else round(-x["qty_avance"] * prix_avance, 3)
        alertes = []
        if s["cmp"] is None and abs(x["qty_sortie"]) > 1e-9:
            alertes.append("sans_valeur")
            tot["sans_valeur"] += 1
        if finale < -1e-6 and x["qty_avance"] >= -finale - 1e-6:
            alertes.append("avance")
            tot["avances"] += 1
        elif finale < -1e-6:
            alertes.append("negatif")
            tot["negatifs"] += 1
        if x["qty_decouvert"] > 1e-6:
            alertes.append("decouvert")
            tot["decouverts"] += 1
        if code in a_verifier:
            alertes.append("a_verifier")
        x["alertes"] = alertes
        for k in ("qty_initiale", "qty_entree", "qty_sortie", "qty_transfo", "qty_ecart", "qty_decouvert"):
            x[k] = round(x[k], 6)
        for k in ("valeur_initiale", "valeur_entree", "valeur_transfo", "valeur_ecart"):
            x[k] = round(x[k], 3)
        for k in ("valeur_initiale", "valeur_entree", "valeur_transfo", "valeur_ecart", "cout_sorties", "valeur_finale"):
            tot[k] += x[k]
        tot["articles"] += 1
        lignes.append(x)
    for k in ("valeur_initiale", "valeur_entree", "valeur_transfo", "valeur_ecart", "cout_sorties", "valeur_finale"):
        tot[k] = round(tot[k], 3)
    tot["pertes"] = round(pertes, 3)
    tot["manquants"], tot["trouves"] = round(manquants, 3), round(trouves, 3)
    tot["articles_manquants"], tot["articles_trouves"] = n_manquants, n_trouves
    tot["trouves_sans_cout"] = round(sum(l["montant"] for l in sans_cout if l["compte"]), 3)
    tot["trouves_non_comptes"] = round(sum(l["montant"] for l in non_comptes), 3)
    tot["articles_non_comptes"] = len(non_comptes)
    tot["manquants_gardes"] = round(sum(l["montant"] for l in manquants_gardes), 3)
    tot["articles_manquants_gardes"] = len(manquants_gardes)
    tot["articles_perdus"] = 0
    # Ce que le propriétaire ne veut pas voir dans le résultat : trouvés non comptés entrés au CMP − manquants non comptés.
    tot["ecarts_hors_resultat"] = round(sum(l["montant"] for l in non_comptes if l["entre"])
                                        - sum(l["montant"] for l in manquants_gardes), 3)
    return {"lignes": lignes, "totaux": tot, "sans_cout": sans_cout, "fixees": fixees, "correspondances": appliquees,
            "non_comptes": non_comptes, "manquants_gardes": manquants_gardes, "perdus": [], "journal": journal}


def resumer_journal(journal: list) -> list:
    """La fiche de stock d'un article (`valoriser(..., suivre=…)["journal"]`), les ventes qui se suivent réunies en
    une ligne : entre deux entrées le CMP ne bouge pas, elles sortent toutes au même coût. La ligne rend la période
    (`date` → `au`), le nombre de ventes (`n`), la quantité et la valeur sorties, le stock et le CMP à la fin."""
    res = []
    for l in journal:
        if l["type"] == "vente" and res and res[-1]["type"] == "vente" and res[-1].get("cmp") == l.get("cmp"):
            d = res[-1]
            d["au"], d["n"] = l["date"], d["n"] + 1
            d["qty"], d["valeur"] = round(d["qty"] + l["qty"], 6), round(d["valeur"] + l["valeur"], 3)
            d["prix"] = round(abs(d["valeur"] / d["qty"]), 6) if abs(d["qty"]) > 1e-9 else None
            d["stock"], d["valeur_stock"] = l["stock"], l["valeur_stock"]
            continue
        if l["type"] == "vente":
            l = {k: v for k, v in l.items() if k not in ("piece", "numero", "tiers", "ensemble")}
            l.update(au=l["date"], n=1)
        res.append(dict(l))
    return res


TYPE_INVENTAIRE = "Inventaire (transformation)"
PROBABLE_MAXI = 4           # au-delà, un inventaire est un comptage : on n'y devine pas de transformation


def recettes(pieces: list) -> dict:
    """Les recettes que montrent les reconditionnements d'ERPNext : {produit: [{intrant: quantité par unité}, …]}, la
    plus fréquente d'abord. `pieces` : celles de `valoriser` (`transformations`) ; seules comptent celles qui
    produisent UN article à partir d'un ou plusieurs autres (« 1 pack = 3 cartouches »)."""
    vues = {}
    for t in pieces:
        sortis = [(l["item_code"], -float(l["qty"])) for l in t["lignes"] if float(l["qty"] or 0) < -1e-9]
        entres = [(l["item_code"], float(l["qty"])) for l in t["lignes"] if float(l["qty"] or 0) > 1e-9]
        if len(entres) != 1 or not sortis or any(c == entres[0][0] for c, _q in sortis):
            continue
        produit, q = entres[0]
        cle = tuple(sorted((c, round(x / q, 4)) for c, x in sortis))
        vues.setdefault(produit, {})
        vues[produit][cle] = vues[produit].get(cle, 0) + 1
    return {p: [dict(cle) for cle, _n in sorted(v.items(), key=lambda kv: (-kv[1], kv[0]))] for p, v in sorted(vues.items())}


def transformations_d_inventaire(inventaires: list, recettes: dict, groupes: dict, choix: dict | None = None,
                                 presque: bool = False) -> dict:
    """Ce qui, dans les inventaires de l'année, était en réalité une transformation et non un écart.

    Avant les reconditionnements, une transformation se saisissait par un inventaire : les pièces baissent, le produit
    monte. `inventaires` : [{"piece", "date", "lignes": [{"item_code", "qty" (compté − système), "montant"}]}].

    - PROUVÉE : dans le même inventaire, un produit monte et ses intrants baissent selon une recette connue
      (`recettes`), ou l'inverse (démontage) — dans la limite de ce que l'inventaire montre.
    - PROBABLE : ce qui reste d'un petit inventaire (2 à PROBABLE_MAXI articles, tous du même groupe d'articles, l'un
      monte, l'autre baisse). Le propriétaire tranche (`choix` : {pièce: "transformation" | "ecart"}) ; sans choix,
      cela reste un écart et la pièce est proposée (`probables`). `presque` vrai (il a choisi de ne garder des
      inventaires que les transformations « explicables ou presque ») : sans choix, c'est une transformation — la
      pièce reste proposée, marquée `appliquee`, tant qu'il n'a pas tranché.

    Rend {"pieces" (pour `valoriser`), "retire" ({article: quantité à ôter de l'écart net de l'année}), "probables",
    "confirmes", "refuses", "prouvees" (nombre d'inventaires)}.
    """
    choix = choix or {}
    pieces, retire, probables, confirmes, refuses, prouvees = [], {}, [], [], [], 0

    def oter(lignes):
        for c, q in lignes.items():
            retire[c] = retire.get(c, 0.0) + q

    for inv in inventaires:
        r, montant = {}, {}
        for l in inv["lignes"]:
            r[l["item_code"]] = r.get(l["item_code"], 0.0) + float(l["qty"] or 0)
            montant[l["item_code"]] = montant.get(l["item_code"], 0.0) + float(l.get("montant") or 0)
        prouve = {}
        for sens in (1.0, -1.0):                      # montage, puis démontage
            for produit in sorted(recettes):
                for recette in recettes[produit]:
                    if sens * r.get(produit, 0.0) <= 1e-6:
                        break
                    fois = min([sens * r[produit]] + [max(-sens * r.get(c, 0.0), 0.0) / q for c, q in recette.items() if q > 1e-9])
                    if fois <= 1e-6:
                        continue
                    for c, q in [(produit, sens * fois)] + [(c, -sens * fois * q) for c, q in recette.items()]:
                        r[c] = r.get(c, 0.0) - q
                        prouve[c] = prouve.get(c, 0.0) + q
        prouve = {c: round(q, 6) for c, q in prouve.items() if abs(q) > 1e-6}
        if prouve:
            prouvees += 1
            oter(prouve)
            pieces.append({"piece": inv["piece"], "date": inv["date"], "type": TYPE_INVENTAIRE, "source": "recette",
                           "lignes": [{"item_code": c, "qty": q, "poids": 0.0} for c, q in sorted(prouve.items())]})
        reste = {c: round(q, 6) for c, q in r.items() if abs(q) > 1e-6}
        famille = {groupes.get(c) for c in reste}
        if not (2 <= len(reste) <= PROBABLE_MAXI and len(famille) == 1 and None not in famille
                and any(q > 0 for q in reste.values()) and any(q < 0 for q in reste.values())):
            continue
        fiche = {"piece": inv["piece"], "date": inv["date"],
                 "lignes": [{"item_code": c, "qty": q} for c, q in sorted(reste.items(), key=lambda x: (x[1], x[0]))]}
        dit = choix.get(inv["piece"])
        if dit == "transformation" or (presque and dit != "ecart"):
            oter(reste)
            if dit:
                confirmes.append(fiche)
            else:
                probables.append(dict(fiche, appliquee=True))
            pieces.append({"piece": inv["piece"], "date": inv["date"], "type": TYPE_INVENTAIRE,
                           "source": "confirme" if dit else "presque",
                           "lignes": [{"item_code": c, "qty": q, "poids": max(montant.get(c, 0.0), 0.0) if q > 0 else 0.0}
                                      for c, q in sorted(reste.items())]})
        elif dit == "ecart":
            refuses.append(fiche)
        else:
            probables.append(fiche)
    return {"pieces": pieces, "retire": {c: round(q, 6) for c, q in retire.items() if abs(q) > 1e-6},
            "probables": probables, "confirmes": confirmes, "refuses": refuses, "prouvees": prouvees}


def retirer_des_ecarts(ecarts: list, retire: dict) -> list:
    """Les écarts d'inventaire nets de l'année, moins ce qui était une transformation (`transformations_d_inventaire`)."""
    res, vus = [], set()
    for e in ecarts:
        vus.add(e["item_code"])
        q = round(float(e["qty"] or 0) - retire.get(e["item_code"], 0.0), 6)
        if abs(q) <= 1e-6 and abs(float(e.get("defectueux") or 0)) <= 1e-6:
            continue
        res.append(dict(e, qty=q))
    for c, q in retire.items():                       # ne devrait pas arriver : une transformation sans écart net
        if c not in vus and abs(q) > 1e-6:
            res.append({"item_code": c, "qty": round(-q, 6), "valeur": 0.0, "defectueux": 0.0})
    return res


TAUX_MINI_ARTICLES = 3      # en dessous, le groupe d'articles ne dit rien : on prend le taux de tout le stock


def taux_de_cout(lignes: list, prix: dict, groupes: dict) -> dict:
    """Ce que le coût pèse dans le prix de vente HT, d'après les articles dont le coût est connu : coût des ventes ÷
    ventes HT, pour tout le stock (`ensemble`) et par groupe d'articles (`groupes`, à partir de TAUX_MINI_ARTICLES
    articles vendus). `lignes` : celles de `valoriser` ; `prix` : {article: prix de vente HT} ; `groupes` :
    {article: groupe}. Un taux ne dépasse jamais 1 : on ne donne pas à un article plus que son prix de vente."""
    tout, par = [0.0, 0.0, 0], {}
    for l in lignes:
        p, c, q = float(prix.get(l["item_code"]) or 0), l.get("cout_moyen") or 0, float(l.get("qty_sortie") or 0)
        if p <= 1e-9 or c <= 1e-9 or q <= 1e-9 or "a_verifier" in (l.get("alertes") or []):
            continue
        for x in (tout, par.setdefault(groupes.get(l["item_code"]), [0.0, 0.0, 0])):
            x[0] += float(l["cout_sorties"]) if l.get("cout_sorties") is not None else q * c
            x[1] += q * p
            x[2] += 1
    taux = lambda x: round(min(x[0] / x[1], 1.0), 4) if x[1] > 1e-9 else None
    return {"ensemble": taux(tout), "articles": tout[2],
            "groupes": {g: taux(x) for g, x in par.items() if g and x[2] >= TAUX_MINI_ARTICLES and taux(x)}}


def estimer_valeurs(codes: list, lignes: list, prix: dict, groupes: dict) -> dict:
    """La valeur d'un article qui n'a aucun coût, estimée d'après son prix de vente : prix de vente HT × ce que le
    coût pèse d'habitude dans le prix (taux de son groupe d'articles, sinon de tout le stock — `taux_de_cout`).
    Rend {article: {"valeur", "prix", "taux", "base": "groupe" | "ensemble"}} ; rien pour un article sans prix de
    vente connu (il garde la valeur d'ERPNext)."""
    t = taux_de_cout(lignes, prix, groupes)
    res = {}
    for code in codes:
        p = float(prix.get(code) or 0)
        if p <= 1e-9:
            continue
        g = groupes.get(code)
        taux, base = (t["groupes"][g], "groupe") if g in t["groupes"] else (t["ensemble"], "ensemble")
        if not taux:
            continue
        res[code] = {"valeur": round(p * taux, 3), "prix": round(p, 3), "taux": taux, "base": base, "groupe": g}
    return res


def combler(ajouts: dict, lignes: list, valeur_de, saisies: dict | None = None) -> int:
    """Ajoute à `ajouts` ({code: {"item_code", "qty", "valeur", "ajout": True}}) ce qui manque aux articles passés en
    négatif — à une date quelconque de l'année (`qty_decouvert`), sinon en fin d'année (`qty_finale` négative).

    `lignes` : celles de `valoriser`. La quantité ajoutée prend la valeur unitaire saisie pour l'article dans le stock
    initial (`saisies` : {article: valeur}), sinon son coût moyen, sinon `valeur_de(code)` (la valeur qu'ERPNext lui
    donne). Rend le nombre d'articles complétés.
    """
    n = 0
    for l in lignes:
        manque = float(l["qty_decouvert"]) if l.get("qty_decouvert") is not None else -float(l["qty_finale"])
        if manque <= 1e-6:
            continue
        valeur = float((saisies or {}).get(l["item_code"]) or 0)
        if valeur <= 1e-9:
            valeur = l["cout_moyen"] if (l.get("cout_moyen") or 0) > 1e-9 else float(valeur_de(l["item_code"]) or 0)
        x = ajouts.setdefault(l["item_code"], {"item_code": l["item_code"], "qty": 0.0, "valeur": 0.0, "ajout": True})
        total = x["qty"] * x["valeur"] + manque * valeur
        x["qty"] = round(x["qty"] + manque, 6)
        x["valeur"] = round(total / x["qty"], 6)
        n += 1
    return n


def rendre_retraits(lignes: list, manques: dict) -> tuple:
    """Là où il manque du stock (`manques` : {article: quantité}), rend d'abord au stock initial ce que le
    rapprochement lui avait ôté (`retire` positif d'une ligne saisie). Rend (lignes, reste à ajouter par article,
    {article: quantité rendue})."""
    reste, rendus, res = dict(manques), {}, []
    for l in lignes:
        r, m = float(l.get("retire") or 0), reste.get(l["item_code"], 0.0)
        if l.get("ajout") or r <= 1e-9 or m <= 1e-9:
            res.append(l)
            continue
        rendu = min(r, m)
        l = dict(l, retire=round(r - rendu, 6))
        if l["retire"] <= 1e-9:
            l.pop("retire")
        reste[l["item_code"]] = m - rendu
        rendus[l["item_code"]] = round(rendus.get(l["item_code"], 0.0) + rendu, 6)
        res.append(l)
    return res, {c: round(q, 6) for c, q in reste.items() if q > 1e-6}, rendus


def absorber_ajouts(lignes: list) -> tuple:
    """Le stock initial saisi, ses lignes « ajout » (ce qui manquait aux articles finis en négatif) et ses retraits
    (`retire` : quantité ôtée d'une ligne pour rapprocher le bilan des quantités d'ERPNext, voir `rapprocher_initial` ;
    négative, elle s'ajoute), sans que le total change (choix du propriétaire, 29/12/2026) : la valeur unitaire de
    chaque ligne saisie bouge du même taux. Le total reste celui de l'inventaire saisi.

    Rend (lignes, {"taux", "coefficient", "saisi", "ajouts", "retire_qty", "retire_valeur", "retire_articles"}) ;
    chaque ligne saisie garde sa valeur d'origine dans `valeur_saisie` (et sa quantité dans `qty_saisie` si elle a
    changé). `taux` : la baisse des valeurs saisies (négatif : une hausse). Si les ajouts valaient plus que tout
    l'inventaire, les lignes saisies tombent à zéro (taux 1), pas en dessous."""
    def reste(l):
        return max(float(l["qty"] or 0) - float(l.get("retire") or 0), 0.0)

    base = [l for l in lignes if not l.get("ajout")]
    ajouts = [l for l in lignes if l.get("ajout")]
    touchees = [l for l in lignes if abs(float(l.get("retire") or 0)) > 1e-9]
    saisi = sum(float(l["qty"] or 0) * float(l["valeur"] or 0) for l in base)
    brut = sum(reste(l) * float(l["valeur"] or 0) for l in base)
    ajoute = sum(reste(l) * float(l["valeur"] or 0) for l in ajouts)
    info = {"taux": 0.0, "coefficient": 1.0, "saisi": round(saisi, 3), "ajouts": round(ajoute, 3),
            "retire_qty": round(sum(float(l["qty"] or 0) - reste(l) for l in touchees), 6),
            "retire_valeur": round(sum((float(l["qty"] or 0) - reste(l)) * float(l["valeur"] or 0) for l in touchees), 3),
            "retire_articles": len({l["item_code"] for l in touchees})}
    if (ajoute <= 1e-9 and not touchees) or saisi <= 1e-9 or brut <= 1e-9:
        return lignes, info
    garde = max(saisi - ajoute, 0.0) / brut
    info.update(taux=round(1 - garde, 6), coefficient=round(garde, 6))

    def rendue(l, **plus):
        if not l.get("retire"):
            return dict(l, **plus) if plus else l
        return dict({k: v for k, v in l.items() if k != "retire"}, qty=round(reste(l), 6), qty_saisie=l["qty"], **plus)

    return ([rendue(l, valeur=float(l["valeur"] or 0) * garde, valeur_saisie=l["valeur"]) for l in base if reste(l) > 1e-9 or not l.get("retire")]
            + [rendue(l) for l in ajouts if reste(l) > 1e-9 or not l.get("retire")], info)


def detail_initial(lignes: list) -> list:
    """Le stock initial d'une fiche, article par article : ce qui a été saisi, ce que le rapprochement a retiré, ce
    qui a été ajouté pour ne jamais passer en négatif, et ce qui est retenu pour le calcul (`absorber_ajouts` : le
    total retenu est celui de l'inventaire saisi). Quantités et valeurs unitaires ; `total_saisi` et `total` en valeur.
    """
    art = {}

    def a(code):
        return art.setdefault(code, {"item_code": code, "qty_saisie": 0.0, "total_saisi": 0.0, "retire": 0.0, "ajoute": 0.0,
                                     "total_ajoute": 0.0, "qty": 0.0, "total": 0.0})

    for l in lignes:
        x, q, v = a(l["item_code"]), float(l["qty"] or 0), float(l["valeur"] or 0)
        if l.get("ajout"):
            q = max(q - float(l.get("retire") or 0), 0.0)      # un retrait négatif sur un ajout l'augmente
            x["ajoute"] += q
            x["total_ajoute"] += q * v
        else:
            x["qty_saisie"] += q
            x["total_saisi"] += q * v
            x["retire"] += float(l.get("retire") or 0)
    for l in absorber_ajouts(lignes)[0]:
        x = a(l["item_code"])
        x["qty"] += float(l["qty"] or 0)
        x["total"] += float(l["qty"] or 0) * float(l["valeur"] or 0)
    res = []
    for code in sorted(art):
        x = art[code]
        res.append({"item_code": code, "qty_saisie": round(x["qty_saisie"], 6),
                    "valeur_saisie": round(x["total_saisi"] / x["qty_saisie"], 6) if x["qty_saisie"] > 1e-9 else None,
                    "total_saisi": round(x["total_saisi"], 3), "retire": round(x["retire"], 6), "ajoute": round(x["ajoute"], 6),
                    "valeur_ajout": round(x["total_ajoute"] / x["ajoute"], 6) if x["ajoute"] > 1e-9 else None,
                    "qty": round(x["qty"], 6), "valeur": round(x["total"] / x["qty"], 6) if x["qty"] > 1e-9 else None,
                    "total": round(x["total"], 3)})
    return res


def rapprocher_initial(lignes: list, finales: list, cible: dict, marges: list | None = None) -> dict:
    """Ce qu'il faut ôter du stock initial pour que le bilan finisse près des quantités d'ERPNext (`cible` : {article:
    quantité}). `lignes` : le stock initial sans retrait ; `finales` : [{article: quantité finale}] de chaque année de
    la chaîne, calculées sans retrait, la dernière étant celle qu'on rapproche.

    Par article : le surplus de la dernière année, borné par ce que le stock initial contient et par la quantité
    finale de chaque année (rien ne doit finir en négatif) — et, si `marges` est donné ([{article: `qty_mini`}] de
    chaque année), par le stock le plus bas de chaque année : rien ne doit passer en négatif à aucune date. S'il en manque au bilan, la quantité est ajoutée (retrait
    négatif). Un article absent du stock initial n'est pas touché : son surplus vient des achats.
    Rend {article: quantité à retirer}."""
    q0 = {}
    for l in lignes:
        q0[l["item_code"]] = q0.get(l["item_code"], 0.0) + float(l["qty"] or 0)
    res = {}
    for code, q in q0.items():
        ecart = finales[-1].get(code, 0.0) - max(cible.get(code, 0.0), 0.0)
        if ecart > 1e-6:
            ecart = min([ecart, q] + [max(f.get(code, 0.0), 0.0) for f in finales + list(marges or [])])
        if abs(ecart) > 1e-6:
            res[code] = round(ecart, 6)
    return res


def doser(retraits: dict, part: float) -> dict:
    """Une part (0 à 1) des retraits de `rapprocher_initial` : de quoi viser un stock final plutôt que tout le
    rapprochement. Un retrait en unités entières reste en unités entières ; chaque article bascule d'une unité à son
    propre seuil (tiré de son code, toujours le même) : le total suit la part pas à pas, sans à-coup."""
    part = min(max(float(part), 0.0), 1.0)
    res = {}
    for code, q in retraits.items():
        if abs(q - round(q)) <= 1e-9:
            seuil = (zlib.crc32(str(code).encode()) % 997) / 997.0
            r = math.copysign(math.floor(abs(q) * part + seuil), q)
        else:
            r = round(q * part, 3)
        if abs(r) > 1e-6:
            res[code] = r
    return res


def poser_retraits(lignes: list, retraits: dict) -> list:
    """Le stock initial avec ses retraits (`retire`), répartis entre les lignes d'un même article selon leur quantité.
    Les quantités saisies ne sont pas modifiées : retirer la marque rend la liste d'origine."""
    q0 = {}
    for l in lignes:
        q0[l["item_code"]] = q0.get(l["item_code"], 0.0) + float(l["qty"] or 0)
    res = []
    for l in lignes:
        l = {k: v for k, v in l.items() if k != "retire"}
        r, q = retraits.get(l["item_code"], 0.0), q0[l["item_code"]]
        if abs(r) > 1e-6 and q > 1e-9:
            l["retire"] = round(r * float(l["qty"] or 0) / q, 6)
        res.append(l)
    return res


def comparer_quantites(lignes: list, erpnext: dict, fiches: dict | None = None, garder=None) -> dict:
    """À la fin de l'année, article par article : la quantité du bilan (d'après les factures) face à celle d'ERPNext.

    `lignes` : celles de `valoriser` (`qty_finale`, `cout_moyen`) ; `erpnext` : {article: quantité, tous dépôts} ;
    `fiches` : {article: {"nom", "unite"}} pour les articles qu'ERPNext a et que le bilan ne connaît pas.
    `ecart` = bilan − ERPNext : positif, le bilan en garde plus qu'ERPNext ; négatif, il en a moins. `valeur` : l'écart
    au coût moyen du bilan (None si le bilan n'a aucun coût pour l'article). Les articles à zéro des deux côtés sont
    laissés de côté, sauf ceux de `garder` (un article que l'inventaire de fin d'année a ramené à zéro doit rester
    visible) — ceux-là sont listés sans entrer dans les totaux. Le plus gros écart d'abord (en valeur, puis en quantité).
    """
    par = {l["item_code"]: l for l in lignes}
    res = []
    tot = {"articles": 0, "identiques": 0, "qty_bilan": 0.0, "qty_erpnext": 0.0,
           "en_plus": {"articles": 0, "qty": 0.0, "valeur": 0.0}, "en_moins": {"articles": 0, "qty": 0.0, "valeur": 0.0}}
    for code in sorted(set(par) | set(erpnext)):
        l = par.get(code) or {}
        b, q = float(l.get("qty_finale") or 0), float(erpnext.get(code) or 0)
        vide = abs(b) <= 1e-6 and abs(q) <= 1e-6
        if vide and code not in (garder or ()):
            continue
        fiche = (fiches or {}).get(code) or {}
        cout = l.get("cout_moyen")
        ecart = round(b - q, 6)
        valeur = round(ecart * cout, 3) if cout is not None else None
        res.append({"item_code": code, "nom": l.get("nom") or fiche.get("nom") or "", "unite": l.get("unite") or fiche.get("unite") or "",
                    "qty_bilan": round(b, 6), "qty_erpnext": round(q, 6), "ecart": ecart, "cout": cout, "valeur": valeur,
                    "au_bilan": code in par})
        if vide:
            continue
        tot["articles"] += 1
        tot["qty_bilan"] += b
        tot["qty_erpnext"] += q
        if abs(ecart) <= 1e-6:
            tot["identiques"] += 1
            continue
        x = tot["en_plus"] if ecart > 0 else tot["en_moins"]
        x["articles"] += 1
        x["qty"] += abs(ecart)
        x["valeur"] += abs(valeur or 0.0)
    for k in ("qty_bilan", "qty_erpnext"):
        tot[k] = round(tot[k], 3)
    for x in (tot["en_plus"], tot["en_moins"]):
        x["qty"], x["valeur"] = round(x["qty"], 3), round(x["valeur"], 3)
    res.sort(key=lambda r: (-abs(r["valeur"] or 0.0), -abs(r["ecart"]), r["item_code"]))
    return {"lignes": res, "totaux": tot}


def ecarts_vers_cible(lignes: list, cible: dict, date: str | None = None, seulement=None) -> list:
    """L'écart de fin d'année qui ramène le stock du bilan aux quantités d'ERPNext (`cible` : {article: quantité}) —
    choix du propriétaire (30/12/2026) : un écart « à la main », calculé, à la place des inventaires d'ERPNext.
    `lignes` : le stock de l'année calculé SANS écart d'inventaire. Par article : quantité d'ERPNext − quantité du
    bilan ; un stock négatif dans ERPNext vise zéro ; un article vendu avant un achat daté de l'année suivante
    (`qty_avance`) n'est pas touché. `seulement` : les articles dont le propriétaire a lui-même validé la quantité de
    fin d'année — seuls ceux-là reçoivent un écart, et sa décision passe avant tout.
    Rend [{"item_code", "qty", "valeur": 0.0, "date", "sans_cout"}] — `sans_cout` : trouvé en plus alors que le bilan
    ne lui connaît aucun coût (à valoriser par l'appelant)."""
    par = {l["item_code"]: l for l in lignes}
    res = []
    for code in sorted((set(par) | set(cible)) if seulement is None else set(seulement)):
        l = par.get(code) or {}
        if seulement is None and float(l.get("qty_avance") or 0) > 1e-6:
            continue
        ecart = max(float(cible.get(code) or 0), 0.0) - float(l.get("qty_finale") or 0)
        if abs(ecart) > 1e-6:
            res.append({"item_code": code, "qty": round(ecart, 6), "valeur": 0.0, "date": date,
                        "sans_cout": ecart > 0 and l.get("cout_moyen") is None})
    return res


def reporter(lignes: list) -> list:
    """Le stock final d'une année devient le stock initial de la suivante : quantité finale, au coût moyen.

    Un article fini à zéro ou en négatif (plus de sorties facturées que de stock connu) repart de zéro — sauf ce qui
    a été vendu avant un achat déjà saisi, daté de l'année suivante (`qty_avance`) : il repart en négatif d'autant, au
    prix de cet achat, et l'achat le couvre à sa date (ligne « avance »).
    """
    return ([{"item_code": l["item_code"], "qty": l["qty_finale"], "valeur": l["cout_moyen"]}
             for l in lignes if l["qty_finale"] > 1e-6 and l["cout_moyen"] is not None]
            + [{"item_code": l["item_code"], "qty": -l["qty_avance"], "valeur": l["cout_moyen"], "avance": True}
               for l in lignes if l["qty_finale"] < -1e-6 and l.get("qty_avance", 0) > 1e-6 and l["cout_moyen"] is not None])
