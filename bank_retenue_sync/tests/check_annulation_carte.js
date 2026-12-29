// Gestes de la page Identification bancaire, sans site ni appel au connecteur.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname,
  "../bank_retenue_sync/page/identification_bancaire/identification_bancaire.js"), "utf8");
const appels = [];
let dialogue, ferme = 0, recharge = 0, refus = false;
let responsable = false, soldeBiat = 0, soldeZitouna = 0;
const frappe = {
  user: { has_role: (role) => responsable && role === "Accounts Manager" },
  pages: { "identification-bancaire": {} },
  utils: { escape_html: (s) => String(s).replaceAll("<", "&lt;").replaceAll(">", "&gt;") },
  datetime: { str_to_user: String },
  ui: { Dialog: class {
    constructor(opts) { dialogue = opts; }
    show() {}
    hide() { ferme++; }
  } },
  call: async (appel) => {
    appels.push(appel);
    if (refus) {
      assert.equal(ferme, refus.ferme + 1, "la fenêtre doit être fermée avant le refus HTTP 417");
      refus.recu = 417;
      throw { status: 417 };
    }
    return { message: { decomposition: {
      postes: [{ libelle: "Sorties", effet: 379 }],
      lignes: [{ date: "2026-12-31", sens: "Debit", montant: 379, raison: "Retour le 02/01 <écart de date>" }],
    } } };
  },
};
const Page = vm.runInNewContext(source + "\nIdentificationBancaire", {
  frappe, __: (t, args = []) => t.replace(/\{(\d+)\}/g, (_, i) => args[i]), flt: Number, format_number: String,
});
const page = Object.create(Page.prototype);
page.load = () => { recharge++; };
page._load_solde = () => { soldeZitouna++; };
page._load_solde_biat = () => { soldeBiat++; };

