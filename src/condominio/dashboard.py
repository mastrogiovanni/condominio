"""Dashboard dell'amministratore di condominio: conversazioni, documenti scaricati e le sue impostazioni,
in un solo pannello (web/configurazione.html, con le pagine di web/gestione.js). Passaggi interni, token e
costi delle sessioni li vede solo l'admin (admin.py).

Si entra con nome utente e password creati dall'admin (gli stessi della gestione interventi). Ogni
richiesta vale per l'amministratore della sessione: cartelle, chiavi Redis e impostazioni sono le sue,
e nessun indirizzo permette di indicarne un altro."""
import asyncio
import inspect
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

from aiohttp import web

from condominio import PROJECT_DIR
from condominio import impostazioni
from condominio import pi_harness
from condominio import tenants
from condominio import trascrizioni
from condominio import twilio_cellulare
from condominio.config import flag
from condominio.interventi import auth
from condominio.trascrizioni import (CHAT_PREFIX, _chat_dir, chat_conversations, clear_identity, clear_messages, conversation,
                          list_conversations, list_people, read_identity, read_session)

log = logging.getLogger("condominio.dashboard")

WEB_DIR = os.path.join(PROJECT_DIR, "web")
LOGIN_HTML = os.path.join(WEB_DIR, "login.html")
ASSETS = {"accesso.css": "text/css", "login.js": "text/javascript", "configurazione.css": "text/css",
          "configurazione.js": "text/javascript", "pagine.css": "text/css", "comune.js": "text/javascript",
          "gestione.js": "text/javascript"}
PANEL_HTML = os.path.join(WEB_DIR, "configurazione.html")


# --- Documenti scaricati (scritti dal server MCP, qui solo letti) -----------------------------

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# Tipi che il browser può mostrare senza eseguire niente: il resto si scarica come allegato
INLINE_MIME = {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp", "text/plain",
               "text/markdown", "text/csv"}
MAX_ACCESSI_SHOWN = 200


