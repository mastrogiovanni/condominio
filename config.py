"""Impostazioni comuni a tutti i servizi: avvio, log, impostazioni dell'admin.

Le impostazioni dell'admin stanno in .env (ENV_FILE): le scrive l'interfaccia dell'admin (admin.py), ma si
possono anche modificare a mano. L'admin ne pubblica una copia in SYSTEM_DIR (volume "sistema"), che gli
altri servizi leggono: così vedono ogni modifica senza riavviare e senza accedere alla cartella del
progetto. Le impostazioni degli amministratori sono invece nel database (tenants.py).
"""
import asyncio
import io
import json
import logging
import os
import re
import tempfile
from urllib.parse import quote

from dotenv import dotenv_values, load_dotenv
from dotenv.parser import parse_stream

load_dotenv()

_PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.abspath(os.getenv("ENV_FILE", os.path.join(_PROJECT_DIR, ".env")))
# Copia di .env per gli altri servizi: la scrive solo l'admin
SYSTEM_DIR = os.path.abspath(os.getenv("SYSTEM_DIR", os.path.join(_PROJECT_DIR, ".sistema")))
SYSTEM_FILE = "sistema.json"
# Collegamento al database: DB_HOST vuoto = il PostgreSQL di compose.yaml (DATABASE_URL)
DB_KEYS = {"host": "DB_HOST", "port": "DB_PORT", "name": "DB_NAME", "user": "DB_USER", "password": "DB_PASSWORD"}
ADMIN_PASSWORD = "ADMIN_PASSWORD_HASH"


def env_flag(name: str, default: bool = True) -> bool:
    return flag(os.getenv(name), default)


def flag(value, default: bool = False) -> bool:
    value = str(value if value is not None else "").strip().lower()
    if not value:
        return default
    return value not in ("0", "false", "no", "off")


def setup_logging() -> None:
    handlers = [logging.StreamHandler()]
    if os.getenv("LOG_FILE"):
        handlers.append(logging.FileHandler(os.getenv("LOG_FILE"), encoding="utf-8"))
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=handlers,
    )
    # httpx logga ogni richiesta a Telegram (incluso il token nell'URL): silenziamolo
    logging.getLogger("httpx").setLevel(logging.WARNING)


def set_log_level(level: str | None) -> None:
    """Livello scelto dall'admin: vale subito, senza riavviare."""
    level = (level or "").strip().upper()
    if level in ("DEBUG", "INFO", "WARNING", "ERROR"):
        logging.getLogger().setLevel(level)


# --- .env --------------------------------------------------------------------------------------

_SAFE_VALUE = re.compile(r"^[A-Za-z0-9_./:@,+*=-]*$")


def env_quote(value: str) -> str:
    """Valore per .env letto allo stesso modo da docker compose e da python-dotenv.

    Tra apici singoli il testo è letterale per entrambi; tra doppi apici servono gli escape, e "\\$" si
    legge in modo diverso: per questo ' insieme a $ non è ammesso."""
    if any(c in value for c in "\n\r\0"):
        raise ValueError("a capo non ammesso")
    if _SAFE_VALUE.match(value):
        return value
    if "'" not in value and "\\" not in value:
        return f"'{value}'"
    if "$" in value:
        raise ValueError("$ insieme a ' o \\ non è ammesso")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def read_env() -> dict[str, str]:
    try:
        with open(ENV_FILE, encoding="utf-8") as f:
            return {k: v or "" for k, v in dotenv_values(stream=f, interpolate=False).items()}
    except FileNotFoundError:
        return {}


def write_env(changes: dict[str, str]) -> None:
    """Cambia in .env solo le variabili indicate ("" = toglierla): commenti e resto del file non cambiano.
    La versione precedente resta in .env.bak. Poi pubblica la copia per gli altri servizi."""
    changes = {k: "" if v is None else str(v) for k, v in changes.items()}
    lines = {k: f"{k}={env_quote(v)}\n" for k, v in changes.items() if v}
    try:
        with open(ENV_FILE, encoding="utf-8") as f:
            old = f.read()
    except FileNotFoundError:
        old = ""
    out = []
    for b in parse_stream(io.StringIO(old)):
        if b.error or b.key not in changes:
            out.append(b.original.string)
        else:
            before = b.original.string[:len(b.original.string) - len(b.original.string.lstrip())]
            out.append(before + lines.pop(b.key, ""))
    text = "".join(out)
    if lines and text and not text.endswith("\n"):
        text += "\n"
    text += "".join(lines.values())
    if text != old:
        if old:
            _write_private(ENV_FILE + ".bak", old)
        _write_private(ENV_FILE, text)
    publish()


def _write_private(path: str, text: str, mode: int = 0o600) -> None:
    """Scrittura atomica: chi legge vede il file vecchio o quello nuovo, mai uno a metà."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# --- Copia per gli altri servizi ------------------------------------------------------------------

def system_path() -> str:
    return os.path.join(SYSTEM_DIR, SYSTEM_FILE)


def publish() -> bool:
    """Aggiorna la copia di .env. Vero se è cambiata."""
    # L'hash della password dell'admin serve solo all'admin
    data = {k: v for k, v in read_env().items() if k != ADMIN_PASSWORD}
    try:
        if _published() == data:
            return False
    except (OSError, ValueError):
        pass
    # 640: l'admin può girare con l'utente di chi possiede .env, gli altri servizi sono dello stesso gruppo
    _write_private(system_path(), json.dumps(data, ensure_ascii=False, indent=1), 0o640)
    return True


def _published() -> dict[str, str] | None:
    try:
        with open(system_path(), encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise ValueError(f"{system_path()}: contenuto non valido")
    return data


def read_system() -> dict[str, str]:
    """Le impostazioni dell'admin: la copia pubblicata, o .env se l'admin non è mai partito."""
    data = _published()
    return read_env() if data is None else data


def system_version() -> tuple | None:
    """Cambia quando cambia la copia pubblicata."""
    try:
        st = os.stat(system_path())
        return st.st_mtime_ns, st.st_ino
    except OSError:
        return None


# --- Database --------------------------------------------------------------------------------------

def database_of(values: dict[str, str]) -> dict | None:
    if not values.get("DB_HOST"):
        return None
    return {k: values.get(v, "") for k, v in DB_KEYS.items()}


def build_database_url(db: dict) -> str:
    q = lambda v: quote(str(v), safe="")  # noqa: E731
    return f"postgresql://{q(db['user'])}:{q(db.get('password') or '')}@{db['host']}:{int(db.get('port') or 5432)}/{q(db['name'])}"


def database_url() -> str:
    """Quello scelto dall'admin, altrimenti DATABASE_URL (il PostgreSQL di compose.yaml)."""
    db = database_of(read_system())
    return build_database_url(db) if db else os.getenv("DATABASE_URL", "")


async def watch_database(stop: asyncio.Event, interval: float = 5) -> None:
    """Ferma il servizio quando l'admin cambia database: il container riparte e usa quello nuovo."""
    current = database_url()
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), interval)
        except asyncio.TimeoutError:
            pass
        try:
            changed = database_url() != current
        except (OSError, ValueError):
            continue
        if changed:
            logging.getLogger("condominio.config").warning("Database cambiato dall'admin: riavvio del servizio")
            stop.set()
