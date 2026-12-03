"""Bot Telegram: riceve con getUpdates e mette in coda; consegna le risposte del core.

Il polling è fatto qui e non con l'Updater di python-telegram-bot: l'Updater conferma gli
aggiornamenti a Telegram (offset) prima che i gestori abbiano finito, quindi un crash in quel
momento perderebbe i messaggi. Qui l'offset avanza solo dopo che JetStream ha salvato il messaggio:
dopo un crash Telegram ripropone ciò che non è stato confermato, e la deduplica di JetStream
(id stabile "telegram:<bot>:<chat>:<messaggio>") scarta quanto era già in coda.

Più bot insieme, uno per token: quello comune (token dell'admin) e quelli riservati agli
amministratori che ne hanno uno. Si accendono, spengono e cambiano seguendo le impostazioni nel
database, senza riavviare. Il bot da cui arriva un messaggio e l'ID di chi scrive dicono di quale
amministratore è (tenants.Registry.telegram_route).
"""
import asyncio
import logging

from condominio.config import setup_logging

setup_logging()

from telegram import Bot, Message, Update  # noqa: E402
from telegram.constants import MessageEntityType  # noqa: E402
from telegram.error import BadRequest, Forbidden, NetworkError, TelegramError  # noqa: E402

from condominio.bus import Bus, Inbound, Outbound, make_reply_to  # noqa: E402
from condominio.channel import Channel, NotReady, PermanentDeliveryError, run_channel  # noqa: E402
from condominio.tenants import Registry  # noqa: E402

log = logging.getLogger("condominio.telegram")

SHARED = 0       # chiave del bot comune; le altre sono gli user_id
RETRY_MIN = 5    # secondi tra i tentativi di collegamento a Telegram
RETRY_MAX = 60
POLL_TIMEOUT = 30
MAX_REPLY_CHARS = 4096  # limite di Telegram per messaggio


def is_command(message: Message) -> bool:
    entities = message.entities or ()
    return bool(entities) and entities[0].type == MessageEntityType.BOT_COMMAND and entities[0].offset == 0


def to_inbound(update: Update, registry: Registry, bot_owner: int = SHARED) -> Inbound | None:
    """Solo messaggi di testo che non siano comandi (come filters.TEXT & ~filters.COMMAND)."""
    message = update.message
    if message is None or not message.text or is_command(message):
        return None
    chat_id = message.chat_id
    user = message.from_user
    user_id = user.id if user else None
    tenant, allowed = registry.telegram_route(bot_owner or None, user_id, chat_id)
    return Inbound(
        id=f"telegram:{bot_owner}:{chat_id}:{message.message_id}",  # ogni bot numera i suoi messaggi
        reply_to=make_reply_to("telegram", str(chat_id)),
        chat_id=str(chat_id),  # stessa cartella di sessione Pi della versione monolitica ("chat-<id>")
        text=message.text if allowed else None,
        sender=None if user_id is None else str(user_id),
        sender_name=(user.full_name or user.username) if user else None,
        user_id=tenant.id if tenant else 0,
        allowed=allowed,
        notify_blocked=True,
    )


class TelegramBot:
    """Un bot Telegram (un token): riceve e consegna per il suo proprietario, o per tutti se è quello comune."""

    def __init__(self, channel: "TelegramChannel", owner: int, token: str, bot: Bot):
        self.channel, self.owner, self.token, self.bot = channel, owner, token, bot
        self.state = "connecting"
        self.username = None
        self.stop = asyncio.Event()
        self.task: asyncio.Task | None = None

    def status(self) -> dict:
        return {"state": self.state, "username": self.username}

    async def connect(self, stop: asyncio.Event) -> bool:
        """Collegamento a Telegram con nuovi tentativi; False se il token non è valido."""
        delay = RETRY_MIN
        while not stop.is_set():
            try:
                await self.bot.initialize()
                self.username = self.bot.username
                self.state = "open"
                log.info("Bot Telegram attivo (@%s, amministratore %s)", self.username, self.owner or "tutti")
                return True
            except NetworkError as e:  # comprende i timeout: un nuovo tentativo può riuscire
                log.warning("Telegram non raggiungibile (%s): nuovo tentativo tra %ss", type(e).__name__, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, RETRY_MAX)
            except TelegramError as e:  # es. token non valido: riprovare non servirebbe
                log.error("Bot Telegram dell'amministratore %s spento: %s", self.owner or "tutti", e)
                self.state = "error"
                return False
        return False

    async def run(self):
        stop = self.stop
        if not await self.connect(stop):
            await stop.wait()  # resta per mostrare l'errore nella dashboard; le risposte attendono in coda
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
            if stop.is_set():
                return  # bot spento o token cambiato durante l'attesa: Telegram riproporrà i messaggi
            for update in updates:
                inbound = to_inbound(update, self.channel.registry, self.owner)
                if inbound is not None:
                    try:
                        await self.channel.submit(inbound)
                    except Exception as e:  # noqa: BLE001
                        # L'offset non avanza: Telegram riproporrà questo aggiornamento e i successivi
                        log.warning("Coda non raggiungibile (%s): rilettura tra %ss", e, RETRY_MIN)
                        await asyncio.sleep(RETRY_MIN)
                        break
                offset = update.update_id + 1


