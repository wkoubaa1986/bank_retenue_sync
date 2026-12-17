"""La liste des charges du mois : depenses indirectes, achats, retenues — et leurs justificatifs.

Portage du Server Script « Rapport mensuelle comptable » (`get_mensuel_situation`), dont seules
les trois dernieres sorties concernent le dossier : `indirect_charges`, `achat`, `retenue`.

⚠️ CE QUE LE SCRIPT D'ORIGINE FAISAIT ET QU'ON NE FAIT PLUS : relire les PDF avec un modele de
langage (`apply_llm_to_df_docs`) pour en extraire montants et references. Cette etape existait
parce que la donnee ERP etait incomplete. Elle ne l'est plus : le controle d'achat local exige un
justificatif PDF a la validation, et `Extraction Facture Achat` porte deja ce que le modele
allait rechercher dans le fichier. On lit la donnee, on ne la redevine pas.

⚠️ ET ON NE CHARGE PLUS UN DOCUMENT PAR LIGNE. Le script fait un `frappe.get_doc` par ecriture,
puis un autre par ligne d'ecriture : sur un mois charge, cela se compte en milliers. Ici tout est
lu par lots, ce qui change la nature de l'ecran — il s'ouvre au lieu de se lancer.
"""
from __future__ import annotations

import re
from collections import defaultdict

import frappe
from frappe.utils import flt

from bank_retenue_sync.facturation import periode

PRECISION = 3

# Les racines telles que le Server Script les nomme. Elles sont resolues au moment de l'appel :
# un compte absent est signale a l'ecran, il ne fait pas tomber le bloc.
RACINE_DEPENSES = "Charges Indirectes - A&S"
COMPTE_ACHATS = "Stock Existant - A&S"
COMPTE_RETENUES = "Avance  impôt société - A&S"   # le double espace est celui du plan comptable
# Retenue de 1 % que NOUS opérons sur nos achats (marché P.M de la déclaration mensuelle).
COMPTE_RAS_ACHAT = "Retenue a la source achat - A&S"

# Taux de la retenue a la source sur les ventes, en pourcentage du TTC.
TAUX_RAS_VENTE = 1.0

# Comptes volontairement hors dossier : ils sont deja portes ailleurs (retenue a la source, TCL,
# timbre) ou n'ont pas de justificatif a produire (amortissement, arrondi).
COMPTES_IGNORES = {
    "Perte de non paiement - A&S", "Amortissement - A&S", "Arrondi - A&S",
    "Impot sur revenu + CNSS - A&S", "Retenue a la source achat - A&S", "T.C.L - A&S",
    "Taxe Loyer - A&S", "Timbre Fiscal - A&S", "Dépenses non déclarées - A&S",
}


# ------------------------------------------------------------------ justificatif exigible
#
# ⚠️ TOUTES LES CHARGES N'ONT PAS DE PIECE, ET C'EST NORMAL. Une echeance de leasing, une
# commission bancaire ou une depense reglee par la carte technologique n'ont pas de facture
# fournisseur a produire : la preuve, c'est le releve. Les compter comme manquantes noyait les
# VRAIS manques — quatre lignes exigibles perdues au milieu de quinze exemptes.
#
# Chaque exemption porte sa raison, affichee a l'ecran : une regle muette ne se verifie pas.

COMPTE_CARTE = "Carte technologique - A&S"

_RX_LEASING = re.compile(r"^\s*LD\d{6,}", re.I)
_RX_ECHEANCE_PRET = re.compile(r"Remboursement\s+\d+\s*/\s*\d+", re.I)
# « Echeance Leasing Cenntro 09-2026 » : l'echeance saisie par le flux des contrats, dont la
# reference LD… est dans la remarque et non en tete (demande utilisateur 30/10/2026).
_RX_ECHEANCE_LEASING = re.compile(r"^\s*Ech[eé]ance\s+Leasing\b", re.I)

COMPTES_EXEMPTES = {
    "Frais bancaire - A&S": "frais bancaires : la preuve est le relevé",
    # Frais de lettre de credit affectes a un fournisseur depuis l'identification bancaire
    # (30/10/2026) : meme preuve, le releve ; la TVA de l'ecriture est deductible.
    "Frais de LC en attente - A&S": "frais de lettre de crédit : la preuve est le relevé",
    # Salaires (demande utilisateur 30/10/2026) : la preuve est le bulletin de paie et le virement
    # sur le relevé, pas une facture a joindre.
    "Salaire - A&S": "salaire : la preuve est le bulletin de paie et le virement",
    # Loyer (demande utilisateur 30/10/2026) : porte par le bail et le virement.
    "Loyer du Bureau - A&S": "loyer : porté par le bail et le virement",
    "Frais bancaire Emprunt - A&S": "intérêts d'emprunt : portés par l'échéancier",
    "Prêts garantis - A&S": "principal d'un prêt : porté par l'échéancier",
    "Charges remboursement véhicules - A&S": "échéance de leasing : portée par le contrat",
}


def exemption(ligne: dict) -> str:
    """La raison pour laquelle cette charge n'exige pas de justificatif, ou "" si elle en exige.

    L'ordre compte peu, les motifs ne se recouvrent pas — mais le test par la REFERENCE passe
    avant celui par le compte : deux echeances de leasing de juillet sont tombees dans « Frais
    de Deplacement » et non dans le compte des vehicules, seul leur `LD…` les trahissait.
    """
    ref = (ligne.get("ref") or "").strip()
    compte = (ligne.get("categorie") or "").strip()
    credite = (ligne.get("tiers") or "").strip()

    if credite == COMPTE_CARTE:
        return "réglé par la carte technologique"
    if _RX_LEASING.match(ref) or _RX_ECHEANCE_LEASING.match(ref):
        return "échéance de leasing : portée par le contrat"
    if _RX_ECHEANCE_PRET.search(ref):
        return "échéance de prêt : portée par l'échéancier"
    return COMPTES_EXEMPTES.get(compte, "")


