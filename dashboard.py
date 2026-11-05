"""Interfaccia web: QR di collegamento a WhatsApp ed elenco dei messaggi. Solo lettura."""
import json
import logging
import os
from datetime import datetime

from aiohttp import web

log = logging.getLogger("condominio.dashboard")

INDEX_HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "index.html")
MAX_MESSAGES = 200


def _json_default(value):
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Non serializzabile: {type(value)}")


def _json(data) -> web.Response:
    return web.json_response(data, dumps=lambda d: json.dumps(d, default=_json_default),
                             headers={"Cache-Control": "no-store"})


def build_app(store, get_status) -> web.Application:
    """`get_status` restituisce lo stato di WhatsApp mostrato dalla pagina."""

    async def index(_request):
        return web.FileResponse(INDEX_HTML, headers={"Cache-Control": "no-store"})

    async def status(_request):
        return _json(get_status())

    async def messages(_request):
        return _json(await store.latest(MAX_MESSAGES))

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/api/status", status)
    app.router.add_get("/api/messages", messages)
    return app


async def start(store, get_status, port: int) -> web.AppRunner:
    runner = web.AppRunner(build_app(store, get_status), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("Interfaccia web in ascolto sulla porta %s", port)
    return runner
