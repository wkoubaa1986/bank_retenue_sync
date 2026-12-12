"""La retenue de TVA qu'un certificat reçu porte EN PLUS de la retenue d'impot.

Un organisme public (RNTA, 21/05/2026, certificat n° 55/05/26) retient 1 % du TTC — l'avance
d'impot — ET 25 % de la TVA. Les deux sont sur le meme certificat TEJ, mais l'export du portail
n'en rend qu'une : `totalMontantRS`, la retenue d'impot. La retenue de TVA n'existe que dans le
PDF. Le 25/05/2026, les 227,617 DT retenus par la RNTA ont donc fini en « Dette a comprendre ».

Ce module LIT cette retenue dans le PDF du certificat et l'ecrit sur sa fiche. Il ne passe
aucune ecriture.

⚠️ ON NE LIT PAS LA COLONNE « TVA retenue a la source ». Le portail l'imprime sans separateur
decimal (« 223529 » pour 223,529) : la lire, c'est deviner ou tombe la virgule. La ligne
« Total » donne le TTC, la retenue d'impot et le montant servi avec leurs trois decimales ; la
retenue de TVA est ce qui manque entre les trois. Et elle n'est ecrite que si le TTC et la
retenue relus sont ceux que l'export a rendus : un PDF d'un autre certificat ne passe pas.
"""
import re

import frappe
from frappe.utils import flt

DOCTYPE = "Retenue Certificate"
TOLERANCE = 0.011                # un millime d'arrondi par ligne du certificat, au plus
_ESPACES = re.compile("[    ]")
_NOMBRE = r"((?:\d{1,3} )*\d{1,3}\.\d{3})"
_TOTAL = re.compile(r"Total\s+" + _NOMBRE + r"\s+" + _NOMBRE + r"\s+" + _NOMBRE)


def _nombre(texte: str) -> float:
    return flt(texte.replace(" ", ""), 3)


def lire_total(texte) -> dict:
    """La ligne « Total » d'un certificat. -> {brut, retenue, servi, retenue_tva} ou None. PURE.

    None = illisible (scan sans texte, total imprime sans decimales) : on ne sait pas, donc on
    n'ecrit rien — ce n'est pas « zero ».
    """
    if not texte:
        return None
    trouves = _TOTAL.findall(_ESPACES.sub(" ", str(texte)))
    if len(trouves) != 1:
        return None                      # aucun total, ou plusieurs : rien de sur
    brut, retenue, servi = (_nombre(x) for x in trouves[0])
    tva = round(brut - retenue - servi, 3)
    return {"brut": brut, "retenue": retenue, "servi": servi,
            "retenue_tva": 0.0 if abs(tva) <= 0.005 else tva}


def controler(cert: dict, lu: dict) -> str:
    """Pourquoi ce total ne peut pas etre celui de ce certificat, ou "". PURE."""
    if not lu:
        return "total illisible dans le PDF"
    if abs(lu["brut"] - flt(cert.get("total_brut"), 3)) > TOLERANCE:
        return "le TTC du PDF (%s) n'est pas celui du certificat (%s)" % (
            lu["brut"], flt(cert.get("total_brut"), 3))
    if abs(lu["retenue"] - flt(cert.get("montant_retenue"), 3)) > TOLERANCE:
        return "la retenue du PDF (%s) n'est pas celle du certificat (%s)" % (
            lu["retenue"], flt(cert.get("montant_retenue"), 3))
    if lu["retenue_tva"] < 0:
        return "le montant servi dépasse le TTC moins la retenue"
    if lu["retenue_tva"] > flt(cert.get("total_tva"), 3) + TOLERANCE:
        return "la retenue de TVA lue (%s) dépasse la TVA du certificat (%s)" % (
            lu["retenue_tva"], flt(cert.get("total_tva"), 3))
    return ""


def relever(certificat: str, texte_pdf=None) -> dict:
    """Lit la retenue de TVA du PDF d'UN certificat et l'ecrit sur sa fiche. -> {statut, ...}.

    Ne leve jamais : appele a la suite du rangement du PDF, il ne doit pas le faire echouer.
    """
    try:
        cert = frappe.db.get_value(
            DOCTYPE, certificat,
            ["name", "pdf_file", "total_brut", "total_tva", "montant_retenue"], as_dict=1)
        if not cert:
            return {"statut": "certificat inconnu", "certificat": certificat}
        if not cert.pdf_file:
            return {"statut": "sans pdf", "certificat": cert.name}
        if texte_pdf is None:
            from bank_retenue_sync.tej.pdf import texte_pdf
        lu = lire_total(texte_pdf(cert.pdf_file))
        raison = controler(cert, lu)
        if raison:
            return {"statut": "non lu", "certificat": cert.name, "raison": raison}
        frappe.db.set_value(DOCTYPE, cert.name, {
            "retenue_tva": lu["retenue_tva"], "montant_servi": lu["servi"], "pdf_lu": 1},
            update_modified=False)
        return {"statut": "lu", "certificat": cert.name, **lu}
    except Exception:
        frappe.log_error(title="Retenue de TVA du certificat %s" % certificat,
                         message=frappe.get_traceback())
        return {"statut": "erreur", "certificat": certificat}


def relever_tous(limite: int = None) -> dict:
    """Releve les certificats qui ont un PDF et n'ont pas encore ete lus. -> bilan."""
    noms = frappe.get_all(DOCTYPE, filters={"pdf_file": ["is", "set"], "pdf_lu": 0},
                          pluck="name", order_by="date_paiement", limit_page_length=limite or 0)
    bilan = {"vus": len(noms), "lus": 0, "avec_tva": [], "non_lus": []}
    for nom in noms:
        res = relever(nom)
        if res["statut"] == "lu":
            bilan["lus"] += 1
            if res["retenue_tva"] > 0:
                bilan["avec_tva"].append({"certificat": nom, "retenue_tva": res["retenue_tva"]})
        else:
            bilan["non_lus"].append({"certificat": nom, "raison": res.get("raison") or res["statut"]})
    frappe.db.commit()
    return bilan
