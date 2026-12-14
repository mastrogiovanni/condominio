"""Core: preleva i messaggi dalla coda, li fa elaborare a Pi e mette in coda le risposte.

    condominio.in.<source> ──► Core ──► condominio.out.<source>
                                │
                           PostgreSQL (registro dei messaggi: un id, una sola elaborazione)

Garanzie (vedi bus.py per la coda):
- un messaggio esce dalla coda in ingresso solo dopo che la sua risposta è salvata nel database
  E pubblicata nella coda in uscita: un crash in qualunque punto lo fa riconsegnare;
- un messaggio è "elaborato" quando la risposta è nel database: se riconsegnato, non torna a Pi,
  si ripubblica la risposta salvata (JetStream scarta l'eventuale doppione nella coda in uscita);
- un messaggio interrotto a metà (crash del core durante la risposta di Pi) non ha ancora una
  risposta: viene elaborato di nuovo, fino a CORE_MAX_ATTEMPTS volte.
"""
import asyncio
import json
import logging
import os
import re
import signal

from condominio.config import database_url, setup_logging, watch_database

setup_logging()

from condominio import dashboard  # noqa: E402
from condominio import documenti_redis  # noqa: E402
from condominio import pi_harness  # noqa: E402
from condominio import trascrizioni  # noqa: E402
from condominio.bus import IN_PREFIX, IN_STREAM, MAX_PENDING, SOURCES, Bus, Inbound, Outbound, consume  # noqa: E402
from condominio.pi_harness import PiResult, SessionPool  # noqa: E402
from condominio.security import MAX_MESSAGE_CHARS, OutputFilter, RateLimiter, sanitize_input  # noqa: E402
from condominio.store import FINAL, Store  # noqa: E402
from condominio.tenants import Registry  # noqa: E402

log = logging.getLogger("condominio.core")

DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "8088"))
CONCURRENCY = int(os.getenv("CORE_CONCURRENCY", str(pi_harness.PI_MAX_PROCESSES)))
MAX_ATTEMPTS = int(os.getenv("CORE_MAX_ATTEMPTS", "5"))
FINISH_RETRIES = 10           # tentativi di salvare una risposta già calcolata prima di arrendersi
MAX_STORED_TEXT = 4000        # i messaggi rifiutati perché troppo lunghi possono essere enormi
# chat_id arriva dalla coda e diventa il nome della cartella della sessione Pi
CHAT_ID_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}$")

# --- Messaggi all'utente -------------------------------------------------------
WAIT_MESSAGE_DELAY = float(os.getenv("WAIT_MESSAGE_DELAY", "300"))  # 5 minuti
WAIT_MESSAGE = os.getenv(
    "WAIT_MESSAGE",
    "Grazie per la tua domanda! Ci stiamo lavorando, ti rispondiamo tra pochi istanti. ⏳",
)
ERROR_MESSAGE = ("Mi dispiace, in questo momento non riesco a rispondere. "
                 "Riprova tra qualche minuto o contatta l'amministratore.")
MSG_NOT_ALLOWED = "Questo servizio è riservato ai condomini. Per l'accesso contatta l'amministratore."
MSG_RATE_LIMIT = "Stai inviando molti messaggi: attendi un momento prima di scrivere di nuovo, per favore."
MSG_TOO_LONG = "Il messaggio è troppo lungo: prova a riassumere la domanda in poche righe."


class InvalidMessage(ValueError):
    """Messaggio illeggibile: riprovare non servirebbe, va scartato."""


