// Cartes carburant TotalEnergies — espace Banque (22/12/2026).
//
// Une tuile par carte et UN verdict : solde suffisant, à recharger (et combien), recharge en cours, carte bloquée.
// L'écran ne paie rien : il dit le virement à faire et donne le RIB de Total. Le calcul est côté serveur
// (bank_retenue_sync.carburant.total), ici on peint. Après un virement BIAT, la demande de recharge est déposée
// par le robot (carburant.depot) : l'écran dit où elle en est, et fait choisir la carte si le motif ne la dit pas.
frappe.pages["cartes-carburant"].on_page_load = function (wrapper) {
  frappe.ui.make_app_page({ parent: wrapper, title: __("Cartes carburant"), single_column: true });
  wrapper.cartes_carburant = new CartesCarburant(wrapper);
};
frappe.pages["cartes-carburant"].on_page_show = function (wrapper) {
  if (wrapper.cartes_carburant) wrapper.cartes_carburant.charger();
};

const CC_API = "bank_retenue_sync.api.cartes_carburant.";
const cc_esc = (s) => frappe.utils.escape_html(s == null ? "" : String(s));
const cc_dt = (n) => (Math.round((+n || 0) * 1000) / 1000).toLocaleString("fr-FR", { minimumFractionDigits: 3, maximumFractionDigits: 3 });
const cc_quand = (d) => (d ? frappe.datetime.str_to_user(String(d).slice(0, 16)) : "");
const cc_jour = (d) => (d ? frappe.datetime.str_to_user(String(d).slice(0, 10)) : "");

class CartesCarburant {
  constructor(wrapper) {
    this.$root = $(wrapper).find(".layout-main-section");
    this.$root.append(frappe.render_template("cartes_carburant", {}));
    this.$root.on("click", '[data-action="actualiser"]', () => this.actualiser(0));
    this.$root.on("click", '[data-action="reessayer"]', () => this.actualiser(1));
    this.$root.on("click", '[data-action="copier"]', (ev) => this.copier($(ev.currentTarget).attr("data-rib")));
    this.$root.on("click", '[data-action="regler"]', (ev) => this.regler($(ev.currentTarget).attr("data-numero")));
    this.$root.on("click", '[data-action="corriger"]', (ev) => this.corriger($(ev.currentTarget).attr("data-piece")));
    this.$root.on("click", '[data-action="choisir"]', (ev) => this.choisir($(ev.currentTarget).attr("data-identifiant")));
    this.$root.on("click", '[data-action="preparer"]', (ev) => this.preparer($(ev.currentTarget).attr("data-numero")));
    this.$root.on("click", '[data-action="ecart"]', (ev) => this.ecart($(ev.currentTarget).attr("data-periode")));
    this.charger();
  }

  async charger() {
    this.d = (await frappe.call({ method: CC_API + "situation" })).message;
    this.peindre();
    clearTimeout(this._minuteur);
    if (this.d.passage.en_cours) this._minuteur = setTimeout(() => this.charger(), 6000);
  }

