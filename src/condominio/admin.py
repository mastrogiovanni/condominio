"""Interfaccia dell'admin: impostazioni generali e amministratori. Non la usano gli amministratori.

Porta a sé (ADMIN_PORT, 8086), pubblicata solo su 127.0.0.1. Contiene:
  - collegamento al database, modello AI e chiavi, WhatsApp, bot Telegram comune, limiti, log;
  - gli amministratori: nome utente, password, numero WhatsApp riservato;
  - a quale amministratore appartiene ogni numero (o ID Telegram) che scrive sulle linee comuni;
  - il dettaglio delle sessioni Pi di un amministratore: strumenti, errori, token e costi (solo lettura).

Tutto questo sta in .env, che questa interfaccia legge e riscrive (config.write_env): si entra e si salva anche
quando il database non risponde. Anche le modifiche fatte a mano a .env vengono applicate da sole. Alla prima apertura la pagina
chiede di scegliere la password.

    python -m condominio.admin                    avvia l'interfaccia
    python -m condominio.admin seed --username x  crea un amministratore dalle variabili d'ambiente (demo)
"""
import argparse
import asyncio
import io
import json
import logging
import os
import re
import signal
import sys
import time
import tomllib
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit

import asyncpg
from aiohttp import web
from dotenv import dotenv_values

from condominio import PROJECT_DIR
from condominio import config
from condominio import impostazioni
from condominio import tenants
from condominio import trascrizioni
from condominio.config import setup_logging

setup_logging()

from condominio.bus import Bus  # noqa: E402
from condominio.impostazioni import SISTEMA, UTENTE, Schema  # noqa: E402
from condominio.interventi import accounts, auth  # noqa: E402

log = logging.getLogger("condominio.admin")

WEB_DIR = os.path.join(PROJECT_DIR, "web")
PORT = int(os.getenv("ADMIN_PORT", "8086"))
COOKIE = "condominio_admin"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
ASSETS = {"configurazione.css": "text/css", "configurazione.js": "text/javascript", "amministrazione.js": "text/javascript",
          "login.js": "text/javascript", "accesso.css": "text/css", "pagine.css": "text/css", "comune.js": "text/javascript",
          "sessioni.js": "text/javascript"}
PUBLIC = {"/login", "/login.js", "/accesso.css", "/api/accesso", "/api/login", "/api/prima-password"}

INDIRIZZO_SECTION = {
    "id": "generale", "group": "Di base", "title": "Indirizzo e porte",
    "subtitle": "Dove i condomini trovano la chat. Queste voci valgono dopo ./condominio restart.",
    "fields": [
        {"key": "PUBLIC_HOST", "label": "Nome di dominio della chat", "type": "host", "placeholder": "condominio.example.org",
         "help": "Il DNS deve puntare all'IP pubblico di questo computer e il router deve inoltrargli le porte 80 e 443. "
                 "Finché mancano dominio o e-mail il sistema funziona solo su questo computer."},
        {"key": "ACME_EMAIL", "label": "E-mail per il certificato HTTPS", "type": "email",
         "placeholder": "admin@example.org", "help": "Let's Encrypt la usa solo per gli avvisi sul certificato."},
        {"key": "DASHBOARD_PORT", "label": "Porta della dashboard degli amministratori", "type": "number", "min": 1024,
         "max": 65535, "placeholder": "8088", "advanced": True},
        {"key": "ADMIN_PORT", "label": "Porta di questa interfaccia", "type": "number", "min": 1024, "max": 65535,
         "placeholder": "8086", "advanced": True},
    ]}
DATABASE_SECTION = {
    "id": "database", "group": "Di base", "title": "Database", "test": "database",
    "subtitle": "Il PostgreSQL in cui stanno gli amministratori, le loro impostazioni e i messaggi.",
    "intro": "Per passare a un altro database: copia prima i dati (pg_dump / pg_restore), poi cambia qui il collegamento. "
             "Qui i dati non vengono copiati. Dopo il salvataggio i servizi ripartono da soli in pochi secondi.",
    "fields": [
        {"key": "DB_HOST", "label": "Server", "type": "text", "required": True, "pattern": r"^[A-Za-z0-9._-]{1,253}$",
         "pattern_msg": "Nome o indirizzo IP del server"},
        {"key": "DB_PORT", "label": "Porta", "type": "number", "required": True, "default": "5432", "min": 1, "max": 65535},
        {"key": "DB_NAME", "label": "Nome del database", "type": "text", "required": True, "pattern": r"^[^/?#\s]{1,63}$",
         "pattern_msg": "Senza spazi né / ? #"},
        {"key": "DB_USER", "label": "Nome utente", "type": "text", "required": True},
        {"key": "DB_PASSWORD", "label": "Password", "type": "secret"},
    ]}
