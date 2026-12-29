"""Registre persistant des mouvements bancaires (DocType `BRS Bank Movement`).

POURQUOI CE MODULE EXISTE
-------------------------
`bank/movements.fetch_latest_movements()` ne rend QUE le dernier fichier exporte, et chaque nouvel
export REMPLACE le precedent (cf. `movements.refresh_movements`). Sans memoire, deux consequences :
  - « ce qui reste a identifier » se limite a la fenetre courante, donc n'est pas une reponse ;
  - tout arbitrage humain (« ce mouvement n'a pas a etre rapproche ») serait perdu au refresh suivant.

Le registre est cette memoire. Il est alimente par upsert idempotent et n'ecrase JAMAIS ce qu'un
humain a decide.

LA CLE N'EST PAS LA REFERENCE BANCAIRE
--------------------------------------
Constat sur donnees reelles : `FT23291KR3ZG` porte A LA FOIS le credit `ENC CHEQ TN NUM 90017253`
(2 094,000) ET son debit `COM ENC CHEQUE TN` (2,856). Une commission et l'operation qui l'a generee
partagent la meme reference. Dedupliquer par reference seule les confondrait — et ruinerait le
regroupement journalier des frais bancaires, qui doit justement les distinguer.

La cle est donc l'empreinte de (date, reference, debit, credit). Le LIBELLE en est volontairement
exclu : sa casse varie d'un export a l'autre ('Encaiss cheque preavise' vs 'ENCAISS CHEQUE
PREAVISE'), ce qui creerait des doublons fantomes a chaque re-import.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter

import frappe
from frappe.utils import flt, now_datetime

DOCTYPE = "BRS Bank Movement"

# UNE LIGNE = UN MOUVEMENT D'UNE BANQUE (16/11/2026 : la BIAT rejoint Zitouna).
# Tout le code historique — rapprochements, frais, solde, dossier mensuel — raisonne sur LE compte
# Zitouna. Il continue de ne voir que lui : chaque lecture du registre porte la banque, et la valeur
# par defaut est Zitouna. Une autre banque se lit en la nommant, jamais par accident.
BANQUE_DEFAUT = "Zitouna"
BANQUES = (BANQUE_DEFAUT, "BIAT")
#: Condition SQL pour les requetes ecrites a la main sur le registre (valeur fixe, pas une saisie).
SQL_BANQUE_DEFAUT = "`banque` = '%s'" % BANQUE_DEFAUT


def filtre_banque(banque: str = None) -> dict:
    """Le filtre `get_all` d'une banque (Zitouna par defaut). Refuse un nom inconnu."""
    banque = banque or BANQUE_DEFAUT
    if banque not in BANQUES:
        frappe.throw(f"Banque inconnue : {banque}")
    return {"banque": banque}

# Champs poses par la classification. Regroupes ici parce que `apply_classifications` doit pouvoir
# les remettre a zero quand un mouvement cesse d'etre reconnu (une regle retiree, par exemple).
CLASSIFICATION_FIELDS = (
    "categorie", "regle", "groupe", "statut", "raison", "document_type", "document_name",
    "montant_document", "ecart",
)

# Champs qu'un humain renseigne et que la machine ne touche jamais.
HUMAN_FIELDS = ("ignore_manuel", "ignore_motif", "note", "arbitrage_cb",
                "lien_manuel", "lien_pieces", "lien_motif", "lien_par", "lien_le")

# Ce qu'un rattachement manuel peut designer : les deux natures de piece qui touchent la banque.
DOCTYPES_RATTACHABLES = ("Journal Entry", "Payment Entry")


def champs_arbitrage_cb():
    """Le registre reste lisible en attendant la synchronisation du DocType."""
    return ["arbitrage_cb"] if frappe.db.has_column(DOCTYPE, "arbitrage_cb") else []


def arbitrage_cb(m):
    """Décision posée sur cette ligne et sa jumelle, indépendante du rattachement à une pièce."""
    valeur = m.get("arbitrage_cb")
    if valeur is None or valeur == "":
        return None
    try:
        choix = json.loads(valeur) if isinstance(valeur, str) else valeur
    except (ValueError, RecursionError):
        choix = None
    if (isinstance(choix, dict) and isinstance(choix.get("autre"), str) and choix["autre"]
            and choix.get("decision") in ("confirmer", "separer")
            and all(isinstance(choix.get(champ, ""), str) for champ in ("le", "par", "motif"))
            and (choix["decision"] == "separer" or (
                isinstance(choix.get("pieces"), list) and all(isinstance(n, str) and n for n in choix["pieces"])))):
        return choix
    # Une décision illisible ne vaut jamais permission de reformer la paire.
    return {"decision": "invalide"}


