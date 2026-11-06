import asyncio
import json
import logging
import os
import re
import shlex
import signal
import time
import uuid
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from dotenv import load_dotenv
from telegram import Update
from telegram.error import NetworkError, TelegramError
from telegram.ext import ApplicationBuilder, ContextTypes, MessageHandler, filters

load_dotenv()

# --- Logging ---------------------------------------------------------------
_log_handlers = [logging.StreamHandler()]
if os.getenv("LOG_FILE"):
    _log_handlers.append(logging.FileHandler(os.getenv("LOG_FILE"), encoding="utf-8"))
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    handlers=_log_handlers,
)
# httpx logga ogni richiesta a Telegram (incluso il token nell'URL): silenziamolo
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("condominio")

import dashboard  # noqa: E402
import webchat  # noqa: E402
from security import AccessControl, OutputFilter, RateLimiter, WhatsAppAccess, sanitize_input  # noqa: E402
from store import Store  # noqa: E402
from whatsapp import WhatsAppBridge  # noqa: E402

TELEGRAM_TOKEN = (
    os.getenv("TELEGRAM_BOT_TOKEN")
    or os.getenv("TELEGRAM_TOKEN")
    or os.getenv("BOT_API_KEY")
)

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
HARNESS_DIR = os.path.join(PROJECT_DIR, "harness")
DOCS_DIR = os.path.abspath(os.getenv("CONDOMINIO_DOCS_DIR", os.path.join(PROJECT_DIR, "documenti")))
BRIDGE_DIR = os.path.join(PROJECT_DIR, "whatsapp-bridge")
WHATSAPP_AUTH_DIR = os.path.abspath(os.getenv("WHATSAPP_AUTH_DIR", os.path.join(BRIDGE_DIR, "auth")))
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "8088"))
WEBCHAT_PORT = int(os.getenv("WEBCHAT_PORT", "8089"))


def _env_flag(name: str, default: bool = True) -> bool:
    value = os.getenv(name, "").strip().lower()
    if not value:
        return default
    return value not in ("0", "false", "no", "off")


WHATSAPP_ENABLED = _env_flag("WHATSAPP_ENABLED")
TELEGRAM_ENABLED = _env_flag("TELEGRAM_ENABLED")
WEBCHAT_ENABLED = _env_flag("WEBCHAT_ENABLED")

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

# --- Portale CedHouse (server MCP in mcp/, collegato a Pi da harness/cedhouse.ts) ---------
CEDHOUSE_ENABLED = _env_flag("CEDHOUSE_ENABLED") and bool(
    os.getenv("CEDHOUSE_PHPSESSID") or (os.getenv("CEDHOUSE_USERNAME") and os.getenv("CEDHOUSE_PASSWORD"))
)
CEDHOUSE_MCP_COMMAND = os.getenv("CEDHOUSE_MCP_COMMAND") or os.path.join(PROJECT_DIR, "mcp", ".venv", "bin", "cedhouse-mcp")
# Arrivano al processo Pi solo perché l'estensione le passi al server MCP: il modello non ha
# strumenti per leggere l'ambiente.
CEDHOUSE_ENV = ("CEDHOUSE_USERNAME", "CEDHOUSE_PASSWORD", "CEDHOUSE_PHPSESSID", "CEDHOUSE_BASE_URL", "CEDHOUSE_LOG_LEVEL")
# Strumenti registrati da harness/cedhouse.ts (stessi nomi di PORTALE_TOOLS)
CEDHOUSE_TOOLS = ["identifica_condomino"] + ["portale_" + t for t in (
    "rate_da_pagare", "versamenti", "ultima_detrazione_fiscale", "regolamento_condominio",
    "elenca_cartelle_documenti", "elenca_documenti", "cerca_documenti", "scarica_documento",
    "elenca_gestioni", "spese_gestione", "preventivo_consuntivo", "elenco_fatture", "fornitori_condominio",
)]

# Unici strumenti che Pi può usare (vedi harness/guard.ts)
PI_TOOLS = ",".join(["read", "elenca_documenti", "cerca_documenti", "leggi_documento"]
                    + (CEDHOUSE_TOOLS if CEDHOUSE_ENABLED else []))

