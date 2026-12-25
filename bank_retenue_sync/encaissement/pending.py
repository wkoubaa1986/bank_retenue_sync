"""Payment Entry EN ATTENTE de depot en banque (comptes d'attente A&S) et non encore
encaissees dans un Encaissement Paiement.

Modele metier (verifie en base) : a la vente/livraison, le reglement recu (cheque client,
COD Aramex, traite) est deja enregistre en Payment Entry 'Receive' sur un compte d'attente :

    Cheques -> 'Chèques - A&S'          reference_no = '<n° cheque 7ch>-<banque>'
    Traites -> 'Traite Bancaire - A&S'  reference_no = '<n° traite>'
    Aramex  -> 'Livraison Aramex - A&S' reference_no = 'Aramex N: <tracking>'

Quand le depot arrive en banque, l'Encaissement Paiement (soumis) deplace le paid_to de ces
PE vers 'STE430127B - Zitouna - A&S'. Ce module liste les PE encore en attente et ecarte
celles deja referencees dans un Encaissement Paiement (brouillon ou soumis, hors annule).
"""
from __future__ import annotations

import re

import frappe
from frappe.utils import add_days, flt, get_datetime, getdate

COMPANY = "Aquaworld & Servicing"
CHEQUE_ACCOUNT = "Chèques - A&S"
TRAITE_ACCOUNT = "Traite Bancaire - A&S"
ARAMEX_ACCOUNT = "Livraison Aramex - A&S"
# Compte d'attente des commandes livrees NON PAYEES : a la livraison, le solde du client bascule
# de 'Débiteurs' vers ce compte, et il y reste jusqu'a reception du virement.
DETTE_ACCOUNT = "Dettes - A&S"
BANK_ACCOUNT = "STE430127B - Zitouna - A&S"
# Au-dela, une PE Aramex avec n° de suivi encore ouverte n'attend plus la remise d'Aramex : le client
# peut la regler lui-meme par virement (cf. get_pending_dettes_aramex). Aramex remet en 1 a 2 semaines.
ARAMEX_DELAI_DETTE_JOURS = 30

# Table enfant (fieldname du Table) -> DocType de la ligne : sert a reper les ref_paiement deja pris.
_ENCAISSEMENT_CHILD_TABLES = ("Liste Cheque", "Liste Aramex", "Liste Traite Bancaire", "Liste Dettes")

_LEADING_NUM_RE = re.compile(r"(\d{5,})")
_ARAMEX_NUM_RE = re.compile(r"ARAMEX\s*N\s*:?\s*(\d{6,})", re.I)
# N° annonce explicitement : « Traite N° 011644580146 », « Effet 011289089405 ».
_TRAITE_NUM_RE = re.compile(r"(?:TRAITE|EFFET)\D{0,20}?(\d{5,})", re.I)
# « Chèque N° 0000383 », « Cheque 4001710 », « CHQ n° 0001259 ».
_CHEQUE_NUM_RE = re.compile(r"(?:CH[EÈ]QUE|CHQ)\D{0,20}?(\d{5,})", re.I)


def _extract_number(reference_no: str):
    """Extrait le n° identifiant (cheque/traite) du reference_no d'une PE.
    Prend la premiere suite d'au moins 5 chiffres : '4001710-Banque Zitouna' -> '4001710',
    '011644584802' -> '011644584802'.

    ⚠️ LE PREMIER NOMBRE N'EST PAS TOUJOURS LE CHEQUE. Le cheque d'un colis Aramex est saisi
    « Aramex N: 55087934495 / Chèque N° 0000383 - BIAT » (Caisse › Encaissement Aramex). La regle prenait le
    suivi Aramex : le cheque de 701 DT de la remise BIAT 9437101 restait « à vérifier » alors que la piece
    existait (ACC-PAY-2026-08682, 27/11/2026). Le suivi annonce par « Aramex N: » est retire AVANT de chercher,
    et le numero qu'annonce « Chèque » passe devant — comme pour les traites (`_extract_traite_number`)."""
    ref = _ARAMEX_NUM_RE.sub(" ", reference_no or "")
    m = _CHEQUE_NUM_RE.search(ref) or _LEADING_NUM_RE.search(ref)
    return m.group(1) if m else None