async function verifier(banque) {
  page._banque = () => banque;
  const r = { cle: "D", autre_cb: "C", reference: "FTTEST", sens: "Debit", montant: 379,
    choix_cb: [{ cle: "C", date: "2026-12-28", operation: "REGLEMENT CB", precedent: "", pieces: ["<JE>"] }],
    groupe: "annulation-cb-D", statut: "A verifier", raison: "Vérifier <JE>" };
  page._data = { rows: [r] };
  for (const statut of ["A verifier", "Identifie"]) {
    const html = page._actions_cell({ ...r, statut });
    assert.equal(html.includes('data-decision="confirmer"'), statut === "A verifier");
    assert.match(html, /data-decision="separer"/);
    assert.doesNotMatch(html, /data-sans-piece|data-rattacher|data-ignorer/);
  }
  if (banque === "Zitouna") {
    assert.match(page._actions_cell({ ...r, lien_manuel: 1 }), /data-detacher/);
  }
  page._arbitrer_cb("D", "confirmer");
  assert.match(dialogue.fields[0].options, /&lt;JE&gt;/);
  assert.match(dialogue.fields[0].options, /Aucune écriture/);
  await dialogue.primary_action({ motif: "Retour confirmé" });
  const a = appels.at(-1);
  assert.match(a.method, /\.arbitrer_annulation_cb$/);
  assert.equal(a.type, "POST");
  assert.deepEqual({ ...a.args }, { cle: "D", autre: "C", decision: "confirmer", motif: "Retour confirmé",
    precedent: "", precedent_autre: "", pieces_vues: '["<JE>"]' });
  refus = { ferme };
  const soldes = [soldeBiat, soldeZitouna];
  const avant = [ferme, recharge];
  page._arbitrer_cb("D", "confirmer");
  await dialogue.primary_action({ motif: "Refus simulé" });
  assert.equal(refus.recu, 417);
  assert.deepEqual([ferme, recharge], avant.map((v) => v + 1));
  assert.deepEqual([soldeBiat, soldeZitouna], soldes.map((n, i) => n + (["BIAT", "Zitouna"][i] === banque ? 1 : 0)));
  refus = false;

  r.arbitrage_cb = { decision: "confirmer", le: "2026-12-28 17:00:00.123456", par: "test", motif: "<motif>" };
  r.statut = "Identifie";
  assert.match(page._raison_cell(r), /&lt;motif&gt;/);
  assert.doesNotMatch(page._raison_cell(r), /123456/);
  assert.doesNotMatch(page._actions_cell(r), /data-decision="confirmer"/);
  page._arbitrer_cb("D", "separer");
  await dialogue.primary_action({ motif: "Deux opérations" });
  assert.equal(appels.at(-1).args.precedent, r.arbitrage_cb.le);
  assert.equal(appels.at(-1).args.decision, "separer");

  r.groupe = null;
  r.statut = "A verifier";
  r.arbitrage_cb.decision = "separer";
  const separe = page._actions_cell(r);
  assert.match(separe, /data-decision="confirmer"/);
  assert.doesNotMatch(separe, /data-decision="separer"/);
  if (banque === "Zitouna") assert.match(separe, /data-sans-piece/);
  r.sens = "Credit";
  r.choix_cb.push({ cle: "D2", date: "2026-12-27", operation: "AUTRE ESSAI", precedent: "", pieces: [] });
  assert.match(page._actions_cell(r), /data-autre="D2"/);
  page._arbitrer_cb("D", "confirmer", "D2");
  assert.match(dialogue.fields[0].options, /AUTRE ESSAI/);
  await dialogue.primary_action({ motif: "Deuxième débit" });
  assert.equal(appels.at(-1).args.autre, "D2");
  assert.equal(appels.at(-1).args.pieces_vues, "[]");

  r.arbitrage_cb = { decision: "invalide" };
  delete r.autre_cb;
  assert.doesNotMatch(page._actions_cell(r), /Effacer/);
  responsable = true;
  assert.match(page._actions_cell(r), /Effacer la décision/);
  page._arbitrer_cb("D", "effacer");
  await dialogue.primary_action({ motif: "Illisible" });
  assert.match(appels.at(-1).method, /\.effacer_decision_cb$/);
  assert.equal(appels.at(-1).type, "POST");
  assert.deepEqual({ ...appels.at(-1).args }, { cle: "D", motif: "Illisible" });
  responsable = false;
}

async function verifierRemises() {
  const clic = {};
  let html, confirmation, confirmer, message, envoi;
  const z = { banque: "Zitouna", name: "Z", ecriture: "<JE>", statut_ecriture: 1, soumise: true, nombre: 2 };
  const modele = { remises: [z, { banque: "BIAT", name: "B", reprise_biat: true }],
    collecte: { messages: 2, nouvelles: [], alertes_cartes: ["Fiche <B> à réimporter"] } };
  responsable = true;
  frappe.ui.Dialog = class {
    constructor() {
      this.$body = {
        html: (s) => { html = s; },
        find: (selecteur) => ({
          val(v) { return v === undefined ? "" : this; }, trigger() {}, each() {},
          on(event, fn) { clic[selecteur] = fn; return this; },
        }),
      };
    }
    set_primary_action() {}
    show() {}
    hide() {}
  };
  frappe.confirm = (s, fn) => { confirmation = s; confirmer = fn; };
  frappe.msgprint = (m) => { message = m; };
  frappe.call = async (appel) => {
    if (appel.type !== "POST") return { message: modele };
    envoi = appel;
    return { message: { echec: true, alertes_cartes: ["Contrôle de <B> interrompu."] } };
  };
  for (const n of [0, 1, 2]) {
    z.reclamations_ecartees = n;
    await page._cartes_biat();
    assert.match(html, /0 remise\(s\) nouvelle\(s\)/);
    assert.match(html, /Fiche &lt;B&gt; à réimporter/);
    clic["[data-defaire-tpe]"]({ currentTarget: { dataset: { defaireTpe: "Z" } } });
    assert.match(confirmation, /&lt;JE&gt;/);
    if (!n) assert.doesNotMatch(confirmation, /écartée/);
    if (n === 1) assert.match(confirmation, /1 réclamation BIAT écartée sera de nouveau examinée/);
    if (n === 2) assert.match(confirmation, /2 réclamations BIAT écartées seront de nouveau examinées/);
    await confirmer();
    assert.match(envoi.method, /\.defaire_remise_zitouna$/);
    assert.equal(envoi.args.ecartees, n);
  }
  clic["[data-reprendre-biat]"]({ currentTarget: { dataset: { reprendreBiat: "B" } } });
  await confirmer();
  assert.match(envoi.method, /\.reprendre_controle_biat$/);
  assert.equal(message.indicator, "red");
  assert.match(message.message, /Contrôle de &lt;B&gt; interrompu/);
}

