"""L'echeancier du partenaire : trois versements, et ce qu'un ajustement en absorbe.

Fonctions pures — ni frappe, ni base, ni reseau. C'est ici que vivent les regles d'arrondi et
d'absorption, et c'est pour cela qu'elles sont isolees : ce sont elles qui, fausses, produisent
un solde consolide faux pendant des mois sans que rien ne le signale.
"""
from __future__ import annotations

import calendar

PRECISION = 3


#: La nature d'une ligne du consolide. Les ACHATS d'Economiq (ses commandes chez Aqua World,
#: etalees en trois versements) et la DETTE BILAN (un ajustement negatif : le bilan du mois laisse
#: le partenaire debiteur) ne se melangent jamais — l'utilisateur veut les voir separement
#: (08/12/2026).
COMMANDES = "commandes"
DETTE_BILAN = "dette_bilan"
_RANG = {COMMANDES: 0, DETTE_BILAN: 1}


class BaseDetteInvalide(ValueError):
    """Un règlement retiré de la base enregistrée a été annulé ou diminué."""


def _ordre(ligne) -> tuple:
    """L'ordre du consolide : la date, puis les achats avant la dette bilan du meme jour."""
    return (ligne.get("date") or "", _RANG.get(ligne.get("nature") or COMMANDES, 0))


def _arr(v) -> float:
    return round(float(v or 0), PRECISION)


def _dernier_jour(annee: int, mois: int) -> str:
    return "%04d-%02d-%02d" % (annee, mois, calendar.monthrange(annee, mois)[1])


def _suivant(annee: int, mois: int) -> tuple[int, int]:
    return (annee + 1, 1) if mois == 12 else (annee, mois + 1)


def brut(total: float, annee: int, mois: int) -> list:
    """Decoupe `total` en trois versements, aux fins des mois M, M+1 et M+2.

    ⚠️ LES CENTIMES VONT SUR LE DERNIER VERSEMENT, jamais repartis. Trois tiers arrondis
    independamment ne resomment pas au total ; l'ecart est minuscule et il se cumule mois apres
    mois dans le consolide, ou il devient une dette fantome que personne ne sait expliquer.
    """
    part = _arr(_arr(total) / 3)
    reste = _arr(_arr(total) - 2 * part)

    a1, m1 = annee, mois
    a2, m2 = _suivant(a1, m1)
    a3, m3 = _suivant(a2, m2)
    return [
        {"date": _dernier_jour(a1, m1), "montant": part, "note": "M (fin du mois)"},
        {"date": _dernier_jour(a2, m2), "montant": part, "note": "M+1"},
        {"date": _dernier_jour(a3, m3), "montant": reste, "note": "M+2"},
    ]


def ajuster(echeancier: list, ajustement: float) -> tuple[list, float]:
    """Deduit `ajustement` de l'echeancier, en commencant par la premiere echeance.

    Rend (echeancier ajuste, report). Le report est ce que l'ajustement n'a pas pu absorber
    faute d'echeances : il descend au consolide au lieu de disparaitre.

    ⚠️ UNE ECHEANCE NULLE N'ABSORBE RIEN. Un mois sans commande du partenaire a trois echeances
    a 0 : les dire « absorbées » faisait croire que l'ajustement y avait ete impute, alors qu'il
    descend en entier au consolide — octobre 2026 : trois lignes « absorbée » a 0,000 et
    425,070 de report (signale par l'utilisateur le 04/11/2026).
    """
    reste = _arr(ajustement)
    ajuste = []
    for e in echeancier or []:
        montant = _arr(e.get("montant"))
        if montant <= 0:
            ajuste.append({**e, "montant": 0.0, "deduit": 0.0,
                           "note": "%s — néant" % e.get("note", "")})
            continue
        if reste <= 0:
            ajuste.append({**e, "montant": montant, "deduit": 0.0})
        elif reste >= montant:
            reste = _arr(reste - montant)
            ajuste.append({**e, "montant": 0.0, "deduit": montant,
                           "note": "%s — absorbée" % e.get("note", "")})
        else:
            ajuste.append({**e, "montant": _arr(montant - reste), "deduit": reste,
                           "note": "%s — partiellement absorbée" % e.get("note", "")})
            reste = 0.0
    return ajuste, _arr(reste) if reste > 0 else 0.0


