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


# ------------------------------------------------------------------ l'ecriture
#
# Decision du proprietaire (12/12/2026) : « ajoute une ecriture de journal qui diminue de la
# facture et part a la TVA 19 % avec mention TVA retenue, une pastille sur la facture, et tu
# enleves sa valeur de la dette ». La TVA retenue par un organisme public a deja ete versee a
# l'Etat pour notre compte : elle diminue la TVA collectee, et le client ne la doit plus.

MENTION = "TVA retenue à la source"
PASTILLE = "TVA retenue — entreprise publique"
COMPTE_TVA_DEFAUT = "TVA 19% - A&S"
#: Ecart admis entre la retenue du certificat et ce que la facture peut encore recevoir : les
#: millimes d'un timbre ou d'une retenue saisie arrondie (RNTA : 227,617 retenus, 227,608 de reste).
TOLERANCE_ECRITURE = 0.05
ETATS_EXPLOITABLES = ("Recue", "Rectifie")


def comptes_tva_de(taxes: list) -> list:
    """Les comptes de TVA d'une facture et leur montant. -> [(compte, montant)]. PURE.

    Le timbre fiscal est une ligne « Actual » : il n'est pas de la TVA, on ne retient rien dessus.
    """
    comptes = {}
    for t in taxes or []:
        if (t.get("charge_type") or "") == "Actual" or flt(t.get("tax_amount"), 3) <= 0:
            continue
        comptes[t["account_head"]] = round(comptes.get(t["account_head"], 0.0) + flt(t["tax_amount"], 3), 3)
    return list(comptes.items())


def repartir_sur_comptes(montant: float, comptes: list) -> list:
    """Partage la retenue entre les comptes de TVA de la facture, au prorata. -> [(compte, part)].
    PURE. Le dernier compte prend le reste : la somme est exactement `montant`."""
    montant = round(flt(montant, 3), 3)
    comptes = [(c, flt(m, 3)) for c, m in (comptes or []) if flt(m, 3) > 0]
    if not comptes:
        return [(COMPTE_TVA_DEFAUT, montant)]
    comptes.sort(key=lambda cm: cm[1])
    total = sum(m for _c, m in comptes)
    parts, reste = [], montant
    for compte, m in comptes[:-1]:
        part = round(montant * m / total, 3)
        parts.append((compte, part))
        reste = round(reste - part, 3)
    parts.append((comptes[-1][0], reste))
    return [(c, p) for c, p in parts if p > 0]


def plan_passage(cert: dict, facture: dict, dettes: list) -> dict:
    """Ce qu'il faut faire pour passer la TVA retenue d'un certificat. PURE.
    -> {ok, raison, montant, a_reprendre: [{dette_pe, montant}], ecart}.

    `dettes` : les ecritures « Dette non payee » imputees a CETTE facture ({dette_pe, reste}).
    On ne reprend jamais de l'argent compte : si la facture est soldee par un virement ou des
    especes, la retenue de TVA n'a pas de place et un humain doit regarder.
    """
    non = lambda raison: {"ok": False, "raison": raison}       # noqa: E731
    if cert.get("ecriture_tva"):
        return non("déjà passée (%s)" % cert["ecriture_tva"])
    if cert.get("hors_perimetre") or cert.get("anomalie"):
        return non("certificat écarté")
    if (cert.get("etat_depot") or "") not in ETATS_EXPLOITABLES:
        return non("état non exploitable (%s)" % cert.get("etat_depot"))
    montant = round(flt(cert.get("retenue_tva"), 3), 3)
    if not cert.get("pdf_lu") or montant <= 0:
        return non("aucune TVA retenue lue")
    if not cert.get("sales_invoice"):
        return non("facture non identifiée")
    if not facture or facture.get("docstatus") != 1:
        return non("facture introuvable ou non validée")
    if facture.get("customer") != cert.get("customer"):
        return non("la facture appartient à %s" % facture.get("customer"))
    if montant > flt(facture.get("tva"), 3) + TOLERANCE_ECRITURE:
        return non("la TVA retenue (%s) dépasse la TVA de la facture (%s)" % (montant, flt(facture.get("tva"), 3)))

    reste = round(flt(facture.get("outstanding_amount"), 3), 3)
    manque, a_reprendre = round(montant - reste, 3), []
    if manque > TOLERANCE_ECRITURE:
        for d in dettes or []:
            if manque <= 0.001:
                break
            part = round(min(manque, flt(d.get("reste"), 3)), 3)
            if part <= 0.001:
                continue
            a_reprendre.append({"dette_pe": d["dette_pe"], "montant": part})
            manque = round(manque - part, 3)
        if manque > TOLERANCE_ECRITURE:
            return non("la facture est soldée par de l'argent compté : il manque %s DT de place "
                       "pour la TVA retenue" % manque)
    disponible = round(reste + sum(a["montant"] for a in a_reprendre), 3)
    ecriture = round(min(montant, disponible), 3)
    return {"ok": True, "raison": "", "montant": ecriture, "a_reprendre": a_reprendre,
            "ecart": round(montant - ecriture, 3)}