def _montant_cle(valeur):
    # Les lignes du registre sont déjà au millime. Ne solliciter l'arrondi du site
    # que pour un import plus précis (hors site, flt(v, 3) peut rendre zéro).
    montant = flt(valeur)
    return montant if montant == round(montant, 3) else flt(montant, 3)


def movement_key(m: dict, banque: str = None) -> str:
    """Empreinte stable d'un mouvement : sha1 tronque de (date, reference, debit, credit).
    Pour une autre banque que Zitouna, son nom entre dans l'empreinte : deux banques peuvent porter
    le meme jour la meme reference et le meme montant sans se confondre. Les cles Zitouna, elles,
    ne changent pas."""
    d = m.get("date")
    prefixe = "" if (banque or BANQUE_DEFAUT) == BANQUE_DEFAUT else banque + "|"
    payload = prefixe + "%s|%s|%.3f|%.3f" % (
        d.isoformat() if hasattr(d, "isoformat") else (str(d or "")),
        (m.get("reference") or "").strip().upper(),
        _montant_cle(m.get("debit")),
        _montant_cle(m.get("credit")),
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:20]


def assign_keys(movements: list, banque: str = None) -> list:
    """Rend [(cle, mouvement), ...] en desambiguisant les lignes STRICTEMENT identiques.

    Un releve peut porter deux fois la meme operation le meme jour pour le meme montant et la meme
    reference (deux commissions identiques, par exemple). Elles sont alors suffixees `-2`, `-3`...
    dans l'ordre d'apparition — stable, l'export etant trie par date.
    """
    seen = Counter()
    out = []
    for m in movements:
        base = movement_key(m, banque or m.get("banque"))
        seen[base] += 1
        n = seen[base]
        out.append((base if n == 1 else f"{base}-{n}", m))
    return out


def _row_values(cle: str, m: dict) -> dict:
    """Champs FACTUELS d'un mouvement (ce que la banque dit), hors classification et hors humain."""
    from bank_retenue_sync.bank.movements import _norm_op

    debit, credit = flt(m.get("debit"), 3), flt(m.get("credit"), 3)
    return {
        "cle": cle,
        "date": m.get("date"),
        "date_valeur": m.get("date_valeur"),
        "operation": (m.get("operation") or "")[:1000],
        "operation_norm": _norm_op(m.get("operation"))[:140],
        "reference": (m.get("reference") or "").strip(),
        "debit": debit,
        "credit": credit,
        "montant": debit or credit,
        "sens": "Debit" if debit else "Credit",
    }


def upsert_movements(movements: list, snapshot_run: str = None, origine: str = "export",
                     banque: str = None) -> dict:
    """Insere les mouvements inconnus, rafraichit la trace de vue des connus.

    IDEMPOTENT. Sur une ligne deja connue, seuls `dernier_import` et `snapshot_run` bougent :
    ni la classification ni les champs humains ne sont retouches. Rejouer le meme export deux fois
    de suite ne cree donc aucun doublon et ne perd aucune decision.

    Retourne {"crees", "revus", "cles"}.
    """
    banque = filtre_banque(banque)["banque"]
    pairs = assign_keys(movements, banque)
    if not pairs:
        return {"crees": 0, "revus": 0, "cles": []}

    cles = [c for c, _ in pairs]
    connus = set()
    # Requetes par lots : la clause IN d'un export de 4 mois depasse vite le confort de MariaDB.
    for i in range(0, len(cles), 500):
        lot = cles[i:i + 500]
        connus.update(
            r[0] for r in frappe.db.get_all(
                DOCTYPE, filters={"cle": ["in", lot]}, fields=["cle"], as_list=True,
                limit_page_length=0)
        )

    now = now_datetime()
    crees = revus = 0
    for cle, m in pairs:
        if cle in connus:
            frappe.db.set_value(DOCTYPE, cle, {
                "dernier_import": now,
                "snapshot_run": snapshot_run,
            }, update_modified=False)
            revus += 1
            continue
        doc = frappe.new_doc(DOCTYPE)
        doc.update(_row_values(cle, m))
        doc.banque = banque
        doc.statut = "Orphelin"          # tant que la classification n'est pas passee
        doc.origine = origine
        doc.snapshot_run = snapshot_run
        doc.premiere_vue = now
        doc.dernier_import = now
        doc.raw_payload = json.dumps(m, default=str, ensure_ascii=False)
        doc.insert(ignore_permissions=True)
        crees += 1
    return {"crees": crees, "revus": revus, "cles": cles}


