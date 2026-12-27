// Bilan annuel — espace Banque (27/12/2026).
//
// Pour une année : Ventes (factures et règlements par client), Achats et dépenses (factures par fournisseur, dépenses
// par compte), Stock (d'après les factures : stock initial fourni, entrées des factures d'achat, sorties des factures de
// vente, ensembles éclatés). L'écran ne passe aucune écriture ; le calcul est côté serveur (bank_retenue_sync.bilan).
frappe.pages["bilan-annuel"].on_page_load = function (wrapper) {
  frappe.ui.make_app_page({ parent: wrapper, title: __("Bilan annuel"), single_column: true });
  wrapper.bilan_annuel = new BilanAnnuel(wrapper);
};
frappe.pages["bilan-annuel"].on_page_show = function (wrapper) {
  if (wrapper.bilan_annuel) wrapper.bilan_annuel.lire_route();
};

const BA_API = "bank_retenue_sync.api.bilan_annuel.";
const ba_esc = (s) => frappe.utils.escape_html(s == null ? "" : String(s));
const ba_dt = (n) => (Math.round((+n || 0) * 1000) / 1000).toLocaleString("fr-FR", { minimumFractionDigits: 3, maximumFractionDigits: 3 });
const ba_qte = (n) => (Math.round((+n || 0) * 1000) / 1000).toLocaleString("fr-FR", { maximumFractionDigits: 3 });
const ba_jour = (d) => (d ? frappe.datetime.str_to_user(String(d).slice(0, 10)) : "");
const ba_nul = (n) => Math.abs(+n || 0) < 0.0005;
const ba_td = (n, classe) => `<td class="${ba_nul(n) ? "zero" : classe || ""}">${ba_nul(n) ? "–" : ba_dt(n)}</td>`;

const BA_MODES = {
  especes: __("Espèces"), cheque: __("Chèque"), traite: __("Traite"), virement: __("Virement"), carte: __("Carte"),
  retenue: __("Retenue à la source"), avoir: __("Avoir"), autre: __("Autre"), ecriture: __("Écriture"), dette: __("Dette"),
};
const BA_ETATS = { encaisse: __("encaissé"), en_attente: __("en attente"), impaye: __("impayé"), dette: __("pas encore payé") };
const BA_SOURCES = { especes: __("Espèces"), banque: __("Banque"), carte: __("Carte"), a_payer: __("À payer"), autre: __("Autre") };
const BA_COMPOSITION = {
  facture: __("la facture"), livraison: __("le bon de livraison"), commande: __("la ligne de commande"),
  commande_entete: __("la commande citée"), composition_actuelle: __("la composition actuelle de l’ensemble"),
};

class BilanAnnuel {
  constructor(wrapper) {
    this.$root = $(wrapper).find(".layout-main-section");
    this.$root.append(frappe.render_template("bilan_annuel", {}));
    this.$corps = this.$root.find(".ba-corps");
    this.onglet = "ventes";
    this.cache = {};
    this.filtre_stock = "tous";
    this.limite = 200;
    this.$root.on("click", ".ba-onglet", (ev) => this.aller($(ev.currentTarget).attr("data-onglet")));
    this.$root.on("change", ".ba-annee", (ev) => { this.annee = $(ev.currentTarget).val(); this.cache = {}; this.aller(this.onglet); });
    this.$root.on("click", "tr.ligne[data-tiers]", (ev) => this.detail_tiers($(ev.currentTarget)));
    this.$root.on("click", "tr.ligne[data-compte]", (ev) => this.detail_depense($(ev.currentTarget)));
    this.$root.on("click", "tr.ligne[data-article]", (ev) => this.detail_article($(ev.currentTarget)));
    this.$root.on("input", ".ba-cherche", frappe.utils.debounce((ev) => this.chercher($(ev.currentTarget)), 200));
    this.$root.on("click", '[data-action="exporter"]', (ev) => this.exporter($(ev.currentTarget).attr("data-quoi")));
    this.$root.on("click", '[data-action="stock-initial"]', () => this.saisir_stock_initial());
    this.$root.on("click", ".ba-filtre", (ev) => { this.filtre_stock = $(ev.currentTarget).attr("data-filtre"); this.limite = 200; this.peindre_stock(); });
    this.$root.on("click", '[data-action="plus"]', () => { this.limite += 400; this.peindre_stock(); });
    this.$root.on("change", ".ba-import input[type=checkbox]", (ev) => this.cocher_import($(ev.currentTarget).closest(".ba-import")));
    this.$root.on("click", '[data-action="retenir"]', (ev) => this.retenir($(ev.currentTarget).closest(".ba-import"), false));
    this.$root.on("click", '[data-action="defaire"]', (ev) => this.retenir($(ev.currentTarget).closest(".ba-import"), true));
    this.demarrer();
  }

