"""WhatsApp tramite Twilio: alternativa alla Cloud API diretta di Meta. Vedi docs/TWILIO.md.

Le credenziali (Account SID e Auth Token) sono dell'admin. Le linee sono numeri di telefono (solo cifre, con il
prefisso internazionale), non ID come per Meta:
- comune: TWILIO_WHATSAPP_NUMBER, un mittente WhatsApp dell'account Twilio dell'admin oppure il numero della
  Sandbox (in quel caso ogni condomino deve prima mandare "join <parola>" e ripeterlo dopo 3 giorni);
- riservata: il cellulare di un amministratore, registrato come mittente con la Senders API (Sender, sotto) e
  confermato con il codice che Meta gli manda per SMS o chiamata.

Ricezione: Twilio chiama https://PUBLIC_HOST/whatsapp/twilio con un POST application/x-www-form-urlencoded firmato
(X-Twilio-Signature = base64(HMAC-SHA1(Auth Token, URL + parametri ordinati)). Diversamente da Meta, Twilio NON
ripete un messaggio a cui il webhook non ha risposto (e attende al massimo 15 secondi): si risponde subito 200 e
il messaggio si mette in coda in sottofondo, insistendo finché NATS non risponde (come per Baileys).

Invio: POST /2010-04-01/Accounts/<SID>/Messages.json. Twilio accetta subito il messaggio (queued) e lo rifiuta
dopo, per esempio fuori dalla finestra di 24 ore (63016) o, nella Sandbox, a chi non ha fatto "join" (63015):
quegli errori arrivano solo alla callback di stato /whatsapp/twilio/stato e si possono solo registrare nei log.

Gli eventi passati a `on_message` hanno la stessa forma di quelli della Cloud API.
"""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re

import aiohttp
from aiohttp import web

log = logging.getLogger("condominio.whatsapp")

API_URL = "https://api.twilio.com"
MESSAGING_URL = "https://messaging.twilio.com"
PATH = "/whatsapp/twilio"
STATUS_PATH = "/whatsapp/twilio/stato"
SANDBOX_NUMBER = "14155238886"
MAX_TEXT_CHARS = 1600          # limite di Twilio per il corpo di un messaggio WhatsApp (errore 21617)
MAX_BODY_BYTES = 256 * 1024
CHECK_INTERVAL = 600
RETRY_INTERVAL = 60
SENDER_OK = {"ONLINE", "ONLINE:UPDATING"}
# Tipi che non sono testo: si risponde "solo testo"; le reazioni (emoji su un messaggio) si ignorano
NON_TEXT = {"image", "audio", "video", "document", "sticker", "location", "contacts", "unsupported"}
IGNORED = {"reaction"}

# Errori per cui ripetere l'invio non serve (https://www.twilio.com/docs/api/errors). Gli altri (credenziali,
# mittente non configurato, permessi geografici, limiti di frequenza, errori del server) si ritentano: sono
# problemi che l'admin può correggere mentre la risposta aspetta in coda.
PERMANENT_ERRORS = {
    21211,   # numero del destinatario non valido
    21610,   # il destinatario ha chiesto di non ricevere messaggi
    21614,   # il destinatario non è un cellulare
    21617,   # testo troppo lungo
    63016,   # finestra di 24 ore scaduta: servirebbe un template
    63024,   # destinatario non valido per WhatsApp
}

# Spiegazioni per i log degli errori più comuni con WhatsApp
HINTS = {
    63015: "nella Sandbox il condomino deve prima inviare 'join <parola>' (dura 3 giorni)",
    63016: "finestra di 24 ore scaduta",
    63003: "il destinatario non è su WhatsApp o ha una versione vecchia",
    63024: "destinatario non valido",
    63007: "il mittente non è un numero WhatsApp di questo account Twilio",
    63018: "limite di frequenza superato",
    63032: "il destinatario ha bloccato i messaggi di questa azienda",
    63049: "Meta ha scelto di non consegnare il messaggio",
    21408: "Twilio non è abilitato a scrivere in questo Paese (Messaging → Settings → Geo permissions)",
    21608: "account di prova: si può scrivere solo ai numeri verificati",
    20003: "credenziali Twilio non valide",
}


class TwilioError(Exception):
    def __init__(self, message: str, code: int | None = None, status: int | None = None):
        super().__init__(f"{message} (codice {code})" if code else message)
        self.code = code
        self.status = status

    @property
    def permanent(self) -> bool:
        return self.code in PERMANENT_ERRORS


def digits(value: str | None) -> str:
    """'whatsapp:+39 333 1234567' -> '393331234567'."""
    return re.sub(r"\D", "", (value or "").removeprefix("whatsapp:"))


