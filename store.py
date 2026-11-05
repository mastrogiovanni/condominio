"""Archivio dei messaggi su PostgreSQL.

Un problema del database non deve mai impedire al bot di rispondere: gli errori vengono
registrati nel log e le scritture diventano operazioni nulle. Senza DATABASE_URL (avvio con
run.sh, test) non viene salvato nulla.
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
"""

CONNECT_ATTEMPTS = 30


class Store:
    def __init__(self):
        self.pool = None

    async def connect(self, url: str | None):
        if not url:
            log.warning("DATABASE_URL non impostata: i messaggi non verranno salvati")
            return
        for attempt in range(1, CONNECT_ATTEMPTS + 1):
            try:
                self.pool = await asyncpg.create_pool(url, min_size=1, max_size=5)
                break
            except (OSError, asyncpg.PostgresError) as e:
                log.warning("Database non raggiungibile (%s/%s): %s", attempt, CONNECT_ATTEMPTS, e)
                await asyncio.sleep(2)
        if self.pool is None:
            log.error("Database non raggiungibile: i messaggi non verranno salvati")
            return
        await self.pool.execute(SCHEMA)
        # Risposte interrotte da un riavvio: altrimenti resterebbero "in corso" per sempre
        await self.pool.execute(
            "UPDATE messages SET status = 'error', error = 'bot riavviato durante la risposta' "
            "WHERE status = 'processing'"
        )
        log.info("Database collegato")

    async def add(self, *, channel: str, chat_id, sender, sender_name, text, status: str,
                  reply: str | None = None, error: str | None = None) -> int | None:
        if self.pool is None:
            return None
        try:
            return await self.pool.fetchval(
                "INSERT INTO messages (channel, chat_id, sender, sender_name, text, status, reply, error, "
                "replied_at) VALUES ($1, $2, $3, $4, $5, $6, $7::text, $8, "
                "CASE WHEN $7::text IS NULL THEN NULL ELSE now() END) RETURNING id",
                channel, str(chat_id), None if sender is None else str(sender), sender_name,
                text, status, reply, error,
            )
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
            log.exception("Salvataggio del messaggio non riuscito")
            return None

    async def finish(self, message_id: int | None, *, status: str, reply: str | None, error: str | None,
                     model: str | None, tools: list[str], tokens_in: int | None, tokens_out: int | None,
                     cost: float | None):
        if self.pool is None or message_id is None:
            return
        try:
            await self.pool.execute(
                "UPDATE messages SET status = $2, reply = $3, error = $4, model = $5, tools = $6, "
                "tokens_in = $7, tokens_out = $8, cost = $9, replied_at = now() WHERE id = $1",
                message_id, status, reply, error, model, tools, tokens_in, tokens_out, cost,
            )
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
            log.exception("Aggiornamento del messaggio non riuscito")

    async def latest(self, limit: int) -> list[dict]:
        if self.pool is None:
            return []
        rows = await self.pool.fetch("SELECT * FROM messages ORDER BY id DESC LIMIT $1", limit)
        return [dict(r) for r in rows]

    async def close(self):
        if self.pool is not None:
            await self.pool.close()
