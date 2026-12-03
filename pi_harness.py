"""Pi in modalità RPC: un processo per conversazione, con contesto e sessione isolati.

Ogni conversazione è di un amministratore: documenti, contatti, connettori e cartelle sono i suoi
(`Harness`, costruito dalle impostazioni nel database). Il modello e le sue chiavi sono dell'admin.

Usato solo dal core (core.py). Vedi docs/SICUREZZA.md per le restrizioni applicate a Pi.
"""
import asyncio
import contextlib
import hashlib
import json
import logging
import os
import shlex
import shutil
import sys
import time
import uuid
from dataclasses import dataclass, field

from impostazioni import PROVIDER_KEYS, SISTEMA
from tenants import Registry, Tenant

log = logging.getLogger("condominio.pi")

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
HARNESS_DIR = os.path.join(PROJECT_DIR, "harness")
# Una sottocartella per amministratore: documenti/<nome utente>/
DOCS_ROOT = os.path.abspath(os.getenv("CONDOMINIO_DOCS_DIR", os.path.join(PROJECT_DIR, "documenti")))
# Guide (skill) caricate da Pi: la demo (compose.demo.yaml) ne usa una cartella sua
SKILLS_DIR = os.path.abspath(os.getenv("CONDOMINIO_SKILLS_DIR", os.path.join(HARNESS_DIR, "skills")))
# Testo aggiunto in fondo al prompt di sistema (facoltativo): la demo vi descrive il suo contesto
SYSTEM_APPEND = os.getenv("CONDOMINIO_SYSTEM_APPEND", "").strip()

# Il prompt di sistema (harness/system.md) contiene il segnaposto {{CONTATTI}}, che a ogni
# avvio di Pi diventa il campo "Contatti" dell'amministratore o, se è vuoto, il contenuto di
# documenti/<nome utente>/contatti.md.
SYSTEM_PROMPT_TEMPLATE = os.path.join(HARNESS_DIR, "system.md")
CONTACTS_FILE = "contatti.md"
CONTACTS_PLACEHOLDER = "{{CONTATTI}}"
NO_CONTACTS = "(Nessun recapito disponibile: se serve contattare l'amministrazione, suggerisci il portale.)"

# --- Configurazione di Pi ----------------------------------------------------
# Directory di configurazione/sessioni di Pi locale al progetto, per non usare ~/.pi/agent
PI_AGENT_DIR = os.path.abspath(os.getenv("PI_CODING_AGENT_DIR", os.path.join(PROJECT_DIR, ".pi-agent")))
os.makedirs(PI_AGENT_DIR, exist_ok=True)
# Variabili d'ambiente in più da passare a Pi (la chiave del modello scelto dall'admin c'è sempre)
PI_ENV_PASSTHROUGH = [v for v in os.getenv("PI_ENV_PASSTHROUGH", "").split(",") if v]
PI_TIMEOUT = 300.0      # secondi massimi per una risposta, se l'admin non ne sceglie altri
PI_IDLE_TIMEOUT = float(os.getenv("PI_IDLE_TIMEOUT", "900"))  # chiude i processi inattivi
PI_MAX_PROCESSES = int(os.getenv("PI_MAX_PROCESSES", "10"))

