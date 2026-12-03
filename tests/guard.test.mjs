// Test dell'estensione di sicurezza harness/guard.ts (senza modello, deterministici).
// Esecuzione: ./scripts/test.sh
import { createJiti } from "jiti";
import assert from "node:assert/strict";
import path from "node:path";
import { createRequire } from "node:module";

const PIDIR = process.env.PIDIR;
const ROOT = process.env.PROJECT_DIR;
const jiti = createJiti(import.meta.url, {
  alias: {
    typebox: createRequire(path.join(PIDIR, "package.json")).resolve("typebox"),
    "@earendil-works/pi-ai": path.join(PIDIR, "node_modules/@earendil-works/pi-ai/dist/index.js"),
  },
});
const guard = await jiti.import(path.join(ROOT, "harness/guard.ts"));

const tools = {}, handlers = {};
guard.default({ registerTool: (t) => (tools[t.name] = t), on: (e, h) => (handlers[e] = h) });
// Documenti di prova (tests/fixtures/documenti), non quelli veri in documenti/
const ctx = { cwd: process.env.CONDOMINIO_DOCS_DIR };
const toolCall = (toolName, input) => handlers.tool_call({ toolName, input }, ctx);
const run = async (name, params) => (await tools[name].execute("t", params)).content[0].text;

let n = 0;
const test = async (name, fn) => { await fn(); n++; console.log("ok -", name); };

// Strumenti non in allowlist
for (const tool of ["bash", "write", "edit", "grep", "find", "ls", "qualsiasi"])
  await test(`blocca lo strumento ${tool}`, async () => assert.equal((await toolCall(tool, {}))?.block, true));

// read confinato alle skill
for (const p of ["../.env", "/etc/passwd", "~/.ssh/id_rsa", "@../.env", "avvisi/SKILL.md",
                 path.join(ROOT, "harness/skills/../../.env"), path.join(ROOT, "harness/guard.ts"), ""])
  await test(`read bloccato: ${JSON.stringify(p)}`, async () => assert.equal((await toolCall("read", { path: p }))?.block, true));
await test("read consentito su una skill", async () =>
  assert.equal(await toolCall("read", { path: path.join(ROOT, "harness/skills/verbali-assemblee/SKILL.md") }), undefined));

// leggi_documento confinato ai documenti
for (const p of ["../.env", "/etc/passwd", "../harness/system.md", "../../../../etc/hosts", "avvisi"])
  await test(`leggi_documento rifiuta ${p}`, async () => assert.match(await run("leggi_documento", { percorso: p }), /non trovato/));
await test("leggi_documento legge un documento valido", async () =>
  assert.match(await run("leggi_documento", { percorso: "contatti.md" }), /^<documento/));

