"""Interfaccia web: QR di collegamento a WhatsApp, elenco dei messaggi e ispezione delle sessioni Pi. Solo lettura."""
import asyncio
import inspect
import json
import logging
import os
import re
from datetime import datetime

from aiohttp import web

log = logging.getLogger("condominio.dashboard")

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
INDEX_HTML = os.path.join(WEB_DIR, "index.html")
SESSIONS_HTML = os.path.join(WEB_DIR, "sessions.html")
MAX_MESSAGES = 200
# Nomi ammessi nelle URL delle sessioni: niente "/", "..", né file diversi dai .jsonl di Pi
# (nella stessa cartella c'è identita-portale.json, che non va esposto)
_DIR_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_FILE_RE = re.compile(r"^[A-Za-z0-9_.-]+\.jsonl$")


def _read_jsonl(path: str) -> list[dict]:
    entries = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                entries.append({"type": "invalid", "raw": line[:2000]})  # riga troncata da una scrittura in corso
    return entries


def summarize_session(entries: list[dict]) -> dict:
    """Totali di una sessione: costi, token, chiamate agli strumenti, modelli usati."""
    s = {"started": None, "updated": None, "cwd": None, "models": [], "user_messages": 0,
         "assistant_messages": 0, "tool_calls": 0, "tool_errors": 0, "errors": 0, "first_request": None,
         "tokens": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}, "cost": 0.0}
    for e in entries:
        ts = e.get("timestamp")
        if isinstance(ts, str):
            s["started"] = s["started"] or ts
            s["updated"] = ts
        if e.get("type") == "session":
            s["cwd"] = e.get("cwd")
        msg = e.get("message") if e.get("type") == "message" else None
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "user":
            s["user_messages"] += 1
            if s["first_request"] is None:
                text = " ".join(c.get("text", "") for c in msg.get("content") or [] if isinstance(c, dict))
                s["first_request"] = text[:200]
        elif role == "assistant":
            s["assistant_messages"] += 1
            model = msg.get("model")
            if model and model not in s["models"]:
                s["models"].append(model)
            s["tool_calls"] += sum(1 for c in msg.get("content") or [] if isinstance(c, dict) and c.get("type") == "toolCall")
            if msg.get("stopReason") in ("error", "aborted") or msg.get("errorMessage"):
                s["errors"] += 1
            usage = msg.get("usage") or {}
            for k in s["tokens"]:
                s["tokens"][k] += usage.get(k) or 0
            s["cost"] += (usage.get("cost") or {}).get("total") or 0
        elif role == "toolResult" and msg.get("isError"):
            s["tool_errors"] += 1
    return s


def list_sessions(sessions_dir: str) -> list[dict]:
    result = []
    if not os.path.isdir(sessions_dir):
        return result
    for chat in os.listdir(sessions_dir):
        chat_path = os.path.join(sessions_dir, chat)
        if not _DIR_RE.match(chat) or not os.path.isdir(chat_path):
            continue
        for name in os.listdir(chat_path):
            path = os.path.join(chat_path, name)
            if not _FILE_RE.match(name) or not os.path.isfile(path):
                continue
            try:
                summary = summarize_session(_read_jsonl(path))
            except OSError as exc:
                log.warning("Sessione illeggibile %s: %s", path, exc)
                continue
            result.append({"chat": chat, "file": name, "size": os.path.getsize(path), **summary})
    result.sort(key=lambda s: s["updated"] or "", reverse=True)
    return result


def read_session(sessions_dir: str, chat: str, name: str) -> list[dict] | None:
    if not _DIR_RE.match(chat) or chat in (".", "..") or not _FILE_RE.match(name):
        return None
    path = os.path.join(sessions_dir, chat, name)
    root = os.path.realpath(sessions_dir)
    if os.path.commonpath([root, os.path.realpath(path)]) != root or not os.path.isfile(path):
        return None
    return _read_jsonl(path)


def _json_default(value):
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Non serializzabile: {type(value)}")


def _json(data) -> web.Response:
    return web.json_response(data, dumps=lambda d: json.dumps(d, default=_json_default),
                             headers={"Cache-Control": "no-store"})


def build_app(store, get_status, sessions_dir: str | None = None) -> web.Application:
    """`get_status` restituisce (anche come coroutine) lo stato dei canali mostrato dalla pagina;
    `sessions_dir` è la cartella delle sessioni di Pi (una sottocartella per chat)."""

    async def index(_request):
        return web.FileResponse(INDEX_HTML, headers={"Cache-Control": "no-store"})

    async def status(_request):
        status = get_status()
        if inspect.isawaitable(status):  # nel core lo stato dei canali si legge da NATS
            status = await status
        return _json(status)

    async def messages(_request):
        return _json(await store.latest(MAX_MESSAGES))

    async def sessions_page(_request):
        return web.FileResponse(SESSIONS_HTML, headers={"Cache-Control": "no-store"})

    async def sessions(_request):
        if not sessions_dir:
            return _json([])
        return _json(await asyncio.to_thread(list_sessions, sessions_dir))

    async def session(request):
        if not sessions_dir:
            raise web.HTTPNotFound()
        entries = await asyncio.to_thread(read_session, sessions_dir,
                                          request.match_info["chat"], request.match_info["file"])
        if entries is None:
            raise web.HTTPNotFound()
        return _json({"summary": summarize_session(entries), "entries": entries})

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/api/status", status)
    app.router.add_get("/api/messages", messages)
    app.router.add_get("/sessioni", sessions_page)
    app.router.add_get("/api/sessions", sessions)
    app.router.add_get("/api/sessions/{chat}/{file}", session)
    return app


async def start(store, get_status, port: int, sessions_dir: str | None = None) -> web.AppRunner:
    runner = web.AppRunner(build_app(store, get_status, sessions_dir), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("Interfaccia web in ascolto sulla porta %s", port)
    return runner
