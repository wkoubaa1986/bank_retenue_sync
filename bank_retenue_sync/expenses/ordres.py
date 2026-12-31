"""Ordres de paiement : l'attente entre l'ecriture anticipee et le virement reel.

Les salaires et le loyer sont comptabilises AVANT que la banque ne bouge (2 jours avant la fin du
mois, le 15 tous les deux mois). L'ecriture seule ne prouve donc rien : elle dit ce qu'on doit
payer, pas ce qui est parti. Un ordre de paiement porte cette attente, et le rapprochement
bancaire la solde.

Trois issues, jamais silencieuses :
  - `Vire`      : un debit du bon montant est apparu dans la fenetre attendue ;
  - `Ecart`     : un debit plausible est apparu, mais d'un montant different -> a examiner ;
  - `En attente`: rien n'est parti. Passe la date prevue, c'est une alerte.

UN MOUVEMENT NE CONFIRME QU'UN SEUL ORDRE. Les trois salaires tombent le meme jour, sur le meme
compte, avec des libelles identiques ('VIR TN AUTRE BQ') : sans consommation exclusive, un seul
debit de 1700 pourrait solder les trois.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import timedelta

import frappe
from frappe.utils import flt, getdate

DOCTYPE = "BRS Ordre de Paiement"

STATUT_ATTENTE = "En attente"
STATUT_VIRE = "Vire"
STATUT_ECART = "Ecart"
TYPE_TRAITE = "Traite bancaire"
REGLE_TRAITE = "traite_emise"

# Fenetre autour de la date prevue : l'ecriture est anticipee de quelques jours, et la banque
# peut executer le virement avec un decalage.
FENETRE_JOURS = 7
# Au-dela, deux montants ne designent plus la meme operation.
TOLERANCE_MONTANT = 0.005


def creer_ordre(libelle, montant, date_prevue, journal_entry=None, type_depense=None,
                beneficiaire=None, compte_banque=None, source_regle=None, periode=None,
                insert: bool = True):
    """Cree l'ordre attache a une ecriture anticipee. Idempotent sur (source_regle, periode)."""
    if source_regle and periode and frappe.db.exists(
            DOCTYPE, {"source_regle": source_regle, "periode": periode,
                      "statut": ["!=", "Annule"]}):
        return None
    doc = frappe.new_doc(DOCTYPE)
    doc.update({
        "libelle": libelle, "montant": flt(montant, 3), "date_prevue": date_prevue,
        "journal_entry": journal_entry, "type_depense": type_depense,
        "beneficiaire": beneficiaire, "compte_banque": compte_banque,
        "source_regle": source_regle, "periode": periode, "statut": STATUT_ATTENTE,
    })
    if insert:
        doc.insert(ignore_permissions=True)
    return doc


def ordres_en_attente(date_max=None) -> list:
    filters = {"statut": STATUT_ATTENTE}
    if date_max:
        filters["date_prevue"] = ["<=", getdate(date_max)]
    return frappe.db.get_all(
        DOCTYPE, filters=filters, limit_page_length=0, order_by="date_prevue asc",
        fields=["name", "libelle", "montant", "date_prevue", "compte_banque", "source_regle",
                "journal_entry", "periode", "type_depense", "beneficiaire"])


def salaires_en_attente():
    return [o for o in ordres_en_attente() if o.get("type_depense") == "Salaire"]


def sans_salaires_vires(mouvements):
    """Un ordre confirmé réserve son débit même si son écriture n'a pas pu être remplacée."""
    from bank_retenue_sync.bank import registry

    if not mouvements:
        return []
    vires = set(frappe.db.get_all(
        DOCTYPE, filters={"type_depense": "Salaire", "statut": STATUT_VIRE, "mouvement": ["is", "set"]},
        pluck="mouvement", limit_page_length=0))
    return [m for m in mouvements if (m.get("cle") or registry.movement_key(m, m.get("banque"))) not in vires]


def _date_prevue(ordre):
    """Sans échéance, pas de fenêtre. getdate(None) donnerait aujourd’hui."""
    if ordre.get("type_depense") in (TYPE_TRAITE, "Salaire") and not ordre.get("date_prevue"):
        return None
    return getdate(ordre.get("date_prevue"))


def _montant_et_banque_traite(ordre, mouvement):
    """Au millime, sur le compte de l’ordre (Zitouna pour les anciens ordres)."""
    from bank_retenue_sync.expenses import reglement

    return (flt(mouvement["debit"], 3) == flt(ordre.get("montant"), 3)
            and bool(reglement.compte_debit_traite(ordre, mouvement)))


