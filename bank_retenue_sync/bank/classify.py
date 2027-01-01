"""Classification des mouvements bancaires : identifie / orphelin / ignore / a verifier.

C'est la reponse a « qu'est-ce qui est rapproche, et qu'est-ce qui reste ». Le module ne cree ni ne
modifie aucun document : il constate. Les creations sont le role de `expenses/engine.py` et des
flux d'encaissement.

PRINCIPE : AUCUN SILENCE
------------------------
Tout mouvement ressort avec un statut ET une raison. Un libelle qu'aucune regle ne reconnait devient
`a_verifier` avec « libelle inconnu » — jamais un mouvement absent du rapport. C'est ce qui rend
l'inventaire exhaustif, et donc utilisable comme reste-a-faire.

LES PREUVES DE RAPPROCHEMENT SONT HETEROGENES (et c'est l'existant)
-------------------------------------------------------------------
Selon le flux, « ce mouvement a un document en face » se prouve differemment :
  - cheques/traites/aramex/virements -> cle bancaire presente dans un `Encaissement Paiement`
    (`pending.consumed_bank_keys`) ;
  - virements saisis a la main        -> reference dans le `reference_no` d'une Payment Entry
    (`pending.bank_refs_already_booked`) ;
  - depenses (declaration, CNSS...)   -> `cheque_no` d'un Journal Entry, ou reference bancaire
    citee dans son libelle (`expenses.lookup`) ;
  - versements d'especes              -> ecriture caisse -> banque du meme montant
    (`especes.find_journal_entries`).
On ne les unifie pas — on les interroge toutes, via un contexte charge une seule fois.

UNE REFERENCE `LD…` EST UN NUMERO DE CONTRAT, PAS UN NUMERO D'OPERATION
-----------------------------------------------------------------------
Toutes les echeances d'un meme leasing portent la MEME reference sur le releve. Chercher les
ecritures qui la citent en ramene donc des dizaines (31 pour LD2227700127, depuis 2024), et le
mouvement ressortait « a verifier : plusieurs ecritures citent cette reference ». C'etait une
FAUSSE ambiguite systematique : 20 groupes sur 23, soit 224 817 DT, etaient parfaitement
comptabilises.

La bonne unite de rapprochement n'est pas la ligne mais le GROUPE (reference, date) : la banque
eclate une echeance en plusieurs debits du meme jour (principal, profit, takaful, TVA, timbre),
dont la SOMME egale le decaissement porte par l'ecriture. Verifie au centime sur
ACC-JV-2026-00473 : 324,838 + 281,190 + 136,245 + 1 + 115,145 = 858,418.
Cf. `apparier_echeances`.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field

import frappe
from frappe.utils import flt, getdate

from bank_retenue_sync.bank import registry, rules as R

STATUT_IDENTIFIE = "Identifie"
# La piece existe mais elle est en BROUILLON : identifiee, PAS encore au grand livre. Statut
# distinct (demande utilisateur 2026-08-19) pour que la page montre ce qui attend une soumission.
STATUT_IDENTIFIE_BROUILLON = "Identifie non comptabilise"
STATUT_ORPHELIN = "Orphelin"
STATUT_IGNORE = "Ignore"
STATUT_A_VERIFIER = "A verifier"

# Raison posee quand la reference est citee par plusieurs ecritures. Nommee parce que
# `_resoudre_echeance` doit RECONNAITRE ce verdict pour le remplacer : sur une reference de
# contrat, la multiplicite n'est pas une ambiguite, c'est la normale.
RAISON_REFS_MULTIPLES = "plusieurs ecritures citent cette reference bancaire"

# Ecart de dates admis entre le prelevement et sa comptabilisation (cas reel : ecriture du 18/07
# pour un prelevement du 20/07).
FENETRE_ECHEANCE = 4


@dataclass
class Classification:
    cle: str
    date: object = None
    operation: str = ""
    reference: str = ""
    debit: float = 0.0
    credit: float = 0.0
    categorie: str = ""
    sous_categorie: str = ""
    regle: str = ""
    action: str = ""
    statut: str = STATUT_A_VERIFIER
    document_type: str = None
    document_name: str = None
    raison: str = ""
    numero: str = None
    groupe: str = None
    # 0 = aucun ecart mesure (pas de piece rattachee, ou montant inconnu). Les colonnes Currency
    # sont NOT NULL cote base, et 0 ne declenche aucune alerte : la valeur neutre convient.
    montant_document: float = 0.0
    ecart: float = 0.0
    arbitrage_cb: dict | None = None


@dataclass
class LinkContext:
    """Tous les index de rapprochement, charges UNE fois puis passes au classifieur.

    Entierement injectable : les tests construisent un contexte a la main et tournent sans base.
    """
    consumed: dict = field(default_factory=lambda: {"cheque": set(), "traite": set(),
                                                    "aramex": set(), "virement": set()})
    booked: dict = field(default_factory=dict)
    je_par_reference: dict = field(default_factory=dict)
    # {reference bancaire -> [Payment Entry]} citant la reference, quel que soit le compte :
    # un cheque impaye bascule sur « Chèques sans provision » cite le rejet et ne touche plus la
    # banque — sans cet index, le debit « Cheque repris » redeviendrait « a verifier » a chaque
    # reclassification (cf. encaissement/impayes.py).
    pe_par_reference: dict = field(default_factory=dict)
    # {cle bancaire -> montant repris} : une piece d'une remise revenue impayee a quitte le
    # compte bancaire, et sans elle le credit de la remise paraitrait incomplet.
    impayes_par_cle: dict = field(default_factory=dict)
    # {cle bancaire -> {"total", "pieces": [{piece, cheque, client, montant}]}} : le DETAIL des
    # impayes, pour que l'ecran dise QUEL cheque de QUEL client est revenu, pas seulement combien.
    impayes_detail: dict = field(default_factory=dict)
    cheque_no_index: dict = field(default_factory=dict)
    # Les cheques encore en PORTEFEUILLE (« Chèques - A&S », pas encore dans un encaissement) :
    # c'est parmi eux qu'on nomme celui qui manque a un bordereau credite plus que son
    # encaissement ne porte (cas reel 27/10/2026 : bordereau 09028865, 141 + 609 credites, seul
    # le cheque de 141 inscrit — le 609 etait le cheque WTS 0000061-BH, jamais saisi).
    portefeuille_cheques: list = field(default_factory=list)
    # Payment Entry soumises touchant le compte bancaire, dans les deux sens. Sans elles, un
    # reglement fournisseur (Payment Entry `Pay`, 154 sur Zitouna) ressort « orphelin » alors
    # qu'il est parfaitement saisi.
    pe_bancaires: list = field(default_factory=list)
    # Ecritures de journal touchant la banque, avec le CUMUL de leurs lignes bancaires (une
    # echeance de pret en porte deux). Vide = index non charge : `_resoudre_echeance` ne conclut
    # alors RIEN et retombe sur la resolution par reference.
    ecritures_bancaires: list = field(default_factory=list)
    # {(reference, date) -> appariement} calcule par `apparier_echeances`.
    echeances: dict = field(default_factory=dict)
    # TOUTES les pieces ERPNext touchant le compte bancaire (Journal Entry ET Payment Entry),
    # cumulees par piece. Sert au dernier recours symetrique `apparier_restants`, et c'est le
    # meme inventaire que celui du rapprochement inverse (cf. bank/ecarts.py).
    pieces: list = field(default_factory=list)
    je_finder: object = None          # especes.find_journal_entries(date, montant) -> list
    # {cle bancaire -> montant impute} : sert a mesurer l'ecart de paiement quand le mouvement est
    # rattache a un Encaissement Paiement, dont le total groupe plusieurs operations bancaires.
    montants_par_cle: dict = field(default_factory=dict)
    # {n° de bon de remise -> {"montant", "pieces"}} : les cheques d'un bordereau qui ne viennent pas
    # d'un client, passes par une ecriture banque / compte (pending.recettes_hors_client_par_cle).
    # Ils s'AJOUTENT a ce que l'encaissement porte : sans eux le bordereau « manque » a jamais.
    recettes_hors_client: dict = field(default_factory=dict)
    # Etat des Encaissement Paiement par cle bancaire (pending.etat_encaissements_par_cle) :
    # docs (flux -> cle -> nom), etats (nom -> docstatus + ecarts bloquants), montants_brouillon.
    # Demande utilisateur 2026-08-18 : le mouvement identifie doit dire PAR QUEL encaissement,
    # mentionner s'il est encore en brouillon, et signaler ses ecarts a resoudre.
    encaissements: dict = field(default_factory=dict)
    # Noms des Journal Entry encore en BROUILLON : une piece identifiee qui figure ici n'est pas
    # au grand livre -> statut « Identifie non comptabilise » (post-controle de classify_one).
    je_brouillons: set = field(default_factory=set)
    # {(flux, cle) -> somme des credits du RELEVE partageant cette cle}. Un bordereau peut etre
    # credite en PLUSIEURS fois (bon 90028275 : 67 + 135) : l'ecart d'un mouvement isole doit se
    # mesurer sur le GROUPE (somme banque vs somme pieces), pas ligne contre total — sinon la
    # page affichait -68 et -136 la ou l'ecart reel du bordereau est -1.
    banque_par_cle: dict = field(default_factory=dict)
    # {cle du mouvement -> {"pieces": [{doctype, name, docstatus, montant}], "motif", "par"}} :
    # les RATTACHEMENTS MANUELS (bouton « Rattacher » de la page, 06/10/2026). Ils priment sur
    # toute resolution automatique et leurs pieces sont retirees de l'appariement par montant.
    liens_manuels: dict = field(default_factory=dict)
    # {cle du mouvement -> {role, date, montant, numero, redebit}} : les debits de cheque emis
    # que la banque a ANNULES par un credit, et ces credits. Calcule par `apparier_annulations`.
    annulations: dict = field(default_factory=dict)
    # DEPENSE SAISIE SUR LA MAUVAISE BANQUE (16/12/2026, `bank/bascule`) :
    #   `corrections` {ecriture de correction -> piece corrigee} : une sortie de Zitouna qu'une depense saisie
    #     sur la BIAT portait, deplacee ici par une correction ; c'est la correction qui l'identifie ;
    #   `bascules` {cle du mouvement -> detection} : la piece de l'autre banque qui porte ce debit, sure (la
    #     correction se fera au prochain passage BIAT) ou par le seul montant (proposition, bouton « Basculer »).
    corrections: dict = field(default_factory=dict)
    bascules: dict = field(default_factory=dict)
    # {ecriture -> (debit, credit) sur les comptes de banque} pour les ecritures de `je_par_reference` :
    # une piece qui ne fait qu'entrer de l'argent n'explique pas une sortie (`_du_bon_sens`).
    # (0, 0) = aucune banque mouvementée. Clé absente = sens inconnu.
    je_sens_banque: dict = field(default_factory=dict)
    # Anciennes pièces des remises TPE uniquement. Sur un règlement CB, le nom
    # mémorisé peut venir d'une simple égalité de montant au passage précédent.
    pieces_cartes: dict = field(default_factory=dict)
    remises_tpe: dict = field(default_factory=dict)
    commissions_tpe: dict | None = None


def pieces_cartes(cles) -> dict:
    """Protéger les remises TPE déjà comptabilisées avant leur rapprochement.

    Ne pas figer une ancienne alerte une fois la pièce annulée ou supprimée.
    """
    if not cles:
        return {}
    rows = frappe.db.get_all(
        registry.DOCTYPE, filters={"name": ["in", list(cles)], "document_name": ["is", "set"]},
        fields=["name", "document_type", "document_name"], limit_page_length=0)
    out = {}
    for dt in registry.DOCTYPES_RATTACHABLES:
        noms = {r.document_name for r in rows if r.document_type == dt}
        if noms:
            actifs = set(frappe.get_all(dt, filters={"name": ["in", list(noms)], "docstatus": ["<", 2]},
                                        pluck="name"))
            out.update({r.name: (dt, r.document_name) for r in rows
                        if r.document_type == dt and r.document_name in actifs})
    return out


def _bascules_zitouna() -> tuple:
    """(corrections, bascules) pour la classification de Zitouna. Jamais bloquant."""
    try:
        from bank_retenue_sync.bank import bascule

        mouvements = bascule.charger_mouvements()
        pieces = bascule.charger_pieces(mouvements)
        corrections = {je: piece for piece, je in bascule.corrections_existantes().items()}
        bascules = {d["mouvement"]["cle"]: d for d in bascule.detecter(mouvements, pieces)
                    if d["mouvement"]["banque"] == bascule.ZITOUNA}
        return corrections, bascules
    except Exception:
        frappe.log_error(title="Zitouna : corrections de banque", message=frappe.get_traceback())
        return {}, {}


def build_context(movements: list, date_from=None, date_to=None) -> LinkContext:
    """Charge les index depuis la base. Un seul passage par run."""
    from bank_retenue_sync.bank import tpe_zitouna
    from bank_retenue_sync.encaissement import especes, pending
    from bank_retenue_sync.expenses import lookup

    refs = [m.get("reference") for m in (movements or []) if m.get("reference")]
    # Les NUMEROS extraits du libelle (n° de cheque) rejoignent les references bancaires dans le
    # meme index : certains reglements ne sont pas des Payment Entry mais de simples ecritures de
    # journal, qui portent le numero dans leur remarque — cas reels « Achat quincaillerie …
    # Chq N° 4000969 bq Zitouna » et « Vidange voiture CHERY Chq N° 4001008-Bq Zitouna ».
    # Sans eux, ces reglements restaient introuvables des deux cotes.
    banque_par_cle = {}
    for m in (movements or []):
        rule = R.find_rule(m)
        numero = R.extract_numero(rule, m) if rule else None
        if numero:
            refs.append(numero)
        if rule is not None and rule.flux:
            cle = _cle_bancaire(rule, m, numero)
            if cle:
                k = (rule.flux, cle)
                banque_par_cle[k] = round(
                    banque_par_cle.get(k, 0.0)
                    + (flt(m.get("credit"), 3) or flt(m.get("debit"), 3)), 3)
    dates = [m["date"] for m in (movements or []) if m.get("date")]
    date_from = date_from or (min(dates) if dates else None)
    date_to = date_to or (max(dates) if dates else None)
    # MARGE AMONT sur les index de PIECES : les operations du bord de fenetre ont leurs pieces
    # datees AVANT le premier mouvement du registre (salaires du 31/03 debites le 01/04,
    # honoraire du 25/03 vire le 02/04). Sans elle, chaque debut de registre fabrique des
    # orphelins artificiels — constate en reel au passage du registre a « depuis le 01/04 ».
    from datetime import timedelta
    pieces_from = (getdate(date_from) - timedelta(days=45)) if date_from else None

    cheque_index = lookup.cheque_no_index(pieces_from, date_to)
    _impayes = pending.impayes_par_cle_bancaire()
    corrections, bascules = _bascules_zitouna()
    je_par_reference = _sans_ecritures_de_frais(
        lookup.journal_entries_by_bank_reference(refs, pieces_from, date_to), cheque_index)
    return LinkContext(
        remises_tpe=tpe_zitouna.fiches() if any(R.is_remise_tpe(m) for m in movements or []) else {},
        corrections=corrections,
        bascules=bascules,
        consumed=pending.consumed_bank_keys(),
        booked=pending.bank_refs_already_booked(refs),
        je_par_reference=je_par_reference,
        je_sens_banque=lookup.sens_bancaire_des_ecritures(
            {n for noms in je_par_reference.values() for n in noms}),
        cheque_no_index=cheque_index,
        pe_par_reference=lookup.payment_entries_by_bank_reference(refs),
        pe_bancaires=lookup.payment_entries_bancaires(pieces_from, date_to),
        ecritures_bancaires=lookup.ecritures_bancaires_cumulees(pieces_from, date_to),
        pieces=lookup.pieces_bancaires(pieces_from, date_to),
        je_finder=especes.find_journal_entries,
        montants_par_cle=pending.montants_par_cle_bancaire(),
        recettes_hors_client=pending.recettes_hors_client_par_cle(),
        impayes_par_cle={c: e["total"] for c, e in _impayes.items()},
        impayes_detail=_impayes,
        encaissements=pending.etat_encaissements_par_cle(),
        portefeuille_cheques=pending.get_pending_cheques(),
        je_brouillons=set(frappe.get_all("Journal Entry", filters={"docstatus": 0},
                                         pluck="name")),
        banque_par_cle=banque_par_cle,
        liens_manuels=liens_manuels_enrichis(registry.liens_manuels()),
        pieces_cartes=pieces_cartes([m["cle"] for m in (movements or []) if m.get("cle") and R.is_remise_tpe(m)]),
    )


def montant_oriente(debit, credit, sens=None):
    """Ce qu'une ecriture fait passer par la banque, VU DU MOUVEMENT. Fonction pure.

    Sans `sens` : la valeur absolue (comportement historique). Avec le sens du mouvement, le
    montant est SIGNE : une ecriture qui va dans le sens du mouvement compte positif, une
    ecriture qui le CORRIGE compte negatif. C'est ce qui permet a un rattachement manuel de
    porter l'ecriture d'origine ET son correctif — cas reel du 30/10/2026 : cheque 4001056,
    4 841,000 comptabilises, 841,100 debites par la banque (erreur de saisie bancaire) ; le
    manque est reporte en credit fournisseur par une ecriture Dr banque / Cr fournisseur de
    3 999,900, et les deux pieces font ensemble 841,100 = le releve, ecart nul."""
    debit, credit = flt(debit, 3), flt(credit, 3)
    if sens == "Debit":
        return round(credit - debit, 3)      # sortie d'argent : la banque est creditee
    if sens == "Credit":
        return round(debit - credit, 3)
    return round(abs(debit - credit), 3)


def _montant_bancaire(doctype: str, name: str, sens: str = None):
    """Ce que la piece fait passer par la banque : cumul de ses lignes sur le compte bancaire
    (une ecriture, oriente par `sens` quand il est donne — cf. `montant_oriente`), montant paye
    (un paiement). Une ecriture qui ne touche pas la banque rend son total : le rattachement
    est un choix humain, on mesure quand meme l'ecart."""
    from bank_retenue_sync.encaissement.pending import BANK_ACCOUNT

    if doctype == "Payment Entry":
        return flt(frappe.db.get_value(doctype, name, "paid_amount"), 3)
    r = frappe.db.sql("""select sum(debit_in_account_currency), sum(credit_in_account_currency)
                         from `tabJournal Entry Account` where parent = %s and account = %s""",
                      (name, BANK_ACCOUNT))
    debit, credit = (flt(r[0][0], 3), flt(r[0][1], 3)) if r else (0.0, 0.0)
    if debit or credit:
        return montant_oriente(debit, credit, sens)
    return flt(frappe.db.get_value(doctype, name, "total_debit"), 3)


