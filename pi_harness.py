"""Pi in modalità RPC: un processo per conversazione, con contesto e sessione isolati.

Usato solo dal core (core.py). Vedi docs/SICUREZZA.md per le restrizioni applicate a Pi.
"""
import asyncio
import contextlib
import json
import logging
import os
import shlex
import sys
import time
import uuid
from dataclasses import dataclass, field

from config import env_flag

log = logging.getLogger("condominio.pi")

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
HARNESS_DIR = os.path.join(PROJECT_DIR, "harness")
DOCS_DIR = os.path.abspath(os.getenv("CONDOMINIO_DOCS_DIR", os.path.join(PROJECT_DIR, "documenti")))



# --- Configurazione di Pi (tutta da .env) ------------------------------------
PI_PROVIDER = os.getenv("PI_PROVIDER")
PI_MODEL = os.getenv("PI_MODEL")
# Directory di configurazione/sessioni di Pi locale al progetto, per non usare ~/.pi/agent
PI_AGENT_DIR = os.path.abspath(os.getenv("PI_CODING_AGENT_DIR", os.path.join(PROJECT_DIR, ".pi-agent")))
os.makedirs(PI_AGENT_DIR, exist_ok=True)
# Variabili d'ambiente (es. chiavi API del provider) passate a Pi. Tutto il resto, compreso
# il token Telegram, NON arriva al processo Pi.
PI_ENV_PASSTHROUGH = [v for v in os.getenv("PI_ENV_PASSTHROUGH", "OPENROUTER_API_KEY").split(",") if v]
PI_TIMEOUT = float(os.getenv("PI_TIMEOUT", "300"))      # secondi massimi per una risposta
PI_IDLE_TIMEOUT = float(os.getenv("PI_IDLE_TIMEOUT", "900"))  # chiude i processi inattivi
PI_MAX_PROCESSES = int(os.getenv("PI_MAX_PROCESSES", "10"))

# --- OpenRouter: solo provider a conservazione zero (SECURITY.md, "Zero Data Retention") ---------
# Pi manda compat.openRouterRouting così com'è nel campo "provider" di ogni richiesta a OpenRouter;
# a livello di provider vale per tutti i modelli openrouter/*. OpenRouter rifiuta la richiesta
# invece di usare un fornitore che conserva i dati o li usa per l'addestramento.
OPENROUTER_ROUTING = {"zdr": True, "data_collection": "deny"}


def ensure_openrouter_zdr(agent_dir: str = PI_AGENT_DIR) -> None:
    """Scrive OPENROUTER_ROUTING in <agent_dir>/models.json, lasciando il resto del file com'è."""
    path = os.path.join(agent_dir, "models.json")
    config = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            text = f.read()
        try:
            config = json.loads(text) if text.strip() else {}
        except json.JSONDecodeError as e:
            raise RuntimeError(f"{path} non è JSON valido ({e}): impossibile imporre ZDR su OpenRouter") from e
    routing = (config.setdefault("providers", {}).setdefault("openrouter", {})
               .setdefault("compat", {}).setdefault("openRouterRouting", {}))
    if all(routing.get(k) == v for k, v in OPENROUTER_ROUTING.items()):
        return
    routing.update(OPENROUTER_ROUTING)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    log.info("OpenRouter: instradamento ZDR impostato in %s", path)


ensure_openrouter_zdr()

