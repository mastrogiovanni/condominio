"""Bot WhatsApp: il ponte Baileys (whatsapp-bridge/bridge.js, via whatsapp.py) inoltra i messaggi in coda
e consegna le risposte del core.

WhatsApp non ripropone un messaggio già ricevuto, quindi la pubblicazione in coda viene ritentata
finché NATS non risponde (Channel.submit_until_done). L'id "whatsapp:<jid>:<id del messaggio>" è
stabile: se Baileys consegna due volte lo stesso messaggio, JetStream scarta il doppione.
"""
import asyncio
import logging
import os
import re

from config import env_flag, setup_logging

setup_logging()

from bus import Bus, Inbound, Outbound, make_reply_to  # noqa: E402
from channel import Channel, idle, run_channel  # noqa: E402
from security import WhatsAppAccess  # noqa: E402
from whatsapp import WhatsAppBridge  # noqa: E402

log = logging.getLogger("condominio.whatsapp")

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
BRIDGE_DIR = os.path.join(PROJECT_DIR, "whatsapp-bridge")
WHATSAPP_AUTH_DIR = os.path.abspath(os.getenv("WHATSAPP_AUTH_DIR", os.path.join(BRIDGE_DIR, "auth")))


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


class WhatsAppChannel(Channel):
    source = "whatsapp"

    def __init__(self, bus: Bus, access: WhatsAppAccess, bridge_dir: str = BRIDGE_DIR,
                 auth_dir: str = WHATSAPP_AUTH_DIR):
        super().__init__(bus)
        self.access = access
        self.bridge = WhatsAppBridge(bridge_dir, auth_dir, self.on_bridge_message)
        self._stop = asyncio.Event()

    def status(self) -> dict:
        return {**self.bridge.status, "allowlist_configured": self.access.configured}

    def ready(self) -> bool:
        return self.bridge.status["state"] == "open"

    async def on_bridge_message(self, event: dict):
        inbound = to_inbound(event, self.access)
        if not inbound.allowed:
            log.warning("Messaggio da numero non autorizzato: %s", inbound.sender)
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
        await self.bridge.send(out.address, to_whatsapp_markdown(out.text))

    async def on_event(self, event: dict):
        if event.get("type") == "wait" and event.get("text") and self.ready():
            try:
                await self.bridge.send(event["reply_to"].partition(":")[2], event["text"])
            except Exception as e:  # noqa: BLE001 - solo un avviso
                log.warning("Avviso di attesa non inviato: %s", e)


def main():
    if not env_flag("WHATSAPP_ENABLED"):
        return idle("WHATSAPP_ENABLED=false: canale WhatsApp spento")
    if not os.path.isdir(os.path.join(BRIDGE_DIR, "node_modules")):
        log.error("whatsapp-bridge/node_modules assente (npm ci): canale WhatsApp spento")
        raise SystemExit(1)
    # Una risposta alla volta: il ponte attende già qualche istante prima di ogni invio
    asyncio.run(run_channel(WhatsAppChannel(Bus("whatsapp"), WhatsAppAccess()), concurrency=1))


if __name__ == "__main__":
    main()