def _mots(texte):
    texte = unicodedata.normalize("NFKD", (texte or "").upper())
    return re.findall(r"[^\W_]+", "".join(c for c in texte if not unicodedata.combining(c)))


def _nom_virement(mouvement):
    """Nom éventuel après le préfixe bancaire. None exclut notamment les commissions et les cartes."""
    mots = " ".join(_mots(mouvement.get("operation")))
    if not mots:
        return []
    prefixe = re.match(r"^VIR(?:EMENT)?\b(?: (?:TN|TUNISIE))?(?: (?:MM|MEME|AUTRE) (?:BQ|BANQUE))?\b", mots)
    return mots[prefixe.end():].split() if prefixe else None


# La Zitouna coupe le nom du bénéficiaire à 16 caractères : « MOHAMED AMINE FE », « HEITHEM BEN AHME ».
NOM_COUPE = 16
CIVILITES = {"MR", "MME", "MLLE"}
ABREGES = dict.fromkeys(("MED", "MD", "MOHAMMED", "MOHAMAD"), "MOHAMED")


def _meme_personne(nom, attendu):
    """Le nom du libellé bancaire est-il celui de l'ordre ? Tolérer les accents, l'inversion prénom/nom, un nom plus
    complet d'un côté (« Akram » payé à « AKRAM MORCHEDI », « Sadok Bouziri » à « SADOK BEN ALI BOUZIRI ») et un
    dernier mot coupé par la banque ; jamais un prénom commun ou un tiers portant le même patronyme."""
    # Un espace final peut disparaître à la normalisation. Au-delà de la largeur
    # bancaire, le dernier mot n'est plus un préfixe fiable.
    coupe = len(" ".join(nom)) in (NOM_COUPE - 1, NOM_COUPE)
    nom, attendu = ([ABREGES.get(m, m) for m in mots if m not in CIVILITES] for mots in (nom, attendu))
    if not attendu or not nom:
        return False
    if len(attendu) == 1:
        # Anciens ordres au prénom seul. Ne pas le chercher parmi les patronymes.
        return len(attendu[0]) > 1 and nom[0] == attendu[0]
    if set(attendu) <= set(nom):
        return True
    if len(set(nom)) < 2:
        return False
    # Deux prénoms sans le patronyme, ou le patronyme composé seul, ne suffisent pas.
    if not coupe and attendu[-1] not in nom:
        return False
    if attendu[-2] in {"BEN", "BENT", "EL"} and set(nom) <= set(attendu[-2:]):
        return False
    entiers, dernier = set(nom[:-1]), nom[-1]
    return entiers <= set(attendu) and (dernier in attendu or (
        coupe and any(m.startswith(dernier) for m in set(attendu) - entiers)))


def _salaire_compatible(ordre, mouvement):
    debit = flt(mouvement.get("debit"), 3)
    if debit <= 0 or debit != flt(ordre.get("montant"), 3) or flt(mouvement.get("credit")):
        return False
    nom = _nom_virement(mouvement)
    if nom is None:
        return False
    if not nom:
        return True
    # Les anciens ordres ont « Salaire » dans le bénéficiaire.
    noms = []
    for libelle in (ordre.get("beneficiaire"), ordre.get("libelle")):
        attendu = _mots(re.sub(r"\s+\d{2}-\d{4}$", "", libelle or ""))
        while attendu[:1] == ["SALAIRE"]:
            attendu = attendu[1:]
        noms.append(attendu)
    # Une règle abrégée ne doit pas contredire le nom complet de la fiche.
    longueur = max(map(len, noms))
    return any(_meme_personne(nom, n) for n in noms if len(n) == longueur)


def _debit_compatible(ordre, mouvement):
    """Un lien explicite réserve le débit à sa traite. Le registre ordinaire n’en porte pas."""
    from bank_retenue_sync.bank import registry
    from bank_retenue_sync.expenses import reglement

    cible = mouvement.get("ordre_traite")
    if ordre.get("type_depense") == "Salaire" and not _salaire_compatible(ordre, mouvement):
        return False
    if ordre.get("type_depense") != TYPE_TRAITE:
        return (not cible and mouvement.get("banque") in (None, "", registry.BANQUE_DEFAUT)
                and mouvement.get("compte_banque") in (None, "", reglement.BANK_ACCOUNT))
    return bool((not cible or cible == ordre.get("name")) and ordre.get("journal_entry")
                and _montant_et_banque_traite(ordre, mouvement))