# --- Portale CedHouse (server MCP in mcp/, collegato a Pi da harness/cedhouse.ts) ---------
CEDHOUSE_ENABLED = env_flag("CEDHOUSE_ENABLED") and bool(
    os.getenv("CEDHOUSE_PHPSESSID") or (os.getenv("CEDHOUSE_USERNAME") and os.getenv("CEDHOUSE_PASSWORD"))
)
CEDHOUSE_MCP_COMMAND = os.getenv("CEDHOUSE_MCP_COMMAND") or os.path.join(PROJECT_DIR, "mcp", ".venv", "bin", "cedhouse-mcp")
# Arrivano al processo Pi solo perché l'estensione le passi al server MCP: il modello non ha
# strumenti per leggere l'ambiente.
CEDHOUSE_ENV = ("CEDHOUSE_USERNAME", "CEDHOUSE_PASSWORD", "CEDHOUSE_PHPSESSID", "CEDHOUSE_BASE_URL", "CEDHOUSE_LOG_LEVEL",
                # Archivio dei documenti scaricati (mcp/src/cedhouse_mcp/documents.py)
                "REDIS_URL", "CONDOMINIO_DOCUMENTS_DIR")
# I documenti scaricati si convertono in Markdown con lo stesso modello dell'harness (su OpenRouter)
CONVERSION_MODEL = os.getenv("CONDOMINIO_CONVERSION_MODEL") or (
    PI_MODEL.removeprefix("openrouter/") if PI_MODEL and (PI_PROVIDER or "openrouter") == "openrouter" else ""
)
# Strumenti registrati da harness/cedhouse.ts (stessi nomi di PORTALE_TOOLS)
CEDHOUSE_TOOLS = ["identifica_condomino"] + ["portale_" + t for t in (
    "rate_da_pagare", "versamenti", "ultima_detrazione_fiscale", "regolamento_condominio",
    "elenca_cartelle_documenti", "elenca_documenti", "cerca_documenti", "scarica_documento",
    "elenca_gestioni", "spese_gestione", "preventivo_consuntivo", "elenco_fatture", "fornitori_condominio",
)]
# I dati personali del portale si mandano con una bozza di e-mail (servizio e-mail, cartella Bozze):
# harness/cedhouse.ts lancia draft_email.py, che mette la richiesta nella coda NATS.
EMAIL_DRAFTS_ENABLED = CEDHOUSE_ENABLED and env_flag("EMAIL_DRAFTS_ENABLED", default=True)
EMAIL_DRAFT_COMMAND = [sys.executable, os.path.join(PROJECT_DIR, "draft_email.py")]
if EMAIL_DRAFTS_ENABLED:
    CEDHOUSE_TOOLS.append("prepara_email_dati_personali")

# --- Segnalazione guasti su Gestendo (server MCP in mcp/, collegato da harness/gestendo.ts) ---
# Spento di default: crea interventi reali presso la ditta di manutenzione.
GESTENDO_ENABLED = env_flag("GESTENDO_ENABLED", default=False) and bool(
    os.getenv("GESTENDO_USERNAME") and os.getenv("GESTENDO_PASSWORD")
)
GESTENDO_MCP_COMMAND = os.getenv("GESTENDO_MCP_COMMAND") or os.path.join(PROJECT_DIR, "mcp", ".venv", "bin", "gestendo-mcp")
GESTENDO_ENV = ("GESTENDO_USERNAME", "GESTENDO_PASSWORD", "GESTENDO_BASE_URL", "GESTENDO_AMMINISTRATORE",
                "GESTENDO_LOG_LEVEL", "GESTENDO_MAX_SEGNALAZIONI_GIORNO")
# Strumenti registrati da harness/gestendo.ts (stessi nomi di GESTENDO_TOOLS)
GESTENDO_TOOLS = ["segnala_guasto", "stato_segnalazioni"]

# Unici strumenti che Pi può usare (vedi harness/guard.ts)
PI_TOOLS = ",".join(["read", "elenca_documenti", "cerca_documenti", "leggi_documento"]
                    + (CEDHOUSE_TOOLS if CEDHOUSE_ENABLED else [])
                    + (GESTENDO_TOOLS if GESTENDO_ENABLED else []))

