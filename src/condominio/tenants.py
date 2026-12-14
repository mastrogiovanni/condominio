"""Amministratori e impostazioni: nel database, con una copia in memoria in ogni servizio.

    gestione.sistema        stato interno (a chi vanno i dati precedenti al multi-amministratore)
    gestione.impostazioni   impostazioni di ogni amministratore (impostazioni.UTENTE), per user_id
    gestione.linee          numero WhatsApp riservato a un amministratore (Phone Number ID); se collegato
                            dall'amministratore con Embedded Signup anche account, token e coesistenza
    gestione.whatsapp_link  link monouso per collegare il proprio WhatsApp Business (whatsapp_onboarding.py)
    gestione.whatsapp_pausa conversazioni in cui il bot tace: l'amministratore ha risposto dal telefono
    gestione.whatsapp_attivazione   codice dell'amministratore: chi scrive "ATTIVA <codice>" diventa suo condomino
    gestione.twilio_registrazione   cellulare dell'amministratore in registrazione come mittente Twilio
    gestione.numeri         numeri e ID di chi scrive sulle linee comuni -> user_id (uno solo)
    interventi.amministratori   gli account: il loro id è lo user_id (interventi/accounts.py)

Le impostazioni dell'admin (impostazioni.SISTEMA) NON sono qui: stanno in .env (config.py).

Chi usa una configurazione la chiede al `Registry` indicando lo user_id. Il registro la tiene in
memoria e la rilegge quando cambia (NOTIFY di PostgreSQL o nuovo .env) e comunque ogni REFRESH secondi, quindi una
modifica vale subito e un database momentaneamente giù non ferma i canali.

Di chi è un messaggio:
  linea riservata (bot Telegram o numero WhatsApp di un amministratore) -> quell'amministratore
  linea comune -> l'amministratore che ha elencato il numero (o l'ID Telegram) di chi scrive
"""
import asyncio
import hashlib
import logging
import re
import secrets
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import asyncpg

from condominio import config
from condominio.config import flag, set_log_level
from condominio.impostazioni import SISTEMA, UTENTE, field_error
from condominio.interventi import accounts

log = logging.getLogger("condominio.tenants")

CHECK = 2             # secondi: controllo di .env
REFRESH = 30          # secondi: rilettura anche senza NOTIFY
CONNECT_DELAY = 2
NOTIFY_CHANNEL = "gestione"
# Stato interno, nel database perché riguarda i suoi dati
LEGACY_OWNER = "LEGACY_OWNER"   # user_id a cui vanno i dati precedenti al multi-amministratore

SCHEMA = accounts.SCHEMA + """
CREATE SCHEMA IF NOT EXISTS gestione;

CREATE TABLE IF NOT EXISTS gestione.sistema (
    chiave TEXT PRIMARY KEY,
    valore TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gestione.impostazioni (
    user_id BIGINT NOT NULL REFERENCES interventi.amministratori(id) ON DELETE CASCADE,
    chiave  TEXT NOT NULL,
    valore  TEXT NOT NULL,
    PRIMARY KEY (user_id, chiave)
);

CREATE TABLE IF NOT EXISTS gestione.linee (
    user_id         BIGINT PRIMARY KEY REFERENCES interventi.amministratori(id) ON DELETE CASCADE,
    phone_number_id TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS gestione.numeri (
    canale  TEXT NOT NULL CHECK (canale IN ('whatsapp', 'telegram')),
    numero  TEXT NOT NULL,
    user_id BIGINT NOT NULL REFERENCES interventi.amministratori(id) ON DELETE CASCADE,
    PRIMARY KEY (canale, numero)
);
CREATE INDEX IF NOT EXISTS numeri_user ON gestione.numeri (user_id);

-- Numero collegato dall'amministratore (Embedded Signup): account WhatsApp, token dell'integrazione,
-- coesistenza con l'app WhatsApp Business sul telefono
ALTER TABLE gestione.linee ADD COLUMN IF NOT EXISTS waba_id TEXT;
ALTER TABLE gestione.linee ADD COLUMN IF NOT EXISTS access_token TEXT;
ALTER TABLE gestione.linee ADD COLUMN IF NOT EXISTS coesistenza BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE gestione.linee ADD COLUMN IF NOT EXISTS numero TEXT;
ALTER TABLE gestione.linee ADD COLUMN IF NOT EXISTS collegata TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS gestione.whatsapp_link (
    token_hash TEXT PRIMARY KEY,
    user_id    BIGINT NOT NULL REFERENCES interventi.amministratori(id) ON DELETE CASCADE,
    scade      TIMESTAMPTZ NOT NULL
);

-- Fornitore della linea: 'cloud' (Phone Number ID di Meta) o 'twilio' (numero di telefono). Vale solo la linea
-- del fornitore in uso: cambiando fornitore l'amministratore torna sul numero comune
ALTER TABLE gestione.linee ADD COLUMN IF NOT EXISTS fornitore TEXT NOT NULL DEFAULT 'cloud';

CREATE TABLE IF NOT EXISTS gestione.whatsapp_attivazione (
    user_id BIGINT PRIMARY KEY REFERENCES interventi.amministratori(id) ON DELETE CASCADE,
    codice  TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS gestione.twilio_registrazione (
    user_id    BIGINT PRIMARY KEY REFERENCES interventi.amministratori(id) ON DELETE CASCADE,
    sid        TEXT NOT NULL,
    numero     TEXT NOT NULL UNIQUE,
    nome       TEXT NOT NULL,
    metodo     TEXT NOT NULL,
    stato      TEXT NOT NULL,
    errore     TEXT,
    aggiornata TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS gestione.whatsapp_pausa (
    user_id BIGINT NOT NULL REFERENCES interventi.amministratori(id) ON DELETE CASCADE,
    numero  TEXT NOT NULL,
    dal     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, numero)
);
"""