def liens_manuels_enrichis(liens: dict) -> dict:
    """Ajoute a chaque piece rattachee son etat (docstatus, None = supprimee) et son montant."""
    out = {}
    for cle, lien in (liens or {}).items():
        # Le sens du mouvement oriente le montant de chaque piece (cf. `montant_oriente`).
        sens = frappe.db.get_value(registry.DOCTYPE, cle, "sens")
        pieces = []
        for p in lien.get("pieces") or []:
            docstatus = frappe.db.get_value(p["doctype"], p["name"], "docstatus")
            pieces.append(dict(p, docstatus=docstatus,
                               montant=(_montant_bancaire(p["doctype"], p["name"], sens)
                                        if docstatus is not None else None)))
        out[cle] = dict(lien, pieces=pieces)
    return out


def _sans_ecritures_de_frais(index: dict, cheque_no_index: dict) -> dict:
    """Retire les ecritures MENSUELLES de frais de l'index par reference bancaire.

    FAUSSE AMBIGUITE SYSTEMATIQUE, de la meme famille que celle des references de contrat `LD…`.
    L'ecriture mensuelle de frais liste dans sa remarque les references de toutes les commissions
    du mois (« Réf. banque CHG…, FT2618214DY4, … »). Or une commission porte LA MEME REFERENCE
    que l'operation qui l'a generee. Chercher qui cite `FT2618214DY4` ramenait donc deux
    ecritures — le salaire et le cumul de frais — et le mouvement ressortait « plusieurs
    ecritures citent cette reference » alors qu'il etait parfaitement comptabilise.
    Cas reel : les 4 salaires de juillet et la facture Aramex, 6 305 DT declares non rapproches.

    Une ecriture de frais n'identifie JAMAIS une operation par sa reference : le lien d'un frais
    a son cumul passe par `_frais_du_mois` (index des `cheque_no`), pas par ici.
    """
    from bank_retenue_sync.expenses import fees

    frais = {nom for cle, nom in (cheque_no_index or {}).items()
             if str(cle).startswith(fees.PREFIXE_MENSUEL)}
    if not frais:
        return index
    out = {}
    for ref, noms in (index or {}).items():
        restants = [n for n in noms if n not in frais]
        if restants:
            out[ref] = restants
    return out


# ------------------------------------------------------------------ resolution par flux

def _cle_bancaire(rule, m, numero):
    """Cle qu'un `Encaissement Paiement` porterait pour ce mouvement, selon le flux.

    Conventions verifiees sur les saisies historiques (cf. pending.consumed_bank_keys) :
    le flux cheque indexe le n° de BON de remise, les autres la reference bancaire.
    """
    if rule.flux == "cheque":
        return numero
    if rule.flux in ("traite", "aramex", "virement"):
        return (m.get("reference") or "").strip()
    return None


def _pieces_de(booked, ref):
    """Les pieces {name, party} derriere une reference de `booked` — [] si l'appelant
    a fourni un simple set (anciens tests / appels)."""
    if isinstance(booked, dict):
        return booked.get(ref) or []
    return []


def _mesurer_ecart(ctx: Classification, m: dict, montant_document):
    """Ecart entre ce que la BANQUE a verse et ce qui a ete COMPTABILISE pour la meme operation.

    Convention de signe : positif = la banque a credite plus que la piece ; negatif = la piece
    porte plus que ce que la banque a verse (cas d'un montant de cheque mal saisi).

    On ne juge pas ici : la valeur est posee, c'est la page qui la signale au-dela du seuil. Un
    ecart d'environ 1 DT sur un VIREMENT est un frais preleve a la source ; sur un CHEQUE, rien
    n'est preleve sur le montant (la commission est debitee en ligne distincte), donc le meme
    ecart y traduit une erreur de saisie.
    """
    if montant_document is None:
        return
    banque = round(flt(m.get("credit"), 3) or flt(m.get("debit"), 3), 3)
    ctx.montant_document = round(flt(montant_document), 3)
    ctx.ecart = round(banque - ctx.montant_document, 3)


