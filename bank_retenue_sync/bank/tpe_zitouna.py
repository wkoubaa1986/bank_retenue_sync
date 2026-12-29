"""Remises Zitouna sans relevé monétique. Aucune consultation de la banque.

La référence commune identifie la commission. Seule la somme des paiements
identifie le contenu probable d'une remise. Une ambiguïté reste à arbitrer.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from decimal import Decimal

import frappe

from bank_retenue_sync.bank import monetique as M, registry, rules
from bank_retenue_sync.encaissement.pending import BANK_ACCOUNT, COMPANY

BANQUE = "Zitouna"
MAX_ESSAIS = 3


def millimes(montant):
    return round(Decimal(str(montant or 0)) * 1000)


def _ref(ligne):
    return (ligne.get("reference") or "").strip().upper()


def credits_et_frais(lignes):
    """Un seul crédit et un seul débit par référence. Jamais de lien par le taux supposé."""
    credits, frais = defaultdict(list), defaultdict(list)
    for m in lignes:
        if m.get("credit") and not m.get("debit") and rules.is_remise_tpe(m):
            credits[_ref(m)].append(m)
        elif m.get("debit") and rules.is_commission_tpe(m):
            frais[_ref(m)].append(m)
    return credits, frais


def commissions(lignes):
    """Index par clé du débit pour la classification, même avant le choix des paiements."""
    credits, frais = credits_et_frais(lignes)
    out = {}
    for ref, debits in frais.items():
        if ref and len(debits) == 1 and len(credits[ref]) == 1:
            m = credits[ref][0]
            out[debits[0]["cle"]] = {"remise": ref, "quoi": "Commission", "brut": m["credit"],
                                      "taux": M.taux(debits[0]["debit"], m["credit"])}
    return out


def _combinaisons(candidats, cible):
    """Somme en millimes -> (nombre plafonné à deux, union des candidats utilisés).

    L'union permet aussi de détecter deux crédits qui revendiquent un même
    paiement. En cas de coût excessif on s'abstient, sans tronquer la liste.
    """
    sommes = {0: (1, 0)}
    travail = 0
    for i, p in enumerate(candidats):
        valeur = millimes(p["montant"])
        travail += len(sommes)
        if travail > 500_000 or len(sommes) > 50_000:
            return None, {p["name"] for p in candidats}
        for s, (nb, masque) in list(sommes.items()):
            if s + valeur <= cible:
                avant, utilises = sommes.get(s + valeur, (0, 0))
                sommes[s + valeur] = min(2, avant + nb), utilises | masque | (1 << i)
    nb, masque = sommes.get(cible, (0, 0))
    return nb, {p["name"] for i, p in enumerate(candidats) if masque & (1 << i)}


def proposer(lignes, paiements, deja_pris=()):
    """Paiements validés du compte d'attente, à l'exclusion des deux banques.

    Ne jamais départager les crédits par leur ordre d'import. Un paiement
    susceptible d'appartenir à deux remises bloque les deux automatismes.
    """
    credits, frais = credits_et_frais(lignes)
    pris = set(deja_pris)
    usages = Counter()
    propositions = []
    for ref, mouvements in credits.items():
        for m in mouvements:
            if m.get("ignore_manuel") or m.get("lien_manuel") or m.get("traite"):
                continue
            cible = millimes(m["credit"])
            candidats = [p for p in paiements if p["name"] not in pris
                         and M._en_date(p["date"]) < M._en_date(m["date"])
                         and 0 < millimes(p["montant"]) <= cible]
            nb, possibles = _combinaisons(candidats, cible)
            usages.update(possibles)
            commission = (M._m(frais[ref][0]["debit"])
                          if ref and len(mouvements) == 1 and len(frais[ref]) == 1 else None)
            raison = ""
            invalide = not re.fullmatch(r"[A-Z0-9_-]{1,80}", ref) or len(mouvements) != 1
            if invalide:
                raison = "Référence de remise absente, invalide ou répétée."
            elif m.get("document_name"):
                raison = "Une pièce est déjà liée à ce crédit."
            elif nb is None:
                raison = "Trop de combinaisons à examiner automatiquement."
            elif not nb:
                raison = "Aucune somme exacte."
            elif nb > 1:
                raison = "Plusieurs sommes exactes."
            propositions.append({"cle": m["cle"], "reference": ref, "date": m["date"], "brut": M._m(m["credit"]),
                                 "commission": commission, "taux": M.taux(commission, m["credit"]),
                                 "candidats": candidats, "possibles": possibles, "raison": raison,
                                 "bloquee": bool(m.get("document_name") or invalide)})
    for r in propositions:
        possibles = r.pop("possibles")
        if not r["raison"] and any(usages[n] > 1 for n in possibles):
            r["raison"] = "Un paiement peut aussi solder une autre remise."
        r["choix"] = sorted(possibles) if not r["raison"] else []
    return propositions


def selection(r, noms):
    """Revalider le choix humain ou automatique sur les candidats relus en transaction."""
    if r["bloquee"] or not isinstance(noms, list) or not noms or not all(isinstance(n, str) for n in noms):
        return []
    choisis = set(noms)
    pieces = [p for p in r["candidats"] if p["name"] in choisis]
    if len(pieces) != len(noms) or sum(millimes(p["montant"]) for p in pieces) != millimes(r["brut"]):
        return []
    return pieces


def fiches():
    """Les remises de cette banque et l'état réel de leur écriture, y compris les brouillons."""
    if not M.pret():
        return {}
    essais = "r.essais_automatiques" if frappe.db.has_column(M.DOCTYPE, "essais_automatiques") else "0"
    rows = frappe.db.sql(
        f"""select r.name, r.mouvement, r.remise, r.brut, r.frais_preleves, r.ecriture, j.docstatus,
                  r.controle, r.a_signaler, r.nombre, {essais} as essais_automatiques
           from `tabBRS Remise TPE` r left join `tabJournal Entry` j on j.name = r.ecriture
           where r.banque = %s""", (BANQUE,), as_dict=True)
    return {r.mouvement: r for r in rows}


