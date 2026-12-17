"""Ce qui est PARTI chez le comptable, mois par mois, prouve par le contenu des ZIP envoyes.

Demande du proprietaire (17/12/2026) : « est-ce que je suis certain que les pieces comptables sont
envoyees, que je n'ai pas un truc ancien jamais envoye ? » — et un signal unique, visible des
l'ouverture du mois.

⚠️ « 0 RETARDATAIRE » NE PROUVAIT RIEN. Le controle d'avant (`retards.py`) cherchait les charges
SAISIES APRES la date d'envoi d'un mois marque « Envoyé ». Quatre angles morts, constates le
17/12/2026 sur la copie de la prod :

  · un mois jamais marque n'etait pas regarde du tout (juillet 2026) ;
  · avant le 27/11, la date d'envoi etait celle du CLIC, pas celle du ZIP : une charge saisie
    entre les deux n'etait ni dans le ZIP ni retardataire ;
  · les certificats de retenue et les factures de vente n'etaient pas surveilles — six
    certificats d'aout et de septembre, crees le 22/10, ne sont dans aucune archive ;
  · une piece rattachee a un dossier PAS ENCORE PARTI comptait deja comme envoyee.

⚠️ Une pièce est partie dans un ZIP envoyé ou par son impression complémentaire au journal. On ne
raisonne plus sur des dates, on lit le contenu : le manifeste du ZIP (charges, certificats,
retards, et depuis le 17/12 les factures de vente), ses PDF de factures, et pour l'archive de
juillet — d'avant le manifeste — son classeur des charges, rapproche par empreinte (la methode
est alors dite « approchee » a l'ecran).

Un ZIP « envoye », c'est : celui qu'un e-mail « Envoyer au comptable » a reellement fait partir
(BRS Envoi Comptable), ou, pour un mois marque « Envoyé » a la main, la derniere archive
constituee avant la date d'envoi.

⚠️ TOUT ICI EST PUR : NI FRAPPE, NI BASE. Le module recoit des listes et des dictionnaires deja
lus, il rend un bilan. C'est ce qui le rend testable sans site — comme `archive.py`.
"""
from __future__ import annotations

from collections import Counter

from bank_retenue_sync.facturation import archive as M_archive
from bank_retenue_sync.facturation import retards as M_retards

# Le premier mois dont une archive existe (20/08/2026, juillet). Avant, aucun ZIP ne permet de
# repondre : l'ecran le dit (« vérifié depuis juillet 2026 ») plutot que d'afficher un vert qui
# couvrirait aussi ce qu'on n'a pas pu lire.
DEBUT_CONTROLE = "2026-07"

PRECISION = 3
# Un ecart de moins d'un demi-millime n'est pas une piece modifiee : c'est un arrondi.
TOLERANCE_MONTANT = 0.0005

FAMILLE_CHARGE = "charge"
FAMILLE_CERTIFICAT = "certificat"
FAMILLE_FACTURE = "facture"

BLOC_RETENUES = "retenues"

# Ce qu'un mois est devenu, en cles stables : l'ecran les traduit.
MOIS_PARTI = "parti"                    # envoye, et tout y est
MOIS_EN_ATTENTE = "en_attente"          # envoye ; des retards partent avec un dossier pas encore envoye
MOIS_A_REGULARISER = "a_regulariser"    # envoye, mais des pieces manquent ou ont change
MOIS_A_ENVOYER = "a_envoyer"            # le dernier mois clos, pas encore envoye : le travail normal
MOIS_SANS_PREUVE = "sans_preuve"        # un mois plus ancien, jamais marque ni envoye par e-mail
MOIS_ARCHIVE_PERDUE = "archive_perdue"  # marque envoye, mais plus aucune archive pour le prouver

# Ce qu'une piece est devenue.
PIECE_MANQUANTE = "manquante"   # aucune preuve de remise
PIECE_MODIFIEE = "modifiee"     # partie, mais son montant a change depuis
PIECE_PREVUE = "prevue"         # rattachee a un dossier qui n'est pas encore parti
PIECE_DISPARUE = "disparue"     # partie, mais elle n'existe plus (annulee, supprimee)
PIECE_REFAITE = "refaite"       # absente du ZIP, mais l'ecriture qu'elle remplace y est
PIECE_HORS_DOSSIER = "hors_dossier"  # partie, toujours valide, mais sortie du dossier depuis

