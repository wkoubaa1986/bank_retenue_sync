"""Retenues récurrentes (demande de Wassim, 29/12/2026) : les deux règles de départ, INACTIVES.

Le loyer du local et les honoraires du comptable, tels que leurs certificats ont été saisis à la
main sur TEJ jusqu'ici (export des certificats émis du 29/12/2026) :
  · loyer      — virement « HABIB GUIZANI », 10 % pris en charge, certificat au nom d'Ines Guizani ;
                 certificats à préparer pour les virements à partir du 16/12/2026 (celui du 15/12
                 a déjà le sien) ;
  · honoraires — virement « NIZAR BELGUITH », matricule 1144181A, 3 % ; certificats à partir du
                 01/11/2026 (le dernier saisi à la main couvre le virement du 20/10), retenues à
                 reprendre sur les notes à partir du 01/10/2026 (payées en entier).
Il reste à régler à la main : l'identifiant TEJ du propriétaire et les libellés du portail.

⚠️ RIEN NE S'ALLUME ICI. Les lignes sont posées décochées : c'est en cochant « Actif » dans les
Réglages que la comptabilité et la file des certificats commencent à les suivre.
⚠️ LES LIGNES SONT INSÉRÉES DIRECTEMENT, sans enregistrer les Réglages : un `save()` du Single
réécrirait tous ses autres champs. Ne touche pas une table déjà remplie.
"""
import frappe

REGLAGES, TABLE, CHAMP = "Bank Retenue Sync Settings", "BRS Retenue Recurrente", "retenues_recurrentes"

LIGNES = [
    {"nature": "Loyer", "motif_virement": "HABIB GUIZANI", "beneficiaire_nom": "Ines Guizani (إيناس القيزاني)",
     "identifiant": "", "type_identifiant": "Matricule fiscal", "taux": 10.0, "prise_en_charge": 1,
     "saisie_tej": "Montant brut", "depuis": "2026-12-16"},
    {"nature": "Honoraires", "motif_virement": "NIZAR BELGUITH", "beneficiaire_nom": "NIZAR BELGUITH",
     "identifiant": "1144181A", "type_identifiant": "Matricule fiscal", "taux": 3.0, "prise_en_charge": 0,
     "saisie_tej": "Montant brut", "depuis": "2026-11-01", "arrieres_depuis": "2026-10-01"},
]


def execute():
    for doctype in ("brs_retenue_recurrente", "bank_retenue_sync_settings", "brs_retenue_achat_a_emettre"):
        frappe.reload_doc("bank_retenue_sync", "doctype", doctype)
    if frappe.db.count(TABLE, {"parenttype": REGLAGES, "parentfield": CHAMP}):
        return
    for idx, ligne in enumerate(LIGNES, start=1):
        frappe.get_doc({"doctype": TABLE, "parent": REGLAGES, "parenttype": REGLAGES, "parentfield": CHAMP,
                        "idx": idx, "actif": 0, **ligne}).db_insert()
