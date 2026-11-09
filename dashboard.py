"""Interfaccia di amministrazione: home con le spiegazioni, collegamento a WhatsApp (QR),
conversazioni in solo testo, dettaglio delle sessioni Pi. Pagine in web/, menu comune in admin.js.

Le uniche scritture: cancellare l'identità CedHouse di una chat o la sua trascrizione Pi."""
import asyncio
import inspect
import json
import logging
import os
import re
from datetime import datetime
from urllib.parse import urlsplit

from aiohttp import web

log = logging.getLogger("condominio.dashboard")

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
HOME_HTML = os.path.join(WEB_DIR, "home.html")
WHATSAPP_HTML = os.path.join(WEB_DIR, "whatsapp.html")
# File comuni alle pagine (stile e menu a sinistra)
ASSETS = {"admin.css": "text/css", "admin.js": "text/javascript"}
SESSIONS_HTML = os.path.join(WEB_DIR, "sessions.html")
CONVERSATIONS_HTML = os.path.join(WEB_DIR, "conversations.html")
IDENTITY_FILE = "identita-portale.json"  # scritto da harness/cedhouse.ts
CHAT_PREFIX = "chat-"  # cartelle create da pi_harness.PiSession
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


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text")


def conversation(entries: list[dict]) -> list[dict]:
    """Solo il testo scambiato: ogni richiesta del condomino e la risposta finale del bot.

    Niente strumenti, ragionamento o testi intermedi: il condomino riceve solo il testo dell'ultimo
    messaggio del modello di ogni turno (come pi_harness). Un turno finito in errore ha `error`.
    """
    result, last = [], None
    def close_turn():
        if last is None:
            return
        failed = last.get("stopReason") in ("error", "aborted")
        text = "" if failed else _text_of(last.get("content")).strip()
        result.append({"role": "bot", "text": text, "timestamp": last_ts,
                       **({"error": True} if failed or not text else {})})
    last_ts = None
    for e in entries:
        msg = e.get("message") if e.get("type") == "message" else None
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "user":
            close_turn()
            last = None
            result.append({"role": "user", "text": _text_of(msg.get("content")), "timestamp": e.get("timestamp")})
        elif msg.get("role") == "assistant" and result:
            last, last_ts = msg, e.get("timestamp")
    close_turn()
    return result


def _chat_dir(sessions_dir: str, chat: str) -> str | None:
    """Cartella di una chat del bot (chat-<id>), o None se il nome non è valido o non esiste."""
    if not _DIR_RE.match(chat) or not chat.startswith(CHAT_PREFIX) or len(chat) == len(CHAT_PREFIX):
        return None
    path = os.path.join(sessions_dir, chat)
    return path if os.path.isdir(path) and not os.path.islink(path) else None