def solde_net(benefice_aqua: float, benefice_partenaire: float) -> float:
    """Ce que le bilan d'activite laisse en faveur d'Aqua : son benefice moins celui du partenaire."""
    return _arr(_arr(benefice_aqua) - _arr(benefice_partenaire))


def ajustement(benefice_aqua: float, benefice_partenaire: float, charges: float = 0.0) -> float:
    """Ce qui vient EN DEDUCTION de l'echeancier : solde net du bilan + charges libres.

    ⚠️ L'ECHEANCIER NE SE CALCULE PAS SUR CE MONTANT, IL S'EN TROUVE REDUIT. Le partenaire doit
    ses COMMANDES du mois, etalees en trois versements ; le bilan d'activite et les charges
    portees par Aqua viennent s'imputer dessus. Une premiere version faisait l'inverse — elle
    etalait le solde du bilan et ignorait les commandes — et sortait un echeancier sans rapport
    avec celui que le partenaire recoit : 692 DT au lieu de 9 183 DT sur juin.
    """
    return _arr(solde_net(benefice_aqua, benefice_partenaire) + _arr(charges))


def dette_bilan(ajustement: float, mois: str) -> dict | None:
    """La dette bilan d'un mois : son ajustement quand il est NEGATIF. Fonction pure.

    -> {mois, date, montant, libelle}, ou None si l'ajustement n'est pas negatif.

    ⚠️ UN AJUSTEMENT NEGATIF NE DISPARAIT PAS. Positif, il est du par Aqua World et reduit
    l'echeancier des commandes. Negatif, c'est l'inverse : le bilan laisse le partenaire debiteur,
    et `ajuster`, qui n'absorbe que du positif, le laissait tomber — novembre 2026 perdait ainsi
    10,420 TND dus par Economiq. La dette AUGMENTE.

    ⚠️ ET ELLE NE SE FOND PAS DANS LES ACHATS. Elle forme sa propre ligne au consolide, sa propre
    echeance a payer, et le rapport la montre a part des commandes d'Economiq.

    ⚠️ ECHEANCE : FIN DU MOIS SUIVANT. Le bilan d'un mois ne se connait qu'une fois le mois clos ;
    l'exiger a la fin du mois meme la rendrait en retard des sa naissance.
    """
    montant = _arr(-_arr(ajustement))
    if montant <= 0.001 or not mois:
        return None
    annee, numero = _suivant(int(mois[:4]), int(mois[5:7]))
    return {"mois": mois, "date": _dernier_jour(annee, numero), "montant": montant,
            "libelle": "Dette bilan %s-%s" % (mois[5:7], mois[:4])}


