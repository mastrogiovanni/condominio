"""Coda di messaggi tra i bot e il core: NATS con JetStream.

    bot ──► condominio.in.<source>   (stream CONDOMINIO_IN,  consumatore durevole "core")
    core ─► condominio.out.<source>  (stream CONDOMINIO_OUT, un consumatore durevole per bot)

Entrambi gli stream sono code di lavoro su disco: un messaggio resta finché il consumatore non lo
conferma (ack). Chi pubblica attende la conferma di JetStream (PubAck) prima di considerare il
messaggio al sicuro, e ogni messaggio porta un id stabile (header Nats-Msg-Id): se lo stesso
messaggio viene pubblicato due volte, per esempio dopo un riavvio, JetStream scarta il doppione.

Fuori dagli stream, senza garanzie perché non servono:
  condominio.event.<source>  "sta scrivendo" e avviso di attesa
  condominio.receipt         esito della consegna, mostrato nella dashboard
  bucket KV condominio_status  stato dei canali (QR di WhatsApp, utente Telegram...) per la dashboard

Bozze di e-mail (servizio bot_email.py, comando draft_email.py):
  condominio.email.draft     (stream CONDOMINIO_EMAIL, consumatore durevole "email")
  condominio.email_result    esito del salvataggio della bozza, senza garanzie
"""
import asyncio
import json
import logging
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from typing import Awaitable, Callable

import nats
from nats.errors import TimeoutError as NatsTimeoutError
from nats.js.api import (
    AckPolicy, ConsumerConfig, DeliverPolicy, KeyValueConfig, RetentionPolicy, StorageType, StreamConfig,
)
from nats.js.errors import BadRequestError, BucketNotFoundError, KeyNotFoundError

log = logging.getLogger("condominio.bus")

NATS_URL = os.getenv("NATS_URL", "nats://localhost:4222")
SOURCES = ("telegram", "whatsapp", "web")

IN_STREAM, IN_PREFIX = "CONDOMINIO_IN", "condominio.in"
OUT_STREAM, OUT_PREFIX = "CONDOMINIO_OUT", "condominio.out"
EVENT_PREFIX = "condominio.event"
RECEIPT_SUBJECT = "condominio.receipt"
STATUS_BUCKET = "condominio_status"
EMAIL_STREAM, EMAIL_SUBJECT = "CONDOMINIO_EMAIL", "condominio.email.draft"
EMAIL_RESULT_SUBJECT = "condominio.email_result"

DUPLICATE_WINDOW = float(os.getenv("NATS_DUPLICATE_WINDOW", str(24 * 3600)))  # secondi
ACK_WAIT = 60          # senza conferma né heartbeat entro questo tempo, il messaggio torna in coda
HEARTBEAT = 20         # ogni quanto chi lavora a un messaggio segnala "ancora in corso"
STATUS_TTL = 60        # stato di un canale non aggiornato da più di così: canale spento
PUBLISH_TIMEOUT = 10
CLOSE_TIMEOUT = 5
# Messaggi in lavorazione o in attesa di un nuovo tentativo. Alto di proposito: quelli di un
# amministratore con un problema (casella o bot non raggiungibile) non devono fermare gli altri.
MAX_PENDING = 2000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Messaggi
# ---------------------------------------------------------------------------

def make_reply_to(source: str, address: str) -> str:
    """Indirizzo serializzato del destinatario: "<source>:<indirizzo nativo>".

    telegram:<chat id>   whatsapp:<jid>   web:<id della chat web>
    Il core non lo interpreta: lo restituisce tale e quale con la risposta.
    """
    if source not in SOURCES:
        raise ValueError(f"sorgente sconosciuta: {source}")
    return f"{source}:{address}"


def parse_reply_to(reply_to: str) -> tuple[str, str]:
    source, sep, address = reply_to.partition(":")
    if not sep or source not in SOURCES or not address:
        raise ValueError(f"indirizzo non valido: {reply_to!r}")
    return source, address


