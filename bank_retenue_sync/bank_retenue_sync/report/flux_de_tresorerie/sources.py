"""Lecture du grand livre bancaire et de la carte « Espèce à verser »."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

import frappe
from frappe.utils import getdate

from bank_retenue_sync.bank import biat
from bank_retenue_sync.encaissement.pending import BANK_ACCOUNT, COMPANY
from bank_retenue_sync.expenses.contrats import contrat_par_reference

ZITOUNA = "Zitouna"
BIAT = "BIAT"
CAISSE = "Espèces à verser"
COMPTES = (ZITOUNA, BIAT, CAISSE)
SALAIRES = "Salaires"
COMPTE_LOYER = "Loyer du Bureau - A&S"
VEHICULES = "Remboursements véhicules"
PRETS = "Remboursements de prêts"
POSTES = (SALAIRES, VEHICULES, PRETS)
TRANSFERT = "Transfert interne"
HORS_CARTE = "Versement exclu de la carte"
VERSEMENT_HORS_CARTE = "Versement hors carte"
RETRAIT_HORS_CARTE = "Retrait hors carte"
BANQUE_SEULE = (HORS_CARTE, VERSEMENT_HORS_CARTE, RETRAIT_HORS_CARTE)
TRANSFERTS = (TRANSFERT, *BANQUE_SEULE)
AUTRES = "Autres sorties"
JOURNAL = "Journal Entry"


def millimes(montant):
    return int(round(Decimal(str(montant or 0)) * 1000))


@dataclass
class Flux:
    jour: date
    compte: str
    montant: int  # Millimes signés
    type_piece: str
    piece: str
    poste: str
    libelle: str
    beneficiaire: str = ""
    capital: int = 0
    interets: int = 0
    loyer: bool | None = False  # None si la pièce ne permet pas d’isoler le loyer.


def _lire_caisse(fin):
    # Le même script que la carte calcule les allocations sur factures et les dépenses.
    # Il utilise les paramètres et la réponse de la requête HTTP courante.
    from customization_app.api import get_caisse_config, get_caisse_dashboard

    config = get_caisse_config()
    debut = getdate(config.get("date_debut") or frappe.utils.get_first_day(frappe.utils.today()))
    if fin < debut:
        frappe.throw("La période précède le début configuré de la carte Espèce à verser.")
    formulaire, reponse = frappe.local.form_dict, frappe.local.response
    try:
        frappe.local.form_dict = frappe._dict()
        frappe.local.response = frappe._dict(docs=[])
        donnees = get_caisse_dashboard(str(debut), str(fin))
    finally:
        frappe.local.form_dict, frappe.local.response = formulaire, reponse
    return config, donnees, debut


def flux_caisse(config, donnees):
    exclus = {r["versement_ref"] for r in config.get("excluded_versements", [])}
    lignes = []
    for r in donnees["entrees_detail"]:
        lignes.append(Flux(getdate(r["date"]), CAISSE, millimes(r["montant"]), "Sales Invoice",
                           r["erp_name"], "Ventes en espèces", r["client"]))
    for r in donnees["sorties_achat"]:
        lignes.append(Flux(getdate(r["date"]), CAISSE, -millimes(r["montant"]), "Purchase Invoice",
                           r["invoice_number"], "Achats en espèces", r["supplier"]))
    for rubrique, poste in (("sorties_dep", AUTRES), ("versements", "Versement")):
        for r in donnees[rubrique]:
            piece = r.get("journal_entry_number") or r.get("ref")
            if rubrique == "versements" and piece in exclus:
                continue
            lignes.append(Flux(getdate(r["date"]), CAISSE, -millimes(r["montant"]), JOURNAL,
                               piece, poste, r.get("description") or ""))
    return lignes, exclus


def _banques(debut, fin, soldes):
    banques = {BANK_ACCOUNT: ZITOUNA, biat.compte(): BIAT}
    params = {"societe": COMPANY, "comptes": tuple(banques), "debut": debut, "fin": fin}
    for compte, montant in frappe.db.sql("""
        SELECT account, SUM(debit - credit) FROM `tabGL Entry`
        WHERE company=%(societe)s AND account IN %(comptes)s AND is_cancelled=0
          AND posting_date < %(debut)s GROUP BY account
    """, params):
        soldes[banques[compte]] = millimes(montant)

    # Une pièce peut comprendre plusieurs lignes du même sens, par exemple capital et intérêts.
    rows = frappe.db.sql("""
        SELECT g.posting_date, g.account, g.voucher_type, g.voucher_no,
               SUM(g.debit) AS debit, SUM(g.credit) AS credit,
               MAX(COALESCE(NULLIF(p.party_name, ''), p.reference_no, g.against)) AS libelle
        FROM `tabGL Entry` g
        LEFT JOIN `tabPayment Entry` p ON g.voucher_type='Payment Entry' AND p.name=g.voucher_no
        WHERE g.company=%(societe)s AND g.account IN %(comptes)s AND g.is_cancelled=0
          AND g.posting_date BETWEEN %(debut)s AND %(fin)s
        GROUP BY g.posting_date, g.account, g.voucher_type, g.voucher_no
    """, params, as_dict=True)
    for r in rows:
        for montant in (millimes(r.debit), -millimes(r.credit)):
            if not montant:
                continue
            poste = "Entrées bancaires" if montant > 0 else AUTRES
            yield Flux(r.posting_date, banques[r.account], montant, r.voucher_type, r.voucher_no,
                       poste, r.libelle or "")


def _classer(ligne, debits, contrats, reference, remarque):
    """Les échéances se mesurent sur la sortie nette de trésorerie, TVA comprise."""
    texte = reference or remarque.split("\n", 1)[0].strip()
    ligne.libelle = texte or ligne.libelle
    if ligne.montant >= 0 or ligne.poste != AUTRES:
        return
    # Un loyer de leasing ou une taxe sur le loyer ne sont pas le loyer du local.
    # Garder le poste historique. La simulation seule exploite cette ventilation.
    if debits.get(COMPTE_LOYER):
        ligne.loyer = True if debits == {COMPTE_LOYER: -ligne.montant} else None
    if debits.get("Salaire - A&S") or debits.get("Paie à Payer - A&S"):
        ligne.poste = SALAIRES
        nom = re.sub(r"^salaire\s+", "", texte, flags=re.I)
        ligne.beneficiaire = re.sub(r"\s+\d{1,2}[-/]\d{4}\s*$", "", nom) or "Salarié à préciser"
        return
    capital = sum(debits.get(c, 0) for c in ("Prêts garantis - A&S", "Prêts non garantis - A&S"))
    if capital:
        ligne.poste = PRETS
        ligne.capital = capital
        ligne.interets = debits.get("Frais bancaire Emprunt - A&S", 0)
        ligne.beneficiaire = re.sub(r"^remboursement\s+\d+/\d+\s*", "", texte, flags=re.I) or "Prêt à préciser"
        return
    if debits.get("Amortissement Cumulé - A&S") and re.search(r"\b(avance|acompte)\b", texte + " " + remarque, re.I):
        ligne.poste = "Avances de financement"
        return
    if not debits.get("Charges remboursement véhicules - A&S"):
        return
    # Le compte de charges accueille aussi les réparations. Les premières mensualités
    # de 2026 portent uniquement la référence bancaire du contrat dans user_remark.
    identifiant = remarque.split("\n", 1)[0].strip()
    contrat = contrat_par_reference(identifiant, contrats) if identifiant else None
    if contrat or re.search(r"\bleasing\b", texte, re.I):
        ligne.poste = VEHICULES
        ligne.beneficiaire = contrat["libelle"] if contrat else texte
        ligne.libelle = reference or ligne.beneficiaire


def _identifier(lignes):
    pieces = {l.piece for l in lignes if l.type_piece == JOURNAL}
    if not pieces:
        return
    contrats = frappe.get_all("BRS Contrat Financement", filters={"type": "Leasing"},
                               fields=["reference_bancaire", "libelle"])
    references = {r.name: r for r in frappe.get_all(
        JOURNAL, filters={"name": ["in", list(pieces)], "docstatus": 1},
        fields=["name", "cheque_no", "user_remark"])}
    debits = defaultdict(dict)
    for piece, compte, somme in frappe.db.sql("""
        SELECT parent, account, SUM(debit) FROM `tabJournal Entry Account`
        WHERE parent IN %s AND debit > 0 GROUP BY parent, account
    """, (tuple(pieces),)):
        debits[piece][compte] = millimes(somme)
    for ligne in lignes:
        ref = references.get(ligne.piece) if ligne.type_piece == JOURNAL else None
        if ref:
            _classer(ligne, debits[ligne.piece], contrats, (ref.cheque_no or "").strip(),
                     (ref.user_remark or "").strip())


def _contreparties_especes(debut, fin):
    """Le grand livre sert uniquement à repérer le sens et le montant d'un transfert."""
    from customization_app.argent_liquide import COMPTE_ESPECES, COMPTE_SABAH

    rows = frappe.db.sql("""
        SELECT c.posting_date, c.voucher_type, c.voucher_no, SUM(c.debit - c.credit)
        FROM `tabGL Entry` c
        WHERE c.company=%(societe)s AND c.account IN %(caisses)s AND c.is_cancelled=0
          AND c.posting_date BETWEEN %(debut)s AND %(fin)s
          AND c.voucher_type IN ('Journal Entry', 'Payment Entry')
          AND EXISTS (
              SELECT 1 FROM `tabGL Entry` b
              WHERE b.voucher_no=c.voucher_no AND b.voucher_type=c.voucher_type
                AND b.company=c.company AND b.posting_date=c.posting_date
                AND b.account IN %(banques)s AND b.is_cancelled=0
          )
        GROUP BY c.posting_date, c.voucher_type, c.voucher_no
    """, {"societe": COMPANY, "debut": debut, "fin": fin,
          "caisses": (COMPTE_ESPECES, COMPTE_SABAH), "banques": (BANK_ACCOUNT, biat.compte())})
    return {(jour, type_piece, piece): millimes(net) for jour, type_piece, piece, net in rows}