# ------------------------------------------------------------------ reference d'export


# ------------------------------------------------------------------ hors dossier (05/11/2026)
#
# ⚠️ TOUTE ECRITURE QUI TOUCHE UN COMPTE DE CHARGE N'EST PAS UNE CHARGE DU MOIS. Deux cas sortent de la
# liste (demande utilisateur du 05/11/2026), ecran comme export comme retardataires :
#   - la SORTIE de charge (case « Écarter les sorties de charge » du reglage, cochee par defaut) :
#     l'ecriture CREDITE au net les comptes de charge du dossier. Cas reel :
#     ACC-JV-2026-01034, 29 902,400 sortis de « Charges Diverses » vers le Compte Wassim Euros (devises
#     d'une AVA) — elle remontait comme une depense de 29 902,400 de plus ;
#   - la depense FINANCEE par un compte hors dossier : l'ecriture credite un compte du reglage
#     « Comptes de financement hors dossier » (Bank Retenue Sync Settings), ex. le Compte Wassim Euros.
# Les lignes ecartees ne disparaissent pas en silence : le bloc les rend dans `ecartees`, avec la raison.

CHAMP_HORS_DOSSIER = "comptes_hors_dossier"
CHAMP_SORTIES = "ecarter_sorties_de_charge"
REGLAGE = "Bank Retenue Sync Settings"
RAISON_SORTIE = "sortie de charge (crédit net sur les comptes de charge)"


def comptes_hors_dossier() -> set:
    """Les comptes de financement du reglage. Ensemble vide si le reglage n'existe pas encore."""
    try:
        return set(frappe.get_all("BRS Compte Hors Dossier",
                                  filters={"parenttype": REGLAGE, "parentfield": CHAMP_HORS_DOSSIER},
                                  pluck="account"))
    except Exception:
        return set()


def sorties_ecartees() -> bool:
    """La case du reglage. ⚠️ Lue DIRECTEMENT dans tabSingles : `get_single_value` rend 0 aussi bien pour
    « decochee » que pour « jamais enregistree », et la regle doit naitre active."""
    try:
        v = frappe.db.sql("select value from tabSingles where doctype = %s and field = %s", (REGLAGE, CHAMP_SORTIES))
    except Exception:
        return True
    return True if not v else bool(int(v[0][0] or 0))


EXEMPTION_FINANCEMENT_STOCK = "part stock : portée par la commande d'achat"


def ligne_financement_stock(ligne: dict, net_charges, commande: str) -> dict:
    """L'ecriture « le compte de charge finance la commande d'achat » (part stock d'une depense de
    caisse, customization_app.caisse_stock_partiel, 10/11/2026), rendue comme une ligne NEGATIVE du
    bloc des depenses. Fonction pure.

    La depense a ete comptabilisee entiere (tout le HT) ; cette ecriture en retire le HT des
    articles mis en stock, que la facture d'achat porte a son tour. L'ecarter comme une « sortie de
    charge » comptait ce HT deux fois dans le dossier (depense entiere + facture d'achat) ; la
    rendre en negatif remet le bloc des depenses au net, et le total du dossier d'aplomb.
    """
    net = round(float(net_charges or 0), PRECISION)
    l = dict(ligne)
    l.update({"ht": net, "tva7": 0.0, "tva19": 0.0, "tva": 0.0, "ttc": net, "retenue": 0.0,
              "categorie": next((c for c in (ligne.get("comptes_credites") or []) if c), ligne.get("categorie") or ""),
              "tiers": "Commande d'achat %s (part stock)" % commande,
              "financement_stock": commande,
              "exemption": EXEMPTION_FINANCEMENT_STOCK, "justificatif_requis": False, "manque": False})
    return l


#: Une ecriture qui SOLDE la reception d'une fiche d'achat contre la charge d'une depense payee comme facture (part stock
#: d'une facture, ou BL deja recu que la facture couvre — customization_app.caisse_stock_partiel.solder_reception,
#: 25/11/2026). Aucune facture d'achat ne suivra : la depense EST la facture, et elle reste ENTIERE au dossier.
RAISON_SOLDE_RECEPTION = "solde d'une réception : la dépense est la facture (stock compris)"


def raison_hors_dossier(ligne: dict, net_charges, exclus: set, sorties: bool = True) -> str:
    """Pourquoi cette ligne reste hors du dossier, ou "" si elle y va. Fonction pure.

    Ne juge que les ECRITURES DE JOURNAL : une facture d'achat ou une retenue a sa propre nature.
    `net_charges` : debit − credit de la piece sur les comptes de charge du bloc (None = inconnu)."""
    if ligne.get("document_type") != "Journal Entry":
        return ""
    if ligne.get("solde_reception"):
        return RAISON_SOLDE_RECEPTION
    if ligne.get("financement_stock"):
        return ""
    if sorties and net_charges is not None and float(net_charges) <= 0.0005:
        return RAISON_SORTIE
    finance = sorted(c for c in (ligne.get("comptes_credites") or []) if c in exclus)
    if finance:
        return "financée par %s" % finance[0]
    return ""


