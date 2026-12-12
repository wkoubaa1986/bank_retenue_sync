"""Flux de trésorerie en TND, par jour, par mois, par compte et par bénéficiaire."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from html import escape

import frappe
from frappe.utils import add_months, getdate

from bank_retenue_sync.encaissement.pending import COMPANY
from bank_retenue_sync.install import ROLE_BANQUE

from . import simulation
from .sources import (
    BANQUE_SEULE, BIAT, CAISSE, COMPTES, HORS_CARTE, POSTES, PRETS, SALAIRES,
    TRANSFERT, TRANSFERTS, VEHICULES, ZITOUNA, millimes, mouvements,
)

ORIGINE = date(2026, 1, 1)
MOIS = ("Janv.", "Févr.", "Mars", "Avr.", "Mai", "Juin", "Juil.", "Août", "Sept.", "Oct.", "Nov.", "Déc.")
TOUS = "Tous les comptes"
MENSUEL = "Par mois"
JOURNALIER = "Par jour"
SIMULATION = "Simulation prêts et leasings"
PAR_COMPTE = "Par compte"
PAR_TIERS = "Par bénéficiaire ou contrat"
DETAIL = "Tous les mouvements"
INTERNES = "Transferts internes"
A_VERIFIER = "Espèces à vérifier"
SYNTHESES = (MENSUEL, JOURNALIER, PAR_COMPTE)
ENSEMBLE = "Vue d’ensemble"
VARIATION = "Variation"
SOLDE = "Solde final"
ENTREES_SORTIES = "Entrées et sorties"
CHARGES = "Salaires, véhicules et prêts"
GRAPHIQUES = (ENSEMBLE, VARIATION, SOLDE, ENTREES_SORTIES, CHARGES)


def _col(cle, titre, largeur=120, type_champ="Data", **options):
    return dict(fieldname=cle, label=titre, width=largeur, fieldtype=type_champ, **options)


def _argent(cle, titre, largeur=130):
    return _col(cle, titre, largeur, "Currency", precision=3)


def _indicateur(titre, montant, couleur="Blue"):
    return dict(label=titre, value=montant / 1000, datatype="Currency", currency="TND", indicator=couleur)


def _part(montant, sorties):
    return round(100 * montant / sorties, 2) if sorties else None


def _bilan(lignes, ouverture):
    entrees = sorties = transferts = hors_carte = loyer = 0
    postes = dict.fromkeys(POSTES, 0)
    for ligne in lignes:
        if ligne.poste == TRANSFERT:
            transferts += ligne.montant
        elif ligne.poste in BANQUE_SEULE:
            hors_carte += ligne.montant
        elif ligne.montant > 0:
            entrees += ligne.montant
        else:
            sorties -= ligne.montant
            if ligne.loyer:
                loyer -= ligne.montant
            if ligne.poste in postes:
                postes[ligne.poste] -= ligne.montant
    variation = entrees - sorties + transferts + hors_carte
    return dict(ouverture=ouverture, entrees=entrees, sorties=sorties, transferts=transferts, hors_carte=hors_carte,
                variation=variation, solde=ouverture + variation, salaires=postes[SALAIRES],
                vehicules=postes[VEHICULES], prets=postes[PRETS], loyer=loyer)


def _ensemble(tableau, labels, vue):
    """Ventiler chaque sortie une seule fois, en millimes. Le solde reste une série indépendante."""
    postes = (
        ("salaires", "Salaires", "#3978ac"), ("vehicules", "Véhicules", "#d18b27"),
        ("prets", "Prêts", "#8067b1"), ("loyer", "Loyer du bureau", "#239487"),
        ("autres", "Autres sorties", "#a9b8cb"), ("embauches", "Nouveaux salaires", "#59aed7"),
        ("hausse_salaires", "Hausse salaires", "#315498"), ("hausse_loyer", "Hausse loyer", "#80be88"),
        ("nouveaux_prets", "Nouveaux prêts", "#c56ba0"), ("nouveaux_leasings", "Nouveaux leasings", "#ee755a"),
        ("apport", "Apports et frais", "#a9523f"),
    )
    montants = []
    for r in tableau:
        m = {cle: millimes(r.get(cle)) for cle, _, _ in postes}
        autres = millimes(r["sorties"]) - m["salaires"] - m["loyer"]
        if vue == SIMULATION:
            # Les échéances sont hors « sorties » dans la simulation, déjà incluses dans l’historique.
            m["salaires"] -= m["embauches"] + m["hausse_salaires"]
            m["autres"] = autres - m["hausse_loyer"]
        else:
            m["autres"] = autres - m["prets"] - m["vehicules"]
        montants.append(m)

    series, couleurs, cumul = [], [], []
    for cle, titre, couleur in postes:
        valeurs = [m[cle] for m in montants]
        if not any(valeurs):
            continue
        series.append(dict(name=titre, chartType="bar", values=[v / 1000 for v in valeurs]))
        couleurs.append(couleur)
        cumul.append(dict(nom=titre, montant=sum(valeurs) / 1000, couleur=couleur))
    # Une ligne reliant les soldes de comptes distincts n’aurait pas de sens temporel.
    if vue != PAR_COMPTE:
        series.append(dict(name=SOLDE, chartType="line", values=[r["solde"] for r in tableau]))
        couleurs.append("#cf3049")
    elif not series:
        series.append(dict(name="Sorties", chartType="bar", values=[0] * len(tableau)))
        couleurs.append("#a9b8cb")
    return {
        "type": "axis-mixed" if vue != PAR_COMPTE else "bar", "fieldtype": "Currency",
        "barOptions": {"stacked": 1, "spaceRatio": 0.35}, "lineOptions": {"hideDots": int(len(labels) > 24)},
        "showLegend": 0, "disableEntryAnimation": 1, "colors": couleurs,
        "data": {"labels": labels, "datasets": series},
        "ensemble": {"entrees": [r["entrees"] for r in tableau],
                     "sorties": [sum(m.values()) / 1000 for m in montants], "cumul": cumul},
    }


def _graphique(tableau, graphique, vue):
    # Frappe additionne les séries empilées. Une variation ne figure que dans
    # l'une des deux séries pour conserver son signe et sa hauteur exacte.
    labels = [r["groupe"] for r in tableau]
    if vue == JOURNALIER:
        labels = [getdate(jour).strftime("%d/%m/%Y") for jour in labels]
    if graphique == ENSEMBLE:
        return _ensemble(tableau, labels, vue)
    options = {"type": "bar", "height": 260, "fieldtype": "Currency", "truncateLegends": 0,
               "disableEntryAnimation": 1, "axisOptions": {"xIsSeries": 1}}
    if graphique == VARIATION and vue == SIMULATION:
        options.update(colors=["#90a4b8", "#147d91"], title="Flux mensuel avant et après projet (DT)")
        series = [{"name": titre, "values": [r[cle] for r in tableau]}
                  for cle, titre in (("avant", "Sans projet"), ("variation", "Avec projet"))]
    elif graphique == VARIATION:
        options.update(colors=["#138361", "#cf404b"], barOptions={"stacked": 1, "spaceRatio": 0.25})
        variations = [r["variation"] for r in tableau]
        titres = {JOURNALIER: "Variation par jour", MENSUEL: "Variation par mois", PAR_COMPTE: "Variation par compte"}
        options["title"] = f"{titres[vue]} (DT)" if any(variations) else "Aucune variation sur la période"
        series = [{"name": "Hausse", "values": [max(v, 0) for v in variations]},
                  {"name": "Baisse", "values": [min(v, 0) for v in variations]}]
    elif graphique == SOLDE:
        if vue != PAR_COMPTE and len(tableau) > 1:
            options.update(type="line", lineOptions={"hideDots": int(len(tableau) > 45)})
        options.update(colors=["#24759a"], title=SOLDE)
        series = [{"name": SOLDE, "values": [r["solde"] for r in tableau]}]
    elif graphique == ENTREES_SORTIES:
        options.update(colors=["#138361", "#cf404b"])
        series = [{"name": "Entrées", "values": [r["entrees"] for r in tableau]},
                  {"name": "Sorties", "values": [r["sorties"] for r in tableau]}]
    else:
        options.update(colors=["#24759a", "#d18324", "#6958a7"], barOptions={"stacked": 1})
        series = [{"name": titre, "values": [r[cle] for r in tableau]}
                  for cle, titre in (("salaires", SALAIRES), ("vehicules", "Véhicules"), ("prets", "Prêts"))]
    return {**options, "data": {"labels": labels, "datasets": series}}


def _synthese(lignes, soldes, debut, fin, vue, graphique):
    groupes = defaultdict(list)
    for ligne in lignes:
        if vue == PAR_COMPTE:
            groupe = ligne.compte
        elif vue == JOURNALIER:
            groupe = ligne.jour
        else:
            groupe = ligne.jour.replace(day=1)
        groupes[groupe].append(ligne)
    ouverture = sum(soldes.values())
    if vue == PAR_COMPTE:
        periodes = soldes
    elif vue == JOURNALIER:
        periodes = (debut + timedelta(days=i) for i in range((fin - debut).days + 1))
    else:
        periodes = []
        mois = debut.replace(day=1)
        while mois <= fin:
            periodes.append(mois)
            mois = add_months(mois, 1)
    tableau = []
    for groupe in periodes:
        if vue == PAR_COMPTE:
            ouverture = soldes[groupe]
            nom = groupe
        elif vue == JOURNALIER:
            # La clé ISO garde le tri chronologique dans la grille et les exports.
            nom = groupe.isoformat()
        else:
            nom = f"{MOIS[groupe.month - 1]} {groupe.year}"
        bilan = _bilan(groupes[groupe], ouverture)
        ouverture = bilan["solde"]
        tableau.append(dict(groupe=nom, **{k: v / 1000 for k, v in bilan.items()}))

    titre = {PAR_COMPTE: "Compte", JOURNALIER: "Jour", MENSUEL: "Mois"}[vue]
    colonnes = [_col("groupe", titre, 160 if vue == PAR_COMPTE else 120),
                _argent("ouverture", "Solde initial"), _argent("entrees", "Entrées"),
                _argent("sorties", "Sorties")]
    if vue == PAR_COMPTE or len(soldes) == 1:
        colonnes.append(_argent("transferts", "Transferts nets"))
    if any(l.poste in BANQUE_SEULE for l in lignes):
        colonnes.append(_argent("hors_carte", "Hors carte"))
    colonnes.extend([_argent("variation", "Variation"), _argent("solde", "Solde final"),
                     _argent("salaires", "Dont salaires"), _argent("vehicules", "Dont véhicules"),
                     _argent("prets", "Dont prêts")])
    courbe = _graphique(tableau, graphique, vue)
    if len(tableau) > 1:
        total = _bilan(lignes, sum(soldes.values()))
        tableau.append(dict(groupe="Total période", **{k: v / 1000 for k, v in total.items()}))
    return colonnes, tableau, courbe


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
        if any(l.poste in BANQUE_SEULE for l in lignes):
            colonnes.append(_argent("hors_carte", "Hors carte"))
    if vue == PRETS:
        colonnes.extend([_argent("capital", "Dont capital"), _argent("interets", "Dont intérêts")])
    colonnes.extend([_col("piece", "Pièce", 180, "Dynamic Link", options="type_piece"),
                     _col("type_piece", "Type de pièce", 120, hidden=1),
                     _col("libelle", "Libellé", 320)])
    tableau = [
        dict(jour=l.jour, compte=l.compte, poste=l.poste, beneficiaire=l.beneficiaire,
             entree=l.montant / 1000 if l.montant > 0 and l.poste not in TRANSFERTS else None,
             sortie=-l.montant / 1000 if l.montant < 0 and l.poste not in TRANSFERTS else None,
             transfert=l.montant / 1000 if l.poste == TRANSFERT else None,
             hors_carte=l.montant / 1000 if l.poste in BANQUE_SEULE else None,
             capital=l.capital / 1000, interets=l.interets / 1000,
             piece=l.piece, type_piece=l.type_piece, libelle=l.libelle)
        for l in lignes if vue == DETAIL or l.poste == vue
    ]
    return colonnes, tableau


def _transferts(lignes, compte):
    """Une seule ligne par transfert, visible depuis chacun des deux comptes."""
    tableau = []
    totaux = defaultdict(int)
    for l in lignes:
        if l.poste not in TRANSFERTS or (l.poste == TRANSFERT and l.montant > 0):
            continue
        origine, destination = (l.compte, l.beneficiaire) if l.montant < 0 else (l.beneficiaire, l.compte)
        if compte not in (TOUS, origine, destination):
            continue
        if CAISSE not in (origine, destination):
            statut = "Entre banques"
        elif l.poste == TRANSFERT:
            statut = "Inclus dans la carte"
        elif l.poste == HORS_CARTE:
            statut = "Exclu de la carte"
        else:
            statut = "Absent de la carte"
        totaux[origine, destination] += abs(l.montant)
        tableau.append(dict(jour=l.jour, origine=origine, destination=destination, montant=abs(l.montant) / 1000,
                            statut=statut, type_piece=l.type_piece, piece=l.piece, libelle=l.libelle))
    colonnes = [_col("jour", "Date", 105, "Date"), _col("origine", "De", 155), _col("destination", "Vers", 155),
                _argent("montant", "Montant"), _col("statut", "Espèce à verser", 180),
                _col("piece", "Pièce", 180, "Dynamic Link", options="type_piece"),
                _col("type_piece", "Type de pièce", 120, hidden=1), _col("libelle", "Libellé", 320)]
    resume = []
    for a, b in ((CAISSE, ZITOUNA), (CAISSE, BIAT), (ZITOUNA, CAISSE), (BIAT, CAISSE),
                 (ZITOUNA, BIAT), (BIAT, ZITOUNA)):
        if compte not in (TOUS, a, b) or (CAISSE not in (a, b) and not totaux[a, b]):
            continue
        titre = f"{a} → {b}".replace(CAISSE, "Espèces")
        resume.append(_indicateur(titre, totaux[a, b], "Orange" if b == CAISSE else "Blue"))
    note = ("Chaque transfert apparaît une fois. Seule la banque change de solde pour les mouvements exclus "
            "ou absents de la carte. Les retraits sans entrée en caisse et les versements sans pièce liée "
            "figurent dans « Espèces à vérifier ».")
    return colonnes, tableau, note, None, resume


def _a_verifier(lignes, debut, fin, compte):
    """Isoler les indices des relevés bancaires sans les ajouter aux montants comptables."""
    colonnes = [_col("jour", "Date du relevé", 125, "Date"), _col("compte", "Banque"),
                _col("sens", "Opération"), _argent("montant", "Montant"), _col("motif", "À vérifier", 315),
                _col("piece", "Pièce liée", 185, "Dynamic Link", options="type_piece"),
                _col("type_piece", "Type de pièce", 120, hidden=1),
                _col("releve", "Mouvement bancaire", 195, "Link", options="BRS Bank Movement")]
    if not frappe.has_permission("BRS Bank Movement", "read"):
        return colonnes, [], "La lecture des mouvements bancaires est nécessaire pour ce contrôle.", None, []
    banques = [compte] if compte in (ZITOUNA, BIAT) else [ZITOUNA, BIAT]
    releves = frappe.get_list(
        "BRS Bank Movement",
        filters={"date": ["between", [debut, fin]], "banque": ["in", banques],
                 "categorie": "caisse", "ignore_manuel": 0},
        fields=["name", "date", "banque", "debit", "credit", "document_type", "document_name"],
        order_by="date asc, name asc", limit_page_length=0)
    retraits = defaultdict(int)
    for l in lignes:
        if l.poste in TRANSFERTS and l.beneficiaire == CAISSE and l.montant < 0:
            retraits[l.compte, l.type_piece, l.piece] -= l.montant
    tableau = []
    for r in releves:
        debit = millimes(r.debit)
        if debit:
            cle = (r.banque, r.document_type, r.document_name)
            if retraits[cle] >= debit:
                retraits[cle] -= debit
                continue
            if retraits[cle]:
                motif = "Montant en caisse inférieur au retrait"
                retraits[cle] = 0
            elif not r.document_name:
                motif = "Retrait sans pièce liée"
            else:
                motif = "Aucune entrée en caisse liée sur la période"
        elif r.document_name or not r.credit:
            continue
        else:
            motif = "Versement sans pièce liée"
        tableau.append(dict(jour=r.date, compte=r.banque, sens="Retrait" if debit else "Versement",
                            montant=(debit or millimes(r.credit)) / 1000, motif=motif, releve=r.name,
                            piece=r.document_name, type_piece=r.document_type))
    note = ("Le libellé du relevé ne prouve pas un passage en caisse. Ces lignes ne modifient aucun solde. "
            "Les pièces liées gardent leur classement comptable.")
    resume = [dict(label="Opérations à vérifier", value=len(tableau), datatype="Int", indicator="Orange")]
    return colonnes, tableau, note, None, resume


def presenter(soldes, lignes, debut, fin, compte, vue, type_graphique=VARIATION):
    if vue == INTERNES:
        return _transferts(lignes, compte)
    if vue == A_VERIFIER:
        return _a_verifier(lignes, debut, fin, compte)
    if compte != TOUS:
        soldes = {compte: soldes[compte]}
        lignes = [l for l in lignes if l.compte == compte]
    bilan = _bilan(lignes, sum(soldes.values()))
    graphique = None
    if vue in SYNTHESES:
        colonnes, tableau, graphique = _synthese(lignes, soldes, debut, fin, vue, type_graphique)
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
    if vue in SYNTHESES:
        note += " La variation est la différence entre le solde final et le solde initial."
    if vue == JOURNALIER:
        note += " Cliquez sur une date pour consulter les mouvements du jour."
    if compte != TOUS:
        note += " La variation du compte inclut ses transferts nets."
    if vue in (*SYNTHESES, DETAIL) and any(l.poste in BANQUE_SEULE for l in lignes):
        montant = f"{bilan['hors_carte'] / 1000:+,.3f}".replace(",", " ").replace(".", ",")
        note += (f" La variation inclut {montant} DT de transferts hors carte qui affectent uniquement la banque."
                 " Voir « Transferts internes » pour le détail.")
    if vue == VEHICULES:
        note += " Les échéances de leasing sont comptées au montant payé, hors avances et entretien."
    return colonnes, tableau, note, graphique, resume


def _simulation(soldes, lignes, debut, fin, scenario, type_graphique=VARIATION):
    projet = simulation.lire_scenario(scenario, fin)
    nouveaux = projet.financements
    contrats = simulation.contrats_actifs()
    projections = simulation.projeter(soldes, lignes, debut, fin, contrats,
                                      simulation.entrees_exceptionnelles(debut, fin), projet)
    colonnes = [
        _col("groupe", "Mois", 135), _argent("avant", "Flux avant projet"),
        _argent("variation", "Flux après projet"), _argent("solde", "Solde final")]
    for i, salaire in enumerate(projet.salaires, 1):
        titre = f"Salaire {i} · {escape(salaire.libelle)}"
        colonnes.append(_argent(f"salaire_{i}", titre, min(320, max(160, len(titre) * 8))))
    for cle, titre, hausse in (("hausse_salaires", "Hausse salaires", projet.hausse_salaires),
                               ("hausse_loyer", "Hausse loyer", projet.hausse_loyer)):
        if hausse:
            if hausse.taux:
                titre += f" · {hausse.taux} %".replace(".", ",")
            colonnes.append(_argent(cle, titre, max(140, len(titre) * 8)))
    if projet.hausse_loyer and projet.hausse_loyer.taux:
        colonnes.append(_argent("base_loyer", "Base du loyer"))
    if nouveaux or not (projet.salaires or projet.hausse_salaires or projet.hausse_loyer):
        colonnes.extend([_argent("nouveaux_prets", "Nouveaux prêts"),
                         _argent("nouveaux_leasings", "Nouveaux leasings", 155),
                         _argent("apport", "Apports et frais")])
    colonnes.extend([
        _argent("ouverture", "Solde initial"),
        _argent("entrees", "Entrées prévues"), _argent("sorties", "Sorties hors échéances", 185),
        _argent("salaires", "Dont salaires"), _argent("prets", "Prêts existants"),
        _argent("vehicules", "Leasings existants"), _col("base", "Mois de référence", 150)])
    tableau = [{k: v / 1000 if isinstance(v, int) else v for k, v in r.items()} for r in projections]
    donnees = tableau
    if type_graphique in (ENTREES_SORTIES, CHARGES):
        # Les graphiques simples rassemblent les échéances existantes et simulées.
        donnees = [dict(groupe=r["groupe"], entrees=r["entrees"] / 1000,
                        sorties=(r["entrees"] - r["variation"]) / 1000, salaires=r["salaires"] / 1000,
                        prets=(r["prets"] + r["nouveaux_prets"]) / 1000,
                        vehicules=(r["vehicules"] + r["nouveaux_leasings"]) / 1000) for r in projections]
    graphique = _graphique(donnees, type_graphique, SIMULATION)
    pire = min(projections, key=lambda r: r["variation"])
    bas = min(projections, key=lambda r: r["solde"])
    deficits = sum(r["variation"] < 0 for r in projections)
    cumul = sum(r["variation"] for r in projections)
    resume = [
        dict(label="Flux toujours positif ?", value="Oui" if pire["variation"] > 0 else "Non", datatype="Data",
             indicator="Red" if deficits else "Green" if pire["variation"] > 0 else "Orange"),
        dict(label="Périodes en déficit", value=deficits, datatype="Int", indicator="Red" if deficits else "Green"),
        _indicateur("Flux le plus bas · " + pire["groupe"], pire["variation"], "Red" if deficits else "Blue"),
        _indicateur("Flux cumulé", cumul, "Green" if cumul > 0 else "Red"),
        _indicateur("Solde le plus bas · " + bas["groupe"], bas["solde"], "Red" if bas["solde"] <= 0 else "Blue"),
        _indicateur("Solde final", projections[-1]["solde"], "Red" if projections[-1]["solde"] <= 0 else "Blue"),
    ]
    if not nouveaux:
        hypothese = "Aucun nouveau financement."
    elif len(nouveaux) == 1:
        hypothese = "Un financement ajouté."
    else:
        hypothese = f"{len(nouveaux)} financements ajoutés."
    note = (f"Simulation des trois comptes au {fin:%d/%m/%Y}. {hypothese} "
            f"Baisse des entrées de {projet.baisse} %. ")
    if type_graphique == ENSEMBLE:
        note += "Les barres incluent les échéances et apports. Choisissez « Variation » pour comparer avant et après. "
    if projet.salaires or projet.hausse_salaires:
        note += "« Dont salaires » inclut les embauches et les hausses. Seuls les salaires existants sont revalorisés. "
    if projet.hausse_loyer and projet.hausse_loyer.taux:
        if projet.hausse_loyer.loyer_actuel is None:
            note += "Le taux s’applique aux paiements projetés du compte « Loyer du Bureau ». "
        else:
            note += "Le taux s’applique au loyer mensuel saisi. Seule la hausse s’ajoute aux sorties. "
    if bas["solde"] <= 0:
        premier = next(r for r in projections if r["solde"] <= 0)
        note += "Premier solde nul ou négatif en " + premier["groupe"] + ". "
    else:
        note += "Tous les soldes de fin de période restent positifs. "
    note += ("Utilisez « Simuler la trésorerie » pour modifier le scénario."
             "<details><summary>Hypothèses de la simulation</summary>"
             "Le flux mesure la variation du mois. Le solde inclut la trésorerie de départ. "
             "La projection utilise les mois complets de l’historique, le même mois de l’année ou la moyenne à défaut. "
             "Le mois entamé couvre seulement les jours restants. Les nouveaux salaires, les hausses fixes "
             "et le loyer mensuel saisi sont calculés au prorata de ces jours. Les pourcentages sur l’historique "
             "portent sur les paiements projetés restants. Les coûts saisis incluent les charges. "
             "Le loyer automatique exige une sortie correspondant exactement au seul compte de loyer débité. "
             "Les transferts, avances de financement, déblocages et reprises d’épargne identifiés sont exclus. "
             "Les échéances historiques sont remplacées par les contrats actifs. "
             "Les sorties hors échéances incluent les nouvelles charges. Chaque financement ajoute ses "
             "mensualités et son apport initial, sans recette supplémentaire. "
             "Cette estimation mensuelle ne mesure pas les découverts en cours de mois.")
    sans_fin = sum(c.fin is None for c in contrats)
    if sans_fin:
        note += f" Contrats sans date de fin maintenus sur toute la projection ({sans_fin})."
    note += "</details>"
    return colonnes, tableau, note, graphique, resume


def execute(filters=None):
    frappe.only_for(ROLE_BANQUE)
    frappe.has_permission("Company", doc=COMPANY, throw=True)
    filtres = filters or {}
    debut = getdate(filtres.get("du") or ORIGINE)
    fin = getdate(filtres.get("au") or frappe.utils.today())
    compte = filtres.get("compte") or TOUS
    vue = filtres.get("vue") or MENSUEL
    graphique = filtres.get("graphique") or ENSEMBLE
    if debut < ORIGINE or fin < debut:
        frappe.throw("Choisissez une période valide à partir du 1er janvier 2026.")
    vues = (*SYNTHESES, SIMULATION, PAR_TIERS, DETAIL, INTERNES, A_VERIFIER, *POSTES)
    if compte not in (TOUS, *COMPTES) or vue not in vues:
        frappe.throw("Compte ou vue inconnu.")
    if graphique not in GRAPHIQUES:
        frappe.throw("Graphique inconnu.")
    if vue == SIMULATION and (fin > getdate(frappe.utils.today()) or compte != TOUS):
        frappe.throw("Choisissez tous les comptes et un historique se terminant au plus tard aujourd’hui.")
    soldes, lignes = mouvements(debut, fin)
    if vue == SIMULATION:
        return _simulation(soldes, lignes, debut, fin, filtres.get("scenario"), graphique)
    return presenter(soldes, lignes, debut, fin, compte, vue, graphique)