class TelegramChannel(Channel):
    source = "telegram"

    def __init__(self, bus: Bus, registry: Registry, make_bot=Bot):
        super().__init__(bus, registry)
        self.make_bot = make_bot
        self.bots: dict[int, TelegramBot] = {}

    def status(self) -> dict:
        bots = {str(k): b.status() for k, b in self.bots.items()}
        return {"state": "open" if any(b.state == "open" for b in self.bots.values()) else
                ("connecting" if self.bots else "disabled"), "bots": bots}

    def wanted(self) -> dict[int, str]:
        """Token che devono essere in ascolto: {user_id o SHARED: token}."""
        out = {t.id: t.telegram_token for t in self.registry.active() if t.telegram_token}
        shared = self.registry.system.get("BOT_API_KEY")
        if shared and self.registry.system_flag("TELEGRAM_ENABLED"):
            out[SHARED] = shared
        return out

    async def sync(self):
        """Accende, spegne o sostituisce i bot secondo le impostazioni di adesso."""
        wanted = self.wanted()
        old = [b for k, b in self.bots.items() if wanted.get(k) != b.token]
        for b in old:
            log.info("Bot Telegram dell'amministratore %s: arresto", b.owner or "tutti")
            del self.bots[b.owner]
            b.stop.set()
            b.task.cancel()
        # Lo stesso token può passare a un altro proprietario: prima si ferma del tutto chi lo usava
        await asyncio.gather(*(b.task for b in old), return_exceptions=True)
        for owner, token in wanted.items():
            if owner not in self.bots:
                try:
                    b = TelegramBot(self, owner, token, self.make_bot(token))
                except TelegramError as e:  # token malformato: gli altri bot non ne risentono
                    log.error("Token Telegram dell'amministratore %s non valido: %s", owner or "tutti", e)
                    continue
                self.bots[owner] = b
                b.task = asyncio.create_task(self._supervise(b))

    async def _supervise(self, b: TelegramBot):
        """Un errore imprevisto di un bot non ferma gli altri: si riparte dopo una pausa."""
        while not b.stop.is_set():
            try:
                await b.run()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Bot Telegram dell'amministratore %s interrotto: riparto", b.owner or "tutti")
                b.state = "connecting"
                await asyncio.sleep(RETRY_MAX)

    async def run(self, stop: asyncio.Event):
        await self.sync()
        self.registry.on_change.append(self.sync)
        try:
            await stop.wait()
        finally:
            for b in self.bots.values():
                b.stop.set()
                b.task.cancel()
            await asyncio.gather(*(b.task for b in self.bots.values()), return_exceptions=True)

    def bot_for(self, user_id: int | None) -> TelegramBot:
        """Il bot con cui rispondere: quello dell'amministratore, altrimenti quello comune."""
        tenant = self.registry.get(user_id)
        if user_id != 0 and tenant is None:
            raise PermanentDeliveryError("amministratore inesistente o disattivato")
        b = self.bots.get(tenant.id if tenant is not None and tenant.telegram_token else SHARED)
        if b is None:
            raise PermanentDeliveryError("canale Telegram spento")
        if b.state != "open":
            raise NotReady("bot Telegram non collegato")
        return b

    async def deliver(self, out: Outbound):
        bot = self.bot_for(out.user_id).bot
        chat_id = int(out.address)
        try:
            for i in range(0, len(out.text), MAX_REPLY_CHARS):
                await bot.send_message(chat_id=chat_id, text=out.text[i:i + MAX_REPLY_CHARS])
        except (Forbidden, BadRequest) as e:  # bot bloccato dall'utente, chat inesistente...
            raise PermanentDeliveryError(str(e)) from e

    async def on_event(self, event: dict):
        try:
            bot = self.bot_for(event.get("user_id")).bot
            chat_id = int(event["reply_to"].partition(":")[2])
            if event.get("type") == "typing":
                await bot.send_chat_action(chat_id=chat_id, action="typing")
            elif event.get("type") == "wait" and event.get("text"):
                await bot.send_message(chat_id=chat_id, text=event["text"])
        except (TelegramError, ValueError, KeyError, NotReady, PermanentDeliveryError) as e:
            log.warning("Evento %s non inoltrato: %s", event.get("type"), e)


KEYS = {"TELEGRAM_ENABLED", "BOT_API_KEY", "ALLOWED_USER_IDS", "ALLOWED_CHAT_IDS"}


def main():
    asyncio.run(run_channel(TelegramChannel(Bus("telegram"), Registry(KEYS))))


if __name__ == "__main__":
    main()