def ordre_en_attente_pour(m: dict, ordres: list = None, fenetre: int = FENETRE_JOURS):
    """L'ordre « En attente » que ce debit viendra confirmer, ou None.

    Meme critere que `confirmer_par_banque` (montant exact, date dans la fenetre autour de la
    date prevue) : c'est ce qui permet au moteur des depenses recurrentes de LAISSER ce mouvement
    a la confirmation des ordres au lieu de le comptabiliser une seconde fois.

    ⚠️ Pourquoi : le 01/10/2026, trois salaires de septembre debites par la banque le 1er
    octobre ont ete comptabilises deux fois. Le moteur nomme l'ecriture d'apres la date du
    mouvement (« Salaire X 10-2026 »), ne retrouve donc pas l'ecriture anticipee « 09-2026 »,
    et cree une ecriture d'octobre ; une seconde plus tard la confirmation rattache le meme
    virement a l'ordre de septembre. Les virements du 30/09 (Sadok, Akram), eux, portaient le
    bon mois et avaient ete reconnus. `ordres` est injectable (tests) ; sans lui, lecture en base.
    """
    debit = flt((m or {}).get("debit"), 3)
    if not debit or not (m or {}).get("date"):
        return None
    jour = getdate(m["date"])
    for o in (ordres if ordres is not None else ordres_en_attente()):
        if abs(flt(o.get("montant"), 3) - debit) > TOLERANCE_MONTANT:
            continue
        prevue = _date_prevue(o)
        if prevue and abs((jour - prevue).days) <= fenetre and _debit_compatible(o, m):
            return o
    return None


def libelle_traite(ordre):
    """La caisse garde le numéro, zéros initiaux compris, dans « écriture|numéro »."""
    numero = (ordre.get("periode") or "").partition("|")[2].strip()
    if not numero and ordre.get("journal_entry"):
        numero = frappe.db.get_value("Journal Entry", ordre.journal_entry, "cheque_no")
    beneficiaire = ordre.get("beneficiaire") or (ordre.get("libelle") or "").partition(" — ")[2]
    return f"Traite n° {numero or ordre.name} — {beneficiaire or 'bénéficiaire non renseigné'}"


def ordre_vire(cle, *, verrouiller=False):
    return frappe.db.get_value(DOCTYPE, {"mouvement": cle, "statut": STATUT_VIRE},
                               ["name", "type_depense", "journal_entry", "periode", "montant",
                                "beneficiaire", "libelle"], as_dict=True, for_update=verrouiller)


def classement_traite(ordre, je):
    """Même pièce sur les deux registres. Respecter le réglage de soumission des écritures."""
    from bank_retenue_sync.bank import classify as C

    etat = frappe.db.get_value("Journal Entry", je, "docstatus") if je else None
    raison = libelle_traite(ordre)
    if etat == 1:
        statut = C.STATUT_IDENTIFIE
    elif etat == 0:
        statut = C.STATUT_IDENTIFIE_BROUILLON
        raison += " (écriture en brouillon)"
    else:
        statut = C.STATUT_A_VERIFIER
        raison += " (écriture annulée ou absente)"
    return dict(categorie=REGLE_TRAITE, regle=REGLE_TRAITE, groupe=None, statut=statut, raison=raison,
                document_type="Journal Entry", document_name=je,
                montant_document=flt(ordre.montant, 3) if etat in (0, 1) else 0, ecart=0)


def _valeurs_virement(cle, mouvement):
    return dict(statut=STATUT_VIRE, mouvement=cle, date_virement=mouvement["date"],
                montant_virement=flt(mouvement["debit"], 3), ecart=0)


