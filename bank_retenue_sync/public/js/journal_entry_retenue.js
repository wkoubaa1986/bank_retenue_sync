// Écriture de journal : émettre le certificat de la retenue à la source prélevée sur une dépense.
//
// L'écran ne décide rien : tout vient de bank_retenue_sync.tej.emis_journal. Il rend visible ce
// qui empêcherait d'émettre — fournisseur non rattaché, fiche sans matricule — et permet de le
// corriger sans quitter la pièce.
//
// ⚠️ CE QUI PART SUR TEJ EST DÉCLARATIF ET IRRÉVERSIBLE. Le bouton ne soumet jamais tout seul :
// il propose d'abord une répétition à blanc, et la soumission demande un second geste.

const API = "bank_retenue_sync.tej.emis_journal";

frappe.ui.form.on("Journal Entry", {
  refresh(frm) {
    // Avant validation, ni le montant ni la date de la retenue ne sont définitifs — et TEJ
    // n'accepte pas de correction sans annulation.
    retirer_bandeau(frm);
    if (frm.doc.docstatus !== 1 || frm.is_new()) return;
    frappe.call({ method: `${API}.etat`, args: { journal_entry: frm.doc.name } })
      .then((r) => {
        const etat = r.message || {};
        poser_bouton(frm, etat);
        poser_bandeau(frm, etat);
      });
  },
});

function poser_bouton(frm, etat) {
  if (!etat.concernee) return;
  const emis = etat.statut === "Émis";
  const dep = etat.bloque ? etat.depot || {} : null;
  const libelle = emis
    ? __("Certificat émis ✓")
    : dep
      ? dep.statut === "incertain"
        ? __("Certificat de retenue — à vérifier")
        : __("Certificat de retenue — émission en cours")
      : etat.peut_emettre
        ? __("Émettre le certificat de retenue")
        : __("Certificat de retenue — incomplet");
  const btn = frm.add_custom_button(libelle, () => fenetre(frm, etat));
  // Vert quand c'est fait, orange quand il manque quelque chose ou qu'une émission est en
  // route, rouge quand on peut partir : la couleur dit l'état sans qu'on ait à ouvrir.
  btn.removeClass("btn-default")
     .addClass(emis ? "btn-success" : etat.peut_emettre ? "btn-danger" : "btn-warning");
}

// ---------------------------------------------------------------- le bandeau de suivi
//
// ⚠️ L’ÉTAT DE L’ÉMISSION SE LIT SUR L’ÉCRITURE, PAS DANS UNE FENÊTRE QU’ON FERME. Le suivi
// vivait dans une fenêtre : fermée, plus rien ne disait où en était la déclaration, et une
// soumission qui échouait la laissait tourner sur « Ne relancez pas » sans jamais conclure
// (ACC-JV-2026-01182, 11/12/2026). Le bandeau reste sur la pièce, se met à jour tout seul, et
// réapparaît à chaque ouverture tant que l’émission n’est pas conclue.

const BANDEAUX = {
  en_envoi: { fond: "#e8f1fd", bord: "#2490ef", titre: __("Émission du certificat en cours sur TEJ") },
  en_analyse: { fond: "#fff5e6", bord: "#f59e0b", titre: __("Déclaration enregistrée par TEJ, en cours d’analyse") },
  incertain: { fond: "#fdecec", bord: "#dc2626", titre: __("Émission à vérifier : on ne sait pas si la déclaration est partie") },
  echec: { fond: "#f3f4f6", bord: "#6b7280", titre: __("Rien n’a été soumis à TEJ") },
  refuse: { fond: "#fff5e6", bord: "#f59e0b", titre: __("TEJ a refusé la saisie : rien n’a été déclaré") },
};

function retirer_bandeau(frm) {
  clearTimeout(frm.__brs_tej_timer);
  frm.__brs_tej_timer = null;
  $(frm.layout && frm.layout.wrapper).find(".brs-tej-bandeau").remove();
}

function heure(v) {
  return v ? frappe.datetime.str_to_user(v).slice(0, 16) : "";
}