def _expliquer_manque(ctx: Classification, rule, cle: str, context: LinkContext) -> None:
    """La banque a credite PLUS que l'encaissement ne porte : un cheque du bordereau n'y est pas.

    Jusqu'ici la ligne restait « Identifie » avec un ecart muet (+609 sur le bordereau 09028865
    le 27/10/2026), et l'utilisateur ne voyait pas QUEL cheque manquait. Au-dela de la
    tolerance, la ligne passe A VERIFIER et la raison nomme le ou les cheques en portefeuille du
    montant manquant, avec le document ou les inscrire. Fonction pure."""
    from bank_retenue_sync.bank import ecarts as E

    if rule.flux not in ("cheque", "traite") or ctx.statut != STATUT_IDENTIFIE:
        return
    ecart = flt(ctx.ecart, 3)
    if ecart <= E.tolerance(flt(ctx.montant_document) or ecart):
        return
    ctx.statut = STATUT_A_VERIFIER
    tete = ("bordereau %s : la banque a crédité %s pour %s inscrits à l'encaissement %s — il manque %s"
            % (cle, flt(flt(ctx.montant_document) + ecart, 3), flt(ctx.montant_document, 3),
               ctx.document_name or "", ecart))
    candidats = [p for p in (context.portefeuille_cheques or [])
                 if abs(flt(p.get("paid_amount"), 3) - ecart) < 0.0005]
    if candidats:
        noms = " ; ".join("%s n° %s (%s)" % (p.get("party") or "?", p.get("reference_no") or "?", p.get("name"))
                          for p in candidats[:4])
        texte = "%s — chèque(s) en portefeuille de ce montant : %s → à ajouter à l'encaissement" % (tete, noms)
    else:
        texte = "%s — aucun chèque de ce montant en portefeuille : chèque jamais saisi ?" % tete
    # Un impaye partiel a deja explique une part de l'ecart (`_expliquer_impaye`) : on garde son
    # mot (quel cheque est revenu), le manque restant vient apres.
    ctx.raison = (ctx.raison + " — " + texte) if ctx.raison else texte


def _resoudre_flux(rule, m, numero, ctx: Classification, context: LinkContext):
    """Statut d'un mouvement pris en charge par un flux d'encaissement deja code."""
    cle = _cle_bancaire(rule, m, numero)
    if cle and cle in (context.consumed.get(rule.flux) or set()):
        ctx.statut = STATUT_IDENTIFIE
        ctx.document_type = "Encaissement Paiement"
        ctx.raison = ""
        enc = context.encaissements or {}
        nom = ((enc.get("docs") or {}).get(rule.flux) or {}).get(cle)
        ctx.document_name = nom
        montant = (context.montants_par_cle or {}).get(cle)
        etat = (enc.get("etats") or {}).get(nom) if nom else None
        if etat and etat.get("docstatus") == 0:
            # BROUILLON : rien n'est encore poste sur le compte bancaire — le montant vient des
            # lignes du brouillon lui-meme, et l'utilisateur doit savoir qu'une soumission reste
            # a faire (voire des ecarts a resoudre avant elle).
            ctx.statut = STATUT_IDENTIFIE_BROUILLON
            if montant is None:
                montant = ((enc.get("montants_brouillon") or {})
                           .get(rule.flux) or {}).get(cle)
            n_ecarts = etat.get("ecarts_bloquants") or 0
            if n_ecarts:
                ctx.raison = ("encaissement en BROUILLON avec {0} écart(s) à résoudre — "
                              "soumission bloquée".format(n_ecarts))
            else:
                ctx.raison = "encaissement en brouillon — à soumettre"
        # UNE REMISE ENTIEREMENT REVENUE IMPAYEE N'A AUCUNE PIECE SUR LE COMPTE BANCAIRE.
        # `montant` reste alors None, `_mesurer_ecart` renonce, et la ligne s'affichait muette :
        # ni comptabilise, ni ecart, ni explication — alors que le credit de la banque a bien ete
        # repris (cas reel du bordereau 90028531, 380 DT, seul cheque revenu impaye le
        # 16/09/2026). Zero comptabilise EST une information : l'ecart vaut tout le credit, et
        # `_expliquer_impaye` le solde juste apres en nommant le cheque et son client.
        if montant is None and flt((context.impayes_par_cle or {}).get(cle)):
            montant = 0.0

        # UN CHEQUE DU BORDEREAU QUI NE VIENT PAS D'UN CLIENT (remboursement d'assurance, 25/12/2026)
        # n'a pas de paiement : son ecriture banque / compte complete ce que l'encaissement porte,
        # en brouillon comme une fois soumis.
        if rule.flux == "cheque":
            hors = flt(((context.recettes_hors_client or {}).get(cle) or {}).get("montant"), 3)
            if hors:
                montant = round(flt(montant) + hors, 3)

        # Plusieurs credits peuvent partager la cle (bordereau credite en deux fois) : l'ecart
        # se mesure alors somme banque vs somme pieces — le meme pour chaque ligne du groupe.
        banque_groupe = (context.banque_par_cle or {}).get((rule.flux, cle))
        if montant is not None and banque_groupe is not None:
            ctx.montant_document = round(flt(montant), 3)
            ctx.ecart = round(flt(banque_groupe) - ctx.montant_document, 3)
        else:
            _mesurer_ecart(ctx, m, montant)
        _expliquer_impaye(ctx, cle, context)
        _expliquer_manque(ctx, rule, cle, context)
        return

    ref = (m.get("reference") or "").strip()
    if ref and ref in context.booked:
        ctx.statut = STATUT_IDENTIFIE
        ctx.document_type = "Payment Entry"
        # La piece et son client S'AFFICHENT : « une PE existe » sans dire laquelle
        # obligeait a fouiller la base a la main (constat utilisateur 28/08/2026).
        pieces = _pieces_de(context.booked, ref)
        if pieces:
            ctx.document_name = pieces[0]["name"]
        qui = ", ".join(filter(None, (p.get("party") for p in pieces))) or ""
        ctx.raison = ("saisi hors du flux automatique%s : l'argent est en banque, "
                      "mais le compte d'attente d'origine peut rester ouvert"
                      % ((" — " + qui) if qui else ""))
        if len(pieces) > 1:
            ctx.raison += " (%d pièces portent cette référence)" % len(pieces)
        return

    # Ecarts qu'aucun brouillon ne porte (cf. encaissement/ecarts.SANS_BROUILLON) : c'est ICI,
    # sur la ligne du depot, qu'ils doivent se lire — pas sur un lot voisin.
    sans = ((context.encaissements or {}).get("sans_brouillon") or {}).get((rule.flux, cle)) if cle else None
    if sans:
        ctx.statut = STATUT_ORPHELIN
        ctx.raison = _texte_sans_brouillon(sans)
        return

    if rule.flux == "especes" and context.je_finder:
        montant = round(m.get("credit") or 0.0, 3)
        candidats = context.je_finder(m.get("date"), montant) or []
        if len(candidats) == 1:
            brouillon = candidats[0].get("docstatus") == 0
            ctx.statut = STATUT_IDENTIFIE_BROUILLON if brouillon else STATUT_IDENTIFIE
            ctx.document_type = "Journal Entry"
            ctx.document_name = candidats[0]["name"]
            if brouillon:
                ctx.raison = "écriture en brouillon — à soumettre"
            return
        if len(candidats) > 1:
            # Deux depots du meme montant dans la fenetre : le montant ne tranche pas, mais une
            # ANNOTATION le peut — si UNE seule candidate cite la reference bancaire du
            # mouvement (« Ref : TT... », posee par especes.annotate ou a la main), c'est elle.
            # Cas reel : les deux transferts de 20 000 du 06/05 (recette / compte associe).
            from bank_retenue_sync.encaissement import especes as _esp
            citants = [c for c in candidats if _esp._reference_presente(c, ref)]
            if len(citants) == 1:
                ctx.statut = STATUT_IDENTIFIE_BROUILLON if citants[0].get("docstatus") == 0 \
                    else STATUT_IDENTIFIE
                ctx.document_type = "Journal Entry"
                ctx.document_name = citants[0]["name"]
                ctx.raison = "" if citants[0].get("docstatus") != 0 \
                    else "écriture en brouillon — à soumettre"
                return
            ctx.statut = STATUT_A_VERIFIER
            ctx.raison = "plusieurs ecritures caisse -> banque du meme montant : non tranche"
            return
        ctx.statut = STATUT_ORPHELIN
        ctx.raison = "versement d'especes sans ecriture de caisse correspondante"
        return

    if rule.flux in ("declaration", "cnss"):
        _resoudre_journal(rule, m, ctx, context,
                          absent="prelevement detecte, ecriture non encore creee")
        return

    ctx.statut = STATUT_ORPHELIN
    ctx.raison = "%s non rapproche%s" % (rule.label.lower(),
                                         "" if numero else " (aucun n° dans le libelle)")


def _texte_sans_brouillon(ecarts) -> str:
    """« chèque 9416698 de Ste BIO AQUA (3000.0) absent d'ERPNext : saisir le paiement, … ».

    Le depot attend une piece que personne n'a saisie : pour la saisir il faut le numero, le
    client et le montant, lus sur la remise (demande utilisateur 22/10/2026).
    """
    quoi = {"cheque": "chèque", "traite": "traite", "aramex": "envoi Aramex"}
    absents, autres = [], []
    for e in ecarts[:3]:
        bout = "%s %s" % (quoi.get(e.get("flux"), "pièce"), e.get("suivi") or "?")
        if e.get("client"):
            bout += " de %s" % e["client"]
        if e.get("montant_advice"):
            bout += " (%s)" % flt(e["montant_advice"], 3)
        if e.get("type_ecart") == "Sans pièce":
            absents.append(bout)
        else:
            autres.append("%s : %s" % (bout, (e.get("type_ecart") or "écart").lower()))
    if len(ecarts) > 3:
        autres.append("+ %d autre(s)" % (len(ecarts) - 3))
    morceaux = []
    if absents:
        morceaux.append("%s absent%s d'ERPNext : saisir le paiement, l'encaissement sera créé au "
                        "passage suivant" % (" ; ".join(absents), "s" if len(absents) > 1 else ""))
    if autres:
        morceaux.append(" ; ".join(autres))
    return " — ".join(morceaux)


def _texte_impaye(context: LinkContext, cle: str) -> str:
    """« chèque 4000608 de CFP (3 800,982) revenu impayé, sorti de la banque ».

    Le montant seul ne permet pas d'agir : pour rappeler le client il faut son nom et le
    numero du cheque, et c'est a l'ecran qu'on les lit (demande utilisateur 17/09/2026).
    """
    pieces = ((getattr(context, "impayes_detail", None) or {}).get(cle) or {}).get("pieces") or []
    morceaux = []
    for p in pieces[:3]:
        bout = "chèque %s" % p.get("cheque") if p.get("cheque") else "pièce"
        if p.get("client"):
            bout += " de %s" % p["client"]
        if p.get("montant"):
            bout += " (%s)" % flt(p["montant"], 3)
        morceaux.append(bout)
    if len(pieces) > 3:
        morceaux.append("+ %d autre(s)" % (len(pieces) - 3))
    if not morceaux:
        return "pièce revenue impayée, sortie de la banque"
    return "%s revenu%s impayé%s, sorti%s de la banque" % (
        " ; ".join(morceaux), "s" if len(pieces) > 1 else "", "s" if len(pieces) > 1 else "",
        "s" if len(pieces) > 1 else "")


def _expliquer_impaye(ctx: Classification, cle: str, context: LinkContext) -> bool:
    """Un ecart du a une piece REVENUE IMPAYEE n'est pas un manque : il s'explique et se solde.

    Le paiement d'un cheque revenu impaye quitte le compte bancaire (cf. encaissement/impayes) :
    la somme comptabilisee pour sa remise baisse d'autant et le credit paraitrait incomplet, en
    rouge, alors que la banque a bien reprise cette somme — et que le debit « Cheque repris » qui
    la porte est identifie de son cote. On remet donc le montant repris dans le comptabilise, ce
    qui ramene l'ecart a zero, et on le DIT : « … dont X repris (cheque impaye) ».

    N'agit que s'il y a un ecart et un impaye sur cette cle. -> True si l'ecart a ete explique.
    """
    repris = flt((getattr(context, "impayes_par_cle", None) or {}).get(cle), 3)
    if not repris or not flt(ctx.ecart, 3):
        return False
    ctx.montant_document = round(flt(ctx.montant_document) + repris, 3)
    ctx.ecart = round(flt(ctx.ecart) - repris, 3)
    mention = ("dont %s repris : %s" % (repris, _texte_impaye(context, cle)))
    # `str.capitalize()` aurait mis TOUT le reste en minuscules : depuis que la mention porte
    # le nom du client et le n° du chèque, elle rendait « Hassin Abellatif » en « hassin
    # abellatif ». On ne touche donc que la première lettre.
    ctx.raison = ("%s ; %s" % (ctx.raison, mention)) if ctx.raison \
        else (mention[:1].upper() + mention[1:])
    return True


