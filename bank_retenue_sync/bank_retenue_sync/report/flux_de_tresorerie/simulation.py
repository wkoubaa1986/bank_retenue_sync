"""Simulation mensuelle de trésorerie consolidée, sans création d'écriture."""
from __future__ import annotations

import json
from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

import frappe

from bank_retenue_sync.bank import biat
from bank_retenue_sync.encaissement.pending import BANK_ACCOUNT, COMPANY

from .sources import CAISSE, PRETS, SALAIRES, TRANSFERTS, VEHICULES, millimes


def _mois(jour):
    return jour.year * 12 + jour.month - 1


def _libelle(mois):
    return f"{mois % 12 + 1:02d}/{mois // 12}"


@dataclass(frozen=True)
class Financement:
    type: str
    debut: int  # Mois de la première échéance
    fin: int | None  # Mois de la dernière échéance, inclus
    mensualite: int  # Millimes, montant total débité
    apport: int = 0

    def echeance(self, mois):
        return self.mensualite if self.debut <= mois and (self.fin is None or mois <= self.fin) else 0


def _nombre(valeur):
    n = Decimal(str(valeur))
    if not n.is_finite() or n < 0 or n.adjusted() > 15:
        raise ValueError
    return n


def lire_scenario(brut, arrete):
    """Accepter une durée ou une date de fin. Vérifier la concordance si les deux sont données."""
    try:
        scenario = json.loads(brut) if isinstance(brut, str) and brut else brut or {}
        baisse = _nombre(scenario.get("baisse", 0))
        lignes = scenario.get("lignes", [])
        if baisse > 100 or not isinstance(lignes, list):
            raise ValueError
    except (ValueError, TypeError, InvalidOperation, AttributeError):
        frappe.throw("Vérifiez le scénario et la baisse des entrées, comprise entre 0 et 100 %.")
    financements = []
    for i, ligne in enumerate(lignes, 1):
        try:
            nature = ligne["type"]
            montant = millimes(_nombre(ligne["mensualite"]))
            apport = millimes(_nombre(ligne.get("apport", 0)))
            debut = date.fromisoformat(ligne["debut"])
            fin = date.fromisoformat(ligne["fin"]) if ligne.get("fin") else None
            duree = _nombre(ligne["duree"]) if ligne.get("duree") not in ("", None) else None
            if nature not in ("Pret", "Leasing") or montant <= 0 or debut <= arrete:
                raise ValueError
            if fin and fin < debut:
                raise ValueError
            if duree is None:
                if not fin:
                    raise ValueError
                duree = _mois(fin) - _mois(debut) + 1
            if not 1 <= duree <= _mois(date.max) - _mois(debut) + 1 or int(duree) != duree:
                raise ValueError
            dernier = _mois(debut) + int(duree) - 1
            if fin and _mois(fin) != dernier:
                raise ValueError
            financements.append(Financement(nature, _mois(debut), dernier, montant, apport))
        except (ValueError, TypeError, KeyError, InvalidOperation, OverflowError):
            frappe.throw(f"Financement n° {i}. Indiquez une mensualité positive, un apport positif ou nul, "
                         "une première échéance après la date « Au » et une durée cohérente avec le mois de fin.")
    return financements, baisse


def contrats_actifs():
    contrats = frappe.get_all(
        "BRS Contrat Financement",
        filters={"actif": 1, "compte_banque": ["in", [BANK_ACCOUNT, biat.compte()]]},
        fields=["type", "date_debut", "date_fin", "nb_echeances", "total_mensuel"])
    plan = []
    for c in contrats:
        debut = _mois(c.date_debut) if c.date_debut else 0
        fin = _mois(c.date_fin) if c.date_fin else None
        if debut and c.nb_echeances:
            dernier = debut + c.nb_echeances - 1
            fin = min(fin, dernier) if fin is not None else dernier
        if not c.total_mensuel or c.total_mensuel < 0:
            frappe.throw("Un contrat de financement actif n’a pas de mensualité valide. Vérifiez les contrats.")
        plan.append(Financement(c.type, debut, fin, millimes(c.total_mensuel)))
    return plan