def _mouvements():
    return frappe.db.sql(
        """select name as cle, date, banque, reference, operation, credit, debit,
                  ignore_manuel, lien_manuel, document_name
           from `tabBRS Bank Movement` where banque = %s
             and (operation_norm like 'REMCOMM%%' or operation_norm like 'COMMISSIONSURREMISE%%')
           order by date, name""", (BANQUE,), as_dict=True)


def paiements_libres(attente):
    """Tous les encaissements ouverts, même anciens. Pas de fenêtre pouvant masquer une deuxième somme."""
    if not attente:
        return []
    return frappe.db.sql(
        """select p.name, p.posting_date as date, p.received_amount as montant,
                  ifnull(p.party_name,p.party) as client, p.reference_no as reference
           from `tabPayment Entry` p
           where p.docstatus = 1 and p.payment_type = 'Receive' and p.mode_of_payment like 'Carte%%'
             and p.paid_to = %s and p.company = %s
             and not exists (select 1 from `tabBRS Remise TPE Transaction` t where t.paiement = p.name)
           order by p.posting_date, p.name""", (attente, COMPANY), as_dict=True)


def _attendus_biat(paiements):
    """Réserver les autorisations BIAT. Si seul le montant correspond, exiger un choix."""
    transactions = frappe.db.sql(
        """select t.autorisation, t.date_achat, t.montant from `tabBRS Remise TPE Transaction` t
           join `tabBRS Remise TPE` r on r.name = t.parent
           where r.banque = %s and ifnull(t.paiement, '') = ''""", (M.BANQUE,), as_dict=True)
    reserves, douteux = set(), set()
    for p in paiements:
        for t in transactions:
            ecart = M._jours(t.date_achat, p["date"]) or 0
            autorisation = M.autorisation_de(t.autorisation)
            if (autorisation and ecart <= 4 * M.FENETRE_PAIEMENT
                    and autorisation in M.autorisations_de(p["reference"])):
                reserves.add(p["name"])
            elif ecart <= M.FENETRE_PAIEMENT and millimes(t.montant) == millimes(p["montant"]):
                douteux.add(p["name"])
    # L'avis de crédit BIAT peut précéder le PDF des transactions.
    avis = frappe.db.sql(
        """select r.brut, r.date_traitement from `tabBRS Remise TPE` r
           where r.banque = %s and r.brut > 0 and not exists
           (select 1 from `tabBRS Remise TPE Transaction` t where t.parent = r.name)""",
        (M.BANQUE,), as_dict=True)
    for a in avis:
        candidats = [p for p in paiements if M._en_date(p["date"]) <= M._en_date(a.date_traitement)
                     and 0 < millimes(p["montant"]) <= millimes(a.brut)]
        _, possibles = _combinaisons(candidats, millimes(a.brut))
        douteux.update(possibles)
    return reserves, douteux


