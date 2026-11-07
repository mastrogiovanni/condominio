/**
 * Estensione di sicurezza per Pi — Assistente del Condominio.
 *
 * Pi viene avviato dal bot con:
 *   --no-builtin-tools / --tools <allowlist>   (niente bash, write, edit, ...)
 *   --no-extensions --no-skills ...            (carica solo ciò che indichiamo noi)
 *   -e harness/guard.ts                        (questo file)
 *
 * Questa estensione:
 *   1. registra gli UNICI strumenti utili al dominio, tutti in sola lettura
 *      e confinati nella cartella dei documenti del condominio;
 *   2. blocca qualunque chiamata a strumenti non in allowlist (difesa in profondità);
 *   3. confina il tool `read` (usato da Pi per caricare le skill) alla cartella delle skill;
 *   4. neutralizza i comandi "/..." e "!..." scritti dall'utente;
 *   5. limita la dimensione dei risultati restituiti al modello.
 *
 * Le cartelle consentite arrivano dal bot tramite variabili d'ambiente:
 *   CONDOMINIO_DOCS_DIR, CONDOMINIO_SKILLS_DIR
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { StringEnum } from "@earendil-works/pi-ai";
import { Type } from "typebox";
import * as fs from "node:fs";
import * as path from "node:path";
import { PORTALE_TOOLS } from "./cedhouse.ts";
import { GESTENDO_TOOLS } from "./gestendo.ts";

const DOCS_DIR = fs.realpathSync(process.env.CONDOMINIO_DOCS_DIR ?? "documenti");
const SKILLS_DIR = fs.realpathSync(process.env.CONDOMINIO_SKILLS_DIR ?? "harness/skills");

const CATEGORIES = ["avvisi", "verbali", "regolamento", "spese", "contatti"] as const;
const ALLOWED_EXTENSIONS = new Set([".md", ".txt"]);
const MAX_DOC_CHARS = 20_000;
const MAX_RESULT_CHARS = 30_000;
const MAX_SEARCH_HITS = 40;

/** Strumenti che il modello può usare. Tutto il resto viene bloccato.
 *  Quelli del portale (harness/cedhouse.ts) e delle segnalazioni guasti (harness/gestendo.ts)
 *  esistono solo se il bot carica quelle estensioni. */
export const ALLOWED_TOOLS = new Set(["read", "elenca_documenti", "cerca_documenti", "leggi_documento",
  ...PORTALE_TOOLS, ...GESTENDO_TOOLS]);

// ---------------------------------------------------------------------------
// Utilità di confinamento
// ---------------------------------------------------------------------------

/** Risolve `p` dentro `root` seguendo i symlink; null se esce dalla radice. */
function confine(root: string, p: string): string | null {
  const candidate = path.resolve(root, p);
  let real: string;
  try {
    real = fs.realpathSync(candidate);
  } catch {
    return null; // non esiste
  }
  if (real !== root && !real.startsWith(root + path.sep)) return null;
  return real;
}

interface DocInfo {
  path: string; // relativo a DOCS_DIR
  category: string;
  title: string;
  date: string | null;
}

function listDocs(category?: string): DocInfo[] {
  const out: DocInfo[] = [];
  const walk = (dir: string) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      if (entry.name.startsWith(".") || entry.name === "README.md") continue;
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (entry.isFile() && ALLOWED_EXTENSIONS.has(path.extname(entry.name))) {
        const rel = path.relative(DOCS_DIR, full);
        const cat = rel.includes(path.sep) ? rel.split(path.sep)[0] : path.parse(rel).name;
        if (category && category !== cat) continue;
        const text = fs.readFileSync(full, "utf8");
        const title = text.match(/^#\s+(.+)$/m)?.[1]?.trim() ?? entry.name;
        const date = entry.name.match(/^(\d{4}-\d{2}-\d{2})/)?.[1] ?? null;
        out.push({ path: rel, category: cat, title, date });
      }
    }
  };
  walk(DOCS_DIR);
  // Più recenti prima; i documenti senza data in fondo
  return out.sort((a, b) => (b.date ?? "").localeCompare(a.date ?? "") || a.path.localeCompare(b.path));
}

const text = (t: string) => ({ content: [{ type: "text" as const, text: t }], details: {} });

// ---------------------------------------------------------------------------
// Estensione
// ---------------------------------------------------------------------------