def _extract_traite_number(reference_no: str):
    """N° de traite d'une PE du compte 'Traite Bancaire' : celui qu'annonce « Traite » / « Effet »,
    sinon le premier nombre HORS suivi Aramex. Fonction pure.

    ⚠️ LE PREMIER NOMBRE N'EST PAS TOUJOURS LA TRAITE. Les traites de Sté EGES-PLUS sont saisies
    « Aramex N: 51330111851 / Traite N° 011644580146 - Al Baraka Bank ». La regle generique prenait
    le suivi Aramex : l'encaissement « ENCAISSEMENT EFFET 011644580146 » (693,885 le 03/11/2026)
    ressortait orphelin « absent d'ERPNext » alors que la piece existait (ACC-PAY-2026-07075), et
    deux autres traites du meme client attendaient le meme sort (ACC-PAY-2026-07074 et -07077).
    Le suivi est retire AVANT de chercher : « Traite / Aramex N: … » ne doit pas rendre le suivi.
    """
    ref = _ARAMEX_NUM_RE.sub(" ", reference_no or "")
    m = _TRAITE_NUM_RE.search(ref)
    return m.group(1) if m else _extract_number(ref)


def _extract_aramex_number(reference_no: str):
    """N° de suivi Aramex, extrait UNIQUEMENT du motif 'Aramex N: <suivi>'.

    Le compte d'attente Aramex contient aussi des reglements d'une autre origine, dont le
    reference_no est du type 'WEB1-007803' (n° de commande web). Le regex generique en tirerait
    '007803', qui pourrait s'aligner par hasard sur un numero de l'advice Aramex et provoquer un
    appariement faux. Sans motif explicite -> None : la PE est ignoree (et diagnostiquee)."""
    m = _ARAMEX_NUM_RE.search(reference_no or "")
    return m.group(1) if m else None


#: La table des dettes soldees : ses lignes nomment la PE de DETTE (« Dettes - A&S »), que le
#: traitement de l'encaissement supprime a la validation.
_TABLE_DETTES = "Liste Dettes"


def nom_repris(table: str, docstatus_encaissement, ligne_creee, paiement_cree) -> bool:
    """Vrai si la ligne d'encaissement ne designe PAS le paiement qui porte aujourd'hui son nom. Pur.

    ⚠️ UN NOM DE PAIEMENT PEUT RESSERVIR. A la validation d'un encaissement de dettes, le traitement
    supprime la PE de dette et cree le reglement recu ; si la dette supprimee etait la DERNIERE PE
    numerotee, Frappe rend son numero a la serie et le nouveau reglement le reprend. La ligne
    « Liste Dettes », qui nommait la dette, semble alors designer le cheque recu.
    Cas reel : FM WATER PLUS, 16/12/2026 — dette ACC-PAY-2026-09024 (SAL-ORD-2026-05106, creee quelques
    minutes plus tot) soldee par le cheque 4001112 dans ENC-16-12-2026-00003 ; le cheque de 1 700,500
    nait 4 secondes plus tard sous le MEME nom ACC-PAY-2026-09024, passe pour « deja encaisse », sort du
    portefeuille, et la remise 90029256 creditee le 21/12 reste bloquee « Sans pièce ».

    Le signe sur : un paiement cree APRES la ligne qui le nomme n'est pas celui que la ligne designait.
    Limite aux dettes d'un encaissement VALIDE — sur un brouillon, une ligne de cheque, de traite ou
    de colis Aramex peut legitimement etre reorientee vers une PE plus recente
    (`ecarts._maj_ligne_brouillon`)."""
    if table != _TABLE_DETTES or int(docstatus_encaissement or 0) != 1:
        return False
    if not ligne_creee or not paiement_cree:
        return False
    return get_datetime(paiement_cree) > get_datetime(ligne_creee)


def already_encaissed_refs() -> set:
    """Ensemble des `ref_paiement` deja presents dans un Encaissement Paiement non annule
    (brouillon docstatus=0 OU soumis docstatus=1). Empeche de re-encaisser une meme PE.
    Un nom repris par un reglement plus recent que la ligne n'en fait pas partie (`nom_repris`)."""
    lignes = []
    for child in _ENCAISSEMENT_CHILD_TABLES:
        if not frappe.db.exists("DocType", child):
            continue
        for r in frappe.get_all(
            child,
            filters={"ref_paiement": ["is", "set"], "parenttype": "Encaissement Paiement"},
            fields=["ref_paiement", "parent", "creation"],
        ):
            if r["ref_paiement"]:
                lignes.append((child, r))
    if not lignes:
        return set()
    parents = {r["parent"] for _t, r in lignes}
    vivants = {
        d["name"]: d["docstatus"]
        for d in frappe.get_all(
            "Encaissement Paiement",
            filters={"name": ["in", list(parents)], "docstatus": ["!=", 2]},
            fields=["name", "docstatus"],
        )
    }
    # Date de creation des seuls paiements que nomme une dette d'un encaissement valide : c'est la
    # que le nom peut avoir ete repris.
    a_dater = {r["ref_paiement"] for t, r in lignes
               if t == _TABLE_DETTES and vivants.get(r["parent"]) == 1}
    crees = {}
    if a_dater:
        crees = {p["name"]: p["creation"] for p in frappe.get_all(
            "Payment Entry", filters={"name": ["in", list(a_dater)]}, fields=["name", "creation"])}
    consumed: set = set()
    for table, r in lignes:
        if r["parent"] not in vivants:
            continue
        if nom_repris(table, vivants[r["parent"]], r.get("creation"), crees.get(r["ref_paiement"])):
            continue
        consumed.add(r["ref_paiement"])
    return consumed