def _confirmer_traite(ordre, mouvement, valeurs, detail, *, motif=None):
    """Transfert et confirmation en une transaction, même si deux passages se croisent."""
    from bank_retenue_sync.bank import registry
    from bank_retenue_sync.expenses import reglement

    actuel = frappe.get_doc(DOCTYPE, ordre.name, for_update=True)
    if actuel.statut != STATUT_ATTENTE:
        return False
    frappe.db.savepoint("traite_fournisseur")
    try:
        if (actuel.journal_entry != ordre.journal_entry or actuel.date_prevue != ordre.date_prevue
                or actuel.type_depense != ordre.type_depense or actuel.compte_banque != ordre.compte_banque
                or not _debit_compatible(actuel, mouvement)):
            raise ValueError("Ordre modifié pendant le rapprochement.")
        je = reglement.regler_traite(actuel, mouvement)
        frappe.db.set_value(DOCTYPE, ordre.name, dict(valeurs, journal_entry=je))
        if valeurs["mouvement"]:
            classement = classement_traite(actuel, je)
            frappe.db.set_value(registry.DOCTYPE, valeurs["mouvement"], classement)
            if motif:
                # La pièce du lien manuel est l'écriture. L'ordre porte le lien inverse.
                registry.marquer_lien(valeurs["mouvement"], [dict(doctype="Journal Entry", name=je)],
                                      motif, frappe.session.user)
                detail["classement"] = classement
        detail.update(je=je, je_anticipee=ordre.journal_entry)
    except Exception as exc:
        frappe.db.rollback(save_point="traite_fournisseur")
        detail.update(statut=STATUT_ATTENTE, erreur_reglement=str(exc)[:160])
    return True


def rattacher_traite(doc, nom, motif):
    """Débit verrouillé par la page. Le choix explicite remplace la recherche à ±7 jours."""
    from bank_retenue_sync.expenses import reglement

    if doc.sens != "Debit" or flt(doc.credit, 3) or flt(doc.debit, 3) <= 0 or not doc.date:
        frappe.throw("Une traite émise exige un débit bancaire daté.")
    if not debit_non_identifie(doc) or ordre_vire(doc.name, verrouiller=True):
        frappe.throw("Ce débit est déjà affecté ou ignoré. Actualisez la page.")
    ordre = frappe.get_doc(DOCTYPE, nom, for_update=True)
    if ordre.type_depense != TYPE_TRAITE or ordre.statut != STATUT_ATTENTE or ordre.mouvement:
        frappe.throw("Choisissez une traite émise encore en attente de débit.")
    mouvement = dict(date=doc.date, debit=doc.debit, reference=doc.reference, banque=doc.banque,
                     ordre_traite=ordre.name)
    if not reglement.compte_debit_traite(ordre, mouvement):
        frappe.throw("La banque du débit diffère de celle de la traite.")
    if flt(doc.debit, 3) != flt(ordre.montant, 3):
        frappe.throw("Le montant du débit doit être égal à celui de la traite au millime près.")
    if not ordre.journal_entry:
        frappe.throw("L’écriture d’origine de cette traite est absente.")

    valeurs = _valeurs_virement(doc.name, mouvement)
    detail = {}
    if not _confirmer_traite(ordre, mouvement, valeurs, detail, motif=motif) or "erreur_reglement" in detail:
        frappe.throw("Confirmation impossible. Vérifiez l’ordre, son écriture et la période comptable.")
    return detail["classement"]


def debit_non_identifie(doc):
    return (doc.sens == "Debit" and doc.statut in ("Orphelin", "A verifier")
            and not doc.ignore_manuel and not doc.lien_manuel and not doc.document_name
            and doc.regle != REGLE_TRAITE)


def detacher_traite(doc, nom):
    """Annuler uniquement le transfert distinct, jamais le règlement des achats."""
    from bank_retenue_sync.bank import registry
    from bank_retenue_sync.expenses import reglement

    ordre = frappe.get_doc(DOCTYPE, nom, for_update=True)
    origine, _, numero = (ordre.periode or "").partition("|")
    if (ordre.type_depense != TYPE_TRAITE or ordre.statut != STATUT_VIRE or ordre.mouvement != doc.name
            or not origine or not numero or not ordre.journal_entry or origine == ordre.journal_entry
            or doc.document_type != "Journal Entry" or doc.document_name != ordre.journal_entry
            or doc.sens != "Debit" or flt(doc.credit, 3) or doc.ignore_manuel
            or not frappe.db.exists("Journal Entry", origine)):
        frappe.throw("Détachement refusé. Impossible de retrouver le règlement d’origine et un transfert distinct.")
    source = frappe.get_doc("Journal Entry", origine, for_update=True)
    transfert = frappe.get_doc("Journal Entry", ordre.journal_entry, for_update=True)
    mouvement = dict(date=doc.date, banque=doc.banque, debit=doc.debit)
    try:
        banque, _ = reglement._verifier_traite(ordre, mouvement, source)
    except ValueError:
        frappe.throw("Détachement refusé. Le règlement d’origine ne correspond plus à la traite.")
    montant = flt(ordre.montant, 3)
    lignes = [(a.account, flt(a.debit_in_account_currency, 3), flt(a.credit_in_account_currency, 3))
              for a in transfert.accounts]
    marque = f"Débit de la traite n° {numero} — ordre {nom} — règlement {origine}"
    if (transfert.docstatus != 1 or transfert.company != source.company or transfert.cheque_no != numero
            or getdate(transfert.posting_date) != getdate(doc.date)
            or (transfert.user_remark or "").split(" | ")[0] != marque
            or lignes != [(reglement.cycle("traite")["compte"], montant, 0), (banque, 0, montant)]):
        frappe.throw("Détachement refusé. Il faut un transfert validé, distinct du règlement et inchangé.")

    frappe.db.savepoint("detacher_traite")
    try:
        frappe.db.set_value(DOCTYPE, nom, dict(statut=STATUT_ATTENTE, journal_entry=origine, mouvement=None,
                                               date_virement=None, montant_virement=0, ecart=0))
        registry.retirer_lien(doc.name)
        classement = dict.fromkeys(registry.CLASSIFICATION_FIELDS)
        classement.update(statut="A verifier", raison="Traite détachée, débit à identifier.", reglement=None,
                          montant_document=0, ecart=0)
        frappe.db.set_value(registry.DOCTYPE, doc.name, classement)
        transfert.flags.ignore_permissions = True
        transfert.cancel()
    except Exception:
        frappe.db.rollback(save_point="detacher_traite")
        raise
    return {"statut": classement["statut"]}


