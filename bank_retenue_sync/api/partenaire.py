"""API de la page « Economiq Aqua Solution ».

L'onglet vivait dans « Facturation mensuelle », ou il n'avait pas sa place : le dossier mensuel
est une remise au comptable, le compte du partenaire est une relation commerciale qui se suit
toute l'annee. Les deux se consultent a des moments differents, par des gestes differents.

⚠️ AUCUNE METHODE DE CE MODULE N'ECRIT. L'ecriture de journal du bilan et la saisie de paiement —
celle qui annule des Payment Entry validees — restent a porter, et auront leur propre ecran.
"""
from __future__ import annotations

import frappe

from bank_retenue_sync.facturation import periode
from bank_retenue_sync.partenaire import economiq as M_economiq

ROLES_LECTURE = ["System Manager", "Accounts Manager", "Accounts User"]


def _guard():
    frappe.only_for(ROLES_LECTURE)


@frappe.whitelist()
def get_contexte() -> dict:
    """Les mois offerts et celui propose par defaut."""
    _guard()
    mois = periode.normaliser(None)
    return {"mois": mois, "libelle": periode.libelle(mois),
            "mois_offerts": periode.derniers(24)}


@frappe.whitelist()
def get_tableau(mois=None) -> dict:
    _guard()
    return M_economiq.tableau(mois)


@frappe.whitelist()
def get_controle_bl() -> dict:
    """Ventes realisees par Economiq depuis juillet 2026 : BL de main d'oeuvre seulement ?"""
    _guard()
    from bank_retenue_sync.partenaire import controle_bl

    return controle_bl.controle()


@frappe.whitelist()
def get_analyse_compte() -> dict:
    """Le compte « Economiq Aqua Solution - A&S » rapproche du bilan, avec sa projection.

    Repond a « une fois les ecritures de bilan passees, le compte revient-il a zero ? » —
    et sinon, commande par commande, pourquoi. Lecture seule.
    """
    _guard()
    from bank_retenue_sync.partenaire import compte, dette

    out = compte.analyse()
    # Pour la boite « Solder ces écarts » : le compte proposé et le réglage de validation.
    out.update({"compte_perte": compte.COMPTE_PERTE, "auto_validation": dette.auto_validation()})
    return out


ROLES_ECRITURE = ["System Manager", "Accounts Manager"]


@frappe.whitelist()
def regulariser_ecarts(lignes=None, compte=None, date=None, valider=None) -> dict:
    """Solde des écarts du compte Economiq en charge (« Perte de non paiement » par défaut).

    `lignes` : [{sales_order, montant}], choisies à l'écran parmi les écarts restants. Le
    montant est revérifié contre l'analyse du moment avant d'écrire.
    """
    _guard_ecriture()
    from bank_retenue_sync.partenaire import compte as M_compte

    if isinstance(lignes, str):
        lignes = frappe.parse_json(lignes)
    return M_compte.regulariser(lignes or [], compte=compte, date=date, valider=valider)


def _guard_ecriture():
    frappe.only_for(ROLES_ECRITURE)


@frappe.whitelist()
def enregistrer(mois=None, charges=None, valide=0) -> dict:
    """Enregistre les charges libres et l'ajustement du mois, et recalcule l'echeancier.

    ⚠️ AUCUNE ECRITURE COMPTABLE ICI NON PLUS. On ne touche qu'a l'historique du partenaire :
    ce qu'il doit, comment c'est etale. Le passage en comptabilite est un geste separe.
    """
    _guard_ecriture()
    from bank_retenue_sync.partenaire import historique

    if isinstance(charges, str):
        charges = frappe.parse_json(charges)
    tableau = M_economiq.tableau(mois)
    if not tableau.get("disponible"):
        frappe.throw(tableau.get("message") or "Bilan indisponible.")

    # ⚠️ L'AJUSTEMENT VIENT DE L'ECRITURE QUAND ELLE EXISTE, JAMAIS DE L'ECRAN. `tableau` l'a
    # deja resolu ; on se contente de tracer d'ou il sort, pour que le mois enregistre pointe
    # sur la piece qui l'a fixe.
    piece = tableau.get("ecriture") or {}
    base = (M_economiq.base_dette(tableau["commandes"])
            if tableau.get("base_sur_dette") else tableau)
    total_commandes = (sum(c["total"] for c in tableau["commandes"])
                       if tableau.get("base_sur_dette") else tableau["total_commandes"])
    return historique.enregistrer(mois, tableau["bilan"], charges or [],
                                  total_commandes=total_commandes,
                                  valide=bool(frappe.utils.cint(valide)),
                                  ajustement_impose=piece.get("ajustement"),
                                  journal_entry=piece.get("journal_entry"), base=base)


