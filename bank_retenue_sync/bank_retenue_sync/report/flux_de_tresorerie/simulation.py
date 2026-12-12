"""Simulation mensuelle de trésorerie consolidée, sans création d'écriture."""
from __future__ import annotations

import json
from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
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


@dataclass(frozen=True)
class Salaire:
    libelle: str
    debut: int
    fin: int | None
    cout: int  # Coût mensuel complet en millimes

    def cout_du_mois(self, mois, part):
        if mois < self.debut or (self.fin is not None and mois > self.fin):
            return 0
        return round(self.cout * part)


@dataclass(frozen=True)
class Hausse:
    debut: int
    montant: int = 0  # Supplément mensuel en millimes
    taux: Decimal = Decimal(0)
    loyer_actuel: int | None = None  # Base mensuelle manuelle, jamais une sortie supplémentaire

    def supplement(self, mois, base_projetee, part):
        if mois < self.debut:
            return 0
        if self.montant:
            return round(self.montant * part)
        # La base historique du mois entamé ne porte déjà que sur les jours restants.
        return round(base_projetee * self.taux / 100)


@dataclass(frozen=True)
class Scenario:
    financements: tuple[Financement, ...] = ()
    baisse: Decimal = Decimal(0)
    salaires: tuple[Salaire, ...] = ()
    hausse_salaires: Hausse | None = None
    hausse_loyer: Hausse | None = None


def _nombre(valeur):
    n = Decimal(str(valeur))
    if not n.is_finite() or n < 0 or n.adjusted() > 15:
        raise ValueError
    return n


def _mois_saisi(valeur, premier):
    jour = date.fromisoformat(valeur + "-01")
    if jour.isoformat()[:7] != valeur or _mois(jour) < premier:
        raise ValueError
    return _mois(jour)


def _hausse(ligne, premier, loyer=False):
    if ligne is None:
        return None
    try:
        debut = _mois_saisi(ligne["debut"], premier)
        valeur = _nombre(ligne["valeur"])
        actuel = ligne.get("loyer_actuel")
        if actuel in (None, ""):
            actuel = None
        else:
            actuel = millimes(_nombre(actuel))
            if not loyer or actuel <= 0 or ligne["mode"] != "pourcentage":
                raise ValueError
        if ligne["mode"] == "montant" and millimes(valeur) > 0:
            return Hausse(debut, montant=millimes(valeur))
        if ligne["mode"] == "pourcentage" and valeur > 0:
            return Hausse(debut, taux=valeur, loyer_actuel=actuel)
        raise ValueError
    except (ValueError, TypeError, KeyError, InvalidOperation, OverflowError):
        poste = "du loyer" if loyer else "des salaires"
        message = f"Hausse {poste}. Vérifiez le mois de début et indiquez une hausse positive en % ou en DT par mois."
        if loyer:
            message += " Le loyer actuel, si renseigné, doit être positif et réservé au calcul en %."
        frappe.throw(message)


def lire_scenario(brut, arrete):
    """Valider les échéances datées et les charges mensuelles à partir du lendemain de l’arrêté."""
    try:
        scenario = json.loads(brut) if isinstance(brut, str) and brut else brut or {}
        baisse = _nombre(scenario.get("baisse", 0))
        lignes = scenario.get("lignes", [])
        salaires = scenario.get("salaires", [])
        if baisse > 100 or not isinstance(lignes, list) or not isinstance(salaires, list):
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
    premier = _mois(arrete + timedelta(days=1))
    embauches = []
    for i, ligne in enumerate(salaires, 1):
        try:
            libelle = ligne["libelle"]
            cout = millimes(_nombre(ligne["cout"]))
            debut = _mois_saisi(ligne["debut"], premier)
            fin = _mois_saisi(ligne["fin"], debut) if ligne.get("fin") not in ("", None) else None
            if not isinstance(libelle, str) or not 1 <= len(libelle.strip()) <= 60 or cout <= 0:
                raise ValueError
            embauches.append(Salaire(libelle.strip(), debut, fin, cout))
        except (ValueError, TypeError, KeyError, InvalidOperation, OverflowError):
            frappe.throw(f"Salaire n° {i}. Indiquez un libellé de 1 à 60 caractères, un coût mensuel positif "
                         "et un mois dans la projection. La fin facultative doit être au moins égale au début.")
    return Scenario(financements=tuple(financements), baisse=baisse, salaires=tuple(embauches),
                    hausse_salaires=_hausse(scenario.get("hausse_salaires"), premier),
                    hausse_loyer=_hausse(scenario.get("hausse_loyer"), premier, loyer=True))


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


