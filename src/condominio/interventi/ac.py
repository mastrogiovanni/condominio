"""Dashboard dell'amministratore di condominio (AC): condomini, segnalazioni con il workflow,
rubrica degli operai, manutenzioni periodiche e fatture. Porta a sé (INTERVENTI_AC_PORT).

Ogni AC vede solo i propri dati: tutte le query filtrano per request[AC]["id"]."""
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

import asyncpg
from aiohttp import web

from . import auth, db, ricorrenze, workflow
from .web_common import (Invalido, body, booleano, data, data_ora, errore, importo, intero, invalid_middleware,
                         ok, page, rows, scelta, static, testo)

log = logging.getLogger("interventi.ac")

POOL = web.AppKey("pool", asyncpg.Pool)
CONFIG = web.AppKey("config", dict)
THROTTLE = web.AppKey("throttle", auth.Throttle)  # tentativi falliti per nome utente
# ...e per IP, con una soglia più alta: dietro Docker o un proxy molti utenti possono avere lo stesso IP
THROTTLE_IP = web.AppKey("throttle_ip", auth.Throttle)
AC = web.RequestKey("ac", asyncpg.Record)  # AC della sessione, messo da require_ac

MAX_FILE = 15 * 1024 * 1024
# Tipi ammessi per le fatture: PDF, foto, fattura elettronica (XML, anche firmata .p7m)
FILE_TYPES = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
              ".webp": "image/webp", ".heic": "image/heic", ".xml": "application/xml",
              ".p7m": "application/pkcs7-mime"}
_FILENAME_BAD = re.compile(r"[^\w .,()-]+")

PUBLIC_API = frozenset({"/api/sessione", "/api/login", "/api/logout"})
# Con la password provvisoria assegnata dall'admin si può solo cambiarla
FIRST_LOGIN_API = PUBLIC_API | {"/api/password"}


def _ac_id(request) -> int:
    return request[AC]["id"]


async def _current_ac(request):
    token = request.cookies.get(auth.SESSION_COOKIE)
    if not token:
        return None
    return await request.app[POOL].fetchrow(
        "SELECT a.id, a.nome, a.studio, a.username, a.email, a.cambia_password FROM interventi.sessioni s "
        "JOIN interventi.amministratori a ON a.id = s.ac_id "
        "WHERE s.token_hash = $1 AND s.ruolo = 'ac' AND s.scade > now() AND a.attivo",
        auth.token_hash(token))


@web.middleware
async def require_ac(request, handler):
    if request.path.startswith("/api/") and request.path not in PUBLIC_API:
        ac = await _current_ac(request)
        if not ac:
            return errore("accesso richiesto", 401)
        if ac["cambia_password"] and request.path not in FIRST_LOGIN_API:
            return errore("cambia la password provvisoria per continuare", 403)
        request[AC] = ac
    return await handler(request)


# --- Sessione ------------------------------------------------------------------

async def sessione(request):
    ac = await _current_ac(request)
    return ok({"autenticato": bool(ac), "ac": dict(ac) if ac else None})


async def login(request):
    d = await body(request)
    username = testo(d.get("username"), "nome utente", max_len=40).lower()
    password = testo(d.get("password"), "password", max_len=200)
    th, th_ip, ip = request.app[THROTTLE], request.app[THROTTLE_IP], auth.client_ip(request)
    if th.blocked("u:" + username) or th_ip.blocked(ip):
        return errore("troppi tentativi: riprova tra qualche minuto", 429)
    pool = request.app[POOL]
    row = await pool.fetchrow("SELECT id, password_hash, attivo FROM interventi.amministratori WHERE username = $1",
                              username)
    good = auth.verify_password(password, row["password_hash"] if row else auth.DUMMY_HASH)
    if not row or not good or not row["attivo"]:
        th.fail("u:" + username)
        th_ip.fail(ip)
        log.warning("Login AC fallito per %r da %s", username, ip)
        return errore("nome utente o password errati", 401)
    th.reset("u:" + username)
    token = auth.new_token()
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("DELETE FROM interventi.sessioni WHERE scade < now()")
        await conn.execute(
            "INSERT INTO interventi.sessioni (token_hash, ruolo, ac_id, scade) VALUES ($1, 'ac', $2, $3)",
            auth.token_hash(token), row["id"], datetime.now(timezone.utc) + timedelta(hours=auth.SESSION_HOURS))
        await conn.execute("UPDATE interventi.amministratori SET ultimo_accesso = now() WHERE id = $1", row["id"])
    resp = ok()
    auth.set_session_cookie(resp, request, auth.SESSION_COOKIE, token, request.app[CONFIG]["secure_cookie"])
    return resp