def _decode(h: dict) -> dict:
    return {(k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
            for k, v in h.items()}


class DocumentArchive:
    """Lettura dell'archivio dei documenti scaricati: metadati e Markdown in Redis, file nel volume."""

    def __init__(self, redis_client, base_dir: str, prefix: str = "documento"):
        self.redis = redis_client
        self.prefix = prefix  # uno per amministratore (pi_harness.redis_prefix)
        self._key_re = re.compile("^" + re.escape(prefix) + r":([0-9a-f-]{36})$")
        self.base_dir = os.path.realpath(base_dir)

    @staticmethod
    def _meta(h: dict) -> dict:
        h = _decode(h)
        try:
            sorgente = json.loads(h.get("sorgente") or "{}")
        except json.JSONDecodeError:
            sorgente = {"non_leggibile": h.get("sorgente")}
        return {
            "uuid": h.get("uuid"), "nome": h.get("nome"), "mime": h.get("mime"),
            "richiedente": h.get("richiedente"), "chat_id": h.get("chat_id"), "sorgente": sorgente,
            "file_originale": h.get("file_originale"), "file_markdown": h.get("file_markdown"),
            "conversione": h.get("conversione"), "modello": h.get("modello"),
            "errore_conversione": h.get("errore_conversione") or None,
            "pagine": int(h["pagine"]) if (h.get("pagine") or "").isdigit() else None,
            "dimensione_byte": int(h["dimensione_byte"]) if (h.get("dimensione_byte") or "").isdigit() else None,
            "creato": h.get("creato"),
            # Volte in cui il documento è stato restituito da Redis invece che riscaricato da CedHouse
            "recuperi_archivio": int(h["recuperi_archivio"]) if (h.get("recuperi_archivio") or "").isdigit() else 0,
            "ultimo_recupero": h.get("ultimo_recupero") or None,
        }

    async def list(self) -> list[dict]:
        uuids = []
        async for key in self.redis.scan_iter(match=f"{self.prefix}:*", count=500):
            m = self._key_re.match(key.decode() if isinstance(key, bytes) else key)
            if m:
                uuids.append(m.group(1))
        out = []
        for uid in uuids:
            h = await self.redis.hgetall(f"{self.prefix}:{uid}")
            if h:
                meta = self._meta(h)
                meta["accessi"] = await self.redis.llen(f"{self.prefix}:{uid}:accessi")
                out.append(meta)
        return sorted(out, key=lambda d: d.get("creato") or "", reverse=True)

    def _file(self, stored: str | None, uid: str) -> str | None:
        """Percorso del file nel volume: solo <uuid>.<estensione> dentro la cartella dei documenti."""
        name = os.path.basename(stored or "")
        if not re.fullmatch(re.escape(uid) + r"\.[A-Za-z0-9]{1,8}", name):
            return None
        path = os.path.realpath(os.path.join(self.base_dir, name))
        if os.path.dirname(path) != self.base_dir or not os.path.isfile(path):
            return None
        return path

    async def get(self, uid: str) -> dict | None:
        if not _UUID_RE.match(uid):
            return None
        h = await self.redis.hgetall(f"{self.prefix}:{uid}")
        if not h:
            return None
        meta = self._meta(h)
        md = await self.redis.get(f"{self.prefix}:{uid}:markdown")
        if md is not None:
            meta["markdown"] = md.decode("utf-8", errors="replace") if isinstance(md, bytes) else md
        else:  # documenti archiviati prima che il Markdown andasse in Redis
            path = self._file(meta["file_markdown"], uid)
            meta["markdown"] = (await asyncio.to_thread(_read_text, path)) if path else None
        meta["originale_disponibile"] = self._file(meta["file_originale"], uid) is not None
        raw = await self.redis.lrange(f"{self.prefix}:{uid}:accessi", -MAX_ACCESSI_SHOWN, -1)
        accessi = []
        for a in raw:
            try:
                accessi.append(json.loads(a))
            except (json.JSONDecodeError, TypeError):
                continue
        meta["accessi"] = list(reversed(accessi))  # più recenti prima
        return meta

    async def original(self, uid: str) -> tuple[str, str, str] | None:
        """-> (percorso, mime, nome) del file originale."""
        if not _UUID_RE.match(uid):
            return None
        h = await self.redis.hgetall(f"{self.prefix}:{uid}")
        if not h:
            return None
        meta = self._meta(h)
        path = self._file(meta["file_originale"], uid)
        return (path, meta["mime"] or "application/octet-stream", meta["nome"] or os.path.basename(path)) if path else None


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def _content_disposition(kind: str, filename: str) -> str:
    from urllib.parse import quote
    ascii_name = re.sub(r'[^A-Za-z0-9._ -]+', "_", filename)[:150] or "documento"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename[:150])}"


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


TENANT = web.RequestKey("tenant", tenants.Tenant)
PUBLIC = {"/login", "/api/login", "/api/logout", "/accesso.css", "/login.js"}


