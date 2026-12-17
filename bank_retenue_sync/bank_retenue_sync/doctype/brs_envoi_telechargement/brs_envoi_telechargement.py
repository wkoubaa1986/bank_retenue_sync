# Copyright (c) 2026, Wassim Koubaa and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class BRSEnvoiTelechargement(Document):
    """Un telechargement du dossier par le lien envoye : quand, d'ou, avec quel navigateur.

    Un telechargement constate ne prouve pas que le comptable a lu le dossier ; il prouve que
    quelqu'un muni du lien l'a recupere — d'ou l'adresse et le navigateur.
    """

    pass