def _du_bon_sens(noms, m: dict, context: LinkContext) -> list:
    """Les ecritures citant la reference qui PEUVENT expliquer ce mouvement. Pur.

    ⚠️ CITER LA REFERENCE NE SUFFIT PAS. Le credit « DEBLOCAGE HAMECH JEDYA IJARA HJLD2635200082 » se
    comptabilise par une ecriture dont la remarque reprend ce libelle — donc « LD2635200082 », la
    reference des six debits du premier loyer preleves le meme jour (18/12/2026). Ces debits
    ressortaient « Identifié » sur l'ecriture du deblocage, qui fait ENTRER 70 000 en banque, et le
    premier loyer n'etait plus reclame. Une ecriture qui ne fait qu'entrer de l'argent en banque
    n'est jamais la piece d'un debit du releve ; une qui ne fait qu'en sortir, jamais celle d'un credit.
    Une écriture sans mouvement bancaire ne justifie pas un débit, même si sa remarque cite
    le chèque. On garde les virements entre banques et les sens inconnus (brouillon bancaire,
    index non chargé). Les références utilisées pour les encaissements restent disponibles."""
    sens = getattr(context, "je_sens_banque", None) or {}
    if not sens or not noms:
        return list(noms or [])
    sortie = flt(m.get("debit"), 3) > 0
    gardes = []
    for nom in noms:
        if nom not in sens:
            gardes.append(nom)
            continue
        entre, sort = sens[nom]
        if sortie and not sort:
            continue
        if not sortie and sort > 0 and not entre:
            continue
        gardes.append(nom)
    return gardes


def _resoudre_journal(rule, m, ctx: Classification, context: LinkContext, absent: str = None):
    """Statut d'un mouvement cense correspondre a une piece comptable.

    On interroge TROIS sources avant de conclure a l'orphelin — une seule ne suffit pas :
      1. une ecriture de journal citant la reference bancaire ;
      2. une reference deja portee par une Payment Entry (`pending.bank_refs_already_booked`) ;
      3. une Payment Entry appariee par reference, montant ou montant approchant.
    La 3e est indispensable : les reglements fournisseurs sont des Payment Entry, pas des
    ecritures de journal, et leurs references sont saisies a la main donc parfois fautives.
    """
    from bank_retenue_sync.expenses import lookup

    ref = (m.get("reference") or "").strip().upper()
    noms = _du_bon_sens(context.je_par_reference.get(ref) or [], m, context)
    correction = next((n for n in noms if n in (context.corrections or {})), None)
    if correction:
        # Depense saisie sur la BIAT, payee par Zitouna : la correction de banque porte ce debit.
        ctx.statut = STATUT_IDENTIFIE
        ctx.document_type = "Journal Entry"
        ctx.document_name = correction
        ctx.raison = ("la dépense %s avait été saisie sur la BIAT ; %s déplace son paiement sur Zitouna"
                      % (context.corrections[correction], correction))
        return
    bascule = (context.bascules or {}).get(ctx.cle)
    if bascule and bascule["mode"] == "sure":
        # Une piece de la BIAT cite la reference de ce debit de Zitouna : elle est sur la mauvaise banque.
        piece = bascule["piece"]
        ctx.statut = STATUT_A_VERIFIER
        ctx.document_type = piece["doctype"]
        ctx.document_name = piece["name"]
        ctx.raison = ("payé par Zitouna mais saisi sur la %s (%s) : l’écriture de correction se fait au "
                      "prochain passage de la BIAT" % (piece["banque"], piece["name"]))
        return
    if noms:
        ctx.statut = STATUT_IDENTIFIE
        ctx.document_type = "Journal Entry"
        ctx.document_name = noms[0]
        if len(noms) > 1:
            # Plusieurs ecritures pour un prelevement : valables si elles font ensemble le montant.
            montants = {e["voucher_no"]: e["montant"] for e in (context.ecritures_bancaires or [])}
            groupe = ecritures_complementaires(
                noms, montants, round(flt(m.get("debit"), 3) or flt(m.get("credit"), 3), 3))
            if groupe:
                _mesurer_ecart(ctx, m, groupe["montant"])
                ctx.raison = _texte_pieces(groupe)
            else:
                ctx.statut = STATUT_A_VERIFIER
                ctx.raison = "%s : %s" % (RAISON_REFS_MULTIPLES, ", ".join(noms[:4]))
        return

    pe, mode, ecart = lookup.apparier_payment_entry(m, context.pe_bancaires or [])
    if pe:
        ctx.document_type = "Payment Entry"
        ctx.document_name = pe["name"]
        # La piece est connue : on pose son montant et l'ecart, quel que soit le mode
        # d'appariement. Un appariement par reference EXACTE peut lui aussi cacher un ecart.
        _mesurer_ecart(ctx, m, pe.get("paid_amount"))
        if mode == "approchant":
            # Ecart entre la piece et le releve : identifie, mais le montant merite un oeil.
            ctx.statut = STATUT_A_VERIFIER
            ctx.raison = ("apparie a %s (%s) par le montant, avec un ecart de %s : "
                          "reference bancaire non concordante" % (pe["name"], pe.get("party"), ecart))
        else:
            ctx.statut = STATUT_IDENTIFIE
            ctx.raison = ("apparie par le montant : la reference bancaire saisie ne correspond pas"
                          if mode == "montant" else "")
        return

    if ref and ref in (context.booked or {}):
        ctx.statut = STATUT_IDENTIFIE
        ctx.document_type = "Payment Entry"
        pieces = _pieces_de(context.booked, ref)
        if pieces:
            ctx.document_name = pieces[0]["name"]
        qui = ", ".join(filter(None, (p.get("party") for p in pieces))) or ""
        ctx.raison = "reference deja portee par une Payment Entry" + \
            ((" — " + qui) if qui else "")
        return

    if bascule and bascule["mode"] == "montant":
        # Rien sur Zitouna, mais une piece de la BIAT a ce montant et n'est jamais sortie de la BIAT.
        from bank_retenue_sync.bank import bascule as B

        candidats = bascule.get("candidats") or []
        ctx.statut = STATUT_A_VERIFIER
        ctx.raison = B.texte_proposition(bascule)
        if len(candidats) == 1:
            ctx.document_type = candidats[0]["doctype"]
            ctx.document_name = candidats[0]["name"]
        return

    ctx.statut = STATUT_ORPHELIN
    ctx.raison = absent or "regle applicable : l'ecriture peut etre creee"


# ------------------------------------------------- rapprochement par groupe (echeances)

def _jour(m: dict) -> str:
    d = m.get("date")
    return d.strftime("%d-%m-%Y") if hasattr(d, "strftime") else str(d)


def cle_echeance(m: dict) -> tuple:
    """Unite de rapprochement d'une echeance : (reference de contrat, jour du prelevement)."""
    return ((m.get("reference") or "").strip().upper(), _jour(m))


def _tolerance_echeance(montant: float) -> float:
    """Meme convention que `allocation.tolerance` : plancher 1 DT, 0,5 %, plafond 10 DT.

    Le plancher n'est pas theorique — le leasing FIAT LD2227700127 est saisi chaque mois a
    1 196,957 alors que la banque preleve 1 197,957 : le droit de timbre de 1 DT est omis.
    L'ecriture doit etre RETROUVEE malgre cet ecart, et l'ecart signale, pas absorbe.
    """
    return min(max(1.0, 0.005 * abs(montant)), 10.0)


def apparier_echeances(movements: list, context: LinkContext, rules=None) -> dict:
    """{(reference, jour) -> {voucher, montant, ecart, nb, total}} pour les groupes d'echeance.

    Deux passes, de la plus sure a la plus permissive — l'ordre compte, car le montant seul
    confondrait deux operations voisines :
      1. l'ecriture CITE la reference du contrat (index `je_par_reference`) : le lien est
         explicite, on admet alors l'ecart de tolerance ;
      2. aucune ecriture ne la cite : on n'accepte qu'un montant EXACT (5 millimes), dans la
         fenetre de dates. C'est le cas des acomptes de financement, dont les ecritures portent
         un libelle metier (« Avance Cenntro Logistar 100 ») sans reference bancaire.

    Une ecriture n'est consommee QU'UNE FOIS : sans cela, le blocage de provision et l'acompte
    du meme montant se rattacheraient tous deux a la meme piece.
    """
    ecritures = list(context.ecritures_bancaires or [])
    if not ecritures:
        return {}

    groupes: dict = {}
    for m in (movements or []):
        rule = R.find_rule(m, rules)
        if not rule or rule.groupe != "echeance":
            continue
        g = groupes.setdefault(cle_echeance(m), {"total": 0.0, "nb": 0, "date": m.get("date"),
                                                 "lc": False})
        g["total"] = round(g["total"] + flt(m.get("debit"), 3) + flt(m.get("credit"), 3), 3)
        g["nb"] += 1
        # Un groupe qui contient une commission de LC est une operation de LC : ses TVA aussi.
        if rule.categorie == R.CATEGORIE_LC:
            g["lc"] = True

    consommees: set = set()
    out: dict = {}
    # Ordre deterministe (date puis reference) : le resultat ne doit pas dependre de l'ordre
    # d'arrivee des mouvements dans l'export.
    for cle in sorted(groupes, key=lambda k: (str(groupes[k]["date"]), k[0])):
        g = groupes[cle]
        ref, total = cle[0], g["total"]
        jour = getdate(g["date"]) if g.get("date") else None
        if not jour or not total:
            continue
        cites = set((context.je_par_reference or {}).get(ref) or [])
        proches = [e for e in ecritures if e["voucher_no"] not in consommees
                   and abs((getdate(e["posting_date"]) - jour).days) <= FENETRE_ECHEANCE]

        candidats = [e for e in proches if e["voucher_no"] in cites
                     and abs(e["montant"] - total) <= _tolerance_echeance(total)]
        if not candidats:
            candidats = [e for e in proches if abs(e["montant"] - total) < 0.005]

        # Les groupes SANS piece figurent aussi au resultat : `_resoudre_echeance` a besoin de
        # leur taille pour distinguer une echeance manquante d'un composant isole.
        best = None
        if candidats:
            # Le meilleur : ecart minimal, puis date la plus proche, puis nom — jamais le hasard.
            best = min(candidats, key=lambda e: (round(abs(e["montant"] - total), 3),
                                                 abs((getdate(e["posting_date"]) - jour).days),
                                                 e["voucher_no"]))
            consommees.add(best["voucher_no"])
        out[cle] = {"voucher": best["voucher_no"] if best else None,
                    "montant": best["montant"] if best else 0.0,
                    "ecart": round(total - best["montant"], 3) if best else 0.0,
                    "nb": g["nb"], "total": total, "lc": g.get("lc", False)}
    return out