# --- Messaggi all'utente -------------------------------------------------------
WAIT_MESSAGE_DELAY = float(os.getenv("WAIT_MESSAGE_DELAY", "2"))
WAIT_MESSAGE = os.getenv(
    "WAIT_MESSAGE",
    "Grazie per la tua domanda! Ci stiamo lavorando, ti rispondiamo tra pochi istanti. ⏳",
)
ERROR_MESSAGE = ("Mi dispiace, in questo momento non riesco a rispondere. "
                 "Riprova tra qualche minuto o contatta l'amministratore.")
MSG_NOT_ALLOWED = "Questo servizio è riservato ai condomini. Per l'accesso contatta l'amministratore."
MSG_RATE_LIMIT = "Stai inviando molti messaggi: attendi un momento prima di scrivere di nuovo, per favore."
MSG_TOO_LONG = "Il messaggio è troppo lungo: prova a riassumere la domanda in poche righe."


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


def _pi_env(session_dir: str | None = None) -> dict:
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
        if session_dir:
            env["CONDOMINIO_SESSION_DIR"] = session_dir  # qui l'estensione salva l'identità del condomino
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
            env=_pi_env(self.session_dir),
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


pool = SessionPool()
access = AccessControl()
rate_limiter = RateLimiter()
output_filter = OutputFilter(PROJECT_DIR)


store = Store()
whatsapp_access = WhatsAppAccess()
whatsapp: WhatsAppBridge | None = None
telegram_status = {"state": "disabled", "username": None}

TELEGRAM_RETRY_MIN = 5   # secondi tra i tentativi di collegamento a Telegram
TELEGRAM_RETRY_MAX = 60
MAX_REPLY_CHARS = 4096  # limite di Telegram per messaggio
MAX_STORED_TEXT = 4000  # i messaggi rifiutati perché troppo lunghi possono essere enormi


@dataclass
class Incoming:
    """Un messaggio in arrivo, indipendente dal canale."""
    channel: str
    chat_id: int | str          # identifica la sessione Pi: mai condivisa tra chat diverse
    sender: int | str | None
    sender_name: str | None
    text: str
    allowed: bool
    send: Callable[[str], Awaitable[None]]
    typing: Callable[[], Awaitable[None]] | None = None
    not_allowed_reply: str | None = None  # None: ai non autorizzati non si risponde affatto