LINK_MINUTES = 60     # validità del link per collegare WhatsApp Business
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # senza 0/O e 1/I: si legge anche a voce
CODE_LENGTH = 6


def line_kind(system: dict[str, str]) -> str:
    """Il tipo di linea riservata del fornitore WhatsApp in uso."""
    return "twilio" if system.get("WHATSAPP_PROVIDER") == "twilio" else "cloud"


def common_line(system: dict[str, str]) -> str:
    """La linea comune del fornitore in uso: Phone Number ID (Meta) o numero (Twilio, solo cifre)."""
    if line_kind(system) == "twilio":
        return re.sub(r"\D", "", system.get("TWILIO_WHATSAPP_NUMBER") or "")
    return system.get("WHATSAPP_PHONE_NUMBER_ID") or ""


class Conflitto(ValueError):
    """Valore già usato da un altro amministratore."""

    def __init__(self, key: str, message: str):
        super().__init__(message)
        self.key = key


def items(value: str | None) -> list[str]:
    return [i.strip() for i in (value or "").split(",") if i.strip()]


def phones(value: str | None) -> set[str]:
    return {d for d in (re.sub(r"\D", "", i) for i in items(value)) if d}


@dataclass
class Tenant:
    id: int
    username: str
    nome: str
    attivo: bool
    values: dict[str, str] = field(default_factory=dict)
    phone_number_id: str = ""
    line_token: str = ""         # token del numero collegato con Embedded Signup (vuoto = quello dell'admin)
    coexistence: bool = False    # il numero è anche nell'app WhatsApp Business del telefono

    def get(self, key: str) -> str:
        return self.values.get(key) or ""

    def flag(self, key: str) -> bool:
        return self.attivo and flag(self.values.get(key))

    @property
    def telegram_token(self) -> str:
        """Token del bot riservato, se c'è ed è acceso."""
        return self.get("BOT_API_KEY") if self.flag("TELEGRAM_ENABLED") else ""

    def __repr__(self) -> str:  # mai le impostazioni (segreti) nei log
        return f"Tenant({self.id}, {self.username!r})"


# --- Scrittura -----------------------------------------------------------------------------------

async def ensure_schema(conn) -> None:
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('interventi.schema'))")
        await conn.execute(SCHEMA)


async def notify(conn) -> None:
    await conn.execute(f"NOTIFY {NOTIFY_CHANNEL}")


async def _lock(conn) -> None:
    """Una modifica alla volta: i controlli di unicità riguardano più righe."""
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('gestione.modifica'))")


def load_system() -> dict[str, str]:
    """Le impostazioni dell'admin, da .env. Un valore scritto male a mano si ignora (vale il predefinito)."""
    out = {}
    for k, v in config.read_system().items():
        f = SISTEMA.fields.get(k)
        if f is None or k not in SISTEMA.keys or not v:
            continue
        if err := field_error(f, v):
            log.warning(".env: %s ignorata (%s)", k, err)
            continue
        out[k] = v
    return out


