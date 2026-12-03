"""Parte comune dei bot (Telegram, WhatsApp, chat web), ognuno nel suo container.

Un bot:
- riceve i messaggi dal suo canale e li pubblica su condominio.in.<source> (Bus.publish_inbound),
  confermando il messaggio al canale solo dopo la conferma di JetStream, dove il canale lo permette;
- consuma le risposte da condominio.out.<source> e le conferma (ack) solo dopo averle consegnate;
- riceve "sta scrivendo" e l'avviso di attesa (condominio.event.<source>), senza garanzie;
- pubblica il suo stato nel bucket KV per la dashboard.
"""
import asyncio
import logging
import os
import signal

from condominio.bus import MAX_PENDING, OUT_PREFIX, OUT_STREAM, Bus, Inbound, Outbound, consume, retry_delay
from condominio.config import database_url, watch_database
from condominio.tenants import Registry

log = logging.getLogger("condominio.channel")

# Tentativi di consegna di una risposta prima di rinunciare (con attesa crescente fino a 5 minuti:
# 50 tentativi sono circa 4 ore). Finché il canale non è pronto, i tentativi non vengono consumati.
OUT_MAX_ATTEMPTS = int(os.getenv("OUT_MAX_ATTEMPTS", "50"))
STATUS_INTERVAL = 15


class PermanentDeliveryError(Exception):
    """Consegna impossibile (es. l'utente ha bloccato il bot): ritentare non servirebbe."""


class NotReady(Exception):
    """Il canale di QUESTO amministratore non può consegnare adesso (es. suo bot non raggiungibile): la
    risposta aspetta in coda senza consumare tentativi e senza fermare quelle degli altri."""


class Channel:
    source: str = ""

    def __init__(self, bus: Bus, registry: Registry):
        self.bus = bus
        self.registry = registry

    async def deliver(self, out: Outbound) -> None:
        """Consegna la risposta all'utente; solleva un'eccezione se non ci riesce."""
        raise NotImplementedError

    async def on_event(self, event: dict) -> None:
        """"typing" o "wait": facoltativi, senza garanzie."""

    def ready(self) -> bool:
        """Falso quando il canale non può consegnare (es. WhatsApp scollegato): le risposte aspettano in coda."""
        return True

    def status(self) -> dict:
        return {"state": "open"}

    async def run(self, stop: asyncio.Event) -> None:
        """Lato ricezione del canale: fino all'arresto."""
        await stop.wait()

    async def submit(self, inbound: Inbound) -> None:
        """Mette in coda un messaggio ricevuto: ritorna solo quando JetStream l'ha salvato."""
        await self.bus.publish_inbound(inbound)
        log.info("MESSAGE QUEUED: %s chat_id=%s", inbound.id, inbound.chat_id)

    async def submit_until_done(self, inbound: Inbound, stop: asyncio.Event | None = None) -> bool:
        """Come submit, ma insiste finché NATS non risponde (per i canali che non ripetono l'invio)."""
        attempt = 0
        while True:
            attempt += 1
            try:
                await self.submit(inbound)
                return True
            except Exception as e:  # noqa: BLE001
                if stop is not None and stop.is_set():
                    log.error("Arresto: messaggio %s NON messo in coda (%s)", inbound.id, e)
                    return False
                delay = min(retry_delay(attempt), 30)
                log.warning("Messaggio %s non messo in coda (%s): riprovo tra %ss", inbound.id, e, delay)
                await asyncio.sleep(delay)

    # --- Risposte --------------------------------------------------------------

    async def handle_outbound(self, msg) -> None:
        try:
            out = Outbound.from_bytes(msg.data)
        except (ValueError, TypeError) as e:
            log.error("Risposta scartata perché non valida (%s): %r", e, msg.data[:300])
            return
        if out.source != self.source:
            log.error("Risposta per %s arrivata al bot %s: scartata", out.source, self.source)
            return
        attempt = msg.metadata.num_delivered
        try:
            await self.deliver(out)
        except PermanentDeliveryError as e:
            log.error("Risposta %s non consegnabile: %s", out.id, e)
            await self.bus.receipt(out, str(e))
            return
        except NotReady:
            raise
        except Exception as e:
            if attempt >= OUT_MAX_ATTEMPTS:
                log.error("Risposta %s: %s tentativi di consegna falliti, rinuncio (%s)", out.id, attempt, e)
                await self.bus.receipt(out, f"{attempt} tentativi falliti: {e}")
                return
            raise  # nak: torna in coda e verrà ritentata
        log.info("REPLY DELIVERED: %s -> %s", out.id, out.reply_to)
        await self.bus.receipt(out)


async def _publish_status(channel: Channel, stop: asyncio.Event):
    while not stop.is_set():
        await channel.bus.put_status(channel.source, channel.status())
        try:
            await asyncio.wait_for(stop.wait(), STATUS_INTERVAL)
        except asyncio.TimeoutError:
            pass


async def run_channel(channel: Channel, concurrency: int = 4):
    """Avvia un bot: ricezione, consegna delle risposte, eventi e stato, fino a SIGINT/SIGTERM."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    bus = channel.bus
    await channel.registry.connect(database_url())
    await bus.connect()
    await bus.subscribe_events(channel.source, channel.on_event)
    sub = await bus.pull(OUT_STREAM, f"{OUT_PREFIX}.{channel.source}", durable=f"bot-{channel.source}",
                         max_ack_pending=MAX_PENDING)
    tasks = [
        asyncio.create_task(channel.run(stop), name="receive"),
        asyncio.create_task(consume(sub, channel.handle_outbound, stop=stop, concurrency=concurrency,
                                    ready=channel.ready), name="deliver"),
        asyncio.create_task(_publish_status(channel, stop), name="status"),
        asyncio.create_task(watch_database(stop), name="database"),
    ]
    log.info("Bot %s avviato", channel.source)
    try:
        # Se una parte termina per un errore, si ferma tutto: il container verrà riavviato
        done, _ = await asyncio.wait({*tasks, asyncio.create_task(stop.wait())},
                                     return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if task in tasks and task.exception():
                log.error("Bot %s: %s terminato con errore", channel.source, task.get_name(),
                          exc_info=task.exception())
                raise SystemExit(1)
    finally:
        stop.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await bus.close()
        await channel.registry.close()
