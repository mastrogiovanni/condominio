"""Interfaccia di amministrazione: home con le spiegazioni, collegamento a WhatsApp (QR),
conversazioni in solo testo, conversazioni per condominio e condomino (da cellulare), dettaglio delle sessioni Pi, documenti scaricati dal portale (Redis e
volume dei file, vedi mcp/src/cedhouse_mcp/documents.py). Pagine in web/, menu comune in admin.js.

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
DOCUMENTS_HTML = os.path.join(WEB_DIR, "documents.html")
CONDOMINI_HTML = os.path.join(WEB_DIR, "condomini.html")  # conversazioni per identità, da cellulare
IDENTITY_FILE = "identita-portale.json"  # scritto da harness/cedhouse.ts
CONVERSATION_STATE_FILE = "conversazione.json"  # scritto da pi_harness.PiSession (chiusure)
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


def _closures(chat_path: str) -> dict[str, dict]:
    """Chiusure delle conversazioni della chat, per trascrizione: {file: {data, motivo}}."""
    try:
        with open(os.path.join(chat_path, CONVERSATION_STATE_FILE), encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    out = {}
    for c in (state.get("chiusure") if isinstance(state, dict) else None) or []:
        if isinstance(c, dict) and isinstance(c.get("trascrizione"), str):
            out[c["trascrizione"]] = {"data": c.get("data"), "motivo": c.get("motivo")}
    return out


def list_sessions(sessions_dir: str) -> list[dict]:
    """Tutte le trascrizioni, anche delle conversazioni chiuse (`chiusura` = quando e perché)."""
    result = []
    if not os.path.isdir(sessions_dir):
        return result
    for chat in os.listdir(sessions_dir):
        chat_path = os.path.join(sessions_dir, chat)
        if not _DIR_RE.match(chat) or not os.path.isdir(chat_path):
            continue
        closures = _closures(chat_path)
        for name in os.listdir(chat_path):
            path = os.path.join(chat_path, name)
            if not _FILE_RE.match(name) or not os.path.isfile(path):
                continue
            try:
                summary = summarize_session(_read_jsonl(path))
            except OSError as exc:
                log.warning("Sessione illeggibile %s: %s", path, exc)
                continue
            result.append({"chat": chat, "file": name, "size": os.path.getsize(path), **summary,
                           "chiusura": closures.get(name)})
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


# --- Conversazioni per identità (pagina Condomini) ------------------------------------------

def _channel(chat: str) -> str:
    """Canale di una chat dal nome della cartella (stessa regola di conversations.html)."""
    chat_id = chat[len(CHAT_PREFIX):] if chat.startswith(CHAT_PREFIX) else chat
    if chat_id.startswith("wa-"):
        return "WhatsApp"
    if chat_id.startswith("web-"):
        return "Chat web"
    if re.fullmatch(r"-?\d+", chat_id):
        return "Telegram"
    return ""


def _transcripts(chat_path: str) -> list[tuple[str, list[dict]]]:
    """(nome, voci) di ogni trascrizione Pi della chat, dalla più vecchia alla più recente."""
    out = []
    for name in os.listdir(chat_path):
        path = os.path.join(chat_path, name)
        if not _FILE_RE.match(name) or not os.path.isfile(path) or os.path.islink(path):
            continue
        try:
            out.append((name, _read_jsonl(path)))
        except OSError as exc:
            log.warning("Sessione illeggibile %s: %s", path, exc)
    out.sort(key=lambda t: summarize_session(t[1])["started"] or "")
    return out


def _person_key(identity: dict | None, chat: str) -> str:
    """Una persona identificata è condominio + nome (anche da più chat); le altre sono la chat."""
    if identity and identity.get("soggetto") and identity.get("condominio"):
        return "id:" + " ".join(identity["condominio"].split()).casefold() + "|" + \
            " ".join(identity["soggetto"].split()).casefold()
    return "chat:" + chat


def list_people(sessions_dir: str) -> list[dict]:
    """Le chat raggruppate per condomino identificato (identita-portale.json), più recenti prima.

    Le chat senza identità sono una voce ciascuna, con `soggetto` e `condominio` a None. Tutte le
    trascrizioni di una chat valgono per la sua identità attuale (anche quelle di prima)."""
    people: dict[str, dict] = {}
    if not os.path.isdir(sessions_dir):
        return []
    for chat in os.listdir(sessions_dir):
        chat_path = os.path.join(sessions_dir, chat)
        if not _DIR_RE.match(chat) or chat in (".", "..") or not os.path.isdir(chat_path) \
                or os.path.islink(chat_path):
            continue
        transcripts = _transcripts(chat_path)
        if not transcripts:
            continue
        identity = read_identity(sessions_dir, chat)
        if identity and identity.get("invalid"):
            identity = None
        updated, user_messages, last = None, 0, None
        for _name, entries in transcripts:
            s = summarize_session(entries)
            user_messages += s["user_messages"]
            if s["updated"] and (updated is None or s["updated"] > updated):
                updated = s["updated"]
            msgs = conversation(entries)
            if msgs and (last is None or (msgs[-1]["timestamp"] or "") >= (last["timestamp"] or "")):
                last = msgs[-1]
        key = _person_key(identity, chat)
        p = people.setdefault(key, {
            "key": key, "soggetto": (identity or {}).get("soggetto"),
            "condominio": (identity or {}).get("condominio"), "identificato": (identity or {}).get("data"),
            "chats": [], "conversazioni": 0, "messaggi": 0, "updated": None, "ultimo": None})
        p["chats"].append({"chat": chat, "canale": _channel(chat), "updated": updated})
        p["conversazioni"] += len(transcripts)
        p["messaggi"] += user_messages
        if updated and (p["updated"] is None or updated > p["updated"]):
            p["updated"] = updated
        if last and (p["ultimo"] is None or (last["timestamp"] or "") >= (p["ultimo"]["timestamp"] or "")):
            p["ultimo"] = {"role": last["role"], "text": last["text"][:200], "timestamp": last["timestamp"],
                           **({"error": True} if last.get("error") else {})}
    for p in people.values():
        p["chats"].sort(key=lambda c: c["updated"] or "", reverse=True)
    return sorted(people.values(), key=lambda p: p["updated"] or "", reverse=True)


def chat_conversations(sessions_dir: str, chat: str) -> list[dict] | None:
    """Tutte le conversazioni di una chat, in ordine, con i soli messaggi scambiati; None se non c'è."""
    if not _DIR_RE.match(chat) or chat in (".", ".."):
        return None
    path = os.path.join(sessions_dir, chat)
    if not os.path.isdir(path) or os.path.islink(path):
        return None
    closures = _closures(path)
    return [{"file": name, "chat": chat, "canale": _channel(chat),
             "started": summarize_session(entries)["started"], "chiusura": closures.get(name),
             "messages": conversation(entries)}
            for name, entries in _transcripts(path)]