# Ce qui demande un geste d'abord, ce qui est pour information ensuite.
ORDRE_DES_ETATS = {PIECE_MANQUANTE: 0, PIECE_MODIFIEE: 1, PIECE_DISPARUE: 2, PIECE_PREVUE: 3,
                   PIECE_REFAITE: 4, PIECE_HORS_DOSSIER: 5}

METHODE_MANIFESTE = "manifeste"
METHODE_EMPREINTE = "empreinte"


# ------------------------------------------------------------------ petites regles


def cle(piece: dict) -> tuple:
    return (str(piece.get("document_type") or ""), str(piece.get("document_name") or ""))


def famille_du_bloc(bloc: str) -> str:
    """Le bloc « Retenues / Ventes » porte des certificats ; les deux autres, des charges."""
    return FAMILLE_CERTIFICAT if (bloc or "") == BLOC_RETENUES else FAMILLE_CHARGE


def _montant(valeur) -> float:
    try:
        return round(float(valeur or 0), PRECISION)
    except (TypeError, ValueError):
        return 0.0


def _horodatage(valeur) -> str:
    """Conserve les microsecondes de File.creation pour départager deux ZIP de la même seconde."""
    date, _, fraction = str(valeur or "").replace("T", " ").partition(".")
    return date + "." + fraction.ljust(6, "0") if date else ""


def empreinte(piece: dict) -> tuple:
    """(date, tiers, TTC) : ce qui rapproche une charge d'une ligne de classeur sans manifeste.

    La regle est celle de `archive.empreinte` — celle de « Comparer à une archive » : deux
    ecrans qui rapprochent la meme archive ne doivent pas conclure differemment."""
    return M_archive.empreinte(piece)


def mois_a_controler(dernier_clos: str, debut: str = DEBUT_CONTROLE) -> list:
    """Les mois de `debut` a `dernier_clos` inclus, du plus ancien au plus recent."""
    if not dernier_clos or dernier_clos < debut:
        return []
    out = []
    annee, numero = int(debut[:4]), int(debut[5:7])
    while True:
        m = "%04d-%02d" % (annee, numero)
        if m > dernier_clos:
            return out
        out.append(m)
        annee, numero = (annee + 1, 1) if numero == 12 else (annee, numero + 1)


def archive_du_marquage(archives: list, date_envoi) -> dict | None:
    """L'archive partie avec un mois marque « Envoyé » a la main : la derniere constituee AVANT.

    Depuis le 27/11/2026, « Marquer envoyé » date l'envoi a la creation de la derniere archive :
    l'egalite est donc le cas normal. Avant, c'etait l'instant du clic — la derniere archive
    anterieure reste alors la meilleure reponse. Aucune archive avant : None (« archive perdue »).
    """
    limite = _horodatage(date_envoi)
    if not limite:
        return None
    candidates = [a for a in archives or [] if a.get("creation") and _horodatage(a["creation"]) <= limite]
    if not candidates:
        return None
    return max(candidates, key=lambda a: _horodatage(a.get("creation")))


def facture_dans_les_pdf(prefixe: str, pdfs) -> bool:
    """« FAC-10-2026-02468 - » est-il le debut d'un des PDF du ZIP ? Le client suit le tiret."""
    return bool(prefixe) and any(str(n).startswith(prefixe) and str(n).lower().endswith(".pdf")
                                 for n in pdfs or ())


# ------------------------------------------------------------------ le bilan


