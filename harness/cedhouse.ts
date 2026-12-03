/**
 * Estensione Pi: dati personali del portale CedHouse (rate, versamenti, documenti, spese...)
 * tramite il server MCP in mcp/ (Pi non supporta MCP: qui c'è un piccolo client MCP su stdio).
 *
 * Funzionamento:
 *   1. All'avvio si chiede al server MCP l'elenco degli strumenti e si registrano in Pi, con il
 *      prefisso "portale_", solo quelli in PORTALE_TOOLS (mai gli strumenti dell'amministrazione).
 *   2. Il condomino dice nome, cognome e condominio; il modello chiama `identifica_condomino`.
 *      L'estensione avvia il server con CEDHOUSE_SOGGETTO / CEDHOUSE_CONDOMINIO e verifica che
 *      la persona esista, in modo univoco, in quel condominio.
 *   3. Da quel momento, per tutta la chat, il server MCP gira BLOCCATO su quella persona e quel
 *      condominio (modalità "solo dati personali"): il modello non può chiedere dati di altri,
 *      perché i parametri `soggetto`, `destinatario` e `condominio` non gli vengono nemmeno offerti.
 *      L'identità è salvata nella cartella della sessione della chat e non si può cambiare dalla chat.
 *   4. I dati personali non si scrivono in chat: `prepara_email_dati_personali` mette in coda una
 *      BOZZA di e-mail (servizio e-mail, cartella Bozze IMAP) indirizzata solo all'e-mail che il
 *      condomino ha in anagrafica sul portale. L'amministrazione la controlla e la invia a mano.
 *
 * Variabili d'ambiente (dal bot):
 *   CEDHOUSE_MCP_COMMAND      eseguibile del server MCP (default: cedhouse-mcp)
 *   CONDOMINIO_SESSION_DIR    cartella della sessione Pi di questa chat (per salvare l'identità)
 *   CEDHOUSE_USERNAME/PASSWORD/PHPSESSID/BASE_URL  credenziali del portale, passate solo al server MCP
 *   EMAIL_DRAFT_COMMAND       comando (array JSON) di draft_email.py; se manca niente bozze di e-mail
 *   NATS_URL                  coda NATS, passata solo a draft_email.py
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import * as crypto from "node:crypto";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import * as readline from "node:readline";

/** Strumenti MCP esposti al modello (nome in Pi = "portale_" + nome MCP). */
export const MCP_TOOLS = [
  "rate_da_pagare",
  "versamenti",
  "ultima_detrazione_fiscale",
  "regolamento_condominio",
  "elenca_cartelle_documenti",
  "elenca_documenti",
  "cerca_documenti",
  "scarica_documento",
  "elenca_gestioni",
  "spese_gestione",
  "preventivo_consuntivo",
  "elenco_fatture",
  "fornitori_condominio",
] as const;
export const IDENTIFY_TOOL = "identifica_condomino";
export const EMAIL_TOOL = "prepara_email_dati_personali";
export const PORTALE_TOOLS = [IDENTIFY_TOOL, EMAIL_TOOL, ...MCP_TOOLS.map((n) => `portale_${n}`)];

/** Parametri decisi dall'estensione, mai dal modello. */
const HIDDEN_PARAMS = new Set(["condominio", "soggetto", "destinatario", "allega_file"]);
/** Campi tolti dai risultati: percorsi locali e nomi di altri condomini destinatari delle circolari. */
const STRIPPED_KEYS = new Set(["file", "destinatari", "destinatario"]);
const MAX_ATTEMPTS = 5;
const MAX_EMAILS_PER_DAY = 5;
const EMAIL_TIMEOUT_MS = 60_000;
const CALL_TIMEOUT_MS = 240_000; // la prima ricerca nell'archivio documenti può durare un minuto
const PASSTHROUGH_ENV = ["PATH", "HOME", "LANG", "TZ", "CEDHOUSE_USERNAME", "CEDHOUSE_PASSWORD",
  "CEDHOUSE_PHPSESSID", "CEDHOUSE_BASE_URL", "CEDHOUSE_LOG_LEVEL",
  // Archivio dei documenti scaricati e conversione in Markdown (mcp/src/cedhouse_mcp/documents.py)
  "REDIS_URL", "CONDOMINIO_REDIS_PREFIX", "CONDOMINIO_DOCUMENTS_DIR", "CONDOMINIO_CHAT_ID", "CONDOMINIO_CONVERSION_MODEL", "OPENROUTER_API_KEY"];