def a_rapprocher(mouvements, connues, libres):
    lignes, reprises = [], {}
    for m in mouvements:
        fiche = connues.get(m["cle"])
        if (fiche and fiche.get("controle") == M.A_SIGNALER and not fiche.get("ecriture")
                and not fiche.get("nombre") and m.get("document_name") in (None, "", fiche["name"])):
            reprises[m["cle"]] = fiche
            lignes.append(dict(m, document_name=None))
        else:
            lignes.append(dict(m, traite=bool(fiche)))
    reserves, douteux = _attendus_biat(libres) if libres else (set(), set())
    propositions = proposer(lignes, libres, reserves)
    for r in propositions:
        if fiche := reprises.get(r["cle"]):
            essais = int(fiche.get("essais_automatiques") or 0)
            r.update(reprise=fiche["name"], essais=essais)
            # Seule une panne passagère autorise un nouveau choix automatique.
            if not 0 < essais < MAX_ESSAIS:
                r["choix"] = []
            r["raison"] = " ".join(filter(None, (fiche.get("a_signaler"), r["raison"]))) or "À reprendre."
        if douteux.intersection(r["choix"]):
            r.update(raison="Un paiement peut aussi correspondre à un relevé BIAT incomplet.", choix=[])
    return propositions


def _controler(r, pieces, attente):
    """Lectures verrouillantes communes aux deux parcours. Aucune écriture avant le dernier contrôle."""
    m = frappe.db.get_value(registry.DOCTYPE, r["cle"],
                            ["banque", "operation", "credit", "date", "reference", "document_name",
                             "ignore_manuel", "lien_manuel"], as_dict=True, for_update=True)
    if (not m or not rules.is_remise_tpe(m) or m.ignore_manuel or m.lien_manuel
            or (m.document_name and m.document_name != r.get("reprise"))
            or m.date != r["date"] or _ref(m) != r["reference"] or millimes(m.credit) != millimes(r["brut"])):
        return False
    par_nom = {p["name"]: p for p in pieces}
    actuels = M.verrouiller_paiements(par_nom)
    if len(actuels) != len(pieces) or M._pris_ailleurs("").intersection(par_nom):
        return False
    for p in actuels:
        avant = par_nom[p.name]
        if (p.docstatus != 1 or p.company != COMPANY or p.payment_type != "Receive"
                or not M._est_carte(p.mode_of_payment) or p.paid_to != attente
                or p.posting_date != avant["date"] or p.reference_no != avant["reference"]
                or millimes(p.received_amount) != millimes(avant["montant"])):
            return False
    return True


def _frais(commission, brut):
    return {"commission": commission or 0, "frais_preleves": commission or 0,
            "taux_frais": M.taux(commission, brut), "net": M._m(M._m(brut) - (commission or 0))}


