"""Virement de Sté EGES-PLUS du 10/12/2026 impute a tort a FM WATER PLUS par le robot : defait, puis refait.

« VIR TN AUTRE BQ STE E G E S-PLUS », reference FT26344PF5YF, 471,600 : le client reglait son colis
Aramex 51330109106 du 11/03/2026, jamais remis par Aramex (ACC-PAY-2026-01141, toujours sur
« Livraison Aramex - A&S »). Le robot ne voyait pas cette dette (n° de suivi = « attend Aramex ») ;
EGES-PLUS n'avait donc aucune dette a ses yeux, et le libelle est alle au debiteur le plus ressemblant,
FM WATER PLUS (mot commun « PLUS ») : ENC-10-12-2026-00002, 167,500 (SAL-ORD-2026-04827) + 304,100 sur
608,200 (SAL-ORD-2026-04886), avec annulation et recreation de sa facture mensuelle.

Correction demandee par le proprietaire le 11/12/2026 :
  1. « ↩ Défaire » (`defaire_rattachement`) : paiement bancaire annule, dettes de FM WATER PLUS
     retablies (167,500 et 608,200 entiers, le reste de 304,100 annule), echeanciers remis,
     encaissement annule ;
  2. le virement repasse par le chemin du robot, qui voit desormais l'ancienne dette Aramex
     (cf. pending.get_pending_dettes_aramex) : encaissement de 471,600 sur ACC-PAY-2026-01141.

Prudent : chaque etape verifie l'etat qu'elle attend et ne fait rien sinon (deja corrige a la main,
dette Aramex encaissee entre-temps...). Une erreur se journalise sans bloquer la migration ; si
l'etape 2 echoue, le robot la refait seul a son prochain passage (le virement n'est plus porte).
"""
from __future__ import annotations

import frappe
from frappe.utils import flt

REFERENCE = "FT26344PF5YF"
MONTANT = 471.6
ENCAISSEMENT_FAUX = "ENC-10-12-2026-00002"
CLIENT_FAUX = "FM WATER PLUS"
CLIENT = "Sté EGES-PLUS"
DETTE = "ACC-PAY-2026-01141"
MOTIF = ("Virement de Sté EGES-PLUS (ancienne dette Aramex ACC-PAY-2026-01141) imputé à tort à "
         "FM WATER PLUS ; correction demandée le 11/12/2026.")
TITRE = "Correction virement EGES-PLUS 10/12/2026"


def execute():
    # Pendant `bench migrate`, Frappe n'execute AUCUN script serveur. Or le traitement d'un encaissement
    # (« Traitement des encaissement ») et ce qu'il declenche sur les commandes et les paiements en sont :
    # sans eux, la soumission ne deplacerait rien. On les remet le temps de la correction.
    en_migration = frappe.flags.in_migrate
    frappe.flags.in_migrate = False
    try:
        print("Correction virement EGES-PLUS :", corriger())
    except Exception:
        frappe.db.rollback()
        frappe.log_error(title=TITRE, message=frappe.get_traceback())
        print("Correction virement EGES-PLUS : erreur, voir le journal d'erreurs (« %s »)" % TITRE)
    finally:
        frappe.flags.in_migrate = en_migration


def mouvement() -> str | None:
    """Cle du credit FT26344PF5YF de 471,600 au registre bancaire."""
    from bank_retenue_sync.bank import registry

    for r in frappe.get_all(registry.DOCTYPE, filters={"reference": REFERENCE, "sens": "Credit"},
                            fields=["name", "credit"]):
        if abs(flt(r.credit, 3) - MONTANT) < 0.0005:
            return r.name
    return None


def corriger() -> dict:
    cle = mouvement()
    if not cle:
        return {"etat": "virement %s introuvable au registre : rien fait" % REFERENCE}
    return {"defait": defaire(cle), "refait": refaire(cle)}


def defaire(cle: str):
    """Etape 1 : seulement si le virement est encore porte par l'encaissement du robot, sur FM WATER PLUS."""
    from bank_retenue_sync.api import mouvements as M

    m = frappe.db.get_value(M.DOCTYPE, cle, ["document_type", "document_name"], as_dict=True)
    if (m.document_type, m.document_name) != ("Encaissement Paiement", ENCAISSEMENT_FAUX):
        return "rien à défaire (virement porté par %s)" % (m.document_name or "aucun document")
    if frappe.db.get_value("Encaissement Paiement", ENCAISSEMENT_FAUX, "docstatus") != 1:
        return "rien à défaire (%s n'est pas validé)" % ENCAISSEMENT_FAUX
    clients = frappe.get_all("Liste des Dettes client",
                             filters={"parent": ENCAISSEMENT_FAUX, "parenttype": "Encaissement Paiement",
                                      "n_chèque": REFERENCE}, pluck="client")
    if clients != [CLIENT_FAUX]:
        return "laissé tel quel : %s porte ce virement pour %s" % (ENCAISSEMENT_FAUX, clients)
    r = M.defaire_rattachement(cle, MOTIF)
    return {"trace": r.get("trace"), "statut": r.get("statut")}


def refaire(cle: str):
    """Etape 2 : le chemin du robot (`matching.match_virements`) sur ce seul virement."""
    from bank_retenue_sync.api import mouvements as M
    from bank_retenue_sync.bank import classify as C
    from bank_retenue_sync.encaissement import builder, matching, pending

    doc = frappe.get_doc(M.DOCTYPE, cle)
    if REFERENCE in pending.consumed_bank_keys()["virement"]:
        return "rien à refaire : le virement est déjà porté par un encaissement"
    if REFERENCE in pending.bank_refs_already_booked([REFERENCE]):
        return "laissé tel quel : un paiement validé cite déjà %s" % REFERENCE
    exclude = pending.already_encaissed_refs()
    dettes = pending.get_pending_dettes(exclude) + pending.get_pending_dettes_aramex(exclude)
    if DETTE not in {d["name"] for d in dettes}:
        return "laissé tel quel : la dette %s n'est plus en attente" % DETTE
    credit = {"date": doc.date, "date_valeur": doc.date_valeur or doc.date, "operation": doc.operation,
              "reference": REFERENCE, "debit": 0.0, "credit": flt(doc.credit, 3)}
    lots, diag = matching.match_virements([credit], dettes, consumed=set(), booked=set(),
                                          aliases={}, ai_resolver=None)
    if len(lots) != 1 or lots[0]["client"] != CLIENT \
            or [l["ref_paiement"] for l in lots[0]["lignes"]] != [DETTE]:
        return {"etat": "laissé au robot : appariement inattendu",
                "lots": [(l["client"], [x["ref_paiement"] for x in l["lignes"]]) for l in lots],
                "diagnostics": [d.get("reason") for d in diag]}
    enc = builder.build_encaissement(virement_lots=lots, insert=True)
    enc.add_comment("Info", "🔗 " + MOTIF + " Virement « %s » (%s) du %s, %s → dette %s de %s." % (
        doc.operation, REFERENCE, frappe.utils.formatdate(doc.date), flt(doc.credit, 3), DETTE, CLIENT))
    enc.flags.ignore_permissions = True
    enc.submit()
    frappe.db.commit()
    C.run(persist=True)
    statut = frappe.db.get_value(M.DOCTYPE, cle, ["statut", "document_name"], as_dict=True)
    return {"encaissement": enc.name, "statut": statut.statut, "porte_par": statut.document_name}