async def logout(request):
    token = request.cookies.get(auth.SESSION_COOKIE)
    if token:
        await request.app[POOL].execute("DELETE FROM interventi.sessioni WHERE token_hash = $1",
                                        auth.token_hash(token))
    resp = ok()
    auth.clear_session_cookie(resp, request, auth.SESSION_COOKIE)
    return resp


async def cambia_password(request):
    d = await body(request)
    attuale = testo(d.get("attuale"), "password attuale", max_len=200)
    nuova = d.get("nuova") if isinstance(d.get("nuova"), str) else ""
    if msg := auth.controlla_password(nuova):
        raise Invalido(msg)
    if nuova == attuale:
        raise Invalido("la nuova password deve essere diversa da quella attuale")
    pool, aid = request.app[POOL], _ac_id(request)
    stored = await pool.fetchval("SELECT password_hash FROM interventi.amministratori WHERE id = $1", aid)
    if not auth.verify_password(attuale, stored):
        return errore("password attuale errata", 400)
    token = request.cookies.get(auth.SESSION_COOKIE)
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("UPDATE interventi.amministratori SET password_hash = $2, cambia_password = false "
                           "WHERE id = $1", aid, auth.hash_password(nuova))
        # Le altre sessioni (altri dispositivi) escono: resta solo questa
        await conn.execute("DELETE FROM interventi.sessioni WHERE ac_id = $1 AND token_hash <> $2",
                           aid, auth.token_hash(token or ""))
    return ok()


async def meta(request):
    m = workflow.descrivi()
    m["unita"] = list(ricorrenze.UNITA)
    return ok(m)


# --- Panoramica ----------------------------------------------------------------

async def panoramica(request):
    aid, pool = _ac_id(request), request.app[POOL]
    oggi = date.today()
    conteggi = {r["stato"]: r["n"] for r in await pool.fetch(
        "SELECT stato, count(*) AS n FROM interventi.segnalazioni WHERE ac_id = $1 GROUP BY stato", aid)}
    appuntamenti = rows(await pool.fetch(
        f"""{SEGNALAZIONI_SQL} WHERE s.ac_id = $1 AND s.appuntamento >= $2 AND s.appuntamento < $3
            AND s.stato IN ('sopralluogo', 'programmata', 'da_ritornare', 'in_lavorazione')
            ORDER BY s.appuntamento LIMIT 20""",
        aid, datetime.combine(oggi, datetime.min.time()), datetime.combine(oggi + timedelta(days=15),
                                                                           datetime.min.time())))
    urgenti = rows(await pool.fetch(
        f"""{SEGNALAZIONI_SQL} WHERE s.ac_id = $1 AND s.priorita IN ('urgente', 'alta')
            AND s.stato NOT IN ('completata', 'fatturata', 'pagata', 'annullata')
            ORDER BY (s.priorita = 'urgente') DESC, s.creato LIMIT 10""", aid))
    scadenze = rows(await pool.fetch(
        """SELECT r.id, r.titolo, r.prossima, r.ogni, r.unita, c.nome AS condominio
           FROM interventi.routine r JOIN interventi.condomini c ON c.id = r.condominio_id
           WHERE r.ac_id = $1 AND r.attiva AND r.prossima <= $2 ORDER BY r.prossima LIMIT 10""",
        aid, oggi + timedelta(days=30)))
    fatture = await pool.fetchrow(
        "SELECT count(*) AS n, COALESCE(sum(importo), 0) AS totale FROM interventi.fatture "
        "WHERE ac_id = $1 AND stato = 'da_pagare'", aid)
    recenti = rows(await pool.fetch(f"{SEGNALAZIONI_SQL} WHERE s.ac_id = $1 ORDER BY s.aggiornato DESC LIMIT 8",
                                    aid))
    totali = await pool.fetchrow(
        "SELECT (SELECT count(*) FROM interventi.condomini WHERE ac_id = $1 AND NOT archiviato) AS condomini, "
        "(SELECT count(*) FROM interventi.operai WHERE ac_id = $1 AND NOT archiviato) AS operai", aid)
    return ok({"conteggi": conteggi, "appuntamenti": appuntamenti, "urgenti": urgenti, "scadenze": scadenze,
               "fatture_da_pagare": dict(fatture), "recenti": recenti, "totali": dict(totali)})


# --- Condomini -----------------------------------------------------------------

