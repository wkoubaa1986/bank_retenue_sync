# Copyright (c) 2026, Wassim Koubaa and contributors
# For license information, please see license.txt

from frappe.model.document import Document
from frappe.model.naming import make_autoname


class BRSEnvoiComptable(Document):
    """Un envoi du dossier mensuel au comptable, par e-mail, et ce qu'il est devenu.

    ⚠️ C'EST LA PREUVE, PAS UNE VUE. « Ce mois est parti » se lisait jusqu'ici sur un clic
    (« Marquer envoyé ») que personne ne pouvait verifier. Ici : a qui, quand le serveur d'e-mail
    l'a accepte, QUELLE archive (son empreinte SHA-256, sa date de constitution), le lien et sa
    validite, chaque telechargement. Ecrit seulement par `api/envoi_comptable.py` ; tous les champs
    sont en lecture seule.

    ⚠️ LA CLE DU LIEN N'EST JAMAIS CONSERVEE. Seule son empreinte l'est (`cle_hash`) : lire cette
    fiche ne donne pas acces au dossier.
    """

    def autoname(self):
        # ENV-2026-10-01, -02… : un compteur par mois. Le `format:ENV-{mois}-{##}` du JSON tirait
        # sur le compteur SANS prefixe que d'autres documents partagent (ENV-2026-10-2483).
        self.name = make_autoname("ENV-%s-.##" % self.mois, doc=self)