def consumed_bank_keys() -> dict:
    """Cles bancaires DEJA encaissees, par flux, lues sur les Encaissement Paiement non annules :

        cheque   -> `bon_remise` de Liste Cheque              = n° de bon de remise ('90028160')
        traite   -> `bon_remise` de Liste Traite Bancaire     = reference bancaire ('FT26198BPZR0')
        aramex   -> `n_virement` de Liste Aramex              = reference bancaire ('FT26209ZZCTH')
        virement -> `n_chèque` de Liste des Dettes client     = reference bancaire ('FT26211D5NMC')

    (Conventions verifiees sur les saisies manuelles historiques : le code produit les memes cles,
    la dedup couvre donc aussi tout l'existant.)

    Sert de garde-fou AMONT dans `matching` : `already_encaissed_refs` ecarte les Payment Entry
    deja consommees, mais pas le MOUVEMENT bancaire. Sans ca, chaque run reprend tous les depots
    de la fenetre d'export (55 jours), y compris ceux encaisses depuis longtemps — pour les
    cheques cela relance une extraction OpenAI PAYANTE par bordereau, et cela noie les
    diagnostics sous des lignes 'aucune PE en attente' sans objet."""
    keys = {"cheque": set(), "traite": set(), "aramex": set(), "virement": set()}
    for doctype, field, flux in (("Liste Cheque", "bon_remise", "cheque"),
                                 ("Liste Traite Bancaire", "bon_remise", "traite"),
                                 ("Liste Aramex", "n_virement", "aramex"),
                                 ("Liste des Dettes client", "n_chèque", "virement")):
        if not frappe.db.exists("DocType", doctype):
            continue
        rows = frappe.get_all(doctype, filters={field: ["is", "set"],
                                                "parenttype": "Encaissement Paiement"},
                              fields=[field, "parent"])
        if not rows:
            continue
        alive = {d["name"] for d in frappe.get_all(
            "Encaissement Paiement",
            filters={"name": ["in", list({r["parent"] for r in rows})], "docstatus": ["!=", 2]},
            fields=["name"])}
        for r in rows:
            if r.get(field) and r["parent"] in alive:
                keys[flux].add(str(r[field]).strip())
    return keys


def documents_par_cle_bancaire() -> dict:
    """Meme balayage que `consumed_bank_keys`, mais on GARDE le document. -> {flux: {cle: nom}}

    ⚠️ LE REGISTRE NE RETIENT PAS QUEL ENCAISSEMENT A CONSOMME LA CLE. `classify._resoudre_flux`
    pose `document_type = "Encaissement Paiement"` et laisse `document_name` vide : il lui suffit
    de savoir que la cle est consommee. A l'ecran, cela donne un mouvement identifie qui ne dit
    pas PAR QUOI — 23 encaissements de juillet dans ce cas. Cette fonction refait le lien a la
    lecture, sans rien ecrire.
    """
    par_flux = {"cheque": {}, "traite": {}, "aramex": {}, "virement": {}}
    for doctype, field, flux in (("Liste Cheque", "bon_remise", "cheque"),
                                 ("Liste Traite Bancaire", "bon_remise", "traite"),
                                 ("Liste Aramex", "n_virement", "aramex"),
                                 ("Liste des Dettes client", "n_chèque", "virement")):
        if not frappe.db.exists("DocType", doctype):
            continue
        rows = frappe.get_all(doctype, filters={field: ["is", "set"],
                                                "parenttype": "Encaissement Paiement"},
                              fields=[field, "parent"])
        if not rows:
            continue
        alive = {d["name"] for d in frappe.get_all(
            "Encaissement Paiement",
            filters={"name": ["in", list({r["parent"] for r in rows})], "docstatus": ["!=", 2]},
            fields=["name"])}
        for r in rows:
            if r.get(field) and r["parent"] in alive:
                par_flux[flux].setdefault(str(r[field]).strip(), r["parent"])
    return par_flux