def _condominio(d: dict) -> dict:
    return {"nome": testo(d.get("nome"), "nome", obbligatorio=True, max_len=160),
            "indirizzo": testo(d.get("indirizzo"), "indirizzo", max_len=200),
            "comune": testo(d.get("comune"), "comune", max_len=100),
            "codice_fiscale": testo(d.get("codice_fiscale"), "codice fiscale", max_len=20),
            "referente": testo(d.get("referente"), "referente", max_len=120),
            "telefono_referente": testo(d.get("telefono_referente"), "telefono del referente", max_len=40),
            "note": testo(d.get("note"), "note", max_len=4000),
            "archiviato": booleano(d.get("archiviato"))}


async def condomini(request):
    return ok(rows(await request.app[POOL].fetch(
        """SELECT c.*, (SELECT count(*) FROM interventi.segnalazioni s WHERE s.condominio_id = c.id
                   AND s.stato NOT IN ('completata', 'fatturata', 'pagata', 'annullata')) AS aperte,
                  (SELECT count(*) FROM interventi.segnalazioni s WHERE s.condominio_id = c.id) AS totale
           FROM interventi.condomini c WHERE c.ac_id = $1 ORDER BY c.archiviato, c.nome""", _ac_id(request))))


async def crea_condominio(request):
    c = _condominio(await body(request))
    cid = await request.app[POOL].fetchval(
        "INSERT INTO interventi.condomini (ac_id, nome, indirizzo, comune, codice_fiscale, referente, "
        "telefono_referente, note, archiviato) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) RETURNING id",
        _ac_id(request), *c.values())
    return ok({"id": cid}, status=201)


async def modifica_condominio(request):
    c = _condominio(await body(request))
    r = await request.app[POOL].execute(
        "UPDATE interventi.condomini SET nome = $3, indirizzo = $4, comune = $5, codice_fiscale = $6, "
        "referente = $7, telefono_referente = $8, note = $9, archiviato = $10 WHERE id = $1 AND ac_id = $2",
        intero(request.match_info["id"], "id"), _ac_id(request), *c.values())
    return ok() if not r.endswith(" 0") else errore("condominio inesistente", 404)


async def elimina_condominio(request):
    try:
        r = await request.app[POOL].execute("DELETE FROM interventi.condomini WHERE id = $1 AND ac_id = $2",
                                            intero(request.match_info["id"], "id"), _ac_id(request))
    except asyncpg.ForeignKeyViolationError:
        return errore("il condominio ha delle segnalazioni: archivialo invece di eliminarlo", 409)
    return ok() if not r.endswith(" 0") else errore("condominio inesistente", 404)


# --- Operai (rubrica) ------------------------------------------------------------

def _operaio(d: dict) -> dict:
    return {"nome": testo(d.get("nome"), "nome", obbligatorio=True, max_len=120),
            "mestiere": testo(d.get("mestiere"), "mestiere", max_len=60),
            "ditta": testo(d.get("ditta"), "ditta", max_len=160),
            "telefono": testo(d.get("telefono"), "telefono", max_len=40),
            "telefono2": testo(d.get("telefono2"), "secondo telefono", max_len=40),
            "email": testo(d.get("email"), "email", max_len=160),
            "partita_iva": testo(d.get("partita_iva"), "partita IVA", max_len=20),
            "note": testo(d.get("note"), "note", max_len=4000),
            "archiviato": booleano(d.get("archiviato"))}


async def operai(request):
    return ok(rows(await request.app[POOL].fetch(
        """SELECT o.*, (SELECT count(*) FROM interventi.segnalazioni s WHERE s.operaio_id = o.id
                   AND s.stato NOT IN ('completata', 'fatturata', 'pagata', 'annullata')) AS in_corso
           FROM interventi.operai o WHERE o.ac_id = $1 ORDER BY o.archiviato, o.mestiere, o.nome""",
        _ac_id(request))))


async def crea_operaio(request):
    o = _operaio(await body(request))
    oid = await request.app[POOL].fetchval(
        "INSERT INTO interventi.operai (ac_id, nome, mestiere, ditta, telefono, telefono2, email, partita_iva, "
        "note, archiviato) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) RETURNING id",
        _ac_id(request), *o.values())
    return ok({"id": oid}, status=201)


async def modifica_operaio(request):
    o = _operaio(await body(request))
    r = await request.app[POOL].execute(
        "UPDATE interventi.operai SET nome = $3, mestiere = $4, ditta = $5, telefono = $6, telefono2 = $7, "
        "email = $8, partita_iva = $9, note = $10, archiviato = $11 WHERE id = $1 AND ac_id = $2",
        intero(request.match_info["id"], "id"), _ac_id(request), *o.values())
    return ok() if not r.endswith(" 0") else errore("operaio inesistente", 404)


async def elimina_operaio(request):
    r = await request.app[POOL].execute("DELETE FROM interventi.operai WHERE id = $1 AND ac_id = $2",
                                        intero(request.match_info["id"], "id"), _ac_id(request))
    return ok() if not r.endswith(" 0") else errore("operaio inesistente", 404)