# --- Chiusura delle conversazioni ---------------------------------------------------------
# Una conversazione si chiude "in ritardo", all'arrivo del messaggio successivo: se il condomino
# ha già avuto quello che cercava (uno strumento conclusivo è andato a buon fine) e sono passati
# almeno CONVERSATION_CLOSE_AFTER_RESULT secondi, oppure comunque dopo CONVERSATION_CLOSE_AFTER_IDLE
# secondi di silenzio. Chiudere = far ripartire Pi senza --continue: nuova trascrizione, al modello
# arriva solo l'identità (identita-portale.json, iniettata da harness/cedhouse.ts), non la storia.
# Le trascrizioni precedenti restano nella cartella della chat (dashboard: storia e costi).
CLOSE_AFTER_RESULT = float(os.getenv("CONVERSATION_CLOSE_AFTER_RESULT", "180"))
CLOSE_AFTER_IDLE = float(os.getenv("CONVERSATION_CLOSE_AFTER_IDLE", "1800"))
CONVERSATION_STATE_FILE = "conversazione.json"
MAX_CLOSURES_KEPT = 200
# Strumenti che, andati a buon fine, danno al condomino il risultato che cercava: dati del
# portale, documenti, bozza di e-mail, segnalazione creata o controllata. Non conclusivi:
# identificazione ed elenchi/ricerche che preparano la risposta.
CONCLUDING_TOOLS = frozenset({
    "leggi_documento",
    "portale_rate_da_pagare", "portale_versamenti", "portale_ultima_detrazione_fiscale",
    "portale_regolamento_condominio", "portale_scarica_documento", "portale_spese_gestione",
    "portale_preventivo_consuntivo", "portale_elenco_fatture", "portale_fornitori_condominio",
    "prepara_email_dati_personali",
    "segnala_guasto", "stato_segnalazioni",
})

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


def contacts_text(docs_dir: str) -> str:
    """Contenuto di contatti.md senza il titolo "# ...", o NO_CONTACTS se manca o è vuoto."""
    try:
        with open(os.path.join(docs_dir, CONTACTS_FILE), encoding="utf-8") as f:
            lines = f.read().strip().splitlines()
    except OSError:
        return NO_CONTACTS
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    return "\n".join(lines).strip() or NO_CONTACTS


def render_system_prompt(agent_dir: str, docs_dir: str, contacts: str = "") -> str:
    """Scrive in <agent_dir>/system.md il prompt con i contatti attuali e ne restituisce il percorso."""
    os.makedirs(agent_dir, exist_ok=True)
    with open(SYSTEM_PROMPT_TEMPLATE, encoding="utf-8") as f:
        prompt = f.read().replace(CONTACTS_PLACEHOLDER, contacts.strip() or contacts_text(docs_dir))
    path = os.path.join(agent_dir, "system.md")
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(prompt)
    os.replace(tmp, path)
    return path



# --- Portale CedHouse (server MCP in mcp/, collegato a Pi da harness/cedhouse.ts) ---------
CEDHOUSE_MCP_COMMAND = os.getenv("CEDHOUSE_MCP_COMMAND") or os.path.join(PROJECT_DIR, "mcp", ".venv", "bin", "cedhouse-mcp")
# Arrivano al processo Pi solo perché l'estensione le passi al server MCP: il modello non ha
# strumenti per leggere l'ambiente.
CEDHOUSE_KEYS = ("CEDHOUSE_USERNAME", "CEDHOUSE_PASSWORD", "CEDHOUSE_PHPSESSID", "CEDHOUSE_BASE_URL")
DOCUMENTS_ROOT = os.getenv("CONDOMINIO_DOCUMENTS_DIR", "")  # una sottocartella per amministratore
# Strumenti registrati da harness/cedhouse.ts (stessi nomi di PORTALE_TOOLS)
CEDHOUSE_TOOLS = ["identifica_condomino"] + ["portale_" + t for t in (
    "rate_da_pagare", "versamenti", "ultima_detrazione_fiscale", "regolamento_condominio",
    "elenca_cartelle_documenti", "elenca_documenti", "cerca_documenti", "scarica_documento",
    "elenca_gestioni", "spese_gestione", "preventivo_consuntivo", "elenco_fatture", "fornitori_condominio",
)]
# I dati personali del portale si mandano con una bozza di e-mail (servizio e-mail, cartella Bozze):
# harness/cedhouse.ts lancia draft_email.py, che mette la richiesta nella coda NATS.
EMAIL_TOOL = "prepara_email_dati_personali"
EMAIL_DRAFT_COMMAND = [sys.executable, os.path.join(PROJECT_DIR, "draft_email.py")]