# Cles bancaires citees par la `reference_no` d'une Payment Entry.
#   cheques  -> « 0000528-BIAT / BR:90028245 »            (BR: + n° de bon de remise)
#   traites  -> « 11376605424- / RE:FT26198BPZR0 »        (RE: + reference bancaire)
#   aramex   -> « Aramex N: 5133... Virement recu N: FT26216X2T8Z »
#   virements-> « FT26211D5NMC - Banque Zitouna »
_RX_BON = re.compile(r"BR:\s*(\d+)")
_RX_REF = re.compile(r"\b([A-Z]{2}\d{2,}[A-Z0-9]{4,})\b")


def montants_par_cle_bancaire() -> dict:
    """{cle bancaire -> montant total COMPTABILISE sur le compte bancaire}.

    Sert a mesurer l'ECART DE PAIEMENT : ce que la banque a credite pour une operation, face a ce
    qui a ete porte au compte bancaire pour cette meme operation.

    /!\\ On somme les PAYMENT ENTRY postees sur le compte, PAS les lignes d'`Encaissement Paiement`.
    Les lignes d'encaissement sont l'ENTREE du traitement, pas son resultat : re-saisir un cheque
    deja encaisse y laisse deux lignes, alors que le server script ANNULE puis REMPLACE la Payment
    Entry d'origine — la comptabilite, elle, n'a jamais double. Mesurer sur les lignes produisait
    donc de faux ecarts (verifie : 4 « doublons » sur 5 n'en etaient pas).
    """
    rows = frappe.db.sql("""
        select reference_no, paid_amount
        from `tabPayment Entry`
        where docstatus = 1 and ifnull(reference_no, '') != ''
          and (paid_to = %(c)s or paid_from = %(c)s)
    """, {"c": BANK_ACCOUNT}, as_dict=True)

    totaux: dict = {}
    for r in rows:
        ref = r.reference_no or ""
        cles = set(_RX_BON.findall(ref)) | set(_RX_REF.findall(ref))
        montant = flt(r.paid_amount, 3)
        for cle in cles:
            totaux[cle] = round(totaux.get(cle, 0.0) + montant, 3)
    return totaux


def reference_hors_client(suivi, bon) -> str:
    """Le « Numéro de référence » d'une recette hors client : la convention des paiements de
    chèque (« <n° du chèque> / BR:<n° de bon de remise> »), posée sur une écriture de journal."""
    return "{0} / BR:{1}".format(str(suivi or "").strip(), str(bon or "").strip())


def recettes_hors_client_par_cle() -> dict:
    """{n° de bon de remise -> {"montant": x, "pieces": [écritures]}} : les chèques d'un bordereau
    qui ne viennent PAS d'un client (remboursement d'assurance, d'un fournisseur, d'un organisme).

    Cas réel du 25/12/2026 : bordereau 90029296 crédité 4 480,187, dont 3 792,187 du chèque
    0072610 de « ZT GENERAL INDEMNISATION ». Aucun paiement de client ne peut le porter : il passe
    par une ÉCRITURE banque / compte (`ecarts.resoudre_hors_client`) dont la référence suit la
    convention des paiements de chèque. `montants_par_cle_bancaire` ne lit que les Payment Entry ;
    sans ce complément le bordereau resterait « il manque 3 792,187 » pour toujours.

    Lu sur les écritures VALIDÉES qui touchent le compte de la banque : une écriture annulée ne
    compte plus, une écriture corrigée (annulée puis refaite) garde sa référence et compte encore.
    """
    rows = frappe.db.sql("""
        select je.name, je.cheque_no, sum(a.debit) - sum(a.credit) as montant
        from `tabJournal Entry` je
        join `tabJournal Entry Account` a on a.parent = je.name
        where je.docstatus = 1 and je.cheque_no like %(motif)s and a.account = %(c)s
        group by je.name, je.cheque_no
    """, {"motif": "%BR:%", "c": BANK_ACCOUNT}, as_dict=True)
    par_cle: dict = {}
    for r in rows:
        for cle in set(_RX_BON.findall(r.cheque_no or "")):
            e = par_cle.setdefault(cle, {"montant": 0.0, "pieces": []})
            e["montant"] = round(e["montant"] + flt(r.montant, 3), 3)
            e["pieces"].append(r.name)
    return par_cle


#: Les comptes ou atterrit une piece REVENUE IMPAYEE, sortie de la banque apres coup.
COMPTES_IMPAYES = ("Chèques sans provision - A&S", "Traite Bancaire sans provision - A&S")