def read_identity(sessions_dir: str, chat: str) -> dict | None:
    """Identità CedHouse dichiarata nella chat (nome, condominio, tentativi), se c'è."""
    path = _chat_dir(sessions_dir, chat)
    if not path or not os.path.isfile(os.path.join(path, IDENTITY_FILE)):
        return None
    try:
        with open(os.path.join(path, IDENTITY_FILE), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {"invalid": True}
    return {k: data.get(k) for k in ("soggetto", "condominio", "tentativi", "data")}


def clear_identity(sessions_dir: str, chat: str) -> bool | None:
    """Cancella solo l'identità; None se la chat non esiste, False se non c'era nulla da cancellare."""
    path = _chat_dir(sessions_dir, chat)
    if not path:
        return None
    try:
        os.remove(os.path.join(path, IDENTITY_FILE))
    except FileNotFoundError:
        return False
    return True


def clear_messages(sessions_dir: str, chat: str) -> int | None:
    """Cancella tutte le trascrizioni Pi della chat (con --continue Pi riprenderebbe la precedente).

    Identità e segnalazioni restano. Restituisce i file eliminati, None se la chat non esiste."""
    path = _chat_dir(sessions_dir, chat)
    if not path:
        return None
    removed = 0
    for name in os.listdir(path):
        full = os.path.join(path, name)
        if _FILE_RE.match(name) and os.path.isfile(full) and not os.path.islink(full):
            os.remove(full)
            removed += 1
    return removed


def _json_default(value):
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Non serializzabile: {type(value)}")


def _json(data) -> web.Response:
    return web.json_response(data, dumps=lambda d: json.dumps(d, default=_json_default),
                             headers={"Cache-Control": "no-store"})


def _same_origin(request: web.Request) -> bool:
    """Le richieste che modificano dati devono venire da questa stessa interfaccia (niente CSRF)."""
    origin = request.headers.get("Origin")
    if origin is None:
        return request.headers.get("Sec-Fetch-Site") in (None, "same-origin")
    return urlsplit(origin).netloc == request.host


def build_app(get_status, sessions_dir: str | None = None, pool=None) -> web.Application:
    """`get_status` restituisce (anche come coroutine) lo stato dei canali mostrato dalla pagina;
    `sessions_dir` è la cartella delle sessioni di Pi (una sottocartella per chat); `pool` è il
    SessionPool del core: serve a fermare Pi di una chat prima di cancellarne i file."""

    def page(path):
        async def handler(_request):
            return web.FileResponse(path, headers={"Cache-Control": "no-store"})
        return handler

    async def asset(request):
        name = request.match_info["name"]
        if name not in ASSETS:
            raise web.HTTPNotFound()
        return web.FileResponse(os.path.join(WEB_DIR, name),
                                headers={"Cache-Control": "no-cache", "Content-Type": ASSETS[name]})

    async def status(_request):
        status = get_status()
        if inspect.isawaitable(status):  # nel core lo stato dei canali si legge da NATS
            status = await status
        return _json(status)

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
        chat = request.match_info["chat"]
        identity = await asyncio.to_thread(read_identity, sessions_dir, chat)
        return _json({"summary": summarize_session(entries), "entries": entries, "identity": identity,
                      "can_clear": pool is not None and chat.startswith(CHAT_PREFIX)})

    async def conversations_page(_request):
        return web.FileResponse(CONVERSATIONS_HTML, headers={"Cache-Control": "no-store"})

    async def conversation_api(request):
        if not sessions_dir:
            raise web.HTTPNotFound()
        entries = await asyncio.to_thread(read_session, sessions_dir,
                                          request.match_info["chat"], request.match_info["file"])
        if entries is None:
            raise web.HTTPNotFound()
        return _json({"messages": conversation(entries)})

    async def _clear(request, action, what):
        if not _same_origin(request):
            raise web.HTTPForbidden(text="richiesta da un'altra origine")
        if not sessions_dir or pool is None:
            raise web.HTTPNotFound()
        chat = request.match_info["chat"]
        if not await asyncio.to_thread(_chat_dir, sessions_dir, chat):
            raise web.HTTPNotFound()
        try:
            # Pi fermo e bloccato: altrimenti riscriverebbe identità e trascrizione che ha in memoria
            async with pool.exclusive(chat[len(CHAT_PREFIX):]):
                result = await asyncio.to_thread(action, sessions_dir, chat)
        except TimeoutError:
            raise web.HTTPConflict(text="la chat sta elaborando una risposta: riprovare tra poco")
        log.warning("Amministrazione: cancellazione %s della chat %s (%s)", what, chat, result)
        return result

    async def delete_identity(request):
        return _json({"removed": await _clear(request, clear_identity, "identità")})

    async def delete_messages(request):
        return _json({"removed_files": await _clear(request, clear_messages, "messaggi")})

    app = web.Application()
    app.router.add_get("/", page(HOME_HTML))
    app.router.add_get("/whatsapp", page(WHATSAPP_HTML))
    app.router.add_get("/{name:admin\\.(?:css|js)}", asset)
    app.router.add_get("/api/status", status)
    app.router.add_get("/sessioni", sessions_page)
    app.router.add_get("/api/sessions", sessions)
    app.router.add_get("/api/sessions/{chat}/{file}", session)
    app.router.add_get("/conversazioni", conversations_page)
    app.router.add_get("/api/conversations/{chat}/{file}", conversation_api)
    app.router.add_delete("/api/chats/{chat}/identity", delete_identity)
    app.router.add_delete("/api/chats/{chat}/messages", delete_messages)
    return app


async def start(get_status, port: int, sessions_dir: str | None = None, pool=None) -> web.AppRunner:
    runner = web.AppRunner(build_app(get_status, sessions_dir, pool), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("Interfaccia web in ascolto sulla porta %s", port)
    return runner
