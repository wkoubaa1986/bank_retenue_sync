"""Reprendre uniquement les ordres de salaire manquants de décembre 2026."""
from datetime import date

import frappe
from frappe.utils import getdate, nowdate

from bank_retenue_sync.expenses import calendrier


def execute():
    if "customization_app" not in frappe.get_installed_apps():
        return
    resultats = calendrier._traiter_mois(date(2026, 12, 1), getdate(nowdate()), patch=True)
    print("Paie de décembre · ordres créés", sum(r["status"] == "created" for r in resultats),
          "· à vérifier", sum(r["status"] == "error" or bool(r.get("raison")) for r in resultats))