# --- Manutenzioni periodiche -------------------------------------------------------

async def _routine(conn, aid: int, d: dict) -> dict:
    r = {"condominio_id": intero(d.get("condominio_id"), "condominio", obbligatorio=True),
         "titolo": testo(d.get("titolo"), "titolo", obbligatorio=True, max_len=200),
         "descrizione": testo(d.get("descrizione"), "descrizione", max_len=4000),
         "categoria": testo(d.get("categoria"), "categoria", max_len=60),
         "operaio_id": intero(d.get("operaio_id"), "operaio"),
         "ogni": intero(d.get("ogni"), "intervallo", obbligatorio=True, minimo=1, massimo=1000),
         "unita": scelta(d.get("unita"), "unità", ricorrenze.UNITA),
         "inizio": data(d.get("inizio"), "prima scadenza", obbligatorio=True),
         "attiva": d.get("attiva") is None or booleano(d.get("attiva"))}
    if not await db.owned(conn, "condomini", r["condominio_id"], aid):
        raise Invalido("condominio inesistente")
    if not await db.owned(conn, "operai", r["operaio_id"], aid):
        raise Invalido("operaio inesistente")
    return r


ROUTINE_SQL = """SELECT r.*, c.nome AS condominio, o.nome AS operaio, o.mestiere AS operaio_mestiere,
       (SELECT count(*) FROM interventi.segnalazioni s WHERE s.routine_id = r.id) AS generate
FROM interventi.routine r JOIN interventi.condomini c ON c.id = r.condominio_id
LEFT JOIN interventi.operai o ON o.id = r.operaio_id"""


async def routine(request):
    return ok(rows(await request.app[POOL].fetch(
        f"{ROUTINE_SQL} WHERE r.ac_id = $1 ORDER BY r.attiva DESC, r.prossima", _ac_id(request))))


async def crea_routine(request):
    aid, pool = _ac_id(request), request.app[POOL]
    d = await body(request)
    async with pool.acquire() as conn:
        r = await _routine(conn, aid, d)
        rid = await conn.fetchval(
            "INSERT INTO interventi.routine (ac_id, condominio_id, titolo, descrizione, categoria, operaio_id, "
            "ogni, unita, inizio, attiva, prossima) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $9) RETURNING id",
            aid, *r.values())
    return ok({"id": rid}, status=201)


async def modifica_routine(request):
    aid, pool = _ac_id(request), request.app[POOL]
    rid = intero(request.match_info["id"], "id")
    d = await body(request)
    async with pool.acquire() as conn:
        r = await _routine(conn, aid, d)
        old = await conn.fetchrow("SELECT inizio, prossima, ogni, unita FROM interventi.routine "
                                  "WHERE id = $1 AND ac_id = $2", rid, aid)
        if not old:
            return errore("manutenzione inesistente", 404)
        prossima = old["prossima"]
        # Cambiata la cadenza o la prima scadenza: si ricalcola la prossima da lì
        if (r["inizio"], r["ogni"], r["unita"]) != (old["inizio"], old["ogni"], old["unita"]):
            prossima = r["inizio"]
            oggi = date.today()
            if prossima < oggi:  # prima scadenza nel passato: la prossima da oggi in poi
                prossima = ricorrenze.prossima_dopo(r["inizio"], oggi - timedelta(days=1), r["ogni"], r["unita"])
        await conn.execute(
            "UPDATE interventi.routine SET condominio_id = $3, titolo = $4, descrizione = $5, categoria = $6, "
            "operaio_id = $7, ogni = $8, unita = $9, inizio = $10, attiva = $11, prossima = $12 "
            "WHERE id = $1 AND ac_id = $2", rid, aid, *r.values(), prossima)
    return ok()


async def elimina_routine(request):
    r = await request.app[POOL].execute("DELETE FROM interventi.routine WHERE id = $1 AND ac_id = $2",
                                        intero(request.match_info["id"], "id"), _ac_id(request))
    return ok() if not r.endswith(" 0") else errore("manutenzione inesistente", 404)


async def genera_routine(request):
    """Crea subito la segnalazione della prossima scadenza (es. l'operaio passa prima)."""
    aid, pool = _ac_id(request), request.app[POOL]
    async with pool.acquire() as conn, conn.transaction():
        r = await conn.fetchrow("SELECT * FROM interventi.routine WHERE id = $1 AND ac_id = $2 FOR UPDATE",
                                intero(request.match_info["id"], "id"), aid)
        if not r:
            return errore("manutenzione inesistente", 404)
        sid = await db.genera_da_routine(conn, dict(r), date.today())
    return ok({"segnalazione_id": sid}, status=201)