class Core:
    def __init__(self, store: Store, bus: Bus, pool: SessionPool, rate_limiter: RateLimiter,
                 output_filter: OutputFilter, registry: Registry):
        self.registry = registry
        self.store = store
        self.bus = bus
        self.pool = pool
        self.rate_limiter = rate_limiter
        self.output_filter = output_filter
        self.inflight: set[str] = set()

    # --- Coda ------------------------------------------------------------------

    async def handle(self, msg):
        """Gestisce un messaggio prelevato dalla coda. Se termina senza eccezioni il messaggio è
        confermato (ack); un'eccezione lo rimette in coda (vedi bus.consume)."""
        try:
            inbound = decode(msg.data)
        except InvalidMessage as e:
            log.error("Messaggio scartato perché non valido (%s): %r", e, msg.data[:300])
            return
        if inbound.id in self.inflight:  # riconsegna mentre la prima copia è ancora con Pi
            raise RuntimeError(f"messaggio {inbound.id} già in elaborazione")
        self.inflight.add(inbound.id)
        try:
            reply = await self.process(inbound, attempt=msg.metadata.num_delivered)
        finally:
            self.inflight.discard(inbound.id)
        if reply:
            await self.bus.publish_outbound(Outbound.answer(inbound, reply))
            log.info("REPLY QUEUED: %s -> %s", inbound.id, inbound.reply_to)

    async def on_receipt(self, receipt: dict):
        try:
            await self.store.delivery(str(receipt["id"]), receipt.get("error"))
        except Exception as e:  # noqa: BLE001 - solo informativo
            log.warning("Esito della consegna non salvato: %s", e)

    # --- Elaborazione --------------------------------------------------------------

    async def process(self, m: Inbound, attempt: int = 1) -> str | None:
        """Controlli, Pi, filtro dell'output, archivio. Restituisce il testo da inviare (o None)."""
        tenant = self.registry.get(m.user_id)
        if tenant is not None:
            m.user_id = tenant.id  # i messaggi in coda da una versione precedente non ce l'hanno
        who = dict(user_id=tenant.id if tenant else None, msg_id=m.id, reply_to=m.reply_to, channel=m.source, chat_id=m.chat_id,
                   sender=m.sender, sender_name=m.sender_name)

        row = await self.store.get(m.id)
        if row is not None and row["status"] in FINAL:
            log.info("Messaggio %s già elaborato (%s): ripubblico la risposta salvata", m.id, row["status"])
            return row["reply"]

        # 1. Controllo accessi (deciso dal bot, che conosce le regole del suo canale). Il testo dei
        #    non autorizzati non arriva nemmeno in coda: su WhatsApp potrebbero essere contatti personali.
        if not m.allowed:
            log.warning("BLOCKED (accesso negato): %s chat_id=%s sender=%s", m.source, m.chat_id, m.sender)
            reply = MSG_NOT_ALLOWED if m.notify_blocked else None
            return (await self.store.record(**who, text=None, status="blocked", reply=reply))["reply"]

        if tenant is None:  # eliminato o disattivato dopo la ricezione: il testo non si conserva
            log.warning("BLOCKED (amministratore %s inesistente o disattivato): chat_id=%s", m.user_id, m.chat_id)
            return (await self.store.record(**who, text=None, status="blocked", reply=None))["reply"]

        text = m.text or ""
        log.info("MESSAGE RECEIVED: %s user_id=%s chat_id=%s sender=%s (%s) mode=%s: %r", m.id, tenant.id, m.chat_id,
                 m.sender, m.sender_name, m.mode, text)
        stored_text = text[:MAX_STORED_TEXT]

        # Solo archivio (WhatsApp in coesistenza): risponde l'amministratore dal telefono, il bot tace
        if m.mode in ("record", "echo"):
            await asyncio.to_thread(trascrizioni.append_manual, trascrizioni.sessions_dir(tenant.id), m.chat_id, {
                "id": m.id, "role": "admin" if m.mode == "echo" else "user", "text": stored_text,
                "timestamp": m.received_at})
            await self.store.record(**who, text=stored_text, status="manual" if m.mode == "echo" else "paused")
            return None

        # 2. Limite di frequenza: solo alla prima consegna, una riconsegna non è un nuovo messaggio
        if row is None:
            reason = self.rate_limiter.check((tenant.id, m.sender or m.chat_id))
            if reason:
                log.warning("BLOCKED (%s): chat_id=%s sender=%s", reason, m.chat_id, m.sender)
                saved = await self.store.record(**who, text=stored_text, status="rate_limited",
                                                reply=MSG_RATE_LIMIT, error=reason)
                return saved["reply"]

        # 3. Validazione input
        prompt, reason = sanitize_input(text, int(self.registry.system.get("MAX_MESSAGE_CHARS") or MAX_MESSAGE_CHARS))
        if reason:
            log.warning("BLOCKED (%s): chat_id=%s sender=%s", reason, m.chat_id, m.sender)
            too_long = reason == "messaggio troppo lungo"
            saved = await self.store.record(**who, text=stored_text, status="rejected",
                                            reply=MSG_TOO_LONG if too_long else None, error=reason)
            return saved["reply"]

        if row is None:
            row = await self.store.record(**who, text=stored_text, status="processing")
            if row["status"] in FINAL:  # registrato nel frattempo da un'altra copia
                return row["reply"]
        else:
            log.warning("Messaggio %s interrotto durante l'elaborazione: nuovo tentativo (%s)", m.id, attempt)
            await self.store.retry(m.id, attempt)

        if attempt > MAX_ATTEMPTS:
            log.error("Messaggio %s: %s tentativi falliti, rinuncio", m.id, attempt - 1)
            await self._finish(m.id, status="error", reply=ERROR_MESSAGE,
                               error=f"elaborazione interrotta {attempt - 1} volte")
            return ERROR_MESSAGE

        # 4. Pi, nella sessione isolata di questa chat
        await self.bus.event(m, "typing")
        pi_task = asyncio.create_task(self.pool.get(tenant.id, m.chat_id).send_message(prompt))
        done, _ = await asyncio.wait({pi_task}, timeout=WAIT_MESSAGE_DELAY)
        if not done:  # la risposta tarda: avvisa l'utente (una sola volta)
            log.info("WAIT MESSAGE: chat_id=%s", m.chat_id)
            await self.bus.event(m, "wait", WAIT_MESSAGE)
        try:
            result = await pi_task
        except Exception as e:
            log.exception("Errore durante la comunicazione con Pi")
            result = PiResult(error=str(e))

        # 5. Filtro output: i dettagli degli errori restano nei log e nel database, mai all'utente
        if result.text:
            reply, status, error = self.output_filter.apply(result.text), "answered", None
        else:
            reply, status, error = ERROR_MESSAGE, "error", self.output_filter.apply(result.error or "risposta vuota")

        await self._finish(m.id, status=status, reply=reply, error=error, model=result.model,
                           tools=result.tools, tokens_in=result.tokens_in, tokens_out=result.tokens_out,
                           cost=result.cost)
        log.info("REPLY READY: %s chat_id=%s: %r", m.id, m.chat_id, reply)
        return reply

    async def _finish(self, msg_id: str, **fields):
        """Salvare la risposta è ciò che rende il messaggio "elaborato": se il database è
        momentaneamente giù si insiste, per non dover chiedere di nuovo a Pi."""
        for attempt in range(1, FINISH_RETRIES + 1):
            try:
                await self.store.finish(msg_id, **fields)
                return
            except Exception as e:  # noqa: BLE001
                if attempt == FINISH_RETRIES:
                    raise
                log.warning("Risposta di %s non salvata (%s): riprovo", msg_id, e)
                await asyncio.sleep(min(2 * attempt, 15))