def _dettes_de_la_facture(customer: str, facture: str) -> list:
    from bank_retenue_sync.tej import paiements

    return [d for d in paiements.dettes_non_payees(customer)
            if d["doctype"] == "Sales Invoice" and d["name"] == facture]


def _ecriture_existante(reference: str):
    return frappe.db.get_value("Journal Entry", {"cheque_no": "TVA %s" % reference,
                                                 "docstatus": ["<", 2]}, "name")


CHAMPS_PASSAGE = ["name", "reference", "numero_chez_declarant", "declarant", "declarant_matricule",
                  "date_paiement", "customer", "sales_invoice", "etat_depot", "anomalie",
                  "hors_perimetre", "retenue_tva", "pdf_lu", "ecriture_tva"]


def passer(certificat: str, insert: bool = True) -> dict:
    """Passe l'ecriture de la TVA retenue d'UN certificat, et diminue la dette d'autant.

    Debit des comptes de TVA de la facture, credit du client sur la facture, mention « TVA
    retenue ». `insert=False` : le plan seulement. Tout ou rien : la dette n'est pas reprise si
    l'ecriture ne se valide pas.
    """
    from frappe.utils import getdate

    from bank_retenue_sync.tej import paiements

    cert = frappe.db.get_value(DOCTYPE, certificat, CHAMPS_PASSAGE, as_dict=1)
    if not cert:
        return {"statut": "certificat inconnu", "certificat": certificat}
    facture, taxes = None, []
    if cert.sales_invoice and frappe.db.exists("Sales Invoice", cert.sales_invoice):
        doc = frappe.get_doc("Sales Invoice", cert.sales_invoice)
        taxes = [t.as_dict() for t in doc.taxes]
        facture = {"name": doc.name, "docstatus": doc.docstatus, "customer": doc.customer,
                   "outstanding_amount": doc.outstanding_amount, "debit_to": doc.debit_to,
                   "company": doc.company, "tva": sum(m for _c, m in comptes_tva_de(taxes))}
    deja = _ecriture_existante(cert.reference)
    if deja and not cert.ecriture_tva:
        frappe.db.set_value(DOCTYPE, cert.name, "ecriture_tva", deja, update_modified=False)
        cert.ecriture_tva = deja
    plan = plan_passage(cert, facture, _dettes_de_la_facture(cert.customer, cert.sales_invoice)
                        if facture else [])
    if not plan["ok"]:
        if insert and not cert.ecriture_tva and flt(cert.retenue_tva, 3) > 0:
            frappe.db.set_value(DOCTYPE, cert.name, "ecriture_tva_note", plan["raison"][:400],
                                update_modified=False)
        return {"statut": "non passée", "certificat": cert.name, "raison": plan["raison"]}
    repartition = repartir_sur_comptes(plan["montant"], comptes_tva_de(taxes))
    if not insert:
        return {"statut": "à passer", "certificat": cert.name, **plan, "comptes": repartition}
    if not paiements._auto_submit():
        return {"statut": "non passée", "certificat": cert.name,
                "raison": "réglage : les écritures de retenue ne se valident pas seules"}

    frappe.db.savepoint("tva_retenue")
    try:
        supprimer = paiements.suppression_permise(True, paiements._supprimer_annule())
        reprises = [paiements._reduire_dette(
            {"dette_pe": a["dette_pe"], "name": facture["name"], "montant": a["montant"]},
            True, supprimer) for a in plan["a_reprendre"]]
        je = frappe.new_doc("Journal Entry")
        je.update({
            "voucher_type": "Journal Entry", "company": facture["company"],
            "posting_date": getdate(cert.date_paiement),
            # La reference porte le certificat : c'est elle qui interdit une seconde ecriture.
            "cheque_no": "TVA %s" % cert.reference, "cheque_date": getdate(cert.date_paiement),
            "user_remark": (
                "%s — entreprise publique\nCertificat TEJ n° %s (%s) du %s\nDéclarant %s (%s)\n"
                "Facture %s : TVA retenue %s DT%s"
                % (MENTION, cert.numero_chez_declarant or "?", cert.reference, cert.date_paiement,
                   cert.declarant, cert.declarant_matricule, facture["name"], flt(cert.retenue_tva, 3),
                   (" ; écriture de %s DT, le reste dû de la facture" % plan["montant"])
                   if plan["ecart"] else "")),
        })
        centres = {t["account_head"]: t.get("cost_center") for t in taxes}
        for compte, part in repartition:
            je.append("accounts", {"account": compte, "debit_in_account_currency": part,
                                   "cost_center": centres.get(compte),
                                   "user_remark": MENTION})
        je.append("accounts", {"account": facture["debit_to"], "party_type": "Customer",
                               "party": cert.customer, "credit_in_account_currency": plan["montant"],
                               "reference_type": "Sales Invoice", "reference_name": facture["name"],
                               "user_remark": MENTION})
        je.insert(ignore_permissions=True)
        je.submit()
        frappe.db.set_value(DOCTYPE, cert.name, {"ecriture_tva": je.name, "ecriture_tva_note": ""},
                            update_modified=False)
        return {"statut": "passée", "certificat": cert.name, "ecriture": je.name,
                "montant": plan["montant"], "ecart": plan["ecart"], "comptes": repartition,
                "dettes_reprises": reprises}
    except Exception as e:
        frappe.db.rollback(save_point="tva_retenue")
        frappe.log_error(title="Écriture de la TVA retenue %s" % cert.name,
                         message=frappe.get_traceback())
        return {"statut": "erreur", "certificat": cert.name, "raison": str(e)[:200]}