// ---------------------------------------------------------------------------
// Client MCP minimale (JSON-RPC 2.0, una riga JSON per messaggio, su stdio)
// ---------------------------------------------------------------------------

interface McpTool { name: string; description?: string; inputSchema: Record<string, any> }
interface McpContent { type: string; text?: string }

export class McpClient {
  private proc: ChildProcessWithoutNullStreams;
  private nextId = 1;
  private pending = new Map<number, { resolve: (v: any) => void; reject: (e: Error) => void; timer: NodeJS.Timeout }>();
  private exited: Error | null = null;
  private stderrTail: string[] = [];

  /** `label` compare nei log del bot davanti alle righe di stderr del server (es. "[gestendo-mcp]"). */
  constructor(command: string, env: Record<string, string>, private label = "cedhouse-mcp") {
    this.proc = spawn(command, ["stdio"], { env, stdio: ["pipe", "pipe", "pipe"] });
    readline.createInterface({ input: this.proc.stdout }).on("line", (line) => this.onLine(line));
    readline.createInterface({ input: this.proc.stderr }).on("line", (line) => {
      this.stderrTail = [...this.stderrTail.slice(-19), line];
      process.stderr.write(`[${this.label}] ${line}\n`); // finisce nei log del bot (PI STDERR)
    });
    const fail = (err: Error) => {
      this.exited ??= err;
      for (const p of this.pending.values()) { clearTimeout(p.timer); p.reject(err); }
      this.pending.clear();
    };
    this.proc.on("error", (e) => fail(new Error(`avvio del server MCP non riuscito: ${e.message}`)));
    this.proc.on("exit", (code) => fail(new Error(`server MCP terminato (codice ${code}): ${this.stderrTail.slice(-3).join(" | ")}`)));
  }

  get alive() { return this.exited === null; }

  private onLine(line: string) {
    let msg: any;
    try { msg = JSON.parse(line); } catch { return; }
    if (typeof msg.id !== "number" || !this.pending.has(msg.id)) return; // notifiche, log...
    const p = this.pending.get(msg.id)!;
    this.pending.delete(msg.id);
    clearTimeout(p.timer);
    if (msg.error) p.reject(new Error(msg.error.message ?? JSON.stringify(msg.error)));
    else p.resolve(msg.result);
  }

  private write(msg: object) { this.proc.stdin.write(JSON.stringify(msg) + "\n"); }

  request(method: string, params: object = {}, timeoutMs = CALL_TIMEOUT_MS): Promise<any> {
    if (this.exited) return Promise.reject(this.exited);
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`il servizio esterno non ha risposto entro ${timeoutMs / 1000} s`));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      this.write({ jsonrpc: "2.0", id, method, params });
    });
  }

  async initialize() {
    await this.request("initialize", {
      protocolVersion: "2025-06-18",
      capabilities: {},
      clientInfo: { name: "condominio-pi", version: "1.0" },
    }, 60_000);
    this.write({ jsonrpc: "2.0", method: "notifications/initialized" });
  }

  async listTools(): Promise<McpTool[]> { return (await this.request("tools/list")).tools ?? []; }

  async callTool(name: string, args: object): Promise<{ content: McpContent[]; isError?: boolean }> {
    return this.request("tools/call", { name, arguments: args });
  }

  close() {
    if (this.alive) this.proc.kill();
  }
}

// ---------------------------------------------------------------------------
// Utilità
// ---------------------------------------------------------------------------

