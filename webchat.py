"""Chat web (PWA): terzo canale accanto a Telegram e WhatsApp, con la stessa logica (bot.process_message).

Il condomino è riconosciuto da un cookie firmato: lo stesso browser ritrova sempre la stessa
conversazione e la stessa sessione Pi. Server separato dall'interfaccia di amministrazione
(dashboard.py), che resta raggiungibile solo in locale: qui ogni utente vede soltanto la sua chat.

API (tutte con il cookie):
  GET  /api/session   stato dell'accesso; senza codice d'accesso assegna subito il cookie
  POST /api/login     {"code": "..."} quando è impostato WEBCHAT_ACCESS_CODE
  GET  /api/messages  cronologia della conversazione
  POST /api/messages  {"text": "..."} nuovo messaggio
  GET  /api/events    Server-Sent Events: nuovi messaggi e indicatore "sta scrivendo"
"""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Awaitable, Callable

from aiohttp import web

log = logging.getLogger("condominio.webchat")

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "webchat")
# Unici file serviti: niente percorsi costruiti dalla richiesta
STATIC_FILES = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
    "/sw.js": ("sw.js", "text/javascript"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
}

COOKIE_NAME = "condominio_chat"
COOKIE_MAX_AGE = 365 * 24 * 3600
MAX_TEXT_CHARS = 4000        # oltre, rifiutato subito; process_message applica poi MAX_MESSAGE_CHARS
HISTORY_LIMIT = 300          # messaggi restituiti al caricamento della pagina
MAX_STREAMS_PER_CHAT = 5     # schede aperte contemporaneamente sulla stessa conversazione
HEARTBEAT = 20               # secondi tra i ping SSE (tengono aperta la connessione dietro i proxy)
LOGIN_MAX_FAILURES = 10      # tentativi errati del codice d'accesso per IP ogni LOGIN_WINDOW secondi
LOGIN_WINDOW = 600

# on_message(chat_id, text, send, typing): la stessa firma per ogni conversazione
OnMessage = Callable[[str, str, Callable[[str], Awaitable[None]], Callable[[], Awaitable[None]]], Awaitable[None]]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Conversation:
    """Cronologia (file JSONL) e connessioni aperte di una chat."""

    def __init__(self, chat_id: str, path: str):
        self.chat_id = chat_id
        self.path = path
        self.messages: list[dict] = []
        self.streams: set[asyncio.Queue] = set()
        self.typing = False
        self.busy = 0  # messaggi in elaborazione
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try:
                        self.messages.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass  # riga troncata da un arresto durante la scrittura

    @property
    def last_id(self) -> int:
        return self.messages[-1]["id"] if self.messages else 0

    def after(self, last_id: int) -> list[dict]:
        return [m for m in self.messages if m["id"] > last_id]

    def append(self, sender: str, text: str) -> dict:
        msg = {"id": self.last_id + 1, "from": sender, "text": text, "ts": _now()}
        self.messages.append(msg)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.broadcast("message", msg)
        return msg

    def set_typing(self, value: bool):
        if value != self.typing:
            self.typing = value
            self.broadcast("typing", {"typing": value})

    def broadcast(self, event: str, data: dict):
        for queue in self.streams:
            queue.put_nowait((event, data))


