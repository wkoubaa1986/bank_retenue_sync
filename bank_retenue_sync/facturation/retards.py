"""Le rattrapage des charges en retard : qu'est-ce qu'une « retardataire », et où la ranger.

Une charge est SAISIE le mois M mais COMPTABILISÉE le mois M-1. Quand M-1 a déjà été envoyé au
comptable, cette charge est partie APRÈS l'envoi — elle manque au dossier de M-1, et rien ne la
signale. C'est ce trou que ce module détecte : une charge dont le mois de comptabilisation est
déjà « envoyé » mais dont la date de saisie (`creation`) est POSTÉRIEURE à cet envoi.

⚠️ TOUT ICI EST PUR : NI FRAPPE, NI BASE. Ces fonctions portent la règle — creation vs date
d'envoi, exclusion des déjà rattachées, regroupement par mois d'origine — et rien d'autre. Les
lectures (quelles charges, quels envois, quelles pièces) vivent dans `charges.py` et `cloture.py`
qui appellent ces fonctions sur des données déjà lues. C'est ce qui les rend testables sans site.

⚠️ ON REGARDE `creation`, PAS `modified`. Une charge modifiée après l'envoi n'est PAS une
retardataire : elle était déjà dans le dossier, seule sa correction est postérieure. Ce qui nous
intéresse, c'est la pièce ENTRÉE trop tard — celle que le comptable n'a jamais vue.
"""
from __future__ import annotations

from datetime import datetime

PRECISION = 3

# Les motifs de refus d'un rattachement, en clés stables : le module reste pur (pas de `_()`),
# c'est l'appelant qui les traduit en phrases. Un test qui porte sur une clé ne casse pas parce
# qu'on a reformulé un message.
REFUS_ORIGINE_INCONNUE = "origine_inconnue"
REFUS_PAS_ANTERIEUR = "pas_anterieur"
REFUS_MOIS_NON_ENVOYE = "mois_non_envoye"
REFUS_SAISIE_AVANT_ENVOI = "saisie_avant_envoi"


def cle_voucher(document_type: str, document_name: str) -> str:
    """L'identité d'une pièce, stable d'un appel à l'autre : « Purchase Invoice|ACC-PINV-… »."""
    return "%s|%s" % (document_type or "", document_name or "")


def _as_datetime(valeur) -> datetime | None:
    """Un `datetime` quel que soit ce qu'on reçoit : objet, chaîne ISO, ou rien.

    Frappe rend le plus souvent des `datetime`, mais un état relu du cache ou passé en test peut
    arriver en chaîne. On ne devine pas un format exotique : on tente l'ISO, puis les deux formes
    que le framework écrit, sinon on rend None — et une comparaison contre None se traite en amont.
    """
    if valeur is None or valeur == "":
        return None
    if isinstance(valeur, datetime):
        return valeur
    texte = str(valeur).strip()
    try:
        return datetime.fromisoformat(texte)
    except ValueError:
        pass
    for forme in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(texte, forme)
        except ValueError:
            continue
    return None


def est_en_retard(creation, date_envoi) -> bool:
    """La charge a-t-elle été saisie APRÈS l'envoi de son mois ? Fonction pure.

    Sans date de saisie ou sans date d'envoi lisibles, on répond NON : mieux vaut manquer une
    retardataire douteuse que d'en inventer une sur une donnée qu'on ne sait pas lire.
    """
    c, e = _as_datetime(creation), _as_datetime(date_envoi)
    if c is None or e is None:
        return False
    return c > e


def detecter_retardataires(candidats: list[dict], envois: dict, rattachees) -> list[dict]:
    """Parmi les charges candidates, celles qui sont vraiment des retardataires. Fonction pure.

    · `candidats` : lignes de charge, chacune portant au moins `document_type`, `document_name`,
      `mois_origine` (« YYYY-MM ») et `creation`.
    · `envois` : { mois -> date d'envoi } des mois DÉJÀ marqués envoyés. Un mois absent = pas
      encore envoyé, donc ses charges tardives ne sont pas encore un manque.
    · `rattachees` : ensemble des clés de pièces déjà rattachées à UN dossier, quel qu'il soit —
      une charge déjà rattrapée ailleurs ne doit pas ressurgir.

    L'ordre d'entrée est conservé : c'est au lecteur (l'écran, le ZIP) de trier.
    """
    deja = set(rattachees or ())
    out = []
    for c in candidats:
        mois = c.get("mois_origine")
        envoi = envois.get(mois) if mois else None
        if not envoi:
            continue
        if not est_en_retard(c.get("creation"), envoi):
            continue
        if cle_voucher(c.get("document_type"), c.get("document_name")) in deja:
            continue
        out.append(c)
    return out


