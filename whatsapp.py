"""Gestione del ponte WhatsApp (whatsapp-bridge/bridge.js) come sottoprocesso JSONL."""
import asyncio
import json
import logging
import os
import uuid

log = logging.getLogger("condominio.whatsapp")

SEND_TIMEOUT = 30
RESTART_DELAY = 5


class WhatsAppBridge:
    """Avvia il ponte, lo riavvia se cade, ne espone lo stato e inoltra i messaggi a `on_message`."""

    def __init__(self, bridge_dir: str, auth_dir: str, on_message):
        self.bridge_dir = bridge_dir
        self.auth_dir = auth_dir
        self.on_message = on_message
        self.status = {"state": "connecting", "qr": None, "me": None}
        self.process = None
        self._pending: dict[str, asyncio.Future] = {}
        self._tasks: set[asyncio.Task] = set()

    def _env(self) -> dict:
        # Come per Pi: niente chiavi API né token nel processo del ponte
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TZ") if k in os.environ}
        env["WHATSAPP_AUTH_DIR"] = self.auth_dir
        if "WHATSAPP_REPLY_DELAY_MS" in os.environ:
            env["WHATSAPP_REPLY_DELAY_MS"] = os.environ["WHATSAPP_REPLY_DELAY_MS"]
        return env

    def _spawn(self, coro):
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def run(self):
        while True:
            self.process = await asyncio.create_subprocess_exec(
                "node", "bridge.js",
                cwd=self.bridge_dir,
                env=self._env(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=1024 * 1024,
            )
            log.info("Ponte WhatsApp avviato (pid=%s)", self.process.pid)
            self._spawn(self._log_stderr(self.process))
            try:
                await self._read_events(self.process)
                rc = await self.process.wait()
            finally:
                self.stop()
            log.error("Ponte WhatsApp terminato (codice %s): riavvio tra %ss", rc, RESTART_DELAY)
            self.status = {"state": "connecting", "qr": None, "me": None}
            await asyncio.sleep(RESTART_DELAY)

    async def _log_stderr(self, process):
        async for line in process.stderr:
            log.warning("BRIDGE: %s", line.decode("utf-8", errors="replace").rstrip())

    async def _read_events(self, process):
        async for raw in process.stdout:
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                log.warning("Riga non JSON dal ponte: %r", raw[:200])
                continue
            etype = event.get("type")
            if etype == "status":
                self._set_status(event)
            elif etype == "message":
                self._spawn(self._dispatch(event))
            elif etype == "send_result":
                future = self._pending.pop(event.get("id"), None)
                if future and not future.done():
                    if event.get("ok"):
                        future.set_result(None)
                    else:
                        future.set_exception(RuntimeError(event.get("error") or "invio fallito"))

    def _set_status(self, event: dict):
        if event["state"] != self.status["state"]:
            log.info("Stato WhatsApp: %s", event["state"])
        self.status = {"state": event["state"], "qr": event.get("qr"), "me": event.get("me")}

    async def _dispatch(self, event: dict):
        try:
            await self.on_message(event)
        except Exception:
            log.exception("Errore nella gestione del messaggio WhatsApp")

    async def send(self, jid: str, text: str, line: str = ""):
        """Invia un messaggio e attende la conferma del ponte; solleva un'eccezione se fallisce."""
        if self.status["state"] != "open":
            raise RuntimeError("WhatsApp non connesso")
        request_id = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        line = json.dumps({"type": "send", "id": request_id, "jid": jid, "text": text}, ensure_ascii=False)
        try:
            self.process.stdin.write((line + "\n").encode("utf-8"))
            await self.process.stdin.drain()
            await asyncio.wait_for(future, SEND_TIMEOUT)
        finally:
            self._pending.pop(request_id, None)

    def stop(self):
        if self.process is not None and self.process.returncode is None:
            self.process.kill()

    async def close(self):
        self.stop()
        if self.process is not None:
            await self.process.wait()
