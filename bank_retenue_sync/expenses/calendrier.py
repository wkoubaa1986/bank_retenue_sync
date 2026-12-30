"""Depenses declenchees par le CALENDRIER, et non par la banque.

Certaines depenses sont connues d'avance : les salaires partent 2 jours avant la fin du mois, le
loyer le 15 tous les deux mois. Les comptabiliser en attendant le releve ferait perdre plusieurs
jours, et le releve ne dit de toute facon pas a qui va un « VIR TN AUTRE BQ ».

On les cree donc PAR ANTICIPATION, et chaque ecriture s'accompagne d'un ordre de paiement
(`expenses/ordres.py`) que le rapprochement bancaire viendra solder. L'ecriture dit ce qu'on doit,
l'ordre dit si c'est parti.

Le salaire suit le net de la fiche tant que son ordre est en attente.
"""
from __future__ import annotations

import calendar
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

import frappe
from frappe.utils import cint, flt, get_first_day, getdate

from bank_retenue_sync.expenses import engine, journal, ordres

DECLENCHEUR_CALENDRIER = "Calendrier"
ANNULATION_PAIE = "Annulation automatique après contrôle de la paie."
#: Premier mois où le virement suit la fiche. Avant, un salaire a pu être payé autrement (Hedi, novembre 2026 : fiche de
#: 135 DT sans ordre) : le rattrapage ne doit pas en refaire un « virement à faire ».
DEBUT_SUIVI = date(2026, 12, 1)