# --- Documenti scaricati (scritti dal server MCP, qui solo letti) -----------------------------

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DOC_KEY_RE = re.compile(r"^documento:([0-9a-f-]{36})$")
# Tipi che il browser può mostrare senza eseguire niente: il resto si scarica come allegato
INLINE_MIME = {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp", "text/plain",
               "text/markdown", "text/csv"}
MAX_ACCESSI_SHOWN = 200


def _decode(h: dict) -> dict:
    return {(k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
            for k, v in h.items()}


class DocumentArchive:
    """Lettura dell'archivio dei documenti scaricati: metadati e Markdown in Redis, file nel volume."""

    def __init__(self, redis_client, base_dir: str):
        self.redis = redis_client
        self.base_dir = os.path.realpath(base_dir)

    @classmethod
    def from_env(cls) -> "DocumentArchive | None":
        url, base = os.getenv("REDIS_URL"), os.getenv("CONDOMINIO_DOCUMENTS_DIR")
        if not url or not base:
            return None
        import redis.asyncio as redis_async
        return cls(redis_async.from_url(url, socket_timeout=10, socket_connect_timeout=5), base)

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
        async for key in self.redis.scan_iter(match="documento:*", count=500):
            m = _DOC_KEY_RE.match(key.decode() if isinstance(key, bytes) else key)
            if m:
                uuids.append(m.group(1))
        out = []
        for uid in uuids:
            h = await self.redis.hgetall(f"documento:{uid}")
            if h:
                meta = self._meta(h)
                meta["accessi"] = await self.redis.llen(f"documento:{uid}:accessi")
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
        h = await self.redis.hgetall(f"documento:{uid}")
        if not h:
            return None
        meta = self._meta(h)
        md = await self.redis.get(f"documento:{uid}:markdown")
        if md is not None:
            meta["markdown"] = md.decode("utf-8", errors="replace") if isinstance(md, bytes) else md
        else:  # documenti archiviati prima che il Markdown andasse in Redis
            path = self._file(meta["file_markdown"], uid)
            meta["markdown"] = (await asyncio.to_thread(_read_text, path)) if path else None
        meta["originale_disponibile"] = self._file(meta["file_originale"], uid) is not None
        raw = await self.redis.lrange(f"documento:{uid}:accessi", -MAX_ACCESSI_SHOWN, -1)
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
        h = await self.redis.hgetall(f"documento:{uid}")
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


def build_app(get_status, sessions_dir: str | None = None, pool=None,
              documents: DocumentArchive | None = None) -> web.Application:
    """`get_status` restituisce (anche come coroutine) lo stato dei canali mostrato dalla pagina;
    `sessions_dir` è la cartella delle sessioni di Pi (una sottocartella per chat); `pool` è il
    SessionPool del core: serve a fermare Pi di una chat prima di cancellarne i file;
    `documents` è l'archivio dei documenti scaricati (None se Redis non è configurato)."""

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

    async def people_api(_request):
        if not sessions_dir:
            return _json([])
        return _json(await asyncio.to_thread(list_people, sessions_dir))

    async def chat_conversation_api(request):
        if not sessions_dir:
            raise web.HTTPNotFound()
        convs = await asyncio.to_thread(chat_conversations, sessions_dir, request.match_info["chat"])
        if convs is None:
            raise web.HTTPNotFound()
        return _json({"conversazioni": convs})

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

    def _archive():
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

    async def documents_api(_request):
        if documents is None:
            return _json({"configurato": False, "documenti": []})
        return _json({"configurato": True, "documenti": await _archive_call(documents.list())})

    async def document_api(request):
        doc = await _archive_call(_archive().get(request.match_info["uuid"]))
        if doc is None:
            raise web.HTTPNotFound()
        return _json(doc)

    async def document_original(request):
        found = await _archive_call(_archive().original(request.match_info["uuid"]))
        if found is None:
            raise web.HTTPNotFound()
        path, mime, nome = found
        inline = mime in INLINE_MIME and request.query.get("scarica") is None
        headers = {
            "Content-Type": mime if inline else "application/octet-stream",
            "Content-Disposition": _content_disposition("inline" if inline else "attachment", nome),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        }
        if inline and not mime.startswith("application/pdf"):
            # Immagini e testo: niente script né risorse esterne (il PDF usa il visore del browser)
            headers["Content-Security-Policy"] = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox"
        return web.FileResponse(path, headers=headers)

    async def document_markdown(request):
        doc = await _archive_call(_archive().get(request.match_info["uuid"]))
        if doc is None or doc["markdown"] is None:
            raise web.HTTPNotFound()
        nome = os.path.splitext(doc["nome"] or doc["uuid"])[0] + ".md"
        return web.Response(text=doc["markdown"], content_type="text/markdown", charset="utf-8", headers={
            "Content-Disposition": _content_disposition("attachment", nome),
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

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
    app.router.add_get("/condomini", page(CONDOMINI_HTML))
    app.router.add_get("/api/people", people_api)
    app.router.add_get("/api/chats/{chat}/conversation", chat_conversation_api)
    app.router.add_delete("/api/chats/{chat}/identity", delete_identity)
    app.router.add_delete("/api/chats/{chat}/messages", delete_messages)
    app.router.add_get("/documenti", page(DOCUMENTS_HTML))
    app.router.add_get("/api/documents", documents_api)
    app.router.add_get("/api/documents/{uuid}", document_api)
    app.router.add_get("/api/documents/{uuid}/originale", document_original)
    app.router.add_get("/api/documents/{uuid}/markdown", document_markdown)
    return app


async def start(get_status, port: int, sessions_dir: str | None = None, pool=None) -> web.AppRunner:
    documents = DocumentArchive.from_env()
    if documents is None:
        log.info("Archivio dei documenti non configurato (REDIS_URL / CONDOMINIO_DOCUMENTS_DIR): pagina Documenti vuota")
    runner = web.AppRunner(build_app(get_status, sessions_dir, pool, documents), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("Interfaccia web in ascolto sulla porta %s", port)
    return runner
