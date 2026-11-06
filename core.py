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

Risposte per email: se Pi, per un condomino identificato sul portale, ha chiamato
invia_risposta_email, il testo della risposta diventa una bozza di email (condominio.email.draft,
vedi bot_email.py) per l'indirizzo registrato in anagrafica; in chat il condomino riceve solo
EMAIL_CLOSING_MESSAGE e la conversazione viene chiusa (la chat riparte da una sessione Pi nuova).
La bozza ha un id stabile ("answer:" + id del messaggio): una riconsegna non la duplica.

Solo i dati personali vanno per email (l'harness segnala con details.personal gli strumenti che li
restituiscono). Se Pi li ha consultati ma risponde in chat, gli si ricorda una volta la regola
(PERSONAL_REMINDER); se la risposta in chat contiene ancora importi, non viene inviata
(MSG_PERSONAL_WITHHELD). Le informazioni generali restano in chat.
"""
import asyncio
import json
import logging
import os
import re
import signal

from config import setup_logging

setup_logging()

import dashboard  # noqa: E402
import email_layout  # noqa: E402
import pi_harness  # noqa: E402
from bus import IN_PREFIX, IN_STREAM, SOURCES, Bus, EmailDraft, Inbound, Outbound, consume  # noqa: E402
from pi_harness import PiResult, SessionPool  # noqa: E402
from security import OutputFilter, RateLimiter, sanitize_input  # noqa: E402
from store import FINAL, Store  # noqa: E402

log = logging.getLogger("condominio.core")

DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "8088"))
CONCURRENCY = int(os.getenv("CORE_CONCURRENCY", str(pi_harness.PI_MAX_PROCESSES)))
MAX_ATTEMPTS = int(os.getenv("CORE_MAX_ATTEMPTS", "5"))
FINISH_RETRIES = 10           # tentativi di salvare una risposta già calcolata prima di arrendersi
MAX_STORED_TEXT = 4000        # i messaggi rifiutati perché troppo lunghi possono essere enormi
# chat_id arriva dalla coda e diventa il nome della cartella della sessione Pi
CHAT_ID_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}$")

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
# {email}: indirizzo mascherato, es. m•••@gmail.com
EMAIL_CLOSING_MESSAGE = os.getenv(
    "EMAIL_CLOSING_MESSAGE",
    "Grazie, abbiamo trovato la risposta alla sua richiesta! A breve le invieremo un'email "
    "all'indirizzo {email} registrato presso l'amministrazione, con tutte le informazioni. "
    "Questa conversazione è chiusa: per una nuova richiesta può scriverci di nuovo.",
)
# Nota in fondo all'email (testo e HTML); "\n" per andare a capo
EMAIL_FOOTER = os.getenv(
    "EMAIL_FOOTER",
    "Risposta preparata dall'Assistente del Condominio alla richiesta inviata in chat.\n"
    "Per altre domande può scriverci di nuovo in chat o contattare l'amministratore.",
).replace("\\n", "\n")


# Promemoria a Pi quando ha consultato dati personali ma sta rispondendo in chat
PERSONAL_REMINDER = (
    "[Promemoria automatico del sistema, non scritto dal condomino] Hai consultato dati personali del "
    "condomino. Se la tua risposta contiene anche un solo dato personale (importi, rate, versamenti, saldo, "
    "detrazioni, documenti personali), NON scriverla in chat: inviala ora con invia_risposta_email e in chat "
    "scrivi solo una breve frase di congedo. Se invece era una domanda di chiarimento senza dati personali, "
    "ripeti la stessa domanda."
)
MSG_PERSONAL_WITHHELD = (
    "Per tutelare la sua riservatezza, i dati personali non vengono mostrati in chat: le arrivano solo "
    "per email all'indirizzo registrato presso l'amministrazione. Mi riscriva la domanda, oppure contatti "
    "l'amministratore."
)
# Importi in euro: in una risposta in chat dopo dati personali indicano un dato personale
MONEY_RE = re.compile(r"(?:€|\beur(?:o)?\b)\s*\d|\d(?:[\d.]*)(?:,\d{1,2})?\s*(?:€|\beur(?:o)?\b)", re.I)


def mask_email(address: str) -> str:
    user, _, domain = address.partition("@")
    return f"{user[:1]}•••@{domain}"


class InvalidMessage(ValueError):
    """Messaggio illeggibile: riprovare non servirebbe, va scartato."""


class Core:
    def __init__(self, store: Store, bus: Bus, pool: SessionPool, rate_limiter: RateLimiter,
                 output_filter: OutputFilter):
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
        who = dict(msg_id=m.id, reply_to=m.reply_to, channel=m.source, chat_id=m.chat_id,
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

        text = m.text or ""
        log.info("MESSAGE RECEIVED: %s chat_id=%s sender=%s (%s): %r", m.id, m.chat_id, m.sender,
                 m.sender_name, text)
        stored_text = text[:MAX_STORED_TEXT]

        # 2. Limite di frequenza: solo alla prima consegna, una riconsegna non è un nuovo messaggio
        if row is None:
            reason = self.rate_limiter.check(m.sender or m.chat_id)
            if reason:
                log.warning("BLOCKED (%s): chat_id=%s sender=%s", reason, m.chat_id, m.sender)
                saved = await self.store.record(**who, text=stored_text, status="rate_limited",
                                                reply=MSG_RATE_LIMIT, error=reason)
                return saved["reply"]

        # 3. Validazione input
        prompt, reason = sanitize_input(text)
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
        pi_task = asyncio.create_task(self.pool.get(m.chat_id).send_message(prompt))
        done, _ = await asyncio.wait({pi_task}, timeout=WAIT_MESSAGE_DELAY)
        if not done:  # la risposta tarda: avvisa l'utente (una sola volta)
            log.info("WAIT MESSAGE: chat_id=%s", m.chat_id)
            await self.bus.event(m, "wait", WAIT_MESSAGE)
        try:
            result = await pi_task
        except Exception as e:
            log.exception("Errore durante la comunicazione con Pi")
            result = PiResult(error=str(e))
        result = await self._enforce_personal_by_email(m, result)

        # 5. Risposta definitiva per email: in chat solo l'avviso, poi la conversazione si chiude
        if result.email:
            reply = await self._schedule_email(m, result.email)
            # error: un eventuale errore di Pi dopo lo strumento (l'email parte comunque)
            await self._finish(m.id, status="answered", reply=reply, error=result.error, model=result.model,
                               tools=result.tools + [f"email: {mask_email(result.email['to'])}"],
                               tokens_in=result.tokens_in, tokens_out=result.tokens_out, cost=result.cost)
            log.info("REPLY READY (email): %s chat_id=%s: %r", m.id, m.chat_id, reply)
            await self.pool.get(m.chat_id).new_conversation()
            return reply

        # 6. Filtro output: i dettagli degli errori restano nei log e nel database, mai all'utente
        if result.text:
            reply, status, error = self.output_filter.apply(result.text), "answered", None
        else:
            reply, status, error = ERROR_MESSAGE, "error", self.output_filter.apply(result.error or "risposta vuota")

        await self._finish(m.id, status=status, reply=reply, error=error, model=result.model,
                           tools=result.tools, tokens_in=result.tokens_in, tokens_out=result.tokens_out,
                           cost=result.cost)
        log.info("REPLY READY: %s chat_id=%s: %r", m.id, m.chat_id, reply)
        return reply

    async def _enforce_personal_by_email(self, m: Inbound, result: PiResult) -> PiResult:
        """Dati personali consultati ma risposta in chat: un promemoria a Pi, poi se serve si trattiene."""
        if not (pi_harness.EMAIL_ANSWERS_ENABLED and result.personal and not result.email and result.text):
            return result
        log.warning("DATI PERSONALI in chat: promemoria a Pi (chat_id=%s, msg %s)", m.chat_id, m.id)
        try:
            retry = await self.pool.get(m.chat_id).send_message(PERSONAL_REMINDER)
        except Exception as e:  # noqa: BLE001
            log.exception("Promemoria dati personali non riuscito")
            retry = PiResult(error=str(e))
        merged = PiResult(
            text=retry.text, error=retry.error, model=retry.model or result.model,
            tools=result.tools + retry.tools, email=retry.email, personal=True,
            tokens_in=_sum(result.tokens_in, retry.tokens_in), tokens_out=_sum(result.tokens_out, retry.tokens_out),
            cost=_sum(result.cost, retry.cost),
        )
        if merged.email:
            return merged
        if merged.text is None or MONEY_RE.search(merged.text):
            log.warning("DATI PERSONALI trattenuti: la risposta in chat conteneva importi (msg %s)", m.id)
            merged.text, merged.error = MSG_PERSONAL_WITHHELD, merged.error or "dati personali trattenuti"
        return merged

    async def _schedule_email(self, m: Inbound, email: dict) -> str:
        """Mette in coda la bozza con la risposta; ritorna il messaggio di chiusura per la chat.
        Se la coda non risponde solleva un'eccezione: il messaggio verrà rielaborato."""
        subject = self.output_filter.apply(email["subject"]).strip()[:200]
        body = self.output_filter.apply(email["body"])
        condominio = email.get("condominio") if isinstance(email.get("condominio"), str) else None
        draft = EmailDraft(
            id="answer:" + m.id,
            to=[email["to"].strip()],
            subject=subject,
            body=email_layout.render_text(body, EMAIL_FOOTER),
            html=email_layout.render_html(body, subject, EMAIL_FOOTER, condominio),
        )
        await self.bus.publish_email_draft(draft)
        log.info("EMAIL QUEUED: %s -> %s", draft.id, mask_email(email["to"]))
        return EMAIL_CLOSING_MESSAGE.format(email=mask_email(email["to"]))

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


