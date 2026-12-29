frappe.pages["facturation-mensuelle"].on_page_load = function (wrapper) {
  const page = frappe.ui.make_app_page({
    parent: wrapper,
    title: "Facturation mensuelle",
    single_column: true,
  });
  $(wrapper).find(".layout-main-section").html(
    frappe.render_template("facturation_mensuelle", {})
  );
  new FacturationMensuelle(wrapper, page);
};

// Rendu pur : tous les montants viennent de bank_retenue_sync.api.cloture.
// Le JS n'additionne rien — un total calculé ici et un total calculé au serveur finiraient
// par diverger, et c'est toujours celui affiché qu'on croit.

const FM_ONGLETS = {
  caisse: { methode: "get_caisse", rendu: "_rendre_caisse" },
  banque: { methode: "get_banque", rendu: "_rendre_banque" },
  factures: { methode: "get_factures", rendu: "_rendre_factures" },
  charges: { methode: "get_charges", rendu: "_rendre_charges" },
  // Le dossier ne charge rien par la voie commune : son etat se rafraichit tout seul tant
  // qu un job tourne, ce que `_suivre_dossier` gere deja.
  dossier: { methode: null, rendu: null },
  declaration: { methode: "get_declaration", rendu: "_rendre_declaration" },
};

const FM_STATUT_LABEL = {
  Identifie: "Identifié",
  Orphelin: "Orphelin",
  "A verifier": "À vérifier",
  Ignore: "Ignoré",
};

class FacturationMensuelle {
  constructor(wrapper, page) {
    this.$root = $(wrapper).find(".layout-main-section");
    this.page = page;
    this.mois = null;
    this.onglet = "caisse";
    // La banque dont l'onglet « Mouvements bancaires » montre le relevé (Zitouna, BIAT).
    this.banque = "Zitouna";
    this.cache = {};
    this.peut_generer = false;
    this._bind();
    this._boot();
  }

  // ---------------------------------------------------------------- amorçage

  async _boot() {
    let ctx;
    try {
      ctx = (await frappe.call({ method: "bank_retenue_sync.api.cloture.get_contexte" })).message;
    } catch (e) {
      this.$root.find('[data-panneau]').html(this._erreur(e));
      return;
    }
    this.mois = ctx.mois;
    this.peut_generer = !!ctx.peut_generer;
    this.mois_offerts = ctx.mois_offerts || [];
    const $sel = this.$root.find('[data-f="mois"]');
    $sel.html((ctx.mois_offerts || [])
      .map((m) => `<option value="${m.cle}">${this._esc(m.libelle)}</option>`).join(""));
    $sel.val(this.mois);
    this._periode(ctx);
    this._charger(this.onglet);
    if (this.onglet !== "dossier") this._amorcer_pastille();
    this._charger_bandeau();
  }

  /** La pastille de retards vit sur l'onglet Dossier : on la remplit sans forcer l'ouverture. */
  async _amorcer_pastille() {
    try {
      const d = (await frappe.call({
        method: "bank_retenue_sync.api.cloture.get_dossier_mensuel",
        args: { mois: this.mois },
      })).message || {};
      if (this.mois === d.mois) this._maj_pastille(d.nb_candidats);
    } catch (e) {
      // La pastille est un rappel, pas une donnée : son échec ne doit rien casser.
    }
  }

  _maj_pastille(n) {
    const $tab = this.$root.find('.fm-tab[data-onglet="dossier"]');
    $tab.find(".pastille").remove();
    if (n > 0) $tab.append(`<span class="pastille alerte">${n}</span>`);
  }

  _bind() {
    this.$root.on("change", '[data-f="mois"]', (e) => {
      this.mois = $(e.currentTarget).val();
      this.cache = {};
      // Le mois d’origine choisi pour le rattrapage vaut pour le mois porteur affiché : en
      // changer sans l’oublier proposerait un mois postérieur, que le serveur refuserait.
      this.mois_origine = null;
      // Une comparaison d’archive ne vaut que pour SON mois : la garder à l’écran ferait lire
      // les manquantes de juillet sous le titre d’août.
      this._comparaison = null;
      this._archive_comparee = null;
      this._arreter_suivi();
      this.$root.find("[data-panneau]").html('<div class="fm-chargement">Chargement…</div>');
      this._charger(this.onglet);
      // Sur l’onglet Dossier, `_charger` passe déjà par `_charger_mensuel`, qui met la pastille
      // à jour : relancer la détection ici la ferait tourner deux fois pour le même résultat.
      if (this.onglet !== "dossier") this._amorcer_pastille();
    });

    this.$root.on("click", ".fm-tab", (e) => {
      const nom = $(e.currentTarget).data("onglet");
      this.$root.find(".fm-tab").removeClass("actif");
      $(e.currentTarget).addClass("actif");
      this.$root.find(".fm-panneau").removeClass("actif");
      this.$root.find(`[data-panneau="${nom}"]`).addClass("actif");
      this.onglet = nom;
      this._charger(nom);
    });

    this.$root.on("click", "[data-doc]", (e) => {
      e.preventDefault();
      const $a = $(e.currentTarget);
      frappe.set_route("Form", $a.attr("data-doc"), $a.attr("data-nom"));
    });

    this.$root.on("click", '[data-action="generer"]', () => this._generer());
    this.$root.on("click", '[data-action="voir-piece"]', (e) =>
      this._voir_piece($(e.currentTarget).attr("data-url"),
                       $(e.currentTarget).attr("data-nom")));
    this.$root.on("click", '[data-action="controler"]', (e) => {
      const $b = $(e.currentTarget);
      this._controler($b.attr("data-dt"), $b.attr("data-dn"), $b.attr("data-url"), $b);
    });
    this.$root.on("click", '[data-action="controler-mois"]', () => this._controler_le_mois());

    // --- archives : comparaison au mois, et suppression --------------------------
    this.$root.on("change", '[data-f="archive-comparer"]',
      (e) => this._comparer_archive($(e.currentTarget).val()));
    this.$root.on("click", '[data-action="supprimer-archive"]', (e) => {
      const $b = $(e.currentTarget);
      this._supprimer_archive($b.attr("data-fichier"), $b.attr("data-nom"));
    });

    // --- envoi au comptable & rattrapage des retards -----------------------------
    this.$root.on("click", '[data-action="marquer-envoye"]', () => this._marquer_envoye());
    // --- envoi au comptable PAR E-MAIL, et bandeau « tout est-il parti ? » -------
    this.$root.on("click", '[data-action="envoyer-comptable"]', () => this._envoyer_au_comptable());
    const cochees = () => this.$root.find('[data-role="piece-manquante"]:checked');
    this.$root.on("change", '[data-role="piece-manquante"]', () => {
      this.$root.find('[data-action="envoyer-pieces"]').prop("disabled", !cochees().length);
    });
    this.$root.on("click", '[data-action="envoyer-pieces"]', () => {
      const pieces = cochees().map((_, el) => ({
        document_type: el.dataset.type, document_name: el.dataset.nom, libelle: el.dataset.libelle,
      })).get();
      if (pieces.length) this._envoyer_au_comptable(pieces);
    });
    this.$root.on("click", '[data-action="revoquer-lien"]',
      (e) => this._revoquer_lien($(e.currentTarget).attr("data-envoi")));
    this.$root.on("click", '[data-action="bandeau-detail"]', () => {
      this._bandeau_ouvert = !this._bandeau_ouvert;
      if (this._bilan) this.$root.find('[data-role="envois-bandeau"]').html(this._rendu_bandeau(this._bilan));
    });
    this.$root.on("click", '[data-action="bandeau-mois"]', (e) => {
      e.preventDefault();
      this._aller_au_mois($(e.currentTarget).attr("data-mois"));
    });
    this.$root.on("click", '[data-action="annuler-envoi"]', () => this._annuler_envoi());
    this.$root.on("change", 'input[data-action="rattacher"]', (e) => this._rattacher(e));
    this.$root.on("click", '[data-action="facturation-auto"]', () => frappe.set_route("facturation-auto"));
    // Onglet « Mouvements bancaires » : la banque dont on lit le relevé.
    this.$root.on("click", '[data-action="choisir-banque"]', (e) => {
      const banque = $(e.currentTarget).attr("data-banque");
      if (!banque || banque === this.banque) return;
      this.banque = banque;
      this._charger("banque");
    });
    // --- déclaration (estimation) : corriger une hypothèse et recalculer --------
    this.$root.on("click", '[data-action="recalculer-declaration"]', () => this._recalculer_declaration());
    this.$root.on("click", '[data-action="hypotheses-defaut"]', () => this._recalculer_declaration(true));
    this.$root.on("click", '[data-action="verifier-non-envoyees"]',
      () => this._verifier_non_envoyees());

    // --- rattrapage manuel, depuis l'onglet Charges ------------------------------
    this.$root.on("change", '[data-f="mois-origine"]', (e) => {
      this.mois_origine = $(e.currentTarget).val() || null;
      this._charger_anterieures();
    });
    this.$root.on("change", 'input[data-action="rattacher-manuel"]',
      (e) => this._rattacher_manuel(e));
  }

  /** Ouvre le justificatif sans quitter la page — c'est le geste le plus fréquent. */
  _voir_piece(url, nom) {
    if (!url) return;
    const image = /\.(png|jpe?g|gif|webp|bmp)$/i.test(url);
    const d = new frappe.ui.Dialog({ title: nom || "Justificatif", size: "extra-large" });
    d.$body.html(image
      ? `<img src="${frappe.utils.escape_html(url)}" style="max-width:100%;display:block;margin:auto;">`
      : `<iframe src="${frappe.utils.escape_html(url)}"
           style="width:100%;height:78vh;border:0;border-radius:6px;"></iframe>`);
    d.set_primary_action(__("Ouvrir dans un onglet"), () => window.open(url, "_blank"));
    d.show();
    d.$wrapper.find(".modal-dialog").css("max-width", "92vw");
  }

  async _controler(dt, dn, url, $bouton) {
    $bouton.prop("disabled", true).text("…");
    try {
      const r = await frappe.call({
        method: "bank_retenue_sync.api.cloture.controler_justificatif",
        args: { mois: this.mois, document_type: dt, document_name: dn, file_url: url },
        freeze: true,
        freeze_message: __("Lecture du justificatif…"),
      });
      this._montrer_controle(r.message || {});
      // Le résultat est en cache côté serveur : on recharge l'onglet pour que les colonnes
      // « lu » se remplissent partout, plutôt que de rafistoler une seule ligne.
      delete this.cache[`${this.mois}|charges`];
      this._charger("charges");
    } catch (e) {
      frappe.msgprint({ title: __("Contrôle impossible"), message: String(e), indicator: "red" });
      $bouton.prop("disabled", false).text("🔍");
    }
  }

  _montrer_controle(c) {
    if (!c || !c.extrait) return;
    const ligne = (lbl, erp, pdf, ecart) => `<tr><td>${lbl}</td>
      <td class="num">${this._m(erp)}</td><td class="num">${this._m(pdf)}</td>
      <td class="num">${ecart == null ? "" : this._m(ecart)}</td></tr>`;
    const d = new frappe.ui.Dialog({
      title: c.concordant ? __("Justificatif concordant") : __("Écart relevé"),
      size: "large",
    });
    d.$body.html(`
      <div class="fm-scroll"><table class="fm-tbl">
        <thead><tr><th></th><th class="num">Écriture</th><th class="num">PDF</th>
          <th class="num">Écart</th></tr></thead>
        <tbody>
          ${ligne("HT", c.attendu.ht, c.extrait.ht, (c.ecarts || {}).ht)}
          ${ligne("TVA", c.attendu.tva, c.extrait.tva, (c.ecarts || {}).tva)}
          ${ligne("TTC", c.attendu.ttc, c.extrait.ttc, (c.ecarts || {}).ttc)}
        </tbody></table></div>
      <div style="margin-top:10px;font-size:12.5px;">
        <div>Référence — écriture : <b>${this._esc(c.attendu.reference)}</b> ·
          PDF : <b>${this._esc(c.extrait.reference || "—")}</b>
          ${c.reference_ok ? '<span class="fm-badge ok">concorde</span>' : ""}</div>
        <div>Date — écriture : <b>${this._esc(c.attendu.date)}</b> ·
          PDF : <b>${this._esc(c.extrait.date || "—")}</b>
          ${c.date_ok === true ? '<span class="fm-badge ok">concorde</span>'
            : c.date_ok === false ? '<span class="fm-badge warn">diffère</span>' : ""}</div>
        <div>Tiers lu : <b>${this._esc(c.extrait.tiers || "—")}</b>
          ${c.extrait.timbre ? ` · timbre ${this._m(c.extrait.timbre)}` : ""}</div>
        <div class="muted" style="margin-top:6px;">Pièce ${this._esc(c.fichier)} ·
          modèle ${this._esc(c.extrait.modele)}${c.cache ? " · déjà lue" : ""}.
          Aucune écriture n'a été modifiée.</div>
      </div>`);
    d.show();
  }

  async _controler_le_mois() {
    const ok = await new Promise((r) => frappe.confirm(
      `Lire toutes les pièces non encore lues de ${this._esc(this.mois)} ?
       Chaque lecture est un appel payant au modèle.`, () => r(true), () => r(false)));
    if (!ok) return;
    const res = await frappe.call({
      method: "bank_retenue_sync.api.cloture.controler_le_mois",
      args: { mois: this.mois },
    });
    frappe.show_alert({ message: (res.message || {}).message || "Lancé.", indicator: "blue" });
  }

  _periode(d) {
    const p = d && d.periode;
    this.$root.find('[data-role="periode"]').text(
      p ? `Période : ${p.debut} → ${p.fin}` : (d && d.libelle) || ""
    );
  }

  // ---------------------------------------------------------------- chargement

  async _charger(nom) {
    const conf = FM_ONGLETS[nom];
    const $p = this.$root.find(`[data-panneau="${nom}"]`);
    if (!conf.methode) {
      $p.html('<div class="fm-dossier" data-role="dossier">'
        + '<div class="fm-chargement" style="padding:8px;">Lecture de l\u2019état…</div></div>'
        + '<div data-role="mensuel">'
        + '<div class="fm-chargement" style="padding:8px;">Lecture des retards…</div></div>');
      this._suivre_dossier();
      this._charger_mensuel();
      return;
    }
    const cle = this._cle(nom);
    if (this.cache[cle]) {
      $p.html(this[conf.rendu](this.cache[cle]));
      this._apres_rendu(nom);
      return;
    }
    $p.html('<div class="fm-chargement">Chargement…</div>');
    try {
      const r = await frappe.call({
        method: "bank_retenue_sync.api.cloture." + conf.methode,
        args: nom === "banque" ? { mois: this.mois, banque: this.banque } : { mois: this.mois },
      });
      const d = r.message || {};
      this.cache[cle] = d;
      // Le mois ou la banque a changé pendant la lecture : la réponse arrivée en retard ne doit
      // pas recouvrir celle qu'on regarde (deux clics rapides Zitouna → BIAT → Zitouna).
      if (cle !== this._cle(nom)) return;
      this._periode(d);
      $p.html(this[conf.rendu](d));
      this._apres_rendu(nom);
    } catch (e) {
      $p.html(this._erreur(e));
    }
  }