def entrees_exceptionnelles(debut, fin):
    """Identifier les déblocages d'avances, emprunts et reprises d'épargne dans les crédits bancaires."""
    rows = frappe.db.sql("""
        SELECT posting_date, voucher_type, voucher_no, SUM(credit - debit)
        FROM `tabGL Entry`
        WHERE company=%(societe)s AND is_cancelled=0 AND posting_date BETWEEN %(debut)s AND %(fin)s
          AND account IN %(comptes)s
        GROUP BY posting_date, voucher_type, voucher_no HAVING SUM(credit - debit) > 0
    """, {"societe": COMPANY, "debut": debut, "fin": fin,
          "comptes": ("Amortissement Cumulé - A&S", "Compte TAWFIR - Banque Zitouna - A&S",
                      "Prêts garantis - A&S", "Prêts non garantis - A&S")})
    return {(jour, type_piece, piece): millimes(net) for jour, type_piece, piece, net in rows}


def _reference(lignes, debut, arrete, exceptionnelles):
    premier = _mois(debut) + int(debut.day != 1)
    dernier = _mois(arrete) - int(arrete.day < monthrange(arrete.year, arrete.month)[1])
    if dernier < premier:
        frappe.throw("La simulation nécessite au moins un mois civil complet entre « Du » et « Au ».")
    # Une ligne de profil par mois civil complet, y compris les mois sans mouvement.
    profils = {m: [] for m in range(premier, dernier + 1)}
    deja_paye = defaultdict(int)
    a_retirer = exceptionnelles.copy()
    for l in lignes:
        mois = _mois(l.jour)
        if l.poste in (PRETS, VEHICULES):
            if mois == _mois(arrete):
                deja_paye["Pret" if l.poste == PRETS else "Leasing"] -= l.montant
            continue
        if mois not in profils or l.poste in TRANSFERTS or l.poste == "Avances de financement":
            continue
        valeur = l.montant
        if valeur > 0 and l.compte != CAISSE:
            cle = (l.jour, l.type_piece, l.piece)
            deduction = min(valeur, a_retirer.get(cle, 0))
            valeur -= deduction
            a_retirer[cle] = a_retirer.get(cle, 0) - deduction
        profils[mois].append((l.jour.day, max(0, valeur), max(0, -valeur), -valeur if l.poste == SALAIRES else 0))
    return profils, deja_paye


def _activite(profils, mois, apres):
    # Reprendre la saisonnalité des mois disponibles, sinon la moyenne de tous les mois complets.
    reference = [m for m in profils if m % 12 == mois % 12] or list(profils)
    source = _libelle(reference[0]) if len(reference) == 1 else f"Moy. {len(reference)} mois"
    montants = [v for m in reference for v in profils[m] if v[0] > apres]
    moyennes = [round(Decimal(sum(v[i] for v in montants)) / len(reference)) for i in (1, 2, 3)]
    return source, *moyennes


def projeter(soldes, lignes, debut, arrete, contrats, exceptionnelles, nouveaux, baisse):
    """Le mois entamé est projeté uniquement pour les jours restants et les échéances non encore payées."""
    profils, paye = _reference(lignes, debut, arrete, exceptionnelles)
    depart = _mois(arrete)
    partiel = arrete.day < monthrange(arrete.year, arrete.month)[1]
    dernier = max([depart + 12] + [c.fin for c in nouveaux])
    solde = sum(soldes.values()) + sum(l.montant for l in lignes)
    resultat = []
    activite = {}
    for mois in range(depart + (0 if partiel else 1), dernier + 1):
        reste = mois == depart
        cle = (mois % 12, arrete.day if reste else 0)
        if cle not in activite:
            activite[cle] = _activite(profils, mois, cle[1])
        base, entrees, sorties, salaires = activite[cle]
        entrees = round(entrees * (100 - baisse) / 100)
        actuels = defaultdict(int)
        ajouts = defaultdict(int)
        for c in contrats:
            actuels[c.type] += c.echeance(mois)
        for c in nouveaux:
            ajouts[c.type] += c.echeance(mois)
        if reste:
            for nature, montant in paye.items():
                actuels[nature] = max(0, actuels[nature] - montant)
        apport = sum(c.apport for c in nouveaux if c.debut == mois)
        avant = entrees - sorties - actuels["Pret"] - actuels["Leasing"]
        variation = avant - ajouts["Pret"] - ajouts["Leasing"] - apport
        resultat.append(dict(
            groupe=("Reste " if reste else "") + _libelle(mois), base=base, ouverture=solde,
            entrees=entrees, sorties=sorties, salaires=salaires, prets=actuels["Pret"], vehicules=actuels["Leasing"],
            avant=avant, nouveaux_prets=ajouts["Pret"], nouveaux_leasings=ajouts["Leasing"],
            apport=apport, variation=variation, solde=solde + variation))
        solde += variation
    return resultat