def _resoudre_echeance(rule, m, ctx: Classification, context: LinkContext):
    """Statut d'une ligne appartenant a un groupe d'echeance."""
    cle = cle_echeance(m)
    ap = (context.echeances or {}).get(cle)

    # Un composant SEUL dans son groupe n'est pas une echeance : c'est une TVA sur commission
    # bancaire (references 'CHG…'). L'annoncer « echeance non comptabilisee » serait faux, et lui
    # poser une cle de groupe le ferait passer pour le fragment d'une operation qui n'existe pas.
    if rule.composant and (ap is None or ap["nb"] == 1):
        # TVA ou timbre sur commission bancaire : ils entrent dans le cumul MENSUEL des frais.
        je = _frais_du_mois(m, context)
        if je:
            ctx.statut = STATUT_IDENTIFIE
            ctx.document_type = "Journal Entry"
            ctx.document_name = je
            ctx.raison = ""
            return
        _resoudre_journal(rule, m, ctx, context)
        return

    ctx.groupe = "echeance-%s-%s" % cle
    if ap and ap.get("lc"):
        # Operation de lettre de credit (commissions + TVA de meme reference) : la categorie du
        # groupe s'impose a chaque ligne, TVA comprise, et le groupe se nomme comme tel.
        ctx.categorie = R.CATEGORIE_LC
        ctx.groupe = "lc-%s-%s" % cle
        if not ap["voucher"]:
            ctx.statut = STATUT_ORPHELIN
            ctx.document_type = None
            ctx.document_name = None
            ctx.raison = ("frais de lettre de crédit non affectés (%s lignes, %s) : choisissez le "
                          "fournisseur avec « Affecter à un fournisseur (LC) »" % (ap["nb"], ap["total"]))
            return
    if ap and ap["voucher"]:
        ctx.document_type = "Journal Entry"
        ctx.document_name = ap["voucher"]
        # L'ecart porte sur le GROUPE, pas sur la ligne. Le reporter sur chacune des N lignes le
        # multiplierait par N dans toute somme : il reste dans la raison, et les colonnes
        # numeriques ne sont renseignees que sur un groupe d'une seule ligne.
        if ap["nb"] == 1:
            _mesurer_ecart(ctx, m, ap["montant"])
        if abs(ap["ecart"]) < 0.005:
            ctx.statut = STATUT_IDENTIFIE
            ctx.raison = ""
        else:
            ctx.statut = STATUT_A_VERIFIER
            ctx.raison = ("echeance de %s lignes, total banque %s : l'ecriture %s n'en porte "
                          "que %s, ecart de %s" % (ap["nb"], ap["total"], ap["voucher"],
                                                   ap["montant"], ap["ecart"]))
            # L'ecart porte sur le GROUPE : on le passe explicitement, les colonnes de la ligne
            # restant vides pour ne pas le compter N fois.
            _absorber_ecart(ctx, m, context, ecart=ap["ecart"], montant=ap["total"])
        return

    _resoudre_journal(rule, m, ctx, context)
    # La multiplicite des ecritures n'a AUCUN sens sur une reference de contrat : toutes les
    # echeances la citent. Si le groupe n'a trouve aucune piece alors que l'index etait charge,
    # c'est que l'echeance n'est pas comptabilisee — on le dit, au lieu de laisser croire a un
    # doute d'appariement.
    if context.ecritures_bancaires and ctx.raison.startswith(RAISON_REFS_MULTIPLES):
        ctx.statut = STATUT_ORPHELIN
        ctx.document_type = None
        ctx.document_name = None
        ctx.raison = ("echeance non comptabilisee : aucune ecriture du %s ne solde le "
                      "prelevement de %s (reference de contrat %s)"
                      % (cle[1], m.get("debit") or m.get("credit"), cle[0]))


def _frais_du_mois(m: dict, context: LinkContext):
    """Nom de l'ecriture MENSUELLE de frais couvrant ce mouvement, si elle existe.

    Un frais bancaire n'est jamais comptabilise a l'unite : il rejoint le cumul de son mois
    (cf. expenses/fees.py). Tant que ce cumul n'existe pas, le mouvement reste « a verifier » ;
    des qu'il existe, le mouvement EST comptabilise — au meme titre qu'une ligne rattachee a une
    piece — et doit ressortir « identifie ». Sans cela, 146 lignes deja couvertes gonflaient
    indefiniment le compteur du reste-a-faire.

    Vaut aussi pour la TVA sur commission (references `CHG…`), qui entre dans le meme cumul.
    """
    from bank_retenue_sync.expenses import fees

    jour = m.get("date")
    if not jour:
        return None
    return (context.cheque_no_index or {}).get(fees.cle_mensuelle(fees.periode_de(jour)))


def _absorber_ecart(c: Classification, m: dict, context: LinkContext, ecart: float = None,
                    montant: float = None) -> bool:
    """Un ecart RESIDUEL sur une piece deja trouvee est repris par le cumul mensuel.

    Il n'y a plus rien a rapprocher : le lien est etabli, c'est le montant qui cloche de quelques
    dinars. Le laisser « a verifier » indefiniment bloquait 20 lignes pour 4 DT — les 4 echeances
    du leasing FIAT, dont l'ecriture omet le droit de timbre de 1 DT chaque mois.

    Meme convention que `_frais_du_mois`, dont c'est le prolongement : le mouvement devient
    « identifie » des lors que l'ecriture mensuelle du mois EXISTE, celle-la meme qui porte les
    commissions, leur TVA, les deltas de paiement et desormais ces residus (cf.
    expenses/residus.py). Au-dela de la tolerance on ne touche a rien : ce n'est plus un residu
    mais une erreur, et elle doit rester visible.
    """
    from bank_retenue_sync.bank import ecarts as E

    ecart = c.ecart if ecart is None else ecart
    montant = (c.debit or c.credit) if montant is None else montant
    if not ecart or (abs(flt(ecart, 3)) > E.tolerance(montant)
                     and not E.frais_aramex(ecart, getattr(c, "regle", None))):
        return False
    je = _frais_du_mois(m, context)
    if not je:
        return False
    c.statut = STATUT_IDENTIFIE
    c.raison = ("ecart de %s repris dans le cumul mensuel des frais et ecarts (%s)"
                % (round(flt(ecart, 3), 3), je))
    return True


def _journal_citant(cle: str, context: LinkContext, montant=None, m: dict = None):
    """Ecriture de journal citant cette cle, avec le montant qu'elle sort de la banque.

    `cle` est soit un n° de cheque extrait du libelle, soit la REFERENCE BANCAIRE du mouvement.
    La seconde est indispensable pour les flux « sans automatisation prevue » : un paiement
    Orange ou une recharge saisis a la main citent la reference `FT…` dans leur remarque, et
    rien d'autre ne les relie au releve.

    -> {voucher_no, montant, pieces} | None. UNE seule ecriture suffit ; PLUSIEURS ne valent que
    si, ensemble, elles font le montant du mouvement (`ecritures_complementaires`). Le montant
    vient de `ecritures_bancaires` (cumul des lignes bancaires de l'ecriture), ce qui permet de
    mesurer l'ecart avec le releve au lieu de l'ignorer — cas reel : cheque 4001008, 231,821
    preleves pour 232,136 comptabilises.
    """
    if not cle:
        return None
    noms = (context.je_par_reference or {}).get(str(cle).strip().upper()) or []
    if m is not None:
        # Une ecriture qui ne fait qu'entrer de l'argent n'est pas la piece d'une sortie (`_du_bon_sens`).
        noms = _du_bon_sens(noms, m, context)
    montants = {e["voucher_no"]: e["montant"] for e in (context.ecritures_bancaires or [])}
    if len(noms) == 1:
        return {"voucher_no": noms[0], "montant": montants.get(noms[0]), "pieces": list(noms)}
    return ecritures_complementaires(noms, montants, montant)


def ecritures_complementaires(noms: list, montants: dict, montant) -> dict:
    """Plusieurs ecritures citent la MEME reference bancaire : un seul prelevement regle
    plusieurs factures. Cas reel du 05/10/2026 : « PAIEMENT INTERNET 0510ORANGE » 51,856 =
    ACC-JV-2026-00845 + ACC-JV-2026-00846 (deux factures Orange de 25,928, saisies chacune avec
    la reference FT262780LGWS). Elles identifient le mouvement si leur TOTAL bancaire egale son
    montant, a la tolerance des ecarts pres.

    La garde d'origine (« une cle citee par deux pieces n'identifie plus rien ») visait les
    references de contrat citees par des dizaines d'echeances : leur total ne fait jamais le
    montant d'UN mouvement, elles restent donc ecartees. Montant d'une piece inconnu -> rien.
    -> {voucher_no (la premiere), montant (le total), pieces} | None. Fonction pure."""
    from bank_retenue_sync.bank import ecarts as E

    if len(noms or []) < 2 or not montant or any(montants.get(n) is None for n in noms):
        return None
    total = round(sum(flt(montants[n], 3) for n in noms), 3)
    if abs(total - round(flt(montant), 3)) > E.tolerance(montant):
        return None
    return {"voucher_no": noms[0], "montant": total, "pieces": list(noms)}


def _texte_pieces(je: dict) -> str:
    """« ; 2 ecritures citent la reference et font ensemble le montant : A + B » ou ""."""
    pieces = (je or {}).get("pieces") or []
    if len(pieces) < 2:
        return ""
    return "%d écritures citent la référence et font ensemble le montant : %s" % (
        len(pieces), " + ".join(pieces))


# ------------------------------------------- annulations de carte et de chèque par la banque

def _montant_fr(v) -> str:
    """4841.1 -> « 4 841,100 » : dans une raison, le montant se lit comme sur le releve."""
    return "{:,.3f}".format(flt(v)).replace(",", " ").replace(".", ",")


def _jour_fr(d) -> str:
    return getdate(d).strftime("%d/%m/%Y") if d else "?"


def _cle(m):
    return m.get("cle") or registry.movement_key(m, m.get("banque"))


def _avec_cles(movements):
    # L'export brut peut porter deux débits strictement identiques. Une seule
    # des deux clés du registre peut être soldée par un crédit.
    if all(m.get("cle") for m in movements):
        return movements
    return [m if m.get("cle") else dict(m, cle=cle) for cle, m in registry.assign_keys(movements)]


def apparier_annulations_carte(movements: list, rules=None) -> dict:
    """Clé de chaque ligne → autre ligne. Même banque, référence et montant au millime.

    Comme pour un chèque redébité, on prend le plus ancien débit disponible.
    Le tri place les débits avant les crédits du même jour, quel que soit l'ordre d'import.
    """
    cartes = []
    for m in _avec_cles(movements or []):
        ref = (m.get("reference") or "").strip().upper()
        if not ref or not m.get("date") or not R.is_reglement_cb(m):
            continue
        rule = R.find_rule(m, rules)
        if not rule or rule.key not in (R.REGLE_DEBIT_CB, R.REGLE_CREDIT_CB):
            continue
        debit, credit = round(flt(m.get("debit")), 3), round(flt(m.get("credit")), 3)
        if not ((debit > 0 and not credit) or (credit > 0 and not debit)):
            continue
        choix = registry.arbitrage_cb(m)
        if choix and choix["decision"] != "confirmer":
            continue
        # Une confirmation réserve ces deux clés l'une à l'autre, même si
        # l'import suivant apporte un débit antérieur de même référence.
        paire = tuple(sorted((_cle(m), choix["autre"]))) if choix else None
        identite = (m.get("banque") or registry.BANQUE_DEFAUT, ref, debit or credit, paire)
        cartes.append((getdate(m["date"]), bool(credit), _cle(m), identite, m))
    debits = defaultdict(deque)
    paires = {}
    for _, credit, cle, identite, m in sorted(cartes, key=lambda ligne: ligne[:3]):
        if not credit:
            debits[identite].append(m)
        elif debits[identite]:
            debit = debits[identite].popleft()
            paires[cle] = debit
            paires[_cle(debit)] = m
    return paires


def sans_annulations_carte(movements):
    """Les débits repris ne sont ni des dépenses à créer ni des oublis de saisie.

    Le groupe enregistré couvre aussi un audit borné qui ne contient plus le crédit.
    """
    lignes = _avec_cles(movements or [])
    paires = apparier_annulations_carte(lignes)
    return [m for m in lignes if m["cle"] not in paires
            and not (m.get("groupe") or "").startswith(R.GROUPE_ANNULATION_CB)]