  async demarrer() {
    const ans = (await frappe.call({ method: BA_API + "annees" })).message || [];
    const courante = new Date().getFullYear();
    this.annee = String(ans.includes(courante) ? courante : ans[0] || courante);
    this.$root.find(".ba-annee").html(ans.map((a) => `<option value="${a}">${a}</option>`).join("")).val(this.annee);
    this.lire_route();
  }

  // Tous les paramètres de l'adresse sont relus à chaque affichage : /app/bilan-annuel/<onglet>/<année>.
  lire_route() {
    if (!this.annee) return;
    const r = frappe.get_route() || [];
    const onglet = ["ventes", "achats", "stock"].includes(r[1]) ? r[1] : this.onglet;
    if (r[2] && /^\d{4}$/.test(r[2]) && r[2] !== this.annee && this.$root.find(`.ba-annee option[value="${r[2]}"]`).length) {
      this.annee = r[2];
      this.cache = {};
      this.$root.find(".ba-annee").val(this.annee);
    }
    this.aller(onglet);
  }

  async aller(onglet) {
    this.onglet = onglet;
    this.$root.find(".ba-onglet").removeClass("actif").filter(`[data-onglet="${onglet}"]`).addClass("actif");
    if (!this.cache[onglet]) {
      this.$corps.html(`<div class="ba-vide">${__("Calcul en cours…")}</div>`);
      const annee = this.annee;
      const d = (await frappe.call({ method: BA_API + onglet, args: { annee } })).message;
      if (annee !== this.annee || onglet !== this.onglet) return;
      this.cache[onglet] = d;
    }
    if (onglet === "ventes") this.peindre_ventes();
    else if (onglet === "achats") this.peindre_achats();
    else this.peindre_stock();
  }

  carte(titre, valeur, sous, couleur) {
    return `<div class="ba-carte ${couleur || ""}"><div class="t">${titre}</div><div class="n">${valeur}</div>
      <div class="s">${sous || "&nbsp;"}</div></div>`;
  }

  modes(t, colonnes) {
    return `<div class="ba-modes">${colonnes.filter((c) => !ba_nul(t[c])).map((c) => `<span class="ba-mode">${BA_MODES[c]} :
      <b>${ba_dt(t[c])}</b>${c === "especes" && !ba_nul(t.perte) ? ` <span class="text-muted">(${__("dont pertes de non-paiement {0}", [ba_dt(t.perte)])})</span>` : ""}</span>`).join("")}</div>`;
  }

