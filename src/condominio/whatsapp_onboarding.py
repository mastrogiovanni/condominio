"""Collegamento del WhatsApp Business di un amministratore con Embedded Signup (Tech Provider).

L'amministratore apre dal suo pannello un link monouso (tenants.create_link) che porta a
https://PUBLIC_HOST/whatsapp/collega, servita dal bot WhatsApp sullo stesso server del webhook. La pagina
avvia Embedded Signup di Meta (JavaScript SDK): l'amministratore accede con Facebook, sceglie il suo
portfolio e collega il numero, anche quello già usato nell'app WhatsApp Business del telefono
(coesistenza: inquadra il codice nell'app e accetta di condividere le chat).

Alla fine la pagina manda al server il codice e gli ID ricevuti; il server, da server a server:
1. scambia il codice con il token dell'integrazione (GET /oauth/access_token, con l'App Secret). Il codice
   dato da FB.login è legato al redirect_uri che l'SDK ha messo nel dialogo OAuth (un indirizzo
   staticxx.facebook.com/x/connect/xd_arbiter/... con parti variabili): la pagina lo legge dall'URL della
   finestra che l'SDK apre e lo manda identico; se Meta lo rifiuta si riprova senza, come da documentazione. Se la
   pagina non ha ricevuto da Meta l'ID dell'account WhatsApp (il messaggio della finestra di Meta a volte
   non arriva), lo ricava dai permessi concessi al token (GET /debug_token, granular_scopes);
2. legge il numero (ID, numero visualizzato, se è anche nell'app: is_on_biz_app);
3. iscrive l'app all'account WhatsApp del cliente, con il webhook di questo server
   (POST /<waba>/subscribed_apps con override_callback_uri: un'app Meta serve più installazioni);
4. un numero nuovo va registrato sulla Cloud API (POST /<numero>/register con un PIN); uno in
   coesistenza no, è già registrato;
5. salva il numero come linea riservata dell'amministratore, con il suo token (tenants.set_line);
6. in coesistenza chiede subito la sincronizzazione di rubrica e cronologia (POST /<numero>/smb_app_data):
   Meta concede 24 ore, poi l'amministratore dovrebbe ripetere il collegamento.

Documentazione: https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/
"""
import html
import json
import logging
import secrets
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from condominio import tenants

log = logging.getLogger("condominio.whatsapp")

PATH = "/whatsapp/collega"
GRAPH_URL = "https://graph.facebook.com"
DEFAULT_API_VERSION = "v24.0"
COEXISTENCE_EVENT = "FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING"


class OnboardingError(Exception):
    """Errore da mostrare all'amministratore (in italiano, senza segreti)."""


def _graph_error(data: dict, status: int) -> str:
    err = (data or {}).get("error") or {}
    details = (err.get("error_data") or {}).get("details")
    message = err.get("error_user_msg") or err.get("message") or f"HTTP {status}"
    return f"{message}: {details}" if details else message