function dessiner_bandeau(frm, dep, prog) {
  const style = BANDEAUX[dep.statut];
  if (!style) return;
  const esc = frappe.utils.escape_html;
  const p = prog || {};
  let corps = "";
  if (dep.statut === "en_envoi") {
    const pct = p.pct == null ? 0 : Math.max(0, Math.min(100, p.pct));
    corps = `<div style="background:#fff;border-radius:4px;height:8px;overflow:hidden;margin:8px 0 4px">
        <div style="background:#2490ef;height:8px;width:${pct}%;transition:width .6s"></div></div>
      <div style="font-size:12px">${p.pct == null ? __("En file : le robot va démarrer…")
        : `${pct} % — ${esc(p.step || "")}`}</div>
      <div style="font-size:12px;margin-top:4px">${__(
        "Le robot remplit le formulaire du portail : comptez quelques minutes. Vous pouvez quitter cette page. <b>Ne relancez pas.</b>")}</div>`;
  } else if (dep.statut === "en_analyse") {
    corps = `<div style="font-size:12.5px;margin-top:4px">${dep.numero
        ? __("Dépôt n° {0}.", [esc(dep.numero)]) + " " : ""}${__(
        "Le certificat et son PDF arriveront seuls sur cette écriture. Vérification automatique : toutes les 5 minutes la première demi-heure, puis tous les quarts d’heure, puis toutes les 2 heures.")}
      ${dep.derniere_verification
        ? `<br>${__("Dernière vérification : {0}", [heure(dep.derniere_verification)])}` : ""}</div>`;
  } else {
    // Le message du dépôt répète souvent le titre (« rien n’a été soumis à TEJ : … ») : on ne
    // garde que la raison, avec sa majuscule.
    let raison = (dep.message || "").replace(/^rien n[\u0027\u2019]a été soumis( à TEJ)?\s*:?\s*/i, "");
    raison = raison.charAt(0).toUpperCase() + raison.slice(1);
    corps = `<div style="font-size:12.5px;margin-top:4px">${esc(raison)}</div>`;
    if (dep.statut === "echec" || dep.statut === "refuse") {
      corps += `<div style="font-size:12.5px;margin-top:4px"><b>${__(
        "Vous pouvez corriger puis relancer l’émission.")}</b></div>`;
    }
  }
  const actions = [];
  if (dep.statut === "en_analyse" || dep.statut === "incertain") {
    actions.push(`<button class="btn btn-xs btn-default" data-verifier>${__("Vérifier maintenant")}</button>`);
  }
  if (dep.statut === "incertain") {
    actions.push(`<button class="btn btn-xs btn-default" data-lever>${__(
      "J’ai vérifié sur le portail : il n’y a rien")}</button>`);
  }
  const $b = $(`<div class="brs-tej-bandeau" style="margin:10px 15px 0;padding:10px 14px;
      border-radius:8px;border-left:5px solid ${style.bord};background:${style.fond}">
      <div style="font-weight:600">${style.titre}</div>${corps}
      ${actions.length ? `<div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap">${
        actions.join("")}</div>` : ""}</div>`);
  $(frm.layout.wrapper).find(".brs-tej-bandeau").remove();
  $(frm.layout.wrapper).prepend($b);
  $b.find("[data-verifier]").on("click", async () => {
    try {
      await frappe.call({ method: `${API}.verifier`, args: { journal_entry: frm.doc.name },
                          freeze: true, freeze_message: __("Lecture du portail TEJ…") });
    } catch (e) { return; }
    frm.reload_doc();
  });
  $b.find("[data-lever]").on("click", () => {
    frappe.confirm(
      __("Confirmez-vous avoir regardé le portail TEJ et n’y avoir trouvé aucun certificat ni dépôt pour cette pièce ? Le programme relit d’abord le portail ; s’il n’y trouve rien non plus, la pièce redevient émettable."),
      async () => {
        let r;
        try {
          r = (await frappe.call({ method: `${API}.lever_doute`, args: { journal_entry: frm.doc.name },
                                   freeze: true, freeze_message: __("Relecture du portail TEJ…") })).message;
        } catch (e) { return; }
        const res = (r && r.resultat) || {};
        frappe.show_alert({
          message: res.statut === "leve" ? __("Doute levé : la pièce peut être émise.")
            : res.statut === "genere" ? __("Le certificat existe sur TEJ : il a été rattaché.")
            : __("Le portail connaît encore un dépôt pour cette pièce : le doute reste."),
          indicator: res.statut === "leve" || res.statut === "genere" ? "green" : "orange" }, 8);
        frm.reload_doc();
      });
  });
}