class Dashboard:
    """Ciò che serve alle pagine, per un amministratore alla volta."""

    def __init__(self, registry, pool, get_status, redis_client=None):
        self.registry, self.pool, self.get_status, self.redis = registry, pool, get_status, redis_client
        self.throttle, self.throttle_ip = auth.Throttle(), auth.Throttle(max_failures=40)
        self.trust_proxy = flag(os.getenv("DASHBOARD_TRUST_PROXY"))
        self._twilio = None
        self._twilio_checked: dict[int, float] = {}

    @property
    def db(self):
        return self.registry.pool

    def sessions_dir(self, tenant) -> str:
        return trascrizioni.sessions_dir(tenant.id)

    def documents(self, tenant) -> DocumentArchive | None:
        if self.redis is None:
            return None
        return DocumentArchive(self.redis, pi_harness.downloads_dir(tenant.id), pi_harness.redis_prefix(tenant.id))

    # --- Accesso --------------------------------------------------------------------------

    async def account(self, request) -> dict | None:
        token = request.cookies.get(auth.SESSION_COOKIE)
        if not token:
            return None
        row = await self.db.fetchrow(
            "SELECT a.id, a.username, a.nome, a.cambia_password FROM interventi.sessioni s "
            "JOIN interventi.amministratori a ON a.id = s.ac_id "
            "WHERE s.token_hash = $1 AND s.ruolo = 'ac' AND s.scade > now() AND a.attivo", auth.token_hash(token))
        return dict(row) if row else None

    async def login(self, username: str, password: str, ip: str) -> str | None:
        """Token della sessione, o None se le credenziali sono sbagliate."""
        row = await self.db.fetchrow(
            "SELECT id, password_hash, attivo FROM interventi.amministratori WHERE username = $1", username)
        good = await asyncio.to_thread(auth.verify_password, password, row["password_hash"] if row else auth.DUMMY_HASH)
        if not row or not good or not row["attivo"]:
            self.throttle.fail("u:" + username)
            self.throttle_ip.fail(ip)
            log.warning("Accesso fallito per %r da %s", username, ip)
            return None
        self.throttle.reset("u:" + username)
        return await self._new_session(row["id"])

    async def _new_session(self, user_id: int) -> str:
        token = auth.new_token()
        async with self.db.acquire() as conn, conn.transaction():
            await conn.execute("DELETE FROM interventi.sessioni WHERE scade < now()")
            await conn.execute("INSERT INTO interventi.sessioni (token_hash, ruolo, ac_id, scade) VALUES ($1, 'ac', $2, $3)",
                               auth.token_hash(token), user_id,
                               datetime.now(timezone.utc) + timedelta(hours=auth.SESSION_HOURS))
            await conn.execute("UPDATE interventi.amministratori SET ultimo_accesso = now() WHERE id = $1", user_id)
        return token

    async def logout(self, token: str) -> None:
        await self.db.execute("DELETE FROM interventi.sessioni WHERE token_hash = $1", auth.token_hash(token))

    async def change_password(self, user_id: int, old: str, new: str) -> str | None:
        """Nuovo token di sessione (le altre sessioni si chiudono), o None se la vecchia è sbagliata."""
        stored = await self.db.fetchval("SELECT password_hash FROM interventi.amministratori WHERE id = $1", user_id)
        if not await asyncio.to_thread(auth.verify_password, old, stored):
            return None
        new_hash = await asyncio.to_thread(auth.hash_password, new)
        await self.db.execute("UPDATE interventi.amministratori SET password_hash = $2, cambia_password = false "
                              "WHERE id = $1", user_id, new_hash)
        await self.db.execute("DELETE FROM interventi.sessioni WHERE ac_id = $1", user_id)
        return await self._new_session(user_id)

    # --- Impostazioni ---------------------------------------------------------------------

    async def load_settings(self, user_id: int) -> dict[str, str]:
        async with self.db.acquire() as conn:
            return impostazioni.UTENTE.load(await tenants.load_user(conn, user_id))

    async def save_settings(self, user_id: int, values: dict[str, str]) -> None:
        async with self.db.acquire() as conn:
            await tenants.save_user(conn, user_id, values)

    def context(self, tenant) -> dict:
        r = self.registry
        return {"telegram_comune": r.system_flag("TELEGRAM_ENABLED") and bool(r.system.get("BOT_API_KEY")),
                "whatsapp_attivo": r.system_flag("WHATSAPP_ENABLED"),
                "whatsapp_riservato": r.whatsapp_has_lines and bool(tenant.phone_number_id)}

    def twilio(self):
        """Client REST di Twilio con le credenziali dell'admin di adesso."""
        if self._twilio is None:
            from condominio.whatsapp_twilio import TwilioClient
            get = self.registry.system.get
            self._twilio = TwilioClient(lambda: {"account_sid": get("TWILIO_ACCOUNT_SID"),
                                                 "auth_token": get("TWILIO_AUTH_TOKEN"), "waba_id": get("TWILIO_WABA_ID")})
        return self._twilio

    async def activation(self, tenant, linea: str | None) -> dict | None:
        """Link wa.me con "ATTIVA <codice>" per il numero a cui scrivono i condomini dell'amministratore; nella
        Sandbox di Twilio anche il link con la frase "join …" da mandare prima."""
        from condominio.whatsapp_twilio import sandbox_keyword
        numero = re.sub(r"\D", "", linea or "")
        if not numero:
            return None
        async with self.db.acquire() as conn:
            code = await tenants.activation_code(conn, tenant.id)
        out = {"numero": f"+{numero}", "codice": code, "testo": f"ATTIVA {code}",
               "link": f"https://wa.me/{numero}?text={quote(f'ATTIVA {code}')}", "join": None, "join_link": None}
        keyword = sandbox_keyword(self.registry.system.get("TWILIO_SANDBOX_KEYWORD"))
        if self.registry.whatsapp_twilio and keyword and not tenant.phone_number_id:
            out["join"] = f"join {keyword}"
            out["join_link"] = f"https://wa.me/{numero}?text={quote(out['join'])}"
        return out