@frappe.whitelist()
def get_consolide(mois=None) -> dict:
    """Le solde consolide inter-mois : ce que le partenaire doit, echeance par echeance.

    ⚠️ LES REGLEMENTS NE SE POINTENT PAS, ILS SE LISENT. Les Payment Entry encaissees depuis
    l'ancrage sont imputees ici, de l'echeance la plus ancienne a la plus recente. Stocker un
    pointage a cote des pieces creerait une seconde comptabilite qui divergerait au premier
    reglement saisi directement dans ERPNext.

    `mois` : le mois affiche. S'il n'est pas encore enregistre, `projection` dit ce que le
    consolide deviendrait a son enregistrement — sans rien ecrire. C'est la reponse a « ou va
    le report de ce mois ? » : octobre 2026, sans commande, reportait 425,070 que le consolide
    affiche ne montrait nulle part.
    """
    _guard()
    from bank_retenue_sync.partenaire import amorce, echeancier, encaissements, historique

    tableau = M_economiq.tableau(mois) if mois else None
    enregistres, projete = historique.pour_le_consolide(tableau)
    versements = encaissements.recus(amorce.DEPUIS)
    # L'argent recu pour une commande d'un mois pas encore enregistre reste de cote (10/12/2026).
    dernier = enregistres[-1]["mois"] if enregistres else None
    attente = M_economiq.en_attente(dernier) if dernier else {}
    jour = frappe.utils.today()
    try:
        base = echeancier.etat(enregistres, versements, attente, jour)
    except echeancier.BaseDetteInvalide as exc:
        frappe.throw(str(exc))
    out = {
        "mois_enregistres": [m["mois"] for m in enregistres],
        # Le releve (10/12/2026) : une echeance par date, dette bilan comprise ; le reste ou le
        # trop-paye d'une echeance passe a la suivante. Cf. `echeancier.relever`.
        "lignes": base["releve"],
        # Chaque reglement entier et ce qu'il a paye ; les parts mises de cote.
        "reglements": base["reglements"],
        "en_attente": base["reglements_en_attente"],
        "depuis": amorce.DEPUIS,
        "versements": versements,
        "dettes": encaissements.dettes(amorce.DEPUIS),
        "excedent": base["excedent"],
        "total": base["total"],
        "reste": base["reste"],
        "paye": base["paye"],
        # Achats et dette bilan, separement : l'ecran ne les fond pas dans un seul reste du.
        "par_nature": base["par_nature"],
    }
    if projete:
        try:
            apres = echeancier.etat(enregistres + [projete], versements,
                                    M_economiq.en_attente(projete["mois"]), jour)
        except echeancier.BaseDetteInvalide as exc:
            frappe.throw(str(exc))
        changes = echeancier.changements(base["releve"], apres["releve"])
        if changes or abs(apres["excedent"] - base["excedent"]) > 0.0005:
            out["projection"] = {
                "mois": projete["mois"], "libelle": projete["libelle"],
                "ajustement": projete["ajustement"], "report": projete["report"],
                "total": apres["total"], "reste": apres["reste"], "paye": apres["paye"],
                "excedent": apres["excedent"], "changements": changes}
    return out


@frappe.whitelist()
def apercu_rapport(mois=None) -> dict:
    """Le rapport du mois SANS appeler OpenAI et SANS rien poser. Pour le relire avant.

    Les chiffres y sont deja definitifs — ils viennent du meme calcul que l'ecran. Seules les
    phrases de commentaire sont les phrases deterministes, pas celles du modele.
    """
    _guard()
    from bank_retenue_sync.partenaire import rapport

    d = rapport.donnees(mois)
    # `markdown` est ce qui PARTIRA chez le partenaire (version courte) ; `markdown_detaille` est
    # le justificatif complet, replie a l'ecran. Montrer le long en apercu et poser le court
    # aurait ete le pire des deux : on relit un texte qui n'est pas celui qu'on envoie.
    texte = rapport.rendre_court(d)
    detaille = rapport.rendre(d)
    return {"mois": d["mois"], "libelle": d["libelle"], "client": rapport.CLIENT,
            "enregistre": d["enregistre"], "markdown": texte, "html": rapport.en_html(texte),
            "markdown_detaille": detaille, "html_detaille": rapport.en_html(detaille),
            "commentaire_existant": rapport.commentaire_existant(d["mois"])}


