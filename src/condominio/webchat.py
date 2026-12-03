"""Chat web (PWA): terzo canale accanto a Telegram e WhatsApp (avviata da bot_web.py nel suo container).

Un messaggio inviato dal browser viene messo in coda per il core (`submit`) e mostrato nella
cronologia solo quando la coda l'ha accettato; la risposta arriva più tardi dalla coda in uscita
(`deliver`) e viene inviata ai browser aperti con Server-Sent Events.

Il condomino è riconosciuto da un cookie firmato: lo stesso browser ritrova sempre la stessa
conversazione e la stessa sessione Pi. Server separato dall'interfaccia di amministrazione
(dashboard.py), che resta raggiungibile solo in locale: qui ogni utente vede soltanto la sua chat.

API (tutte con il cookie):
  GET  /api/session   stato dell'accesso; senza codice d'accesso assegna subito il cookie
  POST /api/login     {"code": "..."} codice d'accesso (WEBCHAT_ACCESS_CODE, 5 caratteri A-Z/0-9);
                      esiste solo se il codice è impostato (altrimenti 404: non c'è pagina del codice)
  GET  /api/messages  cronologia della conversazione
  POST /api/messages  {"text": "..."} nuovo messaggio (503 se la coda non è raggiungibile)
  GET  /api/events    Server-Sent Events: nuovi messaggi e indicatore "sta scrivendo"

Messaggio di benvenuto (facoltativo, es. nella demo): se impostato, è il primo messaggio del bot
in ogni conversazione nuova, aggiunto quando il browser apre la chat per la prima volta. Lo vede
solo il condomino: non passa dalla coda e Pi non lo riceve.

Più amministratori (`MultiWebChat`): ognuno ha la sua chat, il suo codice d'accesso, il suo segreto e la
sua cartella. È l'indirizzo a dire di quale amministratore è la chat:
  /c/<nome utente>/   la chat di quell'amministratore
  /                   quella dell'amministratore scelto dall'admin (WEBCHAT_DEFAULT_USER), se c'è
Un cookie vale solo per la chat che l'ha emesso.

Context root (WEBCHAT_CONTEXT_ROOT, es. "/condominio"): app e API servite sotto quel prefisso
(/condominio/, /condominio/api/session...), per stare dietro un proxy che non lo toglie
(Contour in Kubernetes). Vuoto = radice del sito, come con Traefik in docker compose.
Le pagine usano solo percorsi relativi, quindi funzionano con qualsiasi prefisso.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Awaitable, Callable

from aiohttp import web

from condominio import PROJECT_DIR

log = logging.getLogger("condominio.webchat")

STATIC_DIR = os.path.join(PROJECT_DIR, "webchat")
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
    # Informativa privacy (URL richiesto da Meta per pubblicare l'app WhatsApp)
    "/privacy": ("privacy.html", "text/html"),
    "/privacy.css": ("privacy.css", "text/css"),
}

COOKIE_NAME = "condominio_chat"
COOKIE_MAX_AGE = 365 * 24 * 3600
MAX_TEXT_CHARS = 4000        # oltre, rifiutato subito; il core applica poi MAX_MESSAGE_CHARS
HISTORY_LIMIT = 300          # messaggi restituiti al caricamento della pagina
MAX_STREAMS_PER_CHAT = 5     # schede aperte contemporaneamente sulla stessa conversazione
HEARTBEAT = 20               # secondi tra i ping SSE (tengono aperta la connessione dietro i proxy)
LOGIN_MAX_FAILURES = 10      # tentativi errati del codice d'accesso per IP ogni LOGIN_WINDOW secondi
LOGIN_WINDOW = 600
ACCESS_CODE_RE = re.compile(r"^[A-Z0-9]{5}$")  # formato di WEBCHAT_ACCESS_CODE: 5 lettere maiuscole o cifre
CHAT_ID_RE = re.compile(r"^web-[0-9a-f]{24}$")  # vedi chat_id_of: diventa il nome di un file
TYPING_TTL = 360             # "sta scrivendo" si spegne da solo se la risposta non arriva (es. core fermo)

# submit(chat_id, text, msg_id): mette il messaggio in coda; solleva un'eccezione se non ci riesce
Submit = Callable[[str, str, str], Awaitable[None]]


def normalize_context_root(value: str | None) -> str:
    """"" (radice) oppure "/prefisso" senza "/" finale: "condominio/" -> "/condominio"."""
    value = (value or "").strip().strip("/")
    if not value:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9._~-]+(/[A-Za-z0-9._~-]+)*", value):
        raise ValueError(f"context root non valido: {value!r}")
    return "/" + value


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
        self._typing_timer: asyncio.TimerHandle | None = None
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

    def has_reply_to(self, msg_id: str) -> bool:
        return any(m.get("reply_to") == msg_id for m in reversed(self.messages))

    def append(self, sender: str, text: str, **extra) -> dict:
        msg = {"id": self.last_id + 1, "from": sender, "text": text, "ts": _now(), **extra}
        self.messages.append(msg)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.broadcast("message", msg)
        return msg

    def set_typing(self, value: bool):
        if self._typing_timer is not None:
            self._typing_timer.cancel()
            self._typing_timer = None
        if value:
            self._typing_timer = asyncio.get_running_loop().call_later(TYPING_TTL, self.set_typing, False)
        if value != self.typing:
            self.typing = value
            self.broadcast("typing", {"typing": value})

    def broadcast(self, event: str, data: dict):
        for queue in self.streams:
            queue.put_nowait((event, data))


class WebChat:
    def __init__(self, data_dir: str, submit: Submit, access_code: str | None = None,
                 secret: str | None = None, trust_proxy: bool = False, context_root: str = "",
                 welcome: str | None = None):
        self.data_dir = data_dir
        self.welcome = (welcome or "").strip() or None
        self.context_root = normalize_context_root(context_root)
        # Dietro Traefik tutte le richieste arrivano dall'IP del proxy: l'IP vero è in X-Forwarded-For
        self.trust_proxy = trust_proxy
        self.submit = submit
        os.makedirs(data_dir, exist_ok=True)
        self._secret = self._load_secret(secret)
        self.set_access_code(access_code)
        self.conversations: dict[str, Conversation] = {}
        self._login_failures: dict[str, deque] = defaultdict(deque)

    def set_access_code(self, access_code: str | None):
        """Cambiare il codice d'accesso invalida tutti i cookie già emessi."""
        self.access_code = access_code or None
        self.key = self._secret + b"\0" + (self.access_code or "").encode()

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

    def request_cookie(self, request: web.Request) -> str | None:
        """Il cookie della chat valido fra quelli ricevuti. Il browser può mandarne più d'uno con lo
        stesso nome (es. uno vecchio con Path=/ dalla chat alla radice del sito, con compose, e
        quello di /condominio/): request.cookies ne terrebbe solo l'ultimo, cioè quello vecchio."""
        values = [v for k, _, v in (part.strip().partition("=")
                                    for header in request.headers.getall("Cookie", [])
                                    for part in header.split(";")) if k == COOKIE_NAME]
        return next((v for v in values if self.chat_id_of(v)), values[0] if values else None)

    def _set_cookie(self, request: web.Request, response: web.Response, value: str):
        secure = request.secure or request.headers.get("X-Forwarded-Proto", "").lower() == "https"
        response.set_cookie(COOKIE_NAME, value, max_age=COOKIE_MAX_AGE, httponly=True,
                            samesite="Strict", secure=secure, path=self.context_root + "/")

    # --- Conversazioni -------------------------------------------------------

    def conversation(self, chat_id: str) -> Conversation:
        conv = self.conversations.get(chat_id)
        if conv is None:
            conv = Conversation(chat_id, os.path.join(self.data_dir, f"{chat_id}.jsonl"))
            self.conversations[chat_id] = conv
        return conv

    def _greet(self, conv: Conversation):
        """Messaggio di benvenuto in una conversazione ancora vuota (una volta sola: resta su disco)."""
        if self.welcome and not conv.messages:
            conv.append("bot", self.welcome, welcome=True)

    def _release(self, conv: Conversation):
        """Libera la memoria di una conversazione che nessuno sta guardando: resta su disco."""
        if not conv.streams and not conv.typing:
            self.conversations.pop(conv.chat_id, None)

    def deliver(self, chat_id: str, text: str, in_reply_to: str | None = None) -> bool:
        """Aggiunge una risposta del bot. Una risposta già presente (stesso `in_reply_to`, consegnata
        di nuovo dalla coda dopo un riavvio) non viene duplicata: restituisce False."""
        if not CHAT_ID_RE.match(chat_id):
            raise ValueError(f"chat_id non valido: {chat_id!r}")
        conv = self.conversation(chat_id)
        try:
            if in_reply_to and conv.has_reply_to(in_reply_to):
                return False
            conv.set_typing(False)
            conv.append("bot", text, **({"reply_to": in_reply_to} if in_reply_to else {}))
            return True
        finally:
            self._release(conv)

    def notify(self, chat_id: str, kind: str, text: str | None = None):
        """Eventi del core senza garanzie: "typing" o "wait" (avviso che la risposta tarda)."""
        if not CHAT_ID_RE.match(chat_id):
            return
        conv = self.conversation(chat_id)
        if kind == "wait" and text:
            conv.append("bot", text)
        if kind in ("typing", "wait"):
            conv.set_typing(True)
        self._release(conv)

    # --- HTTP ----------------------------------------------------------------

    def _chat_id(self, request: web.Request) -> str:
        chat_id = self.chat_id_of(self.request_cookie(request))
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
        cookie = self.request_cookie(request)
        if self.chat_id_of(cookie) is None:
            if self.access_code:
                return web.json_response({"authorized": False, "needs_code": True})
            cookie = self.new_cookie()
        response = web.json_response({"authorized": True, "needs_code": bool(self.access_code)})
        self._set_cookie(request, response, cookie)  # rinnova la scadenza a ogni visita
        return response

    async def login(self, request: web.Request) -> web.Response:
        if not self.access_code:
            raise web.HTTPNotFound()  # chat senza codice: non c'è niente da verificare
        ip = self.client_ip(request)
        if self._login_blocked(ip):
            raise web.HTTPTooManyRequests(text="Troppi tentativi: riprova più tardi")
        body = await self._json_body(request)
        code = body.get("code")
        ok = isinstance(code, str) and hmac.compare_digest(code.strip().upper().encode(), self.access_code.encode())
        if not ok:
            self._login_failures[ip].append(time.monotonic())
            log.warning("Codice d'accesso errato dalla chat web (ip=%s)", ip)
            raise web.HTTPForbidden(text="Codice non valido")
        cookie = self.request_cookie(request)
        if self.chat_id_of(cookie) is None:
            cookie = self.new_cookie()
        response = web.json_response({"authorized": True})
        self._set_cookie(request, response, cookie)
        return response

    async def messages(self, request: web.Request) -> web.Response:
        conv = self.conversation(self._chat_id(request))
        self._greet(conv)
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
        text = text.strip()
        msg_id = uuid.uuid4().hex
        try:
            await self.submit(chat_id, text, msg_id)
        except Exception:
            log.exception("Messaggio web non messo in coda: chat_id=%s", chat_id)
            raise web.HTTPServiceUnavailable(text="Servizio momentaneamente non disponibile: riprova")
        # In cronologia solo dopo che la coda l'ha accettato: ciò che l'utente vede verrà elaborato
        conv = self.conversation(chat_id)
        msg = conv.append("user", text, msg_id=msg_id)
        self._release(conv)
        return web.json_response(msg, status=201)

    async def events(self, request: web.Request) -> web.StreamResponse:
        conv = self.conversation(self._chat_id(request))
        self._greet(conv)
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

    async def static(self, request: web.Request, path: str | None = None) -> web.FileResponse:
        name, content_type = STATIC_FILES[request.path[len(self.context_root):] if path is None else path]
        # Il service worker deve essere sempre aggiornato: è lui a gestire la cache dell'app
        cache = "no-cache" if name in ("index.html", "privacy.html", "sw.js", "manifest.webmanifest") else "public, max-age=3600"
        return web.FileResponse(os.path.join(STATIC_DIR, name),
                                headers={"Content-Type": content_type, "Cache-Control": cache})

    async def dispatch(self, request: web.Request, path: str) -> web.StreamResponse:
        """Richiesta per questa chat; `path` è il percorso senza il prefisso."""
        if request.method in ("GET", "HEAD") and path in STATIC_FILES:
            return await self.static(request, path)
        handler = {("GET", "/api/session"): self.session, ("POST", "/api/login"): self.login,
                   ("GET", "/api/messages"): self.messages, ("POST", "/api/messages"): self.post_message,
                   ("GET", "/api/events"): self.events}.get((request.method, path))
        if handler is None:
            raise web.HTTPNotFound()
        return await handler(request)

    def build_app(self) -> web.Application:
        app = web.Application(middlewares=[_security_headers], client_max_size=64 * 1024)
        root = self.context_root
        for path in STATIC_FILES:
            app.router.add_get(root + path, self.static)
        if root:
            # "/condominio" senza "/" finale: i percorsi relativi della pagina non funzionerebbero
            app.router.add_get(root, self._to_root)
        app.router.add_get(root + "/api/session", self.session)
        app.router.add_post(root + "/api/login", self.login)
        app.router.add_get(root + "/api/messages", self.messages)
        app.router.add_post(root + "/api/messages", self.post_message)
        app.router.add_get(root + "/api/events", self.events)
        return app

    async def _to_root(self, request: web.Request) -> web.Response:
        raise web.HTTPPermanentRedirect(self.context_root + "/")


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


