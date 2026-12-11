"""Regularisation automatique des certificats de retenue : rallumee (constat du 11/12/2026).

Le reglage « Regulariser automatiquement les certificats sans ecriture » (15/10/2026) est coche PAR DEFAUT, mais un
champ a cocher jamais enregistre d'un Single se lit 0 a l'ecran : le premier enregistrement des reglages (30/10/2026,
pour tout autre chose) a ecrit 0. Personne ne l'a decoche — aucune version ne trace ce changement — et depuis, aucun
certificat n'a ete regularise tout seul : les retenues dont la facture est reconnue attendaient un clic, et la dette
du client restait gonflee de leur montant.

Sa question du 11/12/2026 : « quand on a des retenues reconnues, pourquoi ce n'est pas regularise automatiquement ? »
Ici : le reglage repasse a 1, une fois. Decoche a la main ensuite, il le reste.
"""

import frappe

DOCTYPE = "Bank Retenue Sync Settings"
CHAMP = "ras_regularisation_auto"


def execute():
    if not frappe.get_meta(DOCTYPE).has_field(CHAMP):
        return
    frappe.db.set_single_value(DOCTYPE, CHAMP, 1, update_modified=False)
    frappe.clear_cache(doctype=DOCTYPE)