def raison_de_refus(origine, mois, envoi, creation, manuel: bool = False) -> str | None:
    """Pourquoi cette pièce ne peut PAS être rattachée au dossier de `mois` — None si elle peut.

    La règle qui protège du double comptage, en trois conditions lues dans cet ordre :

      · le mois d'origine doit être STRICTEMENT antérieur au mois porteur. Rattacher une charge à
        son propre mois — ou à un mois plus ancien — la ferait sortir dans les deux dossiers ;
      · ce mois d'origine doit déjà être envoyé. Sinon il n'y a rien à rattraper : la charge
        partira normalement avec le dossier de son mois ;
      · la pièce doit avoir été saisie APRÈS cet envoi. Sinon elle était déjà dans le dossier.

    ⚠️ `manuel=True` NE GARDE QUE LA PREMIÈRE CONDITION, ET C'EST VOULU. Les deux autres décrivent
    la DÉTECTION automatique — « cette pièce manque au comptable sans que personne l'ait remarqué ».
    Un rattrapage choisi à la main répond à un autre besoin : une facture d'un mois jamais marqué
    envoyé, ou saisie avant l'envoi mais absente de l'archive remise, n'est pas une candidate
    automatique et reste pourtant à joindre au mois courant. Seule la chronologie n'est pas
    négociable : elle seule protège du double comptage, puisque le sous-bloc « Retards » du mois
    porteur ne compte le montant nulle part ailleurs.

    Fonction pure : elle décide, elle ne lit rien. `envoi` et `creation` sont fournis par
    l'appelant, qui seul sait où les chercher.
    """
    if not origine or not mois:
        return REFUS_ORIGINE_INCONNUE
    # Comparaison de clés « YYYY-MM » : l'ordre lexicographique EST l'ordre chronologique.
    if origine >= mois:
        return REFUS_PAS_ANTERIEUR
    if manuel:
        return None
    if not envoi:
        return REFUS_MOIS_NON_ENVOYE
    if not est_en_retard(creation, envoi):
        return REFUS_SAISIE_AVANT_ENVOI
    return None


def mois_suivant(mois: str) -> str:
    """« 2026-12 » -> « 2027-01 ». Fonction pure."""
    annee, m = int(mois[:4]), int(mois[5:7])
    return "%04d-%02d" % ((annee + 1, 1) if m == 12 else (annee, m + 1))


def prochain_dossier(origine: str, envoyes, mois_courant: str) -> str | None:
    """Le dossier qui portera AUTOMATIQUEMENT une retardataire (27/11/2026). Fonction pure.

    Demande : « comment être certain que ces factures qui n'étaient pas déjà envoyées au comptable
    sont automatiquement dans le mois en cours ». La règle : le PROCHAIN DOSSIER À PARTIR — le plus
    ancien mois postérieur à l'origine qui n'est pas encore envoyé, et au plus tard le mois en
    cours (qui ne peut pas être envoyé : il porte donc toujours ce qui reste).

    Jamais le mois d'origine ni un mois antérieur (double comptage, cf. `raison_de_refus`), jamais
    un mois déjà envoyé (la pièce disparaîtrait du vivier sans être transmise). None si l'origine
    est illisible ou n'est pas antérieure au mois en cours.
    """
    if not origine or not mois_courant or len(origine) != 7 or origine >= mois_courant:
        return None
    deja = set(envoyes or ())
    mois = mois_suivant(origine)
    while mois < mois_courant and mois in deja:
        mois = mois_suivant(mois)
    return mois


def grouper_par_mois_origine(retards: list[dict]) -> list[dict]:
    """[{mois, lignes, totaux}] trié du mois d'origine le plus ancien au plus récent.

    Le regroupement est ce qui interdit le double comptage : chaque mois d'origine forme son
    propre sous-bloc, avec son propre sous-total, jamais fondu dans le total du mois porteur.
    """
    par_mois: dict[str, list] = {}
    for l in retards:
        par_mois.setdefault(l.get("mois_origine") or "", []).append(l)
    out = []
    for mois in sorted(par_mois):
        lignes = par_mois[mois]
        out.append({"mois": mois, "lignes": lignes, "totaux": sous_total(lignes)})
    return out


def sous_total(lignes: list[dict]) -> dict:
    """Le sous-total d'un paquet de retardataires — les mêmes colonnes que les blocs de charges."""
    def somme(champ):
        return round(sum(float(l.get(champ) or 0) for l in lignes), PRECISION)

    return {
        "nombre": len(lignes),
        "ht": somme("ht"),
        "tva": somme("tva"),
        "ttc": somme("ttc"),
        "retenue": somme("retenue"),
        "sans_justificatif": sum(1 for l in lignes
                                 if l.get("justificatif_requis") and not l.get("justificatifs")),
        "avec_justificatif": sum(1 for l in lignes if l.get("justificatifs")),
    }


def _montant(valeur) -> float:
    try:
        return round(float(valeur or 0), PRECISION)
    except (TypeError, ValueError):
        return 0.0