DB_KEYS = frozenset(config.DB_KEYS.values())


def _warn(values, context, errors, warn):
    SISTEMA._warn(values, context, errors, warn)
    for k, v in values.items():
        try:
            config.env_quote(v or "")
        except ValueError as e:
            errors.setdefault(k, f"Carattere non ammesso ({e})")
    if bool(values.get("PUBLIC_HOST")) != bool(values.get("ACME_EMAIL")):
        warn("generale", "Servono sia il dominio sia l'e-mail: finché ne manca uno la chat non è su internet.")
    elif not values.get("PUBLIC_HOST"):
        warn("generale", "Senza dominio la chat non è raggiungibile da internet.")


SCHEMA = Schema([SISTEMA.sections[0], INDIRIZZO_SECTION, DATABASE_SECTION, *SISTEMA.sections[1:]], _warn)


class Errore(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def ok(data=None, status: int = 200) -> web.Response:
    return web.json_response({"ok": True} if data is None else data, status=status,
                             dumps=lambda d: json.dumps(d, default=str, ensure_ascii=False))


def current_database() -> dict[str, str]:
    """Campi DB_* da .env o, se non ci sono, da DATABASE_URL."""
    db = config.database_of(config.read_env())
    if not db:
        try:
            u = urlsplit(os.getenv("DATABASE_URL", ""))
            db = {"host": u.hostname, "port": u.port or 5432, "name": u.path.lstrip("/"),
                  "user": unquote(u.username or ""), "password": unquote(u.password or "")}
        except ValueError:
            db = {}
    return {key: str(db.get(k) or "") for k, key in config.DB_KEYS.items()}


async def open_database(values: dict[str, str]):
    try:
        return await asyncpg.connect(config.build_database_url(config.database_of(values) or {}), timeout=8)
    except (OSError, asyncio.TimeoutError, asyncpg.PostgresError, asyncpg.InterfaceError, KeyError, ValueError) as e:
        raise impostazioni.TestFailed(f"Database non raggiungibile: {e or type(e).__name__}") from None


async def test_database(values: dict[str, str]) -> str:
    conn = await open_database(values)
    try:
        return f"Collegato: {(await conn.fetchval('SELECT version()')).split(',')[0]}."
    finally:
        await conn.close()


# --- Amministratori --------------------------------------------------------------------------------

def text(d: dict, key: str, label: str, max_len: int, required: bool = False) -> str:
    v = d.get(key)
    v = "" if v is None else v
    if not isinstance(v, str) or len(v.strip()) > max_len:
        raise Errore(f"{label}: valore non valido")
    if required and not v.strip():
        raise Errore(f"{label}: campo obbligatorio")
    return v.strip()


def new_password(d: dict) -> str:
    pw = d.get("password") or auth.genera_password()
    if not isinstance(pw, str):
        raise Errore("Password non valida")
    if msg := auth.controlla_password(pw):
        raise Errore(msg[0].upper() + msg[1:])
    return pw


def person(d: dict) -> tuple[str, str, str, str]:
    return (text(d, "nome", "Nome", 120, True), text(d, "studio", "Studio", 160),
            text(d, "email", "E-mail", 160), text(d, "telefono", "Telefono", 40))


async def create_user(conn, d: dict) -> tuple[int, str]:
    username = text(d, "username", "Nome utente", 40, True).lower()
    if not accounts.USERNAME_RE.match(username):
        raise Errore("Nome utente: 3-40 caratteri tra lettere minuscole, cifre, . _ -")
    who, pw = person(d), new_password(d)
    pw_hash = await asyncio.to_thread(auth.hash_password, pw)
    try:
        async with conn.transaction():
            uid = await conn.fetchval(
                "INSERT INTO interventi.amministratori (nome, studio, email, telefono, username, password_hash) "
                "VALUES ($1, $2, $3, $4, $5, $6) RETURNING id", *who, username, pw_hash)
            await tenants.notify(conn)
    except asyncpg.UniqueViolationError:
        raise Errore("Nome utente già in uso", 409) from None
    log.info("Creato l'amministratore %s (%s)", username, uid)
    return uid, pw


# --- Importazione dalla versione con .env -----------------------------------------------------------

# Nelle versioni con .env questi canali e connettori erano accesi se la variabile mancava
LEGACY_DEFAULT_ON = ("WEBCHAT_ENABLED", "WHATSAPP_ENABLED", "CEDHOUSE_ENABLED")


def split_legacy(env: dict[str, str], email_toml: str = "", contatti: str = "") -> tuple[dict, dict, str, list[str]]:
    """(impostazioni di sistema, dell'amministratore, Phone Number ID da riservargli, avvisi)."""
    env = {k: (v or "").strip() for k, v in env.items()}
    notes: list[str] = []
    for k in LEGACY_DEFAULT_ON:
        env[k] = "true" if config.flag(env.get(k), True) else "false"
    if not (env.get("CEDHOUSE_PHPSESSID") or env.get("CEDHOUSE_USERNAME")):
        env["CEDHOUSE_ENABLED"] = "false"
    env["TELEGRAM_ENABLED"] = "true" if env.get("BOT_API_KEY") and config.flag(env.get("TELEGRAM_ENABLED"), True) else "false"
    env.setdefault("WHATSAPP_PROVIDER", "")
    env["WHATSAPP_PROVIDER"] = env["WHATSAPP_PROVIDER"] or "baileys"
    env["WHATSAPP_OPTIN"] = env.get("WHATSAPP_OPTIN") or "off"
    senders = env.get("WHATSAPP_ALLOWED_SENDERS", "")
    env["WHATSAPP_ALLOWED_SENDERS"] = senders if senders == "*" else ",".join(sorted(tenants.phones(senders)))

    system = {k: env[k] for k in SISTEMA.keys if env.get(k)}
    for k in ("BOT_API_KEY", "WEBCHAT_DEFAULT_USER"):
        system.pop(k, None)
    system["TELEGRAM_ENABLED"] = "false"      # il bot esistente resta riservato a questo amministratore
    system["WEBCHAT_ENABLED"] = "true"
    user = {k: env[k] for k in UTENTE.keys if env.get(k)}
    if email_toml.strip():
        try:
            data = tomllib.loads(email_toml)
        except tomllib.TOMLDecodeError as e:
            raise Errore(f"email.toml non valido: {e}") from None
        imap, draft = data.get("imap") or {}, data.get("draft") or {}
        for k in ("host", "port", "username", "password", "drafts_folder", "timeout"):
            if imap.get(k) not in (None, ""):
                user[f"email.{k}"] = str(imap[k])
        if draft.get("from"):
            user["email.from"] = str(draft["from"])
    profiles = [p.strip() for p in env.get("COMPOSE_PROFILES", "").split(",")]
    user["EMAIL_ENABLED"] = "true" if "email" in profiles and config.flag(env.get("EMAIL_ENABLED"), True) else "false"
    if contatti.strip():
        lines = contatti.strip().splitlines()
        user["CONTATTI"] = "\n".join(lines[1:] if lines[0].startswith("# ") else lines).strip()

    line = ""
    if senders == "*":
        if system.get("WHATSAPP_PROVIDER") == "cloud" and system.get("WHATSAPP_PHONE_NUMBER_ID"):
            line = system.pop("WHATSAPP_PHONE_NUMBER_ID")
            notes.append("Il numero WhatsApp rispondeva a tutti: ora è riservato a questo amministratore.")
        else:
            user.pop("WHATSAPP_ALLOWED_SENDERS", None)
            notes.append("Su WhatsApp si rispondeva a tutti: con il QR non è più possibile, elenca i numeri.")
    for schema, values in ((SISTEMA, system), (UTENTE, user)):
        for k in list(values):
            if err := impostazioni.field_error(schema.fields[k], values[k]):
                notes.append(f"{schema.fields[k].get('label', k)}: valore non importato ({err}).")
                del values[k]
    return system, user, line, notes


async def import_legacy(conn, user_id: int, env: dict, email_toml: str, contatti: str, adopt: bool) -> list[str]:
    system, user, line, notes = split_legacy(env, email_toml, contatti)
    before = config.read_env()
    try:
        async with conn.transaction():
            row = await conn.fetchrow("SELECT username FROM interventi.amministratori WHERE id = $1", user_id)
            if row is None:
                raise Errore("Amministratore inesistente", 404)
            if adopt:
                owner = (await tenants.load_state(conn)).get(tenants.LEGACY_OWNER)
                if owner and owner != str(user_id):
                    raise Errore("I dati precedenti sono già stati assegnati a un altro amministratore", 409)
                await tenants.set_state(conn, {tenants.LEGACY_OWNER: str(user_id),
                                               "LEGACY_BEFORE": datetime.now(timezone.utc).isoformat()})
            # Il bot Telegram diventa dell'amministratore; con una linea riservata il numero non è più comune
            system |= {"WEBCHAT_DEFAULT_USER": row["username"], "BOT_API_KEY": ""}
            if line:
                system["WHATSAPP_PHONE_NUMBER_ID"] = ""
            await tenants.set_system(conn, system)
            if line:
                await tenants.set_line(conn, user_id, line)
            await tenants.save_user(conn, user_id, user)
    except BaseException:
        after = config.read_env()  # il database torna indietro da solo, .env no
        if after != before:
            config.write_env({k: before.get(k, "") for k in {*before, *after}})
        raise
    return notes


# --- Server -----------------------------------------------------------------------------------------

class Admin:
    def __init__(self, registry: tenants.Registry, bus: Bus | None = None):
        self.registry, self.bus = registry, bus
        self.sessions: dict[str, float] = {}     # hash del token -> scadenza; in memoria: si esce a ogni riavvio
        self.throttle = auth.Throttle()

    @property
    def db(self):
        if self.registry.pool is None:
            raise Errore("Database non raggiungibile: controlla la sezione Database", 503)
        return self.registry.pool

    def authenticated(self, request) -> bool:
        token = request.cookies.get(COOKIE)
        return bool(token) and self.sessions.get(auth.token_hash(token), 0) > time.time()

    def new_session(self, request) -> web.Response:
        now = time.time()
        self.sessions = {k: v for k, v in self.sessions.items() if v > now}
        token = auth.new_token()
        self.sessions[auth.token_hash(token)] = now + auth.SESSION_HOURS * 3600
        resp = ok()
        auth.set_session_cookie(resp, request, COOKIE, token, secure=False)
        return resp

    def system_values(self) -> dict[str, str]:
        return {**SCHEMA.load(config.read_env()), **current_database()}

    async def follow_env(self, stop: asyncio.Event) -> None:
        """Applica le modifiche fatte a mano a .env e, quando il database si collega, ricalcola i numeri."""
        provider = None  # None = numeri da ricalcolare
        while not stop.is_set():
            try:
                if config.publish():
                    log.info(".env cambiato: pubblicato ai servizi")
                now = tenants.load_system().get("WHATSAPP_PROVIDER", "")
                if self.registry.pool is not None and now != provider:
                    async with self.registry.pool.acquire() as conn:
                        await tenants.resync(conn)
                    provider = now
            except Exception as e:  # noqa: BLE001 - si riprova
                log.warning(".env non applicato: %s", e)
            try:
                await asyncio.wait_for(stop.wait(), 2)
            except asyncio.TimeoutError:
                pass


def build_app(admin: Admin) -> web.Application:

    @web.middleware
    async def guard(request, handler):
        # Solo da questo computer: blocca anche il DNS rebinding (Host di un altro sito risolto a 127.0.0.1)
        try:
            local = urlsplit("//" + request.host).hostname in LOCAL_HOSTS
        except ValueError:
            local = False
        try:
            if not local:
                raise Errore("Interfaccia raggiungibile solo da http://127.0.0.1", 403)
            if request.method not in ("GET", "HEAD"):
                origin = request.headers.get("Origin")
                same = (urlsplit(origin).netloc == request.host) if origin is not None \
                    else request.headers.get("Sec-Fetch-Site") in (None, "same-origin")
                if not same or (request.can_read_body and request.content_type != "application/json"):
                    raise Errore("Richiesta non ammessa", 403)
            if request.path not in PUBLIC and not admin.authenticated(request):
                if request.path.startswith("/api/"):
                    raise Errore("Accesso richiesto", 401)
                raise web.HTTPFound("login", headers={"Cache-Control": "no-store"})
            response = await handler(request)
        except Errore as e:
            response = ok({"error": str(e)}, e.status)
        except tenants.Conflitto as e:
            response = ok({"error": str(e)}, 409)
        except (OSError, asyncpg.InterfaceError, asyncpg.PostgresConnectionError) as e:
            log.warning("Database: %s", e)
            response = ok({"error": "Database non raggiungibile"}, 503)
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    async def body(request) -> dict:
        try:
            data = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            raise Errore("JSON non valido")
        if not isinstance(data, dict):
            raise Errore("JSON non valido")
        return data

    def uid(request) -> int:
        return int(request.match_info["id"])

    # --- Pagine e accesso -----------------------------------------------------------------

    def page(name):
        async def handler(_request):
            return web.FileResponse(os.path.join(WEB_DIR, name))
        return handler

    async def asset(request):
        name = request.match_info["name"]
        if name not in ASSETS:
            raise web.HTTPNotFound()
        return web.FileResponse(os.path.join(WEB_DIR, name), headers={"Content-Type": ASSETS[name]})

    async def access(request):
        return ok({"prima_volta": not config.read_env().get(config.ADMIN_PASSWORD),
                   "autenticato": admin.authenticated(request)})

    def checked_password(pw) -> str:
        if not isinstance(pw, str):
            raise Errore("Password non valida")
        if msg := auth.controlla_password(pw):
            raise Errore(msg[0].upper() + msg[1:])
        return pw

    async def first_password(request):
        pw = checked_password((await body(request)).get("password"))
        if config.read_env().get(config.ADMIN_PASSWORD):
            raise Errore("La password è già stata scelta", 409)
        config.write_env({config.ADMIN_PASSWORD: auth.hash_password(pw)})
        log.info("Password dell'admin impostata")
        return admin.new_session(request)

    def check_admin_password(request, pw) -> None:
        ip = auth.client_ip(request)
        if admin.throttle.blocked(ip):
            raise Errore("Troppi tentativi: riprova tra qualche minuto", 429)
        if not isinstance(pw, str) or not auth.verify_password(pw, config.read_env().get(config.ADMIN_PASSWORD)):
            admin.throttle.fail(ip)
            raise Errore("Password errata", 403)
        admin.throttle.reset(ip)

    async def login(request):
        check_admin_password(request, (await body(request)).get("password"))
        return admin.new_session(request)

    async def logout(request):
        admin.sessions.pop(auth.token_hash(request.cookies.get(COOKIE) or ""), None)
        resp = ok()
        auth.clear_session_cookie(resp, request, COOKIE)
        return resp

    async def change_password(request):
        d = await body(request)
        pw = checked_password(d.get("nuova"))
        check_admin_password(request, d.get("vecchia"))
        config.write_env({config.ADMIN_PASSWORD: auth.hash_password(pw)})
        admin.sessions.clear()
        return admin.new_session(request)

    # --- Impostazioni di sistema ------------------------------------------------------------

    async def schema(_request):
        return ok({"mode": "admin", "sections": SCHEMA.sections, "provider_keys": impostazioni.PROVIDER_KEYS})

    async def merged(request) -> dict[str, str]:
        d = await body(request)
        if not isinstance(d.get("values", {}), dict):
            raise Errore("JSON non valido")
        clear = d.get("clear") if isinstance(d.get("clear"), list) else []
        return SCHEMA.merge(admin.system_values(), d.get("values") or {}, clear)

    async def config_get(_request):
        values = admin.system_values()
        public, secrets_set = SCHEMA.public(values)
        return ok({"values": public, "secrets_set": secrets_set, "database_ok": admin.registry.pool is not None,
                   "vars": {"PUBLIC_HOST": os.getenv("PUBLIC_HOST", "")}, **SCHEMA.validate(values)})

    async def config_check(request):
        return ok(SCHEMA.validate(await merged(request)))

    async def config_save(request):
        values = await merged(request)
        result = SCHEMA.validate(values)
        bad = {k for k, e in result["errors"].items() if values.get(k) or k in DB_KEYS}
        if bad:
            return ok({"ok": False, **result}, 422)
        current = current_database()
        new_db = any(values[k] != current[k] for k in DB_KEYS)
        changes = {f["key"]: values.get(f["key"], "") for f in SCHEMA.value_fields if f["key"] not in DB_KEYS or new_db}
        try:
            conn = await open_database(values)
        except impostazioni.TestFailed as e:
            if new_db:  # un collegamento che non funziona non si salva
                result["errors"]["DB_HOST"] = str(e)
                result["status"]["database"] = "err"
                return ok({"ok": False, **result}, 422)
            # Il resto si può cambiare anche con il database fermo
            config.write_env(changes)
            log.warning("Impostazioni salvate in .env con il database non raggiungibile")
            return ok({"ok": True, "secrets_set": SCHEMA.public(values)[1], **result})
        try:
            await tenants.ensure_schema(conn)
            await tenants.check_system(conn, values)
            await tenants.set_system(conn, changes)
        except tenants.Conflitto as e:
            result["errors"][e.key] = str(e)
            result["status"][SCHEMA.section_of[e.key]["id"]] = "err"
            return ok({"ok": False, **result}, 422)
        except asyncpg.InsufficientPrivilegeError as e:
            result["errors"]["DB_USER"] = f"L'utente non può creare le tabelle: {e}"
            return ok({"ok": False, **result}, 422)
        finally:
            await conn.close()
        log.info("Impostazioni di sistema salvate%s", " (nuovo database: i servizi ripartono)" if new_db else "")
        return ok({"ok": True, "secrets_set": SCHEMA.public(values)[1], **result})

    async def config_test(request):
        name = request.match_info["name"]
        values = await merged(request)
        if name == "database":
            try:
                return ok({"ok": True, "message": await test_database(values)})
            except impostazioni.TestFailed as e:
                return ok({"ok": False, "message": str(e)})
        if name not in {s.get("test") for s in SCHEMA.sections if s.get("test")}:
            raise web.HTTPNotFound()
        return ok(await impostazioni.run_test(name, values))

    # --- Amministratori ---------------------------------------------------------------------

    async def users(_request):
        rows = await admin.db.fetch(
            "SELECT a.id, a.username, a.nome, a.studio, a.email, a.telefono, a.attivo, a.cambia_password, "
            "a.creato, a.ultimo_accesso, coalesce(l.phone_number_id, '') AS phone_number_id, "
            "(SELECT count(*) FROM gestione.numeri n WHERE n.user_id = a.id) AS numeri "
            "FROM interventi.amministratori a LEFT JOIN gestione.linee l ON l.user_id = a.id AND l.fornitore = $1 "
            "ORDER BY a.nome", tenants.line_kind(tenants.load_system()))
        async with admin.db.acquire() as conn:
            owner = (await tenants.load_state(conn)).get(tenants.LEGACY_OWNER)
        host = os.getenv("PUBLIC_HOST", "")
        return ok({"amministratori": [{**dict(r), "chat": f"https://{host}/c/{r['username']}/"} for r in rows],
                   "dati_precedenti": owner})

    async def user_create(request):
        d = await body(request)
        async with admin.db.acquire() as conn:
            user_id, pw = await create_user(conn, d)
        # La password si mostra una volta sola: nel database c'è solo l'hash
        return ok({"id": user_id, "username": d["username"].strip().lower(), "password": pw}, 201)

    async def user_update(request):
        d = await body(request)
        who, attivo = person(d), d.get("attivo") is not False
        line = text(d, "phone_number_id", "Numero riservato", 20)
        twilio = tenants.line_kind(tenants.load_system()) == "twilio"
        if twilio:
            line = re.sub(r"[\s+]", "", line)
        if line and not re.fullmatch(r"\d{6,20}", line):
            raise Errore("Numero riservato: con Twilio il numero con il prefisso (es. +393331234567); con Meta il "
                         "Phone Number ID, solo cifre")
        async with admin.db.acquire() as conn, conn.transaction():
            if not await conn.fetchval(
                    "UPDATE interventi.amministratori SET nome = $2, studio = $3, email = $4, telefono = $5, "
                    "attivo = $6 WHERE id = $1 RETURNING id", uid(request), *who, attivo):
                raise Errore("Amministratore inesistente", 404)
            if not attivo:  # esce subito da tutte le dashboard
                await conn.execute("DELETE FROM interventi.sessioni WHERE ac_id = $1", uid(request))
            await tenants.set_line(conn, uid(request), line)  # ricalcola anche i numeri e avvisa i servizi
        return ok()

    async def user_password(request):
        pw = new_password(await body(request))
        pw_hash = await asyncio.to_thread(auth.hash_password, pw)
        async with admin.db.acquire() as conn, conn.transaction():
            if not await conn.fetchval("UPDATE interventi.amministratori SET password_hash = $2, "
                                       "cambia_password = true WHERE id = $1 RETURNING id", uid(request), pw_hash):
                raise Errore("Amministratore inesistente", 404)
            await conn.execute("DELETE FROM interventi.sessioni WHERE ac_id = $1", uid(request))
        return ok({"password": pw})

    async def user_delete(request):
        async with admin.db.acquire() as conn, conn.transaction():
            username = await conn.fetchval("SELECT username FROM interventi.amministratori WHERE id = $1", uid(request))
            if username is None:
                raise Errore("Amministratore inesistente", 404)
            # Cancella anche impostazioni, condomini e fatture: si chiede di riscrivere il nome utente
            if request.query.get("conferma") != username:
                raise Errore("Per eliminare scrivi il nome utente dell'amministratore")
            await conn.execute("DELETE FROM interventi.amministratori WHERE id = $1", uid(request))
            if config.read_env().get("WEBCHAT_DEFAULT_USER") == username:
                config.write_env({"WEBCHAT_DEFAULT_USER": ""})
            await tenants.notify(conn)
        log.warning("Eliminato l'amministratore %s (%s)", username, uid(request))
        return ok()

    async def user_import(request):
        d = await body(request)
        parts = [d.get(k) or "" for k in ("env", "email_toml", "contatti")]
        if not all(isinstance(p, str) and len(p) < 200_000 for p in parts):
            raise Errore("File non validi")
        env = {k: v or "" for k, v in dotenv_values(stream=io.StringIO(parts[0]), interpolate=False).items()}
        if not env:
            raise Errore("Il file .env è vuoto o non valido")
        async with admin.db.acquire() as conn:
            notes = await import_legacy(conn, uid(request), env, parts[1], parts[2], d.get("dati") is True)
        log.info("Configurazione precedente importata per l'amministratore %s", uid(request))
        return ok({"ok": True, "avvisi": notes})

    # --- Dettaglio sessioni -----------------------------------------------------------------

    async def sessions_of(request) -> str:
        if not await admin.db.fetchval("SELECT 1 FROM interventi.amministratori WHERE id = $1", uid(request)):
            raise Errore("Amministratore inesistente", 404)
        return trascrizioni.sessions_dir(uid(request))

    async def sessions(request):
        return ok(await asyncio.to_thread(trascrizioni.list_sessions, await sessions_of(request)))

    async def session(request):
        folder, chat = await sessions_of(request), request.match_info["chat"]
        entries = await asyncio.to_thread(trascrizioni.read_session, folder, chat, request.match_info["file"])
        if entries is None:
            raise Errore("Sessione non trovata", 404)
        return ok({"summary": trascrizioni.summarize_session(entries), "entries": entries,
                   "identity": await asyncio.to_thread(trascrizioni.read_identity, folder, chat)})

    # --- Numeri -----------------------------------------------------------------------------

    KEY_OF = {"whatsapp": ("WHATSAPP_ALLOWED_SENDERS",), "telegram": ("ALLOWED_USER_IDS", "ALLOWED_CHAT_IDS")}

    async def numbers(_request):
        assigned = await admin.db.fetch(
            "SELECT n.canale, n.numero, n.user_id, a.nome, a.username FROM gestione.numeri n "
            "JOIN interventi.amministratori a ON a.id = n.user_id ORDER BY n.canale, n.numero")
        unknown = []
        if await admin.db.fetchval("SELECT to_regclass('public.messages')"):
            unknown = await admin.db.fetch(
                "SELECT m.channel AS canale, m.sender AS numero, max(m.sender_name) AS nome, "
                "max(m.received_at) AS ultimo, count(*) AS messaggi FROM messages m "
                "WHERE m.user_id IS NULL AND m.status = 'blocked' AND m.channel IN ('whatsapp', 'telegram') "
                "AND m.sender IS NOT NULL AND m.received_at > now() - interval '30 days' "
                "AND NOT EXISTS (SELECT 1 FROM gestione.numeri n WHERE n.canale = m.channel AND n.numero = m.sender) "
                "GROUP BY 1, 2 ORDER BY ultimo DESC LIMIT 100")
        return ok({"assegnati": [dict(r) for r in assigned], "sconosciuti": [dict(r) for r in unknown]})

    async def edit_number(request, add: bool):
        d = await body(request)
        canale, numero, user_id = d.get("canale"), str(d.get("numero") or "").strip(), d.get("user_id")
        if canale not in KEY_OF or not isinstance(user_id, int):
            raise Errore("Dati non validi")
        numero = re.sub(r"\D", "", numero) if canale == "whatsapp" else numero
        if not re.fullmatch(r"\d{6,15}" if canale == "whatsapp" else r"-?\d{1,20}", numero):
            raise Errore("Numero non valido: solo cifre, con il prefisso internazionale")
        async with admin.db.acquire() as conn, conn.transaction():
            if not await conn.fetchval("SELECT 1 FROM interventi.amministratori WHERE id = $1", user_id):
                raise Errore("Amministratore inesistente", 404)
            values = await tenants.load_user(conn, user_id)
            if add:
                key = KEY_OF[canale][1 if numero.startswith("-") else 0]
                if values.get(key, "").strip() == "*":
                    raise Errore("Questo amministratore risponde già a tutti")
                values[key] = ",".join(dict.fromkeys([*tenants.items(values.get(key)), numero]))
                toggle = "WHATSAPP_ENABLED" if canale == "whatsapp" else "TELEGRAM_ENABLED"
                if not config.flag(values.get(toggle)):
                    raise Errore("Questo amministratore non ha attivato il canale: lo fa dalla sua dashboard")
            else:
                for key in KEY_OF[canale]:
                    values[key] = ",".join(i for i in tenants.items(values.get(key))
                                           if (re.sub(r"\D", "", i) if canale == "whatsapp" else i) != numero)
            await tenants.save_user(conn, user_id, values)
        return ok()

    async def status(_request):
        out = {"database": admin.registry.pool is not None}
        for source in ("whatsapp", "telegram", "web"):
            out[source] = (await admin.bus.get_status(source) if admin.bus and admin.bus.kv else None) or {"state": "disabled"}
        return ok(out)

    app = web.Application(middlewares=[guard], client_max_size=1024 * 1024)
    r = app.router
    r.add_get("/", page("amministrazione.html"))
    r.add_get("/login", page("admin_login.html"))
    r.add_get("/{name:[a-z]+\\.(?:css|js)}", asset)
    r.add_get("/api/accesso", access)
    r.add_post("/api/prima-password", first_password)
    r.add_post("/api/login", login)
    r.add_post("/api/logout", logout)
    r.add_post("/api/password", change_password)
    r.add_get("/api/schema", schema)
    r.add_get("/api/config", config_get)
    r.add_post("/api/check", config_check)
    r.add_post("/api/save", config_save)
    r.add_post("/api/test/{name}", config_test)
    r.add_get("/api/amministratori", users)
    r.add_post("/api/amministratori", user_create)
    r.add_put("/api/amministratori/{id:\\d{1,18}}", user_update)
    r.add_post("/api/amministratori/{id:\\d{1,18}}/password", user_password)
    r.add_post("/api/amministratori/{id:\\d{1,18}}/importa", user_import)
    r.add_delete("/api/amministratori/{id:\\d{1,18}}", user_delete)
    r.add_get("/api/amministratori/{id:\\d{1,18}}/sessioni", sessions)
    r.add_get("/api/amministratori/{id:\\d{1,18}}/sessioni/{chat}/{file}", session)
    r.add_get("/api/numeri", numbers)
    r.add_post("/api/numeri", lambda req: edit_number(req, True))
    r.add_post("/api/numeri/togli", lambda req: edit_number(req, False))
    r.add_get("/api/stato", status)
    return app


async def run() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    config.write_env({"SETUP_COMPLETED": ""})  # versioni precedenti; pubblica anche la copia per gli altri servizi
    registry, bus = tenants.Registry(), Bus("admin")
    admin = Admin(registry, bus)
    runner = web.AppRunner(build_app(admin), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, os.getenv("ADMIN_BIND", "127.0.0.1"), PORT).start()
    log.info("Interfaccia dell'admin in ascolto sulla porta %s", PORT)
    # In secondo piano: la pagina si apre anche senza database o coda, per poterli correggere
    tasks = [asyncio.create_task(registry.connect(config.database_url())), asyncio.create_task(bus.connect()),
             asyncio.create_task(config.watch_database(stop)), asyncio.create_task(admin.follow_env(stop))]
    try:
        await stop.wait()
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await runner.cleanup()
        await bus.close()
        await registry.close()


async def seed(username: str) -> None:
    """Amministratore dalle variabili d'ambiente, per la demo. Se esiste già non cambia nulla."""
    # Le impostazioni dell'admin seguono sempre l'ambiente; l'amministratore si crea una volta sola
    config.write_env({k: os.environ[k] for k in SISTEMA.keys if k in os.environ})
    registry = tenants.Registry()
    await registry.connect(config.database_url())
    try:
        if any(t.username == username for t in registry.tenants.values()):
            return
        async with registry.pool.acquire() as conn:
            password = os.getenv("SEED_PASSWORD") or auth.genera_password()
            user_id, _ = await create_user(conn, {"nome": os.getenv("SEED_NOME", username), "username": username,
                                                  "password": password})
            await conn.execute("UPDATE interventi.amministratori SET cambia_password = false WHERE id = $1", user_id)
            for note in await import_legacy(conn, user_id, dict(os.environ), "", "", adopt=True):
                log.warning(note)
            welcome = os.getenv("WEBCHAT_WELCOME_FILE")
            if welcome:
                with open(welcome, encoding="utf-8") as f:
                    await tenants.save_user(conn, user_id, {**await tenants.load_user(conn, user_id),
                                                            "WEBCHAT_WELCOME": f.read().strip()})
            log.info("Amministratore %s creato", username)
    finally:
        await registry.close()


def main() -> None:
    p = argparse.ArgumentParser(description="Interfaccia dell'admin")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("seed").add_argument("--username", required=True)
    args = p.parse_args()
    asyncio.run(seed(args.username) if args.command == "seed" else run())


if __name__ == "__main__":
    sys.exit(main())