  // ─────────────── Ventes ───────────────
  peindre_ventes() {
    const d = this.cache.ventes, t = d.totaux;
    const cols = ["especes", "cheque", "traite", "virement", "carte", "retenue"];
    const divers = (l) => (l.avoir || 0) + (l.autre || 0);
    const ligne = (l, total) => `<tr class="${total ? "total" : "ligne"}" ${total ? "" : `data-tiers="${ba_esc(l.tiers)}" data-vente="1" data-cherche="${ba_esc((l.nom + " " + l.tiers).toLowerCase())}"`}>
      <td>${total ? __("Total · {0} clients", [t.tiers]) : ba_esc(l.nom)}</td><td>${l.factures}</td>${ba_td(l.ttc)}
      ${cols.map((c) => ba_td(l[c])).join("")}${ba_td(divers(l))}${ba_td(l.en_attente, "attente")}${ba_td(l.pas_paye, "alerte")}</tr>`;
    this.$corps.html(`
      <div class="ba-cartes">
        ${this.carte(__("Facturé TTC en {0}", [this.annee]), ba_dt(t.ttc), __("{0} factures · {1} clients", [t.factures, t.tiers]), "bleu")}
        ${this.carte(__("Encaissé"), ba_dt(t.encaisse), __("pertes comptées comme espèces"), "vert")}
        ${this.carte(__("En attente d’encaissement"), ba_dt(t.en_attente), __("chèques et traites en portefeuille, cartes, partenaire"), "orange")}
        ${this.carte(__("Pas encore payé"), ba_dt(t.pas_paye), __("reste dû {0} · dettes {1} · impayés {2}", [ba_dt(t.reste), ba_dt(t.dette), ba_dt(t.impaye)]), "rouge")}
      </div>
      ${this.modes(t, d.colonnes)}
      <div class="ba-outils">
        <input type="search" class="form-control ba-cherche" placeholder="${__("Chercher un client")}">
        <button type="button" class="btn btn-default btn-sm" data-action="exporter" data-quoi="ventes">⬇ ${__("Exporter (Excel)")}</button>
        <span class="ba-note" style="margin:0">${__("Touchez un client pour voir ses factures et chaque paiement.")}</span>
      </div>
      <div class="ba-defile"><table class="ba-table"><thead><tr><th>${__("Client")}</th><th>${__("Factures")}</th><th>${__("TTC")}</th>
        ${cols.map((c) => `<th>${BA_MODES[c]}</th>`).join("")}<th>${__("Avoir / autre")}</th><th>${__("En attente")}</th><th>${__("Pas payé")}</th></tr></thead>
        <tbody>${ligne(t, true)}${d.lignes.map((l) => ligne(l)).join("")}</tbody></table></div>`);
  }

  // ─────────────── Achats et dépenses ───────────────
  peindre_achats() {
    const d = this.cache.achats, f = d.factures, t = f.totaux, dep = d.depenses, td = dep.totaux;
    const cols = ["virement", "cheque", "especes", "traite", "retenue", "ecriture"];
    const paye = t.ttc - t.reste;
    const ligne = (l, total) => `<tr class="${total ? "total" : "ligne"}" ${total ? "" : `data-tiers="${ba_esc(l.tiers)}" data-vente="0" data-cherche="${ba_esc((l.nom + " " + l.tiers).toLowerCase())}"`}>
      <td>${total ? __("Total · {0} fournisseurs", [t.tiers]) : ba_esc(l.nom)}</td><td>${l.factures}</td>${ba_td(l.ttc)}
      ${cols.map((c) => ba_td(l[c])).join("")}${ba_td((l.carte || 0) + (l.avoir || 0))}${ba_td(l.reste, "alerte")}</tr>`;
    const sources = dep.sources;
    const ligne_dep = (l, total) => `<tr class="${total ? "total" : "ligne"}" ${total ? "" : `data-compte="${ba_esc(l.compte)}"`}>
      <td>${total ? __("Total") : ba_esc(String(l.compte).replace(/ - [^-]+$/, ""))}</td><td>${l.ecritures}</td>${ba_td(l.total)}
      ${sources.map((s) => ba_td(l[s])).join("")}</tr>`;
    this.$corps.html(`
      <div class="ba-titre">${__("Factures d’achat")}</div>
      <div class="ba-cartes">
        ${this.carte(__("Factures d’achat TTC en {0}", [this.annee]), ba_dt(t.ttc), __("{0} factures · {1} fournisseurs", [t.factures, t.tiers]), "bleu")}
        ${this.carte(__("Payé"), ba_dt(paye), __("dont retenue à la source {0}", [ba_dt(t.retenue)]), "vert")}
        ${this.carte(__("Reste à payer"), ba_dt(t.reste), "", ba_nul(t.reste) ? "" : "rouge")}
      </div>
      ${this.modes(t, f.colonnes)}
      <div class="ba-outils">
        <input type="search" class="form-control ba-cherche" placeholder="${__("Chercher un fournisseur")}">
        <button type="button" class="btn btn-default btn-sm" data-action="exporter" data-quoi="achats">⬇ ${__("Exporter (Excel)")}</button>
      </div>
      <div class="ba-note">${__("« Écriture » = facture soldée par une écriture comptable (affectation d’un import, financement). Touchez un fournisseur pour le détail.")}</div>
      <div class="ba-defile"><table class="ba-table"><thead><tr><th>${__("Fournisseur")}</th><th>${__("Factures")}</th><th>${__("TTC")}</th>
        ${cols.map((c) => `<th>${BA_MODES[c]}</th>`).join("")}<th>${__("Carte / avoir")}</th><th>${__("Reste")}</th></tr></thead>
        <tbody>${ligne(t, true)}${f.lignes.map((l) => ligne(l)).join("")}</tbody></table></div>

      <div class="ba-titre">${__("Dépenses passées par écriture")}</div>
      <div class="ba-cartes">
        ${this.carte(__("Dépenses en {0}", [this.annee]), ba_dt(td.total), __("{0} lignes d’écriture", [td.ecritures]), "bleu")}
        ${this.carte(__("Payées en espèces"), ba_dt(td.especes), "", "")}
        ${this.carte(__("Payées par la banque"), ba_dt(td.banque), __("carte : {0}", [ba_dt(td.carte)]), "")}
      </div>
      <div class="ba-outils"><button type="button" class="btn btn-default btn-sm" data-action="exporter" data-quoi="depenses">⬇ ${__("Exporter (Excel)")}</button></div>
      <div class="ba-note">${__("Tous les comptes de charge touchés par une écriture, sans rien écarter. « Autre » = ni caisse ni banque (compte d’attente, reclassement ; un montant négatif est un reclassement vers une facture d’import).")}</div>
      <div class="ba-defile"><table class="ba-table"><thead><tr><th>${__("Compte de charge")}</th><th>${__("Lignes")}</th><th>${__("Total")}</th>
        ${sources.map((s) => `<th>${BA_SOURCES[s]}</th>`).join("")}</tr></thead>
        <tbody>${ligne_dep(td, true)}${dep.lignes.map((l) => ligne_dep(l)).join("")}</tbody></table></div>`);
  }

