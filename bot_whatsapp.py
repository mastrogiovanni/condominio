"""Bot WhatsApp: riceve i messaggi, li mette in coda e consegna le risposte del core.

Due fornitori (WHATSAPP_PROVIDER):
- "cloud":   WhatsApp Business Platform, la Cloud API ufficiale di Meta (whatsapp_cloud.py): webhook
             HTTPS pubblicato da Traefik su https://PUBLIC_HOST/whatsapp/webhook. Vedi docs/WHATSAPP.md.
- "baileys": (default) ponte non ufficiale whatsapp-bridge/bridge.js via whatsapp.py, collegato con il
             QR come dispositivo di un numero esistente.

Il bot invia solo risposte di servizio (a un messaggio del condomino). Opt-in e opt-out
(STOP/AVVIA) sono gestiti da whatsapp_consent.py.

Baileys non ripropone un messaggio già ricevuto, quindi la pubblicazione in coda viene ritentata
finché NATS non risponde (Channel.submit_until_done); la Cloud API invece ripete la notifica se il
webhook non risponde 200, quindi basta un tentativo. L'id "whatsapp:<jid>:<id del messaggio>" è
stabile: se lo stesso messaggio arriva due volte, JetStream scarta il doppione.
"""
import asyncio
import logging
import os
import re

from config import env_flag, setup_logging

setup_logging()

from bus import Bus, Inbound, Outbound, make_reply_to  # noqa: E402
from channel import Channel, PermanentDeliveryError, idle, run_channel  # noqa: E402
from security import WhatsAppAccess  # noqa: E402
from whatsapp_consent import ConsentPolicy  # noqa: E402

log = logging.getLogger("condominio.whatsapp")

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
BRIDGE_DIR = os.path.join(PROJECT_DIR, "whatsapp-bridge")
WHATSAPP_AUTH_DIR = os.path.abspath(os.getenv("WHATSAPP_AUTH_DIR", os.path.join(BRIDGE_DIR, "auth")))
WHATSAPP_DATA_DIR = os.path.abspath(os.getenv("WHATSAPP_DATA_DIR", WHATSAPP_AUTH_DIR))

MSG_TEXT_ONLY = "Posso leggere solo messaggi di testo: scrivi la tua domanda, per favore."


def chat_key(jid: str) -> str:
    """Id della conversazione (e della sessione Pi): prefisso per non sovrapporsi agli id di Telegram."""
    return "wa-" + re.sub(r"[^0-9A-Za-z_.-]", "_", jid.split("@")[0])


def to_inbound(event: dict, access: WhatsAppAccess) -> Inbound:
    jid, sender = event["jid"], event.get("sender") or ""
    allowed = access.is_allowed(sender)
    return Inbound(
        id=f"whatsapp:{jid}:{event['id']}",
        reply_to=make_reply_to("whatsapp", jid),
        chat_id=chat_key(jid),
        # Il testo dei non autorizzati non entra in coda: potrebbero essere i contatti personali del numero
        text=event["text"] if allowed else None,
        sender=sender,
        sender_name=event.get("name"),
        allowed=allowed,
    )


def to_whatsapp_markdown(text: str) -> str:
    """Il modello scrive in Markdown; il grassetto di WhatsApp usa un solo asterisco."""
    return re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)


def make_cloud(on_message):
    from whatsapp_cloud import DEFAULT_API_VERSION, WhatsAppCloud
    return WhatsAppCloud(
        on_message,
        access_token=os.getenv("WHATSAPP_ACCESS_TOKEN", "").strip(),
        phone_number_id=os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip(),
        app_secret=os.getenv("WHATSAPP_APP_SECRET", "").strip(),
        verify_token=os.getenv("WHATSAPP_VERIFY_TOKEN", "").strip(),
        api_version=os.getenv("WHATSAPP_API_VERSION", "").strip() or DEFAULT_API_VERSION,
        port=int(os.getenv("WHATSAPP_WEBHOOK_PORT", "8082")),
        path=os.getenv("WHATSAPP_WEBHOOK_PATH", "/whatsapp/webhook"),
    )


def make_baileys(on_message, bridge_dir: str = BRIDGE_DIR, auth_dir: str = WHATSAPP_AUTH_DIR):
    from whatsapp import WhatsAppBridge
    return WhatsAppBridge(bridge_dir, auth_dir, on_message)


