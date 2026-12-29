"""Emettre sur TEJ le certificat de la retenue prelevee sur une facture d'achat.

L'AUTRE SENS DU FLUX, ET IL N'EXISTAIT PAS
------------------------------------------
Tout le module `tej` lit des certificats RECUS : ceux que nos clients emettent quand ils nous
retiennent 1 %. Ici c'est l'inverse — nous retenons 1 % a un fournisseur local, et c'est A NOUS
de le declarer sur le portail et de lui remettre son certificat. Sans ce geste, le fournisseur ne
peut pas imputer la retenue, et la somme retenue reste due au Tresor sans preuve de versement.

Le service sait le faire (`POST /jobs/tej/certificats-emis`), l'app ne le lui avait jamais demande.

⚠️ LA REPETITION D'ABORD, LA SOUMISSION ENSUITE — ET C'EST LE SERVICE QUI L'IMPOSE. `dry_run` vaut
`true` par defaut cote TEJ : le job remplit tout le formulaire, RELEVE LES MONTANTS QUE LE PORTAIL
CALCULE, et s'arrete avant « Valider ». On s'en sert comme d'un controle : si la retenue calculee
par TEJ ne tombe pas sur celle que porte la facture, il y a desaccord entre notre comptabilite et
l'administration, et personne ne doit soumettre avant de savoir pourquoi.

⚠️ CE QUI EST ENVOYE EST DECLARATIF ET IRREVERSIBLE. Un certificat soumis se lit chez le
fournisseur et chez l'administration ; l'annuler laisse une trace (l'export en montre deux a
l'etat « ANNULE »). Rien ne part donc sans un `dry_run=False` explicite, demande a l'ecran.

⚠️ LE PDF EST LA MEMOIRE — POUR UN CERTIFICAT, ET SEULEMENT POUR LUI. On ne stocke la reference du
certificat nulle part ailleurs que dans le NOM du PDF attache a la facture
(`certificat_ras_<reference>.pdf`, cf. `tej/pdf.py`) : pas de champ a migrer, et le justificatif et
sa trace ne peuvent pas diverger.

⚠️ MAIS UN DEPOT N'A NI REFERENCE NI PDF, DONC RIEN NE PEUT LE PORTER. « Valider » n'emet pas un
certificat : TEJ enregistre un DEPOT qu'il analyse ensuite, et le certificat n'existe qu'apres.
Entre les deux, la declaration EST PARTIE et cette doctrine ne sait rien en dire — c'est pour ce
seul cas qu'existe `BRS Depot TEJ` (cf. `tej/depot.py`).
"""
from __future__ import annotations

import re

import frappe
from frappe import _
from frappe.utils import flt, getdate

from bank_retenue_sync.achat import regles
from bank_retenue_sync.tej import depot as M_depot
from bank_retenue_sync.tej import matricule, pdf


#: Qui prépare, soumet, répète et suit un certificat de retenue : la comptabilité, et depuis le 31/10/2026 les
#: employés qui saisissent les factures d'achat (décision utilisateur ; la même liste partout, cf. `preparer`).
ROLES_CERTIFICAT = ["System Manager", "Accounts Manager", "Purchase Manager", "Purchase User"]

ROUTE_CREER = "/jobs/tej/certificats-emis"
ROUTE_JOB_PDF_EMIS = "/jobs/tej/certificats-emis/pdf"
ROUTE_JOB_EXPORT = "/jobs/tej/certificats-emis/export"
ROUTE_EXPORT = "/tej/certificats-emis/export/latest"
#: Liste des exports, avec leur date de GENERATION — la seule mesure de ce que le controle voit.
ROUTE_LISTE_EXPORT = "/tej/certificats-emis/export"

# Un certificat ANNULE ne bloque pas une nouvelle emission : c'est justement pour cela qu'on
# l'annule. Seul un certificat vivant interdit d'en refaire un.
ETATS_VIVANTS = ("REÇUE", "RECUE", "EN COURS", "VALIDÉE", "VALIDEE")

# Delai large : le job pilote un navigateur sur le portail, formulaire compris.
DELAI_JOB = 900


def _reglage(champ, defaut=None):
    try:
        v = frappe.db.get_single_value("Bank Retenue Sync Settings", champ)
        return defaut if v in (None, "") else v
    except Exception:
        return defaut


def type_operation() -> str:
    return (_reglage("tej_emis_type_operation", "") or "").strip()


def operation() -> str:
    return (_reglage("tej_emis_operation", "") or "").strip()


#: Sous ce reliquat, l'ecart entre le HT de la facture et la somme des bases reconstituees vient
#: des ARRONDIS, pas d'une part exoneree : il est absorbe par la plus grosse base plutot que de
#: partir en operation a 0 % que personne n'a voulu declarer.
RELIQUAT_NEGLIGEABLE = 0.05


def ventiler(lignes_taxes, net_total) -> dict:
    """Le HT reparti par taux de TVA, et ce qui l'en empeche. Fonction pure.

    -> {"operations": [{"taux_tva": int, "montant_ht": float}], "manque": str}

    ⚠️ « UN SEUL TAUX OU RIEN » N'ETAIT PAS UNE REGLE DE TEJ, C'ETAIT UNE LIMITE QU'ON S'IMPOSAIT.
    Le contrat du service (`TejCertCreateRequest.operations`, une liste sans maximum, « un bloc par
    taux de TVA ») et le scraper, qui clique « + Opération » autant de fois qu'il y a d'operations,
    disent l'inverse : un certificat porte AUTANT D'OPERATIONS QUE DE TAUX. Refuser les factures a
    19 % et 7 % laissait leur retenue sans certificat — le fournisseur ne pouvait pas l'imputer.

    ⚠️ LA BASE SE RECONSTITUE DEPUIS LA TVA, ELLE NE SE REPARTIT PAS AU PRORATA. C'est ce que TEJ
    demande : le HT DE CHAQUE TAUX, pas un HT global qu'il faudrait decouper. Chaque taux donne le
    sien en divisant SA TVA NETTE par lui — 35 a 7 % font 500 de HT (35 / 0,07), 190 a 19 % en
    font 1 000 (190 / 0,19). Un prorata du HT total se tromperait des que la facture porte une
    ligne exoneree, et c'est precisement le cas que ce module doit savoir declarer.

    « NETTE », parce que plusieurs lignes peuvent porter le meme taux et se corriger : 190 puis
    −19 font 171, donc 900 de HT — pas 1 000. La somme par taux vient donc AVANT la division, et
    la correction compte quelle que soit sa forme — un montant negatif, ou une ligne « Deduct »,
    qui est la façon dont ERPNext l'ecrit d'ordinaire.

    Le HT de la piece (`net_total`) ne sert donc pas a repartir : il sert de CONTROLE. Ce que les
    bases ne couvrent pas est exonere (operation a 0 %), ce qu'elles depassent est une incoherence
    (manque), et un ecart d'arrondi sous 0,05 DT tranche en faveur du HT de la piece.

    ⚠️ ET LE HT NON COUVERT PAR UNE LIGNE DE TVA EST DECLARE A 0 %. C'est la part exoneree : la
    laisser dehors ferait calculer par TEJ une retenue inferieure a celle que porte la facture —
    le controle d'ecart apres repetition reste le garde-fou de cette hypothese. Une facture
    ENTIEREMENT exoneree — une ligne « TVA 0 % » explicite, ou un taux dont les lignes s'annulent —
    se declare donc d'un bloc a 0 %, comme elle le faisait avant la ventilation. Seule une piece
    SANS AUCUNE ligne de TVA lisible reste bloquee : la, on ne sait rien.

    ⚠️ LA TVA LUE EST CELLE D'APRES REMISE, PARCE QUE `net_total` L'EST. Une remise globale sur le
    total TTC laisse `tax_amount` a sa valeur d'avant remise et ne remplit que
    `tax_amount_after_discount_amount` ; reconstituer la base sur la premiere donnait 1 000 la ou
    la facture porte 900, et une facture parfaitement coherente se faisait refuser. La cle absente
    (une ecriture de journal n'en a pas), le montant brut fait foi.

    Les manques sont ecrits en clair, sans `_()` : comme `achat/regles`, cette fonction ne parle a
    personne — ni base, ni cache de traductions — et c'est ce qui la rend testable sans site.
    """
    # ⚠️ D'ABORD LA TVA NETTE PAR TAUX, LA BASE ENSUITE. Une facture peut porter DEUX lignes du
    # meme taux qui se corrigent — +190 puis −19 pour une reprise, soit 171 de TVA reelle sur
    # 900 de HT. Reconstituer la base ligne par ligne en ignorant la negative rendait 1 000 face
    # a 900, et faisait refuser une facture parfaitement coherente.
    montants = {}
    for l in lignes_taxes or []:
        compte = l.get("account_head") or ""
        # ⚠️ LA MEME LECTURE QUE PARTOUT AILLEURS, CASSE COMPRISE : « tva 7 % » est un compte de
        # TVA autant que « TVA 19% ». Ecarte ici, il ne formait aucune base — ses 500 DT de HT
        # partaient en operation a 0 %, et rien ne le disait.
        if not regles.est_compte_tva(compte):
            continue
        taux = regles.taux_tva_du_compte(compte)
        montant = round(float(montant_apres_remise(l) or 0), 3)
        # ⚠️ UNE REPRISE DE TVA S'ECRIT AUSSI EN « DEDUCT », ET C'EST MEME LA FAÇON NORMALE DE
        # L'ECRIRE DANS ERPNEXT : le sens de la ligne EST son signe. Ecarter les « Deduct » des
        # comptes de TVA revenait a declarer la TVA d'avant la reprise — 190 la ou la facture en
        # porte 171, donc 1 000 de base face a 900 de HT, et un refus pour incoherence.
        if (l.get("add_deduct_tax") or "Add") == "Deduct":
            montant = -montant
        if taux is None:
            # Une ligne de modele restee a zero n'apprend rien et ne doit rien bloquer ; la meme
            # ligne AVEC un montant porte une TVA dont on ne sait pas le taux, et la, on refuse.
            if not montant:
                continue
            return {"operations": [],
                    "manque": "le taux de TVA ne se lit pas sur le compte « %s » : le portail "
                              "attend un taux par opération" % compte}
        montants[taux] = round(montants.get(taux, 0.0) + montant, 3)

    if not montants:
        return {"operations": [],
                "manque": "aucune ligne de TVA sur cette pièce : sans elle, le montant HT ne "
                          "peut pas être réparti par taux"}

    bases = {}
    for taux, tva in montants.items():
        if tva < 0:
            return {"operations": [],
                    "manque": "la TVA du taux %s %% est négative (%s) : cette pièce ne se "
                              "déclare pas en l'état" % (taux, tva)}
        # Ni un taux 0 %, ni un taux dont les lignes s'annulent ne donnent de base a reconstituer :
        # leur HT n'est pas perdu pour autant, il tombe dans le reliquat et part declare a 0 %.
        if taux and tva:
            # Le HT de ce taux : sa TVA divisee par lui (35 a 7 % -> 500).
            bases[taux] = round(tva * 100.0 / taux, 3)

    ht = round(float(net_total or 0), 3)
    reliquat = round(ht - round(sum(bases.values()), 3), 3)
    if reliquat < -RELIQUAT_NEGLIGEABLE:
        return {"operations": [],
                "manque": "la TVA ne correspond pas au HT : les bases reconstituées par taux "
                          "totalisent %s, au-delà du HT de %s"
                          % (round(sum(bases.values()), 3), ht)}

    operations = [{"taux_tva": t, "montant_ht": b} for t, b in bases.items()]
    if abs(reliquat) <= RELIQUAT_NEGLIGEABLE:
        if reliquat and operations:
            # Un millime d'arrondi ne fait pas une part exoneree : la plus grosse base l'absorbe,
            # et la somme des operations retombe exactement sur le HT de la piece.
            plus_grosse = max(operations, key=lambda o: o["montant_ht"])
            plus_grosse["montant_ht"] = round(plus_grosse["montant_ht"] + reliquat, 3)
    else:
        operations.append({"taux_tva": 0, "montant_ht": reliquat})
    if not operations:
        # Une exoneration declaree sur un HT nul : le certificat n'aurait aucune operation, et le
        # service les exige (`operations` a `min_length=1`). Le dire vaut mieux que l'envoyer.
        return {"operations": [],
                "manque": "le montant HT est nul : il n'y a rien à déclarer sur ce certificat"}
    return {"operations": sorted(operations, key=lambda o: -o["taux_tva"]), "manque": ""}