#: Le n° de la piece impayee ouvre son `reference_no` : « 0001170-BIAT / BR:90028502 / Impayé FT… »
_RX_NUM_PIECE = re.compile(r"^\s*([^-/\s]+)")


def impayes_par_cle_bancaire() -> dict:
    """{cle bancaire -> {"total": x, "pieces": [{piece, cheque, client, montant}]}}.

    Le DETAIL de `montants_impayes_par_cle_bancaire`. Savoir qu'il manque 3 800,982 sur une
    remise ne sert a rien si l'on ne sait pas QUEL cheque de QUEL client est revenu : c'est
    ce qu'il faut lire a l'ecran pour appeler le client (demande utilisateur 17/09/2026).
    """
    rows = frappe.db.sql("""
        select name, reference_no, paid_amount, party
        from `tabPayment Entry`
        where docstatus = 1 and ifnull(reference_no, '') != ''
          and paid_to in %(comptes)s
    """, {"comptes": COMPTES_IMPAYES}, as_dict=True)
    index: dict = {}
    for r in rows:
        ref = r.reference_no or ""
        num = _RX_NUM_PIECE.match(ref)
        piece = {"piece": r.name, "cheque": num.group(1) if num else "",
                 "client": r.party or "", "montant": flt(r.paid_amount, 3)}
        for cle in set(_RX_BON.findall(ref)) | set(_RX_REF.findall(ref)):
            e = index.setdefault(cle, {"total": 0.0, "pieces": []})
            e["total"] = round(e["total"] + piece["montant"], 3)
            e["pieces"].append(piece)
    return index


def montants_impayes_par_cle_bancaire() -> dict:
    """{cle bancaire -> montant REPRIS par la banque, sorti du compte apres coup}.

    LE PENDANT DE `montants_par_cle_bancaire`, ET IL LUI EST INDISPENSABLE. Quand un cheque
    d'une remise revient impaye, son paiement quitte le compte bancaire pour
    « Chèques sans provision » (cf. encaissement/impayes.py) : la somme portee au compte pour
    cette remise baisse d'autant, et le credit de la remise paraissait soudain incomplet.
    Cas reel du 16/09/2026 : la remise 90028502, creditee 1 788 par la banque, n'affichait plus
    que 1 672 comptabilises et un ecart de +116 signale en rouge — alors que rien ne manque, les
    116 ont ete repris par la banque et le debit « Cheque repris » les porte, identifie.

    La cle est citee dans le `reference_no` du paiement bascule, qui conserve celui d'origine
    (« 0001170-BIAT / BR:90028502 / Impayé FT… »).
    """
    return {cle: e["total"] for cle, e in impayes_par_cle_bancaire().items()}


def paiements_par_cle_bancaire(compte: str | None = None) -> dict:
    """{cle bancaire -> [noms de Payment Entry]}. Le pendant nomme de `montants_par_cle_bancaire`.

    ⚠️ CE SONT LES PAYMENT ENTRY DE REMPLACEMENT, PAS CELLES DU BORDEREAU. Le `ref_paiement` des
    lignes d'`Encaissement Paiement` pointe vers la piece d'ORIGINE, que le server script annule
    et remplace a la soumission : sur ce site, 1 894 lignes sur 1 894 designent une Payment Entry
    disparue. Les pieces vivantes sont les nouvelles, reconnaissables a la cle bancaire citee dans
    leur `reference_no` (« … / BR:90027975 »). C'est par la qu'un credit retrouve les factures
    qu'il solde.

    `compte` : le compte de la banque dont on lit le releve (Zitouna par defaut). UN compte a la
    fois (09/12/2026) : les cheques remis a la BIAT portent aussi « BR:<n°> », mais sur le compte
    BIAT — les lire avec Zitouna melangerait les bordereaux des deux banques.
    """
    rows = frappe.db.sql("""
        select name, reference_no
        from `tabPayment Entry`
        where docstatus = 1 and ifnull(reference_no, '') != ''
          and (paid_to = %(c)s or paid_from = %(c)s)
    """, {"c": compte or BANK_ACCOUNT}, as_dict=True)

    par_cle: dict = {}
    for r in rows:
        ref = r.reference_no or ""
        for cle in set(_RX_BON.findall(ref)) | set(_RX_REF.findall(ref)):
            par_cle.setdefault(cle, []).append(r.name)
    return par_cle