  /** La clé de cache d'un onglet : le mois, et pour la banque, la banque choisie. */
  _cle(nom) {
    return nom === "banque" ? `${this.mois}|banque|${this.banque}` : `${this.mois}|${nom}`;
  }

  /** Le panneau vient d’être réécrit : ce qui n’est pas dans sa donnée doit être remis. */
  _apres_rendu(nom) {
    if (nom !== "charges" || !this.mois_origine) return;
    this.$root.find('[data-f="mois-origine"]').val(this.mois_origine);
    this._charger_anterieures();
  }

  // ---------------------------------------------------------------- déclaration (estimation)

  async _recalculer_declaration(defauts = false) {
    const hyp = {};
    if (!defauts) {
      this.$root.find('[data-hyp]').each((_, el) => { hyp[$(el).data("hyp")] = $(el).val(); });
    }
    const $p = this.$root.find('[data-panneau="declaration"]');
    $p.find('[data-action="recalculer-declaration"]').prop("disabled", true);
    try {
      const r = await frappe.call({ method: "bank_retenue_sync.api.cloture.get_declaration",
        args: { mois: this.mois, hypotheses: JSON.stringify(hyp) } });
      const d = r.message || {};
      this.cache[`${this.mois}|declaration`] = d;
      $p.html(this._rendre_declaration(d));
    } catch (e) {
      $p.html(this._erreur(e));
    }
  }

  _src(src) {
    const lib = { exacte: "exacte", approchee: "approchée", hypothese: "hypothèse" }[src] || src;
    return `<span class="fm-src ${this._esc(src)}">${this._esc(lib)}</span>`;
  }

  _rendre_declaration(d) {
    const e = d.estimation || {};
    const h = d.hypotheses || {};
    const cmp = d.comparaison || {};
    const declare = !!d.declare;
    const nb = (v) => this._m(v);
    const taux = (t) => (t == null ? "" : `${String(t).replace(".", ",")} %`);
    const ecart = (cle) => {
      if (!declare || !cmp[cle]) return "";
      const x = cmp[cle].ecart;
      const cls = Math.abs(x) < 0.01 ? "ok" : (Math.abs(x) < 50 ? "warn" : "bad");
      return `<td class="num">${nb(cmp[cle].declare)}</td><td class="num"><span class="fm-badge ${cls}">${
        x > 0 ? "+" : ""}${nb(x)}</span></td>`;
    };
    const enteteCmp = declare ? `<th class="num">Déclaré</th><th class="num">Écart</th>` : "";
    const colspan = declare ? 7 : 5;

    const ligne = (l, cleCmp) => `<tr>
      <td>${this._esc(l.libelle)}${l.note ? ` <span class="note">— ${this._esc(l.note)}</span>` : ""}</td>
      <td class="num">${l.base == null ? "" : nb(l.base)}</td>
      <td class="num">${taux(l.taux)}</td>
      <td class="num">${nb(l.montant)}</td>
      <td>${this._src(l.source)}</td>${ecart(cleCmp)}</tr>`;
    const tete = `<thead><tr><th>Nature</th><th class="num">Base</th><th class="num">Taux</th>
      <th class="num">Impôt dû</th><th>Source</th>${enteteCmp}</tr></thead>`;

    // --- hypothèses -----------------------------------------------------------------
    const rs = e.retenues || { lignes: [], total: 0 };
    const charges = d.donnees?.charges || {};
    const basesLues = new Set(rs.lignes.filter(l => charges[l.cle] && l.source === "exacte")
      .map(l => l.cle + "_base"));
    const champs = [
      ["salaires_bruts", "Masse salariale brute (DT)"], ["taux_irpp", "IRPP, % du brut"],
      ["taux_css", "C.S.S, % du brut"], ["loyer_base", "Loyer mensuel déclaré (DT)"],
      ["honoraires_base", "Honoraires du comptable (DT)"], ["report", "Report TVA mois précédent (DT)"],
    ].filter(([cle]) => !basesLues.has(cle));
    const hypotheses = `<div class="fm-decl-hyp">
      <div style="flex-basis:100%;font-size:12px;color:var(--text-muted);">
        <b>Hypothèses</b> — ce qu’ERPNext ne connaît pas${h.origine
          ? `, repris de la déclaration de <b>${this._esc(h.origine)}</b>` : " (aucune déclaration connue)"}.
        Corrige, puis recalcule : rien n’est enregistré, c’est une projection.</div>
      ${champs.map(([k, lib]) => `<div class="f"><label>${lib}</label>
        <input type="number" step="0.001" data-hyp="${k}" value="${h[k] == null ? "" : h[k]}"></div>`).join("")}
      <button data-action="recalculer-declaration">Recalculer</button>
      <button class="btn-link" data-action="hypotheses-defaut" style="font-size:12px;">Revenir aux valeurs par défaut</button>
    </div>`;

    // --- retenues + TFP / FOPROLOS ----------------------------------------------------
    const retenues = `<div class="fm-scroll"><table class="fm-tbl">${tete}<tbody>
      ${rs.lignes.map((l) => ligne(l, l.cle)).join("")}
      <tr class="total"><td>Total retenues à la source</td><td></td><td></td><td class="num">${nb(rs.total)}</td><td></td>${ecart("retenues_total")}</tr>
      ${ligne(e.tfp, "tfp")}${ligne(e.foprolos, "foprolos")}
    </tbody></table></div>`;

    // --- TVA --------------------------------------------------------------------------
    const tva = e.tva || { collectee: [], recuperable: [] };
    const tvaTable = `<div class="fm-scroll"><table class="fm-tbl">
      <thead><tr><th>TVA</th><th class="num">Base</th><th class="num">Taux</th><th class="num">TVA</th><th>Source</th>${enteteCmp}</tr></thead>
      <tbody>
      ${tva.collectee.map((t) => `<tr><td>Collectée</td><td class="num">${nb(t.base)}</td><td class="num">${taux(t.taux)}</td>
        <td class="num">${nb(t.tva)}</td><td>${this._src("exacte")}</td>${declare ? "<td></td><td></td>" : ""}</tr>`).join("")}
      <tr class="total"><td>Cumul collectée</td><td class="num">${nb(tva.collectee_base)}</td><td></td>
        <td class="num">${nb(tva.collectee_tva)}</td><td></td>${ecart("tva_collectee_total")}</tr>
      ${tva.recuperable.map((l) => `<tr><td>Récupérable — ${this._esc(l.libelle)}${l.note ? ` <span class="note">— ${this._esc(l.note)}</span>` : ""}</td>
        <td></td><td></td><td class="num">${nb(l.montant)}</td><td>${this._src(l.source)}</td>${declare ? "<td></td><td></td>" : ""}</tr>`).join("")}
      <tr class="total"><td>Cumul récupérable</td><td></td><td></td><td class="num">${nb(tva.recuperable_total)}</td><td></td>${ecart("tva_recuperable")}</tr>
      <tr><td>Report mois précédent</td><td></td><td></td><td class="num">${nb(tva.report)}</td><td>${this._src("hypothese")}</td>${declare ? "<td></td><td></td>" : ""}</tr>
      <tr class="total"><td>${tva.credit ? "Crédit de TVA (à reporter)" : "TVA à payer"}</td><td></td><td></td>
        <td class="num">${nb(tva.credit ? tva.credit : tva.a_payer)}</td><td></td>${ecart("tva_a_payer")}</tr>
      ${ligne(e.suspension, "ventes_suspension")}
    </tbody></table></div>`;

    // --- timbre, TCL, récap -------------------------------------------------------------
    const autres = `<div class="fm-scroll"><table class="fm-tbl">${tete}<tbody>
      ${ligne(e.timbre, "timbre")}${ligne(e.tcl, "tcl")}
    </tbody></table></div>`;
    const r = e.recap || {};
    const recap = this._kpis([
      ["R/S", nb(r.rs), "retenues à la source", ""],
      ["TFP + FOPROLOS", nb((r.tfp || 0) + (r.foprolos || 0)), "sur la masse brute", ""],
      ["TVA", nb(r.tva), tva.credit ? `crédit ${nb(tva.credit)}` : "à payer", ""],
      ["D.T + T.C.L", nb((r.timbre || 0) + (r.tcl || 0)), `${e.timbre ? e.timbre.base : 0} facture(s)`, ""],
      ["Total déclaration", nb(r.total), declare && cmp.total ? `déclaré ${nb(cmp.total.declare)} · écart ${cmp.total.ecart > 0 ? "+" : ""}${nb(cmp.total.ecart)}` : "estimation", declare && cmp.total && Math.abs(cmp.total.ecart) < 150 ? "ok" : (declare ? "warn" : "")],
    ]);

    const consigne = `<div class="fm-note" style="margin-bottom:12px;">Projection de la déclaration mensuelle de
      <b>${this._esc(d.libelle)}</b> à partir des factures et charges saisies à ce jour. Une ligne
      <span class="fm-src exacte">exacte</span> sort telle quelle de la base ; <span class="fm-src approchee">approchée</span>,
      la base la porte mais pas découpée comme le comptable ; <span class="fm-src hypothese">hypothèse</span>, ERPNext
      ne la connaît pas.${declare ? ` Le projet du comptable de ce mois est connu (${this._esc(d.declare.source)}) :
      la colonne « Déclaré » et l’écart mesurent ce que la base sait.` : ""}</div>`;

    return consigne + hypotheses + recap
      + `<div class="fm-decl">
           <div>${this._sous("Retenues à la source · TFP · FOPROLOS")}${retenues}</div>
           <div>${this._sous("TVA")}${tvaTable}</div>
           <div>${this._sous("Droit de timbres · T.C.L")}${autres}</div>
         </div>`;
  }

  // ---------------------------------------------------------------- caisse

  _rendre_caisse(d) {
    if (!d.disponible) return this._indispo(d.message);
    const t = d.totaux;
    const o = d.origine || {};
    // Le code couleur est celui de la page « Caisse Espèces » : vert ce qui entre, rouge ce qui
    // sort, violet ce qui part en banque, bleu les soldes. Deux écrans sur la même donnée
    // doivent se lire de la même façon, sinon on les compare à la main à chaque fois.
    const kpis = this._kpis([
      ["Solde d'ouverture", this._m(t.ouverture),
        o.veille ? `au ${o.veille}` : "solde d'origine du réglage", "bleu"],
      ["Entrées ventes espèces", this._m(t.entrees), `${d.entrees.length} encaissement(s)`, "vert"],
      ["Sorties achats", this._m(t.achats), `${d.achats.length} ligne(s)`, "rouge"],
      ["Sorties dépenses", this._m(t.depenses), `${d.depenses.length} ligne(s)`, "rouge"],
      ["Versements banque", this._m(t.versements), `${d.versements.length} versement(s)`,
        "violet"],
      ["Solde de clôture", this._m(t.cloture), `mouvement du mois ${this._m(t.mouvement)}`,
        "bleu"],
    ]);

    const filiation = o.date
      ? `<div class="fm-note">Ouverture reconstituée depuis l'origine de la caisse :
         solde du ${o.date} (${this._m(o.solde)}) ${o.cumul_anterieur >= 0 ? "+" : "−"}
         ${this._m(Math.abs(o.cumul_anterieur))} de mouvements jusqu'au ${o.veille || o.date}.
         C'est la même chaîne que la page <a href="/app/caisse-especes">Caisse Espèces</a> :
         à son dernier mois, la clôture ci-dessus retombe sur son solde.</div>`
      : `<div class="fm-note alerte">Aucune date d'origine dans le réglage de la caisse :
         l'ouverture affichée est le solde initial brut, elle ne tient pas compte des mois
         antérieurs.</div>`;

    const exclus = (d.versements_ecartes || []).length
      ? `<div class="fm-note">${d.versements_ecartes.length} versement(s) de ce mois écarté(s)
         par le réglage de la caisse : ${this._esc(d.versements_ecartes
           .map((v) => v.journal_entry_number).join(", "))}.</div>` : "";

    // Trois colonnes côte à côte, comme la page Caisse Espèces : entrées, sorties, versements.
    // Empilées, on ne voyait plus le mouvement d'ensemble — or c'est tout l'intérêt de l'image.
    const colonnes = `<div class="fm-colonnes">
      ${this._bloc_caisse("vert", "▲ Entrées — ventes payées en espèces", t.entrees, [
        ["Date", "date"], ["N° facture", "invoice_number"], ["Client", "client"],
      ], d.entrees, "Sales Invoice", "erp_name", "Aucune entrée espèces sur le mois.")}

      ${this._bloc_caisse("rouge", "▼ Sorties — achats & dépenses en espèces",
        this._m2(t.achats + t.depenses),
        [["Date", "date"], ["Réf / Écriture", "_ref"], ["Fournisseur / Libellé", "_libelle"]],
        [...d.achats.map((r) => ({ ...r, _groupe: "Achats", _ref: r.invoice_number,
                                   _libelle: r.supplier })),
         ...d.depenses.map((r) => ({ ...r, _groupe: "Dépenses", _ref: r.journal_entry_number,
                                     _libelle: r.description }))],
        null, null, "Aucune sortie en espèces sur le mois.")}

      ${this._bloc_caisse("violet", "↓ Versements caisse → banque", t.versements, [
        ["Date", "date"], ["Réf écriture", "journal_entry_number"], ["Libellé", "description"],
      ], d.versements.concat((d.versements_ecartes || []).map((v) => ({ ...v, _ecarte: 1 }))),
        "Journal Entry", "journal_entry_number", "Aucun versement sur le mois.")}
    </div>`;

    return kpis + filiation + exclus + colonnes;
  }

  /** Un bloc de la caisse : en-tête coloré, total à droite, tableau à colonnes nommées. */
  _bloc_caisse(couleur, titre, total, colonnes, rows, doctype, champ_lien, vide) {
    const entete = colonnes.map(([lbl]) => `<th>${this._esc(lbl)}</th>`).join("")
      + '<th class="num">Montant</th>';

    let corps = "";
    let groupe = null;
    for (const r of rows || []) {
      if (r._groupe && r._groupe !== groupe) {
        groupe = r._groupe;
        corps += `<tr class="fm-sep"><td colspan="${colonnes.length + 1}">${
          this._esc(groupe)}</td></tr>`;
      }
      const cellules = colonnes.map(([, champ]) => {
        const v = r[champ];
        if (champ === champ_lien && doctype && v) return `<td>${this._lien(doctype, v)}</td>`;
        return `<td>${this._esc(v == null ? "" : String(v))}</td>`;
      }).join("");
      corps += `<tr class="${r._ecarte ? "ecarte" : ""}">${cellules}
        <td class="num">${this._m(r.montant)}</td></tr>`;
    }

    const table = corps
      ? `<div class="fm-scroll"><table class="fm-tbl">
           <thead><tr>${entete}</tr></thead><tbody>${corps}</tbody></table></div>`
      : `<div class="fm-vide">${this._esc(vide)}</div>`;

    const somme = typeof total === "number" ? this._m(total) : total;
    return `<div class="fm-bloc ${couleur}">
      <h4><span>${this._esc(titre)}</span><span>${somme}</span></h4>${table}</div>`;
  }