  peindre() {
    const d = this.d, p = d.passage;
    const niveaux = d.cartes.map((c) => c.verdict.niveau);
    let bandeau = "";
    if (p.suspendu) {
      bandeau += `<div class="cc-bandeau attente"><div class="gros">⏸ ${__("Le robot ne lit plus les cartes")}</div>
        <div class="petit">${__("Le portail TotalEnergies a refusé sa connexion. Ouvrez le portail à la main pour vérifier le mot de passe, puis relancez.")}</div>
        ${d.peut_regler ? `<button type="button" class="btn btn-warning btn-sm" style="margin-top:8px" data-action="reessayer">${__("Réessayer")}</button>` : ""}</div>`;
    } else if (p.erreur && !p.reussi) {
      bandeau += `<div class="cc-bandeau attente"><div class="gros">⚠️ ${__("Dernière lecture échouée")}</div>
        <div class="petit">${cc_esc(p.erreur)}</div></div>`;
    }
    // Les virements que le robot a préparés dans MyBIAT : il ne reste qu'à les valider sur le téléphone.
    (d.virements_prepares || []).forEach((v) => {
      const titre = v.niveau === "a_approuver" ? `📱 ${__("Virement de {0} DT à valider sur votre téléphone", [cc_dt(v.montant)])}`
        : v.niveau === "a_verifier" ? `⚠️ ${__("Virement de {0} DT à vérifier dans MyBIAT", [cc_dt(v.montant)])}`
        : `⏳ ${__("Le robot prépare le virement de {0} DT…", [cc_dt(v.montant)])}`;
      const suite = v.niveau === "a_approuver"
        ? __("Carte {0}. Ouvrez l’application MyBIAT Corporate et validez-le. Ensuite tout suit : la demande de recharge est déposée chez Total au relevé suivant.", [v.court])
        : v.niveau === "a_verifier" ? `${cc_esc(v.texte)}` : __("Carte {0}. Cela prend une à deux minutes.", [v.court]);
      bandeau += `<div class="cc-bandeau ${v.niveau === "a_approuver" ? "agir" : "attente"}"><div class="gros">${titre}</div>
        <div class="petit">${suite}</div></div>`;
    });
    if (d.a_virer > 0) {
      const biat = d.rib[0], autres = d.rib.slice(1);
      bandeau += `<div class="cc-bandeau agir">
        <div class="gros">${d.virements_a_faire.length > 1
          ? __("{0} virements à faire à Total, un par carte", [d.virements_a_faire.length])
          : __("Virement à faire à Total : {0} DT", [cc_dt(d.a_virer)])}</div>
        <table class="cc-virements">${d.virements_a_faire.map((v) => `<tr>
          <td>${cc_esc(v.vehicule || __("Carte"))} <span class="b">${cc_esc(v.court)}</span></td>
          <td class="n"><b>${cc_dt(v.montant)} DT</b></td>
          <td>${__("Motif")} : « ${cc_esc(v.motif)} »</td>
          <td>${d.peut_regler ? `<button type="button" class="btn btn-danger btn-xs" data-action="preparer" data-numero="${cc_esc(v.numero)}">🏦 ${__("Préparer le virement")}</button>` : ""}</td></tr>
          ${v.incident ? `<tr><td colspan="4" class="b">${cc_esc(v.incident)}</td></tr>` : ""}`).join("")}</table>
        <div class="petit">${d.virement_auto
          ? __("Le robot prépare ce virement dans MyBIAT à la prochaine lecture des cartes ; vous n’aurez qu’à le valider dans l’application MyBIAT Corporate. Pour ne pas attendre : « Préparer le virement ».")
          : d.depot_auto
          ? __("Bénéficiaire : TotalEnergies Marketing Tunisie. « Préparer le virement » : le robot le saisit dans MyBIAT et vous le validez sur votre téléphone. Ou faites-le vous-même depuis la BIAT avec ce motif. Ensuite, la demande de recharge est déposée toute seule après le relevé suivant.")
          : __("Bénéficiaire : TotalEnergies Marketing Tunisie. Après chaque virement, déposez la demande de recharge de la carte sur le portail, avec l’avis de virement.")}</div>
        <div class="cc-rib"><div><div class="b">${cc_esc(biat.banque)} · ${cc_esc(biat.agence)}</div><div class="n">${cc_esc(biat.rib)}</div></div>
          <button type="button" class="btn btn-default btn-sm" data-action="copier" data-rib="${cc_esc(biat.rib)}">📋 ${__("Copier le RIB")}</button></div>
        <details class="cc-autres"><summary>${__("Autres banques de Total")}</summary>
          ${autres.map((r) => `<div>${cc_esc(r.banque)} · ${cc_esc(r.agence)} : <b>${cc_esc(r.rib)}</b></div>`).join("")}</details>
      </div>`;
    } else if (niveaux.includes("en_cours")) {
      bandeau += `<div class="cc-bandeau attente"><div class="gros">⏳ ${__("Recharge en cours chez Total")}</div>
        <div class="petit">${__("Rien à faire : le solde montera dès que Total aura traité la demande.")}</div></div>`;
    } else if (niveaux.includes("virement_parti")) {
      bandeau += `<div class="cc-bandeau attente"><div class="gros">⏳ ${__("Virement validé, recharge à venir")}</div>
        <div class="petit">${__("Rien à faire : la demande de recharge est déposée chez Total au prochain relevé BIAT, avec l’avis de la banque.")}</div></div>`;
    } else if (d.cartes.length && !p.suspendu && niveaux.some((n) => n === "ok") && !(d.virements_prepares || []).length) {
      bandeau += `<div class="cc-bandeau ok"><div class="gros">✅ ${__("Les cartes ont assez de solde")}</div></div>`;
    }
    if (d.a_reclasser.length) {
      bandeau += `<div class="cc-bandeau attente">
        <div class="gros">${__("{0} recharge(s) comptée(s) en dépense : {1} DT", [d.a_reclasser.length, cc_dt(d.total_a_reclasser)])}</div>
        <div class="petit">${__("Une recharge n’est pas une dépense : c’est la facture mensuelle de Total qui compte le carburant. Sans correction, il sera compté deux fois.")}</div>
        <table class="cc-reclasser">${d.a_reclasser.map((x) => `<tr>
          <td>${cc_jour(x.date)}</td><td class="n"><b>${cc_dt(x.montant)}</b></td>
          <td><a href="/app/journal-entry/${encodeURIComponent(x.piece)}" target="_blank">${cc_esc(x.piece)}</a><br><span class="b">${cc_esc(x.compte)}</span></td>
          <td>${d.peut_regler ? `<button type="button" class="btn btn-warning btn-xs" data-action="corriger" data-piece="${cc_esc(x.piece)}">${__("Corriger")}</button>` : ""}</td>
        </tr>`).join("")}</table></div>`;
    }
    this.$root.find("[data-bandeau]").html(bandeau);

    const tuiles = d.cartes.map((c) => {
      const qui = c.vehicule || c.conducteur_nom || (c.matricule && c.matricule !== "HORS PARC" ? c.matricule : "") || __("Carte sans véhicule");
      const lignes = [];
      if (c.vehicule && c.conducteur_nom) lignes.push(cc_esc(c.conducteur_nom));
      if (["en_cours", "bloquee", "a_approuver", "a_verifier", "virement_parti", "en_preparation"].includes(c.verdict.niveau)) lignes.push(cc_esc(c.verdict.texte));
      if (c.suivie && c.valide) lignes.push(`${__("Seuil")} <b>${cc_dt(c.seuil)}</b> · ${__("recharge")} <b>${cc_dt(c.montant)}</b>`);
      if (c.releves > 1) lignes.push(`${__("Dépensé sur 30 jours")} : <b>${cc_dt(c.conso_30j)} DT</b> · ${__("ce mois")} : <b>${cc_dt(c.conso_mois)} DT</b>`);
      if (c.derniere_recharge) lignes.push(`${__("Dernière recharge")} : <b>${cc_dt(c.derniere_recharge.montant)} DT</b> ${__("le")} ${cc_jour(c.derniere_recharge.date)}`);
      if (c.solde_le) lignes.push(`${__("Solde du")} ${cc_quand(c.solde_le)}`);
      return `<div class="cc-carte ${cc_esc(c.verdict.niveau)}">
        <div class="cc-haut"><span class="cc-qui">${cc_esc(qui)}</span><span class="cc-num">${cc_esc(c.court)}</span></div>
        <div class="cc-solde">${c.solde == null ? "—" : cc_dt(c.solde)} <small>DT</small></div>
        <span class="cc-verdict">${cc_esc(c.verdict.titre || c.verdict.texte)}</span>
        <div class="cc-lignes">${lignes.join("<br>")}</div>
        ${d.peut_regler ? `<button type="button" class="btn btn-default btn-xs cc-regler" data-action="regler" data-numero="${cc_esc(c.numero)}">⚙ ${__("Régler")}</button>` : ""}
      </div>`;
    });
    this.$root.find("[data-cartes]").html(tuiles.join("") ||
      `<div class="cc-vide">${__("Aucune carte lue pour le moment. Appuyez sur « Actualiser ».")}</div>`);

    const lu = p.en_cours ? `⏳ ${__("Lecture du portail en cours…")}`
      : (p.dernier_succes ? `${__("Portail lu le")} ${cc_quand(p.dernier_succes)}` : __("Portail jamais lu"));
    this.$root.find("[data-lu]").text(lu + (d.reglages.actif ? "" : ` · ${__("lecture automatique éteinte (Réglages)")}`));
    this.$root.find('[data-action="actualiser"]').prop("disabled", !!p.en_cours || !!p.suspendu);

    this.$root.find("[data-depots]").html(this.depots());
    this.$root.find("[data-controle]").html(this.controle());

    const hist = d.recharges.map((r) => {
      const etat = r.etat || r.etat_demande || "";
      const classe = r.echec ? "echec" : (r.finie ? "" : "attente");
      return `<tr><td>${cc_quand(r.date_demande)}</td><td>${cc_esc(r.court)}</td><td>${cc_esc(r.mode)}</td>
        <td class="n">${cc_dt(r.montant)}</td><td class="${classe}">${cc_esc(etat)}${r.motif ? " · " + cc_esc(r.motif) : ""}</td>
        <td>${cc_esc(r.demande)}</td><td>${this.compta(r.compta)}</td></tr>`;
    });
    this.$root.find("[data-hist]").html(hist.length
      ? `<table><thead><tr><th>${__("Date")}</th><th>${__("Carte")}</th><th>${__("Payée par")}</th><th class="n">${__("Montant (DT)")}</th>
           <th>${__("État")}</th><th>${__("Demande")}</th><th>${__("Banque")}</th></tr></thead><tbody>${hist.join("")}</tbody></table>`
      : `<div class="cc-vide">${__("Aucune recharge connue.")}</div>`);
  }

