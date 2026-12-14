"""Il cellulare dell'amministratore come numero WhatsApp dell'assistente, tramite la Senders API di Twilio.

Le credenziali sono dell'admin; l'amministratore, dal suo pannello, dà solo il numero e il nome da mostrare, poi
scrive il codice che Meta gli manda per SMS (o chiamata):

1. start:   controlla che il numero sia libero, crea il mittente su Twilio (POST /v2/Channels/Senders) con il webhook
            di questa installazione; Meta manda il codice. Stato PENDING_VERIFICATION.
2. verify:  manda il codice (POST /v2/Channels/Senders/<sid>). Poi Twilio e Meta controllano (VERIFYING,
            TWILIO_REVIEW) per qualche minuto.
3. refresh: legge lo stato; quando è ONLINE il numero diventa la linea riservata dell'amministratore
            (tenants.set_line). Lo fanno sia il pannello (a ogni aggiornamento) sia il servizio WhatsApp (ogni 10
            minuti), così il numero si attiva anche se l'amministratore ha chiuso la pagina.

Il numero non deve essere registrato su WhatsApp (né nell'app WhatsApp né in WhatsApp Business): Meta lo rifiuta
finché non si elimina l'account dall'app (Impostazioni → Account → Elimina account). Dopo la registrazione il
numero funziona solo tramite l'assistente: dall'app del telefono non si possono più leggere quei messaggi.
"""
import logging
import os
import re

from condominio import tenants
from condominio.whatsapp_twilio import PATH, SENDER_OK, STATUS_PATH, TwilioError

log = logging.getLogger("condominio.whatsapp")

METHODS = ("sms", "voice")
PENDING = "PENDING_VERIFICATION"
FAILED = {"OFFLINE", "FAILED", "DRAFT", "STUBBED", "DELETED", "ELIMINATO"}


class RegistrationError(Exception):
    """Errore da mostrare all'amministratore."""


def normalize(raw: str) -> str:
    """Numero con il prefisso internazionale, solo cifre. Un cellulare italiano senza prefisso prende il 39."""
    raw = (raw or "").strip()
    d = re.sub(r"\D", "", raw)
    if raw.startswith("00"):
        d = d[2:]
    elif not raw.startswith("+") and d.startswith("3") and len(d) in (9, 10):
        d = "39" + d
    if not 8 <= len(d) <= 15:
        raise RegistrationError("Numero non valido: scrivilo con il prefisso internazionale, es. +39 333 1234567")
    return d


def check_name(nome: str) -> str:
    nome = " ".join((nome or "").split())
    if not 3 <= len(nome) <= 75 or re.search(r"https?://|www\.", nome, re.I):
        raise RegistrationError("Nome non valido: da 3 a 75 caratteri, senza indirizzi web (es. «Studio Rossi»)")
    return nome


def _explain(e: TwilioError) -> str:
    return f"Twilio ha risposto: {e}"


def webhooks() -> tuple[str, str]:
    host = os.getenv("PUBLIC_HOST")
    if not host:
        raise RegistrationError("Manca il nome di dominio pubblico del sistema: chiedi a chi amministra il sistema.")
    return f"https://{host}{PATH}", f"https://{host}{STATUS_PATH}"


async def start(pool, client, user_id: int, numero: str, nome: str, metodo: str) -> dict:
    numero, nome = normalize(numero), check_name(nome)
    if metodo not in METHODS:
        raise RegistrationError("Scegli SMS o chiamata")
    webhook, status_webhook = webhooks()
    async with pool.acquire() as conn:
        await tenants.start_twilio_registration(conn, user_id, numero)
        old = await tenants.twilio_registration(conn, user_id)
    if old and old.get("sid"):  # si ricomincia (altro numero o nuovo codice): il vecchio mittente si toglie
        try:
            await client.delete_sender(old["sid"])
        except TwilioError as e:
            log.warning("Mittente Twilio %s non eliminato: %s", old["sid"], e)
    try:
        sender = await client.create_sender(numero, nome, metodo, webhook, status_webhook)
    except TwilioError as e:
        log.error("Registrazione del cellulare dell'amministratore %s non avviata: %s", user_id, e)
        async with pool.acquire() as conn:
            await tenants.delete_twilio_registration(conn, user_id)
        raise RegistrationError(_explain(e)) from e
    async with pool.acquire() as conn:
        await tenants.save_twilio_registration(conn, user_id, sid=sender.get("sid"), numero=numero, nome=nome,
                                               metodo=metodo, stato=sender.get("status") or PENDING, errore=None)
    log.info("Cellulare +%s dell'amministratore %s in registrazione su Twilio (%s)", numero, user_id, sender.get("sid"))
    return await current(pool, user_id)


