"""Dépense saisie sur la mauvaise banque : la retrouver depuis le relevé, et la corriger.

DÉCISION UTILISATEUR (16/12/2026)
---------------------------------
« si c'est virement ou carte demande autre question sur la banque c'est pas grave avec des mechanisme de
basculement si il ya des erreur ». La dépense demande désormais sa banque (customization_app) ; ce module
rattrape les erreurs qui passeront quand même.

Cas d'origine : ACC-JV-2026-01202, « Pack Entreprise WinSMS » 1 667, saisie depuis la caisse au crédit de
ZITOUNA (la caisse ne connaissait que Zitouna) alors que l'argent est sorti de la BIAT le 15/12 —
« Virement tunisie autre banque MYBT709744859900 », référence `FT26349000409028\\TN1`. La dépense citait
pourtant la bonne référence : « Réf de paiement : FT26349000409028 ».

LE DÉCLENCHEUR EST LA LIGNE DU RELEVÉ, JAMAIS LA DÉPENSE
--------------------------------------------------------
« Pas encore vue sur Zitouna » ne prouve rien : un chèque peut être encaissé des semaines plus tard. C'est
une SORTIE d'une banque qui cherche sa pièce sur l'autre banque.

DEUX DEGRÉS DE CERTITUDE
------------------------
  - SÛR : la pièce de l'autre banque cite la référence du mouvement (normalisée, cf.
    `reference_normalisee`) ET porte le même montant au millime, et AUCUNE pièce de la banque du
    mouvement ne cite cette référence. -> écriture de correction automatique.
  - PAR LE MONTANT SEUL (carte, virement saisi sans référence) : même montant, à quelques jours, pièce
    jamais vue sur le relevé de sa propre banque. Les montants se répètent (11,400 deux fois depuis le
    01/10) : JAMAIS de correction automatique, une proposition et un bouton « Basculer ».

L'ÉCRITURE DE CORRECTION
------------------------
    Dr  la banque saisie à tort       montant
    Cr  la banque réellement débitée  montant

Datée du jour de la sortie, elle cite la référence bancaire (c'est par elle que la classification des
deux banques la retrouve) et la pièce d'origine, qui reste INTACTE : ni annulation, ni recréation, ses
pièces jointes et ses liens restent en place. Sa référence (`cheque_no`) est la clé d'idempotence :
« Correction de banque — <pièce> » n'existe qu'une fois.
"""
from __future__ import annotations

import re

import frappe
from frappe.utils import getdate

#: Référence (`cheque_no`) de l'écriture de correction, suivie du nom de la pièce corrigée.
PREFIXE = "Correction de banque — "
#: Écart de dates admis entre une sortie et une pièce rapprochée par le seul montant.
FENETRE_JOURS = 15
#: Une référence plus courte se retrouve par hasard dans n'importe quel texte (`lookup.MIN_REF_LEN`).
MIN_REF = 6
#: « Même montant » : au millime (même convention que `reglement.TOLERANCE`).
TOLERANCE = 0.005
#: Pièces dont on cherche l'erreur de banque : les plus anciennes sont arbitrées depuis longtemps.
PROFONDEUR_JOURS = 120
#: Les sorties dont la banque peut s'être trompée de pièce : virements et chèques émis, et les débits que
#: rien ne reconnaît. Jamais un frais, un prêt, un impôt : ils n'ont pas de dépense de caisse en face.
CATEGORIES = ("virement_emis", "cheque_emis", "")

ZITOUNA = "Zitouna"
BIAT = "BIAT"


def _m(valeur) -> float:
    """Un montant au millime. Pas `flt(v, 3)` : hors site (tests purs), il rend 0."""
    try:
        return round(float(valeur or 0), 3)
    except (TypeError, ValueError):
        return 0.0


def reference_normalisee(reference) -> str:
    """La référence bancaire telle qu'une pièce la cite. Pur.

    La BIAT suffixe la sienne : « FT26349000409028\\TN1 » au relevé, « FT26349000409028 » sur la dépense.
    On garde la partie avant le premier séparateur (barre oblique inverse, barre, espace)."""
    texte = str(reference or "").strip().upper()
    return re.split(r"[\\/\s]", texte, maxsplit=1)[0] if texte else ""


def cle_correction(piece: str) -> str:
    return PREFIXE + str(piece or "")


def est_technique(cheque_no) -> bool:
    """Une écriture qui n'est pas une dépense : cumul mensuel des frais (Zitouna « Frais bancaire… », BIAT
    « BIAT frais bancaires … ») ou correction de banque. Elle cite des références bancaires par dizaines, et
    ne doit jamais passer pour la pièce d'une sortie. Pur."""
    texte = str(cheque_no or "")
    return texte.startswith(PREFIXE) or texte.upper().startswith(("FRAIS BANCAIRE", "BIAT FRAIS BANCAIRES"))