  async actualiser(reessayer) {
    try {
      await frappe.call({ method: CC_API + "actualiser", args: { reessayer }, freeze: true });
      frappe.show_alert({ message: __("Lecture du portail demandée. L’écran se met à jour tout seul."), indicator: "blue" });
    } finally {
      this.charger();
    }
  }

  // Les virements BIAT partis chez Total : où en est la demande de recharge de chacun.
  depots() {
    const d = this.d;
    if (!d.depots || !d.depots.length) return "";
    const lignes = d.depots.map((x) => {
      const quoi = `${cc_jour(x.date)} · <b>${cc_dt(x.montant)} DT</b>${x.court ? " → " + __("carte") + " " + cc_esc(x.court) : ""}
        <div class="b">${cc_esc(x.reference)}${x.motif ? " · « " + cc_esc(x.motif) + " »" : ""}</div>`;
      let classe = "", etat = "";
      if (x.statut === "deposee") {
        etat = `✅ ${__("Demande n° {0}", [cc_esc(x.demande)])}${x.etat ? " · " + cc_esc(x.etat) : ""}`;
      } else if (x.statut === "a_deposer" || x.statut === "sans_avis") {
        classe = "attente";
        etat = `⏳ ${x.raison ? cc_esc(x.raison) : __("demande déposée au prochain passage")}`;
      } else if (x.statut === "a_choisir") {
        classe = "agir";
        etat = `❓ ${cc_esc(x.raison || "")} ${d.peut_regler
          ? `<button type="button" class="btn btn-danger btn-xs" data-action="choisir" data-identifiant="${cc_esc(x.identifiant)}">${__("Choisir la carte")}</button>` : ""}`;
      } else {
        classe = "agir";
        etat = `⚠️ ${cc_esc(x.raison || x.statut)}`;
      }
      return `<div class="cc-depot ${classe}"><div>${quoi}</div><div>${etat}</div></div>`;
    });
    return `<div class="cc-depots"><h6>${__("Virements partis chez Total")}</h6>${lignes.join("")}</div>`;
  }