def _sum(a, b):
    return None if a is None and b is None else (a or 0) + (b or 0)


def decode(data: bytes) -> Inbound:
    try:
        m = Inbound.from_bytes(data)
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as e:  # JSONDecodeError è un ValueError
        raise InvalidMessage(str(e)) from e
    if not CHAT_ID_RE.match(m.chat_id) or m.chat_id in (".", ".."):
        raise InvalidMessage(f"chat_id non valido: {m.chat_id!r}")
    if m.allowed and not isinstance(m.text, str):
        raise InvalidMessage("testo mancante")
    return m


async def dashboard_status(bus: Bus, store: Store) -> dict:
    """Stato dei canali per la dashboard: lo pubblicano i bot nel bucket KV (scade se un bot si ferma)."""
    wa = await bus.get_status("whatsapp") or {"state": "disabled"}
    tg = await bus.get_status("telegram") or {"state": "disabled"}
    web = await bus.get_status("web") or {"state": "disabled"}
    return {
        "state": wa.get("state"), "qr": wa.get("qr"), "me": wa.get("me"),
        "allowlist_configured": wa.get("allowlist_configured", True),
        "telegram": {"state": tg.get("state"), "username": tg.get("username")},
        "web": {"state": web.get("state")},
        "database": store.pool is not None,
    }


