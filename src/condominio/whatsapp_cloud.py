"""WhatsApp Business Platform (Cloud API di Meta): alternativa ufficiale al ponte Baileys.

- Ricezione: webhook HTTPS (GET di verifica con hub.verify_token, POST firmati con
  X-Hub-Signature-256 = HMAC-SHA256 del corpo con l'App Secret). Meta ripete per 7 giorni le
  notifiche a cui non si risponde 200: il webhook risponde 200 solo dopo che il messaggio è in coda.
- Invio: POST https://graph.facebook.com/<versione>/<phone number id>/messages con il token.
  Il servizio invia solo risposte di servizio (testo libero) entro la finestra di 24 ore aperta
  dall'ultimo messaggio dell'utente: fuori finestra Meta risponde 131047 e la risposta si scarta.

Un solo account Meta (token e App Secret dell'admin) con uno o più numeri: quello comune e quelli riservati
a un amministratore. Ogni messaggio dice a quale numero è arrivato (phone_number_id); si risponde dallo stesso.

Gli eventi passati a `on_message` hanno la stessa forma di quelli del ponte Baileys
({"id", "jid", "sender", "name", "text"}) più "type" (tipo del messaggio WhatsApp).
"""
import asyncio
import hashlib
import hmac
import json
import logging
import re

import aiohttp
from aiohttp import web

log = logging.getLogger("condominio.whatsapp")

GRAPH_URL = "https://graph.facebook.com"
DEFAULT_API_VERSION = "v24.0"
MAX_TEXT_CHARS = 4096          # limite di Meta per il corpo di un messaggio di testo
MAX_BODY_BYTES = 3 * 1024 * 1024
CHECK_INTERVAL = 600           # verifica periodica di token e numero
RETRY_INTERVAL = 60            # dopo un errore di verifica

# Errori per cui ripetere l'invio non serve (https://developers.facebook.com/documentation/
# business-messaging/whatsapp/support/error-codes). Gli altri (token scaduto, limiti di frequenza,
# errori del server) vengono ritentati: la risposta resta in coda.
PERMANENT_ERRORS = {
    100,     # parametro non valido
    131008,  # parametro obbligatorio mancante
    131009,  # valore del parametro non valido
    131021,  # destinatario uguale al mittente
    131026,  # messaggio non consegnabile (numero non su WhatsApp, versione vecchia...)
    131030,  # numero non nell'elenco dei destinatari ammessi (numero di test)
    131047,  # finestra di 24 ore scaduta: servirebbe un template
    131051,  # tipo di messaggio non supportato
    130403,  # l'utente ha bloccato il numero dell'azienda
}


class CloudApiError(Exception):
    def __init__(self, message: str, code: int | None = None, status: int | None = None):
        super().__init__(f"{message} (codice {code})" if code else message)
        self.code = code
        self.status = status

    @property
    def permanent(self) -> bool:
        return self.code in PERMANENT_ERRORS


def split_text(text: str, limit: int = MAX_TEXT_CHARS) -> list[str]:
    """Divide il testo in parti <= limit, preferibilmente su un a capo o uno spazio."""
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        parts.append(text)
    return parts


def verify_signature(app_secret: str, body: bytes, header: str | None) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256=").strip().lower())


def message_text(msg: dict) -> str | None:
    """Testo di un messaggio in arrivo; None per foto, vocali, posizione...
    Le risposte rapide (pulsanti, liste) valgono come testo."""
    mtype = msg.get("type")
    if mtype == "text":
        return (msg.get("text") or {}).get("body")
    if mtype == "button":
        return (msg.get("button") or {}).get("text")
    if mtype == "interactive":
        inter = msg.get("interactive") or {}
        reply = inter.get("button_reply") or inter.get("list_reply") or {}
        return reply.get("title")
    return None


