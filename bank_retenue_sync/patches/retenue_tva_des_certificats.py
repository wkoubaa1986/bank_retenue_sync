"""Certificats de retenue reçus : relire dans les PDF deja ranges la retenue de TVA que l'export
du portail ne donne pas (RNTA, certificat n° 55/05/26 : 227,617 DT). Lecture de fichiers locaux
et deux champs ecrits sur la fiche du certificat ; aucune ecriture comptable."""
import frappe


def execute():
    frappe.reload_doc("bank_retenue_sync", "doctype", "retenue_certificate")
    from bank_retenue_sync.tej import retenue_tva

    bilan = retenue_tva.relever_tous()
    print("Retenue de TVA des certificats : %s lus sur %s, %s avec une retenue de TVA, %s non lus"
          % (bilan["lus"], bilan["vus"], len(bilan["avec_tva"]), len(bilan["non_lus"])))