def _pending_pes(paid_to: str, exclude: set, extractor=None) -> list:
    """PE 'Receive' soumises sur le compte d'attente `paid_to`, non deja encaissees.
    `extractor(reference_no)` derive le n° servant a l'appariement (defaut : suite de chiffres)."""
    extractor = extractor or _extract_number
    # Un cheque impaye REDEPOSE ou REMPLACE (customization_app.caisse_impayes) est un transfert
    # interne depuis « Chèques sans provision » vers le portefeuille : il doit partir sur un
    # bordereau comme n'importe quel cheque. ERPNext lui efface le client : on le lit sur la
    # piece d'origine (`custom_impaye_origine`).
    avec_origine = frappe.db.has_column("Payment Entry", "custom_impaye_origine")
    pes = frappe.get_all(
        "Payment Entry",
        filters={
            "company": COMPANY,
            "payment_type": ["in", ["Receive", "Internal Transfer"]],
            "paid_to": paid_to,
            "docstatus": 1,
        },
        fields=["name", "party", "reference_no", "reference_date", "posting_date", "paid_amount",
                "payment_type", "paid_from"]
               + (["custom_impaye_origine"] if avec_origine else []),
        order_by="reference_date asc",
    )
    out = []
    for pe in pes:
        if pe["name"] in exclude:
            continue
        if pe.get("payment_type") == "Internal Transfer":
            if pe.get("paid_from") not in COMPTES_IMPAYES:
                continue          # un autre transfert interne n'est pas une piece a remettre
            origine = pe.get("custom_impaye_origine")
            if origine:
                pe["party"] = frappe.db.get_value("Payment Entry", origine, "party")
            pe["regularisation"] = origine
        pe["numero"] = extractor(pe.get("reference_no"))
        out.append(pe)
    return out


def get_pending_cheques(exclude: set = None) -> list:
    """PE cheque en attente (paid_to = 'Chèques - A&S')."""
    return _pending_pes(CHEQUE_ACCOUNT, exclude if exclude is not None else already_encaissed_refs())


def get_pending_traites(exclude: set = None) -> list:
    """PE traite bancaire en attente (paid_to = 'Traite Bancaire - A&S')."""
    return _pending_pes(TRAITE_ACCOUNT, exclude if exclude is not None else already_encaissed_refs(),
                        extractor=_extract_traite_number)


def get_pending_aramex(exclude: set = None) -> list:
    """PE COD Aramex en attente (paid_to = 'Livraison Aramex - A&S')."""
    return _pending_pes(ARAMEX_ACCOUNT, exclude if exclude is not None else already_encaissed_refs(),
                        extractor=_extract_aramex_number)


def get_pending_dettes(exclude: set = None) -> list:
    """Dettes clients en attente de reglement (paid_to = 'Dettes - A&S').

    Ici `reference_no` n'est pas un numero de cheque mais le SALES ORDER d'origine
    ('SAL-ORD-2026-02413') — c'est ce que la table `Liste Dettes` attend dans son champ `bl`.
    Quelques lignes historiques portent un libelle libre ('Dette a comprendre', 'Timbre fiscal
    06-2025') : `bl` est alors laisse vide, et le server script retrouve la piece via la premiere
    reference de la Payment Entry."""
    exclude = exclude if exclude is not None else already_encaissed_refs()
    pes = frappe.get_all(
        "Payment Entry",
        filters={"company": COMPANY, "payment_type": "Receive",
                 "paid_to": DETTE_ACCOUNT, "docstatus": 1},
        fields=["name", "party", "reference_no", "reference_date", "posting_date", "paid_amount"],
        order_by="posting_date asc, name asc",     # anciennete : base de l'imputation FIFO
    )
    out = []
    for pe in pes:
        if pe["name"] in exclude:
            continue
        ref = (pe.get("reference_no") or "").strip()
        pe["sales_order"] = ref if frappe.db.exists("Sales Order", ref) else None
        out.append(pe)
    return out