@frappe.whitelist()
def generer_rapport(mois=None) -> dict:
    """Fait rediger le rapport du mois par OpenAI et le pose en commentaire sur la fiche client.

    ⚠️ SEULES LES PHRASES VIENNENT DU MODELE. Tous les montants sont rendus depuis les donnees du
    mois, et une phrase citant un nombre absent de ces donnees est rejetee au profit de la phrase
    deterministe. Ce rapport part chez le partenaire : un chiffre invente y serait une facture
    fausse.

    ⚠️ ECRIT UN COMMENTAIRE, RIEN D'AUTRE. Ni piece comptable, ni echeance, ni historique. Le
    regenerer remplace le rapport du meme mois plutot que d'en empiler un second.
    """
    _guard_ecriture()
    from bank_retenue_sync.partenaire import rapport

    return rapport.generer(mois)


@frappe.whitelist()
def preparer_ecriture(mois=None) -> dict:
    """Les cinq lignes proposees pour l'ecriture de bilan du mois. N'ecrit rien."""
    _guard_ecriture()
    from bank_retenue_sync.partenaire import ecriture

    return ecriture.proposer(mois)


@frappe.whitelist()
def creer_ecriture(mois=None, benefice_aqua=0, achats_partenaire=0, ventes_partenaire=0,
                   charges=None, repartition=None, force=0) -> dict:
    """Pose le BROUILLON d'ecriture de bilan, puis reprend le mois sur son ajustement.

    ⚠️ RIEN N'EST SOUMIS. Le brouillon attend une relecture dans ERPNext : deux de ses lignes
    reposent sur des prix d'achat absents de la base. Le mois n'est reenregistre qu'apres la
    soumission, quand `ecriture.lire` retrouve la piece — c'est la soumission qui fait foi, pas
    la creation.
    """
    _guard_ecriture()
    from bank_retenue_sync.partenaire import ecriture

    if isinstance(charges, str):
        charges = frappe.parse_json(charges)
    if isinstance(repartition, str):
        repartition = frappe.parse_json(repartition)
    return ecriture.creer(mois, benefice_aqua, achats_partenaire, ventes_partenaire,
                          charges or [], repartition=repartition or [], force=force)


@frappe.whitelist()
def get_plan_liberation(mois=None, ajustement=0) -> dict:
    """Ce que la libération détruirait, sans rien détruire. Le dry-run du bouton."""
    _guard_ecriture()
    from bank_retenue_sync.partenaire import dette

    return dette.plan(mois, frappe.utils.flt(ajustement))


@frappe.whitelist()
def set_auto_validation(actif=0) -> dict:
    """Le réglage d'auto-validation de l'écriture et des pièces de dette recréées."""
    _guard_ecriture()
    from bank_retenue_sync.partenaire import dette

    return {"auto_validation": dette.definir_auto_validation(actif)}


@frappe.whitelist()
def executer_ecriture(mois=None, benefice_aqua=0, achats_partenaire=0, ventes_partenaire=0,
                      charges=None, liberer=0, force=0) -> dict:
    """Libère les dettes, pose l'écriture, recrée le reste de dette. IRRÉVERSIBLE.

    ⚠️ CETTE METHODE SUPPRIME DES PIECES VALIDEES. Elle n'est appelee que derriere une
    confirmation qui liste nommement chaque piece concernee ; l'appeler autrement detruirait
    des ecritures comptables sans que personne les ait vues.
    """
    _guard_ecriture()
    from bank_retenue_sync.partenaire import ecriture

    if isinstance(charges, str):
        charges = frappe.parse_json(charges)
    return ecriture.executer(mois, benefice_aqua, achats_partenaire, ventes_partenaire,
                             charges or [], liberer=liberer, force=force)


@frappe.whitelist()
def preparer_paiement(montant=0, date=None) -> dict:
    """L'affectation qu'aurait un règlement de ce montant. N'écrit rien."""
    _guard_ecriture()
    from bank_retenue_sync.partenaire import paiement

    return paiement.proposer(frappe.utils.flt(montant), date)


@frappe.whitelist()
def creer_paiement(montant=0, date=None, mode=None, compte=None, reference=None,
                   valider=None, empreinte=None) -> dict:
    """Crée la Payment Entry du règlement reçu et l'affecte aux commandes ouvertes.

    ⚠️ LE CONSOLIDÉ N'EST PAS MIS A JOUR ICI. Il relit les pièces à chaque affichage : la
    nouvelle Payment Entry s'y imputera d'elle-même au prochain chargement. Écrire aussi un
    pointage créerait une seconde vérité qui divergerait à la première saisie faite dans ERPNext.

    `empreinte` : celle rendue par `preparer_paiement`, c'est-à-dire le plan que l'utilisateur a
    vu et confirmé nommément. Sans elle, on détruirait des pièces de dette que personne n'a
    approuvées si la base a bougé entre l'aperçu et le clic.
    """
    _guard_ecriture()
    from bank_retenue_sync.partenaire import paiement

    return paiement.creer(frappe.utils.flt(montant), date, mode, compte, reference, valider,
                          empreinte_attendue=empreinte)
