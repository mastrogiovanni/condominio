"""WhatsApp Business Platform (Cloud API di Meta): alternativa ufficiale al ponte Baileys.

- Ricezione: webhook HTTPS (GET di verifica con hub.verify_token, POST firmati con
  X-Hub-Signature-256 = HMAC-SHA256 del corpo con l'App Secret). Meta ripete per 7 giorni le
  notifiche a cui non si risponde 200: il webhook risponde 200 solo dopo che il messaggio è in coda.
- Invio: POST https://graph.facebook.com/<versione>/<phone number id>/messages con il token.
  Il servizio invia solo risposte di servizio (testo libero) entro la finestra di 24 ore aperta
  dall'ultimo messaggio dell'utente: fuori finestra Meta risponde 131047 e la risposta si scarta.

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


def parse_webhook(payload: dict, phone_number_id: str) -> tuple[list[dict], list[dict]]:
    """Messaggi ricevuti e notifiche di stato destinati al nostro numero (gli altri si ignorano)."""
    messages, statuses = [], []
    if payload.get("object") != "whatsapp_business_account":
        return messages, statuses
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue
            value = change.get("value") or {}
            if str((value.get("metadata") or {}).get("phone_number_id")) != str(phone_number_id):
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
                })
            statuses.extend(value.get("statuses") or [])
    return messages, statuses


class WhatsAppCloud:
    """Webhook e client della Cloud API, con la stessa interfaccia del ponte (status, run, send, close)."""

    def __init__(self, on_message, *, access_token: str, phone_number_id: str, app_secret: str,
                 verify_token: str, api_version: str = DEFAULT_API_VERSION, port: int = 8082,
                 path: str = "/whatsapp/webhook", graph_url: str = GRAPH_URL):
        self.on_message = on_message
        self.access_token = access_token
        self.phone_number_id = phone_number_id
        self.app_secret = app_secret
        self.verify_token = verify_token
        self.api_version = api_version
        self.port = port
        self.path = path
        self.graph_url = graph_url.rstrip("/")
        self.status = {"state": "connecting", "qr": None, "me": None, "provider": "cloud", "error": None}
        self._session: aiohttp.ClientSession | None = None
        self._runner: web.AppRunner | None = None

    # --- Configurazione --------------------------------------------------------

    def config_errors(self) -> list[str]:
        missing = [name for name, value in (
            ("WHATSAPP_ACCESS_TOKEN", self.access_token), ("WHATSAPP_PHONE_NUMBER_ID", self.phone_number_id),
            ("WHATSAPP_APP_SECRET", self.app_secret), ("WHATSAPP_VERIFY_TOKEN", self.verify_token),
        ) if not value]
        return [f"{name} mancante" for name in missing]

    # --- Webhook ---------------------------------------------------------------

    def build_app(self) -> web.Application:
        app = web.Application(client_max_size=MAX_BODY_BYTES)
        app.router.add_get(self.path, self.handle_verify)
        app.router.add_post(self.path, self.handle_notification)
        app.router.add_get("/healthz", lambda _r: web.Response(text="ok"))
        return app

    async def handle_verify(self, request: web.Request) -> web.Response:
        q = request.query
        if (q.get("hub.mode") == "subscribe" and self.verify_token
                and hmac.compare_digest(q.get("hub.verify_token", ""), self.verify_token)):
            log.info("Webhook WhatsApp verificato da Meta")
            return web.Response(text=q.get("hub.challenge", ""))
        log.warning("Verifica del webhook rifiutata: hub.verify_token errato")
        return web.Response(status=403, text="Verifica non riuscita")

    async def handle_notification(self, request: web.Request) -> web.Response:
        body = await request.read()
        if not verify_signature(self.app_secret, body, request.headers.get("X-Hub-Signature-256")):
            log.warning("Notifica WhatsApp con firma non valida: scartata")
            return web.Response(status=401, text="Firma non valida")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return web.Response(status=400, text="JSON non valido")
        messages, statuses = parse_webhook(payload, self.phone_number_id)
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
                headers={"Authorization": f"Bearer {self.access_token}"},
                timeout=aiohttp.ClientTimeout(total=30))
        return self._session

    async def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        url = f"{self.graph_url}/{self.api_version}/{path}"
        try:
            async with self._http().request(method, url, json=payload) as resp:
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
        """Verifica token e numero; aggiorna lo stato per la dashboard."""
        try:
            info = await self._request(
                "GET", f"{self.phone_number_id}?fields=display_phone_number,verified_name,quality_rating")
        except CloudApiError as e:
            if self.status["state"] != "error":
                log.error("WhatsApp Cloud API: verifica non riuscita: %s", e)
            self.status = {**self.status, "state": "error", "error": str(e)}
            return
        if self.status["state"] != "open":
            log.info("WhatsApp Cloud API pronta: %s (%s)", info.get("display_phone_number"),
                     info.get("verified_name"))
        self.status = {**self.status, "state": "open", "error": None,
                       "me": info.get("display_phone_number"), "verified_name": info.get("verified_name"),
                       "quality_rating": info.get("quality_rating")}

    async def send(self, to: str, text: str) -> None:
        """Invia una risposta di servizio (testo libero); solleva CloudApiError se fallisce."""
        for part in split_text(text):
            await self._request("POST", f"{self.phone_number_id}/messages", {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": to,
                "type": "text",
                "text": {"body": part, "preview_url": False},
            })

    async def mark_read(self, message_id: str, typing: bool = True) -> None:
        """Spunte blu e, se richiesto, "sta scrivendo" (sparisce alla risposta o dopo 25 s)."""
        payload = {"messaging_product": "whatsapp", "status": "read", "message_id": message_id}
        if typing:
            payload["typing_indicator"] = {"type": "text"}
        await self._request("POST", f"{self.phone_number_id}/messages", payload)

    # --- Ciclo di vita ---------------------------------------------------------

    async def run(self) -> None:
        errors = self.config_errors()
        if errors:
            self.status = {**self.status, "state": "error", "error": ", ".join(errors)}
            log.error("WhatsApp Cloud API non configurata: %s", ", ".join(errors))
        self._runner = web.AppRunner(self.build_app(), access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, "0.0.0.0", self.port).start()
        log.info("Webhook WhatsApp in ascolto su :%s%s", self.port, self.path)
        if errors:
            await asyncio.Event().wait()  # resta in errore fino al riavvio con la configurazione giusta
        while True:
            await self.check()
            await asyncio.sleep(CHECK_INTERVAL if self.status["state"] == "open" else RETRY_INTERVAL)

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        if self._session is not None:
            await self._session.close()
            self._session = None