  chercher($champ) {
    const q = ($champ.val() || "").trim().toLowerCase();
    if (this.onglet === "stock") { this.recherche_stock = q; this.limite = 200; return this.peindre_table_stock(); }
    this.$corps.find("tr.ba-detail").remove();
    $champ.closest(".ba-outils").nextAll(".ba-defile").first().find("tr.ligne").each(function () {
      $(this).toggle(!q || ($(this).attr("data-cherche") || "").includes(q));
    });
  }

  ouvrir($ligne, colonnes) {
    const $suite = $ligne.next("tr.ba-detail");
    if ($suite.length) { $suite.remove(); return null; }
    const $d = $(`<tr class="ba-detail"><td colspan="${colonnes}">${__("Chargement…")}</td></tr>`);
    $ligne.after($d);
    return $d.find("td");
  }

  async detail_tiers($ligne) {
    const $td = this.ouvrir($ligne, $ligne.children().length);
    if (!$td) return;
    const vente = $ligne.attr("data-vente") === "1" ? 1 : 0;
    const fs = (await frappe.call({ method: BA_API + "detail_tiers", args: { annee: this.annee, tiers: $ligne.attr("data-tiers"), vente } })).message || [];
    const doc = vente ? "sales-invoice" : "purchase-invoice";
    $td.html(fs.map((f) => `<div class="ba-facture">
      <div class="tete"><a href="/app/${doc}/${encodeURIComponent(f.name)}" target="_blank"><b>${ba_esc(f.name)}</b></a>
        <span>${ba_jour(f.date)}</span><span><b>${ba_dt(f.ttc)}</b> ${__("TTC")}</span>
        ${ba_nul(f.reste) ? "" : `<span class="ba-pastille reste">${__("reste dû {0}", [ba_dt(f.reste)])}</span>`}</div>
      ${f.reglements.map((r) => `<div class="regl"><span>${ba_jour(r.date)}</span><span>${BA_MODES[r.colonne] || ba_esc(r.colonne)}${r.perte ? ` (${vente ? __("perte de non-paiement") : __("écart d’arrondi")})` : ""}</span>
        <b>${ba_dt(r.montant)}</b>${vente || r.etat !== "encaisse" ? `<span class="ba-pastille ${r.etat}">${BA_ETATS[r.etat]}</span>` : ""}
        <span class="text-muted">${ba_esc(r.libelle)} · ${ba_esc(r.piece)}</span></div>`).join("")
        || `<div class="regl text-muted">${__("Aucun paiement rattaché à cette facture.")}</div>`}</div>`).join("")
      || `<span class="text-muted">${__("Aucune facture.")}</span>`);
  }