def ecarter(lignes: list, nets: dict, exclus: set, sorties: bool = True) -> tuple:
    """(lignes gardees, lignes ecartees avec leur `raison_hors_dossier`). Fonction pure.

    `nets` : {(document_type, document_name): net sur les comptes de charge} ; `sorties` : la case du reglage."""
    gardees, ecartees = [], []
    for l in lignes:
        raison = raison_hors_dossier(l, nets.get((l.get("document_type"), l.get("document_name"))), exclus, sorties)
        if raison:
            ecartees.append({"date": l.get("date"), "ref": l.get("reference_export") or l.get("ref"),
                             "document_type": l.get("document_type"), "document_name": l.get("document_name"),
                             "ttc": l.get("ttc"), "raison": raison})
        else:
            gardees.append(l)
    return gardees, ecartees


def nets_par_voucher(ecritures) -> dict:
    """{(voucher_type, voucher_no): debit − credit} depuis des lignes du grand livre. Fonction pure."""
    out = defaultdict(float)
    for e in ecritures:
        out[(e["voucher_type"], e["voucher_no"])] += float(e.get("debit") or 0) - float(e.get("credit") or 0)
    return dict(out)


def _propre(valeur) -> str:
    """Une valeur sur UNE ligne, sans espaces doubles — un nom de piece comptable ne se plie pas."""
    return " ".join(str(valeur or "").split())


def contrats_par_reference() -> dict:
    """{reference LD… -> libelle du contrat}. Vide si les contrats ne sont pas declares."""
    try:
        from bank_retenue_sync.expenses import contrats

        return {(c.get("reference_bancaire") or "").strip().upper():
                (c.get("libelle") or c.get("cle") or "").strip()
                for c in contrats.load_contrats() if c.get("reference_bancaire")}
    except Exception:
        return {}


def nom_du_contrat(ref: str, contrats: dict) -> str:
    """« LD2503400140 » -> « Leasing CHERY Tiggo X3 ». "" si la reference n'est pas connue.

    ⚠️ UN `LD…` NE DIT PAS QUELLE VOITURE. Six echeances de leasing par mois, toutes affichees
    sous une suite de chiffres : impossible de savoir laquelle concerne le Cenntro et laquelle
    le Changan sans ouvrir le contrat. Le libelle est deja declare dans les Reglages, il n'y a
    qu'a s'en servir.
    """
    trouve = _RX_LEASING.match(_propre(ref) or "")
    return contrats.get(trouve.group(0).strip().upper(), "") if trouve else ""


def reference_export(ligne: dict) -> str:
    """Le nom sous lequel la piece part dans l'export comptable. Fonction pure.

    Deux regles, parce que les deux familles ne portent pas leur identite au meme endroit :

      · DEPENSE (ecriture de journal) : la reference de l'ecriture, puis le n° de facture LU
        dans le justificatif. L'ecriture ne connait pas ce numero — il n'existe que sur le PDF,
        et n'apparait donc qu'apres le controle. Tant que la piece n'a pas ete lue, la reference
        d'export est celle de l'ecriture, et rien de plus.
      · FACTURE D'ACHAT : le tiers, puis le n° de facture fournisseur. Les deux sont deja en
        base ; aucune lecture n'est necessaire.

    Un fragment deja contenu dans un autre n'est pas repete : « Facture Facebook 038151 » suivi
    de « 038151 » donnerait deux fois le meme numero dans le nom.
    """
    lu = _propre(((ligne.get("controle") or {}).get("extrait") or {}).get("reference"))
    if ligne.get("type") == "Purchase Invoice":
        morceaux = [_propre(ligne.get("tiers")), _propre(ligne.get("ref"))]
    else:
        # Une echeance de leasing s'annonce par son vehicule, pas par sa suite de chiffres.
        morceaux = [_propre(ligne.get("contrat")), _propre(ligne.get("ref")), lu]

    # ⚠️ LA DEDUPLICATION SE FAIT AU MOT, PAS A LA SOUS-CHAINE. « Leasing Changan New Star Van »
    # et « LD2613900139 Changan New Star Van » ne se contiennent pas l'un l'autre, et la
    # reference sortait avec le vehicule ecrit deux fois. On ne garde d'un fragment que les
    # mots que les precedents n'ont pas deja.
    out, vus = [], set()
    for morceau in morceaux:
        mots = [m for m in _propre(morceau).split() if m.lower() not in vus]
        if not mots:
            continue
        vus.update(m.lower() for m in mots)
        out.append(" ".join(mots))
    return " ".join(out)


def compte_stock_recu_non_facture() -> str:
    """Le compte « Stock Reçus Mais Non Facturés » de la societe (reglage ERPNext), ou ""."""
    try:
        return frappe.db.get_value("Company", {"name": ["is", "set"]}, "stock_received_but_not_billed",
                                   order_by="creation asc") or ""
    except Exception:
        return ""


def _resoudre(nom: str) -> str | None:
    """Le compte s'il existe, sinon None. Aucune approximation : un compte proche n'est pas ce
    compte-la, et sommer les charges du mauvais compte ne se verrait pas."""
    return nom if frappe.db.exists("Account", nom) else None


def _descendance(racine: str) -> list:
    """Les comptes feuilles sous `racine`, sur deux niveaux comme le script d'origine."""
    niveau1 = [a.name for a in frappe.get_all("Account", filters={"parent_account": racine},
                                              fields=["name"], limit_page_length=0)]
    comptes = list(niveau1)
    if niveau1:
        comptes += [a.name for a in frappe.get_all(
            "Account", filters={"parent_account": ["in", niveau1]},
            fields=["name"], limit_page_length=0)]
    return [c for c in comptes if c not in COMPTES_IGNORES]