def montant_apres_remise(ligne_taxe):
    """La TVA d'une ligne, celle qui correspond au `net_total` de la piece. Pure.

    ⚠️ `tax_amount` EST LE MONTANT D'AVANT LA REMISE GLOBALE. Quand une remise porte sur le total
    TTC, ERPNext repartit la remise sur le net des articles, recalcule `net_total` et
    `tax_amount_after_discount_amount` — mais LAISSE `tax_amount` a sa valeur d'origine. Sur une
    facture ramenee de 1 000 a 900 HT, la TVA a 19 % vaut 171 apres remise et 190 avant : la base
    reconstituee sur 190 rendait 1 000 face a un HT de 900, et la facture se faisait refuser pour
    une incoherence qui n'existait pas.

    Le champ n'existe pas partout (une ecriture de journal n'a pas de remise) : a defaut, le
    montant brut fait foi, et il vaut alors exactement la meme chose.
    """
    apres = ligne_taxe.get("tax_amount_after_discount_amount")
    return ligne_taxe.get("tax_amount") if apres is None else apres


def ventilation_tva(lignes_taxes, net_total) -> list:
    """La ventilation seule : [{taux_tva, montant_ht}], vide si elle est impossible. Pure."""
    return ventiler(lignes_taxes, net_total)["operations"]


def taxes_lues(taxes) -> list:
    """La table des taxes de la facture, en dicts. Fonction pure.

    ⚠️ LES DEUX MONTANTS VOYAGENT, ET CHACUN A SON LECTEUR. `regles` compte la retenue et le timbre
    sur `tax_amount` — c'est le controle qui existait avant, il ne bouge pas ; la ventilation, elle,
    reconstitue ses bases sur le montant D'APRES REMISE, seul comparable au `net_total`. Ne
    transporter qu'un seul des deux obligeait a choisir lequel des deux calculs se tromperait.
    """
    return [{"account_head": t.account_head, "tax_amount": t.tax_amount,
             "tax_amount_after_discount_amount": t.get("tax_amount_after_discount_amount"),
             "add_deduct_tax": t.add_deduct_tax} for t in (taxes or [])]


def contexte(facture: str) -> dict:
    """Tout ce qu'il faut savoir avant d'emettre, et ce qui manque encore. -> dict.

    Ne parle a personne : ni au portail, ni au service. Sert au bouton pour dire d'avance ce qui
    bloquerait, comme le fait `achat.facture.diagnostic` avant une validation.
    """
    doc = frappe.get_doc("Purchase Invoice", facture)
    lignes = taxes_lues(doc.get("taxes"))
    ras = regles.retenue_saisie(lignes)
    ht = flt(doc.net_total, 3)
    ventilation = ventiler(lignes, ht)
    tax_id = frappe.db.get_value("Supplier", doc.supplier, "tax_id")
    deja = _certificat_attache(facture)

    manques = []
    if doc.docstatus != 1:
        manques.append(_("la facture n'est pas validée"))
    if not regles.est_local(frappe.db.get_value("Supplier", doc.supplier, "country")):
        manques.append(_("le fournisseur n'est pas tunisien : aucune retenue à déclarer"))
    if ras <= 0:
        manques.append(_("aucune retenue à la source sur cette facture"))
    if not matricule.normaliser(tax_id):
        manques.append(_("le fournisseur {0} n'a pas de matricule fiscal exploitable — "
                         "renseignez-le sur sa fiche").format(doc.supplier))
    if not doc.bill_no:
        manques.append(_("le n° de facture fournisseur est vide : c'est lui que le portail "
                         "attend comme « numéro chez le déclarant »"))
    if ventilation["manque"]:
        manques.append(ventilation["manque"])
    if not type_operation() or not operation():
        manques.append(_("le type et le libellé d'opération TEJ ne sont pas réglés "
                         "(Réglages Bank Retenue Sync)"))

    return {
        "facture": facture,
        "fournisseur": doc.supplier,
        "fournisseur_nom": doc.supplier_name,
        "matricule": matricule.normaliser(tax_id),
        "matricule_saisi": tax_id or "",
        "bill_no": doc.bill_no or "",
        "date_paiement": str(doc.posting_date or ""),
        "montant_ht": ht,
        # Une operation par taux — et `taux_tva` ne vaut plus que pour une facture mono-taux :
        # au-dela, aucun nombre unique ne dit la verite, et en choisir un sous-declarerait.
        "operations": ventilation["operations"],
        "taux_tva": (ventilation["operations"][0]["taux_tva"]
                     if len(ventilation["operations"]) == 1 else None),
        "retenue_facture": ras,
        "exercice": getdate(doc.posting_date).year if doc.posting_date else None,
        "deja_emis": deja,
        "manques": manques,
        **coordonnees_fournisseur(doc.supplier),
    }


def nom_de_certificat_manuel(nom) -> bool:
    """Ce nom de fichier annonce-t-il un certificat de retenue attache A LA MAIN ? Pure.

    ⚠️ LA BARRIERE NE VOYAIT QUE SA PROPRE CONVENTION (`certificat_ras_*`), ET C'EST UN ANGLE
    MORT REEL : au 26/08/2026, TREIZE factures 2026 portent un certificat attache a la main
    (« Retenue à la source -JEGHAM... ») — l'ere papier, d'avant le portail obligatoire (04/2026).
    Ces certificats-la ne figurent NI dans le nom attendu, NI dans l'export du portail : rien ne
    barrait une seconde declaration de la meme retenue. Meme doctrine que le sens vente : le scan
    attache a la facture prouve la retenue.

    « retenue » + « source » dans un .pdf : couvre les deux graphies (avec et sans accents) sans
    dependre de l'ordre des mots. Un scan de facture nomme ainsi par erreur bloquerait l'emission
    — se corrige en renommant la piece, quand une double declaration ne se corrige pas.
    """
    n = (nom or "").lower().strip()
    return n.endswith(".pdf") and "retenue" in n and "source" in n


def _certificat_manuel(facture: str):
    """Le certificat attache A LA MAIN a cette facture, ou None."""
    for f in frappe.db.get_all("File", filters={"attached_to_doctype": "Purchase Invoice",
                                                "attached_to_name": facture},
                               fields=["file_name", "file_url"], order_by="creation"):
        if nom_de_certificat_manuel(f.file_name):
            return {"reference": None, "file_url": f.file_url, "file_name": f.file_name,
                    "manuel": True}
    return None


def _certificat_attache(facture: str, piece_type: str = "Purchase Invoice"):
    """Le certificat deja attache a cette piece, ou None. La reference vit dans le nom.

    Deux provenances : le PDF telecharge par ce module (`certificat_ras_<reference>.pdf`), et le
    certificat attache a la main (reference inconnue — `manuel: True`). Les deux prouvent la meme
    chose : la retenue est deja certifiee, il n'y a rien a soumettre.

    `piece_type` : la retenue se preleve sur une facture d'achat, ou sur une ECRITURE quand la
    depense passe par la caisse. Chercher le certificat au mauvais endroit le declarerait absent
    et inviterait a le reemettre — deux fois la meme declaration."""
    f = frappe.db.get_value("File", {"attached_to_doctype": piece_type,
                                     "attached_to_name": facture,
                                     "file_name": ["like", "certificat_ras_%"]},
                            ["file_name", "file_url"], as_dict=1)
    if not f:
        return _certificat_manuel(facture)
    ref = (f.file_name or "").replace("certificat_ras_", "").rsplit(".pdf", 1)[0]
    return {"reference": ref, "file_url": f.file_url, "file_name": f.file_name}


def certificats_emis(rafraichir: bool = False) -> list:
    """Les certificats DEJA EMIS, lus chez TEJ. -> [{numero, beneficiaire, etat, reference}].

    ⚠️ L'EXPORT VIEILLIT, ET UN EXPORT PERIME NE PROUVE RIEN. Celui que le service detient datait
    de trois semaines : un certificat emis entre-temps n'y figure pas, et le controle laisserait
    passer un doublon en jurant qu'il n'y en a pas. `rafraichir` relance le scraping avant de lire
    — c'est lent (une session sur le portail), donc reserve au moment qui compte : juste avant une
    soumission reelle.
    """
    import io

    import openpyxl
    import requests

    from bank_retenue_sync.bank import movements
    from bank_retenue_sync.bank.movements import _base_url, _headers

    if rafraichir:
        movements.wait_job(movements.start_job(ROUTE_JOB_EXPORT), timeout=DELAI_JOB)
    r = requests.get(_base_url() + ROUTE_EXPORT, headers=_headers(), timeout=120)
    r.raise_for_status()
    ws = openpyxl.load_workbook(io.BytesIO(r.content), read_only=True, data_only=True).active
    lignes = list(ws.iter_rows(values_only=True))
    if not lignes:
        return []
    entete = [str(c or "").strip() for c in lignes[0]]

    def col(*noms):
        for n in noms:
            if n in entete:
                return entete.index(n)
        return None

    i_num, i_ben = col("Numéro chez le déclarant"), col("Identifiant du bénéficiaire")
    i_etat, i_ref = col("État", "Etat"), col("Référence de certificat")
    i_cree, i_dp = col("Date de création", "Date de creation"), col("Date de paiement")
    # Le nom et la retenue declaree : sans eux, un certificat au matricule inconnu d'ERPNext
    # reste anonyme a l'ecran alors que l'export sait parfaitement QUI il paie et COMBIEN.
    i_nom = col("Raison social du bénéficiaire", "Raison sociale du bénéficiaire")
    i_rs = col("totalMontantRS")
    out = []
    for l in lignes[1:]:
        out.append({"numero": str(l[i_num] or "").strip() if i_num is not None else "",
                    "beneficiaire": identifiant_tej(l[i_ben]) if i_ben is not None else "",
                    "beneficiaire_nom": str(l[i_nom] or "").strip() if i_nom is not None else "",
                    "retenue": _nombre_tej(l[i_rs]) if i_rs is not None else None,
                    "etat": str(l[i_etat] or "").strip().upper() if i_etat is not None else "",
                    "reference": str(l[i_ref] or "").strip() if i_ref is not None else "",
                    "cree": str(l[i_cree] or "").strip() if i_cree is not None else "",
                    "date_paiement": str(l[i_dp] or "").strip() if i_dp is not None else ""})
    return out


#: Au-dela de ce delai, un export ne prouve plus rien : un certificat emis entre-temps n'y
#: figurerait pas. Une soumission reelle regenere l'export juste avant de controler, il a donc
#: quelques secondes ; une repetition lit celui qui traine, souvent vieux de plusieurs jours.
FRAICHEUR_EXPORT_MIN = 15


def derniere_emission(certs=None):
    """La date du certificat le plus recent que porte l'export. -> date | None.

    ⚠️ CE N'EST PAS UNE MESURE DE COUVERTURE, ET LA CONFONDRE AVEC UNE MESURE DE COUVERTURE FAIT
    CRIER LE GARDE-FOU EN PERMANENCE. Cette date dit quand on a emis pour la derniere fois, rien
    de plus. L'export du portail est TOUJOURS complet — son contrat le precise, et un certificat
    genere a l'instant y figure — donc une date ancienne signifie « rien n'a ete emis depuis »,
    pas « l'export s'arrete la ». Le 15/08/2026, cette lecture faisait alerter sur toute facture
    posterieure au 20/07, c'est-a-dire sur toutes.
    """
    from datetime import datetime

    dates = []
    for c in (certs if certs is not None else certificats_emis()):
        for v in (c.get("cree"), c.get("date_paiement")):
            try:
                dates.append(datetime.strptime(str(v).strip(), "%d-%m-%Y").date())
            except Exception:
                continue
    return max(dates) if dates else None