  async detail_depense($ligne) {
    const $td = this.ouvrir($ligne, $ligne.children().length);
    if (!$td) return;
    const ls = (await frappe.call({ method: BA_API + "detail_depense", args: { annee: this.annee, compte: $ligne.attr("data-compte") } })).message || [];
    $td.html(ls.map((l) => `<div class="ba-facture"><div class="tete"><span>${ba_jour(l.date)}</span><b>${ba_dt(l.montant)}</b>
      <span>${ba_esc(l.libelle)}</span>${l.sources.map((s) => `<span class="ba-pastille gris">${BA_SOURCES[s]}</span>`).join("")}
      <a href="/app/journal-entry/${encodeURIComponent(l.piece)}" target="_blank" class="text-muted">${ba_esc(l.piece)}</a></div></div>`).join(""));
  }

  // ─────────────── Stock ───────────────
  peindre_stock() {
    const d = this.cache.stock, t = d.totaux, s = d.sorties;
    const sans_initial = !d.initial.articles;
    const sources = Object.keys(BA_COMPOSITION).filter((k) => s.par_source[k]).map((k) => `${s.par_source[k]} ${__("d’après")} ${BA_COMPOSITION[k]}`).join(" · ");
    this.$corps.html(`
      ${sans_initial ? `<div class="ba-bandeau"><div class="gros">⚠️ ${__("Le stock initial de {0} n’est pas saisi", [this.annee])}</div>
        <div>${__("Sans lui, le stock ne part que des achats de l’année : beaucoup d’articles sortent sans valeur ou passent en négatif.")}</div></div>` : ""}
      <div class="ba-cartes">
        ${this.carte(__("Stock initial"), ba_dt(t.valeur_initiale), __("{0} articles saisis", [d.initial.articles]), "")}
        ${this.carte(__("Achats de l’année (HT)"), ba_dt(t.valeur_entree), __("{0} lignes de factures d’achat", [d.entrees.lignes]), "bleu")}
        ${this.carte(__("Coût des ventes facturées"), ba_dt(t.cout_sorties), __("au coût moyen des factures d’achat"), "orange")}
        ${this.carte(__("Stock final"), ba_dt(t.valeur_finale), __("{0} articles", [t.articles]), "vert")}
      </div>
      <div class="ba-outils">
        <button type="button" class="btn btn-primary btn-sm" data-action="stock-initial">📋 ${sans_initial ? __("Saisir le stock initial") : __("Modifier le stock initial")}</button>
        <button type="button" class="btn btn-default btn-sm" data-action="exporter" data-quoi="stock">⬇ ${__("Exporter (Excel)")}</button>
      </div>
      <div class="ba-note">${__("Stock calculé d’après les factures seulement, pas un inventaire : entrées = factures d’achat, sorties = factures de vente.")}
        ${__("{0} lignes d’articles et {1} lignes d’ensembles sorties par leurs composants", [s.lignes_stock, s.lignes_ensemble])}${sources ? ` (${sources})` : ""}.
        ${s.sans_composition.length ? `<b>${__("{0} lignes d’ensemble sans composition connue.", [s.sans_composition.length])}</b>` : ""}</div>

      <div class="ba-titre">${__("Factures d’import")}</div>
      <div class="ba-note">${__("Cochez ce que vous retenez, ou tapez le montant : les prix de toutes les lignes de la facture prennent le même coefficient. Vide = valeur HT de la facture.")}</div>
      <div class="ba-imports">${d.imports.map((i) => this.bloc_import(i)).join("") || `<div class="ba-note">${__("Aucune facture d’import cette année.")}</div>`}</div>

      <div class="ba-titre">${__("Articles")}</div>
      <div class="ba-outils">
        <input type="search" class="form-control ba-cherche" placeholder="${__("Chercher un article")}" value="${ba_esc(this.recherche_stock || "")}">
        <div class="ba-filtres">
          <button type="button" class="ba-filtre" data-filtre="tous">${__("Tous")} (${t.articles})</button>
          <button type="button" class="ba-filtre" data-filtre="negatif">${__("Stock négatif")} (${t.negatifs})</button>
          <button type="button" class="ba-filtre" data-filtre="sans_valeur">${__("Sortis sans valeur")} (${t.sans_valeur})</button>
        </div>
      </div>
      <div class="ba-table-stock"></div>`);
    this.$corps.find(`.ba-filtre[data-filtre="${this.filtre_stock}"]`).addClass("actif");
    this.peindre_table_stock();
  }