def apply_classifications(classifications: list, snapshot_run: str = None) -> dict:
    """Ecrit le resultat du moteur de classification sur les lignes du registre.

    L'ARBITRAGE HUMAIN PRIME : toute ligne portant `ignore_manuel` est sautee. C'est le point ou
    l'utilisateur perdrait confiance dans l'outil si la machine repassait derriere lui.

    `classifications` : objets ou dicts portant au moins `cle`, `categorie`, `statut`.
    Retourne {"maj", "ignores", "absents"}.
    """
    from bank_retenue_sync.expenses import ordres

    maj = ignores = absents = 0
    champs = ["name", "ignore_manuel", "regle"] + champs_arbitrage_cb()
    for c in classifications:
        c = c if isinstance(c, dict) else c.__dict__
        cle = c.get("cle")
        if not cle:
            continue
        row = frappe.db.get_value(DOCTYPE, cle, champs, as_dict=True, for_update=True)
        if not row:
            absents += 1
            continue
        # Un reclassement commencé avant l'arbitrage ne doit pas le contredire.
        if row.ignore_manuel or arbitrage_cb(row) != arbitrage_cb(c):
            ignores += 1
            continue
        values = {f: c.get(f) for f in CLASSIFICATION_FIELDS}
        # La confirmation peut être plus récente que le calcul, et une référence
        # bancaire peut manquer. Le lien de l'ordre prime sur la règle de libellé.
        if row.regle == ordres.REGLE_TRAITE:
            ordre = ordres.ordre_vire(cle, verrouiller=True)
            if ordre and ordre.type_depense == ordres.TYPE_TRAITE:
                values = ordres.classement_traite(ordre, ordre.journal_entry)
        elif values["regle"] == ordres.REGLE_TRAITE:
            # Détachement intervenu pendant le classement BIAT.
            continue
        if snapshot_run:
            values["snapshot_run"] = snapshot_run
        frappe.db.set_value(DOCTYPE, cle, values, update_modified=False)
        maj += 1
    return {"maj": maj, "ignores": ignores, "absents": absents}


def registry_as_movements(date_from=None, date_to=None, categorie=None, sens=None, banque=None) -> list:
    """Rend les lignes du registre AU FORMAT DICT NU de `bank/movements.py`.

    C'est la brique qui rend tout le code existant (matching, especes, classify, engine) utilisable
    HORS LIGNE : sans tej-bank-service joignable, le registre devient la source de mouvements.
    Indispensable ici, ou le microservice tourne dans un autre devcontainer.

    `banque` : Zitouna par défaut. Une lecture explicitement ciblée garde sa banque
    pour que la clé du mouvement et le compte de l'ordre soient vérifiés ensemble.
    """
    filters = filtre_banque(banque)
    if date_from:
        filters.setdefault("date", ["between", [date_from, date_to or "2999-12-31"]])
    elif date_to:
        filters["date"] = ["<=", date_to]
    if categorie:
        filters["categorie"] = categorie
    if sens:
        filters["sens"] = sens
    rows = frappe.db.get_all(
        DOCTYPE, filters=filters, limit_page_length=0, order_by="date asc, creation asc",
        fields=["name", "date", "date_valeur", "operation", "reference", "debit", "credit", "groupe"]
        + champs_arbitrage_cb())
    origine = {"banque": banque} if banque else {}
    return [
        {
            **origine,
            "cle": r.name,  # conserve le suffixe des lignes identiques (assign_keys)
            "groupe": r.groupe,
            "arbitrage_cb": arbitrage_cb(r),
            "date": r.date,
            "date_valeur": r.date_valeur,
            "operation": r.operation or "",
            "reference": r.reference or "",
            "debit": flt(r.debit, 3),
            "credit": flt(r.credit, 3),
        }
        for r in rows
    ]