def _pieces_carte(m, context):
    """Le lien saisi prime. Une ressemblance de montant ne crée jamais de nouveau lien."""
    cle = _cle(m)
    lien = context.liens_manuels.get(cle)
    if lien:
        return [(p["doctype"], p["name"]) for p in lien.get("pieces", [])]
    remise = R.is_remise_tpe(m)
    if remise:
        if cle in context.pieces_cartes:
            return [context.pieces_cartes[cle]]
        if m.get("document_name"):
            return [(m.get("document_type"), m["document_name"])]
    ref = (m.get("reference") or "").strip().upper()
    if not ref:
        return []
    # La référence appartient aux deux lignes. Une pièce de sens inconnu est
    # signalée une seule fois, sur le débit, comme avant le retour de la banque.
    noms = context.je_par_reference.get(ref, [])
    if not noms and ref in context.cheque_no_index:
        noms = [context.cheque_no_index[ref]]
    if m.get("credit"):
        noms = [n for n in noms if n in context.je_sens_banque and context.je_sens_banque[n][0] > 0]
    pieces = [("Journal Entry", n) for n in _du_bon_sens(noms, m, context)]
    if m.get("debit"):
        paiements = context.pe_par_reference.get(ref, [])
        if not paiements:
            paiements = [p["name"] for p in context.pe_bancaires if p.get("sens") == "debit"
                         and (p.get("reference_no") or "").strip().upper() == ref]
        pieces.extend(("Payment Entry", n) for n in paiements)
    if remise:
        return pieces
    ailleurs = {(p["doctype"], p["name"]) for autre in context.liens_manuels.values()
                for p in autre.get("pieces", [])}
    return [p for p in pieces if p not in ailleurs]


def _resoudre_annulation_carte(c, m, autre, context):
    debit = m if c.debit else autre
    c.groupe = R.GROUPE_ANNULATION_CB + _cle(debit)
    jour = _jour_fr(autre["date"])
    montant = _montant_fr(c.debit or c.credit)
    retour = (f"La banque a recrédité {montant} le {jour}" if c.debit
              else f"Ce crédit annule le débit de {montant} du {jour}")
    c.raison = f"Paiement par carte non abouti. {retour} (même référence {c.reference}). "
    pieces = _pieces_carte(m, context)
    noms = list(dict.fromkeys(n for _, n in pieces + _pieces_carte(autre, context)))
    if pieces:
        c.document_type, c.document_name = pieces[0]
    liens = [context.liens_manuels.get(_cle(ligne)) for ligne in (m, autre)]
    if any("docstatus" in p and p["docstatus"] not in (0, 1)
           for lien in liens if lien for p in lien.get("pieces", [])):
        c.statut = STATUT_A_VERIFIER
        c.raison += f"Pièce annulée ou supprimée. Vérifier le rattachement ({', '.join(noms)}) avant de le détacher."
    elif c.arbitrage_cb and set(noms).issubset(c.arbitrage_cb["pieces"]):
        # La confirmation ne couvre pas une pièce apparue après la décision.
        c.statut = STATUT_IDENTIFIE
        c.raison += "Annulation confirmée à la main."
        if noms:
            c.raison += f" Pièce à contrôler séparément ({', '.join(noms)}). Aucun lien modifié."
        else:
            c.raison += " Rien à comptabiliser."
    elif noms:
        c.statut = STATUT_A_VERIFIER
        quoi = "la pièce" if len(noms) == 1 else "les pièces"
        c.raison += f"Vérifier {quoi} à annuler ({', '.join(noms)}). Aucun lien modifié."
    else:
        c.statut = STATUT_IDENTIFIE
        c.raison += "Rien à comptabiliser."
    return c


def apparier_annulations(movements: list, rules=None) -> dict:
    """{cle du mouvement -> {role, date, montant, numero, redebit}} : les paires « debit de
    cheque emis / credit de la banque qui l'annule ». Fonction pure.

    CAS REEL (18/11/2026) — cheque 4001056, MAYAR DE COMMERCE, emis pour 4 841,100 :
        28/10  REGLEMENT CHEQUE 4001056                 debit   841,100   <- erreur de la banque
        18/11  CREDIT DIVERS REGLEMENT CHEQUE 4001056   credit  841,100   <- elle reprend son debit
        18/11  DEBIT DIVERS REGLEMENT CHEQUE 4001056    debit 4 841,100   <- le vrai montant
    Sans cette passe, le credit ressortait « libelle inconnu », le debit du 28/10 restait
    accroche a son ancien arbitrage, et rien ne disait que le report en credit fournisseur pose
    le 30/10 (ACC-JV-2026-00975) n'avait plus lieu d'etre.

    La paire se forme sur TROIS preuves a la fois : le credit porte le libelle d'un reglement de
    cheque (regle `annulation_reglement_cheque`), le MEME n° de cheque que le debit, et le MEME
    montant au millime. Le debit doit preceder le credit (ou etre du meme jour) ; a montants
    egaux c'est le plus ANCIEN qui est annule, le plus recent etant le nouveau debit. Un debit
    n'est annule qu'une fois.

    `role` : « annule » sur le debit, « annulation » sur le credit ; `date` : le jour de l'AUTRE
    ligne ; `redebit` : {date, montant} du debit qui remplace l'annule, s'il existe.
    """
    debits: dict = {}
    credits: list = []
    for m in (movements or []):
        if not m.get("date"):
            continue
        rule = R.find_rule(m, rules)
        if not rule or rule.categorie != R.CATEGORIE_CHEQUE_EMIS:
            continue
        numero = R.extract_numero(rule, m)
        if not numero:
            continue
        if rule.key == R.REGLE_ANNULATION_CHEQUE:
            credits.append((m, numero))
        elif flt(m.get("debit"), 3):
            debits.setdefault(numero, []).append(m)

    out: dict = {}
    pris: set = set()
    # Ordre deterministe : le resultat ne depend pas de l'ordre d'arrivee des lignes.
    for credit, numero in sorted(credits, key=lambda x: (str(getdate(x[0]["date"])),
                                                         registry.movement_key(x[0]))):
        montant = flt(credit.get("credit"), 3)
        jour = getdate(credit["date"])
        candidats = [d for d in debits.get(numero, []) if id(d) not in pris
                     and abs(flt(d.get("debit"), 3) - montant) < 0.005
                     and getdate(d["date"]) <= jour]
        if not candidats:
            continue
        annule = min(candidats, key=lambda d: (str(getdate(d["date"])), registry.movement_key(d)))
        pris.add(id(annule))
        autres = [d for d in debits.get(numero, []) if id(d) not in pris]
        redebit = min(autres, key=lambda d: (abs((getdate(d["date"]) - jour).days),
                                             registry.movement_key(d))) if autres else None
        commun = {"numero": numero, "montant": montant,
                  "redebit": ({"date": redebit["date"], "montant": flt(redebit.get("debit"), 3)}
                              if redebit else None)}
        out[registry.movement_key(annule)] = dict(commun, role="annule", date=credit["date"])
        out[registry.movement_key(credit)] = dict(commun, role="annulation", date=annule["date"])
    return out


def _texte_redebit(ann: dict) -> str:
    r = (ann or {}).get("redebit")
    if not r:
        return ""
    return " — le chèque a été redébité %s le %s" % (_montant_fr(r["montant"]), _jour_fr(r["date"]))


def _resoudre_annulation(c: Classification, ann: dict) -> Classification:
    """Une ligne d'une paire annulee : RIEN n'est a comptabiliser. Les deux lignes se compensent
    au releve ; la piece du cheque, elle, appartient au debit qui reste. Fonction pure."""
    c.statut = STATUT_IDENTIFIE
    c.document_type = None
    c.document_name = None
    c.montant_document = 0.0
    c.ecart = 0.0
    if ann.get("role") == "annulation":
        c.raison = ("la banque annule son débit du %s (chèque %s, %s) : les deux lignes se "
                    "compensent, rien à comptabiliser%s"
                    % (_jour_fr(ann.get("date")), ann.get("numero"), _montant_fr(ann.get("montant")),
                       _texte_redebit(ann)))
    else:
        c.raison = ("débit annulé par la banque le %s (crédit de %s sur le chèque %s) : erreur de "
                    "la banque, rien à comptabiliser%s"
                    % (_jour_fr(ann.get("date")), _montant_fr(ann.get("montant")), ann.get("numero"),
                       _texte_redebit(ann)))
    return c


def _annulation_sur_lien(c: Classification, lien: dict, ann: dict) -> Classification:
    """Un debit rattache A LA MAIN que la banque a annule DEPUIS : l'arbitrage ne tient plus.

    La decision humaine prime sur la machine, mais elle a ete prise AVANT la correction de la
    banque. On ne defait rien ici (le classifieur constate, il n'ecrit pas) : la ligne passe « a
    verifier » et dit quoi faire. Pour un ecart reporte en credit fournisseur, c'est « ↩ Défaire »,
    qui annule l'ecriture de report — sans cela le fournisseur resterait crediteur a tort et le
    compte bancaire faux du meme montant. Fonction pure."""
    if not ann or ann.get("role") != "annule":
        return c
    vivantes = [p for p in (lien.get("pieces") or []) if p.get("docstatus") in (0, 1)]
    r = ann.get("redebit")
    tete = "la banque a corrigé : ce débit de %s a été annulé le %s%s" % (
        _montant_fr(ann.get("montant")), _jour_fr(ann.get("date")),
        (" et le chèque %s redébité %s" % (ann.get("numero"), _montant_fr(r["montant"]))) if r else "")
    # Vu d'un debit, le correctif (banque debitee) compte NEGATIF : c'est lui qu'on nomme.
    correctifs = [p["name"] for p in vivantes if flt(p.get("montant")) < 0]
    if "crédit fournisseur" in (lien.get("motif") or "") and correctifs:
        suite = ("le report en crédit fournisseur (%s) n'a plus lieu d'être — « ↩ Défaire » "
                 "l'annule" % ", ".join(correctifs))
    else:
        suite = "le rattachement à la main ne tient plus — « Détacher » le retire"
    c.statut = STATUT_A_VERIFIER
    c.montant_document = 0.0
    c.ecart = 0.0
    c.raison = "%s ; %s" % (tete, suite)
    return c


def _paiement_citant(reference: str, context: LinkContext):
    """Le Payment Entry (unique) qui cite cette reference bancaire dans son libelle, ou None."""
    if not reference:
        return None
    noms = (getattr(context, "pe_par_reference", None) or {}).get(str(reference).strip().upper()) or []
    return noms[0] if len(noms) == 1 else None