async def load_state(conn) -> dict[str, str]:
    return {r["chiave"]: r["valore"] for r in await conn.fetch("SELECT chiave, valore FROM gestione.sistema")}


async def set_state(conn, values: dict[str, str]) -> None:
    await conn.executemany("INSERT INTO gestione.sistema VALUES ($1, $2) ON CONFLICT (chiave) "
                           "DO UPDATE SET valore = excluded.valore", list(values.items()))
    await notify(conn)


async def load_user(conn, user_id: int) -> dict[str, str]:
    return {r["chiave"]: r["valore"] for r in await conn.fetch(
        "SELECT chiave, valore FROM gestione.impostazioni WHERE user_id = $1", user_id)}


async def resync(conn, system: dict[str, str] | None = None) -> None:
    """Ricalcola i numeri di tutti: con un altro collegamento WhatsApp cambia chi è sulla linea comune."""
    async with conn.transaction():
        await _lock(conn)
        await conn.execute("DELETE FROM gestione.numeri")  # nessun conflitto tra valori vecchi e nuovi
        for r in await conn.fetch("SELECT id FROM interventi.amministratori ORDER BY id"):
            try:
                async with conn.transaction():
                    await sync_numbers(conn, r["id"], system)
            except Conflitto as e:
                # Chi è arrivato prima tiene il numero; l'altro lo vede quando salva
                log.error("Numeri dell'amministratore %s non attivi: %s", r["id"], e)
        await notify(conn)


async def set_system(conn, values: dict[str, str]) -> None:
    """Scrive in .env le impostazioni dell'admin (solo dal processo dell'admin) e avvisa i servizi."""
    async with conn.transaction():
        await _lock(conn)
        before = load_system()
        after = {k: v for k, v in {**before, **values}.items() if v not in (None, "")}
        if after.get("WHATSAPP_PROVIDER") != before.get("WHATSAPP_PROVIDER"):
            await resync(conn, after)
        config.write_env(values)
        await notify(conn)


async def check_system(conn, values: dict[str, str]) -> None:
    username = values.get("WEBCHAT_DEFAULT_USER")
    if username and not await conn.fetchval("SELECT 1 FROM interventi.amministratori WHERE username = $1", username):
        raise Conflitto("WEBCHAT_DEFAULT_USER", "Nessun amministratore con questo nome utente")
    token = values.get("BOT_API_KEY")
    if token and await conn.fetchval("SELECT 1 FROM gestione.impostazioni WHERE chiave = 'BOT_API_KEY' AND valore = $1",
                                     token):
        raise Conflitto("BOT_API_KEY", "Questo bot è già usato da un amministratore")
    line = values.get("WHATSAPP_PHONE_NUMBER_ID")
    if line and await conn.fetchval("SELECT 1 FROM gestione.linee WHERE phone_number_id = $1", line):
        raise Conflitto("WHATSAPP_PHONE_NUMBER_ID", "Questo numero è riservato a un amministratore")
    number = re.sub(r"\D", "", values.get("TWILIO_WHATSAPP_NUMBER") or "")
    if number and await conn.fetchval("SELECT 1 FROM gestione.linee WHERE phone_number_id = $1 UNION ALL "
                                      "SELECT 1 FROM gestione.twilio_registrazione WHERE numero = $1", number):
        raise Conflitto("TWILIO_WHATSAPP_NUMBER", "Questo numero è il cellulare di un amministratore")


async def save_user(conn, user_id: int, values: dict[str, str]) -> None:
    """Impostazioni di un amministratore. Conflitto se usa un numero o un bot di un altro."""
    async with conn.transaction():
        await _lock(conn)
        token = values.get("BOT_API_KEY")
        if token and (await conn.fetchval("SELECT 1 FROM gestione.impostazioni WHERE chiave = 'BOT_API_KEY' "
                                          "AND valore = $1 AND user_id <> $2", token, user_id)
                      or load_system().get("BOT_API_KEY") == token):
            raise Conflitto("BOT_API_KEY", "Questo bot è già usato: crea un bot solo tuo con @BotFather")
        await conn.execute("DELETE FROM gestione.impostazioni WHERE user_id = $1", user_id)
        await conn.executemany("INSERT INTO gestione.impostazioni (user_id, chiave, valore) VALUES ($1, $2, $3)",
                               [(user_id, k, str(v)) for k, v in values.items() if k in UTENTE.keys and v])
        await sync_numbers(conn, user_id)
        await notify(conn)


