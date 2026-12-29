"""Les retenues à la source RÉCURRENTES : le loyer du local et les honoraires du comptable.

POURQUOI UN MODULE À PART
-------------------------
Les retenues d'achat (1 %) se lisent sur une facture ou une dépense de caisse. Ces deux-là non :
elles reviennent à date fixe, sur un virement, et personne ne saisit de pièce. Jusqu'au 29/12/2026
leurs certificats étaient tapés à la main sur le portail TEJ, par lots, des semaines après.

LA RÈGLE (demande utilisateur du 29/12/2026) : LA RETENUE SE CALCULE SUR LE MONTANT RÉEL.
  · loyer      — elle est PRISE EN CHARGE par la société : le propriétaire reçoit tout le virement,
                 la base déclarée est le virement « remonté » (viré ÷ (1 − taux)) et la retenue est
                 la différence. 6 050,000 virés → base 6 722,222, retenue 672,222 (10 %).
                 Le loyer augmente : la base et la retenue augmentent avec lui, sans réglage.
  · honoraires — elle est RETENUE sur le virement : 3 % du HT + TVA de la note (le timbre fiscal
                 n'entre pas dans l'assiette). Note de 239,000 (200 HT + 38 TVA + 1 timbre) →
                 retenue 7,140, net à virer 231,860. La note change : la retenue suit.

⚠️ TOUT ICI EST PUR, sauf `regles()` qui lit les Réglages. Ni base, ni réseau dans les calculs :
la comptabilité (`expenses/`) et la file des certificats (`tej/emis_journal`) lisent les MÊMES
fonctions, pour que l'écriture et le certificat ne puissent pas dire deux retenues différentes.
"""
from __future__ import annotations

import re
import unicodedata

LOYER = "Loyer"
HONORAIRES = "Honoraires"
NATURES = (LOYER, HONORAIRES)

#: Ce que le robot tape dans « Montant HT » quand la retenue est prise en charge. Le portail n'a
#: été vu qu'à travers ses certificats (base 6 722,222 pour 6 050,000 virés) : on ne sait pas s'il
#: remonte lui-même le montant viré. La répétition à blanc compare la retenue qu'il calcule à
#: celle attendue et refuse l'envoi si elles diffèrent — le réglage se corrige alors d'un clic.
SAISIE_VIRE = "Montant viré"
SAISIE_BRUT = "Montant brut"

DEFAUTS = {
    LOYER: {"taux": 10.0, "prise_en_charge": 1, "saisie_tej": SAISIE_BRUT},
    HONORAIRES: {"taux": 3.0, "prise_en_charge": 0, "saisie_tej": SAISIE_BRUT},
}

TOLERANCE = 0.005


def _a(v) -> float:
    return round(float(v or 0), 3)


def loyer(vire, taux=None) -> dict:
    """Le certificat d'un loyer dont la retenue est prise en charge. -> {vire, base, retenue, taux}.

    La base est le virement remonté ; la retenue est ce qui manque pour l'atteindre. On la
    calcule par DIFFÉRENCE et non par `base × taux` : les deux doivent tomber juste avec le
    virement réellement parti, au millime (6 722,222 − 6 050,000 = 672,222)."""
    taux = float(DEFAUTS[LOYER]["taux"] if taux in (None, "") else taux)
    vire = _a(vire)
    if vire <= 0 or not 0 < taux < 100:
        return {"vire": vire, "base": 0.0, "retenue": 0.0, "taux": taux}
    base = _a(vire / (1 - taux / 100))
    return {"vire": vire, "base": base, "retenue": _a(base - vire), "taux": taux}


def honoraire(total, tva, taux_tva=19.0, taux=None) -> dict:
    """La retenue d'une note d'honoraires, depuis ce que l'écriture porte : son total (HT + timbre
    + TVA) et sa TVA. -> {total, ht, tva, timbre, assiette, retenue, net, taux}.

    Le HT se déduit de la TVA (38,000 à 19 % → 200,000) : l'écriture range le timbre AVEC le HT
    sur le compte de charge, alors que l'assiette de la retenue est HT + TVA, sans le timbre.
    Sans TVA lisible, l'assiette est le total : mieux vaut une retenue calculée sur tout qu'aucune.
    """
    taux = float(DEFAUTS[HONORAIRES]["taux"] if taux in (None, "") else taux)
    total, tva = _a(total), _a(tva)
    if tva > 0 and float(taux_tva or 0) > 0:
        ht = _a(tva / (float(taux_tva) / 100))
        assiette = _a(ht + tva)
        if assiette > total + TOLERANCE:          # TVA incohérente avec le total : on ne devine pas
            ht, assiette = _a(total - tva), total
    else:
        ht, assiette = total, total
    retenue = _a(assiette * taux / 100)
    return {"total": total, "ht": ht, "tva": tva, "timbre": _a(total - assiette),
            "assiette": assiette, "retenue": retenue, "net": _a(total - retenue), "taux": taux}


