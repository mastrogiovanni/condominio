/**
 * Estensione Pi: segnalazione guasti alla ditta di manutenzione tramite Gestendo (app.gestendo.it),
 * attraverso il server MCP `gestendo-mcp` in mcp/ (stesso client MCP minimale di cedhouse.ts).
 *
 * Al modello arrivano SOLO due strumenti, pensati per i condomini:
 *   - segnala_guasto      crea un intervento, solo per le TIPOLOGIE ammesse (piccola muratura,
 *                         idraulica, elettricità, cancelli, citofoni, infiltrazioni, piccola
 *                         manutenzione): per il resto il condomino va indirizzato all'amministratore.
 *                         Nome, abitazione e telefono del condomino finiscono nel testo e nel referente.
 *                         Prima mostra un riepilogo (conferma=false), poi lo crea
 *                         solo se viene richiamato con conferma=true e GLI STESSI dati già mostrati.
 *                         Al massimo GESTENDO_MAX_SEGNALAZIONI_GIORNO segnalazioni al giorno per chat.
 *   - stato_segnalazioni  stato delle segnalazioni fatte da QUESTA chat (salvate nella sua sessione).
 *
 * Gli altri strumenti del server (ricerca, dettaglio, novità, tecnici) non vengono esposti: le
 * descrizioni degli interventi contengono nomi e telefoni di altre persone. Tecnico, amministratore,
 * date dell'appuntamento e `forza` non sono parametri del modello.
 *
 * Variabili d'ambiente (dal bot):
 *   GESTENDO_MCP_COMMAND                 eseguibile del server MCP (default: gestendo-mcp)
 *   GESTENDO_USERNAME/PASSWORD/BASE_URL  credenziali, passate solo al server MCP
 *   GESTENDO_AMMINISTRATORE              campo AMMINISTRATORE dei nuovi interventi
 *   GESTENDO_MAX_SEGNALAZIONI_GIORNO     limite per chat (default 3)
 *   CONDOMINIO_SESSION_DIR               cartella della sessione della chat (elenco segnalazioni)
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { StringEnum } from "@earendil-works/pi-ai";
import { Type } from "typebox";
import * as fs from "node:fs";
import * as path from "node:path";
import { McpClient } from "./cedhouse.ts";

export const GESTENDO_TOOLS = ["segnala_guasto", "stato_segnalazioni"];
/** Uniche tipologie di guasto inviate alla ditta, con la CATEGORIA usata in Gestendo.
 *  Ogni altro problema va all'amministratore (cellulare o e-mail, dai "Contatti del condominio" del prompt). */
export const TIPOLOGIE = {
  "piccola muratura": "EDILE",
  "idraulica": "IDRAULICO",
  "elettricità": "ELETTRICO",
  "cancelli": "FABBRILE",
  "citofoni": "ELETTRICO",
  "infiltrazioni": "EDILE",
  "piccola manutenzione": "FABBRILE",
} as const;
export type Tipologia = keyof typeof TIPOLOGIE;
const TIPOLOGIE_NOMI = Object.keys(TIPOLOGIE) as Tipologia[];
export const URGENZE = ["ORDINARIO", "MEDIA", "URGENTE"] as const;

const PASSTHROUGH_ENV = ["PATH", "HOME", "LANG", "TZ", "GESTENDO_USERNAME", "GESTENDO_PASSWORD",
  "GESTENDO_BASE_URL", "GESTENDO_AMMINISTRATORE", "GESTENDO_LOG_LEVEL"];
const LABEL = "gestendo-mcp";

export interface Segnalazione {
  id: number;
  numero?: string;
  condominio?: string;
  descrizione?: string; // solo per quelle create da questa chat
  data: string; // ISO, momento della segnalazione
  tipo: "creata" | "esistente"; // "esistente" = c'era già un intervento aperto per lo stesso guasto
}

export interface Dati {
  condominio: string;
  tipologia: Tipologia;
  dove: string;
  descrizione: string;
  urgenza: string;
  nome: string;
  abitazione: string;
  telefono: string;
}

// ---------------------------------------------------------------------------
// Funzioni pure (testate in tests/guard.test.mjs)
// ---------------------------------------------------------------------------

const norm = (s: string) => s.trim().replace(/\s+/g, " ");