async def set_line(conn, user_id: int, phone_number_id: str, *, waba_id: str | None = None,
                   access_token: str | None = None, coexistence: bool = False, numero: str | None = None,
                   kind: str | None = None, linked: bool = False) -> None:
    """Numero WhatsApp riservato a un amministratore (vuoto = usa quello comune).

    Con access_token è un numero collegato dall'amministratore (Embedded Signup): si usa il suo token. Con
    linked è il suo cellulare registrato su Twilio. Lo stesso numero senza access_token né linked (l'admin salva la
    scheda dell'amministratore) lascia il collegamento com'è. `kind` (cloud o twilio): quello del fornitore in uso."""
    system = load_system()
    kind = kind or line_kind(system)
    if kind == "twilio":
        phone_number_id = re.sub(r"\D", "", phone_number_id or "")
    async with conn.transaction():
        await _lock(conn)
        current = await conn.fetchrow("SELECT phone_number_id, fornitore FROM gestione.linee WHERE user_id = $1",
                                      user_id)
        if ((phone_number_id and current and tuple(current) == (phone_number_id, kind) and access_token is None
                and not linked) or (not phone_number_id and current and current["fornitore"] != kind)):
            # Stesso numero, oppure nessun numero per questo fornitore: la linea dell'altro fornitore resta
            await sync_numbers(conn, user_id)
            await notify(conn)
            return
        await conn.execute("DELETE FROM gestione.linee WHERE user_id = $1", user_id)
        if phone_number_id:
            if common_line({**system, "WHATSAPP_PROVIDER": kind}) == phone_number_id:
                raise Conflitto("phone_number_id", "È il numero comune: lascia vuoto per usarlo")
            try:
                async with conn.transaction():
                    await conn.execute(
                        "INSERT INTO gestione.linee (user_id, phone_number_id, waba_id, access_token, coesistenza, "
                        "numero, collegata, fornitore) VALUES ($1, $2, $3, $4, $5, $6, CASE WHEN $4::text IS NULL "
                        "AND NOT $8 THEN NULL ELSE now() END, $7)", user_id, phone_number_id, waba_id, access_token,
                        coexistence, numero, kind, linked)
            except asyncpg.UniqueViolationError:
                raise Conflitto("phone_number_id", "Questo Phone Number ID è già di un altro amministratore") from None
        await sync_numbers(conn, user_id)
        await notify(conn)


async def get_line(conn, user_id: int, kind: str | None = None) -> dict | None:
    """Il numero riservato dell'amministratore per il fornitore in uso, senza il token."""
    row = await conn.fetchrow("SELECT phone_number_id, waba_id, coesistenza, numero, collegata, fornitore, "
                              "(access_token IS NOT NULL OR (fornitore = 'twilio' AND collegata IS NOT NULL)) AS proprio "
                              "FROM gestione.linee WHERE user_id = $1 AND fornitore = $2", user_id,
                              kind or line_kind(load_system()))
    return dict(row) if row else None


# --- Collegamento di WhatsApp Business (whatsapp_onboarding.py) -------------------------------------

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_link(conn, user_id: int) -> str:
    """Link monouso per collegare il proprio WhatsApp Business: si salva solo l'impronta del token."""
    token = secrets.token_urlsafe(32)
    await conn.execute("DELETE FROM gestione.whatsapp_link WHERE scade < now() OR user_id = $1", user_id)
    await conn.execute("INSERT INTO gestione.whatsapp_link VALUES ($1, $2, now() + make_interval(mins => $3))",
                       _hash(token), user_id, LINK_MINUTES)
    return token


async def link_owner(conn, token: str, *, consume: bool = False) -> int | None:
    """Amministratore del link, se valido e attivo; con consume il link non vale più."""
    if not token or len(token) > 100:
        return None
    sql = "DELETE FROM gestione.whatsapp_link" if consume else "SELECT user_id FROM gestione.whatsapp_link"
    return await conn.fetchval(
        f"{sql} WHERE token_hash = $1 AND scade > now() AND user_id IN "
        f"(SELECT id FROM interventi.amministratori WHERE attivo){' RETURNING user_id' if consume else ''}",
        _hash(token))