  lignes_stock() {
    const q = this.recherche_stock || "";
    return this.cache.stock.lignes.filter((l) => (this.filtre_stock === "tous" || l.alertes.includes(this.filtre_stock))
      && (!q || (l.item_code + " " + l.nom).toLowerCase().includes(q)));
  }

  peindre_table_stock() {
    const ls = this.lignes_stock(), vues = ls.slice(0, this.limite);
    const q = (n, classe) => `<td class="${ba_nul(n) ? "zero" : classe || ""}">${ba_nul(n) ? "–" : ba_qte(n)}</td>`;
    this.$corps.find(".ba-table-stock").html(`<div class="ba-defile"><table class="ba-table"><thead><tr><th>${__("Article")}</th>
      <th>${__("Initial")}</th><th>${__("Entrées")}</th><th>${__("Sorties")}</th><th>${__("Final")}</th><th>${__("Coût moyen")}</th>
      <th>${__("Valeur initiale")}</th><th>${__("Achats")}</th><th>${__("Coût des ventes")}</th><th>${__("Valeur finale")}</th></tr></thead>
      <tbody>${vues.map((l) => `<tr class="ligne" data-article="${ba_esc(l.item_code)}"><td><b>${ba_esc(l.item_code)}</b>
        <span class="text-muted">${ba_esc(l.nom)}</span></td>${q(l.qty_initiale)}${q(l.qty_entree)}${q(l.qty_sortie)}
        ${q(l.qty_finale, l.qty_finale < 0 ? "alerte" : "")}
        <td class="${l.cout_moyen == null ? "alerte" : ""}">${l.cout_moyen == null ? __("sans valeur") : ba_dt(l.cout_moyen)}</td>
        ${ba_td(l.valeur_initiale)}${ba_td(l.valeur_entree)}${ba_td(l.cout_sorties)}${ba_td(l.valeur_finale)}</tr>`).join("")
        || `<tr><td colspan="10" class="ba-vide">${__("Aucun article.")}</td></tr>`}</tbody></table></div>
      ${ls.length > vues.length ? `<div class="ba-outils"><button type="button" class="btn btn-default btn-sm" data-action="plus">
        ${__("Afficher la suite ({0} sur {1})", [vues.length, ls.length])}</button></div>` : ""}`);
  }

  async detail_article($ligne) {
    const $td = this.ouvrir($ligne, 10);
    if (!$td) return;
    const d = (await frappe.call({ method: BA_API + "detail_article", args: { annee: this.annee, article: $ligne.attr("data-article") } })).message;
    const e = d.entrees.map((l) => `<div class="regl"><span>${ba_jour(l.date)}</span><span>+ ${ba_qte(l.qty)}</span><b>${ba_dt(l.montant)}</b>
      <span class="text-muted">${ba_esc(l.tiers)} · ${ba_esc(l.piece)}${Math.abs(l.coefficient - 1) > 1e-9 ? ` · ${__("import × {0}", [ba_qte(l.coefficient)])}` : ""}</span></div>`).join("");
    const s = d.sorties.map((l) => `<div class="regl"><span>${ba_jour(l.date)}</span><span>− ${ba_qte(l.qty)}</span>
      <span class="text-muted">${ba_esc(l.tiers)} · ${ba_esc(l.piece)}${l.ensemble ? ` · ${__("dans l’ensemble {0}", [ba_esc(l.ensemble)])}` : ""}</span></div>`).join("");
    $td.html(`<div class="ba-facture"><div class="tete"><b>${__("Entrées (factures d’achat)")}</b></div>${e || `<div class="regl text-muted">${__("Aucune facture d’achat cette année.")}</div>`}</div>
      <div class="ba-facture"><div class="tete"><b>${__("Sorties (factures de vente)")}</b></div>${s || `<div class="regl text-muted">${__("Aucune.")}</div>`}</div>`);
  }

