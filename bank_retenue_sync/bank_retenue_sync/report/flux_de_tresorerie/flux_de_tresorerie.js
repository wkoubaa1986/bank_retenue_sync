frappe.query_reports["Flux de tresorerie"] = {
  filters: [
    { fieldname: "du", label: __("Du"), fieldtype: "Date", default: "2026-01-01", reqd: 1 },
    { fieldname: "au", label: __("Au"), fieldtype: "Date", default: frappe.datetime.get_today(), reqd: 1 },
    {
      fieldname: "compte",
      label: __("Compte"),
      fieldtype: "Select",
      options: ["Tous les comptes", "Zitouna", "BIAT", "Espèces à verser"],
      default: "Tous les comptes",
    },
    {
      fieldname: "vue",
      label: __("Vue"),
      fieldtype: "Select",
      options: [
        "Par mois",
        "Par compte",
        "Par bénéficiaire ou contrat",
        "Transferts internes",
        "Espèces à vérifier",
        "Tous les mouvements",
        "Salaires",
        "Remboursements véhicules",
        "Remboursements de prêts",
      ],
      default: "Par mois",
    },
  ],

  formatter(value, row, column, data, default_formatter) {
    if (["beneficiaire", "libelle"].includes(column.fieldname)) {
      return frappe.utils.escape_html(value || "");
    }
    const formatted = default_formatter(value, row, column, data);
    if (!data) return formatted;
    if (column.fieldname === "statut" && ["Exclu de la carte", "Absent de la carte"].includes(value)) {
      return `<strong class="text-warning">${formatted}</strong>`;
    }
    if (["variation", "hors_carte"].includes(column.fieldname) && value) {
      const color = value < 0 ? "text-danger" : "text-success";
      return `<span class="${color}">${formatted}</span>`;
    }
    if (column.fieldname === "solde" || data.groupe === "Total période") {
      return `<strong>${formatted}</strong>`;
    }
    return formatted;
  },
};