def decode(data: bytes) -> Inbound:
    try:
        m = Inbound.from_bytes(data)
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as e:  # JSONDecodeError è un ValueError
        raise InvalidMessage(str(e)) from e
    if not CHAT_ID_RE.match(m.chat_id) or m.chat_id in (".", ".."):
        raise InvalidMessage(f"chat_id non valido: {m.chat_id!r}")
    if m.mode not in ("reply", "record", "echo"):
        raise InvalidMessage(f"mode non valido: {m.mode!r}")
    if m.allowed and not isinstance(m.text, str):
        raise InvalidMessage("testo mancante")
    return m


async def dashboard_status(bus: Bus, store: Store, registry: Registry, user_id: int) -> dict:
    """Stato dei canali di un amministratore: lo pubblicano i bot nel bucket KV (scade se un bot si ferma).
    Niente QR né dettagli del collegamento comune: quelli li vede solo l'admin."""
    tenant = registry.get(user_id)
    wa = await bus.get_status("whatsapp") or {"state": "disabled"}
    tg = await bus.get_status("telegram") or {}
    web = await bus.get_status("web") or {"state": "disabled"}
    wa_on = tenant is not None and tenant.flag("WHATSAPP_ENABLED")
    line = (wa.get("lines") or {}).get(registry.whatsapp_line(tenant)) if registry.whatsapp_has_lines else wa
    line = line or {"state": wa.get("state")}
    bots = tg.get("bots") or {}
    bot = (bots.get(str(user_id)) or bots.get("0") or {"state": "disabled"}) \
        if tenant is not None and tenant.flag("TELEGRAM_ENABLED") else {"state": "disabled"}
    return {
        "state": line.get("state") if wa_on else "disabled", "me": line.get("me") if wa_on else None,
        "verified_name": line.get("verified_name") if wa_on else None,
        "allowlist_configured": wa_on and bool(tenant.get("WHATSAPP_ALLOWED_SENDERS")),
        "linea": line.get("me"),  # il numero a cui scrivere, anche prima di attivare WhatsApp
        "telegram": {"state": bot.get("state"), "username": bot.get("username")},
        "web": {"state": web.get("state") if tenant is not None and tenant.flag("WEBCHAT_ENABLED") else "disabled"},
        "database": store.pool is not None,
    }


