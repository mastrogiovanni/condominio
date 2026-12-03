"""Servizio e-mail: preleva le richieste di bozza dalla coda e le salva nella casella IMAP
dell'amministratore indicato dalla richiesta (user_id).

    draft_email.py (o un altro servizio) ──► condominio.email.draft ──► bot_email.py ──► IMAP, cartella Bozze

Le caselle sono nelle impostazioni degli amministratori (database): se ne tiene in memoria una per
amministratore, ricreata quando cambia. Una richiesta viene confermata alla coda solo dopo che il server
IMAP ha salvato la bozza: se il server non risponde, resta in coda e viene ritentata con attesa
crescente, senza fermare quelle degli altri. Le richieste non valide vengono scartate.
"""
import asyncio
import json
import logging
import os
import signal

from condominio.config import database_url, setup_logging, watch_database

setup_logging()

from condominio.bus import EMAIL_STREAM, EMAIL_SUBJECT, MAX_PENDING, Bus, EmailDraft, consume  # noqa: E402
from condominio.mail_drafts import ConfigError, ImapDrafter, config_from_settings  # noqa: E402
from condominio.tenants import Registry  # noqa: E402

log = logging.getLogger("condominio.email")

# Tentativi prima di rinunciare a una bozza (attesa crescente fino a 5 minuti: circa 4 ore)
EMAIL_MAX_ATTEMPTS = int(os.getenv("EMAIL_MAX_ATTEMPTS", "50"))
KEYS = {"EMAIL_ENABLED", "email.host", "email.port", "email.username", "email.password", "email.from",
        "email.drafts_folder", "email.timeout"}


class EmailService:
    def __init__(self, bus: Bus, registry: Registry, make_drafter=ImapDrafter):
        self.bus = bus
        self.registry = registry
        self.make_drafter = make_drafter
        self.drafters: dict[int, ImapDrafter] = {}
        self.locks: dict[int, asyncio.Lock] = {}   # una bozza alla volta per casella (niente doppioni)

    def drafter(self, user_id: int | None) -> tuple[int, ImapDrafter]:
        tenant = self.registry.get(user_id)
        if tenant is None:
            raise ConfigError(f"amministratore {user_id} inesistente o disattivato")
        if not tenant.flag("EMAIL_ENABLED"):
            raise ConfigError(f"l'amministratore {tenant.id} ha spento le bozze e-mail")
        config = config_from_settings(tenant.get)
        current = self.drafters.get(tenant.id)
        if current is None or current.config != config:
            current = self.drafters[tenant.id] = self.make_drafter(config)
        return tenant.id, current

    async def handle(self, msg) -> None:
        try:
            draft = EmailDraft.from_bytes(msg.data)
        except (ValueError, TypeError, json.JSONDecodeError) as e:
            log.error("Richiesta di bozza scartata perché non valida (%s): %r", e, msg.data[:300])
            return
        attempt = msg.metadata.num_delivered
        try:
            user_id, drafter = self.drafter(draft.user_id)
            async with self.locks.setdefault(user_id, asyncio.Lock()):
                folder, existing = await asyncio.to_thread(drafter.save, draft)
        except Exception as e:
            if attempt >= EMAIL_MAX_ATTEMPTS:
                log.error("Bozza %s: %s tentativi falliti, rinuncio (%s)", draft.id, attempt, e)
                await self.bus.email_result(draft.id, f"{attempt} tentativi falliti: {e}")
                return
            await self.bus.email_result(draft.id, f"tentativo {attempt} non riuscito: {e}", retrying=True)
            log.warning("Bozza %s: tentativo %s non riuscito (%s)", draft.id, attempt, e)
            raise  # nak: torna in coda e verrà ritentata (l'amministratore può correggere la casella)
        log.info("DRAFT SAVED: %s -> amministratore %s, %s%s", draft.id, user_id, folder,
                 " (già presente)" if existing else "")
        await self.bus.email_result(draft.id, folder=folder, existing=existing)


async def run():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    bus, registry = Bus("email"), Registry(KEYS)
    await registry.connect(database_url())
    await bus.connect()
    sub = await bus.pull(EMAIL_STREAM, EMAIL_SUBJECT, durable="email", max_ack_pending=MAX_PENDING)
    service = EmailService(bus, registry)
    watcher = asyncio.create_task(watch_database(stop))
    log.info("Servizio e-mail avviato")
    try:
        await consume(sub, service.handle, stop=stop, concurrency=4)
    finally:
        watcher.cancel()
        await bus.close()
        await registry.close()


def main():
    asyncio.run(run())


if __name__ == "__main__":
    main()
