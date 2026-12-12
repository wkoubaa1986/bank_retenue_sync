"""Les fichiers joints a la main : un PDF enregistre sans son extension.

Le 22/05/2026, le certificat de la RNTA a ete depose sous le nom « Retenue à la source du
21-05-2026 … - Sté R.N.T.A ». Le serveur devine le type d'un fichier a son extension : il a lu
« .A », et le navigateur a affiche le PDF comme du texte. Personne n'a pu l'ouvrir en prod.
"""
import os

import frappe

ENTETE_PDF = b"%PDF-"


def nom_avec_extension(nom: str, entete: bytes) -> str:
    """Le nom corrige si le contenu est un PDF et que le nom ne le dit pas, sinon "". PURE."""
    if not nom or not entete or not bytes(entete).startswith(ENTETE_PDF):
        return ""
    if nom.lower().endswith(".pdf"):
        return ""
    return nom + ".pdf"


def extension_pdf(doc, method=None):
    """`File.after_insert` : ajoute « .pdf » au fichier qui en est un. Ne leve jamais, ne bloque
    jamais un depot.

    Apres l'insertion et pas avant : Frappe ecrit le fichier sur le disque dans SON
    `before_insert`, qui passe avant tout crochet d'application. On renomme donc le fichier et la
    fiche ensemble — et seulement si aucune autre fiche ne pointe ce fichier (Frappe partage un
    meme contenu entre plusieurs fiches)."""
    try:
        if doc.is_folder or not doc.file_url or doc.file_url.startswith(("http://", "https://")):
            return
        if (doc.file_name or "").lower().endswith(".pdf"):
            return
        chemin = doc.get_full_path()
        if not os.path.isfile(chemin):
            return
        with open(chemin, "rb") as f:
            entete = f.read(len(ENTETE_PDF))
        nouveau_nom = nom_avec_extension(doc.file_name, entete)
        if not nouveau_nom:
            return
        nouvelle_url, nouveau_chemin = doc.file_url + ".pdf", chemin + ".pdf"
        if os.path.exists(nouveau_chemin) or frappe.db.exists("File", {"file_url": nouvelle_url}):
            return
        if frappe.db.count("File", {"file_url": doc.file_url}) > 1:
            return
        os.rename(chemin, nouveau_chemin)
        try:
            doc.db_set({"file_name": nouveau_nom, "file_url": nouvelle_url}, update_modified=False)
        except Exception:
            os.rename(nouveau_chemin, chemin)
            raise
    except Exception:
        frappe.log_error(title="Extension .pdf du fichier %s" % getattr(doc, "name", "?"),
                         message=frappe.get_traceback())