def consolider(historique: list) -> list:
    """Le solde consolide inter-mois. Fonction pure.

    `historique` : [{mois, ajustement, report, echeances: [{date, montant, deduit, note,
    statut, paye, reste}]}] — trie ou non, on trie ici.

    ⚠️ UNE ECHEANCE ABSORBEE N'EXISTE PAS AU CONSOLIDE. L'ajustement du mois l'a deja effacee ;
    la reporter reviendrait a reclamer deux fois la meme somme.

    ⚠️ UNE LIGNE PAR DATE ET PAR NATURE. Les echeances des commandes de plusieurs mois tombant le
    meme jour se cumulent ; la dette bilan d'un mois (`dette_bilan`), elle, garde sa propre ligne
    meme si elle tombe le jour d'une echeance d'achats.

    ⚠️ LE REPORT NE S'IMPUTE PAS ICI, MAIS DANS `reporter`, APRES LES REGLEMENTS. Le deduire
    ici, avant les reglements, l'inscrivait sur l'echeance la plus ancienne meme payee : le
    report d'octobre 2026 (425,070 dus par Aqua World) aurait « réduit » l'echeance du 31/07,
    reglee depuis aout, et le rapport suivant aurait reecrit au partenaire un montant qu'il a deja
    paye. Le reste du par echeance etait le meme ; c'est ce qu'on affiche qui mentait.
    """
    from collections import defaultdict

    totaux = defaultdict(float)
    details = defaultdict(list)
    payes = defaultdict(float)
    restes = defaultdict(float)
    statuts = defaultdict(set)
    libelles = defaultdict(list)

    for mois in sorted(historique or [], key=lambda m: m.get("mois") or ""):
        cle = mois.get("mois") or ""
        ajustement = _arr(mois.get("ajustement"))
        mention = "  [ajust. %s = %.3f]" % (cle, ajustement) if ajustement else ""

        for e in mois.get("echeances") or []:
            if (e.get("statut") or "non_payé") == "absorbé":
                continue
            montant = _arr(e.get("montant"))
            if montant <= 0:
                continue
            k = (e.get("date"), COMMANDES)
            deduit = _arr(e.get("deduit"))
            totaux[k] = _arr(totaux[k] + montant)
            if deduit:
                details[k].append("%s %s : %.3f − %.3f%s = +%.3f"
                                  % (cle, e.get("note") or "", montant + deduit, deduit,
                                     mention, montant))
            else:
                details[k].append("%s %s : +%.3f" % (cle, e.get("note") or "", montant))
            payes[k] = _arr(payes[k] + _arr(e.get("paye")))
            restes[k] = _arr(restes[k] + _arr(e.get("reste") if e.get("reste") is not None
                                              else montant))
            statuts[k].add(e.get("statut") or "non_payé")

        dette = dette_bilan(ajustement, cle)
        if dette:
            k = (dette["date"], DETTE_BILAN)
            totaux[k] = _arr(totaux[k] + dette["montant"])
            details[k].append("%s Dette bilan (ajustement −%.3f) : +%.3f"
                              % (cle, dette["montant"], dette["montant"]))
            restes[k] = _arr(restes[k] + dette["montant"])
            statuts[k].add("non_payé")
            libelles[k].append(dette["libelle"])

    out = []
    for k in sorted(totaux, key=lambda k: _ordre({"date": k[0], "nature": k[1]})):
        if totaux[k] <= 0.001:
            continue
        date, nature = k
        paye, reste = _arr(payes[k]), _arr(restes[k])
        ligne = {"date": date, "nature": nature, "montant": totaux[k],
                 "paye": paye or None, "reste": reste or None,
                 "statut": _statut(statuts[k], paye, reste),
                 "detail": "  |  ".join(details[k])}
        if nature == DETTE_BILAN:
            ligne["libelle"] = " + ".join(libelles[k])
        out.append(ligne)
    return out


def reporter(lignes: list, historique: list) -> tuple[list, float]:
    """Impute le report de chaque mois sur les echeances ENCORE OUVERTES. Fonction pure.

    Rend (lignes, report non impute). `lignes` sort d'`imputer` : les reglements y sont deja.

    ⚠️ LA PLUS ANCIENNE ECHEANCE OUVERTE, PAS LA PLUS ANCIENNE TOUT COURT. Le report est ce que
    l'ajustement d'un mois n'a pas pu absorber faute d'echeances — un mois sans commande, comme
    octobre 2026. C'est la dette la plus vieille qui s'eteint la premiere ; une echeance deja
    payee n'en est plus une. Il reduit le DU de l'echeance qu'il touche, comme l'absorption
    reduit celui de l'echeancier du mois, et le detail le dit.

    ⚠️ CE QUI DEPASSE TOUTES LES ECHEANCES OUVERTES N'EST PAS PERDU. Il revient a l'appelant,
    qui l'ajoute a l'excedent : c'est une avance du partenaire, pas une somme qui disparait.
    """
    out = [dict(l) for l in sorted(lignes or [], key=_ordre)]
    non_impute = 0.0
    for mois in sorted(historique or [], key=lambda m: m.get("mois") or ""):
        report = _arr(mois.get("report"))
        if report <= 0:
            continue
        cle = mois.get("mois") or ""
        for l in out:
            if report <= 0.0005:
                break
            ouvert = _arr(l.get("reste"))
            if ouvert <= 0.001:
                continue
            pris = min(ouvert, report)
            l["montant"] = _arr(_arr(l.get("montant")) - pris)
            reste = _arr(ouvert - pris)
            l["reste"] = reste or None
            l["report"] = _arr(_arr(l.get("report")) + pris)
            l["reports"] = list(l.get("reports") or []) + [{"mois": cle, "montant": _arr(pris)}]
            l["detail"] = "  |  ".join(x for x in (l.get("detail"), "↓ Report %s : −%.3f%s" % (
                cle, pris, "" if pris >= report - 0.0005 else " (partiel)")) if x)
            paye = _arr(l.get("paye"))
            l["statut"] = (("payé" if paye > 0.001 else "absorbé") if reste <= 0.001
                           else ("partiel" if paye > 0.001 else "non_payé"))
            report = _arr(report - pris)
        non_impute = _arr(non_impute + max(0.0, report))
    # Une echeance entierement eteinte par un report, sans rien de paye, n'existe plus au
    # consolide — comme une echeance absorbee (cf. `consolider`).
    out = [l for l in out if _arr(l.get("montant")) > 0.001 or _arr(l.get("paye")) > 0.001]
    return out, non_impute