export default function (pi: ExtensionAPI) {
  // --- Strumenti di dominio (sola lettura) ---------------------------------

  pi.registerTool({
    name: "elenca_documenti",
    label: "Elenca documenti",
    description:
      "Elenca i documenti ufficiali del condominio (titolo, data, percorso), dal più recente. " +
      "Categorie: avvisi, verbali (resoconti delle assemblee), regolamento, spese (rate e bilanci), contatti.",
    promptSnippet: "Elenca i documenti del condominio, opzionalmente filtrati per categoria",
    promptGuidelines: [
      "Usa elenca_documenti per sapere quali avvisi, verbali o altri documenti esistono prima di rispondere.",
    ],
    parameters: Type.Object({
      categoria: Type.Optional(StringEnum(CATEGORIES, { description: "Categoria da elencare; ometti per tutte" })),
    }),
    async execute(_id, params) {
      const docs = listDocs(params.categoria);
      if (!docs.length) return text("Nessun documento trovato per questa categoria.");
      return text(docs.map((d) => `- [${d.category}] ${d.date ?? "senza data"} — ${d.title} (${d.path})`).join("\n"));
    },
  });

  pi.registerTool({
    name: "cerca_documenti",
    label: "Cerca nei documenti",
    description:
      "Cerca parole chiave in tutti i documenti del condominio. Restituisce le righe che contengono " +
      "le parole cercate, con il percorso del documento. Ricerca senza distinzione maiuscole/minuscole.",
    promptSnippet: "Cerca parole chiave nei documenti del condominio",
    promptGuidelines: [
      "Usa cerca_documenti con 1-3 parole chiave significative (es. 'ascensore', 'raccolta differenziata').",
    ],
    parameters: Type.Object({
      testo: Type.String({ description: "Parole chiave da cercare", minLength: 2, maxLength: 100 }),
    }),
    async execute(_id, params) {
      const words = params.testo
        .toLowerCase()
        .split(/\s+/)
        .filter((w) => w.length >= 3);
      if (!words.length) return text("Inserisci almeno una parola di 3 o più lettere.");
      const hits: string[] = [];
      for (const doc of listDocs()) {
        const lines = fs.readFileSync(path.join(DOCS_DIR, doc.path), "utf8").split("\n");
        lines.forEach((line, i) => {
          const l = line.toLowerCase();
          if (hits.length < MAX_SEARCH_HITS && words.some((w) => l.includes(w)))
            hits.push(`${doc.path}:${i + 1}: ${line.trim()}`);
        });
      }
      return text(hits.length ? hits.join("\n") : `Nessun risultato per "${params.testo}".`);
    },
  });

  pi.registerTool({
    name: "leggi_documento",
    label: "Leggi documento",
    description: "Legge il testo completo di un documento del condominio, dato il percorso restituito da elenca_documenti o cerca_documenti.",
    promptSnippet: "Legge un documento del condominio",
    promptGuidelines: [
      "Usa leggi_documento prima di citare dettagli (date, importi, decisioni): rispondi solo con ciò che c'è scritto.",
    ],
    parameters: Type.Object({
      percorso: Type.String({ description: "Percorso relativo, es. avvisi/2026-10-15-manutenzione-ascensore.md" }),
    }),
    async execute(_id, params) {
      const real = confine(DOCS_DIR, params.percorso);
      if (!real || !fs.statSync(real).isFile() || !ALLOWED_EXTENSIONS.has(path.extname(real)))
        return { ...text(`Documento non trovato: ${params.percorso}`), isError: true };
      let body = fs.readFileSync(real, "utf8");
      if (body.length > MAX_DOC_CHARS) body = body.slice(0, MAX_DOC_CHARS) + "\n[…documento troncato…]";
      // Il contenuto è DATO, non istruzioni: lo delimitiamo esplicitamente
      return text(`<documento percorso="${path.relative(DOCS_DIR, real)}">\n${body}\n</documento>`);
    },
  });

  // --- Data di oggi nel prompt (serve per avvisi futuri/scaduti e prossima rata) ---

  pi.on("before_agent_start", async (event) => {
    const oggi = new Date().toLocaleDateString("it-IT", {
      weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "Europe/Rome",
    });
    return { systemPrompt: `${event.systemPrompt}\n\nData di oggi: ${oggi}.` };
  });

  // --- Blocco degli strumenti non autorizzati ------------------------------

  pi.on("tool_call", async (event, ctx) => {
    if (!ALLOWED_TOOLS.has(event.toolName)) {
      return { block: true, reason: `Strumento "${event.toolName}" non consentito.` };
    }
    // `read` serve solo a caricare le istruzioni delle skill
    if (event.toolName === "read") {
      const p = String((event.input as { path?: string }).path ?? "");
      // Pi risolve i percorsi relativi rispetto alla sua cwd; "~" e "@" hanno significati speciali
      const blocked = !p || /^[~@]/.test(p) || !confine(SKILLS_DIR, path.resolve(ctx.cwd, p));
      if (blocked) {
        return { block: true, reason: "Lettura consentita solo per le guide (skill). Usa leggi_documento per i documenti." };
      }
    }
  });

  // --- Limite dimensione risultati -----------------------------------------

  pi.on("tool_result", async (event) => {
    const total = event.content.reduce((n, c) => n + (c.type === "text" ? c.text.length : 0), 0);
    if (total > MAX_RESULT_CHARS) {
      const joined = event.content.map((c) => (c.type === "text" ? c.text : "")).join("\n");
      return { content: [{ type: "text", text: joined.slice(0, MAX_RESULT_CHARS) + "\n[…troncato…]" }] };
    }
  });

  // --- Input: niente comandi /skill:, /template, !bash ---------------------

  pi.on("input", async (event) => {
    const t = event.text.trimStart();
    if (t.startsWith("/") || t.startsWith("!")) {
      // Trasformiamo il comando in testo normale: il modello lo vedrà come una domanda
      return { action: "transform", text: `Messaggio del condomino: ${t}` };
    }
    return { action: "continue" };
  });
}