# --- Segnalazioni ------------------------------------------------------------------

SEGNALAZIONI_SQL = """SELECT s.id, s.anno, s.numero, s.titolo, s.descrizione, s.luogo, s.categoria, s.priorita,
       s.stato, s.segnalato_da, s.operaio_id, s.condominio_id, s.appuntamento, s.esito, s.preventivo,
       s.routine_id, s.creato, s.aggiornato, s.chiuso,
       c.nome AS condominio, c.indirizzo AS condominio_indirizzo,
       o.nome AS operaio, o.mestiere AS operaio_mestiere, o.telefono AS operaio_telefono
FROM interventi.segnalazioni s JOIN interventi.condomini c ON c.id = s.condominio_id
LEFT JOIN interventi.operai o ON o.id = s.operaio_id"""


async def _segnalazione(conn, aid: int, d: dict) -> dict:
    s = {"condominio_id": intero(d.get("condominio_id"), "condominio", obbligatorio=True),
         "titolo": testo(d.get("titolo"), "titolo", obbligatorio=True, max_len=200),
         "descrizione": testo(d.get("descrizione"), "descrizione", max_len=8000),
         "luogo": testo(d.get("luogo"), "luogo", max_len=200),
         "categoria": testo(d.get("categoria"), "categoria", max_len=60),
         "priorita": scelta(d.get("priorita"), "priorità", workflow.PRIORITA, predefinito="normale"),
         "segnalato_da": testo(d.get("segnalato_da"), "segnalato da", max_len=200),
         "operaio_id": intero(d.get("operaio_id"), "operaio"),
         "appuntamento": data_ora(d.get("appuntamento"), "appuntamento"),
         "preventivo": importo(d.get("preventivo"), "preventivo")}
    if not await db.owned(conn, "condomini", s["condominio_id"], aid):
        raise Invalido("condominio inesistente")
    if not await db.owned(conn, "operai", s["operaio_id"], aid):
        raise Invalido("operaio inesistente")
    return s


