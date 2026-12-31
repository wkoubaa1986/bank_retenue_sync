"""Reglement des dettes fournisseur : du compte d'attente vers la banque, au virement emis.

LE CYCLE VOULU PAR L'UTILISATEUR (identique pour les deux flux)
--------------------------------------------------------------
1. A la reception de la piece (email), l'ecriture credite un compte d'ATTENTE : la charge est
   constatee, la dette existe. Facture Aramex -> `Crediteurs - A&S` (tiers ARAMEX) ;
   note d'honoraire -> `Compte de decouvert bancaire - A&S`.
2. Au virement emis du meme montant, cette ecriture est **annulee puis supprimee**, et une
   NOUVELLE est creee creditant la banque, portant la reference bancaire du virement.
   Pour le comptable reconnu au libellé, le virement peut aussi régler le brut ou reprendre
   les retenues des notes déjà payées. La règle active fixe le taux et le début des reprises.

L'etape 1 est donc TRANSITOIRE. C'est ce qui explique que les factures Aramex ET les notes
d'honoraire reelles creditent toutes Zitouna : on n'observe jamais que l'etat final.
Verifie : la note « 05-06-2026 » (463,720) porte la reference FT26210FTJJH, qui est bien un
`VIR TN AUTRE BQ` de 463,720 au 30/07/2026.

DEUX INVARIANTS A NE PAS PERDRE
-------------------------------
1. **La date de comptabilisation ne bouge JAMAIS** : elle reste le dernier jour du mois de la
   facture, pas la date du virement. Verifie sur le reel : facture de juin postee au 30/06,
   virement du 09/07, ecriture toujours au 30/06. C'est l'inverse de la regle des encaissements,
   ou c'est la date bancaire qui prime — ne pas confondre les deux.
2. **La piece jointe suit** : le PDF de la facture est attache a l'ecriture de l'etape 1. La
   supprimer sans recopier ses fichiers perdrait le justificatif.

⚠ LE LIBELLE BANCAIRE NE DIT PAS « ARAMEX »
---------------------------------------------
Le virement emis apparait au releve en **`VIR TN AUTRE BQ`**, sans nom de beneficiaire — comme les
salaires. Le MONTANT est le seul discriminant. On ne se contente donc pas de lui : le rapprochement
exige un montant exact, un debit posterieur a la facture, et il REFUSE de trancher des qu'il y a
plusieurs candidats d'un cote ou de l'autre (cf. `apparier`).

LES DEUX BANQUES (16/12/2026)
-----------------------------
Une dette peut etre payee depuis la BIAT : le passage BIAT (`bank/biat.regler_dettes`) passe ses virements
emis avec `compte_banque` = le compte BIAT, et l'ecriture reglee est recreee au credit de CETTE banque —
jamais Zitouna par defaut. La BIAT suffixe ses references (« FT26349000409028\\TN1 ») : on compare et on
cite la reference sans ce suffixe (`reference_sans_suffixe`), comme les pieces l'ecrivent.
"""
from __future__ import annotations

import re

import frappe
from frappe.utils import flt, getdate

from bank_retenue_sync.expenses import journal
from bank_retenue_sync.tej import recurrentes

BANK_ACCOUNT = "STE430127B - Zitouna - A&S"

# Les deux cycles. Chacun a besoin d'un DISCRIMINANT sur son compte d'attente, car aucun des deux
# comptes ne lui est reserve :
#   - `Crediteurs - A&S` porte tous les fournisseurs -> on filtre sur le TIERS ;
#   - `Compte de decouvert bancaire - A&S` porte aussi les transitaires et les prestations
#     (SUNLINE, Frotec, Elestar...) -> aucun tiers n'y est renseigne, on filtre sur le LIBELLE.
CYCLES = (
    {"cle": "aramex", "libelle": "facture Aramex",
     "compte": "Créditeurs - A&S", "party": "ARAMEX", "marqueur": None},
    {"cle": "honoraire", "libelle": "note d'honoraire",
     "compte": "Compte de découvert bancaire - A&S", "party": None, "marqueur": "honoraire"},
    # Les deux cycles suivants ne sont PAS parcourus par `process_reglements` (`auto`: False) :
    # leur rapprochement est deja fait par un ORDRE DE PAIEMENT (expenses/ordres.py), qui porte
    # le lien vers l'ecriture ET vers le mouvement. Ils ne servent qu'a `regler` — dire quelle
    # ligne du compte d'attente la banque remplace, et sous quel moyen de paiement.
    #   - calendrier : salaires, loyer, echeances anticipees sur le decouvert ;
    #   - traite     : traite bancaire EMISE depuis la caisse (customization_app, 16/09/2026),
    #                  posee sur le decouvert a la saisie, debitee a son ECHEANCE.
    {"cle": "calendrier", "libelle": "écriture anticipée",
     "compte": "Compte de découvert bancaire - A&S", "party": None, "marqueur": None,
     "auto": False},
    {"cle": "traite", "libelle": "traite bancaire émise",
     "compte": "Compte de découvert bancaire - A&S", "party": None, "marqueur": "Traite N°",
     "auto": False, "mode_paiement": "Traite bancaire LC"},
)