def _rapprocher(ligne, autre, montant):
    """Détacher les deux parts opposées. Les frais éventuels restent sur la pièce."""
    ligne.montant -= montant
    autre.montant += montant
    yield replace(ligne, montant=montant, poste=TRANSFERT, beneficiaire=autre.compte)
    yield replace(autre, montant=-montant, poste=TRANSFERT, beneficiaire=ligne.compte)


def transferts(lignes, especes_par_piece=None, exclus=()):
    """Rapprocher sur une même pièce, dans la limite du mouvement net de chaque compte."""
    par_piece = defaultdict(list)
    for ligne in lignes:
        par_piece[(ligne.jour, ligne.type_piece, ligne.piece)].append(replace(ligne))
    for cle, groupe in par_piece.items():
        banques = [l for l in groupe if l.compte != CAISSE]
        if not banques:
            yield from groupe
            continue
        nets = defaultdict(int)
        for banque in banques:
            nets[banque.compte] += banque.montant

        carte = [l for l in groupe if l.compte == CAISSE and l.poste == "Versement"]
        especes = (especes_par_piece or {}).get(cle, sum(l.montant for l in carte))
        for banque in banques:
            net = nets[banque.compte]
            if net * especes >= 0 or net * banque.montant <= 0:
                continue
            # Les deux valeurs sont du même signe, celui du mouvement en banque.
            part = min(net, -especes, key=abs)
            nets[banque.compte] -= part
            especes += part
            for ligne in carte:
                if ligne.montant * part < 0:
                    montant = min(part, -ligne.montant, key=abs)
                    yield from _rapprocher(banque, ligne, montant)
                    part -= montant
            # Aucune contre-écriture fictive dans la carte, même lors d'un retrait.
            if part:
                poste = RETRAIT_HORS_CARTE if part < 0 else VERSEMENT_HORS_CARTE
                if part > 0 and banque.type_piece == JOURNAL and banque.piece in exclus:
                    poste = HORS_CARTE
                yield replace(banque, montant=part, poste=poste, beneficiaire=CAISSE)
                banque.montant -= part

        # Le reliquat peut être un virement entre les deux banques.
        for sortie in banques:
            if sortie.montant >= 0 or nets[sortie.compte] >= 0:
                continue
            for entree in banques:
                if entree.montant <= 0 or nets[entree.compte] <= 0:
                    continue
                montant = min(nets[entree.compte], -nets[sortie.compte])
                if montant:
                    yield from _rapprocher(entree, sortie, montant)
                    nets[entree.compte] -= montant
                    nets[sortie.compte] += montant
        yield from (l for l in groupe if l.montant)


def mouvements(debut, fin):
    config, donnees, depart = _lire_caisse(fin)
    if debut < depart:
        frappe.throw("La carte Espèce à verser commence le " + frappe.utils.formatdate(depart))
    caisse, exclus = flux_caisse(config, donnees)
    soldes = dict.fromkeys(COMPTES, 0)
    soldes[CAISSE] = millimes(config["solde_initial"]) + sum(l.montant for l in caisse if l.jour < debut)
    lignes = [l for l in caisse if debut <= l.jour <= fin]
    lignes.extend(_banques(debut, fin, soldes))
    lignes = list(transferts(lignes, _contreparties_especes(debut, fin), exclus))
    _identifier(lignes)
    return soldes, sorted(lignes, key=lambda l: (l.jour, l.piece, l.compte))