/** Normalizza e valida i dati del condomino; lancia un errore comprensibile per il modello. */
export function validaDati(p: Record<string, any>): Dati {
  const d: Dati = {
    condominio: norm(String(p.condominio ?? "")),
    tipologia: norm(String(p.tipologia ?? "")).toLowerCase().replace("elettricita", "elettricità") as Tipologia,
    dove: norm(String(p.dove ?? "")),
    descrizione: norm(String(p.descrizione ?? "")),
    urgenza: String(p.urgenza ?? "").toUpperCase(),
    nome: norm(String(p.nome ?? "")),
    abitazione: norm(String(p.abitazione ?? "")),
    telefono: norm(String(p.telefono ?? "")),
  };
  if (!TIPOLOGIE_NOMI.includes(d.tipologia)) {
    throw new Error(`Questo problema non rientra nelle segnalazioni alla ditta (${TIPOLOGIE_NOMI.join(", ")}): ` +
      "indica al condomino di contattare l'amministratore al cellulare o per e-mail, con i recapiti dei \"Contatti del condominio\".");
  }
  if (d.condominio.length < 3) throw new Error("Manca il condominio (via e numero civico).");
  if (d.descrizione.length < 20) throw new Error("Descrizione troppo breve: scrivi cosa non funziona, dove, da quando e con quali effetti.");
  if (!d.dove) throw new Error("Manca il punto preciso del guasto (scala, piano o zona comune).");
  if (d.abitazione.length < 2) throw new Error("Manca l'abitazione del condomino (scala e interno).");
  if (!(URGENZE as readonly string[]).includes(d.urgenza)) throw new Error(`Urgenza non valida: ${URGENZE.join(", ")}.`);
  if (d.nome.split(" ").length < 2) throw new Error("Servono nome e cognome di chi segnala.");
  if ((d.telefono.match(/\d/g) ?? []).length < 6 || /[^\d+\s./()-]/.test(d.telefono))
    throw new Error("Numero di telefono non valido: serve un recapito per la ditta.");
  return d;
}

/** Argomenti per lo strumento MCP crea_intervento. */
export function argsCrea(d: Dati): Record<string, any> {
  return {
    condominio: d.condominio,
    // Testo dell'intervento: tipo e punto del guasto, descrizione, e chi l'ha segnalato
    descrizione: `${d.tipologia.toUpperCase()} - ${d.dove.toUpperCase()} - ${d.descrizione}\n` +
      `Segnalato via chat da ${d.nome} (${d.abitazione}), tel. ${d.telefono}.`,
    categoria: TIPOLOGIE[d.tipologia],
    criticita: d.urgenza,
    referente: `${d.nome} (${d.abitazione}), tel. ${d.telefono}`,
  };
}

/** Chiave che lega la conferma ai dati mostrati nel riepilogo. */
export const chiave = (d: Dati) => JSON.stringify(argsCrea(d));

/** Quante segnalazioni ha creato la chat nello stesso giorno (ora italiana) di `oggi`. */
export function createOggi(lista: Segnalazione[], oggi = new Date()): number {
  const giorno = (x: Date) => x.toLocaleDateString("it-IT", { timeZone: "Europe/Rome" });
  return lista.filter((s) => s.tipo === "creata" && giorno(new Date(s.data)) === giorno(oggi)).length;
}

/** Errori del server MCP -> messaggi per il modello, senza nomi di strumenti o id interni. */
export function erroreLeggibile(msg: string): string {
  if (/Nessun condominio corrisponde/i.test(msg))
    return "Condominio non trovato tra quelli seguiti dalla ditta di manutenzione: chiedi via e numero civico esatti.";
  if (/ambiguo/i.test(msg)) {
    const nomi = msg.split("Possibili:")[1]?.replace(/\s*\(id \d+\)/g, "").trim();
    return `Il condominio indicato corrisponde a più edifici${nomi ? `: ${nomi}` : ""}. Chiedi quale.`;
  }
  return "Il servizio di segnalazione guasti non è raggiungibile in questo momento: riprovare più tardi " +
    "o usare i contatti per i guasti.";
}

const text = (t: string) => ({ content: [{ type: "text" as const, text: t }], details: {} });

function parseResult(r: { content?: { type: string; text?: string }[]; isError?: boolean }): any {
  const t = r.content?.find((c) => c.type === "text")?.text ?? "";
  if (r.isError) throw new Error(t || "errore del servizio");
  try { return JSON.parse(t); } catch { return { testo: t }; }
}

function appuntamento(x: { inizio?: string; fine?: string }): string {
  const f = (s: string) => s.replace("T", " alle ");
  if (!x.inizio) return "";
  return x.fine && x.fine !== x.inizio ? `dal ${f(x.inizio)} al ${f(x.fine)}` : f(x.inizio);
}

// ---------------------------------------------------------------------------
// Estensione
// ---------------------------------------------------------------------------