def cycle(cle: str) -> dict:
    for c in CYCLES:
        if c["cle"] == cle:
            return c
    raise ValueError("cycle de reglement inconnu : %s" % cle)
# Tolerance nulle ou presque : le montant est le SEUL discriminant, il doit tomber au millime.
TOLERANCE = 0.005
# Un virement anterieur a la facture ne peut pas la regler ; au-dela de 120 jours, ce n'est plus
# le reglement de cette facture-la mais une coincidence de montant.
DELAI_MAX_JOURS = 120


def pieces_en_attente(cyc: dict, company: str = None) -> list:
    """Pieces encore posees sur le compte d'attente de ce cycle (donc non reglees).

    Retourne [{name, posting_date, montant, docstatus, cheque_no, user_remark}].
    """
    company = company or journal._company_of(journal.ARAMEX_CHARGE_ACCOUNT)
    where_tiers = "and jea.party = %(tiers)s" if cyc.get("party") else ""
    rows = frappe.db.sql(
        f"""
        select je.name, je.posting_date, je.docstatus, je.cheque_no, je.user_remark,
               sum(jea.credit_in_account_currency) as montant
        from `tabJournal Entry` je
        join `tabJournal Entry Account` jea on jea.parent = je.name
        where je.company = %(company)s and je.docstatus < 2
          and jea.account = %(compte)s {where_tiers}
          and jea.credit_in_account_currency > 0
        group by je.name
        order by je.posting_date
        """,
        {"company": company, "compte": cyc["compte"], "tiers": cyc.get("party")}, as_dict=True)
    out = []
    marqueur = (cyc.get("marqueur") or "").upper()
    for r in rows:
        # Sans tiers, seul le libelle distingue la piece des autres occupants du compte.
        if marqueur and marqueur not in ("%s %s" % (r.cheque_no or "", r.user_remark or "")).upper():
            continue
        r["montant"] = flt(r["montant"], 3)
        out.append(r)
    return out


def notes_honoraires(debut, fin) -> list:
    """Une ligne par note, dans l'ordre comptable. Le découvert peut être net OU brut.

    Même lecture pour le règlement et la déclaration. Une note en attente, même soumise,
    n'est pas une retenue à rattraper. Conserver les brouillons pour le seul appariement.
    """
    from bank_retenue_sync.bank import biat

    return frappe.db.sql(
        """SELECT je.name, je.posting_date, je.docstatus, je.total_debit AS total,
                  SUM(CASE WHEN a.account = %(tva)s THEN a.debit ELSE 0 END) AS tva,
                  SUM(CASE WHEN a.account = %(rs)s THEN a.credit ELSE 0 END) AS passee,
                  SUM(CASE WHEN a.account = %(attente)s THEN a.credit ELSE 0 END) AS attente,
                  SUM(CASE WHEN a.account IN %(banques)s THEN a.credit ELSE 0 END) AS banque
           FROM `tabJournal Entry` je JOIN `tabJournal Entry Account` a ON a.parent = je.name
           WHERE je.company = %(company)s AND je.docstatus < 2 AND je.posting_date BETWEEN %(debut)s AND %(fin)s
             AND (LOWER(je.cheque_no) LIKE %(motif)s OR LOWER(je.user_remark) LIKE %(motif)s)
           GROUP BY je.name, je.posting_date, je.docstatus, je.total_debit
           HAVING SUM(CASE WHEN a.account = %(charge)s THEN a.debit ELSE 0 END) > 0
           ORDER BY je.posting_date, je.name""",
        {"debut": debut, "fin": fin, "company": journal._company_of(journal.HONORAIRE_CHARGE_ACCOUNT),
         "charge": journal.HONORAIRE_CHARGE_ACCOUNT,
         "motif": "%honoraire%", "tva": journal.HONORAIRE_TVA_ACCOUNT, "rs": journal.HONORAIRE_RS_ACCOUNT,
         "attente": journal.HONORAIRE_CREDIT_ACCOUNT, "banques": (BANK_ACCOUNT, biat.compte())}, as_dict=True)


