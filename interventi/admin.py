"""Interfaccia di amministrazione: registra gli amministratori di condominio (AC) e ne gestisce le
credenziali. Porta a sé (INTERVENTI_ADMIN_PORT) su 127.0.0.1, e da internet tramite Traefik su
https://PUBLIC_HOST/interventi/admin/.

Con INTERVENTI_ADMIN_PASSWORD impostata chiede la password; senza, è aperta a chi raggiunge la porta
locale (come l'interfaccia di amministrazione del core) e rifiutata a chi arriva da Traefik."""
import hmac
import logging
import re
from datetime import datetime, timedelta, timezone

import asyncpg
from aiohttp import web

from . import auth
from .web_common import Invalido, body, errore, intero, invalid_middleware, ok, page, rows, static, testo

log = logging.getLogger("interventi.admin")

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,39}$")
POOL = web.AppKey("pool", asyncpg.Pool)
CONFIG = web.AppKey("config", dict)
THROTTLE = web.AppKey("throttle", auth.Throttle)


async def _is_admin(request) -> bool:
    cfg = request.app[CONFIG]
    if not cfg["password"]:
        return True
    token = request.cookies.get(auth.ADMIN_COOKIE)
    if not token:
        return False
    return bool(await request.app[POOL].fetchval(
        "SELECT 1 FROM interventi.sessioni WHERE token_hash = $1 AND ruolo = 'admin' AND scade > now()",
        auth.token_hash(token)))


@web.middleware
async def require_admin(request, handler):
    if not request.app[CONFIG]["password"] and auth.via_proxy(request):
        # Senza password l'amministrazione è solo per chi è su questo computer, mai da internet
        log.warning("Amministrazione senza INTERVENTI_ADMIN_PASSWORD raggiunta dal proxy: rifiutata")
        return web.Response(status=403, text="Amministrazione non disponibile da internet: imposta "
                                             "INTERVENTI_ADMIN_PASSWORD (almeno 10 caratteri) in .env\n")
    if request.path.startswith("/api/") and request.path not in ("/api/sessione", "/api/login"):
        if not await _is_admin(request):
            return errore("accesso richiesto", 401)
    return await handler(request)


async def sessione(request):
    cfg = request.app[CONFIG]
    return ok({"richiede_login": bool(cfg["password"]), "autenticato": await _is_admin(request),
               "url_ac": cfg["url_ac"]})


async def login(request):
    cfg = request.app[CONFIG]
    if not cfg["password"]:
        return ok()
    th, ip = request.app[THROTTLE], auth.client_ip(request)
    if th.blocked(ip):
        return errore("troppi tentativi: riprova tra qualche minuto", 429)
    pw = testo((await body(request)).get("password"), "password", max_len=200)
    if not hmac.compare_digest(pw.encode(), cfg["password"].encode()):
        th.fail(ip)
        log.warning("Login amministrazione fallito da %s", ip)
        return errore("password errata", 401)
    th.reset(ip)
    token = auth.new_token()
    await request.app[POOL].execute(
        "INSERT INTO interventi.sessioni (token_hash, ruolo, scade) VALUES ($1, 'admin', $2)",
        auth.token_hash(token), datetime.now(timezone.utc) + timedelta(hours=auth.SESSION_HOURS))
    resp = ok()
    auth.set_session_cookie(resp, request, auth.ADMIN_COOKIE, token, cfg["secure_cookie"])
    return resp


async def logout(request):
    token = request.cookies.get(auth.ADMIN_COOKIE)
    if token:
        await request.app[POOL].execute("DELETE FROM interventi.sessioni WHERE token_hash = $1",
                                        auth.token_hash(token))
    resp = ok()
    auth.clear_session_cookie(resp, request, auth.ADMIN_COOKIE)
    return resp


LIST_SQL = """
SELECT a.id, a.nome, a.studio, a.email, a.telefono, a.username, a.attivo, a.cambia_password, a.creato,
       a.ultimo_accesso,
       (SELECT count(*) FROM interventi.condomini c WHERE c.ac_id = a.id) AS condomini,
       (SELECT count(*) FROM interventi.operai o WHERE o.ac_id = a.id) AS operai,
       (SELECT count(*) FROM interventi.segnalazioni s WHERE s.ac_id = a.id) AS segnalazioni,
       (SELECT count(*) FROM interventi.segnalazioni s WHERE s.ac_id = a.id
            AND s.stato NOT IN ('fatturata', 'pagata', 'annullata')) AS aperte
FROM interventi.amministratori a
"""


def _anagrafica(d: dict) -> dict:
    return {"nome": testo(d.get("nome"), "nome", obbligatorio=True, max_len=120),
            "studio": testo(d.get("studio"), "studio", max_len=160),
            "email": testo(d.get("email"), "email", max_len=160),
            "telefono": testo(d.get("telefono"), "telefono", max_len=40)}