def _fiche(r):
    if r.get("reprise"):
        doc = frappe.get_doc(M.DOCTYPE, r["reprise"], for_update=True)
        if (doc.banque != BANQUE or doc.mouvement != r["cle"] or doc.ecriture or doc.transactions
                or doc.controle != M.A_SIGNALER or millimes(doc.brut) != millimes(r["brut"])
                or int(doc.get("essais_automatiques") or 0) != r["essais"]):
            frappe.throw("La remise a changé. Actualisez les cartes.")
        return doc
    doc = frappe.new_doc(M.DOCTYPE)
    doc.update(dict(banque=BANQUE, remise=r["reference"], mouvement=r["cle"], date_traitement=r["date"],
                    date_credit=r["date"], etat=M.ETAT_CREDITEE, brut=r["brut"], montant_credite=r["brut"],
                    **_frais(r["commission"], r["brut"])))
    return doc


def _enregistrer(r, pieces, attente, manuel):
    """Une seule transaction SQL avec l'appelant. Le nom de fiche est aussi la clé de rejeu de la pièce."""
    from bank_retenue_sync.expenses import fees, journal

    nom = M.nom_remise(r["date"], None, r["reference"], BANQUE)
    if frappe.db.exists("Journal Entry", {"cheque_no": nom, "docstatus": ["<", 2]}):
        frappe.throw("Une écriture existe déjà pour cette remise. Vérifiez son rattachement.")
    doc = _fiche(r)
    doc.update(dict(controle=M.BON, nombre=len(pieces), a_signaler="", comptabilisation="", essais_automatiques=0,
                    **_frais(r["commission"], r["brut"])))
    origine = "Choix manuel" if manuel else "Somme unique"
    lignes = [{"account": BANK_ACCOUNT, "debit": r["brut"]}]
    for p in pieces:
        doc.append("transactions", {"date_achat": p["date"], "paiement": p["name"], "client": p["client"],
                                    "montant": p["montant"], "montant_erp": p["montant"], "etat": M.TROUVE_MONTANT,
                                    "remarque": origine + " sans relevé monétique. Date et montant de la caisse."})
        lignes.append({"account": attente, "credit": p["montant"]})
    if r.get("reprise"):
        doc.save(ignore_permissions=True)
    else:
        doc.insert(ignore_permissions=True)
    jour = fees.date_ecriture(r["date"])
    detail = f"{doc.name} — {origine} sans relevé monétique. Commission à part dans les frais Zitouna."
    detail += "\nPaiements dans l’ordre des lignes : " + ", ".join(p["name"] for p in pieces)
    je = journal.build_journal_entry(COMPANY, jour, lignes, remark=detail, cheque_no=doc.name, cheque_date=jour)
    je.insert(ignore_permissions=True)
    if journal._auto_submit_enabled():
        je.submit()
    frappe.db.set_value(M.DOCTYPE, doc.name, "ecriture", je.name)
    return {"remise": doc.name, "je": je.name, "soumise": je.docstatus == 1}


def alerter(doc):
    """Un avis durable par gestionnaire à l'ouverture de l'incident, dans la même transaction."""
    from bank_retenue_sync.bank.cartes import _destinataires

    message = frappe.utils.escape_html(f"{doc.name} — {doc.a_signaler}")
    doc.add_comment("Info", message)
    for user in _destinataires():
        try:
            frappe.get_doc({"doctype": "Notification Log", "for_user": user, "type": "Alert",
                            "subject": "Cartes Zitouna · " + message, "email_content": message,
                            "document_type": M.DOCTYPE, "document_name": doc.name}).insert(ignore_permissions=True)
        except Exception:
            # Un destinataire indisponible ne doit pas priver les autres de la trace.
            frappe.log_error(title=f"Cartes Zitouna · notification de {doc.name}", message=frappe.get_traceback())


