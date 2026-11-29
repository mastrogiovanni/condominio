"""Password, sessioni e protezioni comuni alle due interfacce."""
import hashlib
import hmac
import re
import secrets
import string
import time

from aiohttp import web

# scrypt con parametri da OWASP (n=2^14, r=8, p=1): ~16 MB di memoria per verifica
_N, _R, _P, _DKLEN = 2 ** 14, 8, 1, 32
PASSWORD_MIN = 10
# Un cookie per dashboard: sullo stesso host (porte locali o percorsi sotto Traefik) non si sovrascrivono
SESSION_COOKIE = "gi_sessione"
ADMIN_COOKIE = "gi_admin"
SESSION_HOURS = 12


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=_DKLEN)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    try:
        algo, n, r, p, salt, dk = (stored or "").split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(dk) // 2)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got.hex(), dk)


# Hash fittizio per non rivelare, dai tempi di risposta, se un nome utente esiste
DUMMY_HASH = hash_password(secrets.token_hex(8))


def genera_password(lunghezza: int = 14) -> str:
    """Password leggibile da dettare al telefono: niente 0/O, 1/l/I."""
    alfabeto = "".join(c for c in string.ascii_letters + string.digits if c not in "0O1lI")
    return "".join(secrets.choice(alfabeto) for _ in range(lunghezza))


def controlla_password(password: str) -> str | None:
    """Messaggio d'errore, o None se la password va bene."""
    if len(password) < PASSWORD_MIN:
        return f"la password deve avere almeno {PASSWORD_MIN} caratteri"
    if len(password) > 200:
        return "password troppo lunga"
    return None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    """Nel database c'è solo l'hash del token: una copia del db non apre sessioni."""
    return hashlib.sha256(token.encode()).hexdigest()


class Throttle:
    """Limita i tentativi di login falliti per chiave (IP o nome utente)."""

    def __init__(self, max_failures: int = 8, window: float = 900):
        self.max, self.window = max_failures, window
        self.failures: dict[str, list[float]] = {}

    def _recent(self, key: str) -> list[float]:
        now = time.monotonic()
        lst = [t for t in self.failures.get(key, []) if now - t < self.window]
        if lst:
            self.failures[key] = lst
        else:
            self.failures.pop(key, None)
        return lst

    def blocked(self, *keys: str) -> bool:
        return any(len(self._recent(k)) >= self.max for k in keys)

    def fail(self, *keys: str):
        for k in keys:
            self.failures.setdefault(k, []).append(time.monotonic())

    def reset(self, *keys: str):
        for k in keys:
            self.failures.pop(k, None)


TRUST_PROXY = web.AppKey("trust_proxy", bool)
_PREFIX_RE = re.compile(r"^/[A-Za-z0-9/_-]{0,100}$")


def via_proxy(request: web.Request) -> bool:
    """La richiesta è arrivata da internet attraverso Traefik (che aggiunge sempre X-Forwarded-For)."""
    return "X-Forwarded-For" in request.headers


def client_ip(request: web.Request) -> str:
    # Dietro Traefik tutte le richieste arrivano dall'IP del proxy: l'IP vero è l'ultimo di X-Forwarded-For
    if request.app.get(TRUST_PROXY):
        forwarded = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
        if forwarded:
            return forwarded
    return request.remote or "?"


def cookie_path(request: web.Request) -> str:
    """Percorso del cookie: il prefisso tolto da Traefik (X-Forwarded-Prefix, es. /interventi/admin)."""
    prefix = request.headers.get("X-Forwarded-Prefix", "")
    if not _PREFIX_RE.match(prefix):
        return "/"
    return prefix.rstrip("/") + "/"


CSP = ("default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


@web.middleware
async def security_middleware(request: web.Request, handler):
    # Le richieste che modificano dati devono venire dalle nostre pagine: oltre al cookie
    # SameSite=Strict, si chiede un'intestazione che un form di un altro sito non può aggiungere.
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("X-Requested-With") != "gi":
        return web.json_response({"errore": "richiesta non ammessa"}, status=403)
    try:
        resp = await handler(request)
    except web.HTTPException as e:
        resp = e
        if e.status >= 400 and request.path.startswith("/api/") and e.content_type != "application/json":
            resp = web.json_response({"errore": e.reason}, status=e.status)
    resp.headers.setdefault("Content-Security-Policy", CSP)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    if request.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


def set_session_cookie(resp: web.StreamResponse, request: web.Request, name: str, token: str, secure: bool):
    # Secure anche quando Traefik dice che il browser è in HTTPS
    secure = secure or request.headers.get("X-Forwarded-Proto") == "https"
    resp.set_cookie(name, token, httponly=True, samesite="Strict", secure=secure,
                    max_age=SESSION_HOURS * 3600, path=cookie_path(request))


def clear_session_cookie(resp: web.StreamResponse, request: web.Request, name: str):
    resp.del_cookie(name, path=cookie_path(request))