def fin_de_mois(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def date_declenchement(row: dict, annee: int, mois: int):
    """Date a laquelle l'ecriture doit etre creee pour ce mois, ou None si la regle n'en definit pas."""
    jours_avant = int(row.get("jours_avant_fin_mois") or 0)
    if jours_avant:
        return fin_de_mois(date(annee, mois, 1)) - timedelta(days=jours_avant)
    jour = int(row.get("jour_declenchement") or 0)
    if jour:
        dernier = calendar.monthrange(annee, mois)[1]
        return date(annee, mois, min(jour, dernier))
    return None


def mois_concerne(row: dict, mois: int) -> bool:
    """Ce mois fait-il partie du rythme de la regle ?

    Le mois d'ancrage cale les periodicites non mensuelles : un loyer bimestriel ancre en juin
    tombe en juin, aout, octobre... et pas en juillet.
    """
    periodicite = row.get("periodicite") or "Mensuel"
    pas = {"Mensuel": 1, "Bimestriel": 2, "Trimestriel": 3}.get(periodicite)
    if not pas:
        return False
    if pas == 1:
        return True
    ancre = int(row.get("mois_ancre") or 0)
    if not ancre:
        return False        # sans ancrage, on ne devine pas le rythme : la regle ne se declenche pas
    return (mois - ancre) % pas == 0


def regles_calendaires(rows=None) -> list:
    return [r for r in (rows if rows is not None else engine.load_rules())
            if (r.get("declencheur") or "Banque") == DECLENCHEUR_CALENDRIER]


def echeances_du_jour(jour, rows=None) -> list:
    """Regles calendaires dont la date de declenchement est `jour`."""
    jour = getdate(jour)
    out = []
    for row in regles_calendaires(rows):
        if not mois_concerne(row, jour.month):
            continue
        d = date_declenchement(row, jour.year, jour.month)
        if d and d == jour:
            out.append((row, d))
    return out


def avances_retenues(row: dict, jour) -> float:
    """Repli sans fiche seulement. Le net de la fiche inclut déjà toutes les retenues."""
    if (row.get("type") or "") != "Salaire":
        return 0.0
    try:
        from customization_app.avance_salaire import retenue_du_virement
    except ImportError:
        return 0.0
    return flt(retenue_du_virement(dict(row), jour), 3)


def process_calendrier(jour=None, insert: bool = True, rows=None, rattrapage: bool = False) -> list:
    """Cree les ecritures anticipees du jour, chacune avec son ordre de paiement.

    `rattrapage=True` traite aussi les echeances du mois deja passees et non comptabilisees —
    utile apres une interruption du scheduler, ou pour amorcer l'historique.
    Contrat de retour identique aux autres `process_*` : [{flux, ref, status, ...}].
    """
    jour = getdate(jour or frappe.utils.nowdate())
    selection = rows
    rows = [r for r in (rows if rows is not None else engine.load_rules()) if r.get("type") != "Salaire"]

    if rattrapage:
        candidats = []
        for row in regles_calendaires(rows):
            if not mois_concerne(row, jour.month):
                continue
            d = date_declenchement(row, jour.year, jour.month)
            if d and d <= jour:
                candidats.append((row, d))
    else:
        candidats = echeances_du_jour(jour, rows)

    out = []
    for row, d in candidats:
        reference = engine.build_reference(row, {"date": d, "reference": ""})
        # Idempotence : le numero de reference porte la periode, il ne peut y avoir qu'une
        # ecriture par regle et par mois.
        if frappe.db.exists("Journal Entry", {"cheque_no": reference}):
            out.append({"flux": row["cle"], "ref": reference, "status": "skipped"})
            continue
        try:
            montant = flt(row.get("montant"), 3)
            if montant <= 0:
                out.append({"flux": row["cle"], "ref": reference, "status": "error",
                            "error": "declencheur calendaire sans montant positif : "
                                     "impossible d'anticiper l'ecriture"})
                continue
            je = _ecriture(row, d, reference, montant)
            if not insert:
                out.append({"flux": row["cle"], "ref": reference, "status": "created",
                            "je": "(dry-run)", "montant": montant, "date": str(d)})
                continue
            je.insert(ignore_permissions=True)
            # L'ecriture anticipee suit le meme reglage que les autres : soumise si
            # `auto_submit_journal_entries` est coche. Elle credite le compte d'ATTENTE, donc la
            # soumettre n'affirme rien sur la banque — c'est `reglement.py` qui la basculera.
            if journal._auto_submit_enabled():
                je.submit()
            ordre = ordres.creer_ordre(
                libelle=reference, montant=montant, date_prevue=d, journal_entry=je.name,
                type_depense=row.get("type"), beneficiaire=row.get("libelle"),
                compte_banque=row.get("compte_banque"), source_regle=row["cle"],
                periode=d.strftime("%Y-%m"))
            out.append({"flux": row["cle"], "ref": reference, "status": "created",
                        "je": je.name, "ordre": ordre.name if ordre else None,
                        "montant": montant, "date": str(d)})
        except Exception as e:
            out.append({"flux": row["cle"], "ref": reference, "status": "error",
                        "error": str(e)[:160]})
    # Les autres dépenses conservent leur échéancier. Une sélection explicite (anciens
    # patchs) n’autorise ni une autre règle, ni les salariés sans ligne, ni un autre mois.
    premier = get_first_day(jour)
    if selection is None:
        out.extend(_traiter_mois(get_first_day(jour, d_months=-1), jour, insert=insert))
    if jour >= _echeance(premier):
        out.extend(_traiter_mois(premier, jour, insert=insert, selection=selection, rattrapage=rattrapage))
    return out


def _ecriture(row, d, reference, montant, avances=0):
    """Anticiper sur le compte d’attente. Seul le rapprochement crédite la banque."""
    anticipee = dict(row)
    if row.get("compte_attente"):
        anticipee["compte_banque"] = row["compte_attente"]
    lines = engine.build_lines(anticipee, montant)
    return journal.build_journal_entry(
        journal._company_of(row["compte_charge"]), d, lines,
        remark="%s\n(ecriture anticipee : confirmation bancaire attendue)%s" % (
            reference, "\nAvance ou retenue de la fiche deduite : %.3f DT" % avances if avances else ""),
        cheque_no=reference, cheque_date=d,
        mode_of_payment=row.get("mode_paiement") or None)


def _echeance(premier):
    return fin_de_mois(premier) - timedelta(days=2)


@dataclass
class _Salaire:
    employe: str
    nom: str
    row: dict
    fiche: dict | None
    montant: float = 0
    avances: float = 0
    motif: str = ""
    erreur: str = ""
    ordre: dict | None = None
    annules: bool = False
    remplacement: bool = False


def _sans_regle(employe, nom, rows):
    """Pas de nouvelle ligne dans les Réglages, ni de choix arbitraire entre deux imputations."""
    champs = ("compte_charge", "compte_attente", "compte_banque", "mode_paiement")
    comptes = {tuple(r.get(c) for c in champs) for r in rows if cint(r.get("actif"))}
    row = dict(cle="salaire_" + employe, type="Salaire", libelle="Salaire " + nom,
               template_reference="{libelle} {mm}-{yyyy}")
    if len(comptes) == 1:
        row.update(zip(champs, comptes.pop()))
    return row


def _previsions(rows, fiches, employes):
    """Une seule fiche vivante par employé, une seule correspondance dans chaque sens.

    Partir des fiches, même annulées ou à zéro, avant de chercher les salaires sans fiche.
    Un homonyme sans fiche ne doit pas capter la ligne d’une fiche existante.
    """
    from customization_app.depart_employe import lignes_salaire_de

    par_employe = defaultdict(list)
    for f in fiches:
        par_employe[f["employe"]].append(f)
    liens = {emp: lignes_salaire_de(fs[0]["nom"], rows) for emp, fs in par_employe.items()}
    prises = Counter(r["cle"] for correspondances in liens.values() for r in correspondances)
    personnes = {e.name: e for e in employes}
    libres = [r for r in rows if not prises[r["cle"]]]
    for e in employes:
        if e.name not in liens:
            trouvees = lignes_salaire_de(e.employee_name, libres)
            if trouvees:
                liens[e.name] = trouvees
                prises.update(r["cle"] for r in trouvees)
    for emp, regles in liens.items():
        presentes = [f for f in par_employe[emp] if f["docstatus"] < 2]
        fiche = presentes[0] if presentes else None
        e = personnes.get(emp)
        nom = fiche["nom"] if fiche else (e.employee_name if e else par_employe[emp][0]["nom"])
        row = regles[0] if regles else _sans_regle(emp, nom, rows)
        s = _Salaire(emp, nom, row, fiche)
        if len(presentes) > 1 or len(regles) > 1 or prises[row["cle"]] > 1:
            s.erreur = "Plusieurs fiches, employés ou lignes de salaire correspondent. Vérifiez les Réglages."
        elif not e or e.status != "Active":
            s.motif = "employé parti" if e and e.status == "Left" else "employé inactif ou absent"
        elif regles and not cint(row.get("actif")):
            s.motif = "ligne désactivée"
        elif fiche:
            s.montant = max(0, fiche["a_payer"])
            if not s.montant:
                s.motif = "net nul ou négatif"
        elif par_employe[emp]:
            s.motif = "fiche annulée"
        yield s
    # Une ancienne ligne peut ne correspondre à aucune fiche Employé. Conserver son repli.
    for r in libres:
        if not prises[r["cle"]] and cint(r.get("actif")):
            yield _Salaire("", r.get("libelle"), r, None)


def _salaires(premier, *, verrouiller=False, selection=None, depuis_fiche=False):
    from customization_app import paie

    # Un refus d’accès ne signifie jamais « pas de fiche ».
    paie._exiger_responsable()
    if selection is None:
        selection = frappe.get_single(engine.SETTINGS).get(engine.TABLE_FIELD) or []
    rows = [dict(r) if isinstance(r, dict) else r.as_dict() for r in selection
            if engine._salaire_calendaire(r)]
    exclues = []
    # Une sauvegarde possède déjà le verrou de sa fiche. Ne pas verrouiller les fiches
    # des collègues depuis ce chemin, deux sauvegardes pourraient s’attendre mutuellement.
    fiches = paie.salaires_a_virer(premier, exclues=exclues, verrouiller=verrouiller and not depuis_fiche)
    employes = frappe.get_all("Employee", fields=["name", "employee_name", "status"])
    salaires = list(_previsions(rows, fiches + exclues, employes))
    existants = frappe.db.get_values(
        ordres.DOCTYPE, {"type_depense": "Salaire", "periode": premier.strftime("%Y-%m")},
        ["name", "statut", "montant", "date_virement", "montant_virement", "journal_entry",
         "source_regle", "libelle", "date_prevue", "mouvement", "notes"],
        as_dict=True, for_update=verrouiller, wait=not depuis_fiche)
    references = Counter(engine.build_reference(s.row, {"date": _echeance(premier)}) for s in salaires)
    for s in salaires:
        # Si une ligne est ajoutée après coup, retrouver aussi l’ancien ordre sans règle.
        cles = {s.row["cle"], "salaire_" + s.employe}
        ref = engine.build_reference(s.row, {"date": _echeance(premier)})
        if references[ref] > 1:
            s.erreur = "Plusieurs employés pour la même référence de salaire."
        trouves = [o for o in existants if o.source_regle in cles or o.libelle == ref]
        vivants = [o for o in trouves if o.statut != "Annule"]
        s.annules = len(trouves) > len(vivants)
        s.remplacement = s.annules and all(ANNULATION_PAIE in (o.notes or "") for o in trouves if o.statut == "Annule")
        if len(vivants) > 1:
            s.erreur = "Plusieurs ordres pour le même salaire."
        elif vivants:
            s.ordre = vivants[0]
    return salaires


def _completer_montant(s, premier):
    if s.erreur or s.motif or (s.ordre and s.ordre.statut != ordres.STATUT_ATTENTE):
        return
    if not s.fiche:
        s.avances = avances_retenues(s.row, premier)
        s.montant = flt(flt(s.row.get("montant")) - s.avances, 3)
        if s.montant <= 0:
            s.erreur = "Salaire sans fiche nul ou entièrement retenu."
            return
    if not all(s.row.get(c) for c in ("compte_charge", "compte_attente", "compte_banque")):
        s.erreur = "Comptes des salaires absents ou différents. Vérifiez les Réglages."


def _etat(s, echeance, jour):
    from customization_app.avance_salaire import dinars

    o = s.ordre
    if s.erreur:
        return s.erreur, 0
    if o and o.statut == "Vire":
        vire = flt(o.montant_virement or o.montant, 3)
        if s.fiche and vire != s.fiche["a_payer"]:
            return f"Viré {dinars(vire)}, la fiche dit {dinars(s.fiche['a_payer'])}", vire
        date_vir = getdate(o.date_virement).strftime("%d/%m") if o.date_virement else ""
        texte = "Viré le " + date_vir if date_vir else "Viré"
        return (texte + " · " + s.motif if s.motif else texte), vire
    if s.motif:
        reste = " · ordre encore en attente à vérifier" if o else ""
        return "Aucun virement automatique · " + s.motif + reste, 0
    if not o and s.annules and not s.remplacement:
        return "Aucun virement automatique · ordre annulé manuellement", 0
    if o:
        if o.statut != "En attente":
            return "Écart bancaire à vérifier", 0
        if flt(o.montant, 3) != s.montant:
            return f"Ordre à vérifier · {dinars(o.montant)} au lieu de {dinars(s.montant)}", s.montant
        return "À faire · " + dinars(s.montant), s.montant
    if echeance < DEBUT_SUIVI:
        return "Sans ordre de virement", 0
    if jour < echeance:
        return "Prévu le " + echeance.strftime("%d/%m"), s.montant
    return "Aucun ordre · à vérifier", s.montant


def virements_du_controle(premier, jour):
    etats = {}
    for s in _salaires(premier):
        _completer_montant(s, premier)
        texte, montant = _etat(s, _echeance(premier), jour)
        etats[s.employe] = dict(texte=texte, montant=montant)
    return etats


def _periode_ouverte(row, echeance):
    """Vérifier même en brouillon, avant d’annuler l’ancienne écriture."""
    from erpnext.accounts.general_ledger import validate_accounting_period

    gel = frappe.db.get_single_value("Accounts Settings", "acc_frozen_upto")
    if gel and echeance <= getdate(gel):
        frappe.throw("Période comptable gelée. Le virement reste à vérifier.")
    validate_accounting_period([frappe._dict(company=journal._company_of(row["compte_charge"]),
                                             posting_date=echeance, voucher_type="Journal Entry")])


def _annuler_anticipation(s, echeance):
    """Retirer seulement une anticipation intacte, jamais une écriture bancaire ou une autre pièce."""
    o = s.ordre
    if not o.journal_entry or o.mouvement:
        raise ValueError("Ordre sans écriture anticipée ou déjà lié à un mouvement.")
    je = frappe.get_doc("Journal Entry", o.journal_entry, for_update=True)
    montant = flt(o.montant, 3)
    lignes = sorted((a.account, flt(a.debit_in_account_currency, 3), flt(a.credit_in_account_currency, 3))
                    for a in je.accounts)
    attendu = sorted([(s.row["compte_charge"], montant, 0), (s.row["compte_attente"], 0, montant)])
    if (je.docstatus == 2 or je.cheque_no != o.libelle or getdate(je.posting_date) != echeance
            or lignes != attendu or any(a.reference_name or a.party for a in je.accounts)):
        raise ValueError("Écriture anticipée modifiée. Vérifiez le virement à la main.")
    frappe.db.set_value(ordres.DOCTYPE, o.name, "journal_entry", None)
    if je.docstatus == 1:
        je.flags.ignore_permissions = True
        je.cancel()
    else:
        frappe.delete_doc("Journal Entry", je.name, ignore_permissions=True)


def _debit_rattache(montant, debut, jour):
    filtres = {"date": ["between", [debut, jour]], "debit": montant}
    return (frappe.db.exists("BRS Bank Movement", dict(filtres, document_name=["is", "set"]))
            or frappe.db.exists("BRS Bank Movement", dict(filtres, lien_manuel=1)))


def _appliquer(s, premier, jour, *, insert, patch=False):
    """L’appelant protège chaque paire ordre/écriture par un point de reprise."""
    o = s.ordre
    d = _echeance(premier)
    ref = o.libelle if o else engine.build_reference(s.row, {"date": d})
    res = dict(flux=s.row["cle"], ref=ref, status="skipped")
    if patch and (o or s.annules):
        return res
    if not o and s.annules and not s.remplacement:
        return dict(res, raison="ordre annulé manuellement")
    _completer_montant(s, premier)
    if s.erreur:
        raise ValueError(s.erreur)
    if o and o.statut != ordres.STATUT_ATTENTE:
        return res
    if not s.montant and not o:
        return res
    if o and flt(o.montant, 3) == s.montant:
        return res
    refs = {ref, f"Salaire {s.nom} {d:%m-%Y}"}
    filtres = {"cheque_no": ["in", list(refs)]}
    reprise_decembre = premier == date(2026, 12, 1) and not (o or s.remplacement)
    if not patch and not reprise_decembre:
        filtres["docstatus"] = ["<", 2]
    if o:
        filtres["name"] = ["!=", o.journal_entry]
    if frappe.db.exists("Journal Entry", filtres):
        if o:
            raise ValueError("Une autre écriture porte déjà la référence du salaire.")
        return res
    # Une relance quotidienne ne doit pas contourner la garde du patch de décembre.
    if (patch or reprise_decembre) and _debit_rattache(s.montant, premier.replace(day=25), jour):
        if insert:
            frappe.log_error(title="Paie · virement à contrôler",
                             message="Débit du même montant déjà rattaché à une pièce. Aucun ordre créé.",
                             reference_doctype="Salary Slip", reference_name=(s.fiche or {}).get("fiche"))
        return dict(res, raison="débit déjà rattaché")
    if insert:
        _periode_ouverte(s.row, d)
        if o:
            _annuler_anticipation(s, d)
    if not s.montant:
        if insert:
            notes = ((o.notes or "") + "\n" + ANNULATION_PAIE).strip()
            frappe.db.set_value(ordres.DOCTYPE, o.name, dict(statut="Annule", notes=notes))
        return dict(res, status="cancelled", ordre=o.name)
    je = _ecriture(s.row, d, ref, s.montant, s.avances)
    res.update(status="updated" if o else "created", montant=s.montant, date=str(d))
    if not insert:
        return dict(res, je="(dry-run)")
    je.insert(ignore_permissions=True)
    if journal._auto_submit_enabled():
        je.submit()
    if o:
        frappe.db.set_value(ordres.DOCTYPE, o.name, dict(journal_entry=je.name, montant=s.montant))
    else:
        o = ordres.creer_ordre(libelle=ref, montant=s.montant, date_prevue=d, journal_entry=je.name,
                               type_depense="Salaire", beneficiaire=s.nom, compte_banque=s.row["compte_banque"],
                               source_regle=s.row["cle"], periode=d.strftime("%Y-%m"))
        if not o:
            raise ValueError("Un ordre existe déjà pour ce mois.")
    return dict(res, je=je.name, ordre=o.name)


def _traiter_mois(premier, jour, *, insert=True, selection=None, rattrapage=False, employe=None, patch=False):
    d = _echeance(premier)
    cles = {r["cle"] for r in selection if r.get("type") == "Salaire"} if selection is not None else None
    if jour < d or cles == set():
        return []
    out = []
    for s in _salaires(premier, verrouiller=insert, selection=selection, depuis_fiche=bool(employe)):
        if (employe and s.employe != employe) or (cles is not None and s.row["cle"] not in cles):
            continue
        if patch:
            if not s.fiche or s.motif:
                continue
        elif not s.ordre:
            # L’ordre sans fiche reste dû le jour prévu. Pour le mois précédent, ne rattraper
            # que les fiches créées ou validées tardivement, jusqu’au dernier jour du mois suivant.
            if premier < max(DEBUT_SUIVI, get_first_day(jour, d_months=-1)):
                continue
            if premier < get_first_day(jour) and not (s.fiche and getdate(s.fiche["modifie_le"]) >= d):
                continue
            if not s.fiche and (s.annules or (jour != d and not rattrapage)):
                continue
        if insert:
            frappe.db.savepoint("salaire_calendrier")
        try:
            out.append(_appliquer(s, premier, jour, insert=insert, patch=patch))
        except Exception as exc:
            if insert:
                frappe.db.rollback(save_point="salaire_calendrier")
            if employe:
                raise
            if insert:
                frappe.log_error(title="Paie · virement non synchronisé", message=frappe.get_traceback(),
                                 reference_doctype="Salary Slip", reference_name=(s.fiche or {}).get("fiche"))
            out.append(dict(flux=s.row["cle"], status="error", error=str(exc)[:160]))
    return out


def synchroniser_fiche(employe, mois):
    """La fiche vient d’être enregistrée, validée ou annulée. Ne traiter que son salarié."""
    return _traiter_mois(get_first_day(mois), getdate(frappe.utils.nowdate()), employe=employe)