def etat(historique: list, versements: list, en_attente: dict | None = None) -> dict:
    """Le consolide et ses totaux. Fonction pure — `consolider`, `imputer`, puis `reporter`.

    `en_attente` : {payment_entry: {"montant", ...}} — l'argent recu pour des commandes de mois
    pas encore enregistres (`economiq.en_attente`). Mis de cote, il n'eteint aucune echeance.
    """
    a_imputer, deja_deduits = hors_base(historique, versements)
    a_imputer, attente = mettre_de_cote(a_imputer, en_attente)
    lignes, excedent = imputer(consolider(historique), a_imputer)
    lignes, non_impute = reporter(lignes, historique)
    excedent = _arr(excedent + non_impute)
    return {"lignes": lignes, "excedent": excedent,
            "versements_a_imputer": a_imputer, "reglements_deja_deduits": deja_deduits,
            "reglements_en_attente": attente,
            "reglements": par_reglement(versements, lignes, historique, en_attente),
            "total": _arr(sum(_arr(l.get("montant")) for l in lignes)),
            "paye": _arr(sum(_arr(l.get("paye")) for l in lignes)),
            "reste": _arr(sum(_arr(l.get("reste")) for l in lignes)),
            "par_nature": par_nature(lignes)}


def mettre_de_cote(versements: list, en_attente: dict | None) -> tuple[list, list]:
    """Retire des versements a imputer la part destinee aux commandes d'un mois pas encore
    enregistre. Fonction pure. -> (versements restants, parts mises de cote)."""
    reste_a_mettre = {nom: _arr((e or {}).get("montant")) for nom, e in (en_attente or {}).items()}
    restants, de_cote = [], []
    for v in versements or []:
        nom = v.get("payment_entry")
        montant = _arr(v.get("montant"))
        pris = min(max(0.0, montant), max(0.0, reste_a_mettre.get(nom, 0.0)))
        if pris > 0.0005:
            de_cote.append({**v, "montant": _arr(pris),
                            "commandes": list(((en_attente or {}).get(nom) or {}).get("commandes") or []),
                            "mois": list(((en_attente or {}).get(nom) or {}).get("mois") or [])})
            reste_a_mettre[nom] = _arr(reste_a_mettre[nom] - pris)
        reste = _arr(montant - pris)
        if reste > 0.0005:
            restants.append({**v, "montant": reste})
    return restants, de_cote