def date_export():
    """Quand le fichier d'export a ete GENERE. -> datetime | None.

    C'est la seule mesure honnete de ce que le controle anti-doublon peut voir : tout certificat
    emis apres cette date est invisible, quelle que soit la periode que couvrent les lignes.
    """
    from datetime import datetime

    import requests

    from bank_retenue_sync.bank.movements import _base_url, _headers

    try:
        r = requests.get(_base_url() + ROUTE_LISTE_EXPORT, headers=_headers(), timeout=60)
        r.raise_for_status()
        fichiers = r.json() or []
    except Exception:
        return None
    dates = []
    for f in fichiers:
        brut = (f or {}).get("modified")
        if not brut:
            continue
        try:
            dates.append(datetime.fromisoformat(str(brut)))
        except ValueError:
            continue
    return max(dates) if dates else None


def est_aveugle(genere_le, maintenant, marge_minutes: int = FRAICHEUR_EXPORT_MIN) -> bool:
    """Le controle anti-doublon a-t-il un angle mort ? Fonction pure.

    Sans date de generation, on ne sait pas : on repond oui, parce qu'un garde-fou qui ne sait pas
    doit le dire plutot que rassurer.
    """
    if not genere_le or not maintenant:
        return True
    return (maintenant - genere_le).total_seconds() > marge_minutes * 60


def identifiant_tej(valeur):
    """Le matricule fiscal replié — ou, pour un identifiant SANS lettre clé (un particulier
    déclaré par un numéro, comme le propriétaire du local), ses chiffres seuls. None sinon.

    Sans ce repli, les certificats d'un tel bénéficiaire n'avaient pas d'identité dans l'export :
    ni la barrière anti-doublon ni « bénéficiaire déjà connu » ne pouvaient les voir.
    """
    replie = matricule.normaliser(valeur)
    if replie:
        return replie
    chiffres = re.sub(r"\D", "", str(valeur or ""))
    seul = re.sub(r"[\s/.-]", "", str(valeur or ""))
    return chiffres if seul == chiffres and 6 <= len(chiffres) <= 12 else None


def certificat_vivant(numero: str, mat: str, certs):
    """Le certificat VIVANT que ces lignes d'export portent pour ce couple, ou None. Pure.

    ⚠️ LA CLE EST LE COUPLE, PAS LE NUMERO SEUL. « 108 » ou « 30/2026 » sont des numeros de
    facture fournisseur : deux fournisseurs differents en emettent chaque annee. Croiser le
    numero avec le matricule du beneficiaire est ce qui distingue un vrai doublon d'une
    homonymie de numerotation.

    Sans reseau ni base : c'est la meme lecture pour la barriere anti-doublon (avant d'emettre)
    et pour le repli du suivi (apres, quand on cherche un certificat qu'on croit perdu). Deux
    implementations auraient diverge au premier changement de l'export.
    """
    cible_num = (numero or "").strip()
    cible_mat = identifiant_tej(mat)
    if not cible_num or not cible_mat:
        return None
    return next((c for c in certs or []
                 if (c.get("numero") or "") == cible_num
                 and (c.get("beneficiaire") or "") == cible_mat
                 and c.get("etat") in ETATS_VIVANTS), None)


def deja_chez_tej(numero: str, mat: str, rafraichir: bool = False):
    """Le certificat vivant qui porte deja ce numero pour ce beneficiaire, ou None.

    La cle incomplete ne coute AUCUN appel : `rafraichir` lance une session de scraping sur le
    portail, et il n'y a rien a chercher sans numero ni matricule.
    """
    if not (numero or "").strip() or not identifiant_tej(mat):
        return None
    return certificat_vivant(numero, mat, certificats_emis(rafraichir=rafraichir))


def coordonnees_fournisseur(fournisseur) -> dict:
    """L'e-mail et le telephone du fournisseur. -> {email, telephone}, chaines vides si inconnus.

    ⚠️ TEJ LES EXIGE POUR UN BENEFICIAIRE DECLARE POUR LA PREMIERE FOIS. Sur l'ecran du
    beneficiaire, le portail reconnait le matricule puis laisse deux champs obligatoires vides —
    « email » et « Numero de telephone » — et ne laisse pas continuer sans eux (LA TOLERIE
    MODERNE, 11/12/2026). Pour un beneficiaire qu'il connait deja, il ne demande rien.

    La fiche d'abord, puis ses contacts, puis ses adresses : la premiere valeur trouvee.
    """
    vide = {"email": "", "telephone": ""}
    if not fournisseur or not frappe.db.exists("Supplier", fournisseur):
        return vide
    fiche = frappe.db.get_value("Supplier", fournisseur,
                                ["email_id", "mobile_no", "supplier_primary_contact"],
                                as_dict=True) or {}
    emails, telephones = [fiche.get("email_id")], [fiche.get("mobile_no")]
    liens = frappe.get_all("Dynamic Link",
                           filters={"link_doctype": "Supplier", "link_name": fournisseur,
                                    "parenttype": ["in", ("Contact", "Address")]},
                           fields=["parent", "parenttype"], order_by="creation")
    contacts = [l.parent for l in liens if l.parenttype == "Contact"]
    if fiche.get("supplier_primary_contact"):
        contacts.insert(0, fiche["supplier_primary_contact"])
    for contact in contacts:
        c = frappe.db.get_value("Contact", contact, ["email_id", "mobile_no", "phone"],
                                as_dict=True) or {}
        emails.append(c.get("email_id"))
        telephones += [c.get("mobile_no"), c.get("phone")]
    for adresse in [l.parent for l in liens if l.parenttype == "Address"]:
        a = frappe.db.get_value("Address", adresse, ["email_id", "phone"], as_dict=True) or {}
        emails.append(a.get("email_id"))
        telephones.append(a.get("phone"))
    premier = lambda valeurs: next((str(v).strip() for v in valeurs if (v or "").strip()), "")
    return {"email": premier(emails), "telephone": premier(telephones)}


def enregistrer_coordonnees(fournisseur, email=None, telephone=None) -> dict:
    """Pose l'e-mail et le telephone saisis depuis la piece sur la fiche du fournisseur. -> dict.

    Sur la FICHE, pas sur la piece : c'est au fournisseur qu'ils appartiennent, et la prochaine
    piece du meme fournisseur ne doit pas les redemander. On ne remplace jamais une valeur par
    du vide.
    """
    valeurs = {}
    if (email or "").strip():
        email = email.strip()
        if not frappe.utils.validate_email_address(email):
            frappe.throw(_("L'e-mail « {0} » n'est pas valable.").format(email))
        valeurs["email_id"] = email
    if (telephone or "").strip():
        telephone = telephone.strip()
        if len(re.sub(r"\D", "", telephone)) < 8:
            frappe.throw(_("Le téléphone « {0} » est trop court : 8 chiffres au moins.")
                         .format(telephone))
        valeurs["mobile_no"] = telephone
    if valeurs and fournisseur and frappe.db.exists("Supplier", fournisseur):
        frappe.db.set_value("Supplier", fournisseur, valeurs)
    return coordonnees_fournisseur(fournisseur)


def beneficiaire_nouveau(mat: str, certs) -> bool:
    """Ce matricule n'a-t-il encore AUCUN certificat chez TEJ ? Fonction pure.

    L'export des certificats emis est complet (son contrat le dit) : un matricule qui n'y figure
    sous aucun etat n'a jamais ete declare par nous, et c'est a lui que le portail demandera un
    e-mail et un telephone.
    """
    cible = identifiant_tej(mat)
    return bool(cible) and not any((c.get("beneficiaire") or "") == cible for c in certs or [])


def coordonnees_manquantes(ctx: dict) -> str:
    """Ce qu'il manque pour declarer un NOUVEAU beneficiaire, en clair, ou "". Fonction pure."""
    manque = [nom for cle, nom in (("email", _("son e-mail")), ("telephone", _("son téléphone")))
              if not (ctx.get(cle) or "").strip()]
    if not manque:
        return ""
    return _("{0} est déclaré sur TEJ pour la première fois : le portail exige {1}. "
             "Renseignez-les ici ou sur la fiche du fournisseur.").format(
                 ctx.get("fournisseur_nom") or ctx.get("fournisseur") or _("Ce fournisseur"),
                 _(" et ").join(manque))


def coordonnees_exigees(ctx: dict) -> str:
    """Ce que TEJ exigera et qu'on n'a pas, SANS mettre le robot en route, ou "". Ne leve jamais.

    Le controle qui fait foi est dans `emettre`, sur l'export FRAIS. Celui-ci le devance d'un
    geste : il lit l'export que le service detient deja (aucune session sur le portail) pour dire
    tout de suite, a celui qui clique, qu'il manque un e-mail ou un telephone — plutot que par
    une ligne « rien n'a ete soumis » trois minutes plus tard. Un export vieilli ne peut que
    faire paraitre « nouveau » un beneficiaire declare depuis : on demande alors des coordonnees
    dont le portail se serait passe, jamais l'inverse. Service injoignable : on ne dit rien, et
    le controle d'`emettre` tranchera.
    """
    if not coordonnees_manquantes(ctx):
        return ""
    try:
        certs = certificats_emis()
    except Exception:
        frappe.clear_last_message()
        return ""
    return coordonnees_manquantes(ctx) if beneficiaire_nouveau(ctx.get("matricule"), certs) else ""


def charge_utile(ctx: dict, date_paiement=None) -> dict:
    """Le corps envoye au service. Pure : c'est elle qu'on relit avant de soumettre.

    UNE OPERATION PAR TAUX DE TVA — c'est ainsi que le wizard TEJ est fait, et le service clique
    « + Opération » autant de fois qu'il en reçoit. Tout le reste (exercice, type d'operation,
    libelle, prise en charge, convention) est commun : une facture ne se declare pas moitie en
    honoraires et moitie en marchandises.

    Une piece mono-taux produit exactement le corps d'avant la ventilation.
    """
    operations = ctx.get("operations") or [{"montant_ht": ctx["montant_ht"],
                                            "taux_tva": ctx["taux_tva"]}]
    # Un loyer ou des honoraires (retenues récurrentes) portent leur propre type d'identifiant,
    # leur type d'opération, leur opération et leur prise en charge ; tout le reste part comme avant.
    beneficiaire = {"type_identifiant": ctx.get("type_identifiant") or "Matricule fiscal",
                    "identifiant": ctx["matricule"]}
    # Les coordonnees ne partent que si on les a : le service les ignore pour un beneficiaire
    # que le portail connait, et le corps reste celui d'avant pour toutes les pieces qui passaient.
    for cle in ("email", "telephone"):
        if (ctx.get(cle) or "").strip():
            beneficiaire[cle] = ctx[cle].strip()
    return {
        "beneficiaire": beneficiaire,
        "date_paiement": str(date_paiement or ctx["date_paiement"]),
        "numero_chez_declarant": ctx["bill_no"],
        "operations": [{
            "exercice": ctx["exercice"],
            "type_operation": ctx.get("type_operation") or type_operation(),
            "operation": ctx.get("operation") or operation(),
            "prise_en_charge": bool(ctx.get("prise_en_charge")),
            "convention": False,
            "montant_ht": o["montant_ht"],
            "taux_tva": int(o["taux_tva"]),
        } for o in operations],
    }


def cle_idempotence(ctx: dict, dry_run: bool):
    """La cle d'idempotence — pour la SOUMISSION seulement. -> str | None.

    ⚠️ LA REPETITION NE DOIT PAS PORTER LA MEME CLE QUE LA SOUMISSION, ET CE FUT UNE PANNE REELLE.
    Le service honore la cle : meme cle, meme job, aucun second passage — verifie. Avec une cle
    commune aux deux, la sequence normale (repeter, puis soumettre) faisait rendre au « soumettre »
    le job de la repetition, deja termine en `dry_run` : reponse `submitted: false`, aucune
    reference, et RIEN de declare — alors que l'ecran annonçait un certificat emis. Le
    13/08/2026 a 13:51, c'est exactement ce qui s'est produit sur ACC-PINV-2026-00093.

    ⚠️ ET UNE REPETITION N'A PAS A ETRE IDEMPOTENTE. On repete justement pour reessayer apres
    avoir change quelque chose ; une cle la figerait sur son premier resultat. Elle part donc sans
    cle. Seule la soumission — le geste qu'on ne veut pas voir se produire deux fois — en porte une.
    """
    return None if dry_run else "PINV-%s" % ctx["facture"]


