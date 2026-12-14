"""Bot WhatsApp: riceve i messaggi, li mette in coda e consegna le risposte del core.

Il collegamento è dell'admin (impostazioni di sistema nel database), due fornitori:
- "cloud":   WhatsApp Business Platform, la Cloud API ufficiale di Meta (whatsapp_cloud.py): webhook
             HTTPS pubblicato da Traefik su https://PUBLIC_HOST/whatsapp/webhook. Vedi docs/WHATSAPP.md.
- "twilio":  API ufficiali tramite Twilio (whatsapp_twilio.py): webhook https://PUBLIC_HOST/whatsapp/twilio.
             Il cellulare di un amministratore può diventare la sua linea (twilio_cellulare.py). Vedi docs/TWILIO.md.
- "baileys": ponte non ufficiale whatsapp-bridge/bridge.js via whatsapp.py, collegato con il QR come
             dispositivo di un numero esistente (una sola linea, comune a tutti).

Chi scrive "ATTIVA <codice>" (link wa.me del pannello dell'amministratore) viene aggiunto ai suoi "Numeri a cui
rispondere": l'amministratore non deve copiare a mano i numeri dei condomini.

Ogni amministratore decide solo se usarlo e a quali numeri rispondere. Di chi è un messaggio lo dicono
la linea a cui è arrivato e il numero di chi scrive (tenants.Registry.whatsapp_route).

Il bot invia solo risposte di servizio (a un messaggio del condomino). Opt-in e opt-out
(STOP/AVVIA) sono gestiti da whatsapp_consent.py.

Numero in coesistenza con l'app WhatsApp Business dell'amministratore (collegato da lui con Embedded Signup,
whatsapp_onboarding.py): quando l'amministratore scrive dal telefono a un condomino, il bot si mette in pausa
con quel condomino (tenants.pause) finché lui non lo riattiva dal pannello. I messaggi di entrambi, in pausa,
vanno comunque in coda con mode "record"/"echo": il core li archivia senza rispondere.

Baileys non ripropone un messaggio già ricevuto, quindi la pubblicazione in coda viene ritentata
finché NATS non risponde (Channel.submit_until_done); la Cloud API invece ripete la notifica se il
webhook non risponde 200, quindi basta un tentativo. L'id "whatsapp:<jid>:<id del messaggio>" è
stabile: se lo stesso messaggio arriva due volte, JetStream scarta il doppione.
"""
import asyncio
import logging
import os
import re
import time

from condominio import PROJECT_DIR
from condominio.config import setup_logging

setup_logging()

from condominio.bus import Bus, Inbound, Outbound, make_reply_to  # noqa: E402
from condominio.channel import Channel, NotReady, PermanentDeliveryError, run_channel  # noqa: E402
from condominio import tenants  # noqa: E402
from condominio.tenants import Registry  # noqa: E402
from condominio.whatsapp_consent import ConsentPolicy, ConsentStore  # noqa: E402

log = logging.getLogger("condominio.whatsapp")

BRIDGE_DIR = os.path.join(PROJECT_DIR, "whatsapp-bridge")
WHATSAPP_AUTH_DIR = os.path.abspath(os.getenv("WHATSAPP_AUTH_DIR", os.path.join(BRIDGE_DIR, "auth")))
WHATSAPP_DATA_DIR = os.path.abspath(os.getenv("WHATSAPP_DATA_DIR", WHATSAPP_AUTH_DIR))

MSG_TEXT_ONLY = "Posso leggere solo messaggi di testo: scrivi la tua domanda, per favore."
ACTIVATION = re.compile(r"\s*\*?attiva\*?\s+([A-Za-z0-9]{6})\s*[.!]?\s*", re.I)
ACTIVATION_TRIES = 5          # codici sbagliati per numero...
ACTIVATION_WINDOW = 3600      # ...in un'ora
MSG_ACTIVATED = ("Fatto! Da ora l'assistente di {nome} risponde ai tuoi messaggi su questo numero. "
                 "Scrivi pure la tua domanda.")