def par_reglement(versements: list, lignes: list, historique: list,
                  en_attente: dict | None = None) -> list:
    """Chaque reglement recu, ENTIER, et ce qu'il a paye. Fonction pure.

    -> [{payment_entry, date, montant, mode, reference, parts: [...], excedent}], du plus recent au
    plus ancien. Une part : {"type": "echeance", "date", "nature", "montant"} (eteinte au
    consolide), {"type": "base", "mois", "montant"} (deja retiree de la base du mois : payee a la
    commande), {"type": "attente", "montant", "commandes", "mois"} (commande d'un mois pas encore
    enregistre).

    ⚠️ LE CONSOLIDE COUPE UN REGLEMENT EN MORCEAUX, CETTE VUE LE RECOLLE. Le 07/12/2026, 3 415,000
    se lisaient « 423,036 » sur une ligne et « 2 991,964 » sur une autre ; personne ne retrouvait
    son versement.
    """
    imputes = {}
    for l in lignes or []:
        for r in l.get("reglements") or []:
            nom = r.get("payment_entry")
            if nom and _arr(r.get("impute")) > 0.0005:
                imputes.setdefault(nom, []).append({"type": "echeance", "date": l.get("date"),
                                                    "nature": l.get("nature") or COMMANDES,
                                                    "montant": _arr(r.get("impute"))})
    # La base d'un mois enregistre « sur dette » a deja retire ces reglements (cf. `hors_base`).
    bases = {}
    for mois in sorted(historique or [], key=lambda m: m.get("mois") or ""):
        if not mois.get("base_sur_dette"):
            continue
        for r in mois.get("reglements_deduits") or []:
            nom = r.get("payment_entry")
            if nom and _arr(r.get("montant")) > 0.0005:
                bases.setdefault(nom, []).append({"type": "base", "mois": mois.get("mois"),
                                                  "montant": _arr(r.get("montant"))})
    out = []
    for v in versements or []:
        nom = v.get("payment_entry")
        total = _arr(v.get("montant"))
        parts = list(imputes.get(nom) or [])
        # Le meme ordre que `hors_base` puis `mettre_de_cote` : base du mois, puis attente.
        dispo = _arr(total - sum(p["montant"] for p in parts))
        for b in bases.get(nom) or []:
            pris = _arr(min(dispo, b["montant"]))
            if pris > 0.0005:
                parts.append({**b, "montant": pris})
                dispo = _arr(dispo - pris)
        attente = (en_attente or {}).get(nom) or {}
        pris = _arr(min(dispo, _arr(attente.get("montant"))))
        if pris > 0.0005:
            parts.append({"type": "attente", "montant": pris,
                          "commandes": list(attente.get("commandes") or []),
                          "mois": list(attente.get("mois") or [])})
            dispo = _arr(dispo - pris)
        out.append({"payment_entry": nom, "date": v.get("date"), "montant": total,
                    "mode": v.get("mode") or "", "reference": v.get("reference") or "",
                    "parts": parts, "excedent": dispo if dispo > 0.0005 else 0.0})
    out.sort(key=lambda r: (r.get("date") or "", r.get("payment_entry") or ""), reverse=True)
    return out


def par_nature(lignes: list) -> dict:
    """Du, paye et reste des ACHATS et de la DETTE BILAN, separement. Fonction pure."""
    out = {n: {"total": 0.0, "paye": 0.0, "reste": 0.0} for n in (COMMANDES, DETTE_BILAN)}
    for l in lignes or []:
        t = out.setdefault(l.get("nature") or COMMANDES, {"total": 0.0, "paye": 0.0, "reste": 0.0})
        t["total"] = _arr(t["total"] + _arr(l.get("montant")))
        t["paye"] = _arr(t["paye"] + _arr(l.get("paye")))
        t["reste"] = _arr(t["reste"] + _arr(l.get("reste")))
    return out


def hors_base(historique: list, versements: list) -> tuple[list, list]:
    """Ne réimpute pas l'argent déjà retiré de la dette à étaler.

    Une PE peut payer plusieurs commandes et plusieurs mois : on retranche
    seulement les allocations mémorisées, jamais la pièce entière. Les mois
    historiques calculés sur le TTC conservent leurs imputations.
    """
    deduits = {}
    for mois in historique or []:
        if not mois.get("base_sur_dette"):
            continue
        for r in mois.get("reglements_deduits") or []:
            nom = r.get("payment_entry")
            if nom:
                deduits[nom] = _arr(deduits.get(nom, 0) + max(0.0, _arr(r.get("montant"))))
    restants, exclus = [], []
    for v in versements or []:
        nom = v.get("payment_entry")
        montant = _arr(v.get("montant"))
        pris = min(max(0.0, montant), deduits.get(nom, 0))
        if pris:
            exclus.append({**v, "montant": pris})
            deduits[nom] = _arr(deduits[nom] - pris)
        reste = _arr(montant - pris)
        if reste:
            restants.append({**v, "montant": reste})
    manquants = {nom: montant for nom, montant in deduits.items() if montant > 0.0005}
    if manquants:
        detail = ", ".join("%s (%.3f DT)" % (nom, montant) for nom, montant in sorted(manquants.items()))
        raise BaseDetteInvalide(
            "Règlement déjà déduit de la dette, désormais absent ou diminué : %s. "
            "Le mois enregistré doit être revu avant de calculer le solde consolidé." % detail)
    return restants, exclus