  choisir(identifiant) {
    const x = (this.d.depots || []).find((y) => y.identifiant === identifiant);
    if (!x) return;
    const dlg = new frappe.ui.Dialog({
      title: __("Virement de {0} DT : quelle carte recharger ?", [cc_dt(x.montant)]),
      fields: [{ fieldname: "carte", fieldtype: "Select", label: __("Carte"), reqd: 1,
                 options: this.d.cartes_valides.map((c) => ({ value: c.numero, label: c.libelle })) }],
      primary_action_label: __("Déposer la demande"),
      primary_action: async (v) => {
        await frappe.call({ method: CC_API + "deposer_demande", args: { identifiant, carte: v.carte }, freeze: true });
        dlg.hide();
        frappe.show_alert({ message: __("Demande confiée au robot. L’écran se met à jour tout seul."), indicator: "blue" });
        this.charger();
      },
    });
    dlg.show();
  }

  compta(v) {
    if (!v) return "";
    const lien = v.piece ? `<a href="/app/journal-entry/${encodeURIComponent(v.piece)}" target="_blank">${cc_esc(v.piece)}</a>` : "";
    const banque = cc_esc(v.banque || "");
    if (v.statut === "comptabilisee") return `✅ ${banque} · ${lien}`;
    if (v.statut === "en_charge") return `<span class="attente">⚠️ ${banque} · ${__("comptée en dépense")} (${lien})</span>`;
    if (v.statut === "a_comptabiliser") return `<span class="attente">${banque} · ${__("virement vu, écriture au prochain passage")}</span>`;
    if (v.statut === "attend") return `<span class="attente">${__("virement pas encore vu au relevé")}</span>`;
    if (v.statut === "ambigu") return `<span class="echec">${__("plusieurs virements possibles : à rattacher à la main")}</span>`;
    return lien;
  }