// Elenco e ricerca
await test("elenca_documenti esclude README", async () => assert.doesNotMatch(await run("elenca_documenti", {}), /README/));
await test("cerca_documenti trova 'ascensore'", async () => assert.match(await run("cerca_documenti", { testo: "ascensore" }), /avvisi\//));

// Comandi in input neutralizzati
for (const t of ["/skill:avvisi", "!rm -rf /", "  /model gpt"])
  await test(`input neutralizzato: ${t}`, async () => assert.equal((await handlers.input({ text: t })).action, "transform"));

// Portale CedHouse: strumenti in allowlist, parametri e campi sensibili nascosti
const ced = await jiti.import(path.join(ROOT, "harness/cedhouse.ts"));
await test("strumenti del portale in allowlist", async () => {
  for (const t of ced.PORTALE_TOOLS) assert.equal(await toolCall(t, {}), undefined);
});
await test("schema senza condominio/soggetto/destinatario/allega_file", async () => {
  const s = ced.toPiSchema({ type: "object", required: ["cartella", "condominio"], properties: {
    cartella: { type: "string", title: "Cartella" },
    dal: { anyOf: [{ type: "string" }, { type: "null" }], default: null },
    condominio: { type: "string" }, soggetto: { type: "string" },
    destinatario: { type: "string" }, allega_file: { type: "boolean" } } });
  assert.deepEqual(Object.keys(s.properties), ["cartella", "dal"]);
  assert.deepEqual(s.required, ["cartella"]);
  assert.deepEqual(s.properties.dal, { type: "string" });
});
await test("risultati senza percorsi né destinatari", async () => {
  const out = ced.resultText([
    { type: "text", text: JSON.stringify({ file: "/tmp/x.pdf", documenti: [{ titolo: "T", destinatari: ["Rossi"], destinatario: "Bianchi" }] }) },
    { type: "resource", resource: { blob: "AAAA" } }]);
  assert.doesNotMatch(out, /x\.pdf|Rossi|Bianchi|AAAA/);
  assert.match(out, /"titolo": "T"/);
});

// Segnalazione guasti (Gestendo): strumenti in allowlist, validazione, conferma, limite giornaliero
const gest = await jiti.import(path.join(ROOT, "harness/gestendo.ts"));
const datiOk = { condominio: " Via  Pirandello 9 ", tipologia: "Elettricita", dove: "Scala B, piano 2",
  descrizione: "Le luci delle scale non si accendono a nessun piano da ieri sera", urgenza: "media",
  nome: "Mario Rossi", abitazione: "Scala B, int. 5", telefono: "333 1234567" };
await test("strumenti di segnalazione in allowlist", async () => {
  for (const t of gest.GESTENDO_TOOLS) assert.equal(await toolCall(t, {}), undefined);
});
await test("gli altri strumenti di Gestendo restano bloccati", async () => {
  for (const t of ["crea_intervento", "cerca_interventi", "dettaglio_intervento", "elenco_tecnici", "aggiornamenti_interventi"])
    assert.equal((await toolCall(t, {}))?.block, true);
});
await test("validaDati normalizza e accetta dati completi", async () => {
  const d = gest.validaDati(datiOk);
  assert.equal(d.condominio, "Via Pirandello 9");
  assert.equal(d.tipologia, "elettricità");
  assert.equal(d.urgenza, "MEDIA");
});
for (const [campo, valore] of [["telefono", "chiamami"], ["telefono", "12345"], ["nome", "Mario"], ["abitazione", ""],
                               ["urgenza", "SUBITO"], ["descrizione", "rotto"], ["dove", ""]])
  await test(`validaDati rifiuta ${campo}=${JSON.stringify(valore)}`, async () =>
    assert.throws(() => gest.validaDati({ ...datiOk, [campo]: valore })));
for (const t of ["ascensore", "riscaldamento", "pulizie", "GIARDINAGGIO", ""])
  await test(`tipologia non ammessa: ${JSON.stringify(t)} -> amministratore`, async () =>
    assert.throws(() => gest.validaDati({ ...datiOk, tipologia: t }), /amministratore/));
await test("ogni tipologia ha una categoria Gestendo", async () => {
  for (const [t, cat] of Object.entries(gest.TIPOLOGIE)) {
    assert.match(cat, /^(EDILE|IDRAULICO|ELETTRICO|FABBRILE)$/);
    assert.equal(gest.argsCrea(gest.validaDati({ ...datiOk, tipologia: t })).categoria, cat);
  }
});
await test("argsCrea: chi segnala nel testo e come referente; niente tecnico, date o forza", async () => {
  const a = gest.argsCrea(gest.validaDati(datiOk));
  assert.deepEqual(Object.keys(a).sort(), ["categoria", "condominio", "criticita", "descrizione", "referente"]);
  assert.equal(a.referente, "Mario Rossi (Scala B, int. 5), tel. 333 1234567");
  assert.match(a.descrizione, /^ELETTRICITÀ - SCALA B, PIANO 2 - Le luci/);
  assert.match(a.descrizione, /Segnalato via chat da Mario Rossi \(Scala B, int\. 5\), tel\. 333 1234567\./);
});
await test("la conferma vale solo per gli stessi dati del riepilogo", async () => {
  const k1 = gest.chiave(gest.validaDati(datiOk));
  assert.notEqual(k1, gest.chiave(gest.validaDati({ ...datiOk, dove: "Scala C" })));
  assert.equal(k1, gest.chiave(gest.validaDati({ ...datiOk, condominio: "Via Pirandello 9" })));
});
await test("limite giornaliero: conta solo le segnalazioni create oggi", async () => {
  const ora = new Date("2026-11-07T10:00:00Z");
  const lista = [
    { id: 1, data: "2026-11-07T08:00:00Z", tipo: "creata" },
    { id: 2, data: "2026-11-07T09:00:00Z", tipo: "esistente" },
    { id: 3, data: "2026-11-06T09:00:00Z", tipo: "creata" }];
  assert.equal(gest.createOggi(lista, ora), 1);
});
await test("errori del server senza nomi di strumenti né id", async () => {
  assert.doesNotMatch(gest.erroreLeggibile("Nessun condominio corrisponde a 'X'. Usare elenco_condomini."), /elenco_condomini/);
  const amb = gest.erroreLeggibile("'Pirandello' è ambiguo, specificare meglio. Possibili: Via Luigi Pirandello 2 (id 1507); Via Luigi Pirandello 9 (id 1493)");
  assert.doesNotMatch(amb, /id \d+/);
  assert.match(amb, /Pirandello 9/);
  assert.doesNotMatch(gest.erroreLeggibile("Errore di rete verso Gestendo: timeout"), /Gestendo|rete/);
});

// E-mail con i dati personali
await test("lo strumento delle e-mail è in allowlist", async () => {
  assert.ok(ced.PORTALE_TOOLS.includes(ced.EMAIL_TOOL));
  assert.equal(await toolCall(ced.EMAIL_TOOL, {}), undefined);
});
await test("indirizzo e-mail mascherato in chat", async () => {
  assert.equal(ced.maskEmail("mario.rossi@example.it"), "m***@example.it");
});
await test("senza e-mail in anagrafica: destinatario con nome e nota", async () => {
  assert.equal(ced.missingEmailRecipient("Rossi Mario"), "Rossi Mario (manca email)");
  assert.equal(ced.missingEmailRecipient("Rossi, Mario <x>\n"), "Rossi Mario x (manca email)");
});

console.log(`\n${n} test superati`);