async def process_message(m: Incoming):
    """Lo stesso percorso per ogni canale: controlli, Pi, filtro dell'output, archivio."""
    who = dict(channel=m.channel, chat_id=m.chat_id, sender=m.sender, sender_name=m.sender_name)

    # 1. Controllo accessi. Il testo dei non autorizzati non finisce né nei log né nel database:
    #    su WhatsApp potrebbero essere i contatti personali del proprietario del numero.
    if not m.allowed:
        log.warning("BLOCKED (accesso negato): canale=%s chat_id=%s sender=%s", m.channel, m.chat_id, m.sender)
        await store.add(**who, text=None, status="blocked", reply=m.not_allowed_reply)
        if m.not_allowed_reply:
            await m.send(m.not_allowed_reply)
        return

    log.info("MESSAGE RECEIVED: canale=%s chat_id=%s sender=%s (%s): %r",
             m.channel, m.chat_id, m.sender, m.sender_name, m.text)
    stored_text = m.text[:MAX_STORED_TEXT]

    # 2. Limite di frequenza
    reason = rate_limiter.check(m.sender or m.chat_id)
    if reason:
        log.warning("BLOCKED (%s): chat_id=%s sender=%s", reason, m.chat_id, m.sender)
        await store.add(**who, text=stored_text, status="rate_limited", reply=MSG_RATE_LIMIT, error=reason)
        await m.send(MSG_RATE_LIMIT)
        return

    # 3. Validazione input
    prompt, reason = sanitize_input(m.text)
    if reason:
        log.warning("BLOCKED (%s): chat_id=%s sender=%s", reason, m.chat_id, m.sender)
        too_long = reason == "messaggio troppo lungo"
        await store.add(**who, text=stored_text, status="rejected",
                        reply=MSG_TOO_LONG if too_long else None, error=reason)
        if too_long:
            await m.send(MSG_TOO_LONG)
        return

    message_id = await store.add(**who, text=stored_text, status="processing")
    if m.typing:
        await m.typing()

    # 4. Pi, nella sessione isolata di questa chat
    pi_task = asyncio.create_task(pool.get(m.chat_id).send_message(prompt))

    # Se dopo qualche secondo la risposta non è pronta, avvisa l'utente (una sola volta)
    done, _ = await asyncio.wait({pi_task}, timeout=WAIT_MESSAGE_DELAY)
    if not done:
        log.info("WAIT MESSAGE SENT: chat_id=%s: %r", m.chat_id, WAIT_MESSAGE)
        try:
            await m.send(WAIT_MESSAGE)
            if m.typing:
                await m.typing()
        except Exception:
            log.warning("Invio del messaggio di attesa non riuscito: chat_id=%s", m.chat_id, exc_info=True)

    try:
        result = await pi_task
    except Exception as e:
        log.exception("Errore durante la comunicazione con Pi")
        result = PiResult(error=str(e))

    # 5. Filtro output: i dettagli degli errori restano nei log e nel database, mai all'utente
    if result.text:
        reply, status, error = output_filter.apply(result.text), "answered", None
    else:
        reply, status, error = ERROR_MESSAGE, "error", output_filter.apply(result.error or "risposta vuota")

    log.info("REPLY SENT: chat_id=%s: %r", m.chat_id, reply)
    try:
        for i in range(0, len(reply), MAX_REPLY_CHARS):
            await m.send(reply[i:i + MAX_REPLY_CHARS])
    except Exception as e:
        # Risposta generata ma non consegnata: va mostrato, altrimenti sembrerebbe inviata
        log.exception("Invio della risposta non riuscito: chat_id=%s", m.chat_id)
        status, error = "error", f"invio non riuscito: {output_filter.apply(str(e))}"

    await store.finish(message_id, status=status, reply=reply, error=error, model=result.model,
                       tools=result.tools, tokens_in=result.tokens_in, tokens_out=result.tokens_out,
                       cost=result.cost)


async def handle_telegram(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    user = update.effective_user
    user_id = user.id if user else None
    await process_message(Incoming(
        channel="telegram",
        chat_id=chat_id,
        sender=user_id,
        sender_name=(user.full_name or user.username) if user else None,
        text=update.message.text,
        allowed=access.is_allowed(user_id, chat_id),
        send=update.message.reply_text,
        typing=lambda: context.bot.send_chat_action(chat_id=chat_id, action="typing"),
        not_allowed_reply=MSG_NOT_ALLOWED,
    ))


async def handle_whatsapp(event: dict):
    jid, sender = event["jid"], event.get("sender") or ""
    # Prefisso per non sovrapporre le sessioni agli ID di Telegram
    chat_key = "wa-" + re.sub(r"[^0-9A-Za-z_.-]", "_", jid.split("@")[0])
    await process_message(Incoming(
        channel="whatsapp",
        chat_id=chat_key,
        sender=sender,
        sender_name=event.get("name"),
        text=event["text"],
        allowed=whatsapp_access.is_allowed(sender),
        # Il modello scrive in Markdown; il grassetto di WhatsApp usa un solo asterisco
        send=lambda text: whatsapp.send(jid, re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)),
    ))


async def handle_webchat(chat_id: str, text: str, send, typing):
    await process_message(Incoming(
        channel="web",
        chat_id=chat_id,      # "web-<hash del cookie>": una sessione Pi per browser
        sender=chat_id,
        sender_name=None,
        text=text,
        allowed=True,         # l'accesso è già controllato da webchat.py (cookie e codice d'accesso)
        send=send,
        typing=typing,
    ))