def _arrieres_honoraires(notes, regle, date_note, premiere):
    """Rejouer les retenues dans l'ordre comptable, y compris le premier règlement simulé."""
    if not regle.get("arrieres_depuis"):
        return []
    depuis = getdate(regle["arrieres_depuis"])
    precedentes = []
    for n in notes:
        jour = getdate(n["posting_date"])
        if not depuis <= jour <= date_note:
            continue
        if premiere and n["name"] == premiere["facture"]["name"]:
            # Même si les deux notes sont du même jour, les arriérés repris sont soldés.
            passee = premiere["decision"]["retenue"]
        elif jour < date_note and n["docstatus"] == 1 and not n["attente"] and n["banque"] > 0:
            passee = n["passee"]
        else:
            continue
        due = recurrentes.honoraire(n["total"], n["tva"], taux=regle.get("taux"))["retenue"]
        precedentes.append({"due": due, "passee": passee})
    return recurrentes.arrieres(precedentes)


def _decision_honoraire(facture, mouvement, regle, notes, *, au_millime=False, premiere=None):
    """Sur la note courante et les seules notes antérieures déjà payées. Pur."""
    if not reference_sans_suffixe(mouvement.get("reference")):
        return {"accepte": False, "raison": "Référence manquante, impossible de tracer le règlement."}
    note = next((n for n in notes if n["name"] == facture["name"]), None)
    if (not note or flt(note["attente"], 3) != facture["montant"]
            or flt(note["total"], 3) != round(facture["montant"] + flt(note["passee"], 3), 3)):
        return {"accepte": False, "raison": "Total ou contrepartie de la note à vérifier."}
    taux = regle.get("taux")
    calcul = recurrentes.honoraire(note["total"], note["tva"], taux=taux)
    if not 0 < calcul["taux"] < 100:
        return {"accepte": False, "raison": "Taux de retenue des honoraires à vérifier."}
    vire = flt(mouvement["debit"], 3)
    dus = _arrieres_honoraires(notes, regle, getdate(note["posting_date"]), premiere)
    decision = recurrentes.retenue_du_virement(calcul["total"], calcul["retenue"], vire, dus)
    if decision["accepte"] and not 0 < vire <= calcul["total"]:
        return {"accepte": False, "raison": "Virement hors du montant de la note."}
    if au_millime and decision["accepte"]:
        # La tolérance du socle ne suffit pas pour départager des notes concurrentes.
        repris = sum(dus[:decision["notes_reprises"]])
        attendu = calcul["total"] if decision["non_prelevee"] else calcul["net"] - repris
        if round(attendu, 3) != vire:
            return {"accepte": False, "raison": "Virement différent du montant attendu au millime."}
    return dict(decision, total=calcul["total"], tva=calcul["tva"], vire=vire, attente=facture["montant"])


def reference_sans_suffixe(reference) -> str:
    """« FT26349000409028\\TN1 » (BIAT) -> « FT26349000409028 » ; une reference Zitouna est rendue telle quelle
    (casse comprise). Pur."""
    texte = str(reference or "").strip()
    return re.split(r"[\\/\s]", texte, maxsplit=1)[0] if texte else ""


def virements_emis(movements: list) -> list:
    """Debits bancaires susceptibles d'etre un virement emis. Une COMMISSION de
    virement (« COM VIR … », « Com TVA Virement REF … ») n'en est jamais un : elle porte « VIR » elle aussi."""
    out = []
    for m in movements or []:
        if not flt(m.get("debit"), 3):
            continue
        op = (m.get("operation") or "").upper()
        if "VIR" not in op or op.lstrip().startswith("COM"):
            continue
        out.append(m)
    return out