def parse_webhook(payload: dict, phone_number_ids) -> tuple[list[dict], list[dict]]:
    """Messaggi ricevuti e notifiche di stato destinati ai nostri numeri (gli altri si ignorano)."""
    messages, statuses = [], []
    if payload.get("object") != "whatsapp_business_account":
        return messages, statuses
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue
            value = change.get("value") or {}
            phone_number_id = str((value.get("metadata") or {}).get("phone_number_id"))
            if phone_number_id not in phone_number_ids:
                continue
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in value.get("contacts") or []}
            for msg in value.get("messages") or []:
                sender = re.sub(r"\D", "", str(msg.get("from") or ""))
                if not sender or not msg.get("id"):
                    continue
                messages.append({
                    "id": msg["id"],
                    "jid": sender,
                    "sender": sender,
                    "name": names.get(msg.get("from")),
                    "text": message_text(msg),
                    "type": msg.get("type"),
                    "phone_number_id": phone_number_id,  # la linea a cui ha scritto
                })
            statuses.extend(value.get("statuses") or [])
    return messages, statuses


class WhatsAppCloud:
    """Webhook e client della Cloud API, con la stessa interfaccia del ponte (status, run, send, close)."""

    def __init__(self, on_message, config, *, port: int = 8082, path: str = "/whatsapp/webhook",
                 graph_url: str = GRAPH_URL):
        """`config()` restituisce le impostazioni di adesso: access_token, app_secret, verify_token,
        api_version, phone_number_ids (insieme delle linee)."""
        self.on_message = on_message
        self.config = config
        self.port = port
        self.path = path
        self.graph_url = graph_url.rstrip("/")
        self.status = {"state": "connecting", "qr": None, "me": None, "provider": "cloud", "error": None}
        self.lines: dict[str, dict] = {}   # stato di ogni numero
        self._session: aiohttp.ClientSession | None = None
        self._runner: web.AppRunner | None = None
        self._wake = asyncio.Event()

    # --- Configurazione --------------------------------------------------------

    def config_errors(self) -> list[str]:
        c = self.config()
        missing = [label for label, key in (
            ("Token d'accesso", "access_token"), ("Phone number ID", "phone_number_ids"),
            ("App Secret", "app_secret"), ("Verify token", "verify_token")) if not c.get(key)]
        return [f"{label} mancante" for label in missing]

    def changed(self) -> None:
        """Impostazioni cambiate: si ricontrollano subito i numeri."""
        self._wake.set()

    def line_ready(self, phone_number_id: str) -> bool:
        return self.lines.get(phone_number_id, {}).get("state") == "open"

    # --- Webhook ---------------------------------------------------------------

    def build_app(self) -> web.Application:
        app = web.Application(client_max_size=MAX_BODY_BYTES)
        app.router.add_get(self.path, self.handle_verify)
        app.router.add_post(self.path, self.handle_notification)
        app.router.add_get("/healthz", lambda _r: web.Response(text="ok"))
        return app

    async def handle_verify(self, request: web.Request) -> web.Response:
        q, expected = request.query, self.config().get("verify_token") or ""
        if (q.get("hub.mode") == "subscribe" and expected
                and hmac.compare_digest(q.get("hub.verify_token", "").encode(), expected.encode())):
            log.info("Webhook WhatsApp verificato da Meta")
            return web.Response(text=q.get("hub.challenge", ""))
        log.warning("Verifica del webhook rifiutata: hub.verify_token errato")
        return web.Response(status=403, text="Verifica non riuscita")

    async def handle_notification(self, request: web.Request) -> web.Response:
        body = await request.read()
        config = self.config()
        # Senza App Secret nessuna firma è valida: la chiave vuota la conosce chiunque
        if not config.get("app_secret") or not verify_signature(config["app_secret"], body, request.headers.get("X-Hub-Signature-256")):
            log.warning("Notifica WhatsApp con firma non valida: scartata")
            return web.Response(status=401, text="Firma non valida")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return web.Response(status=400, text="JSON non valido")
        messages, statuses = parse_webhook(payload, config["phone_number_ids"])
        for st in statuses:
            if st.get("status") == "failed":
                errors = "; ".join(f"{e.get('code')} {e.get('title')}" for e in st.get("errors") or [])
                log.error("Messaggio WhatsApp %s non consegnato a %s: %s", st.get("id"),
                          st.get("recipient_id"), errors)
        try:
            for event in messages:
                await self.on_message(event)
        except Exception:  # noqa: BLE001
            # Non 200: Meta ripeterà la notifica; i messaggi già in coda vengono scartati come doppioni
            log.exception("Notifica WhatsApp non elaborata: Meta la ripeterà")
            return web.Response(status=503, text="Riprovare")
        return web.Response(text="ok")

    # --- API Graph -------------------------------------------------------------

    def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30))
        return self._session

    async def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        config = self.config()
        url = f"{self.graph_url}/{config.get("api_version") or DEFAULT_API_VERSION}/{path}"
        try:
            async with self._http().request(
                    method, url, json=payload, headers={"Authorization": f"Bearer {config.get('access_token')}"}) as resp:
                try:
                    data = await resp.json(content_type=None)
                except (json.JSONDecodeError, aiohttp.ContentTypeError):
                    data = {}
                if resp.status >= 400 or "error" in (data or {}):
                    err = (data or {}).get("error") or {}
                    details = (err.get("error_data") or {}).get("details")
                    message = err.get("message") or f"HTTP {resp.status}"
                    raise CloudApiError(f"{message}: {details}" if details else message,
                                        err.get("code"), resp.status)
                return data or {}
        except aiohttp.ClientError as e:
            raise CloudApiError(f"Graph API non raggiungibile: {e}") from e

    async def check(self) -> None:
        """Verifica token e numeri; aggiorna lo stato per le dashboard."""
        errors = self.config_errors()
        ids = sorted(self.config().get("phone_number_ids") or [])
        self.lines = {i: self.lines.get(i, {"state": "connecting"}) for i in ids}
        for pid in ids:
            before = self.lines[pid]["state"]
            try:
                info = await self._request("GET", f"{pid}?fields=display_phone_number,verified_name,quality_rating")
            except CloudApiError as e:
                if before != "error":
                    log.error("WhatsApp Cloud API: numero %s non verificato: %s", pid, e)
                self.lines[pid] = {**self.lines[pid], "state": "error", "error": str(e)}
                continue
            if before != "open":
                log.info("WhatsApp Cloud API pronta: %s (%s)", info.get("display_phone_number"), info.get("verified_name"))
            self.lines[pid] = {"state": "open", "error": None, "me": info.get("display_phone_number"),
                               "verified_name": info.get("verified_name"), "quality_rating": info.get("quality_rating")}
        ready = [line for line in self.lines.values() if line["state"] == "open"]
        errors += [f"{pid}: {line['error']}" for pid, line in self.lines.items() if line["state"] == "error"]
        first = ready[0] if ready else {}
        self.status = {"state": "open" if ready else "error", "qr": None, "provider": "cloud",
                       "error": "; ".join(errors) or None, "me": first.get("me"),
                       "verified_name": first.get("verified_name"), "lines": self.lines}

    async def send(self, to: str, text: str, line: str) -> None:
        """Invia una risposta di servizio (testo libero) dal numero `line`; solleva CloudApiError se fallisce."""
        for part in split_text(text):
            await self._request("POST", f"{line}/messages", {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": to,
                "type": "text",
                "text": {"body": part, "preview_url": False},
            })

    async def mark_read(self, message_id: str, line: str, typing: bool = True) -> None:
        """Spunte blu e, se richiesto, "sta scrivendo" (sparisce alla risposta o dopo 25 s)."""
        payload = {"messaging_product": "whatsapp", "status": "read", "message_id": message_id}
        if typing:
            payload["typing_indicator"] = {"type": "text"}
        await self._request("POST", f"{line}/messages", payload)

    # --- Ciclo di vita ---------------------------------------------------------

    async def run(self) -> None:
        self._runner = web.AppRunner(self.build_app(), access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, "0.0.0.0", self.port).start()
        log.info("Webhook WhatsApp in ascolto su :%s%s", self.port, self.path)
        while True:
            self._wake.clear()
            await self.check()
            ok = self.lines and all(line["state"] == "open" for line in self.lines.values())
            try:
                await asyncio.wait_for(self._wake.wait(), CHECK_INTERVAL if ok else RETRY_INTERVAL)
            except asyncio.TimeoutError:
                pass

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        if self._session is not None:
            await self._session.close()
            self._session = None