def _choisir_debit(ordre, debits, consommes, fenetre, salaires=()):
    """Réserve le débit libre le plus proche, avec sa clé si le registre le porte."""
    from bank_retenue_sync.bank import registry

    prevue = _date_prevue(ordre)
    if not prevue:
        return None, "échéance absente de l’ordre"
    debut, fin = prevue - timedelta(days=fenetre), prevue + timedelta(days=fenetre)
    candidats = [
        m for m in debits
        if debut <= getdate(m["date"]) <= fin
        and abs(flt(m["debit"], 3) - flt(ordre.montant, 3)) <= TOLERANCE_MONTANT
    ]
    compatibles = [m for m in candidats if _debit_compatible(ordre, m)]

    def priorite(m):
        # Réserver d’abord le débit nominatif à son salarié, même si un débit anonyme est plus proche.
        return (ordre.type_depense == "Salaire" and not _nom_virement(m), abs((getdate(m["date"]) - prevue).days))

    concurrence = False
    for m in sorted(compatibles, key=priorite):
        cle = (m.get("cle") if ordre.type_depense == "Salaire" else None) or registry.movement_key(m, m.get("banque"))
        if cle in consommes:
            continue
        # Un virement nominatif reste au salarié, même si un loyer vient avant
        # lui. Si le nom coupé convient à deux salaires, ne choisir ni l'un ni l'autre.
        if salaires and _nom_virement(m) and ordre_en_attente_pour(
                m, [o for o in salaires if o.name != ordre.name], fenetre):
            concurrence = True
            continue
        consommes.add(cle)
        # Même ordre de verrouillage que « Rattacher » : débit puis ordre. Si le
        # premier débit vient d'être affecté, examiner aussi les suivants.
        ligne = frappe.db.get_value(registry.DOCTYPE, cle, ["name", "ignore_manuel", "lien_manuel"],
                                    as_dict=True, for_update=True)
        # Un débit arbitré à la main ne déclenche jamais le transfert d'une traite.
        # Pour les salaires et loyers, la confirmation remplace l'écriture anticipée
        # sans modifier le choix manuel qui reste prioritaire au reclassement.
        arbitre = ligne and (ligne.ignore_manuel or ligne.lien_manuel)
        if ligne and (ordre_vire(cle, verrouiller=True) or (arbitre and ordre.type_depense == TYPE_TRAITE)):
            continue
        return (m, cle if ligne else None), None
    if concurrence:
        return None, "virement nominatif compatible avec un autre ordre de salaire"
    if compatibles:
        return None, "débit déjà consommé ou ignoré"
    if ordre.type_depense != TYPE_TRAITE:
        return None, "aucun debit du montant attendu dans la fenetre"
    if not any(_montant_et_banque_traite(ordre, m) for m in candidats):
        return None, "aucun débit identifié pour cette traite sur sa banque"
    if not ordre.journal_entry:
        return None, "écriture de la traite absente de l’ordre"
    return None, "débit réservé à un autre ordre"