def sandbox_keyword(value: str | None) -> str:
    """La parola della Sandbox, anche se l'admin ha incollato tutta la frase "join parola-parola"."""
    return re.sub(r"^\s*join\s+", "", value or "", flags=re.I).strip()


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


def signature(auth_token: str, url: str, params) -> str:
    """Firma di Twilio: URL completo (con la query) seguito da chiave+valore dei parametri POST ordinati."""
    data = url + "".join(k + v for k, v in sorted(params))
    return base64.b64encode(hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()).decode()


def verify_signature(auth_token: str, urls: list[str], params, header: str | None) -> bool:
    if not auth_token or not header:
        return False
    return any(hmac.compare_digest(signature(auth_token, url, params), header) for url in urls)


def describe(code, message: str | None = None) -> str:
    try:
        code = int(code)
    except (TypeError, ValueError):
        return message or "motivo non indicato"
    hint = HINTS.get(code)
    return f"{code}" + (f" {hint}" if hint else "") + (f" ({message})" if message else "")


def parse_message(form) -> dict | None:
    """Messaggio ricevuto -> evento (None per le reazioni e per ciò che non è un messaggio)."""
    sid = form.get("MessageSid") or form.get("SmsMessageSid")
    sender = digits(form.get("From"))
    if not sid or not sender or not str(form.get("From", "")).startswith("whatsapp:"):
        return None
    mtype = (form.get("MessageType") or "").lower()
    if mtype in IGNORED:
        return None
    try:
        media = int(form.get("NumMedia") or 0)
    except ValueError:
        media = 0
    body = form.get("Body") or ""
    text = None if media or mtype in NON_TEXT or not body.strip() else body
    return {"id": sid, "jid": sender, "sender": sender, "name": form.get("ProfileName") or None, "text": text,
            "type": mtype or ("media" if media else "text"), "phone_number_id": digits(form.get("To"))}


class TwilioClient:
    """REST di Twilio con le credenziali di adesso (`config()`: account_sid, auth_token, waba_id)."""

    def __init__(self, config, *, api_url: str = API_URL, messaging_url: str = MESSAGING_URL):
        self.config = config
        self.api_url = api_url.rstrip("/")
        self.messaging_url = messaging_url.rstrip("/")
        self._session: aiohttp.ClientSession | None = None

    def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        return self._session

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def request(self, method: str, url: str, *, data: dict | None = None, payload: dict | None = None,
                      params: dict | None = None) -> dict:
        c = self.config()
        if not c.get("account_sid") or not c.get("auth_token"):
            raise TwilioError("Credenziali Twilio mancanti")
        auth = aiohttp.BasicAuth(c["account_sid"], c["auth_token"])
        try:
            async with self._http().request(method, url, data=data, json=payload, params=params, auth=auth) as resp:
                try:
                    body = await resp.json(content_type=None)
                except (json.JSONDecodeError, aiohttp.ContentTypeError, UnicodeDecodeError):
                    body = {}
                body = body if isinstance(body, dict) else {}
                if resp.status >= 400:
                    raise TwilioError(body.get("message") or f"HTTP {resp.status}", body.get("code"), resp.status)
                return body
        except aiohttp.ClientError as e:
            raise TwilioError(f"Twilio non raggiungibile: {e}") from e

    def account_url(self, path: str = "") -> str:
        return f"{self.api_url}/2010-04-01/Accounts/{self.config()['account_sid']}{path}.json"

    async def account(self) -> dict:
        return await self.request("GET", self.account_url())

    async def send(self, line: str, to: str, text: str, status_callback: str = "") -> list[str]:
        sids = []
        for part in split_text(text):
            data = {"From": f"whatsapp:+{line}", "To": f"whatsapp:+{to}", "Body": part}
            if status_callback:
                data["StatusCallback"] = status_callback
            sids.append((await self.request("POST", self.account_url("/Messages"), data=data)).get("sid"))
        return sids

    # --- Senders API: il cellulare dell'amministratore come mittente WhatsApp ------------------

    async def senders(self) -> dict[str, dict]:
        """Mittenti WhatsApp dell'account, per numero (solo cifre)."""
        out, url, params = {}, f"{self.messaging_url}/v2/Channels/Senders", {"Channel": "whatsapp", "PageSize": "100"}
        for _ in range(20):  # al massimo 2000 mittenti
            data = await self.request("GET", url, params=params)
            for s in data.get("senders") or []:
                out[digits(s.get("sender_id"))] = s
            url = (data.get("meta") or {}).get("next_page_url")
            if not url:
                break
            params = None
        return out

    async def create_sender(self, numero: str, nome: str, method: str, webhook: str, status_webhook: str) -> dict:
        configuration = {"verification_method": method}
        if self.config().get("waba_id"):
            configuration["waba_id"] = self.config()["waba_id"]
        return await self.request("POST", f"{self.messaging_url}/v2/Channels/Senders", payload={
            "sender_id": f"whatsapp:+{numero}", "configuration": configuration, "profile": {"name": nome},
            "webhook": {"callback_url": webhook, "callback_method": "POST", "status_callback_url": status_webhook}})

    async def verify_sender(self, sid: str, code: str, method: str) -> dict:
        return await self.request("POST", f"{self.messaging_url}/v2/Channels/Senders/{sid}", payload={
            "configuration": {"verification_code": code, "verification_method": method}})

    async def sender(self, sid: str) -> dict:
        return await self.request("GET", f"{self.messaging_url}/v2/Channels/Senders/{sid}")

    async def delete_sender(self, sid: str) -> None:
        try:
            await self.request("DELETE", f"{self.messaging_url}/v2/Channels/Senders/{sid}")
        except TwilioError as e:
            if e.status != 404:
                raise