(async () => {
  for (const banque of ["BIAT", "Zitouna"]) await verifier(banque);
  let cible;
  const demande = { biat: "BIAT", paiement: "<P>", autorisation: "002345", ligne: "L", identite: "preuve" };
  page._ecarter_reclamation({ name: "Z", ecriture: "<JE>", mouvement: "C" }, demande, (cle) => { cible = cle; });
  assert.match(dialogue.fields[0].options, /&lt;P&gt;/);
  assert.match(dialogue.fields[0].options, /002345/);
  assert.match(dialogue.fields[0].options, /&lt;JE&gt;/);
  assert.ok(dialogue.fields[1].reqd);
  await dialogue.primary_action({ motif: "Ticket vérifié" });
  assert.match(appels.at(-1).method, /\.ecarter_reclamation_biat$/);
  assert.equal(appels.at(-1).type, "POST");
  assert.deepEqual({ ...appels.at(-1).args }, { remise: "Z", ecriture: "<JE>", biat: "BIAT",
    ligne: "L", identite: "preuve", motif: "Ticket vérifié" });
  assert.equal(cible, "C");
  page._filters = () => ({ date_to: "2026-12-31" });
  await page._decomposer_ecart();
  assert.equal(appels.at(-1).args.date_max, "2026-12-31");
  assert.match(dialogue.fields[0].options, /Retour le 02\/01 &lt;écart de date&gt;/);
  assert.match(dialogue.fields[0].options, /Sans relevé à cette date/);
  page._filters = () => ({});
  page._solde = { decomposition: { postes: [{}], ecart: 11,
    source_solde: { date_comparaison: "2026-12-31", date_capture: "2026-12-29", solde_capture: 100,
      solde_calcule: 150, erpnext: 139, net_ajoute: 50, mouvements_ajoutes: 3, ancre: "imports" }
  } };
  await page._decomposer_ecart();
  const html = dialogue.fields[0].options;
  for (const texte of ["Écart estimé", "2026-12-31", "2026-12-29", "3 mouvement", "importé", "150 DT", "overflow-x:auto"]) {
    assert.ok(html.includes(texte));
  }
  Object.assign(page._solde.decomposition.source_solde, { ancre: "lendemain", date_capture: "2027-01-01" });
  await page._decomposer_ecart();
  assert.match(dialogue.fields[0].options, /Première capture du lendemain, le 2027-01-01/);
  assert.match(dialogue.fields[0].options, /Retrait des mouvements/);
  assert.match(dialogue.fields[0].options, /datés après l’arrêté/);
  Object.assign(page._solde.decomposition.source_solde, { ancre: "jour", date_capture: "2026-12-31" });
  await page._decomposer_ecart();
  assert.match(dialogue.fields[0].options, /Dernière capture du jour/);
  assert.match(dialogue.fields[0].options, /du jour importé/);
  await verifierRemises();
  console.log("Annulation, séparation, écart à la date d’arrêté et reprise des remises OK");
})();