# --- Segnalazione guasti su Gestendo (server MCP in mcp/, collegato da harness/gestendo.ts) ---
GESTENDO_MCP_COMMAND = os.getenv("GESTENDO_MCP_COMMAND") or os.path.join(PROJECT_DIR, "mcp", ".venv", "bin", "gestendo-mcp")
GESTENDO_KEYS = ("GESTENDO_USERNAME", "GESTENDO_PASSWORD", "GESTENDO_BASE_URL", "GESTENDO_AMMINISTRATORE",
                 "GESTENDO_MAX_SEGNALAZIONI_GIORNO")
# Strumenti registrati da harness/gestendo.ts (stessi nomi di GESTENDO_TOOLS)
GESTENDO_TOOLS = ["segnala_guasto", "stato_segnalazioni"]


def user_dir(user_id: int) -> str:
    """Cartella dei dati di un amministratore (sessioni Pi, prompt)."""
    return os.path.join(PI_AGENT_DIR, "users", str(int(user_id)))


def sessions_dir(user_id: int) -> str:
    return os.path.join(user_dir(user_id), "sessions")


def downloads_dir(user_id: int) -> str:
    """File scaricati dal portale per un amministratore."""
    return os.path.join(DOCUMENTS_ROOT, str(int(user_id))) if DOCUMENTS_ROOT else ""


def redis_prefix(user_id: int) -> str:
    """Prefisso delle chiavi Redis dei documenti: l'archivio di un amministratore non vede gli altri."""
    return f"u{int(user_id)}:documento"


class Harness:
    """Tutto ciò che serve ad avviare Pi per un amministratore, con le impostazioni di adesso."""

    def __init__(self, tenant: Tenant, system: dict[str, str]):
        self.tenant, self.system = tenant, system
        self.user_id = tenant.id
        self.provider = system.get("PI_PROVIDER") or ""
        self.model = system.get("PI_MODEL") or ""
        self.timeout = float(system.get("PI_TIMEOUT") or PI_TIMEOUT)
        self.dir = user_dir(tenant.id)
        self.sessions_dir = sessions_dir(tenant.id)
        self.cedhouse = tenant.flag("CEDHOUSE_ENABLED") and bool(
            tenant.get("CEDHOUSE_PHPSESSID") or (tenant.get("CEDHOUSE_USERNAME") and tenant.get("CEDHOUSE_PASSWORD")))
        self.gestendo = tenant.flag("GESTENDO_ENABLED") and bool(
            tenant.get("GESTENDO_USERNAME") and tenant.get("GESTENDO_PASSWORD"))
        self.email = self.cedhouse and tenant.flag("EMAIL_ENABLED")

    @property
    def docs_dir(self) -> str:
        """documenti/<nome utente>; se non c'è, una cartella vuota: mai i documenti di un altro."""
        path = os.path.join(DOCS_ROOT, self.tenant.username)
        if not os.path.isdir(path):
            path = os.path.join(self.dir, "documenti")
            os.makedirs(path, exist_ok=True)
        return path

    @property
    def tools(self) -> list[str]:
        """Unici strumenti che Pi può usare (vedi harness/guard.ts)."""
        return (["read", "elenca_documenti", "cerca_documenti", "leggi_documento"]
                + (CEDHOUSE_TOOLS if self.cedhouse else [])
                + ([EMAIL_TOOL] if self.email else [])
                + (GESTENDO_TOOLS if self.gestendo else []))

    def _settings(self, keys) -> dict[str, str]:
        return {k: self.tenant.get(k) for k in keys if self.tenant.get(k)}

    def env(self, session_dir: str | None = None, chat_id: int | str | None = None) -> dict[str, str]:
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TZ", *PI_ENV_PASSTHROUGH) if k in os.environ}
        key = PROVIDER_KEYS.get(self.provider)
        if key and self.system.get(key):
            env[key] = self.system[key]
        env.update({
            "PI_CODING_AGENT_DIR": PI_AGENT_DIR,
            "PI_OFFLINE": "1",  # niente controlli aggiornamenti/rete all'avvio
            "CONDOMINIO_DOCS_DIR": self.docs_dir,
            "CONDOMINIO_SKILLS_DIR": SKILLS_DIR,
        })
        if self.cedhouse:
            env.update(self._settings(CEDHOUSE_KEYS))
            env["CEDHOUSE_MCP_COMMAND"] = CEDHOUSE_MCP_COMMAND
            # Archivio dei documenti scaricati (mcp/src/cedhouse_mcp/documents.py)
            if os.getenv("REDIS_URL"):
                env["REDIS_URL"] = os.environ["REDIS_URL"]
                env["CONDOMINIO_REDIS_PREFIX"] = redis_prefix(self.user_id)
            if DOCUMENTS_ROOT:
                env["CONDOMINIO_DOCUMENTS_DIR"] = downloads_dir(self.user_id)
            # I documenti si convertono in Markdown con lo stesso modello dell'harness (su OpenRouter)
            model = os.getenv("CONDOMINIO_CONVERSION_MODEL") or (
                self.model.removeprefix("openrouter/") if self.provider == "openrouter" else "")
            if model:
                env["CONDOMINIO_CONVERSION_MODEL"] = model
            if chat_id is not None:
                env["CONDOMINIO_CHAT_ID"] = str(chat_id)  # salvato con i documenti che la chat scarica
        if self.email:
            env["EMAIL_DRAFT_COMMAND"] = json.dumps([*EMAIL_DRAFT_COMMAND, "--user-id", str(self.user_id)])
            if os.getenv("NATS_URL"):
                env["NATS_URL"] = os.environ["NATS_URL"]
        if self.gestendo:
            env.update(self._settings(GESTENDO_KEYS))
            env["GESTENDO_MCP_COMMAND"] = GESTENDO_MCP_COMMAND
        if session_dir and (self.cedhouse or self.gestendo):
            # qui le estensioni salvano l'identità del condomino e le segnalazioni della chat
            env["CONDOMINIO_SESSION_DIR"] = session_dir
        return env

    def fingerprint(self) -> str:
        """Cambia quando cambia qualcosa che Pi ha ricevuto all'avvio: allora va riavviato."""
        data = [self.provider, self.model, self.tools, self.env(), self.tenant.get("CONTATTI")]
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def adopt_legacy_sessions(user_id: int) -> int:
    """Sposta le sessioni Pi precedenti al multi-amministratore nella cartella di `user_id`."""
    old, new, moved = os.path.join(PI_AGENT_DIR, "sessions"), sessions_dir(user_id), 0
    if not os.path.isdir(old):
        return 0
    os.makedirs(new, exist_ok=True)
    for name in os.listdir(old):
        if not os.path.exists(os.path.join(new, name)):  # una chat già ripartita non si sovrascrive
            shutil.move(os.path.join(old, name), os.path.join(new, name))
            moved += 1
    return moved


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
    concluding_tool: str | None = None  # ultimo strumento conclusivo andato a buon fine nel turno


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