def _cookie(request) -> str | None:
    return request.cookies.get(auth.SESSION_COOKIE)


def build_app(dash: Dashboard) -> web.Application:

    @web.middleware
    async def access(request, handler):
        if request.method not in ("GET", "HEAD") and not _same_origin(request):
            raise web.HTTPForbidden(text="richiesta da un'altra origine")
        if request.path not in PUBLIC:
            account = await dash.account(request)
            tenant = dash.registry.get(account["id"]) if account else None
            if account and tenant is None:  # account appena creato: il registro lo legge subito dopo
                await dash.registry.refresh()
                tenant = dash.registry.get(account["id"])
            must_change = bool(account and account["cambia_password"])
            if tenant is None or (must_change and request.path != "/api/password"):
                if request.path.startswith("/api/"):
                    raise web.HTTPUnauthorized(text="accesso richiesto")
                # Percorsi relativi: la dashboard può stare sotto un prefisso, dietro un proxy
                raise web.HTTPFound("login?cambia=1" if must_change else "login", headers={"Cache-Control": "no-store"})
            request[TENANT] = tenant
        return await handler(request)

    @web.middleware
    async def headers(request, handler):
        try:
            response = await handler(request)
        except web.HTTPException as e:
            response = e
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if isinstance(response, web.HTTPException):
            raise response
        return response

    async def json_body(request) -> dict:
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(text="Serve application/json")
        try:
            data = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise web.HTTPBadRequest(text="JSON non valido")
        if not isinstance(data, dict):
            raise web.HTTPBadRequest(text="JSON non valido")
        return data

    def session_cookie(request, token):
        resp = _json({"ok": True})
        auth.set_session_cookie(resp, request, auth.SESSION_COOKIE, token, secure=False)
        return resp

    async def login_page(request):
        # Con la password provvisoria la pagina chiede subito quella nuova
        account = await dash.account(request)
        if account and not account["cambia_password"]:
            raise web.HTTPFound("./")
        return web.FileResponse(LOGIN_HTML, headers={"Cache-Control": "no-store"})

    async def login(request):
        d = await json_body(request)
        username, password = d.get("username"), d.get("password")
        if not isinstance(username, str) or not isinstance(password, str) or len(username) > 40 or len(password) > 200:
            raise web.HTTPBadRequest(text="Nome utente e password non validi")
        username, ip = username.strip().lower(), auth.client_ip(request)
        if dash.throttle.blocked("u:" + username) or dash.throttle_ip.blocked(ip):
            raise web.HTTPTooManyRequests(text="Troppi tentativi: riprova tra qualche minuto")
        token = await dash.login(username, password, ip)
        if token is None:
            raise web.HTTPForbidden(text="Nome utente o password errati")
        return session_cookie(request, token)

    async def logout(request):
        if _cookie(request):
            await dash.logout(_cookie(request))
        resp = _json({"ok": True})
        auth.clear_session_cookie(resp, request, auth.SESSION_COOKIE)
        return resp

    async def password(request):
        d = await json_body(request)
        old, new = d.get("vecchia"), d.get("nuova")
        if not isinstance(old, str) or not isinstance(new, str):
            raise web.HTTPBadRequest(text="Dati non validi")
        if msg := auth.controlla_password(new):
            raise web.HTTPBadRequest(text=msg[0].upper() + msg[1:])
        key = f"p:{request[TENANT].id}"
        if dash.throttle.blocked(key):
            raise web.HTTPTooManyRequests(text="Troppi tentativi: riprova tra qualche minuto")
        token = await dash.change_password(request[TENANT].id, old, new)
        if token is None:
            dash.throttle.fail(key)
            raise web.HTTPForbidden(text="La password attuale non è corretta")
        return session_cookie(request, token)

    # --- Impostazioni -------------------------------------------------------------------

    schema = impostazioni.UTENTE

    async def settings_values(request) -> dict[str, str]:
        d = await json_body(request)
        values, clear = d.get("values") or {}, d.get("clear")
        if not isinstance(values, dict):
            raise web.HTTPBadRequest(text="JSON non valido")
        return schema.merge(await dash.load_settings(request[TENANT].id), values, clear if isinstance(clear, list) else [])

    async def config_schema(_request):
        return _json({"mode": "user", "sections": schema.sections})

    async def config_get(request):
        t = request[TENANT]
        values = await dash.load_settings(t.id)
        result = schema.validate(values, dash.context(t))
        public, secrets_set = schema.public(values)
        host = os.getenv("PUBLIC_HOST", "")
        main = dash.registry.system.get("WEBCHAT_DEFAULT_USER") == t.username
        line = (await dash.get_status(t.id)).get("linea")
        activation = await dash.activation(t, line)
        return _json({"values": public, "secrets_set": secrets_set, "nome": t.nome, "vars": {
            "PUBLIC_HOST": host, "WEBCHAT_URL": f"https://{host}/" if main else f"https://{host}/c/{t.username}/",
            "WHATSAPP_LINEA": line or "Lo comunica chi amministra il sistema",
            "WHATSAPP_ATTIVAZIONE": (activation["link"] + (" (prima: " + activation["join"] + ")" if activation["join"]
                                                           else "") + " · dettagli in Attività → WhatsApp Business")
            if activation else "Disponibile quando il numero WhatsApp è collegato"}, **result})

    async def config_check(request):
        return _json(schema.validate(await settings_values(request), dash.context(request[TENANT])))

    async def config_save(request):
        t = request[TENANT]
        values = await settings_values(request)
        result = schema.validate(values, dash.context(t))
        # Una sezione accesa a metà si può salvare (manca qualcosa); un valore sbagliato no
        bad = {k: e for k, e in result["errors"].items() if values.get(k)}
        if bad:
            return web.json_response({"ok": False, **result}, status=422)
        try:
            await dash.save_settings(t.id, values)
        except tenants.Conflitto as e:
            result["errors"][e.key] = str(e)
            result["status"][schema.section_of[e.key]["id"]] = "err"
            return web.json_response({"ok": False, **result}, status=422)
        log.info("Impostazioni salvate dall'amministratore %s", t.id)
        return _json({"ok": True, "secrets_set": schema.public(values)[1], **result})

    async def config_test(request):
        name = request.match_info["name"]
        if name not in {s.get("test") for s in schema.sections if s.get("test")}:
            raise web.HTTPNotFound()
        return _json(await impostazioni.run_test(name, await settings_values(request)))

    def page(path):
        async def handler(_request):
            return web.FileResponse(path, headers={"Cache-Control": "no-store"})
        return handler

    def moved(location):
        async def handler(_request):
            raise web.HTTPFound(location, headers={"Cache-Control": "no-store"})
        return handler

    async def asset(request):
        name = request.match_info["name"]
        if name not in ASSETS:
            raise web.HTTPNotFound()
        return web.FileResponse(os.path.join(WEB_DIR, name),
                                headers={"Cache-Control": "no-cache", "Content-Type": ASSETS[name]})

    async def status(request):
        status = dash.get_status(request[TENANT].id)
        if inspect.isawaitable(status):  # nel core lo stato dei canali si legge da NATS
            status = await status
        return _json({**status, "nome": request[TENANT].nome})

    async def conversations_api(request):
        return _json(await asyncio.to_thread(list_conversations, dash.sessions_dir(request[TENANT])))

    async def conversation_api(request):
        sessions_dir, chat = dash.sessions_dir(request[TENANT]), request.match_info["chat"]
        entries = await asyncio.to_thread(read_session, sessions_dir, chat, request.match_info["file"])
        if entries is None:
            raise web.HTTPNotFound()
        identity = await asyncio.to_thread(read_identity, sessions_dir, chat)
        return _json({"messages": conversation(entries), "identity": identity, "can_clear": chat.startswith(CHAT_PREFIX)})

    async def people_api(request):
        return _json(await asyncio.to_thread(list_people, dash.sessions_dir(request[TENANT])))

    async def chat_conversation_api(request):
        convs = await asyncio.to_thread(chat_conversations, dash.sessions_dir(request[TENANT]), request.match_info["chat"])
        if convs is None:
            raise web.HTTPNotFound()
        return _json({"conversazioni": convs})

    async def _clear(request, action, what):
        tenant = request[TENANT]
        sessions_dir = dash.sessions_dir(tenant)
        chat = request.match_info["chat"]
        if not await asyncio.to_thread(_chat_dir, sessions_dir, chat):
            raise web.HTTPNotFound()
        try:
            # Pi fermo e bloccato: altrimenti riscriverebbe identità e trascrizione che ha in memoria
            async with dash.pool.exclusive(tenant.id, chat[len(CHAT_PREFIX):]):
                result = await asyncio.to_thread(action, sessions_dir, chat)
        except TimeoutError:
            raise web.HTTPConflict(text="la chat sta elaborando una risposta: riprovare tra poco")
        log.warning("Amministratore %s: cancellazione %s della chat %s (%s)", tenant.id, what, chat, result)
        return result

    async def delete_identity(request):
        return _json({"removed": await _clear(request, clear_identity, "identità")})

    async def delete_messages(request):
        return _json({"removed_files": await _clear(request, clear_messages, "messaggi")})

    def _archive(request):
        documents = dash.documents(request[TENANT])
        if documents is None:
            raise web.HTTPServiceUnavailable(text="archivio dei documenti non configurato (REDIS_URL)")
        return documents

    async def _archive_call(coro):
        try:
            return await coro
        except web.HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - Redis giù: errore leggibile, non un 500 muto
            log.warning("Archivio dei documenti non raggiungibile: %s", e)
            raise web.HTTPServiceUnavailable(text="archivio dei documenti non raggiungibile (Redis)")

    # --- WhatsApp Business dell'amministratore (collegamento e bot in pausa) ------------------------

    def whatsapp_ready() -> str | None:
        """Perché il collegamento non si può fare, o None se si può."""
        r = dash.registry
        if not r.system_flag("WHATSAPP_ENABLED") or not r.whatsapp_has_lines:
            return "Il collegamento di un numero tuo non è attivo: chiedi a chi amministra il sistema (WhatsApp Business Platform o Twilio non è attiva)."
        if r.whatsapp_twilio:
            if not (r.system.get("TWILIO_ACCOUNT_SID") and r.system.get("TWILIO_AUTH_TOKEN")) or not os.getenv("PUBLIC_HOST"):
                return "Il collegamento del tuo cellulare non è ancora configurato: chiedi a chi amministra il sistema."
            return None
        if not (r.system.get("META_APP_ID") and r.system.get("META_ES_CONFIG_ID")) or not os.getenv("PUBLIC_HOST"):
            return "Il collegamento del tuo numero non è ancora configurato: chiedi a chi amministra il sistema."
        return None

    async def twilio_registration(t):
        """La registrazione del cellulare in corso, riletta da Twilio al massimo ogni 10 secondi."""
        if not dash.registry.whatsapp_twilio:
            return None
        loop = asyncio.get_running_loop()
        if loop.time() - dash._twilio_checked.get(t.id, 0) < 10:
            return await twilio_cellulare.current(dash.db, t.id)
        dash._twilio_checked[t.id] = loop.time()
        try:
            reg = await twilio_cellulare.refresh(dash.db, dash.twilio(), t.id)
        except Exception as e:  # noqa: BLE001 - Twilio giù: si mostra l'ultimo stato noto
            log.warning("Stato della registrazione Twilio non riletto: %s", e)
            return await twilio_cellulare.current(dash.db, t.id)
        if reg is None:
            await dash.registry.refresh()
        return reg

    async def whatsapp_api(request):
        t = request[TENANT]
        registration = await twilio_registration(t)
        t = dash.registry.get(t.id) or t  # appena attivato il cellulare la linea cambia
        async with dash.db.acquire() as conn:
            line = await tenants.get_line(conn, t.id)
            paused = await tenants.paused(conn, t.id)
        status = dash.get_status(t.id)
        if inspect.isawaitable(status):
            status = await status
        provider = dash.registry.system.get("WHATSAPP_PROVIDER") if dash.registry.system_flag("WHATSAPP_ENABLED") else ""
        return _json({"non_disponibile": whatsapp_ready(), "attivo": t.flag("WHATSAPP_ENABLED"), "fornitore": provider,
                      "linea": line and {"numero": line["numero"] or status.get("linea"),
                                         "coesistenza": line["coesistenza"], "proprio": line["proprio"],
                                         "collegata": line["collegata"], "stato": status.get("state")},
                      "registrazione": registration, "attivazione": await dash.activation(t, status.get("linea")),
                      "rispondi_a_tutti": t.get("WHATSAPP_ALLOWED_SENDERS").strip() == "*",
                      "pausa": paused})

    async def twilio_call(request, coro):
        reason = whatsapp_ready()
        if reason or not dash.registry.whatsapp_twilio:
            return web.json_response({"error": reason or "Twilio non è in uso."}, status=409)
        try:
            result = await coro
        except twilio_cellulare.RegistrationError as e:
            return web.json_response({"error": str(e)}, status=400)
        except tenants.Conflitto as e:
            return web.json_response({"error": str(e)}, status=409)
        dash._twilio_checked.pop(request[TENANT].id, None)
        await dash.registry.refresh()
        return _json({"ok": True, "registrazione": result})

    async def twilio_start(request):
        d = await json_body(request)
        return await twilio_call(request, twilio_cellulare.start(
            dash.db, dash.twilio(), request[TENANT].id, str(d.get("numero") or ""), str(d.get("nome") or ""),
            str(d.get("metodo") or "sms")))

    async def twilio_verify(request):
        d = await json_body(request)
        return await twilio_call(request, twilio_cellulare.verify(dash.db, dash.twilio(), request[TENANT].id,
                                                                  str(d.get("codice") or "")))

    async def twilio_cancel(request):
        return await twilio_call(request, twilio_cellulare.cancel(dash.db, dash.twilio(), request[TENANT].id))

    async def activation_renew(request):
        async with dash.db.acquire() as conn:
            await tenants.activation_code(conn, request[TENANT].id, renew=True)
        log.info("Nuovo codice di attivazione WhatsApp per l'amministratore %s", request[TENANT].id)
        return _json({"ok": True})

    async def whatsapp_link(request):
        reason = whatsapp_ready()
        if reason:
            return web.json_response({"error": reason}, status=409)
        async with dash.db.acquire() as conn:
            token = await tenants.create_link(conn, request[TENANT].id)
        log.info("Link per collegare WhatsApp Business creato per l'amministratore %s", request[TENANT].id)
        return _json({"url": f"https://{os.getenv('PUBLIC_HOST')}/whatsapp/collega?t={token}",
                      "minuti": tenants.LINK_MINUTES})

    async def whatsapp_resume(request):
        numero = re.sub(r"\D", "", request.match_info["numero"])
        async with dash.db.acquire() as conn:
            if not await tenants.resume(conn, request[TENANT].id, numero):
                raise web.HTTPNotFound(text="Conversazione non in pausa")
        log.info("Bot riattivato con %s dall'amministratore %s", numero, request[TENANT].id)
        return _json({"ok": True})

    async def documents_api(request):
        documents = dash.documents(request[TENANT])
        if documents is None:
            return _json({"configurato": False, "documenti": []})
        return _json({"configurato": True, "documenti": await _archive_call(documents.list())})

    async def document_api(request):
        doc = await _archive_call(_archive(request).get(request.match_info["uuid"]))
        if doc is None:
            raise web.HTTPNotFound()
        return _json(doc)

    async def document_original(request):
        found = await _archive_call(_archive(request).original(request.match_info["uuid"]))
        if found is None:
            raise web.HTTPNotFound()
        path, mime, nome = found
        inline = mime in INLINE_MIME and request.query.get("scarica") is None
        headers = {
            "Content-Type": mime if inline else "application/octet-stream",
            "Content-Disposition": _content_disposition("inline" if inline else "attachment", nome),
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "SAMEORIGIN",  # la pagina Documenti lo mostra in un riquadro
            "Cache-Control": "no-store",
        }
        if inline and not mime.startswith("application/pdf"):
            # Immagini e testo: niente script né risorse esterne (il PDF usa il visore del browser)
            headers["Content-Security-Policy"] = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox"
        return web.FileResponse(path, headers=headers)

    async def document_markdown(request):
        doc = await _archive_call(_archive(request).get(request.match_info["uuid"]))
        if doc is None or doc["markdown"] is None:
            raise web.HTTPNotFound()
        nome = os.path.splitext(doc["nome"] or doc["uuid"])[0] + ".md"
        return web.Response(text=doc["markdown"], content_type="text/markdown", charset="utf-8", headers={
            "Content-Disposition": _content_disposition("attachment", nome),
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    app = web.Application(middlewares=[headers, access], client_max_size=256 * 1024)
    app[auth.TRUST_PROXY] = dash.trust_proxy
    app.router.add_get("/login", login_page)
    app.router.add_post("/api/login", login)
    app.router.add_post("/api/logout", logout)
    app.router.add_post("/api/password", password)
    app.router.add_get("/api/schema", config_schema)
    app.router.add_get("/api/config", config_get)
    app.router.add_post("/api/check", config_check)
    app.router.add_post("/api/save", config_save)
    app.router.add_post("/api/test/{name}", config_test)
    app.router.add_get("/", page(PANEL_HTML))
    # Indirizzi delle versioni con pagine separate
    app.router.add_get("/configurazione", moved("./"))  # il browser conserva l'eventuale #sezione
    for old in ("conversazioni", "condomini", "documenti"):
        app.router.add_get("/" + old, moved("./#" + old))
    app.router.add_get("/{name:[a-z]+\\.(?:css|js)}", asset)
    app.router.add_get("/api/status", status)
    app.router.add_get("/api/conversations", conversations_api)
    app.router.add_get("/api/conversations/{chat}/{file}", conversation_api)
    app.router.add_get("/api/people", people_api)
    app.router.add_get("/api/chats/{chat}/conversation", chat_conversation_api)
    app.router.add_delete("/api/chats/{chat}/identity", delete_identity)
    app.router.add_delete("/api/chats/{chat}/messages", delete_messages)
    app.router.add_get("/api/whatsapp", whatsapp_api)
    app.router.add_post("/api/whatsapp/collega", whatsapp_link)
    app.router.add_delete("/api/whatsapp/pausa/{numero}", whatsapp_resume)
    app.router.add_post("/api/whatsapp/cellulare", twilio_start)
    app.router.add_post("/api/whatsapp/cellulare/codice", twilio_verify)
    app.router.add_delete("/api/whatsapp/cellulare", twilio_cancel)
    app.router.add_post("/api/whatsapp/attivazione", activation_renew)
    app.router.add_get("/api/documents", documents_api)
    app.router.add_get("/api/documents/{uuid}", document_api)
    app.router.add_get("/api/documents/{uuid}/originale", document_original)
    app.router.add_get("/api/documents/{uuid}/markdown", document_markdown)
    return app


async def start(dash: Dashboard, port: int) -> web.AppRunner:
    runner = web.AppRunner(build_app(dash), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("Dashboard degli amministratori in ascolto sulla porta %s", port)
    return runner