  bloc_import(i) {
    const ajuste = i.retenu != null;
    return `<div class="ba-import" data-facture="${ba_esc(i.facture)}" data-ht="${i.ht}">
      <div class="tete"><span class="nom">${ba_esc(i.fournisseur)}</span>
        <span><a href="/app/purchase-invoice/${encodeURIComponent(i.facture)}" target="_blank">${ba_esc(i.facture)}</a> · ${ba_jour(i.date)} · ${__("{0} lignes d’articles", [i.articles])}</span></div>
      <div class="ba-note" style="margin:4px 0 6px">${__("HT {0} · TVA {1} · TTC {2}", [ba_dt(i.ht), ba_dt(i.tva), ba_dt(i.ttc)])}</div>
      ${i.lignes.map((l) => `<label class="lg"><input type="checkbox" data-id="${ba_esc(l.id)}" data-montant="${l.montant}" ${l.retenue ? "checked" : ""}>
        <span>${ba_esc(l.libelle)}${l.tva ? ` <span class="ba-pastille gris">${__("TVA")}</span>` : ""}
        <span class="text-muted">· ${ba_esc(String(l.compte || "").replace(/ - [^-]+$/, ""))}</span></span><span class="m">${ba_dt(l.montant)}</span></label>`).join("")
        || `<div class="ba-note">${__("Aucun règlement rattaché à cette facture.")}</div>`}
      <div class="pied"><span>${__("Montant retenu")}</span>
        <input type="text" inputmode="decimal" class="form-control input-sm ba-retenu" value="${ajuste ? ba_dt(i.retenu) : ""}" placeholder="${ba_dt(i.ht)}">
        <button type="button" class="btn btn-primary btn-sm" data-action="retenir">${__("Enregistrer")}</button>
        ${ajuste ? `<button type="button" class="btn btn-default btn-sm" data-action="defaire">↩ ${__("Revenir à la valeur de la facture")}</button>` : ""}
        <span class="ba-resultat">${ajuste ? `<span class="ba-pastille en_attente">${__("valeur des articles : {0} (prix × {1})", [ba_dt(i.valeur), ba_qte(i.coefficient)])}</span>`
          : `<span class="ba-pastille gris">${__("valeur de la facture, non ajustée")}</span>`}</span></div></div>`;
  }

  cocher_import($bloc) {
    let somme = 0;
    $bloc.find("input[type=checkbox]:checked").each(function () { somme += parseFloat($(this).attr("data-montant")) || 0; });
    $bloc.find(".ba-retenu").val(ba_dt(somme));
    const ht = parseFloat($bloc.attr("data-ht")) || 0;
    $bloc.find(".ba-resultat").html(`<span class="ba-pastille gris">${__("à enregistrer : prix × {0}", [ba_qte(ht ? somme / ht : 1)])}</span>`);
  }

  async retenir($bloc, defaire) {
    const lignes = defaire ? [] : $bloc.find("input[type=checkbox]:checked").map(function () { return $(this).attr("data-id"); }).get();
    const retenu = defaire ? "" : ($bloc.find(".ba-retenu").val() || "").trim();
    await frappe.call({ method: BA_API + "retenir_import", args: { annee: this.annee, facture: $bloc.attr("data-facture"), retenu, lignes }, freeze: true });
    delete this.cache.stock;
    frappe.show_alert({ message: __("Enregistré : le stock est recalculé."), indicator: "green" });
    this.aller("stock");
  }

