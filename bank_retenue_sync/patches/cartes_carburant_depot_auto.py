"""Cartes carburant TotalEnergies : depot automatique de la demande de recharge, allume (22/12/2026).

« Bien evidemment ca doit se faire automatiquement » (Wassim, 22/12/2026). Un champ jamais enregistre d'un Single se
lit 0 : sans ce patch, le reglage naitrait eteint et le premier enregistrement des reglages l'y laisserait sans que
personne l'ait decide. Pose une fois ; decoche a la main ensuite, il le reste.
"""

import frappe

DOCTYPE = "Bank Retenue Sync Settings"


def execute():
    if frappe.get_meta(DOCTYPE).has_field("total_depot_auto"):
        frappe.db.set_single_value(DOCTYPE, "total_depot_auto", 1, update_modified=False)
    frappe.clear_cache(doctype=DOCTYPE)