def classify_one(m: dict, context: LinkContext, rules=None, autre_cb=None) -> Classification:
    debit = round(m.get("debit") or 0.0, 3)
    credit = round(m.get("credit") or 0.0, 3)
    c = Classification(
        cle=_cle(m), date=m.get("date"), operation=m.get("operation") or "",
        arbitrage_cb=registry.arbitrage_cb(m),
        reference=(m.get("reference") or "").strip(), debit=debit, credit=credit)

    rule = R.find_rule(m, rules)
    if c.arbitrage_cb and c.arbitrage_cb["decision"] == "invalide":
        if rule:
            c.categorie, c.regle = rule.categorie, rule.key
        c.raison = "Décision de carte illisible. Vérifier les deux mouvements avant rapprochement."
        return c
    if autre_cb is not None:
        c.categorie, c.regle, c.action = rule.categorie, rule.key, rule.action
        return _resoudre_annulation_carte(c, m, autre_cb, context)
    lien = (context.liens_manuels or {}).get(c.cle)
    if lien:
        # Rattachement MANUEL : la decision humaine prime sur toute resolution automatique. La
        # regle sert encore a categoriser (cumuls, rapports), rien d'autre.
        if rule is not None:
            c.categorie, c.sous_categorie, c.regle, c.action = (
                rule.categorie, rule.sous_categorie, rule.key, rule.action)
        resoudre_lien_manuel(c, m, lien)
        _annulation_sur_lien(c, lien, (getattr(context, "annulations", None) or {}).get(c.cle))
        return c
    if rule is None:
        # ⚠️ UN LIBELLE INCONNU N'EST PAS UNE OPERATION INEXPLIQUEE. Avant le 16/09/2026 on
        # s'arretait ici : la ligne restait « a verifier » meme quand une piece CITAIT sa
        # reference bancaire. Cas reel : « Cotisation Carte 233428174473 » (103,063), saisie a
        # la main en ACC-JV-2026-00732 dont la remarque porte « FT26257XK8G1 » — le lien le
        # plus fort qui soit, et il etait ignore faute de regle.
        # On le cherche donc quand meme, et on continue de reclamer la regle : elle sert a
        # CATEGORISER (donc aux cumuls et aux rapports), pas a rapprocher.
        c.statut = STATUT_A_VERIFIER
        c.raison = "libelle inconnu : aucune regle ne le reconnait (a ajouter dans bank/rules.py)"
        je = _journal_citant(c.reference, context, montant=debit or credit, m=m)
        pe_cite = _paiement_citant(c.reference, context)
        if je:
            c.statut = STATUT_IDENTIFIE
            c.document_type = "Journal Entry"
            c.document_name = je["voucher_no"]
            _mesurer_ecart(c, m, je["montant"])
            c.raison = ("libellé inconnu (règle à ajouter dans bank/rules.py), mais la pièce "
                        "cite la référence bancaire")
            if _texte_pieces(je):
                c.raison += " — " + _texte_pieces(je)
            if abs(flt(c.ecart, 3)) >= 0.005:
                c.raison += " — écart de %s sur le montant" % c.ecart
        elif pe_cite:
            c.statut = STATUT_IDENTIFIE
            c.document_type = "Payment Entry"
            c.document_name = pe_cite
            c.raison = ("libellé inconnu (règle à ajouter dans bank/rules.py), mais un paiement "
                        "cite la référence bancaire")
        if (c.statut == STATUT_IDENTIFIE and c.document_type == "Journal Entry"
                and c.document_name in (context.je_brouillons or set())):
            c.statut = STATUT_IDENTIFIE_BROUILLON
            c.raison += " — écriture en brouillon, à soumettre"
        return c

    c.categorie = rule.categorie
    c.sous_categorie = rule.sous_categorie
    c.regle = rule.key
    c.action = rule.action
    c.numero = R.extract_numero(rule, m)

    if rule.key == "remise_tpe":
        # Une remise indécise ne doit pas être prise par l'appariement générique au montant.
        fiche = context.remises_tpe.get(c.cle)
        c.groupe = "tpe:" + (fiche["name"] if fiche else c.cle)
        c.raison = "Remise Zitouna à rapprocher dans Cartes (TPE)."
        pieces = _pieces_carte(m, context) if not fiche else []
        if not fiche and pieces:
            c.document_type, c.document_name = pieces[0]
            c.raison = "Remise Zitouna avec une pièce existante à contrôler avant rapprochement."
        if fiche:
            c.document_type, c.document_name = "BRS Remise TPE", fiche["name"]
            if (fiche.get("docstatus") in (0, 1) and fiche.get("ecriture")
                    and round(fiche["brut"], 3) == credit):
                c.document_type, c.document_name = "Journal Entry", fiche["ecriture"]
                c.statut = STATUT_IDENTIFIE if fiche["docstatus"] else STATUT_IDENTIFIE_BROUILLON
                c.montant_document = credit
                c.raison = f"Remise Zitouna {fiche['name']} rapprochée par la somme des paiements."
                if not fiche["docstatus"]:
                    c.raison += " Écriture en brouillon."
                if fiche.get("a_signaler"):
                    c.raison += " " + fiche["a_signaler"]
            elif fiche.get("a_signaler"):
                c.raison = "Remise Zitouna à vérifier. " + fiche["a_signaler"]
            else:
                c.raison = "Remise Zitouna à contrôler. Écriture absente, annulée ou montant différent."
        return c

    if rule.key == R.REGLE_CREDIT_CB:
        c.raison = ("Crédit sur carte sans débit correspondant de même référence et de même montant. "
                    "Vérifier s’il s’agit d’un remboursement du commerçant.")
        if c.arbitrage_cb:
            c.raison = "Crédit séparé du débit à la main. Vérifier s’il s’agit d’un remboursement du commerçant."
        # Le bouton « Créer l'écriture » cite la référence. Vérifier également
        # l'entrée en banque pour ne pas reprendre l'achat d'un retour partiel.
        pieces = _pieces_carte(m, context)
        if pieces:
            c.document_type, c.document_name = pieces[0]
            if len(pieces) > 1:
                noms = ", ".join(n for _, n in pieces)
                c.raison += f" Attention, plusieurs écritures citent la référence ({noms})."
                return c
            c.statut = STATUT_IDENTIFIE
            c.raison = "Remboursement par carte. L’écriture cite la référence bancaire."
            if c.document_name in context.je_brouillons:
                c.statut = STATUT_IDENTIFIE_BROUILLON
                c.raison += " Écriture en brouillon, à soumettre."
            _mesurer_ecart(c, m, context.je_sens_banque[c.document_name][0])
        return c

    # Un debit de cheque que la banque a ANNULE, ou le credit qui l'annule : la paire se compense,
    # aucune piece ne lui revient — surtout pas celle du cheque, qui appartient au debit restant.
    ann = (getattr(context, "annulations", None) or {}).get(c.cle)
    if ann:
        return _resoudre_annulation(c, ann)
    if rule.key == R.REGLE_ANNULATION_CHEQUE:
        # Le credit dit annuler un reglement, mais le debit n'est pas au releve : on ne lui
        # cherche AUCUNE piece (un encaissement client du meme montant s'y accrocherait a tort).
        c.statut = STATUT_A_VERIFIER
        c.raison = ("la banque annule un règlement du chèque %s, mais aucun débit de %s ne figure "
                    "au relevé pour ce chèque" % (c.numero or "?", _montant_fr(credit)))
        return c

    # Le regroupement prime sur l'action : une echeance ne se rapproche jamais ligne a ligne,
    # quelle que soit l'automatisation prevue pour la ligne prise isolement.
    if rule.groupe == "echeance":
        _resoudre_echeance(rule, m, c, context)
    elif rule.action == R.ACTION_IGNORE:
        c.statut = STATUT_IGNORE
        c.raison = rule.label
    elif rule.action == R.ACTION_AGREGAT:
        # Ces mouvements ne se comptabilisent JAMAIS a l'unite : le statut se decide au niveau du
        # groupe (cf. expenses/fees.py). Ici on se contente de poser la cle de groupe.
        jour = m.get("date")
        c.groupe = "frais-%s" % (jour.strftime("%d-%m-%Y") if hasattr(jour, "strftime") else jour)
        je = _frais_du_mois(m, context)
        if je:
            c.statut = STATUT_IDENTIFIE
            c.document_type = "Journal Entry"
            c.document_name = je
            c.raison = ""
        else:
            c.statut = STATUT_A_VERIFIER
            c.raison = "frais bancaires : traites par agregat journalier, jamais a l'unite"
        if rule.key == "com_tpe":
            from bank_retenue_sync.bank import monetique

            remise = (context.commissions_tpe or {}).get(c.cle)
            c.raison = (monetique.raison_prelevement(debit, remise, remise["brut"]) if remise else
                        "Commission du terminal Zitouna sans remise unique de même référence.")
        elif rule.key == "frais_tpe":
            c.raison = rule.label + " (hors commission sur remise)."
    elif rule.action == R.ACTION_FLUX:
        _resoudre_flux(rule, m, c.numero, c, context)
    elif rule.action == R.ACTION_JOURNAL:
        _resoudre_journal(rule, m, c, context)
    else:
        # Informatif : aucune ecriture n'est proposee, mais si une piece existe deja (un reglement
        # fournisseur, un cheque emis), autant le dire. Sans cela, 16 reglements de cheque
        # parfaitement saisis restaient « a verifier ».
        from bank_retenue_sync.expenses import lookup

        # `c.numero` porte le n° de cheque extrait du libelle : c'est la preuve la plus forte
        # pour un reglement fournisseur, et elle etait jusqu'ici inutilisee.
        pe, mode, ecart = lookup.apparier_payment_entry(
            m, context.pe_bancaires or [], numero=c.numero)
        if pe and mode != "approchant":
            c.statut = STATUT_IDENTIFIE
            c.document_type = "Payment Entry"
            c.document_name = pe["name"]
            _mesurer_ecart(c, m, pe.get("paid_amount"))
            # Le numero tranche l'identite ; l'ecart de montant, lui, ne doit pas disparaitre
            # avec elle — il vaut de quelques millimes a plus d'un dinar sur les cas reels.
            c.raison = ("appariee par le n° de cheque, avec un ecart de %s sur le montant" % c.ecart
                        if mode == "numero" and abs(c.ecart) >= 0.005 else "")
        else:
            # Dernier recours : une ECRITURE DE JOURNAL citant le n° de cheque. Tous les
            # reglements ne passent pas par une Payment Entry — certains sont saisis en direct,
            # avec le numero dans la remarque.
            je = (_journal_citant(c.numero, context, montant=debit or credit, m=m)
                  or _journal_citant(c.reference, context, montant=debit or credit, m=m))
            pe_cite = _paiement_citant(c.reference, context)
            if je:
                c.statut = STATUT_IDENTIFIE
                c.document_type = "Journal Entry"
                c.document_name = je["voucher_no"]
                _mesurer_ecart(c, m, je["montant"])
                c.raison = " — ".join(x for x in (
                    _texte_pieces(je),
                    ("citee par une ecriture de journal, avec un ecart de %s sur le montant" % c.ecart
                     if abs(c.ecart) >= 0.005 else "")) if x)
            elif pe_cite:
                # Un paiement cite la reference du mouvement sans toucher la banque : c'est un
                # cheque impaye bascule sur « Chèques sans provision » (encaissement/impayes).
                c.statut = STATUT_IDENTIFIE
                c.document_type = "Payment Entry"
                c.document_name = pe_cite
                # le détail dit déjà « revenu impayé » : le répéter en tête n'apporte rien
                c.raison = ("%s — paiement basculé sur Chèques sans provision"
                            % _texte_impaye(context, c.reference))
            elif rule.key == "cheque_repris":
                c.statut = STATUT_A_VERIFIER
                c.raison = ("%s : le flux « impayés » basculera le paiement du chèque sur "
                            "Chèques sans provision (n° et montant doivent concorder)" % rule.label)
            else:
                c.statut = STATUT_A_VERIFIER
                c.raison = "%s : categorise, aucune automatisation prevue" % rule.label

    # Point unique pour toutes les resolutions ligne a ligne : une piece trouvee dont le montant
    # differe de quelques dinars n'est pas un rapprochement en attente, c'est un residu.
    if c.statut == STATUT_A_VERIFIER and c.document_name and not c.groupe:
        _absorber_ecart(c, m, context)

    # Post-controle transversal : identifie par une ecriture de journal encore en BROUILLON
    # -> « Identifie non comptabilise ». Toutes les voies (reference, numero de cheque,
    # citation) passent ici, inutile de le repeter dans chaque branche.
    if (c.statut == STATUT_IDENTIFIE and c.document_type == "Journal Entry"
            and c.document_name in (context.je_brouillons or set())):
        c.statut = STATUT_IDENTIFIE_BROUILLON
        c.raison = ((c.raison + " — ") if c.raison else "") + "écriture en brouillon, à soumettre"

    return c