def contexte_reserve(ctx: dict, date_paiement=None) -> dict:
    """Le contexte tel que la LIGNE DE DEPOT doit le porter. Fonction pure.

    ⚠️ C'EST LA DATE DECLAREE QUI FAIT FOI, PAS CELLE DE LA COMPTABILISATION. `contexte` lit
    `posting_date`, mais le dialogue demande la date que portera le CERTIFICAT et c'est elle qui
    part au portail (`charge_utile`). La reservation gardait pourtant la date comptable : le corps
    de suivi reconstruit (`depot.corps_de_suivi`) partait alors avec une date que TEJ n'associe a
    aucun depot, et la ligne restait « a verifier sur le portail » sans que rien ne puisse la
    conclure. La ligne doit dire ce qui a ete DECLARE, pas ce qui a ete comptabilise.
    """
    if not date_paiement:
        return dict(ctx)
    return dict(ctx, date_paiement=str(date_paiement))


def emettre(facture: str, dry_run: bool = True, date_paiement=None,
            depot_reserve: str = None, ctx: dict = None) -> dict:
    """Repete (dry_run) ou soumet (dry_run=False) le certificat sur TEJ. -> dict.

    `depot_reserve` : le nom de la ligne `BRS Depot TEJ` que la tache de fond a posee pour
    elle-meme avant de lancer l'appel. Elle est ignoree par la barriere anti-doublon — sans quoi
    la soumission se bloquerait sur sa propre reservation — et c'est elle qui sera complétée au
    retour, plutot que d'en creer une seconde.

    `ctx` : un contexte deja construit, quand la piece d'origine N'EST PAS une facture d'achat.
    Une depense de caisse produit une ecriture de journal, pas une facture ; `tej.emis_journal`
    en tire les memes cles et les passe ici. ⚠️ TOUT LE RESTE — les quatre barrieres anti-doublon,
    la cle d'idempotence, le controle du montant calcule par le portail, le PDF attache — reste
    partage. Une seconde implementation d'emission aurait diverge de celle-ci au premier
    changement du portail.
    """
    from bank_retenue_sync.bank import movements

    ctx = ctx or contexte(facture)
    if ctx["manques"]:
        return {"statut": "impossible", **ctx}
    if ctx["deja_emis"]:
        return {"statut": "deja emis", **ctx}

    # ⚠️ QUATRIEME BARRIERE, ET LA SEULE QUI VOIE L'ANGLE MORT DES TROIS AUTRES. Un depot en
    # analyse n'a pas de PDF (donc la premiere ne le voit pas), il est passe par une cle
    # d'idempotence dont la fenetre est expiree (la deuxieme non plus), et il ne figure pas dans
    # l'export des certificats EMIS puisque aucun certificat n'existe encore (la troisieme non
    # plus). Il est pourtant deja chez l'administration fiscale : le rejouer, c'est declarer deux
    # fois. Meme une repetition est refusee — remplir le formulaire d'un certificat en cours de
    # depot n'apprend rien et invite au geste de trop.
    en_cours = M_depot.en_cours(facture, sauf=depot_reserve)
    if en_cours:
        return {"statut": "depot en analyse", "depot": M_depot.vue(en_cours), **ctx}
    # ⚠️ ET UN DOUTE BLOQUE AUTANT. Un depot `incertain` est une declaration dont on ne sait pas
    # si elle est partie : la rejouer avant de l'avoir tranche est le geste qui declare en double.
    doutes = M_depot.incertains_de(facture, sauf=depot_reserve)
    if doutes:
        return {"statut": "a verifier", "depot": M_depot.vue(doutes[0]), **ctx}

    # ⚠️ TROISIEME BARRIERE, ET LA SEULE QUI FASSE FOI. Les deux premieres sont locales — le PDF
    # attache a la facture, la cle d'idempotence du service — et toutes deux ont un angle mort :
    # si la soumission reussit mais que le PDF ne se telecharge pas, la facture ne porte RIEN
    # alors que le certificat existe chez TEJ, et le bouton reproposerait de l'emettre. Ici on
    # demande au portail lui-meme, et on RAFRAICHIT avant une soumission reelle : un export vieux
    # de trois semaines ne prouve rien sur ce qui a ete emis hier.
    certs = certificats_emis(rafraichir=not dry_run)
    doublon = certificat_vivant(ctx["bill_no"], ctx["matricule"], certs)
    if doublon:
        return {"statut": "deja chez tej", "doublon": doublon, **ctx}
    # ⚠️ UN BENEFICIAIRE JAMAIS DECLARE NE PASSE PAS SANS E-MAIL NI TELEPHONE. Le portail les exige
    # sur son premier ecran ; partir sans eux, c'est faire tourner le robot plusieurs minutes pour
    # un refus connu d'avance (deux fois le 11/12/2026 sur ACC-JV-2026-01182). L'export qu'on
    # vient de lire dit qui est nouveau : aucun appel de plus.
    ctx["nouveau_beneficiaire"] = beneficiaire_nouveau(ctx["matricule"], certs)
    if ctx["nouveau_beneficiaire"]:
        manque = coordonnees_manquantes(ctx)
        if manque:
            return {"statut": "impossible", **ctx, "manques": [manque]}
    # ⚠️ « PAS TROUVE » N'EST PAS « PAS DE DOUBLON » — MAIS LA QUESTION EST QUAND L'EXPORT A ETE
    # GENERE, PAS CE QU'IL CONTIENT. L'export du portail est toujours complet ; ce qu'il ignore,
    # c'est ce qui a ete emis DEPUIS sa generation. Comparer la date de ses lignes a celle de la
    # facture faisait alerter des qu'aucune emission n'etait recente, c'est-a-dire presque
    # toujours — un garde-fou qui crie sans cesse ne garde plus rien.
    ctx["derniere_emission"] = str(derniere_emission(certs) or "")
    genere = date_export()
    ctx["export_genere_le"] = str(genere or "")
    ctx["controle_aveugle"] = est_aveugle(genere, frappe.utils.now_datetime())

    corps = dict(charge_utile(ctx, date_paiement), dry_run=bool(dry_run),
                 idempotency_key=cle_idempotence(ctx, dry_run))
    job = movements.start_job(ROUTE_CREER, corps)
    # ⚠️ L'IDENTIFIANT DU JOB EN BASE TOUT DE SUITE, PAS AU RETOUR. C'est lui qui donne acces a la
    # progression du service (`progress.pct` / `progress.step`) ET au corps du job en cas
    # d'echec. L'enregistrer seulement au succes, c'est le perdre exactement quand il sert :
    # devant un job mort a 95 %, sans son identifiant, on ne peut plus rien savoir.
    if depot_reserve:
        frappe.db.set_value(M_depot.DOCTYPE, depot_reserve, "job_creation", job,
                            update_modified=False)
        frappe.db.commit()
    resultat = movements.wait_job(job, timeout=DELAI_JOB) or {}
    lu = resultat.get("result") or resultat.get("data") or resultat
    calcul = montants_calcules(lu)
    reference = _reference_creee(lu)
    commun = {"envoye": corps, "job": job, "reponse": lu, "calcule": calcul,
              "ecart": (round(calcul["retenue"] - ctx["retenue_facture"], 3)
                        if calcul.get("retenue") is not None else None),
              "reference": reference, **ctx}

    if dry_run:
        return {"statut": "repetition", **commun}

    # ⚠️ « LE JOB A REUSSI » NE VEUT PAS DIRE « LE CERTIFICAT EXISTE » — MAIS PAS NON PLUS
    # « RIEN N'EST PARTI ». Le service distingue trois issues dans `cert_create.statut`, et c'est
    # LUI qui les nomme ; les deduire de la seule presence d'une `reference` faisait conclure
    # « non soumis » sur `en_analyse`, qui est le cas NOMINAL — l'ecran annonçait alors « aucun
    # certificat n'a ete cree » alors que le depot existait deja chez le fisc, et invitait au
    # second clic qui declare en double.
    lecture = M_depot.lire_creation(lu)
    commun["creation"] = lecture
    commun["reference"] = lecture["reference"] or reference

    if lecture["statut"] == M_depot.EN_ANALYSE:
        # Le numero de depot est le fait le plus couteux a perdre : en base AVANT tout le reste.
        nom = _persister(contexte_reserve(ctx, date_paiement), lecture, job, depot_reserve)
        return {"statut": "depot en analyse",
                "depot": M_depot.vue(frappe.get_doc(M_depot.DOCTYPE, nom)), **commun}

    if lecture["statut"] == M_depot.GENERE and lecture["reference"]:
        # Trace du depot meme quand TEJ a analyse tout de suite : l'historique de ce qui est parti
        # au fisc ne doit pas dependre de la vitesse de son analyse.
        _persister(contexte_reserve(ctx, date_paiement), lecture, job, depot_reserve)
        return {"statut": "soumis", **commun}

    # Ni reference, ni depot, ni statut connu : on ne sait pas. C'est different de « rien n'est
    # parti » — et le dire ainsi est la seule reponse honnete. L'export tranchera.
    if lecture["submitted"] is False and not lecture["depot_numero"]:
        return {"statut": "non soumis", **commun}
    if not commun["reference"]:
        return {"statut": "incertain", **commun}
    return {"statut": "soumis", **commun}


#: Ce que dit le service quand le PORTAIL a refuse la saisie. Un refus n'est pas une panne : TEJ
#: a tranche, rien n'est parti, et la facture n'a pas a rester bloquee sur un doute inexistant.
MARQUEURS_REFUS = ("soumission refusee par tej", "soumission refusée par tej")


def est_un_refus(message) -> bool:
    """Le portail a-t-il explicitement refuse ? Fonction pure.

    ⚠️ ON NE DEVINE PAS UN REFUS, ON LE RECONNAIT A CE QUE LE SERVICE DIT. Toute autre erreur —
    reseau coupe, worker tue, timeout — laisse planer le doute : le clic « Valider » a pu aboutir
    avant la panne. Seul un refus nomme autorise a conclure que rien n'a ete declare.
    """
    texte = str(message or "").lower()
    return any(m in texte for m in MARQUEURS_REFUS)


#: Ce que dit le service quand il est CERTAIN que rien n'est parti : la panne a eu lieu avant le
#: clic sur « Valider » (service a partir du 12/12/2026).
MARQUEURS_NON_SOUMIS = ("rien n'a ete soumis a tej", "rien n’a ete soumis a tej")

#: Le service annonce l'etape « soumission » a 95 % JUSTE AVANT de cliquer « Valider ». En deca,
#: le formulaire etait encore en cours de remplissage : aucune declaration n'a pu partir.
PCT_VALIDER = 95


def arret_avant_valider(job) -> str:
    """L'etape ou le job de creation s'est arrete AVANT « Valider », ou "". Fonction pure.

    ⚠️ C'EST LE SERVICE QUI SAIT OU IL S'EST ARRETE, ET PERSONNE NE LE LISAIT. `GET /jobs/{id}`
    rend `progress = {step, pct}` : connexion 10, ouverture 20, beneficiaire 30, en-tete 40,
    operations jusqu'a 80, soumission 95. Un job en echec a 30 % n'a jamais vu le bouton
    « Valider » — le classer « a verifier sur le portail » envoyait l'utilisateur y chercher une
    declaration qui n'a pas pu exister, et bloquait la piece sans issue.

    Rend "" des qu'on ne sait pas : job encore en cours, reussi, sans progression, ou arrive a
    l'etape de soumission. Le doute reste alors entier.
    """
    job = job or {}
    if (job.get("status") or "") != "failed":
        return ""
    prog = job.get("progress") or {}
    etape, pct = str(prog.get("step") or "").strip(), prog.get("pct")
    if not etape or pct is None:
        return ""
    try:
        pct = float(pct)
    except (TypeError, ValueError):
        return ""
    if pct >= PCT_VALIDER or "soumission" in etape.lower():
        return ""
    return etape