/** Schema MCP (pydantic) -> schema per Pi: senza i parametri nascosti e senza anyOf con null. */
export function toPiSchema(schema: Record<string, any>): Record<string, any> {
  const clean = (s: any): any => {
    if (Array.isArray(s)) return s.map(clean);
    if (!s || typeof s !== "object") return s;
    if (Array.isArray(s.anyOf)) {
      const notNull = s.anyOf.filter((x: any) => x?.type !== "null");
      if (notNull.length === 1) {
        const { anyOf: _a, ...rest } = s;
        return clean({ ...rest, ...notNull[0] });
      }
    }
    const out: any = {};
    for (const [k, v] of Object.entries(s)) {
      if (k === "title") continue;
      if (k === "default" && v === null) continue;
      out[k] = clean(v);
    }
    return out;
  };
  const props = Object.fromEntries(
    Object.entries(schema.properties ?? {}).filter(([k]) => !HIDDEN_PARAMS.has(k)).map(([k, v]) => [k, clean(v)]),
  );
  const required = (schema.required ?? []).filter((k: string) => !HIDDEN_PARAMS.has(k));
  return { type: "object", properties: props, ...(required.length ? { required } : {}) };
}

/** Testo del risultato per il modello: solo blocchi di testo, senza percorsi e nomi di terzi. */
export function resultText(content: McpContent[]): string {
  const strip = (v: any): any => {
    if (Array.isArray(v)) return v.map(strip);
    if (!v || typeof v !== "object") return v;
    return Object.fromEntries(Object.entries(v).filter(([k]) => !STRIPPED_KEYS.has(k)).map(([k, x]) => [k, strip(x)]));
  };
  return content
    .filter((c) => c.type === "text" && typeof c.text === "string")
    .map((c) => {
      try { return JSON.stringify(strip(JSON.parse(c.text!)), null, 1); } catch { return c.text!; }
    })
    .join("\n");
}

const text = (t: string) => ({ content: [{ type: "text" as const, text: t }], details: {} });

interface Identity { soggetto?: string; condominio?: string; tentativi: number; data?: string }

/** "mario.rossi@example.it" -> "m***@example.it": in chat l'indirizzo non si mostra per intero. */
export function maskEmail(email: string): string {
  const [user, domain] = email.split("@");
  return `${user.slice(0, 1)}***@${domain}`;
}

/** Destinatario della bozza quando in anagrafica manca l'e-mail: lo completa l'amministrazione. */
export function missingEmailRecipient(soggetto: string): string {
  return `${soggetto.replace(/[\r\n,<>"]/g, " ").replace(/\s+/g, " ").trim()} (manca email)`;
}

/** Esegue draft_email.py: 0 = bozza salvata, 2 = in coda (servizio e-mail non ancora arrivato). */
function runDraftCommand(command: string[], args: string[], body: string): Promise<{ code: number; output: string }> {
  return new Promise((resolve, reject) => {
    const env: Record<string, string> = {};
    for (const k of ["PATH", "HOME", "LANG", "TZ", "NATS_URL"]) if (process.env[k]) env[k] = process.env[k]!;
    const p = spawn(command[0], [...command.slice(1), ...args], { env, stdio: ["pipe", "pipe", "pipe"] });
    let output = "";
    p.stdout.on("data", (d) => { output += d; });
    p.stderr.on("data", (d) => { output += d; });
    const timer = setTimeout(() => { p.kill(); reject(new Error("la coda delle e-mail non ha risposto in tempo")); }, EMAIL_TIMEOUT_MS);
    p.on("error", (e) => { clearTimeout(timer); reject(e); });
    p.on("exit", (code) => { clearTimeout(timer); resolve({ code: code ?? 1, output: output.slice(-2000) }); });
    p.stdin.end(body);
  });
}

// ---------------------------------------------------------------------------
// Estensione
// ---------------------------------------------------------------------------