def _reference(lignes, debut, arrete, exceptionnelles, verifier_loyer):
    premier = _mois(debut) + int(debut.day != 1)
    dernier = _mois(arrete) - int(arrete.day < monthrange(arrete.year, arrete.month)[1])
    if dernier < premier:
        frappe.throw("La simulation nécessite au moins un mois civil complet entre « Du » et « Au ».")
    # Une ligne de profil par mois civil complet, y compris les mois sans mouvement.
    profils = {m: [] for m in range(premier, dernier + 1)}
    deja_paye = defaultdict(int)
    loyer_identifie = loyer_ambigu = False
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
        sortie = max(0, -valeur)
        loyer_identifie |= bool(l.loyer and sortie)
        loyer_ambigu |= l.loyer is None
        profils[mois].append((l.jour.day, max(0, valeur), sortie,
                              sortie if l.poste == SALAIRES else 0, sortie if l.loyer else 0))
    if verifier_loyer and (not loyer_identifie or loyer_ambigu):
        frappe.throw("Le loyer du bureau n’est pas identifiable avec certitude sur les mois complets. "
                     "Renseignez le loyer mensuel actuel dans la simulation ou saisissez la hausse en DT par mois.")
    return profils, deja_paye


def _activite(profils, mois, apres):
    # Reprendre la saisonnalité des mois disponibles, sinon la moyenne de tous les mois complets.
    reference = [m for m in profils if m % 12 == mois % 12] or list(profils)
    source = _libelle(reference[0]) if len(reference) == 1 else f"Moy. {len(reference)} mois"
    montants = [v for m in reference for v in profils[m] if v[0] > apres]
    moyennes = [round(Decimal(sum(v[i] for v in montants)) / len(reference)) for i in (1, 2, 3, 4)]
    return source, *moyennes


def projeter(soldes, lignes, debut, arrete, contrats, exceptionnelles, scenario):
    """Le mois entamé est projeté uniquement pour les jours restants et les échéances non encore payées."""
    salaires_plus, loyer_plus = scenario.hausse_salaires, scenario.hausse_loyer
    automatique = loyer_plus is not None and loyer_plus.taux > 0 and loyer_plus.loyer_actuel is None
    profils, paye = _reference(lignes, debut, arrete, exceptionnelles, automatique)
    depart = _mois(arrete)
    jours = monthrange(arrete.year, arrete.month)[1]
    premier = _mois(arrete + timedelta(days=1))
    dernier = max([depart + 12] + [c.fin for c in scenario.financements]
                  + [s.fin or s.debut for s in scenario.salaires]
                  + [h.debut for h in (salaires_plus, loyer_plus) if h])
    solde = sum(soldes.values()) + sum(l.montant for l in lignes)
    resultat = []
    activite = {}
    for mois in range(premier, dernier + 1):
        reste = mois == depart
        cle = (mois % 12, arrete.day if reste else 0)
        if cle not in activite:
            activite[cle] = _activite(profils, mois, cle[1])
        base, entrees, sorties, salaires, loyer = activite[cle]
        # Les moyennes arrondies séparément peuvent dépasser le total d’un millime.
        loyer = min(loyer, sorties - salaires)
        entrees = round(entrees * (100 - scenario.baisse) / 100)
        actuels = defaultdict(int)
        ajouts = defaultdict(int)
        for c in contrats:
            actuels[c.type] += c.echeance(mois)
        for c in scenario.financements:
            ajouts[c.type] += c.echeance(mois)
        if reste:
            for nature, montant in paye.items():
                actuels[nature] = max(0, actuels[nature] - montant)
        apport = sum(c.apport for c in scenario.financements if c.debut == mois)
        avant = entrees - sorties - actuels["Pret"] - actuels["Leasing"]
        part = Decimal(jours - arrete.day) / jours if reste else Decimal(1)
        embauches = {f"salaire_{i}": s.cout_du_mois(mois, part) for i, s in enumerate(scenario.salaires, 1)}
        # Les nouveaux coûts sont déjà charges comprises. Revaloriser uniquement l’existant.
        hausse_salaires = salaires_plus.supplement(mois, salaires, part) if salaires_plus else 0
        # Le loyer manuel remplace uniquement la base de calcul du pourcentage.
        base_loyer = loyer
        if loyer_plus and loyer_plus.loyer_actuel is not None:
            base_loyer = round(loyer_plus.loyer_actuel * part)
        hausse_loyer = loyer_plus.supplement(mois, base_loyer, part) if loyer_plus else 0
        nouveaux_salaires = sum(embauches.values())
        cout_salaires = nouveaux_salaires + hausse_salaires
        supplement = cout_salaires + hausse_loyer
        variation = avant - ajouts["Pret"] - ajouts["Leasing"] - apport - supplement
        resultat.append(dict(
            groupe=("Reste " if reste else "") + _libelle(mois), base=base, ouverture=solde,
            entrees=entrees, sorties=sorties + supplement, salaires=salaires + cout_salaires,
            embauches=nouveaux_salaires, hausse_salaires=hausse_salaires, **embauches,
            hausse_loyer=hausse_loyer, base_loyer=base_loyer, loyer=loyer,
            prets=actuels["Pret"], vehicules=actuels["Leasing"],
            avant=avant, nouveaux_prets=ajouts["Pret"], nouveaux_leasings=ajouts["Leasing"],
            apport=apport, variation=variation, solde=solde + variation))
        solde += variation
    return resultat