def motif_non_soumis(erreur, job=None) -> str:
    """Pourquoi on est CERTAIN que rien n'a ete soumis, en clair, ou "". Fonction pure.

    Deux preuves, et une seule suffit : le service le dit lui-meme (`MARQUEURS_NON_SOUMIS`), ou
    son job s'est arrete avant l'etape de soumission (`arret_avant_valider`).
    """
    texte = str(erreur or "").strip()
    detail = texte.split(" failed : ", 1)[-1][:300]
    if any(m in texte.lower() for m in MARQUEURS_NON_SOUMIS):
        return detail
    etape = arret_avant_valider(job)
    if not etape:
        return ""
    motif = _("le robot s'est arrêté à l'étape « {0} », avant « Valider »").format(etape)
    # Le message du service d'avant le 12/12/2026 accusait le matricule ; la capture du portail
    # montrait un matricule RECONNU et deux champs obligatoires vides.
    if "non resolu par tej" in texte.lower():
        motif += _(" — pour un bénéficiaire déclaré pour la première fois, TEJ exige son e-mail "
                   "et son téléphone : renseignez-les puis relancez")
    elif detail:
        motif += " — " + detail
    return motif[:420]


def lire_job(job_id) -> dict:
    """Le job du service, ou {} si on ne peut pas le lire. Ne leve jamais."""
    if not job_id:
        return {}
    import requests

    from bank_retenue_sync.bank.movements import _base_url, _headers

    try:
        r = requests.get(_base_url() + "/jobs/%s" % job_id, headers=_headers(), timeout=30)
        r.raise_for_status()
        return r.json() or {}
    except Exception:
        frappe.clear_last_message()
        return {}


def classer_echec(depot_nom, erreur) -> str:
    """Conclut la ligne de depot apres une soumission en echec. -> le statut pose.

    Trois issues, de la plus sure a la moins sure :
    - REFUSE : le portail a examine la saisie et l'a rejetee apres « Valider » ;
    - ECHEC : rien n'a ete soumis, c'est prouve (`motif_non_soumis`) — la piece se reemet ;
    - INCERTAIN : tout le reste. Le clic a pu aboutir avant la panne, la piece reste bloquee.
    """
    if not depot_nom:
        return ""
    if est_un_refus(erreur):
        M_depot.marquer(depot_nom, M_depot.REFUSE,
                        "le portail a refusé la saisie : %s" % str(erreur)[:400])
        return M_depot.REFUSE
    job = lire_job(frappe.db.get_value(M_depot.DOCTYPE, depot_nom, "job_creation"))
    motif = motif_non_soumis(erreur, job)
    if motif:
        M_depot.marquer(depot_nom, M_depot.ECHEC, "rien n'a été soumis à TEJ : %s" % motif)
        return M_depot.ECHEC
    M_depot.marquer(depot_nom, M_depot.INCERTAIN,
                    "la soumission a échoué : %s — vérifier sur le portail avant tout "
                    "nouveau geste" % str(erreur)[:300])
    return M_depot.INCERTAIN


def conclure_resultat(depot_nom, res) -> None:
    """Conclut la ligne reservee quand la soumission est REVENUE sans avoir rien depose.

    Commun aux factures et aux ecritures : sans lui, une ecriture refusee par une barriere
    locale gardait sa reservation `en_envoi` pendant 45 minutes, puis passait « a verifier ».
    """
    if not depot_nom:
        return
    statut = (res or {}).get("statut")
    # ⚠️ « depot en analyse » N'EST PAS DANS CETTE LISTE, ET NE DOIT JAMAIS Y ENTRER : c'est aussi
    # ce que rend une soumission REUSSIE dont TEJ n'a pas fini l'analyse — le cas nominal.
    if statut in ("impossible", "deja emis", "deja chez tej", "a verifier"):
        detail = "; ".join((res or {}).get("manques") or []) or statut
        M_depot.marquer(depot_nom, M_depot.ECHEC, "rien n'a été soumis (%s)" % detail)
    elif statut == "non soumis":
        M_depot.marquer(depot_nom, M_depot.ECHEC,
                        "le portail n'a rien enregistré : ni référence, ni dépôt")
    elif statut == "incertain":
        M_depot.marquer(depot_nom, M_depot.INCERTAIN,
                        "réponse inexploitable du service — vérifier sur le portail")


def progression(depot_ligne) -> dict:
    """Ou en est le job de creation, cote service. -> {pct, step, statut, erreur}.

    Le service expose `progress.step` et `progress.pct` sur `GET /jobs/{id}` : c'est la seule
    reponse honnete a « ou ça en est ? » pendant les minutes ou le navigateur pilote le portail.
    """
    import requests

    from bank_retenue_sync.bank.movements import _base_url, _headers

    job = (depot_ligne.get("job_creation") if isinstance(depot_ligne, dict)
           else depot_ligne.job_creation)
    if not job:
        return {"job": None, "pct": None, "step": "", "statut": "", "erreur": ""}
    try:
        r = requests.get(_base_url() + "/jobs/%s" % job, headers=_headers(), timeout=30)
        r.raise_for_status()
        j = r.json() or {}
    except Exception as e:
        return {"job": job, "pct": None, "step": "", "statut": "",
                "erreur": "progression illisible : %s" % str(e)[:150]}
    prog = j.get("progress") or {}
    return {"job": job, "pct": prog.get("pct"), "step": prog.get("step") or "",
            "statut": j.get("status") or "", "erreur": str(j.get("error") or "")[:300]}


def _persister(ctx: dict, lecture: dict, job: str, depot_reserve: str = None) -> str:
    """Complete la ligne reservee, ou en cree une. -> nom du document."""
    if depot_reserve:
        M_depot.completer(depot_reserve, lecture, job)
        return depot_reserve
    return M_depot.enregistrer(ctx, lecture, job)


def _nombre_tej(valeur):
    """« 1 099.203 » ou « 1 500,000 » -> float. None si illisible. Fonction pure.

    ⚠️ LE PORTAIL REND DES CHAINES, PAS DES NOMBRES, et il separe les milliers par une ESPACE
    INSECABLE. Un `float()` direct leve, un `or` avale l'erreur, et le controle qui devait
    confronter les deux montants passe alors pour « le portail n'a rien renvoye » — c'est
    exactement ce qui s'est produit devant l'utilisateur, avec le montant affiche juste en dessous.
    """
    if valeur is None:
        return None
    texte = str(valeur).replace(" ", "").replace(" ", "").replace(",", ".")
    try:
        return round(float(texte), 3)
    except (TypeError, ValueError):
        return None


def montants_calcules(reponse) -> dict:
    """Ce que TEJ a calcule, extrait de la reponse du job. -> {taux, tva, ttc, retenue, net}.

    Le chemin est `result.cert_create.operations[].computed` : le service rend le job entier, et
    les montants du portail vivent au fond.

    ⚠️ TOUT SE SOMME SUR LES OPERATIONS, PAS SEULEMENT LA RETENUE. Un certificat multi-taux porte
    une operation par taux : lire la TVA et le TTC de la PREMIERE seulement afficherait, en face
    de la retenue totale, une base qui ne la justifie pas — et personne ne saurait dire si l'ecart
    vient du portail ou de l'ecran. Le taux de retenue, lui, est le meme partout : il se lit une
    fois.
    """
    ops = (((reponse or {}).get("cert_create") or {}).get("operations")) or []
    calculs = [(o or {}).get("computed") or {} for o in ops]
    if not calculs:
        return {}

    def somme(cle):
        lus = [_nombre_tej(c.get(cle)) for c in calculs]
        lus = [v for v in lus if v is not None]
        return round(sum(lus), 3) if lus else None

    return {
        "taux": _nombre_tej(calculs[0].get("tauxRs")),
        "tva": somme("mantantTva"),
        "ttc": somme("mantantTTC"),
        "net": somme("mantantNet"),
        "retenue": somme("mantantRs"),
    }


def _reference_creee(reponse):
    """La reference du certificat cree, quand la soumission est reelle."""
    cc = (reponse or {}).get("cert_create") or {}
    return cc.get("reference") or (reponse or {}).get("reference")


def attacher_pdf(facture: str, reference: str,
                 piece_type: str = "Purchase Invoice") -> dict:
    """Telecharge le certificat emis et le pose SUR LA PIECE D'ORIGINE. -> dict.

    Meme mecanique que pour les certificats recus (`tej/pdf.py`) : nom stable, attachement
    idempotent — un justificatif en double au controle fiscal est un probleme, pas un detail.

    ⚠️ LA PIECE N'EST PAS TOUJOURS UNE FACTURE. Le doctype etait ecrit en dur ici : pour une
    retenue prelevee en caisse, le certificat serait parti se poser sur une facture d'achat qui
    n'existe pas, et l'ECRITURE serait restee sans justificatif — le seul document qui prouve la
    retenue au controle fiscal.
    """
    from bank_retenue_sync.bank import movements

    existant = _certificat_attache(facture, piece_type)
    if existant:
        return {"statut": "deja attache", **existant}

    job = movements.start_job(ROUTE_JOB_PDF_EMIS, {"reference": reference})
    movements.wait_job(job, timeout=DELAI_JOB)
    contenu = _telecharger(reference)
    res = pdf.attacher({"reference": reference}, contenu, piece_type, facture)
    return {"reference": reference, **res}


def _texte_bytes(contenu: bytes):
    """Le texte d'un PDF recu en memoire, ou None s'il n'en rend aucun."""
    import io

    try:
        from pypdf import PdfReader

        lecteur = PdfReader(io.BytesIO(contenu))
        return "\n".join((p.extract_text() or "") for p in lecteur.pages)
    except Exception:
        return None


@frappe.whitelist()
def verifier_concordance(facture, reference):
    """Le certificat ATTACHE a la facture et celui du PORTAIL (reference) sont-ils le MEME ? -> dict.

    Le cas qu'on verifie : un certificat du portail suggere vers une facture qui porte DEJA un
    certificat. Si c'est le meme document (numero divergent, rien de grave), tout va bien ; si
    c'en est un AUTRE, la meme retenue a ete declaree deux fois au fisc.

    Trois niveaux de preuve :
    - reference connue des deux cotes -> egalite des references, imparable ;
    - certificat manuel -> comparaison du TEXTE des deux PDF (les octets ne servent a rien : le
      portail regenere le fichier a chaque demande, cf. pdf.textes_concordent) ;
    - un scan sans couche texte ne prouve rien -> « inverifiable », avec les deux liens pour
      trancher a l'oeil.
    """
    frappe.only_for(ROLES_CERTIFICAT)
    from bank_retenue_sync.bank import movements

    atteste = _certificat_attache(facture)
    if not atteste:
        return {"verdict": "aucun", "message": _("Aucun certificat n'est attaché à {0} : rien à "
                                                 "comparer.").format(facture)}
    if atteste.get("reference"):
        # Par PREFIXE, pas par egalite : Frappe suffixe le nom de fichier en cas d'homonyme
        # (certificat_ras_<ref>dce363.pdf) et la reference relue porte ce suffixe — une egalite
        # stricte declarerait « different » un certificat qu'on vient soi-meme d'attacher.
        if atteste["reference"].startswith(reference) or reference.startswith(atteste["reference"]):
            return {"verdict": "meme", "message": _("Même certificat : la référence attachée est "
                                                    "identique ({0}).").format(reference)}
        return {"verdict": "different",
                "message": _("DEUX certificats différents : la facture porte {0}, le portail "
                             "propose {1} — double déclaration probable, à trancher sur le "
                             "portail.").format(atteste["reference"], reference)}

    texte_local = pdf.texte_pdf(atteste.get("file_url"))
    if texte_local is None:
        return {"verdict": "inverifiable", "file_url": atteste.get("file_url"),
                "message": _("Le PDF attaché ne rend aucun texte (scan) : comparez à l'œil — "
                             "certificat attaché : {0}.").format(atteste.get("file_name"))}

    job = movements.start_job(ROUTE_JOB_PDF_EMIS, {"reference": reference})
    movements.wait_job(job, timeout=DELAI_JOB)
    contenu = _telecharger(reference)
    texte_portail = _texte_bytes(contenu)
    if texte_portail is None:
        return {"verdict": "inverifiable",
                "message": _("Le PDF du portail ({0}) ne rend aucun texte : comparez à "
                             "l'œil.").format(reference)}
    if pdf.textes_concordent(texte_local, texte_portail):
        # ⚠️ LE VERDICT SE MEMORISE, ET LE PDF EST LA MEMOIRE. Prouver deux fois la meme paire
        # coute un job de generation a chaque fois, et l'orphelin resterait affiche a jamais.
        # Le PDF du portail — deja telecharge pour la comparaison — est attache sous son nom
        # officiel : la reference attachee sort le certificat des orphelins, et toute
        # verification future se tranche par simple egalite de references.
        pdf.attacher({"reference": reference}, contenu, "Purchase Invoice", facture)
        frappe.db.commit()
        return {"verdict": "meme",
                "message": _("Même document : texte identique au caractère près. Le certificat "
                             "du portail a été attaché sous son nom officiel ({0}) — cette paire "
                             "ne s'affichera plus.").format(reference)}
    return {"verdict": "different",
            "message": _("Documents DIFFÉRENTS ({0} contre {1} caractères) : double déclaration "
                         "probable, à trancher sur le portail.").format(
                             len(texte_local), len(texte_portail))}