def _passagere(exc):
    """Les refus métier (période fermée, validation…) demandent une intervention immédiate."""
    return (isinstance(exc, (frappe.QueryTimeoutError, frappe.QueryDeadlockError, TimeoutError, ConnectionError))
            or (exc.args and exc.args[0] in (1205, 1213, 2006, 2013))
            or "lock wait timeout" in str(exc).lower())


def _suite_echec(exc, precedents, action):
    """Zéro réserve la reprise à l'opérateur, y compris pour un refus dès le premier essai."""
    essais = int(precedents or 0) + 1 if _passagere(exc) else 0
    if 0 < essais < MAX_ESSAIS:
        suite = f"{action} différée (essai {essais}/{MAX_ESSAIS}), nouvel essai au prochain passage."
    else:
        limite = f" après {essais} essais" if essais else ""
        suite = (f"Annulation automatique impossible{limite}. Annulation à faire à la main."
                 if action == "Annulation" else f"Écriture refusée{limite}. Reprise manuelle.")
    return essais, f"{suite} {frappe.utils.strip_html(str(exc))[:300]}".strip()


def _choix_manuel(doc):
    return any((t.get("remarque") or "").startswith("Choix manuel") for t in doc.transactions)


def _reclasser(mouvements):
    from bank_retenue_sync.bank import classify

    contexte = classify.LinkContext(remises_tpe=fiches())
    registry.apply_classifications([classify.classify_one(m, contexte) for m in mouvements])


def _verifier_ecriture(doc, je):
    """Ne pas annuler une pièce étrangère ou modifiée, même si son nom a été lié à la fiche."""
    attente = M.compte_attente()
    attendus = [(BANK_ACCOUNT, millimes(doc.brut), 0)]
    attendus.extend((attente, 0, millimes(t.montant)) for t in doc.transactions)
    comptes = [(l.account, millimes(l.debit_in_account_currency), millimes(l.credit_in_account_currency))
               for l in je.accounts]
    if (not attente or je.company != COMPANY or je.cheque_no != doc.name or not doc.transactions
            or not (je.user_remark or "").startswith(doc.name + " — ")
            or Counter(comptes) != Counter(attendus)):
        frappe.throw("L’écriture ne correspond plus à la remise. Contrôlez-la en comptabilité.")


def defaire(nom, ecriture, *, statut_attendu=None, reclames=()):
    """Annuler la pièce entière. Aucun sous-total ne représente le crédit bancaire."""
    doc = frappe.get_doc(M.DOCTYPE, nom, for_update=True)
    if (doc.banque != BANQUE or not ecriture or doc.ecriture != ecriture
            or not set(reclames).issubset({t.paiement for t in doc.transactions})):
        frappe.throw("La remise a changé. Actualisez les cartes.")
    m = frappe.db.get_value(registry.DOCTYPE, doc.mouvement,
                            ["banque", "operation", "credit", "date", "reference", "document_name",
                             "ignore_manuel", "lien_manuel"], as_dict=True, for_update=True)
    if (not m or not rules.is_remise_tpe(m) or m.ignore_manuel or m.lien_manuel
            or m.document_name not in (None, "", nom, ecriture)
            or millimes(m.credit) != millimes(doc.brut) or _ref(m) != doc.remise):
        frappe.throw("Le crédit Zitouna a changé. Vérifiez son rattachement.")
    je = frappe.get_doc("Journal Entry", ecriture, for_update=True)
    if statut_attendu is not None and je.docstatus != statut_attendu:
        frappe.throw("L’état de l’écriture a changé. Actualisez les cartes.")
    if je.docstatus != 2:
        if reclames and je.get("clearance_date"):
            frappe.throw("L’écriture est déjà pointée en banque.")
        _verifier_ecriture(doc, je)
    raison = ("Le relevé BIAT réclame par autorisation " + ", ".join(sorted(reclames)) + "."
              if reclames else "Rapprochement défait à la main.")
    if reclames and _choix_manuel(doc):
        raison += " Vous aviez choisi ce paiement à la main."
    etat = "Brouillon retiré" if je.docstatus == 0 else "Écriture annulée"
    raison += f" {etat} ({ecriture}). Tous les paiements sont libérés. Rechoisissez la remise complète."
    doc.set("transactions", [])
    doc.update(dict(nombre=0, ecriture=None, controle=M.A_SIGNALER, a_signaler=raison, comptabilisation=etat,
                    essais_automatiques=0))
    doc.save(ignore_permissions=True)
    # Le mouvement a un lien dynamique vers l'écriture. Le déplacer sur la fiche
    # avant de retirer la pièce, dans la même transaction.
    _reclasser([dict(m, cle=doc.mouvement)])
    if je.docstatus == 1:
        je.cancel()
    elif je.docstatus == 0:
        frappe.delete_doc("Journal Entry", ecriture)
    if reclames and je.docstatus != 0:
        je.add_comment("Info", frappe.utils.escape_html(f"{nom} — {raison}"))
    return doc