def _partis(envois: dict, contenus: dict, complements) -> dict:
    """{ cle -> ce qui est parti } sur TOUS les ZIP envoyes, retards compris.

    Une charge de juillet rattrapee par le dossier d'aout est partie — dans le ZIP d'aout. On
    ne cherche donc pas une piece dans le seul ZIP de son mois : on cherche dans tous. En cas de
    plusieurs envois, c'est le plus recent qui fait foi pour le montant.
    """
    partis = {}
    ordre = []
    for mois, envoi in (envois or {}).items():
        for nom in envoi.get("archives") or []:
            c = (contenus or {}).get(nom)
            if c and c.get("methode") == METHODE_MANIFESTE:
                ordre.append((_horodatage(c.get("creation")), mois, nom, c))
    for creation, mois, nom, c in sorted(ordre, key=lambda x: x[0]):
        for e in entrees(c):
            # Le manifeste est écrit avant le rendu des PDF (optionnel et faillible).
            if e.get("document_type") == "Sales Invoice" and not facture_dans_les_pdf(
                    (e.get("nom") or "") + " - ", c.get("pdfs")):
                continue
            partis[cle(e)] = {"mois_dossier": mois, "archive": nom, "ttc": _montant(e.get("ttc")),
                              "nom": e.get("nom"), "entree": e, "creation": creation}
    for e in complements:
        k = cle(e)
        creation = _horodatage(e.get("creation"))
        if k in partis and partis[k]["creation"] > creation:
            continue
        # Le mois de la page ne porte pas ces pièces. Une annulation concerne le mois de la pièce.
        partis[k] = {"mois_dossier": e["mois_piece"], "archive": None, "creation": creation,
                     "ttc": _montant(e["ttc"]) if e.get("ttc") is not None else None,
                     "nom": e.get("reference"), "entree": e}
    return partis


def entrees(contenu: dict):
    for groupe in ("charges", "retards", "factures"):
        yield from contenu.get(groupe) or ()


def _ligne(piece: dict, etat: str, **extra) -> dict:
    out = {
        "etat": etat,
        "famille": piece.get("famille") or FAMILLE_CHARGE,
        "document_type": piece.get("document_type") or "",
        "document_name": piece.get("document_name") or "",
        "date": str(piece.get("date") or "")[:10],
        "tiers": piece.get("tiers") or "",
        "reference": piece.get("reference") or "",
        "ttc": _montant(piece.get("ttc")),
    }
    out.update(extra)
    return out


def _apparier_les_refaites(lignes: list, actuelles: dict, partis: dict) -> list:
    """Une ecriture annulee (ou supprimee) puis refaite apres l'envoi : UNE ligne, pas deux.

    Constate le 17/12/2026 : les leasings d'aout et septembre annules et recrees le 30/10 sur un
    autre compte, les factures Aramex supprimees puis ressaisies. La nouvelle piece n'est dans
    aucun ZIP, l'ancienne n'existe plus ; mais le comptable a recu l'ancienne — meme type, meme
    date, meme montant et même référence ou justificatif, comme dans le vivier des retards.
    Les compter comme « jamais partie » + « disparue » enverrait rattraper
    une charge qu'il a deja. On les apparie, une a une, et la ligne le dit : « refaite, partie
    sous X ». Ce n'est pas rien pour autant — la contrepartie a pu changer : l'ecran la montre.
    """
    disparues = [l for l in lignes if l["etat"] == PIECE_DISPARUE]
    prises = set()
    out = []
    for l in lignes:
        if l["etat"] != PIECE_MANQUANTE or l["famille"] != FAMILLE_CHARGE:
            continue
        for i, d in enumerate(disparues):
            if i in prises or d["document_type"] != l["document_type"] or d["date"] != l["date"] \
                    or abs(d["ttc"] - l["ttc"]) > TOLERANCE_MONTANT:
                continue
            # Un nom de scan générique peut être commun à deux fournisseurs distincts.
            if l["document_type"] == "Purchase Invoice" and d["tiers"] != l["tiers"]:
                continue
            if not M_retards.deja_remise(actuelles[cle(l)], [partis[cle(d)]["entree"]]):
                continue
            prises.add(i)
            l["etat"] = PIECE_REFAITE
            l["remplace"] = d["document_name"]
            break
    retirees = {id(d) for i, d in enumerate(disparues) if i in prises}
    for l in lignes:
        if id(l) not in retirees:
            out.append(l)
    return out