def _text_of(message: dict) -> str:
    """Estrae il testo da un AssistantMessage di Pi."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    return "".join(
        block.get("text", "") for block in content or [] if block.get("type") == "text"
    )


@dataclass
class PiResult:
    """Esito di una richiesta a Pi: `text` è None in caso di errore (motivo in `error`)."""
    text: str | None = None
    error: str | None = None
    model: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost: float | None = None
    tools: list[str] = field(default_factory=list)


def _describe_tool_call(name: str, args: dict | None) -> str:
    """Es. "leggi_documento: avvisi/x.md", per mostrare nell'interfaccia cosa è stato consultato."""
    values = list((args or {}).values())
    return f"{name}: {values[0]}" if values else name  # il primo argomento è il percorso o la ricerca


def _pi_env(session_dir: str | None = None, chat_id: int | str | None = None) -> dict:
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TZ") if k in os.environ}
    env.update({k: os.environ[k] for k in PI_ENV_PASSTHROUGH if k in os.environ})
    env.update({
        "PI_CODING_AGENT_DIR": PI_AGENT_DIR,
        "PI_OFFLINE": "1",  # niente controlli aggiornamenti/rete all'avvio
        "CONDOMINIO_DOCS_DIR": DOCS_DIR,
        "CONDOMINIO_SKILLS_DIR": os.path.join(HARNESS_DIR, "skills"),
    })
    if CEDHOUSE_ENABLED:
        env.update({k: os.environ[k] for k in CEDHOUSE_ENV if k in os.environ})
        env["CEDHOUSE_MCP_COMMAND"] = CEDHOUSE_MCP_COMMAND
        if CONVERSION_MODEL:
            env["CONDOMINIO_CONVERSION_MODEL"] = CONVERSION_MODEL
        if chat_id is not None:
            env["CONDOMINIO_CHAT_ID"] = str(chat_id)  # salvato con i documenti che la chat scarica
    if EMAIL_DRAFTS_ENABLED:
        env["EMAIL_DRAFT_COMMAND"] = json.dumps(EMAIL_DRAFT_COMMAND)
        if os.getenv("NATS_URL"):
            env["NATS_URL"] = os.environ["NATS_URL"]
    if GESTENDO_ENABLED:
        env.update({k: os.environ[k] for k in GESTENDO_ENV if k in os.environ})
        env["GESTENDO_MCP_COMMAND"] = GESTENDO_MCP_COMMAND
    if session_dir and (CEDHOUSE_ENABLED or GESTENDO_ENABLED):
        # qui le estensioni salvano l'identità del condomino e le segnalazioni della chat
        env["CONDOMINIO_SESSION_DIR"] = session_dir
    return env


