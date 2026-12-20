// Fenêtre et gestes de la page, sans navigateur ni appel au site.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname,
  "../bank_retenue_sync/page/identification_bancaire/identification_bancaire.js"), "utf8");
const ordre = { doctype: "BRS Ordre de Paiement", name: "OP-1", date: "2026-12-01",
  texte: "Traite n° 012345 — <Fournisseur>", montant: 123.456, exact: true };
const journal = { doctype: "Journal Entry", name: "JE-A", montant: 10 };
const mouvement = { cle: "test", date: "2026-12-21", sens: "Debit", montant: 123.456, statut: "A verifier" };

async function verifier(banque) {
  const appels = [];
  let dialogue, confirmation, solde;
  const champs = {};
  const frappe = {
    pages: { "identification-bancaire": {} },
    utils: { escape_html: (s) => String(s).replaceAll("<", "&lt;").replaceAll(">", "&gt;") },
    datetime: { str_to_user: String }, router: { slug: String }, show_alert: () => {},
    confirm: (texte, ok) => { confirmation = texte; return ok(); },
    call: async (appel) => {
      appels.push(appel);
      if (appel.method.endsWith(".candidats_rattachement")) {
        return { message: { mouvement: { ...mouvement, banque }, candidats: [journal],
          traites: [ordre, { ...ordre, name: "OP-2", montant: 123.457, exact: false }] } };
      }
      return { message: { statut: "Identifie" } };
    },
    ui: { Dialog: class {
      constructor(config) {
        dialogue = config;
        this.fields_dict = {};
        for (const f of config.fields.filter((c) => c.fieldname)) {
          const champ = champs[f.fieldname] = {
            html(t) {
              this.texte = t;
              this.cases = Array.from(t.matchAll(/data-piece="([^"]+)"/g), (m) => ({ name: m[1] }));
            },
            find() { return this; }, on(evt, fn) { this[evt] = fn; },
            each(fn) { this.cases.forEach((c, i) => fn(i, c)); },
          };
          this.fields_dict[f.fieldname] = { $wrapper: champ, $input: champ };
        }
      }
      show() {}
      hide() {}
    } },
  };
  const Page = vm.runInNewContext(source + "\nIdentificationBancaire", {
    frappe, __: (t) => t, flt: Number, format_number: (v) => Number(v).toFixed(3),
    $: (objet) => ({ attr: () => objet.name, closest: () => ({ toggleClass() {} }) }),
  });
  const page = Object.create(Page.prototype);
  page._banque = () => banque;
  page.load = () => {};
  page._load_solde_biat = () => { solde = "BIAT"; };
  page._load_solde = () => { solde = "Zitouna"; };
  const actions = page._actions_cell(mouvement);
  assert.match(actions, /data-rattacher/);
  if (banque === "BIAT") {
    assert.doesNotMatch(actions, /data-sans-piece|data-basculer|data-credit-fournisseur/);
    for (const cas of [{ sens: "Credit" }, { statut: "Identifie" }, { ignore_manuel: 1 }, { lien_manuel: 1 }]) {
      assert.doesNotMatch(page._actions_cell({ ...mouvement, ...cas }), /data-rattacher/);
    }
  }
  await page._rattacher("test");
  assert.match(champs.liste.texte, /Échéance 2026-12-01/);
  assert.match(champs.liste.texte, /Traite n° 012345 — &lt;Fournisseur&gt;/);
  assert.match(champs.liste.texte, /data-piece="OP-2"\s+disabled/);
  assert.match(champs.liste.texte, /123\.457/);
  const cocher = (name) => champs.liste.change({ currentTarget: { name, checked: true } });
  if (banque === "BIAT") {
    assert.equal(champs.ajouter, undefined);
    assert.doesNotMatch(champs.liste.texte, /JE-A/);
  } else {
    assert.ok(champs.ajouter);
    cocher("OP-1");
    cocher("JE-A");
    assert.deepEqual(champs.liste.cases.filter((c) => c.checked).map((c) => c.name), ["JE-A"]);
  }
  cocher("OP-1");
  assert.deepEqual(champs.liste.cases.filter((c) => c.checked).map((c) => c.name), ["OP-1"]);
  assert.match(champs.total.texte, /0\.000<\/b> ✅/);
  await dialogue.primary_action({ motif: "" });
  assert.equal(appels.length, 1);
  await dialogue.primary_action({ motif: "Avis de débit" });
  const envoi = appels[1];
  assert.match(envoi.method, /\.rattacher$/);
  assert.equal(envoi.type, "POST");
  assert.deepEqual(JSON.parse(envoi.args.pieces), [{ doctype: ordre.doctype, name: ordre.name }]);
  assert.equal(envoi.args.motif, "Avis de débit");
  assert.equal(solde, banque);

  for (const manuel of [0, 1]) {
    const html = page._row({ ...mouvement, statut: "Identifie", raison: ordre.texte, ordre_traite: "OP-1",
      lien_manuel: manuel, lien_pieces: [journal], document_type: journal.doctype, document_name: journal.name });
    assert.match(html, /Traite n° 012345 — &lt;Fournisseur&gt;/);
    assert.match(html, /JE-A/);
    assert.match(html, /data-detacher="test" data-traite/);
    assert.doesNotMatch(html, /data-rattacher|data-ignorer|data-defaire/);
  }
  page._detacher("test", true);
  assert.match(confirmation, /Annuler le transfert/);
  assert.match(appels[2].method, /\.detacher$/);
}

(async () => {
  for (const banque of ["Zitouna", "BIAT"]) await verifier(banque);
  console.log("Rattachement et détachement des traites, Zitouna et BIAT OK");
})();