  async saisir_stock_initial() {
    const actuel = (await frappe.call({ method: BA_API + "lire_stock_initial", args: { annee: this.annee } })).message || [];
    const texte = actuel.map((l) => [l.item_code, String(l.qty).replace(".", ","), String(l.valeur).replace(".", ",")].join("\t")).join("\n");
    let vu_avec_refus = null;   // le texte dont les refus ont déjà été montrés : un second clic enregistre le reste
    const appeler = async (t, essai) => (await frappe.call({ method: BA_API + "enregistrer_stock_initial",
      args: { annee: this.annee, texte: t || "", essai: essai ? 1 : 0 }, freeze: true })).message;
    const montrer = (r, a_confirmer) => d.fields_dict.bilan.$wrapper.html(`<div class="ba-bandeau" style="margin-top:8px">
      <div class="gros">${__("{0} articles lus · {1} DT", [r.articles, ba_dt(r.valeur)])}</div>
      ${r.refus.length ? `<div>${__("{0} lignes refusées :", [r.refus.length])}</div>
        <div style="max-height:160px;overflow:auto;font-size:12.5px">${r.refus.map((x) => `<div>${__("Ligne {0}", [x.ligne])} — ${ba_esc(x.motif)} : <code>${ba_esc(x.texte)}</code></div>`).join("")}</div>
        ${a_confirmer ? `<div><b>${__("Corrigez-les, ou cliquez encore sur « Enregistrer » pour garder seulement les lignes lues.")}</b></div>` : ""}`
        : `<div>${__("Aucune ligne refusée.")}</div>`}</div>`);
    const d = new frappe.ui.Dialog({
      title: __("Stock initial au 1er janvier {0}", [this.annee]),
      size: "large",
      fields: [
        { fieldtype: "HTML", options: `<p>${__("Collez ici trois colonnes copiées d’Excel : <b>code article</b>, <b>quantité</b>, <b>valeur unitaire HT</b>. La liste collée remplace l’ancienne.")}</p>` },
        { fieldtype: "Long Text", fieldname: "texte", label: __("Liste"), default: texte },
        { fieldtype: "HTML", fieldname: "bilan" },
      ],
      primary_action_label: __("Enregistrer"),
      primary_action: async () => {
        const t = d.get_value("texte") || "";
        if (vu_avec_refus !== t) {
          const essai = await appeler(t, true);
          if (essai.refus.length) { vu_avec_refus = t; montrer(essai, true); return; }
        }
        const r = await appeler(t, false);
        d.hide();
        delete this.cache.stock;
        frappe.show_alert({ message: __("Stock initial enregistré : {0} articles, {1} DT.", [r.articles, ba_dt(r.valeur)]), indicator: "green" });
        this.aller("stock");
      },
      secondary_action_label: __("Vérifier sans enregistrer"),
      secondary_action: async () => montrer(await appeler(d.get_value("texte"), true), false),
    });
    d.show();
  }

  // ─────────────── Export ───────────────
  exporter(quoi) {
    const n = (x) => String(Math.round((+x || 0) * 1000) / 1000).replace(".", ",");
    let titres = [], lignes = [];
    if (quoi === "ventes" || quoi === "achats") {
      const d = quoi === "ventes" ? this.cache.ventes : this.cache.achats.factures;
      titres = [quoi === "ventes" ? "Client" : "Fournisseur", "Factures", "TTC", ...d.colonnes.map((c) => BA_MODES[c]), "Dont pertes", "Dettes", "Reste dû", "Encaissé", "En attente", "Impayé", "Pas encore payé"];
      lignes = d.lignes.map((l) => [l.nom, l.factures, n(l.ttc), ...d.colonnes.map((c) => n(l[c])), n(l.perte), n(l.dette), n(l.reste), n(l.encaisse), n(l.en_attente), n(l.impaye), n(l.pas_paye)]);
    } else if (quoi === "depenses") {
      const d = this.cache.achats.depenses;
      titres = ["Compte de charge", "Lignes", "Total", ...d.sources.map((s) => BA_SOURCES[s])];
      lignes = d.lignes.map((l) => [l.compte, l.ecritures, n(l.total), ...d.sources.map((s) => n(l[s]))]);
    } else {
      titres = ["Code", "Article", "Unité", "Qté initiale", "Qté entrée", "Qté sortie", "Qté finale", "Coût moyen", "Valeur initiale", "Achats", "Coût des ventes", "Valeur finale", "Alerte"];
      lignes = this.lignes_stock().map((l) => [l.item_code, l.nom, l.unite, n(l.qty_initiale), n(l.qty_entree), n(l.qty_sortie), n(l.qty_finale),
        l.cout_moyen == null ? "" : String(l.cout_moyen).replace(".", ","), n(l.valeur_initiale), n(l.valeur_entree), n(l.cout_sorties), n(l.valeur_finale), l.alertes.join(" ")]);
    }
    const cellule = (c) => `"${String(c == null ? "" : c).replace(/"/g, '""')}"`;
    const csv = "\ufeff" + [titres, ...lignes].map((l) => l.map(cellule).join(";")).join("\r\n");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    a.download = `bilan-${this.annee}-${quoi}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  }
}
