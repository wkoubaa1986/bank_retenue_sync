// Même convention que bank/ecarts.tolerance : plancher 1 DT, 0,5 %, plafond 10 DT.
function ib_tolerance(montant) {
  return Math.min(Math.max(1, 0.005 * Math.abs(flt(montant || 0, 3))), 10);
}

frappe.pages["identification-bancaire"].on_page_load = function (wrapper) {
  const page = frappe.ui.make_app_page({
    parent: wrapper,
    title: "Identification bancaire",
    single_column: true,
  });
  $(wrapper).find(".layout-main-section").html(
    frappe.render_template("identification_bancaire", {})
  );
  new IdentificationBancaire(wrapper, page);
};

// Rendu pur : lignes, KPI et couverture viennent de
// bank_retenue_sync.api.mouvements.get_data. Le JS ne calcule aucun montant.

const IB_STATUTS = ["Identifie", "Identifie non comptabilise", "Orphelin", "A verifier", "Ignore"];
// Mouvements qui ont leur propre circuit : pas d'écriture « à la main » (miroirs de
// mouvements.REGLES_CIRCUIT_DEDIE et mouvements.CATEGORIES_CIRCUIT_DEDIE).
const IB_REGLES_CIRCUIT_DEDIE = ["enc_cheque", "enc_cheque_preavise", "enc_effet", "vir_aramex", "remise_tpe",
  "cheque_repris"];
const IB_CATEGORIES_CIRCUIT_DEDIE = ["frais_bancaires", "frais_lc"];
const ib_carte_annulee = (r) => (r.groupe || "").startsWith("annulation-cb-");

/** Mouvement sans pièce et sans circuit à lui : « ✍️ Créer l'écriture » (miroir de mouvements._sans_piece). */
function ib_sans_piece(r) {
  return ["Orphelin", "A verifier"].includes(r.statut) && !r.document_name && !r.lien_manuel && !r.ignore_manuel
    && !ib_carte_annulee(r) && !IB_REGLES_CIRCUIT_DEDIE.includes(r.regle)
    && !IB_CATEGORIES_CIRCUIT_DEDIE.includes(r.categorie);
}

const IB_STATUT_LABEL = {
  Identifie: "Identifié",
  "Identifie non comptabilise": "Identifié non comptabilisé",
  Orphelin: "Orphelin",
  "A verifier": "À vérifier",
  Ignore: "Ignoré",
};

// Champs affichés dans l'aperçu pop-up, par doctype (affichage uniquement).
const IB_PREVIEW_FIELDS = {
  "Journal Entry": [
    ["posting_date", "Date", "date"],
    ["cheque_no", "Numéro de référence"],
    ["total_debit", "Montant", "currency"],
    ["docstatus", "Statut", "docstatus"],
    ["user_remark", "Libellé"],
  ],
  "Payment Entry": [
    ["posting_date", "Date", "date"],
    ["party", "Tiers"],
    ["reference_no", "Référence"],
    ["paid_amount", "Montant", "currency"],
    ["docstatus", "Statut", "docstatus"],
  ],
  "Encaissement Paiement": [
    ["date", "Date", "date"],
    ["docstatus", "Statut", "docstatus"],
  ],
};

class IdentificationBancaire {
  constructor(wrapper, page) {
    this.$root = $(wrapper).find(".layout-main-section");
    this.page = page;
    this.state = {
      start: 0,
      page_length: 100,
      order_by: "date",
      order_dir: "desc",
      filters: {},
    };
    this._bind();
    this._actions();
    this._boot();
  }

  // ------------------------------------------------------------------ setup

  async _boot() {
    try {
      const r = await frappe.call({ method: this._m("get_filtres") });
      const f = r.message || {};
      // Banque (16/11/2026) : Zitouna par défaut ; le choix n'apparaît que si le registre en porte une autre.
      const banques = f.banques || ["Zitouna"];
      this._banques = banques;
      this._fill("banque", banques);
      this.$root.find('[data-role="banque"]').toggle(banques.length > 1);
      this._fill("sens", f.sens || []);
      this._fill("statut", f.statut || f.statuts || [], IB_STATUT_LABEL);
      this._fill("categorie", f.categories || []);
      // Le libellé du choix « au-delà du seuil » porte la valeur du seuil : sans elle, l'option
      // ne dit pas à partir de quel montant une transaction est signalée.
      const seuil = flt(f.seuil_ecart || 5, 3);
      (f.ecarts || []).forEach((o) => {
        const lbl =
          o.valeur === "signale"
            ? `Écart supérieur à ${format_number(seuil, null, 3)}`
            : o.libelle;
        this.$root
          .find('[data-f="ecart"]')
          .append(`<option value="${o.valeur}">${frappe.utils.escape_html(lbl)}</option>`);
      });
      // Borne BASSE seulement : les 90 derniers jours de données réellement PRÉSENTES, et non
      // la date du jour — le registre peut ne contenir qu'un historique ancien, auquel cas un
      // filtre calé sur aujourd'hui afficherait une page vide.
      //
      // /!\ Surtout PAS de borne haute par défaut. Elle serait figée à l'ouverture de l'onglet,
      // et tout mouvement importé ensuite disparaîtrait sans un mot — c'est exactement ce qui
      // s'est produit : une page ouverte avant un import ne montrait plus rien au-delà.
      if (f.date_max) {
        const min = String(frappe.datetime.add_days(f.date_max, -90)).substring(0, 10);
        this.$root
          .find('[data-f="date_from"]')
          .val(f.date_min && String(f.date_min) > min ? String(f.date_min).substring(0, 10) : min);
      }
    } catch (e) {
      // pas bloquant : les filtres restent vides, la table se charge quand même
      console.error("identification-bancaire: get_filtres", e);
    }
    this.load();
    this._load_solde();
    this._load_solde_biat();
    this._load_avances();
  }

  _m(fn) {
    return `bank_retenue_sync.api.mouvements.${fn}`;
  }

  // La banque affichée. Sur BIAT, le rattachement se limite aux traites émises.
  _banque() {
    return this.$root.find('[data-f="banque"]').val() || "Zitouna";
  }

  _autre_banque() {
    return this._banque() !== "Zitouna";
  }

  async _changer_banque() {
    const autre = this._autre_banque();
    // Catégories et période de la banque choisie ; les filtres de l'autre ne s'appliquent plus.
    this.$root.find('[data-f="statut"], [data-f="sens"], [data-f="ecart"], [data-f="search"], [data-f="date_to"]').val("");
    this.$root.find('[data-f="vue"]').val("banque").prop("disabled", autre);
    const $cat = this.$root.find('[data-f="categorie"]');
    $cat.find("option").not(":first").remove();
    try {
      const r = await frappe.call({ method: this._m("get_filtres"), args: { banque: this._banque() } });
      const f = r.message || {};
      this._fill("categorie", f.categories || []);
      let depuis = "";
      if (f.date_max) {
        const min = String(frappe.datetime.add_days(f.date_max, -90)).substring(0, 10);
        depuis = f.date_min && String(f.date_min) > min ? String(f.date_min).substring(0, 10) : min;
      }
      this.$root.find('[data-f="date_from"]').val(depuis);
    } catch (e) {
      console.error("identification-bancaire: get_filtres (banque)", e);
    }
    // Les bandeaux de solde restent affichés pour les DEUX banques, quelle que soit celle dont on regarde
    // les mouvements : seul le titre de la banque choisie est mis en avant.
    this._marquer_banque();
    this.load();
    this._load_solde();
    this._load_solde_biat();
  }

  _marquer_banque() {
    const banque = this._banque();
    this._outils_de_la_banque();
    this.$root.find('[data-role="titre-solde"]').each((_i, el) => {
      $(el).toggleClass("active", $(el).attr("data-banque") === banque);
    });
  }

  _fill(name, values, labels) {
    const $sel = this.$root.find(`[data-f="${name}"]`);
    values.forEach((v) => {
      $sel.append(
        `<option value="${frappe.utils.escape_html(v)}">${frappe.utils.escape_html(
          (labels && labels[v]) || v
        )}</option>`
      );
    });
  }

