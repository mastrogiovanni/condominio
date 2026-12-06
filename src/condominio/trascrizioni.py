"""Lettura delle sessioni Pi dal disco: totali, testo scambiato, condòmini, cancellazioni.

La usano la dashboard dell'amministratore (dashboard.py), che mostra solo le conversazioni, e
l'interfaccia dell'admin (admin.py), che mostra anche passaggi interni, token e costi. Non importa
pi_harness: l'admin monta il volume delle sessioni in sola lettura e non avvia Pi."""
import json
import logging
import os
import re

from condominio import PROJECT_DIR

log = logging.getLogger("condominio.trascrizioni")

PI_AGENT_DIR = os.path.abspath(os.getenv("PI_CODING_AGENT_DIR", os.path.join(
    PROJECT_DIR, ".pi-agent")))
IDENTITY_FILE = "identita-portale.json"  # scritto da harness/cedhouse.ts
CONVERSATION_STATE_FILE = "conversazione.json"  # scritto da pi_harness.PiSession (chiusure)
CHAT_PREFIX = "chat-"  # cartelle create da pi_harness.PiSession
# Messaggi senza il bot (WhatsApp in coesistenza: risponde l'amministratore dal telefono), scritti dal core.
# Non è un .jsonl: Pi non deve scambiarlo per una sua trascrizione.
MANUAL_FILE = "whatsapp-manuale.ndjson"
# Nomi ammessi nelle URL delle sessioni: niente "/", "..", né file diversi dai .jsonl di Pi
# (nella stessa cartella c'è identita-portale.json, che non va esposto)
_DIR_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_FILE_RE = re.compile(r"^[A-Za-z0-9_.-]+\.jsonl$")


def user_dir(user_id: int) -> str:
    """Cartella dei dati di un amministratore (sessioni Pi, prompt)."""
    return os.path.join(PI_AGENT_DIR, "users", str(int(user_id)))


def sessions_dir(user_id: int) -> str:
    return os.path.join(user_dir(user_id), "sessions")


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


# Ciò che l'amministratore vede di una conversazione: niente costi, token, modelli, strumenti
_CONVERSATION_KEYS = ("chat", "file", "updated", "user_messages", "first_request", "chiusura")


def list_conversations(sessions_dir: str) -> list[dict]:
    return [{k: s[k] for k in _CONVERSATION_KEYS} for s in list_sessions(sessions_dir)]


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


def append_manual(sessions_dir: str, chat_id: str, entry: dict) -> None:
    """Aggiunge un messaggio scritto senza il bot (role "user" o "admin") all'archivio della chat."""
    path = os.path.join(sessions_dir, CHAT_PREFIX + chat_id)
    os.makedirs(path, exist_ok=True)
    with open(os.path.join(path, MANUAL_FILE), "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _manual(chat_path: str) -> list[dict]:
    """Messaggi scritti senza il bot, in ordine e senza doppioni (un messaggio riconsegnato si scrive due volte)."""
    path = os.path.join(chat_path, MANUAL_FILE)
    if not os.path.isfile(path) or os.path.islink(path):
        return []
    try:
        entries = _read_jsonl(path)
    except OSError as exc:
        log.warning("Archivio illeggibile %s: %s", path, exc)
        return []
    seen, out = set(), []
    for e in entries:
        if e.get("id") in seen or e.get("role") not in ("user", "admin"):
            continue
        seen.add(e.get("id"))
        out.append({"role": e["role"], "text": str(e.get("text") or ""), "timestamp": e.get("timestamp")})
    return sorted(out, key=lambda m: m["timestamp"] or "")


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
        if (_FILE_RE.match(name) or name == MANUAL_FILE) and os.path.isfile(full) and not os.path.islink(full):
            os.remove(full)
            removed += 1
    return removed


# --- Conversazioni per identità (pagina Per condominio) ------------------------------------------

def _channel(chat: str) -> str:
    """Canale di una chat dal nome della cartella (stessa regola di web/comune.js)."""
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
        transcripts, manual = _transcripts(chat_path), _manual(chat_path)
        if not transcripts and not manual:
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
        if manual:
            user_messages += sum(m["role"] == "user" for m in manual)
            if manual[-1]["timestamp"] and (updated is None or manual[-1]["timestamp"] > updated):
                updated = manual[-1]["timestamp"]
            if last is None or (manual[-1]["timestamp"] or "") >= (last["timestamp"] or ""):
                last = manual[-1]
        key = _person_key(identity, chat)
        p = people.setdefault(key, {
            "key": key, "soggetto": (identity or {}).get("soggetto"),
            "condominio": (identity or {}).get("condominio"), "identificato": (identity or {}).get("data"),
            "chats": [], "conversazioni": 0, "messaggi": 0, "updated": None, "ultimo": None})
        p["chats"].append({"chat": chat, "canale": _channel(chat), "updated": updated})
        p["conversazioni"] += len(transcripts) + bool(manual)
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
    out = [{"file": name, "chat": chat, "canale": _channel(chat),
            "started": summarize_session(entries)["started"], "chiusura": closures.get(name),
            "messages": conversation(entries)}
           for name, entries in _transcripts(path)]
    manual = _manual(path)
    if manual:  # una "conversazione" sola: i messaggi scambiati con l'amministratore, bot in pausa
        out.append({"file": MANUAL_FILE, "chat": chat, "canale": _channel(chat), "started": manual[0]["timestamp"],
                    "chiusura": None, "manuale": True, "messages": manual})
    return out