  _m2(v) { return this._m(Math.round((parseFloat(v) || 0) * 1000) / 1000); }

  // ---------------------------------------------------------------- banque

  _rendre_banque(d) {
    const kpi = d.kpi || {};
    const compte = (sens, statut) => ((kpi[sens] || {})[statut] || {}).nb || 0;
    const montant = (sens, statut) => ((kpi[sens] || {})[statut] || {}).montant || 0;
    const orph = compte("Debit", "Orphelin") + compte("Credit", "Orphelin");
    const ident = compte("Debit", "Identifie") + compte("Credit", "Identifie");
    const averif = compte("Debit", "A verifier") + compte("Credit", "A verifier");
    const ecarts = d.ecarts || {};
    const banque = d.banque || this.banque;

    const tuiles = [
      ["Mouvements du mois", d.total, `registre ${banque} au ${d.asof || "—"}`, ""],
      ["Identifiés", ident, this._m(montant("Debit", "Identifie") + montant("Credit", "Identifie")),
        "ok"],
      ["Orphelins", orph, this._m(montant("Debit", "Orphelin") + montant("Credit", "Orphelin")),
        orph ? "bad" : "ok"],
    ];
    // Une ligne « à vérifier » (libellé que la banque n'avait jamais employé) reste à traiter
    // comme un orphelin : elle a sa tuile dès qu'il y en a une.
    if (averif) {
      tuiles.push(["À vérifier", averif,
        this._m(montant("Debit", "A verifier") + montant("Credit", "A verifier")), "warn"]);
    }
    tuiles.push(["Écarts de paiement", ecarts.nb || 0,
      `au-delà de ${this._m(d.seuil_ecart)} — ${this._m(ecarts.montant)}`,
      (ecarts.nb || 0) ? "warn" : "ok"]);
    const kpis = this._kpis(tuiles);

    const lien = `<div class="fm-note">Ce volet est une synthèse du tableau de bord
      <a href="/app/identification-bancaire">Identification bancaire</a>, borné au mois.
      Le rapprochement lui-même s'y fait — ici on ne fait que constater ce qu'il reste.</div>`;

    const orphelins = d.orphelins_total
      ? this._sous(`Orphelins du mois (${d.orphelins_total})`)
        + this._mouvements(d.orphelins)
      : "";

    return this._choix_banque(d) + kpis + lien + orphelins
      + this._sous(`Relevé ${banque} du mois — ${d.total} mouvement(s)`)
      + this._mouvements(d.mouvements, `Aucun mouvement ${banque} sur ce mois.`);
  }

  /** Une banque à la fois : un bouton par banque, avec ce qu'elle porte sur le mois. */
  _choix_banque(d) {
    const banques = d.banques || [];
    if (banques.length < 2) return "";
    const choisie = d.banque || this.banque;
    return `<div class="fm-banques">${banques.map((b) => `
      <button class="fm-banque ${b.banque === choisie ? "actif" : ""}" data-action="choisir-banque"
              data-banque="${this._esc(b.banque)}">
        <b>${this._esc(b.banque)}</b>
        <span class="nb">${b.total} mouvement(s)</span>
        ${b.a_traiter
          ? `<span class="pastille alerte" title="orphelins ou à vérifier">${b.a_traiter} à traiter</span>`
          : ""}
      </button>`).join("")}</div>`;
  }

  _mouvements(rows, vide) {
    if (!rows || !rows.length) {
      return `<div class="fm-vide">${this._esc(vide || "Aucune ligne.")}</div>`;
    }
    const seuil = parseFloat(this.cache[this._cle("banque")]?.seuil_ecart) || 0;
    const corps = rows.map((r) => {
      const ecart = parseFloat(r.ecart) || 0;
      return `<tr>
      <td>${r.date || ""}</td>
      <td>${this._esc(r.operation || "")}</td>
      <td class="muted">${this._esc(r.reference || "")}</td>
      <td class="num">${r.debit ? this._m(r.debit) : ""}</td>
      <td class="num">${r.credit ? this._m(r.credit) : ""}</td>
      <td>${this._esc(r.categorie || "")}</td>
      <td><span class="fm-badge ${r.statut === "Identifie" ? "ok"
        : r.statut === "Orphelin" ? "bad" : "neutre"}">${
        FM_STATUT_LABEL[r.statut] || r.statut || ""}</span></td>
      <td>${r.document_name
        ? this._lien(r.document_type, r.document_name) : '<span class="muted">—</span>'}</td>
      <td>${this._reglement(r.reglement, seuil)}</td>
      <td class="num">${r.montant_document ? this._m(r.montant_document) : ""}</td>
      <td class="num">${ecart
        ? (Math.abs(ecart) > seuil
          ? `<span class="fm-badge bad">${this._m(ecart)}</span>`
          : `<span class="muted">${this._m(ecart)}</span>`)
        : ""}</td>
      <td class="muted">${this._esc(r.raison || "")}</td>
    </tr>`;
    }).join("");
    return `<div class="fm-scroll"><table class="fm-tbl"><thead><tr>
      <th>Date</th><th>Libellé</th><th>Référence</th><th class="num">Débit</th>
      <th class="num">Crédit</th><th>Catégorie</th><th>Statut</th><th>Pièce</th>
      <th>Règlement</th><th class="num">Montant ERP</th><th class="num">Écart</th><th>Raison</th>
      </tr></thead><tbody>${corps}</tbody></table></div>`;
  }

  /** Ce qu'un mouvement a payé : sans ça, « ACC-PAY-… » ou « ACC-JV-… » ne dit rien. */
  _reglement(d, seuil) {
    if (!d) return '<span class="muted">—</span>';

    // Échéance de prêt ou de leasing : ce qu'on veut savoir, c'est DE QUEL contrat il s'agit.
    // La colonne Pièce porte déjà l'écriture ; la répéter ici n'apprendrait rien.
    const contrat = d.contrat
      ? `<div class="fm-regl-contrat"><span class="fm-badge neutre">${
          this._esc(d.contrat.type || "Contrat")}</span> ${this._esc(d.contrat.libelle)}${
          d.contrat.reference ? ` <span class="muted">${this._esc(d.contrat.reference)}</span>` : ""
        }</div>`
      : "";

    if (!(d.lignes || []).length) {
      // Écriture de journal : pas de facture derrière, la note EST la description.
      const note = d.note
        ? `<div class="fm-regl-note">${this._esc(d.note)}</div>`
        : (contrat ? "" : '<span class="muted">—</span>');
      return contrat + note;
    }

    const lignes = d.lignes.map((l) => {
      const partiel = Math.abs((parseFloat(l.total) || 0) - (parseFloat(l.alloue) || 0)) > 0.01;
      // Le lien porte le LIBELLÉ, pas le nom interne ERPNext : « Achat 1572 — fournisseur »
      // se lit, « ACC-PINV-2026-00075 » se déchiffre. La pièce reste cliquable.
      return `<div class="fm-regl">
        ${l.tiers ? `<span class="tiers">${this._esc(l.tiers)}</span>` : ""}
        ${this._lien_texte(l.document_type, l.document_name, l.libelle)}
        ${l.piece ? `<span class="piece">${this._esc(l.piece)}</span>` : ""}
        <span class="mt">${this._m(l.alloue)}${partiel
          ? ` <span class="fm-badge warn">sur ${this._m(l.total)}</span>` : ""}</span>
      </div>`;
    }).join("");

    // Un bordereau porte plusieurs règlements : on nomme le bordereau, puis on liste ce qu'il
    // contient. Et si la somme des règlements retrouvés ne fait pas le crédit, on le dit.
    const entete = d.bordereau
      ? `<div class="fm-regl-ref">${this._lien_texte("Encaissement Paiement", d.bordereau,
          `Bordereau ${d.bordereau}`)}${d.reference
          ? ` · ${this._esc(d.reference)}` : ""}</div>`
      : (d.reference ? `<div class="fm-regl-ref">${this._esc(d.reference)}</div>` : "");
    // Le crédit dépasse presque toujours la somme allouée d'environ 1 DT : c'est le timbre
    // prélevé à la source. Le signaler en rouge sur douze lignes chaque mois, c'est crier au
    // loup — même seuil que la colonne Écart, donc discret en dessous, alerte au-dessus.
    const ecart = parseFloat(d.reste) || 0;
    const reste = Math.abs(ecart) > 0.01
      ? `<div class="fm-regl"><span class="${Math.abs(ecart) > (seuil || 0)
          ? "fm-badge warn" : "muted"}">non rattaché ${this._m(ecart)}</span></div>`
      : "";
    return contrat + entete + lignes + reste;
  }

  // ---------------------------------------------------------------- factures

  _rendre_factures(d) {
    const t = d.totaux;
    const n = d.numerotation || {};
    const trous = (n.trous_total || 0);
    const doublons = (n.doublons || []).length;
    const hors = (n.hors_mois_total || 0);

    const kpis = this._kpis([
      ["Factures", t.nombre, `n° ${n.premier ?? "—"} → ${n.dernier ?? "—"}`, ""],
      ["Total HT", this._m(t.ht), "", ""],
      ["Total TVA", this._m(t.tva), "", ""],
      ["Total TTC", this._m(t.ttc), "", "ok"],
      ["Réglé", this._m(t.regle), `reste dû ${this._m(t.reste_du)}`,
        t.reste_du > 0 ? "warn" : "ok"],
      ["Espèces présumées", this._m(t.presume),
        `${t.factures_presumees} facture(s) sans pièce`, t.presume > 0 ? "warn" : "ok"],
      ["Trous / doublons", `${trous} / ${doublons}`,
        trous || doublons ? "à vérifier avant remise" : "série continue",
        trous || doublons ? "bad" : "ok"],
    ]);

    const alertes = [];
    if (Math.abs(t.ecart_base) > 0.01 || Math.abs(t.ecart_tva) > 0.01) {
      alertes.push(`<div class="fm-note alerte"><b>Écart de ventilation</b> — base
        ${this._m(t.ecart_base)}, TVA ${this._m(t.ecart_tva)}. La somme des bases par taux ne
        retombe pas sur le total HT des factures. L'écart est affiché, pas absorbé.</div>`);
    }
    if (t.factures_par_division) {
      alertes.push(`<div class="fm-note">${t.factures_par_division} facture(s) ventilée(s) par
        division faute de détail par article : la base est reconstituée à partir du montant de
        TVA, elle est approchée.</div>`);
    }
    if (t.presume) {
      alertes.push(`<div class="fm-note">${this._m(t.presume)} imputé(s) en espèces sur
        ${t.factures_presumees} facture(s) au titre du reste dû : <b>aucune pièce comptable
        n'existe derrière ce montant</b>, et aucune n'a été créée. La colonne « Reste dû » reste
        le solde réel.</div>`);
    }
    if (trous) {
      alertes.push(`<div class="fm-note alerte"><b>${trous} numéro(s) manquant(s)</b> dans la
        série : ${this._esc((n.trous || []).join(", "))}.</div>`);
    }
    if (doublons) {
      const det = n.doublons_detail || {};
      const libelle = (num) => {
        const d = det[String(num)] || {};
        const ou = [];
        if ((d.dans_le_mois || 0) > 1) ou.push(`${d.dans_le_mois} fois dans le mois`);
        if ((d.ailleurs || []).length) ou.push(`aussi sur une facture du ${
          d.ailleurs.map((x) => frappe.datetime.str_to_user(x)).join(", ")}`);
        return `${num}${ou.length ? " (" + ou.join(" ; ") + ")" : ""}`;
      };
      alertes.push(`<div class="fm-note alerte"><b>${doublons} numéro(s) en double</b> — deux
        factures portent le même numéro, il faut en renuméroter une avant remise :
        ${this._esc((n.doublons || []).map(libelle).join(", "))}.</div>`);
    }
    if (hors) {
      alertes.push(`<div class="fm-note">${hors} numéro(s) de la série sont portés par des
        factures datées d'un autre mois (elles figurent dans le dossier de ce mois-là, la série
        globale reste continue) : ${this._esc((n.hors_mois || []).join(", "))}.</div>`);
    }

    const taux = (t.taux || []).map((x) =>
      `<tr><td>${x.taux}&nbsp;%</td><td class="num">${this._m(x.base)}</td>
       <td class="num">${this._m(x.tva)}</td></tr>`).join("");
    const ventilation = `<div class="fm-scroll"><table class="fm-tbl">
      <thead><tr><th>Taux</th><th class="num">Base</th><th class="num">TVA</th></tr></thead>
      <tbody>${taux}
        <tr><td class="muted">Exonéré / hors champ</td>
            <td class="num">${this._m(t.base_exoneree)}</td><td class="num">—</td></tr>
        <tr><td class="muted">Autres taxes${(t.autres_taxes_libelles || []).length
          ? ` (${this._esc(t.autres_taxes_libelles.join(", "))})` : ""}</td>
            <td class="num">—</td><td class="num">${this._m(t.autres_taxes)}</td></tr>
      </tbody>
      <tfoot><tr><td>Total</td><td class="num">${this._m(t.total_base)}</td>
        <td class="num">${this._m(t.total_tva + (t.autres_taxes || 0))}</td></tr></tfoot>
      </table></div>`;

    const lignes = (d.factures || []).map((f) => `<tr>
      <td><b>${this._esc(f.nom_dossier)}</b></td>
      <td class="muted">${f.date}</td>
      <td>${this._esc(f.client_nom)}</td>
      <td class="num">${this._m(f.ht)}</td>
      <td class="num">${this._m(f.tva)}</td>
      <td class="num"><b>${this._m(f.ttc)}</b></td>
      <td class="num">${this._m(f.regle)}</td>
      <td class="num">${f.reste_du > 0
        ? `<span class="fm-badge warn">${this._m(f.reste_du)}</span>` : "—"}</td>
      <td>${this._paiements_facture(f.paiements)}</td>
      <td>${this._lien("Sales Invoice", f.facture)}</td>
    </tr>`).join("");

    const table = (d.factures || []).length
      ? `<div class="fm-scroll"><table class="fm-tbl"><thead><tr>
          <th>Nom facture</th><th>Date</th><th>Client</th><th class="num">HT</th>
          <th class="num">TVA</th><th class="num">TTC</th><th class="num">Réglé</th>
          <th class="num">Reste dû</th><th>Paiements</th><th>Pièce</th>
          </tr></thead><tbody>${lignes}</tbody>
          <tfoot><tr><td colspan="3">${t.nombre} facture(s)</td>
            <td class="num">${this._m(t.ht)}</td><td class="num">${this._m(t.tva)}</td>
            <td class="num">${this._m(t.ttc)}</td><td class="num">${this._m(t.regle)}</td>
            <td class="num">${this._m(t.reste_du)}</td><td colspan="2"></td></tr></tfoot>
          </table></div>`
      : '<div class="fm-vide">Aucune facture soumise sur ce mois.</div>';

    return kpis + alertes.join("")
      + this._sous("Ventilation par taux") + ventilation
      + this._sous("Factures du mois") + table;
  }

