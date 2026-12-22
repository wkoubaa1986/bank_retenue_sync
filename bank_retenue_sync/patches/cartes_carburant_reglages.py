"""Cartes carburant TotalEnergies : reglages de depart (22/12/2026).

Un champ jamais enregistre d'un Single se lit 0 : le premier enregistrement des reglages eteindrait le releve et
mettrait le seuil a zero sans que personne l'ait decide. Les trois valeurs sont donc POSEES ici, une fois :
releve automatique allume, alerte sous 100 DT, recharge de 300 DT (la recharge habituelle : 300 + 300 le 12/12/2026).
Changees a la main ensuite, elles le restent.
"""

import frappe

DOCTYPE = "Bank Retenue Sync Settings"
VALEURS = {"total_cartes_actif": 1, "total_seuil_defaut": 100, "total_recharge_defaut": 300}


def execute():
    meta = frappe.get_meta(DOCTYPE)
    for champ, valeur in VALEURS.items():
        if meta.has_field(champ):
            frappe.db.set_single_value(DOCTYPE, champ, valeur, update_modified=False)
    frappe.clear_cache(doctype=DOCTYPE)