def _password(d: dict) -> tuple[str, bool]:
    """Password scelta dall'admin, o generata. Restituisce (password, generata)."""
    pw = d.get("password") or ""
    if not isinstance(pw, str):
        raise Invalido("password non valida")
    if not pw:
        return auth.genera_password(), True
    if msg := auth.controlla_password(pw):
        raise Invalido(msg)
    return pw, False


async def lista(request):
    return ok(rows(await request.app[POOL].fetch(LIST_SQL + " ORDER BY a.nome")))


async def crea(request):
    d = await body(request)
    a = _anagrafica(d)
    username = testo(d.get("username"), "nome utente", obbligatorio=True, max_len=40).lower()
    if not USERNAME_RE.match(username):
        raise Invalido("nome utente: 3-40 caratteri tra lettere minuscole, cifre, . _ -")
    pw, _ = _password(d)
    try:
        aid = await request.app[POOL].fetchval(
            "INSERT INTO interventi.amministratori (nome, studio, email, telefono, username, password_hash) "
            "VALUES ($1, $2, $3, $4, $5, $6) RETURNING id",
            a["nome"], a["studio"], a["email"], a["telefono"], username, auth.hash_password(pw))
    except asyncpg.UniqueViolationError:
        return errore("nome utente già in uso", 409)
    log.info("Registrato l'amministratore %s (%s)", username, aid)
    # La password si mostra una volta sola: nel database c'è solo l'hash
    return ok({"id": aid, "username": username, "password": pw}, status=201)


async def modifica(request):
    aid = intero(request.match_info["id"], "id")
    d = await body(request)
    a = _anagrafica(d)
    attivo = d.get("attivo")
    pool = request.app[POOL]
    async with pool.acquire() as conn, conn.transaction():
        r = await conn.execute(
            "UPDATE interventi.amministratori SET nome = $2, studio = $3, email = $4, telefono = $5, "
            "attivo = COALESCE($6, attivo) WHERE id = $1",
            aid, a["nome"], a["studio"], a["email"], a["telefono"],
            None if attivo is None else bool(attivo))
        if r.endswith(" 0"):
            return errore("amministratore inesistente", 404)
        if attivo is False:  # disattivato: esce subito da tutte le sessioni
            await conn.execute("DELETE FROM interventi.sessioni WHERE ac_id = $1", aid)
    return ok()


async def reimposta_password(request):
    aid = intero(request.match_info["id"], "id")
    pw, _ = _password(await body(request))
    pool = request.app[POOL]
    async with pool.acquire() as conn, conn.transaction():
        r = await conn.execute(
            "UPDATE interventi.amministratori SET password_hash = $2, cambia_password = true WHERE id = $1",
            aid, auth.hash_password(pw))
        if r.endswith(" 0"):
            return errore("amministratore inesistente", 404)
        await conn.execute("DELETE FROM interventi.sessioni WHERE ac_id = $1", aid)
    log.info("Password reimpostata per l'amministratore %s", aid)
    return ok({"password": pw})


async def elimina(request):
    aid = intero(request.match_info["id"], "id")
    pool = request.app[POOL]
    username = await pool.fetchval("SELECT username FROM interventi.amministratori WHERE id = $1", aid)
    if username is None:
        return errore("amministratore inesistente", 404)
    # Cancella anche condomini, segnalazioni e fatture: si chiede di riscrivere il nome utente
    if request.query.get("conferma") != username:
        return errore("per eliminare scrivi il nome utente dell'amministratore", 400)
    await pool.execute("DELETE FROM interventi.amministratori WHERE id = $1", aid)
    log.info("Eliminato l'amministratore %s (%s) con tutti i suoi dati", username, aid)
    return ok()


def make_app(pool, *, password: str = "", url_ac: str = "", secure_cookie: bool = False,
             trust_proxy: bool = False) -> web.Application:
    app = web.Application(middlewares=[auth.security_middleware, invalid_middleware, require_admin],
                          client_max_size=64 * 1024)
    app[POOL] = pool
    app[CONFIG] = {"password": password, "url_ac": url_ac, "secure_cookie": secure_cookie}
    app[THROTTLE] = auth.Throttle()
    app[auth.TRUST_PROXY] = trust_proxy
    app.router.add_get("/", page("admin.html"))
    app.router.add_get("/static/{name}", static)
    app.router.add_get("/api/sessione", sessione)
    app.router.add_post("/api/login", login)
    app.router.add_post("/api/logout", logout)
    app.router.add_get("/api/amministratori", lista)
    app.router.add_post("/api/amministratori", crea)
    app.router.add_put("/api/amministratori/{id:\\d+}", modifica)
    app.router.add_post("/api/amministratori/{id:\\d+}/password", reimposta_password)
    app.router.add_delete("/api/amministratori/{id:\\d+}", elimina)
    return app