function poser_bandeau(frm, etat) {
  if (!etat.concernee || etat.statut === "Émis" || !etat.depot) return;
  const dep = etat.depot;
  if (!BANDEAUX[dep.statut]) return;
  frm.__brs_tej_statut = dep.statut;
  dessiner_bandeau(frm, dep, null);
  if (!["en_envoi", "en_analyse", "incertain"].includes(dep.statut)) return;

  // Le suivi en direct : on INTERROGE, on n’attend pas. Pendant l’envoi, toutes les 5 s (le
  // serveur lit l’étape du robot) ; ensuite toutes les 30 s (lecture locale : c’est la tâche de
  // fond qui relit le portail). Dès que l’état change, la fiche se recharge.
  const nom = frm.doc.name;
  const tic = async () => {
    if (cur_frm !== frm || frm.doc.name !== nom || !$(frm.wrapper).is(":visible")) return;
    let r;
    try {
      r = (await frappe.call({ method: `${API}.suivre`, args: { ligne: nom } })).message || {};
    } catch (e) { return; }
    if (cur_frm !== frm || frm.doc.name !== nom) return;
    const d = r.depot;
    if (r.statut === "Émis" || !d || d.statut !== frm.__brs_tej_statut) {
      frappe.show_alert({
        message: r.statut === "Émis" ? __("Certificat émis ✓") : __("L’émission a changé d’état."),
        indicator: r.statut === "Émis" ? "green" : "blue" }, 6);
      frm.reload_doc();
      return;
    }
    dessiner_bandeau(frm, d, r.progression);
    frm.__brs_tej_timer = setTimeout(tic, d.statut === "en_envoi" ? 5000 : 30000);
  };
  frm.__brs_tej_timer = setTimeout(tic, dep.statut === "en_envoi" ? 1500 : 30000);
}