def _dans_delai(piece, mouvement):
    return 0 <= (getdate(mouvement["date"]) - getdate(piece["posting_date"])).days <= DELAI_MAX_JOURS


def _apparier_deux_notes(pieces, candidats, notes):
    """Deux notes du comptable, deux virements nommés. Une seule explication complète, sinon aucune."""
    if len(candidats) != 2:
        return []
    (a, regle), (b, autre) = candidats
    if not regle or regle != autre:
        return []
    refs = {reference_sans_suffixe(m.get("reference")).upper() for m in (a, b)}
    if "" in refs or len(refs) != 2:
        return []
    # Deux débits de même montant admissibles sur les deux notes sont interchangeables.
    if flt(a["debit"], 3) == flt(b["debit"], 3) and all(_dans_delai(f, m) for f in pieces for m in (a, b)):
        return []
    f, g = pieces
    solutions = []
    for attribution in (((f, a), (g, b)), ((f, b), (g, a))):
        # À date de note égale, le premier débit est le premier règlement.
        (premiere, v1), (seconde, v2) = sorted(
            attribution, key=lambda p: (getdate(p[0]["posting_date"]), getdate(p[1]["date"]), p[0]["name"]))
        if not _dans_delai(premiere, v1) or not _dans_delai(seconde, v2):
            continue
        if getdate(v1["date"]) > getdate(v2["date"]):
            continue
        d1 = _decision_honoraire(premiere, v1, regle, notes, au_millime=True)
        if not d1["accepte"]:
            continue
        paire = {"facture": premiere, "mouvement": v1, "decision": d1}
        d2 = _decision_honoraire(seconde, v2, regle, notes, au_millime=True, premiere=paire)
        if d2["accepte"]:
            solutions.append([paire, {"facture": seconde, "mouvement": v2, "decision": d2}])
    return solutions[0] if len(solutions) == 1 else []


def apparier(factures: list, mouvements: list, consommes: set = None,
             cle: str = "aramex", regles=(), notes=()) -> tuple:
    """(paires, diagnostics). Une paire = {facture, mouvement, decision?}.

    Le libellé du comptable désigne une note, même en cas de rattrapage. Sinon seul
    le montant fait foi. Seules deux notes et deux virements du même comptable
    peuvent être départagés ensemble. Toute autre concurrence reste ambiguë.
    """
    consommes = {str(r).strip().upper() for r in (consommes or set())}
    # Des frais juridiques portent aussi « honoraire » au découvert. Le virement
    # nommé du comptable est réservé aux notes portant sa charge, même pour les rivales.
    noms_notes = {n["name"] for n in notes}

    def correspond(piece, mouvement, comptable):
        if comptable:
            return piece["name"] in noms_notes
        return abs(flt(mouvement["debit"], 3) - piece["montant"]) <= TOLERANCE

    candidats = []
    for m in virements_emis(mouvements):
        if reference_sans_suffixe(m.get("reference")).upper() in consommes:
            continue
        regle = recurrentes.regle_du_virement(m.get("operation"), regles) if regles else None
        comptable = regle if regle and regle["nature"] == recurrentes.HONORAIRES else None
        if not comptable or cle == "honoraire":
            candidats.append((m, comptable))
    paires, diag = [], []
    ouvertes = [f for f in factures if f["name"] in noms_notes]
    if cle == "honoraire" and len(ouvertes) == 2:
        # Inclure aussi les concurrents anonymes au montant exact, qui interdisent de trancher.
        eligibles = [(m, r) for m, r in candidats
                     if any(correspond(f, m, r) and _dans_delai(f, m) for f in ouvertes)]
        paires = _apparier_deux_notes(ouvertes, eligibles, notes)
    reglees = {p["facture"]["name"] for p in paires}

    for f in factures:
        if f["name"] in reglees:
            continue
        possibles = [
            (m, comptable) for m, comptable in candidats
            if correspond(f, m, comptable) and _dans_delai(f, m)
        ]
        if not possibles:
            diag.append({"flux": "reglement_%s" % cle, "je": f["name"], "montant": f["montant"],
                         "status": "en attente",
                         "raison": "aucun virement emis de ce montant apres le %s"
                                   % f["posting_date"]})
            continue
        if len(possibles) > 1:
            type_vir = "possibles" if any(r for _, r in possibles) else "du meme montant"
            refs = ", ".join(m.get("reference") or "?" for m, _ in possibles[:4])
            diag.append({"flux": "reglement_%s" % cle, "je": f["name"], "montant": f["montant"],
                         "status": "ambigu",
                         "raison": f"{len(possibles)} virements {type_vir} : {refs} — non tranche"})
            continue
        m, comptable = possibles[0]
        # Le virement ne doit pas non plus etre revendique par une autre facture.
        rivales = [g for g in factures
                   if g["name"] != f["name"] and correspond(g, m, comptable)]
        if rivales:
            diag.append({"flux": "reglement_%s" % cle, "je": f["name"], "montant": f["montant"],
                         "status": "ambigu",
                         "raison": "le virement %s solderait aussi %s — non tranche"
                                   % (m.get("reference"), ", ".join(g["name"] for g in rivales))})
            continue
        paire = {"facture": f, "mouvement": m}
        if comptable:
            decision = _decision_honoraire(f, m, comptable, notes)
            if not decision["accepte"]:
                diag.append({"flux": "reglement_honoraire", "je": f["name"], "montant": f["montant"],
                             "status": "en attente", "raison": decision["raison"]})
                continue
            paire["decision"] = decision
        paires.append(paire)
    return paires, diag