def _ecritures(comptes: list, debut: str, fin: str) -> list:
    if not comptes:
        return []
    return frappe.get_all(
        "GL Entry",
        filters={"account": ["in", comptes], "posting_date": ["between", [debut, fin]],
                 "is_cancelled": 0},
        fields=["account", "voucher_type", "voucher_no", "debit", "credit", "posting_date"],
        order_by="posting_date asc", limit_page_length=0)


def _justificatifs(pieces: list) -> dict:
    """{(doctype, nom): [{file_name, file_url}]} — en une requete pour tout le mois."""
    if not pieces:
        return {}
    par_type = defaultdict(list)
    for doctype, nom in pieces:
        par_type[doctype].append(nom)
    out = defaultdict(list)
    for doctype, noms in par_type.items():
        for f in frappe.get_all("File",
                                filters={"attached_to_doctype": doctype,
                                         "attached_to_name": ["in", noms]},
                                fields=["attached_to_name", "file_name", "file_url"],
                                limit_page_length=0):
            out[(doctype, f.attached_to_name)].append(
                {"file_name": f.file_name, "file_url": f.file_url})
    return out


def _tva_du_journal(lignes: list) -> dict:
    """Ventile une ecriture de journal : TVA 7, TVA 19, HT, compte credite.

    Le taux se lit sur le NOM du compte (« TVA 19% - A&S »), exactement comme le script
    d'origine et comme `tej/emis.py` : c'est la seule lecture qui resiste a une ligne exoneree.
    """
    out = {"tva7": 0.0, "tva19": 0.0, "ht": 0.0, "categorie": "", "compte_credite": "", "comptes_credites": []}
    for l in lignes:
        debit, credit = flt(l.get("debit"), PRECISION), flt(l.get("credit"), PRECISION)
        compte = l.get("account") or ""
        if credit > 0 and not out["compte_credite"]:
            out["compte_credite"] = compte
        if credit > 0 and compte not in out["comptes_credites"]:
            out["comptes_credites"].append(compte)
        if debit <= 0:
            continue
        if "7%" in compte:
            out["tva7"] = flt(out["tva7"] + debit, PRECISION)
        elif "19%" in compte:
            out["tva19"] = flt(out["tva19"] + debit, PRECISION)
        else:
            out["ht"] = flt(out["ht"] + debit, PRECISION)
            if not out["categorie"]:
                out["categorie"] = compte
    return out


def _enrichir(lignes: list, source: str = "") -> list:
    """Les colonnes derivees communes a tout paquet de lignes : contrat, exemption, ref export.

    Extrait de `_bloc` pour que la lecture par voucher (`lignes_par_vouchers`) applique EXACTEMENT
    les memes regles qu'un bloc du mois : une retardataire doit s'afficher et s'exporter comme
    n'importe quelle charge, sans quoi son justificatif exigible ou sa reference divergeraient.
    """
    contrats = contrats_par_reference()
    for l in lignes:
        l["source"] = source
        l["contrat"] = nom_du_contrat(l.get("ref"), contrats)
        l["exemption"] = exemption(l)
        l["justificatif_requis"] = not l["exemption"]
        l["manque"] = l["justificatif_requis"] and not l["justificatifs"]
        l["reference_export"] = reference_export(l)
    return lignes


# ------------------------------------------------------------------ lecture par voucher
#
# ⚠️ CE QUI SUIT LIT DES PIECES HORS DE LEUR MOIS. Le rattrapage des charges en retard a besoin de
# relire une facture de juillet en aout : la periode ne borne plus rien, seule la LISTE des pieces
# compte. On ne touche qu'aux ACHATS et aux DEPENSES — un rattrapage porte sur des charges, jamais
# sur une vente ni sur une retenue.

TYPES_CHARGE = ("Purchase Invoice", "Journal Entry")


def lignes_par_vouchers(vouchers) -> list:
    """Les lignes de charge de pieces donnees, quelle que soit leur date. -> [] si aucune eligible.

    `vouchers` : iterable de couples (document_type, document_name). Seuls Purchase Invoice et
    Journal Entry sont lus ; le reste est ignore en silence. Le resultat porte les memes colonnes
    qu'un bloc de `liste`, justificatifs compris, donc directement affichable et exportable.
    """
    par_type = defaultdict(list)
    for dt, dn in vouchers:
        if dt in TYPES_CHARGE:
            par_type[dt].append(dn)
    if not par_type:
        return []
    pieces = [(dt, dn) for dt, noms in par_type.items() for dn in noms]
    fichiers = _justificatifs(pieces)
    lignes = []
    lignes += _lignes_journal(par_type.get("Journal Entry", []), fichiers)
    lignes += _lignes_achat(par_type.get("Purchase Invoice", []), fichiers)
    lignes.sort(key=lambda r: (r["date"], r["ref"]))
    _enrichir(lignes, source="Retard")
    # Meme regle que le bloc du mois : une sortie de charge ou une depense financee hors dossier
    # n'est pas plus une retardataire qu'une charge du mois.
    noms_je = par_type.get("Journal Entry", [])
    nets = nets_par_voucher(frappe.get_all(
        "GL Entry", filters={"voucher_type": "Journal Entry", "voucher_no": ["in", noms_je],
                             "account": ["in", comptes_charges()], "is_cancelled": 0},
        fields=["voucher_type", "voucher_no", "debit", "credit"], limit_page_length=0)) if noms_je else {}
    return ecarter(lignes, nets, comptes_hors_dossier(), sorties_ecartees())[0]


