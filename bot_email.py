"""Servizio e-mail: preleva le richieste di bozza dalla coda e le salva nella casella IMAP.

    draft_email.py (o un altro servizio) ──► condominio.email.draft ──► bot_email.py ──► IMAP, cartella Bozze

Le credenziali IMAP sono nel file di configurazione (EMAIL_CONFIG, default email.toml; vedi
email.example.toml). Una richiesta viene confermata alla coda solo dopo che il server IMAP ha salvato
la bozza: se il server non risponde, la richiesta resta in coda e viene ritentata con attesa
crescente. Le richieste non valide vengono scartate.
"""
import asyncio
import json
import logging
import os
import signal

from config import env_flag, setup_logging

setup_logging()

from bus import EMAIL_STREAM, EMAIL_SUBJECT, Bus, EmailDraft, consume  # noqa: E402
from channel import idle  # noqa: E402
from mail_drafts import ConfigError, ImapDrafter, load_config  # noqa: E402

log = logging.getLogger("condominio.email")

# Tentativi prima di rinunciare a una bozza (attesa crescente fino a 5 minuti: circa 4 ore)
EMAIL_MAX_ATTEMPTS = int(os.getenv("EMAIL_MAX_ATTEMPTS", "50"))


class EmailService:
    def __init__(self, bus: Bus, drafter: ImapDrafter):
        self.bus = bus
        self.drafter = drafter

    async def handle(self, msg) -> None:
        try:
            draft = EmailDraft.from_bytes(msg.data)
        except (ValueError, TypeError, json.JSONDecodeError) as e:
            log.error("Richiesta di bozza scartata perché non valida (%s): %r", e, msg.data[:300])
            return
        attempt = msg.metadata.num_delivered
        try:
            folder, existing = await asyncio.to_thread(self.drafter.save, draft)
        except Exception as e:
            if attempt >= EMAIL_MAX_ATTEMPTS:
                log.error("Bozza %s: %s tentativi falliti, rinuncio (%s)", draft.id, attempt, e)
                await self.bus.email_result(draft.id, f"{attempt} tentativi falliti: {e}")
                return
            await self.bus.email_result(draft.id, f"tentativo {attempt} non riuscito: {e}", retrying=True)
            raise  # nak: torna in coda e verrà ritentata
        log.info("DRAFT SAVED: %s -> %s%s", draft.id, folder, " (già presente)" if existing else "")
        await self.bus.email_result(draft.id, folder=folder, existing=existing)


async def run(drafter: ImapDrafter):
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    bus = Bus("email")
    await bus.connect()
    sub = await bus.pull(EMAIL_STREAM, EMAIL_SUBJECT, durable="email", max_ack_pending=2)
    service = EmailService(bus, drafter)
    log.info("Servizio e-mail avviato: bozze su %s:%s (%s)", drafter.config.host, drafter.config.port,
             drafter.config.username)
    try:
        await consume(sub, service.handle, stop=stop, concurrency=1)
    finally:
        await bus.close()


def main():
    if not env_flag("EMAIL_ENABLED"):
        idle("Servizio e-mail spento (EMAIL_ENABLED=false)")
        return
    try:
        config = load_config()
    except ConfigError as e:
        log.error("Configurazione e-mail non valida: %s", e)
        raise SystemExit(1)
    asyncio.run(run(ImapDrafter(config)))


if __name__ == "__main__":
    main()
