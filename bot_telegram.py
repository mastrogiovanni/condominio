"""Bot Telegram: riceve con getUpdates e mette in coda; consegna le risposte del core.

Il polling è fatto qui e non con l'Updater di python-telegram-bot: l'Updater conferma gli
aggiornamenti a Telegram (offset) prima che i gestori abbiano finito, quindi un crash in quel
momento perderebbe i messaggi. Qui l'offset avanza solo dopo che JetStream ha salvato il messaggio:
dopo un crash Telegram ripropone ciò che non è stato confermato, e la deduplica di JetStream
(id stabile "telegram:<chat>:<messaggio>") scarta quanto era già in coda.
"""
import asyncio
import logging
import os

from config import env_flag, setup_logging

setup_logging()

from telegram import Bot, Message, Update  # noqa: E402
from telegram.constants import MessageEntityType  # noqa: E402
from telegram.error import BadRequest, Forbidden, NetworkError, TelegramError  # noqa: E402

from bus import Bus, Inbound, Outbound, make_reply_to  # noqa: E402
from channel import Channel, PermanentDeliveryError, idle, run_channel  # noqa: E402
from security import AccessControl  # noqa: E402

log = logging.getLogger("condominio.telegram")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_TOKEN") or os.getenv("BOT_API_KEY")
RETRY_MIN = 5    # secondi tra i tentativi di collegamento a Telegram
RETRY_MAX = 60
POLL_TIMEOUT = 30
MAX_REPLY_CHARS = 4096  # limite di Telegram per messaggio


def is_command(message: Message) -> bool:
    entities = message.entities or ()
    return bool(entities) and entities[0].type == MessageEntityType.BOT_COMMAND and entities[0].offset == 0


def to_inbound(update: Update, access: AccessControl) -> Inbound | None:
    """Solo messaggi di testo che non siano comandi (come filters.TEXT & ~filters.COMMAND)."""
    message = update.message
    if message is None or not message.text or is_command(message):
        return None
    chat_id = message.chat_id
    user = message.from_user
    user_id = user.id if user else None
    allowed = access.is_allowed(user_id, chat_id)
    return Inbound(
        id=f"telegram:{chat_id}:{message.message_id}",
        reply_to=make_reply_to("telegram", str(chat_id)),
        chat_id=str(chat_id),  # stessa cartella di sessione Pi della versione monolitica ("chat-<id>")
        text=message.text if allowed else None,
        sender=None if user_id is None else str(user_id),
        sender_name=(user.full_name or user.username) if user else None,
        allowed=allowed,
        notify_blocked=True,
    )


class TelegramChannel(Channel):
    source = "telegram"

    def __init__(self, bus: Bus, bot: Bot, access: AccessControl):
        super().__init__(bus)
        self.bot = bot
        self.access = access
        self.state = "connecting"
        self.username = None

    def status(self) -> dict:
        return {"state": self.state, "username": self.username}

    def ready(self) -> bool:
        return self.state == "open"

    async def connect(self, stop: asyncio.Event) -> bool:
        """Collegamento a Telegram con nuovi tentativi; False se il token non è valido."""
        delay = RETRY_MIN
        while not stop.is_set():
            try:
                await self.bot.initialize()
                self.username = self.bot.username
                self.state = "open"
                log.info("Canale Telegram attivo (@%s)", self.username)
                return True
            except NetworkError as e:  # comprende i timeout: un nuovo tentativo può riuscire
                log.warning("Telegram non raggiungibile (%s): nuovo tentativo tra %ss", type(e).__name__, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, RETRY_MAX)
            except TelegramError as e:  # es. token non valido: riprovare non servirebbe
                log.error("Canale Telegram spento: %s", e)
                self.state = "error"
                return False
        return False

    async def run(self, stop: asyncio.Event):
        if not await self.connect(stop):
            # Resta acceso per mostrare l'errore nella dashboard; le risposte attendono in coda
            await self.bus.put_status(self.source, self.status())
            await stop.wait()
            return
        try:
            await self.poll(stop)
        finally:
            await self.bot.shutdown()

    async def poll(self, stop: asyncio.Event):
        offset = None
        delay = RETRY_MIN
        while not stop.is_set():
            try:
                updates = await self.bot.get_updates(offset=offset, timeout=POLL_TIMEOUT,
                                                     allowed_updates=["message"])
            except NetworkError as e:
                log.warning("Telegram non raggiungibile (%s): nuovo tentativo tra %ss", type(e).__name__, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, RETRY_MAX)
                continue
            except TelegramError as e:  # es. Conflict: un'altra istanza sta leggendo con lo stesso token
                log.error("Errore di Telegram durante la lettura: %s", e)
                await asyncio.sleep(RETRY_MAX)
                continue
            delay = RETRY_MIN
            for update in updates:
                inbound = to_inbound(update, self.access)
                if inbound is not None:
                    try:
                        await self.submit(inbound)
                    except Exception as e:  # noqa: BLE001
                        # L'offset non avanza: Telegram riproporrà questo aggiornamento e i successivi
                        log.warning("Coda non raggiungibile (%s): rilettura tra %ss", e, RETRY_MIN)
                        await asyncio.sleep(RETRY_MIN)
                        break
                offset = update.update_id + 1

    async def deliver(self, out: Outbound):
        chat_id = int(out.address)
        try:
            for i in range(0, len(out.text), MAX_REPLY_CHARS):
                await self.bot.send_message(chat_id=chat_id, text=out.text[i:i + MAX_REPLY_CHARS])
        except (Forbidden, BadRequest) as e:  # bot bloccato dall'utente, chat inesistente...
            raise PermanentDeliveryError(str(e)) from e

    async def on_event(self, event: dict):
        try:
            chat_id = int(event["reply_to"].partition(":")[2])
            if event.get("type") == "typing":
                await self.bot.send_chat_action(chat_id=chat_id, action="typing")
            elif event.get("type") == "wait" and event.get("text"):
                await self.bot.send_message(chat_id=chat_id, text=event["text"])
        except (TelegramError, ValueError, KeyError) as e:
            log.warning("Evento %s non inoltrato: %s", event.get("type"), e)


def main():
    if not env_flag("TELEGRAM_ENABLED"):
        return idle("TELEGRAM_ENABLED=false: canale Telegram spento")
    if not TELEGRAM_TOKEN:
        return idle("Token Telegram assente: canale Telegram spento")
    channel = TelegramChannel(Bus("telegram"), Bot(TELEGRAM_TOKEN), AccessControl())
    asyncio.run(run_channel(channel))


if __name__ == "__main__":
    main()