def comptes_charges() -> list:
    """Les comptes du dossier cote CHARGES (depenses + achats), resolus une bonne fois.

    ⚠️ RESOUDRE COUTE QUATRE REQUETES, ET LA LISTE NE CHANGE PAS D'UN MOIS A L'AUTRE. Deux
    `_resoudre` et deux `_descendance` refaits pour chacun des douze mois de la fenetre de
    detection, c'est une cinquantaine de requetes pour un resultat identique — et cette detection
    tourne a chaque ouverture de la page. On resout donc une fois, on passe la liste.
    """
    racine = _resoudre(RACINE_DEPENSES)
    achats = _resoudre(COMPTE_ACHATS)
    # Les frais de lettre de credit en attente (compte d'ACTIF, cf. expenses/frais_lc) : pas une
    # charge du mois, mais leur TVA est deductible — le dossier les lit comme les autres pieces.
    from bank_retenue_sync.expenses.frais_lc import compte_frais_lc

    frais_lc = _resoudre(compte_frais_lc(creer=False))
    return (_descendance(racine) if racine else []) + ([achats] if achats else []) \
        + ([frais_lc] if frais_lc else [])


def vouchers_charges_du_mois(mois: str, comptes: list | None = None) -> list:
    """Les pieces d'ACHAT et de DEPENSE comptabilisees dans le mois : [(document_type, name)].

    Lecture du grand livre bornee aux comptes du dossier (depenses + achats), sans les ventes ni
    les retenues. C'est le vivier ou l'on cherche les charges saisies apres l'envoi du mois.

    `comptes` evite de re-resoudre le plan comptable quand on balaie plusieurs mois d'affilee.
    """
    mois = periode.normaliser(mois)
    debut, fin = periode.bornes(mois)
    if comptes is None:
        comptes = comptes_charges()
    ecritures = _ecritures(comptes, debut, fin)
    vouchers = {(e.voucher_type, e.voucher_no) for e in ecritures if e.voucher_type in TYPES_CHARGE}
    # ⚠️ ET LES FACTURES NEES D'UN RECU (27/11/2026). Le bloc « Achats » de `liste` les montre depuis le
    # 10/11/2026 (elles touchent « Stock Reçus Mais Non Facturés », pas « Stock Existant »), mais ce
    # vivier-ci les ignorait : une facture d'aout saisie fin novembre (SCPS, ACC-PINV-2026-00134)
    # etait listee dans un mois deja envoye sans jamais etre signalee comme retardataire. Seulement
    # les FACTURES : l'ecriture de journal qui solde une reception reste hors dossier, comme dans `liste`.
    recus = _resoudre(compte_stock_recu_non_facture())
    if recus:
        vouchers |= {(e.voucher_type, e.voucher_no) for e in _ecritures([recus], debut, fin)
                     if e.voucher_type == "Purchase Invoice"}
    return sorted(vouchers)


def creations_des_vouchers(vouchers) -> dict:
    """{ (document_type, name) -> creation } — la date de SAISIE de chaque piece, en un lot par type.

    C'est cette date, comparee a la date d'envoi du mois, qui trahit une charge entree en retard.
    """
    par_type = defaultdict(list)
    for dt, dn in vouchers:
        par_type[dt].append(dn)
    out = {}
    for dt, noms in par_type.items():
        if not noms:
            continue
        for r in frappe.get_all(dt, filters={"name": ["in", noms]},
                                fields=["name", "creation"], limit_page_length=0):
            out[(dt, r.name)] = r.creation
    return out


def _bloc(cle: str, titre: str, comptes: list, debut: str, fin: str, journal_hors: set | None = None) -> dict:
    ecritures = _ecritures(comptes, debut, fin)
    # `journal_hors` : des comptes du bloc qui ne font pas entrer une ECRITURE DE JOURNAL (ex. « Stock
    # Reçus Mais Non Facturés » dans Achats : une facture d'achat née d'un reçu y est un achat, une
    # écriture de journal qui le solde n'en est pas un — elle vit dans Dépenses, en négatif).
    if journal_hors:
        par_piece = defaultdict(set)
        for e in ecritures:
            par_piece[(e.voucher_type, e.voucher_no)].add(e.account)
        ecritures = [e for e in ecritures
                     if not (e.voucher_type == "Journal Entry" and par_piece[(e.voucher_type, e.voucher_no)] <= set(journal_hors))]
    pieces = sorted({(e.voucher_type, e.voucher_no) for e in ecritures})
    fichiers = _justificatifs(pieces)

    par_type = defaultdict(list)
    for doctype, nom in pieces:
        par_type[doctype].append(nom)

    lignes = []
    lignes += _lignes_journal(par_type.get("Journal Entry", []), fichiers)
    lignes += _lignes_achat(par_type.get("Purchase Invoice", []), fichiers)
    lignes += _lignes_retenue(par_type.get("Payment Entry", []), fichiers)
    lignes.sort(key=lambda r: (r["date"], r["ref"]))

    _enrichir(lignes, source=titre)
    ecartees = []
    if cle == "depenses":
        nets = nets_par_voucher(ecritures)
        financements, soldes = _financements_stock(par_type.get("Journal Entry", []), avec_soldes=True)
        lignes = [ligne_financement_stock(l, nets.get(("Journal Entry", l["document_name"])), financements[l["document_name"]])
                  if l.get("document_type") == "Journal Entry" and l["document_name"] in financements else l
                  for l in lignes]
        for l in lignes:
            if l.get("document_type") == "Journal Entry" and l.get("document_name") in soldes:
                l["solde_reception"] = True
        lignes, ecartees = ecarter(lignes, nets, comptes_hors_dossier(), sorties_ecartees())

    return {
        "cle": cle,
        "titre": titre,
        "comptes": comptes,
        "lignes": lignes,
        "ecartees": ecartees,
        "totaux": totaux_du_bloc(lignes),
    }


