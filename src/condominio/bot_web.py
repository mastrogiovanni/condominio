"""Bot della chat web: server HTTP della PWA (webchat.py) collegato alla coda.

L'indirizzo aperto dal browser dice di quale amministratore è la chat (webchat.MultiWebChat): da lì ogni
messaggio porta il suo user_id.

Il browser riceve 201 solo dopo che JetStream ha salvato il messaggio (altrimenti 503 e il client lo
segna come non inviato). Le risposte vengono aggiunte alla cronologia su disco una sola volta, anche
se la coda le consegna di nuovo dopo un riavvio (webchat.WebChat.deliver).
"""
import asyncio
import logging
import os

from condominio import PROJECT_DIR
from condominio.config import env_flag, setup_logging

setup_logging()

from condominio import webchat  # noqa: E402
from condominio.bus import Bus, Inbound, Outbound, make_reply_to  # noqa: E402
from condominio.channel import Channel, PermanentDeliveryError, run_channel  # noqa: E402
from condominio.tenants import Registry  # noqa: E402

log = logging.getLogger("condominio.web")

WEBCHAT_PORT = int(os.getenv("WEBCHAT_PORT", "8089"))
DATA_DIR = os.path.abspath(os.getenv("WEBCHAT_DATA_DIR", os.path.join(
    PROJECT_DIR, ".pi-agent", "webchat")))
KEYS = {"WEBCHAT_ENABLED", "WEBCHAT_ACCESS_CODE", "WEBCHAT_WELCOME", "WEBCHAT_DEFAULT_USER"}


class WebChannel(Channel):
    source = "web"

    def __init__(self, bus: Bus, registry: Registry, data_dir: str = DATA_DIR, port: int = WEBCHAT_PORT):
        super().__init__(bus, registry)
        self.port = port
        self.chat = webchat.MultiWebChat(data_dir, self.submit_web, registry,
                                         trust_proxy=env_flag("WEBCHAT_TRUST_PROXY", default=False),
                                         context_root=os.getenv("WEBCHAT_CONTEXT_ROOT", ""))

    def status(self) -> dict:
        return {"state": "open" if self.registry.system_flag("WEBCHAT_ENABLED") else "disabled"}

    async def submit_web(self, user_id: int, chat_id: str, text: str, msg_id: str):
        await self.submit(Inbound(
            id=f"web:{msg_id}",
            reply_to=make_reply_to("web", chat_id),
            chat_id=chat_id,      # "web-<hash del cookie>": una sessione Pi per browser
            text=text,
            sender=chat_id,
            user_id=user_id,
            # L'accesso è già controllato da webchat.py (cookie firmato e codice d'accesso)
        ))

    async def run(self, stop: asyncio.Event):
        self.chat.adopt_legacy()
        self.registry.on_change.append(self.chat.adopt_legacy)
        runner = await webchat.start(self.chat, self.port)
        try:
            await stop.wait()
        finally:
            await runner.cleanup()

    async def deliver(self, out: Outbound):
        tenant = self.registry.get(out.user_id)
        if tenant is None:
            raise PermanentDeliveryError("amministratore inesistente o disattivato")
        try:
            added = self.chat.chat(tenant).deliver(out.address, out.text, out.in_reply_to)
        except ValueError as e:
            raise PermanentDeliveryError(str(e)) from e
        if not added:
            log.info("Risposta %s già presente nella cronologia: non duplicata", out.id)

    async def on_event(self, event: dict):
        tenant = self.registry.get(event.get("user_id"))
        if tenant is not None:
            self.chat.chat(tenant).notify(event["reply_to"].partition(":")[2], event.get("type"), event.get("text"))


def main():
    asyncio.run(run_channel(WebChannel(Bus("web"), Registry(KEYS))))


if __name__ == "__main__":
    main()