# --- Codice di attivazione: "ATTIVA <codice>" su WhatsApp associa il numero all'amministratore ----------

async def activation_code(conn, user_id: int, *, renew: bool = False) -> str:
    """Il codice dell'amministratore (creato la prima volta; con renew uno nuovo: il vecchio non vale più)."""
    if not renew and (code := await conn.fetchval(
            "SELECT codice FROM gestione.whatsapp_attivazione WHERE user_id = $1", user_id)):
        return code
    while True:
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        try:
            async with conn.transaction():
                await conn.execute("INSERT INTO gestione.whatsapp_attivazione VALUES ($1, $2) ON CONFLICT (user_id) "
                                   "DO UPDATE SET codice = excluded.codice", user_id, code)
            return code
        except asyncpg.UniqueViolationError:
            continue  # stesso codice di un altro: se ne estrae un altro


async def activation_owner(conn, code: str) -> int | None:
    return await conn.fetchval("SELECT user_id FROM gestione.whatsapp_attivazione WHERE codice = $1", code.upper())


async def add_sender(conn, user_id: int, numero: str) -> bool:
    """Aggiunge il numero ai "Numeri a cui rispondere". False se c'era già (o si risponde a tutti).
    Conflitto se è già di un altro amministratore sulla linea comune."""
    async with conn.transaction():
        await _lock(conn)
        values = await load_user(conn, user_id)
        raw = (values.get("WHATSAPP_ALLOWED_SENDERS") or "").strip()
        if raw == "*" or numero in phones(raw):
            return False
        values["WHATSAPP_ALLOWED_SENDERS"] = ",".join(items(raw) + [numero])
        await conn.execute("INSERT INTO gestione.impostazioni (user_id, chiave, valore) VALUES ($1, $2, $3) "
                           "ON CONFLICT (user_id, chiave) DO UPDATE SET valore = excluded.valore",
                           user_id, "WHATSAPP_ALLOWED_SENDERS", values["WHATSAPP_ALLOWED_SENDERS"])
        await sync_numbers(conn, user_id)
        await notify(conn)
    return True


# --- Cellulare dell'amministratore come mittente Twilio (dashboard.py, whatsapp_twilio.py) -----------

async def twilio_registration(conn, user_id: int) -> dict | None:
    row = await conn.fetchrow("SELECT * FROM gestione.twilio_registrazione WHERE user_id = $1", user_id)
    return dict(row) if row else None


async def twilio_registrations(conn) -> list[dict]:
    return [dict(r) for r in await conn.fetch("SELECT * FROM gestione.twilio_registrazione")]


async def start_twilio_registration(conn, user_id: int, numero: str) -> None:
    """Controlla che il numero sia libero prima di chiederlo a Twilio (Conflitto se non lo è)."""
    async with conn.transaction():
        await _lock(conn)
        if numero == common_line({**load_system(), "WHATSAPP_PROVIDER": "twilio"}):
            raise Conflitto("numero", "È il numero comune: non può essere anche il tuo")
        if await conn.fetchval("SELECT 1 FROM gestione.linee WHERE phone_number_id = $1 AND user_id <> $2 UNION ALL "
                               "SELECT 1 FROM gestione.twilio_registrazione WHERE numero = $1 AND user_id <> $2",
                               numero, user_id):
            raise Conflitto("numero", "Questo numero è già usato da un altro amministratore")


async def save_twilio_registration(conn, user_id: int, **values) -> None:
    """Crea o aggiorna la registrazione (sid, numero, nome, metodo, stato, errore)."""
    current = await twilio_registration(conn, user_id) or {}
    row = {k: values.get(k, current.get(k)) for k in ("sid", "numero", "nome", "metodo", "stato", "errore")}
    try:
        await conn.execute(
            "INSERT INTO gestione.twilio_registrazione (user_id, sid, numero, nome, metodo, stato, errore) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT (user_id) DO UPDATE SET sid = excluded.sid, "
            "numero = excluded.numero, nome = excluded.nome, metodo = excluded.metodo, stato = excluded.stato, "
            "errore = excluded.errore, aggiornata = now()", user_id, *row.values())
    except asyncpg.UniqueViolationError:
        raise Conflitto("numero", "Questo numero è già usato da un altro amministratore") from None