def separer_financements(fiches: list) -> tuple:
    """({ecriture -> commande} des FINANCEMENTS, {ecritures qui SOLDENT une reception}). Fonction pure.

    `fiches` : [{journal_entry, purchase_order, statut, purchase_invoice}] des fiches de caisse liees a une depense.
    Financement : la fiche attend (ou a recu) sa facture d'achat, qui portera le HT du stock — la ligne devient
    NEGATIVE au bloc des depenses. Solde : fiche « Saisie » SANS facture d'achat — la depense etait la facture, aucune
    facture d'achat ne suivra ; l'ecriture reste hors du dossier et la depense y reste entiere (25/11/2026)."""
    financements, soldes = {}, set()
    for f in fiches or []:
        if not f.get("journal_entry"):
            continue
        if f.get("statut") == "Saisie" and not f.get("purchase_invoice"):
            soldes.add(f["journal_entry"])
        else:
            financements[f["journal_entry"]] = f.get("purchase_order") or "?"
    return financements, soldes


def _financements_stock(noms_journal: list, avec_soldes: bool = False):
    """{ ecriture -> commande d'achat } des ecritures « le compte de charge finance la commande »
    (fiches de caisse d'une part stock) ; avec `avec_soldes`, aussi l'ensemble des ecritures qui soldent une
    reception (cf. `separer_financements`). Vide si la fiche de caisse n'a pas ce champ."""
    vide = ({}, set()) if avec_soldes else {}
    if not noms_journal or not frappe.db.exists("DocType", "Facture Achat a Saisir"):
        return vide
    if not frappe.get_meta("Facture Achat a Saisir").has_field("depense_a_payer"):
        return vide
    financements, soldes = separer_financements(frappe.get_all(
        "Facture Achat a Saisir", filters={"journal_entry": ["in", noms_journal], "depense_a_payer": ["is", "set"]},
        fields=["journal_entry", "purchase_order", "statut", "purchase_invoice"]))
    return (financements, soldes) if avec_soldes else financements


def totaux_du_bloc(lignes: list) -> dict:
    """Les totaux d'un paquet de lignes de charge. Fonction pure.

    Extrait de `_bloc` parce que les lignes d'un bloc ne sont plus figees a leur lecture :
    `sans_doublons_achats` en retire, et un total qui resterait celui d'avant ferait mentir la
    somme du dossier — l'ecran, le classeur et le comptable additionnent la meme colonne.

    ⚠️ `round` ET NON `flt`, COMME `retards.sous_total`. Hors site, `frappe.utils.flt(x, 3)` rend
    0.0 : la fonction deviendrait intestable sans base, alors qu'elle ne porte que de l'addition.
    Le resultat est le meme — chaque montant de ligne est deja arrondi a trois decimales par la
    lecture, leur somme n'a donc pas de quatrieme decimale a departager.
    """
    def somme(champ):
        return round(sum(float(l.get(champ) or 0) for l in lignes), PRECISION)

    return {
        "nombre": len(lignes),
        "ht": somme("ht"),
        "tva": somme("tva"),
        "ttc": somme("ttc"),
        "retenue": somme("retenue"),
        # Ne compte QUE ce qui est exigible : un compteur qui melange les exemptions ne
        # se regarde plus au bout de deux mois.
        "sans_justificatif": sum(1 for l in lignes if l["manque"]),
        "exemptes": sum(1 for l in lignes if l["exemption"]),
        "avec_justificatif": sum(1 for l in lignes if l["justificatifs"]),
    }


def sans_doublons_achats(blocs: list) -> list:
    """Une piece presente dans « Achats » disparait de « Dépenses ». Fonction pure.

    ⚠️ UNE MEME FACTURE SORTAIT DEUX FOIS, AVEC SON MONTANT COMPTE DEUX FOIS. Les deux blocs se
    lisent au grand livre, chacun sur sa racine de comptes : une facture d'achat dont l'ecriture
    touche a la fois un compte sous « Charges Indirectes » et « Stock Existant » remonte dans les
    deux. A l'ecran comme dans le classeur remis, elle apparaissait en Depenses ET en Achats, et
    le TOTAL GENERAL l'additionnait deux fois.

    ⚠️ ON LA GARDE EN ACHATS, PAS EN DEPENSES. C'est la nature de la piece qui tranche, pas
    l'ordre des blocs : une facture d'achat est un achat. Le bloc Depenses est celui des ecritures
    de journal ; y laisser une facture d'achat, c'est la ranger la ou personne ne la cherche.

    Les blocs sont rendus neufs (totaux recalcules) ; ceux qui ne perdent rien sont rendus tels
    quels. `blocs` n'est jamais modifie en place.
    """
    achats = {(l.get("document_type"), l.get("document_name"))
              for b in blocs if b.get("cle") == "achats" for l in b.get("lignes") or []}
    if not achats:
        return list(blocs)
    out = []
    for bloc in blocs:
        if bloc.get("cle") == "achats":
            out.append(bloc)
            continue
        gardees = [l for l in bloc.get("lignes") or []
                   if (l.get("document_type"), l.get("document_name")) not in achats]
        if len(gardees) == len(bloc.get("lignes") or []):
            out.append(bloc)
            continue
        out.append(dict(bloc, lignes=gardees, totaux=totaux_du_bloc(gardees)))
    return out