def references_deja_utilisees() -> set:
    """References bancaires deja consommees par un reglement anterieur : celles citees
    « Réf de paiement : FT... » dans le libelle d'une ecriture non annulee (la forme que
    `_remarque_reglee` produit, et celle des saisies manuelles historiques).

    Sans ce garde-fou, un virement ayant deja regle une piece pourrait en regler une seconde du
    meme montant a un passage ulterieur — cas realiste : les notes d'honoraire se repetent d'un
    mois a l'autre, et une piece deja reglee QUITTE le vivier, donc le controle des rivales
    d'`apparier` ne voit plus la premiere."""
    refs = set()
    rows = frappe.db.sql(
        """select user_remark from `tabJournal Entry`
           where docstatus < 2 and user_remark like %s""", ("%Réf de paiement%",))
    for (remark,) in rows:
        for m in re.finditer(r"R[ée]f de paiement\s*:?\s*([A-Za-z0-9]+)", remark or ""):
            refs.add(m.group(1).strip().upper())
    return refs


def _fichiers_de(nom_je: str) -> list:
    """[(nom, contenu)] des pieces jointes d'une ecriture, lues AVANT sa suppression."""
    out = []
    for f in frappe.get_all("File", filters={"attached_to_doctype": "Journal Entry",
                                             "attached_to_name": nom_je},
                            fields=["name", "file_name"], limit_page_length=0):
        try:
            doc = frappe.get_doc("File", f.name)
            out.append((doc.file_name or f.file_name, doc.get_content()))
        except Exception:
            continue          # un justificatif illisible ne doit pas bloquer le reglement
    return out


def _remarque_reglee(ancienne: str, reference: str) -> str:
    """Libelle de l'ecriture reglee, au format des saisies manuelles.

    Reel : « Fac ARAMEX au 30-06-2026 | Réf de paiement :FT26189PFRLK ». On ne reecrit pas la
    partie facture, on lui ajoute la reference — et on evite de l'ajouter deux fois.
    """
    ancienne = (ancienne or "").strip()
    if reference and reference.upper() in ancienne.upper():
        return ancienne
    return ("%s | Réf de paiement : %s" % (ancienne, reference)).strip(" |")