def _from_dict(cls, data: dict):
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in names})


@dataclass
class Inbound:
    """Messaggio di un utente, pubblicato da un bot su condominio.in.<source>.

    `id` deve essere stabile: lo stesso messaggio, ripubblicato, ha lo stesso id (deduplica).
    `chat_id` identifica la conversazione e quindi la sessione Pi; `reply_to` dove rispondere.
    """
    id: str
    reply_to: str
    chat_id: str
    text: str | None                   # None per i non autorizzati: il loro testo non va conservato
    sender: str | None = None
    sender_name: str | None = None
    user_id: int | None = None         # amministratore; 0 = non riconosciuto, None = versione precedente
    allowed: bool = True
    notify_blocked: bool = False       # ai non autorizzati si risponde con un avviso (Telegram) o si tace
    received_at: str = field(default_factory=_now)
    # "reply": il bot risponde. Senza risposta, solo per l'archivio della conversazione (WhatsApp in coesistenza):
    # "record" = scritto dal condomino mentre il bot è in pausa, "echo" = scritto dall'amministratore dal telefono
    mode: str = "reply"

    @property
    def source(self) -> str:
        return parse_reply_to(self.reply_to)[0]

    @property
    def address(self) -> str:
        return parse_reply_to(self.reply_to)[1]

    def to_bytes(self) -> bytes:
        return json.dumps(asdict(self), ensure_ascii=False).encode()

    @classmethod
    def from_bytes(cls, data: bytes) -> "Inbound":
        msg = _from_dict(cls, json.loads(data))
        parse_reply_to(msg.reply_to)  # valida
        if not msg.id or not msg.chat_id:
            raise ValueError("id o chat_id mancanti")
        return msg


@dataclass
class Outbound:
    """Risposta del core, pubblicata su condominio.out.<source>."""
    id: str                # "reply:" + id del messaggio a cui risponde
    in_reply_to: str
    reply_to: str
    chat_id: str
    text: str
    user_id: int | None = None         # amministratore per cui si risponde: dice con quale bot o numero
    created_at: str = field(default_factory=_now)

    @property
    def source(self) -> str:
        return parse_reply_to(self.reply_to)[0]

    @property
    def address(self) -> str:
        return parse_reply_to(self.reply_to)[1]

    @classmethod
    def answer(cls, inbound: Inbound, text: str) -> "Outbound":
        return cls(id="reply:" + inbound.id, in_reply_to=inbound.id, reply_to=inbound.reply_to,
                   chat_id=inbound.chat_id, text=text, user_id=inbound.user_id)

    def to_bytes(self) -> bytes:
        return json.dumps(asdict(self), ensure_ascii=False).encode()

    @classmethod
    def from_bytes(cls, data: bytes) -> "Outbound":
        msg = _from_dict(cls, json.loads(data))
        parse_reply_to(msg.reply_to)
        return msg


@dataclass
class EmailDraft:
    """Richiesta di creare una bozza di e-mail, pubblicata su condominio.email.draft.

    Il servizio e-mail la salva nella cartella Bozze della casella IMAP: non la invia.
    `id` deve essere stabile: la stessa richiesta, ripubblicata, non crea una seconda bozza.
    """
    id: str
    subject: str
    body: str
    user_id: int | None = None         # amministratore: dice in quale casella salvarla
    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)
    bcc: list[str] = field(default_factory=list)
    html: str | None = None            # alternativa HTML facoltativa al testo
    created_at: str = field(default_factory=_now)

    def validate(self) -> "EmailDraft":
        if not self.id or not isinstance(self.id, str):
            raise ValueError("id mancante")
        if self.user_id is not None and (not isinstance(self.user_id, int) or isinstance(self.user_id, bool)):
            raise ValueError("user_id non valido")
        if not isinstance(self.subject, str) or not isinstance(self.body, str):
            raise ValueError("oggetto e testo devono essere stringhe")
        if not self.subject.strip() and not self.body.strip():
            raise ValueError("bozza vuota: servono almeno oggetto o testo")
        for name in ("to", "cc", "bcc"):
            value = getattr(self, name)
            if not isinstance(value, list) or not all(isinstance(a, str) and a.strip() for a in value):
                raise ValueError(f"{name}: deve essere un elenco di indirizzi")
            if any("\r" in a or "\n" in a for a in value):
                raise ValueError(f"{name}: indirizzo non valido")
        if "\r" in self.subject or "\n" in self.subject:
            raise ValueError("oggetto su più righe")
        return self

    def to_bytes(self) -> bytes:
        return json.dumps(asdict(self), ensure_ascii=False).encode()

    @classmethod
    def from_bytes(cls, data: bytes) -> "EmailDraft":
        raw = json.loads(data)
        if not isinstance(raw, dict):
            raise ValueError("formato non valido")
        return _from_dict(cls, raw).validate()