def _lignes_journal(noms: list, fichiers: dict) -> list:
    if not noms:
        return []
    entetes = {j.name: j for j in frappe.get_all(
        "Journal Entry", filters={"name": ["in", noms], "docstatus": 1},
        fields=["name", "posting_date", "cheque_no", "user_remark", "mode_of_payment",
                "total_credit"], limit_page_length=0)}
    detail = defaultdict(list)
    # ⚠️ EN DINARS (devise de la societe), PAS EN DEVISE DU COMPTE. Une ligne sur un compte en euros
    # remontait son montant en euros comme un HT en dinars : 8 800,000 de « HT » pour 29 902,400 de TTC
    # sur ACC-JV-2026-01034 (05/11/2026). Pour un compte en dinars, les deux lectures sont identiques.
    for l in frappe.get_all("Journal Entry Account", filters={"parent": ["in", list(entetes)]},
                            fields=["parent", "account", "debit", "credit"], limit_page_length=0):
        detail[l.parent].append({"account": l.account, "debit": l.debit, "credit": l.credit})
    out = []
    for nom, j in entetes.items():
        v = _tva_du_journal(detail.get(nom, []))
        out.append({
            "date": str(j.posting_date or ""),
            "ref": j.cheque_no or j.user_remark or nom,
            "type": "Journal Entry",
            "document_type": "Journal Entry", "document_name": nom,
            "tiers": v["compte_credite"],
            "comptes_credites": v["comptes_credites"],
            "categorie": v["categorie"],
            "mode": j.mode_of_payment or "",
            "ht": v["ht"], "tva7": v["tva7"], "tva19": v["tva19"],
            "tva": flt(v["tva7"] + v["tva19"], PRECISION),
            "ttc": flt(j.total_credit, PRECISION),
            "retenue": 0.0,
            "justificatifs": fichiers.get(("Journal Entry", nom), []),
        })
    return out


def _lignes_achat(noms: list, fichiers: dict) -> list:
    if not noms:
        return []
    out = []
    for f in frappe.get_all("Purchase Invoice", filters={"name": ["in", noms], "docstatus": 1},
                            fields=["name", "posting_date", "supplier", "supplier_name", "bill_no",
                                    "total", "base_taxes_and_charges_added",
                                    "taxes_and_charges_deducted", "grand_total"],
                            limit_page_length=0):
        retenue = flt(f.taxes_and_charges_deducted, PRECISION)
        out.append({
            "date": str(f.posting_date or ""),
            "ref": f.bill_no or f.name,
            "type": "Purchase Invoice",
            "document_type": "Purchase Invoice", "document_name": f.name,
            "tiers": f.supplier_name or f.supplier,
            "categorie": "Achat",
            "mode": "",
            "ht": flt(f.total, PRECISION),
            "tva7": 0.0, "tva19": 0.0,
            "tva": flt(f.base_taxes_and_charges_added, PRECISION),
            # Le TTC du dossier est celui d'AVANT retenue : c'est la dette envers le fournisseur,
            # pas ce qui lui a ete verse. La retenue est portee dans sa propre colonne.
            "ttc": flt(flt(f.grand_total) + retenue, PRECISION),
            "retenue": retenue,
            "justificatifs": fichiers.get(("Purchase Invoice", f.name), []),
        })
    return out