function fenetre(frm, etat) {
  const M = (v) => format_currency(v || 0, "TND");
  const d = new frappe.ui.Dialog({
    title: __("Certificat de retenue à la source — {0}", [frm.doc.name]),
    fields: [
      { fieldtype: "HTML", fieldname: "resume" },
      { fieldtype: "Section Break", label: __("Le bénéficiaire") },
      // Loyer, honoraires (retenues récurrentes) : le bénéficiaire vient des Réglages, pas d’une fiche.
      etat.nature
        ? {
            fieldtype: "Data", fieldname: "beneficiaire", read_only: 1,
            label: __("Bénéficiaire"), default: etat.fournisseur_lu || "",
            description: __("Retenue récurrente « {0} » : il se règle dans les Réglages Bank Retenue Sync.", [etat.nature]),
          }
        : {
            fieldtype: "Link", fieldname: "supplier", options: "Supplier",
            label: __("Fournisseur"), default: etat.supplier || "",
            description: __("Lu sur la pièce : {0}", [etat.fournisseur_lu || "—"]),
          },
      { fieldtype: "Column Break" },
      {
        fieldtype: "Data", fieldname: "numero_facture",
        label: etat.nature === "Loyer" ? __("N° du reçu du propriétaire")
          : etat.nature ? __("N° de la note d’honoraires") : __("N° de facture fournisseur"),
        default: etat.numero_facture || "",
        description: __("Ce que le portail attend comme « numéro chez le déclarant »."),
      },
      { fieldtype: "Section Break" },
      {
        fieldtype: "Data", fieldname: "email", options: "Email",
        label: __("E-mail du fournisseur"), default: etat.email || "",
        description: __("TEJ l’exige, avec le téléphone, pour un fournisseur déclaré pour la première fois. Enregistré sur sa fiche."),
      },
      { fieldtype: "Column Break" },
      {
        fieldtype: "Data", fieldname: "telephone",
        label: __("Téléphone du fournisseur"), default: etat.telephone || "",
      },
      { fieldtype: "Section Break" },
      { fieldtype: "HTML", fieldname: "lecture_coord" },
      { fieldtype: "HTML", fieldname: "manques" },
      { fieldtype: "HTML", fieldname: "lecture" },
    ],
    primary_action_label: __("Enregistrer et vérifier"),
    primary_action: async (v) => {
      let e;
      try {
        e = (await frappe.call({
          method: `${API}.completer`, freeze: true,
          args: { journal_entry: frm.doc.name, supplier: v.supplier || "",
                  numero_facture: v.numero_facture || "",
                  email: v.email || "", telephone: v.telephone || "" },
        })).message;
      } catch (err) { return; }
      d.hide();
      fenetre(frm, e);
    },
  });
  d.__etat = etat;

  const info = `<table class="table table-bordered" style="font-size:12.5px;margin-bottom:0">
    <tr><td>${__("Montant TTC")}</td><td class="text-right">${M(etat.montant_ttc)}</td>
        <td>${__("Retenue prélevée")}</td>
        <td class="text-right"><b>${M(etat.retenue)}</b></td></tr>
    <tr><td>${__("Montant HT")}</td><td class="text-right">${M(etat.montant_ht)}</td>
        <td>${__("Taux de TVA")}</td>
        <td class="text-right">${etat.taux_tva == null ? "—" : etat.taux_tva + " %"}</td></tr>
    ${
      // ⚠️ UNE LIGNE PAR TAUX quand l'écriture en porte plusieurs : le certificat portera une
      // OPÉRATION par taux, et c'est ce découpage qui part au portail. Un « — » à la place du
      // taux ne dirait plus rien de ce qui est déclaré.
      (etat.operations || []).length > 1
        ? (etat.operations || [])
            .map(
              (o) => `<tr><td>${__("dont HT à {0} %", [o.taux_tva])}</td>
        <td class="text-right">${M(o.montant_ht)}</td>
        <td colspan="2" class="text-muted">${__("une opération du certificat")}</td></tr>`
            )
            .join("")
        : ""
    }
    <tr><td>${etat.nature ? __("Identifiant du bénéficiaire") : __("Matricule fiscal")}</td>
        <td class="text-right" colspan="3">${frappe.utils.escape_html(etat.matricule || "—")}</td></tr>
    ${etat.certificat ? `<tr><td>${__("Certificat")}</td>
        <td class="text-right" colspan="3"><b>${frappe.utils.escape_html(etat.certificat)}</b>
        ${frappe.utils.escape_html(etat.emis_le || "")}</td></tr>` : ""}
  </table>`;
  d.fields_dict.resume.$wrapper.html(info);

  const manques = etat.manques || [];
  const bloc = etat.bloque ? etat.depot || {} : null;
  d.fields_dict.manques.$wrapper.html(
    bloc
      ? `<div class="alert alert-${bloc.statut === "incertain" ? "danger" : "info"}" style="margin:10px 0 0">
           <b>${bloc.statut === "incertain"
             ? __("Une émission est à vérifier : pas de nouvelle émission tant que le doute n’est pas levé.")
             : __("Une émission est déjà en cours pour cette pièce.")}</b>
           <div style="font-size:12px;margin-top:6px">${frappe.utils.escape_html(bloc.message || "")}</div>
           <div style="font-size:12px;margin-top:6px">${__(
             "Le bandeau en haut de l’écriture suit l’émission et propose « Vérifier maintenant ».")}</div></div>`
      : manques.length
      ? `<div class="alert alert-warning" style="margin:10px 0 0">
           <b>${__("Il manque encore :")}</b><ul style="margin:6px 0 0 18px">${
             manques.map((m) => `<li>${frappe.utils.escape_html(m)}</li>`).join("")
           }</ul>
           <div style="font-size:12px;margin-top:6px">${__(
             "Le matricule se corrige sur la fiche du fournisseur, pas ici : deux endroits pour la même donnée finiraient par se contredire."
           )}</div></div>`
      : etat.statut === "Émis"
        ? `<div class="alert alert-success" style="margin:10px 0 0">${__(
            "Le certificat est déjà parti. Il se lit chez le fournisseur et chez l’administration ; le réémettre déclarerait deux fois."
          )}</div>`
        : `<div class="alert alert-info" style="margin:10px 0 0">${__(
            "Tout est réuni. Répétez d’abord à blanc : TEJ remplit le formulaire et rend les montants qu’IL calcule, sans rien valider."
          )}</div>`
  );

  // 🤖 Lire la facture : le scan est deja attache a l’ecriture, autant lui demander le
  // fournisseur ET son matricule fiscal plutot que de les retaper.
  if (etat.statut !== "Émis" && !etat.supplier && !etat.nature) {
    d.fields_dict.lecture.$wrapper.html(
      `<button class="btn btn-sm btn-default" data-lire style="margin-top:8px">🤖 ${__(
        "Lire la facture (fournisseur et matricule)")}</button>
       <div data-resultat style="margin-top:8px"></div>`);
    d.fields_dict.lecture.$wrapper.find("[data-lire]").on("click", () => lire(frm, d));
  }

  // 🤖 L’e-mail et le téléphone sont presque toujours imprimés dans l’en-tête de la facture :
  // autant les y lire que les faire taper. La lecture remplit les cases, elle n’enregistre rien.
  if (etat.statut !== "Émis" && etat.supplier && !etat.nature && (!etat.email || !etat.telephone)) {
    d.fields_dict.lecture_coord.$wrapper.html(
      `<button class="btn btn-sm btn-default" data-coord>🤖 ${__(
        "Lire l’e-mail et le téléphone sur la facture")}</button>
       <span data-coord-resultat class="text-muted" style="font-size:12px;margin-left:8px"></span>`);
    d.fields_dict.lecture_coord.$wrapper.find("[data-coord]").on("click", () => lire_coord(frm, d));
  }

  if (!manques.length && etat.statut !== "Émis" && !etat.bloque) {
    d.set_secondary_action_label(__("Répéter à blanc"));
    d.set_secondary_action(() => lancer(frm, d, true));
    d.set_primary_action(__("Émettre pour de bon"), () => confirmer(frm, d));
  }
  d.show();
}