def bilan(mois_controles: list, pieces: dict, envois: dict, contenus: dict,
          rattachements: dict | None = None, statuts: dict | None = None, complements=()) -> dict:
    """Mois par mois, ce qui est parti, ce qui manque, ce qui a change. Fonction pure.

    `mois_controles` : du plus ancien au plus recent ; le dernier est le dernier mois clos.
    `pieces`         : { mois -> [piece] } telles qu'aujourd'hui — famille, document_type,
                       document_name, date, tiers, reference, ttc, et pour une facture
                       `prefixe_pdf` (« FAC-10-2026-02468 - »).
    `envois`         : { mois -> {"archives": [nom], "preuve": …, "date_envoi": …} }, SEULEMENT
                       les mois partis (e-mail reel ou marquage a la main).
    `contenus`       : { nom d'archive -> {"methode", "creation", "charges", "retards",
                       "factures", "pdfs"} } — ce que le ZIP porte vraiment.
    `rattachements`  : { cle -> mois du dossier qui la porte } (table des retardataires).
    `complements`    : impressions figées des envois acceptés ou simulés, avec ou sans ZIP.
    `statuts`        : { cle -> docstatus } des pieces parties qu'on ne retrouve plus dans aucun
                       mois (None = supprimee). Une piece toujours validee (1) n'a pas disparu :
                       elle est SORTIE DU DOSSIER (une regle d'exclusion posee depuis l'envoi).
    """
    statuts = statuts or {}
    rattachements = rattachements or {}
    envois = envois or {}
    partis = _partis(envois, contenus, complements)
    cles_du_jour = {cle(p) for liste in (pieces or {}).values() for p in liste}

    resultat_mois = []
    for i, mois in enumerate(mois_controles or []):
        du_jour = (pieces or {}).get(mois) or []
        envoi = envois.get(mois)
        base = {"mois": mois, "nb_pieces": len(du_jour), "lignes": [], "methode": None,
                "preuve": (envoi or {}).get("preuve"), "date_envoi": (envoi or {}).get("date_envoi"),
                "archive_du": (envoi or {}).get("archive_du"),
                "archives": list((envoi or {}).get("archives") or [])}

        if not envoi:
            dernier = i == len(mois_controles) - 1
            resultat_mois.append(dict(base, statut=MOIS_A_ENVOYER if dernier else MOIS_SANS_PREUVE))
            continue

        archives = [contenus[n] for n in base["archives"] if n in (contenus or {})]
        if not archives or len(archives) != len(base["archives"]):
            resultat_mois.append(dict(base, statut=MOIS_ARCHIVE_PERDUE))
            continue

        approchee = any(c.get("methode") != METHODE_MANIFESTE for c in archives)
        base["methode"] = METHODE_EMPREINTE if approchee else METHODE_MANIFESTE
        # Le repli des archives sans manifeste : un multi-ensemble d'empreintes, consomme une a
        # une — deux depenses du meme jour, du meme tiers et du meme montant sont deux lignes.
        reste = Counter(empreinte(e) for c in archives if c.get("methode") != METHODE_MANIFESTE
                        for e in c.get("charges") or [])
        pdfs = set()
        for c in archives:
            # Seuls les anciens ZIP ne donnent pas l'identifiant ERPNext de la facture.
            if not c.get("factures"):
                pdfs |= set(c.get("pdfs") or ())

        lignes = []
        for p in du_jour:
            k = cle(p)
            famille = p.get("famille") or FAMILLE_CHARGE
            parti = partis.get(k)
            if parti:
                if parti["ttc"] is None:
                    continue
                ecart = round(_montant(p.get("ttc")) - parti["ttc"], PRECISION)
                numero_change = famille == FAMILLE_FACTURE and parti["nom"] != p.get("reference")
                if abs(ecart) > TOLERANCE_MONTANT or numero_change:
                    lignes.append(_ligne(p, PIECE_MODIFIEE, ttc_envoye=parti["ttc"],
                                         numero_envoye=parti["nom"] if numero_change else None,
                                         ecart=ecart, mois_dossier=parti["mois_dossier"]))
                continue
            if famille == FAMILLE_FACTURE:
                if facture_dans_les_pdf(p.get("prefixe_pdf"), pdfs):
                    continue
            elif reste[empreinte(p)] > 0:
                reste[empreinte(p)] -= 1
                continue
            porteur = rattachements.get(k)
            if porteur and porteur not in envois:
                lignes.append(_ligne(p, PIECE_PREVUE, mois_dossier=porteur))
            else:
                lignes.append(_ligne(p, PIECE_MANQUANTE, mois_dossier=porteur))

        # Ce qui est parti dans le ZIP de ce mois et n'existe plus nulle part aujourd'hui : une
        # piece annulee ou supprimee apres l'envoi. Le comptable l'a, la comptabilite ne l'a
        # plus. Une piece seulement redatee dans un autre mois n'est pas disparue : elle est
        # dans `cles_du_jour`, et son nouveau mois la juge.
        # Une pièce rattrapée puis renvoyée n'est comptée qu'une fois, à sa dernière remise.
        for k, parti in partis.items():
            if parti["mois_dossier"] != mois or k in cles_du_jour or parti["ttc"] is None:
                continue
            e = parti["entree"]
            etat = PIECE_HORS_DOSSIER if statuts.get(k) == 1 else PIECE_DISPARUE
            lignes.append(_ligne(dict(e, famille=e.get("famille") or (
                FAMILLE_FACTURE if e.get("document_type") == "Sales Invoice"
                else FAMILLE_CERTIFICAT if e.get("document_type") == "Payment Entry"
                else famille_du_bloc(e.get("bloc")))), etat))

        lignes = _apparier_les_refaites(lignes, {cle(p): p for p in du_jour}, partis)
        lignes.sort(key=lambda l: ORDRE_DES_ETATS.get(l["etat"], 9))

        a_regulariser = [l for l in lignes if l["etat"] in (PIECE_MANQUANTE, PIECE_MODIFIEE,
                                                             PIECE_DISPARUE)]
        en_attente = [l for l in lignes if l["etat"] == PIECE_PREVUE]
        statut = MOIS_A_REGULARISER if a_regulariser else (MOIS_EN_ATTENTE if en_attente
                                                           else MOIS_PARTI)
        resultat_mois.append(dict(base, lignes=lignes, statut=statut))

    return _resumer(resultat_mois)