def _jours(a, b) -> int:
    return abs((getdate(a) - getdate(b)).days)


def marquer_vues(pieces: list, mouvements: list, fenetre: int = FENETRE_JOURS) -> list:
    """Pose `vue` sur chaque pièce que le relevé de SA banque montre déjà. Pur.

    Vue = un mouvement de sa banque la désigne (`document_name`), ou cite une référence qu'elle porte, ou a
    son montant au millime dans la fenêtre. Une pièce vue n'est jamais proposée pour une bascule « par le
    montant » : sa banque l'a déjà payée."""
    par_banque = {}
    for m in mouvements:
        if _m(m.get("debit")) > 0:
            par_banque.setdefault(m.get("banque"), []).append(
                (m.get("document_name"), reference_normalisee(m.get("reference")), _m(m.get("debit")), m.get("date")))
    for p in pieces:
        p["vue"] = any(
            doc == p["name"]
            or (len(ref) >= MIN_REF and ref in p["texte"])
            or (abs(debit - p["montant"]) <= TOLERANCE and jour and p.get("date") and _jours(jour, p["date"]) <= fenetre)
            for doc, ref, debit, jour in par_banque.get(p["banque"], []))
    return pieces


def detecter(mouvements: list, pieces: list, fenetre: int = FENETRE_JOURS) -> list:
    """Les sorties du relevé payées par une banque mais saisies sur l'autre. Pur.

    `mouvements` : débits du registre des deux banques — {cle, banque, date, debit, reference, operation,
    categorie, statut, lien_manuel, ignore_manuel}.
    `pieces` : sorties d'ERPNext sur un compte bancaire — {doctype, name, banque, compte, montant, date,
    texte (MAJUSCULES), corrigee, vue}.
    -> [{"mode": "sure", "mouvement", "piece"}] ou [{"mode": "montant", "mouvement", "candidats"}]."""
    out = []
    for m in mouvements:
        if m.get("lien_manuel") or m.get("ignore_manuel") or (m.get("categorie") or "") not in CATEGORIES:
            continue
        montant = _m(m.get("debit"))
        if montant <= 0:
            continue
        banque = m.get("banque")
        ref = reference_normalisee(m.get("reference"))
        citants = [p for p in pieces if len(ref) >= MIN_REF and ref in p["texte"]]
        if any(p["banque"] == banque for p in citants):
            continue                    # une pièce de SA banque cite la référence : la banque est la bonne
        sures = [p for p in citants if not p.get("corrigee") and abs(p["montant"] - montant) <= TOLERANCE]
        if len(sures) == 1:
            out.append({"mode": "sure", "mouvement": m, "piece": sures[0]})
            continue
        if sures:
            # Deux pièces citent la même référence au même montant : on ne choisit pas, on propose.
            out.append({"mode": "montant", "mouvement": m, "candidats": sures[:3]})
            continue
        if m.get("statut") == "Identifie" or not m.get("date"):
            continue
        candidats = [p for p in pieces
                     if p["banque"] != banque and not p.get("corrigee") and not p.get("vue")
                     and abs(p["montant"] - montant) <= TOLERANCE and p.get("date")
                     and _jours(p["date"], m["date"]) <= fenetre]
        if candidats:
            out.append({"mode": "montant", "mouvement": m, "candidats": candidats[:3]})
    return out


def lignes_correction(montant: float, compte_saisi: str, compte_reel: str) -> list:
    """Dr la banque saisie à tort / Cr la banque réellement débitée. Pur."""
    montant = _m(montant)
    return [{"account": compte_saisi, "debit": montant}, {"account": compte_reel, "credit": montant}]


def remarque_correction(mouvement: dict, piece: dict, par: str = None) -> str:
    """Le libellé de l'écriture de correction. Il cite la référence bancaire normalisée : c'est elle que la
    classification des deux banques cherche. Pur."""
    ref = reference_normalisee(mouvement.get("reference"))
    jour = getdate(mouvement["date"]).strftime("%d/%m/%Y") if mouvement.get("date") else "?"
    texte = (f"{PREFIXE}{piece['name']} : saisie sur {piece['banque']}, mais l'argent est sorti de "
             f"{mouvement.get('banque')} le {jour} ({' '.join(str(mouvement.get('operation') or '').split())}, "
             f"{_m(mouvement.get('debit')):.3f}).")
    if ref:
        texte += f"\nRéf. bancaire : {ref}"
    texte += "\nLa pièce d'origine reste inchangée ; cette écriture déplace son paiement sur la bonne banque."
    texte += f"\nBasculée par {par}." if par else "\nBasculée automatiquement : même référence et même montant."
    return texte