MSG_ALREADY_ACTIVE = "Il tuo numero è già attivo: scrivi pure la tua domanda."
MSG_ACTIVATED_OFF = ("Il tuo numero è registrato. L'assistente di {nome} non è ancora attivo su WhatsApp: "
                     "ti risponderà appena lo sarà.")
MSG_BAD_CODE = "Codice non valido: controlla il link che ti ha mandato l'amministratore."
MSG_TOO_MANY = "Troppi codici sbagliati: riprova più tardi."
MSG_WRONG_LINE = "Questo codice va inviato a un altro numero: usa il link che ti ha mandato l'amministratore."
MSG_TAKEN = ("Il tuo numero risulta già associato a un altro amministratore: chiedi al tuo amministratore di "
             "aggiungerlo a mano.")


def chat_key(jid: str) -> str:
    """Id della conversazione (e della sessione Pi): prefisso per non sovrapporsi agli id di Telegram."""
    return "wa-" + re.sub(r"[^0-9A-Za-z_.-]", "_", jid.split("@")[0])


def consent_key(user_id: int, sender: str) -> str:
    return f"{user_id}:{sender}"


def to_inbound(event: dict, registry: Registry) -> Inbound:
    jid, sender = event["jid"], event.get("sender") or ""
    tenant, allowed = registry.whatsapp_route(sender, event.get("phone_number_id"))
    return Inbound(
        id=f"whatsapp:{jid}:{event['id']}",
        reply_to=make_reply_to("whatsapp", jid),
        chat_id=chat_key(jid),
        # Il testo dei non autorizzati non entra in coda: potrebbero essere i contatti personali del numero
        text=event["text"] if allowed else None,
        sender=sender,
        sender_name=event.get("name"),
        user_id=tenant.id if tenant else 0,
        allowed=allowed,
    )


def to_whatsapp_markdown(text: str) -> str:
    """Il modello scrive in Markdown; il grassetto di WhatsApp usa un solo asterisco."""
    return re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)


def make_cloud(on_message, registry: Registry, on_echo=None):
    from condominio.whatsapp_cloud import WhatsAppCloud
    from condominio.whatsapp_onboarding import Onboarding

    def config() -> dict:
        get = registry.system.get
        return {"access_token": get("WHATSAPP_ACCESS_TOKEN"), "app_secret": get("WHATSAPP_APP_SECRET"),
                "verify_token": get("WHATSAPP_VERIFY_TOKEN"), "api_version": get("WHATSAPP_API_VERSION"),
                "phone_number_ids": registry.whatsapp_lines(), "tokens": registry.whatsapp_tokens(),
                "meta_app_id": get("META_APP_ID"), "meta_config_id": get("META_ES_CONFIG_ID")}

    cloud = WhatsAppCloud(on_message, config, port=int(os.getenv("WHATSAPP_WEBHOOK_PORT", "8082")), on_echo=on_echo)
    cloud.routes = Onboarding(registry, config, on_linked=cloud.changed).routes
    return cloud


def twilio_config(registry: Registry) -> dict:
    from condominio.whatsapp_twilio import sandbox_keyword
    get = registry.system.get
    return {"account_sid": get("TWILIO_ACCOUNT_SID"), "auth_token": get("TWILIO_AUTH_TOKEN"),
            "waba_id": get("TWILIO_WABA_ID"), "phone_number_ids": registry.whatsapp_lines(),
            "common": registry.whatsapp_common(), "sandbox": sandbox_keyword(get("TWILIO_SANDBOX_KEYWORD"))}


def make_twilio(on_message, registry: Registry):
    from condominio import twilio_cellulare
    from condominio.whatsapp_twilio import WhatsAppTwilio

    async def on_check(client):
        if registry.pool is not None:
            await twilio_cellulare.refresh_all(registry.pool, client)
            await registry.refresh()

    return WhatsAppTwilio(on_message, lambda: twilio_config(registry),
                          port=int(os.getenv("WHATSAPP_WEBHOOK_PORT", "8082")), on_check=on_check)