def changements(avant: list, apres: list) -> list:
    """Ce qu'une projection change au consolide, echeance par echeance. Fonction pure.

    Rend les seules echeances dont le du ou le reste bouge, avec l'avant et l'apres : c'est la
    reponse a « ou s'impute le report de ce mois ? » — en octobre 2026, sur l'echeance du 31/10,
    la plus ancienne encore ouverte.
    """
    def cle(l):
        return (l.get("date"), l.get("nature") or COMMANDES)

    a = {cle(l): l for l in avant or []}
    p = {cle(l): l for l in apres or []}
    out = []
    for k in sorted(set(a) | set(p), key=lambda k: _ordre({"date": k[0], "nature": k[1]})):
        la, lp = a.get(k) or {}, p.get(k) or {}
        ma, mp = _arr(la.get("montant")), _arr(lp.get("montant"))
        ra, rp = _arr(la.get("reste")), _arr(lp.get("reste"))
        if abs(ma - mp) > 0.0005 or abs(ra - rp) > 0.0005:
            ligne = {"date": k[0], "nouvelle": k not in a, "montant_avant": ma,
                     "montant_apres": mp, "reste_avant": ra, "reste_apres": rp}
            # La dette bilan se nomme : « échéance du 31/12 » ne dirait pas que ce ne sont pas
            # des achats.
            if k[1] == DETTE_BILAN:
                ligne.update(nature=DETTE_BILAN, libelle=(lp or la).get("libelle") or "")
            out.append(ligne)
    return out


def imputer(lignes: list, versements: list) -> tuple[list, float]:
    """Impute des reglements sur des echeances consolidees. Fonction pure.

    Rend (lignes mises a jour, excedent). Chaque ligne recoit `reglements`, la liste des pieces
    qui l'ont eteinte — sans quoi un « payé » a l'ecran ne se rattache a rien de verifiable.

    ⚠️ DE LA PLUS ANCIENNE A LA PLUS RECENTE, JAMAIS AUTREMENT. C'est la dette la plus vieille
    qui s'eteint la premiere : imputer sur l'echeance la plus commode ferait vieillir
    indefiniment un impaye tout en affichant des echeances recentes soldees.

    ⚠️ ET L'AVANCE DEJA PORTEE SUR UNE LIGNE COMPTE. L'amorce inscrit le trop-percu de juin sur
    l'echeance du 31/07 ; l'ignorer reclamerait deux fois les 28,210.
    """
    disponible = _arr(sum(_arr(v.get("montant")) for v in (versements or [])))
    restants = list(versements or [])
    out = []

    for ligne in sorted(lignes or [], key=_ordre):
        montant = _arr(ligne.get("montant"))
        deja = _arr(ligne.get("paye"))
        reste = max(0.0, _arr(montant - deja))
        pris = min(disponible, reste)
        pris = _arr(pris) if pris > 0 else 0.0

        pieces = []
        besoin = pris
        while besoin > 0.0005 and restants:
            v = restants[0]
            dispo = _arr(v.get("montant"))
            if dispo <= besoin + 0.0005:
                pieces.append({**v, "impute": dispo})
                besoin = _arr(besoin - dispo)
                restants.pop(0)
            else:
                pieces.append({**v, "impute": besoin})
                restants[0] = {**v, "montant": _arr(dispo - besoin)}
                besoin = 0.0

        disponible = _arr(disponible - pris)
        paye = _arr(deja + pris)
        solde = max(0.0, _arr(montant - paye))
        out.append({**ligne, "paye": paye or None, "reste": solde or None,
                    "reglements": pieces,
                    "statut": "payé" if solde <= 0.001 else ("partiel" if paye else "non_payé")})

    return out, _arr(disponible)


def _statut(statuts: set, paye: float, reste: float) -> str:
    if not statuts or statuts == {"absorbé"}:
        return "absorbé"
    if reste <= 0.001:
        return "payé"
    if paye > 0.001:
        return "partiel"
    return "non_payé"