def lignes_de_reglement(lignes_anciennes, montant: float, cyc: dict, compte_banque: str = None,
                        decision: dict = None) -> list:
    """Les lignes de l'ecriture RECREEE sur la banque, a partir de celles de l'anticipee.

    Le compte d'attente devient la banque. Une décision de retenue sur honoraires
    remplace aussi le crédit de retenue par la différence entre le total et le viré.
    Sinon conserver la charge, la TVA ET LES AUTRES CREDITS.

    ⚠️ NE PAS SE CONTENTER DES DEBITS. Une note d'honoraire porte une RETENUE A LA SOURCE, qui
    est un CREDIT : la laisser tomber desequilibre l'ecriture recreee du montant exact de la
    retenue, et le reglement echoue au lieu de basculer l'attente vers la banque. Constate le
    31/08/2026 sur la note 07-2026 — Dr=239,000 != Cr=231,860, soit les 7,140 de retenue perdus :
    le virement du comptable est reste orphelin au releve pendant que la charge dormait sur le
    compte d'attente. Les notes precedentes n'en portaient pas, le defaut ne s'etait jamais vu.

    La retenue reste une DETTE jusqu'a sa declaration : elle n'a a etre ni passee au debit, ni
    fondue dans le montant vire.
    """
    def _est_la_dette(a):
        """La ligne que la banque remplace : celle que `pieces_en_attente` a totalisee.

        Le tiers fait partie du critere quand le cycle en a un — `Crediteurs` porte TOUS les
        fournisseurs, et ce virement-la ne solde que la dette ARAMEX.
        """
        if _valeur(a, "account") != cyc["compte"]:
            return False
        return not cyc.get("party") or _valeur(a, "party") == cyc["party"]

    montant = flt(montant, 3)
    out = [{"account": compte_banque or BANK_ACCOUNT, "credit": montant}]
    attente = 0.0
    for a in lignes_anciennes or []:
        debit = flt(_valeur(a, "debit_in_account_currency"), 3)
        credit = flt(_valeur(a, "credit_in_account_currency"), 3)
        if debit > 0:
            out.append({"account": _valeur(a, "account"), "debit": debit,
                        "cost_center": _valeur(a, "cost_center")})
        elif _est_la_dette(a):
            attente += credit
        elif decision and _valeur(a, "account") == journal.HONORAIRE_RS_ACCOUNT:
            continue
        elif credit > 0:
            out.append({"account": _valeur(a, "account"), "credit": credit,
                        "cost_center": _valeur(a, "cost_center"),
                        "party_type": _valeur(a, "party_type") or None,
                        "party": _valeur(a, "party") or None})
    if decision:
        # Revérifier la pièce relue avant toute annulation. Aucun autre crédit ne peut
        # être absorbé dans la retenue. Au millime près, la banque fait foi.
        total = round(sum(l.get("debit", 0) for l in out), 3)
        tva = round(sum(l.get("debit", 0) for l in out if l["account"] == journal.HONORAIRE_TVA_ACCOUNT), 3)
        if (cyc["cle"] != "honoraire" or not decision["accepte"]
                or round(attente, 3) != decision["attente"] or montant != decision["vire"]
                or total != decision["total"] or tva != decision["tva"]
                or not 0 < montant <= total or any(l.get("credit") for l in out[1:])):
            raise ValueError("La note ou le virement a changé, vérifiez le règlement.")
        if total > montant:
            out.append({"account": journal.HONORAIRE_RS_ACCOUNT, "credit": round(total - montant, 3)})
    return out


def _valeur(ligne, champ):
    """Lit un champ, que la ligne soit un document Frappe ou un simple dict (tests)."""
    if isinstance(ligne, dict):
        return ligne.get(champ)
    return getattr(ligne, champ, None)


def liee_aux_achats(ecriture) -> bool:
    """Annuler cette écriture rouvrirait les factures qu'elle règle."""
    return any(_valeur(a, "reference_type") == "Purchase Invoice" for a in ecriture.accounts)


def compte_debit_traite(ordre, mouvement):
    """Vérifie le registre, son éventuel compte explicite et le compte attendu."""
    from bank_retenue_sync.bank import registry
    from bank_retenue_sync.facturation.reglement import compte_de_la_banque

    banque = mouvement.get("banque") or registry.BANQUE_DEFAUT
    if banque not in registry.BANQUES:
        return None
    compte = compte_de_la_banque(banque)
    if ((ordre.get("compte_banque") or BANK_ACCOUNT) == compte
            and (mouvement.get("compte_banque") or compte) == compte):
        return compte


