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

console.log(`\n${n} test superati`);
