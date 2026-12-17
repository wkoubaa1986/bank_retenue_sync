// Depuis l'app, node bank_retenue_sync/tests/check_pieces_envoi.js. Aucun appel au site.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const fichier = path.join(__dirname, "../bank_retenue_sync/page/facturation_mensuelle/facturation_mensuelle.js");
const paiement = { document_type: "Payment Entry", document_name: "PAY" };
const journal = { document_type: "Journal Entry", document_name: "JE" };
const mois = "2026-11";
const archive = { name: "ZIP", nom_fichier: "novembre.zip", taille: "43 Mo" };
const appels = [], messages = [];
let dlg, minuterie, dossier, repondre;
const zone = () => ({
  html(h) { this.contenu = h; },
  text(t) { this.contenu = t; },
  val() { return this.texte; },
  on(ev, ...args) { this[ev] = args.at(-1); return this; },
  cliquer(i) { this.click({ currentTarget: { dataset: { index: String(i) } } }); },
});
const frappe = {
  pages: { "facturation-mensuelle": {} },
  utils: { escape_html: (s) => s.replaceAll("<", "&lt;") },
  msgprint: (message) => messages.push(message),
  async call({ method, args }) {
    if (method.endsWith(".get_envois")) return { message: dossier };
    if (method.endsWith(".rechercher_pieces")) {
      if (args.texte === "ancien") return new Promise((resolve) => { repondre = resolve; });
      return { message: [{ ...paiement, tiers: "<tiers>", montant: 50 }] };
    }
    assert.ok(method.endsWith(".envoyer_au_comptable"));
    appels.push(JSON.parse(JSON.stringify(args)));
    return { message: { envoi: { statut: "Simulé" }, deja_parties: [{ dossier: "2026-11" }] } };
  },
  ui: { Dialog: class {
    constructor(opts) {
      dlg = this;
      Object.assign(this, opts);
      const elements = {};
      this.racine = zone();
      this.racine.find = (s) => (elements[s] ||= zone());
      this.fields_dict = { pieces: { $wrapper: this.racine } };
    }
    case() { return this.fields.find((f) => f.fieldname === "avec_dossier"); }
    get_primary_btn() { return { prop() {} }; }
    show() {}
    hide() { this.on_hide(); }
  } },
};

const Page = vm.runInNewContext(fs.readFileSync(fichier, "utf8") + "\nFacturationMensuelle", {
  frappe, __: (t) => t, clearTimeout() {}, setTimeout(fn) { minuterie = fn; },
});
const page = Object.assign(Object.create(Page.prototype), {
  mois, peut_generer: true, _charger_mensuel() {}, _charger_bandeau() {},
});
const saisir = (q) => {
  const champ = dlg.racine.find("input");
  champ.texte = q;
  champ.input();
  return minuterie();
};
const envoyer = (valeur) => dlg.primary_action({ avec_dossier: valeur, destinataires: "a@example.invalid" });

async function verifier() {
  dossier = { mois, mode: "simulation" };
  await page._envoyer_au_comptable();
  assert.equal(dlg.case().default, 0);
  await envoyer(0);
  assert.equal(appels.length, 0);
  const ancien = saisir("ancien");
  await saisir("PAY");
  repondre({ message: [journal] });
  await ancien;
  const resultats = dlg.racine.find('[data-liste="resultats"]');
  assert.match(resultats.contenu, /&lt;tiers>/);
  resultats.cliquer(0);
  resultats.cliquer(0);
  await envoyer(0);
  assert.deepEqual(appels[0].pieces, [paiement]);
  assert.equal(appels[0].fichier, null);
  assert.equal(appels[0].avec_dossier, 0);

  dossier = { ...dossier, archive };
  await page._envoyer_au_comptable([journal, paiement]);
  assert.equal(dlg.case().default, 1);
  dlg.racine.find('[data-liste="selection"]').cliquer(1);
  await envoyer(1);
  assert.deepEqual(appels[1].pieces, [journal]);
  assert.equal(appels[1].fichier, "ZIP");
  assert.match(messages.at(-1).message, /retirée du brouillon de 2026-11/);
  await page._envoyer_au_comptable([paiement]);
  await envoyer("0");
  assert.equal(appels[2].fichier, null);
  assert.equal(appels[2].avec_dossier, 0);
  await page._envoyer_au_comptable();
  await envoyer(1);
  assert.deepEqual(appels[3].pieces, []);
  assert.equal(appels[3].fichier, "ZIP");

  const bilan = { nb_manquantes: 1, mois: [{ mois, lignes: [
    { ...paiement, etat: "manquante" }, { ...journal, etat: "modifiee" },
  ] }] };
  const detail = page._detail_bandeau(bilan);
  assert.equal(detail.match(/data-role="piece-manquante"/g).length, 1);
  assert.match(detail, /envoyer-pieces/);
  page.peut_generer = false;
  assert.doesNotMatch(page._detail_bandeau(bilan), /piece-manquante|envoyer-pieces/);
  console.log("OK · recherche, réponse périmée, ajout, retrait, sélection, ZIP facultatif, bandeau, brouillons");
}

verifier().catch((err) => { console.error(err); process.exitCode = 1; });
