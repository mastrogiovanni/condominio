// Test dell'estensione di sicurezza harness/guard.ts (senza modello, deterministici).
// Esecuzione: ./tests/run.sh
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
const ctx = { cwd: path.join(ROOT, "documenti") };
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
  assert.equal(await toolCall("read", { path: path.join(ROOT, "harness/skills/avvisi/SKILL.md") }), undefined));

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

await test("strumento email in allowlist, indirizzo mascherato", async () => {
  assert.ok(ced.PORTALE_TOOLS.includes("invia_risposta_email"));
  assert.equal(ced.maskEmail("mario.rossi@gmail.com"), "m•••@gmail.com");
});

await test("dati personali: rate, versamenti e detrazioni sempre personali", async () => {
  for (const t of ["rate_da_pagare", "versamenti", "ultima_detrazione_fiscale"])
    assert.equal(ced.isPersonalResult(t, {}, [], new Set()).personal, true);
  for (const t of ["regolamento_condominio", "fornitori_condominio", "spese_gestione", "elenco_fatture", "elenca_gestioni"])
    assert.equal(ced.isPersonalResult(t, {}, ['{"x": 1}'], new Set()).personal, false);
});
await test("dati personali: documenti personali e loro allegati", async () => {
  const docs = JSON.stringify({ documenti: [
    { titolo: "Circolare", tipo: "Condominio", allegati: [{ id: "AAA" }] },
    { titolo: "Sollecito", tipo: "Personale", allegati: [{ id: "BBB" }] }] });
  const r = ced.isPersonalResult("cerca_documenti", {}, [docs], new Set());
  assert.deepEqual([r.personal, r.ids], [true, ["bbb"]]);
  const general = JSON.stringify({ documenti: [{ tipo: "Condominio", allegati: [{ id: "AAA" }] }] });
  assert.equal(ced.isPersonalResult("elenca_documenti", {}, [general], new Set()).personal, false);
  assert.equal(ced.isPersonalResult("scarica_documento", { id_allegato: "BBB" }, ['{"testo": "..."}'], new Set(["bbb"])).personal, true);
  assert.equal(ced.isPersonalResult("scarica_documento", { id_allegato: "AAA" }, ['{"testo": "..."}'], new Set(["bbb"])).personal, false);
});

console.log(`\n${n} test superati`);