class PiSession:
    """Un processo Pi in modalità RPC dedicato a UNA chat (contesto isolato)."""

    def __init__(self, chat_id: int | str):
        self.chat_id = chat_id
        self.process = None
        self.lock = asyncio.Lock()
        self.last_used = time.monotonic()
        self.session_dir = os.path.join(PI_AGENT_DIR, "sessions", f"chat-{chat_id}")

    @property
    def alive(self) -> bool:
        return self.process is not None and self.process.returncode is None

    def build_command(self) -> list[str]:
        cmd = ["pi", "--mode", "rpc"]
        if PI_PROVIDER:
            cmd += ["--provider", PI_PROVIDER]
        if PI_MODEL:
            cmd += ["--model", PI_MODEL]
        cmd += [
            # Solo le risorse che indichiamo esplicitamente
            "--no-extensions", "-e", os.path.join(HARNESS_DIR, "guard.ts"),
            *(["-e", os.path.join(HARNESS_DIR, "cedhouse.ts")] if CEDHOUSE_ENABLED else []),
            *(["-e", os.path.join(HARNESS_DIR, "gestendo.ts")] if GESTENDO_ENABLED else []),
            "--no-skills", "--skill", os.path.join(HARNESS_DIR, "skills"),
            "--no-prompt-templates", "--no-themes", "--no-context-files",
            # Niente bash/edit/write/...: solo gli strumenti di sola lettura del condominio
            "--tools", PI_TOOLS,
            "--system-prompt", os.path.join(HARNESS_DIR, "system.md"),
            # Sessione persistente separata per ogni chat
            "--session-dir", self.session_dir, "--continue",
        ]
        return cmd

    async def start_process(self):
        """Avvia Pi in modalità RPC persistente se non è già attivo."""
        if self.alive:
            return
        os.makedirs(self.session_dir, exist_ok=True)
        cmd = self.build_command()
        log.info("COMMAND [chat %s]: %s", self.chat_id, shlex.join(cmd))
        self.process = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=DOCS_DIR,
            env=_pi_env(self.session_dir, self.chat_id),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=64 * 1024 * 1024,  # gli eventi JSONL (es. agent_end) possono essere grandi
        )
        log.info("Processo Pi avviato [chat %s] (pid=%s)", self.chat_id, self.process.pid)
        # Drena stderr in background: lo logga e evita che il buffer pieno blocchi Pi
        asyncio.create_task(self._log_stderr(self.process))

    async def _log_stderr(self, process):
        async for line in process.stderr:
            log.warning("PI STDERR [chat %s]: %s", self.chat_id,
                        line.decode("utf-8", errors="replace").rstrip())
        rc = await process.wait()
        log.info("Processo Pi [chat %s] (pid=%s) terminato con codice %s", self.chat_id, process.pid, rc)

    def stop(self):
        if self.alive:
            self.process.kill()

    async def _send(self, command: dict):
        line = json.dumps(command, ensure_ascii=False)
        log.debug("PI STDIN: %s", line)
        self.process.stdin.write((line + "\n").encode("utf-8"))
        await self.process.stdin.drain()

    async def send_message(self, prompt: str) -> PiResult:
        """Invia un messaggio a Pi e restituisce la risposta o il motivo dell'errore."""
        async with self.lock:
            self.last_used = time.monotonic()
            await self.start_process()

            request_id = uuid.uuid4().hex
            log.info("PROMPT SENT [chat %s, %s]: %r", self.chat_id, request_id, prompt)
            await self._send({"id": request_id, "type": "prompt", "message": prompt})

            try:
                return await asyncio.wait_for(self._read_until_done(request_id), PI_TIMEOUT)
            except asyncio.TimeoutError:
                # Lo stream è in uno stato indefinito: meglio riavviare Pi al prossimo messaggio
                log.error("Timeout (%ss) in attesa di Pi: termino il processo", PI_TIMEOUT)
                self.stop()
                return PiResult(error=f"timeout dopo {PI_TIMEOUT:.0f} s")
            finally:
                self.last_used = time.monotonic()

    async def _read_until_done(self, request_id: str) -> PiResult:
        """Legge gli eventi JSONL di Pi fino ad agent_end e restituisce l'esito."""
        tools: list[str] = []
        while True:
            raw = await self.process.stdout.readline()
            if not raw:
                log.error("Pi ha chiuso stdout (processo terminato?)")
                return PiResult(error="processo Pi terminato", tools=tools)

            line = raw.decode("utf-8").rstrip("\r\n")
            log.debug("PI STDOUT: %s", line)
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                log.warning("Riga non JSON da Pi: %r", line)
                continue

            etype = event.get("type")

            if etype == "response":
                if event.get("success"):
                    log.debug("Comando %s accettato", event.get("command"))
                elif event.get("id") in (request_id, None):
                    log.error("PI ERROR: %s", event.get("error"))
                    return PiResult(error=str(event.get("error")), tools=tools)

            elif etype == "tool_execution_start":
                log.info("PI TOOL CALL: %s %s", event.get("toolName"),
                         json.dumps(event.get("args"), ensure_ascii=False))
                tools.append(_describe_tool_call(event.get("toolName"), event.get("args")))

            elif etype == "tool_execution_end":
                result = json.dumps(event.get("result"), ensure_ascii=False)
                level = logging.WARNING if event.get("isError") else logging.INFO
                log.log(level, "PI TOOL RESULT: %s (error=%s) %s", event.get("toolName"),
                        event.get("isError"), result[:500] + ("…" if len(result) > 500 else ""))

            elif etype == "extension_ui_request":
                # Nessuna UI interattiva: annulla i dialoghi che altrimenti bloccherebbero Pi
                if event.get("method") in ("select", "confirm", "input", "editor"):
                    log.warning("Dialogo estensione annullato: %s", event.get("title") or event)
                    await self._send({"type": "extension_ui_response",
                                      "id": event["id"], "cancelled": True})

            elif etype in ("auto_retry_start", "extension_error"):
                log.warning("PI %s: %s", etype, line)

            elif etype == "agent_end":
                assistant = [m for m in event.get("messages", []) if m.get("role") == "assistant"]
                if not assistant:
                    return PiResult(error="nessuna risposta dal modello", tools=tools)
                last = assistant[-1]
                if last.get("stopReason") in ("error", "aborted"):
                    error = last.get("errorMessage") or last.get("stopReason")
                    log.error("PI ERROR: %s", error)
                    return PiResult(error=error, model=last.get("model"), tools=tools)
                response = _text_of(last).strip()
                usage = last.get("usage", {})
                log.info("PI RESPONSE: %r (model=%s, tokens in/out=%s/%s, cost=%s)",
                         response, last.get("model"), usage.get("input"), usage.get("output"),
                         usage.get("cost", {}).get("total"))
                return PiResult(
                    text=response, model=last.get("model"), tools=tools,
                    tokens_in=usage.get("input"), tokens_out=usage.get("output"),
                    cost=usage.get("cost", {}).get("total"),
                )


