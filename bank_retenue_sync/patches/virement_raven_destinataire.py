"""Message Raven quand un virement préparé par le robot attend sa validation : à celui qui valide dans MyBIAT Corporate
(demande de Wassim, 26/12/2026). Ne touche pas un réglage déjà rempli."""
import frappe

REGLAGES, CHAMP, VALIDEUR = "Bank Retenue Sync Settings", "total_virement_raven", "Wassim Koubaa"


def execute():
    if frappe.db.get_single_value(REGLAGES, CHAMP):
        return
    for user in frappe.get_all("User", filters={"full_name": VALIDEUR, "enabled": 1, "user_type": "System User"}, pluck="name"):
        if "System Manager" in frappe.get_roles(user) and frappe.db.exists("Raven User", {"user": user}):
            frappe.db.set_single_value(REGLAGES, CHAMP, user)
            return