def passer_en_attente(insert: bool = True, limite: int = None) -> dict:
    """Tous les certificats qui portent une TVA retenue sans ecriture. -> bilan. Ne leve jamais."""
    bilan = {"vus": 0, "passees": [], "non_passees": []}
    try:
        noms = frappe.get_all(DOCTYPE, filters={"retenue_tva": [">", 0], "pdf_lu": 1,
                                                "ecriture_tva": ["is", "not set"]},
                              pluck="name", order_by="date_paiement", limit_page_length=limite or 0)
        bilan["vus"] = len(noms)
        for nom in noms:
            res = passer(nom, insert=insert)
            (bilan["passees"] if res["statut"] in ("passée", "à passer") else bilan["non_passees"]).append(
                {k: res.get(k) for k in ("certificat", "statut", "ecriture", "montant", "raison") if res.get(k)})
    except Exception:
        frappe.log_error(title="TVA retenue : passage en attente", message=frappe.get_traceback())
    return bilan


@frappe.whitelist()
def de_la_facture(sales_invoice: str) -> list:
    """Les TVA retenues que portent les certificats de cette facture — la pastille de la fiche."""
    frappe.has_permission("Sales Invoice", "read", sales_invoice, throw=True)
    return [{"certificat": c.name, "numero": c.numero_chez_declarant, "declarant": c.declarant,
             "retenue_tva": flt(c.retenue_tva, 3), "ecriture": c.ecriture_tva, "date": str(c.date_paiement),
             "note": c.ecriture_tva_note, "libelle": PASTILLE}
            for c in frappe.get_all(DOCTYPE, filters={"sales_invoice": sales_invoice, "retenue_tva": [">", 0]},
                                    fields=["name", "numero_chez_declarant", "declarant", "retenue_tva",
                                            "ecriture_tva", "ecriture_tva_note", "date_paiement"])]
