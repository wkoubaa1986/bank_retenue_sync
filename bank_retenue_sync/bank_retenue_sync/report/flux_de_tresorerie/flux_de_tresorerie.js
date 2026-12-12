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
        "Par jour",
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
    {
      fieldname: "graphique",
      label: __("Graphique"),
      fieldtype: "Select",
      options: ["Variation", "Solde final", "Entrées et sorties", "Salaires, véhicules et prêts"],
      default: "Variation",
      depends_on: 'eval:["Par mois", "Par jour", "Par compte"].includes(doc.vue)',
    },
  ],

  after_datatable_render() {
    // Le rendu des rapports remplace axisOptions. Espacer les dates de l'axe
    // tout en gardant chaque point et sa date complète au survol.
    const report = frappe.query_report;
    const chart = report.chart;
    if (!chart?.config || chart.config.xIsSeries || typeof chart.draw !== "function") return;
    if (!["Par jour", "Par mois"].includes(report.get_filter_value("vue"))) return;
    chart.config.xIsSeries = 1;
    chart.config.xAxisMode = "tick";
    chart.config.seriesLabelSpaceRatio = 0.9;
    chart.draw();
  },

  formatter(value, row, column, data, default_formatter) {
    if (["beneficiaire", "libelle"].includes(column.fieldname)) {
      return frappe.utils.escape_html(value || "");
    }
    if (column.fieldname === "groupe" && /^\d{4}-\d{2}-\d{2}$/.test(value)) {
      const compte = encodeURIComponent(frappe.query_report.get_filter_value("compte") || "Tous les comptes");
      const url = `/app/query-report/Flux%20de%20tresorerie?vue=Tous%20les%20mouvements&amp;du=${value}&amp;au=${value}&amp;compte=${compte}`;
      const date = value.split("-").reverse().join("/");
      return `<a href="${url}" target="_blank" rel="noopener" title="Voir les mouvements du jour">${date}</a>`;
    }
    if (data && ["variation", "hors_carte"].includes(column.fieldname) && Number(value)) {
      // Isoler le signe du symbole arabe de la devise pour que le signe reste à gauche.
      const color = value < 0 ? "text-danger" : "text-success";
      const signe = value < 0 ? "−" : "+";
      const montant = Math.abs(value).toLocaleString("fr-FR", { minimumFractionDigits: 3, maximumFractionDigits: 3 });
      return `<strong dir="ltr" class="${color}">${signe}${montant} DT</strong>`;
    }
    const formatted = default_formatter(value, row, column, data);
    if (!data) return formatted;
    if (column.fieldname === "statut" && ["Exclu de la carte", "Absent de la carte"].includes(value)) {
      return `<strong class="text-warning">${formatted}</strong>`;
    }
    if (column.fieldname === "solde" || data.groupe === "Total période") {
      return `<strong>${formatted}</strong>`;
    }
    return formatted;
  },
};