class MultiWebChat:
    """Una WebChat per amministratore, create e aggiornate secondo le impostazioni."""

    def __init__(self, data_dir: str, submit, registry, *, trust_proxy: bool = False, context_root: str = ""):
        """`submit(user_id, chat_id, text, msg_id)` mette il messaggio in coda."""
        self.data_dir, self.submit, self.registry = data_dir, submit, registry
        self.trust_proxy = trust_proxy
        self.context_root = normalize_context_root(context_root)
        self.chats: dict[tuple[int, str], WebChat] = {}   # (user_id, prefisso)
        os.makedirs(data_dir, exist_ok=True)

    def adopt_legacy(self) -> None:
        """Conversazioni e segreto precedenti al multi-amministratore: passano a chi l'admin ha indicato,
        così i condomini ritrovano la loro chat."""
        owner = self.registry.legacy_owner
        if owner is None:
            return
        target = os.path.join(self.data_dir, str(owner))
        for name in os.listdir(self.data_dir):
            if name == "secret" or (name.startswith("web-") and name.endswith(".jsonl")):
                os.makedirs(target, exist_ok=True)
                dest = os.path.join(target, name)
                if not os.path.exists(dest):
                    os.replace(os.path.join(self.data_dir, name), dest)

    def enabled(self, tenant) -> bool:
        # Un codice non valido non deve diventare "nessun codice": la chat resta spenta
        code = tenant.get("WEBCHAT_ACCESS_CODE")
        return (self.registry.system_flag("WEBCHAT_ENABLED") and tenant.flag("WEBCHAT_ENABLED")
                and (not code or bool(ACCESS_CODE_RE.match(code))))

    def chat(self, tenant, prefix: str | None = None) -> WebChat:
        """La chat dell'amministratore raggiunta con `prefix` (il cookie vale solo sotto quel percorso)."""
        prefix = self.prefix(tenant) if prefix is None else prefix
        code, welcome = tenant.get("WEBCHAT_ACCESS_CODE"), tenant.get("WEBCHAT_WELCOME").strip() or None
        key = (tenant.id, prefix)
        chat = self.chats.get(key)
        if chat is None:
            async def submit(chat_id, text, msg_id, user_id=tenant.id):
                await self.submit(user_id, chat_id, text, msg_id)
            chat = self.chats[key] = WebChat(os.path.join(self.data_dir, str(tenant.id)), submit, access_code=code,
                                             trust_proxy=self.trust_proxy, context_root=prefix)
            # Le conversazioni sono dell'amministratore, qualunque sia l'indirizzo usato per aprirle
            for (user_id, _), other in self.chats.items():
                if user_id == tenant.id:
                    chat.conversations = other.conversations
                    break
        chat.set_access_code(code)
        chat.welcome = welcome
        return chat

    def prefix(self, tenant) -> str:
        return f"{self.context_root}/c/{tenant.username}"

    def resolve(self, path: str) -> tuple[WebChat | None, str]:
        """(chat, percorso al suo interno); None se nessun amministratore risponde a quell'indirizzo."""
        if self.context_root:
            if not (path + "/").startswith(self.context_root + "/"):
                return None, ""
            path = path[len(self.context_root):]
        m = re.fullmatch(r"/c/([a-z0-9][a-z0-9._-]{2,39})(/.*)?", path)
        if m:
            tenant = self.registry.by_username(m.group(1))
            if tenant is None or not self.enabled(tenant):
                return None, ""
            return self.chat(tenant), m.group(2) or ""
        tenant = self.registry.by_username(self.registry.system.get("WEBCHAT_DEFAULT_USER") or "")
        if tenant is None or not self.enabled(tenant):
            return None, path
        return self.chat(tenant, self.context_root), path

    async def handle(self, request: web.Request) -> web.StreamResponse:
        chat, path = self.resolve(request.path)
        if chat is None:
            # L'informativa privacy serve anche senza chat (la richiede Meta per l'app WhatsApp)
            if request.method in ("GET", "HEAD") and path in ("/privacy", "/privacy.css"):
                name, content_type = STATIC_FILES[path]
                return web.FileResponse(os.path.join(STATIC_DIR, name), headers={"Content-Type": content_type})
            raise web.HTTPNotFound(text="Indirizzo non valido: usa quello ricevuto dal tuo amministratore.")
        if not path:  # senza "/" finale i percorsi relativi della pagina non funzionerebbero
            raise web.HTTPPermanentRedirect(chat.context_root + "/")
        return await chat.dispatch(request, path)

    def build_app(self) -> web.Application:
        app = web.Application(middlewares=[_security_headers], client_max_size=64 * 1024)
        app.router.add_get("/healthz", lambda _r: web.Response(text="ok"))
        app.router.add_route("*", "/{path:.*}", self.handle)
        return app


async def start(webchat: "WebChat | MultiWebChat", port: int, host: str = "0.0.0.0") -> web.AppRunner:
    runner = web.AppRunner(webchat.build_app(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info("Chat web in ascolto sulla porta %s, percorso %s/", port, webchat.context_root)
    return runner