def get_pending_dettes_aramex(exclude: set = None, aujourd_hui=None) -> list:
    """Reliquats de dette CLIENT restes sur le compte Aramex, sans numero de suivi.

    POURQUOI CE VIVIER EXISTE
    -------------------------
    Quand une commande livree en COD par Aramex n'est reglee que PARTIELLEMENT, le solde impaye
    reste sur le compte d'attente D'ORIGINE — 'Livraison Aramex - A&S' — et non sur 'Dettes - A&S'.
    Cas reel : commande WEB1-007803 de 46 DT, 6 DT encaisses (ENC-22-07-2026-00003), les 40 DT
    restants demeurent sur la PE ACC-PAY-2026-04820. Le client a ensuite vire ces 40 DT lui-meme.

    Ce reliquat etait INATTEIGNABLE par les deux flux a la fois :
      - `match_aramex` apparie par numero d'advice, et ce reliquat n'en a aucun ;
      - `match_virements` ne regardait que 'Dettes - A&S'.

    LE DISCRIMINANT EST L'ABSENCE DE NUMERO DE SUIVI. Une PE du compte Aramex qui en porte un
    (33 sur 36 en aout 2026) attend une remise d'Aramex et ne doit PAS entrer ici.

    SAUF UNE DETTE ARAMEX ANCIENNE (11/12/2026). Une PE avec n° de suivi encore ouverte
    `ARAMEX_DELAI_DETTE_JOURS` jours apres sa date, Aramex ne la remettra plus : c'est le client
    qui la regle, par virement. Cas reel : Sté EGES-PLUS, colis 51330109106 du 11/03/2026
    (ACC-PAY-2026-01141, 471,600), vire le 10/12/2026 (« VIR TN AUTRE BQ STE E G E S-PLUS ») ; le
    robot ne voyait aucune dette a ce client et a impute le virement a FM WATER PLUS (mot commun
    « PLUS »). La PE RESTE sur le compte Aramex (decision du proprietaire : on ne la deplace pas) et
    reste aussi visible du flux aramex (`get_pending_aramex`) si la remise arrivait malgre tout ;
    le robot peut seulement la voir quand le client vire lui-meme.

    DESTINATION : LA TABLE DETTES, comme n'importe quelle dette
    ----------------------------------------------------------
    C'est un virement client recu qui solde une dette : le compte d'attente d'origine ne change
    pas sa nature. La branche dettes du server script convient d'ailleurs telle quelle — elle
    supprime la Payment Entry qu'on lui designe SANS regarder son `paid_to` (donc le compte
    Aramex est solde de la meme facon) puis cree une PE 'Débiteurs -> Zitouna' au prorata. Elle
    accepte en plus le paiement PARTIEL et le virement GROUPE, que la branche aramex ne sait pas
    faire (celle-ci deplace la PE en entier).

    /!\ `sales_order` est volontairement laisse a None. Le server script ne met a jour le
    `payment_schedule` du Sales Order que s'il y trouve une echeance « Dette non payée » d'un
    montant STRICTEMENT egal — or l'encaissement Aramex anterieur a REMPLACE ce payment_schedule
    par une ligne unique du montant remis (6 DT pour WEB1-007803). Fournir `bl` ferait donc
    chercher une echeance de 40 DT qui n'existe plus, et le script n'ecrirait rien en silence.
    Sans `bl`, il retrouve la piece via la premiere reference de la Payment Entry — le chemin
    deja prevu pour les dettes a libelle libre.
    """
    exclude = exclude if exclude is not None else already_encaissed_refs()
    limite = add_days(getdate(aujourd_hui), -ARAMEX_DELAI_DETTE_JOURS)
    out = []
    for pe in _pending_pes(ARAMEX_ACCOUNT, exclude, extractor=_extract_aramex_number):
        if pe.get("numero"):
            depuis = pe.get("posting_date") or pe.get("reference_date")
            if not depuis or getdate(depuis) > limite:
                continue          # remise Aramex encore attendue
            pe["aramex_ancienne"] = 1
        pe["sales_order"] = None
        pe["origine_compte"] = ARAMEX_ACCOUNT
        out.append(pe)
    return out


def sans_pieces_prises(dettes: list, lignes: list) -> list:
    """`dettes` sans celles qu'une ligne d'un autre flux du meme passage encaisse deja (`ref_paiement`)."""
    prises = {l.get("ref_paiement") for l in lignes or [] if l.get("ref_paiement")}
    return [d for d in dettes or [] if d["name"] not in prises]


def dette_matches_schedule(sales_order: str, valeur: float) -> bool:
    """Le Sales Order porte-t-il bien une echeance 'Dette non payée' du montant `valeur` ?

    Le server script apparie la ligne de detail a l'echeance par EGALITE STRICTE
    (`iterm.payment_amount == ipay.valeur`) et, s'il ne trouve rien, ne fait RIEN : ni erreur, ni
    message — la dette resterait ouverte alors que le brouillon parait complet. On verifie donc
    en amont, pour transformer un echec muet en diagnostic."""
    if not sales_order:
        return True          # sans `bl`, le script passe par les references de la PE, pas par l'echeance
    rows = frappe.get_all("Payment Schedule",
                          filters={"parent": sales_order, "parenttype": "Sales Order",
                                   "mode_of_payment": "Dette non payée"},
                          fields=["payment_amount"])
    return any(abs((r["payment_amount"] or 0) - (valeur or 0)) < 0.0005 for r in rows)