class WebChat:
    def __init__(self, data_dir: str, on_message: OnMessage, access_code: str | None = None,
                 secret: str | None = None, trust_proxy: bool = False):
        self.data_dir = data_dir
        # Dietro Traefik tutte le richieste arrivano dall'IP del proxy: l'IP vero è in X-Forwarded-For
        self.trust_proxy = trust_proxy
        self.on_message = on_message
        self.access_code = access_code or None
        os.makedirs(data_dir, exist_ok=True)
        # Cambiare il codice d'accesso invalida tutti i cookie già emessi
        self.key = self._load_secret(secret) + b"\0" + (self.access_code or "").encode()
        self.conversations: dict[str, Conversation] = {}
        self._login_failures: dict[str, deque] = defaultdict(deque)
        self._tasks: set[asyncio.Task] = set()

    def _load_secret(self, secret: str | None) -> bytes:
        if secret:
            return secret.encode()
        path = os.path.join(self.data_dir, "secret")
        try:
            with open(path, "rb") as f:
                return f.read().strip()
        except FileNotFoundError:
            value = secrets.token_hex(32).encode()
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(value)
            return value

    # --- Cookie --------------------------------------------------------------

    def _sign(self, token: str) -> str:
        return hmac.new(self.key, token.encode(), hashlib.sha256).hexdigest()[:32]

    def new_cookie(self) -> str:
        token = secrets.token_urlsafe(18)
        return f"{token}.{self._sign(token)}"

    def chat_id_of(self, cookie: str | None) -> str | None:
        """Id della chat per un cookie valido, altrimenti None. Il token non compare mai nell'id:
        l'id finisce nei log, nel database e nel nome della cartella della sessione Pi."""
        if not cookie or cookie.count(".") != 1:
            return None
        token, sig = cookie.split(".")
        if not token or not hmac.compare_digest(sig, self._sign(token)):
            return None
        return "web-" + hashlib.sha256(token.encode()).hexdigest()[:24]

    def _set_cookie(self, request: web.Request, response: web.Response, value: str):
        secure = request.secure or request.headers.get("X-Forwarded-Proto", "").lower() == "https"
        response.set_cookie(COOKIE_NAME, value, max_age=COOKIE_MAX_AGE, httponly=True,
                            samesite="Strict", secure=secure, path="/")

    # --- Conversazioni -------------------------------------------------------

    def conversation(self, chat_id: str) -> Conversation:
        conv = self.conversations.get(chat_id)
        if conv is None:
            conv = Conversation(chat_id, os.path.join(self.data_dir, f"{chat_id}.jsonl"))
            self.conversations[chat_id] = conv
        return conv

    def _release(self, conv: Conversation):
        """Libera la memoria di una conversazione che nessuno sta guardando: resta su disco."""
        if not conv.streams and not conv.busy:
            self.conversations.pop(conv.chat_id, None)

    async def _process(self, conv: Conversation, text: str):
        conv.busy += 1

        async def send(reply: str):
            conv.set_typing(False)
            conv.append("bot", reply)

        async def typing():
            conv.set_typing(True)

        try:
            await self.on_message(conv.chat_id, text, send, typing)
        except Exception:
            log.exception("Errore nella gestione del messaggio web: chat_id=%s", conv.chat_id)
        finally:
            conv.busy -= 1
            conv.set_typing(False)
            self._release(conv)

    # --- HTTP ----------------------------------------------------------------

    def _chat_id(self, request: web.Request) -> str:
        chat_id = self.chat_id_of(request.cookies.get(COOKIE_NAME))
        if chat_id is None:
            raise web.HTTPUnauthorized(text="Accesso non autorizzato")
        return chat_id

    def client_ip(self, request: web.Request) -> str:
        if self.trust_proxy:
            # L'ultimo elemento è quello aggiunto dal proxy: i precedenti li può scrivere il client
            forwarded = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
            if forwarded:
                return forwarded
        return request.remote or "?"

    def _login_blocked(self, ip: str) -> bool:
        q = self._login_failures[ip]
        now = time.monotonic()
        while q and now - q[0] > LOGIN_WINDOW:
            q.popleft()
        if not q:
            del self._login_failures[ip]
        return len(q) >= LOGIN_MAX_FAILURES

    async def _json_body(self, request: web.Request) -> dict:
        # Solo JSON: un form di un altro sito non può produrre questa richiesta (CSRF)
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(text="Serve application/json")
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise web.HTTPBadRequest(text="JSON non valido")
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="JSON non valido")
        return body

    async def session(self, request: web.Request) -> web.Response:
        cookie = request.cookies.get(COOKIE_NAME)
        if self.chat_id_of(cookie) is None:
            if self.access_code:
                return web.json_response({"authorized": False, "needs_code": True})
            cookie = self.new_cookie()
        response = web.json_response({"authorized": True, "needs_code": bool(self.access_code)})
        self._set_cookie(request, response, cookie)  # rinnova la scadenza a ogni visita
        return response

    async def login(self, request: web.Request) -> web.Response:
        ip = self.client_ip(request)
        if self._login_blocked(ip):
            raise web.HTTPTooManyRequests(text="Troppi tentativi: riprova più tardi")
        body = await self._json_body(request)
        code = body.get("code")
        if not self.access_code:
            ok = True
        else:
            ok = isinstance(code, str) and hmac.compare_digest(code.strip().encode(), self.access_code.encode())
        if not ok:
            self._login_failures[ip].append(time.monotonic())
            log.warning("Codice d'accesso errato dalla chat web (ip=%s)", ip)
            raise web.HTTPForbidden(text="Codice non valido")
        cookie = request.cookies.get(COOKIE_NAME)
        if self.chat_id_of(cookie) is None:
            cookie = self.new_cookie()
        response = web.json_response({"authorized": True})
        self._set_cookie(request, response, cookie)
        return response

    async def messages(self, request: web.Request) -> web.Response:
        conv = self.conversation(self._chat_id(request))
        data = {"messages": conv.messages[-HISTORY_LIMIT:], "typing": conv.typing}
        self._release(conv)
        return web.json_response(data, headers={"Cache-Control": "no-store"})

    async def post_message(self, request: web.Request) -> web.Response:
        chat_id = self._chat_id(request)
        text = (await self._json_body(request)).get("text")
        if not isinstance(text, str) or not text.strip():
            raise web.HTTPBadRequest(text="Messaggio vuoto")
        if len(text) > MAX_TEXT_CHARS:
            raise web.HTTPRequestEntityTooLarge(max_size=MAX_TEXT_CHARS, actual_size=len(text),
                                                text="Messaggio troppo lungo")
        conv = self.conversation(chat_id)
        msg = conv.append("user", text.strip())
        task = asyncio.create_task(self._process(conv, msg["text"]))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return web.json_response(msg, status=201)

    async def events(self, request: web.Request) -> web.StreamResponse:
        conv = self.conversation(self._chat_id(request))
        if len(conv.streams) >= MAX_STREAMS_PER_CHAT:
            self._release(conv)
            raise web.HTTPTooManyRequests(text="Troppe schede aperte")
        try:
            last_id = int(request.headers.get("Last-Event-ID") or request.query.get("after") or 0)
        except ValueError:
            last_id = 0

        queue: asyncio.Queue = asyncio.Queue()
        conv.streams.add(queue)
        response = web.StreamResponse(headers={
            "Content-Type": "text/event-stream", "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",  # nginx: niente buffer, gli eventi arrivano subito
        })
        try:
            await response.prepare(request)
            # Messaggi persi durante la disconnessione, poi lo stato attuale
            for msg in conv.after(last_id):
                await response.write(_sse("message", msg, msg["id"]))
            await response.write(_sse("typing", {"typing": conv.typing}))
            while True:
                try:
                    event, data = await asyncio.wait_for(queue.get(), HEARTBEAT)
                except asyncio.TimeoutError:
                    await response.write(b": ping\n\n")
                    continue
                await response.write(_sse(event, data, data.get("id") if event == "message" else None))
        except ConnectionResetError:
            pass  # scheda chiusa
        finally:
            conv.streams.discard(queue)
            self._release(conv)
        return response

    async def static(self, request: web.Request) -> web.FileResponse:
        name, content_type = STATIC_FILES[request.path]
        # Il service worker deve essere sempre aggiornato: è lui a gestire la cache dell'app
        cache = "no-cache" if name in ("index.html", "sw.js", "manifest.webmanifest") else "public, max-age=3600"
        return web.FileResponse(os.path.join(STATIC_DIR, name),
                                headers={"Content-Type": content_type, "Cache-Control": cache})

    def build_app(self) -> web.Application:
        app = web.Application(middlewares=[_security_headers], client_max_size=64 * 1024)
        for path in STATIC_FILES:
            app.router.add_get(path, self.static)
        app.router.add_get("/api/session", self.session)
        app.router.add_post("/api/login", self.login)
        app.router.add_get("/api/messages", self.messages)
        app.router.add_post("/api/messages", self.post_message)
        app.router.add_get("/api/events", self.events)
        app.on_shutdown.append(self._shutdown)
        return app

    async def _shutdown(self, _app):
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


def _sse(event: str, data: dict, event_id: int | None = None) -> bytes:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


@web.middleware
async def _security_headers(request, handler):
    response = await handler(request)
    response.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; img-src 'self' data:; object-src 'none'; "
                                "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


async def start(webchat: WebChat, port: int, host: str = "0.0.0.0") -> web.AppRunner:
    runner = web.AppRunner(webchat.build_app(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info("Chat web in ascolto sulla porta %s%s", port,
             " (con codice d'accesso)" if webchat.access_code else "")
    return runner
