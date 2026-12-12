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
      depends_on: 'eval:doc.vue !== "Simulation prêts et leasings"',
    },
    {
      fieldname: "vue",
      label: __("Vue"),
      fieldtype: "Select",
      options: [
        "Par mois",
        "Par jour",
        "Par compte",
        "Simulation prêts et leasings",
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
    { fieldname: "scenario", label: __("Financements simulés"), fieldtype: "Data", hidden: 1 },
  ],

  onload(report) {
    report.page.add_inner_button(__("Simuler des financements"), () => this.ouvrir_simulation(report));
  },

  ouvrir_simulation(report) {
    const arrete = report.get_filter_value("au");
    if (!arrete) return frappe.msgprint(__("Renseignez la fin de l’historique dans le filtre Au."));
    const existant = report.get_filter_value("scenario");
    const projet = typeof existant === "string" && existant ? JSON.parse(existant) : existant || {};
    const dialog = new frappe.ui.Dialog({
      title: __("Simuler des prêts et des leasings"),
      size: "extra-large",
      fields: [{ fieldtype: "HTML", fieldname: "editeur" }],
      primary_action_label: __("Calculer la trésorerie"),
      primary_action: () => {
        for (const champ of editeur.querySelectorAll("input")) {
          if (!champ.reportValidity()) return;
        }
        const lignes = Array.from(corps.rows, (tr) =>
          Object.fromEntries([...tr.querySelectorAll("[name]")].map((champ) => [champ.name, champ.value || "0"]))
        );
        const scenario = JSON.stringify({ lignes, baisse: baisse.value || "0" });
        // Appliquer les filtres ensemble, y compris si la simulation est déjà ouverte.
        report.get_filter("compte").set_input("Tous les comptes");
        report.get_filter("vue").set_input("Simulation prêts et leasings");
        report.get_filter("scenario").set_input(scenario);
        report.refresh_filters_dependency();
        report.refresh(true);
        dialog.hide();
      },
    });
    const editeur = dialog.fields_dict.editeur.$wrapper[0];
    editeur.innerHTML = `
      <p>Les dates <b>Du</b> et <b>Au</b> du rapport délimitent l’historique des trois comptes.
        La simulation commence le lendemain et couvre au moins 12 mois, jusqu’à la dernière échéance.</p>
      <p class="text-muted">Indiquez le montant réellement débité par mois, intérêts et frais compris.
        La durée inclut les mois de début et de fin. L’apport est déduit une seule fois à la première échéance.</p>
      <div class="table-responsive">
        <table class="table table-borderless" style="min-width:880px">
          <thead><tr><th>Type</th><th>Mensualité (DT)</th><th>Première échéance</th>
            <th>Durée (mois)</th><th>Dernière échéance</th><th>Apport et frais (DT)</th><th></th></tr></thead>
          <tbody></tbody>
        </table>
      </div>
      <button type="button" class="btn btn-default btn-sm" data-ajout="Pret">+ Prêt</button>
      <button type="button" class="btn btn-default btn-sm" data-ajout="Leasing">+ Leasing</button>
      <div class="mt-4"><label>Baisse des entrées à tester (%)
        <input class="form-control" name="baisse" type="number" min="0" max="100" step="0.01" value="0">
      </label></div>
      <small class="text-muted">Aucune écriture ni aucun contrat ne sera créé. Les fonds empruntés ne sont pas ajoutés aux entrées.</small>`;
    const corps = editeur.querySelector("tbody");
    const baisse = editeur.querySelector('[name="baisse"]');
    baisse.value = projet.baisse || 0;
    const iso = (date) => date.toISOString().slice(0, 10);
    const dateMin = iso(new Date(Date.parse(arrete) + 86400000));
    const [annee, mois] = arrete.split("-").map(Number);
    const prochain = iso(new Date(Date.UTC(annee, mois, 1)));

    function ajouter(ligne) {
      const tr = corps.insertRow();
      tr.innerHTML = `
        <td><select class="form-control" name="type" aria-label="Type">
          <option value="Pret">Prêt</option><option value="Leasing">Leasing</option></select></td>
        <td><input class="form-control" name="mensualite" aria-label="Mensualité" type="number" min="0.001" step="0.001" required></td>
        <td><input class="form-control" name="debut" aria-label="Première échéance" type="date" required></td>
        <td><input class="form-control" name="duree" aria-label="Durée en mois" type="number" min="1" step="1" required></td>
        <td><input class="form-control" name="fin" aria-label="Dernière échéance" type="date" required></td>
        <td><input class="form-control" name="apport" aria-label="Apport et frais" type="number" min="0" step="0.001"></td>
        <td><button type="button" class="btn btn-default btn-sm" aria-label="Retirer ce financement">×</button></td>`;
      const champ = (nom) => tr.querySelector(`[name="${nom}"]`);
      const debut = champ("debut"), duree = champ("duree"), fin = champ("fin");
      champ("type").value = ligne.type;
      champ("mensualite").value = ligne.mensualite || "";
      champ("apport").value = ligne.apport || 0;
      debut.min = dateMin;
      debut.value = ligne.debut || prochain;
      duree.value = ligne.duree || 12;
      fin.value = ligne.fin || "";
      const recalculer = (depuisFin) => {
        if (!debut.value) return;
        fin.min = debut.value;
        const [a, m, j] = debut.value.split("-").map(Number);
        if (depuisFin && fin.value) {
          const [af, mf] = fin.value.split("-").map(Number);
          duree.value = (af - a) * 12 + mf - m + 1;
        } else if (duree.validity.valid) {
          // Un prêt démarrant le 31 passe au dernier jour d’un mois plus court.
          const index = m - 1 + Number(duree.value) - 1;
          const dernier = new Date(Date.UTC(a, index + 1, 0));
          fin.value = dernier.getUTCFullYear() <= 9999
            ? iso(new Date(Date.UTC(a, index, Math.min(j, dernier.getUTCDate())))) : "";
        }
      };
      recalculer(Boolean(fin.value));
      debut.onchange = duree.onchange = () => recalculer(false);
      fin.onchange = () => recalculer(true);
      tr.querySelector("button").onclick = () => tr.remove();
    }
    for (const ligne of projet.lignes || []) ajouter(ligne);
    if (!corps.rows.length) ajouter({ type: "Pret" });
    for (const bouton of editeur.querySelectorAll("[data-ajout]")) {
      bouton.onclick = () => ajouter({ type: bouton.dataset.ajout });
    }
    dialog.show();
  },

  after_datatable_render() {
    // Le rendu des rapports remplace axisOptions. Espacer les dates de l'axe
    // tout en gardant chaque point et sa date complète au survol.
    const report = frappe.query_report;
    const chart = report.chart;
    if (!chart?.config || chart.config.xIsSeries || typeof chart.draw !== "function") return;
    if (!["Par jour", "Par mois", "Simulation prêts et leasings"].includes(report.get_filter_value("vue"))) return;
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
    if (data && ["variation", "hors_carte", "avant"].includes(column.fieldname) && Number(value)) {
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
    if (column.fieldname === "solde" && value <= 0) {
      return `<strong class="text-danger">${formatted}</strong>`;
    }
    if (column.fieldname === "solde" || data.groupe === "Total période") {
      return `<strong>${formatted}</strong>`;
    }
    return formatted;
  },
};
