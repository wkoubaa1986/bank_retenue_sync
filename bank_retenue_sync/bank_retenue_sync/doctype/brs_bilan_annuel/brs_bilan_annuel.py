"""Réglages du bilan annuel d'une année : stock initial fourni et montants retenus des factures d'import.

Rien de comptable ici : l'écran « Bilan annuel » (api.bilan_annuel) lit ces deux listes pour son onglet Stock.
"""
from frappe.model.document import Document


class BRSBilanAnnuel(Document):
    pass