// Les coordonnées lues ne remplacent jamais ce qui est déjà saisi : elles ne remplissent que
// les cases vides, et rien n’est écrit sur la fiche avant « Enregistrer » ou l’émission.
async function lire_coord(frm, d) {
  const $z = d.fields_dict.lecture_coord.$wrapper.find("[data-coord-resultat]");
  $z.text(__("Lecture en cours…"));
  let r;
  try {
    r = (await frappe.call({ method: `${API}.lire_coordonnees`, freeze: true,
                             freeze_message: __("Lecture de la facture…"),
                             args: { journal_entry: frm.doc.name } })).message || {};
  } catch (e) { $z.empty(); return; }
  if (!r.lu) { $z.text(r.raison || __("Rien de lisible.")); return; }
  const poses = [];
  if (r.email && !d.get_value("email")) { d.set_value("email", r.email); poses.push(r.email); }
  if (r.telephone && !d.get_value("telephone")) {
    d.set_value("telephone", r.telephone); poses.push(r.telephone);
  }
  $z.text(poses.length
    ? __("Lu sur {0} : {1}. Vérifiez avant d’enregistrer.", [r.fichier || "", poses.join(" · ")])
    : __("Rien de plus que ce qui est déjà saisi."));
}

// La lecture PROPOSE, elle ne crée rien : un doublon de fournisseur éparpille ses factures sur
// deux fiches et aucun solde ne veut plus rien dire. La création est un second bouton.
async function lire(frm, d, fichier) {
  const $z = d.fields_dict.lecture.$wrapper.find("[data-resultat]");
  $z.html(`<span class="text-muted">${__("Lecture en cours…")}</span>`);
  let r;
  try {
    r = (await frappe.call({ method: `${API}.lire_facture`, freeze: true,
                             freeze_message: __("Lecture de la facture…"),
                             args: { journal_entry: frm.doc.name, fichier: fichier || null },
                           })).message;
  } catch (e) { $z.empty(); return; }
  // ⚠️ « LA PREMIERE PIECE JOINTE » N’EST PAS « LA FACTURE ». Une ecriture en porte souvent
  // plusieurs : des pages d’une meme facture, mais aussi des avis de virement et des bons de
  // paiement. Le serveur classe et choisit le plus probable — l’ecran montre lequel, et permet
  // d’en essayer un autre.
  const autres = (r.pieces || []).filter((p) => p.nom !== r.fichier && p.lisible);
  const choix = autres.length
    ? `<div style="margin-top:6px;font-size:12px">${__("Lu sur")} :
         <b>${frappe.utils.escape_html(r.fichier || "—")}</b> —
         ${__("essayer plutôt")} ${autres.map(
           (p) => `<button class="btn btn-xs btn-default" data-piece="${
             frappe.utils.escape_html(p.fichier)}" style="margin:2px 4px 0 0">${
             frappe.utils.escape_html(p.nom)}</button>`).join("")}</div>`
    : "";
  if (!r.lu) {
    const lisibles = (r.pieces || []).filter((p) => p.lisible);
    $z.html(`<div class="alert alert-warning" style="margin:0">
      ${frappe.utils.escape_html(r.raison || "")}
      ${lisibles.length > 1 ? `<div style="margin-top:6px">${__("Autres pièces jointes")} :
        ${lisibles.map((p) => `<button class="btn btn-xs btn-default" data-piece="${
          frappe.utils.escape_html(p.fichier)}" style="margin:2px 4px 0 0">${
          frappe.utils.escape_html(p.nom)}</button>`).join("")}</div>` : ""}</div>`);
    $z.find("[data-piece]").on("click", function () {
      lire(frm, d, $(this).attr("data-piece"));
    });
    return;
  }
  const esc = frappe.utils.escape_html;
  const cands = (r.candidats || []).map(
    (c) => `<button class="btn btn-xs btn-default" data-choisir="${esc(c.name)}"
              style="margin:2px 4px 0 0">${esc(c.supplier_name)}</button>`).join("");
  $z.html(`<div class="alert alert-info" style="margin:0">
      <div><b>${__("Fournisseur lu")} :</b> ${esc(r.fournisseur || "—")}</div>
      <div><b>${__("Matricule fiscal lu")} :</b> ${esc(r.matricule || "—")}</div>
      ${cands ? `<div style="margin-top:6px">${__("Fiches proches — choisissez plutôt :")}
                 ${cands}</div>` : ""}
      ${choix}
      ${r.matricule
        ? `<button class="btn btn-sm btn-primary" data-creer style="margin-top:8px">${__(
            "Créer la fiche fournisseur avec ce matricule")}</button>`
        : `<div style="margin-top:6px">${__(
            "Sans matricule lu, la fiche ne servirait pas : le portail l’exige. Complétez-le à la main sur la fiche fournisseur."
          )}</div>`}
    </div>`);
  $z.find("[data-piece]").on("click", function () {
    lire(frm, d, $(this).attr("data-piece"));
  });
  $z.find("[data-creer]").on("click", async () => {
    let e;
    try {
      e = (await frappe.call({
        method: `${API}.creer_fournisseur`, freeze: true,
        args: { journal_entry: frm.doc.name, nom: r.fournisseur, matricule: r.matricule },
      })).message;
    } catch (err) { return; }
    d.hide();
    fenetre(frm, e);
  });
  $z.find("[data-choisir]").on("click", async function () {
    const e = (await frappe.call({
      method: `${API}.completer`, freeze: true,
      args: { journal_entry: frm.doc.name, supplier: $(this).attr("data-choisir") },
    })).message;
    d.hide();
    fenetre(frm, e);
  });
}