def resoudre_lien_manuel(c: Classification, m: dict, lien: dict) -> Classification:
    """Statut d'un mouvement rattache a la main. Identifie (ou « non comptabilise » si une piece
    est en brouillon) ; A VERIFIER si une piece rattachee a ete annulee ou supprimee depuis — le
    rattachement doit alors etre refait. L'ecart (banque − total des pieces) reste mesure et
    affiche : un humain a tranche le lien, pas le montant. Fonction pure."""
    pieces = lien.get("pieces") or []
    vivantes = [p for p in pieces if p.get("docstatus") in (0, 1)]
    mortes = [p["name"] for p in pieces if p.get("docstatus") not in (0, 1)]
    qui = ("par %s" % lien["par"]) if lien.get("par") else ""
    tete = "rattaché à la main %s%s" % (qui, (" : %s" % lien["motif"]) if lien.get("motif") else "")
    if not vivantes:
        c.statut = STATUT_A_VERIFIER
        c.raison = "%s — pièce(s) annulée(s) ou supprimée(s) : %s, à rattacher de nouveau" % (
            tete, ", ".join(mortes))
        return c
    c.document_type = vivantes[0]["doctype"]
    c.document_name = vivantes[0]["name"]
    if all(p.get("montant") is not None for p in vivantes):
        _mesurer_ecart(c, m, round(sum(flt(p["montant"], 3) for p in vivantes), 3))
    bouts = [tete]
    if len(vivantes) > 1:
        bouts.append(" + ".join(p["name"] for p in vivantes))
    if abs(flt(c.ecart, 3)) >= 0.005:
        bouts.append("écart de %s sur le montant" % c.ecart)
    if mortes:
        c.statut = STATUT_A_VERIFIER
        bouts.append("pièce(s) annulée(s) ou supprimée(s) : %s" % ", ".join(mortes))
    elif any(p.get("docstatus") == 0 for p in vivantes):
        c.statut = STATUT_IDENTIFIE_BROUILLON
        bouts.append("écriture en brouillon, à soumettre")
    else:
        c.statut = STATUT_IDENTIFIE
    c.raison = " — ".join(bouts)
    return c


def apparier_restants(classifications: list, context: LinkContext) -> int:
    """Dernier recours SYMETRIQUE : apparier ce qui reste, des deux cotes, par montant et date.

    Beaucoup d'ecritures manuelles ne citent AUCUNE reference bancaire — « DÉPENSE DIVERS : ACHAT
    CLAVIERS SANS FIL » face a « REGLEMENT CB 0405MYTEK INFOR ». Aucune des passes precedentes ne
    peut les relier : il n'y a pas de cle commune, seulement un montant et une date. Sur le
    registre reel, 13 pieces etaient dans ce cas.

    TROIS GARDE-FOUS, car un appariement par montant est le plus fragile de tous :
      1. la piece ne doit citer AUCUNE cle du releve — si elle en cite une, elle appartient au
         mouvement correspondant, meme quand ce mouvement a ete rapproche autrement (cas des
         ecritures GROUPEES : une seule piece couvre trois paiements Orange et cite leurs trois
         references) ;
      2. le candidat doit etre unique DES DEUX COTES (cf. `ecarts.apparier_par_montant`) : les
         deux transferts d'especes de 20 000 DT du meme jour restent non tranches ;
      3. les lignes traitees par GROUPE (frais journaliers, echeances) sont exclues : elles ne se
         comptabilisent jamais a l'unite, donc aucune piece isolee ne peut leur correspondre.

    Le statut devient `Identifie`, mais la raison dit explicitement d'ou vient le lien — c'est la
    meme convention que l'appariement par montant d'une Payment Entry (`mode == "montant"`).
    """
    from bank_retenue_sync.bank import ecarts

    pieces = list(context.pieces or [])
    if not pieces:
        return 0

    cites = {c.document_name for c in classifications if c.document_name}
    # Une piece rattachee a la main appartient a son mouvement, meme si ce n'est pas la premiere.
    for lien in (context.liens_manuels or {}).values():
        cites.update(p["name"] for p in lien.get("pieces") or [])
    cles = set()
    for c in classifications:
        for v in (c.reference, c.numero):
            v = str(v or "").strip().upper()
            if len(v) >= ecarts.MIN_CLE_LEN:
                cles.add(v)
    dispo = [p for p in pieces
             if p["voucher_no"] not in cites and not ecarts.piece_cite(p, cles)]
    if not dispo:
        return 0

    par_cle = {c.cle: c for c in classifications}
    restants = [{"cle": c.cle, "date": c.date, "montant": c.debit or c.credit,
                 "sens": "Debit" if c.debit else "Credit"}
                for c in classifications
                if c.statut in (STATUT_ORPHELIN, STATUT_A_VERIFIER)
                and (c.arbitrage_cb or {}).get("decision") != "invalide"
                and not c.document_name and not c.groupe and c.regle != R.REGLE_CREDIT_CB]

    def _rattacher(cle, piece):
        c = par_cle[cle]
        c.document_type = piece["voucher_type"]
        c.document_name = piece["voucher_no"]
        _mesurer_ecart(c, {"date": c.date, "debit": c.debit, "credit": c.credit},
                       piece["montant"])
        return c

    blocs: dict = {}
    paires = ecarts.apparier_par_montant(restants, dispo, blocs=blocs)
    for cle, piece in paires.items():
        c = _rattacher(cle, piece)
        c.statut = STATUT_IDENTIFIE
        if blocs.get(cle):
            # k mouvements identiques <-> k pieces identiques : l'ensemble est sans ambiguite,
            # l'attribution individuelle est conventionnelle (cf. ecarts._apparier_blocs).
            c.raison = ("apparie en bloc : %d mouvements identiques face a %d pieces identiques "
                        "par le montant et la date, sans reference bancaire (%s)"
                        % (blocs[cle], blocs[cle], (piece.get("texte") or "")[:60]))
        else:
            c.raison = ("apparie par le montant et la date : la piece ne cite aucune reference "
                        "bancaire (%s)" % (piece.get("texte") or "")[:60])

    # SECONDE PASSE, A LA TOLERANCE : la piece existe mais porte un montant FAUX.
    # Cas reel : la recharge Total du 20/07, prelevee 703,500 et comptabilisee 703,000. Sans
    # elle, le prelevement ressortait « non comptabilise » et la piece « sans mouvement » — deux
    # verdicts faux pour une seule erreur de saisie, et l'ecart de 0,500 restait invisible.
    # Le statut reste « a verifier » : le lien est probable, le montant ne l'est pas. C'est la
    # meme convention que le mode « approchant » de `lookup.apparier_payment_entry`.
    pris = {p["voucher_no"] for p in paires.values()}
    restants2 = [r for r in restants if r["cle"] not in paires]
    dispo2 = [p for p in dispo if p["voucher_no"] not in pris]
    proches = ecarts.apparier_par_montant(restants2, dispo2, marge=None)
    for cle, piece in proches.items():
        c = _rattacher(cle, piece)
        c.statut = STATUT_A_VERIFIER
        c.raison = ("apparie a %s par le montant approchant, avec un ecart de %s : la piece ne "
                    "cite aucune reference bancaire" % (piece["voucher_no"], c.ecart))
        # Meme regle que pour les resolutions ligne a ligne : si le mois porte deja son cumul,
        # le residu y est repris et le mouvement n'a plus a rester en attente.
        _absorber_ecart(c, {"date": c.date, "debit": c.debit, "credit": c.credit}, context)
    return len(paires) + len(proches)


def classify(movements: list, context: LinkContext = None, rules=None, paires_cb=None) -> list:
    from bank_retenue_sync.bank import tpe_zitouna

    movements = _avec_cles(movements or [])
    context = context if context is not None else build_context(movements)
    if context.commissions_tpe is None:
        context.commissions_tpe = tpe_zitouna.commissions(movements)
    # Passe de groupe AVANT la passe ligne a ligne : chaque ligne d'une echeance a besoin du
    # verdict de son groupe. Un contexte deja renseigne (tests, rejeu) n'est pas recalcule.
    if not context.echeances:
        context.echeances = apparier_echeances(movements, context, rules)
    # Meme principe pour les debits de cheque annules par la banque : la paire d'abord.
    if not context.annulations:
        context.annulations = apparier_annulations(movements, rules)
    if paires_cb is None:
        paires_cb = apparier_annulations_carte(movements, rules)
    classifications = [classify_one(m, context, rules, paires_cb.get(m["cle"])) for m in movements]
    # APRES la passe ligne a ligne, et seulement sur ce qu'elle n'a pas su rapprocher : l'ordre
    # importe, l'appariement par montant ne doit jamais primer sur une cle bancaire.
    apparier_restants(classifications, context)
    return classifications


def summarize(classifications: list) -> dict:
    """KPI par sens et par statut : nombre et montant. Alimente les tuiles de la page."""
    out = {}
    for c in classifications:
        sens = "debit" if c.debit else "credit"
        bucket = out.setdefault(sens, {})
        s = bucket.setdefault(c.statut, {"nb": 0, "montant": 0.0})
        s["nb"] += 1
        s["montant"] = round(s["montant"] + (c.debit or c.credit), 3)
    return out


def run(date_from=None, date_to=None, movements=None, persist: bool = True,
        snapshot_run: str = None) -> dict:
    """Classe les mouvements du registre et y ecrit le resultat.

    Source par defaut : le REGISTRE (pas le service). L'app tourne donc sans tej-bank-service
    joignable — indispensable ici, ou le microservice vit dans un autre devcontainer.
    """
    partiel = date_from or date_to or (movements is not None and any(R.is_reglement_cb(m) for m in movements))
    if movements is None:
        movements = registry.registry_as_movements(date_from=date_from, date_to=date_to)
    movements = _avec_cles(movements)
    paires_cb = None
    if partiel:
        # Une annulation peut tomber des semaines apres le debit qu'elle reprend (28/10 -> 18/11) :
        # sur une fenetre de dates, la paire se cherche quand meme dans TOUT le registre.
        historique = {m["cle"]: m for m in _avec_cles(registry.registry_as_movements())}
        # Un export brut ne transporte aucune décision humaine. La relire
        # dans le registre avant de reconstruire les paires hors fenêtre.
        movements = [dict(m, arbitrage_cb=historique[m["cle"]]["arbitrage_cb"])
                     if historique.get(m["cle"], {}).get("arbitrage_cb") else m for m in movements]
        historique.update({m["cle"]: m for m in movements})
        tous = list(historique.values())
        paires_cb = apparier_annulations_carte(tous)
        # Reclasser également l'autre moitié, même hors filtre. Conserver les paires
        # de l'historique pour ne pas réutiliser un débit déjà annulé hors fenêtre.
        cles = {m["cle"] for m in movements}
        movements = list(movements) + [autre for cle, autre in paires_cb.items()
                                       if cle in cles and autre["cle"] not in cles]
        # Charger aussi les pièces du débit hors fenêtre, même si le retour
        # tombe au-delà de la marge de 45 jours des index comptables.
        dates_cb = [getdate(m["date"]) for m in movements if m["cle"] in paires_cb]
        if dates_cb and date_from:
            date_from = min(getdate(date_from), min(dates_cb))
        if dates_cb and date_to:
            date_to = max(getdate(date_to), max(dates_cb))
    context = build_context(movements, date_from, date_to)
    if partiel:
        from bank_retenue_sync.bank import tpe_zitouna

        context.commissions_tpe = tpe_zitouna.commissions(tous)
        context.annulations = apparier_annulations(tous)
    classifications = classify(movements, context, paires_cb=paires_cb)
    out = {"mouvements": len(movements), "kpi": summarize(classifications)}
    if persist:
        out.update(registry.apply_classifications(classifications, snapshot_run=snapshot_run))
        frappe.db.commit()
    return out
