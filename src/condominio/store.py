"""Archivio dei messaggi su PostgreSQL, usato solo dal core.

Oltre a mostrare le conversazioni nella dashboard, è il registro che impedisce di elaborare due
volte lo stesso messaggio: ogni riga ha l'id stabile del messaggio in coda (msg_id, univoco).
Per questo, a differenza della versione monolitica, gli errori del database NON vengono ignorati:
il core rimette il messaggio in coda e riprova più tardi.
"""
import asyncio
import logging

import asyncpg

log = logging.getLogger("condominio.store")

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id          BIGSERIAL PRIMARY KEY,
    channel     TEXT NOT NULL,
    chat_id     TEXT NOT NULL,
    sender      TEXT,
    sender_name TEXT,
    text        TEXT,
    status      TEXT NOT NULL,
    reply       TEXT,
    error       TEXT,
    model       TEXT,
    tools       TEXT[] NOT NULL DEFAULT '{}',
    tokens_in   INTEGER,
    tokens_out  INTEGER,
    cost        DOUBLE PRECISION,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    replied_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS messages_received_at ON messages (received_at DESC);
-- Coda di messaggi (bus.py): id stabile del messaggio, indirizzo di risposta, esito della consegna
ALTER TABLE messages ADD COLUMN IF NOT EXISTS msg_id TEXT;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS reply_to TEXT;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 1;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMPTZ;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS delivery_error TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS messages_msg_id ON messages (msg_id);
-- Amministratore a cui è diretto il messaggio (NULL: mittente non riconosciuto su una linea comune)
ALTER TABLE messages ADD COLUMN IF NOT EXISTS user_id BIGINT;
CREATE INDEX IF NOT EXISTS messages_user ON messages (user_id, received_at DESC);
"""

# Stati in cui la risposta è già decisa: un messaggio riconsegnato non va più elaborato
# ("paused": scritto mentre il bot è in pausa, "manual": scritto dall'amministratore dal telefono; senza risposta)
FINAL = frozenset({"answered", "error", "blocked", "rate_limited", "rejected", "paused", "manual"})

CONNECT_DELAY = 2


class Store:
    def __init__(self):
        self.pool = None

    async def connect(self, url: str):
        """Si collega ritentando finché il database non risponde: senza, il core non può lavorare."""
        if not url:
            raise RuntimeError("DATABASE_URL non impostata: il core ne ha bisogno per non elaborare due volte "
                               "lo stesso messaggio")
        attempt = 0
        while self.pool is None:
            attempt += 1
            try:
                self.pool = await asyncpg.create_pool(url, min_size=1, max_size=5)
            except (OSError, asyncpg.PostgresError) as e:
                log.warning("Database non raggiungibile (tentativo %s): %s", attempt, e)
                await asyncio.sleep(CONNECT_DELAY)
        await self.pool.execute(SCHEMA)
        # Righe della versione monolitica rimaste "in corso": nessuna coda le riporterà indietro
        await self.pool.execute(
            "UPDATE messages SET status = 'error', error = 'bot riavviato durante la risposta' "
            "WHERE status = 'processing' AND msg_id IS NULL"
        )
        log.info("Database collegato")

    async def get(self, msg_id: str) -> dict | None:
        row = await self.pool.fetchrow("SELECT * FROM messages WHERE msg_id = $1", msg_id)
        return dict(row) if row else None

    async def record(self, *, msg_id: str, reply_to: str, channel: str, chat_id: str, sender, sender_name,
                     text, status: str, reply: str | None = None, error: str | None = None,
                     user_id: int | None = None) -> dict:
        """Registra un messaggio (status "processing" o già finale). Se l'id esiste già non cambia
        nulla e restituisce la riga esistente: due copie dello stesso messaggio non creano due righe."""
        row = await self.pool.fetchrow(
            "INSERT INTO messages (msg_id, reply_to, channel, chat_id, sender, sender_name, text, status, "
            "reply, error, user_id, replied_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::text, $10, $11, "
            "CASE WHEN $8 = 'processing' THEN NULL ELSE now() END) "
            "ON CONFLICT (msg_id) DO NOTHING RETURNING *",
            msg_id, reply_to, channel, str(chat_id), None if sender is None else str(sender), sender_name,
            text, status, reply, error, user_id,
        )
        return dict(row) if row else await self.get(msg_id)

    async def retry(self, msg_id: str, attempt: int):
        """Il messaggio era "in corso" quando il core si è fermato: si ricomincia."""
        await self.pool.execute("UPDATE messages SET attempts = $2 WHERE msg_id = $1", msg_id, attempt)

    async def finish(self, msg_id: str, *, status: str, reply: str | None, error: str | None,
                     model: str | None = None, tools: list[str] | None = None, tokens_in: int | None = None,
                     tokens_out: int | None = None, cost: float | None = None):
        """Salva la risposta calcolata: da qui in poi il messaggio è considerato elaborato."""
        await self.pool.execute(
            "UPDATE messages SET status = $2, reply = $3, error = $4, model = $5, tools = $6, "
            "tokens_in = $7, tokens_out = $8, cost = $9, replied_at = now() WHERE msg_id = $1",
            msg_id, status, reply, error, model, tools or [], tokens_in, tokens_out, cost,
        )

    async def delivery(self, msg_id: str, error: str | None):
        """Esito della consegna comunicato dal bot (solo informativo, per la dashboard)."""
        await self.pool.execute(
            "UPDATE messages SET delivered_at = CASE WHEN $2::text IS NULL THEN now() END, "
            "delivery_error = $2 WHERE msg_id = $1", msg_id, error)

    async def adopt(self, user_id: int) -> int:
        """Assegna all'amministratore i messaggi precedenti al passaggio a più amministratori."""
        result = await self.pool.execute(
            "UPDATE messages SET user_id = $1 WHERE user_id IS NULL AND received_at < "
            "(SELECT valore::timestamptz FROM gestione.sistema WHERE chiave = 'LEGACY_BEFORE')", user_id)
        return int(result.split()[-1])

    async def close(self):
        if self.pool is not None:
            await self.pool.close()