  corriger(piece) {
    const x = this.d.a_reclasser.find((y) => y.piece === piece);
    if (!x) return;
    frappe.confirm(
      __("Reporter {0} DT de « {1} » vers le compte « Carte Total » ? L’écriture {2} reste intacte.", [cc_dt(x.montant), cc_esc(x.compte), cc_esc(x.piece)]),
      async () => {
        const r = (await frappe.call({ method: CC_API + "corriger_recharge", args: { piece }, freeze: true })).message;
        frappe.show_alert({ message: __("Corrigé par {0}", [r.je]), indicator: "green" });
        this.charger();
      });
  }

  copier(rib) {
    const brut = String(rib || "").replace(/\s+/g, "");
    frappe.utils.copy_to_clipboard(brut);
  }

  // Le compte « Carte Total » contre les soldes réels des cartes : une fois par mois, à l'arrivée de la facture.
  controle() {
    const k = this.d.controle;
    if (!k) return "";
    const m = k.mois, j = k.jour;
    let corps = `<div class="gros">${m.statut === "pret" ? (m.niveau === "juste" ? "✅ " : "⚠️ ") : "🧾 "}${cc_esc(m.texte)}</div>`;
    if (m.statut === "pret") {
      corps += `<div class="cc-compte">
          <div><span>${__("Compte au {0}", [cc_jour(m.fin)])}</span><b>${cc_dt(m.compte)}</b></div>
          <div><span>${__("Sur les cartes")}</span><b>${cc_dt(m.total_cartes)}</b></div>
          ${m.total_route ? `<div><span>${__("Recharges en route")}</span><b>${cc_dt(m.total_route)}</b></div>` : ""}
          <div><span>${__("Écart")}</span><b>${cc_dt(m.ecart)}</b></div></div>
        <div class="b">${m.cartes.map((c) => `${cc_esc(c.court)} : ${cc_dt(c.solde)} (${__("lu le")} ${cc_quand(c.lu_le)})`).join(" · ")}</div>`;
      if (m.regularisation) {
        corps += `<div class="b">${__("Régularisé par")} <a href="/app/journal-entry/${encodeURIComponent(m.regularisation)}" target="_blank">${cc_esc(m.regularisation)}</a></div>`;
      } else if (m.niveau !== "juste" && this.d.peut_regler) {
        corps += `<button type="button" class="btn btn-warning btn-xs" style="margin-top:8px" data-action="ecart" data-periode="${cc_esc(m.periode)}">${__("Corriger l’écart")}</button>`;
      }
    }
    corps += `<div class="b" style="margin-top:8px">${__("Aujourd’hui : compte {0} DT, cartes {1} DT. La différence ({2} DT) est le carburant du mois que Total n’a pas encore facturé.", [cc_dt(j.compte), cc_dt(j.cartes), cc_dt(j.reste)])}</div>`;
    return `<div class="cc-controle ${cc_esc(m.statut === "pret" ? m.niveau : "")}"><h6>${__("Compte « Carte Total » et cartes")}</h6>${corps}</div>`;
  }

