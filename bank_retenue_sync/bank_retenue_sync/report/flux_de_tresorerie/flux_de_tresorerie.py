"""Flux de trésorerie en TND, par mois, par compte et par bénéficiaire."""
from __future__ import annotations

from collections import defaultdict
from datetime import date

import frappe
from frappe.utils import add_months, getdate

from bank_retenue_sync.encaissement.pending import COMPANY
from bank_retenue_sync.install import ROLE_BANQUE

from .sources import COMPTES, HORS_CARTE, POSTES, PRETS, SALAIRES, TRANSFERT, VEHICULES, mouvements

ORIGINE = date(2026, 1, 1)
MOIS = ("Janv.", "Févr.", "Mars", "Avr.", "Mai", "Juin", "Juil.", "Août", "Sept.", "Oct.", "Nov.", "Déc.")
TOUS = "Tous les comptes"
MENSUEL = "Par mois"
PAR_COMPTE = "Par compte"
PAR_TIERS = "Par bénéficiaire ou contrat"
DETAIL = "Tous les mouvements"


def _col(cle, titre, largeur=120, type_champ="Data", **options):
    return dict(fieldname=cle, label=titre, width=largeur, fieldtype=type_champ, **options)


def _argent(cle, titre):
    return _col(cle, titre, 130, "Currency", precision=3)


def _indicateur(titre, montant, couleur="Blue"):
    return dict(label=titre, value=montant / 1000, datatype="Currency", currency="TND", indicator=couleur)


def _part(montant, sorties):
    return round(100 * montant / sorties, 2) if sorties else None


def _bilan(lignes, ouverture):
    entrees = sorties = transferts = 0
    postes = dict.fromkeys(POSTES, 0)
    for ligne in lignes:
        if ligne.poste == TRANSFERT:
            transferts += ligne.montant
        elif ligne.montant > 0:
            entrees += ligne.montant
        else:
            sorties -= ligne.montant
            if ligne.poste in postes:
                postes[ligne.poste] -= ligne.montant
    variation = entrees - sorties + transferts
    return dict(ouverture=ouverture, entrees=entrees, sorties=sorties, transferts=transferts,
                variation=variation, solde=ouverture + variation, salaires=postes[SALAIRES],
                vehicules=postes[VEHICULES], prets=postes[PRETS])


def _synthese(lignes, soldes, debut, fin, par_compte):
    groupes = defaultdict(list)
    for ligne in lignes:
        groupe = ligne.compte if par_compte else ligne.jour.replace(day=1)
        groupes[groupe].append(ligne)
    ouverture = sum(soldes.values())
    if par_compte:
        periodes = soldes
    else:
        periodes = []
        mois = debut.replace(day=1)
        while mois <= fin:
            periodes.append(mois)
            mois = add_months(mois, 1)
    tableau = []
    for groupe in periodes:
        if par_compte:
            ouverture = soldes[groupe]
            nom = groupe
        else:
            nom = f"{MOIS[groupe.month - 1]} {groupe.year}"
        bilan = _bilan(groupes[groupe], ouverture)
        ouverture = bilan["solde"]
        tableau.append(dict(groupe=nom, **{k: v / 1000 for k, v in bilan.items()}))

    colonnes = [_col("groupe", "Compte" if par_compte else "Mois", 160 if par_compte else 110),
                _argent("ouverture", "Solde initial"), _argent("entrees", "Entrées"),
                _argent("sorties", "Sorties")]
    if par_compte or len(soldes) == 1:
        colonnes.append(_argent("transferts", "Transferts nets"))
    colonnes.extend([_argent("variation", "Variation"), _argent("solde", "Solde final"),
                     _argent("salaires", "Dont salaires"), _argent("vehicules", "Dont véhicules"),
                     _argent("prets", "Dont prêts")])
    series = [("salaires", SALAIRES), ("vehicules", "Échéances véhicules"), ("prets", "Échéances de prêts")]
    graphique = {
        "type": "bar", "height": 220, "fieldtype": "Currency", "colors": ["#24759a", "#d18324", "#6958a7"],
        "barOptions": {"stacked": 1},
        "data": {"labels": [r["groupe"] for r in tableau],
                 "datasets": [{"name": titre, "values": [r[cle] for r in tableau]} for cle, titre in series]},
    }
    if len(tableau) > 1:
        total = _bilan(lignes, sum(soldes.values()))
        tableau.append(dict(groupe="Total période", **{k: v / 1000 for k, v in total.items()}))
    return colonnes, tableau, graphique


def _beneficiaires(lignes, sorties):
    groupes = defaultdict(list)
    for ligne in lignes:
        if ligne.poste in POSTES:
            groupes[(ligne.poste, ligne.beneficiaire)].append(ligne)
    tableau = []
    for (poste, nom), paiements in groupes.items():
        montant = -sum(l.montant for l in paiements)
        tableau.append(dict(poste=poste, beneficiaire=nom, nombre=len(paiements),
                            montant=montant / 1000, poids=_part(montant, sorties),
                            capital=sum(l.capital for l in paiements) / 1000 if poste == PRETS else None,
                            interets=sum(l.interets for l in paiements) / 1000 if poste == PRETS else None,
                            dernier=max(l.jour for l in paiements)))
    tableau.sort(key=lambda r: (POSTES.index(r["poste"]), -r["montant"]))
    return [_col("poste", "Poste", 225), _col("beneficiaire", "Bénéficiaire ou contrat", 240),
            _col("nombre", "Paiements", 95, "Int"), _argent("montant", "Total payé"),
            _col("poids", "Part des sorties", 130, "Percent"), _argent("capital", "Dont capital"),
            _argent("interets", "Dont intérêts"), _col("dernier", "Dernier paiement", 140, "Date")], tableau