def texte_proposition(proposition: dict) -> str:
    """La raison posée sur la ligne du relevé quand la bascule n'est qu'une proposition. Pur."""
    noms = ", ".join(f"{p['name']} ({p['banque']}, {p['montant']:.3f})" for p in proposition["candidats"])
    if len(proposition["candidats"]) == 1:
        return (f"Saisie sur l’autre banque ? {noms} a le même montant et n’est jamais sortie de sa banque — "
                f"« 🔁 Basculer » si c’est bien elle")
    return f"Saisie sur l’autre banque ? plusieurs pièces du même montant : {noms} — à trancher"


# ---------------------------------------------------------------------------
# Avec le site
# ---------------------------------------------------------------------------

def comptes() -> dict:
    """{banque: compte comptable}."""
    from bank_retenue_sync.facturation.reglement import compte_de_la_banque

    return {b: compte_de_la_banque(b) for b in (ZITOUNA, BIAT)}


def corrections_existantes() -> dict:
    """{pièce corrigée: écriture de correction} (brouillon ou validée)."""
    return {e.cheque_no[len(PREFIXE):]: e.name
            for e in frappe.get_all("Journal Entry", filters={"cheque_no": ["like", PREFIXE + "%"],
                                                              "docstatus": ["<", 2]},
                                    fields=["name", "cheque_no"])}


def charger_mouvements() -> list:
    from bank_retenue_sync.bank import registry

    return frappe.db.get_all(
        registry.DOCTYPE, filters={"banque": ["in", [ZITOUNA, BIAT]], "debit": [">", 0]},
        limit_page_length=0, order_by="date asc",
        fields=["name as cle", "banque", "date", "debit", "reference", "operation", "categorie", "statut",
                "document_name", "lien_manuel", "ignore_manuel"])


def charger_pieces(mouvements: list) -> list:
    """Les SORTIES d'ERPNext sur les deux comptes bancaires (Journal Entry et Payment Entry validées), depuis
    `PROFONDEUR_JOURS` et jamais avant le premier mouvement du registre de leur banque — avant, on ne sait
    pas si le relevé les montre."""
    from frappe.utils import add_days, nowdate

    par_compte = {c: b for b, c in comptes().items()}
    debuts = {}
    for m in mouvements:
        if m.get("date") and (m["banque"] not in debuts or getdate(m["date"]) < debuts[m["banque"]]):
            debuts[m["banque"]] = getdate(m["date"])
    plancher = getdate(add_days(nowdate(), -PROFONDEUR_JOURS))
    corrigees = corrections_existantes()
    rows = frappe.db.sql(
        """select gl.voucher_type, gl.voucher_no, gl.account, min(gl.posting_date) as date,
                  sum(gl.credit) - sum(gl.debit) as sortie
           from `tabGL Entry` gl
           where gl.is_cancelled = 0 and gl.account in %(comptes)s and gl.posting_date >= %(plancher)s
             and gl.voucher_type in ('Journal Entry', 'Payment Entry')
           group by gl.voucher_type, gl.voucher_no, gl.account
           having sortie > 0""", {"comptes": tuple(par_compte), "plancher": plancher}, as_dict=True)
    textes = {}
    noms_je = [r.voucher_no for r in rows if r.voucher_type == "Journal Entry"]
    noms_pe = [r.voucher_no for r in rows if r.voucher_type == "Payment Entry"]
    for e in (frappe.get_all("Journal Entry", filters={"name": ["in", noms_je]},
                             fields=["name", "cheque_no", "user_remark", "remark"]) if noms_je else []):
        textes[("Journal Entry", e.name)] = (e.cheque_no, " ".join(str(e.get(k) or "") for k in ("cheque_no", "user_remark", "remark")))
    for e in (frappe.get_all("Payment Entry", filters={"name": ["in", noms_pe]},
                             fields=["name", "reference_no", "remarks"]) if noms_pe else []):
        textes[("Payment Entry", e.name)] = (None, " ".join(str(e.get(k) or "") for k in ("reference_no", "remarks")))
    pieces = []
    for r in rows:
        banque = par_compte[r.account]
        if banque not in debuts or getdate(r.date) < debuts[banque]:
            continue
        cheque_no, texte = textes.get((r.voucher_type, r.voucher_no), (None, ""))
        if est_technique(cheque_no):
            continue
        pieces.append({"doctype": r.voucher_type, "name": r.voucher_no, "banque": banque, "compte": r.account,
                       "montant": _m(r.sortie), "date": r.date, "texte": texte.upper(),
                       "corrigee": r.voucher_no in corrigees})
    return marquer_vues(pieces, mouvements)