@frappe.whitelist()
def verifier_concordances(paires):
    """Le bouton « Tout verifier » : chaque paire suggeree, en sequence. -> [dict].

    Sequentiel a dessein : chaque verification genere un PDF sur le portail via le worker unique
    du service — paralleliser reviendrait a se faire la queue a soi-meme. Une paire en erreur
    n'arrete pas les suivantes.
    """
    frappe.only_for(ROLES_CERTIFICAT)
    paires = frappe.parse_json(paires) if isinstance(paires, str) else paires
    out = []
    for paire in paires or []:
        try:
            res = verifier_concordance(paire.get("facture"), paire.get("reference"))
            out.append({"facture": paire.get("facture"), "reference": paire.get("reference"),
                        **res})
        except Exception as e:
            frappe.clear_last_message()
            out.append({"facture": paire.get("facture"), "reference": paire.get("reference"),
                        "verdict": "erreur", "message": str(e)[:200]})
    return out


@frappe.whitelist()
def voir_certificat_orphelin(reference):
    """Genere et rend le PDF d'un certificat du portail SANS l'attacher a une facture. -> dict.

    Pour un certificat SANS facture correspondante, voir le document est le seul moyen de
    comprendre a quoi il correspond (fournisseur, montants, periode) — la ligne du recap n'a
    ni facture ni piece ou cliquer. Le PDF est range en File prive non attache ; s'il a deja
    ete telecharge (meme nom, suffixe d'homonymie compris), on le rend tel quel plutot que de
    refaire un job de generation sur le worker unique."""
    frappe.only_for(ROLES_CERTIFICAT)
    from frappe.utils.file_manager import save_file

    from bank_retenue_sync.bank import movements

    existant = frappe.db.get_value("File", {"file_name": ["like", pdf.motif_fichier(reference)]},
                                   "file_url")
    if existant:
        return {"file_url": existant, "statut": "deja telecharge"}

    job = movements.start_job(ROUTE_JOB_PDF_EMIS, {"reference": reference})
    movements.wait_job(job, timeout=DELAI_JOB)
    contenu = _telecharger(reference)
    f = save_file(pdf.nom_fichier(reference), contenu, None, None, is_private=1)
    frappe.db.commit()
    return {"file_url": f.file_url, "statut": "telecharge"}


@frappe.whitelist()
def attacher_certificat(facture, reference):
    """Bouton « Attacher ce certificat » du recap : pose le PDF du portail sur la facture.

    L'attachement EST l'identification : une fois le PDF sur la facture, elle passe
    « Certificat émis ✓ » et le certificat sort de la liste des orphelins."""
    frappe.only_for(ROLES_CERTIFICAT)
    res = attacher_pdf(facture, reference)
    frappe.db.commit()
    return res


def _telecharger(reference: str) -> bytes:
    """Le PDF du certificat, une fois le job de generation passe.

    La route de telechargement est la MEME pour les certificats emis et recus
    (`/tej/certificats/{reference}/pdf`) ; seul le job qui les fabrique differe.
    """
    import requests

    from bank_retenue_sync.bank.movements import _base_url, _headers

    r = requests.get(_base_url() + pdf.ROUTE_PDF % reference, headers=_headers(), timeout=120)
    r.raise_for_status()
    if not r.content or not r.content.startswith(b"%PDF"):
        raise ValueError("le service n'a pas rendu un PDF pour %s" % reference)
    return r.content


# ------------------------------------------------------------------ boutons


@frappe.whitelist()
def preparer(facture):
    """Ce que le bouton affiche avant tout appel : la charge utile, et ce qui bloquerait.

    ⚠️ MEMES ROLES QUE `soumettre`, ET C'EST DELIBERE. `Accounts User` etait autorise ici et
    refuse a la soumission : il voyait donc le bouton rouge, preparait tout, et se prenait un
    refus au clic. Un ecran qui propose un geste interdit est pire qu'un ecran qui ne le propose
    pas — ce n'est pas de la lecture, c'est la preparation d'une declaration fiscale.
    """
    frappe.only_for(ROLES_CERTIFICAT)
    ctx = contexte(facture)
    ctx["charge_utile"] = charge_utile(ctx) if not ctx["manques"] else None
    # Sans rafraichir : l'ecran doit s'ouvrir tout de suite. Ce qu'on trouve ici est donc un
    # doublon CERTAIN ; ne rien trouver ne prouve rien, et c'est la soumission qui revérifiera
    # sur un export frais.
    if not ctx["manques"]:
        try:
            ctx["deja_chez_tej"] = deja_chez_tej(ctx["bill_no"], ctx["matricule"])
        except Exception:
            ctx["deja_chez_tej"] = None
            # Un frappe.throw en profondeur (jeton indeciffrable apres restore, service coupe) a
            # deja empile son message : sans ce retrait, chaque ouverture de facture montrerait un
            # popup d'erreur pour une simple decoration.
            frappe.clear_last_message()
        # ⚠️ FAIT OBSERVE LE 15/08/2026 (ACC-PINV-2026-00093) : TEJ refuse un contenu identique
        # MEME quand le certificat precedent est ANNULE — l'hypothese « un annule ne bloque pas »
        # est contredite par le portail. On ne bloque pas ici (TEJ tranche proprement, avant tout
        # depot), mais on PREVIENT : cliquer sans changer la date de paiement, c'est un refus
        # assure.
        if not ctx.get("deja_chez_tej"):
            try:
                cible = (ctx["bill_no"] or "").strip()
                ctx["doublon_annule"] = next(
                    (c for c in certificats_emis()
                     if c["numero"] == cible and c["beneficiaire"] == ctx["matricule"]
                     and c["etat"] not in ETATS_VIVANTS), None)
            except Exception:
                ctx["doublon_annule"] = None
                frappe.clear_last_message()
    # Un depot en analyse doit se voir AVANT le premier clic, pas au refus du serveur.
    en_cours = M_depot.en_cours(facture)
    ctx["depot_en_cours"] = M_depot.vue(en_cours) if en_cours else None
    # ⚠️ ET UN `incertain` AUSSI, PARCE QU'IL BLOQUE AUTANT SANS RIEN DIRE. `en_cours` ne voit que
    # `en_envoi` et `en_analyse` : la fiche d'une facture dont la soumission ne s'est pas conclue
    # proprement n'affichait donc RIEN, et le bouton reproposait l'emission — le seul geste a ne
    # pas faire tant qu'on ne sait pas si la declaration est partie. C'est la pastille rouge
    # « TEJ : à vérifier sur le portail » de la vue liste, enfin explicable sur la fiche.
    incertain = None if en_cours else M_depot.dernier_incertain(facture)
    ctx["depot_incertain"] = M_depot.vue(incertain) if incertain else None
    return ctx


@frappe.whitelist()
def etats(factures):
    """L'etat d'emission de plusieurs factures d'un coup. -> {facture: vue}. Pour la vue liste.

    ⚠️ DEUX REQUETES, PAS UNE PAR LIGNE. La liste en affiche vingt a la fois et se rafraichit a
    chaque filtre : tout ce qui coute par ligne s'y multiplie par vingt. Rien n'est demande au
    service TEJ ici — c'est de la lecture locale, et l'ecran doit s'afficher tout de suite.

    Ne dit rien des factures sans depot ni certificat, et c'est deliberé : un badge « rien a
    signaler » sur chaque ligne serait du bruit, et savoir s'il y AURAIT une retenue a declarer
    demanderait de lire la table des taxes de chaque facture.
    """
    # Decoration en lecture seule : on garde le silence plutot que de faire crier la liste a
    # chaque rafraichissement pour un utilisateur qui n'a pas le droit d'en voir le detail.
    if not frappe.has_permission("Purchase Invoice", "read"):
        return {}
    noms = frappe.parse_json(factures) if isinstance(factures, str) else factures
    noms = [n for n in (noms or []) if n]
    if not noms:
        return {}

    out = {}
    # Du plus ANCIEN au plus recent, et le dernier ecrase : une facture refusee puis resoumise
    # porte deux lignes, et seule la derniere dit ou on en est.
    for ligne in frappe.get_all(M_depot.DOCTYPE, filters={"facture": ["in", noms]},
                                fields=["name", "facture", "statut", "numero_depot", "reference",
                                        "soumis_le", "derniere_verification", "verifications",
                                        "message"],
                                order_by="creation asc"):
        out[ligne["facture"]] = M_depot.vue(ligne)

    # ⚠️ LE PDF PRIME SUR TOUTE LIGNE DE DEPOT. Il est la memoire du certificat : s'il est la, le
    # certificat existe, quel qu'ait ete le sort des depots qui l'ont precede. Le certificat
    # attache A LA MAIN (ere papier) vaut preuve au meme titre ; celui du module, nomme
    # `certificat_ras_*`, passe en dernier et l'emporte s'il coexiste avec un manuel.
    for f in frappe.get_all("File", filters={"attached_to_doctype": "Purchase Invoice",
                                             "attached_to_name": ["in", noms]},
                            fields=["attached_to_name", "file_name", "file_url"],
                            order_by="creation"):
        if nom_de_certificat_manuel(f["file_name"]):
            out[f["attached_to_name"]] = {"statut": "emis", "reference": None,
                                          "file_url": f["file_url"],
                                          "message": _("certificat attaché à la main")}
    for f in frappe.get_all("File", filters={"attached_to_doctype": "Purchase Invoice",
                                             "attached_to_name": ["in", noms],
                                             "file_name": ["like", "certificat_ras_%"]},
                            fields=["attached_to_name", "file_name", "file_url"]):
        ref = (f["file_name"] or "").replace("certificat_ras_", "").rsplit(".pdf", 1)[0]
        out[f["attached_to_name"]] = {"statut": "emis", "reference": ref,
                                      "file_url": f["file_url"], "message": ""}
    return out


@frappe.whitelist()
def repeter(facture):
    """Remplit le formulaire TEJ sans le valider, et rend ce que le portail a calculé."""
    frappe.only_for(ROLES_CERTIFICAT)
    return emettre(facture, dry_run=True)