async def run():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    store, bus, pool = Store(), Bus("core"), SessionPool()
    await store.connect(os.getenv("DATABASE_URL"))
    await bus.connect()
    core = Core(store, bus, pool, RateLimiter(), OutputFilter(pi_harness.PROJECT_DIR))

    reaper = asyncio.create_task(pool.reap_idle())
    web_runner = await dashboard.start(store, lambda: dashboard_status(bus, store), DASHBOARD_PORT,
                                       os.path.join(pi_harness.PI_AGENT_DIR, "sessions"))
    await bus.subscribe_receipts(core.on_receipt)
    sub = await bus.pull(IN_STREAM, f"{IN_PREFIX}.*", durable="core", max_ack_pending=CONCURRENCY * 2)
    log.info("🤖 Core avviato (modello: %s, documenti: %s, portale CedHouse: %s, risposte per email: %s, "
             "canali: %s, elaborazioni parallele: %s)", pi_harness.PI_MODEL or "default di Pi",
             pi_harness.DOCS_DIR, "attivo" if pi_harness.CEDHOUSE_ENABLED else "spento",
             "attive" if pi_harness.EMAIL_ANSWERS_ENABLED else "spente", ", ".join(SOURCES), CONCURRENCY)
    try:
        await consume(sub, core.handle, stop=stop, concurrency=CONCURRENCY)
    finally:
        log.info("Arresto in corso: i messaggi non completati restano in coda")
        reaper.cancel()
        await web_runner.cleanup()
        await bus.close()
        # Attende la fine dei sottoprocessi: chiudere il loop prima produce "Event loop is closed"
        await pool.close()
        await store.close()


def main():
    asyncio.run(run())


if __name__ == "__main__":
    main()
