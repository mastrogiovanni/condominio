"""Bot della chat web: server HTTP della PWA (webchat.py) collegato alla coda.

Il browser riceve 201 solo dopo che JetStream ha salvato il messaggio (altrimenti 503 e il client lo
segna come non inviato). Le risposte vengono aggiunte alla cronologia su disco una sola volta, anche
se la coda le consegna di nuovo dopo un riavvio (webchat.WebChat.deliver).
"""
import asyncio
import logging
import os

from config import env_flag, setup_logging

setup_logging()

import webchat  # noqa: E402
from bus import Bus, Inbound, Outbound, make_reply_to  # noqa: E402
from channel import Channel, PermanentDeliveryError, idle, run_channel  # noqa: E402

log = logging.getLogger("condominio.web")

WEBCHAT_PORT = int(os.getenv("WEBCHAT_PORT", "8089"))
DATA_DIR = os.path.abspath(os.getenv("WEBCHAT_DATA_DIR", os.path.join(
    os.path.dirname(os.path.abspath(__file__)), ".pi-agent", "webchat")))


def load_welcome() -> str | None:
    """Testo di benvenuto da WEBCHAT_WELCOME_FILE (es. demo/benvenuto.md), se impostato."""
    path = os.getenv("WEBCHAT_WELCOME_FILE", "").strip()
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError as e:
        log.warning("Messaggio di benvenuto non letto (%s): %s", path, e)
        return None


class WebChannel(Channel):
    source = "web"

    def __init__(self, bus: Bus, data_dir: str = DATA_DIR, port: int = WEBCHAT_PORT):
        super().__init__(bus)
        self.port = port
        self.chat = webchat.WebChat(data_dir, self.submit_web,
                                    access_code=os.getenv("WEBCHAT_ACCESS_CODE", "").strip(),
                                    secret=os.getenv("WEBCHAT_SECRET"),
                                    trust_proxy=env_flag("WEBCHAT_TRUST_PROXY", default=False),
                                    context_root=os.getenv("WEBCHAT_CONTEXT_ROOT", ""),
                                    welcome=load_welcome())

    async def submit_web(self, chat_id: str, text: str, msg_id: str):
        await self.submit(Inbound(
            id=f"web:{msg_id}",
            reply_to=make_reply_to("web", chat_id),
            chat_id=chat_id,      # "web-<hash del cookie>": una sessione Pi per browser
            text=text,
            sender=chat_id,
            # L'accesso è già controllato da webchat.py (cookie firmato e codice d'accesso)
        ))

    async def run(self, stop: asyncio.Event):
        runner = await webchat.start(self.chat, self.port)
        try:
            await stop.wait()
        finally:
            await runner.cleanup()

    async def deliver(self, out: Outbound):
        try:
            added = self.chat.deliver(out.address, out.text, out.in_reply_to)
        except ValueError as e:
            raise PermanentDeliveryError(str(e)) from e
        if not added:
            log.info("Risposta %s già presente nella cronologia: non duplicata", out.id)

    async def on_event(self, event: dict):
        self.chat.notify(event["reply_to"].partition(":")[2], event.get("type"), event.get("text"))


def main():
    if not env_flag("WEBCHAT_ENABLED"):
        return idle("WEBCHAT_ENABLED=false: chat web spenta")
    code = os.getenv("WEBCHAT_ACCESS_CODE", "").strip()
    if not code:
        # Scelta esplicita: niente pagina del codice, chiunque raggiunga l'indirizzo può scrivere
        log.warning("WEBCHAT_ACCESS_CODE vuoto: chat web SENZA codice d'accesso, aperta a chiunque la raggiunga")
    elif not webchat.ACCESS_CODE_RE.match(code):
        # Un codice sbagliato non deve diventare "nessun codice": la chat non si avvia
        return idle("WEBCHAT_ACCESS_CODE non valido (servono 5 caratteri tra A-Z e 0-9; vuoto = senza codice): "
                    "chat web spenta")
    asyncio.run(run_channel(WebChannel(Bus("web"))))


if __name__ == "__main__":
    main()