def _describe_tool_call(name: str, args: dict | None) -> str:
    """Es. "leggi_documento: avvisi/x.md", per mostrare nell'interfaccia cosa è stato consultato."""
    values = list((args or {}).values())
    return f"{name}: {values[0]}" if values else name  # il primo argomento è il percorso o la ricerca


class PiSession:
    """Un processo Pi in modalità RPC dedicato a UNA chat (contesto isolato)."""

    def __init__(self, chat_id: int | str, harness: Harness):
        self.chat_id = chat_id
        self.harness = harness       # impostazioni attuali (le aggiorna SessionPool.get)
        self.started_with = None     # impronta delle impostazioni con cui è partito il processo
        self.process = None
        self.lock = asyncio.Lock()
        self.last_used = time.monotonic()
        self.session_dir = os.path.join(harness.sessions_dir, f"chat-{chat_id}")
        self.state_file = os.path.join(self.session_dir, CONVERSATION_STATE_FILE)

    @property
    def alive(self) -> bool:
        return self.process is not None and self.process.returncode is None

    def build_command(self) -> list[str]:
        cmd = ["pi", "--mode", "rpc"]
        h = self.harness
        if h.provider:
            cmd += ["--provider", h.provider]
        if h.model:
            cmd += ["--model", h.model]
        cmd += [
            # Solo le risorse che indichiamo esplicitamente
            "--no-extensions", "-e", os.path.join(HARNESS_DIR, "guard.ts"),
            *(["-e", os.path.join(HARNESS_DIR, "cedhouse.ts")] if h.cedhouse else []),
            *(["-e", os.path.join(HARNESS_DIR, "gestendo.ts")] if h.gestendo else []),
            "--no-skills", "--skill", SKILLS_DIR,
            "--no-prompt-templates", "--no-themes", "--no-context-files",
            # Niente bash/edit/write/...: solo gli strumenti di sola lettura del condominio
            "--tools", ",".join(h.tools),
            # Prompt con i contatti dell'amministratore (riletti a ogni avvio di Pi)
            "--system-prompt", render_system_prompt(h.dir, h.docs_dir, h.tenant.get("CONTATTI")),
            *(["--append-system-prompt", SYSTEM_APPEND] if SYSTEM_APPEND else []),
            # Sessione persistente separata per ogni chat; dopo una chiusura si parte da una nuova
            "--session-dir", self.session_dir,
            *([] if self.load_state().get("nuova") else ["--continue"]),
        ]
        return cmd

    # --- Stato della conversazione (conversazione.json nella cartella della chat) -----------

    def load_state(self) -> dict:
        try:
            with open(self.state_file, encoding="utf-8") as f:
                state = json.load(f)
            return state if isinstance(state, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def save_state(self, state: dict) -> None:
        os.makedirs(self.session_dir, exist_ok=True)
        tmp = self.state_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.state_file)

    def _last_transcript(self) -> tuple[str, float] | None:
        """Trascrizione più recente (quella che Pi riprende con --continue) e sua modifica."""
        try:
            files = [os.path.join(self.session_dir, n) for n in os.listdir(self.session_dir) if n.endswith(".jsonl")]
            return max(((p, os.path.getmtime(p)) for p in files), key=lambda x: x[1], default=None)
        except OSError:
            return None

    def close_reason(self, now: float | None = None) -> str | None:
        """Motivo per chiudere la conversazione in corso prima del nuovo messaggio, o None."""
        state = self.load_state()
        if state.get("nuova"):
            return None  # già chiusa: la prossima risposta parte da una trascrizione nuova
        last = self._last_transcript()
        if last is None:
            return None  # nessuna conversazione da chiudere
        now = time.time() if now is None else now
        # Ultima attività: quella registrata, o la data della trascrizione (chat precedenti)
        quiet = now - float(state.get("ultima_attivita") or last[1])
        if state.get("conclusa_da") and quiet >= CLOSE_AFTER_RESULT:
            return f"risultato: {state['conclusa_da']}"
        if quiet >= CLOSE_AFTER_IDLE:
            return "inattività"
        return None

    async def close_conversation(self, reason: str) -> None:
        """Chiude la conversazione: il prossimo avvio di Pi crea una nuova trascrizione.

        Le trascrizioni restano dove sono (storia e costi nella dashboard); identità e limiti
        (identita-portale.json, e-mail, segnalazioni) sono file a parte e non cambiano."""
        if self.alive:
            self.stop()
            await self.process.wait()
        last = self._last_transcript()
        state = self.load_state()
        closures = (state.get("chiusure") or [])[-(MAX_CLOSURES_KEPT - 1):]
        closures.append({"data": _iso(time.time()), "motivo": reason,
                         "trascrizione": os.path.basename(last[0]) if last else None})
        self.save_state({"nuova": True, "chiusure": closures})
        log.info("Conversazione chiusa [chat %s] (%s): la prossima risposta parte senza la storia",
                 self.chat_id, reason)

    def _record_turn(self, result: "PiResult") -> None:
        state = self.load_state()
        state["ultima_attivita"] = time.time()
        if result.text is not None:
            state.pop("nuova", None)  # la nuova trascrizione esiste: d'ora in poi --continue
            # Conta solo l'ultima risposta: se era una domanda di chiarimento si aspetta l'inattività
            if result.concluding_tool:
                state["conclusa_da"] = result.concluding_tool
            else:
                state.pop("conclusa_da", None)
        self.save_state(state)

    async def start_process(self):
        """Avvia Pi in modalità RPC persistente se non è già attivo."""
        if self.alive:
            return
        os.makedirs(self.session_dir, exist_ok=True)
        cmd = self.build_command()
        self.started_with = self.harness.fingerprint()
        log.info("COMMAND [chat %s]: %s", self.chat_id, shlex.join(cmd))
        self.process = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=self.harness.docs_dir,
            env=self.harness.env(self.session_dir, self.chat_id),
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
            reason = self.close_reason()
            if reason:
                await self.close_conversation(reason)
            if self.alive and self.started_with != self.harness.fingerprint():
                log.info("Impostazioni cambiate: riavvio Pi della chat %s", self.chat_id)
                self.stop()
                await self.process.wait()
            await self.start_process()

            request_id = uuid.uuid4().hex
            log.info("PROMPT SENT [chat %s, %s]: %r", self.chat_id, request_id, prompt)
            await self._send({"id": request_id, "type": "prompt", "message": prompt})

            try:
                result = await asyncio.wait_for(self._read_until_done(request_id), self.harness.timeout)
            except asyncio.TimeoutError:
                # Lo stream è in uno stato indefinito: meglio riavviare Pi al prossimo messaggio
                log.error("Timeout (%ss) in attesa di Pi: termino il processo", self.harness.timeout)
                self.stop()
                result = PiResult(error=f"timeout dopo {self.harness.timeout:.0f} s")
            finally:
                self.last_used = time.monotonic()
            try:
                self._record_turn(result)
            except OSError as e:
                log.warning("Stato della conversazione non salvato [chat %s]: %s", self.chat_id, e)
            return result

    async def _read_until_done(self, request_id: str) -> PiResult:
        """Legge gli eventi JSONL di Pi fino ad agent_end e restituisce l'esito."""
        tools: list[str] = []
        concluding: str | None = None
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
                if not event.get("isError") and event.get("toolName") in CONCLUDING_TOOLS:
                    concluding = event.get("toolName")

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
                    text=response, model=last.get("model"), tools=tools, concluding_tool=concluding,
                    tokens_in=usage.get("input"), tokens_out=usage.get("output"),
                    cost=usage.get("cost", {}).get("total"),
                )