export default function (pi: ExtensionAPI) {
  const command = process.env.GESTENDO_MCP_COMMAND || "gestendo-mcp";
  const maxGiorno = Math.max(1, Number(process.env.GESTENDO_MAX_SEGNALAZIONI_GIORNO) || 3);
  const sessionDir = process.env.CONDOMINIO_SESSION_DIR;
  const file = sessionDir ? path.join(sessionDir, "segnalazioni-gestendo.json") : null;

  let memoria: Segnalazione[] = [];
  const carica = (): Segnalazione[] => {
    if (!file) return memoria;
    try { return JSON.parse(fs.readFileSync(file, "utf8")); } catch { return []; }
  };
  const salva = (lista: Segnalazione[]) => {
    memoria = lista;
    if (file) fs.writeFileSync(file, JSON.stringify(lista, null, 1), { mode: 0o600 });
  };

  let server: McpClient | null = null;
  let starting: Promise<McpClient> | null = null;
  const getServer = (): Promise<McpClient> => {
    if (server?.alive) return Promise.resolve(server);
    starting ??= (async () => {
      const env: Record<string, string> = {};
      for (const k of PASSTHROUGH_ENV) if (process.env[k]) env[k] = process.env[k]!;
      env.GESTENDO_SOLA_LETTURA = "false"; // serve crea_intervento
      const s = new McpClient(command, env, LABEL);
      try {
        await s.initialize();
        server = s;
        return s;
      } catch (e) { s.close(); throw e; } finally { starting = null; }
    })();
    return starting;
  };
  const call = async (tool: string, args: object) => {
    try {
      return parseResult(await (await getServer()).callTool(tool, args));
    } catch (e) {
      const msg = (e as Error).message;
      process.stderr.write(`[gestendo] ${tool}: ${msg}\n`);
      throw new Error(erroreLeggibile(msg));
    }
  };
  pi.on("session_shutdown", async () => server?.close());
  process.once("exit", () => server?.close());

  /** Riepiloghi mostrati in questa conversazione: la conferma vale solo per dati già mostrati. */
  const anteprime = new Set<string>();

  pi.registerTool({
    name: "segnala_guasto",
    label: "Segnala guasto",
    description:
      "Segnala alla ditta di manutenzione un guasto nelle parti comuni, SOLO di queste tipologie: " +
      `${TIPOLOGIE_NOMI.join(", ")}. Per ogni altro problema non usarlo: il condomino deve contattare ` +
      "l'amministratore (cellulare o e-mail, dai \"Contatti del condominio\"). " +
      "Prima chiamata con conferma=false: restituisce il riepilogo da far confermare al condomino. " +
      "Solo dopo il suo sì esplicito, richiamare con conferma=true e GLI STESSI dati.",
    promptSnippet: "Segnala un guasto alla ditta di manutenzione (con riepilogo e conferma del condomino)",
    promptGuidelines: [
      "Per segnalare un guasto carica la guida segnalazione-guasti e seguila: raccogli tutti i dati, mostra il riepilogo, crea la segnalazione solo dopo la conferma esplicita del condomino.",
      `segnala_guasto serve solo per: ${TIPOLOGIE_NOMI.join(", ")}. Per altri problemi indica di contattare l'amministratore al cellulare o per e-mail.`,
      "Non chiamare mai segnala_guasto con conferma=true se il condomino non ha appena confermato il riepilogo.",
    ],
    parameters: Type.Object({
      condominio: Type.String({ description: "Condominio: via e numero civico, es. 'Via Luigi Pirandello 9'", minLength: 3, maxLength: 100 }),
      tipologia: StringEnum(TIPOLOGIE_NOMI, { description: "piccola muratura (intonaci, gradini, piastrelle), idraulica (perdite, scarichi, acqua), elettricità (luci, prese, quadri delle parti comuni), cancelli (cancelli e portoni, anche automatici), citofoni (citofoni e videocitofoni), infiltrazioni (macchie d'acqua, umidità da tetto o terrazzi), piccola manutenzione (serrature, maniglie, chiudiporta, piccole riparazioni)" }),
      dove: Type.String({ description: "Punto preciso del guasto: scala, piano o zona comune (es. 'Scala B, piano 2', 'garage')", minLength: 2, maxLength: 120 }),
      descrizione: Type.String({ description: "Descrizione del danno scritta da te, chiara e completa per il tecnico: cosa non funziona, come si manifesta, da quando, effetti o rischi. In italiano corretto, senza dati personali di altri.", minLength: 20, maxLength: 800 }),
      urgenza: StringEnum(URGENZE, { description: "URGENTE solo per pericolo o danni in corso (allagamento, persone bloccate, portone che non chiude); altrimenti MEDIA o ORDINARIO" }),
      nome: Type.String({ description: "Nome e cognome del condomino che segnala, come li ha scritti lui", minLength: 3, maxLength: 80 }),
      abitazione: Type.String({ description: "Abitazione del condomino: scala e interno (es. 'Scala B, int. 5')", minLength: 2, maxLength: 60 }),
      telefono: Type.String({ description: "Telefono di chi segnala, per la ditta", minLength: 6, maxLength: 30 }),
      conferma: Type.Optional(Type.Boolean({ description: "false/omesso: solo riepilogo. true: crea la segnalazione (dopo il sì del condomino)" })),
    }),
    async execute(_id, params) {
      const d = validaDati(params);
      const lista = carica();
      if (createOggi(lista) >= maxGiorno) {
        throw new Error(`Raggiunto il limite di ${maxGiorno} segnalazioni al giorno da questa chat: per altri guasti usare i contatti dell'amministrazione.`);
      }
      const k = chiave(d);

      if (!params.conferma) {
        const r = await call("crea_intervento", { ...argsCrea(d), anteprima: true });
        anteprime.add(k);
        const a = r.anteprima ?? {};
        return text(
          "RIEPILOGO DA FAR CONFERMARE (non ancora inviato):\n" +
          `Condominio: ${a.condominio ?? d.condominio}\nTipo di guasto: ${d.tipologia}\nDove: ${d.dove}\n` +
          `Descrizione: ${d.descrizione}\nUrgenza: ${d.urgenza}\n` +
          `Segnalato da: ${d.nome} (${d.abitazione}), tel. ${d.telefono}\n` +
          "Chiedi al condomino se è tutto corretto. Solo se conferma, richiama segnala_guasto con conferma=true e gli stessi dati.",
        );
      }
      if (!anteprime.has(k)) {
        throw new Error("Prima mostra il riepilogo (conferma=false) e fai confermare al condomino questi dati esatti.");
      }

      const r = await call("crea_intervento", argsCrea(d));
      anteprime.delete(k);
      const ora = new Date().toISOString();
      if (r.possibile_duplicato?.length) {
        const esistenti = r.possibile_duplicato as { id: number; numero: string; situazione: string }[];
        const nuove = esistenti.filter((x) => !lista.some((s) => s.id === x.id))
          .map((x): Segnalazione => ({ id: x.id, numero: x.numero, data: ora, tipo: "esistente" }));
        salva([...lista, ...nuove]);
        // Senza descrizione: è un intervento aperto da altri e può contenere nomi e telefoni
        return text("Esiste già un intervento aperto per un guasto simile in questo condominio, quindi non ne è stato creato un altro:\n" +
          esistenti.map((x) => `• n. ${x.numero}: ${x.situazione}`).join("\n") +
          "\nIl condomino potrà chiederne lo stato in questa chat.");
      }
      if (!r.creato || !r.id) throw new Error(erroreLeggibile(JSON.stringify(r)));
      salva([...lista, { id: r.id, numero: r.numero, condominio: r.condominio, descrizione: `${d.tipologia}, ${d.dove}: ${d.descrizione}`, data: ora, tipo: "creata" }]);
      return text(`Segnalazione inviata alla ditta di manutenzione: intervento n. ${r.numero ?? r.id}` +
        `${r.situazione ? `, situazione ${r.situazione}` : ""}. Il condomino può chiederne lo stato in questa chat.`);
    },
  });

  pi.registerTool({
    name: "stato_segnalazioni",
    label: "Stato segnalazioni",
    description: "Stato attuale (situazione e appuntamento) dei guasti segnalati da questa chat.",
    promptSnippet: "Stato dei guasti segnalati dal condomino in questa chat",
    promptGuidelines: [
      "Usa stato_segnalazioni quando il condomino chiede a che punto è un guasto che ha segnalato qui.",
    ],
    parameters: Type.Object({}),
    async execute() {
      const lista = carica();
      if (!lista.length) return text("Nessun guasto segnalato da questa chat.");
      const r = await call("stato_interventi", { interventi: lista.map((s) => String(s.id)) });
      const stati = new Map<number, any>((r.interventi ?? []).map((x: any) => [x.id, x]));
      return text(lista.map((s) => {
        const x = stati.get(s.id);
        const quando = x ? appuntamento(x) : "";
        return [
          `• n. ${x?.numero ?? s.numero ?? s.id}`,
          s.descrizione ? ` (${s.descrizione})` : " (segnalato da altri)",
          `, segnalato il ${new Date(s.data).toLocaleDateString("it-IT", { timeZone: "Europe/Rome" })}`,
          x ? `: ${x.situazione}${x.chiuso ? " (chiuso)" : ""}` : ": stato non disponibile",
          quando ? `, appuntamento ${quando}` : "",
        ].join("");
      }).join("\n") +
        "\nLegenda: R.T. = rapporto tecnico, PRV. = preventivo, INT. PROGRAM. = intervento programmato.");
    },
  });
}