def bank_refs_already_booked(references) -> dict:
    """Les references bancaires de `references` deja portees par le `reference_no` d'une
    Payment Entry soumise -> {reference: [{"name", "party"}, ...]}.

    Un dict pour garder LESQUELLES : l'identification bancaire doit pouvoir montrer la
    piece et son client, pas seulement dire « une PE existe » (demande utilisateur
    28/08/2026). Les tests d'appartenance (`ref in booked`) restent valables tels quels.

    Sert de garde-fou pour le flux virement : quand le comptable a deja saisi l'encaissement a la
    main, il ne faut pas en creer un second. Le rapprochement le signale (la dette d'origine, elle,
    reste ouverte sur 'Dettes - A&S') mais ne produit aucune ligne."""
    refs = {str(r).strip() for r in (references or []) if str(r or "").strip()}
    if not refs:
        return {}
    rows = frappe.get_all("Payment Entry",
                          filters={"docstatus": 1, "reference_no": ["is", "set"]},
                          fields=["name", "party", "reference_no"])
    booked = {}
    for r in rows:
        ref_no = r["reference_no"] or ""
        for ref in refs:
            if ref in ref_no:
                booked.setdefault(ref, []).append({"name": r["name"], "party": r["party"]})
    return booked


def etat_encaissements_par_cle() -> dict:
    """Etat des Encaissement Paiement consommant chaque cle bancaire, pour l'identification :

        {"docs":     {flux: {cle: nom de l'encaissement}},        # = documents_par_cle_bancaire
         "etats":    {nom: {"docstatus": 0|1, "ecarts_bloquants": n}},
         "montants_brouillon": {flux: {cle: somme des lignes du brouillon}},
         "sans_brouillon": {(flux, cle): [ecarts a traiter qu'aucun brouillon ne porte]}}

    Pourquoi les montants de brouillon : `montants_par_cle_bancaire` mesure les PAYMENT ENTRY
    postees sur le compte bancaire — or un encaissement encore en BROUILLON n'a rien poste. Pour
    afficher « le montant trouve dans ERPNext » d'un mouvement couvert par un brouillon (demande
    utilisateur 2026-08-18), la seule source est la somme de ses lignes. Le risque de double
    ligne documente sur `montants_par_cle_bancaire` ne s'applique pas : on ne lit QUE des
    brouillons, dont les PE n'ont pas encore ete remplacees."""
    from bank_retenue_sync.encaissement import ecarts

    docs = documents_par_cle_bancaire()
    noms = {n for par_cle in docs.values() for n in par_cle.values()}
    etats, montants = {}, {"cheque": {}, "traite": {}, "aramex": {}, "virement": {}}
    sans_brouillon = ecarts.sans_brouillon_par_cle()
    if not noms:
        return {"docs": docs, "etats": etats, "montants_brouillon": montants,
                "sans_brouillon": sans_brouillon}

    for d in frappe.get_all("Encaissement Paiement",
                            filters={"name": ["in", list(noms)]},
                            fields=["name", "docstatus"]):
        etats[d["name"]] = {"docstatus": d["docstatus"], "ecarts_bloquants": 0}
    if frappe.db.exists("DocType", "BRS Ecart Encaissement"):
        for e in frappe.get_all("BRS Ecart Encaissement",
                                filters={"encaissement": ["in", list(noms)],
                                         "bloquant": 1, "statut": "À traiter"},
                                fields=["encaissement"]):
            if e["encaissement"] in etats:
                etats[e["encaissement"]]["ecarts_bloquants"] += 1

    brouillons = [n for n, e in etats.items() if e["docstatus"] == 0]
    if brouillons:
        for doctype, cle_field, val_field, flux in (
                ("Liste Cheque", "bon_remise", "valeur", "cheque"),
                ("Liste Traite Bancaire", "bon_remise", "valeur", "traite"),
                ("Liste Aramex", "n_virement", "valeur", "aramex"),
                ("Liste des Dettes client", "n_chèque", "valeur_du_cheque", "virement")):
            if not frappe.db.exists("DocType", doctype):
                continue
            for r in frappe.get_all(doctype,
                                    filters={"parent": ["in", brouillons],
                                             cle_field: ["is", "set"]},
                                    fields=[cle_field, val_field]):
                cle = str(r[cle_field]).strip()
                if not cle:
                    continue
                montants[flux][cle] = round(
                    montants[flux].get(cle, 0.0) + flt(r[val_field]), 3)
    return {"docs": docs, "etats": etats, "montants_brouillon": montants,
            "sans_brouillon": sans_brouillon}