  /** Les règlements d'une facture : mode, n° de pièce, référence bancaire, montant. */
  _paiements_facture(liste) {
    if (!liste || !liste.length) return '<span class="muted">—</span>';
    return liste.map((p) => {
      const presume = parseFloat(p.presume) || 0;
      // La part présumée est signalée sur la ligne : le total équilibre, mais on voit
      // exactement combien n'a aucune pièce derrière lui.
      const marque = presume
        ? (presume >= (parseFloat(p.montant) || 0)
          ? ' <span class="fm-badge warn">présumé</span>'
          : ` <span class="fm-badge warn">dont ${this._m(presume)} présumé</span>`)
        : "";
      const corps = p.piece
        ? this._lien_texte("Payment Entry", p.payment_entry, p.piece)
        : (p.nombre > 1
          ? `<span class="lbl">${p.nombre} versements</span>`
          : (p.nombre
            ? this._lien_texte("Payment Entry", p.payment_entry, "règlement")
            : '<span class="lbl">sans pièce</span>'));
      return `<div class="fm-regl">
        <span class="tiers">${this._esc(p.mode)}</span>
        ${corps}${marque}
        ${p.banque ? `<span class="piece">${this._esc(p.banque)}</span>` : ""}
        <span class="mt">${this._m(p.montant)}</span>
      </div>`;
    }).join("");
  }

  // ---------------------------------------------------------------- dossier

  async _suivre_dossier() {
    const $b = this.$root.find('[data-role="dossier"]');
    if (!$b.length) return;
    let d;
    try {
      d = (await frappe.call({
        method: "bank_retenue_sync.api.cloture.get_dossier",
        args: { mois: this.mois },
      })).message || {};
    } catch (e) {
      $b.html(this._erreur(e));
      return;
    }
    if (this.mois !== d.mois) return;
    const statut = (d.etat || {}).statut;
    $b.html(this._rendu_dossier(d));
    // Le bloc vient d’être réécrit — toutes les 4 s tant qu’un job tourne. La comparaison
    // affichée vit en mémoire, pas dans la réponse : sans ce rappel, elle disparaîtrait au
    // premier rafraîchissement.
    this._rendre_comparaison();

    // ⚠️ LA FIN DOIT SE DIRE. Sans ce signal, la seule façon de savoir que la constitution
    // avait abouti était de remarquer qu'une ligne de plus était apparue dans la liste des
    // archives — invisible si on regardait ailleurs pendant les deux minutes du job.
    if (this._precedent === "en cours" && statut !== "en cours") {
      if (statut === "termine") {
        const r = (d.etat || {}).resume || {};
        frappe.show_alert({
          message: __("Dossier de {0} constitué : {1} pièces, {2} Mo", [
            this.mois, r.pieces || 0, ((r.taille || 0) / 1048576).toFixed(1)]),
          indicator: "green",
        }, 10);
      } else if (statut === "echec") {
        frappe.msgprint({
          title: __("La constitution a échoué"), indicator: "red",
          message: frappe.utils.escape_html((d.etat || {}).erreur || ""),
        });
      }
    }
    this._precedent = statut;

    const encours = statut === "en cours";
    this._arreter_suivi();
    if (encours) this._timer = setTimeout(() => this._suivre_dossier(), 4000);
  }

  _arreter_suivi() {
    if (this._timer) clearTimeout(this._timer);
    this._timer = null;
  }

  _rendu_dossier(d) {
    const e = d.etat || {};
    const encours = e.statut === "en cours";
    const bouton = this.peut_generer
      ? `<button data-action="generer" ${encours ? "disabled" : ""}>
           ${encours ? "Constitution en cours…"
             : (e.statut === "echec" ? "Relancer la constitution" : "Constituer le dossier")}
         </button>`
      : '<span class="muted" style="font-size:12px;">Constitution réservée aux gestionnaires comptables.</span>';

    let corps = "";
    if (encours) {
      corps = `<div class="fm-jauge"><span style="width:${e.avancement || 0}%"></span></div>
        <div class="muted" style="font-size:12px;">${this._esc(e.etape || "")} —
        ${e.avancement || 0} %</div>`;
    } else if (e.statut === "termine") {
      const r = e.resume || {};
      corps = `<div class="fm-note" style="border-color:rgba(40,167,69,.4);
        background:rgba(40,167,69,.07);"><b>✅ Dossier constitué</b> —
        ${r.pieces || 0} pièces, ${((r.taille || 0) / 1048576).toFixed(1)} Mo,
        en ${r.secondes || 0} s.<br>
        ${r.factures || 0} facture(s), ${r.charges || 0} ligne(s) de charge,
        ${r.sans_justificatif || 0} sans justificatif exigible.
        <span class="muted">Terminé le ${this._esc(e.fin || "")}.</span></div>`;
    } else if (e.statut === "echec") {
      corps = `<div class="fm-note alerte"><b>❌ La constitution a échoué</b><br>
        ${this._esc(e.erreur || "")}<br>
        <span class="muted">Rien n'a été enregistré. Relance quand la cause est levée.</span>
        </div>`;
    }
    if ((e.erreurs || []).length) {
      corps += `<div class="fm-note alerte"><b>${e.erreurs.length} PDF non produit(s)</b> —
        le reste de l'archive est complet.<br>${this._esc(e.erreurs.slice(0, 5).join(" · "))}</div>`;
    }

    const archives = (d.archives || []).length
      // Le lien passe par la page, pas par `file_url` : l'archive est un fichier privé créé par
      // le worker, donc appartenant à Administrator, et Frappe la refusait à tout le monde
      // d'autre — « 403 Forbidden » sur un dossier qu'on venait de demander.
      ? `<div class="archives"><b>Archives de ce mois</b>${(d.archives || []).map((a) =>
          `<div class="arch"><a href="/api/method/bank_retenue_sync.api.cloture.telecharger_dossier?${
            new URLSearchParams({ mois: this.mois, fichier: a.name }).toString()
          }">${this._esc(a.file_name)}</a>
           <span class="muted"> — ${frappe.datetime.str_to_user(a.creation)} · ${
            (a.file_size / 1048576).toFixed(1)} Mo</span>
           <span class="spacer"></span>${this.peut_generer
            ? `<button class="fm-piece" data-action="supprimer-archive"
                 data-fichier="${this._esc(a.name)}" data-nom="${this._esc(a.file_name)}"
                 ${encours ? "disabled" : ""}
                 title="Supprimer définitivement cette archive">Supprimer</button>` : ""}
          </div>`).join("")}
         </div>${this._comparateur(d)}`
      : '<div class="muted" style="font-size:12px;">Aucune archive pour ce mois.</div>';