# ---------------------------------------------------------------------------
# Connessione
# ---------------------------------------------------------------------------

def redact_url(url: str) -> str:
    """URL senza credenziali, per i log: può contenere un token."""
    return re.sub(r"//[^@/]*@", "//***@", url)


class Bus:
    def __init__(self, name: str, url: str = NATS_URL):
        self.name = name
        self.url = url
        self.nc = None
        self.js = None
        self.kv = None

    async def connect(self, retry_delay: float = 2):
        """Si collega (ritentando finché NATS non risponde) e crea stream e bucket se mancano."""
        while True:
            try:
                self.nc = await nats.connect(
                    self.url, name=f"condominio-{self.name}", max_reconnect_attempts=-1,
                    reconnect_time_wait=2, connect_timeout=5,
                    error_cb=self._on_error, disconnected_cb=self._on_disconnected,
                    reconnected_cb=self._on_reconnected,
                )
                break
            except Exception as e:  # noqa: BLE001 - qualunque errore all'avvio: si ritenta
                log.warning("NATS non raggiungibile (%s): nuovo tentativo tra %ss", e, retry_delay)
                await asyncio.sleep(retry_delay)
        self.js = self.nc.jetstream(timeout=PUBLISH_TIMEOUT)
        await self._ensure_stream(IN_STREAM, f"{IN_PREFIX}.*")
        await self._ensure_stream(OUT_STREAM, f"{OUT_PREFIX}.*")
        await self._ensure_stream(EMAIL_STREAM, EMAIL_SUBJECT)
        try:
            self.kv = await self.js.key_value(STATUS_BUCKET)
        except BucketNotFoundError:
            self.kv = await self.js.create_key_value(KeyValueConfig(
                bucket=STATUS_BUCKET, history=1, ttl=STATUS_TTL, storage=StorageType.MEMORY))
        log.info("Collegato a NATS (%s)", redact_url(self.url))

    async def _ensure_stream(self, name: str, subjects: str):
        config = StreamConfig(
            name=name, subjects=[subjects], retention=RetentionPolicy.WORK_QUEUE,
            storage=StorageType.FILE, duplicate_window=DUPLICATE_WINDOW,
        )
        try:
            await self.js.add_stream(config)
        except BadRequestError:
            await self.js.update_stream(config)  # esiste già con un'altra configurazione

    async def _on_error(self, e):
        log.warning("NATS: %s", e)

    async def _on_disconnected(self):
        if self.nc is not None and not (self.nc.is_closed or self.nc.is_draining):  # non all'arresto
            log.warning("NATS: connessione persa, riconnessione in corso")

    async def _on_reconnected(self):
        log.info("NATS: riconnesso")

    async def close(self):
        if self.nc is not None and not self.nc.is_closed:
            # drain può restare in attesa a lungo: senza limite il servizio non si fermerebbe (né ripartirebbe)
            try:
                await asyncio.wait_for(self.nc.drain(), CLOSE_TIMEOUT)
            except Exception as e:  # noqa: BLE001 - ciò che non è confermato torna in coda
                log.debug("Chiusura della coda: %r", e)
                await _quietly(self.nc.close())

    # --- Pubblicazione affidabile ------------------------------------------------

    async def publish_inbound(self, msg: Inbound):
        """Ritorna solo quando JetStream ha salvato il messaggio; altrimenti solleva un'eccezione."""
        ack = await self.js.publish(f"{IN_PREFIX}.{msg.source}", msg.to_bytes(),
                                    headers={"Nats-Msg-Id": msg.id})
        if ack.duplicate:
            log.info("Messaggio %s già in coda: doppione scartato", msg.id)

    async def publish_outbound(self, msg: Outbound):
        ack = await self.js.publish(f"{OUT_PREFIX}.{msg.source}", msg.to_bytes(),
                                    headers={"Nats-Msg-Id": msg.id})
        if ack.duplicate:
            log.info("Risposta %s già in coda: doppione scartato", msg.id)

    async def publish_email_draft(self, draft: EmailDraft):
        ack = await self.js.publish(EMAIL_SUBJECT, draft.validate().to_bytes(),
                                    headers={"Nats-Msg-Id": f"email:{draft.user_id}:{draft.id}"})
        if ack.duplicate:
            log.info("Bozza %s già in coda: doppione scartato", draft.id)
        return ack

    # --- Messaggi senza garanzie -------------------------------------------------

    async def _publish_best_effort(self, subject: str, data: dict):
        try:
            await self.nc.publish(subject, json.dumps(data, ensure_ascii=False).encode())
        except Exception as e:  # noqa: BLE001 - mai bloccare il lavoro per un avviso
            log.debug("Pubblicazione su %s non riuscita: %s", subject, e)

    async def event(self, inbound: Inbound, kind: str, text: str | None = None):
        """kind: "typing" oppure "wait" (con il testo dell'avviso)."""
        await self._publish_best_effort(f"{EVENT_PREFIX}.{inbound.source}", {
            "type": kind, "reply_to": inbound.reply_to, "chat_id": inbound.chat_id,
            "in_reply_to": inbound.id, "text": text, "user_id": inbound.user_id,
        })

    async def receipt(self, out: Outbound, error: str | None = None):
        await self._publish_best_effort(RECEIPT_SUBJECT, {"id": out.in_reply_to, "ok": error is None,
                                                          "error": error})

    async def email_result(self, draft_id: str, error: str | None = None, folder: str | None = None,
                           existing: bool = False, retrying: bool = False):
        await self._publish_best_effort(EMAIL_RESULT_SUBJECT, {
            "id": draft_id, "ok": error is None, "error": error, "folder": folder, "existing": existing,
            "retrying": retrying})

    async def subscribe_events(self, source: str, handler: Callable[[dict], Awaitable[None]]):
        async def cb(msg):
            try:
                await handler(json.loads(msg.data))
            except Exception:
                log.exception("Errore nella gestione di un evento")
        return await self.nc.subscribe(f"{EVENT_PREFIX}.{source}", cb=cb)

    async def subscribe_receipts(self, handler: Callable[[dict], Awaitable[None]]):
        async def cb(msg):
            try:
                await handler(json.loads(msg.data))
            except Exception:
                log.exception("Errore nella gestione di una ricevuta di consegna")
        return await self.nc.subscribe(RECEIPT_SUBJECT, cb=cb)

    # --- Stato dei canali ----------------------------------------------------------

    async def put_status(self, source: str, status: dict):
        try:
            await self.kv.put(source, json.dumps({**status, "updated": time.time()}).encode())
        except Exception as e:  # noqa: BLE001
            log.debug("Stato non pubblicato: %s", e)

    async def get_status(self, source: str) -> dict | None:
        try:
            entry = await self.kv.get(source)
        except KeyNotFoundError:
            return None
        except Exception as e:  # noqa: BLE001
            log.debug("Stato di %s non leggibile: %s", source, e)
            return None
        return json.loads(entry.value) if entry.value else None

    # --- Consumo affidabile ---------------------------------------------------------

    async def pull(self, stream: str, subject: str, durable: str, max_ack_pending: int):
        config = ConsumerConfig(
            name=durable, durable_name=durable, ack_policy=AckPolicy.EXPLICIT, ack_wait=ACK_WAIT, max_deliver=-1,
            max_ack_pending=max_ack_pending, deliver_policy=DeliverPolicy.ALL, filter_subject=subject,
        )
        # Crea o aggiorna: pull_subscribe da solo lascerebbe i limiti di una versione precedente
        await self.js.add_consumer(stream, config=config)
        return await self.js.pull_subscribe(subject, durable=durable, stream=stream, config=config)


