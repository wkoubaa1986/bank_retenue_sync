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
// Dépenses : les colonnes des factures d'achat, dans le même ordre.
const BA_SOURCES = { virement: __("Virement"), cheque: __("Chèque"), especes: __("Espèces"), traite: __("Traite"), retenue: __("Retenue à la source"),
  ecriture: __("Écriture"), carte: __("Carte"), a_payer: __("Reste à payer") };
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
    this.vue = { ventes: "tiers", achats: "tiers", depenses: "comptes" };   // par client / facture par facture
    this.q = { ventes: "", achats: "", depenses: "" };
    this.lim = { ventes: 300, achats: 300, depenses: 300 };
    this.$root.on("click", ".ba-onglet", (ev) => this.aller($(ev.currentTarget).attr("data-onglet")));
    this.$root.on("change", ".ba-annee", (ev) => { this.annee = $(ev.currentTarget).val(); this.cache = {}; this.aller(this.onglet); });
    this.$root.on("click", "tr.ligne[data-tiers]", (ev) => this.detail_tiers($(ev.currentTarget)));
    this.$root.on("click", "tr.ligne[data-compte]", (ev) => this.detail_depense($(ev.currentTarget)));
    this.$root.on("click", "tr.ligne[data-article]", (ev) => { if (!$(ev.target).closest("button, input, a, textarea").length) this.detail_article($(ev.currentTarget)); });
    this.$root.on("click", "[data-sous]", (ev) => this.aller($(ev.currentTarget).attr("data-sous")));
    this.$root.on("click", '[data-action="valider-ecart"]', (ev) => this.valider_ecarts([{ item_code: $(ev.currentTarget).closest("tr").attr("data-article") }]));
    this.$root.on("click", '[data-action="saisir-ecart"]', (ev) => this.saisir_ecart($(ev.currentTarget).closest("tr").attr("data-article")));
    this.$root.on("click", '[data-action="devalider-ecart"]', (ev) => this.retirer_ecarts([$(ev.currentTarget).closest("tr").attr("data-article")]));
    this.$root.on("click", '[data-action="valider-affiches"]', () => this.valider_affiches());
    this.$root.on("click", '[data-action="devalider-tout"]', () => frappe.confirm(__("Retirer toutes vos validations de {0} ? Ces articles reprendront le calcul ordinaire.", [this.annee]), () => this.retirer_ecarts(null)));
    this.$root.on("click", '[data-action="regles-inventaire"]', () => this.regler_inventaire());
    this.$root.on("click", '[data-action="preparer-inventaire"]', () => this.preparer_inventaire());
    this.$root.on("click", '[data-action="inv-valider"]', () => this.valider_inventaire());
    this.$root.on("click", '[data-action="inv-laisser"]', () => { this.inv_prop = null; this.peindre_inventaire(); });
    this.$root.on("click", '[data-action="voir-retenus"]', () => { this.filtre_ecart = "valides"; this.limite = 200; this.peindre_ecart_erpnext(); const t = this.$corps.find(".ba-table-ecart")[0]; if (t) t.scrollIntoView({ behavior: "smooth", block: "start" }); });
    this.$root.on("click", ".ba-ia-pli > summary", () => { this.ia_ouvert = !this.ia_ouvert; });
    this.$root.on("click", '[data-action="ia-envoyer"]', () => this.demander_ia(this.$corps.find(".ba-ia textarea").val()));
    this.$root.on("click", '[data-action="ia-exemple"]', (ev) => this.demander_ia($(ev.currentTarget).text()));
    this.$root.on("keydown", ".ba-ia textarea", (ev) => { if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); this.demander_ia($(ev.currentTarget).val()); } });
    this.$root.on("click", '[data-action="ia-valider"]', () => this.valider_proposition());
    this.$root.on("click", '[data-action="ia-laisser"]', () => { this.ia.proposition = null; this.peindre_ia(); });
    this.$root.on("click", '[data-action="ia-effacer"]', () => { this.ia = null; this.peindre_ia(); });
    this.$root.on("input", ".ba-cherche", frappe.utils.debounce((ev) => this.chercher($(ev.currentTarget)), 250));
    this.$root.on("click", ".ba-vue", (ev) => { const $b = $(ev.currentTarget), z = $b.attr("data-zone"); this.vue[z] = $b.attr("data-vue"); this.lim[z] = 300; this.repeindre(z); });
    this.$root.on("click", '[data-action="suite"]', (ev) => { const z = $(ev.currentTarget).attr("data-zone"); this.lim[z] += 600; this.repeindre(z); });
    this.$root.on("click", '[data-action="exporter"]', (ev) => this.exporter($(ev.currentTarget).attr("data-quoi")));
    this.$root.on("click", '[data-action="stock-initial"]', () => this.saisir_stock_initial());
    this.$root.on("click", '[data-action="exporter-initial"]', () => this.exporter_initial());
    this.$root.on("click", '[data-action="combler"]', () => this.combler(false));
    this.$root.on("click", '[data-action="decombler"]', () => this.combler(true));
    this.$root.on("click", '[data-action="rapprocher"]', (ev) => this.rapprocher($(ev.currentTarget).attr("data-defaire") === "1", $(ev.currentTarget).attr("data-depart")));
    this.$root.on("click", '[data-action="inventaire"]', (ev) => this.decider_inventaire($(ev.currentTarget).attr("data-piece"), $(ev.currentTarget).attr("data-choix")));
    this.$root.on("click", '[data-action="choisir-ecarts"]', (ev) => this.choisir_ecarts($(ev.currentTarget).attr("data-mode")));
    this.$root.on("click", '[data-action="compter-ecarts"]', (ev) => this.compter_ecarts($(ev.currentTarget).attr("data-compter") === "1"));
    this.$root.on("click", '[data-action="compter-trouves"]', (ev) => this.compter_trouves($(ev.currentTarget).attr("data-expliques") === "1"));
    this.$root.on("click", '[data-action="vient-de"]', (ev) => this.declarer_transformation($(ev.currentTarget).attr("data-article")));
    this.$root.on("click", '[data-action="fixer-valeur"]', (ev) => this.fixer_valeur($(ev.currentTarget).attr("data-article"), $(ev.currentTarget).attr("data-valeur")));
    this.$root.on("click", '[data-action="retirer-declaration"]', (ev) => this.retirer_declaration($(ev.currentTarget).attr("data-de"), $(ev.currentTarget).attr("data-vers")));
    this.$root.on("click", ".ba-filtre[data-filtre]", (ev) => { this.filtre_stock = $(ev.currentTarget).attr("data-filtre"); this.limite = 200; this.peindre_stock(); });
    this.$root.on("click", '[data-action="plus"]', () => { this.limite += 400; this.peindre_stock(); });
    this.$root.on("click", ".ba-filtre[data-ecart]", (ev) => { this.filtre_ecart = $(ev.currentTarget).attr("data-ecart"); this.limite = 200; this.peindre_ecart_erpnext(); });
    this.$root.on("click", '[data-action="plus-ecart"]', () => { this.limite += 400; this.peindre_table_ecart(); });
    this.$root.on("change", ".ba-postes input[type=checkbox]", (ev) => this.cocher_postes($(ev.currentTarget).closest(".ba-postes")));
    this.$root.on("input", ".ba-vs", (ev) => this.somme_valeur_stock($(ev.currentTarget).closest(".ba-import")));
    this.$root.on("click", '[data-action="valoriser"]', (ev) => this.valoriser($(ev.currentTarget).closest(".ba-import"), false));
    this.$root.on("click", '[data-action="devaloriser"]', (ev) => this.valoriser($(ev.currentTarget).closest(".ba-import"), true));
    this.$root.on("click", '[data-action="evolution"]', () => this.basculer_evolution());
    this.$root.on("click", ".ba-evo-mode", (ev) => { this.evo_mode = $(ev.currentTarget).attr("data-mode"); this.peindre_evolution(); });
    this.$root.on("click", '[data-action="exclure"]', (ev) => this.exclure($(ev.currentTarget).closest(".ba-postes"), false));
    this.$root.on("click", '[data-action="defaire"]', (ev) => this.exclure($(ev.currentTarget).closest(".ba-postes"), true));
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
    const onglet = ["ventes", "achats", "stock", "ecart_erpnext"].includes(r[1]) ? r[1] : this.onglet;
    if (r[2] && /^\d{4}$/.test(r[2]) && r[2] !== this.annee && this.$root.find(`.ba-annee option[value="${r[2]}"]`).length) {
      this.annee = r[2];
      this.cache = {};
      this.$root.find(".ba-annee").val(this.annee);
    }
    this.aller(onglet);
  }

  async aller(onglet) {
    this.onglet = onglet;
    this.$root.find(".ba-onglet").removeClass("actif").filter(`[data-onglet="${onglet === "ecart_erpnext" ? "stock" : onglet}"]`).addClass("actif");
    if (!this.cache[onglet]) {
      this.$corps.html(`<div class="ba-vide">${__("Calcul en cours…")}</div>`);
      const annee = this.annee;
      const d = (await frappe.call({ method: BA_API + onglet, args: { annee } })).message;
      if (annee !== this.annee || onglet !== this.onglet) return;
      this.cache[onglet] = d;
    }
    if (onglet === "ventes") this.peindre_ventes();
    else if (onglet === "achats") this.peindre_achats();
    else if (onglet === "resultat") this.peindre_resultat();
    else if (onglet === "ecart_erpnext") this.peindre_ecart_erpnext();
    else this.peindre_stock();
  }

  // ─────────────── Résultat ───────────────
  // Bénéfice ou perte : ventes HT − achats HT − dépenses HT + variation de stock.
  peindre_resultat() {
    const r = this.cache.resultat, s = r.stock;
    const signe = (n) => (n >= 0 ? "+ " : "− ") + ba_dt(Math.abs(n));
    const mot = (n) => (n >= 0 ? __("Bénéfice") : __("Perte"));
    const ligne = (nom, montant, note, classe) => `<tr class="${classe || ""}"><td style="text-align:left">${nom}${note ? `<br><span class="text-muted" style="font-weight:400">${note}</span>` : ""}</td>
      <td style="white-space:nowrap">${montant}</td></tr>`;
    this.$corps.html(`
      ${s.connu ? "" : `<div class="ba-bandeau"><div class="gros">⚠️ ${__("Le stock initial de {0} n’est pas saisi", [this.annee])}</div>
        <div>${__("La variation de stock ne vaut rien sans lui : seul le résultat avant variation de stock se lit. Saisissez le stock initial dans l’onglet Stock.")}</div></div>`}
      <div class="ba-cartes">
        ${this.carte(__("Résultat avant variation de stock"), ba_dt(r.avant_stock), mot(r.avant_stock), r.avant_stock >= 0 ? "vert" : "rouge")}
        ${this.carte(__("Variation de stock"), s.connu ? signe(r.variation) : "?", s.connu ? (r.variation >= 0 ? __("le stock a monté : le résultat monte") : __("le stock a baissé : le résultat baisse")) : __("stock initial manquant"), "orange")}
        ${this.carte(__("Résultat de {0}", [this.annee]), s.connu ? ba_dt(r.resultat) : "?", s.connu ? mot(r.resultat) : __("à calculer quand le stock initial sera saisi"), !s.connu ? "" : r.resultat >= 0 ? "vert" : "rouge")}
      </div>
      <div class="ba-defile"><table class="ba-table"><tbody>
        ${ligne(__("Ventes HT"), ba_dt(r.ventes_ht), __("factures de vente de l’année"))}
        ${ligne(__("Achats HT"), "− " + ba_dt(r.achats_ht), ba_nul(r.retire.postes) ? __("factures d’achat de l’année") : __("factures d’achat de l’année, après {0} de postes non comptés", [ba_dt(r.retire.postes)]))}
        ${ligne(__("Dépenses HT"), "− " + ba_dt(r.depenses_ht), __("écritures de charge, sans « Dépenses non déclarées », « TVA collectee » ni « Timbre Fiscal »{0}", [ba_nul(r.retire.depenses) ? "" : __(" et sans {0} payés par vous-même", [ba_dt(r.retire.depenses)])]))}
        ${ligne(__("Résultat avant variation de stock"), ba_dt(r.avant_stock), "", "total")}
        ${ligne(__("Variation de stock"), s.connu ? signe(r.variation) : "?", __("stock final {0} − stock initial {1}", [ba_dt(s.final), ba_dt(s.initial)]) + (ba_nul(r.ecarts_hors_resultat) ? "" : " · " + __("écarts d’inventaire non comptés retirés : {0}", [signe(r.ecarts_hors_resultat)]))
          + (s.sans_valeur || s.negatifs ? " · " + __("{0} articles sans valeur, {1} en négatif", [s.sans_valeur, s.negatifs]) : ""))}
        ${ligne(__("Résultat de {0}", [this.annee]), s.connu ? ba_dt(r.resultat) : "?", s.connu ? mot(r.resultat) : "", "total")}
      </tbody></table></div>
      <div class="ba-note">${__("Résultat = ventes HT − achats HT − dépenses HT + (stock final − stock initial). Un stock qui monte, ce sont des achats pas encore vendus : le résultat monte d’autant ; un stock qui baisse, l’inverse. Le remboursement des véhicules est compté en dépense, à la place d’un amortissement. Ce résultat ne contient ni les postes non comptés, ni ce que vous payez vous-même, ni l’impôt sur les sociétés.")}</div>`);
  }

  // Sous l'onglet Stock : le calcul du stock, et sa comparaison avec ERPNext (où l'on valide les écarts).
  sous_onglets() {
    const b = (cle, nom) => `<button type="button" class="ba-sous ${this.onglet === cle ? "actif" : ""}" data-sous="${cle}">${nom}</button>`;
    return `<div class="ba-sous-onglets">${b("stock", __("Calcul du stock"))}${b("ecart_erpnext", __("Stock ↔ ERPNext"))}</div>`;
  }

  carte(titre, valeur, sous, couleur) {
    return `<div class="ba-carte ${couleur || ""}"><div class="t">${titre}</div><div class="n">${valeur}</div>
      <div class="s">${sous || "&nbsp;"}</div></div>`;
  }

  modes(t, colonnes) {
    return `<div class="ba-modes">${colonnes.filter((c) => !ba_nul(t[c])).map((c) => `<span class="ba-mode">${BA_MODES[c]} :
      <b>${ba_dt(t[c])}</b>${c === "especes" && (!ba_nul(t.perte) || !ba_nul(t.suppose) || !ba_nul(t.avoirs)) ? ` <span class="text-muted">(${[
        ba_nul(t.suppose) ? "" : __("dont sans paiement rattaché {0}", [ba_dt(t.suppose)]),
        ba_nul(t.avoirs) ? "" : __("dont avoirs {0}", [ba_dt(t.avoirs)]),
        ba_nul(t.perte) ? "" : __("dont pertes de non-paiement {0}", [ba_dt(t.perte)])].filter(Boolean).join(" · ")})</span>` : ""}</span>`).join("")}</div>`;
  }

  // ─────────────── Ventes, achats : factures et règlements ───────────────
  finie() { return +this.annee < new Date().getFullYear(); }

  mots(vente) {
    const fin = this.finie() ? __("au 31/12/{0}", [this.annee]) : __("à ce jour");
    return vente
      ? { tiers: __("Client"), tous: __("clients"), paye: __("Encaissé {0}", [fin]), dette: __("Dette {0}", [fin]), depuis: __("dont encaissé depuis"),
          du: __("toujours dû"), avant: __("Encaissé en {0} sur des factures d’avant", [this.annee]), cherche: __("Chercher un client ou une facture") }
      : { tiers: __("Fournisseur"), tous: __("fournisseurs"), paye: __("Payé {0}", [fin]), dette: __("Reste à payer {0}", [fin]), depuis: __("dont payé depuis"),
          du: __("toujours à payer"), avant: __("Payé en {0} sur des factures d’avant", [this.annee]), cherche: __("Chercher un fournisseur ou une facture") };
  }

  colonnes(vente) {
    return vente
      ? { modes: ["especes", "cheque", "traite", "virement", "carte", "retenue"], divers: ["autre"], titre: __("Autre") }
      : { modes: ["virement", "cheque", "especes", "traite", "retenue", "ecriture"], divers: ["carte", "avoir"], titre: __("Carte / avoir") };
  }

  depuis_texte(l) {
    return Object.entries(l.depuis_modes || {}).filter(([, v]) => !ba_nul(v))
      .map(([k, v]) => { const [mode, an] = k.split("|"); return `${BA_MODES[mode] || mode} ${an} : ${ba_dt(v)}`; }).join(" · ");
  }

  // « Chèque : 3 598,680 · Traite : 250,000 » — ce qui est reçu mais pas encore encaissé en banque, par type.
  attente_texte(l) {
    return Object.entries(l.attente_modes || {}).filter(([, v]) => !ba_nul(v)).map(([k, v]) => `${BA_MODES[k] || k} : ${ba_dt(v)}`).join(" · ");
  }

  filtrer(liste, q) {
    if (!q) return liste;
    return liste.filter((l) => ((l.nom || "") + " " + (l.tiers || "") + " " + (l.name || "") + " " + (l.numero || "") + " " + (l.libelle || "") + " " + (l.compte || "") + " " + (l.piece || "")).toLowerCase().includes(q));
  }

  vues(zone, un, plusieurs) {
    return `<div class="ba-filtres">${[[un[0], un[1]], [plusieurs[0], plusieurs[1]]].map(([v, t]) =>
      `<button type="button" class="ba-filtre ba-vue ${this.vue[zone] === v ? "actif" : ""}" data-zone="${zone}" data-vue="${v}">${t}</button>`).join("")}</div>`;
  }

  // Les deux tableaux d'un onglet de factures : celles de l'année, puis les encaissements sur les années d'avant.
  tables_factures(zone) {
    const vente = zone === "ventes", d = vente ? this.cache.ventes : this.cache.achats.factures;
    const m = this.mots(vente), c = this.colonnes(vente), t = d.totaux, par_facture = this.vue[zone] === "factures";
    const divers = (l) => c.divers.reduce((x, k) => x + (l[k] || 0), 0);
    const source = this.filtrer(par_facture ? d.factures : d.lignes, this.q[zone]);
    const vues = source.slice(0, this.lim[zone]);
    const tete = par_facture ? `<th>${__("Facture")}</th><th>${__("Date")}</th><th style="text-align:left">${m.tiers}</th>` : `<th>${m.tiers}</th><th>${__("Factures")}</th>`;
    // Les postes à ne pas compter (cochés dans le détail de la facture), déjà retirés de la valeur.
    const retire = (l) => (ba_nul(l.perso) ? "" : `<br><span class="ba-pastille gris" style="white-space:nowrap">${__("{0} retirés (postes non comptés)", [ba_dt(l.perso)])}</span>`);
    const debut = (l) => par_facture
      ? `<td style="white-space:nowrap"><b>${ba_esc(l.numero || l.name)}</b></td><td>${ba_jour(l.date)}</td><td style="text-align:left;white-space:normal">${ba_esc(l.nom)}${retire(l)}</td>`
      : `<td>${ba_esc(l.nom)}${retire(l)}</td><td>${l.factures}</td>`;
    // Ventes : ce qui est reçu en chèque, traite ou carte mais pas encore encaissé en banque (compris dans la dette).
    const attente = (l) => (vente ? `<td class="${ba_nul(l.attente) ? "zero" : "attente"}" title="${ba_esc(this.attente_texte(l))}">${ba_nul(l.attente) ? "–" : ba_dt(l.attente)}${
      ba_nul(l.attente) ? "" : ` <span class="text-muted" style="font-weight:400">${ba_esc(Object.keys(l.attente_modes || {}).map((k) => BA_MODES[k] || k).join(" · "))}</span>`}</td>` : "");
    const ligne = (l) => `<tr class="ligne" data-tiers="${ba_esc(l.tiers)}" data-vente="${vente ? 1 : 0}" ${par_facture ? `data-facture="${ba_esc(l.name)}"` : ""}>
      ${debut(l)}${ba_td(l.ht)}${ba_td(l.tva)}${ba_td(l.ttc)}${c.modes.map((k) => ba_td(l[k])).join("")}${ba_td(divers(l))}${ba_td(l.dette, "alerte")}${attente(l)}
      <td class="${ba_nul(l.depuis) ? "zero" : "attente"}" title="${ba_esc(this.depuis_texte(l))}">${ba_nul(l.depuis) ? "–" : ba_dt(l.depuis)}${par_facture && !ba_nul(l.depuis) ? ` <span class="text-muted" style="font-weight:400">${ba_esc(this.depuis_texte(l).replace(/ : [^·]*/g, ""))}</span>` : ""}</td></tr>`;
    const total = `<tr class="total"><td colspan="${par_facture ? 3 : 1}">${__("Total · {0} factures · {1} {2}", [t.factures, t.tiers, m.tous])}</td>${par_facture ? "" : `<td>${t.factures}</td>`}
      ${ba_td(t.ht)}${ba_td(t.tva)}${ba_td(t.ttc)}${c.modes.map((k) => ba_td(t[k])).join("")}${ba_td(divers(t))}${ba_td(t.dette, "alerte")}${attente(t)}${ba_td(t.depuis, "attente")}</tr>`;
    const suite = (n, tout) => (tout > n ? `<div class="ba-outils"><button type="button" class="btn btn-default btn-sm" data-action="suite" data-zone="${zone}">${__("Afficher la suite ({0} sur {1})", [n, tout])}</button></div>` : "");

    const a = d.avant, ta = a.totaux;
    const src_a = this.filtrer(par_facture ? a.factures : a.lignes, this.q[zone]);
    const ligne_a = (l) => `<tr class="${par_facture ? "ligne" : ""}" ${par_facture ? `data-tiers="${ba_esc(l.tiers)}" data-vente="${vente ? 1 : 0}" data-facture="${ba_esc(l.name)}" data-annee="${String(l.date).slice(0, 4)}"` : ""}>
      ${debut(l)}${c.modes.map((k) => ba_td(l[k])).join("")}${ba_td(divers(l))}${ba_td(l.total)}</tr>`;
    return `<div class="ba-defile"><table class="ba-table"><thead><tr>${tete}<th>${__("HT")}</th><th>${__("TVA")}</th><th>${__("TTC")}</th>
        ${c.modes.map((k) => `<th>${BA_MODES[k]}</th>`).join("")}<th>${c.titre}</th><th>${m.dette}</th>${vente ? `<th>${__("dont pas encore encaissé")}</th>` : ""}<th>${m.depuis}</th></tr></thead>
        <tbody>${total}${vues.map(ligne).join("") || `<tr><td colspan="17" class="ba-vide">${__("Rien ne correspond.")}</td></tr>`}</tbody></table></div>
      ${suite(vues.length, source.length)}
      <div class="ba-titre">${m.avant}</div>
      <div class="ba-note">${vente ? __("Ces encaissements soldent des dettes des années précédentes : ils ne font pas partie des factures de {0}.", [this.annee])
        : __("Ces paiements soldent des factures des années précédentes : ils ne font pas partie des factures de {0}.", [this.annee])}
        <button type="button" class="btn btn-default btn-xs" data-action="exporter" data-quoi="${zone}-avant">⬇ ${__("Exporter")}</button></div>
      ${a.factures.length ? `<div class="ba-defile"><table class="ba-table"><thead><tr>${tete}
        ${c.modes.map((k) => `<th>${BA_MODES[k]}</th>`).join("")}<th>${c.titre}</th><th>${__("Total")}</th></tr></thead>
        <tbody><tr class="total"><td colspan="${par_facture ? 3 : 1}">${__("Total · {0} factures", [ta.factures])}</td>${par_facture ? "" : `<td>${ta.factures}</td>`}
          ${c.modes.map((k) => ba_td(ta[k])).join("")}${ba_td(divers(ta))}${ba_td(ta.total)}</tr>
          ${src_a.map(ligne_a).join("")}</tbody></table></div>` : `<div class="ba-note">${__("Rien cette année.")}</div>`}`;
  }

  bloc_factures(zone) {
    const vente = zone === "ventes", d = vente ? this.cache.ventes : this.cache.achats.factures, t = d.totaux, m = this.mots(vente);
    const paye = t.ttc - t.dette, depuis = this.depuis_texte(t);
    return `<div class="ba-cartes">
        ${this.carte(vente ? __("Facturé TTC en {0}", [this.annee]) : __("Factures d’achat TTC en {0}", [this.annee]), ba_dt(t.ttc), __("{0} factures · {1} {2}", [t.factures, t.tiers, m.tous]), "bleu")}
        ${this.carte(m.paye, ba_dt(paye), vente ? (ba_nul(t.suppose) ? __("pertes de non-paiement comptées comme espèces") : __("dont {0} sans paiement rattaché, comptés comme espèces", [ba_dt(t.suppose)]))
          : __("dont retenue à la source {0}", [ba_dt(t.retenue)]), "vert")}
        ${this.carte(m.dette, ba_dt(t.dette), ba_nul(t.depuis) ? (ba_nul(t.attente) ? "" : __("dont chèques, traites et cartes pas encore encaissés {0}", [ba_dt(t.attente)]))
          : `${m.depuis.replace(/^dont /, "")} ${ba_dt(t.depuis)} · ${m.du} ${ba_dt(t.du)}`, ba_nul(t.dette) ? "" : "rouge")}
        ${this.carte(m.avant, ba_dt(d.avant.totaux.total), __("{0} factures", [d.avant.totaux.factures]), "orange")}
      </div>
      ${this.modes(t, d.colonnes)}
      ${depuis ? `<div class="ba-note">${vente ? __("Dette de {0} encaissée depuis", [this.annee]) : __("Reste de {0} payé depuis", [this.annee])} — ${ba_esc(depuis)}</div>` : ""}
      <div class="ba-outils">
        ${this.vues(zone, ["tiers", vente ? __("Par client") : __("Par fournisseur")], ["factures", __("Facture par facture")])}
        <input type="search" class="form-control ba-cherche" data-zone="${zone}" placeholder="${m.cherche}" value="${ba_esc(this.q[zone])}">
        <button type="button" class="btn btn-default btn-sm" data-action="exporter" data-quoi="${zone}">⬇ ${__("Exporter (Excel)")}</button>
      </div>
      <div class="ba-note">${vente ? __("« Espèces » = ce qui est entré dans la caisse (compte Espèces) et les espèces encaissées par Economiq, comme dans la page Caisse Espèces ; des espèces versées sur une banque sont avec les virements. La part d’une facture sans paiement rattaché compte aussi comme des espèces, comme une perte de non-paiement et comme un avoir. Une « dette », un chèque pas encore encaissé ou encaissé une année suivante : c’est une dette de l’année ; « dont pas encore encaissé » = les chèques, traites et cartes reçus qui ne sont pas encore passés en banque. Touchez une ligne pour voir chaque paiement. TTC = HT + TVA + timbre fiscal.")
        : __("TTC = HT + TVA + timbre fiscal, avant retenue à la source. « Écriture » = facture soldée par une écriture comptable (affectation d’un import, financement). Touchez une ligne pour le détail.")}
        ${vente || ba_nul(t.perso) ? "" : `<br><b>${__("{0} retirés de la valeur des factures (postes non comptés).", [ba_dt(t.perso)])}</b>`}
        ${vente ? "" : `<br>${__("Pour ne pas compter un poste d’une facture (prêt, avance payée par vous-même…) : touchez la facture, cochez le poste, enregistrez. Sans choix de votre part, une facture d’import perd ce que vous avez payé de Compte Wassim Euros ou de Revolut.")}`}</div>
      <div class="ba-zone" data-zone="${zone}">${this.tables_factures(zone)}</div>`;
  }

  peindre_ventes() { this.$corps.html(this.bloc_factures("ventes")); }

  // ─────────────── Achats et dépenses ───────────────
  table_depenses() {
    const dep = this.cache.achats.depenses, td = dep.totaux, sources = dep.sources, par_ecriture = this.vue.depenses === "ecritures";
    const nom = (c) => String(c).replace(/ - [^-]+$/, "");
    const source = this.filtrer(par_ecriture ? dep.ecritures : dep.lignes, this.q.depenses);
    const vues = source.slice(0, this.lim.depenses);
    const ligne = (l) => par_ecriture
      ? `<tr><td>${ba_jour(l.date)}</td><td><a href="/app/journal-entry/${encodeURIComponent(l.piece)}" target="_blank">${ba_esc(l.piece)}</a></td>
          <td style="text-align:left;white-space:normal">${ba_esc(l.libelle)}</td><td style="text-align:left">${ba_esc(nom(l.compte))}</td>${ba_td(l.ht)}${ba_td(l.tva)}${ba_td(l.ttc)}${sources.map((s) => ba_td(l[s])).join("")}</tr>`
      : `<tr class="ligne" data-compte="${ba_esc(l.compte)}"><td>${ba_esc(nom(l.compte))}</td><td>${l.ecritures}</td>${ba_td(l.ht)}${ba_td(l.tva)}${ba_td(l.ttc)}${sources.map((s) => ba_td(l[s])).join("")}</tr>`;
    return `<div class="ba-defile"><table class="ba-table"><thead><tr>${par_ecriture
        ? `<th>${__("Date")}</th><th>${__("Écriture")}</th><th style="text-align:left">${__("Libellé")}</th><th style="text-align:left">${__("Compte de charge")}</th>`
        : `<th>${__("Compte de charge")}</th><th>${__("Lignes")}</th>`}<th>${__("HT")}</th><th>${__("TVA")}</th><th>${__("TTC")}</th>${sources.map((s) => `<th>${BA_SOURCES[s]}</th>`).join("")}</tr></thead>
      <tbody><tr class="total"><td colspan="${par_ecriture ? 4 : 1}">${__("Total · {0} lignes d’écriture", [td.ecritures])}</td>${par_ecriture ? "" : `<td>${td.ecritures}</td>`}
        ${ba_td(td.ht)}${ba_td(td.tva)}${ba_td(td.ttc)}${sources.map((s) => ba_td(td[s])).join("")}</tr>${vues.map(ligne).join("")}</tbody></table></div>
      ${source.length > vues.length ? `<div class="ba-outils"><button type="button" class="btn btn-default btn-sm" data-action="suite" data-zone="depenses">${__("Afficher la suite ({0} sur {1})", [vues.length, source.length])}</button></div>` : ""}`;
  }

  // Les factures d'achat et les dépenses par écriture, additionnées colonne par colonne.
  total_achats_depenses() {
    const a = this.cache.achats.factures.totaux, d = this.cache.achats.depenses.totaux;
    const cols = ["ht", "tva", "ttc", "virement", "cheque", "especes", "traite", "retenue", "ecriture", "carte", "avoir", "reste"];
    const titres = { ht: __("HT"), tva: __("TVA"), ttc: __("TTC"), ...BA_MODES, reste: __("Reste à payer") };
    const achats = { ...a, reste: a.dette }, depenses = { ...d, avoir: 0, reste: d.a_payer };
    const garde = cols.filter((k) => !ba_nul(achats[k]) || !ba_nul(depenses[k]) || ["ht", "tva", "ttc"].includes(k));
    const ligne = (nom, l, classe) => `<tr class="${classe || ""}"><td style="text-align:left">${nom}</td>${garde.map((k) => ba_td(l[k], k === "reste" ? "alerte" : "")).join("")}</tr>`;
    const somme = Object.fromEntries(garde.map((k) => [k, (achats[k] || 0) + (depenses[k] || 0)]));
    return `<div class="ba-titre">${__("Total des achats et des dépenses en {0}", [this.annee])}</div>
      <div class="ba-cartes">
        ${this.carte(__("Total TTC"), ba_dt(somme.ttc), __("HT {0} · TVA {1}", [ba_dt(somme.ht), ba_dt(somme.tva)]), "bleu")}
        ${this.carte(__("Déjà payé"), ba_dt(somme.ttc - somme.reste), "", "vert")}
        ${this.carte(__("Reste à payer"), ba_dt(somme.reste), "", ba_nul(somme.reste) ? "" : "rouge")}
      </div>
      <div class="ba-defile"><table class="ba-table"><thead><tr><th style="text-align:left"></th>${garde.map((k) => `<th>${titres[k]}</th>`).join("")}</tr></thead>
        <tbody>${ligne(__("Factures d’achat"), achats)}${ligne(__("Dépenses passées par écriture"), depenses)}${ligne(__("Total"), somme, "total")}</tbody></table></div>
      <div class="ba-note">${__("Chaque colonne = factures d’achat + dépenses. TTC = toutes les colonnes de paiement + le reste à payer. Dans « Écriture », les frais d’abord saisis en dépense puis reportés sur une facture d’import s’annulent : ils ne sont comptés qu’une fois. Les paiements de {0} sur des factures des années d’avant ne sont pas dans ce total.", [this.annee])}</div>`;
  }

  peindre_achats() {
    const td = this.cache.achats.depenses.totaux;
    this.$corps.html(`
      <div class="ba-outils"><button type="button" class="btn btn-default btn-sm" data-action="evolution">📈 ${__("Évolution de l’argent sorti (achats et dépenses)")}</button></div>
      <div class="ba-evolution" style="display:none"></div>
      <div class="ba-titre">${__("Factures d’achat")}</div>
      ${this.bloc_factures("achats")}
      <div class="ba-titre">${__("Dépenses passées par écriture")}</div>
      <div class="ba-cartes">
        ${this.carte(__("Dépenses HT en {0}", [this.annee]), ba_dt(td.ht), __("{0} lignes d’écriture · TVA {1} · TTC {2}", [td.ecritures, ba_dt(td.tva), ba_dt(td.ttc)]), "bleu")}
        ${this.carte(__("Payées en espèces"), ba_dt(td.especes), "", "")}
        ${this.carte(__("Payées par la banque"), ba_dt(td.virement + td.cheque + td.traite), __("virement {0} · chèque {1} · traite {2} · carte {3}", [ba_dt(td.virement), ba_dt(td.cheque), ba_dt(td.traite), ba_dt(td.carte)]), "")}
      </div>
      <div class="ba-outils">
        ${this.vues("depenses", ["comptes", __("Par compte")], ["ecritures", __("Écriture par écriture")])}
        <input type="search" class="form-control ba-cherche" data-zone="depenses" placeholder="${__("Chercher un compte ou un libellé")}" value="${ba_esc(this.q.depenses)}">
        <button type="button" class="btn btn-default btn-sm" data-action="exporter" data-quoi="depenses">⬇ ${__("Exporter (Excel)")}</button>
      </div>
      <div class="ba-note">${__("Les écritures qui vont dans un compte de charge, sauf « Dépenses non déclarées », « TVA collectee » et « Timbre Fiscal » (la TVA et le timbre reversés à l’État ne sont pas des charges). HT = la charge, TVA = celle de l’écriture ; les colonnes de paiement, les mêmes que pour les factures d’achat, répartissent le TTC, c’est-à-dire l’argent sorti. Une sortie de banque est un chèque ou une traite quand le libellé de l’écriture le dit (« Chq N° », « Traite ») ; sinon c’est un virement ou un prélèvement. « Reste à payer » = la part d’une dépense pas encore réglée à la fin de l’année ; réglée dans l’année, elle prend le mode de son règlement. « Écriture » = ni caisse ni banque (compte d’attente, reclassement ; un montant négatif est un reclassement vers une facture d’import).")}</div>
      ${ba_nul(td.perso) ? "" : `<div class="ba-note"><b>${__("{0} payés par vous-même (Compte Wassim Euros, Revolut) ne sont pas comptés : {1} lignes retirées.", [ba_dt(td.perso), td.perso_lignes])}</b></div>`}
      <div class="ba-zone" data-zone="depenses">${this.table_depenses()}</div>
      ${this.total_achats_depenses()}`);
  }

  repeindre(zone) {
    this.$corps.find(`.ba-vue[data-zone="${zone}"]`).each((i, b) => $(b).toggleClass("actif", $(b).attr("data-vue") === this.vue[zone]));
    this.$corps.find(`.ba-zone[data-zone="${zone}"]`).html(zone === "depenses" ? this.table_depenses() : this.tables_factures(zone));
  }

  chercher($champ) {
    const q = ($champ.val() || "").trim().toLowerCase();
    if (this.onglet === "stock") { this.recherche_stock = q; this.limite = 200; return this.peindre_table_stock(); }
    if (this.onglet === "ecart_erpnext") { this.recherche_ecart = q; this.limite = 200; return this.peindre_table_ecart(); }
    const zone = $champ.attr("data-zone");
    this.q[zone] = q;
    this.lim[zone] = 300;
    this.repeindre(zone);
  }

  ouvrir($ligne, colonnes) {
    const $suite = $ligne.next("tr.ba-detail");
    if ($suite.length) { $suite.remove(); return null; }
    const $d = $(`<tr class="ba-detail"><td colspan="${colonnes}">${__("Chargement…")}</td></tr>`);
    $ligne.after($d);
    return $d.find("td");
  }

  async detail_tiers($ligne) {
    const $td = this.ouvrir($ligne, 18);
    if (!$td) return;
    const vente = $ligne.attr("data-vente") === "1" ? 1 : 0;
    const annee = $ligne.attr("data-annee") || this.annee;
    const fs = (await frappe.call({ method: BA_API + "detail_tiers", args: { annee, tiers: $ligne.attr("data-tiers"), vente, facture: $ligne.attr("data-facture") || "" } })).message || [];
    const doc = vente ? "sales-invoice" : "purchase-invoice";
    const fin = +annee < new Date().getFullYear() ? __("au 31/12/{0}", [annee]) : __("à ce jour");
    const pastille = (r) => {
      if (r.quand === "annee") return `<span class="ba-pastille encaisse">${vente ? __("encaissé") : __("payé")}</span>`;
      if (r.quand === "depuis") return `<span class="ba-pastille en_attente">${vente ? __("encaissé en {0} : dette de {1}", [String(r.date).slice(0, 4), annee]) : __("payé en {0}", [String(r.date).slice(0, 4)])}</span>`;
      return `<span class="ba-pastille dette">${r.etat === "en_attente" ? __("pas encore encaissé : dette") : r.etat === "impaye" ? __("impayé : dette") : __("dette")}</span>`;
    };
    $td.html(fs.map((f) => `<div class="ba-facture">
      <div class="tete"><a href="/app/${doc}/${encodeURIComponent(f.name)}" target="_blank"><b>${ba_esc(f.numero || f.name)}</b></a>
        ${f.numero && f.numero !== f.name ? `<span class="text-muted">${ba_esc(f.name)}</span>` : ""}
        <span>${ba_jour(f.date)}</span><span><b>${ba_dt(f.ttc)}</b> ${__("TTC")}</span>
        ${ba_nul(f.dette) ? "" : `<span class="ba-pastille reste">${vente ? __("dette {0} : {1}", [fin, ba_dt(f.dette)]) : __("reste à payer {0} : {1}", [fin, ba_dt(f.dette)])}</span>`}</div>
      ${f.reglements.map((r) => `<div class="regl"><span>${ba_jour(r.date)}</span><span>${BA_MODES[r.colonne] || ba_esc(r.colonne)}${r.perte ? ` (${vente ? __("perte de non-paiement") : __("écart d’arrondi")})` : ""}${r.suppose ? ` (${__("sans paiement rattaché")})` : ""}${r.avoir ? ` (${__("avoir")})` : ""}</span>
        <b>${ba_dt(r.montant)}</b>${pastille(r)}<span class="text-muted">${ba_esc(r.libelle)}${r.piece ? ` · ${ba_esc(r.piece)}` : ""}</span></div>`).join("")
        || `<div class="regl"><span class="ba-pastille dette">${vente ? __("aucun paiement : dette") : __("aucun paiement")}</span></div>`}
      ${vente ? "" : this.bloc_postes(f)}</div>`).join("")
      || `<span class="text-muted">${__("Aucune facture.")}</span>`);
  }

  // ─────────────── Évolution de l'argent sorti ───────────────
  // La courbe de la page Caisse Espèces, pour les achats et les dépenses : ce qui est sorti jour après jour, cumulé.
  async basculer_evolution() {
    const $z = this.$corps.find(".ba-evolution");
    if ($z.is(":visible")) return $z.hide();
    $z.show().html(`<div class="ba-vide">${__("Calcul en cours…")}</div>`);
    if (!this.cache_evolution || this.cache_evolution.annee !== this.annee) {
      const annee = this.annee;
      const d = (await frappe.call({ method: BA_API + "evolution", args: { annee } })).message;
      this.cache_evolution = { annee, ...d };
    }
    this.peindre_evolution();
  }

  peindre_evolution() {
    const $z = this.$corps.find(".ba-evolution"), d = this.cache_evolution;
    if (!d || !$z.length) return;
    const mode = this.evo_mode || "especes";
    const garde = d.lignes.filter((l) => mode === "tout" || l.mode === mode);
    const jour = { achat: {}, depense: {} }, mois = Array.from({ length: 12 }, () => ({ achat: 0, depense: 0 }));
    garde.forEach((l) => {
      jour[l.type][l.date] = (jour[l.type][l.date] || 0) + l.montant;
      mois[+l.date.slice(5, 7) - 1][l.type] += l.montant;
    });
    // Un point par jour, du 1er janvier au dernier jour connu (aujourd'hui pour l'année en cours).
    const fin = +this.annee < new Date().getFullYear() ? `${this.annee}-12-31` : frappe.datetime.get_today();
    const labels = [], achats = [], depenses = [], total = [];
    let a = 0, dp = 0;
    for (let c = new Date(`${this.annee}-01-01T00:00:00Z`); c.toISOString().slice(0, 10) <= fin; c.setUTCDate(c.getUTCDate() + 1)) {
      const j = c.toISOString().slice(0, 10);
      a += jour.achat[j] || 0;
      dp += jour.depense[j] || 0;
      labels.push(ba_jour(j));
      achats.push(+a.toFixed(3)); depenses.push(+dp.toFixed(3)); total.push(+(a + dp).toFixed(3));
    }
    const noms = { especes: __("Espèces (caisse)"), cheque: __("Chèque"), virement: __("Virement"), traite: __("Traite"), carte: __("Carte"), tout: __("Tout") };
    const nom_mois = (i) => new Date(Date.UTC(2000, i, 1)).toLocaleDateString("fr-FR", { month: "long", timeZone: "UTC" });
    let cumul = 0;
    const dernier = +fin.slice(5, 7);
    $z.html(`<div class="ba-import">
      <div class="tete"><span class="nom">${__("Argent sorti en {0} : {1}", [this.annee, noms[mode]])}</span>
        <span><b>${ba_dt(a + dp)}</b> · ${__("achats {0} · dépenses {1}", [ba_dt(a), ba_dt(dp)])}</span></div>
      <div class="ba-filtres" style="margin:8px 0">${["especes", "cheque", "virement", "traite", "carte", "tout"].map((m) =>
        `<button type="button" class="ba-filtre ba-evo-mode ${m === mode ? "actif" : ""}" data-mode="${m}">${noms[m]}</button>`).join("")}</div>
      <div class="ba-evo-courbe"></div>
      <div class="ba-defile"><table class="ba-table"><thead><tr><th style="text-align:left">${__("Mois")}</th><th>${__("Factures d’achat")}</th><th>${__("Dépenses")}</th><th>${__("Total du mois")}</th><th>${__("Cumul depuis janvier")}</th></tr></thead>
        <tbody>${mois.slice(0, dernier).map((m, i) => { cumul += m.achat + m.depense;
          return `<tr><td style="text-align:left;text-transform:capitalize">${nom_mois(i)}</td>${ba_td(m.achat)}${ba_td(m.depense)}${ba_td(m.achat + m.depense)}${ba_td(cumul)}</tr>`; }).join("")}
          <tr class="total"><td style="text-align:left">${__("Total")}</td>${ba_td(a)}${ba_td(dp)}${ba_td(a + dp)}<td></td></tr></tbody></table></div>
      <div class="ba-note">${__("Chaque paiement est compté le jour où il est sorti : paiements des factures d’achat datés de {0} (même pour une facture d’une autre année) et dépenses passées par écriture. « Espèces » compte les mêmes paiements que la page Caisse Espèces, mais au jour du paiement : la page, elle, range un paiement à la date de sa facture. Les postes non comptés et ce que vous payez vous-même n’y sont pas.", [this.annee])}</div></div>`);
    new frappe.Chart($z.find(".ba-evo-courbe")[0], {
      data: { labels, datasets: [{ name: __("Total"), values: total, chartType: "line" }, { name: __("Dépenses"), values: depenses, chartType: "line" },
        { name: __("Factures d’achat"), values: achats, chartType: "line" }] },
      type: "axis-mixed", height: 300, colors: ["#7e57c2", "#f59e0b", "#2563eb"],
      lineOptions: { hideDots: 1 }, axisOptions: { xIsSeries: true },
      tooltipOptions: { formatTooltipY: (v) => ba_dt(v) + " DT" },
    });
  }

  // Ce qui a réglé une facture d'achat, poste par poste : le propriétaire coche ce qui ne doit pas compter.
  bloc_postes(f) {
    const ps = f.postes || [];
    if (!ps.length) return "";
    const somme = ps.filter((p) => p.exclu).reduce((x, p) => x + p.montant, 0), n = ps.filter((p) => p.exclu).length;
    return `<details class="ba-import ba-postes" data-facture="${ba_esc(f.name)}" style="margin-top:8px" ${n ? "open" : ""}>
      <summary style="cursor:pointer;font-weight:600">${__("Postes à ne pas compter")}
        <span class="ba-pastille ${n ? "en_attente" : "gris"}">${n ? (n > 1 ? __("{0} cochés · {1} retirés", [n, ba_dt(somme)]) : __("1 coché · {0} retirés", [ba_dt(somme)])) : __("aucun")}</span>
        <span class="text-muted" style="font-weight:400">${f.choisi ? __("votre choix enregistré") : n ? __("choix automatique : payé par vous-même") : ""}</span></summary>
      <div class="ba-note" style="margin:6px 0">${__("Cochez ce qui ne doit pas compter dans la valeur de cette facture, puis enregistrez : la facture, ses colonnes et le stock sont recalculés.")}</div>
      ${ps.map((p) => `<label class="lg"><input type="checkbox" data-id="${ba_esc(p.id)}" data-montant="${p.montant}" ${p.exclu ? "checked" : ""}>
        <span class="m" style="margin-left:0;min-width:110px;text-align:right;font-weight:600">${ba_dt(p.montant)}</span>
        <span>${ba_esc(p.libelle)}${p.tva ? ` <span class="ba-pastille gris">${__("TVA")}</span>` : ""}
        <span class="text-muted">· ${ba_esc(String(p.compte || "").replace(/ - [^-]+$/, ""))} · ${ba_esc(p.piece)}</span></span></label>`).join("")}
      <div class="pied"><span>${__("À retirer")}</span> <b class="ba-somme">${ba_dt(somme)}</b>
        <button type="button" class="btn btn-primary btn-sm" data-action="exclure">${__("Enregistrer")}</button>
        ${f.choisi ? `<button type="button" class="btn btn-default btn-sm" data-action="defaire">↩ ${__("Revenir au choix automatique")}</button>` : ""}</div></details>`;
  }

  cocher_postes($bloc) {
    let somme = 0;
    $bloc.find("input[type=checkbox]:checked").each(function () { somme += parseFloat($(this).attr("data-montant")) || 0; });
    $bloc.find(".ba-somme").text(ba_dt(somme));
  }

  async exclure($bloc, defaire) {
    const exclus = defaire ? [] : $bloc.find("input[type=checkbox]:checked").map(function () { return $(this).attr("data-id"); }).get();
    await frappe.call({ method: BA_API + "exclure_postes", args: { facture: $bloc.attr("data-facture"), exclus, defaire: defaire ? 1 : 0 }, freeze: true });
    delete this.cache.achats;
    delete this.cache.stock;
    delete this.cache.resultat;
    this.cache_evolution = null;
    frappe.show_alert({ message: defaire ? __("Choix oublié : retour à la règle automatique.") : __("Enregistré : les achats et le stock sont recalculés."), indicator: "green" });
    this.aller(this.onglet);
  }

  detail_depense($ligne) {
    const $td = this.ouvrir($ligne, 10);
    if (!$td) return;
    const compte = $ligne.attr("data-compte");
    const ls = this.cache.achats.depenses.ecritures.filter((l) => l.compte === compte);
    $td.html(ls.map((l) => `<div class="ba-facture"><div class="tete"><span>${ba_jour(l.date)}</span><b>${ba_dt(l.ttc)}</b> ${__("TTC")}
      <span class="text-muted">${__("HT {0} · TVA {1}", [ba_dt(l.ht), ba_dt(l.tva)])}</span><span>${ba_esc(l.libelle)}</span>${Object.keys(BA_SOURCES).filter((s) => !ba_nul(l[s])).map((s) => `<span class="ba-pastille gris">${BA_SOURCES[s]}</span>`).join("")}
      <a href="/app/journal-entry/${encodeURIComponent(l.piece)}" target="_blank" class="text-muted">${ba_esc(l.piece)}</a></div></div>`).join(""));
  }

  // ─────────────── Stock ───────────────
  peindre_stock() {
    const d = this.cache.stock, t = d.totaux, s = d.sorties, tr = d.transformations, aj = d.initial.ajouts || {};
    const ec = d.ecarts, df = ec.defectueux, signe = (n) => (n > 0 ? "+ " : n < 0 ? "− " : "") + ba_dt(Math.abs(n));
    const sans_initial = d.initial.type === "aucun", reporte = d.initial.type === "report";
    const sources = Object.keys(BA_COMPOSITION).filter((k) => s.par_source[k]).map((k) => `${s.par_source[k]} ${__("d’après")} ${BA_COMPOSITION[k]}`).join(" · ");
    this.$corps.html(`
      ${this.sous_onglets()}
      ${sans_initial ? `<div class="ba-bandeau"><div class="gros">⚠️ ${__("Le stock initial de {0} n’est pas saisi", [this.annee])}</div>
        <div>${__("Sans lui, le stock ne part que des achats de l’année : beaucoup d’articles sortent sans valeur ou passent en négatif.")}</div></div>` : ""}
      ${reporte ? `<div class="ba-note">${__("Le stock initial de {0} est le stock final calculé de {1} (année de départ : {2}). Un article fini en négatif repart de zéro.", [this.annee, +this.annee - 1, d.initial.depart])}</div>` : ""}
      <div class="ba-cartes">
        ${this.carte(__("Stock initial"), ba_dt(t.valeur_initiale), reporte ? __("{0} articles · repris du stock final de {1}", [d.initial.articles, +this.annee - 1])
          : __("{0} articles saisis", [d.initial.articles]) + (aj.articles ? " · " + __("dont {0} ajoutés pour les négatifs, sans changer le total", [ba_dt(aj.valeur)]) : ""), "")}
        ${this.carte(__("Achats de l’année (HT)"), ba_dt(t.valeur_entree), __("{0} lignes de factures d’achat", [d.entrees.lignes]), "bleu")}
        ${this.carte(__("Coût des ventes"), ba_dt(t.cout_sorties), __("ce que les articles vendus dans l’année vous ont coûté à l’achat : chaque vente sort au coût moyen pondéré du jour, recalculé à chaque achat"), "orange")}
        ${ec.manquants.articles || ec.trouves.articles ? this.carte(__("Écarts d’inventaire"), signe(ec.net),
          (ec.sans_ecarts ? __("au coût moyen, hors résultat") + " · " : "") + __("manquants − {0} · trouvés + {1}", [ba_dt(ec.manquants.valeur), ba_dt(ec.trouves.valeur)]),
          ec.sans_ecarts ? "" : ec.sans_cout.length ? "orange" : "") : ""}
        ${tr.pieces || tr.declarees || tr.inventaires ? this.carte(__("Transformations"), ba_dt(tr.valeur),
          __("valeur passée d’un article à l’autre, à sa date · {0} écritures d’ERPNext, {1} inventaires reconnus, {2} déclarées · {3} articles consommés, {4} produits", [tr.pieces, tr.inventaires, tr.declarees, tr.consommes, tr.produits])
            + " · " + (ba_nul(tr.pertes) ? __("effet sur le stock : 0") : __("effet sur le stock : − {0} (consommé sans rien produire)", [ba_dt(tr.pertes)])), "") : ""}
        ${this.carte(__("Stock final"), ba_dt(t.valeur_finale), __("{0} articles", [t.articles]), "vert")}
        ${d.erpnext ? `<div class="ba-carte bleu ba-cliquable" data-sous="ecart_erpnext" title="${__("Ouvrir la comparaison article par article, pour valider les écarts.")}"><div class="t">${__("Stock dans ERPNext")}</div>
          <div class="n">${ba_qte(d.erpnext.qty_erpnext)} <span style="font-size:13px;font-weight:600">${__("unités")}</span></div>
          <div class="s">${__("au bilan : {0} · en plus + {1} sur {2} articles ({3}) · en moins − {4} · {5} identiques", [ba_qte(d.erpnext.qty_bilan), ba_qte(d.erpnext.en_plus.qty), d.erpnext.en_plus.articles, ba_dt(d.erpnext.en_plus.valeur), ba_qte(d.erpnext.en_moins.qty), d.erpnext.identiques])}${d.erpnext.valides ? " · " + __("{0} validés par vous", [d.erpnext.valides]) : ""}
            <br><b>${__("Valider les écarts ›")}</b></div></div>` : ""}
      </div>
      <div class="ba-outils">
        <button type="button" class="btn btn-primary btn-sm" data-action="stock-initial">📋 ${sans_initial ? __("Saisir le stock initial") : reporte ? __("Saisir un autre stock initial pour {0}", [this.annee]) : __("Modifier le stock initial")}</button>
        ${sans_initial ? "" : `<button type="button" class="btn btn-default btn-sm" data-action="exporter-initial" title="${__("Article par article : ce que vous avez saisi, ce que le rapprochement a retiré, ce qui a été ajouté, et la quantité et la valeur retenues pour le calcul.")}">⬇ ${__("Stock initial (Excel)")}</button>`}
        ${!sans_initial && (t.negatifs || t.sans_valeur || t.decouverts) ? `<button type="button" class="btn btn-default btn-sm" data-action="combler" title="${__("Complète le stock initial pour qu’aucun article ne passe en négatif, à aucune date, sans changer son total.")}">➕ ${__("Combler les négatifs")} (${(t.decouverts || 0)})</button>` : ""}
        ${aj.articles ? `<button type="button" class="btn btn-default btn-sm" data-action="decombler">↩ ${__("Retirer les ajouts")}</button>` : ""}
        ${sans_initial ? "" : `<button type="button" class="btn btn-default btn-sm" data-action="rapprocher" data-defaire="0" data-depart="${d.initial.depart}">🎯 ${d.initial.rapproche ? __("Changer le rapprochement") : __("Rapprocher des quantités d’ERPNext")}</button>`}
        ${!sans_initial && d.initial.rapproche ? `<button type="button" class="btn btn-default btn-sm" data-action="rapprocher" data-defaire="1">↩ ${__("Remettre mon stock initial saisi")}</button>` : ""}
        <button type="button" class="btn btn-default btn-sm" data-action="exporter" data-quoi="stock">⬇ ${__("Exporter (Excel)")}</button>
      </div>
      ${d.initial.rapproche ? `<div class="ba-note">🎯 ${__("Stock initial de {0} recomposé pour que le bilan finisse {1} près des quantités d’ERPNext : {2} unités en moins sur {3} articles ({4} au coût saisi). Sa valeur totale ne change pas ({5}) : le coût de chaque article qui reste monte de {6} %. Votre saisie est gardée : « Remettre mon stock initial saisi » la rend telle quelle.", [d.initial.depart, d.initial.rapproche, ba_qte(aj.retire_qty), aj.retire_articles, ba_dt(aj.retire_valeur), ba_dt(aj.saisi), String(Math.round(((aj.coefficient || 1) - 1) * 1000) / 10).replace(".", ",")])}
        ${(d.initial.rapproche_detail || {}).vise ? `<b>${__("Vous avez visé un stock final {0} de {1} : {2} % du rapprochement sont appliqués.", [d.initial.rapproche_detail.annee_visee, ba_dt(d.initial.rapproche_detail.vise), String(Math.round(d.initial.rapproche_detail.part * 1000) / 10).replace(".", ",")])}</b>` : ""}</div>` : ""}
      ${aj.articles && !d.initial.rapproche ? `<div class="ba-note">➕ ${__("Pour qu’aucun article ne finisse en négatif, {0} articles ont été ajoutés au stock initial de {1}, pour {2}. Le total de votre inventaire ne change pas ({3}) : la valeur de chaque article saisi baisse de {4} % pour absorber ces ajouts. « Retirer les ajouts » remet tout comme avant.", [aj.articles, d.initial.depart, ba_dt(aj.valeur), ba_dt(aj.saisi), String(Math.round((aj.taux || 0) * 100000) / 1000).replace(".", ",")])}</div>` : ""}
      <div class="ba-outils" style="align-items:center;flex-wrap:wrap;gap:6px">
        <span title="${__("Ce choix ne vaut que pour l’année affichée. Les transformations restent à leur date dans les trois cas.")}"><b>${__("Écarts d’inventaire de {0}", [this.annee])}</b> :</span>
        ${[["inventaires", __("Inventaires d’ERPNext"), __("Les écarts des inventaires faits dans ERPNext cette année, réunis par article et constatés en fin d’année.")],
           ["aucun", __("Aucun"), __("Aucun écart d’inventaire cette année, ni en quantité ni en valeur.")],
           ["erpnext", __("Finir aux quantités d’ERPNext"), __("Un seul écart par article en fin d’année, calculé : le stock du bilan finit l’année aux quantités d’ERPNext.")]]
          .map(([m, nom, aide]) => `<button type="button" class="btn btn-xs ${(ec.mode || "inventaires") === m ? "btn-primary" : "btn-default"}" ${(ec.mode || "inventaires") === m ? "disabled" : `data-action="choisir-ecarts" data-mode="${m}"`} title="${aide}">${nom}</button>`).join("")}
      </div>
      ${ec.mode === "erpnext" ? `<div class="ba-note">🎯 ${__("{0} finit aux quantités d’ERPNext : à la place des inventaires, un seul écart par article est constaté en fin d’année, au coût moyen pondéré — {1} articles en trop au bilan sortent pour {2}, {3} articles qui lui manquaient entrent pour {4}.", [this.annee, ec.manquants.articles, ba_dt(ec.manquants.valeur), ec.trouves.articles, ba_dt(ec.trouves.valeur)])}</div>` : ""}
      ${ec.mode === "aucun" ? `<div class="ba-note">🚫 ${__("Aucun écart d’inventaire n’est compté en {0} : les quantités ne suivent pas les inventaires de cette année.", [this.annee])}</div>` : ""}
      <div class="ba-note">${__("Stock calculé d’après les factures, pas un inventaire : entrées = factures d’achat, sorties = factures de vente.")}
        ${__("{0} lignes d’articles et {1} lignes d’ensembles sorties par leurs composants", [s.lignes_stock, s.lignes_ensemble])}${sources ? ` (${sources})` : ""}.
        ${s.sans_composition.length ? `<b>${__("{0} lignes d’ensemble sans composition connue.", [s.sans_composition.length])}</b>` : ""}</div>
      ${tr.pieces || tr.declarees || tr.inventaires ? `<div class="ba-note">🔁 ${__("Transformations : {0} écritures de reconditionnement ou d’échange prises dans ERPNext", [tr.pieces])}${tr.inventaires ? ", " + __("{0} inventaires qui étaient en réalité des transformations (les pièces baissent, le produit monte)", [tr.inventaires]) : ""}${tr.declarees ? " " + __("et {0} transformations que vous avez déclarées", [tr.declarees]) : ""}.
        ${__("{0} articles consommés, {1} articles produits : {2} de valeur passent des uns aux autres, au coût des factures. Une transformation ne crée pas de valeur.", [tr.consommes, tr.produits, ba_dt(tr.valeur)])}
        ${ba_nul(tr.pertes) ? "" : __("{0} consommés sans rien produire sortent du stock (perte).", [ba_dt(tr.pertes)])}</div>` : ""}

      ${this.bloc_ecarts(ec, df, signe)}

      <div class="ba-titre">${__("Factures d’import")}</div>
      <div class="ba-note">${__("Règle du comptable : pour le stock, un import vaut sa valeur en douane + le transport maritime + le transitaire + le transport + les droits de douane + les frais locaux. Ouvrez « Valeur pour le stock », tapez ces montants, enregistrez : les prix de toutes les lignes de la facture prennent le même coefficient. Tant que rien n’est saisi, la valeur est le hors taxe de la facture moins les postes non comptés des achats.")}</div>
      <div class="ba-imports">${d.imports.map((i) => this.bloc_import(i)).join("") || `<div class="ba-note">${__("Aucune facture d’import cette année.")}</div>`}</div>

      <div class="ba-titre">${__("Articles")}</div>
      <div class="ba-outils">
        <input type="search" class="form-control ba-cherche" placeholder="${__("Chercher un article")}" value="${ba_esc(this.recherche_stock || "")}">
        <div class="ba-filtres">
          <button type="button" class="ba-filtre" data-filtre="tous">${__("Tous")} (${t.articles})</button>
          <button type="button" class="ba-filtre" data-filtre="negatif">${__("Stock négatif")} (${t.negatifs})</button>
          <button type="button" class="ba-filtre" data-filtre="sans_valeur">${__("Sortis sans valeur")} (${t.sans_valeur})</button>
          ${t.avances ? `<button type="button" class="ba-filtre" data-filtre="avance" title="${__("Articles vendus avant un achat dont la facture est déjà saisie mais datée de l’année suivante. La facture reste dans son année : l’article finit celle-ci en négatif, au prix de cet achat, sans rien ajouter au stock initial ; l’achat le couvre à sa date.")}">${__("Vendus avant l’achat")} (${t.avances})</button>` : ""}
          <button type="button" class="ba-filtre" data-filtre="decouvert" title="${__("Articles dont le stock passe sous zéro à une date de l’année : plus de ventes, de transformations ou de manquants que de stock initial et d’achats à cette date. La vente sort au dernier coût connu, puis prend le prix de l’achat qui la couvre.")}">${__("En négatif en cours d’année")} (${t.decouverts || 0})</button>
          <button type="button" class="ba-filtre" data-filtre="manquant">${__("Manquants à l’inventaire")} (${ec.manquants.articles})</button>
          <button type="button" class="ba-filtre" data-filtre="trouve">${__("Trouvés en plus")} (${ec.trouves.articles})</button>
          <button type="button" class="ba-filtre" data-filtre="a_verifier">${__("À vérifier")} (${ec.sans_cout.length})</button>
        </div>
      </div>
      <div class="ba-table-stock"></div>`);
    this.$corps.find(`.ba-filtre[data-filtre="${this.filtre_stock}"]`).addClass("actif");
    this.peindre_table_stock();
  }

  lignes_stock() {
    const q = this.recherche_stock || "";
    const f = this.filtre_stock;
    const garde = (l) => f === "tous" || (f === "manquant" ? l.qty_ecart < 0 : f === "trouve" ? l.qty_ecart > 0 : l.alertes.includes(f));
    return this.cache.stock.lignes.filter((l) => garde(l) && (!q || (l.item_code + " " + l.nom).toLowerCase().includes(q)));
  }

  // Écarts d'inventaire de l'année : ce qui manque est une perte, ce qui est en plus un gain ; ce qui n'a aucun coût
  // attend qu'on dise d'où il vient ou ce qu'il vaut.
  bloc_ecarts(ec, df, signe) {
    if (!ec.manquants.articles && !ec.trouves.articles && !ec.correspondances.length && !ec.fixees.length && !df.articles && !df.rebut.articles
        && !(ec.inventaires && (ec.inventaires.probables.length || ec.inventaires.confirmes.length || ec.inventaires.refuses.length))) return "";
    const vient = (a) => `<button type="button" class="btn btn-default btn-xs" data-action="vient-de" data-article="${ba_esc(a)}">🔁 ${__("Vient d’un autre article")}</button>`;
    const geste = (a, v) => `${vient(a)}
      <button type="button" class="btn btn-default btn-xs" data-action="fixer-valeur" data-article="${ba_esc(a)}" data-valeur="${v}">✏️ ${__("Fixer sa valeur")}</button>`;
    const retirer = (de, vers) => `<button type="button" class="btn btn-default btn-xs" data-action="retirer-declaration" data-de="${ba_esc(de || "")}" data-vers="${ba_esc(vers)}">↩ ${__("Retirer")}</button>`;
    const declare = ec.correspondances.length + ec.fixees.length;
    const iv = ec.inventaires || { probables: [], confirmes: [], refuses: [] };
    const choisir = (piece, choix, texte) => `<button type="button" class="btn btn-default btn-xs" data-action="inventaire" data-piece="${ba_esc(piece)}" data-choix="${choix}">${texte}</button>`;
    const mouvement = (x) => x.lignes.map((l) => `<span style="white-space:nowrap" title="${ba_esc(l.nom)}"><b>${l.qty > 0 ? "+" : "−"} ${ba_qte(Math.abs(l.qty))}</b> ${ba_esc(l.item_code)}</span>`).join(" · ");
    const jour = (d) => frappe.datetime.str_to_user(d);
    const decides = iv.confirmes.length + iv.refuses.length;
    return `<div class="ba-titre">${__("Écarts d’inventaire")}</div>
      <div class="ba-note">📦 ${__("D’après les inventaires de l’année dans ERPNext, tous dépôts réunis (magasin, hall, véhicules, techniciens, défectueux).")}
        ${__("Un inventaire ne change jamais le coût moyen pondéré d’un article : ce qui manque sort à ce coût, ce qui est trouvé en plus entre à ce coût.")}
        ${ec.sans_ecarts ? __("Vous avez choisi de ne pas compter les écarts : des inventaires, il ne reste dans le résultat que les transformations (celles que vos reconditionnements prouvent, et celles qui y ressemblent tant que vous ne dites pas « vrai écart »).")
          + " " + __("{0} articles manquants sortent du stock pour {1} ; {2} articles trouvés en plus y entrent pour {3}. Le stock final en tient compte. Le résultat, lui, ne compte pas leur effet net de {4} — sauf les articles dont vous avez fixé la valeur ou déclaré la transformation.", [ec.manquants.articles, ba_dt(ec.manquants.valeur), ec.trouves.articles, ba_dt(ec.trouves.valeur), signe(ec.hors_resultat)])
          : __("{0} articles manquants : ils sortent du stock à leur coût moyen, {1} de perte.", [ec.manquants.articles, ba_dt(ec.manquants.valeur)])}
        ${ec.sans_ecarts ? "" : ec.expliques_seuls
          ? __("{0} articles trouvés en plus entrent à leur coût moyen pour {1} ; seuls ceux que vous avez expliqués comptent dans le résultat : {2} en sont retirés ({3} articles non comptés, dont ceux sans aucun coût, entrés sans valeur).", [ec.trouves.articles, ba_dt(ec.trouves.valeur), ba_dt(ec.hors_resultat), ec.non_comptes.articles])
          : __("{0} articles trouvés en plus : ils entrent à leur coût moyen, {1} de gain.", [ec.trouves.articles, ba_dt(ec.trouves.valeur)])}
        <b>${__("Effet sur le stock final : {0}.", [signe(ec.net)])}</b></div>
      <div class="regl"><span>${__("Écarts d’inventaire")} : <b>${ec.sans_ecarts ? __("non comptés, sauf les transformations") : __("comptés (perte et gain)")}</b></span>
        <button type="button" class="btn ${ec.sans_ecarts ? "btn-default" : "btn-primary"} btn-xs" data-action="compter-ecarts" data-compter="${ec.sans_ecarts ? 1 : 0}">${ec.sans_ecarts ? "↩ " + __("Compter de nouveau les écarts") : "🚫 " + __("Ne pas compter les écarts")}</button></div>
      ${ec.sans_ecarts && ec.perdus.articles ? `<details class="ba-import"><summary style="cursor:pointer;font-weight:600">📉 ${__("{0} articles dont il ne reste rien", [ec.perdus.articles])}
          <span class="ba-pastille gris">− ${ba_dt(ec.perdus.valeur)}</span></summary>
        <div class="ba-note" style="margin:6px 0">${__("L’inventaire les a mis à zéro : aucune unité ne reste pour porter leur valeur, elle sort donc du stock.")}</div>
        <div class="ba-defile"><table class="ba-table"><thead><tr><th>${__("Article")}</th><th>${__("Manquants")}</th><th>${__("Valeur sortie")}</th></tr></thead>
          <tbody>${ec.perdus.lignes.map((l) => `<tr><td><b>${ba_esc(l.item_code)}</b> <span class="text-muted">${ba_esc(l.nom)}</span></td><td>${ba_qte(l.qty)}</td><td>${ba_dt(l.montant)}</td></tr>`).join("")}</tbody></table></div></details>` : ""}
      ${ec.sans_ecarts ? "" : `<div class="regl"><span>${__("Articles trouvés en plus")} : <b>${ec.expliques_seuls ? __("comptés seulement s’ils sont expliqués") : __("tous comptés, à leur coût")}</b></span>
        <button type="button" class="btn btn-default btn-xs" data-action="compter-trouves" data-expliques="${ec.expliques_seuls ? 0 : 1}">${ec.expliques_seuls ? "↩ " + __("Les compter tous à leur coût") : "🙈 " + __("Ne compter que ceux qui sont expliqués")}</button></div>`}
      ${(ec.expliques_seuls || ec.sans_ecarts) && ec.non_comptes.articles ? `<details class="ba-import"><summary style="cursor:pointer;font-weight:600">🙈 ${__("{0} articles trouvés en plus non comptés", [ec.non_comptes.articles])}
          <span class="ba-pastille gris">${ba_dt(ec.non_comptes.valeur)}</span></summary>
        <div class="ba-note" style="margin:6px 0">${__("Pour en compter un, dites d’où il vient : la valeur de l’article manquant passera à celui-ci.")}</div>
        <div class="ba-defile"><table class="ba-table"><thead><tr><th>${__("Article")}</th><th>${__("Trouvés")}</th><th>${__("Vaudrait, l’unité")}</th><th>${__("Non compté")}</th><th></th></tr></thead>
          <tbody>${ec.non_comptes.lignes.map((l) => `<tr><td><b>${ba_esc(l.item_code)}</b> <span class="text-muted">${ba_esc(l.nom)}</span></td>
            <td>${ba_qte(l.qty)}</td><td>${ba_dt(l.valeur)}</td><td>${ba_dt(l.montant)}</td><td style="text-align:right;white-space:nowrap">${vient(l.item_code)}</td></tr>`).join("")}</tbody></table></div></details>` : ""}
      ${ec.sans_cout.length ? `<details class="ba-import" open><summary style="cursor:pointer;font-weight:600">⚠️ ${__("{0} articles trouvés en plus sans aucun coût", [ec.sans_cout.length])}
          <span class="ba-pastille en_attente">${ec.expliques_seuls || ec.sans_ecarts ? __("non comptés") : __("{0} à vérifier", [ba_dt(ec.valeur_sans_cout)])}</span></summary>
        <div class="ba-note" style="margin:6px 0">${__("Jamais achetés et absents du stock initial : ce sont le plus souvent des articles fabriqués (reconditionnés, machines montées). En attendant, leur valeur est estimée d’après leur prix de vente hors taxe : prix × la part que le coût représente d’habitude dans le prix (celle de leur groupe d’articles, sinon de tout le stock). Dites d’où chacun vient — sa valeur sera alors celle de l’article dont il est fait — ou fixez sa valeur.")}</div>
        <div class="ba-defile"><table class="ba-table"><thead><tr><th>${__("Article")}</th><th>${__("Trouvés")}</th><th>${__("Prix de vente HT")}</th><th>${__("Valeur estimée, l’unité")}</th><th>${ec.expliques_seuls || ec.sans_ecarts ? __("Vaudrait") : __("Compté pour")}</th><th></th></tr></thead>
          <tbody>${ec.sans_cout.slice().sort((x, y) => y.montant - x.montant).map((l) => `<tr><td><b>${ba_esc(l.item_code)}</b> <span class="text-muted">${ba_esc(l.nom)}</span></td>
            <td>${ba_qte(l.qty)}</td>
            <td>${l.estimation ? ba_dt(l.estimation.prix) : `<span class="text-muted">${__("aucun")}</span>`}</td>
            <td title="${l.estimation ? ba_esc(__("Valeur ERPNext : {0}", [ba_dt(l.estimation.erpnext)])) : ""}">${ba_dt(l.valeur)}
              <div class="text-muted" style="font-size:11px">${l.estimation ? __("{0} % du prix ({1})", [Math.round(l.estimation.taux * 100), l.estimation.base === "groupe" ? __("son groupe") : __("tout le stock")]) : __("valeur ERPNext")}</div></td>
            <td><b>${ba_dt(l.montant)}</b></td><td style="text-align:right;white-space:nowrap">${geste(l.item_code, l.valeur)}</td></tr>`).join("")}</tbody></table></div></details>` : ""}
      ${iv.probables.length ? `<details class="ba-import" open><summary style="cursor:pointer;font-weight:600">🔁 ${__("{0} inventaires qui ressemblent à une transformation", [iv.probables.length])}
          <span class="ba-pastille en_attente">${ec.sans_ecarts ? __("comptés comme des transformations") : __("à vous de dire")}</span></summary>
        <div class="ba-note" style="margin:6px 0">${__("Dans le même inventaire, un article baisse et un autre du même groupe monte. Si c’était une transformation (ou une erreur de référence), la valeur de ce qui baisse passe à ce qui monte : ni perte ni gain. Sinon, cela reste un écart.")}
          ${ec.sans_ecarts ? __("Tant que vous n’avez rien dit, ils sont comptés comme des transformations.") : ""}</div>
        <div class="ba-defile"><table class="ba-table"><thead><tr><th>${__("Inventaire")}</th><th style="text-align:left">${__("Ce qui baisse, ce qui monte")}</th><th>${__("Valeur en jeu")}</th><th></th></tr></thead>
          <tbody>${iv.probables.map((x) => `<tr><td style="white-space:nowrap">${jour(x.date)} <span class="text-muted">${ba_esc(x.piece)}</span></td><td style="text-align:left">${mouvement(x)}</td><td>${ba_dt(x.valeur)}</td>
            <td style="text-align:right;white-space:nowrap">${choisir(x.piece, "transformation", "✅ " + __("Transformation"))} ${choisir(x.piece, "ecart", "❌ " + __("Vrai écart"))}</td></tr>`).join("")}</tbody></table></div></details>` : ""}
      ${decides ? `<details class="ba-import"><summary style="cursor:pointer;font-weight:600">🔁 ${__("Inventaires que vous avez tranchés")} <span class="ba-pastille gris">${decides}</span></summary>
        <div class="ba-defile"><table class="ba-table"><tbody>
          ${iv.confirmes.map((x) => ({ x, dit: __("transformation") })).concat(iv.refuses.map((x) => ({ x, dit: __("vrai écart") }))).map(({ x, dit }) => `<tr><td style="white-space:nowrap">${jour(x.date)} <span class="text-muted">${ba_esc(x.piece)}</span></td>
            <td style="text-align:left">${mouvement(x)}</td><td><b>${dit}</b></td><td style="text-align:right">${choisir(x.piece, "", "↩ " + __("Revenir"))}</td></tr>`).join("")}</tbody></table></div></details>` : ""}
      ${declare ? `<details class="ba-import"><summary style="cursor:pointer;font-weight:600">✅ ${__("Ce que vous avez déclaré")} <span class="ba-pastille gris">${declare}</span></summary>
        ${ec.correspondances.map((c) => `<div class="regl"><span><b>${ba_qte(c.qty_de)} ${ba_esc(c.de)}</b> → <b>${ba_qte(c.qty_vers)} ${ba_esc(c.vers)}</b></span>
          <span class="text-muted">${c.applique ? __("cette année : {0} deviennent {1}, {2} de valeur suivent", [ba_qte(c.applique.qty_de), ba_qte(c.applique.qty_vers), ba_dt(c.applique.valeur)]) : __("rien à transformer cette année")}</span>
          ${retirer(c.de, c.vers)}</div>`).join("")}
        ${ec.fixees.map((c) => `<div class="regl"><span><b>${ba_esc(c.item_code)}</b> <span class="text-muted">${ba_esc(c.nom)}</span></span><span>${__("{0} l’unité", [ba_dt(c.valeur)])}</span>
          <span class="text-muted">${c.applique ? __("cette année : {0} trouvés, comptés pour {1}", [ba_qte(c.applique.qty), ba_dt(c.applique.montant)]) : __("pas trouvé en plus cette année")}</span>
          ${retirer("", c.item_code)}</div>`).join("")}</details>` : ""}
      ${df.articles || df.rebut.articles ? `<details class="ba-import"><summary style="cursor:pointer;font-weight:600">🛠 ${__("Articles défectueux")}
          <span class="ba-pastille gris">${__("{0} en attente au dépôt · {1} sortis dans l’année", [ba_dt(df.valeur), ba_dt(df.rebut.valeur)])}</span></summary>
        <div class="ba-note" style="margin:6px 0">${__("Au 31/12, {0} articles ({1} pièces) sont au dépôt des défectueux : ils sont encore comptés dans le stock final, à leur coût, pour {2}.", [df.articles, ba_qte(df.qty), ba_dt(df.valeur)])}
          ${__("Sortis de ce dépôt par inventaire pendant l’année (jetés) : {0} pièces, {1} — déjà dans la perte des manquants ci-dessus.", [ba_qte(df.rebut.qty), ba_dt(df.rebut.valeur)])}</div>
        ${df.lignes.map((l) => `<div class="regl"><span><b>${ba_esc(l.item_code)}</b> <span class="text-muted">${ba_esc(l.nom)}</span></span><span>${ba_qte(l.qty)}</span><b>${ba_dt(l.valeur)}</b></div>`).join("")}</details>` : ""}`;
  }

  declarer_transformation(article) {
    frappe.prompt([
      { fieldname: "de", fieldtype: "Link", options: "Item", label: __("Article dont il est fait"), reqd: 1 },
      { fieldname: "qty_de", fieldtype: "Data", label: __("Quantité de cet article utilisée"), default: "1", reqd: 1 },
      { fieldname: "qty_vers", fieldtype: "Data", label: __("Quantité de {0} obtenue", [article]), reqd: 1,
        description: __("Exemple : avec 1 bidon de 25 kg on obtient 25 bouteilles d’un litre → 1 et 25.") },
    ], async (v) => {
      await frappe.call({ method: BA_API + "declarer_transformation", args: { annee: this.annee, de: v.de, qty_de: v.qty_de, vers: article, qty_vers: v.qty_vers }, freeze: true });
      frappe.show_alert({ indicator: "green", message: __("Enregistré : la valeur suit l’article d’origine, chaque année où l’inventaire le montre.") }, 7);
      this.cache = {};
      this.aller(this.onglet);
    }, __("D’où vient {0} ?", [article]), __("Enregistrer"));
  }

  fixer_valeur(article, valeur) {
    frappe.prompt([{ fieldname: "valeur", fieldtype: "Data", label: __("Valeur d’une unité, hors taxe (montant ou formule)"), reqd: 1,
      default: valeur ? String(valeur).replace(".", ",") : "", description: __("Pour une machine montée : la somme du coût de ses pièces.") }], async (v) => {
      await frappe.call({ method: BA_API + "fixer_valeur_article", args: { annee: this.annee, article, valeur: v.valeur }, freeze: true });
      this.cache = {};
      this.aller(this.onglet);
    }, __("Valeur de {0}", [article]), __("Enregistrer"));
  }

  async decider_inventaire(piece, choix) {
    await frappe.call({ method: BA_API + "decider_inventaire", args: { annee: this.annee, piece, choix }, freeze: true });
    this.cache = {};
    this.aller(this.onglet);
  }

  compter_ecarts(compter) {
    const suite = async () => {
      await frappe.call({ method: BA_API + "compter_ecarts", args: { annee: this.annee, compter: compter ? 1 : 0 }, freeze: true });
      this.cache = {};
      this.aller(this.onglet);
    };
    if (compter) return suite();
    frappe.confirm(__("Ne plus compter les écarts d’inventaire ? Il ne restera que les transformations (prouvées, ou qui y ressemblent). Les quantités suivront toujours l’inventaire, mais la valeur ne bougera plus : ni perte pour un manquant, ni gain pour un trouvé en plus. Cela vaut pour toutes les années et se défait d’un clic."), suite);
  }

  // Les écarts d'inventaire de l'année affichée : ceux d'ERPNext, aucun, ou un écart de fin d'année vers ERPNext.
  choisir_ecarts(mode) {
    const questions = {
      inventaires: __("Reprendre pour {0} les écarts des inventaires d’ERPNext ? Ils sont réunis par article et constatés en fin d’année, au coût moyen pondéré.", [this.annee]),
      aucun: __("Ne compter aucun écart d’inventaire en {0} ? Les quantités ne suivront plus les inventaires de cette année ; les transformations restent à leur date. Des articles peuvent alors passer en négatif : le bouton « Combler les négatifs » complète le stock initial sans changer son total.", [this.annee]),
      erpnext: __("Finir {0} aux quantités d’ERPNext ? Un seul écart par article est constaté en fin d’année, à la place des inventaires : ce que le bilan a en trop sort au coût moyen pondéré, ce qui lui manque entre à ce coût. Le stock final baisse de la valeur de ce qui a été livré sans facture.", [this.annee]),
    };
    frappe.confirm(questions[mode] + " " + __("Ce choix ne vaut que pour {0} et se change d’un clic.", [this.annee]), async () => {
      await frappe.call({ method: BA_API + "choisir_ecarts", args: { annee: this.annee, mode }, freeze: true });
      this.cache = {};
      this.aller(this.onglet);
    });
  }

  compter_trouves(expliques) {
    const suite = async () => {
      await frappe.call({ method: BA_API + "compter_trouves", args: { annee: this.annee, expliques_seuls: expliques ? 1 : 0 }, freeze: true });
      this.cache = {};
      this.aller(this.onglet);
    };
    if (!expliques) return suite();
    frappe.confirm(__("Ne compter que les articles trouvés en plus que vous avez expliqués (venus d’un autre article, ou de valeur fixée) ? Les autres entreront en quantité, sans valeur : le stock final et le résultat baissent d’autant, pour toutes les années. Vous pouvez revenir en arrière d’un clic."), suite);
  }

  retirer_declaration(de, vers) {
    frappe.confirm(de ? __("Retirer la transformation {0} → {1} ?", [de, vers]) : __("Retirer la valeur fixée de {0} ? Il reprendra la valeur estimée d’après son prix de vente.", [vers]), async () => {
      await frappe.call({ method: BA_API + "retirer_transformation", args: { vers, de: de || null }, freeze: true });
      this.cache = {};
      this.aller(this.onglet);
    });
  }

  // ─────────────── Stock du bilan face à ERPNext, en quantité, à la fin de l'année ───────────────
  peindre_ecart_erpnext() {
    const d = this.cache.ecart_erpnext, t = d.totaux, v = t.valides || { articles: 0, valeur: 0 };
    const inv = d.inventaire || { net: 0, manquants: 0, trouves: 0, articles: 0, limite: null };
    const hors = inv.limite && Math.abs(inv.net) > inv.limite + 0.01;
    this.filtre_ecart = this.filtre_ecart || "differents";
    const f = (cle, nom, n) => `<button type="button" class="ba-filtre ${this.filtre_ecart === cle ? "actif" : ""}" data-ecart="${cle}">${nom} (${n})</button>`;
    const signe = (n, fmt) => (ba_nul(n) ? "0" : (n > 0 ? "+ " : "− ") + fmt(Math.abs(n)));
    this.$corps.html(`
      ${this.sous_onglets()}
      <div class="ba-note">📦 ${d.en_cours ? __("Au {0} (l’année {1} n’est pas finie)", [ba_jour(d.date), this.annee]) : __("Au {0}", [ba_jour(d.date)])} :
        ${__("la quantité de chaque article d’après le bilan (stock initial + factures d’achat − factures de vente, transformations et inventaires compris) face à la quantité dans ERPNext, tous dépôts réunis.")}
        ${__("Écart = bilan − ERPNext : en plus, le bilan garde des unités qu’ERPNext n’a plus (livrées sans facture, par exemple) ; en moins, ERPNext en a que le bilan ne connaît pas (reçues sans facture d’achat).")}
        <br>✔ ${__("Valider un article, c’est décider de sa quantité de fin d’année dans le bilan : un écart d’inventaire de fin d’année l’y amène, au coût moyen pondéré, à la place de celui des inventaires d’ERPNext. Les autres articles ne changent pas. À la main, ligne par ligne, ou en le demandant à l’assistant.")}
        ${d.mode === "erpnext" ? `<br><b>${__("Vous avez choisi de finir {0} aux quantités d’ERPNext : tous les articles y sont déjà ramenés, sauf ceux que vous validez à une autre quantité.", [this.annee])}</b>` : ""}
        ${d.decouverts ? `<br><b>⚠️ ${__("{0} articles passent en négatif cette année : ouvrez « Calcul du stock » et pressez « Combler les négatifs ».", [d.decouverts])}</b>` : ""}
        ${d.initial_connu ? "" : `<br><b>${__("Le stock initial n’est pas saisi : le bilan ne part que des achats de l’année.")}</b>`}</div>
      <div class="ba-cartes">
        ${this.carte(__("Quantité au bilan"), ba_qte(t.qty_bilan), __("{0} articles, toutes unités confondues", [t.articles]), "")}
        ${this.carte(__("Quantité dans ERPNext"), ba_qte(t.qty_erpnext), __("tous dépôts réunis"), "bleu")}
        ${this.carte(__("En plus au bilan"), "+ " + ba_qte(t.en_plus.qty), __("{0} articles · {1} au coût moyen", [t.en_plus.articles, ba_dt(t.en_plus.valeur)]), "orange")}
        ${this.carte(__("En moins au bilan"), "− " + ba_qte(t.en_moins.qty), __("{0} articles · {1} au coût moyen", [t.en_moins.articles, ba_dt(t.en_moins.valeur)]), "rouge")}
        ${this.carte(__("Identiques"), String(t.identiques), __("articles à la même quantité des deux côtés"), "vert")}
        ${this.carte(__("Validés par vous"), String(v.articles), v.articles ? __("articles dont vous avez fixé la quantité de fin d’année") : __("aucun article pour l’instant"), v.articles ? "vert" : "")}
        ${this.carte(__("Inventaire de fin {0} : valeur", [this.annee]), signe(inv.net, ba_dt),
          (inv.articles ? __("manquants − {0} · trouvés + {1} · {2} articles", [ba_dt(inv.manquants), ba_dt(inv.trouves), inv.articles]) : __("aucun écart d’inventaire compté pour l’instant"))
          + " · " + (inv.limite ? (hors ? __("hors de votre limite de ± {0}", [ba_dt(inv.limite)]) : __("dans votre limite de ± {0}", [ba_dt(inv.limite)])) : __("aucune limite fixée")),
          hors ? "rouge" : inv.articles ? "vert" : "")}
      </div>
      <div class="ba-inv"></div>
      <details class="ba-ia-pli" ${this.ia_ouvert ? "open" : ""}><summary>🤖 ${__("Autre demande : écrire à l’assistant")}</summary><div class="ba-ia"></div></details>
      <div class="ba-outils">
        <input type="search" class="form-control ba-cherche" placeholder="${__("Chercher un article")}" value="${ba_esc(this.recherche_ecart || "")}">
        <div class="ba-filtres">
          ${f("differents", __("Avec un écart"), t.en_plus.articles + t.en_moins.articles)}${f("plus", __("En plus au bilan"), t.en_plus.articles)}
          ${f("moins", __("En moins au bilan"), t.en_moins.articles)}${f("valides", __("Validés"), v.articles)}${f("identiques", __("Identiques"), t.identiques)}${f("tous", __("Tous"), t.articles)}
        </div>
        <button type="button" class="btn btn-primary btn-sm" data-action="valider-affiches" title="${__("Valide à la quantité d’ERPNext tous les articles en écart de la liste affichée (filtre et recherche compris).")}">✔ ${__("Valider les articles affichés")}</button>
        ${v.articles ? `<button type="button" class="btn btn-default btn-sm" data-action="devalider-tout">↩ ${__("Retirer mes validations ({0})", [v.articles])}</button>` : ""}
        <button type="button" class="btn btn-default btn-sm" data-action="exporter" data-quoi="ecart_erpnext">⬇ ${__("Exporter (Excel)")}</button>
      </div>
      <div class="ba-table-ecart"></div>`);
    this.peindre_inventaire();
    this.peindre_ia();
    this.peindre_table_ecart();
  }

  // ── L'inventaire de fin d'année : préparé d'un clic d'après ses règles, montré avant d'être validé ──
  table_inventaire(lignes, total, actions) {
    const signe = (n, fmt) => (ba_nul(n) ? "–" : (n > 0 ? "+ " : "− ") + fmt(Math.abs(n)));
    const q = (n) => (ba_nul(n) ? "–" : ba_qte(n));
    const retenue = (l) => this.valeur_retenue(l);
    const marques = (l) => (l.releve ? ` <span class="ba-pastille gris" title="${__("Facturé l’année suivante : le bilan le garde jusqu’à sa facture.")}">${__("gardé pour {0}", [+this.annee + 1])}</span>` : "")
      + (l.laisse ? ` <span class="ba-pastille en_attente" title="${__("Unités laissées pour tenir votre limite.")}">${__("{0} laissées", [ba_qte(l.laisse)])}</span>` : "");
    return `<table class="ba-table"><thead><tr><th>${__("Article")}</th><th>${__("Avant inventaire")}</th><th>${__("Dans ERPNext")}</th>
        <th>${__("Retenu après inventaire")}</th><th title="${__("Ce que l’inventaire ajoute (+) ou retire (−) du stock du bilan.")}">${__("Écart d’inventaire")}</th>
        <th>${__("Valeur de l’écart")}</th><th title="${__("Quantité retenue × coût moyen pondéré : ce que l’article vaut dans le stock final.")}">${__("Valeur retenue")}</th>
        <th title="${__("Quantité retenue − quantité d’ERPNext.")}">${__("Reste face à ERPNext")}</th>
        ${actions ? `<th title="${__("Jusqu’où vous pouvez descendre avec le crayon : en dessous, l’article passerait en négatif l’année suivante, et le bilan remet ce minimum tout seul.")}">${__("Minimum possible")}</th><th></th>` : ""}</tr></thead><tbody>
      <tr style="font-weight:700;background:var(--subtle-fg,#f3f4f6)"><td>${__("Total ({0} articles)", [total.articles])}</td><td></td><td></td><td></td><td></td>
        <td>${signe(total.valeur, ba_dt)}</td><td>${ba_dt(total.retenue)}</td><td></td>${actions ? "<td></td><td></td>" : ""}</tr>
      ${lignes.map((l) => `<tr ${actions ? `class="ligne" data-article="${ba_esc(l.item_code)}"` : ""}><td><b>${ba_esc(l.item_code)}</b> <span class="text-muted">${ba_esc(l.nom)}</span></td>
        <td>${q(l.avant)}</td><td>${q(l.erp)}</td><td style="white-space:nowrap"><b>${q(l.qty)}</b>${marques(l)}</td>
        <td class="${ba_nul(l.ecart) ? "zero" : ""}"><b>${signe(l.ecart, ba_qte)}</b></td><td class="${ba_nul(l.valeur) ? "zero" : ""}">${l.valeur == null ? "–" : signe(l.valeur, ba_dt)}</td>
        <td>${retenue(l) == null ? "–" : ba_dt(retenue(l))}</td><td class="${ba_nul(l.qty - l.erp) ? "zero" : ""}">${signe(l.qty - l.erp, ba_qte)}</td>
        ${actions ? `<td class="${l.plancher != null && l.qty > l.plancher + 1e-6 ? "" : "zero"}" title="${l.plancher != null && l.qty > l.plancher + 1e-6 ? __("Vous pouvez encore retirer {0}.", [ba_qte(l.qty - l.plancher)]) : __("Déjà au minimum.")}">${l.plancher == null ? "–" : ba_qte(l.plancher)}${l.plancher != null && l.qty > l.plancher + 1e-6 ? "" : " 🔒"}</td>
          <td style="white-space:nowrap"><button type="button" class="btn btn-default btn-xs" data-action="saisir-ecart" title="${__("Changer la quantité")}">✏️</button>
          <button type="button" class="btn btn-default btn-xs" data-action="devalider-ecart" title="${__("Retirer ma validation")}">↩</button></td>` : ""}</tr>`).join("")
        || `<tr><td colspan="${actions ? 10 : 8}" class="ba-vide">${__("Aucun article.")}</td></tr>`}</tbody></table>`;
  }

  // Quantité retenue × coût moyen ; un article trouvé que le bilan ne connaissait pas prend le coût de son écart.
  valeur_retenue(l) {
    const cout = l.cout != null ? l.cout : (l.valeur && !ba_nul(l.ecart) ? l.valeur / l.ecart : null);
    return cout == null ? null : l.qty * cout;
  }

  total_inventaire(lignes) {
    return { articles: lignes.length, valeur: lignes.reduce((s, l) => s + (l.valeur || 0), 0), retenue: lignes.reduce((s, l) => s + (this.valeur_retenue(l) || 0), 0) };
  }

  peindre_inventaire() {
    const d = this.cache.ecart_erpnext, inv = d.inventaire, v = d.totaux.valides || { articles: 0 };
    const p = this.inv_prop && this.inv_prop.annee === this.annee ? this.inv_prop.p : null;
    const signe = (n) => (ba_nul(n) ? "0" : (n > 0 ? "+ " : "− ") + ba_dt(Math.abs(n)));
    const regles = `${inv.limite ? __("écart d’inventaire dans ± {0}", [ba_dt(inv.limite)]) : __("aucune limite pour l’écart")} · ${(inv.groupes || []).length
      ? __("jusqu’à {0} unités laissées par article ({1})", [ba_qte(inv.unites), inv.groupes.map(ba_esc).join(", ")]) : __("aucune unité laissée")}
      <button type="button" class="btn btn-default btn-xs" data-action="regles-inventaire">✏️ ${__("Changer")}</button>`;
    let corps;
    if (p && p.lignes.length) {
      const e = p.essai, ls = p.lignes.map((l) => ({ ...l, avant: l.qty_bilan, erp: l.qty_erpnext }));
      corps = `<div class="ba-cartes" style="margin:10px 0">
          ${this.carte(__("Stock final {0} avant inventaire", [this.annee]), ba_dt(p.avant.stock_final), __("{0} articles identiques à ERPNext", [p.avant.identiques]), "")}
          ${this.carte(__("Valeur de l’inventaire"), signe(e.net), __("manquants − {0} · trouvés + {1}", [ba_dt(e.manquants), ba_dt(e.trouves)]) + (e.limite ? " · " + (e.tenue ? "✅ " + __("dans votre limite") : "⚠️ " + __("hors limite : il manque {0}", [ba_dt(e.manque)])) : ""), e.tenue ? "vert" : "rouge")}
          ${this.carte(__("Stock final {0} après inventaire", [this.annee]), ba_dt(e.stock_final), __("{0} articles identiques à ERPNext", [e.reste.identiques]), "bleu")}
          ${this.carte(__("Reste face à ERPNext"), "+ " + ba_qte(e.reste.en_plus.qty), __("unités sur {0} articles · en moins : {1}", [e.reste.en_plus.articles, ba_qte(e.reste.en_moins.qty)]), "orange")}
        </div>
        <div class="ba-note">${e.releves ? __("{0} articles gardent plus que la quantité d’ERPNext : ils sont facturés en {1}, le bilan les garde jusque-là.", [e.releves, +this.annee + 1]) + " " : ""}
          ${e.laisses.articles ? __("{0} unités laissées sur {1} articles pour tenir votre limite.", [ba_qte(e.laisses.qty), e.laisses.articles]) : ""}
          <b>${__("Rien n’est enregistré tant que vous n’avez pas validé.")}</b></div>
        <div class="ba-defile" style="max-height:460px;overflow:auto;margin:8px 0">${this.table_inventaire(ls, this.total_inventaire(ls), false)}</div>
        <button type="button" class="btn btn-primary" data-action="inv-valider">✔ ${__("Valider cet inventaire ({0} articles)", [ls.length])}</button>
        <button type="button" class="btn btn-default" data-action="inv-laisser">✖ ${__("Ne rien valider")}</button>`;
    } else if (v.articles) {
      const hors = inv.limite && Math.abs(inv.net) > inv.limite + 0.01;
      corps = `<div style="margin:8px 0;font-size:15px">✅ <b>${__("Inventaire validé : {0} articles · valeur {1}", [v.articles, signe(inv.net)])}</b>
          (${__("manquants − {0} · trouvés + {1}", [ba_dt(inv.manquants), ba_dt(inv.trouves)])})${inv.limite ? " · " + (hors ? `<span style="color:#b91c1c">⚠️ ${__("hors de votre limite")}</span>` : __("dans votre limite")) : ""}
          · ${__("stock final {0} : {1}", [this.annee, ba_dt(d.stock_final)])}</div>
        <div class="ba-note">${__("Dernière étape s’il y a une année après {0} : ouvrez-la, « Calcul du stock », puis « Combler les négatifs ».", [this.annee])}</div>
        <button type="button" class="btn btn-primary" data-action="voir-retenus">👁 ${__("Voir les valeurs retenues, article par article")}</button>
        <button type="button" class="btn btn-default" data-action="devalider-tout">↩ ${__("Retirer cet inventaire")}</button>`;
    } else {
      corps = `<div class="ba-note" style="margin:6px 0">${__("Un clic : chaque article en écart est ramené à la quantité d’ERPNext, sauf ce qui doit rester pour l’année suivante et ce qu’il faut laisser pour tenir votre limite. Vous voyez d’abord les quantités et les valeurs retenues ; rien n’est enregistré avant votre accord.")}
          ${p ? `<br><b>${__("Aucun article en écart : il n’y a rien à préparer.")}</b>` : ""}</div>
        <button type="button" class="btn btn-primary" data-action="preparer-inventaire">📋 ${__("Préparer l’inventaire de fin {0}", [this.annee])}</button>`;
    }
    this.$corps.find(".ba-inv").html(`<div class="tete">📋 ${__("Inventaire de fin {0}", [this.annee])}</div>
      <div class="regles">${__("Vos règles")} : ${regles}</div>${corps}`);
  }

  async preparer_inventaire() {
    const p = (await frappe.call({ method: BA_API + "preparer_inventaire", args: { annee: this.annee }, freeze: true, freeze_message: __("Calcul de l’inventaire…") })).message;
    this.inv_prop = { annee: this.annee, p };
    this.peindre_inventaire();
  }

  async valider_inventaire() {
    const p = this.inv_prop && this.inv_prop.p;
    if (!p || !p.lignes.length) return;
    this.inv_prop = null;
    this.filtre_ecart = "valides";
    await this.valider_ecarts(p.lignes.map((l) => ({ item_code: l.item_code, qty: l.qty })), __("Inventaire de fin {0} validé : {1} articles.", [this.annee, p.lignes.length]));
  }

  regler_inventaire() {
    const d = this.cache.ecart_erpnext, inv = d.inventaire || {};
    const groupes = [...new Set(d.lignes.map((l) => l.groupe).filter(Boolean))].sort();
    frappe.prompt([
      { fieldname: "montant", fieldtype: "Currency", label: __("Écart d’inventaire accepté pour {0} : ± … DT", [this.annee]), default: inv.limite || 0,
        description: __("L’écart d’inventaire net de l’année (trouvés − manquants) reste entre − ce montant et + ce montant. 0 : pas de limite.") },
      { fieldname: "unites", fieldtype: "Float", label: __("Unités d’écart que vous acceptez de laisser, par article"), default: inv.unites || 0 },
      { fieldname: "groupes", fieldtype: "MultiSelectList", label: __("… sur les articles de ces groupes"), default: inv.groupes || [],
        get_data: (txt) => groupes.filter((g) => !txt || g.toLowerCase().includes(txt.toLowerCase())).map((g) => ({ value: g, description: "" })),
        description: __("Pour tenir la limite, l’inventaire ne laisse des unités que sur ces articles, et seulement ce qu’il faut. Aucun groupe : il les laisse là où il en faut le moins.") }],
      async (v) => {
        await frappe.call({ method: BA_API + "regler_inventaire", args: { annee: this.annee, montant: v.montant || 0, unites: v.unites || 0, groupes: JSON.stringify(v.groupes || []) } });
        this.cache = {};
        this.inv_prop = null;
        this.aller("ecart_erpnext");
      }, __("Règles de l’inventaire de fin {0}", [this.annee]), __("Enregistrer"));
  }

  lignes_ecart() {
    const q = this.recherche_ecart || "", f = this.filtre_ecart || "differents";
    const garde = (l) => f === "tous" || (f === "plus" ? l.ecart > 0 : f === "moins" ? l.ecart < 0 : f === "identiques" ? ba_nul(l.ecart) : f === "valides" ? !!l.valide : !ba_nul(l.ecart));
    return this.cache.ecart_erpnext.lignes.filter((l) => garde(l) && (!q || (l.item_code + " " + l.nom + " " + (l.groupe || "")).toLowerCase().includes(q)));
  }

  peindre_table_ecart() {
    const ls = this.lignes_ecart(), vues = ls.slice(0, this.limite);
    if ((this.filtre_ecart || "") === "valides") {
      // Les valeurs retenues après inventaire : même tableau que la proposition.
      const tous = ls.map((l) => ({ ...l, avant: l.valide.avant, erp: l.qty_erpnext, qty: l.valide.qty, ecart: l.valide.ecart, valeur: l.valide.valeur }))
        .sort((a, b) => Math.abs(b.valeur || 0) - Math.abs(a.valeur || 0) || Math.abs(b.ecart) - Math.abs(a.ecart));
      this.$corps.find(".ba-table-ecart").html(`<div class="ba-defile">${this.table_inventaire(tous.slice(0, this.limite), this.total_inventaire(tous), true)}</div>
        ${ls.length > vues.length ? `<div class="ba-outils"><button type="button" class="btn btn-default btn-sm" data-action="plus-ecart">
          ${__("Afficher la suite ({0} sur {1})", [vues.length, ls.length])}</button></div>` : ""}`);
      return;
    }
    const q = (n) => `<td class="${ba_nul(n) ? "zero" : n < 0 ? "alerte" : ""}">${ba_nul(n) ? "–" : ba_qte(n)}</td>`;
    const signe = (n, fmt) => (ba_nul(n) ? "–" : (n > 0 ? "+ " : "− ") + fmt(Math.abs(n)));
    const validation = (l) => (l.valide
      ? `<span class="ba-pastille encaisse" title="${__("Sans votre validation le bilan finirait à {0}.", [ba_qte(l.valide.avant)])}">✔ ${__("fin d’année à {0}", [ba_qte(l.valide.qty)])} · ${signe(l.valide.ecart, ba_qte)}${l.valide.valeur == null ? "" : " · " + signe(l.valide.valeur, ba_dt)}</span>
         <button type="button" class="btn btn-default btn-xs" data-action="saisir-ecart" title="${__("Changer la quantité")}">✏️</button>
         <button type="button" class="btn btn-default btn-xs" data-action="devalider-ecart" title="${__("Retirer ma validation")}">↩</button>`
      : `${ba_nul(l.ecart) ? "" : `<button type="button" class="btn btn-primary btn-xs" data-action="valider-ecart" title="${__("Le bilan finira l’année à la quantité d’ERPNext : {0}.", [ba_qte(Math.max(l.qty_erpnext, 0))])}">✔ ${__("ERPNext")}</button>`}
         <button type="button" class="btn btn-default btn-xs" data-action="saisir-ecart" title="${__("Saisir vous-même la quantité de fin d’année")}">✏️</button>`);
    this.$corps.find(".ba-table-ecart").html(`<div class="ba-defile"><table class="ba-table"><thead><tr><th>${__("Article")}</th><th>${__("Unité")}</th>
      <th>${__("Au bilan")}</th><th>${__("Dans ERPNext")}</th><th title="${__("Bilan − ERPNext")}">${__("Écart")}</th>
      <th title="${__("Bons de livraison de l’année − factures de vente de l’année, pour cet article : ce qui est sorti d’ERPNext sans facture.")}">${__("Livré sans facture ({0})", [this.annee])}</th>
      <th title="${__("Coût moyen pondéré de l’article à la fin de l’année, d’après le bilan.")}">${__("Coût moyen")}</th><th>${__("Valeur de l’écart")}</th><th style="text-align:left">${__("Votre validation")}</th></tr></thead>
      <tbody>${vues.map((l) => `<tr class="ligne" data-article="${ba_esc(l.item_code)}"><td><b>${ba_esc(l.item_code)}</b> <span class="text-muted">${ba_esc(l.nom)}</span>
          ${l.au_bilan ? "" : ` <span class="ba-pastille gris">${__("absent du bilan")}</span>`}</td><td>${ba_esc(l.unite)}</td>
        ${q(l.qty_bilan)}${q(l.qty_erpnext)}<td class="${ba_nul(l.ecart) ? "zero" : ""}"><b>${signe(l.ecart, ba_qte)}</b></td>
        <td class="${ba_nul(l.non_facture) ? "zero" : ""}">${ba_nul(l.non_facture) ? "–" : ba_qte(l.non_facture)}</td>
        <td class="${l.cout == null ? "zero" : ""}">${l.cout == null ? "–" : ba_dt(l.cout)}</td><td class="${l.valeur == null || ba_nul(l.valeur) ? "zero" : ""}">${l.valeur == null ? "–" : signe(l.valeur, ba_dt)}</td>
        <td style="text-align:left;white-space:nowrap">${validation(l)}</td></tr>`).join("")
        || `<tr><td colspan="9" class="ba-vide">${__("Aucun article.")}</td></tr>`}</tbody></table></div>
      ${ls.length > vues.length ? `<div class="ba-outils"><button type="button" class="btn btn-default btn-sm" data-action="plus-ecart">
        ${__("Afficher la suite ({0} sur {1})", [vues.length, ls.length])}</button></div>` : ""}`);
  }

  // ── Valider les écarts : à la main ──
  async valider_ecarts(lignes, dit) {
    if (!lignes.length) return frappe.show_alert({ indicator: "orange", message: __("Aucun article à valider.") });
    const r = (await frappe.call({ method: BA_API + "valider_ecarts", args: { annee: this.annee, lignes: JSON.stringify(lignes) }, freeze: true, freeze_message: __("Calcul…") })).message;
    const releves = (r.releves || []).length;
    // Il a écrit lui-même une quantité que le bilan ne peut pas tenir : le dire en clair, avec le chiffre gardé.
    const garde = lignes.length === 1 && lignes[0].qty != null ? (r.releves || []).find((x) => +x.annee === +this.annee && x.item_code === lignes[0].item_code && x.qty > +lignes[0].qty + 1e-6) : null;
    if (garde) {
      const suivante = +this.annee + 1;
      frappe.msgprint({ title: __("{0} reste à {1}", [garde.item_code, ba_qte(garde.qty)]), indicator: "orange",
        message: __("Vous avez demandé {0} en fin {1}, mais le bilan garde {2}.", [ba_qte(+lignes[0].qty), this.annee, ba_qte(garde.qty)]) + "<br><br>"
          + __("En {0}, les factures de vente sortent plus de cet article que ce stock : avec moins de {1} en fin {2}, il passerait en négatif en {0}, ce que votre règle interdit.", [suivante, ba_qte(garde.qty), this.annee]) + "<br><br>"
          + __("Pour le diminuer, faites-le dans l’inventaire de fin {0} : choisissez l’année {0}, puis ce même écran.", [suivante]) });
    }
    frappe.show_alert({ indicator: releves ? "orange" : "green", message: (dit || __("{0} articles validés : leur quantité de fin d’année est retenue dans le bilan {1}.", [r.valides, this.annee]))
      + (releves ? " " + __("{0} d’entre eux gardent plus que la quantité demandée : ils ont été facturés l’année suivante, et seraient passés en négatif.", [releves]) : "") }, releves ? 15 : 8);
    this.cache = {};
    this.aller("ecart_erpnext");
  }

  async retirer_ecarts(articles) {
    await frappe.call({ method: BA_API + "retirer_ecarts", args: { annee: this.annee, articles: articles ? JSON.stringify(articles) : null }, freeze: true, freeze_message: __("Calcul…") });
    this.cache = {};
    this.aller("ecart_erpnext");
  }

  saisir_ecart(code) {
    const l = this.cache.ecart_erpnext.lignes.find((x) => x.item_code === code);
    if (!l) return;
    frappe.prompt([{ fieldname: "qty", fieldtype: "Float", reqd: 1, label: __("Quantité de fin d’année à retenir"), default: l.valide ? l.valide.qty : Math.max(l.qty_erpnext, 0),
      description: __("Au bilan aujourd’hui : {0} · dans ERPNext : {1}. Le bilan constatera en fin d’année l’écart qui mène à la quantité que vous écrivez.", [ba_qte(l.qty_bilan), ba_qte(l.qty_erpnext)])
        + (l.plancher == null ? "" : "<br><b>" + __("Minimum possible : {0}.", [ba_qte(l.plancher)]) + "</b> " + __("En dessous, l’article passerait en négatif en {0} : le bilan remettra tout seul ce minimum.", [+this.annee + 1])) }],
      (v) => this.valider_ecarts([{ item_code: code, qty: v.qty }]), `${code} — ${l.nom}`, __("Valider"));
  }

  async valider_affiches() {
    const ls = this.lignes_ecart().filter((l) => !ba_nul(l.ecart));
    if (!ls.length) return frappe.show_alert({ indicator: "orange", message: __("Aucun article en écart dans la liste affichée.") });
    const lignes = ls.map((l) => ({ item_code: l.item_code, qty: Math.max(l.qty_erpnext, 0) }));
    const e = (await frappe.call({ method: BA_API + "essayer_ecarts", args: { annee: this.annee, lignes: JSON.stringify(lignes) }, freeze: true, freeze_message: __("Calcul…") })).message;
    frappe.confirm(__("Valider les {0} articles affichés à la quantité d’ERPNext ?", [ls.length]) + "<br><br>" + this.dire_essai(e) + "<br><br>" + __("Vous pourrez retirer ces validations."),
      () => this.valider_ecarts(lignes));
  }

  // L'inventaire de fin d'année comme s'il était validé : calculé par le bilan, rien n'est écrit.
  dire_essai(e) {
    const signe = (n) => (ba_nul(n) ? "0" : (n > 0 ? "+ " : "− ") + ba_dt(Math.abs(n)));
    const inv = e.inventaire || e, r = e.reste;
    return `<b>${__("Inventaire de fin {0} : {1}", [this.annee, signe(inv.net)])}</b> (${__("manquants − {0} · trouvés + {1}", [ba_dt(inv.manquants), ba_dt(inv.trouves)])})`
      + (e.limite ? " · " + (e.tenue ? `<span style="color:#15803d">✅ ${__("dans votre limite de ± {0}", [ba_dt(e.limite)])}</span>` : `<span style="color:#b91c1c">⚠️ ${__("hors de votre limite de ± {0}", [ba_dt(e.limite)])}${e.manque ? " " + __("(il manque {0} : acceptez plus d’unités, ou d’autres articles)", [ba_dt(e.manque)]) : ""}</span>`) : "")
      + `<br>${__("Il resterait face à ERPNext : + {0} unités sur {1} articles, − {2} sur {3} ; {4} articles identiques. Stock final {5} : {6}.", [ba_qte(r.en_plus.qty), r.en_plus.articles, ba_qte(r.en_moins.qty), r.en_moins.articles, r.identiques, this.annee, ba_dt(e.stock_final)])}`
      + (e.releves ? `<br>${__("{0} articles gardent plus que la quantité d’ERPNext : ils sont facturés l’année suivante.", [e.releves])}` : "")
      + (e.laisses && e.laisses.articles ? `<br>${__("{0} unités laissées sur {1} articles pour tenir la limite.", [ba_qte(e.laisses.qty), e.laisses.articles])}` : "");
  }

  // ── Valider les écarts : en le demandant à l'assistant ──
  peindre_ia() {
    if (!this.ia || this.ia.annee !== this.annee) this.ia = { annee: this.annee, discussion: [], attente: false, proposition: null };
    const ia = this.ia, p = ia.proposition;
    const signe = (n, fmt) => (ba_nul(n) ? "0" : (n > 0 ? "+ " : "− ") + fmt(Math.abs(n)));
    const exemples = [__("Prépare l’inventaire de fin d’année : rapproche au mieux d’ERPNext, écart dans ± 4 000 DT, jusqu’à 7 unités laissées par osmoseur domestique"), __("Quels groupes d’articles pèsent le plus dans l’écart ?"), __("Valide tout ce qui a été livré sans facture"), __("Valide la moitié de l’écart des cartouches")];
    const marques = (l) => (l.releve ? ` <span class="ba-pastille gris" title="${__("Facturé l’année suivante : le bilan le garde jusqu’à sa facture.")}">${__("gardé pour {0}", [+this.annee + 1])}</span>` : "")
      + (l.laisse ? ` <span class="ba-pastille en_attente" title="${__("Unités laissées pour tenir votre limite.")}">${__("{0} laissées", [ba_qte(l.laisse)])}</span>` : "");
    const proposition = !p ? "" : !p.lignes.length
      ? `<div class="ba-ia-prop">${__("Aucun article ne correspond à ces critères.")}${(p.inconnus || []).length ? " " + __("Codes inconnus : {0}.", [p.inconnus.map(ba_esc).join(", ")]) : ""}</div>`
      : `<div class="ba-ia-prop"><b>${__("Proposition : {0} articles · écart de fin d’année {1} unités · {2}", [p.totaux.articles, signe(p.totaux.qty, ba_qte), signe(p.totaux.valeur, ba_dt)])}</b>
          ${p.essai ? `<div class="ba-ia-essai">${__("Si vous validez")} — ${this.dire_essai(p.essai)}</div>` : ""}
          <div class="ba-defile" style="max-height:300px;overflow:auto;margin:8px 0"><table class="ba-table"><thead><tr><th>${__("Article")}</th><th>${__("Au bilan")}</th><th>${__("Dans ERPNext")}</th>
            <th>${__("Fin d’année retenue")}</th><th>${__("Écart d’inventaire")}</th><th>${__("Valeur")}</th></tr></thead><tbody>
            ${p.lignes.slice(0, 60).map((l) => `<tr><td><b>${ba_esc(l.item_code)}</b> <span class="text-muted">${ba_esc(l.nom)}</span></td><td>${ba_qte(l.qty_bilan)}</td><td>${ba_qte(l.qty_erpnext)}</td>
              <td style="white-space:nowrap"><b>${ba_qte(l.qty)}</b>${marques(l)}</td><td>${signe(l.ecart, ba_qte)}</td><td>${l.valeur == null ? "–" : signe(l.valeur, ba_dt)}</td></tr>`).join("")}
            ${p.lignes.length > 60 ? `<tr><td colspan="6" class="text-muted">${__("… et {0} autres articles", [p.lignes.length - 60])}</td></tr>` : ""}</tbody></table></div>
          <button type="button" class="btn btn-primary btn-sm" data-action="ia-valider">✔ ${__("Valider ces {0} articles", [p.totaux.articles])}</button>
          <button type="button" class="btn btn-default btn-sm" data-action="ia-laisser">✖ ${__("Ne rien valider")}</button></div>`;
    this.$corps.find(".ba-ia").html(`
      <div class="tete">🤖 ${__("Demander à l’assistant")} ${ia.discussion.length ? `<button type="button" class="btn btn-default btn-xs" data-action="ia-effacer" style="float:right">${__("Nouvelle discussion")}</button>` : ""}</div>
      <div class="ba-note" style="margin-bottom:4px">${__("Dites avec vos mots ce que vous voulez valider, ou posez une question. L’assistant propose ; rien n’est validé sans votre clic. Les quantités et les totaux sont calculés par le bilan, pas par l’assistant.")}</div>
      ${ia.discussion.length ? "" : `<div class="ba-filtres" style="margin:6px 0">${exemples.map((e) => `<button type="button" class="ba-filtre" data-action="ia-exemple">${e}</button>`).join("")}</div>`}
      ${ia.discussion.map((m) => `<div class="ba-ia-msg ${m.role}">${ba_esc(m.content)}</div>`).join("")}
      ${ia.attente ? `<div class="ba-ia-msg assistant text-muted">${__("L’assistant réfléchit…")}</div>` : ""}
      ${proposition}
      <div class="ba-ia-saisie"><textarea class="form-control" rows="1" placeholder="${__("Par exemple : valide les écarts des membranes jusqu’à 10 000 DT")}" ${ia.attente ? "disabled" : ""}></textarea>
        <button type="button" class="btn btn-primary btn-sm" data-action="ia-envoyer" ${ia.attente ? "disabled" : ""}>${__("Envoyer")}</button></div>`);
  }

  async demander_ia(question) {
    question = (question || "").trim();
    const ia = this.ia;
    if (!question || !ia || ia.attente) return;
    const avant = ia.discussion.slice(-6);
    ia.discussion.push({ role: "user", content: question });
    ia.attente = true;
    ia.proposition = null;
    this.peindre_ia();
    try {
      const r = (await frappe.call({ method: BA_API + "assistant_ecarts", type: "POST", args: { annee: this.annee, question, discussion: JSON.stringify(avant) } })).message;
      ia.discussion.push({ role: "assistant", content: r.reponse || __("Voici ma proposition.") });
      ia.proposition = r.proposition;
    } catch (e) {
      ia.discussion.push({ role: "assistant", content: __("Je n’ai pas pu répondre. Réessayez, ou validez à la main dans le tableau.") });
    }
    ia.attente = false;
    if (this.onglet === "ecart_erpnext") this.peindre_ia();
  }

  async valider_proposition() {
    const p = this.ia && this.ia.proposition;
    if (!p || !p.lignes.length) return;
    const net = p.essai ? p.essai.net : p.totaux.valeur;
    this.ia.discussion.push({ role: "assistant", content: __("Validé : {0} articles, inventaire de fin d’année de {1}.", [p.totaux.articles, (net > 0 ? "+ " : "− ") + ba_dt(Math.abs(net))]) });
    this.ia.proposition = null;
    await this.valider_ecarts(p.lignes.map((l) => ({ item_code: l.item_code, qty: l.qty })));
  }

  peindre_table_stock() {
    const ls = this.lignes_stock(), vues = ls.slice(0, this.limite);
    const q = (n, classe) => `<td class="${ba_nul(n) ? "zero" : classe || ""}">${ba_nul(n) ? "–" : ba_qte(n)}</td>`;
    this.$corps.find(".ba-table-stock").html(`<div class="ba-defile"><table class="ba-table"><thead><tr><th>${__("Article")}</th>
      <th>${__("Initial")}</th><th>${__("Entrées")}</th><th>${__("Transformé")}</th><th>${__("Inventaire")}</th><th>${__("Sorties")}</th><th>${__("Final")}</th><th title="${__("Coût moyen pondéré en fin d’année, celui du stock qui reste. Il est recalculé à chaque achat : (stock avant × coût + quantité achetée × prix d’achat) ÷ quantité totale.")}">${__("Coût moyen final")}</th>
      <th>${__("Valeur initiale")}</th><th>${__("Achats")}</th><th title="${__("Chaque vente sort au coût moyen pondéré du jour : ce que les articles vendus vous ont coûté à l’achat, pas leur prix de vente.")}">${__("Coût des ventes")}</th><th>${__("Valeur finale")}</th></tr></thead>
      <tbody>${vues.map((l) => `<tr class="ligne" data-article="${ba_esc(l.item_code)}"><td><b>${ba_esc(l.item_code)}</b>
        <span class="text-muted">${ba_esc(l.nom)}</span></td>${q(l.qty_initiale)}${q(l.qty_entree)}
        <td class="${ba_nul(l.qty_transfo) ? "zero" : ""}">${ba_nul(l.qty_transfo) ? "–" : (l.qty_transfo > 0 ? "+ " : "− ") + ba_qte(Math.abs(l.qty_transfo))}</td>
        <td class="${ba_nul(l.qty_ecart) ? "zero" : ""}">${ba_nul(l.qty_ecart) ? "–" : (l.qty_ecart > 0 ? "+ " : "− ") + ba_qte(Math.abs(l.qty_ecart))}</td>${q(l.qty_sortie)}
        ${(l.alertes || []).includes("avance") ? `<td title="${__("Vendu avant l’achat : la facture d’achat est déjà saisie, datée de l’année suivante.")}">🕓 ${ba_qte(l.qty_finale)}</td>` : q(l.qty_finale, l.qty_finale < 0 ? "alerte" : "")}
        ${l.cout_moyen != null ? ((l.alertes || []).includes("a_verifier")
            ? `<td title="${__("Trouvé à l’inventaire sans aucun coût : valeur estimée d’après le prix de vente, à vérifier.")}">⚠️ ${ba_dt(l.cout_moyen)}</td>` : `<td>${ba_dt(l.cout_moyen)}</td>`)
          : (l.alertes || []).includes("sans_valeur") ? `<td class="alerte">${__("sans valeur")}</td>`
          : `<td class="zero" title="${__("Plus rien en stock : tout a été transformé en un autre article ou sorti à l’inventaire.")}">–</td>`}
        ${ba_td(l.valeur_initiale)}${ba_td(l.valeur_entree)}${ba_td(l.cout_sorties)}${ba_td(l.valeur_finale)}</tr>`).join("")
        || `<tr><td colspan="12" class="ba-vide">${__("Aucun article.")}</td></tr>`}</tbody></table></div>
      ${ls.length > vues.length ? `<div class="ba-outils"><button type="button" class="btn btn-default btn-sm" data-action="plus">
        ${__("Afficher la suite ({0} sur {1})", [vues.length, ls.length])}</button></div>` : ""}`);
  }

  async combler(defaire) {
    const question = defaire ? __("Retirer du stock initial ce qui a été ajouté pour combler les négatifs ?")
      : __("Compléter le stock initial pour qu’aucun article ne passe en négatif, à aucune date, jusqu’à {0} ? Là où il manque du stock, ce que le rapprochement avait ôté est d’abord rendu ; le reste est ajouté, à la valeur saisie pour l’article, sinon à son coût moyen, sinon à la valeur d’ERPNext. Le total de votre stock initial ne change pas : la valeur des autres articles baisse un peu, tous du même pourcentage, pour absorber ces ajouts.", [this.annee]);
    frappe.confirm(question, async () => {
      const r = (await frappe.call({ method: BA_API + "combler_negatifs", args: { annee: this.annee, defaire: defaire ? 1 : 0 }, freeze: true })).message;
      frappe.show_alert({ indicator: "green", message: defaire ? __("Ajouts retirés.")
        : __("{0} articles complétés dans le stock initial de {1}, pour {2}.", [r.articles, r.depart, ba_dt(r.valeur)])
          + ((r.rendus || {}).articles ? " " + __("{0} unités rendues à {1} articles que le rapprochement avait réduits.", [ba_qte(r.rendus.qty), r.rendus.articles]) : "")
          + ((r.releves || []).length ? " " + __("{0} quantités de fin d’année fixées ont été relevées, pour des articles facturés l’année suivante.", [r.releves.length]) : "")
          + (r.restants ? " " + __("{0} articles passent encore en négatif : relancez.", [r.restants]) : "")
          + (r.sans_valeur.length ? " " + __("Sans valeur dans ERPNext : {0}.", [r.sans_valeur.join(", ")]) : "") }, 10);
      this.cache = {};
      this.aller(this.onglet);
    });
  }

  rapprocher(defaire, depart) {
    const envoyer = async (args) => {
      const r = (await frappe.call({ method: BA_API + "rapprocher_stock_initial", args: { annee: this.annee, ...args }, freeze: true, freeze_message: __("Calcul…") })).message;
      const pour_cent = (p) => String(Math.round(p * 1000) / 10).replace(".", ",");
      frappe.show_alert({ indicator: "green", message: defaire ? __("Stock initial remis comme saisi.")
        : (r.vise ? __("Stock final {0} : {1} (visé {2}), avec {3} % du rapprochement.", [r.annee_visee, ba_dt(r.atteint), ba_dt(r.vise), pour_cent(r.part)]) + " " : "")
          + __("Fin {0} : le bilan passe de {1} à {2} unités ; ERPNext en a {3}.", [r.annee, ba_qte(r.avant), ba_qte(r.apres), ba_qte(r.erpnext)]) }, 15);
      this.cache = {};
      this.aller(this.onglet);
    };
    if (defaire) return frappe.confirm(__("Remettre le stock initial tel que vous l’avez saisi ?"), () => envoyer({ defaire: 1 }));
    const annees = [];
    for (let a = +(depart || this.annee); a <= +this.annee; a++) annees.push(String(a));
    frappe.prompt([
      { fieldtype: "HTML", options: `<div class="text-muted" style="margin-bottom:10px">${__("Pour chaque article que le bilan garde en trop fin {0} face à ERPNext, le surplus est retiré du stock initial, sans créer de négatif. La valeur totale du stock initial ne change pas : le coût des articles qui restent monte d’autant, donc le coût des ventes aussi. Votre saisie est gardée et se remet d’un clic.", [this.annee])}</div>` },
      { fieldname: "vise", fieldtype: "Data", label: __("Stock final visé (vide : tout le rapprochement)"), description: __("Par exemple 330000 : seule la part du rapprochement qui mène à ce stock final est appliquée.") },
      { fieldname: "annee_visee", fieldtype: "Select", label: __("Stock final de l’année"), options: annees.join("\n"), default: String(this.annee) },
    ], (v) => envoyer({ defaire: 0, vise: v.vise || "", annee_visee: v.annee_visee }), __("Rapprocher des quantités d’ERPNext"), __("Appliquer"));
  }

  async detail_article($ligne) {
    const $td = this.ouvrir($ligne, 12);
    if (!$td) return;
    const d = (await frappe.call({ method: BA_API + "detail_article", args: { annee: this.annee, article: $ligne.attr("data-article") } })).message;
    const e = d.entrees.map((l) => `<div class="regl"><span>${ba_jour(l.date)}</span><span>+ ${ba_qte(l.qty)}</span><b>${ba_dt(l.montant)}</b>
      <span class="text-muted">${ba_esc(l.tiers)} · ${ba_esc(l.piece)}${Math.abs(l.coefficient - 1) > 1e-9 ? ` · ${__("import × {0}", [ba_qte(l.coefficient)])}` : ""}</span></div>`).join("");
    const s = d.sorties.map((l) => `<div class="regl"><span>${ba_jour(l.date)}</span><span>− ${ba_qte(l.qty)}</span>
      <span class="text-muted">${ba_esc(l.tiers)} · ${ba_esc(l.numero || l.piece)}${l.ensemble ? ` · ${__("dans l’ensemble {0}", [ba_esc(l.ensemble)])}` : ""}</span></div>`).join("");
    const tr = (d.transformations || []).map((l) => `<div class="regl"><span>${l.piece ? ba_jour(l.date) : ""}</span><span>${l.qty > 0 ? "+" : "−"} ${ba_qte(Math.abs(l.qty))}</span>
      <span class="text-muted">${l.piece ? `${ba_esc(l.type || "")} · <a href="/app/stock-entry/${encodeURIComponent(l.piece)}" target="_blank">${ba_esc(l.piece)}</a>`
        : ""}</span></div>`).join("")
      + (d.correspondances || []).map((c) => `<div class="regl"><span></span><span>${c.vers === $ligne.attr("data-article") ? "+ " + ba_qte(c.qty_vers) : "− " + ba_qte(c.qty_de)}</span>
        <span class="text-muted">${__("déclaré par vous : {0} {1} → {2} {3}, {4} de valeur", [ba_qte(c.qty_de), ba_esc(c.de), ba_qte(c.qty_vers), ba_esc(c.vers), ba_dt(c.valeur)])}</span></div>`).join("");
    const ecart = d.ecart ? `<div class="ba-facture"><div class="tete"><b>${__("Inventaire")}</b></div><div class="regl"><span></span>
      <span>${d.ecart.qty > 0 ? "+" : "−"} ${ba_qte(Math.abs(d.ecart.qty))}</span><b>${ba_dt(Math.abs(d.ecart.valeur))}</b>
      <span class="text-muted">${d.ecart.qty > 0 ? (d.ecart.a_verifier ? __("trouvés en plus, sans aucun coût : valeur estimée d’après le prix de vente, à vérifier") : __("trouvés en plus : entrés au coût moyen pondéré de l’article, qui ne change pas"))
        : __("manquants : sortis au coût moyen pondéré de l’article, qui ne change pas")} · ${__("tous les inventaires de l’année réunis, constatés à la fin de l’année")}</span></div></div>` : "";
    const noms = { initial: __("Stock initial"), achat: __("Achat"), vente: __("Ventes"), transformation: __("Transformation"), inventaire: __("Inventaire"),
      regularisation: __("Ventes faites sans stock : coût corrigé au prix de cet achat"),
      avance: __("Vendu avant l’achat : coût pris au prix de la facture datée de l’année suivante") };
    const signe = (n, f) => (ba_nul(n) ? "–" : (n > 0 ? "+ " : "− ") + f(Math.abs(n)));
    const evo = (d.evolution || []).map((l) => `<tr><td>${l.type === "vente" && l.au && l.au !== l.date ? __("du {0} au {1}", [ba_jour(l.date), ba_jour(l.au)]) : l.date ? ba_jour(l.date) : ""}</td>
      <td style="text-align:left;white-space:normal"><b>${noms[l.type] || ba_esc(l.type)}</b>
        <span class="text-muted">${l.type === "vente" ? __("{0} lignes de factures", [l.n]) : [l.tiers, l.piece].filter(Boolean).map(ba_esc).join(" · ")}</span></td>
      <td>${["regularisation", "avance"].includes(l.type) ? "" : signe(l.qty, ba_qte)}</td><td>${l.prix != null && !["regularisation", "avance"].includes(l.type) ? ba_dt(l.prix) : ""}</td>
      <td>${signe(l.valeur, ba_dt)}</td><td class="${l.stock < 0 ? "alerte" : ""}">${ba_qte(l.stock)}</td><td><b>${l.cmp != null ? ba_dt(l.cmp) : "–"}</b></td></tr>`).join("");
    const lg = d.ligne || {};
    const evolution = evo ? `<div class="ba-facture"><div class="tete"><b>${__("Évolution du stock et du coût moyen pondéré (CMP)")}</b></div>
      <div class="ba-note" style="margin:4px 0 6px">${__("À chaque achat : CMP = (stock avant × coût + quantité achetée × prix d’achat) ÷ quantité totale. Chaque vente sort au CMP du jour ; entre deux achats il ne bouge pas, les ventes sont donc réunies sur une ligne.")}
        ${lg.cout_sortie != null ? " " + __("Coût moyen des ventes de l’année : {0} · coût moyen du stock final : {1}.", [ba_dt(lg.cout_sortie), lg.cout_moyen != null ? ba_dt(lg.cout_moyen) : "–"]) : ""}
        ${lg.qty_decouvert > 0 ? `<br>⚠️ ${__("Vendu sans stock jusqu’à {0} unités : ces ventes sortent au dernier coût connu, puis prennent le prix de l’achat qui les couvre.", [ba_qte(lg.qty_decouvert)])}` : ""}</div>
      <div class="ba-defile" style="max-height:420px;overflow:auto"><table class="ba-table"><thead><tr><th>${__("Date")}</th><th style="text-align:left">${__("Mouvement")}</th><th>${__("Quantité")}</th>
        <th>${__("Prix / coût unitaire")}</th><th>${__("Valeur")}</th><th>${__("Stock après")}</th><th>${__("CMP après")}</th></tr></thead><tbody>${evo}</tbody></table></div></div>` : "";
    $td.html(`${d.avance && lg.qty_avance > 0 ? `<div class="ba-note">🕓 ${__("Vendu avant l’achat (quantité : {0}). La facture {1} ({2}) est datée du {3} : elle reste dans son année, l’article finit {4} en négatif au prix de cet achat ({5} l’unité), sans ajout au stock initial.", [ba_qte(lg.qty_avance), ba_esc(d.avance.piece), ba_esc(d.avance.tiers || ""), ba_jour(d.avance.date), this.annee, ba_dt(d.avance.prix)])}</div>` : ""}
      ${d.ajout ? `<div class="ba-note">➕ ${__("Ajouté au stock initial de {0} pour combler le négatif : {1} à {2} l’unité.", [d.ajout.annee, ba_qte(d.ajout.qty), ba_dt(d.ajout.valeur)])}</div>` : ""}
      ${evolution}
      <div class="ba-facture"><div class="tete"><b>${__("Entrées (factures d’achat)")}</b></div>${e || `<div class="regl text-muted">${__("Aucune facture d’achat cette année.")}</div>`}</div>
      ${tr ? `<div class="ba-facture"><div class="tete"><b>${__("Transformations")}</b>${d.transfo && !ba_nul(d.transfo.valeur) ? ` <span class="text-muted">${d.transfo.valeur > 0 ? __("valeur reçue : {0}", [ba_dt(d.transfo.valeur)]) : __("valeur partie : {0}", [ba_dt(-d.transfo.valeur)])}</span>` : ""}</div>${tr}</div>` : ""}
      ${ecart}
      <div class="ba-facture"><div class="tete"><b>${__("Sorties (factures de vente)")}</b></div>${s || `<div class="regl text-muted">${__("Aucune.")}</div>`}</div>`);
  }

  bloc_import(i) {
    const exclus = i.lignes.filter((l) => l.exclu), saisi = i.comptable != null;
    const lignes = [["douane", __("Valeur en douane")], ["maritime", __("Transport maritime")], ["transitaire", __("Transitaire")],
      ["transport", __("Transport")], ["dd", __("Droits de douane (DD)")], ["locaux", __("Frais locaux")]];
    const valeur = (k) => (saisi ? i.stock[k] : i.propose[k]);
    // Le texte du champ : la formule tapée si c'en était une, sinon le montant.
    const texte = (k) => (saisi && (i.formules || {})[k]) || (valeur(k) != null ? ba_dt(valeur(k)) : "");
    return `<div class="ba-import" data-facture="${ba_esc(i.facture)}" data-ht="${i.ht}">
      <div class="tete"><span class="nom">${ba_esc(i.fournisseur)}</span>
        <span><a href="/app/purchase-invoice/${encodeURIComponent(i.facture)}" target="_blank">${ba_esc(i.facture)}</a> · ${ba_jour(i.date)} · ${__("{0} lignes d’articles", [i.articles])}</span></div>
      <div class="ba-note" style="margin:4px 0 6px">${__("HT {0} · TVA {1} · TTC {2}", [ba_dt(i.ht), ba_dt(i.tva), ba_dt(i.ttc)])}</div>
      <div class="pied" style="border-top:0;margin-top:0;padding-top:0"><span class="ba-resultat">${saisi
        ? `<span class="ba-pastille encaisse">${__("valeur du comptable : {0} (prix × {1})", [ba_dt(i.valeur), ba_qte(i.coefficient)])}</span>`
        : ba_nul(i.perso) ? `<span class="ba-pastille gris">${__("valeur de la facture")}</span>`
        : `<span class="ba-pastille en_attente">${__("{0} de postes non comptés retirés · valeur des articles : {1} (prix × {2})", [ba_dt(i.perso), ba_dt(i.valeur), ba_qte(i.coefficient)])}</span>`}</span></div>
      <details class="ba-valeur-stock" style="margin-top:8px" ${saisi ? "open" : ""}>
        <summary style="cursor:pointer;font-weight:600">${__("Valeur pour le stock, selon le comptable")}</summary>
        <div class="ba-note" style="margin:6px 0">${__("Tapez les montants hors taxe, en dinars — ou une formule, calculée pour vous : « 46 765,484 + 80 000 », « 8800 * 3,39 », « (1200 + 300) / 2 ». Leur somme devient la valeur des articles de cette facture dans le stock. La valeur en douane et les droits de douane se lisent sur la déclaration en douane. Les achats ne changent pas.")}
          ${saisi ? "" : Object.keys(i.propose).length ? __("Les montants déjà remplis sont proposés d’après les postes de la facture : vérifiez-les.") : ""}</div>
        ${lignes.map(([k, nom]) => `<label class="lg" style="align-items:center"><span style="min-width:200px">${nom}</span>
          <input type="text" class="form-control input-sm ba-vs" data-cle="${k}" style="width:300px;text-align:right" value="${ba_esc(texte(k))}">
          <span class="ba-vs-res" style="min-width:140px;font-weight:600">${saisi && (i.formules || {})[k] ? "= " + ba_dt(valeur(k)) : ""}</span></label>`).join("")}
        <div class="pied"><span>${__("Valeur des articles")}</span> <b class="ba-vs-somme">–</b> <span class="text-muted ba-vs-coef"></span>
          <button type="button" class="btn btn-primary btn-sm" data-action="valoriser">${__("Enregistrer")}</button>
          ${saisi ? `<button type="button" class="btn btn-default btn-sm" data-action="devaloriser">↩ ${__("Revenir à la valeur de la facture")}</button>` : ""}</div>
        <details style="margin-top:6px"><summary class="text-muted" style="cursor:pointer">${__("Les postes de la facture, pour vous aider")}</summary>
          ${i.lignes.map((l) => `<div class="lg" style="display:flex;gap:8px"><span class="m" style="min-width:110px;text-align:right">${ba_dt(l.montant)}</span>
            <span>${ba_esc(l.libelle)}${l.tva ? ` <span class="ba-pastille gris">${__("TVA")}</span>` : ""}${l.exclu ? ` <span class="ba-pastille gris">${__("non compté dans les achats")}</span>` : ""}
            <span class="text-muted">· ${ba_esc(String(l.compte || "").replace(/ - [^-]+$/, ""))}</span></span></div>`).join("")}</details>
      </details></div>`;
  }

  // Un montant ou une formule tapés à la française : « 1 234,500 », « 46 765,484 + 80 000 », « 8800 * 3,39 ».
  // Même lecture que `regles.calculer` côté serveur, signe par signe (rien n'est exécuté). Vide → null, illisible → NaN.
  calculer(texte) {
    let t = String(texte || "").replace(/[\s\u202f\u00a0]/g, "").replace(/^=+/, "").replace(/[×xX]/g, "*").replace(/÷/g, "/").replace(/[−–]/g, "-");
    if (t === "") return null;
    const jetons = t.match(/\d[\d.,]*|[-+*\/()]/g) || [];
    if (jetons.join("") !== t) return NaN;
    const nombre = (j) => {
      const v = j.includes(",") && j.includes(".") ? (j.lastIndexOf(",") > j.lastIndexOf(".") ? j.replace(/\./g, "").replace(",", ".") : j.replace(/,/g, "")) : j.replace(",", ".");
      return /^\d+(\.\d*)?$/.test(v) ? +v : NaN;
    };
    let i = 0;
    const facteur = () => {
      const j = jetons[i++];
      if (j === undefined) return NaN;
      if (j === "-") return -facteur();
      if (j === "+") return facteur();
      if (j === "(") { const v = somme(); return jetons[i++] === ")" ? v : NaN; }
      return nombre(j);
    };
    const produit = () => { let v = facteur(); while (jetons[i] === "*" || jetons[i] === "/") { const op = jetons[i++], d = facteur(); v = op === "*" ? v * d : v / d; } return v; };
    const somme = () => { let v = produit(); while (jetons[i] === "+" || jetons[i] === "-") { const op = jetons[i++], d = produit(); v = op === "+" ? v + d : v - d; } return v; };
    const v = somme();
    return i === jetons.length && isFinite(v) ? Math.round(v * 1000) / 1000 : NaN;
  }

  somme_valeur_stock($bloc) {
    let somme = 0, saisi = false, illisible = false;
    $bloc.find(".ba-vs").each((_, e) => {
      const brut = $(e).val(), n = this.calculer(brut), $res = $(e).closest("label").find(".ba-vs-res");
      if (n == null) return $res.text("");
      if (isNaN(n) || n < 0) { illisible = true; return $res.html(`<span style="color:#b91c1c">${__("illisible")}</span>`); }
      $res.text(/[-+*\/()×xX÷]/.test(String(brut).replace(/^\s*=/, "")) ? "= " + ba_dt(n) : "");   // le résultat, seulement pour une formule
      somme += n; saisi = true;
    });
    $bloc.find('[data-action="valoriser"]').prop("disabled", illisible);
    const ht = parseFloat($bloc.attr("data-ht")) || 0;
    $bloc.find(".ba-vs-somme").text(saisi ? ba_dt(somme) : "–");
    $bloc.find(".ba-vs-coef").text(saisi && ht ? __("prix × {0}", [ba_qte(somme / ht)]) : "");
  }

  async valoriser($bloc, defaire) {
    const valeurs = {};
    $bloc.find(".ba-vs").each((_, e) => { valeurs[$(e).attr("data-cle")] = ($(e).val() || "").trim(); });
    await frappe.call({ method: BA_API + "valoriser_import", args: { facture: $bloc.attr("data-facture"), valeurs, defaire: defaire ? 1 : 0 }, freeze: true });
    delete this.cache.stock;
    delete this.cache.resultat;
    frappe.show_alert({ message: defaire ? __("Retour à la valeur de la facture.") : __("Enregistré : le stock est recalculé."), indicator: "green" });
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
        delete this.cache.stock; delete this.cache.resultat;
        frappe.show_alert({ message: __("Stock initial enregistré : {0} articles, {1} DT.", [r.articles, ba_dt(r.valeur)]), indicator: "green" });
        this.aller("stock");
      },
      secondary_action_label: __("Vérifier sans enregistrer"),
      secondary_action: async () => montrer(await appeler(d.get_value("texte"), true), false),
    });
    d.show();
  }

  // ─────────────── Export ───────────────
  // Le stock initial retenu, article par article : saisi, retiré par le rapprochement, ajouté, retenu.
  async exporter_initial() {
    const d = (await frappe.call({ method: BA_API + "detail_stock_initial", args: { annee: this.annee }, freeze: true })).message;
    const n = (x, dec) => (x == null ? "" : String(Math.round((+x || 0) * (dec || 1000)) / (dec || 1000)).replace(".", ","));
    const titres = ["Code", "Article", "Unité", "Qté saisie", "Valeur unitaire saisie", "Valeur saisie", "Qté retirée (rapprochement)", "Qté ajoutée (jamais en négatif)",
      "Valeur unitaire de l'ajout", "Qté retenue", "Valeur unitaire retenue", "Valeur retenue"];
    const lignes = d.lignes.map((l) => [l.item_code, l.nom, l.unite, n(l.qty_saisie), n(l.valeur_saisie, 1e6), n(l.total_saisi), n(l.retire), n(l.ajoute),
      n(l.valeur_ajout, 1e6), n(l.qty), n(l.valeur, 1e6), n(l.total)]);
    const cellule = (c) => `"${String(c == null ? "" : c).replace(/"/g, '""')}"`;
    const csv = "\ufeff" + [titres, ...lignes].map((l) => l.map(cellule).join(";")).join("\r\n");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    a.download = `bilan-${this.annee}-stock-initial.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  }

  exporter(quoi) {
    const n = (x) => String(Math.round((+x || 0) * 1000) / 1000).replace(".", ",");
    let titres = [], lignes = [];
    const zone = quoi.replace("-avant", "");
    if (zone === "ventes" || zone === "achats") {
      const vente = zone === "ventes", d = vente ? this.cache.ventes : this.cache.achats.factures, m = this.mots(vente);
      const par_facture = this.vue[zone] === "factures";
      const debut_t = par_facture ? ["Facture", "Pièce ERPNext", "Date", m.tiers] : [m.tiers, "Factures"];
      const debut = (l) => (par_facture ? [l.numero || l.name, l.name, l.date, l.nom] : [l.nom, l.factures]);
      if (quoi.endsWith("-avant")) {
        titres = [...debut_t, ...d.colonnes.map((c) => BA_MODES[c]), "Total"];
        lignes = (par_facture ? d.avant.factures : d.avant.lignes).map((l) => [...debut(l), ...d.colonnes.map((c) => n(l[c])), n(l.total)]);
      } else {
        titres = [...debut_t, "HT", "TVA", "Timbre et divers", "TTC", ...d.colonnes.map((c) => BA_MODES[c]), "Dont pertes", "Dont sans paiement rattaché", ...(vente ? ["Dont avoirs"] : []), m.dette, ...(vente ? ["Dont pas encore encaissé", "Détail pas encore encaissé"] : []), m.depuis, m.du, "Détail depuis"];
        lignes = this.filtrer(par_facture ? d.factures : d.lignes, this.q[zone]).map((l) => [...debut(l), n(l.ht), n(l.tva), n(Math.round((l.ttc - l.ht - l.tva) * 1000) / 1000), n(l.ttc), ...d.colonnes.map((c) => n(l[c])), n(l.perte), n(l.suppose), ...(vente ? [n(l.avoirs)] : []), n(l.dette), ...(vente ? [n(l.attente), this.attente_texte(l)] : []), n(l.depuis), n(l.du), this.depuis_texte(l)]);
      }
    } else if (quoi === "depenses") {
      const d = this.cache.achats.depenses, par_ecriture = this.vue.depenses === "ecritures";
      titres = [...(par_ecriture ? ["Date", "Écriture", "Libellé", "Compte de charge"] : ["Compte de charge", "Lignes"]), "HT", "TVA", "TTC", ...d.sources.map((s) => BA_SOURCES[s])];
      lignes = this.filtrer(par_ecriture ? d.ecritures : d.lignes, this.q.depenses).map((l) => [...(par_ecriture ? [l.date, l.piece, l.libelle, l.compte] : [l.compte, l.ecritures]), n(l.ht), n(l.tva), n(l.ttc), ...d.sources.map((s) => n(l[s]))]);
    } else if (quoi === "ecart_erpnext") {
      titres = ["Code", "Article", "Groupe", "Unité", "Qté au bilan", "Qté dans ERPNext", "Écart (bilan − ERPNext)", "Livré sans facture dans l'année", "Coût moyen", "Valeur de l'écart",
        "Fin d'année validée", "Qté sans votre validation", "Écart validé", "Valeur de l'écart validé"];
      lignes = this.lignes_ecart().map((l) => [l.item_code, l.nom, l.groupe || "", l.unite, n(l.qty_bilan), n(l.qty_erpnext), n(l.ecart), n(l.non_facture),
        l.cout == null ? "" : String(l.cout).replace(".", ","), l.valeur == null ? "" : n(l.valeur),
        ...(l.valide ? [n(l.valide.qty), n(l.valide.avant), n(l.valide.ecart), l.valide.valeur == null ? "" : n(l.valide.valeur)] : ["", "", "", ""])]);
    } else {
      titres = ["Code", "Article", "Unité", "Qté initiale", "Qté entrée", "Qté transformée", "Écart d'inventaire", "Valeur de l'écart", "Qté sortie", "Qté finale", "Coût moyen final", "Valeur initiale", "Achats", "Coût des ventes", "Valeur finale", "Alerte"];
      lignes = this.lignes_stock().map((l) => [l.item_code, l.nom, l.unite, n(l.qty_initiale), n(l.qty_entree), n(l.qty_transfo), n(l.qty_ecart), n(l.valeur_ecart), n(l.qty_sortie), n(l.qty_finale),
        l.cout_moyen == null ? "" : String(l.cout_moyen).replace(".", ","), n(l.valeur_initiale), n(l.valeur_entree), n(l.cout_sorties), n(l.valeur_finale), l.alertes.join(" ")]);
    }
    const cellule = (c) => `"${String(c == null ? "" : c).replace(/"/g, '""')}"`;
    const csv = "\ufeff" + [titres, ...lignes].map((l) => l.map(cellule).join(";")).join("\r\n");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    a.download = `bilan-${this.annee}-${quoi}${zone !== "stock" && quoi !== "depenses" && this.vue[zone] === "factures" ? "-par-facture" : ""}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  }
}