def _retenir(reponse, raison, *, attendre=False):
    """Ne pas créer de deuxième affectation. Un blocage attend la libération effective."""
    reponse.update(paiement_retenu=reponse["paiement"] if attendre else None,
                   etat=M.INTROUVABLE, paiement=None, client="", montant_erp=0, remarque=raison)


def _preuve_incomplete(transaction, paiement, affectation):
    # La recherche BIAT par autorisation est volontairement plus large que
    # le droit d'annuler une écriture. Exiger aussi le montant de la remise.
    jours = M._jours(transaction.get("date_achat"), paiement.get("date"))
    montant = M._m(transaction.get("montant"))
    if not montant or any(abs(montant - M._m(v)) > M.TOLERANCE
                          for v in (paiement.get("montant"), affectation.montant)):
        return "montant différent"
    if jours is None or jours > M.FENETRE_PAIEMENT:
        return "date d’achat absente ou incompatible"
    return ""


def _refus_annulation(nom, exc, alertes):
    doc = frappe.get_doc(M.DOCTYPE, nom, for_update=True)
    essais, suite = _suite_echec(exc, doc.get("essais_automatiques"), "Annulation")
    raison = "La BIAT réclame ce paiement. "
    if _choix_manuel(doc):
        raison += "Vous aviez choisi ce paiement à la main. "
    raison += suite
    # Le refus ne change ni le verdict du rapprochement ni sa pièce comptable.
    doc.update(dict(controle=M.BON, a_signaler=raison, essais_automatiques=essais))
    doc.save(ignore_permissions=True)
    if essais <= 1 or essais >= MAX_ESSAIS:
        alertes.append(doc)
    return raison, 0 < essais < MAX_ESSAIS


def rendre_a_biat(transactions, paiements, pris, alertes):
    """Simuler le rapprochement BIAT en incluant les déductions Zitouna, sous verrou des paiements."""
    affectations = frappe.db.sql(
        """select t.paiement, t.montant, r.name, r.ecriture, r.a_signaler, r.essais_automatiques
           from `tabBRS Remise TPE Transaction` t
           join `tabBRS Remise TPE` r on r.name = t.parent where r.banque = %s
           and ifnull(t.paiement, '') != '' order by r.name for update""", (BANQUE,), as_dict=True)
    par_paiement = {a.paiement: a for a in affectations}
    # Avec deux terminaux, seule une autorisation non ambiguë donne un paiement.
    reponses = M.rapprocher_transactions(transactions, paiements, pris - par_paiement.keys(), deux_terminaux=True)
    demandes = defaultdict(set)
    caisse = {p["name"]: p for p in paiements}
    for t, reponse in zip(transactions, reponses):
        p = reponse["paiement"]
        if p in par_paiement:
            a = par_paiement[p]
            if motif := _preuve_incomplete(t, caisse[p], a):
                _retenir(reponse, "Même numéro d’autorisation qu’un paiement déjà rapproché à Zitouna, " + motif)
            elif a.a_signaler and not 0 < (a.essais_automatiques or 0) < MAX_ESSAIS:
                _retenir(reponse, f"Paiement retenu par la remise Zitouna {a.name}. {a.a_signaler}", attendre=True)
            else:
                demandes[a.name, a.ecriture].add(p)
    for (nom, je), noms in demandes.items():
        frappe.db.savepoint("retour_biat")
        try:
            alertes.append(defaire(nom, je, reclames=noms))
        except Exception as exc:
            # Une clôture peut interdire l'annulation. Le paiement reste pris jusqu'à sa résolution.
            frappe.db.rollback(save_point="retour_biat")
            frappe.log_error(title=f"Cartes Zitouna · annulation de {nom}", message=frappe.get_traceback())
            raison, retenter = _refus_annulation(nom, exc, alertes)
            for reponse in reponses:
                if reponse["paiement"] in noms:
                    _retenir(reponse, f"Paiement retenu par la remise Zitouna {nom}. {raison}", attendre=not retenter)
    # Ne pas refaire la recherche en masquant les paiements encore chez Zitouna.
    # Deux tickets de même autorisation doivent rester ambigus.
    return reponses