def dashboard_status() -> dict:
    status = whatsapp.status if whatsapp else {"state": "disabled", "qr": None, "me": None}
    return {**status, "telegram": telegram_status,
            "allowlist_configured": whatsapp_access.configured, "database": store.pool is not None}


def build_telegram():
    return (
        ApplicationBuilder()
        .token(TELEGRAM_TOKEN)
        .concurrent_updates(True)  # chat diverse in parallelo; nella stessa chat c'è il lock
        .build()
    )


async def run_telegram():
    """Canale Telegram in un task a sé: se Telegram non risponde, gli altri canali restano attivi."""
    app = build_telegram()
    app.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), handle_telegram))
    delay = TELEGRAM_RETRY_MIN
    telegram_status.update(state="connecting", username=None)
    try:
        while True:
            try:
                await app.initialize()
                break
            except NetworkError as e:  # comprende i timeout: un nuovo tentativo può riuscire
                log.warning("Telegram non raggiungibile (%s): nuovo tentativo tra %ss", type(e).__name__, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, TELEGRAM_RETRY_MAX)
            except TelegramError as e:  # es. token non valido: riprovare non servirebbe
                log.error("Canale Telegram spento: %s", e)
                telegram_status["state"] = "error"
                return
        await app.start()
        await app.updater.start_polling(bootstrap_retries=-1)  # ritenta anche qui, senza limite
        telegram_status.update(state="open", username=app.bot.username)
        log.info("Canale Telegram attivo (@%s)", app.bot.username)
        await asyncio.Event().wait()  # fino all'arresto del bot
    finally:
        if app.updater.running:
            await app.updater.stop()
        if app.running:
            await app.stop()
        await app.shutdown()


async def run():
    global whatsapp

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    await store.connect(os.getenv("DATABASE_URL"))
    tasks = [asyncio.create_task(pool.reap_idle())]
    web_runner = webchat_runner = None

    try:
        if not WHATSAPP_ENABLED:
            log.info("WHATSAPP_ENABLED=false: canale WhatsApp spento")
        elif os.path.isdir(os.path.join(BRIDGE_DIR, "node_modules")):
            whatsapp = WhatsAppBridge(BRIDGE_DIR, WHATSAPP_AUTH_DIR, handle_whatsapp)
            tasks.append(asyncio.create_task(whatsapp.run()))
        else:
            log.warning("whatsapp-bridge/node_modules assente (npm ci): canale WhatsApp spento")

        if not TELEGRAM_ENABLED:
            log.info("TELEGRAM_ENABLED=false: canale Telegram spento")
        elif TELEGRAM_TOKEN:
            tasks.append(asyncio.create_task(run_telegram()))
        else:
            log.info("Token Telegram assente: canale Telegram spento")

        if WEBCHAT_ENABLED:
            chat = webchat.WebChat(os.path.join(PI_AGENT_DIR, "webchat"), handle_webchat,
                                   access_code=os.getenv("WEBCHAT_ACCESS_CODE"),
                                   secret=os.getenv("WEBCHAT_SECRET"),
                                   trust_proxy=_env_flag("WEBCHAT_TRUST_PROXY", default=False))
            webchat_runner = await webchat.start(chat, WEBCHAT_PORT)
        else:
            log.info("WEBCHAT_ENABLED=false: chat web spenta")

        web_runner = await dashboard.start(store, dashboard_status, DASHBOARD_PORT,
                                           os.path.join(PI_AGENT_DIR, "sessions"))
        log.info("🤖 Bot avviato (modello: %s, documenti: %s, portale CedHouse: %s)", PI_MODEL or "default di Pi",
                 DOCS_DIR, "attivo" if CEDHOUSE_ENABLED else "spento")
        await stop.wait()
    finally:
        log.info("Arresto in corso")
        if web_runner:
            await web_runner.cleanup()
        if webchat_runner:
            await webchat_runner.cleanup()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Attende la fine dei sottoprocessi: chiudere il loop prima produce "Event loop is closed"
        if whatsapp:
            await whatsapp.close()
        await pool.close()
        await store.close()


def main():
    asyncio.run(run())


if __name__ == "__main__":
    main()