async def verify(pool, client, user_id: int, codice: str) -> dict:
    codice = re.sub(r"\D", "", codice or "")
    if not 4 <= len(codice) <= 8:
        raise RegistrationError("Il codice è di 6 cifre")
    async with pool.acquire() as conn:
        reg = await tenants.twilio_registration(conn, user_id)
    if not reg:
        raise RegistrationError("Nessuna registrazione in corso: ricomincia")
    try:
        sender = await client.verify_sender(reg["sid"], codice, reg["metodo"])
    except TwilioError as e:
        async with pool.acquire() as conn:
            await tenants.save_twilio_registration(conn, user_id, errore=str(e))
        raise RegistrationError("Codice non accettato: controllalo, oppure chiedine un altro tra qualche minuto "
                                f"({e})") from e
    async with pool.acquire() as conn:
        await tenants.save_twilio_registration(conn, user_id, stato=sender.get("status") or "VERIFYING", errore=None)
    return await refresh(pool, client, user_id)


async def refresh(pool, client, user_id: int) -> dict | None:
    """Rilegge lo stato su Twilio; se il mittente è attivo il numero diventa la linea dell'amministratore."""
    async with pool.acquire() as conn:
        reg = await tenants.twilio_registration(conn, user_id)
    if not reg:
        return None
    try:
        sender = await client.sender(reg["sid"])
    except TwilioError as e:
        if e.status == 404:
            async with pool.acquire() as conn:
                await tenants.save_twilio_registration(conn, user_id, stato="ELIMINATO",
                                                       errore="Il mittente non esiste più su Twilio: ricomincia")
        return await current(pool, user_id)
    status = sender.get("status") or reg["stato"]
    if status in SENDER_OK:
        async with pool.acquire() as conn:
            await tenants.set_line(conn, user_id, reg["numero"], numero=f"+{reg['numero']}", kind="twilio",
                                   linked=True)
            await tenants.delete_twilio_registration(conn, user_id)
        log.info("Cellulare +%s attivo come numero WhatsApp dell'amministratore %s", reg["numero"], user_id)
        return None
    reasons = sender.get("offline_reasons") or []
    error = "; ".join(str(r.get("message") or r) if isinstance(r, dict) else str(r) for r in reasons) or None
    if status != reg["stato"] or error != reg["errore"]:
        async with pool.acquire() as conn:
            await tenants.save_twilio_registration(conn, user_id, stato=status, errore=error or reg["errore"])
    return await current(pool, user_id)


async def refresh_all(pool, client) -> None:
    """Dal servizio WhatsApp: attiva i cellulari diventati ONLINE mentre il pannello era chiuso."""
    async with pool.acquire() as conn:
        regs = await tenants.twilio_registrations(conn)
    for reg in regs:
        if reg["stato"] not in FAILED and reg["stato"] != PENDING:
            await refresh(pool, client, reg["user_id"])


async def cancel(pool, client, user_id: int) -> None:
    """Annulla la registrazione o scollega il cellulare: il mittente si elimina da Twilio."""
    async with pool.acquire() as conn:
        reg = await tenants.twilio_registration(conn, user_id)
        line = await tenants.get_line(conn, user_id, "twilio")
    sids = [reg["sid"]] if reg else []
    if line and line.get("proprio"):
        try:
            senders = await client.senders()
            if s := senders.get(line["phone_number_id"]):
                sids.append(s.get("sid"))
        except TwilioError as e:
            raise RegistrationError(_explain(e)) from e
    for sid in filter(None, sids):
        try:
            await client.delete_sender(sid)
        except TwilioError as e:
            raise RegistrationError(_explain(e)) from e
    async with pool.acquire() as conn:
        await tenants.delete_twilio_registration(conn, user_id)
        if line and line.get("proprio"):
            await tenants.set_line(conn, user_id, "", kind="twilio")
    log.info("Cellulare dell'amministratore %s scollegato da Twilio", user_id)


async def current(pool, user_id: int) -> dict | None:
    async with pool.acquire() as conn:
        reg = await tenants.twilio_registration(conn, user_id)
    if not reg:
        return None
    return {"numero": f"+{reg['numero']}", "nome": reg["nome"], "metodo": reg["metodo"], "stato": reg["stato"],
            "errore": reg["errore"], "aggiornata": reg["aggiornata"], "attende_codice": reg["stato"] == PENDING,
            "fallita": reg["stato"] in FAILED}