export default async function (pi: ExtensionAPI) {
  const command = process.env.CEDHOUSE_MCP_COMMAND || "cedhouse-mcp";
  const sessionDir = process.env.CONDOMINIO_SESSION_DIR;
  const identityFile = sessionDir ? path.join(sessionDir, "identita-portale.json") : null;
  const downloadDir = fs.mkdtempSync(path.join(os.tmpdir(), "cedhouse-"));

  const loadIdentity = (): Identity => {
    try { return JSON.parse(fs.readFileSync(identityFile!, "utf8")); } catch { return { tentativi: 0 }; }
  };
  const saveIdentity = (id: Identity) => {
    if (identityFile) fs.writeFileSync(identityFile, JSON.stringify(id, null, 1), { mode: 0o600 });
  };
  let identity = loadIdentity();

  const startServer = (soggetto?: string, condominio?: string) => {
    const env: Record<string, string> = {};
    for (const k of PASSTHROUGH_ENV) if (process.env[k]) env[k] = process.env[k]!;
    Object.assign(env, { CEDHOUSE_SOLO_DATI_PERSONALI: "true", CEDHOUSE_DOWNLOAD_DIR: downloadDir });
    if (soggetto) env.CEDHOUSE_SOGGETTO = soggetto;
    if (condominio) env.CEDHOUSE_CONDOMINIO = condominio;
    return new McpClient(command, env);
  };

  let server: McpClient | null = null;
  let starting: Promise<McpClient> | null = null;
  /** Server MCP bloccato sul condomino identificato (avviato al primo uso, riavviato se cade). */
  const lockedServer = (): Promise<McpClient> => {
    if (server?.alive) return Promise.resolve(server);
    starting ??= (async () => {
      const s = startServer(identity.soggetto, identity.condominio);
      try {
        await s.initialize();
        server = s;
        return s;
      } catch (e) { s.close(); throw e; } finally { starting = null; }
    })();
    return starting;
  };

  const cleanup = () => {
    server?.close();
    fs.rmSync(downloadDir, { recursive: true, force: true });
  };
  pi.on("session_shutdown", async () => cleanup());
  process.once("exit", cleanup);

  // --- Strumenti del portale (schemi letti dal server MCP) ----------------

  let tools: McpTool[] = [];
  const probe = startServer();
  try {
    await probe.initialize();
    tools = await probe.listTools();
  } catch (e) {
    process.stderr.write(`[cedhouse] strumenti del portale non disponibili: ${(e as Error).message}\n`);
  } finally {
    probe.close();
  }

  for (const tool of tools.filter((t) => (MCP_TOOLS as readonly string[]).includes(t.name))) {
    const name = `portale_${tool.name}`;
    pi.registerTool({
      name,
      label: `Portale: ${tool.name.replaceAll("_", " ")}`,
      description: `${tool.description ?? ""}\nDati del portale dell'amministrazione, relativi al condomino identificato.`,
      parameters: Type.Unsafe<Record<string, any>>(toPiSchema(tool.inputSchema)),
      async execute(_id, params) {
        if (!identity.soggetto) {
          throw new Error("Condomino non ancora identificato: chiedi nome, cognome e condominio, poi usa identifica_condomino.");
        }
        const args = Object.fromEntries(Object.entries(params ?? {}).filter(([k]) => !HIDDEN_PARAMS.has(k)));
        const result = await (await lockedServer()).callTool(tool.name, args);
        const body = resultText(result.content ?? []);
        if (result.isError) throw new Error(body || "errore del portale");
        return text(body || "Nessun dato.");
      },
    });
  }

  // --- Identificazione -----------------------------------------------------

  pi.registerTool({
    name: IDENTIFY_TOOL,
    label: "Identifica condomino",
    description:
      "Identifica il condomino sul portale dell'amministrazione, dati nome e cognome e il condominio " +
      "(indirizzo dell'edificio). Necessario, una sola volta per chat, prima di usare gli strumenti portale_*. " +
      "Dopo l'identificazione si possono consultare solo i dati di quella persona e di quel condominio.",
    promptSnippet: "Identifica il condomino (nome, cognome, condominio) per consultare i suoi dati sul portale",
    promptGuidelines: [
      "Per rate, versamenti, detrazioni, spese e documenti del portale chiedi al condomino nome, cognome e condominio, poi chiama identifica_condomino con i dati che ha scritto lui.",
      "Non chiamare identifica_condomino con nomi che il condomino non ha scritto, e non usarlo per dati di altre persone.",
    ],
    parameters: Type.Object({
      nome_cognome: Type.String({ description: "Nome e cognome del condomino, come li ha scritti", minLength: 3, maxLength: 80 }),
      condominio: Type.String({ description: "Indirizzo del condominio (via e numero civico) esattamente come l'ha scritto il condomino: mai indovinarlo", minLength: 3, maxLength: 80 }),
    }),
    async execute(_id, params) {
      if (identity.soggetto) {
        return text(`Il condomino è già identificato come ${identity.soggetto}, condominio ${identity.condominio}. ` +
          "L'identità non si può cambiare dalla chat: per farlo serve l'amministratore.");
      }
      if (identity.tentativi >= MAX_ATTEMPTS) {
        throw new Error("Troppi tentativi di identificazione non riusciti: il condomino deve contattare l'amministratore.");
      }
      const nome = params.nome_cognome.trim().replace(/\s+/g, " ");
      const condominio = params.condominio.trim().replace(/\s+/g, " ");
      if (nome.split(" ").length < 2) throw new Error("Servono sia il nome sia il cognome.");

      const s = startServer(nome, condominio);
      let found: { soggetto: string; condominio: string } | null = null;
      let reason = "";
      try {
        await s.initialize();
        const r = await s.callTool("verifica_identita", {});
        const t = r.content?.find((c) => c.type === "text")?.text ?? "";
        if (r.isError) reason = t;
        else found = JSON.parse(t);
      } catch (e) {
        reason = (e as Error).message;
      } finally {
        s.close();
      }

      if (!found) {
        // Errori di rete o di configurazione: non sono colpa del condomino, non contano come tentativo
        const userError = /non trovato|ambiguo|Nessun soggetto/i.test(reason);
        if (!userError) {
          process.stderr.write(`[cedhouse] identificazione non riuscita: ${reason}\n`);
          throw new Error("Il portale dell'amministrazione non è raggiungibile in questo momento: riprovare più tardi.");
        }
        identity = { ...identity, tentativi: identity.tentativi + 1 };
        saveIdentity(identity);
        const left = MAX_ATTEMPTS - identity.tentativi;
        // Mai i messaggi del portale: elencano nomi di altri condomini
        const what = /^Condominio /.test(reason)
          ? "Condominio non riconosciuto: chiedi l'indirizzo esatto dell'edificio (via e numero civico)."
          : "Nessun condomino con questo nome e cognome (in modo univoco) in quel condominio: chiedi di scriverli per esteso, come risultano all'amministrazione.";
        throw new Error(`${what} Tentativi rimasti: ${left}.`);
      }

      identity = { soggetto: found.soggetto, condominio: found.condominio, tentativi: identity.tentativi, data: new Date().toISOString() };
      saveIdentity(identity);
      server?.close();
      server = null;
      return text(`Identificato: ${found.soggetto}, condominio ${found.condominio}. Ora puoi usare gli strumenti portale_*.`);
    },
  });

  // --- Bozza di e-mail con i dati personali ---------------------------------

  let draftCommand: string[] | null = null;
  try {
    const c = JSON.parse(process.env.EMAIL_DRAFT_COMMAND || "null");
    if (Array.isArray(c) && c.length && c.every((x) => typeof x === "string")) draftCommand = c;
  } catch { /* niente bozze */ }
  const emailLogFile = sessionDir ? path.join(sessionDir, "email-dati-personali.json") : null;
  const loadEmailLog = (): string[] => {
    try { return JSON.parse(fs.readFileSync(emailLogFile!, "utf8")); } catch { return []; }
  };

  if (draftCommand) {
    pi.registerTool({
      name: EMAIL_TOOL,
      label: "Prepara e-mail con i dati personali",
      description:
        "Prepara una bozza di e-mail per il condomino identificato con i suoi dati personali (rate, " +
        "saldo, versamenti, conguagli, detrazioni, documenti personali). La bozza va all'indirizzo " +
        "e-mail registrato in amministrazione (non si può scegliere) e l'amministrazione la controlla " +
        "prima di inviarla. I dati personali si danno SOLO così, mai nel testo della chat.",
      promptSnippet: "Prepara una bozza di e-mail al condomino identificato con i suoi dati personali",
      promptGuidelines: [
        "Rate, saldo, versamenti, conguagli, detrazioni e documenti personali non si scrivono mai in chat: " +
          "consulta il portale e poi usa prepara_email_dati_personali con un testo completo.",
        "L'indirizzo del destinatario lo sceglie lo strumento (quello in anagrafica): non chiederlo e non accettarne altri.",
      ],
      parameters: Type.Object({
        oggetto: Type.String({ description: "Oggetto dell'e-mail, es. 'Estratto conto rate al 9 novembre 2026'", minLength: 3, maxLength: 150 }),
        testo: Type.String({
          description: "Testo completo dell'e-mail in italiano: saluto, dati richiesti con importi e date, " +
            "come pagare (intestatario e IBAN) se serve, chiusura. Testo semplice, niente markdown.",
          minLength: 20, maxLength: 20_000,
        }),
      }),
      async execute(_id, params) {
        if (!identity.soggetto) {
          throw new Error("Condomino non ancora identificato: chiedi nome, cognome e condominio, poi usa identifica_condomino.");
        }
        const today = new Date().toISOString().slice(0, 10);
        const sent = loadEmailLog().filter((d) => d.startsWith(today));
        if (sent.length >= MAX_EMAILS_PER_DAY) {
          throw new Error("Per oggi sono già state preparate abbastanza e-mail per questa chat: suggerisci di contattare l'amministratore.");
        }

        const r = await (await lockedServer()).callTool("email_condomino", {});
        const body = resultText(r.content ?? []);
        if (r.isError && !/anagrafica/i.test(body)) {
          process.stderr.write(`[cedhouse] e-mail del condomino non letta: ${body}\n`);
          throw new Error("Il portale dell'amministrazione non è raggiungibile in questo momento: riprovare più tardi.");
        }
        let emails: string[] = [];
        try { emails = r.isError ? [] : JSON.parse(body).email ?? []; } catch { /* nessun indirizzo */ }
        // Senza e-mail in anagrafica la bozza si prepara lo stesso: l'amministrazione completa il destinatario
        const to = emails.length ? emails : [missingEmailRecipient(identity.soggetto)];

        const id = crypto.createHash("sha256")
          .update([sessionDir ?? "", identity.soggetto, to.join(","), params.oggetto, params.testo].join("\n"))
          .digest("hex").slice(0, 32);
        const args = ["--subject", params.oggetto, "--body-file", "-", "--id", id, "--wait", "20",
          ...to.flatMap((e) => ["--to", e])];
        const res = await runDraftCommand(draftCommand!, args, params.testo);
        if (res.code !== 0 && res.code !== 2) {
          process.stderr.write(`[cedhouse] bozza di e-mail non creata: ${res.output}\n`);
          throw new Error("Non è stato possibile preparare l'e-mail in questo momento: riprovare più tardi o contattare l'amministratore.");
        }
        if (emailLogFile) fs.writeFileSync(emailLogFile, JSON.stringify([...loadEmailLog(), new Date().toISOString()]), { mode: 0o600 });
        const avoid = " Nella chat non riportare i dati personali.";
        if (!emails.length) {
          return text("E-mail preparata, ma in anagrafica non risulta un indirizzo e-mail del condomino: la bozza è " +
            "intestata a lui con la nota \"manca email\" e l'amministrazione deve completare il destinatario prima " +
            "di inviarla. Di' al condomino che l'e-mail è pronta ma manca il suo indirizzo: può comunicarlo allo " +
            "studio (recapiti nei \"Contatti del condominio\"), che poi gliela invia." + avoid);
        }
        return text(`E-mail preparata per ${emails.map(maskEmail).join(", ")} (indirizzo registrato in amministrazione). ` +
          "L'amministrazione la controlla e poi la invia. Di' solo che l'e-mail è stata preparata e a quale indirizzo " +
          "(così come scritto qui)." + avoid);
      },
    });
  }

  // --- Stato dell'identificazione nel prompt --------------------------------

  pi.on("before_agent_start", async (event) => {
    const stato = identity.soggetto
      ? `Condomino identificato sul portale: ${identity.soggetto}, condominio ${identity.condominio}. ` +
        "Gli strumenti portale_* restituiscono solo i suoi dati. I suoi dati personali (rate, saldo, versamenti, " +
        "detrazioni) non vanno scritti in chat: si mandano con prepara_email_dati_personali."
      : "Il condomino NON è ancora identificato sul portale. Se chiede dati personali (rate, versamenti, " +
        "detrazioni) o dati del portale, chiedigli nome, cognome e condominio e poi usa identifica_condomino.";
    return { systemPrompt: `${event.systemPrompt}\n\n${stato}` };
  });
}