def _detail(lignes, vue):
    colonnes = [_col("jour", "Date", 105, "Date"), _col("compte", "Compte", 150)]
    if vue == DETAIL:
        colonnes.append(_col("poste", "Poste", 215))
    colonnes.append(_col("beneficiaire", "Bénéficiaire ou contrat", 210))
    if vue == DETAIL:
        colonnes.append(_argent("entree", "Entrée"))
    colonnes.append(_argent("sortie", "Sortie"))
    if vue == DETAIL:
        colonnes.append(_argent("transfert", "Transfert net"))
    if vue == PRETS:
        colonnes.extend([_argent("capital", "Dont capital"), _argent("interets", "Dont intérêts")])
    colonnes.extend([_col("piece", "Pièce", 180, "Dynamic Link", options="type_piece"),
                     _col("type_piece", "Type de pièce", 120, hidden=1),
                     _col("libelle", "Libellé", 320)])
    tableau = [
        dict(jour=l.jour, compte=l.compte, poste=l.poste, beneficiaire=l.beneficiaire,
             entree=l.montant / 1000 if l.montant > 0 and l.poste != TRANSFERT else None,
             sortie=-l.montant / 1000 if l.montant < 0 and l.poste != TRANSFERT else None,
             transfert=l.montant / 1000 if l.poste == TRANSFERT else None, capital=l.capital / 1000,
             interets=l.interets / 1000, piece=l.piece, type_piece=l.type_piece, libelle=l.libelle)
        for l in lignes if vue == DETAIL or l.poste == vue
    ]
    return colonnes, tableau


def presenter(soldes, lignes, debut, fin, compte, vue):
    if compte != TOUS:
        soldes = {compte: soldes[compte]}
        lignes = [l for l in lignes if l.compte == compte]
    bilan = _bilan(lignes, sum(soldes.values()))
    graphique = None
    if vue in (MENSUEL, PAR_COMPTE):
        colonnes, tableau, graphique = _synthese(lignes, soldes, debut, fin, vue == PAR_COMPTE)
    elif vue == PAR_TIERS:
        colonnes, tableau = _beneficiaires(lignes, bilan["sorties"])
    else:
        colonnes, tableau = _detail(lignes, vue)

    total_postes = bilan["salaires"] + bilan["vehicules"] + bilan["prets"]
    if vue in POSTES:
        paiements = [l for l in lignes if l.poste == vue]
        montant = -sum(l.montant for l in paiements)
        resume = [_indicateur(vue, montant),
                  dict(label="Paiements", value=len(paiements), datatype="Int", indicator="Blue")]
        if vue == PRETS:
            resume.extend([_indicateur("Capital", sum(l.capital for l in paiements)),
                           _indicateur("Intérêts", sum(l.interets for l in paiements), "Orange")])
        if bilan["sorties"]:
            resume.append(dict(label="Part des sorties", value=_part(montant, bilan["sorties"]),
                               datatype="Percent", indicator="Blue"))
    elif vue == PAR_TIERS:
        resume = [_indicateur(SALAIRES, bilan["salaires"]), _indicateur("Véhicules", bilan["vehicules"], "Orange"),
                  _indicateur("Prêts", bilan["prets"], "Purple"), _indicateur("Total des trois postes", total_postes)]
        if bilan["sorties"]:
            resume.append(dict(label="Part des sorties", value=_part(total_postes, bilan["sorties"]),
                               datatype="Percent", indicator="Blue"))
    else:
        resume = [_indicateur("Solde initial", bilan["ouverture"]), _indicateur("Entrées", bilan["entrees"], "Green"),
                  _indicateur("Sorties", bilan["sorties"], "Red"),
                  _indicateur("Variation", bilan["variation"], "Green" if bilan["variation"] >= 0 else "Red"),
                  _indicateur("Solde final", bilan["solde"])]
    note = "Montants en TND. Les entrées et sorties excluent les transferts internes."
    if compte != TOUS:
        note += " La variation du compte inclut ses transferts nets."
    exclus = sum(l.montant for l in lignes if l.poste == HORS_CARTE)
    if exclus and vue in (MENSUEL, PAR_COMPTE, DETAIL):
        montant = f"{exclus / 1000:,.3f}".replace(",", " ").replace(".", ",")
        note += f" Les entrées incluent {montant} DT reçus en banque et exclus de la carte Espèce à verser."
    if vue == VEHICULES:
        note += " Les échéances de leasing sont comptées au montant payé, hors avances et entretien."
    return colonnes, tableau, note, graphique, resume


def execute(filters=None):
    frappe.only_for(ROLE_BANQUE)
    frappe.has_permission("Company", doc=COMPANY, throw=True)
    filtres = filters or {}
    debut = getdate(filtres.get("du") or ORIGINE)
    fin = getdate(filtres.get("au") or frappe.utils.today())
    compte = filtres.get("compte") or TOUS
    vue = filtres.get("vue") or MENSUEL
    if debut < ORIGINE or fin < debut:
        frappe.throw("Choisissez une période valide à partir du 1er janvier 2026.")
    if compte not in (TOUS, *COMPTES) or vue not in (MENSUEL, PAR_COMPTE, PAR_TIERS, DETAIL, *POSTES):
        frappe.throw("Compte ou vue inconnu.")
    soldes, lignes = mouvements(debut, fin)
    return presenter(soldes, lignes, debut, fin, compte, vue)