def traiter(cle=None, paiements=None):
    """Passage planifié ou choix explicite d'une remise. Ni commit, ni appel bancaire."""
    attente = M.compte_attente()
    out = {"ecritures": [], "a_verifier": 0}
    if not attente or not M.pret():
        if cle is not None:
            frappe.throw("Le compte d’attente des cartes doit être configuré.")
        return out
    mouvements, connues = _mouvements(), fiches()
    if cle is None:
        # Un débit peut arriver après le crédit. Il ne fait jamais repasser l'écriture.
        credits, frais = credits_et_frais(mouvements)
        for ref, lignes in credits.items():
            fiche = connues.get(lignes[0]["cle"])
            if not fiche or not ref or lignes[0].get("ignore_manuel") or lignes[0].get("lien_manuel"):
                continue
            commission = M._m(frais[ref][0]["debit"]) if len(lignes) == len(frais[ref]) == 1 else 0
            if commission != M._m(fiche.frais_preleves):
                frappe.db.set_value(M.DOCTYPE, fiche.name, _frais(commission, fiche.brut))
    propositions = a_rapprocher(mouvements, connues, paiements_libres(attente))
    modifies = set()
    for r in propositions:
        if cle is not None and r["cle"] != cle:
            continue
        pieces = selection(r, paiements if cle is not None else r["choix"])
        if not pieces:
            out["a_verifier"] += 1
            continue
        frappe.db.savepoint("remise_zitouna")
        try:
            if not _controler(r, pieces, attente):
                out["a_verifier"] += 1
                continue
            resultat = _enregistrer(r, pieces, attente, cle is not None)
        except Exception as exc:
            frappe.db.rollback(save_point="remise_zitouna")
            if cle is not None:
                raise
            frappe.log_error(title=f"Cartes Zitouna · écriture de {r['reference']}", message=frappe.get_traceback())
            essais, raison = _suite_echec(exc, r.get("essais"), "Écriture")
            doc = _fiche(r)
            doc.update(dict(controle=M.A_SIGNALER, nombre=0, a_signaler=raison, comptabilisation=raison,
                            essais_automatiques=essais))
            if r.get("reprise"):
                doc.save(ignore_permissions=True)
            else:
                doc.insert(ignore_permissions=True)
            if essais <= 1 or essais >= MAX_ESSAIS:
                alerter(doc)
            out.setdefault("alertes_cartes", []).append(f"{doc.name} — {raison}")
            out["a_verifier"] += 1
        else:
            out["ecritures"].append(resultat)
        modifies.add(r["cle"])
    if cle is not None and not out["ecritures"]:
        frappe.throw("Sélection invalide ou remise déjà traitée. Actualisez les cartes et vérifiez le total.")
    if modifies:
        _reclasser([m for m in mouvements if m["cle"] in modifies])
    return out