@frappe.whitelist()
def soumettre(facture, date_paiement=None):
    """⚠️ LANCE la soumission en tâche de fond et rend la main tout de suite.

    ⚠️ RIEN N'EST DÉCLARÉ DANS CETTE REQUÊTE, ET C'EST DÉLIBÉRÉ. La création pilote un navigateur
    sur le portail — régénération de l'export, puis remplissage du formulaire — sur un service à
    worker unique. Attendre les deux dans la requête desk, c'était bloquer l'écran plusieurs
    minutes et, le plus souvent, se faire couper par le proxy avant toute réponse : la
    déclaration partait, et personne ne le savait.

    La ligne de dépôt est posée AVANT la mise en file. Elle sert de barrière dès le clic, sans
    attendre de savoir ce que le portail répondra — c'est justement entre l'envoi et la réponse
    qu'un second clic coûte le plus cher.
    """
    frappe.only_for(ROLES_CERTIFICAT)

    # Les contrôles locaux restent synchrones : ils sont instantanés, et un refus doit se voir
    # tout de suite plutôt que d'arriver par une notification trois minutes plus tard.
    ctx = contexte(facture)
    if ctx["manques"]:
        return {"statut": "impossible", **ctx}
    if ctx["deja_emis"]:
        return {"statut": "deja emis", **ctx}
    en_cours = M_depot.en_cours(facture)
    if en_cours:
        return {"statut": "depot en analyse", "depot": M_depot.vue(en_cours), **ctx}
    doutes = M_depot.incertains_de(facture)
    if doutes:
        return {"statut": "a verifier", "depot": M_depot.vue(doutes[0]), **ctx}
    manque = coordonnees_exigees(ctx)
    if manque:
        return {"statut": "impossible", **ctx, "manques": [manque]}

    # La ligne porte la date DECLAREE, pas la date de comptabilisation : c'est elle qui part au
    # portail, donc la seule sous laquelle TEJ connait ce depot (cf. `contexte_reserve`).
    nom = M_depot.reserver(contexte_reserve(ctx, date_paiement))
    frappe.db.commit()
    frappe.enqueue("bank_retenue_sync.tej.emis.executer_soumission",
                   queue="long", timeout=2400, facture=facture,
                   date_paiement=date_paiement, depot_nom=nom)
    return {"statut": "en file",
            "depot": M_depot.vue(frappe.get_doc(M_depot.DOCTYPE, nom)), **ctx}


def executer_soumission(facture, date_paiement=None, depot_nom=None) -> dict:
    """La soumission réelle, hors requête desk. Appelée par `frappe.enqueue`.

    ⚠️ TOUT ÉCHEC LAISSE LA LIGNE `incertain`, JAMAIS LIBRE. Une erreur ici ne prouve pas que
    rien n'est parti : le clic « Valider » a pu aboutir avant que la panne survienne. Rendre la
    facture réémettable serait exactement le geste qui déclare en double — c'est au portail de
    trancher, et l'export le dira.
    """
    try:
        res = emettre(facture, dry_run=False, date_paiement=date_paiement,
                      depot_reserve=depot_nom)
    except Exception as e:
        if depot_nom:
            # ⚠️ UN REFUS DU PORTAIL N'EST PAS UNE PANNE, ET UN ARRET AVANT « VALIDER » NON PLUS.
            # Dans les deux cas rien n'est parti, et laisser la facture bloquée sur un `incertain`
            # ferait courir l'utilisateur au portail pour y constater qu'il n'y a rien. Toute
            # AUTRE erreur reste `incertain` — le clic a pu aboutir avant la panne.
            classer_echec(depot_nom, e)
            frappe.db.commit()
        frappe.log_error(title="Soumission TEJ %s" % facture, message=frappe.get_traceback())
        raise

    # Un refus des barrières locales n'a rien envoyé : la réservation n'a plus lieu d'être.
    conclure_resultat(depot_nom, res)
    if res.get("statut") == "soumis" and res.get("reference"):
        try:
            res["pdf"] = attacher_pdf(facture, res["reference"])
        except Exception as e:
            # Le certificat EXISTE deja chez TEJ : echouer ici ne doit pas laisser croire le
            # contraire. La reference est en base, le PDF se reprendra.
            res["pdf"] = {"statut": "echec", "erreur": str(e)[:200]}
            frappe.log_error(title="PDF du certificat TEJ %s" % facture,
                             message=frappe.get_traceback())
    frappe.db.commit()
    return res


@frappe.whitelist()
def reprendre_pdf(facture, reference):
    """Rattrape un PDF qui n'a pas pu etre telecharge juste apres la soumission."""
    frappe.only_for(ROLES_CERTIFICAT)
    res = attacher_pdf(facture, reference)
    frappe.db.commit()
    return res


def export_du_passage():
    """Un lecteur de l'export des certificats emis qui ne lit QU'UNE FOIS. -> callable.

    ⚠️ UNE LECTURE PAR PASSAGE, JAMAIS UNE PAR DEPOT. Le cron examine jusqu'a quarante lignes ;
    l'export est un classeur de plusieurs milliers de lignes servi par le service TEJ. Le relire
    pour chaque depot ferait payer quarante fois la meme reponse au worker unique.

    ⚠️ ET IL NE RAFRAICHIT PAS. Regenerer l'export pilote une session sur le portail : c'est le
    prix d'une soumission reelle, pas celui d'un suivi qui tourne cinq fois par jour. On lit donc
    le dernier export genere — celui de 09h50, ou celui qu'une soumission a produit depuis.

    ⚠️ ET SON ABSENCE NE BLOQUE RIEN. Service injoignable (dev, panne, jeton illisible apres un
    restore) : on rend une liste vide, comme le recap des retenues, en retirant le message qu'un
    `frappe.throw` en profondeur a pu empiler — le suivi des `en_analyse` doit continuer.
    """
    lu = {}

    def lire():
        if "certs" not in lu:
            try:
                lu["certs"] = certificats_emis()
            except Exception:
                lu["certs"] = []
                frappe.clear_last_message()
        return lu["certs"]

    return lire


def certificat_du_portail(ligne, certs):
    """Le certificat vivant que l'export porte pour CE depot, ou None. Pure (hors export).

    ⚠️ DEUX NUMEROS PEUVENT DESIGNER LE MEME DEPOT. Quand le portail incremente le numero chez le
    declarant (`26FA01134` annule -> `26FA01134_V2`), la ligne ERPNext garde celui qui a ete
    DEMANDE tandis que le corps de suivi rendu par le service porte celui qui a ete SOUMIS — et
    c'est ce dernier que l'export affiche. On essaie donc les deux, toujours croises avec le
    matricule du beneficiaire : le numero seul est un numero de facture fournisseur, et deux
    fournisseurs en emettent le meme chaque annee.
    """
    corps = M_depot.corps_de_suivi(ligne)
    mat = corps.get("beneficiaire") or ligne.get("beneficiaire")
    for numero in (corps.get("numero_chez_declarant"), ligne.get("numero_declarant")):
        trouve = certificat_vivant(numero, mat, certs)
        if trouve:
            return trouve
    return None


def _conclure_genere(nom, facture, piece_type, reference, message="", numero="",
                     source="") -> dict:
    """Conclut la ligne sur `genere` et pose le PDF sur la piece d'origine. -> dict.

    Les deux chemins qui peuvent apprendre qu'un certificat existe — la route de statut et le
    repli sur l'export — passent par ici : un seul attachement, donc un seul endroit ou se tromper
    de piece. Un PDF qui echoue ne remet pas la conclusion en cause : le certificat EXISTE chez
    TEJ, sa reference est en base, et le PDF se reprend.
    """
    M_depot.conclure(nom, M_depot.GENERE, reference, message, numero=numero)
    resultat = {"depot": nom, "statut": M_depot.GENERE, "reference": reference}
    if source:
        resultat["source"] = source
    # Le PDF suit le certificat, pas le depot : il n'existait pas avant cet instant.
    try:
        resultat["pdf"] = attacher_pdf(facture, reference, piece_type)
    except Exception as e:
        resultat["pdf"] = {"statut": "echec", "erreur": str(e)[:200]}
        frappe.log_error(title="PDF du certificat TEJ %s" % facture,
                         message=frappe.get_traceback())
    return resultat


def _repli_export(ligne, lire_export) -> dict:
    """Ce que l'export du portail sait d'un depot `incertain` que la route de statut n'a pas
    conclu. -> dict de conclusion, ou None si personne ne peut trancher.

    ⚠️ SANS CE REPLI, UN `incertain` PEUT RESTER ROUGE A VIE ALORS QUE LE CERTIFICAT EXISTE. Le
    suivi ne connaissait qu'une source : la route de statut. Si elle echoue ou ne rend rien —
    numero incremente par le portail, date de paiement qui ne correspond a aucun depot, service
    qui repond a cote — la ligne se contentait d'un `toucher` a chaque passage, et la facture
    portait la pastille « à vérifier sur le portail » pour toujours. L'export des certificats
    EMIS, lui, dit ce que le portail a genere : c'est la meme preuve que celle de la troisieme
    barriere anti-doublon, lue dans l'autre sens.

    ⚠️ SEULEMENT POUR UN `incertain`. Un depot `en_analyse` est dans son etat nominal : le
    conclure sur un homonyme d'export serait remplacer un fait (TEJ analyse) par une deduction.
    """
    if (ligne.get("statut") or "") != M_depot.INCERTAIN:
        return None
    cert = certificat_du_portail(ligne, lire_export())
    if not cert or not cert.get("reference"):
        return None
    return _conclure_genere(
        ligne.get("name"), ligne.get("facture"),
        ligne.get("piece_type") or "Purchase Invoice", cert["reference"],
        "certificat retrouvé dans l'export des certificats émis du portail (état %s) : "
        "la déclaration était bien partie" % (cert.get("etat") or "?"),
        source="export")


def _sans_certificat(statut_courant) -> str:
    """Ce qu'on ajoute au message d'un `incertain` que personne n'a pu conclure. Pure.

    Le champ `message` est ce que la fiche affiche : sans cette phrase, il disait « portail muet »
    et l'utilisateur, qui voit pourtant le certificat sur le portail, ne pouvait pas savoir que
    l'export avait ete consulte lui aussi — ni que la cle du rapprochement est le couple
    « n° de facture fournisseur + matricule ».
    """
    if statut_courant != M_depot.INCERTAIN:
        return ""
    # « n'a rien apporté » plutot que « ne le porte pas » : l'export peut aussi avoir ete
    # illisible, et affirmer l'absence d'un certificat qu'on n'a pas pu lire serait un mensonge.
    return (" — l'export des certificats émis n'a rien apporté non plus (clé : n° chez le "
            "déclarant + matricule) : le doute reste entier, ne pas resoumettre")


def suivre_depot(ligne, lire_export=None) -> dict:
    """Le suivi d'UN depot, et la sortie d'un doute qui n'en etait pas un. -> dict.

    ⚠️ UN `incertain` DONT LE JOB S'EST ARRETE AVANT « VALIDER » N'EST PAS UN DOUTE. Le portail
    et l'export sont interroges D'ABORD (`_suivre_depot`) : si un certificat existe — parce qu'il
    a ete cree a la main entre-temps — la ligne se conclut `genere`. Ce n'est que si personne n'a
    rien trouve qu'on relit le job de creation : arrete a l'etape du beneficiaire, il n'a rien pu
    declarer, et la ligne passe « rien n'a ete soumis » au lieu de bloquer la piece a vie
    (DEP-2026-02304 et -02312, ACC-JV-2026-01182).

    ⚠️ UN SUIVI QUI ECHOUE N'EST PAS UN DOUTE DE PLUS. Le 12/12/2026, la route de statut a rendu
    « 5 certificats portent ce numero » : le filtre du portail ne s'etait pas applique, et le
    robot lisait les cinq premieres lignes de la liste. La ligne restait `incertain` avec ce
    message, alors que le job de creation prouvait toujours l'arret avant « Valider ». La preuve
    porte sur CE depot et ne depend pas de ce que le portail montre ce jour-la : elle se lit
    aussi quand le suivi rend « erreur ». L'export, lui, a deja ete consulte par `_suivre_depot`.
    """
    res = _suivre_depot(ligne, lire_export)
    rendu = (res or {}).get("statut")
    en_doute = (ligne.get("statut") if isinstance(ligne, dict) else ligne.statut) == M_depot.INCERTAIN
    if rendu != M_depot.INCERTAIN and not (rendu == "erreur" and en_doute):
        return res
    nom = ligne["name"] if isinstance(ligne, dict) else ligne.name
    job = (ligne.get("job_creation") if isinstance(ligne, dict) else ligne.job_creation) \
        or frappe.db.get_value(M_depot.DOCTYPE, nom, "job_creation")
    lu = lire_job(job)
    motif = motif_non_soumis(lu.get("error"), lu)
    if not motif:
        return res
    message = "rien n'a été soumis à TEJ : %s" % motif
    M_depot.marquer(nom, M_depot.ECHEC, message)
    return {"depot": nom, "statut": M_depot.ECHEC, "message": message}


