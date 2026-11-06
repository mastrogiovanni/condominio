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
 *   4. Trovata la risposta definitiva per un condomino identificato, il modello chiama
 *      `invia_risposta_email` con oggetto e testo. L'estensione legge l'email del condomino
 *      dall'anagrafica del portale (mai dal modello) e la restituisce nei `details` del risultato,
 *      che il modello non vede: il core prepara la bozza dell'email, risponde in chat che arriverà
 *      un'email e chiude la conversazione (vedi core.py).
 *
 * Variabili d'ambiente (dal bot):
 *   CEDHOUSE_MCP_COMMAND      eseguibile del server MCP (default: cedhouse-mcp)
 *   CONDOMINIO_SESSION_DIR    cartella della sessione Pi di questa chat (per salvare l'identità)
 *   CONDOMINIO_EMAIL_ANSWERS  "1" = risposte definitive per email (strumento invia_risposta_email)
 *   CEDHOUSE_USERNAME/PASSWORD/PHPSESSID/BASE_URL  credenziali del portale, passate solo al server MCP
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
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
export const EMAIL_TOOL = "invia_risposta_email";
export const PORTALE_TOOLS = [IDENTIFY_TOOL, EMAIL_TOOL, ...MCP_TOOLS.map((n) => `portale_${n}`)];
const EMAIL_RE = /^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$/;

/** Strumenti MCP che restituiscono SEMPRE dati personali del condomino. */
export const PERSONAL_TOOLS = new Set(["rate_da_pagare", "versamenti", "ultima_detrazione_fiscale"]);
/** Strumenti che restituiscono documenti: personali se tra i risultati c'è un documento "Personale". */
const DOCUMENT_TOOLS = new Set(["elenca_documenti", "cerca_documenti", "scarica_documento"]);

/** Ids degli allegati dei documenti personali presenti in un risultato (vuoto: nessun documento personale). */
export function personalAttachments(value: any): { personal: boolean; ids: string[] } {
  let personal = false;
  const ids: string[] = [];
  const visit = (v: any) => {
    if (Array.isArray(v)) return v.forEach(visit);
    if (!v || typeof v !== "object") return;
    if (typeof v.tipo === "string" && v.tipo.trim().toLowerCase() === "personale") {
      personal = true;
      for (const a of Array.isArray(v.allegati) ? v.allegati : []) if (typeof a?.id === "string") ids.push(a.id.toLowerCase());
    }
    Object.values(v).forEach(visit);
  };
  visit(value);
  return { personal, ids };
}

/** Il risultato di questo strumento contiene dati personali? */
export function isPersonalResult(tool: string, args: Record<string, any>, contentTexts: string[],
                                 personalIds: Set<string>): { personal: boolean; ids: string[] } {
  if (PERSONAL_TOOLS.has(tool)) return { personal: true, ids: [] };
  if (!DOCUMENT_TOOLS.has(tool)) return { personal: false, ids: [] };
  const found = { personal: false, ids: [] as string[] };
  for (const t of contentTexts) {
    try {
      const r = personalAttachments(JSON.parse(t));
      found.personal ||= r.personal;
      found.ids.push(...r.ids);
    } catch { /* testo non JSON */ }
  }
  if (tool === "scarica_documento" && typeof args.id_allegato === "string" && personalIds.has(args.id_allegato.toLowerCase())) {
    found.personal = true;
  }
  return found;
}

export const PERSONAL_NOTICE =
  "[DATI PERSONALI del condomino: la risposta che li contiene NON va scritta in chat. " +
  "Inviala con invia_risposta_email e in chat scrivi solo una breve frase di congedo.]\n\n";

/** Parametri decisi dall'estensione, mai dal modello. */
const HIDDEN_PARAMS = new Set(["condominio", "soggetto", "destinatario", "allega_file"]);
/** Campi tolti dai risultati: percorsi locali e nomi di altri condomini destinatari delle circolari. */
const STRIPPED_KEYS = new Set(["file", "destinatari", "destinatario"]);
const MAX_ATTEMPTS = 5;
const CALL_TIMEOUT_MS = 240_000; // la prima ricerca nell'archivio documenti può durare un minuto
const PASSTHROUGH_ENV = ["PATH", "HOME", "LANG", "TZ", "CEDHOUSE_USERNAME", "CEDHOUSE_PASSWORD",
  "CEDHOUSE_PHPSESSID", "CEDHOUSE_BASE_URL", "CEDHOUSE_LOG_LEVEL"];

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

  constructor(command: string, env: Record<string, string>) {
    this.proc = spawn(command, ["stdio"], { env, stdio: ["pipe", "pipe", "pipe"] });
    readline.createInterface({ input: this.proc.stdout }).on("line", (line) => this.onLine(line));
    readline.createInterface({ input: this.proc.stderr }).on("line", (line) => {
      this.stderrTail = [...this.stderrTail.slice(-19), line];
      process.stderr.write(`[cedhouse-mcp] ${line}\n`); // finisce nei log del bot (PI STDERR)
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
        reject(new Error(`il portale non ha risposto entro ${timeoutMs / 1000} s`));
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

// ---------------------------------------------------------------------------
// Estensione
// ---------------------------------------------------------------------------

/** "mario.rossi@gmail.com" -> "m•••@gmail.com": il modello non vede l'indirizzo completo. */
export function maskEmail(email: string): string {
  const [user, domain] = email.split("@");
  return `${user.slice(0, 1)}•••@${domain}`;
}

export default async function (pi: ExtensionAPI) {
  const emailAnswers = process.env.CONDOMINIO_EMAIL_ANSWERS === "1";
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
  /** Dati personali consultati in questa conversazione (si azzera con la nuova sessione). */
  let personalData = false;
  const personalIds = new Set<string>();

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
        const texts = (result.content ?? []).filter((c) => c.type === "text" && c.text).map((c) => c.text!);
        const check = isPersonalResult(tool.name, args, texts, personalIds);
        check.ids.forEach((id) => personalIds.add(id));
        if (!check.personal) return text(body || "Nessun dato.");
        personalData = true;
        return {
          content: [{ type: "text" as const, text: (emailAnswers ? PERSONAL_NOTICE : "") + (body || "Nessun dato.") }],
          details: { personal: true }, // per il core (pi_harness.py): il modello non vede i details
        };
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
      condominio: Type.String({ description: "Condominio (indirizzo), es. 'Via Gramsci 7'", minLength: 3, maxLength: 80 }),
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

  // --- Risposta definitiva per email ------------------------------------------

  if (emailAnswers) {
    pi.registerTool({
      name: EMAIL_TOOL,
      label: "Invia la risposta per email",
      description:
        "Invia per email al condomino identificato una risposta che contiene i SUOI DATI PERSONALI (rate da pagare " +
        "o pagate, versamenti, saldo, detrazioni, documenti personali), all'indirizzo registrato presso " +
        "l'amministrazione, e chiude la conversazione. Non usarlo per informazioni generali del condominio " +
        "(regolamento, avvisi, verbali, contatti, scadenze uguali per tutti): quelle vanno in chat.",
      promptSnippet: "Invia per email al condomino identificato la risposta con i suoi dati personali e chiude la conversazione",
      promptGuidelines: [
        "Dati personali del condomino (rate da pagare o pagate, versamenti, saldo, detrazioni, documenti personali): mai in chat, sempre con invia_risposta_email. Informazioni generali del condominio: in chat, mai per email. Segui la guida dati-personali.",
        "Il testo dell'email va su più righe: saluto, paragrafi brevi separati da una riga vuota, elenchi (importi, scadenze) con una voce per riga che inizia con '- ', fonte, saluti finali. Niente tabelle né titoli markdown.",
        "Dopo invia_risposta_email scrivi solo una breve frase di congedo: il sistema avvisa il condomino che riceverà l'email.",
        "Le domande di chiarimento e i rifiuti restano in chat: invia_risposta_email serve solo per la risposta definitiva.",
      ],
      parameters: Type.Object({
        oggetto: Type.String({ description: "Oggetto dell'email, es. 'Rate condominiali da pagare'", minLength: 3, maxLength: 120 }),
        testo: Type.String({
          description: "Testo completo dell'email, su più righe: saluto, paragrafi separati da una riga vuota, " +
            "elenchi con una voce per riga che inizia con '- ', saluti finali",
          minLength: 10, maxLength: 20000,
        }),
      }),
      async execute(_id, params) {
        if (!identity.soggetto) {
          throw new Error("Condomino non identificato: chiedi nome, cognome e condominio. I dati personali non si danno senza identificazione.");
        }
        if (!personalData) {
          throw new Error("In questa conversazione non hai consultato dati personali del condomino: le informazioni " +
            "generali del condominio si danno in chat, senza email. Se la domanda riguarda la sua situazione " +
            "personale, consulta prima lo strumento portale_* adatto.");
        }
        let email: string | null = null;
        try {
          const r = await (await lockedServer()).callTool("email_condomino", {});
          const t = r.content?.find((c) => c.type === "text")?.text ?? "";
          if (r.isError) throw new Error(t || "errore del portale");
          email = JSON.parse(t).email ?? null;
        } catch (e) {
          process.stderr.write(`[cedhouse] email del condomino non disponibile: ${(e as Error).message}\n`);
          throw new Error("Non riesco a leggere l'indirizzo email del condomino dal portale. Non dare i dati personali " +
            "in chat: spiega che il servizio non è disponibile e di riprovare più tardi o contattare l'amministratore.");
        }
        if (!email || !EMAIL_RE.test(email)) {
          throw new Error("Nessun indirizzo email registrato per questo condomino. Non dare i dati personali in chat: " +
            "spiega che per riceverli deve comunicare un indirizzo email all'amministratore, e indica il contatto.");
        }
        const oggetto = params.oggetto.replace(/[\r\n]+/g, " ").trim();
        return {
          content: [{ type: "text" as const, text:
            `Email con la risposta programmata per ${maskEmail(email)}. La conversazione verrà chiusa: ` +
            "scrivi solo una breve frase di congedo, senza ripetere la risposta." }],
          // Solo per il core (pi_harness.py): il modello non vede i details
          details: { email: { to: email, subject: oggetto, body: params.testo, soggetto: identity.soggetto,
            condominio: identity.condominio } },
        };
      },
    });
  }

  // --- Stato dell'identificazione nel prompt --------------------------------

  pi.on("before_agent_start", async (event) => {
    const stato = identity.soggetto
      ? `Condomino identificato sul portale: ${identity.soggetto}, condominio ${identity.condominio}. ` +
        "Gli strumenti portale_* restituiscono solo i suoi dati." +
        (emailAnswers ? " I suoi dati personali (rate, versamenti, saldo, detrazioni, documenti personali) vanno " +
          "solo per email con invia_risposta_email; le informazioni generali del condominio in chat. Segui la guida dati-personali." : "")
      : "Il condomino NON è ancora identificato sul portale. Se chiede dati personali (rate, versamenti, " +
        "detrazioni) o dati del portale, chiedigli nome, cognome e condominio e poi usa identifica_condomino.";
    return { systemPrompt: `${event.systemPrompt}\n\n${stato}` };
  });
}