def _noms_justificatifs(ligne: dict) -> set:
    if ligne.get("justificatifs"):
        return {str(j.get("file_name") or "").strip() for j in ligne["justificatifs"]
                if str(j.get("file_name") or "").strip()}
    return {str(p or "").strip() for p in ligne.get("pieces") or () if str(p or "").strip()}


def deja_remise(candidat: dict, entrees_archive: list[dict]) -> dict | None:
    """La pièce de l'archive ENVOYÉE sous laquelle cette retardataire est déjà partie, sinon None.

    Octobre 2026 : six « candidates » sur sept étaient des écritures REFAITES après l'envoi —
    leasing recomptabilisé sur un autre compte le 30/10, factures Aramex ressaisies le 14/10.
    Saisies après l'envoi, donc retardataires à la lettre ; mais la charge elle-même, le comptable
    l'avait, sous l'ancienne pièce, dans l'archive remise. Les rattacher l'aurait comptée deux fois.

    Fonction pure. Une entrée de l'archive (forme `archive.entree`) portant une AUTRE pièce
    désigne la candidate si elle a la même référence et le même montant, ou si elle partage un
    justificatif (le nom de fichier survit à toute ressaisie). Rien de moins : deux échéances de
    leasing du même montant se distinguent par leur référence.
    """
    cle = cle_voucher(candidat.get("document_type"), candidat.get("document_name"))
    reference = str(candidat.get("reference_export") or candidat.get("reference")
                    or candidat.get("ref") or "").strip()
    montant = _montant(candidat.get("ttc"))
    justificatifs = _noms_justificatifs(candidat)
    for e in entrees_archive or ():
        if cle_voucher(e.get("document_type"), e.get("document_name")) == cle:
            continue
        meme_ligne = bool(reference) and str(e.get("reference") or "").strip() == reference \
            and abs(_montant(e.get("ttc")) - montant) < 0.0005
        meme_piece = bool(justificatifs & _noms_justificatifs(e))
        if meme_ligne or meme_piece:
            return {"document_type": e.get("document_type"), "document_name": e.get("document_name"),
                    "reference": e.get("reference"), "par": "justificatif" if meme_piece and not meme_ligne else "ligne"}
    return None


def deja_partie_au_journal(candidat: dict, journal: dict) -> dict | None:
    """L'envoi du journal qui a déjà porté cette retardataire elle-même, sinon None.

    17/12/2026 : le manifeste ne dit que ce que les ZIP portent. Une charge peut aussi être partie
    par le journal des envois au comptable : une « pièce en plus » envoyée seule, ou un envoi manuel
    retrouvé dans la boîte mail. C'est le cas des cinq charges de juillet ressaisies après le ZIP,
    qui figurent dans sa liste des charges. Le bandeau la comptait partie, mais le vivier la
    proposait encore au dossier de novembre : la rattacher l'aurait envoyée deux fois.

    Fonction pure. `journal` : { cle_voucher -> {"envoi", "le"} }, les pièces des envois acceptés.
    """
    cle = cle_voucher(candidat.get("document_type"), candidat.get("document_name"))
    e = (journal or {}).get(cle)
    if not e:
        return None
    return {"document_type": candidat.get("document_type"), "document_name": candidat.get("document_name"),
            "reference": candidat.get("reference_export") or candidat.get("reference") or candidat.get("ref"),
            "par": "journal", "envoi": e.get("envoi"), "le": e.get("le")}


def deja_parties_avec_le_renvoi(lignes, mois: str, cles_envoyees, envoyes) -> list:
    """Les retardataires de `mois` jointes au BROUILLON d'un autre mois, et que le ZIP renvoye porte.

    Decision du proprietaire (17/12/2026, choix A) : quand un mois deja envoye est refait et renvoye,
    ses charges saisies en retard sont DANS le nouveau ZIP (son bloc les liste toutes). Jointes en
    plus au dossier du mois suivant, elles partiraient deux fois : on les detache de ce brouillon.

    ⚠️ JAMAIS D'UN DOSSIER DEJA PARTI. Une piece jointe a un dossier envoye est chez le comptable par
    ce dossier-la : la retirer reecrirait l'histoire d'un envoi. Seuls les brouillons sont touches.
    ⚠️ ET SEULEMENT SUR PREUVE. `cles_envoyees` vient du manifeste du ZIP renvoye : une piece absente
    du manifeste reste jointe, quelle que soit sa date.

    `lignes` : [{name, parent, document_type, document_name, mois_origine}] ; `envoyes` : les mois
    « Envoyé ». Fonction pure.
    """
    cles = {(str(dt), str(dn)) for dt, dn in (cles_envoyees or ())}
    envoyes = set(envoyes or ())
    return [l for l in lignes or []
            if l.get("mois_origine") == mois and l.get("parent") and l.get("parent") != mois
            and l.get("parent") not in envoyes
            and (str(l.get("document_type")), str(l.get("document_name"))) in cles]