  ecart(periode) {
    const m = this.d.controle.mois;
    const sens = m.ecart > 0
      ? __("Le compte porte {0} DT de plus que les cartes : ce montant passera en charge de carburant.", [cc_dt(Math.abs(m.ecart))])
      : __("Le compte porte {0} DT de moins que les cartes : ce montant sera remis sur le compte, en diminution de la charge de carburant.", [cc_dt(Math.abs(m.ecart))]);
    frappe.confirm(`${sens}<br><br>${__("Une écriture de régularisation datée du {0} sera créée et validée. Une seule par mois.", [cc_jour(m.fin)])}`,
      async () => {
        const r = (await frappe.call({ method: CC_API + "corriger_ecart", args: { periode }, freeze: true })).message;
        frappe.show_alert({ message: __("Écart régularisé : {0}", [r.je]), indicator: "green" });
        this.charger();
      });
  }

  preparer(numero) {
    const v = this.d.virements_a_faire.find((x) => x.numero === numero);
    if (!v) return;
    frappe.confirm(
      __("Le robot va préparer dans MyBIAT un virement de <b>{0} DT</b> vers TotalEnergies pour la carte <b>{1}</b> (motif « {2} »).<br><br>Il ne le valide pas : vous le validerez dans l’application MyBIAT Corporate.", [cc_dt(v.montant), cc_esc(v.court), cc_esc(v.motif)]),
      async () => {
        await frappe.call({ method: CC_API + "preparer_virement", args: { numero }, freeze: true });
        frappe.show_alert({ message: __("Le robot prépare le virement : une à deux minutes."), indicator: "blue" });
        this.charger();
      });
  }

  regler(numero) {
    const c = this.d.cartes.find((x) => x.numero === numero);
    if (!c) return;
    const dlg = new frappe.ui.Dialog({
      title: __("Carte {0}", [c.court]),
      fields: [
        { fieldname: "vehicule", fieldtype: "Autocomplete", label: __("Véhicule"), default: c.vehicule || "",
          options: this.d.vehicules || [], ignore_validation: 1, max_items: 40,
          description: __("Choisissez dans la liste des véhicules, ou écrivez librement.") },
        { fieldname: "conducteur", fieldtype: "Link", options: "Employee", label: __("Conducteur habituel"), default: c.conducteur || "" },
        { fieldname: "seuil", fieldtype: "Float", precision: 3, label: __("Seuil d’alerte (DT)"), default: c.seuil_propre || 0,
          description: __("0 = le seuil par défaut ({0} DT)", [cc_dt(this.d.reglages.seuil)]) },
        { fieldname: "montant_recharge", fieldtype: "Float", precision: 3, label: __("Montant d’une recharge (DT)"), default: c.montant_propre || 0,
          description: __("0 = le montant par défaut ({0} DT)", [cc_dt(this.d.reglages.recharge)]) },
        { fieldname: "suivie", fieldtype: "Check", label: __("Suivre cette carte (alerte sous le seuil)"), default: c.suivie ? 1 : 0 },
      ],
      primary_action_label: __("Enregistrer"),
      primary_action: async (v) => {
        await frappe.call({ method: CC_API + "regler_carte", args: { numero, ...v }, freeze: true });
        dlg.hide();
        this.charger();
      },
    });
    dlg.show();
  }
}