def _verifier_traite(ordre, mouvement, source):
    traite = cycle("traite")
    montant = flt(ordre.montant, 3)
    banque = compte_debit_traite(ordre, mouvement)
    credits = [(a.account, flt(a.credit_in_account_currency, 3)) for a in source.accounts
               if flt(a.credit_in_account_currency, 3)]
    if (not banque or source.docstatus != 1 or montant <= 0 or flt(mouvement["debit"], 3) != montant
            or (traite["compte"], montant) not in credits):
        raise ValueError("Le débit, l’ordre et la traite ne concordent pas.")
    return banque, len(credits)


def transferer_traite_fournisseur(ordre, mouvement, source=None):
    """Conserve le règlement des factures et ses références."""
    source = source or frappe.get_doc("Journal Entry", ordre.journal_entry, for_update=True)
    banque, nb_credits = _verifier_traite(ordre, mouvement, source)
    if not liee_aux_achats(source) or nb_credits != 1:
        raise ValueError("Vérifiez les crédits du règlement fournisseur.")
    return _transferer_traite(ordre, mouvement, source, banque, source.cheque_no)


def regler_traite(ordre, mouvement):
    """L'ordre est verrouillé. Une dépense simple conserve son cycle historique."""
    source = frappe.get_doc("Journal Entry", ordre.journal_entry, for_update=True)
    if liee_aux_achats(source):
        return transferer_traite_fournisseur(ordre, mouvement, source).name
    banque, nb_credits = _verifier_traite(ordre, mouvement, source)
    if nb_credits == 1:
        montant = flt(ordre.montant, 3)
        return regler({"name": source.name, "montant": montant}, dict(mouvement, compte_banque=banque),
                      insert=True, cle="traite")["je"]

    # Recréer toute la dépense au premier débit supprimerait les autres crédits
    # du découvert et casserait les liens de leurs ordres vers la même écriture.
    journal_source, _, numero = (ordre.periode or "").partition("|")
    if journal_source != source.name or not numero.isdigit():
        raise ValueError("Numéro de traite absent de l’ordre fractionné.")
    return _transferer_traite(ordre, mouvement, source, banque, numero).name


def _transferer_traite(ordre, mouvement, source, banque, numero):
    """Ne toucher ni aux factures ni aux autres parts du règlement."""
    traite = cycle("traite")
    montant = flt(ordre.montant, 3)
    date = getdate(mouvement["date"])
    reference = reference_sans_suffixe(mouvement.get("reference"))
    remarque = f"Débit de la traite n° {numero} — ordre {ordre.name} — règlement {source.name}"
    transfert = journal.build_journal_entry(
        source.company, date, [{"account": traite["compte"], "debit": montant},
                               {"account": banque, "credit": montant}],
        remark=_remarque_reglee(remarque, reference) if reference else remarque,
        cheque_no=numero, cheque_date=date, mode_of_payment=traite["mode_paiement"])
    # ERPNext interdit une référence de journal au débit d'un compte d'actif.
    # Le libellé et la période de l'ordre gardent dans tous les cas la référence initiale.
    if frappe.get_cached_value("Account", traite["compte"], "root_type") != "Asset":
        transfert.accounts[0].reference_type = "Journal Entry"
        transfert.accounts[0].reference_name = source.name
    transfert.insert(ignore_permissions=True)
    if journal._auto_submit_enabled():
        transfert.submit()
    return transfert