def propositions(mouvements: list = None, pieces: list = None) -> dict:
    """{cle du mouvement: proposition} pour les bascules « par le montant » — affichées, jamais appliquées."""
    mouvements = mouvements if mouvements is not None else charger_mouvements()
    pieces = pieces if pieces is not None else charger_pieces(mouvements)
    return {d["mouvement"]["cle"]: d for d in detecter(mouvements, pieces) if d["mode"] == "montant"}


def corriger(mouvement: dict, piece: dict, par: str = None, insert: bool = True):
    """L'écriture de correction d'UNE pièce. Idempotente : une correction déjà là est rendue telle quelle.
    Ni commit, ni reclassement : l'appelant les porte."""
    from bank_retenue_sync.encaissement.pending import COMPANY
    from bank_retenue_sync.expenses import journal

    cle = cle_correction(piece["name"])
    deja = frappe.db.get_value("Journal Entry", {"cheque_no": cle, "docstatus": ["<", 2]}, "name")
    if deja:
        return frappe.get_doc("Journal Entry", deja)
    reel = comptes()[mouvement["banque"]]
    if reel == piece["compte"]:
        frappe.throw(f"{piece['name']} est déjà sur {mouvement['banque']} : rien à basculer.")
    je = journal.build_journal_entry(
        COMPANY, getdate(mouvement["date"]), lignes_correction(mouvement["debit"], piece["compte"], reel),
        remark=remarque_correction(mouvement, piece, par), cheque_no=cle, cheque_date=getdate(mouvement["date"]))
    if insert:
        je.insert(ignore_permissions=True)
        if journal._auto_submit_enabled():
            je.submit()
        je.add_comment("Comment", remarque_correction(mouvement, piece, par).replace("\n", "<br>"))
        frappe.get_doc(piece["doctype"], piece["name"]).add_comment(
            "Comment", f"Paiement déplacé sur {mouvement['banque']} par {je.name} : l'argent est sorti de "
                       f"{mouvement['banque']}, pas de {piece['banque']}.")
    return je


def basculer(insert: bool = True) -> list:
    """Le passage automatique : chaque bascule SÛRE reçoit son écriture de correction. -> bilan."""
    mouvements = charger_mouvements()
    pieces = charger_pieces(mouvements)
    bilan = []
    for d in detecter(mouvements, pieces):
        if d["mode"] != "sure":
            continue
        m, p = d["mouvement"], d["piece"]
        try:
            je = corriger(m, p, insert=insert)
            bilan.append({"mouvement": m["cle"], "piece": p["name"], "de": p["banque"], "vers": m["banque"],
                          "montant": _m(m["debit"]), "je": je.name if insert else "(essai)"})
        except Exception:
            frappe.log_error(title=f"Correction de banque : {p['name']}", message=frappe.get_traceback())
            bilan.append({"mouvement": m["cle"], "piece": p["name"], "statut": "erreur"})
    return bilan


def basculer_manuel(cle: str, piece: str, par: str) -> dict:
    """Le bouton « 🔁 Basculer » d'une proposition : la même écriture, après avoir revérifié que la pièce est
    bien une sortie de l'AUTRE banque, du même montant, pas encore corrigée."""
    mouvements = charger_mouvements()
    m = next((x for x in mouvements if x["cle"] == cle), None)
    if not m:
        frappe.throw("Mouvement introuvable parmi les débits de Zitouna et de la BIAT.")
    p = next((x for x in charger_pieces(mouvements) if x["name"] == piece), None)
    if not p:
        frappe.throw(f"{piece} n'est pas une sortie récente de Zitouna ou de la BIAT.")
    if p["banque"] == m["banque"]:
        frappe.throw(f"{piece} est déjà sur {m['banque']} : rien à basculer.")
    if p.get("corrigee"):
        frappe.throw(f"{piece} a déjà son écriture de correction.")
    if abs(p["montant"] - _m(m["debit"])) > TOLERANCE:
        frappe.throw(f"Montants différents : {p['montant']:.3f} sur {piece}, {_m(m['debit']):.3f} au relevé.")
    je = corriger(m, p, par=par)
    return {"je": je.name, "piece": piece, "de": p["banque"], "vers": m["banque"], "montant": _m(m["debit"])}