def arrieres(notes) -> list:
    """Les retenues dues et pas encore prélevées, de la plus ancienne à la plus récente.

    `notes` : [{"due": 7.14, "passee": 0.0}, …] dans l'ordre des notes. Une note payée en entier
    laisse sa retenue en arriéré ; un virement qui en reprend plusieurs (passée > due) éteint les
    plus anciens d'abord. Cas réel : notes 09 et 10-2026 payées 239,000 sans retenue, puis
    217,580 le 29/12/2026 — soit 239,000 moins trois fois 7,140."""
    dus = []
    for n in notes or []:
        ecart = _a(_a(n.get("due")) - _a(n.get("passee")))
        if ecart > TOLERANCE:
            dus.append(ecart)
            continue
        surplus = -ecart
        while surplus > TOLERANCE and dus:
            pris = min(dus[0], surplus)
            dus[0], surplus = _a(dus[0] - pris), _a(surplus - pris)
            if dus[0] <= TOLERANCE:
                dus.pop(0)
    return dus


def retenue_du_virement(total_note, retenue_note, vire, arrieres_dus=()) -> dict:
    """Ce virement règle-t-il cette note, et quelle retenue porte-t-il ? Fonction pure.
    -> {accepte, retenue, notes_reprises, non_prelevee, raison}.

    Trois virements sont le règlement d'une note, et aucun autre :
      · le total moins la retenue de la note            (cas normal : 231,860) ;
      · le total moins la retenue ET des arriérés, repris du plus ancien au plus récent
        (217,580 = 239,000 − 7,140 − 2 × 7,140) ;
      · le total entier (239,000) : la retenue n'a pas été prélevée, elle devient un arriéré.
    Tout autre écart n'est pas une retenue : on ne devine pas, le virement reste à identifier.
    """
    total_note, retenue_note, vire = _a(total_note), _a(retenue_note), _a(vire)
    ecart = _a(total_note - vire)
    rien = {"accepte": False, "retenue": 0.0, "notes_reprises": 0, "non_prelevee": 0.0, "raison": ""}
    if abs(ecart) <= TOLERANCE:
        return {**rien, "accepte": True, "non_prelevee": retenue_note,
                "raison": "note payée en entier : retenue de %.3f non prélevée, à reprendre" % retenue_note}
    attendu = retenue_note
    if abs(ecart - attendu) <= TOLERANCE:
        return {**rien, "accepte": True, "retenue": ecart, "raison": "retenue de la note"}
    for i, du in enumerate(arrieres_dus or [], start=1):
        attendu = _a(attendu + _a(du))
        if abs(ecart - attendu) <= TOLERANCE:
            return {**rien, "accepte": True, "retenue": ecart, "notes_reprises": i,
                    "raison": "retenue de la note et de %d note(s) précédente(s)" % i}
    return {**rien, "raison": "écart de %.3f : ni la retenue de la note (%.3f), ni un rattrapage "
                              "des retenues dues" % (ecart, retenue_note)}


def norme(texte) -> str:
    """« Virement TN MM BQ Nizar Belguith » -> « VIREMENTTNMMBQNIZARBELGUITH ». Pour comparer un
    libellé bancaire au texte réglé, sans accents, casse ni espaces."""
    brut = unicodedata.normalize("NFKD", str(texte or ""))
    return re.sub(r"[^A-Z0-9]", "", "".join(c for c in brut if not unicodedata.combining(c)).upper())


def regle_du_virement(operation, regles_actives) -> dict | None:
    """La règle dont le « texte du virement » figure dans ce libellé bancaire, ou None. Pure.
    Un texte vide ne reconnaît rien : une règle sans texte ne doit pas avaler tous les virements."""
    libelle = norme(operation)
    for r in regles_actives or []:
        motif = norme(r.get("motif_virement"))
        if motif and motif in libelle:
            return r
    return None


def identifiant_compact(valeur) -> str:
    """« 0740 9774 » -> « 07409774 ». L'identifiant tel que le portail le reçoit."""
    return re.sub(r"[^A-Z0-9]", "", str(valeur or "").upper())


def regles(actives: bool = True) -> list:
    """Les retenues récurrentes réglées (Réglages Bank Retenue Sync). SEULE fonction impure.
    -> [{nature, actif, motif_virement, beneficiaire_nom, identifiant, type_identifiant, taux,
         prise_en_charge, saisie_tej, tej_type_operation, tej_operation, depuis, arrieres_depuis}]."""
    import frappe

    if not frappe.db.exists("DocType", "BRS Retenue Recurrente"):
        return []
    lignes = frappe.get_all(
        "BRS Retenue Recurrente",
        filters={"parenttype": "Bank Retenue Sync Settings", "parentfield": "retenues_recurrentes"},
        fields=["nature", "actif", "motif_virement", "beneficiaire_nom", "identifiant",
                "type_identifiant", "taux", "prise_en_charge", "saisie_tej",
                "tej_type_operation", "tej_operation", "depuis", "arrieres_depuis"],
        order_by="idx")
    out = []
    for l in lignes:
        if l.nature not in NATURES or (actives and not l.actif):
            continue
        defaut = DEFAUTS[l.nature]
        l["taux"] = float(l.taux or 0) or defaut["taux"]
        l["saisie_tej"] = l.saisie_tej or defaut["saisie_tej"]
        l["type_identifiant"] = (l.type_identifiant or "").strip() or "Matricule fiscal"
        out.append(l)
    return out


def regle(nature) -> dict | None:
    """La règle active de cette nature, ou None."""
    return next((r for r in regles() if r.get("nature") == nature), None)