def _suivre_depot(ligne, lire_export=None) -> dict:
    """Demande a TEJ ou en est UN depot, et conclut s'il est genere. -> dict.

    ⚠️ RIEN N'EST RESOUMIS ICI. La route de statut est en lecture seule au contrat ; c'est
    precisement ce qui permet de la rappeler autant que necessaire. TEJ analyse ses depots quand
    il veut, et rien de notre cote ne peut l'accelerer.

    ⚠️ ET QUAND ELLE NE CONCLUT PAS, L'EXPORT DES CERTIFICATS EMIS EST LA SECONDE SOURCE. Elle
    seule ne suffisait pas : un depot `incertain` qu'elle ignore restait bloque a vie (cf.
    `_repli_export`). `lire_export` permet a un passage de cron de ne lire l'export qu'une fois
    pour toutes ses lignes.
    """
    nom = ligne["name"] if isinstance(ligne, dict) else ligne.name
    facture = ligne["facture"] if isinstance(ligne, dict) else ligne.facture
    # La nature de la piece voyage avec le depot : c'est elle qui dit ou poser le certificat.
    piece_type = ((ligne.get("piece_type") if isinstance(ligne, dict) else ligne.piece_type)
                  or "Purchase Invoice")
    statut_courant = ligne["statut"] if isinstance(ligne, dict) else ligne.statut
    lire_export = lire_export or export_du_passage()

    try:
        vu = M_depot.interroger(ligne)
    except Exception as e:
        # Le suivi est muet, mais le certificat peut EXISTER : l'export tranche avant qu'on se
        # contente de noter l'echec.
        repli = _repli_export(ligne, lire_export)
        if repli:
            return repli
        M_depot.toucher(nom, "suivi impossible : %s%s" % (
            str(e)[:200], _sans_certificat(statut_courant)))
        return {"depot": nom, "statut": "erreur", "erreur": str(e)[:200]}

    if vu["statut"] == M_depot.GENERE and vu["reference"]:
        return _conclure_genere(nom, facture, piece_type, vu["reference"],
                                vu.get("message") or "", vu.get("depot_numero") or "")

    if vu["statut"] == "introuvable":
        # ⚠️ « INTROUVABLE » N'EST PAS UN ETAT DE LA LIGNE, C'EST UN DOUTE. Le service le rend quand ni
        # certificat ni depot identifiable : soit rien n'est parti, soit la periode compte plusieurs
        # depots dont aucun n'est attribuable sans numero (`candidats`). Le poser comme statut faisait
        # refuser l'enregistrement (« Statut ne peut pas etre "introuvable" », 09/11/2026). L'export est
        # consulte, puis la ligne reste ce qu'elle est — incertaine — et dit ce qu'elle a vu.
        repli = _repli_export(ligne, lire_export)
        if repli:
            return repli
        candidats = vu.get("candidats") or []
        note = vu.get("message") or "ni certificat, ni depot identifiable"
        if candidats:
            note += " Depots de la periode : %s." % ", ".join(candidats)
        M_depot.toucher(nom, note + _sans_certificat(statut_courant))
        return {"depot": nom,
                "statut": (M_depot.INCERTAIN if statut_courant == M_depot.INCERTAIN else statut_courant),
                "message": note, "candidats": candidats}

    if vu["statut"] and vu["statut"] not in (M_depot.EN_ANALYSE, M_depot.GENERE):
        M_depot.conclure(nom, vu["statut"], "", vu.get("message") or "")
        return {"depot": nom, "statut": vu["statut"]}

    # Un `incertain` que le portail dit `en_analyse` n'est plus incertain : le depot existe,
    # la declaration est bien partie — la ligne reprend le circuit nominal (et son numero de
    # depot, qu'une conclusion prematuree n'avait jamais pu enregistrer).
    # ⚠️ SEULEMENT SI LE DEPOT A ETE IDENTIFIE PAR SON NUMERO. Retrouve par la seule periode, un depot
    # du meme mois peut etre celui d'un AUTRE fournisseur : le 09/11/2026, deux soumissions le meme
    # soir, et le suivi de la premiere (sans numero) a adopte IN260068, le depot de la seconde. Sans
    # numero sur et sans le service d'avant (qui ne disait pas d'ou venait le depot : on ne l'adopte
    # pas non plus), la ligne reste incertaine : l'export des certificats emis, lui, tranchera par le
    # numero chez le declarant.
    if vu["statut"] == M_depot.EN_ANALYSE and statut_courant == M_depot.INCERTAIN:
        if vu.get("depot_source") == "numero":
            M_depot.conclure(nom, M_depot.EN_ANALYSE, "", vu.get("message") or "",
                             numero=vu.get("depot_numero") or "")
            return {"depot": nom, "statut": M_depot.EN_ANALYSE,
                    "message": vu.get("message") or ""}
        note = ("un depot %s existe pour la periode mais rien ne prouve qu'il est celui de cette facture "
                "(plusieurs fournisseurs peuvent declarer le meme mois) : la ligne reste a verifier, le "
                "certificat sera reconnu par son numero chez le declarant quand TEJ l'aura genere."
                % (vu.get("depot_numero") or "?"))
        M_depot.toucher(nom, note + _sans_certificat(statut_courant))
        return {"depot": nom, "statut": M_depot.INCERTAIN, "message": note}

    # La route de statut n'a rien conclu : l'export est la derniere chance de sortir un
    # `incertain` de son doute. Un `en_analyse`, lui, attend simplement son tour.
    repli = _repli_export(ligne, lire_export)
    if repli:
        return repli

    M_depot.toucher(nom, (vu.get("message") or "") + _sans_certificat(statut_courant))
    # Le message du service dit s'il faut attendre ou surtout pas resoumettre : il remonte jusqu'a
    # l'ecran, au lieu de finir dans un champ que personne n'ouvre.
    return {"depot": nom,
            "statut": (M_depot.INCERTAIN if statut_courant == M_depot.INCERTAIN
                       else M_depot.EN_ANALYSE),
            "message": vu.get("message") or ""}


def verifier_depots(limite: int = 20) -> dict:
    """Passe en revue les depots que TEJ n'a pas encore analyses. Point d'entree du cron."""
    # ⚠️ D'ABORD LES TACHES DE FOND PERDUES. Un worker tue au mauvais moment laisse une ligne
    # `en_envoi` eternelle, qui bloque la facture sans rien expliquer. On la marque `incertain`
    # SANS la liberer : le portail a peut-etre validé avant la panne, et rendre la facture
    # reemettable sur ce doute serait la pire des reponses.
    perdus = M_depot.perdus()
    for ligne in perdus:
        M_depot.marquer(ligne["name"], M_depot.INCERTAIN,
                        "la tâche de soumission ne s'est jamais conclue — vérifier sur le "
                        "portail TEJ si le dépôt existe avant tout nouveau geste")
        frappe.db.commit()

    # LES `incertain` AUSSI : la route de statut est en lecture seule, la rappeler ne coute
    # rien — et elle seule peut conclure un depot que la confirmation post-Valider a rate
    # (fausse alerte constatee en prod le 26/08/2026 sur DEP-2026-00323, certificat pourtant
    # genere). Sans cette reprise, la facture restait « a verifier sur le portail » a jamais.
    a_suivre = M_depot.ouverts(limite) + M_depot.incertains(limite)
    # Un seul lecteur pour tout le passage : l'export ne se lit qu'a la premiere ligne qui en a
    # besoin, et pas du tout si aucune n'est `incertain`.
    lire_export = export_du_passage()
    out = []
    for ligne in a_suivre:
        out.append(suivre_depot(ligne, lire_export))
        frappe.db.commit()
    return {"perdus": len(perdus), "examines": len(a_suivre),
            "generes": len([r for r in out if r.get("statut") == M_depot.GENERE]),
            "details": out}


def verifier_depots_recents() -> dict:
    """Relit de pres les depots qu'on vient de soumettre. Point d'entree du cron de 5 minutes.

    Ne coute RIEN quand rien n'attend (une requete locale). Sinon, memes gestes que le passage
    regulier, en lecture seule cote portail : la route de statut, puis l'export deja genere.
    """
    a_suivre = M_depot.recents_a_suivre()
    if not a_suivre:
        return {"examines": 0, "details": []}
    lire_export = export_du_passage()
    out = []
    for ligne in a_suivre:
        out.append(suivre_depot(ligne, lire_export))
        frappe.db.commit()
    return {"examines": len(a_suivre), "details": out}


def lever_doute(facture, piece_type=None) -> dict:
    """« J'ai regarde le portail : il n'y a rien. » -> dict. La seule sortie A LA MAIN d'un doute.

    ⚠️ ON NE CROIT PAS SUR PAROLE, ON RELIT D'ABORD. L'export des certificats emis est REGENERE,
    puis le portail est interroge sur le depot : si un certificat ou un depot en analyse existe,
    le doute se conclut tout seul dans le bon sens et rien n'est abandonne. Ce n'est que lorsque
    ni l'un ni l'autre ne porte cette piece que la ligne passe `abandonne` — au nom de celui qui
    l'a demande, parce que c'est lui qui rend la piece reemettable.
    """
    doutes = M_depot.incertains_de(facture, piece_type=piece_type)
    if not doutes:
        return {"statut": "aucun doute", "leves": 0}
    certs = certificats_emis(rafraichir=True)
    leves = []
    for ligne in doutes:
        cert = certificat_du_portail(ligne, certs)
        if cert and cert.get("reference"):
            return _conclure_genere(
                ligne["name"], ligne["facture"], ligne.get("piece_type") or "Purchase Invoice",
                cert["reference"],
                "certificat retrouvé dans l'export des certificats émis du portail (état %s)"
                % (cert.get("etat") or "?"), source="export")
        vu = M_depot.interroger(ligne)
        if vu.get("statut") in (M_depot.GENERE, M_depot.EN_ANALYSE):
            # Le portail connait un depot ou un certificat : le suivi normal le conclura.
            res = suivre_depot(ligne, lambda: certs)
            frappe.db.commit()
            return {"statut": "a suivre", "depot": ligne["name"],
                    "message": vu.get("message") or "", "suivi": res}
        M_depot.marquer(ligne["name"], M_depot.ABANDONNE,
                        "doute levé par %s le %s : ni certificat ni dépôt pour cette pièce sur "
                        "le portail (export régénéré et dépôts de la période relus)"
                        % (frappe.session.user, frappe.utils.now_datetime().strftime("%d/%m/%Y %H:%M")))
        leves.append(ligne["name"])
    frappe.db.commit()
    return {"statut": "leve", "leves": len(leves), "depots": leves}


@frappe.whitelist()
def suivre(facture):
    """Le bouton : ou en est le depot de cette facture, maintenant.

    ⚠️ LES `incertain` AUSSI, ET C'ETAIT LE SEUL CAS OU LE BOUTON SERVAIT VRAIMENT. `en_cours` ne
    voit que `en_envoi` et `en_analyse` : devant une facture bloquee « à vérifier sur le portail »,
    « Vérifier maintenant » repondait « aucun dépôt en attente » — alors que c'est precisement la
    ligne a relire, et que le suivi sait maintenant la conclure depuis l'export.
    """
    frappe.only_for(ROLES_CERTIFICAT)
    ligne = M_depot.en_cours(facture) or M_depot.dernier_incertain(facture)
    if not ligne:
        return {"statut": "aucun depot en analyse"}
    # Rien a demander a TEJ tant que la tache de fond n'a pas fini : il n'y a pas encore de depot
    # a suivre, et l'interroger sur un numero qui n'existe pas rendrait un « introuvable » qu'on
    # prendrait pour un refus.
    if ligne.statut == M_depot.EN_ENVOI:
        return {"depot": ligne.name, "statut": M_depot.EN_ENVOI,
                "soumis_le": str(ligne.soumis_le or ""),
                "progression": progression(ligne)}
    res = suivre_depot(ligne)
    frappe.db.commit()
    return res
