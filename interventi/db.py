"""Schema "interventi" nello stesso PostgreSQL del sistema, e le operazioni con più passi.

Ogni tabella dei dati ha ac_id: ogni query dell'interfaccia AC filtra per l'AC della sessione, e i
riferimenti tra tabelle (condominio, operaio, segnalazione) vengono controllati con `owned`.
"""
import asyncio
import logging
from datetime import date, datetime, timedelta

import asyncpg

from . import ricorrenze, workflow

log = logging.getLogger("interventi.db")

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS interventi;

CREATE TABLE IF NOT EXISTS interventi.amministratori (
    id              BIGSERIAL PRIMARY KEY,
    nome            TEXT NOT NULL,
    studio          TEXT NOT NULL DEFAULT '',
    email           TEXT NOT NULL DEFAULT '',
    telefono        TEXT NOT NULL DEFAULT '',
    username        TEXT NOT NULL UNIQUE,
    password_hash   TEXT NOT NULL,
    cambia_password BOOLEAN NOT NULL DEFAULT true,
    attivo          BOOLEAN NOT NULL DEFAULT true,
    creato          TIMESTAMPTZ NOT NULL DEFAULT now(),
    ultimo_accesso  TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS interventi.sessioni (
    token_hash TEXT PRIMARY KEY,
    ruolo      TEXT NOT NULL CHECK (ruolo IN ('ac', 'admin')),
    ac_id      BIGINT REFERENCES interventi.amministratori(id) ON DELETE CASCADE,
    scade      TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS interventi.condomini (
    id          BIGSERIAL PRIMARY KEY,
    ac_id       BIGINT NOT NULL REFERENCES interventi.amministratori(id) ON DELETE CASCADE,
    nome        TEXT NOT NULL,
    indirizzo   TEXT NOT NULL DEFAULT '',
    comune      TEXT NOT NULL DEFAULT '',
    codice_fiscale TEXT NOT NULL DEFAULT '',
    referente   TEXT NOT NULL DEFAULT '',
    telefono_referente TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',
    archiviato  BOOLEAN NOT NULL DEFAULT false,
    creato      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS condomini_ac ON interventi.condomini (ac_id);

CREATE TABLE IF NOT EXISTS interventi.operai (
    id          BIGSERIAL PRIMARY KEY,
    ac_id       BIGINT NOT NULL REFERENCES interventi.amministratori(id) ON DELETE CASCADE,
    nome        TEXT NOT NULL,
    mestiere    TEXT NOT NULL DEFAULT '',
    ditta       TEXT NOT NULL DEFAULT '',
    telefono    TEXT NOT NULL DEFAULT '',
    telefono2   TEXT NOT NULL DEFAULT '',
    email       TEXT NOT NULL DEFAULT '',
    partita_iva TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',
    archiviato  BOOLEAN NOT NULL DEFAULT false,
    creato      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS operai_ac ON interventi.operai (ac_id);

CREATE TABLE IF NOT EXISTS interventi.routine (
    id            BIGSERIAL PRIMARY KEY,
    ac_id         BIGINT NOT NULL REFERENCES interventi.amministratori(id) ON DELETE CASCADE,
    condominio_id BIGINT NOT NULL REFERENCES interventi.condomini(id) ON DELETE CASCADE,
    titolo        TEXT NOT NULL,
    descrizione   TEXT NOT NULL DEFAULT '',
    categoria     TEXT NOT NULL DEFAULT '',
    operaio_id    BIGINT REFERENCES interventi.operai(id) ON DELETE SET NULL,
    ogni          INTEGER NOT NULL CHECK (ogni >= 1),
    unita         TEXT NOT NULL CHECK (unita IN ('giorni', 'settimane', 'mesi', 'anni')),
    inizio        DATE NOT NULL,
    prossima      DATE NOT NULL,
    attiva        BOOLEAN NOT NULL DEFAULT true,
    ultima        DATE,
    creato        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS routine_ac ON interventi.routine (ac_id);

CREATE TABLE IF NOT EXISTS interventi.segnalazioni (
    id            BIGSERIAL PRIMARY KEY,
    ac_id         BIGINT NOT NULL REFERENCES interventi.amministratori(id) ON DELETE CASCADE,
    anno          INTEGER NOT NULL,
    numero        INTEGER NOT NULL,
    condominio_id BIGINT NOT NULL REFERENCES interventi.condomini(id) ON DELETE RESTRICT,
    titolo        TEXT NOT NULL,
    descrizione   TEXT NOT NULL DEFAULT '',
    luogo         TEXT NOT NULL DEFAULT '',
    categoria     TEXT NOT NULL DEFAULT '',
    priorita      TEXT NOT NULL DEFAULT 'normale',
    stato         TEXT NOT NULL DEFAULT 'aperta',
    segnalato_da  TEXT NOT NULL DEFAULT '',
    operaio_id    BIGINT REFERENCES interventi.operai(id) ON DELETE SET NULL,
    appuntamento  TIMESTAMP,
    esito         TEXT NOT NULL DEFAULT '',
    preventivo    NUMERIC(12, 2),
    routine_id    BIGINT REFERENCES interventi.routine(id) ON DELETE SET NULL,
    creato        TIMESTAMPTZ NOT NULL DEFAULT now(),
    aggiornato    TIMESTAMPTZ NOT NULL DEFAULT now(),
    chiuso        TIMESTAMPTZ,
    UNIQUE (ac_id, anno, numero)
);
CREATE INDEX IF NOT EXISTS segnalazioni_ac_stato ON interventi.segnalazioni (ac_id, stato);

CREATE TABLE IF NOT EXISTS interventi.eventi (
    id              BIGSERIAL PRIMARY KEY,
    segnalazione_id BIGINT NOT NULL REFERENCES interventi.segnalazioni(id) ON DELETE CASCADE,
    stato_da        TEXT,
    stato_a         TEXT,
    nota            TEXT NOT NULL DEFAULT '',
    operaio         TEXT NOT NULL DEFAULT '',
    appuntamento    TIMESTAMP,
    creato          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS eventi_segnalazione ON interventi.eventi (segnalazione_id, creato);

CREATE TABLE IF NOT EXISTS interventi.fatture (
    id              BIGSERIAL PRIMARY KEY,
    ac_id           BIGINT NOT NULL REFERENCES interventi.amministratori(id) ON DELETE CASCADE,
    segnalazione_id BIGINT REFERENCES interventi.segnalazioni(id) ON DELETE SET NULL,
    condominio_id   BIGINT REFERENCES interventi.condomini(id) ON DELETE SET NULL,
    operaio_id      BIGINT REFERENCES interventi.operai(id) ON DELETE SET NULL,
    fornitore       TEXT NOT NULL DEFAULT '',
    numero          TEXT NOT NULL DEFAULT '',
    data            DATE,
    importo         NUMERIC(12, 2),
    stato           TEXT NOT NULL DEFAULT 'da_pagare' CHECK (stato IN ('da_pagare', 'pagata')),
    pagata_il       DATE,
    note            TEXT NOT NULL DEFAULT '',
    file_nome       TEXT,
    file_tipo       TEXT,
    file_dim        INTEGER,
    file            BYTEA,
    creato          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS fatture_ac ON interventi.fatture (ac_id, creato DESC);
"""

CONNECT_DELAY = 2


async def connect(url: str) -> asyncpg.Pool:
    if not url:
        raise RuntimeError("DATABASE_URL non impostata")
    attempt = 0
    while True:
        attempt += 1
        try:
            pool = await asyncpg.create_pool(url, min_size=1, max_size=8)
            break
        except (OSError, asyncpg.PostgresError) as e:
            log.warning("Database non raggiungibile (tentativo %s): %s", attempt, e)
            await asyncio.sleep(CONNECT_DELAY)
    async with pool.acquire() as conn:
        # Più repliche che partono insieme non creano lo schema due volte
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('interventi.schema'))")
            await conn.execute(SCHEMA)
    log.info("Database collegato")
    return pool


TABELLE_AC = frozenset({"condomini", "operai", "routine", "segnalazioni", "fatture"})


async def owned(conn, tabella: str, id_, ac_id: int) -> bool:
    """La riga `id_` di `tabella` appartiene all'AC? (None = nessun riferimento, va bene)."""
    if id_ is None:
        return True
    assert tabella in TABELLE_AC
    return bool(await conn.fetchval(f"SELECT 1 FROM interventi.{tabella} WHERE id = $1 AND ac_id = $2",
                                    id_, ac_id))


async def nome_operaio(conn, operaio_id) -> str:
    if operaio_id is None:
        return ""
    r = await conn.fetchrow("SELECT nome, mestiere FROM interventi.operai WHERE id = $1", operaio_id)
    if not r:
        return ""
    return f"{r['nome']} ({r['mestiere']})" if r["mestiere"] else r["nome"]


async def crea_segnalazione(conn, ac_id: int, dati: dict, *, nota: str = "Segnalazione registrata",
                            oggi: date | None = None) -> int:
    """Nuova segnalazione con il numero progressivo dell'anno (12/2026) e il primo evento.

    Con un operaio indicato parte già "assegnata", con anche un appuntamento "programmata"."""
    anno = (oggi or date.today()).year
    stato = workflow.INIZIALE
    if dati.get("operaio_id"):
        stato = "programmata" if dati.get("appuntamento") else "assegnata"
    async with conn.transaction():
        # Numerazione per AC e anno senza buchi né doppioni anche con richieste contemporanee
        await conn.execute("SELECT pg_advisory_xact_lock($1)", ac_id)
        numero = await conn.fetchval(
            "SELECT COALESCE(MAX(numero), 0) + 1 FROM interventi.segnalazioni WHERE ac_id = $1 AND anno = $2",
            ac_id, anno)
        sid = await conn.fetchval(
            """INSERT INTO interventi.segnalazioni
               (ac_id, anno, numero, condominio_id, titolo, descrizione, luogo, categoria, priorita, stato,
                segnalato_da, operaio_id, appuntamento, preventivo, routine_id)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15) RETURNING id""",
            ac_id, anno, numero, dati["condominio_id"], dati["titolo"], dati.get("descrizione", ""),
            dati.get("luogo", ""), dati.get("categoria", ""), dati.get("priorita", "normale"), stato,
            dati.get("segnalato_da", ""), dati.get("operaio_id"), dati.get("appuntamento"),
            dati.get("preventivo"), dati.get("routine_id"))
        await conn.execute(
            "INSERT INTO interventi.eventi (segnalazione_id, stato_da, stato_a, nota, operaio, appuntamento) "
            "VALUES ($1, NULL, $2, $3, $4, $5)",
            sid, stato, nota, await nome_operaio(conn, dati.get("operaio_id")), dati.get("appuntamento"))
    return sid


async def cambia_stato(conn, ac_id: int, sid: int, nuovo: str, *, nota: str = "", operaio_id=...,
                       appuntamento=..., esito: str | None = None, preventivo=...) -> dict:
    """Passaggio di stato con i dati che lo accompagnano (operaio, appuntamento, esito...).

    `...` = campo non indicato: resta quello della segnalazione. Solleva workflow.PassaggioNonValido."""
    async with conn.transaction():
        s = await conn.fetchrow("SELECT * FROM interventi.segnalazioni WHERE id = $1 AND ac_id = $2 FOR UPDATE",
                                sid, ac_id)
        if not s:
            raise LookupError("segnalazione inesistente")
        op = s["operaio_id"] if operaio_id is ... else operaio_id
        app = s["appuntamento"] if appuntamento is ... else appuntamento
        es = s["esito"] if esito is None else esito
        prev = s["preventivo"] if preventivo is ... else preventivo
        # Un nuovo appuntamento va indicato a ogni sopralluogo/programmazione/ritorno: quello vecchio
        # è già passato. Se non è cambiato, vale solo se è nel futuro.
        app_valido = app is not None and (appuntamento is not ... or app >= datetime.now())
        workflow.controlla_passaggio(s["stato"], nuovo, operaio=op is not None, data=app_valido,
                                     esito=bool(es.strip()))
        chiuso = "now()" if workflow.STATI[nuovo].chiuso else "NULL"
        await conn.execute(
            f"""UPDATE interventi.segnalazioni SET stato = $3, operaio_id = $4, appuntamento = $5, esito = $6,
                preventivo = $7, aggiornato = now(), chiuso = {chiuso} WHERE id = $1 AND ac_id = $2""",
            sid, ac_id, nuovo, op, app, es, prev)
        await conn.execute(
            "INSERT INTO interventi.eventi (segnalazione_id, stato_da, stato_a, nota, operaio, appuntamento) "
            "VALUES ($1, $2, $3, $4, $5, $6)",
            sid, s["stato"], nuovo, nota, await nome_operaio(conn, op),
            app if nuovo in workflow.RICHIEDE_DATA else None)
    return {"da": s["stato"], "a": nuovo}


async def aggiungi_nota(conn, sid: int, nota: str):
    await conn.execute("INSERT INTO interventi.eventi (segnalazione_id, nota) VALUES ($1, $2)", sid, nota)
    await conn.execute("UPDATE interventi.segnalazioni SET aggiornato = now() WHERE id = $1", sid)


async def dopo_fattura(conn, ac_id: int, sid: int | None):
    """Una fattura collegata porta l'intervento avanti: "chiusa da fatturare" → "fatturata",
    e quando tutte le sue fatture sono pagate "fatturata" → "pagata"."""
    if sid is None:
        return
    s = await conn.fetchrow("SELECT stato FROM interventi.segnalazioni WHERE id = $1 AND ac_id = $2", sid, ac_id)
    if not s:
        return
    tot = await conn.fetchrow(
        "SELECT count(*) AS n, count(*) FILTER (WHERE stato = 'pagata') AS pagate "
        "FROM interventi.fatture WHERE segnalazione_id = $1", sid)
    if s["stato"] == "completata" and tot["n"]:
        await cambia_stato(conn, ac_id, sid, "fatturata", nota="Fattura ricevuta")
        s = {"stato": "fatturata"}
    if s["stato"] == "fatturata" and tot["n"] and tot["n"] == tot["pagate"]:
        await cambia_stato(conn, ac_id, sid, "pagata", nota="Fattura pagata")


async def genera_da_routine(conn, routine: dict, oggi: date) -> int:
    """Crea la segnalazione della scadenza e sposta la routine alla prossima data."""
    dati = {"condominio_id": routine["condominio_id"], "titolo": routine["titolo"],
            "descrizione": routine["descrizione"], "categoria": routine["categoria"],
            "operaio_id": routine["operaio_id"], "routine_id": routine["id"], "priorita": "normale",
            "segnalato_da": "Manutenzione periodica"}
    sid = await crea_segnalazione(
        conn, routine["ac_id"], dati, oggi=oggi,
        nota=f"Creata dalla manutenzione periodica ({ricorrenze.descrivi(routine['ogni'], routine['unita'])}, "
             f"scadenza {routine['prossima']:%d/%m/%Y})")
    prossima = ricorrenze.prossima_dopo(routine["prossima"], oggi, routine["ogni"], routine["unita"],
                                        routine["inizio"])
    await conn.execute("UPDATE interventi.routine SET prossima = $2, ultima = $3 WHERE id = $1",
                       routine["id"], prossima, oggi)
    return sid


# Una manutenzione compare tra le segnalazioni qualche giorno prima della scadenza
ANTICIPO_GIORNI = 3


async def genera_scadute(pool, oggi: date | None = None) -> int:
    """Segnalazioni per tutte le routine attive in scadenza: chiamata all'avvio e ogni ora."""
    oggi = oggi or date.today()
    n = 0
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT r.* FROM interventi.routine r JOIN interventi.amministratori a ON a.id = r.ac_id "
            "WHERE r.attiva AND a.attivo AND r.prossima - $2::int <= $1 ORDER BY r.id",
            oggi, ANTICIPO_GIORNI)
        for r in rows:
            async with conn.transaction():
                # Rilegge la routine bloccandola: due repliche non generano la stessa scadenza
                cur = await conn.fetchrow("SELECT * FROM interventi.routine WHERE id = $1 FOR UPDATE SKIP LOCKED",
                                          r["id"])
                if not cur or not cur["attiva"] or cur["prossima"] - timedelta(days=ANTICIPO_GIORNI) > oggi:
                    continue
                await genera_da_routine(conn, dict(cur), oggi)
                n += 1
    if n:
        log.info("Manutenzioni periodiche: %s segnalazioni create", n)
    return n