class Onboarding:
    """Pagina e API del collegamento. `config()` come per WhatsAppCloud, più meta_app_id e meta_config_id."""

    def __init__(self, registry, config, *, graph_url: str = GRAPH_URL, on_linked=None):
        self.registry = registry
        self.config = config
        self.graph_url = graph_url.rstrip("/")
        self.on_linked = on_linked
        self._session: aiohttp.ClientSession | None = None

    def routes(self, app: web.Application) -> None:
        app.router.add_get(PATH, self.page)
        app.router.add_post(PATH, self.finish)
        app.on_cleanup.append(lambda _app: self.close())

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    def missing(self) -> list[str]:
        c = self.config()
        return [label for label, key in (("App ID Meta", "meta_app_id"), ("ID configurazione Embedded Signup",
                                                                          "meta_config_id"),
                                         ("App Secret", "app_secret"), ("Verify token", "verify_token"))
                if not c.get(key)]

    # --- Graph API ----------------------------------------------------------------------

    def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        return self._session

    async def _graph(self, method: str, path: str, *, token: str | None = None, params: dict | None = None,
                     payload: dict | None = None) -> dict:
        version = self.config().get("api_version") or DEFAULT_API_VERSION
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with self._http().request(method, f"{self.graph_url}/{version}/{path}", params=params,
                                            json=payload, headers=headers) as resp:
                try:
                    data = await resp.json(content_type=None)
                except (json.JSONDecodeError, aiohttp.ContentTypeError):
                    data = {}
                if resp.status >= 400 or "error" in (data or {}):
                    raise OnboardingError(_graph_error(data, resp.status))
                return data or {}
        except aiohttp.ClientError as e:
            raise OnboardingError(f"Meta non raggiungibile: {e}") from e

    async def _waba_from_token(self, token: str) -> str:
        """L'account WhatsApp a cui l'amministratore ha dato accesso al token, dai permessi concessi."""
        c = self.config()
        data = (await self._graph("GET", "debug_token", params={
            "input_token": token, "access_token": f"{c['meta_app_id']}|{c['app_secret']}"})).get("data") or {}
        ids = []
        for scope in data.get("granular_scopes") or []:
            if scope.get("scope") in ("whatsapp_business_management", "whatsapp_business_messaging"):
                ids += [str(i) for i in scope.get("target_ids") or [] if str(i) not in ids]
        if not ids:
            log.error("Account WhatsApp non ricavabile dal token: %s", data.get("granular_scopes"))
            raise OnboardingError("Meta non ha condiviso nessun account WhatsApp: la procedura si è chiusa prima "
                                  "della scelta del numero. Contatta l'assistenza.")
        if len(ids) != 1:
            log.error("Account WhatsApp non ricavabile dal token: %s", data.get("granular_scopes"))
            raise OnboardingError("Non riesco a capire quale account WhatsApp hai collegato "
                                  f"(ne risultano {len(ids)}): riprova scegliendone uno solo.")
        return ids[0]

    async def _exchange(self, code: str, redirect_uri: str) -> dict:
        """Codice -> token. Prima con il redirect_uri del dialogo (byte per byte), poi senza."""
        c = self.config()
        params = {"client_id": c["meta_app_id"], "client_secret": c["app_secret"], "code": code}
        if redirect_uri:
            try:
                return await self._graph("GET", "oauth/access_token", params={**params, "redirect_uri": redirect_uri})
            except OnboardingError as e:
                log.warning("Scambio del codice con redirect_uri %s rifiutato (%s): riprovo senza", redirect_uri, e)
        return await self._graph("GET", "oauth/access_token", params=params)

    async def onboard(self, user_id: int, code: str, waba_id: str, phone_number_id: str, event: str,
                      host: str, redirect_uri: str = "") -> dict:
        """I passi dopo Embedded Signup (vedi la docstring del modulo). Restituisce il riepilogo."""
        c = self.config()
        data = await self._exchange(code, redirect_uri)
        token = data.get("access_token")
        if not token:
            raise OnboardingError("Meta non ha restituito il token dell'integrazione")
        if not waba_id:  # la pagina non ha ricevuto i dati della sessione: li chiediamo al token
            waba_id = await self._waba_from_token(token)
        if not phone_number_id:  # in coesistenza Embedded Signup può dare solo l'account
            numbers = (await self._graph("GET", f"{waba_id}/phone_numbers", token=token,
                                         params={"fields": "id"})).get("data") or []
            if len(numbers) != 1:
                raise OnboardingError("Non riesco a capire quale numero hai collegato: nell'account ce ne sono "
                                      f"{len(numbers)}. Contatta l'assistenza.")
            phone_number_id = str(numbers[0]["id"])
        info = await self._graph("GET", phone_number_id, token=token, params={
            "fields": "display_phone_number,verified_name,is_on_biz_app,platform_type"})
        coexistence = event == COEXISTENCE_EVENT or bool(info.get("is_on_biz_app"))

        subscribe = {"override_callback_uri": f"https://{host}/whatsapp/webhook", "verify_token": c["verify_token"]}
        await self._graph("POST", f"{waba_id}/subscribed_apps", token=token, payload=subscribe)
        if not coexistence and info.get("platform_type") != "CLOUD_API":
            await self._graph("POST", f"{phone_number_id}/register", token=token, payload={
                "messaging_product": "whatsapp", "pin": f"{secrets.randbelow(10 ** 6):06d}"})

        async with self.registry.pool.acquire() as conn:
            await tenants.set_line(conn, user_id, phone_number_id, waba_id=waba_id, access_token=token,
                                   coexistence=coexistence, numero=info.get("display_phone_number"))
        log.info("WhatsApp collegato dall'amministratore %s: %s (%s)%s", user_id, info.get("display_phone_number"),
                 info.get("verified_name"), " in coesistenza con l'app" if coexistence else "")
        if self.on_linked is not None:
            await self.registry.refresh()
            self.on_linked()

        sync_errors = []
        if coexistence:
            for sync_type in ("smb_app_state_sync", "history"):
                try:
                    await self._graph("POST", f"{phone_number_id}/smb_app_data", token=token,
                                      payload={"messaging_product": "whatsapp", "sync_type": sync_type})
                except OnboardingError as e:
                    log.error("Sincronizzazione %s del numero %s non avviata: %s", sync_type, phone_number_id, e)
                    sync_errors.append(str(e))
        return {"numero": info.get("display_phone_number"), "nome": info.get("verified_name"),
                "coesistenza": coexistence, "errori_sincronizzazione": sync_errors}

    # --- Pagina -------------------------------------------------------------------------

    async def _owner(self, token: str, *, consume: bool = False) -> int | None:
        async with self.registry.pool.acquire() as conn:
            return await tenants.link_owner(conn, token, consume=consume)

    async def page(self, request: web.Request) -> web.Response:
        if self.registry.pool is None or not await self._owner(request.query.get("t", "")):
            return _page("Link non valido", "<p>Il link è scaduto o è già stato usato. Generane uno nuovo dal "
                                            "pannello dell'amministratore (WhatsApp Business).</p>", status=403)
        missing = self.missing()
        if missing:
            return _page("Collegamento non disponibile", "<p>Il collegamento non è ancora configurato da chi "
                         f"amministra il sistema (manca: {html.escape(', '.join(missing))}).</p>", status=503)
        c = self.config()
        settings = {"appId": c["meta_app_id"], "configId": c["meta_config_id"],
                    "version": c.get("api_version") or DEFAULT_API_VERSION, "token": request.query["t"]}
        return _page("Collega WhatsApp Business", BODY, settings=settings)

    async def finish(self, request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        if origin is not None and urlsplit(origin).netloc != request.host:
            raise web.HTTPForbidden(text="richiesta da un'altra origine")
        try:
            d = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise web.HTTPBadRequest(text="JSON non valido")
        if not isinstance(d, dict):
            raise web.HTTPBadRequest(text="JSON non valido")
        token, code = str(d.get("t") or ""), str(d.get("code") or "")
        waba_id, phone_number_id = str(d.get("waba_id") or ""), str(d.get("phone_number_id") or "")
        user_id = await self._owner(token)
        if user_id is None:
            return web.json_response({"error": "Link scaduto o già usato: generane uno nuovo dal pannello."},
                                     status=403)
        if not code or (waba_id and not waba_id.isdigit()) or (phone_number_id and not phone_number_id.isdigit()):
            return web.json_response({"error": "Collegamento incompleto: riprova."}, status=400)
        if self.missing():
            return web.json_response({"error": "Collegamento non configurato."}, status=503)
        redirect_uri = str(d.get("redirect_uri") or "")
        if redirect_uri and urlsplit(redirect_uri).scheme != "https":
            redirect_uri = ""
        log.info("Collegamento WhatsApp dell'amministratore %s: evento %s, redirect_uri del dialogo %s", user_id,
                 d.get("event") or "nessuno", redirect_uri or "non letto")
        if not waba_id:
            log.warning("Collegamento WhatsApp dell'amministratore %s senza i dati della sessione di Meta "
                        "(evento: %s): ricavo l'account dal token", user_id, d.get("event") or "nessuno")
        try:
            result = await self.onboard(user_id, code, waba_id, phone_number_id, str(d.get("event") or ""),
                                        request.host, redirect_uri)
        except tenants.Conflitto as e:
            return web.json_response({"error": str(e)}, status=409)
        except OnboardingError as e:
            log.error("Collegamento WhatsApp dell'amministratore %s non riuscito: %s", user_id, e)
            return web.json_response({"error": f"Meta ha risposto: {e}"}, status=502)
        await self._owner(token, consume=True)
        return web.json_response({"ok": True, **result})


def _page(title: str, body: str, *, settings: dict | None = None, status: int = 200) -> web.Response:
    data = html.escape(json.dumps(settings or {}), quote=True)
    script = '<script src="https://connect.facebook.net/it_IT/sdk.js" async defer crossorigin="anonymous"></script>' \
        if settings else ""
    page = PAGE.replace("{title}", html.escape(title)).replace("{body}", body).replace("{data}", data) \
        .replace("{sdk}", script)
    return web.Response(text=page, status=status, content_type="text/html", headers={
        "Cache-Control": "no-store", "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline' https://connect.facebook.net; "
                                   "frame-src https://*.facebook.com; connect-src 'self' https://*.facebook.com; "
                                   "img-src 'self' data: https:; style-src 'self' 'unsafe-inline'"})


PAGE = """<!DOCTYPE html>
<html lang="it">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Assistente H24</title>
<style>
  body { font: 16px/1.5 system-ui, sans-serif; background: #f4f6f8; color: #1d2329; margin: 0; }
  main { max-width: 640px; margin: 40px auto; background: #fff; border-radius: 12px; padding: 32px;
         box-shadow: 0 1px 4px rgba(0,0,0,.08); }
  h1 { font-size: 24px; margin-top: 0; }
  ol li { margin-bottom: 8px; }
  button { background: #1877f2; color: #fff; border: 0; border-radius: 6px; font-size: 16px; font-weight: 600;
           padding: 12px 24px; cursor: pointer; }
  button[disabled] { opacity: .5; cursor: default; }
  .msg { margin-top: 20px; padding: 12px 16px; border-radius: 8px; }
  .ok { background: #e7f6ec; } .err { background: #fdecea; } .wait { background: #eef3fb; }
  .note { color: #5f6b76; font-size: 14px; }
</style>
{sdk}
</head>
<body data-settings="{data}">
<main>
<h1>{title}</h1>
{body}
</main>
</body>
</html>
"""

BODY = """
<p>Collega il numero WhatsApp Business dello studio: l'assistente risponderà ai condomini da quel numero.
Puoi continuare a usare l'app WhatsApp Business sul telefono: vedrai anche le risposte dell'assistente.</p>
<ol>
  <li>Tieni a portata di mano il telefono con <b>WhatsApp Business aggiornato</b> e aperto.</li>
  <li>Premi il pulsante e accedi con l'account Facebook che gestisce l'attività.</li>
  <li>Scegli <b>«Collega l'account WhatsApp Business esistente»</b> e inserisci il numero.</li>
  <li>Sul telefono apri il messaggio di Facebook, tocca <b>Collega</b> e accetta di condividere le chat.</li>
  <li>Alla fine premi <b>Fine</b> e lascia l'app aperta qualche minuto: sincronizziamo i contatti e le chat.</li>
</ol>
<p><button id="start" type="button" disabled>Collega WhatsApp Business</button></p>
<p class="note">Quando rispondi tu dal telefono a un condomino, l'assistente smette di rispondergli
finché non lo riattivi dal pannello.</p>
<div id="out" class="msg" hidden></div>
<script>
(function () {
  'use strict';
  const S = JSON.parse(document.body.dataset.settings);
  const out = document.getElementById('out'), start = document.getElementById('start');
  let session = null, code = null, sent = false, waitTimer = null, dialogRedirect = '';
  // Il codice di FB.login vale solo con il redirect_uri del dialogo OAuth che apre l'SDK: lo leggiamo dall'URL
  const openWindow = window.open;
  window.open = function (url) {
    try {
      const u = new URL(url, location.href);
      if (/(^|\.)facebook\.com$/.test(u.hostname) && u.searchParams.get('redirect_uri')) dialogRedirect = u.searchParams.get('redirect_uri');
    } catch (e) { /* non è il dialogo di Meta */ }
    return openWindow.apply(window, arguments);
  };
  function show(kind, text) { out.hidden = false; out.className = 'msg ' + kind; out.textContent = text; }
  window.fbAsyncInit = function () {
    FB.init({ appId: S.appId, autoLogAppEvents: true, xfbml: false, version: S.version });
    start.disabled = false;
  };
  window.addEventListener('message', function (event) {
    if (!/(^|\\.)facebook\\.com$/.test(new URL(event.origin).hostname)) return;
    let data = event.data;
    if (typeof data === 'string') { try { data = JSON.parse(data); } catch (e) { return; } }
    if (!data || data.type !== 'WA_EMBEDDED_SIGNUP') return;
    if (data.event === 'CANCEL') { show('err', 'Collegamento interrotto' + (data.data && data.data.current_step ? ' (' + data.data.current_step + ')' : '') + '. Puoi riprovare.'); start.disabled = false; return; }
    if (data.event === 'ERROR') { show('err', 'Meta ha segnalato un errore: ' + ((data.data && data.data.error_message) || 'sconosciuto') + '.'); start.disabled = false; return; }
    const info = data.data || {};
    session = { event: data.event, waba_id: info.waba_id || (session && session.waba_id),
                phone_number_id: info.phone_number_id || (session && session.phone_number_id) };
    if (session.waba_id) send();
  });
  // force: si manda il codice anche senza i dati della sessione (il server ricava l'account dal token)
  async function send(force) {
    if (sent || !code || (!force && !(session && session.waba_id))) return;
    sent = true; clearTimeout(waitTimer);
    const s = session || {};
    show('wait', 'Collegamento in corso: non chiudere la pagina…');
    try {
      const res = await fetch(location.pathname, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ t: S.token, code: code, waba_id: s.waba_id || '', phone_number_id: s.phone_number_id || '', event: s.event || '', redirect_uri: dialogRedirect }) });
      const d = await res.json().catch(function () { return {}; });
      if (!res.ok) throw new Error(d.error || ('Errore ' + res.status));
      let text = 'Fatto! Il numero ' + (d.numero || '') + (d.nome ? ' («' + d.nome + '»)' : '') + ' è collegato. ';
      text += d.coesistenza ? 'Lascia aperta l\\'app WhatsApp Business ancora qualche minuto per la sincronizzazione. ' : '';
      text += 'Ora torna al pannello: attiva WhatsApp e scegli a quali numeri deve rispondere l\\'assistente.';
      if (d.errori_sincronizzazione && d.errori_sincronizzazione.length) text += ' Attenzione: la sincronizzazione delle chat non è partita (' + d.errori_sincronizzazione.join('; ') + ').';
      show('ok', text);
    } catch (e) {
      sent = false; code = null;  // il codice vale una volta sola: si ricomincia dal pulsante
      show('err', e.message);
      start.disabled = false;
    }
  }
  start.addEventListener('click', function () {
    start.disabled = true; session = null; code = null; out.hidden = true; clearTimeout(waitTimer);
    FB.login(function (response) {
      if (response.authResponse && response.authResponse.code) {
        code = response.authResponse.code;
        show('wait', 'Collegamento in corso: non chiudere la pagina…');
        send();
        // il codice scade presto: se i dati del numero non arrivano subito si va avanti senza
        waitTimer = setTimeout(function () { send(true); }, 3000);
      } else if (!session || !session.waba_id) {
        show('err', 'Accesso annullato. Puoi riprovare.');
        start.disabled = false;
      }
    }, { config_id: S.configId, response_type: 'code', override_default_response_type: true,
         extras: { setup: {}, featureType: 'whatsapp_business_app_onboarding', sessionInfoVersion: '3' } });
  });
})();
</script>
"""
