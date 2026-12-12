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
        // Conserver la valeur des liens de simulation déjà enregistrés.
        { value: "Simulation prêts et leasings", label: "Simulation de trésorerie" },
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
      options: ["Vue d’ensemble", "Variation", "Solde final", "Entrées et sorties", "Salaires, véhicules et prêts"],
      default: "Vue d’ensemble",
      depends_on: 'eval:["Par mois", "Par jour", "Par compte", "Simulation prêts et leasings"].includes(doc.vue)',
    },
    { fieldname: "scenario", label: __("Scénario de trésorerie"), fieldtype: "Data", hidden: 1 },
  ],

  onload(report) {
    report.page.add_inner_button(__("Simuler la trésorerie"), () => this.ouvrir_simulation(report));
  },

  ouvrir_simulation(report) {
    const arrete = report.get_filter_value("au");
    if (!arrete) return frappe.msgprint(__("Renseignez la fin de l’historique dans le filtre Au."));
    const existant = report.get_filter_value("scenario");
    const projet = typeof existant === "string" && existant ? JSON.parse(existant) : existant || {};
    const dialog = new frappe.ui.Dialog({
      title: __("Simuler la trésorerie"),
      size: "extra-large",
      fields: [{ fieldtype: "HTML", fieldname: "editeur" }],
      primary_action_label: __("Calculer la trésorerie"),
      primary_action: () => {
        for (const champ of editeur.querySelectorAll("input, select")) {
          if (!champ.reportValidity()) return;
        }
        const lire = (bloc) => Object.fromEntries([...bloc.querySelectorAll("[name]")]
          .filter((champ) => !champ.disabled && champ.value !== "")
          .map((champ) => [champ.name, champ.value]));
        const scenario = { lignes: Array.from(corps.rows, lire), salaires: Array.from(salaires.rows, lire),
          baisse: baisse.value || "0" };
        for (const bloc of editeur.querySelectorAll("[data-hausse]")) {
          const hausse = lire(bloc);
          if (hausse.mode) scenario[bloc.dataset.hausse] = hausse;
        }
        // Appliquer les filtres ensemble, y compris si la simulation est déjà ouverte.
        report.get_filter("compte").set_input("Tous les comptes");
        report.get_filter("vue").set_input("Simulation prêts et leasings");
        report.get_filter("scenario").set_input(JSON.stringify(scenario));
        report.refresh_filters_dependency();
        report.refresh(true);
        dialog.hide();
      },
    });
    const editeur = dialog.fields_dict.editeur.$wrapper[0];
    const moisSaisi = 'type="month" placeholder="AAAA-MM" pattern="[0-9]{4}-[0-9]{2}" max="9999-12"';
    const hausse = (nom, titre, aide) => `
      <div data-hausse="${nom}" class="mb-3">
        <div class="row">
          <label class="col-sm-3">${titre}
            <select class="form-control" name="mode">
              <option value="">Aucune</option>
              <option value="pourcentage">En %</option>
              <option value="montant">En DT par mois</option>
            </select>
          </label>
          <label class="col-sm-2">Hausse
            <input class="form-control" type="number" name="valeur" min="0.001" step="0.001" required>
          </label>
          <label class="col-sm-3">À partir de
            <input class="form-control" ${moisSaisi} name="debut" required>
          </label>
          ${nom === "hausse_loyer" ? `<label class="col-sm-4">Loyer mensuel actuel (DT)
            <input class="form-control" name="loyer_actuel" type="number" min="0.001" step="0.001"
              placeholder="Automatique si vide">
          </label>` : ""}
        </div>
        <small class="text-muted">${aide}</small>
      </div>`;
    editeur.innerHTML = `
      <p>Les dates <b>Du</b> et <b>Au</b> du rapport délimitent l’historique des trois comptes.
        La simulation commence le lendemain et couvre au moins 12 mois.
        Les montants mensuels sont calculés au prorata des jours restants du premier mois.</p>
      <h5>Nouveaux salaires</h5>
      <p class="text-muted">Saisissez le coût mensuel total, charges comprises. Les mois de début et de fin sont inclus.
        Sans fin, le salaire est maintenu jusqu’au dernier mois projeté.</p>
      <div class="table-responsive" data-table="salaires">
        <table class="table table-borderless" style="min-width:720px">
          <thead><tr><th>Poste</th><th>Coût mensuel (DT)</th><th>Début</th><th>Fin (facultative)</th><th></th></tr></thead>
          <tbody></tbody>
        </table>
      </div>
      <button type="button" class="btn btn-default btn-sm" data-salaire>+ Nouveau salaire</button>
      <h5 class="mt-4">Hausses</h5>
      ${hausse("hausse_salaires", "Hausse des salaires",
        "Le pourcentage porte sur les salaires existants projetés. Le montant en DT s’ajoute une fois par mois pour toute l’équipe.")}
      ${hausse("hausse_loyer", "Hausse du loyer",
        "En %, le calcul suit les paiements projetés du compte « Loyer du Bureau ». Si le loyer est inconnu ou pour lisser la hausse, renseignez le loyer mensuel actuel. Seule la hausse s’ajoute aux sorties.")}
      <h5 class="mt-4">Prêts et leasings</h5>
      <p class="text-muted">Indiquez le montant réellement débité par mois, intérêts et frais compris.
        La durée inclut les mois de début et de fin. L’apport est déduit une seule fois à la première échéance.</p>
      <div class="table-responsive" data-table="financements">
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
      <small class="text-muted">Aucune écriture ni aucun contrat ne sera créé. Les fonds empruntés ne sont pas ajoutés aux entrées.
        Le lien du rapport contient le scénario. Utilisez des intitulés de poste sans nom de personne.</small>`;
    const corps = editeur.querySelector('[data-table="financements"] tbody');
    const salaires = editeur.querySelector('[data-table="salaires"] tbody');
    const baisse = editeur.querySelector('[name="baisse"]');
    baisse.value = projet.baisse || 0;
    const iso = (date) => date.toISOString().slice(0, 10);
    const dateMin = iso(new Date(Date.parse(arrete) + 86400000));
    const [annee, mois] = arrete.split("-").map(Number);
    const prochain = iso(new Date(Date.UTC(annee, mois, 1)));

    function initialiserDebut(champ, valeur) {
      champ.min = dateMin.slice(0, 7);
      champ.value = valeur || prochain.slice(0, 7);
    }

    function ajouterSalaire(ligne = {}) {
      const tr = salaires.insertRow();
      tr.innerHTML = `
        <td><input class="form-control" name="libelle" aria-label="Poste" placeholder="Technicien" maxlength="60" pattern=".*\\S.*" required></td>
        <td><input class="form-control" name="cout" aria-label="Coût mensuel" type="number" min="0.001" step="0.001" required></td>
        <td><input class="form-control" name="debut" aria-label="Premier mois" ${moisSaisi} required></td>
        <td><input class="form-control" name="fin" aria-label="Dernier mois" ${moisSaisi}></td>
        <td><button type="button" class="btn btn-default btn-sm" aria-label="Retirer ce salaire">×</button></td>`;
      const champ = (nom) => tr.querySelector(`[name="${nom}"]`);
      champ("libelle").value = ligne.libelle || "";
      champ("cout").value = ligne.cout || "";
      const debut = champ("debut"), fin = champ("fin");
      initialiserDebut(debut, ligne.debut);
      fin.value = ligne.fin || "";
      debut.oninput = () => { fin.min = debut.value; };
      debut.oninput();
      tr.querySelector("button").onclick = () => tr.remove();
    }
    for (const ligne of projet.salaires || []) ajouterSalaire(ligne);
    editeur.querySelector("[data-salaire]").onclick = () => ajouterSalaire();

    for (const bloc of editeur.querySelectorAll("[data-hausse]")) {
      const ligne = projet[bloc.dataset.hausse] || {};
      const mode = bloc.querySelector("select");
      mode.value = ligne.mode || "";
      initialiserDebut(bloc.querySelector('[name="debut"]'), ligne.debut);
      for (const champ of bloc.querySelectorAll('input[type="number"]')) champ.value = ligne[champ.name] || "";
      mode.onchange = () => {
        for (const champ of bloc.querySelectorAll("input")) {
          champ.disabled = !mode.value || (champ.name === "loyer_actuel" && mode.value !== "pourcentage");
          champ.closest("label").hidden = champ.disabled;
        }
      };
      mode.onchange();
    }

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
    for (const bouton of editeur.querySelectorAll("[data-ajout]")) {
      bouton.onclick = () => ajouter({ type: bouton.dataset.ajout });
    }
    dialog.show();
  },

  afficher_ensemble(report, options) {
    const { entrees, sorties, cumul } = options.ensemble;
    const solde = options.data.datasets.find((s) => s.chartType === "line");
    const grille = document.createElement("div");
    grille.style.cssText = "display:flex;flex-wrap:wrap;gap:16px";
    grille.innerHTML = `
      <section style="flex:1 1 410px;min-width:0"><strong>Sorties par poste (DT)</strong>
        ${solde ? '<span class="ml-3"><b style="color:#cf3049">━</b> Solde final</span>' : ""}
        <div data-postes></div></section>
      <section style="flex:1 1 410px;min-width:0"><strong>Entrées et sorties (DT)</strong><div data-flux></div></section>
      <section style="flex:1 1 100%"><strong>Cumul sur la période (DT)</strong>
        <div data-totaux class="text-muted"></div>
        <div data-cumul class="mt-2"></div></section>`;
    // Le rapport standard ne prévoit qu’un seul emplacement de graphique.
    report.chart.destroy();
    report.$chart.empty().append(grille);
    const axe = { ...options.axisOptions, xIsSeries: 1, xAxisMode: "tick", seriesLabelSpaceRatio: 0.9 };
    // Frappe inclut la dernière série dans les cumuls de l’axe, même si c’est une ligne.
    // Placer le solde en dernier garde les barres intactes. Inclure son minimum évite de couper les déficits.
    const min = solde ? Math.min(0, ...solde.values) : 0;
    report.chart = new frappe.Chart(grille.querySelector("[data-postes]"), {
      ...options, type: solde ? "axis-mixed" : "bar", height: 245,
      axisOptions: { ...axe, yAxisRange: { min } },
    });
    const flux = new frappe.Chart(grille.querySelector("[data-flux]"), {
      type: "bar", height: 245, disableEntryAnimation: 1, colors: ["#138361", "#cf404b"],
      axisOptions: axe, tooltipOptions: options.tooltipOptions, truncateLegends: 0,
      data: { labels: options.data.labels, datasets: [
        { name: "Entrées", values: entrees }, { name: "Sorties", values: sorties },
      ] },
    });
    this.graphiques = [report.chart, flux];

    // Les barres horizontales servent aussi de légende aux postes empilés.
    const repartition = grille.querySelector("[data-cumul]");
    const maximum = Math.max(0, ...cumul.map((poste) => poste.montant));
    if (!maximum) repartition.textContent = "Aucune sortie sur la période.";
    const format = new Intl.NumberFormat("fr-FR", { minimumFractionDigits: 3, maximumFractionDigits: 3 });
    const total = (valeurs) => format.format(valeurs.reduce((s, v) => s + Math.round(v * 1000), 0) / 1000);
    grille.querySelector("[data-totaux]").textContent = `Entrées ${total(entrees)} · Sorties ${total(sorties)}`;
    for (const poste of cumul) {
      const ligne = document.createElement("div");
      ligne.style.cssText = "display:grid;grid-template-columns:min(38%,170px) 1fr auto;align-items:center;gap:8px;font-size:12px";
      const nom = document.createElement("span");
      nom.textContent = poste.nom;
      const barre = document.createElement("span");
      barre.style.cssText = "height:9px;min-width:2px;border-radius:2px";
      barre.style.width = `${100 * poste.montant / maximum}%`;
      barre.style.backgroundColor = poste.couleur;
      const valeur = document.createElement("span");
      valeur.textContent = format.format(poste.montant);
      valeur.style.fontVariantNumeric = "tabular-nums";
      ligne.append(nom, barre, valeur);
      repartition.append(ligne);
    }
  },

  after_datatable_render() {
    for (const graphique of this.graphiques || []) graphique.destroy();
    this.graphiques = [];
    const report = frappe.query_report;
    if (report.chart_options?.ensemble) return this.afficher_ensemble(report, report.chart_options);
    // Le rendu des rapports remplace axisOptions. Espacer les dates de l'axe
    // tout en gardant chaque point et sa date complète au survol.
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