async def adopt_legacy(store: Store, registry: Registry, archive) -> None:
    """Dati precedenti al multi-amministratore: passano a chi l'admin ha indicato. Ripetibile."""
    owner = registry.legacy_owner
    if owner is None or owner not in registry.tenants:
        return
    try:
        sessions = await asyncio.to_thread(pi_harness.adopt_legacy_sessions, owner)
        messages = await store.adopt(owner)
        docs = await documenti_redis.adopt(archive, owner) if archive is not None else 0
        if sessions or messages or docs:
            log.info("Dati precedenti assegnati all'amministratore %s: %s chat, %s messaggi, %s documenti",
                     owner, sessions, messages, docs)
    except Exception:
        log.exception("Assegnazione dei dati precedenti non completata: si riprova alla prossima modifica")


async def run():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    store, bus, registry = Store(), Bus("core"), Registry()
    url = database_url()
    await registry.connect(url)
    await store.connect(url)
    await bus.connect()
    pool = SessionPool(registry)
    core = Core(store, bus, pool, RateLimiter(lambda: registry.system),
                OutputFilter(pi_harness.PROJECT_DIR, lambda: registry.secrets), registry)
    redis_client = documenti_redis.client_from_env()
    await adopt_legacy(store, registry, redis_client)
    registry.on_change.append(lambda: adopt_legacy(store, registry, redis_client))

    reaper = asyncio.create_task(pool.reap_idle())
    watcher = asyncio.create_task(watch_database(stop))
    web_runner = await dashboard.start(
        dashboard.Dashboard(registry, pool, lambda user_id: dashboard_status(bus, store, registry, user_id),
                            redis_client), DASHBOARD_PORT)
    await bus.subscribe_receipts(core.on_receipt)
    sub = await bus.pull(IN_STREAM, f"{IN_PREFIX}.*", durable="core", max_ack_pending=MAX_PENDING)
    log.info("🤖 Core avviato (modello: %s, documenti: %s, amministratori attivi: %s, canali: %s, "
             "elaborazioni parallele: %s)", registry.system.get("PI_MODEL") or "default di Pi", pi_harness.DOCS_ROOT,
             len(registry.active()), ", ".join(SOURCES), CONCURRENCY)
    try:
        await consume(sub, core.handle, stop=stop, concurrency=CONCURRENCY)
    finally:
        log.info("Arresto in corso: i messaggi non completati restano in coda")
        reaper.cancel()
        watcher.cancel()
        await web_runner.cleanup()
        await bus.close()
        # Attende la fine dei sottoprocessi: chiudere il loop prima produce "Event loop is closed"
        await pool.close()
        await registry.close()
        await store.close()


def main():
    asyncio.run(run())


if __name__ == "__main__":
    main()