class WhatsAppChannel(Channel):
    source = "whatsapp"

    def __init__(self, bus: Bus, access: WhatsAppAccess, provider: str = "baileys",
                 consent: ConsentPolicy | None = None, typing: bool = True):
        super().__init__(bus)
        self.access = access
        self.provider = provider
        self.consent = consent
        self.typing = typing
        self.bridge = make_cloud(self.on_bridge_message) if provider == "cloud" \
            else make_baileys(self.on_bridge_message)
        self._stop = asyncio.Event()
        self._tasks: set[asyncio.Task] = set()

    def status(self) -> dict:
        return {"provider": self.provider, **self.bridge.status,
                "allowlist_configured": self.access.configured,
                "optin": self.consent.mode if self.consent else "off"}

    def ready(self) -> bool:
        return self.bridge.status["state"] == "open"

    def _background(self, coro):
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _reply_now(self, jid: str, text: str):
        """Messaggio fisso (consenso, STOP...) inviato subito, senza passare dal core."""
        try:
            await self.bridge.send(jid, text)
        except Exception as e:  # noqa: BLE001
            log.warning("Messaggio a %s non inviato: %s", jid, e)

    async def _mark_read(self, message_id: str):
        try:
            await self.bridge.mark_read(message_id, typing=True)
        except Exception as e:  # noqa: BLE001 - solo cortesia
            log.debug("Conferma di lettura non inviata: %s", e)

    async def on_bridge_message(self, event: dict):
        inbound = to_inbound(event, self.access)
        if not inbound.allowed:
            log.warning("Messaggio da numero non autorizzato: %s", inbound.sender)
        elif self.consent is not None:
            decision = self.consent.decide(inbound.sender, inbound.text)
            if decision.reply:
                await self._reply_now(event["jid"], decision.reply)
            if not decision.forward:
                return  # il testo non entra in coda: né nel database né nel modello
        if inbound.allowed and not inbound.text:
            if event.get("type"):  # Cloud API: foto, vocali, posizione...
                await self._reply_now(event["jid"], MSG_TEXT_ONLY)
            return
        if inbound.allowed and self.typing and hasattr(self.bridge, "mark_read"):
            self._background(self._mark_read(event["id"]))
        if self.provider == "cloud":
            # Se NATS non risponde l'eccezione arriva al webhook (503) e Meta ripete la notifica
            await self.submit(inbound)
        else:
            await self.submit_until_done(inbound, self._stop)

    async def run(self, stop: asyncio.Event):
        self._stop = stop
        task = asyncio.create_task(self.bridge.run())
        try:
            await stop.wait()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await self.bridge.close()

    async def deliver(self, out: Outbound):
        if self.consent is not None and self.consent.stopped(out.address.split("@")[0]):
            raise PermanentDeliveryError("l'utente ha scritto STOP")
        try:
            await self.bridge.send(out.address, to_whatsapp_markdown(out.text))
        except Exception as e:
            if getattr(e, "permanent", False):
                raise PermanentDeliveryError(str(e)) from e
            raise

    async def on_event(self, event: dict):
        if event.get("type") == "wait" and event.get("text") and self.ready():
            try:
                await self.bridge.send(event["reply_to"].partition(":")[2], event["text"])
            except Exception as e:  # noqa: BLE001 - solo un avviso
                log.warning("Avviso di attesa non inviato: %s", e)


def main():
    if not env_flag("WHATSAPP_ENABLED"):
        return idle("WHATSAPP_ENABLED=false: canale WhatsApp spento")
    provider = os.getenv("WHATSAPP_PROVIDER", "baileys").strip().lower() or "baileys"
    if provider not in ("baileys", "cloud"):
        log.error("WHATSAPP_PROVIDER=%r non valido (baileys|cloud): canale WhatsApp spento", provider)
        raise SystemExit(1)
    if provider == "baileys" and not os.path.isdir(os.path.join(BRIDGE_DIR, "node_modules")):
        log.error("whatsapp-bridge/node_modules assente (npm ci): canale WhatsApp spento")
        raise SystemExit(1)
    channel = WhatsAppChannel(Bus("whatsapp"), WhatsAppAccess(), provider=provider,
                              consent=ConsentPolicy.from_env(WHATSAPP_DATA_DIR),
                              typing=env_flag("WHATSAPP_TYPING_INDICATOR"))
    # Una risposta alla volta: il ponte Baileys attende già qualche istante prima di ogni invio
    asyncio.run(run_channel(channel, concurrency=1 if provider == "baileys" else 4))


if __name__ == "__main__":
    main()