def confirmer_par_banque(movements: list, fenetre: int = FENETRE_JOURS,
                         regler_ecritures: bool = True) -> dict:
    """Confronte les ordres en attente aux debits du releve.

    `movements` : mouvements au format dict nu (registre ou export).

    `regler_ecritures=True` : quand un ordre passe a « Vire », son ecriture ANTICIPEE — posee sur
    le compte d'attente — est annulee, supprimee, et recreee sur la BANQUE avec la reference du
    virement, a date de comptabilisation inchangee. Meme cycle que les factures Aramex et les
    notes d'honoraire (cf. expenses/reglement.py), a une difference pres qui le rend plus sur :
    ici le rapprochement est deja fait (l'ordre porte le lien vers l'ecriture ET vers le
    mouvement), la ou `reglement` doit le retrouver par le seul montant.
    Pour une traite, le montant exact et la date sur sa banque suffisent, sauf si le
    débit est déjà consommé ou explicitement réservé à un autre ordre.
    Un transfert distinct préserve les factures et les autres échéances d'une dépense.
    Le passer a False rend a cette fonction son ancien contrat : ne toucher qu'aux statuts.
    """
    from bank_retenue_sync.expenses import reglement

    debits = [m for m in (movements or []) if flt(m.get("debit"), 3) and m.get("date")]
    ordres = ordres_en_attente()
    out = {"vires": 0, "ecarts": 0, "en_attente": 0, "detail": []}
    # Au passage suivant, un débit déjà confirmé ne doit pas solder un second ordre.
    consommes = set()
    if ordres and debits:
        consommes.update(frappe.db.get_all(
            DOCTYPE, filters={"statut": STATUT_VIRE, "mouvement": ["is", "set"]},
            pluck="mouvement", limit_page_length=0))

    salaires = [o for o in ordres if o.type_depense == "Salaire"]
    for o in ordres:
        choix, raison = _choisir_debit(o, debits, consommes, fenetre, salaires)
        if choix:
            m, cle = choix
            valeurs = _valeurs_virement(cle, m)
            detail = {"ordre": o.name, "statut": STATUT_VIRE,
                      "libelle": o.libelle, "date": str(m["date"])}
            if regler_ecritures and o.type_depense == TYPE_TRAITE:
                if _confirmer_traite(o, m, valeurs, detail):
                    out["vires" if detail["statut"] == STATUT_VIRE else "en_attente"] += 1
                    out["detail"].append(detail)
                continue
            if o.type_depense == "Salaire":
                # La fiche peut avoir changé depuis la lecture des ordres en attente.
                actuel = frappe.get_doc(DOCTYPE, o.name, for_update=True)
                if (actuel.statut != STATUT_ATTENTE or actuel.mouvement or actuel.journal_entry != o.journal_entry
                        or actuel.type_depense != o.type_depense or actuel.date_prevue != o.date_prevue
                        or not _debit_compatible(actuel, m)):
                    continue
            frappe.db.set_value(DOCTYPE, o.name, valeurs)
            out["vires"] += 1
            if regler_ecritures and o.journal_entry and frappe.db.exists(
                    "Journal Entry", o.journal_entry):
                if o.type_depense == "Salaire":
                    frappe.db.savepoint("reglement_salaire")
                try:
                    res = reglement.regler(
                        {"name": o.journal_entry, "montant": flt(o.montant, 3)}, m,
                        insert=True, cle="calendrier")
                    detail["je"] = res.get("je")
                    detail["je_anticipee"] = res.get("je_ancienne")
                    frappe.db.set_value(DOCTYPE, o.name, "journal_entry", res.get("je"))
                except Exception as e:
                    if o.type_depense == "Salaire":
                        frappe.db.rollback(save_point="reglement_salaire")
                    # Le statut « Vire » est acquis : l'argent est bien parti. Un echec de
                    # recreation ne doit pas le remettre en cause, mais il doit se voir.
                    detail["erreur_reglement"] = str(e)[:160]
            elif regler_ecritures and o.type_depense == "Salaire":
                detail["erreur_reglement"] = "Écriture anticipée absente de l’ordre de salaire."
            out["detail"].append(detail)
            continue

        out["en_attente"] += 1
        out["detail"].append({"ordre": o.name, "statut": STATUT_ATTENTE, "libelle": o.libelle,
                              "date_prevue": str(o.date_prevue or ""), "raison": raison})
    return out


def alertes(jour=None) -> list:
    """Ordres dont la date prevue est passee sans confirmation bancaire."""
    jour = getdate(jour or frappe.utils.nowdate())
    return [o for o in ordres_en_attente(date_max=jour - timedelta(days=FENETRE_JOURS))]