  _bind() {
    let timer = null;
    this.$root.on("change", "[data-f]", (e) => {
      this.state.start = 0;
      if ($(e.currentTarget).attr("data-f") === "banque") return this._changer_banque();
      this.load();
    });
    this.$root.on("input", '[data-f="search"]', () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        this.state.start = 0;
        this.load();
      }, 400);
    });
    this.$root.on("click", "th.sortable", (e) => {
      const field = $(e.currentTarget).data("field");
      if (this.state.order_by === field) {
        this.state.order_dir = this.state.order_dir === "asc" ? "desc" : "asc";
      } else {
        this.state.order_by = field;
        this.state.order_dir = "desc";
      }
      this.state.start = 0;
      this.load();
    });
    this.$root.on("click", '[data-action="prev"]', () => {
      this.state.start = Math.max(0, this.state.start - this.state.page_length);
      this.load();
    });
    this.$root.on("click", '[data-action="next"]', () => {
      if (this.state.start + this.state.page_length < (this._total || 0)) {
        this.state.start += this.state.page_length;
        this.load();
      }
    });
    this.$root.on("click", "a[data-preview]", (e) => {
      e.preventDefault();
      const $a = $(e.currentTarget);
      this._preview($a.attr("data-doctype"), $a.attr("data-name"));
    });
    this.$root.on("click", "[data-ignorer]", (e) =>
      this._ignorer($(e.currentTarget).attr("data-ignorer"))
    );
    this.$root.on("click", "[data-ecart-carte]", (e) =>
      this._cartes_biat(false, $(e.currentTarget).attr("data-ecart-carte"))
    );
    this.$root.on("click", "[data-remise-biat]", (e) =>
      this._remise_biat($(e.currentTarget).attr("data-remise-biat"))
    );
    this.$root.on("click", "[data-reactiver]", (e) =>
      this._reactiver($(e.currentTarget).attr("data-reactiver"))
    );
    // Rattachement manuel (06/10/2026) : désigner soi-même la ou les pièces d'un mouvement.
    this.$root.on("click", "[data-completer]", (e) =>
      this._completer_bordereau($(e.currentTarget).attr("data-completer")));
    this.$root.on("click", "[data-frais-lc]", (e) =>
      this._frais_lc($(e.currentTarget).attr("data-frais-lc")));
    this.$root.on("click", "[data-defaire]", (e) =>
      this._defaire($(e.currentTarget).attr("data-defaire")));
    this.$root.on("click", "[data-dette-client]", (e) =>
      this._dette_client($(e.currentTarget).attr("data-dette-client")));
    this.$root.on("click", "[data-credit-fournisseur]", (e) =>
      this._credit_fournisseur($(e.currentTarget).attr("data-credit-fournisseur")));
    this.$root.on("click", "[data-rattacher]", (e) =>
      this._rattacher($(e.currentTarget).attr("data-rattacher"))
    );
    this.$root.on("click", "[data-arbitrer-cb]", (e) =>
      this._arbitrer_cb(e.currentTarget.dataset.arbitrerCb, e.currentTarget.dataset.decision, e.currentTarget.dataset.autre)
    );
    this.$root.on("click", "[data-detacher]", (e) =>
      this._detacher($(e.currentTarget).attr("data-detacher"), e.currentTarget.hasAttribute("data-traite"))
    );
    this.$root.on("click", "[data-basculer]", (e) =>
      this._basculer($(e.currentTarget).attr("data-basculer"), $(e.currentTarget).attr("data-piece")));
    this.$root.on("click", "[data-sans-piece]", (e) =>
      this._ecriture_sans_piece($(e.currentTarget).attr("data-sans-piece")));
    this.$root.on("click", '[data-action="historique-solde"]', () => this._historique_solde());
    this.$root.on("click", '[data-action="decomposer-biat"]', () => this._decomposer_biat());
    this.$root.on("click", '[data-action="activer-biat"]', () => this._activer_biat());
    this.$root.on("click", '[data-action="cartes-biat"]', () => this._cartes_biat());
    // Le bandeau de la somme s'ouvre et se referme d'un clic, où que l'on clique dessus.
    this.$root.on("click", '[data-role="solde-total"]', () => {
      try { localStorage.setItem("ib_banques_ouvertes", this._banques_ouvertes() ? "0" : "1"); } catch (e) { /* stockage refusé */ }
      this._render_total();
    });
    this.$root.on("click", '[data-action="voir-biat"]', () => {
      const $sel = this.$root.find('[data-f="banque"]');
      if ($sel.val() !== "BIAT") $sel.val("BIAT").trigger("change");
      this.$root.find(".ib-kpis")[0].scrollIntoView({ behavior: "smooth", block: "start" });
    });
    this.$root.on("click", '[data-action="capturer-biat"]', () => {
      frappe.confirm(__("Le robot va lire le solde du compte BIAT sur le portail. Continuer ?"),
        () => this._load_solde_biat(true));
    });
    // Le titre d'un bandeau choisit la banque dont on regarde les mouvements.
    this.$root.on("click", '[data-role="titre-solde"]', (e) => {
      const banque = $(e.currentTarget).attr("data-banque");
      const $sel = this.$root.find('[data-f="banque"]');
      if ($sel.val() !== banque && $sel.find(`option[value="${banque}"]`).length) $sel.val(banque).trigger("change");
    });
    this.$root.on("click", '[data-action="decomposer"]', () => this._decomposer_ecart());
    this.$root.on("click", '[data-action="facture-avance"]', () => this._facture_avance());
    this.$root.on("click", '[data-action="rapprochement"]', () => this._rapprochement());
    this.$root.on("click", '[data-action="capturer"]', () =>
      frappe.confirm(
        __("Une nouvelle capture du solde va être demandée à la banque, puis lue. Continuer ?"),
        () => this._load_solde(true)
      )
    );
    this.$root.on("click", "[data-groupe]", (e) =>
      this._groupe($(e.currentTarget).attr("data-groupe"))
    );
  }

  _actions() {
    this.page.set_primary_action(
      __("Reclassifier"),
      () => this._reclassifier(),
      "refresh"
    );
    // CE QUI NE VAUT QUE POUR ZITOUNA est rangé dans `_zitouna` et masqué quand on regarde une autre
    // banque : ces outils lisent le relevé Zitouna (virements émis, lettres de crédit, chèques revenus
    // impayés, écarts banque ↔ ERPNext). Les laisser affichés sur la BIAT ferait croire qu'ils la traitent.
    this._zitouna = [];
    const zitouna = ($el) => { this._zitouna.push($el); return $el; };
    zitouna(this.page.add_menu_item(__("Écarts banque ↔ ERPNext"), () => this._rapprochement()));
    // « Générer les règlements » ne réglait RIEN (il décrit la colonne Règlement) : renommé le 14/10/2026,
    // le vrai règlement des dettes a son bouton ci-dessous.
    zitouna(this.page.add_menu_item(__("Décrire les règlements (colonne Règlement)"), () => this._reglements()));
    zitouna(this.page.add_menu_item(__("Frais de LC par fournisseur (%)"), () => this._rapport_frais_lc()));
    zitouna(this.page.add_inner_button(__("Régler les dettes (Aramex / honoraires)"), () => this._regler_dettes()));
    // Le passage traite Zitouna PUIS la BIAT (relevé du robot s'il est activé, encaissement des remises).
    this.page.add_menu_item(__("Lancer la vérification bancaire maintenant (toutes les banques)"), () => this._lancer_verification());
    this.page.add_menu_item(__("Dernières vérifications bancaires"), () => this._verifications());
    zitouna(this.page.add_menu_item(__("Chèques impayés → sans provision"), () => this._impayes()));
    // bouton visible dans l'en-tête (pas seulement dans le menu « ··· »)
    zitouna(this.page.add_inner_button(__("Régulariser un chèque impayé"), () => this._regulariser_impaye()));
    this._menu_rafraichir = this.page.add_menu_item(__("Rafraîchir le relevé de la banque affichée"), () => this._rafraichir());
    this.page.add_menu_item(__("Exporter en Excel (banque affichée)"), () => this._excel());
    this.page.add_menu_item(__("Réglages (dépenses récurrentes, banques, robot)"), () =>
      frappe.set_route("Form", "Bank Retenue Sync Settings")
    );
  }

  // Affiche ou masque les outils propres à Zitouna selon la banque regardée.
  _outils_de_la_banque() {
    const autre = this._autre_banque();
    (this._zitouna || []).forEach(($el) => $el && $el.toggle && $el.toggle(!autre));
  }

  // ------------------------------------------------- règlement des dettes et passages (14/10/2026)
  // Le passage de 15h du 14/10 avait importé les virements Aramex sans aller jusqu'au règlement, et
  // sans rien dire. Désormais : on règle à la main quand on veut, on relance un passage, et chaque
  // passage se lit (indicateur à côté du titre, détail étape par étape).

  async _regler_dettes() {
    const r = await frappe.call({ method: this._m("apercu_reglements"), freeze: true,
                                  freeze_message: __("Recherche des virements émis…") });
    const m = r.message || {}, lignes = m.lignes || [];
    const esc = frappe.utils.escape_html;
    const fmt = (v) => format_number(flt(v, 3), null, 3);
    const a_regler = lignes.filter((l) => l.status === "a regler");
    const autres = lignes.filter((l) => l.status !== "a regler");
    const statut = { "en attente": __("en attente"), ambigu: __("ambigu — plusieurs candidats"), "rien a faire": __("rien à faire") };
    const html = `<div style="font-size:13px">
      <p style="color:var(--text-muted)">${__("Une facture Aramex ou une note d'honoraire posée sur son compte d'attente est réglée quand un virement émis du MÊME montant (au millime) paraît au relevé après elle, et qu'il n'y a qu'un candidat de chaque côté. L'écriture d'attente est remplacée par une écriture sur la banque, à la même date, avec la référence du virement.")}</p>
      ${a_regler.length ? `<h5>${__("À régler maintenant")} (${a_regler.length})</h5>
        <table class="table table-bordered" style="font-size:12px"><thead><tr><th>${__("Pièce")}</th><th>${__("Dette")}</th>
          <th style="text-align:right">${__("Montant")}</th><th>${__("Virement")}</th><th>${__("Date de la pièce")}</th></tr></thead>
        <tbody>${a_regler.map((l) => `<tr><td>${esc(l.je_ancienne || "")}</td><td>${esc((l.flux || "").replace("reglement_", ""))}</td>
          <td style="text-align:right">${fmt(l.montant)}</td><td>${esc(l.reference || "")}</td><td>${esc(l.date || "")}</td></tr>`).join("")}</tbody></table>`
        : `<p><b>${__("Rien à régler pour l'instant.")}</b></p>`}
      ${autres.length ? `<h6 style="margin-top:10px">${__("En attente")}</h6><ul style="font-size:12px">${autres.map((l) =>
          `<li>${esc(l.je || l.je_ancienne || l.flux || "")} ${l.montant ? "— " + fmt(l.montant) : ""} : ${esc(statut[l.status] || l.status || "")}${l.raison ? " — " + esc(l.raison) : ""}</li>`).join("")}</ul>` : ""}
    </div>`;
    const d = new frappe.ui.Dialog({ title: __("Régler les dettes (Aramex / honoraires)"), size: "large",
      fields: [{ fieldtype: "HTML", options: html }],
      primary_action_label: a_regler.length ? __("Régler {0} dette(s)", [a_regler.length]) : __("Fermer"),
      primary_action: async () => {
        if (!a_regler.length) return d.hide();
        const r2 = await frappe.call({ method: this._m("regler_dettes"), freeze: true, freeze_message: __("Règlement…") });
        d.hide();
        const res = r2.message || {};
        if ((res.erreurs || []).length) {
          frappe.msgprint({ title: __("Règlement incomplet"), indicator: "orange",
            message: (res.erreurs || []).map((e) => `${esc(e.je || "")} : ${esc(e.error || "")}`).join("<br>") });
        } else {
          frappe.show_alert({ message: __("{0} dette(s) réglée(s).", [res.regles || 0]), indicator: "green" }, 6);
        }
        this.load();
      } });
    d.show();
  }

  async _lancer_verification() {
    frappe.confirm(__("Lancer maintenant un passage complet de vérification bancaire (export, solde, identification, écritures, règlement des dettes) ? Comptez quelques minutes ; le résultat s'affiche à côté du titre."), async () => {
      await frappe.call({ method: this._m("lancer_verification") });
      frappe.show_alert({ message: __("Vérification bancaire en file."), indicator: "blue" }, 6);
      setTimeout(() => this._indicateur_verification(), 3000);
    });
  }

  async _indicateur_verification() {
    try {
      const r = await frappe.call({ method: this._m("dernieres_verifications"), args: { limite: 1 } });
      const v = (r.message || [])[0];
      if (!v) return;
      const heure = frappe.datetime.str_to_user(v.started_at).replace(/:\d\d(\.\d+)?$/, "");
      const etat = { Success: ["green", "✓"], Partial: ["orange", __("étape en erreur")], Failed: ["red", __("échec")],
                     Running: ["blue", __("en cours…")] }[v.status] || ["gray", v.status];
      this.page.set_indicator(__("Vérification {0} {1}", [heure, etat[1]]), etat[0]);
      const $ind = this.page.indicator || this.page.$title_area.find(".indicator-pill");
      $($ind).css("cursor", "pointer").attr("title", __("Dernières vérifications bancaires")).off("click.brs")
        .on("click.brs", () => this._verifications());
      if (v.status === "Running") setTimeout(() => this._indicateur_verification(), 20000);
    } catch (e) { /* l'indicateur ne doit jamais gêner la page */ }
  }

  async _verifications() {
    const r = await frappe.call({ method: this._m("dernieres_verifications"), args: { limite: 10 } });
    const esc = frappe.utils.escape_html;
    const couleur = { Success: "green", Partial: "orange", Failed: "red", Running: "blue" };
    const libelle = { Success: __("Réussi"), Partial: __("Étape en erreur"), Failed: __("Échec / interrompu"), Running: __("En cours") };
    const html = (r.message || []).map((v) => `<div style="border:1px solid var(--border-color);border-radius:8px;padding:8px 10px;margin-bottom:8px">
        <div><span class="indicator-pill ${couleur[v.status] || "gray"}">${esc(libelle[v.status] || v.status)}</span>
          <b style="margin-left:6px">${esc(frappe.datetime.str_to_user(v.started_at))}</b>
          ${v.finished_at ? `→ ${esc(frappe.datetime.str_to_user(v.finished_at).split(" ").pop())}` : ""}
          <span style="color:var(--text-muted);font-size:12px;margin-left:6px">${esc(v.declencheur || "")} · ${esc(v.name)}</span></div>
        ${(v.erreurs || []).length ? `<div style="color:var(--red-600);font-size:12px;margin-top:4px">${v.erreurs.map(esc).join("<br>")}</div>` : ""}
        ${(v.etapes || []).length ? `<details style="margin-top:4px;font-size:12px"><summary style="cursor:pointer">${__("Étapes")}</summary>
          <table class="table table-condensed" style="font-size:12px;margin:4px 0 0">${v.etapes.map((e) =>
            `<tr><td>${e.ok ? "✓" : "✗"}</td><td>${esc(e.libelle)}</td><td style="color:${e.ok ? "var(--text-muted)" : "var(--red-600)"}">${esc(e.detail || "")}</td></tr>`).join("")}</table></details>` : ""}
      </div>`).join("") || `<p>${__("Aucun passage journalisé pour l'instant (le journal existe depuis le 14/10/2026).")}</p>`;
    new frappe.ui.Dialog({ title: __("Dernières vérifications bancaires"), size: "large",
      fields: [{ fieldtype: "HTML", options: `<div style="font-size:13px">${html}</div>` }],
      primary_action_label: __("Lancer maintenant"), primary_action: () => { cur_dialog && cur_dialog.hide(); this._lancer_verification(); } }).show();
  }

  // ------------------------------------------------------------------ data

  _filters() {
    const f = {};
    this.$root.find("[data-f]").each((_, el) => {
      const v = $(el).val();
      if (v) f[$(el).attr("data-f")] = v;
    });
    // « vue » pilote le sens de lecture, il n'est pas un filtre du serveur : le laisser passer
    // ferait échouer get_data sur un argument inconnu.
    delete f.vue;
    delete f.banque;
    return f;
  }

  _vue() {
    return this.$root.find('[data-f="vue"]').val() || "banque";
  }

  async load() {
    this._indicateur_verification();
    this.$root.find('[data-role="table"]').html('<div class="ib-loading">Chargement…</div>');
    // Les filtres du relevé (statut, catégorie, écart) n'ont pas d'équivalent côté pièces :
    // les désactiver vaut mieux que les laisser actifs sans effet.
    const cote_erpnext = this._vue() === "erpnext";
    this.$root
      .find('[data-f="statut"], [data-f="categorie"], [data-f="ecart"]')
      .prop("disabled", cote_erpnext);
    if (cote_erpnext) {
      return this._load_pieces();
    }
    const args = Object.assign({}, this._filters(), {
      banque: this._banque(),
      start: this.state.start,
      page_length: this.state.page_length,
      order_by: this.state.order_by,
      order_dir: this.state.order_dir,
    });
    try {
      const r = await frappe.call({ method: this._m("get_data"), args });
      this._data = r.message || { rows: [], kpi: {}, total: 0 };
      this._total = this._data.total || 0;
      // Seuil d'alerte sur l'écart de paiement, paramétré dans les Réglages : le serveur fait foi.
      this.seuil_ecart = flt(this._data.seuil_ecart || 5, 3);
      this._render();
    } catch (e) {
      // Un echec ici laissait « Chargement… » a l'ecran indefiniment : l'utilisateur voyait une
      // page qui « ne fait rien » sans savoir pourquoi. On affiche toujours la cause.
      console.error("identification-bancaire: get_data", e);
      this.$root.find('[data-role="table"]').html(
        `<div class="ib-empty">Le chargement a échoué.<br>
         <span style="font-size:12px">${frappe.utils.escape_html(
           (e && (e.message || e.responseText)) || "erreur inconnue"
         )}</span></div>`
      );
    }
  }

  /* Vue inverse : les pièces ERPNext qu'AUCUN mouvement bancaire ne rapproche.
     Le tableau principal part du relevé — une écriture sans mouvement en face n'y a, par
     construction, aucune ligne où s'afficher. C'est l'autre moitié du rapprochement.
     Le volume est faible (une douzaine de lignes) : pas de pagination serveur ici, et les
     filtres sens/recherche s'appliquent côté client. */
  async _load_pieces() {
    const f = this._filters();
    try {
      const r = await frappe.call({
        method: this._m("get_ecarts"),
        args: { date_from: f.date_from, date_to: f.date_to },
      });
      this._ecarts = r.message || {};
      this._render_solde();
      this._render_pieces();
    } catch (e) {
      console.error("identification-bancaire: get_ecarts", e);
      const msg = String((e && (e.message || e.responseText)) || "erreur inconnue");
      // Cause la plus fréquente et la moins devinable : le serveur tourne encore sur l'ancien
      // code, `bench serve` ne rechargeant jamais le Python.
      const indice = /has no attribute|417/.test(msg)
        ? "<br><b>Redémarrez bench</b> : le serveur tourne sur une version antérieure du code."
        : "";
      this.$root.find('[data-role="table"]').html(
        `<div class="ib-empty">Le chargement a échoué.<br>
         <span style="font-size:12px">${frappe.utils.escape_html(msg)}${indice}</span></div>`
      );
    }
  }

  _render_pieces() {
    const d = this._ecarts || {};
    const esc = frappe.utils.escape_html;
    const nb = (v) => format_number(flt(v || 0, 3), null, 3);
    const f = this._filters();

    let rows = d.erpnext_sans_banque || [];
    if (f.sens) rows = rows.filter((p) => p.sens === f.sens);
    if (f.search) {
      const q = String(f.search).toLowerCase();
      rows = rows.filter(
        (p) =>
          String(p.voucher_no || "").toLowerCase().includes(q) ||
          String(p.texte || "").toLowerCase().includes(q)
      );
    }

    // Tuiles : une par verdict, plus le rappel de l'autre côté — les deux sens doivent rester
    // visibles en même temps, sinon on croit avoir tout vu.
    const t = d.totaux || {};
    const bloc = t.erpnext_sans_banque || {};
    const verdicts = [
      ["probable", "Lien à établir", "averifier"],
      ["ecart_de_montant", "Écart de montant", "orphelin"],
      ["doublon_probable", "Doublon probable", "orphelin"],
      ["hors_registre", "Hors registre", ""],
      ["trop_recent", "Trop récent", ""],
      ["sans_trace", "Sans trace", "orphelin"],
    ];
    const tiles = verdicts
      .filter((v) => (bloc[v[0]] || {}).nb)
      .map(
        (v) => `<div class="ib-kpi ${v[2]}">
          <div class="lbl">${v[1]}</div>
          <div class="val">${nb((bloc[v[0]] || {}).montant)}</div>
          <div class="sub">${(bloc[v[0]] || {}).nb} pièce(s)</div>
        </div>`
      );
    tiles.push(`<div class="ib-kpi">
      <div class="lbl">Mouvements sans pièce</div>
      <div class="val">${nb((t.banque_sans_erpnext || {}).montant)}</div>
      <div class="sub">${(t.banque_sans_erpnext || {}).nb || 0} — voir la vue « Mouvements bancaires »</div>
    </div>`);
    this.$root.find('[data-role="kpis"]').html(tiles.join(""));
    this._render_projection();
    this.$root.find('[data-role="cover"]').html(
      `<div class="ib-cover-item" style="grid-column:1/-1">
        <div class="ib-cover-head"><b>Pièces ERPNext sur le compte bancaire</b>
          <span>${d.liees || 0} rapprochées sur ${d.pieces || 0}</span></div>
        <div class="ib-legend">Une remise de chèques est <i>un</i> crédit en banque mais
          <i>une pièce par chèque</i> dans ERPNext : c'est la référence citée, le n° de chèque ou
          le n° de bordereau qui les relie — jamais le montant.</div>
      </div>`
    );

    const lignes = rows
      .map(
        (p) => `<tr data-piece="${esc(p.voucher_no)}">
        <td style="white-space:nowrap">${frappe.datetime.str_to_user(p.posting_date)}</td>
        <td><span class="ib-badge ${esc(p.sens)}">${esc(p.sens)}</span></td>
        <td class="op">${esc((p.texte || "").slice(0, 90))}</td>
        <td class="num">${nb(p.montant)}</td>
        <td><span class="ib-badge Averifier">${esc(p.statut_ecart || "")}</span></td>
        <td><a href="/app/${esc(frappe.router.slug(p.voucher_type))}/${encodeURIComponent(
          p.voucher_no
        )}" target="_blank">${esc(p.voucher_no)}</a></td>
        <td class="raison">${esc(p.motif || "")}</td>
      </tr>`
      )
      .join("");

    this.$root.find('[data-role="table"]').html(
      rows.length
        ? `<table class="ib-tbl">
            <thead><tr><th>Date</th><th>Sens</th><th>Libellé de la pièce</th>
              <th class="num">Montant</th><th>Verdict</th><th>Pièce</th><th>Motif</th></tr></thead>
            <tbody>${lignes}</tbody></table>`
        : `<div class="ib-empty">Aucune pièce ERPNext sans mouvement bancaire sur la période.</div>`
    );
    this.$root
      .find('[data-role="count"]')
      .text(`${rows.length} pièce(s) — ${nb(bloc.montant)} DT`);
    this.$root.find('[data-role="page"]').text("");
    this.$root.find('[data-action="prev"], [data-action="next"]').prop("disabled", true);
  }

  /* Projection de l'écart : ce qu'il deviendrait une fois traité ce qui n'est rapproché d'aucun
     côté. Une pièce sans mouvement se résout de deux façons opposées — la banque finit par
     passer l'opération, ou la pièce était fausse et on l'annule — et les DEUX déplacent l'écart
     du même montant dans le même sens. La projection ne préjuge donc pas de l'issue.
     Les verdicts « Lien à établir », « Écart de montant » et « Hors registre » n'y figurent pas :
     leur contrepartie est déjà au relevé, donc déjà dans le solde bancaire. */
  _render_projection() {
    const p = (this._ecarts || {}).projection;
    const zone = this.$root.find('[data-role="cover"]');
    if (!p || p.ecart === null || p.ecart === undefined) {
      return;
    }
    const esc = frappe.utils.escape_html;
    const nb = (v) => format_number(flt(v || 0, 3), null, 3);
    const signe = (v) => (flt(v, 3) > 0 ? "+" : "") + nb(v);
    const LIB = {
      "Sans trace": "sans trace au relevé",
      "Trop recent": "trop récentes (relevé pas à jour)",
      "Doublon probable": "doublons (excédent seul)",
      "a comptabiliser": "mouvements bancaires à comptabiliser",
    };
    const ligne = (x) => `<tr>
          <td>${x.cote === "banque" ? "Côté banque" : "Côté ERPNext"} — ${esc(
      LIB[x.verdict] || x.verdict
    )}</td>
          <td style="text-align:right">${x.nb}</td>
          <td style="text-align:right;font-weight:600;color:${
            flt(x.effet, 3) > 0 ? "#1e7e34" : "#a93226"
          }">${signe(x.effet)}</td>
        </tr>`;
    // Classées par NATURE et non par côté : un doublon côté ERPNext a presque toujours son
    // pendant côté banque (la même opération, comptée deux fois d'un côté et pas du tout de
    // l'autre). Les séparer par côté masquait qu'ils s'annulent.
    const attente = (p.postes || []).filter((x) => x.nature === "delai").map(ligne).join("");
    const corrections = (p.postes || [])
      .filter((x) => x.nature === "correction")
      .map(ligne)
      .join("");

    zone.append(`
      <div class="ib-cover-item" style="grid-column:1/-1">
        <div class="ib-cover-head"><b>Projection de l'écart</b>
          <span>solde du ${frappe.datetime.str_to_user(p.date)}</span></div>
        <table class="ib-tbl" style="font-size:12px">
          <tbody>
            <tr><td>Écart constaté (banque ${nb(p.banque)} − ERPNext ${nb(p.erpnext)})</td>
                <td style="text-align:right"></td>
                <td class="num" style="font-weight:600">${signe(p.ecart)}</td></tr>
            ${attente}
            <tr><th>Écart projeté — la banque rattrape son retard</th><th></th>
                <th class="num">${signe(p.ecart_projete_delai)}</th></tr>
            ${corrections}
            <tr><th>Écart projeté — corrections passées aussi</th><th></th>
                <th class="num">${signe(p.ecart_projete)}</th></tr>
          </tbody>
        </table>
        <div class="ib-legend">Classement par <b>nature</b>, pas par côté : un doublon côté
          ERPNext a le plus souvent son pendant côté banque — la même opération comptée deux fois
          d'un côté et pas du tout de l'autre — et les deux s'annulent. Les verdicts « Lien à
          établir », « Écart de montant » et « Hors registre » sont exclus : leur contrepartie
          figure déjà au relevé, donc dans le solde bancaire.</div>
      </div>`);
  }

  // ------------------------------------------------------------------ render

  _render() {
    this._render_solde();
    this._render_kpis();
    this._render_cover();
    this._render_table();
    this._render_foot();
  }

  _bucket(sens) {
    return (this._data.kpi || {})[sens] || {};
  }

  _stat(sens, statut) {
    return this._bucket(sens)[statut] || { nb: 0, montant: 0 };
  }

  _money(v) {
    return format_number(v || 0, null, 3);
  }

  async _load_solde(capture = false) {
    try {
      const r = await frappe.call({
        method: this._m("get_solde"),
        args: { capture: capture ? 1 : 0 },
        freeze: capture,
        freeze_message: __("Capture du solde bancaire en cours…"),
      });
      this._solde = r.message || {};
      this._render_solde();
      if (capture && this._solde.erreur) {
        frappe.msgprint({
          title: __("Capture indisponible"),
          message: frappe.utils.escape_html(this._solde.erreur),
          indicator: "orange",
        });
      }
    } catch (e) {
      // Cas courant en developpement : le worker web tourne encore sur une version du module
      // anterieure a l'ajout de la methode (`bench serve` ne recharge pas le Python). Sans
      // message, le bandeau resterait vide sans qu'on sache pourquoi.
      console.error("identification-bancaire: get_solde", e);
      const msg = String((e && (e.message || e.responseText)) || "");
      this._solde_erreur = /has no attribute|Failed to get method/i.test(msg)
        ? "méthode absente du serveur : redémarrez bench (Ctrl+C puis bench start)"
        : msg.slice(0, 120) || "solde indisponible";
      this._render_solde();
    }
  }

  /* ── Le tableau de bord de la BIAT ────────────────────────────────────────────────────────────
     Toujours affiché sous celui de Zitouna dès que le registre porte la BIAT. Son solde de banque est
     lu en chiffres par le robot ; tant que le robot ne tourne pas, c'est le cumul du relevé depuis
     l'ouverture du compte — et la page le dit. */
  async _load_solde_biat(capture = false) {
    if (!(this._banques || []).includes("BIAT")) return;
    try {
      const r = await frappe.call({
        method: this._m("get_solde"),
        args: { banque: "BIAT", capture: capture ? 1 : 0 },
        freeze: capture,
        freeze_message: __("Lecture du solde BIAT sur le portail…"),
      });
      this._solde_biat = r.message || {};
      if (capture && this._solde_biat.erreur) {
        frappe.msgprint({
          title: __("Solde BIAT non lu"),
          message: frappe.utils.escape_html(this._solde_biat.erreur),
          indicator: "orange",
        });
      }
    } catch (e) {
      console.error("identification-bancaire: get_solde BIAT", e);
      this._solde_biat = { indisponible: true };
    }
    this._render_solde_biat();
  }

  _render_solde_biat() {
    const s = this._solde_biat || {};
    const $z = this.$root.find('[data-role="solde-biat"]');
    this.$root.find('[data-role="titre-solde"]').show();
    this._marquer_banque();
    $z.show();
    if (s.indisponible || s.solde_banque === undefined) {
      $z.html(`<div><div class="lbl">Solde banque</div><div class="val">—</div>
        <div class="sub">tableau de bord BIAT indisponible</div></div>`);
      return;
    }
    const esc = frappe.utils.escape_html;
    const nb = (v) => (v === null || v === undefined ? "—" : format_number(v, null, 3));
    const signe = (v) => (flt(v, 3) > 0 ? "+" : "") + nb(v);
    const jour = (d) => (d ? frappe.datetime.str_to_user(String(d).substring(0, 10)) : "—");
    const nul = Math.abs(flt(s.ecart, 3)) < 0.005;
    const pnul = Math.abs(flt(s.ecart_projete, 3)) < 0.005;
    const att = s.en_attente || {};
    const pe = s.petits_ecarts || {};
    const lu = s.source === "portail" && s.lu;
    const banque = lu
      ? `<div class="sub">lu sur le portail le ${jour(s.lu.lu_le || s.lu.date)} · solde comptable</div>
         <div class="sub">dernière opération au relevé : ${jour(s.derniere_operation)}</div>`
      : `<div class="sub">calculé d’après le relevé : ${s.mouvements} mouvement${s.mouvements > 1 ? "s" : ""}
           depuis le ${jour(s.premiere_operation)}</div>
         <div class="sub">dernière opération : ${jour(s.derniere_operation)} · pas encore lu sur le portail</div>`;
    // Le relevé automatique en panne (connexion refusée, code SMS redemandé…) se dit ICI, là où l'on regarde
    // le solde — en plus de la notification et du journal des vérifications.
    const rl = s.releve || {};
    const reussi = rl.dernier_succes ? ` — dernier relevé réussi : ${frappe.datetime.str_to_user(rl.dernier_succes)}` : "";
    // Code SMS redemandé par le portail : le robot ne se connecte plus tout seul (un SMS partirait à chaque
    // passage). On le dit en une phrase, avec le geste à faire — pas le message technique du service.
    const pourquoi = rl.verrouille
      ? "la BIAT a verrouillé le compte MyBIAT. Appelez la banque (31 31 20 72 ou votre agence) pour le débloquer, puis bouton « Refaire la validation SMS du robot »"
      : rl.motif === "refus"
      ? "la BIAT a refusé la connexion. Vérifiez l’accès MyBIAT avant de relancer le robot"
      : "la BIAT demande un code SMS. Bouton « Refaire la validation SMS du robot », téléphone en main";
    const panne = rl.suspendu
      ? `<div class="sub" style="color:var(--text-on-red,#c0392b)">⚠ relevé automatique suspendu depuis le ${frappe.datetime.str_to_user(rl.quand)} :
           ${pourquoi}${reussi}</div>`
      : rl.quand && rl.ok === false
      ? `<div class="sub" style="color:var(--text-on-red,#c0392b)">⚠ relevé automatique en échec le ${frappe.datetime.str_to_user(rl.quand)} :
           ${esc(rl.erreur || "")}${reussi}</div>`
      : (rl.quand && s.robot ? `<div class="sub">dernier relevé automatique : ${frappe.datetime.str_to_user(rl.quand)}</div>` : "");
    // Cartes (terminal de paiement) : ce que la banque a annoncé par courriel, en une phrase. Le détail est
    // derrière le bouton « Cartes (TPE) ».
    const ct = s.cartes;
    const cartes = ct
      ? `<div class="sub" style="${ct.a_signaler || (ct.sans_releve || {}).en_retard ? "color:var(--text-on-orange,#b9770e)" : ""}">💳 cartes : ${esc(ct.phrase || "")}</div>`
      : "";
    const hors = Math.abs(flt(s.hors_registre, 3)) >= 0.005
      ? `<div class="sub" style="color:var(--text-on-orange,#b9770e)">⚠ ${signe(s.hors_registre)} d’opérations
           pas encore au relevé importé</div>` : "";
    $z.html(`
      <div>
        <div class="lbl">Solde banque (${lu ? "réel" : "calculé"})</div>
        <div class="val">${nb(s.solde_banque)}</div>
        ${banque}
        ${panne}
        ${cartes}
      </div>
      <div>
        <div class="lbl">Solde ERPNext</div>
        <div class="val">${nb(s.erpnext)}</div>
        <div class="sub">${esc("compte " + (s.compte || "BIAT"))}</div>
      </div>
      <div class="delta ${nul ? "ok" : ""}">
        <div class="lbl">Écart</div>
        <div class="val">${nb(s.ecart)}</div>
        <div class="sub">${nul ? "les deux soldes concordent" : "reste à comptabiliser"}</div>
        ${hors}
      </div>
      <div class="delta ${pnul ? "ok" : ""}">
        <div class="lbl">Écart projeté</div>
        <div class="val" style="${Math.abs(flt(s.ecart_projete, 3)) < Math.abs(flt(s.ecart, 3)) ? "color:var(--text-on-green,#28a745)" : ""}">${nb(s.ecart_projete)}</div>
        <div class="sub">${att.nb || 0} mouvement(s) en attente de comptabilisation (${signe(att.net || 0)})</div>
        ${pe.nb ? `<div class="sub">petits écarts d’encaissement à porter dans les frais : ${signe(pe.total)}</div>` : ""}
        ${(s.absorbes || {}).nb ? `<div class="sub">petits écarts déjà portés par l’écriture des frais : ${signe(s.absorbes.total)}</div>` : ""}
      </div>
      <div class="ib-solde-actions">
        <button class="principal" data-action="decomposer-biat">D'où vient l'écart ?</button>
        ${s.robot ? `<button data-action="capturer-biat">Lire le solde</button>` : ""}
        <button data-action="voir-biat">Voir les mouvements BIAT</button>
        ${ct ? `<button data-action="cartes-biat">Cartes (TPE)</button>` : ""}
        ${frappe.user.has_role("System Manager") && (!s.robot || rl.ok === false)
          ? `<button data-action="activer-biat">${s.robot ? "Refaire la validation SMS du robot" : "Activer le relevé automatique"}</button>` : ""}
        ${s.robot ? "" : `<span class="note">relevé automatique pas encore activé : solde calculé d’après les mouvements importés</span>`}
      </div>
    `);
    this._render_total();
  }

  /* Remise de chèques BIAT SANS BORDEREAU : la personne désigne les chèques du portefeuille qui la
     composent ; ceux que le montant désigne à lui seul sont déjà cochés. L'encaissement est créé avec la
     banque de dépôt BIAT et soumis — même contrôle que le flux automatique (1 DT d'écart par chèque). */
  async _remise_biat(cle) {
    const r = await frappe.call({ method: this._m("biat_cheques_pour_remise"), args: { cle }, freeze: true });
    const m = r.message || {};
    const esc = frappe.utils.escape_html;
    const nb = (v) => format_number(v || 0, null, 3);
    const coches = new Set(m.proposes || []);
    const d = new frappe.ui.Dialog({
      title: __("Remise de chèques BIAT n° {0} — encaisser sans bordereau", [m.numero]),
      size: "large",
      fields: [{ fieldtype: "HTML", fieldname: "corps" }],
      primary_action_label: __("Encaisser ces chèques"),
      primary_action: () => {
        if (!coches.size) { frappe.msgprint(__("Cochez au moins un chèque.")); return; }
        frappe.call({ method: this._m("biat_encaisser_remise"), args: { cle, paiements: JSON.stringify([...coches]) },
                      freeze: true, freeze_message: __("Encaissement…") }).then((x) => {
          const e = x.message || {};
          d.hide();
          frappe.show_alert({ indicator: "green", message: __("Remise encaissée : {0}", [e.encaissement]) + (Math.abs(flt(e.ecart, 3)) > 0.0005 ? " · " + __("écart {0}", [nb(e.ecart)]) : "") });
          this.load();
          this._load_solde_biat();
        });
      },
    });
    const total = () => (m.cheques || []).filter((c) => coches.has(c.name)).reduce((t, c) => t + flt(c.montant, 3), 0);
    const pied = () => {
      const t = flt(total(), 3), ecart = flt(flt(m.credit, 3) - t, 3), limite = flt(m.tolerance, 3) * Math.max(coches.size, 1);
      const bon = coches.size && Math.abs(ecart) <= limite + 0.0005;
      d.$body.find("[data-pied]").html(`${__("Sélection")} : <b>${coches.size}</b> ${__("chèque(s)")} · <b>${nb(t)}</b>
        · ${__("crédit de la banque")} <b>${nb(m.credit)}</b> · ${__("écart")} <b style="color:${bon ? "#1a7f37" : "#c0392b"}">${nb(ecart)}</b>
        ${bon ? "" : `<span class="text-muted">(${__("toléré : {0} par chèque", [nb(m.tolerance)])})</span>`}`);
      d.get_primary_btn().prop("disabled", !bon);
    };
    const lignes = (m.cheques || []).map((c) => `<tr>
        <td style="width:30px"><input type="checkbox" data-pe="${esc(c.name)}" ${coches.has(c.name) ? "checked" : ""}></td>
        <td style="white-space:nowrap">${esc(c.reference || c.numero || "")}</td><td>${esc(c.client || "")}</td>
        <td style="text-align:right;white-space:nowrap">${nb(c.montant)}</td>
        <td style="white-space:nowrap">${c.date ? frappe.datetime.str_to_user(c.date) : ""}</td>
        <td><a href="/app/payment-entry/${encodeURIComponent(c.name)}" target="_blank">${esc(c.name)}</a></td></tr>`).join("");
    d.fields_dict.corps.$wrapper.html(`<div style="font-size:13px">
      <p>${__("La banque a crédité <b>{0}</b> le {1} pour cette remise. Cochez les chèques du portefeuille qui la composent.", [nb(m.credit), frappe.datetime.str_to_user(m.date)])}
        ${(m.proposes || []).length ? `<br><span style="color:#1a7f37">${__("Le montant désigne déjà {0} chèque(s) : ils sont cochés.", [m.proposes.length])}</span>`
          : `<br><span class="text-muted">${__("Aucun chèque (ni combinaison unique) ne tombe sur ce montant : à vous de choisir.")}</span>`}
        ${m.bordereau ? `<br><span class="text-muted">${__("Un bordereau est collecté pour cette remise ({0}) : il a quelque chose à signaler, voyez sa fiche.", [esc(m.bordereau)])}</span>` : ""}</p>
      <div style="max-height:46vh;overflow:auto;border:1px solid var(--border-color);border-radius:6px">
        <table class="table table-bordered" style="font-size:12px;margin:0"><thead><tr><th></th><th>${__("Chèque")}</th><th>${__("Client")}</th>
          <th style="text-align:right">${__("Montant")}</th><th>${__("Date")}</th><th>${__("Paiement")}</th></tr></thead>
          <tbody>${lignes || `<tr><td colspan="6" class="text-muted">${__("Aucun chèque en portefeuille.")}</td></tr>`}</tbody></table></div>
      <div data-pied style="margin-top:10px"></div></div>`);
    d.fields_dict.corps.$wrapper.on("change", "input[data-pe]", (e) => {
      const pe = $(e.currentTarget).attr("data-pe");
      if (e.currentTarget.checked) coches.add(pe); else coches.delete(pe);
      pied();
    });
    d.show();
    pied();
  }

  /* ── La somme des banques ──────────────────────────────────────────────────────────────────────
     Avec deux banques, la page s'ouvre sur UN bandeau : solde, solde ERPNext, écart et écart projeté de
     toutes les banques réunies, et sous chaque chiffre ce que chaque banque y apporte. On l'ouvre pour
     retrouver le bandeau détaillé de chaque banque (le choix est retenu sur ce poste). */
  _banques_ouvertes() {
    try { return localStorage.getItem("ib_banques_ouvertes") === "1"; } catch (e) { return false; }
  }

  _render_total() {
    const $total = this.$root.find('[data-role="solde-total"]');
    const $detail = this.$root.find('[data-role="soldes-detail"]');
    const z = this._solde || {}, b = this._solde_biat || {};
    const deux = (this._banques || []).includes("BIAT") && b.solde_banque !== undefined;
    if (!deux) {                       // une seule banque : son bandeau, sans étage au-dessus
      $total.hide();
      $detail.removeClass("ferme ouvert");
      return;
    }
    const ouvert = this._banques_ouvertes();
    $detail.toggleClass("ouvert", ouvert).toggleClass("ferme", !ouvert);
    const nb = (v) => (v === null || v === undefined ? "—" : format_number(v, null, 3));
    const pr = z.projection || {};
    const lignes = {
      banque: [z.banque, b.solde_banque],
      erpnext: [z.erpnext_a_la_date !== undefined ? z.erpnext_a_la_date : z.erpnext, b.erpnext],
      ecart: [z.ecart, b.ecart],
      projete: [pr.ecart_projete_delai !== null && pr.ecart_projete_delai !== undefined ? pr.ecart_projete_delai : z.ecart, b.ecart_projete],
    };
    // Une somme n'a de sens que si chaque banque a son chiffre : sans capture Zitouna, on ne l'invente pas.
    const somme = (cle) => (lignes[cle].some((v) => v === null || v === undefined) ? null
      : flt(lignes[cle].reduce((t, v) => t + flt(v, 3), 0), 3));
    const part = (cle) => `<div class="par-banque">Zitouna ${nb(lignes[cle][0])} · BIAT ${nb(lignes[cle][1])}</div>`;
    const couleur = (v) => (v === null ? "" : Math.abs(v) < 0.005 ? "ok" : "");
    const e = somme("ecart"), p = somme("projete");
    $total.show().html(`
      <div>
        <div class="lbl">Solde banques (toutes)</div>
        <div class="val">${nb(somme("banque"))}</div>${part("banque")}
      </div>
      <div>
        <div class="lbl">Solde ERPNext (toutes)</div>
        <div class="val">${nb(somme("erpnext"))}</div>${part("erpnext")}
      </div>
      <div class="delta ${couleur(e)}">
        <div class="lbl">Écart</div>
        <div class="val">${nb(e)}</div>${part("ecart")}
      </div>
      <div class="delta ${couleur(p)}">
        <div class="lbl">Écart projeté</div>
        <div class="val" style="${p !== null && e !== null && Math.abs(p) < Math.abs(e) ? "color:var(--text-on-green,#28a745)" : ""}">${nb(p)}</div>${part("projete")}
      </div>
      <div class="ib-solde-actions">
        <button data-action="deplier-banques">${ouvert ? "▾ Masquer le détail par banque" : "▸ Détail par banque"}</button>
      </div>
    `);
  }

  /* Activer le robot BIAT : le portail ne laisse entrer un navigateur inconnu qu'après un code SMS. Le robot
     se connecte, on saisit ici le code reçu (une centaine de secondes), et le relevé automatique s'active.
     Chaque SMS vient d'un geste de la personne : rien n'est relancé tout seul. */
  _activer_biat() {
    const RB = "bank_retenue_sync.api.biat_robot";
    const esc = frappe.utils.escape_html;
    let job = null, veille = null, fini = false;
    const d = new frappe.ui.Dialog({
      title: __("Activer le relevé automatique BIAT"),
      fields: [
        { fieldtype: "HTML", fieldname: "texte" },
        { fieldtype: "Data", fieldname: "code", label: __("Code reçu par SMS"), hidden: 1 },
      ],
      primary_action_label: __("Démarrer"),
      primary_action: () => (job ? envoyer() : demarrer()),
    });
    const dire = (html, couleur) => d.fields_dict.texte.$wrapper.html(
      `<div style="font-size:13px;${couleur ? `color:${couleur}` : ""}">${html}</div>`);
    dire(`${__("Le robot va se connecter au portail MyBIAT avec les identifiants enregistrés dans le service bancaire.")}<br>
      ${__("Si le portail ne reconnaît pas encore son navigateur, <b>vous recevrez un SMS</b> : gardez votre téléphone à portée, vous aurez environ une minute et demie pour saisir le code ici.")}<br>
      <span class="text-muted">${__("La banque compte les codes envoyés et non saisis : au bout de trois, elle verrouille le compte. Ne démarrez que téléphone en main.")}</span>`);
    const terminer = (html, couleur) => {
      fini = true; clearTimeout(veille);
      dire(html, couleur);
      d.set_df_property("code", "hidden", 1);
      d.set_primary_action(__("Fermer"), () => d.hide());
      this._load_solde_biat();
    };
    const suivre = () => {
      if (fini || !job) return;
      frappe.call({ method: RB + ".etat", args: { job } }).then((r) => {
        const e = r.message || {};
        if (e.statut === "reussi") {
          terminer(`✔ <b>${__("Robot BIAT activé.")}</b> ${e.code_saisi ? __("Le code a été accepté.") : __("Son navigateur était déjà reconnu, aucun code n’était nécessaire.")}
            <br>${__("Un premier relevé est lancé en arrière-plan ; les mouvements arriveront dans quelques minutes.")}`, "#1a7f37");
        } else if (e.statut === "echec" && e.verrouille) {
          terminer(`✖ <b>${__("Le compte MyBIAT est verrouillé par la banque.")}</b><br>
            ${__("Appelez la BIAT (31 31 20 72) ou votre agence pour le faire débloquer.")}
            <b>${__("Ne recommencez pas avant le déblocage")}</b> ${__(": chaque essai de plus retarde le retour à la normale.")}<br>
            <span class="text-muted">${__("Le relevé automatique est suspendu : le robot n’essaiera plus tout seul. Une fois le compte débloqué, revenez ici refaire la validation.")}</span>`, "#c0392b");
        } else if (e.statut === "echec" && e.refus) {
          terminer(`✖ <b>${__("La BIAT a refusé la connexion")}</b> : ${esc(e.erreur || "")}<br>
            <span class="text-muted">${__("Ne recommencez pas tout de suite : vérifiez d’abord l’accès MyBIAT (un mot de passe refusé plusieurs fois verrouille le compte). Le relevé automatique est suspendu.")}</span>`, "#c0392b");
        } else if (e.statut === "echec") {
          terminer(`✖ <b>${__("Activation impossible")}</b> : ${esc(e.erreur || "")}<br>
            <span class="text-muted">${__("Rien n’a été modifié. Vous pouvez recommencer, téléphone en main : un nouveau SMS sera envoyé si le portail en demande un.")}</span>`, "#c0392b");
        } else {
          d.fields_dict.texte.$wrapper.find("[data-etape]").text(e.etape || "");
          veille = setTimeout(suivre, 3000);
        }
      }).catch(() => { veille = setTimeout(suivre, 5000); });
    };
    const demarrer = () => {
      frappe.call({ method: RB + ".demarrer", freeze: true, freeze_message: __("Démarrage du robot…") }).then((r) => {
        job = (r.message || {}).job;
        if (!job) return;
        dire(`⏳ ${__("Le robot se connecte au portail…")} <span class="text-muted" data-etape></span><br>
          ${__("Si vous recevez un SMS de la BIAT, saisissez son code ci-dessous puis « Envoyer le code ». Sans SMS, attendez simplement : le robot dira s’il est déjà reconnu.")}`);
        d.set_df_property("code", "hidden", 0);
        d.set_primary_action(__("Envoyer le code"), () => envoyer());
        veille = setTimeout(suivre, 3000);
      });
    };
    const envoyer = () => {
      const code = String(d.get_value("code") || "").replace(/\D/g, "");
      if (code.length < 4) { frappe.msgprint(__("Saisissez le code reçu par SMS.")); return; }
      frappe.call({ method: RB + ".deposer_code", args: { code }, freeze: true }).then(() => {
        d.set_value("code", "");
        frappe.show_alert({ indicator: "blue", message: __("Code transmis au robot : vérification en cours…") });
      });
    };
    d.onhide = () => { fini = true; clearTimeout(veille); };
    d.show();
  }

  _decomposer_biat() {
    const s = this._solde_biat || {};
    if (s.solde_banque === undefined) return;
    const esc = frappe.utils.escape_html;
    const nb = (v) => format_number(v || 0, null, 3);
    const signe = (v) => (flt(v, 3) > 0 ? "+" : "") + nb(v);
    const ligne = (libelle, montant, detail) => `<tr><td>${libelle}${detail ? `<div class="text-muted small">${detail}</div>` : ""}</td>
      <td style="text-align:right;white-space:nowrap">${signe(montant)}</td></tr>`;
    const att = s.en_attente || { lignes: [] };
    const pe = s.petits_ecarts || { lignes: [] };
    const detail_att = (att.lignes || []).map((l) => `<tr>
        <td style="white-space:nowrap">${frappe.datetime.str_to_user(l.date)}</td>
        <td>${esc(l.operation || "")}<div class="text-muted small">${esc(l.raison || "")}</div></td>
        <td style="text-align:right;white-space:nowrap">${signe(l.effet)}</td></tr>`).join("");
    const detail_pe = (pe.lignes || []).map((l) => `<tr>
        <td style="white-space:nowrap">${frappe.datetime.str_to_user(l.date)}</td><td>${esc(l.operation || "")}</td>
        <td style="text-align:right;white-space:nowrap">${signe(l.effet)}</td></tr>`).join("");
    const d = new frappe.ui.Dialog({ title: __("BIAT — d'où vient l'écart ?"), size: "large" });
    d.$body.html(`<div style="padding:12px 16px;font-size:13px">
      <p>Solde de la banque <b>${nb(s.solde_banque)}</b> − solde ERPNext <b>${nb(s.erpnext)}</b> = écart <b>${signe(s.ecart)}</b>.</p>
      <table class="table table-bordered" style="font-size:13px"><tbody>
        ${ligne(__("Au relevé, pas encore comptabilisé"), att.net || 0, __("{0} mouvement(s) : détail ci-dessous", [att.nb || 0]))}
        ${ligne(__("Petits écarts des encaissements, pas encore dans l'écriture des frais"), pe.total || 0, __("la banque a crédité un peu plus ou un peu moins que les paiements ; ils rejoignent l'écriture mensuelle au prochain passage"))}
        ${(s.absorbes || {}).nb ? `<tr><td class="text-muted">${__("Pour mémoire : {0} petit(s) écart(s) déjà portés par l'écriture mensuelle des frais ({1}) — ils ne pèsent plus sur l'écart", [s.absorbes.nb, signe(s.absorbes.total)])}</td><td></td></tr>` : ""}
        ${(s.ignores || {}).nb ? ligne(__("Mouvements écartés à la main"), s.ignores.net, __("{0} mouvement(s) ignoré(s)", [s.ignores.nb])) : ""}
        ${Math.abs(flt(s.hors_registre, 3)) >= 0.005 ? ligne(__("Opérations pas encore au relevé importé"), s.hors_registre, __("le portail en sait plus que le relevé : attendre le prochain passage")) : ""}
        ${ligne(`<b>${__("Reste inexpliqué")}</b>`, s.inexplique || 0, Math.abs(flt(s.inexplique, 3)) < 0.005 ? __("tout l'écart est expliqué") : __("à chercher : une écriture passée sur le compte BIAT sans mouvement au relevé, ou l'inverse"))}
      </tbody></table>
      ${detail_att ? `<h6>${__("Au relevé, pas encore comptabilisé")}</h6>
        <table class="table table-bordered" style="font-size:12px"><tbody>${detail_att}</tbody></table>` : ""}
      ${detail_pe ? `<h6>${__("Petits écarts des encaissements")}</h6>
        <table class="table table-bordered" style="font-size:12px"><tbody>${detail_pe}</tbody></table>` : ""}
    </div>`);
    d.show();
  }

  /* BIAT par relevé, Zitouna par somme, paiements non attribués en commun. */
  async _cartes_biat(relire = false, cibler = null, limite = 40, filtre = "") {
    const esc = frappe.utils.escape_html;
    const nb = (v) => format_number(v || 0, null, 3);
    const jour = (d) => (d ? frappe.datetime.str_to_user(String(d).substring(0, 10)) : "—");
    let m;
    try {
      const r = await frappe.call({
        method: this._m(relire ? "biat_cartes_relire" : "biat_cartes"),
        args: relire ? {} : { limite },
        freeze: true,
        freeze_message: relire ? __("Lecture des courriels de la banque…") : __("Chargement…"),
      });
      m = r.message || {};
    } catch (e) {
      return;
    }
    if (this._dlg_cartes) this._dlg_cartes.hide();
    const d = (this._dlg_cartes = new frappe.ui.Dialog({ title: __("Cartes (TPE)"), size: "large" }));
    const pastille = (texte, couleur) => `<span style="display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;
      background:${couleur}22;color:${couleur};white-space:nowrap">${texte}</span>`;
    const VERT = "#1e8449", ORANGE = "#b9770e", ROUGE = "#c0392b", GRIS = "#6c757d";
    const pct = (v) => format_number(v || 0, null, 2) + " %";
    // Écart de montant (20/11/2026) : la banque n'a pas encaissé le montant du paiement saisi. Il s'ACCEPTE ici —
    // la différence part en perte (banque < ERPNext) ou en produit (banque > ERPNext) dans l'écriture de la
    // remise — au lieu d'obliger à corriger le paiement. Un « Introuvable » ne s'accepte pas : rien en face.
    const comptes = m.comptes_ecart || null;
    const bloc_ecart = (t, r) => {
      const ecart = flt(t.ecart, 3);
      if (!comptes || !ecart || t.etat !== "Montant différent") return "";
      const sens = ecart < 0 ? __("la banque a encaissé {0} de MOINS que le paiement", ["<b>" + nb(-ecart) + "</b>"])
                             : __("la banque a encaissé {0} de PLUS que le paiement", ["<b>" + nb(ecart) + "</b>"]);
      if (t.ecart_accepte) {
        return `<div class="small" style="margin-top:3px;color:${VERT}">✔ ${__("Écart accepté")} — ${sens}
          <span class="text-muted">(${esc(t.ecart_par || "")}${t.ecart_le ? ", " + jour(t.ecart_le) : ""} : ${esc(t.ecart_motif || "")})</span>
          ${r.ecriture ? "" : `<a href="#" data-annuler-ecart="${esc(t.name)}" data-remise="${esc(r.name)}" style="margin-left:6px">${__("annuler")}</a>`}</div>`;
      }
      if (r.ecriture) return "";                       // déjà comptabilisée autrement : plus rien à accepter
      return `<div class="small" style="margin-top:3px;color:${ROUGE}">${sens}
        <button class="btn btn-xs btn-default" style="margin-left:6px" data-accepter-ecart="${esc(t.name)}" data-remise="${esc(r.name)}">${__("Accepter l’écart")}</button></div>`;
    };
    const transaction = (t, r) => {
      const ok = t.etat === "Trouvé" || t.etat === "Trouvé par le montant" || !!t.ecart_accepte;
      const quoi = t.paiement
        ? `<a href="/app/payment-entry/${encodeURIComponent(t.paiement)}" target="_blank">${esc(t.client || t.paiement)}</a>`
        : `<b style="color:${ROUGE}">${__("Paiement non attribué")}</b>`;
      const caisse = t.statut_caisse === 1 ? __("Encaissé en caisse") : t.statut_caisse === 0 ? __("Brouillon") : __("Paiement absent ou annulé");
      if (r.banque === "Zitouna") {
        return `<div style="padding:8px 0;border-top:1px solid var(--border-color)">
          <div><b>${nb(t.montant)} DT</b> · ${quoi}</div>
          <div class="small">${caisse} · ${jour(t.date_caisse)} · ${esc(t.paiement || "")}</div>
          <div class="small text-muted">Référence caisse ${esc(t.reference_caisse || "—")}</div>
        </div>`;
      }
      return `<div style="padding:6px 0;border-top:1px solid var(--border-color)">
        <div><b>${nb(t.montant)} DT</b> · ${jour(t.date_achat)}
          ${t.autorisation ? " · " + __("autorisation") + " " + esc(t.autorisation) : ""}
          <div class="text-muted small">Commission ${nb(t.commission)} (${pct(t.taux)})</div></div>
        ${t.paiement ? `<div class="small">${caisse} · ${jour(t.date_caisse)} · ${esc(t.paiement)} · ${esc(t.reference_caisse || "")}</div>` : ""}
        <div class="small">${ok ? "✔" : "⚠"} ${quoi}${t.etat && t.etat !== "Trouvé" ? ` — ${esc(t.etat)}` : ""}
          ${t.remarque ? `<span class="text-muted"> (${esc(t.remarque)})</span>` : ""}</div>
        ${bloc_ecart(t, r)}
      </div>`;
    };
    // Les frais : ce que la banque a RÉELLEMENT prélevé au relevé, et le taux que cela fait par rapport au
    // montant des transactions de la remise — à côté de ce que son avis annonçait.
    const frais = (r) => {
      if (r.banque === "Zitouna") {
        return r.commission ? `<div class="small">Commission prélevée à part <b>${nb(r.commission)} DT · ${pct(r.taux_frais)}</b>
          ${r.nombre > 1 ? "· total de la remise, détail par paiement indisponible" : ""}</div>`
          : '<div class="small text-muted">Commission non identifiée</div>';
      }
      const annonce = flt(r.commission, 3) + flt(r.tva, 3);
      if (!annonce && !flt(r.frais_preleves, 3)) return "";
      const preleve = flt(r.frais_preleves, 3)
        ? `<b>${nb(r.frais_preleves)}</b> ${__("prélevés par la banque")} = <b>${pct(r.taux_frais)}</b> ${__("des transactions")}`
        : `<span style="color:${ORANGE}">${__("pas encore prélevés au relevé")}</span>`;
      const reste = flt(annonce - flt(r.frais_preleves, 3), 3);
      return `<div class="small" style="margin:4px 0">${__("Frais")} : ${preleve}
        <span class="text-muted">— ${__("annoncés par l’avis")} : ${nb(annonce)} (${pct(r.taux_annonce)}${flt(r.tva, 3) ? ", " + __("dont TVA") + " " + nb(r.tva) : ""})${
          flt(r.frais_preleves, 3) && reste > 0.0005 ? ` ; ${__("reste")} ${nb(reste)} ${__("pas encore prélevé")}` : ""}</span></div>`;
    };
    const compta = (r) => r.ecriture
      ? `<div class="small" style="margin:4px 0">${r.soumise ? "✔ " + __("Comptabilisée") : "⚠ " + esc(r.comptabilisation || "")} · <a href="/app/journal-entry/${encodeURIComponent(r.ecriture)}" target="_blank">${esc(r.ecriture)}</a></div>`
      : r.comptabilisation
      ? `<div class="small" style="margin:4px 0;color:${ROUGE}">⚠ ${__("Pas comptabilisée")} : ${esc(r.comptabilisation)}</div>`
      : "";
    const remise = (r) => {
      const creditee = r.etat === "Créditée";
      const verdict = r.controle === "À signaler" ? pastille(__("À vérifier"), ROUGE)
        : r.controle !== "Tout est bon" ? pastille(__("En attente du relevé"), GRIS)
        : !creditee ? pastille(__("En attente du crédit"), ORANGE)
        : !r.soumise ? pastille(__("Créditée · écriture à vérifier"), ORANGE)
        : pastille(__("Créditée le {0}", [jour(r.date_credit)]), VERT);
      const pieces = [
        r.releve ? `<a href="${esc(r.releve)}" target="_blank">${__("Voir le relevé")}</a>` : "",
        r.avis ? `<a href="${esc(r.avis)}" target="_blank">${__("Voir l’avis de crédit")}</a>` : "",
        `<a href="/app/brs-remise-tpe/${encodeURIComponent(r.name)}" target="_blank">${__("Ouvrir la fiche")}</a>`,
      ].filter(Boolean).join(" · ");
      const montants = r.banque === "Zitouna"
        ? `<span class="small">${(r.transactions || []).some((t) => (t.remarque || "").startsWith("Choix manuel"))
            ? "Choix manuel" : "Somme unique"} · sans relevé monétique</span>`
        : flt(r.net, 3)
        ? `${__("Brut")} ${nb(r.brut)} − ${__("commission")} ${nb(r.commission)} − ${__("TVA")} ${nb(r.tva)} = <b>${__("net")} ${nb(r.net)}</b>`
        : `${__("Brut")} ${nb(r.brut)} <span class="text-muted">(${__("avis de crédit pas encore reçu : net inconnu")})</span>`;
      return `<details data-banque-tpe="${esc(r.banque)}" data-remise-carte="${esc(r.name)}" data-mouvement-tpe="${esc(r.mouvement || "")}"
        style="border:1px solid var(--border-color);border-radius:8px;padding:10px 12px;margin-bottom:10px">
        <summary style="cursor:pointer">
          <b>${esc(r.banque)} · ${nb(r.brut)} DT</b> · ${r.nombre || 0} paiement${r.nombre > 1 ? "s" : ""}
          <div>${verdict} ${r.banque === "Zitouna" && r.a_signaler && r.ecriture
            ? pastille(__("Réclamation BIAT"), ORANGE) : ""}</div>
          <div class="small text-muted">Remise ${esc(r.remise || "")}${r.banque === "BIAT" ? " · " + jour(r.date_traitement) : ""}</div>
        </summary>
        ${creditee && (r.banque === "BIAT" || !r.soumise) ? `<div>Créditée le ${jour(r.date_credit)} · ${nb(r.montant_credite)} DT</div>` : ""}
        <div style="margin:6px 0">${montants}</div>
        ${frais(r)}
        ${compta(r)}
        ${choisir && r.banque === "Zitouna" && r.ecriture && r.statut_ecriture != null
          ? `<button type="button" class="btn btn-default btn-sm" data-defaire-tpe="${esc(r.name)}">
              ${r.statut_ecriture === 2 ? "Rechoisir les paiements" : "Défaire le rapprochement"}</button>` : ""}
        ${r.a_signaler ? `<div class="small" style="color:${ROUGE};white-space:pre-line">${esc(r.a_signaler)}</div>` : ""}
        ${choisir && r.reprise_biat ? `<button type="button" class="btn btn-default btn-sm" data-reprendre-biat="${esc(r.name)}">
          Reprendre le contrôle BIAT</button>` : ""}
        ${choisir ? (r.reclamations || []).map((demande, i) => `<div class="small">
          ${esc(demande.biat)} · autorisation ${esc(demande.autorisation)} · ${esc(demande.paiement)}
          <button type="button" class="btn btn-default btn-sm" data-ecarter-biat="${esc(r.name)}" data-index="${i}">
            Écarter la réclamation</button></div>`).join("") : ""}
        ${(r.transactions || []).map((t) => transaction(t, r)).join("")}
        <div class="small" style="margin-top:6px">${pieces}</div>
      </details>`;
    };
    const sans = ["inconnue", "BIAT"].map((banque) => {
      const paiements = (m.sans_releve || []).filter((p) => (p.banque || "inconnue") === banque);
      if (!paiements.length) return "";
      return `<details data-banque-tpe="${banque}" style="padding:10px 0;margin-bottom:10px">
        <summary style="cursor:pointer"><b>${paiements.length} paiement(s) en attente de remise</b> · ${banque === "BIAT" ? "BIAT" : "banque inconnue"}</summary>
        ${paiements.map((p) => `<div style="padding:6px 0;border-top:1px solid var(--border-color)">
        <b>${nb(p.montant)}</b> · ${jour(p.date)} · <a href="/app/payment-entry/${encodeURIComponent(p.name)}" target="_blank">${esc(p.client || p.name)}</a>
        <div class="text-muted small">Encaissé en caisse · ${esc(p.name)} · ${esc(p.reference || "—")}</div>
        ${p.jours > 7 ? `<div class="small" style="color:${ROUGE}">⚠ ${__("saisi il y a {0} jours et toujours absent des relevés de la banque : à vérifier", [p.jours])}</div>` : ""}
      </div>`).join("")}</details>`;
    }).join("");
    const alertesCollecte = (m.collecte && m.collecte.alertes_cartes) || [];
    const lu = m.collecte
      ? `<div class="small" style="margin-bottom:8px;color:${m.collecte.erreur ? ROUGE : alertesCollecte.length ? ORANGE : VERT}">${m.collecte.erreur
          ? "✖ " + __("Courriels non lus : {0}", [esc(m.collecte.erreur)])
          : __("{0} courriel(s) lus, {1} remise(s) nouvelle(s)", [m.collecte.messages || 0, (m.collecte.nouvelles || []).length])}
          ${alertesCollecte.map((texte) => `<div>⚠ ${esc(texte)}</div>`).join("")}</div>`
      : "";
    const propositions = m.propositions || [];
    const choisir = frappe.user.has_role("System Manager") || frappe.user.has_role("Accounts Manager");
    const reprises = propositions.map((r) => r.reprise).filter(Boolean);
    const proposition = (r, i) => {
      const editable = choisir && !r.bloquee && r.candidats.length;
      const candidats = r.candidats.map((p, index) => `<label style="display:block;padding:9px 0;border-top:1px solid var(--border-color)">
        ${editable ? `<input type="checkbox" value="${index}" ${r.choix.includes(p.name) ? "checked" : ""}>` : ""}
        <b>${nb(p.montant)} DT</b> · ${jour(p.date)} · ${esc(p.client || p.name)}
        <div class="small text-muted">${esc(p.name)} · ${esc(p.reference || "—")}</div></label>`).join("");
      return `<details data-banque-tpe="Zitouna" data-proposition="${i}" data-remise-carte="${esc(r.reprise || r.cle)}" data-mouvement-tpe="${esc(r.cle)}"
        style="border:1px solid var(--border-color);border-radius:8px;padding:10px 12px;margin-bottom:10px">
        <summary style="cursor:pointer"><b>Zitouna · ${nb(r.brut)} DT</b> · ${jour(r.date)}
          <div>${pastille(r.choix.length ? "Somme unique" : "À vérifier", ORANGE)} ${esc(r.reference)}</div>
          <div class="small">${esc(r.raison || "Rapprochement prévu à la prochaine vérification.")}</div>
        </summary>
        <p class="small">${r.commission == null ? "Commission non identifiée" : "Commission de la remise " + nb(r.commission) + " DT · " + pct(r.taux)}</p>
        ${candidats || "Aucun paiement disponible avant ce crédit. Vérifiez la saisie en caisse."}
        ${editable ? `<div data-total role="status"></div>
          <button type="button" class="btn btn-primary btn-sm" data-choisir disabled>Valider ces paiements</button>` : ""}
      </details>`;
    };
    const attente = m.attente || {}, parBanque = attente.par_banque || {};
    const resume = m.resume || {};
    const alertes = propositions.filter((r) => !r.choix.length).length + (resume.a_signaler || 0)
      + (resume.non_comptabilisees || 0) + ((resume.sans_releve || {}).en_retard || 0);
    const verdict = !m.compte_attente ? "Compte d’attente à configurer"
      : alertes || attente.ecart ? "À vérifier"
      : propositions.length ? "Rapprochement prévu"
      : attente.total || (resume.en_attente || {}).nb ? "En attente de crédit"
      : resume.nb ? "Toutes les remises sont créditées" : "Aucune remise";
    d.$body.html(`<div style="padding:12px;font-size:13px;overflow-wrap:anywhere">
      ${lu}
      <b style="font-size:16px">${verdict}</b>
      ${m.compte_attente ? `<div>En attente de crédit · <b>${nb(attente.total)} DT</b></div>
        <div class="small">BIAT ${nb(parBanque.BIAT)} · Zitouna ${nb(parBanque.Zitouna)} · Banque inconnue ${nb(parBanque.inconnue)}</div>
        <div class="small">Grand livre · ${esc(m.compte_attente)} · ${nb(m.solde_attente)} DT</div>
        ${attente.ecart ? `<div style="color:${ROUGE}">Écart de ${nb(attente.ecart)} DT. Vérifiez les écritures des remises et le compte d’attente.</div>` : ""}` : ""}
      <label style="display:block;margin:12px 0">Afficher
        <select class="form-control" data-filtre-tpe>
          <option value="">Toutes les cartes</option><option>BIAT</option><option>Zitouna</option>
          <option value="inconnue">Banque inconnue</option>
        </select>
      </label>
      ${propositions.map(proposition).join("")}
      ${sans}
      ${(m.remises || []).filter((r) => !reprises.includes(r.name)).map(remise).join("")}
      <p class="text-muted" data-vide>Aucune remise ni paiement dans cette sélection.</p>
      ${m.suite ? '<button class="btn btn-default btn-sm" data-suite-tpe>Voir les remises précédentes</button>' : ""}
    </div>`);
    const $filtre = d.$body.find("[data-filtre-tpe]");
    $filtre.val(filtre).on("change", () => {
      const $lignes = d.$body.find("[data-banque-tpe]");
      const $visibles = $lignes.filter((_, el) => !$filtre.val() || el.dataset.banqueTpe === $filtre.val());
      $lignes.hide();
      $visibles.show();
      d.$body.find("[data-vide]").toggle(!$visibles.length);
    }).trigger("change");
    d.$body.find("[data-suite-tpe]").on("click", () => this._cartes_biat(false, null, m.suite, $filtre.val()));
    const actualiserCartes = (cle = null) => {
      this.load();
      this._load_solde();
      this._load_solde_biat();
      return this._cartes_biat(false, cle, limite, $filtre.val());
    };
    d.$body.find("[data-ecarter-biat]").on("click", (e) => {
      const { ecarterBiat, index } = e.currentTarget.dataset;
      const r = m.remises.find((x) => x.name === ecarterBiat);
      this._ecarter_reclamation(r, r.reclamations[index], actualiserCartes);
    });
    d.$body.find("[data-reprendre-biat]").on("click", (e) => {
      const remise = e.currentTarget.dataset.reprendreBiat;
      frappe.confirm(`Relancer le contrôle de ${esc(remise)} ? En cas de preuve complète, l’écriture Zitouna
        peut être annulée et ses paiements libérés.`, async () => {
        let resultat;
        try {
          const appel = await frappe.call({ method: this._m("reprendre_controle_biat"), type: "POST", freeze: true, args: { remise } });
          resultat = appel.message;
        } catch { /* Frappe affiche le refus du serveur. */ }
        await actualiserCartes();
        if (resultat && resultat.echec) {
          frappe.msgprint({ title: __("Échec de la reprise BIAT"), indicator: "red",
            message: resultat.alertes_cartes.map((texte) => esc(texte)).join("<br>") });
        }
      });
    });
    d.$body.find("[data-defaire-tpe]").on("click", (e) => {
      const r = m.remises.find((x) => x.name === e.currentTarget.dataset.defaireTpe);
      const effet = r.statut_ecriture === 2 ? __("L’écriture est déjà annulée.")
        : r.soumise ? __("L’écriture entière sera annulée.") : __("Le brouillon sera supprimé.");
      const ecartees = r.reclamations_ecartees || 0;
      const avertissement = ecartees === 1 ? __("1 réclamation BIAT écartée sera de nouveau examinée.")
        : ecartees ? __("{0} réclamations BIAT écartées seront de nouveau examinées.", [ecartees]) : "";
      frappe.confirm(`${esc(r.name)} · ${nb(r.brut)} DT · ${esc(r.ecriture)}<br>${effet}
        ${avertissement ? `<br><b>${avertissement}</b><br>` : ""}
        Libérer les ${r.nombre} paiement(s) et reprendre cette remise manuellement ?`, async () => {
        let cle;
        try {
          const appel = await frappe.call({ method: this._m("defaire_remise_zitouna"), type: "POST", freeze: true,
            args: { remise: r.name, ecriture: r.ecriture, statut: r.statut_ecriture, ecartees } });
          cle = appel.message.cle;
        } catch { /* Frappe affiche le refus du serveur. */ }
        actualiserCartes(cle);
      });
    });
    d.$body.find("[data-proposition]").each((_, el) => {
      const r = propositions[el.dataset.proposition], $bloc = $(el);
      const selection = () => $bloc.find("input:checked").toArray().map((c) => r.candidats[c.value]);
      const actualiser = () => {
        const somme = selection().reduce((s, p) => s + Math.round(p.montant * 1000), 0);
        $bloc.find("[data-total]").text(nb(somme / 1000) + " / " + nb(r.brut) + " DT");
        $bloc.find("[data-choisir]").prop("disabled", somme !== Math.round(r.brut * 1000));
      };
      $bloc.on("change", "input", actualiser);
      actualiser();
      $bloc.find("[data-choisir]").on("click", () => {
        const noms = selection().map((p) => p.name);
        frappe.confirm(__("Rapprocher {0} paiement(s) de la remise Zitouna {1} et créer l’écriture de {2} DT ? Elle sera soumise si la soumission automatique est activée.",
          [noms.length, esc(r.reference), nb(r.brut)]), async () => {
          try {
            const appel = await frappe.call({ method: this._m("choisir_remise_zitouna"), type: "POST", freeze: true,
              args: { cle: r.cle, paiements: JSON.stringify(noms) } });
            frappe.show_alert({ message: appel.message.soumise ? __("Écriture soumise") : __("Écriture créée en brouillon"), indicator: "green" });
          } catch { /* Frappe affiche le refus du serveur. */ }
          actualiserCartes();
        });
      });
    });
    d.set_primary_action(__("Relire les courriels BIAT"), () => this._cartes_biat(true));
    d.$body.find("[data-accepter-ecart]").on("click", (e) => {
      const b = $(e.currentTarget);
      const r = (m.remises || []).find((x) => x.name === b.attr("data-remise"));
      const t = r && (r.transactions || []).find((x) => x.name === b.attr("data-accepter-ecart"));
      if (t) this._accepter_ecart_carte(r, t, comptes);
    });
    d.$body.find("[data-annuler-ecart]").on("click", (e) => {
      e.preventDefault();
      const b = $(e.currentTarget);
      frappe.confirm(__("Revenir sur cet écart accepté ? La remise redevient « à signaler »."), async () => {
        await frappe.call({ method: this._m("biat_carte_annuler_ecart"), type: "POST", freeze: true,
                            args: { remise: b.attr("data-remise"), ligne: b.attr("data-annuler-ecart") } });
        this._cartes_biat();
      });
    });
    d.show();
    if (cibler) {
      // Venu de la ligne du relevé : la fenêtre se place sur CETTE remise, encadrée ; s'il n'y a qu'un écart à
      // accepter dessus, son dialogue s'ouvre directement.
      const $carte = d.$body.find("[data-remise-carte]").filter((_, el) =>
        el.dataset.remiseCarte === cibler || el.dataset.mouvementTpe === cibler);
      if ($carte.length) {
        $carte.prop("open", true);
        $carte.css({ outline: "2px solid #0ea5e9", "outline-offset": "2px" });
        setTimeout(() => {
          $carte[0].scrollIntoView({ block: "center" });
          if ($carte.attr("data-banque-tpe") === "Zitouna") return;
          const $ecarts = $carte.find("[data-accepter-ecart]");
          if ($ecarts.length === 1) $ecarts.trigger("click");
          else if (!$ecarts.length && !$carte.find("[data-annuler-ecart]").length) {
            frappe.show_alert({ message: __("Aucun écart à accepter. Vérifiez le motif sur la remise et le ticket de caisse avant de saisir ou de libérer un paiement."), indicator: "orange" }, 12);
          }
        }, 400);
      } else {
        frappe.show_alert({ message: __("La remise {0} n’est pas dans les 40 dernières : ouvrez sa fiche.", [frappe.utils.escape_html(cibler)]), indicator: "orange" }, 8);
      }
    }
    if (relire) {
      // Le relevé BIAT vient d'être reclassé avec les remises nouvelles : le tableau et le bandeau suivent.
      this.load();
      this._load_solde();
      this._load_solde_biat();
    }
  }

  _ecarter_reclamation(r, demande, actualiser) {
    const esc = frappe.utils.escape_html;
    const d = new frappe.ui.Dialog({
      title: __("Écarter la réclamation"),
      fields: [
        { fieldtype: "HTML", options: `La remise BIAT ${esc(demande.biat)} réclame le paiement
          <b>${esc(demande.paiement)}</b> (autorisation ${esc(demande.autorisation)}).
          L’écriture ${esc(r.ecriture)} et les paiements de ${esc(r.name)} resteront chez Zitouna.
          Le ticket BIAT restera à vérifier.` },
        { fieldname: "motif", fieldtype: "Small Text", label: __("Motif"), reqd: 1 },
      ],
      primary_action_label: __("Conserver l’écriture Zitouna"),
      primary_action: async ({ motif }) => {
        d.hide();
        try {
          await frappe.call({ method: this._m("ecarter_reclamation_biat"), type: "POST", freeze: true,
            args: { remise: r.name, ecriture: r.ecriture, biat: demande.biat, ligne: demande.ligne,
              identite: demande.identite, motif } });
        } catch { /* Frappe affiche le refus du serveur. */ }
        actualiser(r.mouvement);
      },
    });
    d.show();
  }

  /* Accepter l'écart d'une transaction carte : ce qui va se passer est dit AVANT, avec les montants et le compte. */
  _accepter_ecart_carte(r, t, comptes) {
    const esc = frappe.utils.escape_html;
    const nb = (v) => format_number(v || 0, null, 3);
    const ecart = flt(t.ecart, 3), moins = ecart < 0;
    const compte = (comptes || {})[moins ? "perte" : "produit"];
    const d = new frappe.ui.Dialog({
      title: __("Accepter l’écart — remise n° {0}", [esc(r.remise || "")]),
      fields: [
        { fieldtype: "HTML", fieldname: "resume" },
        { fieldtype: "Small Text", fieldname: "motif", label: __("Pourquoi cet écart est accepté"), reqd: 1 },
      ],
      primary_action_label: r.etat === "Créditée" ? __("Accepter et comptabiliser") : __("Accepter l’écart"),
      primary_action: async (v) => {
        let x;
        try {
          x = (await frappe.call({ method: this._m("biat_carte_accepter_ecart"), type: "POST", freeze: true,
                                   args: { remise: r.name, ligne: t.name, motif: v.motif } })).message || {};
        } catch (e) { return; }
        d.hide();
        const a = x.acceptation || {};
        frappe.msgprint({
          title: __("Écart accepté"),
          indicator: a.ecriture ? "green" : "orange",
          message: a.ecriture
            ? __("Remise comptabilisée : écriture {0} ({1} au {2} de « {3} »).", [esc(a.ecriture), nb(Math.abs(a.ecart)), a.sens === "perte" ? __("débit") : __("crédit"), esc(a.compte || "")])
            : __("Écart accepté, mais la remise n’est pas encore comptabilisée : {0}.", [esc(a.raison || "—")]),
        });
        this._cartes_biat();
        this.load();
        this._load_solde_biat();
      },
    });
    d.fields_dict.resume.$wrapper.html(`<div style="font-size:13px;margin-bottom:8px">
      <div>${__("Paiement")} <a href="/app/payment-entry/${encodeURIComponent(t.paiement)}" target="_blank">${esc(t.paiement)}</a>${t.client ? " — " + esc(t.client) : ""}</div>
      <div style="margin:6px 0">${__("Dans ERPNext")} : <b>${nb(t.montant_erp)}</b> · ${__("encaissé par la banque")} : <b>${nb(t.montant)}</b></div>
      ${compte
        ? `<div style="background:#fff7ed;border:1px solid #fdba74;border-radius:8px;padding:8px 10px;color:#9a3412">
             <b>${nb(Math.abs(ecart))}</b> ${moins ? __("iront au DÉBIT (perte)") : __("iront au CRÉDIT")} ${__("du compte « {0} »", [esc(compte)])},
             ${__("dans l’écriture de la remise. Le paiement n’est pas modifié : la commande du client reste réglée.")}</div>`
        : `<div style="background:#fef2f2;border:1px solid #fca5a5;border-radius:8px;padding:8px 10px;color:#991b1b">
             ${moins ? __("Aucun compte de perte n’est réglé pour les écarts de carte (Bank Retenue Sync Settings).")
                     : __("La banque a encaissé PLUS que le paiement saisi, et aucun compte à créditer n’est réglé pour ce cas (Bank Retenue Sync Settings). Corrigez plutôt le montant du paiement, ou réglez ce compte.")}</div>`}
    </div>`);
    if (!compte) d.get_primary_btn().prop("disabled", true);
    d.show();
  }

  _render_solde() {
    const s = this._solde || {};
    const rel = s.releve || {};
    const esc = frappe.utils.escape_html;
    const nb = (v) => (v === null || v === undefined ? "—" : format_number(v, null, 3));

    // Le solde ERPNext affiché est celui À LA DATE DU RELEVÉ, pas celui d'aujourd'hui :
    // comparer deux dates différentes produirait un écart qui n'existe pas.
    const erpnext = s.erpnext_a_la_date !== undefined ? s.erpnext_a_la_date : s.erpnext;
    const ecart = s.ecart;
    const nul = ecart !== null && ecart !== undefined && Math.abs(ecart) < 0.005;

    const banque = s.banque === null || s.banque === undefined
      ? `<div class="val">—</div>
         <div class="sub">${esc(this._solde_erreur || "aucune capture archivée")}</div>`
      : `<div class="val">${nb(s.banque)}</div>
         <div class="sub">capturé le ${frappe.datetime.str_to_user(
             rel.capture_datetime || rel.date_solde
           )}${
           rel.type_solde && rel.type_solde !== "Non precise" ? " · " + esc(rel.type_solde) : ""
         }${rel.concordance ? " · 2 lectures concordantes" : " · lecture unique"}</div>
         ${
           rel.derniere_operation
             ? `<div class="sub">dernière opération au portail : ${frappe.datetime.str_to_user(
                 rel.derniere_operation
               )}</div>`
             : ""
         }`;

    // Le solde peut courir PLUS LOIN que le registre : l'ecart contient alors des operations
    // simplement pas encore importees, ce qui ne se corrige pas par une ecriture.
    let retard = "";
    if (rel.derniere_operation && s.registre && this._data && this._data.asof) {
      const j = frappe.datetime.get_day_diff(rel.derniere_operation, this._data.asof);
      if (j > 0) {
        retard = `<div class="sub" style="color:var(--text-on-orange,#b9770e)">⚠ ${j} jour${
          j > 1 ? "s" : ""
        } d'opérations non encore importées</div>`;
      }
    }

    /* Écart PROJETÉ, à côté de l'écart constaté : ce que celui-ci deviendrait une fois traitées
       les pièces ERPNext qu'aucun mouvement ne rapproche (dépôts en circulation, doublons,
       pièces sans trace). Un écart brut ne dit pas s'il se résorbera de lui-même — c'est
       précisément ce que ce chiffre ajoute. Le côté banque, lui, reste dans le panneau détaillé :
       il dépend d'écritures à créer, pas d'un simple délai. */
    const pr = s.projection || {};
    const attente = (pr.postes || []).filter((x) => x.nature === "delai");
    const nb_attente = attente.reduce((n, x) => n + (x.nb || 0), 0);
    let projete = "";
    if (pr.ecart_projete_delai !== null && pr.ecart_projete_delai !== undefined && nb_attente) {
      const pnul = Math.abs(flt(pr.ecart_projete_delai, 3)) < 0.005;
      const mieux = Math.abs(flt(pr.ecart_projete_delai, 3)) < Math.abs(flt(pr.ecart, 3));
      projete = `
      <div class="delta ${pnul ? "ok" : ""}">
        <div class="lbl">Écart projeté</div>
        <div class="val" style="${mieux ? "color:var(--text-on-green,#28a745)" : ""}">${nb(
        pr.ecart_projete_delai
      )}</div>
        <div class="sub">${nb_attente} pièce(s) en attente de crédit
          (${flt(pr.effet_delai, 3) > 0 ? "+" : ""}${nb(pr.effet_delai)})</div>
        <div class="sub">corrections à trancher, hors projection :
          ${flt(pr.effet_correction, 3) > 0 ? "+" : ""}${nb(pr.effet_correction)}</div>
      </div>`;
    }

    /* Solde CALCULÉ : dernière capture + net du registre depuis sa dernière opération.
       Affiché seulement quand le registre est allé PLUS LOIN que la capture — sinon il
       répéterait le solde capturé. C'est la continuité quand la capture est en panne :
       les mouvements, eux, continuent d'arriver. */
    const dv = s.derive || null;
    const derive_html =
      dv && dv.mouvements_ajoutes > 0
        ? `<div class="sub" style="color:var(--text-muted)">calculé au ${frappe.datetime.str_to_user(
            dv.registre_asof || dv.operations_incluses_jusqu_au
          )} : <b>${nb(dv.solde_calcule)}</b> (capture ${
            dv.net_ajoute >= 0 ? "+" : "−"
          } ${nb(Math.abs(dv.net_ajoute))} sur ${dv.mouvements_ajoutes} mouvement${
            dv.mouvements_ajoutes > 1 ? "s" : ""
          })</div>`
        : "";

    this.$root.find('[data-role="solde"]').html(`
      <div>
        <div class="lbl">Solde banque (réel)</div>
        ${banque}
        ${derive_html}
        ${s.alertes_zitouna ? `<div class="sub" style="color:var(--text-on-orange,#b9770e)">⚠ ${s.alertes_zitouna} remise(s) Zitouna à vérifier dans Cartes (TPE)</div>` : ""}
      </div>
      <div>
        <div class="lbl">Solde ERPNext</div>
        <div class="val">${nb(erpnext)}</div>
        <div class="sub">${esc(rel.compte ? "compte " + rel.compte : "compte Zitouna")}</div>
      </div>
      <div class="delta ${nul ? "ok" : ""}">
        <div class="lbl">Écart</div>
        <div class="val">${nb(ecart)}</div>
        <div class="sub">${
          ecart === null || ecart === undefined
            ? "capture requise"
            : nul
            ? "les deux soldes concordent"
            : "reste à comptabiliser"
        }</div>
        ${
          // Un écart net d'une ouverture acceptée n'est plus le même chiffre que le brut :
          // le taire ferait croire à une mesure alors que c'est un solde reporté.
          (s.ouverture || {}).date
            ? `<div class="sub">depuis le ${frappe.datetime.str_to_user(
                s.ouverture.date
              )} · brut ${nb(s.ecart_brut)}, ouverture acceptée ${nb(s.ouverture.montant)}</div>`
            : ""
        }
        ${retard}
      </div>
      ${projete}
      <div class="ib-solde-actions">
        <button class="principal" data-action="decomposer">D'où vient l'écart ?</button>
        <button data-action="cartes-biat">Cartes (TPE)</button>
        <button data-action="rapprochement">Écarts des deux côtés</button>
        <button data-action="capturer">Capturer le solde</button>
        <button data-action="historique-solde">Historique des soldes</button>
      </div>
    `);
    this._render_total();
  }

  /* Décomposition de l'écart banque / ERPNext, dans les deux sens.
     On compare les FLUX réellement enregistrés de part et d'autre sur la période du registre,
     plutôt que de se fier au statut : « À vérifier » désigne un mouvement catégorisé sans
     automatisation, ce qui ne veut pas dire qu'il manque en comptabilité. */
  async _decomposer_ecart() {
    const date_max = this._filters().date_to;
    let d = this._solde && this._solde.decomposition;
    if (date_max) {
      const r = await frappe.call({ method: this._m("get_solde"), args: { date_max }, freeze: true });
      d = r.message && r.message.decomposition;
    }
    const esc = frappe.utils.escape_html;
    if (!d || !d.postes || !d.postes.length) {
      frappe.msgprint(__("Décomposition indisponible : capturez d'abord le solde bancaire."));
      return;
    }
    const nb = (v) => format_number(flt(v || 0, 3), null, 3);
    const signe = (v) => (flt(v, 3) > 0 ? "+" : "") + nb(v);

    const postes = d.postes
      .map(
        (p) => `<tr>
          <td>${esc(p.libelle)}</td>
          <td style="text-align:right">${nb(p.banque)}</td>
          <td style="text-align:right">${nb(p.erpnext)}</td>
          <td style="text-align:right;font-weight:600">${nb(p.montant)}</td>
          <td style="text-align:right;color:${
            flt(p.effet, 3) >= 0 ? "#1e7e34" : "#a93226"
          }">${signe(p.effet)}</td>
        </tr>`
      )
      .join("");

    const lignes = (d.lignes || [])
      .map(
        (l) => `<tr>
          <td style="white-space:nowrap">${frappe.datetime.str_to_user(l.date)}</td>
          <td><span class="ib-badge ${esc(l.sens)}">${esc(l.sens)}</span></td>
          <td>${esc(l.reference || "")}</td>
          <td>${esc((l.operation || "").slice(0, 46))}
            ${l.raison ? `<div class="text-muted">${esc(l.raison)}</div>` : ""}</td>
          <td style="text-align:right">${nb(l.montant)}</td>
          <td>${esc(l.categorie || "")}</td>
        </tr>`
      )
      .join("");

    const ecarts = (d.ecarts || [])
      .map(
        (e) => `<tr>
          <td style="white-space:nowrap">${frappe.datetime.str_to_user(e.date)}</td>
          <td>${esc(e.reference || "")}</td>
          <td>${esc((e.operation || "").slice(0, 40))}</td>
          <td style="text-align:right">${nb(e.montant)}</td>
          <td style="text-align:right">${nb(e.montant_document)}</td>
          <td style="text-align:right;font-weight:600;color:#a93226">${signe(e.ecart)}</td>
        </tr>`
      )
      .join("");

    const per = d.periode
      ? `du ${frappe.datetime.str_to_user(d.periode[0])} au ${frappe.datetime.str_to_user(
          d.periode[1]
        )}`
      : "";
    const source = d.source_solde;
    const estime = source && source.solde_calcule != null;
    const jour = (v) => esc(frappe.datetime.str_to_user(v));
    const correction = !estime ? "" : source.ancre === "lendemain"
      ? `Première capture du lendemain, le ${jour(source.date_capture)} (${nb(source.solde_capture)} DT).
          Retrait des mouvements datés après l’arrêté et déjà importés lors de cette capture (${source.mouvements_ajoutes}).`
      : source.ancre === "jour"
      ? `Dernière capture du jour, le ${jour(source.date_capture)} (${nb(source.solde_capture)} DT).
          Ajout de ${source.mouvements_ajoutes} mouvement(s) du jour importé(s) après cette capture.`
      : `Dernière capture antérieure du ${jour(source.date_capture)} (${nb(source.solde_capture)} DT).
          Ajout de ${source.mouvements_ajoutes} mouvement(s) importé(s) après cette capture jusqu’à la fin du ${jour(source.date_comparaison)}.`;
    const origine = !source ? __("Aucune capture disponible pour calculer ce solde.")
      : estime ? `<b>Solde estimé au ${jour(source.date_comparaison)}</b> · ${nb(source.solde_calcule)} DT.
          ${correction} Correction nette de ${signe(source.net_ajoute)} DT.
          Solde ERPNext au même jour · ${nb(source.erpnext)} DT.
          À confirmer sur le relevé bancaire.`
      : `Solde bancaire de la capture du ${jour(source.date_capture)} · ${nb(source.solde_capture)} DT.
          Solde ERPNext au ${jour(source.date_comparaison)} · ${nb(source.erpnext)} DT.`;

    new frappe.ui.Dialog({
      title: __("D'où vient l'écart ?"),
      size: "extra-large",
      fields: [
        {
          fieldtype: "HTML",
          options: `
        <div style="font-size:13px">
          <p style="color:var(--text-muted)">Comparaison des flux réellement enregistrés de part
          et d'autre, ${esc(per)}. L'<b>effet</b> indique de combien l'écart bougera une fois le
          poste comptabilisé.</p>
          <p>${origine} ${source && source.operation_future
            ? `⚠ La capture indique une opération datée du ${jour(source.operation_future)}. Vérifiez le relevé.` : ""}</p>
          <div style="overflow-x:auto;max-width:100%" tabindex="0" role="region" aria-label="Comparaison des soldes">
          <table class="table table-bordered" style="font-size:12px">
            <thead><tr><th>Poste</th><th style="text-align:right">Banque</th>
              <th style="text-align:right">ERPNext</th><th style="text-align:right">Manque</th>
              <th style="text-align:right">Effet sur l'écart</th></tr></thead>
            <tbody>${postes}</tbody>
            <tfoot>
              <tr><th colspan="4">${estime ? "Écart estimé" : "Écart constaté"}</th>
                  <th style="text-align:right">${d.ecart == null ? __("Sans relevé à cette date") : nb(d.ecart)}</th></tr>
              <tr><th colspan="4">Effet attendu des postes ci-dessus</th>
                  <th style="text-align:right">${signe(d.effet_attendu)}</th></tr>
              <tr><th colspan="4">Non expliqué (écritures antérieures au registre,
                  ou sans contrepartie au relevé)</th>
                  <th style="text-align:right">${d.inexplique == null ? "—" : nb(d.inexplique)}</th></tr>
            </tfoot>
          </table>
          </div>

          <h5 style="margin-top:18px">Mouvements sans pièce ERPNext (${(d.lignes || []).length})</h5>
          <div style="max-height:260px;overflow:auto">
            <table class="table table-bordered" style="font-size:12px">
              <thead><tr><th>Date</th><th>Sens</th><th>Référence</th><th>Libellé</th>
                <th style="text-align:right">Montant</th><th>Catégorie</th></tr></thead>
              <tbody>${lignes || '<tr><td colspan="6">Aucun.</td></tr>'}</tbody>
            </table>
          </div>

          <h5 style="margin-top:18px">Écarts de paiement sur pièces déjà saisies
            (${(d.ecarts || []).length})</h5>
          <div style="max-height:220px;overflow:auto">
            <table class="table table-bordered" style="font-size:12px">
              <thead><tr><th>Date</th><th>Référence</th><th>Libellé</th>
                <th style="text-align:right">Banque</th><th style="text-align:right">Comptabilisé</th>
                <th style="text-align:right">Écart</th></tr></thead>
              <tbody>${ecarts || '<tr><td colspan="6">Aucun.</td></tr>'}</tbody>
            </table>
          </div>
        </div>`,
        },
      ],
    }).show();
  }

  /* Rapprochement dans LES DEUX SENS.
     La page ne montrait que les mouvements sans pièce. Une écriture ERPNext sans mouvement
     bancaire — saisie en double, montant erroné, opération jamais passée en banque — restait
     invisible, alors qu'elle pèse autant sur l'écart de solde. */
  async _rapprochement() {
    const f = this._filters();
    let r;
    frappe.dom.freeze(__("Rapprochement des deux côtés…"));
    try {
      r = await frappe.call({
        method: this._m("get_ecarts"),
        args: { date_from: f.date_from, date_to: f.date_to },
      });
    } finally {
      frappe.dom.unfreeze();
    }
    const d = (r && r.message) || {};
    const esc = frappe.utils.escape_html;
    const nb = (v) => format_number(flt(v || 0, 3), null, 3);
    const t = d.totaux || {};

    // Le statut d'écart dit CE QU'IL FAUT FAIRE : rien n'est laissé sans verdict.
    const badge = (s) => {
      const couleurs = {
        Probable: "#1e7e34",
        "Ecart de montant": "#a93226",
        "Hors registre": "#5f6368",
        "Trop recent": "#5f6368",
        "Sans trace": "#9c6f00",
      };
      const libelles = {
        Probable: "Lien à établir",
        "Ecart de montant": "Écart de montant",
        "Hors registre": "Hors registre",
        "Trop recent": "Trop récent",
        "Sans trace": "Sans trace",
      };
      return `<span class="ib-badge" style="background:${couleurs[s] || "#5f6368"}22;color:${
        couleurs[s] || "#5f6368"
      }">${esc(libelles[s] || s || "")}</span>`;
    };

    const pieces = (d.erpnext_sans_banque || [])
      .map(
        (p) => `<tr>
          <td style="white-space:nowrap">${frappe.datetime.str_to_user(p.posting_date)}</td>
          <td><a href="/app/${esc(
            frappe.router.slug(p.voucher_type)
          )}/${encodeURIComponent(p.voucher_no)}" target="_blank">${esc(p.voucher_no)}</a></td>
          <td><span class="ib-badge ${esc(p.sens)}">${esc(p.sens)}</span></td>
          <td style="text-align:right;font-weight:600">${nb(p.montant)}</td>
          <td>${badge(p.statut_ecart)}</td>
          <td style="font-size:11.5px;color:var(--text-muted)">${esc(p.motif || "")}</td>
        </tr>`
      )
      .join("");

    const mvts = (d.banque_sans_erpnext || [])
      .map(
        (m) => `<tr>
          <td style="white-space:nowrap">${frappe.datetime.str_to_user(m.date)}</td>
          <td>${esc(m.reference || "")}</td>
          <td><span class="ib-badge ${esc(m.sens)}">${esc(m.sens)}</span></td>
          <td>${esc((m.operation || "").slice(0, 40))}</td>
          <td style="text-align:right;font-weight:600">${nb(m.montant)}</td>
          <td>${badge(m.statut_ecart)}</td>
          <td style="font-size:11.5px;color:var(--text-muted)">${esc(m.motif || "")}</td>
        </tr>`
      )
      .join("");

    const bloc = (b) =>
      b ? `${b.nb} ligne${b.nb > 1 ? "s" : ""} · ${nb(b.montant)} DT` : "—";

    // Décomposition de l'écart de flux sur la période. L'identité est exacte : la somme des
    // soldes par nature vaut la différence des flux, au millime. Un décalage de bord de période
    // se résorbe seul ; un mouvement sans pièce se comptabilise. C'est la nature qui dit
    // quoi faire, pas le montant.
    const x = d.explication || {};
    const signe = (v) => (flt(v, 3) > 0 ? "+" : "") + nb(v);
    const natures = (x.synthese || [])
      .map(
        (s) => `<tr>
          <td>${esc(s.nature)}</td>
          <td style="text-align:right">${s.nb}</td>
          <td style="text-align:right;font-weight:600;color:${
            flt(s.solde, 3) > 0 ? "#a93226" : "#1e7e34"
          }">${signe(s.solde)}</td>
        </tr>`
      )
      .join("");

    new frappe.ui.Dialog({
      title: __("Écarts banque ↔ ERPNext"),
      size: "extra-large",
      fields: [
        {
          fieldtype: "HTML",
          options: `
        <div style="font-size:13px">
          <p style="color:var(--text-muted)">
            ${d.mouvements || 0} mouvements bancaires et ${d.pieces || 0} pièces ERPNext sur le
            compte, du ${frappe.datetime.str_to_user((d.periode || {}).du)} au
            ${frappe.datetime.str_to_user((d.periode || {}).au)}.
            <b>${d.liees || 0}</b> pièces sont reliées au relevé (par référence citée, n° de chèque
            ou n° de bordereau). Une remise de chèques est <i>un</i> crédit en banque mais
            <i>une pièce par chèque</i> dans ERPNext : c'est la clé bancaire qui les relie, jamais
            le montant.
          </p>

          <h5 style="margin-top:16px">D'où vient l'écart de la période</h5>
          <p style="color:var(--text-muted);margin-bottom:6px">
            Flux banque ${signe(x.flux_banque)} · flux ERPNext ${signe(x.flux_erpnext)} ·
            <b>écart ${signe(x.ecart)}</b>. Décomposition exacte : la somme ci-dessous vaut
            l'écart au millime${
              Math.abs(flt(x.controle, 3)) >= 0.005
                ? ` (contrôle ${signe(x.controle)} — une ligne manque)`
                : ""
            }.
          </p>
          <table class="table table-bordered" style="font-size:12px">
            <thead><tr><th>Nature</th><th style="text-align:right">Groupes</th>
              <th style="text-align:right">Effet sur l'écart</th></tr></thead>
            <tbody>${natures || '<tr><td colspan="3">Aucun écart.</td></tr>'}</tbody>
          </table>

          <h5 style="margin-top:18px">Pièces ERPNext sans mouvement bancaire —
            ${bloc(t.erpnext_sans_banque)}</h5>
          <div style="max-height:300px;overflow:auto">
            <table class="table table-bordered" style="font-size:12px">
              <thead><tr><th>Date</th><th>Pièce</th><th>Sens</th>
                <th style="text-align:right">Montant</th><th>Verdict</th><th>Motif</th></tr></thead>
              <tbody>${pieces || '<tr><td colspan="6">Aucune : tout est rapproché.</td></tr>'}</tbody>
            </table>
          </div>

          <h5 style="margin-top:18px">Mouvements bancaires sans pièce ERPNext —
            ${bloc(t.banque_sans_erpnext)}</h5>
          <div style="max-height:300px;overflow:auto">
            <table class="table table-bordered" style="font-size:12px">
              <thead><tr><th>Date</th><th>Référence</th><th>Sens</th><th>Libellé</th>
                <th style="text-align:right">Montant</th><th>Verdict</th><th>Motif</th></tr></thead>
              <tbody>${mvts || '<tr><td colspan="7">Aucun : tout est comptabilisé.</td></tr>'}</tbody>
            </table>
          </div>
        </div>`,
        },
      ],
      primary_action_label: __("Exporter en Excel"),
      primary_action: () => {
        const args = $.param({ date_from: f.date_from || "", date_to: f.date_to || "" });
        window.open(
          `/api/method/bank_retenue_sync.api.mouvements.download_ecarts?${args}`,
          "_blank"
        );
      },
    }).show();
  }

  _historique_solde() {
    const h = (this._solde && this._solde.historique) || [];
    const esc = frappe.utils.escape_html;
    if (!h.length) {
      frappe.msgprint(__("Aucun relevé de solde archivé pour l'instant."));
      return;
    }
    const lignes = h
      .map((r) => {
        // Date ET heure de la capture : deux lectures du même jour n'ont pas la même valeur,
        // et c'est précisément l'écart entre elles qui montre l'activité du compte.
        const quand = r.capture_datetime
          ? frappe.datetime.str_to_user(r.capture_datetime)
          : frappe.datetime.str_to_user(r.date_solde);
        const op = r.derniere_operation
          ? frappe.datetime.str_to_user(r.derniere_operation)
          : "—";
        const ec = r.ecart === null || r.ecart === undefined ? "—" : format_number(r.ecart, null, 3);
        return `<tr>
          <td style="white-space:nowrap">${esc(quand)}</td>
          <td style="text-align:right">${format_number(r.solde_banque || 0, null, 3)}</td>
          <td style="text-align:right">${format_number(r.solde_erpnext || 0, null, 3)}</td>
          <td style="text-align:right;color:${
            Math.abs(r.ecart || 0) < 0.005 ? "#1e7e34" : "#a93226"
          }">${ec}</td>
          <td style="white-space:nowrap">${esc(op)}</td>
          <td>${r.concordance ? "✓" : "⚠"}</td>
          <td>${esc(r.type_solde || "")}</td>
        </tr>`;
      })
      .join("");
    frappe.msgprint({
      title: __("Historique des soldes bancaires"),
      wide: true,
      message: `
        <p style="color:var(--text-muted);font-size:12px">
          Chaque ligne est une lecture du portail, avec sa capture en pièce jointe sur le document.
          La colonne « Dernière opération » dit jusqu'où le solde court réellement.
        </p>
        <table class="table table-bordered" style="font-size:12px">
          <thead><tr>
            <th>Capture (date et heure)</th>
            <th style="text-align:right">Solde banque</th>
            <th style="text-align:right">Solde ERPNext</th>
            <th style="text-align:right">Écart</th>
            <th>Dernière opération</th>
            <th title="Deux lectures concordantes">✓</th>
            <th>Type</th>
          </tr></thead>
          <tbody>${lignes}</tbody>
        </table>`,
    });
  }

  _render_kpis() {
    const tiles = [];
    [
      ["Credit", "Crédits"],
      ["Debit", "Débits"],
    ].forEach(([sens, label]) => {
      [
        ["Identifie", "identifie", "identifiés"],
        ["Orphelin", "orphelin", "orphelins"],
      ].forEach(([statut, cls, mot]) => {
        const s = this._stat(sens, statut);
        tiles.push(`
          <div class="ib-kpi ${cls}">
            <div class="lbl">${label} ${mot}</div>
            <div class="val">${this._money(s.montant)}</div>
            <div class="sub">${s.nb} mouvement${s.nb > 1 ? "s" : ""}</div>
          </div>`);
      });
    });
    // Identifiés mais NON COMPTABILISÉS : la pièce existe (brouillon), le grand livre attend.
    const bc = this._stat("Credit", "Identifie non comptabilise");
    const bd = this._stat("Debit", "Identifie non comptabilise");
    if (bc.nb + bd.nb) {
      tiles.push(`
        <div class="ib-kpi brouillon">
          <div class="lbl">Identifiés non comptabilisés</div>
          <div class="val">${this._money(bc.montant + bd.montant)}</div>
          <div class="sub">${bc.nb + bd.nb} pièce(s) en brouillon — à soumettre</div>
        </div>`);
    }
    const av =
      this._stat("Credit", "A verifier").nb + this._stat("Debit", "A verifier").nb;
    const ig = this._stat("Credit", "Ignore").nb + this._stat("Debit", "Ignore").nb;
    tiles.push(`
      <div class="ib-kpi averifier">
        <div class="lbl">À vérifier</div><div class="val">${av}</div>
        <div class="sub">catégorisés, sans automatisation</div>
      </div>`);
    tiles.push(`
      <div class="ib-kpi">
        <div class="lbl">Ignorés</div><div class="val">${ig}</div>
        <div class="sub">mis à l'écart manuellement</div>
      </div>`);
    // Écarts de paiement au-delà du seuil : ni des frais, ni du bruit — des montants à expliquer.
    const ec = this._data.ecarts || { nb: 0, montant: 0 };
    tiles.push(`
      <div class="ib-kpi ${ec.nb ? "orphelin" : ""}">
        <div class="lbl">Écarts de paiement</div>
        <div class="val">${ec.nb}</div>
        <div class="sub">${
          ec.nb
            ? `${this._money(ec.montant)} — au-delà de ${format_number(
                flt(this._data.seuil_ecart || 5, 3),
                null,
                3
              )}`
            : `aucun au-delà de ${format_number(flt(this._data.seuil_ecart || 5, 3), null, 3)}`
        }</div>
      </div>`);
    this.$root.find('[data-role="kpis"]').html(tiles.join(""));

    const asof = this._data.asof;
    const $al = this.$root.find('[data-role="alert"]');
    if (asof) {
      const jours = frappe.datetime.get_day_diff(frappe.datetime.get_today(), asof);
      if (jours > 4) {
        $al
          .addClass("show")
          .html(
            `Le dernier mouvement du registre date du <b>${frappe.datetime.str_to_user(
              asof
            )}</b> (${jours} jours). Les opérations récentes ne peuvent pas être rapprochées — ` +
              `utilisez « Rafraîchir l'export bancaire ».`
          );
      } else {
        $al.removeClass("show");
      }
    }
  }

  _render_cover() {
    const html = [
      ["Credit", "Encaissements"],
      ["Debit", "Décaissements"],
    ]
      .map(([sens, label]) => {
        const b = this._bucket(sens);
        const total = IB_STATUTS.reduce((s, k) => s + ((b[k] || {}).montant || 0), 0);
        const nb = IB_STATUTS.reduce((s, k) => s + ((b[k] || {}).nb || 0), 0);
        // Le « % identifié » compte aussi les brouillons (la pièce existe), mais le segment
        // reste visuellement distinct : identifié ≠ comptabilisé.
        const ident =
          ((b["Identifie"] || {}).montant || 0) +
          ((b["Identifie non comptabilise"] || {}).montant || 0);
        const pct = total ? Math.round((ident / total) * 100) : 0;
        const seg = (k, cls) => {
          const v = (b[k] || {}).montant || 0;
          const w = total ? (v / total) * 100 : 0;
          return w
            ? `<span class="${cls}" style="width:${w}%" title="${IB_STATUT_LABEL[k]} : ${this._money(
                v
              )}"></span>`
            : "";
        };
        return `
          <div class="ib-cover-item">
            <div class="ib-cover-head">
              <span>${label} <span style="color:var(--text-muted)">— ${nb} mouvements</span></span>
              <b>${pct}% identifié</b>
            </div>
            <div class="ib-bar">
              ${seg("Identifie", "s-identifie")}${seg("Identifie non comptabilise", "s-brouillon")}
              ${seg("Orphelin", "s-orphelin")}
              ${seg("A verifier", "s-averifier")}${seg("Ignore", "s-ignore")}
            </div>
            <div class="ib-legend">
              <i class="s-identifie" style="background:#28a745"></i>identifié
              <i style="background:#20c997"></i>non comptabilisé
              <i style="background:#c0392b"></i>orphelin
              <i style="background:#e0a800"></i>à vérifier
              <i style="background:#9aa0a6"></i>ignoré
            </div>
          </div>`;
      })
      .join("");
    this.$root.find('[data-role="cover"]').html(html);
  }

  _th(field, label, extra) {
    const on = this.state.order_by === field;
    const arrow = on ? (this.state.order_dir === "asc" ? " ▲" : " ▼") : "";
    return `<th class="sortable ${extra || ""}" data-field="${field}">${label}${arrow}</th>`;
  }

  _render_table() {
    const rows = this._data.rows || [];
    if (!rows.length) {
      this.$root
        .find('[data-role="table"]')
        .html('<div class="ib-empty">Aucun mouvement pour ce filtre.</div>');
      return;
    }
    const head = `
      <tr>
        ${this._th("date", "Date")}
        ${this._th("sens", "Sens")}
        ${this._th("operation", "Libellé")}
        ${this._th("reference", "Référence")}
        ${this._th("montant", "Montant", "num")}
        <th class="num" title="Montant trouvé dans ERPNext pour ce mouvement (pièce ou encaissement rattaché)">Comptabilisé</th>
        <th class="num" title="Montant bancaire moins montant comptabilisé">Écart</th>
        ${this._th("categorie", "Catégorie")}
        ${this._th("statut", "Statut")}
        <th>Document</th>
        <th title="Ce que le mouvement a réellement payé : client, facture, TTC, alloué, bordereau/chèque. Se génère par le menu « Générer les règlements ».">Règlement</th>
        <th>Raison</th>
        <th></th>
      </tr>`;
    const body = rows.map((r) => this._row(r)).join("");
    this.$root
      .find('[data-role="table"]')
      .html(`<table class="ib-tbl"><thead>${head}</thead><tbody>${body}</tbody></table>`);
  }

  _row(r) {
    const esc = frappe.utils.escape_html;
    const statut_cls = (r.statut || "").replace(/\s/g, "");
    // Encaissement encore en brouillon (voire avec écarts à résoudre) : badge à côté du lien,
    // en plus du texte de la colonne Raison — demande utilisateur 2026-08-18.
    let doc_badge = "";
    if (/brouillon/i.test(r.raison || "")) {
      const probleme = /écart/i.test(r.raison || "");
      doc_badge = ` <span class="indicator-pill ${probleme ? "red" : "orange"}"
        style="font-size:10px" title="${esc(r.raison)}">${
        probleme ? __("écarts à résoudre") : __("brouillon")
      }</span>`;
    }
    const lien = (dt, nom) =>
      `<a href="/app/${frappe.router.slug(dt)}/${encodeURIComponent(nom)}" data-preview data-doctype="${esc(
        dt
      )}" data-name="${esc(nom)}">${esc(nom)}</a>`;
    // Rattaché à la main : toutes les pièces désignées, pas seulement la première.
    const pieces_manuelles = r.lien_manuel ? this._pieces_du_lien(r.lien_pieces) : [];
    const doc = pieces_manuelles.length
      ? `${pieces_manuelles.map((p) => lien(p.doctype, p.name)).join("<br>")}
         <div><span class="indicator-pill blue" style="font-size:10px" title="${esc(
           r.lien_motif || ""
         )}">🔗 ${__("à la main")}</span></div>${doc_badge}`
      : r.document_name
      ? `${lien(r.document_type, r.document_name)}${doc_badge}`
      : r.document_type
      ? `<span style="color:var(--text-muted)">${esc(r.document_type)}</span>${doc_badge}`
      : "";
    const groupe = ib_carte_annulee(r)
      ? `<div style="display:flex;margin-top:6px"><span class="indicator-pill ${r.statut === "Identifie" ? "green" : "orange"}">${__("Paiement annulé")}</span></div>`
      : r.groupe
      ? `<div class="ib-groupe" data-groupe="${esc(r.groupe)}">${esc(r.groupe)}</div>`
      : "";
    return `
      <tr class="${r.ignore_manuel ? "ib-ignored" : ""}">
        <td>${r.date ? frappe.datetime.str_to_user(r.date) : ""}</td>
        <td><span class="ib-badge ${esc(r.sens)}">${esc(r.sens || "")}</span></td>
        <td class="op">${esc(r.operation || "")}${groupe}</td>
        <td>${esc(r.reference || "")}</td>
        <td class="num">${this._money(r.montant)}</td>
        <td class="num">${
      flt(r.montant_document) ? this._money(r.montant_document) : ""
    }</td>
        <td class="num">${this._ecart_cell(r)}</td>
        <td>${esc(r.categorie || "")}${
      r.regle ? `<div style="font-size:11px;color:var(--text-muted)">${esc(r.regle)}</div>` : ""
    }</td>
        <td><span class="ib-badge ${statut_cls}">${esc(
      IB_STATUT_LABEL[r.statut] || r.statut || ""
    )}</span></td>
        <td>${doc}</td>
        <td class="raison" style="white-space:pre-line;font-size:11px;max-width:260px">${esc(
      r.reglement || ""
    )}</td>
        <td class="raison">${this._raison_cell(r)}</td>
        <td>${this._actions_cell(r)}</td>
      </tr>`;
  }

  /* Chèque revenu impayé : au lieu d'une phrase noyée dans la colonne, une pastille rouge et le
     détail en évidence — n° du chèque, client, montant. C'est ce qu'on lit avant d'appeler le
     client (demande utilisateur 17/09/2026). Le serveur compose déjà la phrase (classify
     `_texte_impaye`) ; ici on la met en scène. */
  _raison_cell(r) {
    const esc = frappe.utils.escape_html;
    const texte = r.raison || r.ignore_motif || "";
    if (r.arbitrage_cb) {
      const a = r.arbitrage_cb;
      if (a.decision === "invalide") return esc(texte);
      const choix = a.decision === "separer" ? __("Lignes séparées") : __("Annulation confirmée");
      const date = a.le ? frappe.datetime.str_to_user(a.le.split(".")[0]) : "";
      return `${esc(texte)}<div class="text-muted">${choix} · ${esc(a.par || "")} · ${esc(date)}<br>${esc(a.motif || "")}</div>`;
    }
    if (!/impay/i.test(texte)) return esc(texte);
    // « … : chèque 4000608 de CFP (3800.982) revenu impayé, … » → tête + détail
    const coupe = texte.search(/chèque\s|pièce\s/i);
    const tete = coupe > 0 ? texte.slice(0, coupe).replace(/[\s:;—-]+$/, "") : "";
    const detail = coupe > 0 ? texte.slice(coupe) : texte;
    return `<span class="ib-impaye">
      <span class="indicator-pill red" style="font-size:10px">${__("impayé")}</span>
      ${tete ? `<span class="ib-impaye-suite">${esc(tete)}</span>` : ""}
      <span class="ib-impaye-chq">${esc(detail)}</span>
    </span>`;
  }

  /* Écart de paiement. Sous le seuil, il correspond aux frais bancaires prélevés à la source :
     on l'affiche en discret. Au-dessus, c'est une anomalie de saisie — écart négatif : la pièce
     porte plus que ce que la banque a versé (doublon, chèque impayé) ; positif : la banque a
     crédité plus que ce qui est saisi (encaissement manquant). */
  _ecart_cell(r) {
    const e = flt(r.ecart || 0, 3);
    if (!e) return "";
    const seuil = flt(this.seuil_ecart || 5, 3);
    const alerte = Math.abs(e) > seuil;
    const signe = e > 0 ? "+" : "";
    const titre = alerte
      ? `Écart de ${signe}${format_number(e, null, 3)} — banque ${format_number(
          flt(r.montant, 3),
          null,
          3
        )}, comptabilisé ${format_number(flt(r.montant_document, 3), null, 3)}`
      : "Écart inférieur au seuil : frais bancaires présumés";
    return `<span class="ib-ecart ${alerte ? "alerte" : "mineur"}" title="${frappe.utils.escape_html(
      titre
    )}">${alerte ? "⚠ " : ""}${signe}${format_number(e, null, 3)}</span>`;
  }

  /** La ligne la plus grosse de son groupe (débit maximal ; à égalité, la première clé). */
  _est_tete_lc(r) {
    if (!r.groupe) return true;
    const rows = ((this._data && this._data.rows) || []).filter((x) => x.groupe === r.groupe);
    if (!rows.length) return true;
    const tete = rows.reduce((a, x) => (flt(x.debit) > flt(a.debit) || (flt(x.debit) === flt(a.debit) && x.cle < a.cle)) ? x : a, rows[0]);
    return tete.cle === r.cle;
  }

  _taille_groupe(r) {
    return r.groupe ? ((this._data && this._data.rows) || []).filter((x) => x.groupe === r.groupe).length : 1;
  }

  _actions_cell(r) {
    const esc = frappe.utils.escape_html;
    const b = [];
    if (!r.ignore_manuel && (r.arbitrage_cb || {}).decision === "invalide") {
      if (!frappe.user.has_role("System Manager") && !frappe.user.has_role("Accounts Manager")) return "";
      return `<div class="ib-act"><button data-arbitrer-cb="${esc(r.cle)}" data-decision="effacer">${__("Effacer la décision")}</button></div>`;
    }
    if (!r.ignore_manuel && r.autre_cb) {
      const decision = (r.arbitrage_cb || {}).decision;
      if (decision === "separer" || r.statut === "A verifier") {
        for (const choix of r.choix_cb || []) {
          const libelle = r.choix_cb.length > 1
            ? `Réunir avec le débit du ${frappe.datetime.str_to_user(choix.date)} · ${choix.cle}`
            : __("Confirmer l’annulation");
          b.push(`<button data-arbitrer-cb="${esc(r.cle)}" data-decision="confirmer" data-autre="${esc(choix.cle)}">${esc(libelle)}</button>`);
        }
      }
      if (decision !== "separer") {
        b.push(`<button data-arbitrer-cb="${esc(r.cle)}" data-decision="separer">${__("Séparer les lignes")}</button>`);
      }
    }
    if (ib_carte_annulee(r) && !r.ignore_manuel) {
      if (r.lien_manuel && !this._autre_banque()) {
        b.push(`<button data-detacher="${esc(r.cle)}">${__("Détacher")}</button>`);
      }
      return `<div class="ib-act">${b.join("")}</div>`;
    }
    if (!r.ignore_manuel && (r.ordre_traite || r.regle === "traite_emise")) {
      return `<div class="ib-act"><button data-detacher="${esc(r.cle)}" data-traite>${__("Détacher")}</button></div>`;
    }
    if (this._autre_banque()) {
      if (r.sens === "Debit" && !r.lien_manuel && !r.ignore_manuel && !r.document_name
          && ["Orphelin", "A verifier"].includes(r.statut)) {
        b.push(`<button data-rattacher="${esc(r.cle)}" title="${__("Choisir une traite émise sur la BIAT")}">🔗 Rattacher</button>`);
      }
      // Remise de chèques pas encore encaissée : on peut désigner ses chèques à la main, sans bordereau.
      if (r.regle === "enc_cheque" && !r.ignore_manuel && ["Orphelin", "A verifier"].includes(r.statut)) {
        b.push(`<button data-remise-biat="${esc(r.cle)}" title="${__("Désigner les chèques de cette remise : l'encaissement est créé et soumis")}">Encaisser sans bordereau</button>`);
      }
      // Remise carte créditée mais pas comptabilisée (une transaction sans paiement au bon montant) : la ligne
      // mène à SA remise, où l'écart s'accepte — le bouton n'était que dans la fenêtre « cartes », introuvable
      // depuis le tableau (retour du 20/11/2026).
      if (r.regle === "remise_tpe" && r.statut === "Identifie non comptabilise" && !r.ignore_manuel && r.document_name) {
        b.push(`<button data-ecart-carte="${esc(r.document_name)}" style="font-weight:600"
                 title="${__("Ouvrir cette remise : voir la transaction en cause et accepter l’écart")}">Accepter l’écart</button>`);
      }
      b.push(r.ignore_manuel ? `<button data-reactiver="${esc(r.cle)}">Réactiver</button>`
        : `<button data-ignorer="${esc(r.cle)}">Ignorer</button>`);
      return `<div class="ib-act">${b.join("")}</div>`;
    }
    // ↩ Défaire un arbitrage (30/10/2026) : virement porté par un encaissement (bouton « Dette
    // client » ou flux automatique), ou écart reporté en crédit fournisseur.
    // Frais de LC : UN bouton par opération, sur sa ligne la plus grosse (demande utilisateur
    // 30/10/2026) — il traite les six lignes du groupe (commissions + TVA).
    const lc_tete = r.categorie === "frais_lc" && this._est_tete_lc(r);
    const defaisable = !r.ignore_manuel && (
      (r.statut === "Identifie" && r.document_type === "Encaissement Paiement" && r.regle === "vir_client")
      || (r.lien_manuel && (r.lien_motif || "").includes("crédit fournisseur"))
      || (lc_tete && r.statut === "Identifie" && r.document_type === "Journal Entry"));
    if (defaisable) {
      b.push(`<button data-defaire="${esc(r.cle)}" title="${esc(
        __("Remettre les pièces en l'état : le mouvement redevient ce qu'il était avant l'arbitrage")
      )}">↩ Défaire</button>`);
    }
    if (r.ignore_manuel) {
      b.push(`<button data-reactiver="${esc(r.cle)}">Réactiver</button>`);
    } else if (r.lien_manuel) {
      b.push(`<button data-rattacher="${esc(r.cle)}">🔗 Modifier</button>`);
      b.push(`<button data-detacher="${esc(r.cle)}">Détacher</button>`);
    } else {
      if (r.regle === "remise_tpe" && r.statut === "A verifier") {
        b.push(`<button data-ecart-carte="${esc(r.cle)}">${__("Vérifier la remise")}</button>`);
      }
      // Bordereau crédité plus que l'encaissement ne porte : un chèque déposé jamais inscrit
      // (30/10/2026). Le bouton l'inscrit dans un encaissement soumis sur ce bordereau.
      if (r.statut === "A verifier" && r.sens === "Credit" && (r.raison || "").includes("bordereau ")
          && (r.raison || "").includes("il manque")) {
        b.push(`<button data-completer="${esc(r.cle)}" title="${esc(
          __("Inscrire le chèque manquant dans un encaissement sur ce bordereau")
        )}">➕ Compléter le bordereau</button>`);
      }
      if (r.categorie === "frais_lc") {
        // Frais de lettre de crédit : affectés à la main à un fournisseur (30/10/2026), depuis
        // la ligne la plus grosse de l'opération seulement.
        if (lc_tete && r.statut !== "Identifie") {
          b.push(`<button data-frais-lc="${esc(r.cle)}" title="${esc(
            __("Choisir le fournisseur : écriture Frais de LC + TVA déductible pour toute l'opération ({0} lignes)", [this._taille_groupe(r)])
          )}">🏭 Affecter à un fournisseur (LC)</button>`);
        }
      }
      // Mouvement que rien n'identifie (10/12/2026), reçu (déblocages de provision) ou payé (acompte sur
      // financement) : l'opérateur choisit la contrepartie, l'écriture banque / compte est créée, validée, et
      // cite la référence bancaire. Il remplace l'ancien bouton des dépenses récurrentes, qui en créait le
      // brouillon sans rien montrer (un virement fournisseur de 1 700 y devenait un salaire de 1 700) : la
      // fenêtre montre la dépense qui revendique le débit et garde son brouillon à un clic. Une ligne d'une
      // échéance à plusieurs lignes (principal, profit, TVA…) n'a pas le bouton : l'écriture porte le groupe.
      if (ib_sans_piece(r) && !(String(r.groupe || "").startsWith("echeance-") && this._taille_groupe(r) > 1)) {
        b.push(`<button data-sans-piece="${esc(r.cle)}" title="${esc(
          __("Choisir le compte en face : l'écriture banque / compte est créée, validée, et rattachée à ce mouvement")
        )}">✍️ Créer l'écriture</button>`);
      }
      // Dépense saisie sur l'autre banque (16/12/2026) : une pièce de l'autre banque a le montant de ce débit et
      // n'est jamais sortie de sa banque. Le bouton déplace son paiement ici par une écriture de correction.
      if (r.statut === "A verifier" && r.sens === "Debit" && r.document_name
          && String(r.raison || "").startsWith("Saisie sur l’autre banque ?")) {
        b.push(`<button data-basculer="${esc(r.cle)}" data-piece="${esc(r.document_name)}" title="${esc(
          __("C'est bien cette dépense : déplacer son paiement sur cette banque (la dépense reste intacte)")
        )}">🔁 Basculer</button>`);
      }
      // Virement client reçu que le libellé ne permet pas d'identifier : l'opérateur désigne la
      // dette qu'il solde, l'encaissement est construit et soumis (30/10/2026).
      if (r.statut === "Orphelin" && r.sens === "Credit" && r.regle === "vir_client") {
        b.push(`<button data-dette-client="${esc(r.cle)}" title="${esc(
          __("Désigner la dette client que ce virement solde : l'encaissement est créé et soumis")
        )}">💳 Dette client</button>`);
      }
      // La banque a débité MOINS que l'écriture (erreur de saisie bancaire) : le manque part en
      // crédit fournisseur, le mouvement est rattaché à l'écriture et à son correctif (30/10/2026).
      if (r.statut === "Identifie" && r.sens === "Debit" && r.document_type === "Journal Entry"
          && flt(r.ecart || 0, 3) < -ib_tolerance(r.montant)) {
        b.push(`<button data-credit-fournisseur="${esc(r.cle)}" title="${esc(
          __("La banque a débité moins que l'écriture : reporter le manque en crédit fournisseur")
        )}">↪ Écart → crédit fournisseur</button>`);
      }
      if (r.statut !== "Identifie" && r.statut !== "Ignore") {
        b.push(`<button data-rattacher="${esc(r.cle)}" title="${esc(
          __("Désigner vous-même la ou les pièces ERPNext de ce mouvement")
        )}">🔗 Rattacher</button>`);
      }
      b.push(`<button data-ignorer="${esc(r.cle)}">Ignorer</button>`);
    }
    return `<div class="ib-act">${b.join("")}</div>`;
  }

  _render_foot() {
    const s = this.state;
    const from = this._total ? s.start + 1 : 0;
    const to = Math.min(s.start + s.page_length, this._total);
    // La periode couverte est affichee en clair : c'est ce qui manquait pour reperer d'un coup
    // d'oeil qu'un filtre ou un import tronquait la vue.
    const asof = this._data.asof
      ? ` — registre jusqu'au ${frappe.datetime.str_to_user(this._data.asof)}`
      : "";
    this.$root
      .find('[data-role="count"]')
      .text(`${from}–${to} sur ${this._total} mouvements${asof}`);
    this.$root.find('[data-role="page"]').text("");
    this.$root.find('[data-action="prev"]').prop("disabled", s.start === 0);
    this.$root
      .find('[data-action="next"]')
      .prop("disabled", s.start + s.page_length >= this._total);
  }

  // ------------------------------------------------------------------ actions

  /** Génère et fige la colonne Règlement (client · facture · TTC · alloué · bordereau/chèque)
      pour tous les mouvements de la période filtrée — même logique que l'onglet Banque de la
      Facturation mensuelle, mais persistée sur le registre. */
  async _reglements() {
    const f = this._filters();
    const r = await frappe.call({
      method: this._m("generer_descriptions"),
      args: { date_from: f.date_from || null, date_to: f.date_to || null },
      freeze: true,
      freeze_message: __("Description des règlements…"),
    });
    const m = r.message || {};
    frappe.show_alert({
      message: __("{0} mouvement(s), {1} décrits, {2} mis à jour", [
        m.mouvements || 0,
        m.decrits || 0,
        m.maj || 0,
      ]),
      indicator: "green",
    });
    this.load();
  }

  // Le même dialogue que Relance et la caisse (customization_app, chargé partout dans le Desk) :
  // le client a repris son chèque impayé en espèces, redépôt, nouveau chèque, traite, virement,
  // carte… ou la créance est abandonnée. Un redépôt / nouveau chèque / traite apparaît ensuite
  // ici via « Encaissements » (bordereau) ; virement et carte sont identifiés par leur libellé.
  _regulariser_impaye() {
    const dialogue = window.customization_app && customization_app.encaisser_impaye;
    if (!dialogue) {
      frappe.msgprint(__("Le dialogue de régularisation (customization_app) n'est pas chargé sur ce site."));
      return;
    }
    dialogue({ on_success: () => this.load() });
  }

  // Un débit « Cheque repris » sort le chèque de la banque : son paiement bascule sur
  // « Chèques sans provision », où la relance client le voit. Le n° ET le montant doivent
  // concorder ; les cas douteux sont listés sans rien écrire (cf. encaissement/impayes.py).
  async _impayes() {
    const apercu = await frappe.call({
      method: "bank_retenue_sync.orchestrator.run_impayes",
      args: { insert: 0 },
      freeze: true,
      freeze_message: __("Recherche des chèques impayés…"),
    });
    const lignes = apercu.message || [];
    const a_faire = lignes.filter((l) => l.status === "a basculer");
    const douteux = lignes.filter((l) => l.status !== "a basculer");
    if (!lignes.length) {
      frappe.msgprint({ title: __("Chèques impayés"), indicator: "green",
        message: __("Aucun chèque revenu impayé à traiter.") });
      return;
    }
    const esc = frappe.utils.escape_html;
    const tableau = (rows, avec_piece) => `
      <table class="table table-bordered" style="font-size:12px">
        <thead><tr><th>${__("Date")}</th><th>${__("N° chèque")}</th>
                   <th style="text-align:right">${__("Montant")}</th>
                   <th>${avec_piece ? __("Paiement") : __("Motif")}</th></tr></thead>
        <tbody>${rows.map((l) => `<tr><td>${esc(l.date)}</td><td>${esc(l.numero || "—")}</td>
            <td style="text-align:right">${format_currency(l.montant, "TND")}</td>
            <td>${esc(avec_piece ? `${l.ancien} — ${l.party || ""}` : (l.raison || l.error || ""))}</td></tr>`).join("")}
        </tbody></table>`;
    const corps = `
      ${a_faire.length ? `<p>${__("{0} chèque(s) à basculer sur « Chèques sans provision » :", [a_faire.length])}</p>${tableau(a_faire, true)}` : ""}
      ${douteux.length ? `<p class="text-muted">${__("{0} rejet(s) non tranché(s) — rien ne sera écrit :", [douteux.length])}</p>${tableau(douteux, false)}` : ""}`;
    const d = new frappe.ui.Dialog({
      title: __("Chèques revenus impayés"),
      size: "large",
      fields: [{ fieldtype: "HTML", fieldname: "corps", options: corps }],
      primary_action_label: a_faire.length ? __("Basculer {0} chèque(s)", [a_faire.length]) : __("Fermer"),
      primary_action: async () => {
        d.hide();
        if (!a_faire.length) return;
        const r = await frappe.call({
          method: "bank_retenue_sync.orchestrator.run_impayes",
          args: { insert: 1 },
          freeze: true,
          freeze_message: __("Bascule des chèques impayés…"),
        });
        const faits = (r.message || []).filter((l) => l.status === "bascule");
        frappe.show_alert({
          message: __("{0} chèque(s) impayé(s) basculé(s) — visibles dans Relance Paiements Clients.",
            [faits.length]),
          indicator: faits.length ? "orange" : "green",
        }, 8);
        this.load();
      },
    });
    d.show();
  }

  async _reclassifier() {
    const f = this._filters();
    const r = await frappe.call({
      method: this._m("reclassifier"),
      args: { date_from: f.date_from || null, date_to: f.date_to || null, banque: this._banque() },
      freeze: true,
      freeze_message: __("Reclassification…"),
    });
    const m = r.message || {};
    const enc = ((m.encaissements || {}).encaisses || []).filter((e) => e.soumis).length;
    frappe.show_alert({
      message: __("{0} mouvements reclassés, {1} laissés en l'état (arbitrage manuel)", [
        m.maj || 0,
        m.ignores || 0,
      ]) + (enc ? " · " + __("{0} remise(s) encaissée(s)", [enc]) : ""),
      indicator: "green",
    });
    this.load();
    this._load_solde();
    this._load_solde_biat();
  }

  async _rafraichir() {
    frappe.confirm(
      __("Un nouveau relevé {0} va être demandé au robot. L'opération dure plusieurs minutes. Continuer ?",
         [this._banque()]),
      async () => {
        const r = await frappe.call({
          method: this._m("rafraichir"),
          args: { banque: this._banque() },
          freeze: true,
          freeze_message: __("Export bancaire en cours, cela peut prendre plusieurs minutes…"),
        });
        const m = r.message || {};
        if (m.erreur) {
          frappe.msgprint({
            title: __("Export indisponible"),
            message: __(
              "Le service bancaire n'a pas répondu : {0}<br><br>Le registre existant reste exploitable.",
              [frappe.utils.escape_html(m.erreur)]
            ),
            indicator: "orange",
          });
        } else {
          frappe.show_alert({
            message: __("{0} nouveaux mouvements, {1} déjà connus", [m.crees || 0, m.revus || 0]),
            indicator: "green",
          });
        }
        this.load();
      }
    );
  }

  _arbitrer_cb(cle, decision, autre) {
    const ligne = this._data.rows.find((r) => r.cle === cle);
    const effacer = decision === "effacer";
    if (!ligne || (effacer ? (ligne.arbitrage_cb || {}).decision !== "invalide" : !ligne.autre_cb)) return;
    const confirmer = decision === "confirmer";
    const choix = (ligne.choix_cb || []).find((c) => c.cle === (autre || ligne.autre_cb));
    if (confirmer && !choix) return;
    const esc = frappe.utils.escape_html;
    const titre = effacer ? __("Effacer la décision") : confirmer ? __("Confirmer l’annulation") : __("Séparer les lignes");
    const effet = effacer
      ? __("La décision illisible de cette ligne sera effacée. Les mouvements de même référence seront réexaminés.")
      : confirmer
      ? __("Le débit et le crédit se compensent. Toute pièce déjà rattachée reste à contrôler séparément.")
      : __("Le débit et le crédit seront traités séparément, même au prochain import.");
    const d = new frappe.ui.Dialog({
      title: titre,
      fields: [
        { fieldtype: "HTML", options: `<p><b>${esc(ligne.reference)} · ${this._money(ligne.montant)}</b></p>
          ${confirmer ? `<p>Autre ligne du ${esc(frappe.datetime.str_to_user(choix.date))} · ${esc(choix.operation)} · ${esc(choix.cle)}</p>
            <p>Pièces à contrôler séparément · <b>${esc(choix.pieces.join(", ") || "Aucune")}</b></p>` : ""}
          <p>${esc(ligne.raison || "")}</p><p>${effet} ${__("Aucune écriture ni aucun lien ne sera modifié.")}</p>` },
        { fieldname: "motif", fieldtype: "Small Text", label: __("Motif de la décision"), reqd: 1 },
      ],
      primary_action_label: titre,
      primary_action: async ({ motif }) => {
        const args = effacer ? { cle, motif } : { cle, autre: ligne.autre_cb, decision, motif, precedent: (ligne.arbitrage_cb || {}).le || "" };
        if (confirmer) Object.assign(args, {
          autre: choix.cle, precedent_autre: choix.precedent, pieces_vues: JSON.stringify(choix.pieces),
        });
        d.hide();
        try {
          await frappe.call({ method: this._m(effacer ? "effacer_decision_cb" : "arbitrer_annulation_cb"), type: "POST", freeze: true, args });
        } catch { /* Frappe affiche déjà le motif du refus, notamment en HTTP 417. */ }
        await this.load();
        if (this._autre_banque()) await this._load_solde_biat();
        else await this._load_solde();
      },
    });
    d.show();
  }

  _ignorer(cle) {
    const d = new frappe.ui.Dialog({
      title: __("Mettre ce mouvement à l'écart"),
      fields: [
        {
          fieldname: "motif",
          fieldtype: "Small Text",
          label: __("Motif"),
          reqd: 1,
          description: __(
            "Ce mouvement ne sera plus signalé comme restant à traiter. La reclassification ne repassera jamais dessus."
          ),
        },
      ],
      primary_action_label: __("Ignorer"),
      primary_action: async (v) => {
        d.hide();
        await frappe.call({
          method: this._m("ignorer"),
          args: { cles: JSON.stringify([cle]), motif: v.motif },
          freeze: true,
        });
        this.load();
      },
    });
    d.show();
  }

  _pieces_du_lien(valeur) {
    try {
      const l = typeof valeur === "string" ? JSON.parse(valeur || "[]") : valeur || [];
      return Array.isArray(l) ? l.filter((p) => p && p.doctype && p.name) : [];
    } catch (e) {
      return [];
    }
  }

  /** Rattacher un mouvement à une ou plusieurs pièces (écritures, paiements) : suggestions du
      même sens à ± 10 jours — celles qui citent la référence d'abord —, ou toute autre pièce
      choisie à la main ; le total est comparé au mouvement en direct. Comme « Ignorer », c'est
      un arbitrage humain que la reclassification respecte. */
  /** ➕ Compléter le bordereau : les chèques en portefeuille (montant manquant en tête), cochés,
      partent dans un Encaissement Paiement soumis sur le bordereau du mouvement. */
  async _completer_bordereau(cle) {
    const esc = frappe.utils.escape_html;
    const r = await frappe.call({ method: this._m("cheques_manquants"), args: { cle }, freeze: true });
    const m = r.message || {};
    const mv = m.mouvement || {};
    const cheques = m.cheques || [];
    const choisis = new Map(cheques.filter((c) => c.exact).slice(0, 1).map((c) => [c.name, c]));
    const money = (v) => format_number(flt(v || 0, 3), null, 3);
    const d = new frappe.ui.Dialog({
      title: __("Compléter le bordereau {0}", [mv.bon || ""]),
      size: "large",
      fields: [
        { fieldtype: "HTML", fieldname: "entete" },
        { fieldtype: "HTML", fieldname: "liste" },
        { fieldtype: "HTML", fieldname: "total" },
        { fieldtype: "Small Text", fieldname: "motif", label: __("Précision (facultatif)") },
        { fieldtype: "HTML", fieldname: "erreur" },
      ],
      primary_action_label: __("Inscrire dans un encaissement"),
      primary_action: async (v) => {
        if (!choisis.size) {
          d.fields_dict.erreur.$wrapper.html(`<div style="color:var(--red-600);font-weight:600">${__("Cochez au moins un chèque.")}</div>`);
          return;
        }
        const res = await frappe.call({
          method: this._m("completer_bordereau"),
          args: { cle, paiements: JSON.stringify([...choisis.keys()]), motif: v.motif || "" },
          freeze: true, freeze_message: __("Encaissement et reclassement…"),
        });
        const x = res.message || {};
        d.hide();
        frappe.show_alert({
          message: __("Encaissement {0} soumis : {1} — mouvement {2}", [x.encaissement, money(x.total), IB_STATUT_LABEL[x.statut] || x.statut]),
          indicator: x.statut === "Identifie" ? "green" : "orange",
        }, 10);
        this.load();
      },
    });
    d.fields_dict.entete.$wrapper.html(`
      <div class="ib-rat-mvt"><b>${esc(frappe.datetime.str_to_user(mv.date))}</b> · ${esc(mv.operation || "")}
        · ${__("encaissement")} ${esc(mv.encaissement || "—")} · ${__("il manque")} <b>${money(mv.manque)}</b></div>
      <div class="text-muted" style="font-size:12px;margin:4px 0 8px">${__("Chèques encore en portefeuille (« Chèques - A&S ») ; ceux du montant manquant sont en tête et pré-cochés.")}</div>`);
    const rendre_total = () => {
      const total = [...choisis.values()].reduce((a, p) => a + flt(p.montant || 0, 3), 0);
      const ecart = flt(flt(mv.manque, 3) - total, 3);
      d.fields_dict.total.$wrapper.html(`<div class="ib-rat-total" style="color:${!choisis.size ? "var(--text-muted)" : Math.abs(ecart) < 0.0005 ? "var(--green-600)" : "var(--red-600)"}">
        ${__("Sélection")} : <b>${money(total)}</b> · ${__("manque")} <b>${money(mv.manque)}</b> · ${__("écart")} <b>${money(ecart)}</b>${choisis.size && Math.abs(ecart) < 0.0005 ? " ✅" : ""}</div>`);
    };
    d.fields_dict.liste.$wrapper.html(cheques.length ? `
      <div class="ib-rat-wrap"><table class="ib-rat">
        <thead><tr><th></th><th>${__("Client")}</th><th>${__("N° chèque")}</th><th>${__("Paiement")}</th><th>${__("Date")}</th><th class="num">${__("Montant")}</th></tr></thead>
        <tbody>${cheques.map((c) => `<tr class="${choisis.has(c.name) ? "ib-rat-on" : ""}">
          <td><input type="checkbox" data-cheque="${esc(c.name)}" ${choisis.has(c.name) ? "checked" : ""}></td>
          <td>${c.exact ? "⭐ " : ""}${esc(c.client || "")}</td><td>${esc(c.n_cheque || "")}</td>
          <td><a href="/app/payment-entry/${encodeURIComponent(c.name)}" target="_blank">${esc(c.name)}</a></td>
          <td>${c.date ? esc(frappe.datetime.str_to_user(c.date)) : ""}</td><td class="num">${money(c.montant)}</td></tr>`).join("")}
        </tbody></table></div>` : `<div class="text-muted">${__("Aucun chèque en portefeuille.")}</div>`);
    d.fields_dict.liste.$wrapper.find("[data-cheque]").on("change", (e) => {
      const nom = $(e.currentTarget).attr("data-cheque");
      if (e.currentTarget.checked) choisis.set(nom, cheques.find((x) => x.name === nom)); else choisis.delete(nom);
      $(e.currentTarget).closest("tr").toggleClass("ib-rat-on", e.currentTarget.checked);
      rendre_total();
    });
    rendre_total();
    d.show();
  }

  /** 🔁 Dépense saisie sur l'autre banque (16/12/2026) : confirmation qui montre la pièce, le montant et les deux
      banques, puis l'écriture de correction est créée par le serveur et les deux banques sont reclassées. */
  _basculer(cle, piece) {
    const esc = frappe.utils.escape_html;
    const r = ((this._data || {}).rows || []).find((x) => x.cle === cle) || {};
    const ici = this._banque() || "cette banque";
    const money = (v) => format_number(flt(v || 0, 3), null, 3);
    frappe.confirm(
      __("La dépense {0} a été saisie sur l'autre banque, mais les {1} sont sortis de {2} le {3}.<br><br>"
        + "Une écriture de correction déplace son paiement sur {2}. La dépense elle-même ne change pas.<br><br>"
        + "C'est bien elle ?",
        [`<a href="/app/${frappe.router.slug(r.document_type || "Journal Entry")}/${encodeURIComponent(piece)}" target="_blank">${esc(piece)}</a>`,
         `<b>${money(r.montant)}</b>`, `<b>${esc(ici)}</b>`, esc(r.date ? frappe.datetime.str_to_user(r.date) : "?")]),
      async () => {
        const res = await frappe.call({ method: this._m("basculer_banque"), args: { cle, piece }, freeze: true,
          freeze_message: __("Correction et reclassement…") });
        const y = res.message || {};
        frappe.show_alert({
          message: __("Écriture {0} : paiement de {1} déplacé de {2} vers {3} — mouvement {4}.",
            [`<a href="/app/journal-entry/${encodeURIComponent(y.je)}" target="_blank">${esc(y.je)}</a>`,
             esc(y.piece), esc(y.de), esc(y.vers), IB_STATUT_LABEL[y.statut] || y.statut]),
          indicator: y.statut === "Identifie" ? "green" : "orange",
        }, 12);
        this.load();
        this._load_solde();
      });
  }

  /** 💼 Avances payées dont la facture n'est pas arrivée (30/12/2026) : une ligne, rien quand il n'y en a pas. */
  async _load_avances() {
    const $b = this.$root.find('[data-role="avances"]');
    let x = {};
    try { x = (await frappe.call({ method: this._m("avances_en_attente") })).message || {}; }
    catch (e) { $b.hide(); return; }
    this._avances = x;
    const liste = x.avances || [];
    if (!liste.length) { $b.hide().empty(); return; }
    const esc = frappe.utils.escape_html;
    const noms = [...new Set(liste.map((a) => a.beneficiaire || a.ecriture))];
    $b.html(`<span>💼 ${liste.length > 1 ? __("{0} avances attendent leur facture", [liste.length]) : __("Une avance attend sa facture")} :
        <b>${format_number(flt(x.total, 3), null, 3)}</b> <span class="text-muted">${esc(noms.slice(0, 4).join(", "))}${noms.length > 4 ? "…" : ""}</span></span>
      <button class="btn btn-xs btn-default" data-action="facture-avance">${__("La facture est arrivée")}</button>`).css("display", "flex");
  }

  /** La facture d'une avance : charge et TVA, moins la retenue, moins l'avance ; le reste attend son paiement. */
  _facture_avance() {
    const x = this._avances || {};
    const liste = x.avances || [];
    if (!liste.length) return;
    const esc = frappe.utils.escape_html;
    const money = (v) => format_number(flt(v || 0, 3), null, 3);
    const cle_nom = (a) => (a.beneficiaire || "").trim().replace(/\s+/g, " ").toLowerCase();
    let choix = new Set(liste.filter((a) => cle_nom(a) === cle_nom(liste[0])).map((a) => a.ecriture));
    const d = new frappe.ui.Dialog({
      title: __("La facture de l'avance est arrivée"),
      fields: [
        { fieldtype: "HTML", fieldname: "liste" },
        { fieldtype: "Data", fieldname: "numero", label: __("N° de la facture"), reqd: 1 },
        { fieldtype: "Date", fieldname: "date", label: __("Date de la facture"), reqd: 1 },
        { fieldtype: "Link", fieldname: "compte", options: "Account", reqd: 1, label: __("Compte de charge"),
          default: x.charge_par_defaut, get_query: () => ({ filters: { is_group: 0, disabled: 0, root_type: "Expense" } }) },
        { fieldtype: "Column Break" },
        { fieldtype: "Float", fieldname: "ttc", label: __("Montant TTC (timbre compris)"), reqd: 1, precision: 3, onchange: () => maj() },
        { fieldtype: "Float", fieldname: "tva", label: __("Dont TVA"), precision: 3, onchange: () => maj() },
        { fieldtype: "Float", fieldname: "retenue", label: __("Retenue à la source"), precision: 3, onchange: () => maj(),
          description: __("0 s'il n'y en a pas. Le certificat TEJ se fait à part.") },
        { fieldtype: "Section Break" },
        { fieldtype: "HTML", fieldname: "resultat" },
      ],
      primary_action_label: __("Enregistrer la facture"),
      primary_action: async (v) => {
        if (!choix.size) { frappe.msgprint(__("Cochez l'avance que cette facture solde.")); return; }
        const r = await frappe.call({
          method: this._m("imputer_avance"), freeze: true,
          args: { ecritures: [...choix], numero: v.numero, date: v.date, ttc: v.ttc, tva: v.tva || 0, retenue: v.retenue || 0, compte_charge: v.compte },
        });
        const y = r.message || {};
        d.hide();
        frappe.show_alert({ message: __("Facture enregistrée ({0}). {1}", [
          `<a href="/app/journal-entry/${encodeURIComponent(y.ecriture)}" target="_blank">${esc(y.ecriture)}</a>`,
          y.reste_a_payer ? __("Reste à payer : {0}.", [money(y.reste_a_payer)]) : __("Rien ne reste à payer.")]), indicator: "green" }, 12);
        this._load_avances();
      },
    });
    const maj = () => {
      const v = d.get_values(true) || {};
      const net = flt(flt(v.ttc) - flt(v.retenue), 3);
      const dispo = flt(liste.filter((a) => choix.has(a.ecriture)).reduce((t, a) => t + flt(a.reste), 0), 3);
      const deduit = Math.max(0, Math.min(net, dispo));
      const ligne = (l, m, fort) => `<tr><td>${fort ? `<b>${l}</b>` : l}</td><td class="num">${fort ? `<b>${money(m)}</b>` : money(m)}</td></tr>`;
      d.fields_dict.resultat.$wrapper.html(flt(v.ttc) > 0 ? `<table class="ib-rat"><tbody>
          ${ligne(__("À payer pour cette facture"), net)}${ligne(__("Avance déduite"), -deduit)}
          ${ligne(__("Reste à payer"), flt(net - deduit, 3), true)}
          ${dispo - deduit > 0.0005 ? ligne(__("Avance encore disponible"), flt(dispo - deduit, 3)) : ""}</tbody></table>
        ${net - deduit > 0.0005 ? `<div class="text-muted" style="font-size:12px;margin-top:4px">${__(
          "Le reste attend dans « {0} » : quand vous le virerez, choisissez ce compte dans « ✍️ Créer l'écriture ».", [esc(x.compte_reste)])}</div>` : ""}` : "");
    };
    const dessiner = () => {
      const nom = choix.size ? cle_nom(liste.find((a) => choix.has(a.ecriture))) : null;
      d.fields_dict.liste.$wrapper.html(`<table class="ib-rat"><tbody>${liste.map((a) => {
        const autre = nom !== null && cle_nom(a) !== nom;
        return `<tr><td style="width:26px"><input type="checkbox" data-avance="${esc(a.ecriture)}" ${choix.has(a.ecriture) ? "checked" : ""}></td>
          <td${autre ? ' class="text-muted"' : ""}><b>${esc(a.beneficiaire || "")}</b><div class="text-muted">${esc(frappe.datetime.str_to_user(a.date))} · ${esc(a.ecriture)}</div></td>
          <td class="num">${money(a.reste)}${flt(a.reste) < flt(a.montant) ? `<div class="text-muted">${__("sur {0}", [money(a.montant)])}</div>` : ""}</td></tr>`;
      }).join("")}</tbody></table>`);
      maj();
    };
    // Une facture ne solde que les avances d'un même bénéficiaire : en cocher un autre remplace le choix.
    d.$wrapper.on("change", "[data-avance]", (e) => {
      const a = liste.find((l) => l.ecriture === $(e.currentTarget).attr("data-avance"));
      if (!e.currentTarget.checked) choix.delete(a.ecriture);
      else {
        choix = new Set([...choix].filter((n) => cle_nom(liste.find((l) => l.ecriture === n)) === cle_nom(a)));
        choix.add(a.ecriture);
      }
      dessiner();
    });
    d.show();
    dessiner();
  }

  /** ✍️ Mouvement que rien n'identifie (10/12/2026), reçu ou payé : l'opérateur choisit la contrepartie (les
      comptes déjà utilisés pour ce genre de mouvement sont proposés) ; le serveur crée et valide l'écriture
      — reçu : Dr banque / Cr compte ; payé : Dr compte / Cr banque —, qui cite la référence bancaire, puis
      reclasse. Un débit qu'une dépense récurrente revendique la montre, et garde son brouillon à un clic. */
  async _ecriture_sans_piece(cle) {
    const esc = frappe.utils.escape_html;
    const money = (v) => format_number(flt(v || 0, 3), null, 3);
    const r = await frappe.call({ method: this._m("preparer_ecriture_sans_piece"), args: { cle }, freeze: true });
    const x = r.message || {};
    const mv = x.mouvement || {};
    const recu = mv.sens === "Credit";
    const d = new frappe.ui.Dialog({
      title: recu ? __("Créer l'écriture de ce mouvement reçu") : __("Créer l'écriture de ce mouvement payé"),
      fields: [
        { fieldtype: "HTML", fieldname: "entete" },
        { fieldtype: "Check", fieldname: "avance", hidden: recu ? 1 : 0, onchange: () => maj(),
          label: __("C'est une avance : la facture viendra plus tard"),
          description: __("L'argent est parti, mais ce n'est pas encore une dépense. Ex. : 1 500 DT avancés au commissaire aux comptes.") },
        { fieldtype: "Autocomplete", fieldname: "beneficiaire", label: __("Payée à"),
          options: x.beneficiaires_avance || [], ignore_validation: 1, depends_on: "eval:doc.avance",
          mandatory_depends_on: "eval:doc.avance", onchange: () => maj() },
        { fieldtype: "Link", fieldname: "compte", options: "Account", depends_on: "eval:!doc.avance",
          mandatory_depends_on: "eval:!doc.avance",
          label: recu ? __("Compte en face (crédité)") : __("Compte en face (débité)"),
          get_query: () => ({ filters: { is_group: 0, disabled: 0, name: ["!=", x.compte_banque] } }),
          onchange: () => maj() },
        { fieldtype: "Data", fieldname: "party_type", hidden: 1 },
        { fieldtype: "Dynamic Link", fieldname: "party", options: "party_type", label: __("Tiers"),
          depends_on: "eval:doc.party_type" },
        // Obligatoire hors avance, contrôlé au clic : un « mandatory_depends_on » redessine le champ pendant la frappe
        // et en mange les premières lettres (vu le 30/12/2026).
        { fieldtype: "Small Text", fieldname: "motif", label: recu ? __("Ce que c'est") : __("Ce que c'est (facultatif pour une avance)"),
          description: (recu ? __("Ex. : déblocage de la provision BLOCAVANCE.")
            : __("Ex. : acompte sur le financement IS2634300015.")) + " " + __("Écrit dans la remarque de l'écriture.") },
        { fieldtype: "HTML", fieldname: "apercu" },
      ],
      primary_action_label: __("Créer et valider l'écriture"),
      primary_action: async (v) => {
        if (v.avance) {
          const ra = await frappe.call({
            method: this._m("creer_avance"), freeze: true, freeze_message: __("Écriture et reclassement…"),
            args: { cle, beneficiaire: v.beneficiaire, motif: v.motif || "" },
          });
          const a = ra.message || {};
          d.hide();
          frappe.show_alert({ message: __("Avance de {0} à {1} enregistrée ({2}). Elle attend sa facture.",
            [money(a.montant), esc(a.beneficiaire), `<a href="/app/journal-entry/${encodeURIComponent(a.ecriture)}" target="_blank">${esc(a.ecriture)}</a>`]),
            indicator: "green" }, 12);
          this.load();
          this._load_solde();
          this._load_avances();
          return;
        }
        if (!(v.motif || "").trim()) {
          frappe.msgprint(__("Dites en quelques mots ce qu'est ce mouvement."));
          return;
        }
        const res = await frappe.call({
          method: this._m("creer_ecriture_sans_piece"), freeze: true, freeze_message: __("Écriture et reclassement…"),
          args: { cle, compte: v.compte, motif: v.motif || "", party: v.party || null },
        });
        const y = res.message || {};
        d.hide();
        frappe.show_alert({
          message: __(recu ? "Écriture {0} créée et validée ({1} au crédit de {2}) — mouvement {3}."
            : "Écriture {0} créée et validée ({1} au débit de {2}) — mouvement {3}.",
            [`<a href="/app/journal-entry/${encodeURIComponent(y.ecriture)}" target="_blank">${esc(y.ecriture)}</a>`,
             money(y.montant), esc(y.compte), IB_STATUT_LABEL[y.statut] || y.statut]),
          indicator: y.statut === "Identifie" ? "green" : "orange",
        }, 12);
        this.load();
        this._load_solde();
      },
    });
    const maj = async () => {
      const avance = !recu && d.get_value("avance");
      d.fields_dict.entete.$wrapper.find("[data-hors-avance]").toggle(!avance);
      const compte = avance ? "Avances sur dépenses - A&S" : d.get_value("compte");
      let type = "";
      if (compte && !avance) {
        const a = await frappe.db.get_value("Account", compte, "account_type");
        type = ({ Receivable: "Customer", Payable: "Supplier" })[(a.message || {}).account_type] || "";
      }
      if (type !== (d.get_value("party_type") || "")) {
        await d.set_value("party_type", type);
        await d.set_value("party", "");
      }
      const tiers = type ? ` <span class="text-muted">(${type === "Customer" ? __("client") : __("fournisseur")} à choisir)</span>` : "";
      const l_banque = `<tr><td>${recu ? __("Débit") : __("Crédit")} — ${esc(x.compte_banque || "")}</td><td class="num">${money(mv.montant)}</td></tr>`;
      const l_compte = `<tr><td>${recu ? __("Crédit") : __("Débit")} — ${esc(compte || "")}${tiers}</td><td class="num">${money(mv.montant)}</td></tr>`;
      d.fields_dict.apercu.$wrapper.html(compte ? `
        <table class="ib-rat" style="margin-top:4px"><tbody>${recu ? l_banque + l_compte : l_compte + l_banque}</tbody></table>
        <div class="text-muted" style="font-size:12px;margin-top:4px">${__(
          "Datée du {0}, elle cite la référence {1} : c'est par elle que le mouvement passera « Identifié ».",
          [esc(frappe.datetime.str_to_user(mv.date)), esc(mv.reference || "")])}${avance ? "<br>" + __(
          "Ni charge ni TVA pour l'instant : elles viendront avec la facture, et l'avance sera déduite de ce qui reste à payer.") : ""}</div>` : "");
    };
    const proposes = (x.comptes || []).map((c) => `<button class="btn btn-xs btn-default" data-propose="${esc(c.compte)}"
        style="margin:2px 4px 0 0">${esc(c.compte)} <span class="text-muted">(${c.nb})</span></button>`).join("");
    const depenses = x.depenses || [];
    const bloc_depense = depenses.length === 1 ? `
      <div style="margin:6px 0;padding:6px 8px;border-radius:6px;background:var(--subtle-fg);font-size:12.5px">
        ${__("Une dépense récurrente revendique ce débit (même montant) : <b>{0}</b>. Si c'est bien elle :",
          [esc(depenses[0].libelle)])}
        <button class="btn btn-xs btn-default" data-depense style="margin-left:4px">${__("Créer son brouillon")}</button>
        <div class="text-muted">${__("Sinon, choisissez le compte ci-dessous : le montant seul ne prouve rien.")}</div></div>`
      : depenses.length > 1 ? `<div class="text-muted" style="margin:6px 0;font-size:12.5px">${__(
          "Plusieurs dépenses récurrentes revendiquent ce débit ({0}) : choisissez le compte vous-même.",
          [esc(depenses.map((p) => p.libelle).join(", "))])}</div>` : "";
    d.fields_dict.entete.$wrapper.html(`
      <div class="ib-rat-mvt"><b>${esc(frappe.datetime.str_to_user(mv.date))}</b> · ${esc(mv.operation || "")}
        · <span class="text-muted">${esc(mv.reference || "")}</span> · <b>${money(mv.montant)}</b>
        · ${recu ? __("reçu") : __("payé")}</div>
      ${x.conseil ? `<div style="margin:6px 0;padding:6px 8px;border-radius:6px;background:var(--yellow-highlight-color, #fff7d6);font-size:12.5px">💡 ${esc(x.conseil)}</div>` : ""}
      <div data-hors-avance>${bloc_depense}</div>
      ${proposes ? `<div data-hors-avance style="margin:6px 0 4px;font-size:12.5px">${__("Déjà utilisés pour ce genre de mouvement :")}<br>${proposes}</div>` : ""}
      <div class="text-muted" style="font-size:12px;margin-top:4px">${__(
        "Déjà saisi ailleurs sans la référence (caisse, paiement) ? Fermez et utilisez 🔗 Rattacher : une écriture ici le compterait deux fois.")}</div>`);
    d.fields_dict.entete.$wrapper.find("[data-propose]").on("click", async (e) => {
      await d.set_value("compte", $(e.currentTarget).attr("data-propose"));
      maj();
    });
    d.fields_dict.entete.$wrapper.find("[data-depense]").on("click", () => {
      d.hide();
      this._creer(cle);
    });
    d.show();
  }

  /** 🏭 Frais de LC -> fournisseur : montre l'opération (commissions + TVA de même référence), fait
      choisir le fournisseur, et le serveur crée l'écriture Frais de LC + TVA / banque. */
  async _frais_lc(cle) {
    const esc = frappe.utils.escape_html;
    const r = await frappe.call({ method: this._m("frais_lc_groupe"), args: { cle }, freeze: true });
    const g = r.message || {};
    const money = (v) => format_number(flt(v || 0, 3), null, 3);
    const d = new frappe.ui.Dialog({
      title: __("Affecter les frais de LC à un fournisseur"),
      fields: [
        { fieldtype: "HTML", fieldname: "entete" },
        { fieldtype: "Link", fieldname: "supplier", options: "Supplier", label: __("Fournisseur"), reqd: 1 },
        { fieldtype: "Small Text", fieldname: "motif", label: __("Précision (facultatif)"),
          description: __("Ex. : LC n° …, commande d'achat …") },
      ],
      primary_action_label: __("Créer l'écriture"),
      primary_action: async (v) => {
        const res = await frappe.call({
          method: this._m("affecter_frais_lc"), args: { cle, supplier: v.supplier, motif: v.motif || "" },
          freeze: true, freeze_message: __("Écriture et reclassement…"),
        });
        const x = res.message || {};
        d.hide();
        frappe.show_alert({
          message: __("Frais de LC affectés à {0} : {1} ({2} HT + {3} TVA) — mouvement {4}",
            [x.fournisseur, x.ecriture, money(x.ht), money(x.tva), IB_STATUT_LABEL[x.statut] || x.statut]),
          indicator: x.statut === "Identifie" ? "green" : "orange",
        }, 10);
        this.load();
      },
    });
    const mv = g.mouvement || {};
    d.fields_dict.entete.$wrapper.html(`
      <div class="ib-rat-mvt"><b>${esc(frappe.datetime.str_to_user(mv.date))}</b> · ${__("opération de LC")}
        · <span class="text-muted">${esc(mv.reference || "")}</span></div>
      <table class="ib-rat" style="margin:8px 0"><tbody>${(g.lignes || []).map((l) =>
        `<tr><td>${esc(l.operation || "")}${l.regle === "tva_bancaire" ? ' <span class="text-muted">(TVA)</span>' : ""}</td>
         <td class="num">${money(l.debit)}</td></tr>`).join("")}
        <tr><td><b>${__("Hors-taxe")}</b> → ${esc(g.compte || "")}</td><td class="num"><b>${money(g.ht)}</b></td></tr>
        <tr><td><b>${__("TVA déductible")}</b> → TVA 19 %</td><td class="num"><b>${money(g.tva)}</b></td></tr>
        <tr><td><b>${__("Total débité")}</b></td><td class="num"><b>${money(g.total)}</b></td></tr>
      </tbody></table>
      <div class="text-muted" style="font-size:12px">${__(
        "Une écriture de charge est créée et validée (pas une avance : elle est détectée par le dossier des charges et sa TVA part en déductible). Le fournisseur est inscrit dessus pour le suivi en pourcentage.")}</div>`);
    d.show();
  }

  /** 📊 Frais de LC par fournisseur : frais HT affectés / achats du fournisseur, en %. */
  async _rapport_frais_lc() {
    const esc = frappe.utils.escape_html;
    const money = (v) => format_number(flt(v || 0, 3), null, 3);
    const charger = async (date_from, date_to) => {
      const r = await frappe.call({ method: this._m("frais_lc_par_fournisseur"),
        args: { date_from: date_from || null, date_to: date_to || null }, freeze: true });
      return r.message || {};
    };
    let x = await charger();
    const d = new frappe.ui.Dialog({
      title: __("Frais de LC par fournisseur"),
      size: "large",
      fields: [
        { fieldtype: "Date", fieldname: "date_from", label: __("Du"), default: x.date_from },
        { fieldtype: "Column Break" },
        { fieldtype: "Date", fieldname: "date_to", label: __("Au"), default: x.date_to },
        { fieldtype: "Section Break" },
        { fieldtype: "HTML", fieldname: "tableau" },
      ],
      primary_action_label: __("Actualiser"),
      primary_action: async (v) => { x = await charger(v.date_from, v.date_to); rendre(); },
    });
    const rendre = () => {
      const lignes = x.lignes || [];
      d.fields_dict.tableau.$wrapper.html(lignes.length ? `
        <div class="ib-rat-wrap"><table class="ib-rat">
          <thead><tr><th>${__("Fournisseur")}</th><th class="num">${__("Frais LC HT")}</th><th class="num">${__("TVA")}</th>
            <th class="num">${__("Achats TTC")}</th><th class="num">${__("% des achats")}</th><th>${__("Écritures")}</th></tr></thead>
          <tbody>${lignes.map((l) => `<tr><td>${esc(l.fournisseur)}</td><td class="num">${money(l.frais_ht)}</td>
            <td class="num">${money(l.tva)}</td><td class="num">${money(l.achats)}</td>
            <td class="num"><b>${l.pourcentage === null ? "—" : l.pourcentage + " %"}</b></td>
            <td>${(l.ecritures || []).map((n) => `<a href="/app/journal-entry/${encodeURIComponent(n)}" target="_blank">${esc(n)}</a>`).join(", ")}</td></tr>`).join("")}
          </tbody><tfoot><tr><td><b>${__("Total")}</b></td><td class="num"><b>${money(x.total_ht)}</b></td>
            <td class="num"><b>${money(x.total_tva)}</b></td><td colspan="3"></td></tr></tfoot></table></div>
        <div class="text-muted" style="font-size:12px;margin-top:6px">${__("Compte de charge : {0}. Achats = factures d'achat validées du fournisseur sur la période.", [esc(x.compte || "")])}</div>`
        : `<div class="text-muted">${__("Aucun frais de LC affecté sur la période.")}</div>`);
    };
    rendre();
    d.show();
  }

  /** ↩ Défaire : explique ce qui va être remis en l'état, demande un motif, et laisse le
      serveur tout faire dans une seule transaction. */
  _defaire(cle) {
    const esc = frappe.utils.escape_html;
    const r = ((this._data && this._data.rows) || []).find((x) => x.cle === cle) || {};
    const virement = r.document_type === "Encaissement Paiement";
    // La banque a annulé le débit que ce report en crédit fournisseur compensait (18/11/2026) :
    // le serveur le dit dans la raison (classify._annulation_sur_lien). Le motif est alors connu.
    const banque_a_corrige = !virement && (r.raison || "").startsWith("la banque a corrigé");
    const d = new frappe.ui.Dialog({
      title: __("Défaire l'arbitrage"),
      fields: [
        { fieldtype: "HTML", fieldname: "entete" },
        { fieldtype: "Small Text", fieldname: "motif", label: __("Motif"), reqd: 1,
          default: banque_a_corrige ? __("La banque a corrigé son erreur : le report en crédit fournisseur n’a plus lieu d’être.") : "",
          description: banque_a_corrige ? ""
            : __("Pourquoi ce rattachement était faux (ex. : mauvais client, mauvaise dette).") },
      ],
      primary_action_label: __("Défaire"),
      primary_action: async (v) => {
        if (!(v.motif || "").trim()) return;
        const res = await frappe.call({
          method: this._m("defaire_rattachement"), args: { cle, motif: v.motif },
          freeze: true, freeze_message: __("Remise en l'état…"),
        });
        const x = res.message || {};
        d.hide();
        frappe.msgprint({
          title: __("Arbitrage défait"), indicator: "green",
          message: `<ul style="margin:6px 0 0 18px">${(x.trace || []).map((t) => `<li>${esc(t)}</li>`).join("")}</ul>
            <div style="margin-top:6px">${__("Mouvement : {0}", [esc(IB_STATUT_LABEL[x.statut] || x.statut || "")])}</div>`,
        });
        this.load();
      },
    });
    d.fields_dict.entete.$wrapper.html(`
      <div class="ib-rat-mvt"><b>${esc(frappe.datetime.str_to_user(r.date))}</b> · ${esc(r.operation || "")}
        · <span class="text-muted">${esc(r.reference || "")}</span></div>
      <div style="font-size:12.5px;margin:8px 0">${virement
        ? __("Les paiements bancaires nés de l'encaissement {0} pour ce virement seront annulés, le paiement de dette d'origine reviendra de la corbeille, l'échéancier de la commande retrouvera sa ligne « Dette non payée », et l'encaissement sera annulé (ou allégé de ce virement s'il en porte d'autres). Le mouvement redeviendra orphelin.", [esc(r.document_name || "")])
        : r.categorie === "frais_lc"
          ? __("L'écriture Frais de LC {0} sera annulée : l'opération (toutes ses lignes) redeviendra à affecter.", [esc(r.document_name || "")])
          : banque_a_corrige
            ? __("La banque a annulé ce débit et redébité le chèque : l’écriture de report en crédit fournisseur sera annulée et le rattachement manuel retiré. Ce débit et le crédit qui l’annule se compenseront (rien à comptabiliser), et le paiement du chèque restera sur le nouveau débit.")
            : __("L'écriture correctif (crédit fournisseur) sera annulée et le rattachement manuel retiré. Le mouvement retrouvera son écart.")}</div>`);
    d.show();
  }

  /** Écart bancaire -> crédit fournisseur : la banque a débité moins que l'écriture. On montre
      les montants, on demande un motif, et le serveur crée l'écriture Dr banque / Cr fournisseur
      du manque puis rattache le mouvement aux deux pièces (écart nul). */
  async _credit_fournisseur(cle) {
    const esc = frappe.utils.escape_html;
    const r = ((this._data && this._data.rows) || []).find((x) => x.cle === cle) || {};
    const money = (v) => format_number(flt(v || 0, 3), null, 3);
    const manque = flt(flt(r.montant_document, 3) - flt(r.montant, 3), 3);
    const d = new frappe.ui.Dialog({
      title: __("Reporter l'écart en crédit fournisseur"),
      fields: [
        { fieldtype: "HTML", fieldname: "entete" },
        {
          fieldtype: "Small Text", fieldname: "motif", label: __("Motif"),
          description: __("Ex. : erreur de saisie de la banque (841,100 débités pour 4 841,000), chèque partiellement honoré…"),
        },
      ],
      primary_action_label: __("Créer le crédit fournisseur"),
      primary_action: async (v) => {
        const res = await frappe.call({
          method: this._m("basculer_ecart_credit_fournisseur"),
          args: { cle, motif: v.motif || "" },
          freeze: true, freeze_message: __("Écriture et rattachement…"),
        });
        const x = res.message || {};
        d.hide();
        frappe.show_alert({
          message: __("{0} reporté en crédit fournisseur {1} ({2}) — mouvement {3}, écart {4}",
            [money(x.manque), x.fournisseur, x.ecriture, IB_STATUT_LABEL[x.statut] || x.statut, money(x.ecart)]),
          indicator: Math.abs(flt(x.ecart, 3)) < 0.005 ? "green" : "orange",
        }, 10);
        this.load();
      },
    });
    d.fields_dict.entete.$wrapper.html(`
      <div class="ib-rat-mvt"><b>${esc(frappe.datetime.str_to_user(r.date))}</b> · ${esc(r.operation || "")}
        · <span class="text-muted">${esc(r.reference || "")}</span></div>
      <table class="ib-rat" style="margin:8px 0"><tbody>
        <tr><td>${__("Débité par la banque")}</td><td class="num"><b>${money(r.montant)}</b></td></tr>
        <tr><td>${__("Comptabilisé")} (${esc(r.document_name || "")})</td><td class="num">${money(r.montant_document)}</td></tr>
        <tr><td>${__("Manque à reporter en crédit fournisseur")}</td><td class="num" style="color:var(--red-600)"><b>${money(manque)}</b></td></tr>
      </tbody></table>
      <div class="text-muted" style="font-size:12px">${__(
        "Une écriture Dr banque / Cr fournisseur de ce montant est créée et validée, puis le mouvement est rattaché à l'écriture d'origine et à ce correctif : ensemble ils font le débit du relevé. Le crédit fournisseur sera soldé quand la banque corrigera, ou par un nouveau paiement.")}</div>`);
    d.show();
  }

  /** Virement client orphelin -> dette client : liste des dettes en attente (client suggéré par
      le libellé en tête), sélection, total comparé au crédit, puis le serveur construit et
      soumet l'Encaissement Paiement. */
  async _dette_client(cle) {
    const esc = frappe.utils.escape_html;
    const r = await frappe.call({
      method: this._m("dettes_clients_en_attente"), args: { cle },
      freeze: true, freeze_message: __("Dettes en attente…"),
    });
    const m = r.message || {};
    const mv = m.mouvement || {};
    const dettes = m.dettes || [];
    const choisies = new Map();
    const money = (v) => format_number(flt(v || 0, 3), null, 3);
    const d = new frappe.ui.Dialog({
      title: __("Rattacher le virement à une dette client"),
      size: "extra-large",
      fields: [
        { fieldtype: "HTML", fieldname: "entete" },
        { fieldtype: "Data", fieldname: "filtre", label: __("Filtrer par client") },
        { fieldtype: "HTML", fieldname: "liste" },
        { fieldtype: "HTML", fieldname: "total" },
        {
          fieldtype: "Small Text", fieldname: "motif", label: __("Motif (facultatif)"),
          description: __("Ex. : libellé bancaire « U S D O SYMBOL » = American Embassy Tunis."),
        },
        { fieldtype: "HTML", fieldname: "erreur" },
      ],
      primary_action_label: __("Encaisser la dette par ce virement"),
      primary_action: async (v) => {
        const err = (t) => d.fields_dict.erreur.$wrapper.html(
          `<div style="color:var(--red-600);font-weight:600">${esc(t)}</div>`);
        if (!choisies.size) return err(__("Cochez au moins une dette."));
        const clients = new Set([...choisies.values()].map((x) => x.client));
        if (clients.size > 1) return err(__("Un virement solde les dettes d'un seul client."));
        const res = await frappe.call({
          method: this._m("rattacher_dette_client"),
          args: { cle, dettes: JSON.stringify([...choisies.keys()]), motif: v.motif || "" },
          freeze: true, freeze_message: __("Encaissement et reclassement…"),
        });
        const x = res.message || {};
        d.hide();
        frappe.show_alert({
          message: __("Encaissement {0} soumis pour {1} : {2} — mouvement {3}", [x.encaissement, x.client,
            money(x.total), IB_STATUT_LABEL[x.statut] || x.statut])
            + (flt(x.reliquat) ? " — " + __("reliquat {0} resté en dette", [money(x.reliquat)]) : ""),
          indicator: x.statut === "Identifie" ? "green" : "orange",
        }, 10);
        this.load();
      },
    });
    d.fields_dict.entete.$wrapper.html(`
      <div class="ib-rat-mvt"><b>${esc(frappe.datetime.str_to_user(mv.date))}</b> · ${esc(mv.operation || "")}
        · <span class="text-muted">${esc(mv.reference || "")}</span> · <b>${money(mv.montant)}</b> (${__("crédit")})</div>
      <div class="text-muted" style="font-size:12px;margin:4px 0 8px">${m.client_suggere
        ? __("Client suggéré par le libellé : {0}.", [esc(m.client_suggere)])
        : __("Aucun client reconnu dans le libellé : choisissez la dette à la main.")}
        ${__("Les dettes du montant exact sont en tête.")}</div>`);
    const rendre_liste = () => {
      const f = (d.get_value("filtre") || "").trim().toLowerCase();
      const lignes = dettes.filter((x) => !f || (x.client || "").toLowerCase().includes(f) || choisies.has(x.name));
      d.fields_dict.liste.$wrapper.html(lignes.length ? `
        <div class="ib-rat-wrap"><table class="ib-rat">
          <thead><tr><th></th><th>${__("Client")}</th><th>${__("Dette")}</th><th>${__("Commande")}</th><th>${__("Date")}</th><th class="num">${__("Montant")}</th><th class="num">${__("Écart")}</th></tr></thead>
          <tbody>${lignes.slice(0, 150).map((c) => `<tr class="${choisies.has(c.name) ? "ib-rat-on" : ""}">
            <td><input type="checkbox" data-dette="${esc(c.name)}" ${choisies.has(c.name) ? "checked" : ""}></td>
            <td>${c.suggere ? "⭐ " : ""}${esc(c.client || "")}</td>
            <td><a href="/app/payment-entry/${encodeURIComponent(c.name)}" target="_blank">${esc(c.name)}</a></td>
            <td>${esc(c.sales_order || c.reference_no || "")}</td>
            <td>${c.date ? esc(frappe.datetime.str_to_user(c.date)) : ""}</td>
            <td class="num">${money(c.montant)}</td>
            <td class="num" style="color:${Math.abs(c.ecart) < 0.0005 ? "var(--green-600)" : "inherit"}">${money(c.ecart)}</td>
          </tr>`).join("")}</tbody></table></div>`
        : `<div class="text-muted">${__("Aucune dette client en attente.")}</div>`);
      d.fields_dict.liste.$wrapper.find("[data-dette]").on("change", (e) => {
        const nom = $(e.currentTarget).attr("data-dette");
        const c = dettes.find((x) => x.name === nom);
        if (e.currentTarget.checked) choisies.set(nom, c); else choisies.delete(nom);
        $(e.currentTarget).closest("tr").toggleClass("ib-rat-on", e.currentTarget.checked);
        rendre_total();
      });
    };
    const rendre_total = () => {
      const total = [...choisies.values()].reduce((a, p) => a + flt(p.montant || 0, 3), 0);
      const ecart = flt(flt(mv.montant, 3) - total, 3);
      const couleur = !choisies.size ? "var(--text-muted)" : Math.abs(ecart) < 0.0005 ? "var(--green-600)"
        : Math.abs(ecart) <= flt(m.tolerance || 1, 3) ? "var(--orange-600)" : "var(--red-600)";
      d.fields_dict.total.$wrapper.html(`<div class="ib-rat-total" style="color:${couleur}">
        ${__("Sélection")} : ${choisies.size} ${__("dette(s)")} = <b>${money(total)}</b>
        · ${__("virement")} <b>${money(mv.montant)}</b> · ${__("écart")} <b>${money(ecart)}</b>${
        choisies.size && Math.abs(ecart) < 0.0005 ? " ✅" : ""}</div>`);
    };
    d.fields_dict.filtre.$input.on("input", rendre_liste);
    rendre_liste();
    rendre_total();
    d.show();
  }

  async _rattacher(cle) {
    const esc = frappe.utils.escape_html;
    const r = await frappe.call({
      method: this._m("candidats_rattachement"),
      args: { cle },
      freeze: true,
      freeze_message: __("Recherche des pièces…"),
    });
    const m = r.message || {};
    const mv = m.mouvement || {};
    const biat = mv.banque === "BIAT";
    const traites = m.traites || [];
    const candidats = [...traites, ...(biat ? [] : m.candidats || [])];
    const estTraite = (c) => c.doctype === "BRS Ordre de Paiement";
    const choisies = new Map(candidats.filter((c) => c.coche).map((c) => [c.name, c]));
    const choisir = (c) => {
      if (estTraite(c) || [...choisies.values()].some(estTraite)) choisies.clear();
      choisies.set(c.name, c);
    };
    const money = (v) => format_number(flt(v || 0, 3), null, 3);
    const d = new frappe.ui.Dialog({
      title: biat ? __("Rattacher le débit à une traite BIAT") : __("Rattacher le mouvement à ses pièces"),
      size: "extra-large",
      fields: [
        { fieldtype: "HTML", fieldname: "entete" },
        { fieldtype: "HTML", fieldname: "liste" },
        ...(biat ? [] : [
          { fieldtype: "Section Break", label: __("Une pièce absente de la liste ?"), collapsible: 1 },
          {
            fieldtype: "Select", fieldname: "autre_type", label: __("Type de pièce"),
            options: "Journal Entry\nPayment Entry", default: "Journal Entry",
          },
          { fieldtype: "Column Break" },
          {
            fieldtype: "Dynamic Link", fieldname: "autre_nom", label: __("Pièce"),
            get_options: () => d.get_value("autre_type"),
          },
          { fieldtype: "Column Break" },
          { fieldtype: "Button", fieldname: "ajouter", label: __("Ajouter à la sélection") },
          { fieldtype: "Section Break" },
        ]),
        { fieldtype: "HTML", fieldname: "total" },
        {
          fieldtype: "Small Text", fieldname: "motif", label: __("Motif"), reqd: 1,
          default: mv.lien_motif || "",
          description: __("Pourquoi cette sélection correspond-elle au mouvement ?"),
        },
        { fieldtype: "HTML", fieldname: "erreur" },
      ],
      primary_action_label: __("Rattacher"),
      primary_action: async (v) => {
        const err = (t) => d.fields_dict.erreur.$wrapper.html(
          `<div style="color:var(--red-600);font-weight:600">${esc(t)}</div>`);
        if (!choisies.size) return err(__("Cochez au moins une pièce."));
        const traite = [...choisies.values()].find(estTraite);
        if (traite && (!traite.exact || choisies.size !== 1)) {
          return err(__("Choisissez une seule traite du montant exact du débit."));
        }
        if (!(v.motif || "").trim() || v.motif.trim().length < 5) return err(__("Indiquez le motif."));
        const res = await frappe.call({
          method: this._m("rattacher"), type: "POST",
          args: {
            cle,
            pieces: JSON.stringify([...choisies.values()].map((p) => ({ doctype: p.doctype, name: p.name }))),
            motif: v.motif,
          },
          freeze: true,
          freeze_message: __("Rattachement et reclassement…"),
        });
        const x = res.message || {};
        d.hide();
        const ailleurs = Object.keys(x.deja_ailleurs || {});
        frappe.show_alert({
          message: __("Mouvement rattaché : {0}", [IB_STATUT_LABEL[x.statut] || x.statut]) + (ailleurs.length
            ? " — " + __("déjà rattachée(s) à un autre mouvement : {0}", [ailleurs.join(", ")]) : ""),
          indicator: x.statut === "Identifie" ? "green" : "orange",
        }, 8);
        this.load();
        if (traite) this._actualiser_solde_traite(biat);
      },
    });

    d.fields_dict.entete.$wrapper.html(`
      <div class="ib-rat-mvt">
        <b>${esc(mv.banque || "Zitouna")} · ${esc(frappe.datetime.str_to_user(mv.date))}</b> · ${esc(mv.operation || "")}
        · <span class="text-muted">${esc(mv.reference || "")}</span>
        · <b>${money(mv.montant)}</b> (${esc(mv.sens === "Debit" ? __("débit") : __("crédit"))})
      </div>
      <div class="text-muted" style="font-size:12px;margin:4px 0 8px">
        ${traites.length ? __("Choisir une traite du montant exact remplace la sélection. Rattacher confirme son débit et crée l’écriture bancaire.") : ""}
        ${biat ? "" : __("Les autres pièces sont proposées à ± {0} jours. 🔖 indique la référence bancaire.", [m.jours || 10])}
      </div>`);

    const rendre_liste = () => {
      const lignes = [...candidats];
      choisies.forEach((p) => { if (!lignes.find((c) => c.name === p.name)) lignes.unshift(p); });
      d.fields_dict.liste.$wrapper.html(lignes.length ? `
        <div class="ib-rat-wrap"><table class="ib-rat">
          <thead><tr><th></th><th>${__("Date")}</th><th>${__("Pièce")}</th><th class="num">${__("Montant")}</th><th>${__("Libellé")}</th><th></th></tr></thead>
          <tbody>${lignes.map((c) => `<tr class="${choisies.has(c.name) ? "ib-rat-on" : ""}">
            <td><input type="checkbox" data-piece="${esc(c.name)}" ${choisies.has(c.name) ? "checked" : ""}
              ${estTraite(c) && !c.exact ? "disabled" : ""}></td>
            <td>${estTraite(c) ? __("Échéance") + " " : ""}${c.date ? esc(frappe.datetime.str_to_user(c.date)) : ""}</td>
            <td><a href="/app/${frappe.router.slug(c.doctype)}/${encodeURIComponent(c.name)}" target="_blank">${esc(c.name)}</a></td>
            <td class="num">${money(c.montant)}</td>
            <td class="ib-rat-txt">${esc(c.party ? c.party + " — " : "")}${esc(c.texte || "")}</td>
            <td>${estTraite(c) ? (c.exact ? __("Montant exact") : __("Montant différent")) : ""}
              ${c.cite ? `<span class="indicator-pill green" style="font-size:10px">🔖 ${__("cite la référence")}</span>` : ""}${
              c.lie_a ? ` <span class="indicator-pill orange" style="font-size:10px" title="${esc(c.lie_a)}">${__("déjà rattachée")}</span>` : ""}${
              c.docstatus === 0 ? ` <span class="indicator-pill gray" style="font-size:10px">${__("brouillon")}</span>` : ""}</td>
          </tr>`).join("")}</tbody></table></div>`
        : `<div class="text-muted">${biat ? __("Aucune traite BIAT en attente pour ce débit.")
          : __("Aucune pièce bancaire du même sens à ± {0} jours : ajoutez-la ci-dessous.", [m.jours || 10])}</div>`);
      d.fields_dict.liste.$wrapper.find("[data-piece]").on("change", (e) => {
        const nom = $(e.currentTarget).attr("data-piece");
        const c = lignes.find((x) => x.name === nom);
        if (e.currentTarget.checked) choisir(c); else choisies.delete(nom);
        // Mettre à jour la sélection exclusive sans perdre le défilement ni le focus.
        d.fields_dict.liste.$wrapper.find("[data-piece]").each((_, casePiece) => {
          casePiece.checked = choisies.has($(casePiece).attr("data-piece"));
          $(casePiece).closest("tr").toggleClass("ib-rat-on", casePiece.checked);
        });
        rendre_total();
      });
    };
    const rendre_total = () => {
      const total = [...choisies.values()].reduce((a, p) => a + flt(p.montant || 0, 3), 0);
      const ecart = flt(flt(mv.montant, 3) - total, 3);
      const couleur = !choisies.size ? "var(--text-muted)" : Math.abs(ecart) < 0.0005 ? "var(--green-600)"
        : Math.abs(ecart) <= flt(m.tolerance || 1, 3) ? "var(--orange-600)" : "var(--red-600)";
      d.fields_dict.total.$wrapper.html(`<div class="ib-rat-total" style="color:${couleur}">
        ${__("Sélection")} : ${choisies.size} ${__("pièce(s)")} = <b>${money(total)}</b>
        · ${__("mouvement")} <b>${money(mv.montant)}</b>
        · ${__("écart")} <b>${money(ecart)}</b>${choisies.size && Math.abs(ecart) < 0.0005 ? " ✅" : ""}</div>`);
    };
    if (!biat) d.fields_dict.ajouter.$input.on("click", async () => {
      const doctype = d.get_value("autre_type"), name = d.get_value("autre_nom");
      if (!name) return;
      const info = await frappe.call({ method: this._m("piece_info"), args: { doctype, name } });
      const p = info.message;
      if (!p) return;
      if (p.docstatus === 2) {
        frappe.show_alert({ message: __("{0} est annulée.", [name]), indicator: "red" });
        return;
      }
      choisir(p);
      d.set_value("autre_nom", "");
      rendre_liste();
      rendre_total();
    });
    rendre_liste();
    rendre_total();
    d.show();
  }

  _actualiser_solde_traite(biat) {
    if (biat) this._load_solde_biat();
    else this._load_solde();
  }

  _detacher(cle, traite = false) {
    frappe.confirm(
      traite ? __("Annuler le transfert bancaire et remettre la traite en attente ? Les factures restent soldées. La prochaine vérification pourra reconnaître à nouveau ce débit.")
        : __("Retirer le rattachement manuel ? Le mouvement sera reclassé automatiquement."),
      async () => {
        await frappe.call({ method: this._m("detacher"), type: "POST", args: { cle }, freeze: true });
        this.load();
        if (traite) this._actualiser_solde_traite(this._autre_banque());
      }
    );
  }

  async _reactiver(cle) {
    await frappe.call({
      method: this._m("reactiver"),
      args: { cles: JSON.stringify([cle]) },
      freeze: true,
    });
    this.load();
  }

  async _creer(cle) {
    try {
      const r = await frappe.call({
        method: this._m("creer_ecriture"),
        args: { cle },
        freeze: true,
        freeze_message: __("Création de l'écriture…"),
      });
      const m = r.message || {};
      frappe.show_alert({
        message: __("Écriture {0} créée en brouillon", [m.name]),
        indicator: "green",
      });
      if (m.name) frappe.set_route("Form", "Journal Entry", m.name);
    } catch (e) {
      // le message d'erreur serveur est déjà affiché par frappe.call
    }
  }

  async _groupe(groupe) {
    const r = await frappe.call({ method: this._m("get_groupe_frais"), args: { groupe } });
    const m = r.message || {};
    const esc = frappe.utils.escape_html;
    const lignes = (m.lignes || [])
      .map(
        (l) => `<tr>
          <td>${l.date ? frappe.datetime.str_to_user(l.date) : ""}</td>
          <td>${esc(l.operation || "")}</td>
          <td>${esc(l.reference || "")}</td>
          <td style="text-align:right">${format_number(l.montant || 0, null, 3)}</td>
        </tr>`
      )
      .join("");
    frappe.msgprint({
      title: __("Frais bancaires — {0}", [groupe]),
      message: `
        <p style="color:var(--text-muted)">Ces frais ne se comptabilisent jamais à l'unité :
        ils sont regroupés par jour.</p>
        <table class="table table-bordered" style="font-size:12px">
          <thead><tr><th>Date</th><th>Libellé</th><th>Référence</th><th style="text-align:right">Montant</th></tr></thead>
          <tbody>${lignes}</tbody>
          <tfoot><tr><th colspan="3">Total</th>
            <th style="text-align:right">${format_number(m.total || 0, null, 3)}</th></tr></tfoot>
        </table>`,
      wide: true,
    });
  }

  _excel() {
    const params = new URLSearchParams(Object.assign({}, this._filters(), { banque: this._banque() }));
    window.open(
      `/api/method/bank_retenue_sync.api.mouvements.download_excel?${params.toString()}`
    );
  }

  // ------------------------------------------------------------------ aperçu

  async _preview(doctype, name) {
    const fields = IB_PREVIEW_FIELDS[doctype];
    if (!fields) {
      frappe.set_route("Form", doctype, name);
      return;
    }
    const doc = await frappe.db.get_doc(doctype, name);
    const esc = frappe.utils.escape_html;
    const lignes = fields
      .map(([f, label, type]) => {
        let v = doc[f];
        if (v === undefined || v === null || v === "") return "";
        if (type === "date") v = frappe.datetime.str_to_user(v);
        else if (type === "currency") v = format_number(v, null, 3);
        else if (type === "docstatus")
          v = { 0: "Brouillon", 1: "Soumis", 2: "Annulé" }[v] || v;
        return `<tr><th style="width:38%">${esc(label)}</th><td>${esc(String(v))}</td></tr>`;
      })
      .join("");
    const d = new frappe.ui.Dialog({
      title: `${doctype} — ${name}`,
      primary_action_label: __("Ouvrir la fiche"),
      primary_action: () => {
        d.hide();
        frappe.set_route("Form", doctype, name);
      },
    });
    $(d.body).html(`<table class="table table-bordered" style="font-size:13px">${lignes}</table>`);
    d.show();
  }
}