async def delete_twilio_registration(conn, user_id: int) -> None:
    await conn.execute("DELETE FROM gestione.twilio_registrazione WHERE user_id = $1", user_id)


# --- Bot in pausa: l'amministratore risponde dal telefono ------------------------------------------

async def pause(conn, user_id: int, numero: str) -> bool:
    """Il bot tace con questo condomino finché l'amministratore non lo riattiva. True se è una pausa nuova."""
    added = await conn.fetchval("INSERT INTO gestione.whatsapp_pausa (user_id, numero) VALUES ($1, $2) "
                                "ON CONFLICT DO NOTHING RETURNING true", user_id, numero)
    if added:
        await notify(conn)
    return bool(added)


async def resume(conn, user_id: int, numero: str) -> bool:
    removed = await conn.fetchval("DELETE FROM gestione.whatsapp_pausa WHERE user_id = $1 AND numero = $2 "
                                  "RETURNING true", user_id, numero)
    if removed:
        await notify(conn)
    return bool(removed)


async def paused(conn, user_id: int) -> list[dict]:
    return [dict(r) for r in await conn.fetch(
        "SELECT numero, dal FROM gestione.whatsapp_pausa WHERE user_id = $1 ORDER BY dal DESC", user_id)]


async def sync_numbers(conn, user_id: int, system: dict[str, str] | None = None) -> None:
    """Ricalcola i numeri dell'amministratore sulle linee comuni (dentro una transazione)."""
    await conn.execute("DELETE FROM gestione.numeri WHERE user_id = $1", user_id)
    if not await conn.fetchval("SELECT attivo FROM interventi.amministratori WHERE id = $1", user_id):
        return
    values = await load_user(conn, user_id)
    system = SISTEMA.load(load_system() if system is None else system)
    wanted: list[tuple[str, str, str]] = []
    reserved = system["WHATSAPP_PROVIDER"] in ("cloud", "twilio") and await conn.fetchval(
        "SELECT 1 FROM gestione.linee WHERE user_id = $1 AND fornitore = $2", user_id, line_kind(system))
    if flag(values.get("WHATSAPP_ENABLED")) and not reserved:
        wanted += [("whatsapp", n, "WHATSAPP_ALLOWED_SENDERS") for n in phones(values.get("WHATSAPP_ALLOWED_SENDERS"))]
    if flag(values.get("TELEGRAM_ENABLED")) and not values.get("BOT_API_KEY"):
        for key in ("ALLOWED_USER_IDS", "ALLOWED_CHAT_IDS"):
            wanted += [("telegram", n, key) for n in items(values.get(key))]
    for canale, numero, key in wanted:
        owner = await conn.fetchval(
            "INSERT INTO gestione.numeri (canale, numero, user_id) VALUES ($1, $2, $3) "
            "ON CONFLICT (canale, numero) DO UPDATE SET user_id = gestione.numeri.user_id RETURNING user_id",
            canale, numero, user_id)
        if owner != user_id:  # non si dice di chi è: chi chiede può essere un altro amministratore
            raise Conflitto(key, f"{numero} è già associato a un altro amministratore")


# --- Lettura -------------------------------------------------------------------------------------