class SessionPool:
    """Una PiSession per chat; chiude i processi inattivi e limita quelli attivi."""

    def __init__(self):
        self.sessions: dict[int | str, PiSession] = {}

    def get(self, chat_id: int | str) -> PiSession:
        session = self.sessions.get(chat_id)
        if session is None:
            session = self.sessions[chat_id] = PiSession(chat_id)
        # Troppi processi attivi: chiudi quelli inattivi da più tempo (la sessione resta su disco)
        alive = sorted((s for s in self.sessions.values() if s.alive and not s.lock.locked()
                        and s is not session), key=lambda s: s.last_used)
        while len(alive) >= PI_MAX_PROCESSES:
            victim = alive.pop(0)
            log.info("Troppi processi Pi: chiudo quello della chat %s", victim.chat_id)
            victim.stop()
        return session

    @contextlib.asynccontextmanager
    async def exclusive(self, chat_id: str, timeout: float = 30):
        """Ferma il processo Pi della chat e impedisce di riavviarlo finché il blocco è tenuto.

        Serve a cancellare identità o trascrizione: Pi le tiene in memoria e le riscriverebbe.
        Attende la fine di una risposta in corso; dopo `timeout` secondi solleva TimeoutError.
        """
        session = self.sessions.setdefault(chat_id, PiSession(chat_id))
        await asyncio.wait_for(session.lock.acquire(), timeout)
        try:
            if session.alive:
                log.info("Chiudo Pi della chat %s per una modifica dall'amministrazione", chat_id)
                session.stop()
                await session.process.wait()
            yield
        finally:
            session.lock.release()

    async def reap_idle(self):
        while True:
            await asyncio.sleep(60)
            now = time.monotonic()
            for s in self.sessions.values():
                if s.alive and not s.lock.locked() and now - s.last_used > PI_IDLE_TIMEOUT:
                    log.info("Chiudo Pi inattivo della chat %s", s.chat_id)
                    s.stop()

    async def close(self):
        for s in self.sessions.values():
            s.stop()
        await asyncio.gather(*(s.process.wait() for s in self.sessions.values() if s.process))