def _lignes_retenue(noms: list, fichiers: dict) -> list:
    """Les retenues subies sur nos ventes : un Payment Entry client, portant nos factures."""
    if not noms:
        return []
    entetes = {p.name: p for p in frappe.get_all(
        "Payment Entry", filters={"name": ["in", noms], "docstatus": 1},
        fields=["name", "posting_date", "party_name", "party", "paid_amount", "reference_no"],
        limit_page_length=0)}
    refs = defaultdict(list)
    for r in frappe.get_all("Payment Entry Reference",
                            filters={"parent": ["in", list(entetes)],
                                     "reference_doctype": "Sales Invoice"},
                            fields=["parent", "reference_name"], limit_page_length=0):
        refs[r.parent].append(r.reference_name)

    # ⚠️ CE QU'ON MONTRE, C'EST LA FACTURE — LA RETENUE EST UNE COLONNE A PART. Une retenue de
    # 15,68 DT ne dit rien seule ; ce qui se controle, c'est la facture de 1 568 DT sur laquelle
    # elle a ete prelevee. Le HT, la TVA et le TTC sont donc ceux de la FACTURE liee, et le
    # montant du paiement va dans « Retenue ».
    factures_liees = {}
    toutes = [n for liste_noms in refs.values() for n in liste_noms]
    if toutes:
        factures_liees = {f.name: f for f in frappe.get_all(
            "Sales Invoice", filters={"name": ["in", toutes]},
            fields=["name", "custom_numero_facture", "net_total",
                    "total_taxes_and_charges", "grand_total"],
            limit_page_length=0)}
    numeros = {n: f.custom_numero_facture for n, f in factures_liees.items()}

    # ⚠️ LE CERTIFICAT DE RETENUE EST ATTACHE A LA FACTURE, PAS AU PAIEMENT. `fichiers` ne
    # contient que les pieces des vouchers du grand livre — donc les Payment Entry. Chercher
    # ("Sales Invoice", …) dedans ne rendait JAMAIS rien : les sept retenues de juillet
    # paraissaient sans justificatif alors que quatre portaient leur `certificat_ras_*.pdf`.
    fichiers_factures = _justificatifs([("Sales Invoice", n) for n in toutes])

    out = []
    for nom, p in entetes.items():
        # Plusieurs imputations sur la même facture ne multiplient ni son TTC ni son certificat.
        factures = list(dict.fromkeys(refs.get(nom, [])))
        pieces = list(fichiers.get(("Payment Entry", nom), []))
        for facture in factures:
            pieces += fichiers_factures.get(("Sales Invoice", facture), [])
        liees = [factures_liees[f] for f in factures if f in factures_liees]
        ttc = flt(sum(flt(f.grand_total) for f in liees), PRECISION)
        # ⚠️ LA RETENUE DE VENTE SE CONTROLE, ELLE NE SE CONSTATE PAS. Elle vaut 1 % du TTC de
        # la facture : un client qui retient trop, ou pas assez, laisse un ecart que personne
        # ne voit si l'ecran se contente d'afficher le montant recu. Verifie sur juillet :
        # 1 568 -> 15,68 ; 5 377 -> 53,77 ; 3 413,5 -> 34,14.
        attendue = flt(ttc * TAUX_RAS_VENTE / 100.0, PRECISION)
        out.append({
            "date": str(p.posting_date or ""),
            "ref": "Retenue à la source %s" % (p.party_name or p.party or ""),
            "type": "Payment Entry",
            "document_type": "Payment Entry", "document_name": nom,
            "tiers": p.party_name or p.party or "",
            "categorie": "Retenue à la source vente",
            "mode": "Retenue à la source vente",
            "ht": flt(sum(flt(f.net_total) for f in liees), PRECISION),
            "tva7": 0.0, "tva19": 0.0,
            "tva": flt(sum(flt(f.total_taxes_and_charges) for f in liees), PRECISION),
            "ttc": ttc,
            "retenue": flt(p.paid_amount, PRECISION),
            "retenue_attendue": attendue,
            "retenue_ecart": flt(flt(p.paid_amount, PRECISION) - attendue, PRECISION),
            "taux_ras": TAUX_RAS_VENTE,
            "factures": [numeros.get(f) or f for f in factures],
            "factures_noms": factures,
            "justificatifs": pieces,
        })
    return out


def liste(mois: str) -> dict:
    """Les trois blocs de charges du mois. -> dict pret pour l'ecran et pour l'export."""
    mois = periode.normaliser(mois)
    debut, fin = periode.bornes(mois)

    racine = _resoudre(RACINE_DEPENSES)
    achats = _resoudre(COMPTE_ACHATS)
    retenues = _resoudre(COMPTE_RETENUES)
    absents = [n for n, r in ((RACINE_DEPENSES, racine), (COMPTE_ACHATS, achats),
                              (COMPTE_RETENUES, retenues)) if not r]

    # Les frais de lettre de credit en attente (compte d'ACTIF, cf. expenses/frais_lc) vont dans
    # le bloc des depenses : pas une charge du mois, mais leur TVA est deductible et le comptable
    # doit les voir (30/10/2026).
    from bank_retenue_sync.expenses.frais_lc import compte_frais_lc

    frais_lc = _resoudre(compte_frais_lc(creer=False))
    # Une facture d'achat nee d'un RECU (stock deja entre a la reception : BL de caisse, part stock
    # d'une depense) ne touche pas « Stock Existant » mais « Stock Reçus Mais Non Facturés » : sans
    # ce compte, elle n'etait dans aucun bloc (10/11/2026). Les recus eux-memes ne sont pas des
    # lignes du dossier : seuls les types facture, journal et paiement sont rendus.
    recus_non_factures = _resoudre(compte_stock_recu_non_facture())
    blocs = sans_doublons_achats([
        _bloc("depenses", "Dépenses", (_descendance(racine) if racine else [])
              + ([frais_lc] if frais_lc else []), debut, fin),
        _bloc("achats", "Achats", ([achats] if achats else []) + ([recus_non_factures] if recus_non_factures else []),
              debut, fin, journal_hors={recus_non_factures} if recus_non_factures else None),
        _bloc("retenues", "Retenues / Ventes", [retenues] if retenues else [], debut, fin),
    ])

    return {
        "mois": mois,
        "libelle": periode.libelle(mois),
        "periode": {"debut": debut, "fin": fin},
        "blocs": blocs,
        "comptes_absents": absents,
        "totaux": {
            "nombre": sum(b["totaux"]["nombre"] for b in blocs),
            "ht": flt(sum(b["totaux"]["ht"] for b in blocs), PRECISION),
            "tva": flt(sum(b["totaux"]["tva"] for b in blocs), PRECISION),
            "ttc": flt(sum(b["totaux"]["ttc"] for b in blocs), PRECISION),
            "retenue": flt(sum(b["totaux"]["retenue"] for b in blocs), PRECISION),
            "sans_justificatif": sum(b["totaux"]["sans_justificatif"] for b in blocs),
            "exemptes": sum(b["totaux"]["exemptes"] for b in blocs),
            "avec_justificatif": sum(b["totaux"]["avec_justificatif"] for b in blocs),
        },
    }