class Registry:
    """Copia in memoria di amministratori e impostazioni, sempre aggiornata.

    `keys`, se indicato, limita le impostazioni degli amministratori e del sistema lette dal servizio:
    ogni bot tiene in memoria solo quelle del proprio canale."""

    def __init__(self, keys: set[str] | None = None):
        self.keys = keys
        self.url = ""
        self.pool: asyncpg.Pool | None = None
        self.system: dict[str, str] = SISTEMA.load({})
        self.legacy_owner: int | None = None
        self.tenants: dict[int, Tenant] = {}
        self.numbers: dict[tuple[str, str], int] = {}
        self.paused: set[tuple[int, str]] = set()   # (user_id, numero): il bot tace
        self.on_change: list[Callable[[], Awaitable[None] | None]] = []
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._listener = None
        self._version = None

    # --- Ciclo di vita ------------------------------------------------------------------

    async def connect(self, url: str) -> None:
        """Si collega ritentando finché il database non risponde, poi resta aggiornato da solo."""
        if not url:
            raise RuntimeError("database non configurato: aprire l'interfaccia dell'admin")
        self.url = url
        while self.pool is None:
            try:
                self.pool = await asyncpg.create_pool(url, min_size=1, max_size=4)
            except (OSError, asyncpg.PostgresError) as e:
                log.warning("Database non raggiungibile (%s): nuovo tentativo tra %ss", e, CONNECT_DELAY)
                await asyncio.sleep(CONNECT_DELAY)
        async with self.pool.acquire() as conn:
            await ensure_schema(conn)
        await self._listen()
        await self.refresh()
        self._task = asyncio.create_task(self._follow())

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._listener is not None and not self._listener.is_closed():
            await self._listener.close()
        if self.pool is not None:
            try:
                await asyncio.wait_for(self.pool.close(), 5)
            except asyncio.TimeoutError:
                self.pool.terminate()

    async def _listen(self) -> None:
        """Connessione dedicata alle notifiche. Se cade resta la rilettura periodica, che la riapre."""
        if self._listener is not None and not self._listener.is_closed():
            return
        self._listener = await asyncpg.connect(self.url)
        await self._listener.add_listener(NOTIFY_CHANNEL, lambda *_: self._wake.set())

    async def _follow(self) -> None:
        loop = asyncio.get_running_loop()
        due = loop.time() + REFRESH
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), CHECK)
            except asyncio.TimeoutError:
                if loop.time() < due and config.system_version() == self._version:
                    continue
            self._wake.clear()
            due = loop.time() + REFRESH
            try:
                await self._listen()
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - si continua con i valori in memoria
                log.warning("Impostazioni non rilette (%s): restano quelle in memoria", e)
                await asyncio.sleep(CONNECT_DELAY)

    async def refresh(self) -> None:
        version, system = config.system_version(), load_system()
        async with self.pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
            state = await load_state(conn)
            people = await conn.fetch("SELECT id, username, nome, attivo FROM interventi.amministratori")
            rows = await conn.fetch(
                "SELECT user_id, chiave, valore FROM gestione.impostazioni WHERE $1::text[] IS NULL OR chiave = ANY($1)",
                None if self.keys is None else list(self.keys))
            lines = {r["user_id"]: r for r in await conn.fetch(
                "SELECT user_id, phone_number_id, access_token, coesistenza FROM gestione.linee WHERE fornitore = $1",
                line_kind(system))}
            numbers = {(r["canale"], r["numero"]): r["user_id"] for r in await conn.fetch("SELECT * FROM gestione.numeri")}
            paused = {(r["user_id"], r["numero"]) for r in await conn.fetch(
                "SELECT user_id, numero FROM gestione.whatsapp_pausa")}
        values: dict[int, dict[str, str]] = {}
        for r in rows:
            values.setdefault(r["user_id"], {})[r["chiave"]] = r["valore"]
        def line(user_id: int) -> dict:
            r = lines.get(user_id)
            return {} if r is None else {"phone_number_id": r["phone_number_id"], "line_token": r["access_token"] or "",
                                         "coexistence": r["coesistenza"]}
        tenants = {p["id"]: Tenant(p["id"], p["username"], p["nome"], p["attivo"],
                                   UTENTE.load(values.get(p["id"], {})), **line(p["id"])) for p in people}
        owner = int(state[LEGACY_OWNER]) if str(state.get(LEGACY_OWNER, "")).isdigit() else None
        loaded = SISTEMA.load({k: v for k, v in system.items() if self.keys is None or k in self.keys
                               or k in ("LOG_LEVEL",)})
        self._version = version
        state = (loaded, tenants, numbers, owner, paused)
        if state == (self.system, self.tenants, self.numbers, self.legacy_owner, self.paused):
            return
        self.system, self.tenants, self.numbers, self.legacy_owner, self.paused = state
        set_log_level(self.system.get("LOG_LEVEL"))
        for callback in self.on_change:
            try:
                result = callback()
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                log.exception("Errore nell'applicare le nuove impostazioni")

    # --- Ricerca -------------------------------------------------------------------------

    def get(self, user_id: int | None) -> Tenant | None:
        """L'amministratore attivo con questo id (0 = mittente non riconosciuto: nessuno). None = messaggi in coda prima del passaggio a più
        amministratori: sono di chi ha ereditato i dati precedenti."""
        tenant = self.tenants.get(self.legacy_owner if user_id is None else user_id)
        return tenant if tenant is not None and tenant.attivo else None

    def active(self) -> list[Tenant]:
        return [t for t in self.tenants.values() if t.attivo]

    def by_username(self, username: str) -> Tenant | None:
        return next((t for t in self.active() if t.username == username), None)

    def owner_of_number(self, canale: str, numero: str) -> Tenant | None:
        user_id = self.numbers.get((canale, numero))
        return None if user_id is None else self.get(user_id)

    def system_flag(self, key: str) -> bool:
        return flag(self.system.get(key))

    @property
    def secrets(self) -> list[str]:
        """Tutti i segreti in memoria (filtro delle risposte, security.OutputFilter)."""
        out = [self.system.get(k) for k in SISTEMA.secret_keys]
        for t in self.tenants.values():
            out += [t.values.get(k) for k in UTENTE.secret_keys] + [t.line_token]
        return [v for v in out if v]

    # --- WhatsApp ------------------------------------------------------------------------

    @property
    def whatsapp_cloud(self) -> bool:
        return self.system.get("WHATSAPP_PROVIDER") == "cloud"

    @property
    def whatsapp_twilio(self) -> bool:
        return self.system.get("WHATSAPP_PROVIDER") == "twilio"

    @property
    def whatsapp_has_lines(self) -> bool:
        """Fornitore con più linee (comune e riservate): Cloud API o Twilio. Con il QR ce n'è una sola."""
        return self.whatsapp_cloud or self.whatsapp_twilio

    def whatsapp_common(self) -> str:
        return common_line(self.system)

    def whatsapp_line(self, tenant: Tenant | None) -> str:
        """Linea da cui scrive l'amministratore: la sua, altrimenti quella comune."""
        reserved = tenant.phone_number_id if tenant is not None else ""
        return reserved or self.whatsapp_common()

    def whatsapp_tokens(self) -> dict[str, str]:
        """Token dei numeri collegati dagli amministratori (gli altri usano quello dell'admin)."""
        return {t.phone_number_id: t.line_token for t in self.active() if t.phone_number_id and t.line_token}

    def whatsapp_tenant(self, phone_number_id: str | None) -> Tenant | None:
        """L'amministratore del numero riservato (None per quello comune o sconosciuto)."""
        if not phone_number_id:
            return None
        return next((t for t in self.active() if t.phone_number_id == phone_number_id), None)

    def is_paused(self, user_id: int | None, numero: str) -> bool:
        return user_id is not None and (user_id, numero) in self.paused

    def whatsapp_lines(self) -> set[str]:
        """Phone Number ID da accettare nel webhook."""
        ids = {t.phone_number_id for t in self.active() if t.phone_number_id}
        return {i for i in ids | {self.whatsapp_common()} if i}

    def whatsapp_route(self, sender: str, phone_number_id: str | None) -> tuple[Tenant | None, bool]:
        """(amministratore, autorizzato) per un messaggio WhatsApp."""
        if phone_number_id and phone_number_id != self.whatsapp_common():
            tenant = next((t for t in self.active() if t.phone_number_id == phone_number_id), None)
            if tenant is None:
                return None, False
            raw = tenant.get("WHATSAPP_ALLOWED_SENDERS").strip()
            return tenant, tenant.flag("WHATSAPP_ENABLED") and (raw == "*" or sender in phones(raw))
        tenant = self.owner_of_number("whatsapp", sender)
        return tenant, tenant is not None and tenant.flag("WHATSAPP_ENABLED")

    # --- Telegram ------------------------------------------------------------------------

    def telegram_route(self, bot_owner: int | None, user_id: int | None, chat_id: int) -> tuple[Tenant | None, bool]:
        """(amministratore, autorizzato): `bot_owner` è il proprietario del bot, None per quello comune."""
        if bot_owner is not None:
            tenant = self.get(bot_owner)
            if tenant is None:
                return None, False
            users, chats = items(tenant.get("ALLOWED_USER_IDS")), items(tenant.get("ALLOWED_CHAT_IDS"))
            ok = (not users and not chats) or str(user_id) in users or str(chat_id) in chats
            return tenant, ok and tenant.flag("TELEGRAM_ENABLED")
        # In un gruppo conta prima il gruppo: chi scrive può abitare anche altrove
        tenant = self.owner_of_number("telegram", str(chat_id)) or self.owner_of_number("telegram", str(user_id))
        return tenant, tenant is not None and tenant.flag("TELEGRAM_ENABLED")