function confirmer(frm, d) {
  frappe.confirm(
    __("Déclarer définitivement cette retenue sur TEJ pour {0} ? Un certificat soumis se lit chez le fournisseur et chez l’administration ; l’annuler laisse une trace.",
       [frm.doc.name]),
    () => lancer(frm, d, false)
  );
}

// Ce qui a été tapé dans la fenêtre (e-mail, téléphone, n° de facture) s’enregistre AVANT de
// partir : quand tout est réuni, le bouton principal devient « Émettre », et sans ce passage une
// coordonnée saisie à l’instant ne serait jamais écrite sur la fiche du fournisseur.
async function enregistrer_saisie(frm, d) {
  const v = d.get_values(true) || {};
  const e = d.__etat || {};
  const change = (v.email || "") !== (e.email || "") || (v.telephone || "") !== (e.telephone || "")
    || (v.numero_facture || "") !== (e.numero_facture || "") || (v.supplier || "") !== (e.supplier || "");
  if (!change) return true;
  try {
    d.__etat = (await frappe.call({
      method: `${API}.completer`, freeze: true,
      args: { journal_entry: frm.doc.name, supplier: v.supplier || "",
              numero_facture: v.numero_facture || "",
              email: v.email || "", telephone: v.telephone || "" },
    })).message || e;
  } catch (err) { return false; }
  return !(d.__etat.manques || []).length;
}