def import_from_bank_transactions(bank_account: str = None) -> dict:
    """Recupere les mouvements saisis via le module bancaire natif d'ERPNext.

    Le DocType `Bank Transaction` contient un import de releve Zitouna realise en 2023 puis
    abandonne (toutes les lignes sont restees `Pending`, rien n'a ete rapproche). Ce sont les
    SEULES donnees bancaires reelles disponibles hors tej-bank-service : elles servent de jeu
    d'essai au moteur de classification.

    LECTURE SEULE sur `tabBank Transaction` : rien n'y est modifie, le Bank Reconciliation Tool
    natif reste intact.
    """
    filters = {"docstatus": ["<", 2]}
    if bank_account:
        filters["bank_account"] = bank_account
    rows = frappe.db.get_all(
        "Bank Transaction", filters=filters, limit_page_length=0, order_by="date asc",
        fields=["date", "description", "reference_number", "deposit", "withdrawal"])
    movements = [
        {
            "date": r.date,
            "date_valeur": r.date,
            "operation": r.description or "",
            "reference": (r.reference_number or "").strip(),
            "debit": flt(r.withdrawal, 3),
            "credit": flt(r.deposit, 3),
        }
        for r in rows
    ]
    return upsert_movements(movements, origine="bank_transaction")


def pieces_du_lien(valeur, types=DOCTYPES_RATTACHABLES) -> list:
    """Le champ `lien_pieces` (JSON) -> [{"doctype", "name"}], tolerant : vide ou illisible -> [].
    Fonction pure."""
    if not valeur:
        return []
    try:
        brut = json.loads(valeur) if isinstance(valeur, str) else valeur
    except (TypeError, ValueError):
        return []
    out = []
    for p in brut or []:
        if isinstance(p, dict) and p.get("doctype") in types and p.get("name"):
            out.append({"doctype": p["doctype"], "name": str(p["name"]).strip()})
    return out


def liens_manuels(banque: str = None) -> dict:
    """{cle: {"pieces": [{doctype, name}], "motif", "par"}} des mouvements rattaches a la main."""
    rows = frappe.db.get_all(DOCTYPE, filters={"lien_manuel": 1, **filtre_banque(banque)}, limit_page_length=0,
                             fields=["name", "lien_pieces", "lien_motif", "lien_par"])
    return {r.name: {"pieces": pieces_du_lien(r.lien_pieces), "motif": r.lien_motif or "",
                     "par": r.lien_par or ""}
            for r in rows if pieces_du_lien(r.lien_pieces)}


def marquer_lien(cle: str, pieces: list, motif: str, par: str) -> None:
    """Arbitrage humain : ce mouvement correspond a ces pieces (une ou plusieurs). Leve une
    eventuelle mise a l'ecart : rattacher, c'est dire que le mouvement EST rapproche."""
    frappe.db.set_value(DOCTYPE, cle, {
        "lien_manuel": 1,
        "lien_pieces": json.dumps(pieces_du_lien(pieces), ensure_ascii=False),
        "lien_motif": motif,
        "lien_par": par,
        "lien_le": now_datetime(),
        "ignore_manuel": 0,
        "ignore_motif": None,
    })


def retirer_lien(cle: str) -> None:
    frappe.db.set_value(DOCTYPE, cle, {"lien_manuel": 0, "lien_pieces": None, "lien_motif": None,
                                       "lien_par": None, "lien_le": None})


def marquer_ignore(cles, motif: str = None, ignore: bool = True) -> int:
    """Arbitrage humain : ces mouvements n'ont pas a etre rapproches (ou le redeviennent)."""
    from bank_retenue_sync.expenses import ordres

    if isinstance(cles, str):
        cles = [cles]
    n = 0
    for cle in cles:
        ligne = frappe.db.get_value(DOCTYPE, cle, ["name", "regle"], as_dict=True, for_update=True)
        if not ligne:
            continue
        if ligne.regle == ordres.REGLE_TRAITE:
            frappe.throw("Détachez d’abord la traite confirmée.")
        frappe.db.set_value(DOCTYPE, cle, {
            "ignore_manuel": 1 if ignore else 0,
            "ignore_motif": motif if ignore else None,
            "statut": "Ignore" if ignore else "Orphelin",
        })
        n += 1
    return n