def retry_delay(attempt: int) -> float:
    """Attesa prima del nuovo tentativo: 5 s, 10 s, 20 s... fino a 5 minuti."""
    return min(5 * 2 ** max(attempt - 1, 0), 300)


async def consume(sub, handler: Callable[[object], Awaitable[None]], *, stop: asyncio.Event,
                  concurrency: int = 1, ready: Callable[[], bool] | None = None):
    """Preleva i messaggi uno alla volta e li passa a `handler` (fino a `concurrency` insieme).

    - handler termina normalmente: ack, il messaggio esce dalla coda;
    - handler solleva un'eccezione: nak con attesa crescente, il messaggio verrà riconsegnato;
    - durante il lavoro: heartbeat (in_progress), così un'elaborazione lunga non scade;
    - arresto o crash a metà: nessun ack, JetStream riconsegna il messaggio.
    `ready`, se indicato, sospende il prelievo finché è falso (es. WhatsApp scollegato).
    """
    slots = asyncio.Semaphore(concurrency)
    tasks: set[asyncio.Task] = set()

    async def work(msg):
        beat = asyncio.create_task(_heartbeat(msg))
        try:
            await handler(msg)
        except asyncio.CancelledError:
            await _quietly(msg.nak())  # arresto: torna subito disponibile al prossimo avvio
            raise
        except Exception:
            attempt = msg.metadata.num_delivered
            log.exception("Elaborazione non riuscita (tentativo %s): il messaggio resta in coda", attempt)
            await _quietly(msg.nak(delay=retry_delay(attempt)))
        else:
            try:
                await msg.ack_sync()
            except Exception as e:  # noqa: BLE001 - se l'ack si perde, il messaggio torna: chi lo gestisce è idempotente
                log.warning("Ack non confermato (%s): il messaggio potrebbe essere riconsegnato", e)
        finally:
            beat.cancel()
            slots.release()

    try:
        while not stop.is_set():
            if ready is not None and not ready():
                await _wait(stop, 1)
                continue
            await slots.acquire()
            try:
                msgs = await sub.fetch(1, timeout=5)
            except NatsTimeoutError:
                slots.release()
                continue
            except Exception as e:  # noqa: BLE001 - es. NATS momentaneamente non raggiungibile
                slots.release()
                log.warning("Prelievo dalla coda non riuscito: %s", e)
                await _wait(stop, 2)
                continue
            for i, msg in enumerate(msgs):
                if i:
                    await slots.acquire()
                task = asyncio.create_task(work(msg))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
    finally:
        for task in list(tasks):
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _heartbeat(msg):
    while True:
        await asyncio.sleep(HEARTBEAT)
        await _quietly(msg.in_progress())


async def _quietly(coro):
    try:
        await coro
    except Exception as e:  # noqa: BLE001
        log.debug("Operazione sulla coda non riuscita: %s", e)


async def _wait(event: asyncio.Event, timeout: float):
    try:
        await asyncio.wait_for(event.wait(), timeout)
    except asyncio.TimeoutError:
        pass


def new_id() -> str:
    return uuid.uuid4().hex