class UnknownTenant(LookupError):
    """Amministratore inesistente o disattivato."""


class SessionPool:
    """Una PiSession per chat di ogni amministratore; chiude i processi inattivi e limita quelli attivi."""

    def __init__(self, registry: Registry):
        self.registry = registry
        self.sessions: dict[tuple[int, str], PiSession] = {}

    def _session(self, user_id: int, chat_id: str) -> PiSession:
        tenant = self.registry.get(user_id)
        if tenant is None:
            raise UnknownTenant(f"amministratore {user_id} inesistente o disattivato")
        harness = Harness(tenant, SISTEMA.load(self.registry.system))
        session = self.sessions.get((tenant.id, str(chat_id)))
        if session is None:
            session = self.sessions[tenant.id, str(chat_id)] = PiSession(chat_id, harness)
        session.harness = harness
        return session

    def get(self, user_id: int, chat_id: int | str) -> PiSession:
        session = self._session(user_id, chat_id)
        # Troppi processi attivi: chiudi quelli inattivi da più tempo (la sessione resta su disco)
        alive = sorted((s for s in self.sessions.values() if s.alive and not s.lock.locked()
                        and s is not session), key=lambda s: s.last_used)
        while len(alive) >= PI_MAX_PROCESSES:
            victim = alive.pop(0)
            log.info("Troppi processi Pi: chiudo quello della chat %s", victim.chat_id)
            victim.stop()
        return session

    @contextlib.asynccontextmanager
    async def exclusive(self, user_id: int, chat_id: str, timeout: float = 30):
        """Ferma il processo Pi della chat e impedisce di riavviarlo finché il blocco è tenuto.

        Serve a cancellare identità o trascrizione: Pi le tiene in memoria e le riscriverebbe.
        Attende la fine di una risposta in corso; dopo `timeout` secondi solleva TimeoutError.
        """
        session = self._session(user_id, chat_id)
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