async function lancer(frm, d, dry_run) {
  if (!(await enregistrer_saisie(frm, d))) { d.hide(); fenetre(frm, d.__etat || {}); return; }
  let res;
  try {
    res = (await frappe.call({
      method: `${API}.emettre`, freeze: true,
      freeze_message: dry_run ? __("Répétition sur TEJ…") : __("Mise en file…"),
      args: { ligne: frm.doc.name, dry_run: dry_run ? 1 : 0 },
    })).message;
  } catch (e) { return; }
  d.hide();
  res = res || {};
  const esc = frappe.utils.escape_html;
  const M = (v) => format_currency(v || 0, "TND");

  // ⚠️ LA SOUMISSION NE REND PAS UN RESULTAT, ELLE REND UNE FILE. Le portail se pilote au
  // navigateur : plusieurs minutes, sur un service a worker unique. La requete rend la main
  // tout de suite, et c’est le BANDEAU de l’ecriture qui suit la suite — sans fenetre a garder
  // ouverte.
  if (!dry_run && res.statut === "en file") {
    frappe.show_alert({ message: __("Émission lancée : le bandeau de l’écriture suit son avancement."),
                        indicator: "blue" }, 7);
    frm.reload_doc();
    return;
  }
  // Rien n’est parti, et on sait pourquoi : la fenetre se rouvre sur ce qui manque, avec les
  // cases pour le saisir (l’e-mail et le telephone qu’exige TEJ la premiere fois).
  if (res.statut === "impossible") {
    fenetre(frm, Object.assign({}, d.__etat || {}, { manques: res.manques || [] }));
    return;
  }
  if (res.statut === "a verifier" || res.statut === "depot en analyse") {
    frappe.msgprint({
      title: res.statut === "a verifier" ? __("Une émission est à vérifier") : __("Une émission est déjà en cours"),
      indicator: "red",
      message: `${esc((res.depot || {}).message || "")}<p style="margin-top:8px"><b>${__(
        "Rien n’a été envoyé.")}</b></p>` });
    frm.reload_doc();
    return;
  }
  if (res.statut === "deja chez tej") {
    frappe.msgprint({
      title: __("Ce certificat existe déjà sur TEJ"), indicator: "orange",
      message: __("Le portail porte déjà un certificat pour ce numéro de facture et ce matricule (référence {0}). Rien n’a été envoyé.",
                  [esc((res.doublon || {}).reference || "?")]) });
    frm.reload_doc();
    return;
  }
  // La répétition : ce que TEJ calcule, face à ce que la pièce a retenu.
  const calc = res.calcule || {};
  const resume = dry_run && res.statut === "repetition"
    ? `<table class="table table-bordered" style="font-size:12.5px">
         <tr><td>${__("Retenue de la pièce")}</td><td class="text-right">${M(res.retenue_facture)}</td></tr>
         <tr><td>${__("Retenue calculée par TEJ")}</td><td class="text-right"><b>${
           calc.retenue == null ? "—" : M(calc.retenue)}</b></td></tr>
         <tr><td>${__("Écart")}</td><td class="text-right" style="color:${
           res.ecart ? "#dc2626" : "inherit"}">${res.ecart == null ? "—" : M(res.ecart)}</td></tr>
       </table><p>${__("Rien n’a été validé : c’était une répétition.")}</p>`
    : "";
  frappe.msgprint({
    title: dry_run ? __("Répétition") : __("Émission"),
    indicator: res.reference || res.statut === "repetition" ? "green" : "orange",
    message: `${resume}<details><summary class="text-muted" style="font-size:12px">${__(
      "Réponse complète")}</summary><pre style="white-space:pre-wrap;font-size:11.5px">${
      esc(JSON.stringify(res, null, 2))}</pre></details>`,
  });
  frm.reload_doc();
}