def regler(facture: dict, mouvement: dict, insert: bool = True,
           cle: str = "aramex", decision: dict = None) -> dict:
    """Remplace l'ecriture sur Crediteurs par son equivalent sur la banque.

    La date de comptabilisation de l'ancienne est REPRISE telle quelle : c'est l'invariant.
    """
    ancienne = frappe.get_doc("Journal Entry", facture["name"], for_update=bool(decision and insert))
    if liee_aux_achats(ancienne):
        raise ValueError("Une écriture liée à une facture d’achat ne peut pas être remplacée.")
    reference = reference_sans_suffixe(mouvement.get("reference"))
    company = ancienne.company
    montant = flt(mouvement["debit"], 3) if decision else facture["montant"]
    if decision and (ancienne.docstatus == 2 or getdate(ancienne.posting_date) != getdate(facture["posting_date"])):
        raise ValueError("La note a changé, vérifiez le règlement.")

    lignes = lignes_de_reglement(ancienne.accounts, montant, cycle(cle),
                                 compte_banque=mouvement.get("compte_banque"), decision=decision)

    nouvelle = journal.build_journal_entry(
        company, ancienne.posting_date, lignes,
        remark=_remarque_reglee(ancienne.user_remark, reference),
        cheque_no=ancienne.cheque_no,
        cheque_date=getdate(mouvement["date"]),
        mode_of_payment=cycle(cle).get("mode_paiement") or "Virement")

    if not insert:
        return {"flux": "reglement_%s" % cle, "status": "a regler", "je_ancienne": ancienne.name,
                "je": "(dry-run)", "montant": montant, "reference": reference,
                "date": str(ancienne.posting_date)}

    pieces = _fichiers_de(ancienne.name)
    if ancienne.docstatus == 1:
        ancienne.flags.ignore_links = True
        ancienne.cancel()
    frappe.delete_doc("Journal Entry", ancienne.name, force=True, ignore_permissions=True)

    nouvelle.insert(ignore_permissions=True)
    # L'ecriture de REGLEMENT constate un debit deja au releve : c'est le moment ou l'operation
    # devient certaine. La laisser en brouillon alors que l'anticipee etait soumise sortirait le
    # montant du grand livre au moment meme ou la banque le confirme.
    if journal._auto_submit_enabled():
        nouvelle.submit()
    if pieces:
        journal._attach(nouvelle, pieces)
    return {"flux": "reglement_%s" % cle, "status": "regle", "je_ancienne": facture["name"],
            "je": nouvelle.name, "montant": montant, "reference": reference,
            "date": str(nouvelle.posting_date)}


def process_reglements(movements: list, insert: bool = True, consommes: set = None,
                       only=None) -> list:
    """Point d'entree : pour chaque cycle, apparie puis regle.

    `consommes=None` (le defaut) charge les references deja utilisees par un reglement
    anterieur — passer un set explicite (tests) court-circuite la lecture en base."""
    out = []
    if consommes is None:
        from bank_retenue_sync.expenses import ordres

        consommes = references_deja_utilisees()
        # Si la confirmation ou le remplacement de l'écriture a échoué, aucune
        # référence ne protège encore le débit d'une dette de même montant.
        salaires = ordres.salaires_en_attente()
        movements = [m for m in ordres.sans_salaires_vires(movements)
                     if not ordres.ordre_en_attente_pour(m, salaires)]
    regles = recurrentes.regles()
    for cyc in CYCLES:
        if not cyc.get("auto", True):
            continue          # rapproche par un ordre de paiement, jamais par le seul montant
        if only and cyc["cle"] not in ({only} if isinstance(only, str) else set(only)):
            continue
        pieces = pieces_en_attente(cyc)
        if not pieces:
            out.append({"flux": "reglement_%s" % cyc["cle"], "status": "rien a faire",
                        "raison": "aucune %s ouverte sur %s" % (cyc["libelle"], cyc["compte"])})
            continue
        notes = []
        if cyc["cle"] == "honoraire" and any(r["nature"] == recurrentes.HONORAIRES for r in regles):
            dates = [getdate(p["posting_date"]) for p in pieces]
            debuts = [getdate(r["arrieres_depuis"]) for r in regles
                      if r["nature"] == recurrentes.HONORAIRES and r.get("arrieres_depuis")]
            notes = notes_honoraires(min(dates + debuts), max(dates))
        paires, diag = apparier(pieces, movements, consommes=consommes, cle=cyc["cle"],
                                regles=regles, notes=notes)
        out += diag
        # Le second règlement dépend du premier. Une panne sur l'une des deux
        # pièces doit restituer les deux écritures et leurs justificatifs.
        honoraires = [p for p in paires if "decision" in p]
        lots = [[p] for p in paires if "decision" not in p]
        if honoraires:
            lots.append(honoraires)
        for lot in lots:
            proteger = insert and "decision" in lot[0]
            if proteger:
                frappe.db.savepoint("reglement_honoraire")
            try:
                resultats = [regler(**p, insert=insert, cle=cyc["cle"]) for p in lot]
                out.extend(resultats)
            except Exception as e:
                if proteger:
                    frappe.db.rollback(save_point="reglement_honoraire")
                for p in lot:
                    out.append({"flux": "reglement_%s" % cyc["cle"], "je": p["facture"]["name"],
                                "status": "error", "error": str(e)[:160]})
    return out