    return `<div class="tete"><b>Dossier du mois</b>${bouton}</div>${corps}${archives}
      <div class="muted" style="font-size:11.5px;">Caisse espèces, récapitulatif des ventes,
      liste des charges, identification bancaire (une feuille par banque : Zitouna, BIAT), un
      PDF par facture, les justificatifs des charges, un manifeste des pièces embarquées — et
      les relevés PDF (Zitouna, BIAT) si tu les demandes. Chaque constitution crée une
      archive datée : elle n\u2019écrase pas la précédente.</div>`;
  }

  /** Le sélecteur de comparaison : quelles charges du mois cette archive-là n’a PAS. */
  _comparateur(d) {
    const options = ['<option value="">— choisir une archive —</option>']
      .concat((d.archives || []).map((a) =>
        `<option value="${this._esc(a.name)}">${this._esc(a.file_name)}</option>`)).join("");
    return `<div class="fm-comparer">
        <label>Comparer les charges du mois avec :</label>
        <select data-f="archive-comparer">${options}</select>
      </div>
      <div data-role="comparaison"></div>`;
  }

  /** La comparaison vit en mémoire : le bloc Dossier se réécrit, elle doit y revenir. */
  _rendre_comparaison() {
    const $c = this.$root.find('[data-role="comparaison"]');
    if (!$c.length) return;
    const d = this._comparaison;
    if (!d || d.mois !== this.mois) { $c.empty(); return; }
    this.$root.find('[data-f="archive-comparer"]').val(d.fichier);
    $c.html(this._rendu_comparaison(d));
  }

  async _comparer_archive(fichier) {
    this._archive_comparee = fichier || null;
    if (!fichier) {
      this._comparaison = null;
      this._rendre_comparaison();
      return;
    }
    this.$root.find('[data-role="comparaison"]')
      .html('<div class="fm-chargement">Lecture de l’archive…</div>');
    // ⚠️ LE MOIS OU L’ARCHIVE ONT PU CHANGER PENDANT LA LECTURE D’UN ZIP DE TRENTE MÉGAOCTETS —
    // ET ÇA VAUT AUSSI POUR L’ÉCHEC. Une comparaison A qui échoue après le succès d’une
    // comparaison B effaçait le résultat de B et affichait l’erreur de A : la péremption se
    // vérifie donc AVANT toute écriture, des deux côtés du try. Et le conteneur se retrouve
    // après l’attente, jamais avant : le bloc Dossier se réécrit tout seul toutes les 4 s.
    const demande = `${this.mois}|${fichier}`;
    const perimee = () => demande !== `${this.mois}|${this._archive_comparee}`;
    let d;
    try {
      d = (await frappe.call({
        method: "bank_retenue_sync.api.cloture.comparer_archive",
        args: { mois: this.mois, fichier },
      })).message || {};
    } catch (e) {
      if (perimee()) return;
      this._comparaison = null;
      this.$root.find('[data-role="comparaison"]').html(this._erreur(e));
      return;
    }
    if (perimee()) return;
    this._comparaison = d;
    this._rendre_comparaison();
  }

  _rendu_comparaison(d) {
    const manque = d.manquantes || [];
    const parties = d.disparues || [];
    const tm = d.totaux_manquantes || {};
    const td = d.totaux_disparues || {};

    // ⚠️ LA MÉTHODE SE DIT, TOUJOURS. Un rapprochement par (date, tiers, montant) signale comme
    // manquante une pièce corrigée après l’envoi : le chiffre ne se lit pas de la même façon
    // selon qu’il vient d’un manifeste ou d’une empreinte.
    const methode = d.methode === "manifeste"
      ? "comparaison pièce par pièce (manifeste de l’archive)"
      : `comparaison par date, tiers et montant (${
        d.manifeste_message || "archive sans manifeste"})`;

    // ⚠️ UN JUSTIFICATIF RETROUVÉ N’EST PAS UNE PREUVE D’ENVOI. Deux écritures peuvent porter
    // chacune leur « scan.pdf » : la ligne reste annoncée manquante, et c’est à l’œil de
    // trancher. On le dit, plutôt que de retirer la ligne sur cette seule foi.
    const indices = d.avec_indice_piece
      ? ` <b>${d.avec_indice_piece}</b> d’entre elles portent un justificatif que l’archive
          contient aussi : leur date, leur tiers ou leur montant ont pu changer depuis l’envoi.
          À vérifier une par une avant de conclure qu’elles n’ont pas été envoyées.`
      : "";

    const entete = `<div class="fm-note"><b>${manque.length} charge(s) absente(s) de
      ${this._esc(d.nom_fichier || "")}</b> — TTC ${this._m(tm.ttc)}.
      ${d.nb_mois || 0} ligne(s) au mois, ${d.nb_archive || 0} dans l’archive ·
      <span class="muted">${this._esc(methode)}.</span>${indices}</div>`;

    const corps = manque.map((l) => `<tr>
      <td class="muted">${this._esc(l.date || "")}</td>
      <td><b>${this._esc(l.reference || "")}</b></td>
      <td>${this._esc(l.tiers || "")}</td>
      <td class="muted">${this._esc(l.categorie || l.bloc_titre || "")}</td>
      <td class="num"><b>${this._m(l.ttc)}</b></td>
      <td>${this._justificatif(l, false)}</td>
      <td>${l.deja_remise
        ? `<span class="fm-badge neutre">déjà rattachée au dossier de ${
            this._esc(l.libelle_porteur || l.rattachee_a)}</span>`
        : '<span class="fm-badge bad">à rattraper</span>'}${this._indice_piece(l)}</td>
      <td>${this._lien(l.document_type, l.document_name)}</td>
    </tr>`).join("");

    const table = manque.length
      ? `<div class="fm-scroll"><table class="fm-tbl"><thead><tr>
           <th>Date</th><th>Référence export</th><th>Tiers</th><th>Catégorie</th>
           <th class="num">TTC</th><th>Justificatif</th><th>Statut</th><th>Pièce</th>
           </tr></thead><tbody>${corps}</tbody>
           <tfoot><tr><td colspan="4">${manque.length} charge(s) absente(s)</td>
             <td class="num">${this._m(tm.ttc)}</td><td colspan="3"></td></tr></tfoot>
         </table></div>
         <div class="muted" style="font-size:12px;">Une charge « à rattraper » se joint depuis le
         mois suivant, onglet <b>Charges</b>, encart « Joindre des charges d’un mois antérieur » :
         elle y paraîtra dans un sous-bloc « Retards de … », sans gonfler le total du mois
         porteur.</div>`
      : '<div class="fm-vide">Toutes les charges du mois sont dans cette archive.</div>';

    // Ce que l’archive porte et que le mois n’a plus : une pièce annulée, corrigée, ou recomptée
    // depuis. Ça ne manque à personne, mais ça explique un écart de total.
    const rows_parties = parties.map((l) => `<tr>
      <td class="muted">${this._esc(l.date || "")}</td>
      <td>${this._esc(l.reference || "")}</td>
      <td>${this._esc(l.tiers || "")}</td>
      <td class="muted">${this._esc(l.categorie || l.bloc_titre || "")}</td>
      <td class="num">${this._m(l.ttc)}${this._indice_piece(l)}</td>
      <td>${this._lien(l.document_type, l.document_name)}</td>
    </tr>`).join("");
    const bloc_parties = parties.length
      ? this._sous(`Dans l’archive, plus dans le mois — ${parties.length} ligne(s) · TTC ${
          this._m(td.ttc)}`)
        + `<div class="fm-scroll"><table class="fm-tbl"><thead><tr>
             <th>Date</th><th>Référence export</th><th>Tiers</th><th>Catégorie</th>
             <th class="num">TTC</th><th>Pièce</th></tr></thead>
             <tbody>${rows_parties}</tbody></table></div>`
      : "";

    return entete + table + bloc_parties;
  }

  /** Le justificatif retrouvé de l’autre côté : une piste à vérifier, pas un verdict.
   *
   * ⚠️ CE N’EST PAS « ELLE A ÉTÉ ENVOYÉE ». Deux écritures peuvent porter chacune leur
   * « scan.pdf » : un nom de fichier commun ne fait pas deux fois la même charge. La ligne reste
   * donc dans sa liste, avec de quoi aller vérifier — le rapprochement, lui, ne tient qu’à la
   * date, au tiers et au montant.
   */
  _indice_piece(l) {
    const noms = l.indices_piece || [];
    if (!noms.length) return "";
    return `<div class="fm-regl-note" title="${this._esc(noms.join(" · "))}">justificatif
      ${this._esc(noms[0])}${noms.length > 1 ? ` +${noms.length - 1}` : ""} présent des deux
      côtés — à vérifier</div>`;
  }

  /** ⚠️ IRRÉVERSIBLE : `File.on_trash` efface le ZIP du disque, pas seulement sa fiche. */
  async _supprimer_archive(fichier, nom) {
    const ok = await new Promise((r) => frappe.confirm(
      `Supprimer définitivement l’archive <b>${this._esc(nom)}</b> ?
       Le fichier ZIP sera effacé du serveur : c’est irréversible, et cette archive a pu être
       remise au comptable.`,
      () => r(true), () => r(false)));
    if (!ok) return;
    try {
      const r = (await frappe.call({
        method: "bank_retenue_sync.api.cloture.supprimer_dossier",
        args: { mois: this.mois, fichier },
      })).message || {};
      frappe.show_alert({ message: r.message || __("Archive supprimée."), indicator: "orange" });
      this._charger_bandeau();
      // La comparaison affichée portait peut-être sur elle : la garder ferait lire les
      // manquantes d’un ZIP qui n’existe plus.
      if (this._archive_comparee === fichier) {
        this._comparaison = null;
        this._archive_comparee = null;
      }
      this._suivre_dossier();
    } catch (e) {
      frappe.msgprint({ title: __("Suppression impossible"), message: String(e),
        indicator: "red" });
    }
  }

  async _generer() {
    const choix = await new Promise((resolve) => {
      let repondu = false;
      const d = new frappe.ui.Dialog({
        title: __("Constituer le dossier de {0}", [this.mois]),
        fields: [
          { fieldtype: "Check", fieldname: "avec_pdf", default: 1,
            label: __("Les PDF de toutes les factures du mois (quelques minutes)") },
          { fieldtype: "Check", fieldname: "avec_releve", default: 1,
            label: __("Les relevés mensuels en PDF (Zitouna, et BIAT si elle a bougé dans le mois)") },
          { fieldtype: "HTML",
            options: `<div class="text-muted" style="font-size:12px;">Les relevés sont les seules
              pièces qui sortent du bench. Le service sert aussitôt un relevé déjà archivé ; sinon
              il pilote le portail de la banque, ce qui prend quelques minutes. Si une banque
              échoue, le dossier part avec l'autre et l'échec est dit. Le relevé BIAT n'est pas
              demandé tant que le robot attend une validation par SMS.</div>` },
        ],
        primary_action_label: __("Constituer"),
        // ⚠️ RÉPONDRE AVANT DE FERMER. `d.hide()` déclenche `onhide` sur-le-champ : résoudre
        // après lui, c'est résoudre en second, et la promesse a déjà pris la valeur `null` de
        // l'abandon. Le bouton « Constituer » ne faisait donc rien du tout.
        primary_action: (v) => { repondu = true; resolve(v); d.hide(); },
      });
      d.onhide = () => { if (!repondu) resolve(null); };
      d.show();
    });
    if (!choix) return;
    try {
      const r = await frappe.call({
        method: "bank_retenue_sync.api.cloture.generer_dossier",
        args: { mois: this.mois, avec_pdf: choix.avec_pdf ? 1 : 0,
                avec_releve: choix.avec_releve ? 1 : 0 },
      });
      frappe.show_alert({ message: (r.message || {}).message || "Lancé.", indicator: "blue" });
      this._suivre_dossier();
    } catch (e) {
      frappe.msgprint({ title: "Erreur", message: String(e), indicator: "red" });
    }
  }

  // ------------------------------------------------ envoi au comptable & retards

  async _charger_mensuel() {
    const $b = this.$root.find('[data-role="mensuel"]');
    if (!$b.length) return;
    let d;
    try {
      d = (await frappe.call({
        method: "bank_retenue_sync.api.cloture.get_dossier_mensuel",
        args: { mois: this.mois },
      })).message || {};
    } catch (e) {
      $b.html(this._erreur(e));
      return;
    }
    if (this.mois !== d.mois) return;
    this._mensuel = d;
    $b.html(this._rendu_mensuel(d));
    this._maj_pastille(d.nb_candidats);
    this._charger_envois();
  }

  _rendu_mensuel(d) {
    const e = d.envoi || {};
    const envoye = e.statut === "Envoyé";
    // Le geste principal est l’e-mail : il prouve ce qui est parti (archive, empreinte, date) et
    // marque le mois tout seul. « Marquer comme envoyé » reste pour un envoi fait hors ERPNext.
    const bouton = d.peut_envoyer
      ? `<button class="principal" data-action="envoyer-comptable">📧 ${envoye
          ? "Renvoyer au comptable" : "Envoyer au comptable"}</button>` + (envoye
        ? '<button data-action="annuler-envoi">Annuler l’envoi</button>'
        : '<button data-action="marquer-envoye" title="Pour un dossier déjà envoyé hors ERPNext">Marquer comme envoyé</button>')
      : '<span class="muted" style="font-size:12px;">Envoi réservé aux gestionnaires comptables.</span>';

    const quand = e.date_envoi_libelle
      || (e.date_envoi ? frappe.datetime.str_to_user(e.date_envoi) : "");
    const banniere = envoye
      ? `<div class="fm-note" style="border-color:rgba(40,167,69,.4);background:rgba(40,167,69,.07);">
           <b>✅ Envoyé au comptable</b> — le ${this._esc(quand)}${
            e.envoye_par ? ` par ${this._esc(e.envoye_par)}` : ""}. Les charges saisies après
           cette date pour ${this._esc(d.libelle)} deviennent des retardataires à rattraper
           ailleurs.</div>`
      : `<div class="fm-note">Ce mois n’est pas encore marqué comme envoyé au comptable.</div>`;

    // ⚠️ UN MOIS ENVOYÉ NE SE RATTACHE PLUS. Cocher une case sur un dossier déjà parti ferait
    // sortir la pièce du vivier — pastille, section, contrôle des non-envoyées — sans qu’elle
    // ait jamais été transmise : le trou même que cet écran est censé fermer. Le serveur refuse ;
    // l’écran ne doit donc pas le proposer, et les rattachements déjà faits restent visibles.
    const lignes = envoye
      ? (d.rattaches || []).map((r) => this._ligne_retard(r, true, true)).join("")
      : [
        ...(d.rattaches || []).map((r) => this._ligne_retard({ ...r, rattachee: true }, true, false)),
        ...(d.candidats || []).map((r) => this._ligne_retard(r, false, false)),
      ].join("");
    const total = envoye
      ? (d.rattaches || []).length
      : (d.rattaches || []).length + (d.candidats || []).length;
    const table = total
      ? `<div class="fm-scroll"><table class="fm-tbl"><thead><tr>
           <th>Rattacher</th><th>Mois d’origine</th><th>Tiers</th><th>Référence</th>
           <th class="num">Montant</th><th>Justificatif</th><th>Pièce</th>
           </tr></thead><tbody>${lignes}</tbody></table></div>`
      : `<div class="fm-vide">${envoye
        ? "Aucune retardataire n’avait été rattachée à ce mois."
        : "Aucune charge retardataire pour le moment."}</div>`;

    const consigne = envoye
      ? `<div class="fm-note alerte"><b>Mois envoyé, rattachements figés.</b> Les
         ${d.nb_candidats || 0} retardataire(s) encore en attente partiront avec un mois suivant.
         Annulez l’envoi de ${this._esc(d.libelle)} pour modifier ses rattachements.</div>`
      : `<div class="muted" style="font-size:12px;">Charges d’un mois déjà envoyé, saisies après
         son envoi. Elles sont <b>jointes d’office au prochain dossier à partir</b> (ici
         <b>${this._esc(d.libelle)}</b> s’il n’est pas encore envoyé) : elles y paraissent dans un
         sous-bloc « Retards de … », à sous-total séparé, sans gonfler le total du mois. Décochez une
         pièce pour la retirer : elle ne sera plus jointe d’office.</div>`;

    return `<div class="fm-dossier">
        <div class="tete"><b>Envoi au comptable</b>${bouton}</div>${banniere}
        <div data-role="envois-historique"></div>
      </div>
      <div class="fm-dossier">
        <div class="tete"><b>À rattraper</b>
          <span class="fm-badge ${d.nb_candidats ? "bad" : "ok"}">${
            d.nb_candidats || 0} candidate(s)</span>${d.nb_deja_envoyees
            ? `<span class="muted" style="font-size:12px;margin-left:6px;">+ ${d.nb_deja_envoyees}
               déjà chez le comptable sous une autre pièce</span>` : ""}
          <span style="flex:1"></span>
          <button data-action="verifier-non-envoyees">Vérifier les factures non envoyées</button>
        </div>
        ${consigne}
        ${table}
      </div>`;
  }

  // ------------------------------------------------ envoi au comptable par e-mail

  /** Le bandeau du haut : un verdict sur tout ce qui est parti depuis juillet 2026. */
  async _charger_bandeau() {
    const $b = this.$root.find('[data-role="envois-bandeau"]');
    if (!$b.length) return;
    const demande = this._demande_bandeau = (this._demande_bandeau || 0) + 1;
    let d;
    try {
      d = (await frappe.call({
        method: "bank_retenue_sync.api.envoi_comptable.etat_des_envois",
      })).message || {};
    } catch (e) {
      if (demande !== this._demande_bandeau) return;
      this._bilan = null;
      $b.html('<div class="fm-bandeau orange">Vérification des envois indisponible. Rechargez la page.</div>');
      return;
    }
    if (demande !== this._demande_bandeau) return;
    this._bilan = d;
    $b.html(this._rendu_bandeau(d));
  }

  _rendu_bandeau(d) {
    const pluriel = (n, un, plusieurs) => `${n} ${n > 1 ? plusieurs : un}`;
    const a_envoyer = (d.libelles_a_envoyer || []).length
      ? ` · <b>À envoyer :</b> ${this._esc(d.libelles_a_envoyer.join(", "))}` : "";
    const borne = `vérifié pièce par pièce depuis ${this._esc(d.libelle_debut || "")}, d’après le contenu des ZIP envoyés`;
    const simulation = d.mode === "simulation"
      ? ' <span class="fm-badge warn">site de développement : envois simulés</span>' : "";

    let verdict;
    if (d.vert) {
      verdict = d.libelle_tout_parti && !d.nb_prevues
        ? `✅ Tout est parti chez le comptable jusqu’à ${this._esc(d.libelle_tout_parti)}`
        : "✅ Rien à régulariser";
    } else {
      const morceaux = [];
      if (d.nb_a_regulariser) morceaux.push(pluriel(d.nb_a_regulariser, "pièce jamais partie ou changée", "pièces jamais parties ou changées"));
      if ((d.mois_a_verifier || []).length) morceaux.push(pluriel(d.mois_a_verifier.length, "mois sans preuve d’envoi", "mois sans preuve d’envoi"));
      verdict = `⚠️ À régulariser : ${morceaux.join(" · ")}`;
    }
    const prevues = (d.nb_prevues
      ? ` · ${pluriel(d.nb_prevues, "pièce en retard prévue", "pièces en retard prévues")} avec le prochain dossier` : "")
      + (d.nb_refaites
        ? ` · ${pluriel(d.nb_refaites, "écriture refaite", "écritures refaites")} après l’envoi (le comptable a l’ancienne)` : "");

    const detail = this._bandeau_ouvert ? this._detail_bandeau(d) : "";
    return `<div class="fm-bandeau ${d.vert ? "vert" : "orange"}">
      <div class="ligne"><span class="verdict">${verdict}</span>${simulation}
        <span class="spacer"></span>
        <button data-action="bandeau-detail">${this._bandeau_ouvert ? "Masquer le détail ▴" : "Voir le détail ▾"}</button>
      </div>
      <div class="sous">${borne}${a_envoyer}${prevues}</div>
      ${detail}
    </div>`;
  }

  _detail_bandeau(d) {
    const STATUT = {
      parti: '<span class="fm-badge ok">parti, complet</span>',
      en_attente: '<span class="fm-badge ok">parti</span> <span class="fm-badge warn">retards prévus</span>',
      a_regulariser: '<span class="fm-badge bad">parti, incomplet</span>',
      a_envoyer: '<span class="fm-badge warn">à envoyer</span>',
      sans_preuve: '<span class="fm-badge bad">aucune preuve d’envoi</span>',
      archive_perdue: '<span class="fm-badge bad">archive absente, modifiée ou illisible</span>',
    };
    const PREUVE = { email: "par e-mail", marque: "marqué à la main", simulation: "simulation (dev)" };
    const FAMILLE = { charge: "Charge", certificat: "Certificat de retenue", facture: "Facture de vente" };
    const ETAT = {
      manquante: '<span class="fm-badge bad">jamais partie</span>',
      modifiee: '<span class="fm-badge bad">pièce modifiée</span>',
      disparue: '<span class="fm-badge warn">partie, puis supprimée ou annulée</span>',
      prevue: '<span class="fm-badge ok">prévue</span>',
      refaite: '<span class="fm-badge ok">refaite après l’envoi</span>',
      hors_dossier: '<span class="fm-badge">sortie du dossier depuis</span>',
    };
    const blocs = (d.mois || []).slice().reverse().map((m) => {
      const preuve = m.preuve ? (m.preuve.split("+").map((p) => PREUVE[p] || p).join(" + ")) : "";
      const methode = m.methode === "empreinte"
        ? ' <span class="muted" title="Archive d’avant le manifeste : rapprochement par date, tiers et montant">(comparaison approchée)</span>' : "";
      let conseil = "";
      if (m.statut === "sans_preuve") {
        conseil = "S’il est parti hors ERPNext, ouvrez-le et cliquez « Marquer comme envoyé » ; sinon, envoyez-le.";
      } else if (m.statut === "a_envoyer") {
        conseil = "Constituez le dossier (onglet Dossier), puis « Envoyer au comptable ».";
      } else if (m.statut === "archive_perdue") {
        conseil = "Le contenu d’au moins un ZIP envoyé ne peut plus être vérifié. Contrôlez les archives avant de renvoyer le dossier.";
      } else if (m.statut === "a_regulariser") {
        const manquent = (m.lignes || []).filter((l) => l.etat === "manquante" || l.etat === "modifiee");
        const fam = new Set(manquent.map((l) => l.famille));
        const morceaux = [];
        if (fam.has("charge")) morceaux.push("vérifiez les charges à joindre au prochain dossier dans « À rattraper » ou rattachez-les depuis l’onglet Charges");
        if (fam.has("certificat") || fam.has("facture")) morceaux.push("vous pouvez envoyer les pièces complémentaires sans refaire le dossier");
        if ((m.lignes || []).some((l) => l.etat === "disparue")) morceaux.push("une pièce envoyée puis supprimée : le comptable l’a encore, prévenez-le");
        conseil = morceaux.join(" ; ") + ".";
      } else if (m.statut === "en_attente") {
        conseil = "Des pièces en retard partiront avec le prochain dossier : rien d’autre à faire.";
      }
      const lignes = (m.lignes || []).map((l) => `<tr>
          <td>${this.peut_generer && l.etat === "manquante" && l.document_name
            ? `<input type="checkbox" data-role="piece-manquante" data-type="${this._esc(l.document_type)}"
                 data-libelle="${this._esc(FAMILLE[l.famille])}"
                 data-nom="${this._esc(l.document_name)}" aria-label="Sélectionner ${this._esc(l.document_name)}"> ` : ""}
            ${ETAT[l.etat] || this._esc(l.etat)}${l.etat === "prevue" && l.libelle_dossier
            ? ` <span class="muted">avec ${this._esc(l.libelle_dossier)}</span>` : ""}${l.etat === "modifiee"
            ? ` <span class="muted">envoyé ${l.numero_envoye ? this._esc(l.numero_envoye) + " · " : ""}${this._m(l.ttc_envoye)}</span>` : ""}${l.etat === "refaite" && l.remplace
            ? ` <span class="muted">le comptable a l’ancienne : ${this._lien(l.document_type, l.remplace)}</span>` : ""}</td>
          <td>${FAMILLE[l.famille] || this._esc(l.famille)}</td>
          <td style="white-space:nowrap;">${this._esc(l.date || "")}</td>
          <td>${this._esc(l.tiers || "")}</td>
          <td>${this._esc(l.reference || "")}</td>
          <td class="num">${this._m(l.ttc)}</td>
          <td>${l.document_name ? this._lien(l.document_type, l.document_name) : ""}</td>
        </tr>`).join("");
      return `<div>
        <div class="mois-l"><a data-action="bandeau-mois" data-mois="${this._esc(m.mois)}">${this._esc(m.libelle)}</a>
          ${STATUT[m.statut] || ""}
          <span class="muted" style="font-size:12px;">${preuve ? this._esc(preuve) : ""}${m.archive_du_libelle
            ? ` · ZIP constitué le ${this._esc(m.archive_du_libelle)}` : ""}${methode}</span></div>
        ${conseil ? `<div class="conseil">${conseil}</div>` : ""}
        ${lignes ? `<div class="fm-scroll"><table class="fm-tbl"><thead><tr><th>État</th><th>Type</th>
          <th>Date</th><th>Tiers</th><th>Référence</th><th class="num">TTC</th><th>Pièce</th></tr></thead>
          <tbody>${lignes}</tbody></table></div>` : ""}
      </div>`;
    }).join("");
    return `<div class="detail">${blocs}${this.peut_generer && d.nb_manquantes
      ? '<button data-action="envoyer-pieces" disabled>Envoyer ces pièces au comptable</button>' : ""}</div>`;
  }

  /** Clic sur un mois du bandeau : on l’ouvre, onglet Dossier, là où se fait l’envoi. */
  _aller_au_mois(mois) {
    if (!mois) return;
    const $sel = this.$root.find('[data-f="mois"]');
    if (!$sel.find(`option[value="${mois}"]`).length) return;
    this.$root.find(".fm-tab").removeClass("actif");
    this.$root.find('.fm-tab[data-onglet="dossier"]').addClass("actif");
    this.$root.find(".fm-panneau").removeClass("actif");
    this.$root.find('[data-panneau="dossier"]').addClass("actif");
    this.onglet = "dossier";
    $sel.val(mois).trigger("change");
  }

  async _charger_envois() {
    const $b = this.$root.find('[data-role="envois-historique"]');
    if (!$b.length) return;
    let d;
    try {
      d = (await frappe.call({
        method: "bank_retenue_sync.api.envoi_comptable.get_envois",
        args: { mois: this.mois },
      })).message || {};
    } catch (e) {
      $b.html(this._erreur(e));
      return;
    }
    if (this.mois !== d.mois) return;
    this._envois = d;
    $b.html(this._rendu_envois(d));
    if (this._mensuel?.mois === d.mois && (this._mensuel.envoi?.statut === "Envoyé") !== d.deja_envoye) {
      this._charger_mensuel();
      this._charger_bandeau();
    }
  }

  _rendu_envois(d) {
    const envois = d.envois || [];
    if (!envois.length) {
      return '<div class="muted" style="font-size:12px;">Aucun envoi par e-mail pour ce mois.</div>';
    }
    const BADGE = {
      "Envoyé": '<span class="fm-badge ok">✅ envoyé</span>',
      "Simulé": '<span class="fm-badge warn">simulation (dev)</span>',
      "Échec": '<span class="fm-badge bad">échec</span>',
      "En cours": '<span class="fm-badge warn">en cours</span>',
    };
    const lignes = envois.map((e) => {
      const lien = e.lien_revoque
        ? '<span class="fm-badge bad">lien révoqué</span>'
        : (e.lien_actif ? `lien valable jusqu’au ${this._esc(e.expire_le || "")}`
          : (e.statut === "En cours" || e.statut === "Échec"
            ? '<span class="muted">envoi non confirmé</span>' : '<span class="muted">lien expiré</span>'));
      const tele = e.nb_telechargements
        ? `<b>${e.nb_telechargements} téléchargement(s)</b> (dernier le ${this._esc(e.dernier_telechargement || "")})`
        : '<span class="muted">aucun téléchargement</span>';
      const revoquer = e.lien_actif && d.peut_envoyer
        ? `<button data-action="revoquer-lien" data-envoi="${this._esc(e.name)}">Révoquer le lien</button>` : "";
      return `<div class="fm-envoi">
        <div class="tete">${BADGE[e.statut] || this._esc(e.statut)}
          <span>${this._esc(e.envoye_le || "")} → ${this._esc((e.destinataires || []).join(", "))}${
            (e.copie || []).length ? ` <span class="muted">(copie ${this._esc(e.copie.join(", "))})</span>` : ""}</span>
          <span style="flex:1"></span>${revoquer}</div>
        <div class="muted">${e.nom_fichier
          ? `Archive ${this._esc(e.nom_fichier)} · ${this._esc(e.taille)} · constituée le ${this._esc(e.constitue_le)} · empreinte ${this._esc(e.empreinte)}…`
          : "Pièces seules · aucun mois marqué par cet envoi"}</div>
        ${(e.pieces || []).map((p) => `<div>${this._esc(p.libelle)} · ${this._esc(p.nom)} · ${p.fichiers.length} fichier(s)</div>`).join("")}
        <div>${lien} · ${tele}${e.envoye_par ? ` · <span class="muted">par ${this._esc(e.envoye_par)}</span>` : ""}</div>
        ${e.statut === "Échec" && e.erreur ? `<div class="fm-note alerte" style="margin:0;">${this._esc(e.erreur)}</div>` : ""}
      </div>`;
    }).join("");
    return `<div class="fm-envois"><b style="font-size:12px;">Envois par e-mail</b>${lignes}</div>`;
  }

  _choisir_pieces(dlg, pieces) {
    const $zone = dlg.fields_dict.pieces.$wrapper;
    $zone.html(`<label class="control-label" style="display:block">Pièces en plus
      <input type="search" class="form-control" autocomplete="off" placeholder="Numéro, tiers, FAC-… ou montant">
      </label>
      <div class="text-muted small">Pièces validées de tous les mois. Chaque pièce inclut son impression PDF et tous ses fichiers joints, y compris le certificat lié à un paiement.</div>
      <div data-liste="resultats" aria-live="polite" style="max-height:200px;overflow:auto"></div>
      <div data-liste="selection" aria-live="polite"></div>`);
    const $recherche = $zone.find("input");
    const $resultats = $zone.find('[data-liste="resultats"]');
    const $selection = $zone.find('[data-liste="selection"]');
    let demande = 0, resultats = [], attente;
    const retenue = (p) => pieces.some((x) => x.document_type === p.document_type && x.document_name === p.document_name);
    const ligne = (p, i, retirer) => {
      const details = [p.date, p.tiers, p.reference, p.montant != null ? this._m(p.montant) : ""].filter(Boolean);
      return `<div style="display:flex;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--border-color)">
        <div style="flex:1;min-width:0;overflow-wrap:anywhere">${this._esc(p.libelle || p.document_type)} ·
          <b>${this._esc(p.document_name)}</b><div class="text-muted small">${this._esc(details.join(" · "))}</div></div>
        <button type="button" class="btn btn-xs btn-default" data-index="${i}" ${!retirer && retenue(p) ? "disabled" : ""}>
          ${retirer ? "Retirer" : (retenue(p) ? "Ajoutée" : "Ajouter")}</button></div>`;
    };
    const afficher = () => {
      $selection.html(pieces.length ? `<strong>${pieces.length === 1 ? "1 pièce sélectionnée" : pieces.length + " pièces sélectionnées"}</strong>`
        + pieces.map((p, i) => ligne(p, i, true)).join("") : "");
      if (resultats.length) $resultats.html(resultats.map((p, i) => ligne(p, i, false)).join(""));
    };
    $resultats.on("click", "button", (e) => {
      const p = resultats[e.currentTarget.dataset.index];
      if (p && !retenue(p)) pieces.push(p);
      afficher();
    });
    $selection.on("click", "button", (e) => {
      pieces.splice(Number(e.currentTarget.dataset.index), 1);
      afficher();
    });
    $recherche.on("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); }
    }).on("input", () => {
      clearTimeout(attente);
      const id = ++demande;
      const texte = $recherche.val().trim();
      resultats = [];
      $resultats.text(texte ? "Recherche…" : "");
      if (!texte) return;
      attente = setTimeout(async () => {
        try {
          const r = await frappe.call({
            method: "bank_retenue_sync.api.envoi_comptable.rechercher_pieces", args: { texte },
          });
          if (id !== demande) return;
          resultats = r.message || [];
          if (!resultats.length) $resultats.text("Aucune pièce validée trouvée.");
          afficher();
        } catch (e) {
          if (id === demande) $resultats.text("Recherche indisponible. Réessayez.");
        }
      }, 300);
    });
    dlg.on_hide = () => { clearTimeout(attente); demande++; };
    afficher();
  }

  async _envoyer_au_comptable(pieces = []) {
    let d;
    try {
      d = (await frappe.call({
        method: "bank_retenue_sync.api.envoi_comptable.get_envois",
        args: { mois: this.mois },
      })).message || {};
    } catch (e) {
      frappe.msgprint({ title: __("Envoi impossible"), message: String(e), indicator: "red" });
      return;
    }
    if (this.mois !== d.mois) return;
    const archive = d.en_cours ? null : d.archive;
    const r = d.reglages || {};
    const intro = `<div style="font-size:13px;line-height:1.5;">
      ${d.mode === "simulation" ? `<div class="fm-note alerte" style="margin-bottom:8px;"><b>Site de développement :
        simulation.</b> Aucun e-mail ne partira. Le lien fonctionnera sur ce site.</div>` : ""}
      ${d.mode === "coupe" ? `<div class="fm-note alerte" style="margin-bottom:8px;"><b>Les e-mails sont coupés sur ce site</b> :
        l’envoi sera refusé.</div>` : ""}
      Le lien personnel donne accès aux fichiers choisis. Seul l’envoi du ZIP marque le mois « Envoyé ».
      ${!archive ? "Aucun ZIP disponible pour ce mois. Vous pouvez envoyer des pièces seules." : ""}
    </div>`;
    const dlg = new frappe.ui.Dialog({
      title: __("Envoyer au comptable — {0}", [d.libelle]),
      no_submit_on_enter: true,
      fields: [
        { fieldtype: "HTML", fieldname: "intro", options: intro },
        { fieldtype: "Check", fieldname: "avec_dossier", label: __("Avec le dossier du mois"),
          default: archive ? 1 : 0, read_only: archive ? 0 : 1,
          description: archive ? `${d.deja_envoye ? "Déjà envoyé · " : ""}${this._esc(archive.nom_fichier)} · ${this._esc(archive.taille)} · constitué le ${this._esc(archive.creation)}` : "" },
        { fieldtype: "HTML", fieldname: "pieces" },
        { fieldtype: "Small Text", fieldname: "destinataires", label: __("E-mail du comptable"), reqd: 1,
          default: (r.destinataires || []).join("\n"),
          description: __("Une adresse par ligne.") },
        { fieldtype: "Small Text", fieldname: "copie", label: __("En copie (facultatif)"),
          default: (r.copie || []).join("\n") },
        { fieldtype: "Check", fieldname: "memoriser", label: __("Retenir ces adresses pour les prochains envois"),
          default: (r.destinataires || []).length ? 0 : 1 },
        { fieldtype: "Int", fieldname: "jours", label: __("Lien valable (jours)"), default: r.jours || 30 },
        { fieldtype: "Small Text", fieldname: "note", label: __("Mot pour le comptable (facultatif)") },
      ],
      primary_action_label: d.mode === "simulation" ? __("Simuler l’envoi") : __("Envoyer"),
      primary_action: async (v) => {
        if (this.mois !== d.mois) {
          dlg.hide();
          return;
        }
        const avecDossier = !!archive && !!Number(v.avec_dossier);
        if (!avecDossier && !pieces.length) {
          frappe.msgprint(__("Ajoutez au moins une pièce ou cochez le dossier du mois."));
          return;
        }
        dlg.get_primary_btn().prop("disabled", true);
        try {
          const res = (await frappe.call({
            method: "bank_retenue_sync.api.envoi_comptable.envoyer_au_comptable",
            args: { mois: d.mois, fichier: avecDossier ? archive.name : null, avec_dossier: avecDossier ? 1 : 0,
                    pieces: pieces.map(({ document_type, document_name }) => ({ document_type, document_name })),
                    destinataires: v.destinataires,
                    copie: v.copie || "", jours: v.jours, note: v.note || "",
                    memoriser: v.memoriser ? 1 : 0 },
            freeze: true, freeze_message: __("Envoi en cours…"),
          })).message || {};
          dlg.hide();
          const e = res.envoi || {};
          const ok = e.statut === "Envoyé" || e.statut === "Simulé";
          frappe.msgprint({
            title: ok ? (e.statut === "Simulé" ? __("Envoi simulé") : __("E-mail envoyé")) : __("Envoi non confirmé"),
            indicator: ok ? "green" : (e.statut === "En cours" ? "orange" : "red"),
            message: this._esc(res.message || "") + this._retraits_brouillons(res.deja_parties) + (res.lien_essai
              ? `<br><br><a href="${this._esc(res.lien_essai)}" target="_blank" rel="noopener">Ouvrir le lien comme le comptable ↗</a>`
              : ""),
          });
          this._charger_mensuel();
          this._charger_bandeau();
        } catch (e) {
          dlg.get_primary_btn().prop("disabled", false);
        }
      },
    });
    this._choisir_pieces(dlg, pieces);
    dlg.show();
  }

  async _revoquer_lien(envoi) {
    const ok = await new Promise((r) => frappe.confirm(
      "Révoquer ce lien ? Le comptable ne pourra plus télécharger ces fichiers. L’état du mois restera inchangé.",
      () => r(true), () => r(false)));
    if (!ok) return;
    try {
      await frappe.call({ method: "bank_retenue_sync.api.envoi_comptable.revoquer_lien", args: { envoi } });
      frappe.show_alert({ message: __("Lien révoqué."), indicator: "orange" });
      this._charger_envois();
    } catch (e) {
      frappe.msgprint({ title: __("Révocation impossible"), message: String(e), indicator: "red" });
    }
  }

  /** Écriture refaite après l’envoi : la charge est déjà partie sous l’ancienne pièce. */
  _deja_envoyee(r) {
    const d = r.deja_envoyee;
    if (!d) return "";
    if (d.par === "journal") {
      // Partie ELLE-MÊME par le journal des envois (pièce en plus, envoi manuel retrouvé).
      const le = d.le ? frappe.datetime.str_to_user(d.le).split(" ")[0] : "";
      return `<div style="font-size:12px;margin-top:2px;"><span class="fm-badge ok">déjà envoyée</span>
      <span class="muted">${le ? `le ${this._esc(le)}, ` : ""}envoi ${this._lien("BRS Envoi Comptable", d.envoi)} — ${
        r.rattachee ? "à détacher, sinon le comptable l’aura deux fois" : "ne pas rattacher"}</span></div>`;
    }
    return `<div style="font-size:12px;margin-top:2px;"><span class="fm-badge ok">déjà envoyée</span>
      <span class="muted">sous ${this._lien(d.document_type, d.document_name)}${
        d.par === "justificatif" ? " (même justificatif)" : ""} — écriture refaite : ${
        r.rattachee ? "à détacher, sinon le comptable l’aura deux fois" : "ne pas rattacher"}</span></div>`;
  }

  _ligne_retard(r, coche, fige) {
    return `<tr>
      <td><input type="checkbox" data-action="rattacher"
        data-dt="${this._esc(r.document_type)}" data-dn="${this._esc(r.document_name)}"
        ${coche ? "checked" : ""}${fige ? " disabled" : ""}></td>
      <td>${this._esc(r.libelle_origine || r.mois_origine || "")}</td>
      <td>${this._esc(r.tiers || "")}</td>
      <td>${this._esc(r.reference || "")}${r.automatique
        ? ' <span class="fm-badge warn">ajoutée automatiquement</span>' : ""}${this._deja_envoyee(r)}</td>
      <td class="num">${this._m(r.montant)}</td>
      <td>${r.avec_justificatif
        ? '<span class="fm-badge ok">présent</span>'
        : '<span class="fm-badge bad">manquant</span>'}</td>
      <td>${this._lien(r.document_type, r.document_name)}</td>
    </tr>`;
  }

  _retraits_brouillons(lignes) {
    const parMois = new Map();
    for (const { dossier } of lignes || []) parMois.set(dossier, (parMois.get(dossier) || 0) + 1);
    return Array.from(parMois, ([mois, n]) => {
      const libelle = (this.mois_offerts || []).find((m) => m.cle === mois)?.libelle || mois;
      return `<br><br>${n === 1 ? "Une pièce déjà envoyée a été retirée" : n + " pièces déjà envoyées ont été retirées"} du brouillon de ${this._esc(libelle)}.`;
    }).join("");
  }

  async _marquer_envoye() {
    const ok = await new Promise((r) => frappe.confirm(
      `Marquer ${this._esc(this.mois)} comme envoyé au comptable ?`,
      () => r(true), () => r(false)));
    if (!ok) return;
    try {
      const r = (await frappe.call({ method: "bank_retenue_sync.api.cloture.marquer_envoye",
        args: { mois: this.mois } })).message || {};
      frappe.show_alert({ message: __("Mois marqué comme envoyé."), indicator: "green" });
      this._charger_bandeau();
      // L’envoi est daté de la dernière archive constituée : ce qui a été saisi ou rattaché APRÈS
      // elle n’est pas chez le comptable, et repart avec le prochain dossier.
      if (r.date_archive) {
        frappe.msgprint({
          title: __("Envoi daté de l’archive"), indicator: "blue",
          message: __("L’envoi est daté du {0}, le moment où la dernière archive a été constituée : "
            + "c’est elle que le comptable a reçue. Toute pièce saisie après partira d’elle-même avec "
            + "le prochain dossier.", [(r.envoi || {}).date_envoi_libelle || ""])
            + ((r.reportees || []).length
              ? "<br><br>" + __("{0} pièce(s) rattachée(s) après cette archive n’y sont pas : "
                + "elles sont reportées sur le prochain dossier.", [r.reportees.length]) : "")
            + this._retraits_brouillons(r.deja_parties),
        });
      }
      this._charger_mensuel();
    } catch (e) {
      frappe.msgprint({ title: __("Envoi impossible"), message: String(e), indicator: "red" });
    }
  }

  async _annuler_envoi() {
    const ok = await new Promise((r) => frappe.confirm(
      `Annuler l’envoi de ${this._esc(this.mois)} ? Le mois redeviendra un brouillon.`,
      () => r(true), () => r(false)));
    if (!ok) return;
    try {
      const r = (await frappe.call({ method: "bank_retenue_sync.api.cloture.annuler_envoi",
        args: { mois: this.mois } })).message || {};
      frappe.show_alert({ message: __("Envoi annulé."), indicator: "orange" });
      this._charger_bandeau();
      // Annuler l’envoi ne rappelle pas ce qui est déjà chez le comptable : si des charges de ce
      // mois sont parties avec un dossier postérieur, on le dit plutôt que de laisser croire que
      // le mois repart d’une page blanche.
      if (r.parties_ailleurs) {
        frappe.msgprint({
          title: __("Des charges de ce mois sont déjà parties"),
          indicator: "orange",
          message: __("{0} charge(s) de {1} ont été rattrapées par le dossier d’un mois "
            + "postérieur et sont déjà chez le comptable. Annuler l’envoi ne les rappelle pas : "
            + "si vous reconstituez ce mois, leurs lignes porteront la mention « déjà remise ».",
            [r.parties_ailleurs, this.mois]),
        });
      }
      this._charger_mensuel();
    } catch (e) {
      frappe.msgprint({ title: __("Annulation impossible"), message: String(e), indicator: "red" });
    }
  }

  async _rattacher(e) {
    const $c = $(e.currentTarget);
    const attacher = $c.is(":checked") ? 1 : 0;
    $c.prop("disabled", true);
    try {
      await frappe.call({ method: "bank_retenue_sync.api.cloture.rattacher",
        args: { mois: this.mois, document_type: $c.attr("data-dt"),
                document_name: $c.attr("data-dn"), attacher } });
      // On recharge : le compteur, la pastille et la répartition coché/candidat suivent le geste.
      this._charger_mensuel();
      this._charger_bandeau();
    } catch (err) {
      frappe.msgprint({ title: __("Rattachement impossible"), message: String(err),
        indicator: "red" });
      $c.prop("checked", !attacher).prop("disabled", false);
    }
  }

  async _verifier_non_envoyees() {
    let res;
    try {
      res = (await frappe.call({
        method: "bank_retenue_sync.api.cloture.verifier_non_envoyees",
        args: { nb_mois: 12 },
        freeze: true,
        freeze_message: __("Recherche des charges non envoyées…"),
      })).message || {};
    } catch (e) {
      frappe.msgprint({ title: __("Vérification impossible"), message: String(e),
        indicator: "red" });
      return;
    }
    const d = new frappe.ui.Dialog({ title: __("Factures non envoyées"), size: "extra-large" });
    d.$body.html(this._rendu_non_envoyees(res));
    d.show();
    d.$wrapper.find(".modal-dialog").css("max-width", "88vw");
  }

  _rendu_non_envoyees(res) {
    if (!(res.groupes || []).length) {
      return `<div class="fm-vide">Aucune charge non envoyée sur les ${
        res.nb_mois || 0} derniers mois : tout ce qui a été saisi après un envoi est déjà
        rattaché.</div>`;
    }
    const blocs = (res.groupes || []).map((g) => {
      const rows = g.lignes.map((r) => `<tr>
        <td>${this._esc(r.tiers || "")}</td>
        <td>${this._esc(r.reference || "")}${this._deja_envoyee(r)}</td>
        <td class="num">${this._m(r.montant)}</td>
        <td>${r.avec_justificatif
          ? '<span class="fm-badge ok">présent</span>'
          : '<span class="fm-badge bad">manquant</span>'}</td>
        <td>${this._lien(r.document_type, r.document_name)}</td>
      </tr>`).join("");
      return this._sous(`Retards de ${this._esc(g.libelle || g.mois)} — ${
        g.totaux.nombre} ligne(s) · TTC ${this._m(g.totaux.ttc)}`)
        + `<div class="fm-scroll"><table class="fm-tbl"><thead><tr>
             <th>Tiers</th><th>Référence</th><th class="num">Montant</th>
             <th>Justificatif</th><th>Pièce</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    }).join("");
    return `<div class="fm-note">${res.nb} charge(s) saisie(s) après l’envoi de leur mois et non
      encore rattachée(s), sur les ${res.nb_mois} derniers mois. Ouvrez le mois porteur voulu et
      cochez-les dans « À rattraper ».</div>${blocs}`;
  }

  // ---------------------------------------------------------------- charges

  _rendre_charges(d) {
    const t = d.totaux;
    const kpis = this._kpis([
      ["Lignes", t.nombre, `${t.avec_justificatif} avec pièce · ${t.exemptes} exemptée(s)`, ""],
      ["Total HT", this._m(t.ht), "", ""],
      ["Total TVA", this._m(t.tva), "", ""],
      ["Total TTC", this._m(t.ttc), "", ""],
      ["Sans justificatif", t.sans_justificatif, "exigible et manquant",
        t.sans_justificatif ? "bad" : "ok"],
      ["Contrôlés", t.controles || 0,
        `${t.concordants || 0} ok · ${t.discordants || 0} écart · ${t.illisibles || 0} illisible`,
        (t.discordants || 0) ? "bad" : "ok"],
    ]);

    const controle = this.peut_generer
      ? `<div class="fm-dossier"><div class="tete"><b>Contrôle des justificatifs</b>
          <button data-action="controler-mois">Lire toutes les pièces non encore lues</button>
          <span class="muted" style="font-size:11.5px;">Chaque lecture est un appel payant au
          modèle ; les pièces déjà lues sont sautées.</span></div></div>`
      : "";

    const absents = (d.comptes_absents || []).length
      ? `<div class="fm-note alerte"><b>Compte(s) introuvable(s)</b> :
         ${this._esc(d.comptes_absents.join(", "))}. Le bloc correspondant est vide — ce n'est
         pas une absence de charges, c'est un compte qui a changé de nom.</div>` : "";

    // Écritures écartées du dossier (sortie de charge, dépense financée par un compte hors dossier) :
    // jamais en silence — leur liste suit le bloc, avec la raison (05/11/2026).
    const ecartees = (b) => (b.ecartees || []).length
      ? `<div class="fm-note" style="margin-top:6px"><b>${b.ecartees.length} écriture(s) hors dossier</b>, non comptée(s) :
         ${b.ecartees.map((e) => `${this._lien(e.document_type, e.document_name)} ${this._m(e.ttc)} — ${this._esc(e.raison)}`).join(" · ")}
         <span class="muted">(réglage : Bank Retenue Sync Settings › Dossier mensuel)</span></div>` : "";

    const blocs = d.blocs.map((b) => {
      if (!b.lignes.length) {
        return this._sous(b.titre) + '<div class="fm-vide">Aucune ligne sur ce mois.</div>' + ecartees(b);
      }
      const corps = b.lignes.map((l) => {
        const c = l.controle;
        const ecart = c ? (c.ecarts || {}).ttc : null;
        return `<tr>
        <td class="muted">${l.date}</td>
        <td><b>${this._esc(l.reference_export || l.ref)}</b>${
          (l.factures || []).length
            ? `<div class="fm-regl-note">facture ${this._esc(l.factures.join(", "))}</div>` : ""}
        </td>
        <td>${this._esc(l.tiers || "")}</td>
        <td class="muted">${this._esc(l.categorie || "")}</td>
        <td class="num">${this._m(l.ht)}</td>
        <td class="num">${this._m(l.tva)}</td>
        <td class="num"><b>${this._m(l.ttc)}</b></td>
        <td class="num">${l.retenue ? this._m(l.retenue) : ""}${this._controle_ras(l)}</td>
        <td>${this._justificatif(l)}</td>
        <td class="num">${c ? this._m(c.extrait.ht) : ""}</td>
        <td class="num">${c ? this._m(c.extrait.tva) : ""}</td>
        <td class="num">${c ? this._m(c.extrait.ttc) : ""}</td>
        <td>${this._verdict(l, ecart)}</td>
        <td>${this._lien(l.document_type, l.document_name)}</td>
      </tr>`;
      }).join("");
      return this._sous(`${b.titre} — ${b.totaux.nombre} ligne(s)`)
        + `<div class="fm-scroll"><table class="fm-tbl"><thead><tr>
            <th>Date</th><th>Référence export</th><th>Tiers</th><th>Catégorie</th>
            <th class="num">HT</th><th class="num">TVA</th><th class="num">TTC</th>
            <th class="num">Retenue</th><th>Justificatif</th>
            <th class="num">HT lu</th><th class="num">TVA lue</th><th class="num">TTC lu</th>
            <th>Contrôle</th><th>Pièce</th>
            </tr></thead><tbody>${corps}</tbody>
            <tfoot><tr><td colspan="4">Total ${this._esc(b.titre)}</td>
              <td class="num">${this._m(b.totaux.ht)}</td>
              <td class="num">${this._m(b.totaux.tva)}</td>
              <td class="num">${this._m(b.totaux.ttc)}</td>
              <td class="num">${this._m(b.totaux.retenue)}</td>
              <td colspan="6">${b.totaux.sans_justificatif} sans pièce exigible ·
                ${b.totaux.exemptes} exemptée(s)</td></tr></tfoot>
           </table></div>` + ecartees(b);
    }).join("");

    return kpis + absents + controle + this._encart_ajouts_auto(d) + this._encart_rattrapage(d) + blocs
      + this._blocs_retards(d);
  }

  /** Les pièces anciennes que ce dossier a reçues TOUTES SEULES (27/11/2026) : saisies après l’envoi
   *  de leur mois, elles n’ont jamais été remises au comptable. Dit en tête des charges, pour qu’on
   *  n’ait pas à les chercher ; chacune se retrouve plus bas dans son sous-bloc « Retards de … ». */
  _encart_ajouts_auto(d) {
    const ajouts = d.ajouts_auto || [];
    if (!ajouts.length) return "";
    const total = ajouts.reduce((t, a) => t + (parseFloat(a.montant) || 0), 0);
    const lignes = ajouts.map((a) => `<tr>
      <td>${this._esc(a.libelle_origine || a.mois_origine || "")}</td>
      <td>${this._esc(a.tiers || "")}</td>
      <td>${this._esc(a.reference || "")}</td>
      <td class="num"><b>${this._m(a.montant)}</b></td>
      <td class="muted">${this._esc(a.ajoutee_le || "")}</td>
      <td>${this._lien(a.document_type, a.document_name)}</td></tr>`).join("");
    return `<div class="fm-dossier" style="border-left:4px solid #b35900;">
      <div class="tete"><b>📥 ${ajouts.length} pièce(s) ancienne(s) ajoutée(s) automatiquement à ce dossier</b>
        <span class="fm-badge warn">${this._m(total)} TTC, hors total du mois</span></div>
      <div class="muted" style="font-size:12px;margin-bottom:6px;">Saisies après l’envoi de leur mois, elles
        n’ont jamais été remises au comptable : elles partent avec le dossier de
        <b>${this._esc(d.libelle)}</b>, dans un sous-bloc « Retards de … » plus bas. Pour en retirer une,
        décochez-la dans l’onglet Dossier : elle ne sera plus ajoutée d’office.</div>
      <div class="fm-scroll"><table class="fm-tbl"><thead><tr><th>Mois d’origine</th><th>Tiers</th>
        <th>Référence</th><th class="num">TTC</th><th>Ajoutée le</th><th>Pièce</th></tr></thead>
        <tbody>${lignes}</tbody></table></div></div>`;
  }

  // ------------------------------------------------ rattrapage manuel (onglet Charges)

  /** Le sélecteur de mois d’origine : uniquement des mois STRICTEMENT antérieurs à l’affiché. */
  _encart_rattrapage(d) {
    if (!d.peut_rattacher) return "";
    const envoye = (d.envoi || {}).statut === "Envoyé";
    const mois = (this.mois_offerts || []).filter((m) => m.cle < this.mois);
    if (!mois.length) {
      return `<div class="fm-dossier"><div class="tete"><b>Joindre des charges d’un mois
        antérieur</b></div><div class="muted" style="font-size:12px;">Aucun mois antérieur
        proposé.</div></div>`;
    }
    const options = ['<option value="">— choisir un mois —</option>']
      .concat(mois.map((m) => `<option value="${this._esc(m.cle)}">${
        this._esc(m.libelle)}</option>`)).join("");

    const consigne = envoye
      ? `<div class="fm-note alerte"><b>Mois envoyé, rattachements figés.</b> Annulez l’envoi de
         ${this._esc(d.libelle)} dans l’onglet Dossier pour joindre des charges antérieures.</div>`
      : `<div class="muted" style="font-size:12px;">Choisissez un mois : toutes ses dépenses et
         factures d’achat s’affichent. Cochez celles qui ne sont jamais parties pour les joindre au
         dossier de <b>${this._esc(d.libelle)}</b>. Elles y paraîtront dans un sous-bloc
         « Retards de … », à sous-total séparé, sans gonfler le total du mois.</div>`;

    return `<div class="fm-dossier">
      <div class="tete"><b>Joindre des charges d’un mois antérieur</b>
        <select data-f="mois-origine">${options}</select></div>
      ${consigne}
      <div data-role="anterieures"></div>
    </div>`;
  }

  async _charger_anterieures() {
    const $b = this.$root.find('[data-role="anterieures"]');
    if (!$b.length) return;
    if (!this.mois_origine) { $b.empty(); return; }
    const demande = `${this.mois}|${this.mois_origine}`;
    $b.html('<div class="fm-chargement">Lecture du mois…</div>');
    let d;
    try {
      d = (await frappe.call({
        method: "bank_retenue_sync.api.cloture.get_charges_anterieures",
        args: { mois: this.mois, mois_origine: this.mois_origine },
      })).message || {};
    } catch (e) {
      $b.html(this._erreur(e));
      return;
    }
    // Le mois a pu changer pendant la lecture : afficher une réponse périmée ferait cocher des
    // pièces au nom d’un autre dossier.
    if (demande !== `${this.mois}|${this.mois_origine}`) return;
    $b.html(this._rendu_anterieures(d));
  }

  _rendu_anterieures(d) {
    if (!d.nb) {
      return `<div class="fm-vide">Aucune dépense ni facture d’achat en
        ${this._esc(d.libelle_origine || d.mois_origine)}.</div>`;
    }
    const envoye = (d.envoi || {}).statut === "Envoyé";
    const fige = envoye || !d.peut_rattacher;

    const bandeau = d.origine_envoyee
      ? ""
      : `<div class="fm-note alerte"><b>${this._esc(d.libelle_origine)} n’est pas marqué comme
         envoyé au comptable.</b> Ces pièces partiront normalement avec le dossier de leur propre
         mois s’il est constitué un jour. En joindre une ici la remettrait alors deux fois — sa
         ligne porterait la mention « déjà remise », mais le montant, lui, n’est jamais compté
         deux fois.</div>`;

    const corps = (d.lignes || []).map((l) => {
      const ailleurs = l.rattachee_a && !l.rattachee_ici;
      return `<tr class="${ailleurs ? "muted" : ""}">
        <td><input type="checkbox" data-action="rattacher-manuel"
          data-dt="${this._esc(l.document_type)}" data-dn="${this._esc(l.document_name)}"
          ${l.rattachee_ici ? "checked" : ""}${fige || ailleurs ? " disabled" : ""}></td>
        <td class="muted">${this._esc(l.date || "")}</td>
        <td><b>${this._esc(l.reference || "")}</b>${l.saisie_apres_envoi
          ? ' <span class="fm-badge warn">saisie après l’envoi</span>' : ""}${ailleurs
          ? `<div class="fm-regl-note">déjà rattachée au dossier de ${
              this._esc(l.libelle_porteur || l.rattachee_a)}</div>` : ""}</td>
        <td>${this._esc(l.tiers || "")}</td>
        <td class="muted">${this._esc(l.categorie || "")}</td>
        <td class="num">${this._m(l.montant)}</td>
        <td>${this._justificatif(l, false)}</td>
        <td>${this._lien(l.document_type, l.document_name)}</td>
      </tr>`;
    }).join("");

    return bandeau + `<div class="fm-scroll"><table class="fm-tbl"><thead><tr>
        <th>Joindre</th><th>Date</th><th>Référence export</th><th>Tiers</th><th>Catégorie</th>
        <th class="num">TTC</th><th>Justificatif</th><th>Pièce</th>
        </tr></thead><tbody>${corps}</tbody>
        <tfoot><tr><td colspan="5">${d.nb} pièce(s) en ${
          this._esc(d.libelle_origine)} · ${d.nb_rattachees_ici} jointe(s) à ${
          this._esc(d.libelle)}</td><td colspan="3"></td></tr></tfoot>
      </table></div>`;
  }

  async _rattacher_manuel(e) {
    const $c = $(e.currentTarget);
    const attacher = $c.is(":checked") ? 1 : 0;
    $c.prop("disabled", true);
    try {
      await frappe.call({
        method: "bank_retenue_sync.api.cloture.rattacher",
        args: { mois: this.mois, document_type: $c.attr("data-dt"),
                document_name: $c.attr("data-dn"), attacher, manuel: 1 },
      });
      // Le sous-bloc « Retards » vit dans la donnée de l’onglet : sans purge du cache, la pièce
      // resterait cochée sans jamais apparaître sous les blocs.
      delete this.cache[`${this.mois}|charges`];
      this._charger("charges");
      this._amorcer_pastille();
      this._charger_bandeau();
    } catch (err) {
      frappe.msgprint({ title: __("Rattachement impossible"), message: String(err),
        indicator: "red" });
      $c.prop("checked", !attacher).prop("disabled", false);
    }
  }

  /** Les charges rattrapées, sous les trois blocs et JAMAIS dans leurs totaux. */
  _blocs_retards(d) {
    const groupes = d.retards || [];
    if (!groupes.length) return "";
    const autos = new Set((d.ajouts_auto || []).map((a) => `${a.document_type}|${a.document_name}`));
    return groupes.map((g) => {
      const t = g.totaux || {};
      const corps = (g.lignes || []).map((l) => `<tr>
        <td class="muted">${this._esc(l.date || "")}</td>
        <td><b>${this._esc(l.reference_export || l.ref || "")}</b>${
          autos.has(`${l.document_type}|${l.document_name}`)
            ? ' <span class="fm-badge warn">ajoutée automatiquement</span>' : ""}</td>
        <td>${this._esc(l.tiers || "")}</td>
        <td class="muted">${this._esc(l.categorie || "")}</td>
        <td class="num">${this._m(l.ht)}</td>
        <td class="num">${this._m(l.tva)}</td>
        <td class="num"><b>${this._m(l.ttc)}</b></td>
        <td>${this._justificatif(l, false)}</td>
        <td>${this._lien(l.document_type, l.document_name)}</td>
      </tr>`).join("");
      return this._sous(`Retards de ${this._esc(g.libelle || g.mois)} — ${
          t.nombre || 0} ligne(s), hors total du mois`)
        + `<div class="fm-scroll"><table class="fm-tbl"><thead><tr>
            <th>Date</th><th>Référence export</th><th>Tiers</th><th>Catégorie</th>
            <th class="num">HT</th><th class="num">TVA</th><th class="num">TTC</th>
            <th>Justificatif</th><th>Pièce</th>
            </tr></thead><tbody>${corps}</tbody>
            <tfoot><tr><td colspan="4">Sous-total ${this._esc(g.libelle || g.mois)}</td>
              <td class="num">${this._m(t.ht)}</td>
              <td class="num">${this._m(t.tva)}</td>
              <td class="num">${this._m(t.ttc)}</td>
              <td colspan="2">${t.sans_justificatif || 0} sans pièce exigible</td>
            </tr></tfoot></table></div>`;
    }).join("");
  }

  /** Le taux de la retenue de vente : 1 % du TTC. Ce qui s'en écarte se voit tout de suite. */
  _controle_ras(l) {
    if (l.retenue_attendue == null) return "";
    const ecart = parseFloat(l.retenue_ecart) || 0;
    if (Math.abs(ecart) <= 0.01) {
      return `<div class="fm-regl-note">${l.taux_ras} % — conforme</div>`;
    }
    return `<div class="fm-regl-note"><span class="fm-badge bad">${
      ecart > 0 ? "+" : ""}${this._m(ecart)}</span> attendu ${this._m(l.retenue_attendue)}</div>`;
  }

  /** La colonne Justificatif : ouvrir la pièce, ou dire pourquoi il n'y en a pas.
   *
   * ⚠️ `avec_controle` EST FAUX HORS DES BLOCS DU MOIS. `controler_justificatif` cherche la ligne
   * dans les charges du mois affiché : sur une pièce d’un autre mois — une retardataire, une
   * candidate au rattrapage — il ne la trouve pas et lève « Ligne introuvable ». Un bouton qui ne
   * peut qu’échouer ne doit pas être offert.
   */
  _justificatif(l, avec_controle = true) {
    const pieces = l.justificatifs || [];
    if (!pieces.length) {
      return l.exemption
        ? `<span class="fm-badge neutre" title="${this._esc(l.exemption)}">non requis</span>`
        : '<span class="fm-badge bad">manquant</span>';
    }
    const boutons = pieces.map((j, i) => `<button class="fm-piece" data-action="voir-piece"
      data-url="${this._esc(j.file_url)}" data-nom="${this._esc(j.file_name)}"
      title="${this._esc(j.file_name)}">📎 ${pieces.length > 1 ? i + 1 : "voir"}</button>`).join("");
    const verifier = avec_controle && this.peut_generer && l.justificatif_requis
      ? `<button class="fm-piece" data-action="controler"
          data-dt="${this._esc(l.document_type)}" data-dn="${this._esc(l.document_name)}"
          data-url="${this._esc(pieces[0].file_url)}"
          title="Lire le PDF et le confronter à l'écriture">🔍</button>`
      : "";
    return `<span class="fm-act">${boutons}${verifier}</span>`;
  }

  _verdict(l, ecart) {
    const c = l.controle;
    if (!c) return '<span class="muted">—</span>';
    const bulle = [
      c.reference_pdf ? `réf. PDF : ${c.reference_pdf}` : "",
      c.date_pdf ? `date PDF : ${c.date_pdf}` : "",
      c.extrait.tiers ? `tiers PDF : ${c.extrait.tiers}` : "",
      c.extrait.timbre ? `timbre : ${c.extrait.timbre}` : "",
      `modèle : ${c.extrait.modele}`,
    ].filter(Boolean).join(" · ");
    if (c.concordant) {
      return `<span class="fm-badge ok" title="${this._esc(bulle)}">concordant</span>`;
    }
    const motifs = [];
    if ((c.hors_tolerance || []).length) motifs.push(c.hors_tolerance.join(", "));
    if (!c.equilibre) motifs.push("PDF déséquilibré");
    return `<span class="fm-badge bad" title="${this._esc(bulle)}">écart ${
      ecart != null ? this._m(ecart) : ""}</span>
      <div class="fm-regl-note">${this._esc(motifs.join(" · "))}</div>`;
  }

  // ---------------------------------------------------------------- fabriques

  _kpis(liste) {
    return `<div class="fm-kpis">${liste.map(([lbl, val, sub, cls]) =>
      `<div class="fm-kpi ${cls || ""}"><div class="lbl">${this._esc(lbl)}</div>
       <div class="val">${val == null ? "—" : val}</div>
       <div class="sub">${this._esc(sub || "")}</div></div>`).join("")}</div>`;
  }

  _sous(titre) {
    return `<div class="fm-sous">${this._esc(titre)}</div>`;
  }

  _lien(doctype, nom) {
    return this._lien_texte(doctype, nom, nom);
  }

  _lien_texte(doctype, nom, texte) {
    const libelle = this._esc(texte || nom || "");
    if (!doctype || !nom) return libelle || '<span class="muted">—</span>';
    return `<a href="#" data-doc="${this._esc(doctype)}" data-nom="${this._esc(nom)}"
      title="${this._esc(nom)}">${libelle}</a>`;
  }

  _indispo(message) {
    return `<div class="fm-note alerte">${this._esc(message || "Donnée indisponible.")}</div>`;
  }

  _erreur(e) {
    return `<div class="fm-note alerte">Chargement impossible : ${this._esc(String(e))}</div>`;
  }

  _m(v) {
    const n = parseFloat(v);
    if (!isFinite(n)) return "—";
    return n.toLocaleString("fr-TN", { minimumFractionDigits: 3, maximumFractionDigits: 3 });
  }

  _esc(s) {
    return frappe.utils.escape_html(s == null ? "" : String(s));
  }
}