async def segnalazioni(request):
    aid, q = _ac_id(request), request.query
    where, args = ["s.ac_id = $1"], [aid]

    def add(cond, val):
        args.append(val)
        where.append(cond.replace("?", f"${len(args)}"))

    if q.get("stato"):
        add("s.stato = ?", scelta(q["stato"], "stato", workflow.STATI))
    if q.get("vista") == "aperte":
        where.append("s.stato NOT IN ('completata', 'fatturata', 'pagata', 'annullata')")
    elif q.get("vista") == "chiuse":
        where.append("s.stato IN ('completata', 'fatturata', 'pagata', 'annullata')")
    if q.get("condominio"):
        add("s.condominio_id = ?", intero(q["condominio"], "condominio"))
    if q.get("operaio"):
        add("s.operaio_id = ?", intero(q["operaio"], "operaio"))
    if q.get("routine"):
        add("s.routine_id = ?", intero(q["routine"], "manutenzione"))
    if q.get("q"):
        cerca = testo(q["q"], "ricerca", max_len=100)
        args.append("%" + cerca.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        args.append(cerca)  # numero esatto, es. 12/2026
        i, j = len(args) - 1, len(args)
        where.append(f"(s.titolo ILIKE ${i} OR s.descrizione ILIKE ${i} OR c.nome ILIKE ${i} "
                     f"OR (s.numero || '/' || s.anno) = ${j})")
    sql = f"{SEGNALAZIONI_SQL} WHERE {' AND '.join(where)} ORDER BY s.aggiornato DESC LIMIT 500"
    return ok(rows(await request.app[POOL].fetch(sql, *args)))


async def crea_segnalazione(request):
    aid, pool = _ac_id(request), request.app[POOL]
    d = await body(request)
    async with pool.acquire() as conn:
        s = await _segnalazione(conn, aid, d)
        sid = await db.crea_segnalazione(conn, aid, s)
    return ok({"id": sid}, status=201)


async def dettaglio(request):
    aid, pool = _ac_id(request), request.app[POOL]
    sid = intero(request.match_info["id"], "id")
    s = await pool.fetchrow(f"{SEGNALAZIONI_SQL} WHERE s.id = $1 AND s.ac_id = $2", sid, aid)
    if not s:
        return errore("segnalazione inesistente", 404)
    eventi = rows(await pool.fetch("SELECT * FROM interventi.eventi WHERE segnalazione_id = $1 ORDER BY creato, id",
                                   sid))
    fatture = rows(await pool.fetch(f"{FATTURE_SQL} WHERE f.segnalazione_id = $1 AND f.ac_id = $2 ORDER BY f.creato",
                                    sid, aid))
    out = dict(s)
    out.update(eventi=eventi, fatture=fatture, passaggi=list(workflow.passaggi(s["stato"])))
    return ok(out)


async def modifica_segnalazione(request):
    aid, pool = _ac_id(request), request.app[POOL]
    sid = intero(request.match_info["id"], "id")
    d = await body(request)
    async with pool.acquire() as conn, conn.transaction():
        s = await _segnalazione(conn, aid, d)
        old = await conn.fetchrow("SELECT operaio_id, appuntamento FROM interventi.segnalazioni "
                                  "WHERE id = $1 AND ac_id = $2 FOR UPDATE", sid, aid)
        if not old:
            return errore("segnalazione inesistente", 404)
        await conn.execute(
            "UPDATE interventi.segnalazioni SET condominio_id = $3, titolo = $4, descrizione = $5, luogo = $6, "
            "categoria = $7, priorita = $8, segnalato_da = $9, operaio_id = $10, appuntamento = $11, "
            "preventivo = $12, aggiornato = now() WHERE id = $1 AND ac_id = $2", sid, aid, *s.values())
        # Cambi di operaio o di appuntamento restano nella storia
        note = []
        if s["operaio_id"] != old["operaio_id"]:
            note.append("Operaio: " + (await db.nome_operaio(conn, s["operaio_id"]) or "nessuno"))
        if s["appuntamento"] != old["appuntamento"]:
            note.append("Appuntamento: " + (f"{s['appuntamento']:%d/%m/%Y %H:%M}" if s["appuntamento"] else "nessuno"))
        if note:
            await db.aggiungi_nota(conn, sid, " · ".join(note))
    return ok()


async def cambia_stato(request):
    aid, pool = _ac_id(request), request.app[POOL]
    sid = intero(request.match_info["id"], "id")
    d = await body(request)
    nuovo = scelta(d.get("stato"), "stato", workflow.STATI)
    kw = {"nota": testo(d.get("nota"), "nota", max_len=4000)}
    if "operaio_id" in d:
        kw["operaio_id"] = intero(d.get("operaio_id"), "operaio")
    if d.get("appuntamento"):
        kw["appuntamento"] = data_ora(d.get("appuntamento"), "appuntamento")
    if "esito" in d:
        kw["esito"] = testo(d.get("esito"), "esito", max_len=8000)
    if d.get("preventivo") not in (None, ""):
        kw["preventivo"] = importo(d.get("preventivo"), "preventivo")
    async with pool.acquire() as conn:
        if not await db.owned(conn, "operai", kw.get("operaio_id"), aid):
            raise Invalido("operaio inesistente")
        try:
            r = await db.cambia_stato(conn, aid, sid, nuovo, **kw)
        except LookupError:
            return errore("segnalazione inesistente", 404)
        except workflow.PassaggioNonValido as e:
            return errore(str(e), 409)
    return ok(r)


async def aggiungi_nota(request):
    aid, pool = _ac_id(request), request.app[POOL]
    sid = intero(request.match_info["id"], "id")
    nota = testo((await body(request)).get("nota"), "nota", obbligatorio=True, max_len=4000)
    async with pool.acquire() as conn, conn.transaction():
        if not await db.owned(conn, "segnalazioni", sid, aid):
            return errore("segnalazione inesistente", 404)
        await db.aggiungi_nota(conn, sid, nota)
    return ok(status=201)


async def elimina_segnalazione(request):
    r = await request.app[POOL].execute("DELETE FROM interventi.segnalazioni WHERE id = $1 AND ac_id = $2",
                                        intero(request.match_info["id"], "id"), _ac_id(request))
    return ok() if not r.endswith(" 0") else errore("segnalazione inesistente", 404)


# --- Fatture -----------------------------------------------------------------------

FATTURE_SQL = """SELECT f.id, f.segnalazione_id, f.condominio_id, f.operaio_id, f.fornitore, f.numero, f.data,
       f.importo, f.stato, f.pagata_il, f.note, f.file_nome, f.file_tipo, f.file_dim, f.creato,
       c.nome AS condominio, o.nome AS operaio, s.numero AS s_numero, s.anno AS s_anno, s.titolo AS s_titolo
FROM interventi.fatture f LEFT JOIN interventi.condomini c ON c.id = f.condominio_id
LEFT JOIN interventi.operai o ON o.id = f.operaio_id
LEFT JOIN interventi.segnalazioni s ON s.id = f.segnalazione_id"""


async def _fattura(conn, aid: int, d: dict) -> dict:
    f = {"segnalazione_id": intero(d.get("segnalazione_id"), "segnalazione"),
         "condominio_id": intero(d.get("condominio_id"), "condominio"),
         "operaio_id": intero(d.get("operaio_id"), "operaio"),
         "fornitore": testo(d.get("fornitore"), "fornitore", max_len=200),
         "numero": testo(d.get("numero"), "numero", max_len=60),
         "data": data(d.get("data"), "data"),
         "importo": importo(d.get("importo"), "importo"),
         "stato": scelta(d.get("stato"), "stato", ("da_pagare", "pagata"), predefinito="da_pagare"),
         "pagata_il": data(d.get("pagata_il"), "pagata il"),
         "note": testo(d.get("note"), "note", max_len=4000)}
    for tab, key in (("segnalazioni", "segnalazione_id"), ("condomini", "condominio_id"), ("operai", "operaio_id")):
        if not await db.owned(conn, tab, f[key], aid):
            raise Invalido(f"{key.removesuffix('_id')} inesistente")
    if f["segnalazione_id"]:
        # Condominio e operaio, se non indicati, sono quelli dell'intervento
        s = await conn.fetchrow("SELECT condominio_id, operaio_id FROM interventi.segnalazioni WHERE id = $1",
                                f["segnalazione_id"])
        f["condominio_id"] = f["condominio_id"] or s["condominio_id"]
        f["operaio_id"] = f["operaio_id"] or s["operaio_id"]
    if f["stato"] == "pagata" and not f["pagata_il"]:
        f["pagata_il"] = date.today()
    if f["stato"] == "da_pagare":
        f["pagata_il"] = None
    return f


def _nome_file(nome: str) -> tuple[str, str]:
    nome = os.path.basename((nome or "").replace("\\", "/"))
    ext = os.path.splitext(nome)[1].lower()
    if ext not in FILE_TYPES:
        raise Invalido("file non ammesso: PDF, immagine (JPG, PNG, WEBP, HEIC) o fattura elettronica (XML, P7M)")
    nome = _FILENAME_BAD.sub("_", nome)[-120:] or "fattura" + ext
    return nome, FILE_TYPES[ext]


async def fatture(request):
    aid, q = _ac_id(request), request.query
    where, args = ["f.ac_id = $1"], [aid]
    if q.get("stato"):
        args.append(scelta(q["stato"], "stato", ("da_pagare", "pagata")))
        where.append(f"f.stato = ${len(args)}")
    if q.get("condominio"):
        args.append(intero(q["condominio"], "condominio"))
        where.append(f"f.condominio_id = ${len(args)}")
    if q.get("operaio"):
        args.append(intero(q["operaio"], "operaio"))
        where.append(f"f.operaio_id = ${len(args)}")
    return ok(rows(await request.app[POOL].fetch(
        f"{FATTURE_SQL} WHERE {' AND '.join(where)} ORDER BY COALESCE(f.data, f.creato::date) DESC, f.id DESC "
        "LIMIT 1000", *args)))


async def carica_fattura(request):
    """Form multipart: i campi della fattura e (facoltativo) il file."""
    aid, pool = _ac_id(request), request.app[POOL]
    if not request.content_type.startswith("multipart/"):
        raise Invalido("invia il modulo con il file")
    reader = await request.multipart()
    campi, file = {}, None
    while (part := await reader.next()) is not None:
        if part.name == "file" and part.filename:
            nome, tipo = _nome_file(part.filename)
            buf = bytearray()
            while chunk := await part.read_chunk(256 * 1024):
                buf += chunk
                if len(buf) > MAX_FILE:
                    return errore(f"file troppo grande (massimo {MAX_FILE // (1024 * 1024)} MB)", 413)
            if buf:
                file = (nome, tipo, bytes(buf))
        elif part.name and len(campi) < 30:
            campi[part.name] = (await part.read(decode=True)).decode("utf-8", "replace")[:8000]
    async with pool.acquire() as conn, conn.transaction():
        f = await _fattura(conn, aid, campi)
        if not (file or f["numero"] or f["importo"] is not None):
            raise Invalido("indica almeno il file, il numero o l'importo della fattura")
        fid = await conn.fetchval(
            "INSERT INTO interventi.fatture (ac_id, segnalazione_id, condominio_id, operaio_id, fornitore, numero, "
            "data, importo, stato, pagata_il, note, file_nome, file_tipo, file_dim, file) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15) RETURNING id",
            aid, *f.values(), *(file[0], file[1], len(file[2]), file[2]) if file else (None,) * 4)
        await db.dopo_fattura(conn, aid, f["segnalazione_id"])
    return ok({"id": fid}, status=201)


async def modifica_fattura(request):
    aid, pool = _ac_id(request), request.app[POOL]
    fid = intero(request.match_info["id"], "id")
    d = await body(request)
    async with pool.acquire() as conn, conn.transaction():
        f = await _fattura(conn, aid, d)
        old = await conn.fetchval("SELECT segnalazione_id FROM interventi.fatture WHERE id = $1 AND ac_id = $2",
                                  fid, aid)
        r = await conn.execute(
            "UPDATE interventi.fatture SET segnalazione_id = $3, condominio_id = $4, operaio_id = $5, fornitore = $6, "
            "numero = $7, data = $8, importo = $9, stato = $10, pagata_il = $11, note = $12 "
            "WHERE id = $1 AND ac_id = $2", fid, aid, *f.values())
        if r.endswith(" 0"):
            return errore("fattura inesistente", 404)
        await db.dopo_fattura(conn, aid, f["segnalazione_id"])
        if old and old != f["segnalazione_id"]:
            await db.dopo_fattura(conn, aid, old)
    return ok()


async def scarica_fattura(request):
    row = await request.app[POOL].fetchrow(
        "SELECT file_nome, file_tipo, file FROM interventi.fatture WHERE id = $1 AND ac_id = $2 AND file IS NOT NULL",
        intero(request.match_info["id"], "id"), _ac_id(request))
    if not row:
        return errore("file inesistente", 404)
    # Da vedere nel browser solo PDF e immagini, sempre in sandbox; il resto si scarica. Il tipo è quello
    # dell'estensione controllata al caricamento, non quello dichiarato dal browser.
    inline = request.query.get("vedi") == "1" and row["file_tipo"] in ("application/pdf", "image/jpeg",
                                                                        "image/png", "image/webp")
    disp = "inline" if inline else "attachment"
    ascii_name = row["file_nome"].encode("ascii", "replace").decode().replace("?", "_").replace('"', "_")
    return web.Response(body=row["file"], headers={
        "Content-Type": row["file_tipo"],
        "Content-Disposition": f"{disp}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(row['file_nome'])}",
        "Content-Security-Policy": "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'",
        "Cache-Control": "private, no-store"})


async def elimina_fattura(request):
    aid, pool = _ac_id(request), request.app[POOL]
    r = await pool.execute("DELETE FROM interventi.fatture WHERE id = $1 AND ac_id = $2",
                           intero(request.match_info["id"], "id"), aid)
    return ok() if not r.endswith(" 0") else errore("fattura inesistente", 404)


def make_app(pool, *, secure_cookie: bool = False, trust_proxy: bool = False) -> web.Application:
    app = web.Application(middlewares=[auth.security_middleware, invalid_middleware, require_ac],
                          client_max_size=MAX_FILE + 1024 * 1024)
    app[POOL] = pool
    app[CONFIG] = {"secure_cookie": secure_cookie}
    app[THROTTLE] = auth.Throttle()
    app[THROTTLE_IP] = auth.Throttle(max_failures=40)
    app[auth.TRUST_PROXY] = trust_proxy
    r = app.router
    r.add_get("/", page("ac.html"))
    r.add_get("/static/{name}", static)
    r.add_get("/api/sessione", sessione)
    r.add_post("/api/login", login)
    r.add_post("/api/logout", logout)
    r.add_post("/api/password", cambia_password)
    r.add_get("/api/meta", meta)
    r.add_get("/api/panoramica", panoramica)
    for path, lst, crea, mod, rm in (
            ("condomini", condomini, crea_condominio, modifica_condominio, elimina_condominio),
            ("operai", operai, crea_operaio, modifica_operaio, elimina_operaio),
            ("routine", routine, crea_routine, modifica_routine, elimina_routine),
            ("segnalazioni", segnalazioni, crea_segnalazione, modifica_segnalazione, elimina_segnalazione)):
        r.add_get(f"/api/{path}", lst)
        r.add_post(f"/api/{path}", crea)
        r.add_put(f"/api/{path}/{{id:\\d+}}", mod)
        r.add_delete(f"/api/{path}/{{id:\\d+}}", rm)
    r.add_post("/api/routine/{id:\\d+}/genera", genera_routine)
    r.add_get("/api/segnalazioni/{id:\\d+}", dettaglio)
    r.add_post("/api/segnalazioni/{id:\\d+}/stato", cambia_stato)
    r.add_post("/api/segnalazioni/{id:\\d+}/note", aggiungi_nota)
    r.add_get("/api/fatture", fatture)
    r.add_post("/api/fatture", carica_fattura)
    r.add_put("/api/fatture/{id:\\d+}", modifica_fattura)
    r.add_delete("/api/fatture/{id:\\d+}", elimina_fattura)
    r.add_get("/api/fatture/{id:\\d+}/file", scarica_fattura)
    return app
