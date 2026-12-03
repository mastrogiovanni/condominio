"""Gli account degli amministratori di condominio, comuni a tutto il sistema.

Un solo elenco (interventi.amministratori): lo stesso nome utente e la stessa password aprono la
dashboard dell'amministratore (dashboard.py) e la gestione interventi (interventi/ac.py). Li crea
l'admin (admin.py, oppure interventi/admin.py). `id` è lo user_id usato in tutto il sistema.
"""
import re

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,39}$")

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

-- L'id dà il nome a cartelle, chiavi Redis e messaggi in coda, che restano se si cambia database. In un
-- database nuovo si parte quindi dall'ora attuale e non da 1: nessuno eredita i dati di un id precedente.
DO $$
BEGIN
    IF NOT (SELECT is_called FROM interventi.amministratori_id_seq)
       AND NOT EXISTS (SELECT 1 FROM interventi.amministratori) THEN
        PERFORM setval('interventi.amministratori_id_seq', floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint);
    END IF;
END $$;
"""