def make_baileys(on_message, bridge_dir: str = BRIDGE_DIR, auth_dir: str = WHATSAPP_AUTH_DIR):
    from condominio.whatsapp import WhatsAppBridge
    return WhatsAppBridge(bridge_dir, auth_dir, on_message)


class WhatsAppChannel(Channel):
    source = "whatsapp"

    def __init__(self, bus: Bus, registry: Registry, consent: ConsentPolicy):
        super().__init__(bus, registry)
        self.consent = consent
        self.bridge = None           # None = WhatsApp spento
        self.provider = ""
        self._bridge_task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._tasks: set[asyncio.Task] = set()
        self._bad_codes: dict[str, list[float]] = {}

    @property
    def multi_line(self) -> bool:
        """Fornitore con più linee, ognuna con il suo stato (Cloud API, Twilio)."""
        return self.provider in ("cloud", "twilio")

    def status(self) -> dict:
        if self.bridge is None:
            return {"state": "disabled"}
        return {"provider": self.provider, **self.bridge.status, "optin": self.consent.mode}

    def ready(self) -> bool:
        # Con più numeri si guarda quello di ogni risposta (deliver); qui basta che WhatsApp sia acceso
        return self.bridge is not None and (self.multi_line or self.bridge.status["state"] == "open")

    # --- Impostazioni -----------------------------------------------------------------

    def wanted(self) -> str:
        system = self.registry.system
        return system.get("WHATSAPP_PROVIDER") or "cloud" if self.registry.system_flag("WHATSAPP_ENABLED") else ""

    async def sync(self):
        """Accende, spegne o cambia il collegamento secondo le impostazioni di adesso."""
        get = self.registry.system.get
        self.consent.configure(get("WHATSAPP_OPTIN") or "notice", get("WHATSAPP_OPTIN_NOTICE"), get("WHATSAPP_OPTIN_REQUEST"))
        wanted = self.wanted()
        if wanted == self.provider:
            if self.multi_line:
                self.bridge.changed()
            return
        await self._close_bridge()
        if wanted:
            log.info("Collegamento WhatsApp: %s", wanted)
            self.provider = wanted
            if wanted == "cloud":
                self.bridge = make_cloud(self.on_bridge_message, self.registry, self.on_echo)
            elif wanted == "twilio":
                self.bridge = make_twilio(self.on_bridge_message, self.registry)
            else:
                self.bridge = make_baileys(self.on_bridge_message)
            self._bridge_task = asyncio.create_task(self.bridge.run())
            self._bridge_task.add_done_callback(self._bridge_ended)

    def _bridge_ended(self, task: asyncio.Task):
        if not task.cancelled() and task.exception():
            log.error("Collegamento WhatsApp interrotto: riavvio del servizio", exc_info=task.exception())
            self._stop.set()  # il container riparte

    async def _close_bridge(self):
        if self.bridge is None:
            return
        self._bridge_task.cancel()
        await asyncio.gather(self._bridge_task, return_exceptions=True)
        await self.bridge.close()
        self.bridge, self.provider = None, ""

    def line(self, user_id: int | None) -> str:
        """Linea da cui rispondere per l'amministratore: Phone Number ID o numero Twilio (vuoto con il QR)."""
        return self.registry.whatsapp_line(self.registry.get(user_id)) if self.multi_line else ""

    def _background(self, coro):
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _reply_now(self, jid: str, text: str, line: str):
        """Messaggio fisso (consenso, STOP...) inviato subito, senza passare dal core."""
        try:
            await self.bridge.send(jid, text, line)
        except Exception as e:  # noqa: BLE001
            log.warning("Messaggio a %s non inviato: %s", jid, e)

    async def _mark_read(self, message_id: str, line: str):
        try:
            await self.bridge.mark_read(message_id, line, typing=True)
        except Exception as e:  # noqa: BLE001 - solo cortesia
            log.debug("Conferma di lettura non inviata: %s", e)

    async def on_echo(self, echo: dict):
        """Messaggio scritto dall'amministratore con l'app WhatsApp Business: il bot si mette in pausa con
        quel condomino e il messaggio va nell'archivio. Le chat personali (numeri non autorizzati) si ignorano."""
        numero = echo["to"]
        tenant, allowed = self.registry.whatsapp_route(numero, echo.get("phone_number_id"))
        if tenant is None or not allowed or not self.registry.whatsapp_tenant(echo.get("phone_number_id")):
            return
        if not self.registry.is_paused(tenant.id, numero):
            async with self.registry.pool.acquire() as conn:
                await tenants.pause(conn, tenant.id, numero)
            self.registry.paused.add((tenant.id, numero))  # subito, senza attendere la notifica del database
            log.info("Bot in pausa con %s: ha risposto l'amministratore %s dal telefono", numero, tenant.id)
        if echo.get("text"):
            await self.submit(Inbound(
                id=f"whatsapp:{numero}:{echo['id']}", reply_to=make_reply_to("whatsapp", numero),
                chat_id=chat_key(numero), text=echo["text"], sender=numero, user_id=tenant.id, mode="echo"))

    async def activate(self, event: dict, code: str):
        """"ATTIVA <codice>": il numero di chi scrive va tra quelli a cui l'amministratore risponde."""
        sender, line = event.get("sender") or "", event.get("phone_number_id") or ""
        now = time.monotonic()
        tries = [t for t in self._bad_codes.get(sender, []) if now - t < ACTIVATION_WINDOW]
        self._bad_codes[sender] = tries
        if len(tries) >= ACTIVATION_TRIES:
            await self._reply_now(event["jid"], MSG_TOO_MANY, line)
            return
        user_id = None
        if self.registry.pool is not None:
            async with self.registry.pool.acquire() as conn:
                user_id = await tenants.activation_owner(conn, code)
        tenant = self.registry.get(user_id) if user_id else None
        if tenant is None:
            tries.append(now)
            log.warning("Codice di attivazione errato da %s", sender)
            await self._reply_now(event["jid"], MSG_BAD_CODE, line)
            return
        if self.multi_line and line != self.registry.whatsapp_line(tenant):
            await self._reply_now(event["jid"], MSG_WRONG_LINE, line)
            return
        nome = tenant.nome or "dell'amministratore"
        try:
            async with self.registry.pool.acquire() as conn:
                added = await tenants.add_sender(conn, tenant.id, sender)
        except tenants.Conflitto:
            log.warning("Attivazione di %s per l'amministratore %s: numero già di un altro", sender, tenant.id)
            await self._reply_now(event["jid"], MSG_TAKEN, line)
            return
        await self.registry.refresh()  # subito: il prossimo messaggio va già all'amministratore
        log.info("Numero %s attivato con il codice dell'amministratore %s", sender, tenant.id)
        if not tenant.flag("WHATSAPP_ENABLED"):
            text = MSG_ACTIVATED_OFF.format(nome=nome)
        else:
            text = MSG_ACTIVATED.format(nome=nome) if added else MSG_ALREADY_ACTIVE
        await self._reply_now(event["jid"], text, line)

    async def on_bridge_message(self, event: dict):
        line = event.get("phone_number_id") or ""
        if event.get("text") and (m := ACTIVATION.fullmatch(event["text"])):
            await self.activate(event, m.group(1).upper())
            return
        inbound = to_inbound(event, self.registry)
        if inbound.allowed and self.registry.is_paused(inbound.user_id, inbound.sender):
            # Risponde l'amministratore: niente consenso, spunte né risposte; il testo va solo nell'archivio
            if inbound.text:
                inbound.mode = "record"
                await self.submit(inbound)
            return
        if not inbound.allowed:
            log.warning("Messaggio da numero non autorizzato: %s", inbound.sender)
        else:
            decision = self.consent.decide(consent_key(inbound.user_id, inbound.sender), inbound.text)
            if decision.reply:
                await self._reply_now(event["jid"], decision.reply, line)
            if not decision.forward:
                return  # il testo non entra in coda: né nel database né nel modello
        if inbound.allowed and not inbound.text:
            if event.get("type"):  # Cloud API: foto, vocali, posizione...
                await self._reply_now(event["jid"], MSG_TEXT_ONLY, line)
            return
        if inbound.allowed and self.registry.system_flag("WHATSAPP_TYPING_INDICATOR") and self.provider == "cloud":
            self._background(self._mark_read(event["id"], line))
        if self.provider == "cloud":
            # Se NATS non risponde l'eccezione arriva al webhook (503) e Meta ripete la notifica
            await self.submit(inbound)
        else:
            await self.submit_until_done(inbound, self._stop)

    def adopt_legacy_consents(self):
        """Consensi precedenti al multi-amministratore: passano a chi l'admin ha indicato."""
        if self.registry.legacy_owner is not None:
            self.consent.store.adopt(self.registry.legacy_owner)

    async def run(self, stop: asyncio.Event):
        self._stop = stop
        self.adopt_legacy_consents()
        await self.sync()
        self.registry.on_change += [self.adopt_legacy_consents, self.sync]
        try:
            await stop.wait()
        finally:
            await self._close_bridge()

    async def deliver(self, out: Outbound):
        tenant = self.registry.get(out.user_id)
        if tenant is None or not tenant.flag("WHATSAPP_ENABLED"):
            raise PermanentDeliveryError("WhatsApp spento per questo amministratore")
        if self.consent.stopped(consent_key(tenant.id, out.address.split("@")[0])):
            raise PermanentDeliveryError("l'utente ha scritto STOP")
        if self.registry.is_paused(tenant.id, out.address.split("@")[0]):
            raise PermanentDeliveryError("bot in pausa: risponde l'amministratore dal telefono")
        line = self.line(tenant.id)
        if self.multi_line and not self.bridge.line_ready(line):
            raise NotReady(f"numero WhatsApp {line or '(non impostato)'} non pronto")
        try:
            await self.bridge.send(out.address, to_whatsapp_markdown(out.text), line)
        except Exception as e:
            if getattr(e, "permanent", False):
                raise PermanentDeliveryError(str(e)) from e
            raise

    async def on_event(self, event: dict):
        number = event.get("reply_to", "").partition(":")[2].split("@")[0]
        if self.registry.is_paused(event.get("user_id"), number):
            return
        if event.get("type") == "wait" and event.get("text") and self.ready():
            try:
                await self.bridge.send(event["reply_to"].partition(":")[2], event["text"], self.line(event.get("user_id")))
            except Exception as e:  # noqa: BLE001 - solo un avviso
                log.warning("Avviso di attesa non inviato: %s", e)


KEYS = {"WHATSAPP_ENABLED", "WHATSAPP_ALLOWED_SENDERS", "WHATSAPP_PROVIDER", "WHATSAPP_ACCESS_TOKEN",
        "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_API_VERSION",
        "WHATSAPP_TYPING_INDICATOR", "WHATSAPP_OPTIN", "WHATSAPP_OPTIN_NOTICE", "WHATSAPP_OPTIN_REQUEST",
        "META_APP_ID", "META_ES_CONFIG_ID", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_WHATSAPP_NUMBER",
        "TWILIO_SANDBOX_KEYWORD", "TWILIO_WABA_ID"}


def main():
    consent = ConsentPolicy(ConsentStore(os.path.join(WHATSAPP_DATA_DIR, "whatsapp-consent.json")))
    asyncio.run(run_channel(WhatsAppChannel(Bus("whatsapp"), Registry(KEYS), consent)))


if __name__ == "__main__":
    main()