def public_urls(request: web.Request) -> list[str]:
    """Gli URL con cui Twilio può aver chiamato (la firma li comprende): quello pubblico e quello visto da Traefik."""
    urls = []
    if host := os.getenv("PUBLIC_HOST"):
        urls.append(f"https://{host}{request.path_qs}")
    proto = request.headers.get("X-Forwarded-Proto") or request.scheme
    urls.append(f"{proto}://{request.headers.get('X-Forwarded-Host') or request.host}{request.path_qs}")
    return list(dict.fromkeys(urls))


class WhatsAppTwilio:
    """Webhook e client, con la stessa interfaccia di WhatsAppCloud (status, run, send, close, line_ready).

    `config()`: account_sid, auth_token, waba_id, phone_number_ids (linee, solo cifre), common (linea comune),
    sandbox (parola della Sandbox, vuota se non la si usa)."""

    def __init__(self, on_message, config, *, port: int = 8082, client: TwilioClient | None = None, on_check=None):
        self.on_message = on_message
        self.config = config
        self.port = port
        self.client = client or TwilioClient(config)
        self.on_check = on_check  # dopo ogni verifica (es. registrazioni dei cellulari diventate attive)
        self.status = {"state": "connecting", "qr": None, "me": None, "provider": "twilio", "error": None}
        self.lines: dict[str, dict] = {}
        self._runner: web.AppRunner | None = None
        self._wake = asyncio.Event()
        self._tasks: set[asyncio.Task] = set()

    def config_errors(self) -> list[str]:
        c = self.config()
        return [f"{label} mancante" for label, key in (("Account SID", "account_sid"), ("Auth Token", "auth_token"),
                                                       ("Numero WhatsApp", "phone_number_ids")) if not c.get(key)]

    def changed(self) -> None:
        self._wake.set()

    def line_ready(self, line: str) -> bool:
        return self.lines.get(line, {}).get("state") == "open"

    # --- Webhook ---------------------------------------------------------------

    def build_app(self) -> web.Application:
        app = web.Application(client_max_size=MAX_BODY_BYTES)
        app.router.add_post(PATH, self.handle_message)
        app.router.add_post(STATUS_PATH, self.handle_status)
        app.router.add_get("/healthz", self.healthz)
        return app

    async def healthz(self, _request: web.Request) -> web.Response:
        return web.Response(text="ok")

    async def _signed_form(self, request: web.Request):
        form = await request.post()
        params = [(k, v) for k, v in form.items() if isinstance(v, str)]
        if not verify_signature(self.config().get("auth_token") or "", public_urls(request), params,
                                request.headers.get("X-Twilio-Signature")):
            log.warning("Richiesta a %s con firma Twilio non valida: scartata. L'URL configurato su Twilio deve "
                        "essere esattamente uno di %s", request.path, public_urls(request))
            raise web.HTTPForbidden(text="Firma non valida")
        return form

    async def handle_message(self, request: web.Request) -> web.Response:
        form = await self._signed_form(request)
        if form.get("MessageStatus") and form.get("MessageStatus") != "received":
            return await self._status(form)  # callback di stato mandata all'URL dei messaggi
        event = parse_message(form)
        if event is not None:
            if event["phone_number_id"] not in self.config().get("phone_number_ids", ()):
                log.warning("Messaggio Twilio per il numero %s, che non è una nostra linea: ignorato",
                            event["phone_number_id"])
            else:
                # Twilio non ripete i messaggi e aspetta al massimo 15 secondi: si risponde subito
                task = asyncio.create_task(self._dispatch(event))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        return web.Response(text="<?xml version=\"1.0\" encoding=\"UTF-8\"?><Response></Response>",
                            content_type="text/xml")

    async def _dispatch(self, event: dict):
        try:
            await self.on_message(event)
        except Exception:  # noqa: BLE001
            log.exception("Messaggio WhatsApp %s (Twilio) non elaborato", event.get("id"))

    async def handle_status(self, request: web.Request) -> web.Response:
        return await self._status(await self._signed_form(request))

    async def _status(self, form) -> web.Response:
        status = form.get("MessageStatus")
        if status in ("failed", "undelivered"):
            log.error("Messaggio WhatsApp %s non consegnato a %s: %s", form.get("MessageSid"), digits(form.get("To")),
                      describe(form.get("ErrorCode"), form.get("ErrorMessage")))
        else:
            log.debug("Messaggio %s: %s", form.get("MessageSid"), status)
        return web.Response(status=204)

    # --- REST ------------------------------------------------------------------

    def status_callback(self) -> str:
        host = os.getenv("PUBLIC_HOST")
        return f"https://{host}{STATUS_PATH}" if host else ""

    async def send(self, to: str, text: str, line: str) -> None:
        await self.client.send(line, to, text, self.status_callback())

    async def mark_read(self, message_id: str, line: str, typing: bool = True) -> None:
        """Twilio non offre le spunte blu sui messaggi ricevuti: niente da fare."""

    async def check(self) -> None:
        c = self.config()
        errors = self.config_errors()
        ids = sorted(c.get("phone_number_ids") or [])
        warnings = []
        try:
            account = await self.client.account() if not errors else {}
        except TwilioError as e:
            account, errors = {}, errors + [f"Account Twilio: {e}"]
        if account and account.get("status") != "active":
            errors.append(f"account Twilio {account.get('status')}")
        if account.get("type") == "Trial":
            warnings.append("account Twilio di prova: si può scrivere solo ai numeri verificati")
        senders: dict | None = None
        if account and ids != [SANDBOX_NUMBER]:
            try:
                senders = await self.client.senders()
            except TwilioError as e:
                warnings.append(f"elenco dei mittenti non disponibile ({e})")
        lines = {}
        for line in ids:
            info = {"state": "open" if account and account.get("status") == "active" else "error",
                    "me": f"+{line}", "error": None, "verified_name": None}
            if info["state"] == "error":
                info["error"] = "; ".join(errors) or "account non verificato"
            elif line == c.get("common") and c.get("sandbox"):
                info["verified_name"] = "Twilio Sandbox"
            elif senders is not None and line in senders:
                s = senders[line]
                info["verified_name"] = (s.get("profile") or {}).get("name")
                if s.get("status") not in SENDER_OK:
                    info.update(state="error", error=f"mittente Twilio nello stato {s.get('status')}")
            elif senders is not None:
                warnings.append(f"+{line} non risulta tra i mittenti WhatsApp dell'account")
            before = self.lines.get(line, {}).get("state")
            if before != info["state"]:
                (log.info if info["state"] == "open" else log.error)(
                    "WhatsApp (Twilio) +%s: %s", line, "pronto" if info["state"] == "open" else info["error"])
            lines[line] = info
        self.lines = lines
        ready = [v for v in lines.values() if v["state"] == "open"]
        first = ready[0] if ready else {}
        problems = errors + [f"+{k}: {v['error']}" for k, v in lines.items() if v["state"] == "error"] + warnings
        self.status = {"state": "open" if ready else "error", "qr": None, "provider": "twilio",
                       "error": "; ".join(dict.fromkeys(problems)) or None, "me": first.get("me"),
                       "verified_name": first.get("verified_name"), "lines": lines,
                       "trial": account.get("type") == "Trial"}
        if self.on_check is not None and account:
            try:
                await self.on_check(self.client)
            except Exception:  # noqa: BLE001
                log.exception("Controllo delle registrazioni dei cellulari non riuscito")

    # --- Ciclo di vita ---------------------------------------------------------

    async def run(self) -> None:
        self._runner = web.AppRunner(self.build_app(), access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, "0.0.0.0", self.port).start()
        log.info("Webhook WhatsApp (Twilio) in ascolto su :%s%s", self.port, PATH)
        while True:
            self._wake.clear()
            await self.check()
            ok = self.lines and all(v["state"] == "open" for v in self.lines.values())
            try:
                await asyncio.wait_for(self._wake.wait(), CHECK_INTERVAL if ok else RETRY_INTERVAL)
            except asyncio.TimeoutError:
                pass

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        await self.client.close()