def _resumer(resultat_mois: list) -> dict:
    """Le verdict d'ensemble : un chiffre, un mot — le detail reste dans `mois`."""
    compte = Counter()
    for m in resultat_mois:
        for l in m["lignes"]:
            compte[l["etat"]] += 1
            compte["%s:%s" % (l["etat"], l["famille"])] += 1
        m["compte"] = dict(Counter(l["etat"] for l in m["lignes"]))

    a_verifier = [m["mois"] for m in resultat_mois
                  if m["statut"] in (MOIS_SANS_PREUVE, MOIS_ARCHIVE_PERDUE)]
    a_envoyer = [m["mois"] for m in resultat_mois if m["statut"] == MOIS_A_ENVOYER]
    a_regulariser = compte[PIECE_MANQUANTE] + compte[PIECE_MODIFIEE] + compte[PIECE_DISPARUE]

    # Le dernier mois jusqu'auquel TOUT est parti, sans trou avant lui. Un mois sans preuve en
    # tete interdit de dire « tout est parti jusqu'a octobre » : on ne le sait pas pour juillet.
    # Un mois dont des retards attendent le prochain dossier n'est pas encore « tout parti » non
    # plus — mais ce n'est pas une anomalie : `vert` reste vrai, l'ecran dit « prevues ».
    tout_parti_jusqua = None
    for m in resultat_mois:
        if m["statut"] != MOIS_PARTI:
            break
        tout_parti_jusqua = m["mois"]

    return {
        "debut": resultat_mois[0]["mois"] if resultat_mois else DEBUT_CONTROLE,
        "mois": resultat_mois,
        "nb_a_regulariser": a_regulariser,
        "nb_manquantes": compte[PIECE_MANQUANTE],
        "nb_modifiees": compte[PIECE_MODIFIEE],
        "nb_disparues": compte[PIECE_DISPARUE],
        "nb_prevues": compte[PIECE_PREVUE],
        # Pour information : le comptable a l'ancienne version, ou une piece sortie du dossier.
        "nb_refaites": compte[PIECE_REFAITE],
        "nb_hors_dossier": compte[PIECE_HORS_DOSSIER],
        "par_famille": {f: compte["%s:%s" % (PIECE_MANQUANTE, f)] + compte["%s:%s" % (PIECE_MODIFIEE, f)]
                        + compte["%s:%s" % (PIECE_DISPARUE, f)]
                        for f in (FAMILLE_CHARGE, FAMILLE_CERTIFICAT, FAMILLE_FACTURE)},
        "mois_a_verifier": a_verifier,
        "mois_a_envoyer": a_envoyer,
        "tout_parti_jusqua": tout_parti_jusqua,
        "vert": not a_regulariser and not a_verifier,
    }
