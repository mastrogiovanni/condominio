"""WhatsApp Business Cloud API: webhook (verifica, firma), invio, errori, opt-in/opt-out."""
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from condominio import bot_whatsapp
from condominio import whatsapp_cloud
from condominio.bus import Outbound
from condominio.channel import PermanentDeliveryError
from tests.comune import registry, tenant
from condominio.whatsapp_consent import MSG_ACCEPTED, MSG_STOPPED, ConsentPolicy, ConsentStore

SECRET = "app-secret"


def payload(text="Ciao", sender="393331234567", msg_id="wamid.1", phone_id="123", mtype="text"):
    msg = {"from": sender, "id": msg_id, "timestamp": "1700000000", "type": mtype}
    if mtype == "text":
        msg["text"] = {"body": text}
    return {"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{
        "field": "messages",
        "value": {"messaging_product": "whatsapp",
                  "metadata": {"display_phone_number": "390000", "phone_number_id": phone_id},
                  "contacts": [{"wa_id": sender, "profile": {"name": "Mario"}}],
                  "messages": [msg]}}]}]}


def sign(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


def settings(**kw):
    return lambda: {"access_token": "tok", "app_secret": SECRET, "verify_token": "verifica",
                    "phone_number_ids": {"123"}, **kw}


class FakeBus:
    def __init__(self):
        self.published = []

    async def publish_inbound(self, m):
        self.published.append(m)


class TestParsing(unittest.TestCase):
    def test_foreign_failures(self):
        """Gli invii falliti dei numeri non nostri (numero di prova di Meta) si registrano con il motivo."""
        st = {"id": "wamid.X", "status": "failed", "recipient_id": "39349",
              "errors": [{"code": 131026, "title": "Message undeliverable",
                          "error_data": {"details": "Recipient has not accepted our new Terms"}}]}
        p = {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": {
            "metadata": {"phone_number_id": "999"}, "statuses": [st, {**st, "status": "sent"}]}}]}]}
        [f] = whatsapp_cloud.foreign_failures(p, {"123"})
        self.assertEqual(f["phone_number_id"], "999")
        self.assertEqual(whatsapp_cloud.describe_errors(f),
                         "131026 Message undeliverable (Recipient has not accepted our new Terms)")
        self.assertEqual(whatsapp_cloud.foreign_failures(p, {"999"}), [])
        self.assertEqual(whatsapp_cloud.describe_errors({}), "motivo non indicato")

    def test_parse_webhook(self):
        [msg], statuses = whatsapp_cloud.parse_webhook(payload(), {"123"})
        self.assertEqual(msg, {"id": "wamid.1", "jid": "393331234567", "sender": "393331234567",
                               "name": "Mario", "text": "Ciao", "type": "text", "phone_number_id": "123"})
        self.assertEqual(statuses, [])
        self.assertEqual(whatsapp_cloud.parse_webhook(payload(phone_id="999"), {"123"}), ([], []))
        [img], _ = whatsapp_cloud.parse_webhook(payload(mtype="image"), {"123"})
        self.assertIsNone(img["text"])

    def test_signature(self):
        body = b'{"a":1}'
        self.assertTrue(whatsapp_cloud.verify_signature(SECRET, body, sign(body)))
        self.assertFalse(whatsapp_cloud.verify_signature(SECRET, body + b" ", sign(body)))
        self.assertFalse(whatsapp_cloud.verify_signature(SECRET, body, None))

    def test_split_text(self):
        parts = whatsapp_cloud.split_text(("parola " * 1000).strip(), 100)
        self.assertTrue(all(len(p) <= 100 for p in parts))
        self.assertEqual(" ".join(parts), ("parola " * 1000).strip())


class TestWebhook(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.fail_submit = False

        async def on_message(event):
            if self.fail_submit:
                raise RuntimeError("NATS giù")
            self.events.append(event)

        self.cloud = whatsapp_cloud.WhatsAppCloud(on_message, settings())
        self.client = TestClient(TestServer(self.cloud.build_app()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_verify(self):
        ok = await self.client.get("/whatsapp/webhook", params={
            "hub.mode": "subscribe", "hub.verify_token": "verifica", "hub.challenge": "42"})
        self.assertEqual((ok.status, await ok.text()), (200, "42"))
        bad = await self.client.get("/whatsapp/webhook", params={
            "hub.mode": "subscribe", "hub.verify_token": "no", "hub.challenge": "42"})
        self.assertEqual(bad.status, 403)

    async def test_without_app_secret_nothing_is_accepted(self):
        self.cloud.config = settings(app_secret="")
        body = json.dumps(payload()).encode()
        forged = "sha256=" + hmac.new(b"", body, hashlib.sha256).hexdigest()
        r = await self.client.post("/whatsapp/webhook", data=body, headers={"X-Hub-Signature-256": forged})
        self.assertEqual((r.status, self.events), (401, []))

    async def test_notification(self):
        body = json.dumps(payload()).encode()
        unsigned = await self.client.post("/whatsapp/webhook", data=body)
        self.assertEqual(unsigned.status, 401)
        self.assertEqual(self.events, [])
        ok = await self.client.post("/whatsapp/webhook", data=body, headers={"X-Hub-Signature-256": sign(body)})
        self.assertEqual(ok.status, 200)
        self.assertEqual(self.events[0]["text"], "Ciao")
        self.fail_submit = True  # coda non disponibile: Meta deve ripetere la notifica
        retry = await self.client.post("/whatsapp/webhook", data=body, headers={"X-Hub-Signature-256": sign(body)})
        self.assertEqual(retry.status, 503)


class TestGraphApi(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.reply = (200, {"messages": [{"id": "wamid.out"}]})

        async def handler(request):
            self.requests.append((request.path, request.headers.get("Authorization"),
                                  await request.json() if request.can_read_body else None))
            status, data = self.reply
            return web.json_response(data, status=status)

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handler)
        self.server = TestServer(app)
        await self.server.start_server()
        self.cloud = whatsapp_cloud.WhatsAppCloud(None, settings(phone_number_ids={"123", "456"}), graph_url=str(self.server.make_url("")))

    async def asyncTearDown(self):
        await self.cloud.close()
        await self.server.close()

    async def test_send(self):
        await self.cloud.send("39333", "Ciao", "123")
        path, auth, body = self.requests[0]
        self.assertEqual((path, auth), ("/v24.0/123/messages", "Bearer tok"))
        self.assertEqual((body["to"], body["type"], body["text"]["body"]), ("39333", "text", "Ciao"))

    async def test_window_expired_is_permanent(self):
        self.reply = (400, {"error": {"message": "Re-engagement message", "code": 131047}})
        with self.assertRaises(whatsapp_cloud.CloudApiError) as cm:
            await self.cloud.send("39333", "Ciao", "123")
        self.assertTrue(cm.exception.permanent)
        self.reply = (429, {"error": {"message": "Rate limit", "code": 130429}})
        with self.assertRaises(whatsapp_cloud.CloudApiError) as cm:
            await self.cloud.send("39333", "Ciao", "123")
        self.assertFalse(cm.exception.permanent)

    async def test_check(self):
        self.reply = (200, {"display_phone_number": "+39 02 1234", "verified_name": "Condominio", "id": "123"})
        await self.cloud.check()
        self.assertEqual((self.cloud.status["state"], self.cloud.status["me"]), ("open", "+39 02 1234"))
        self.assertTrue(self.cloud.line_ready("123") and self.cloud.line_ready("456"))
        self.assertFalse(self.cloud.line_ready("789"))
        self.reply = (401, {"error": {"message": "Invalid OAuth access token", "code": 190}})
        await self.cloud.check()
        self.assertEqual(self.cloud.status["state"], "error")


class TestConsent(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "c.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_required(self):
        policy = ConsentPolicy(ConsentStore(self.path), "required")
        first = policy.decide("39333", "Quando scade la rata?")
        self.assertFalse(first.forward)
        self.assertIn("ACCETTO", first.reply)
        self.assertEqual(policy.decide("39333", "Accetto!"), type(first)(False, MSG_ACCEPTED))
        self.assertTrue(policy.decide("39333", "Quando scade la rata?").forward)
        # Il consenso resta dopo un riavvio
        self.assertEqual(ConsentStore(self.path).get("39333")["status"], "accepted")

    def test_notice_and_stop(self):
        policy = ConsentPolicy(ConsentStore(self.path), "notice")
        first = policy.decide("39333", "Ciao")
        self.assertTrue(first.forward)
        self.assertIn("STOP", first.reply)
        self.assertIsNone(policy.decide("39333", "Ciao").reply)
        self.assertEqual(policy.decide("39333", "STOP").reply, MSG_STOPPED)
        self.assertFalse(policy.decide("39333", "Ciao").forward)
        self.assertTrue(policy.stopped("39333"))
        self.assertFalse(policy.decide("39333", "avvia").forward)
        self.assertTrue(policy.decide("39333", "Ciao").forward)

    def test_consents_before_the_upgrade_go_to_one_amministratore(self):
        store = ConsentStore(self.path)
        store.set("39333", "stopped")
        store.adopt(7)
        self.assertEqual(ConsentStore(self.path).get("7:39333")["status"], "stopped")
        self.assertEqual(store.get("39333"), {})

    def test_off(self):
        policy = ConsentPolicy(ConsentStore(self.path), "off")
        self.assertEqual((policy.decide("39333", "Ciao").forward, policy.decide("39333", "Ciao").reply), (True, None))


class TestCloudChannel(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def channel(self, mode="off"):
        consent = ConsentPolicy(ConsentStore(os.path.join(self.tmp.name, "c.json")), mode)
        reg = registry(tenant(1, WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39333"),
                       WHATSAPP_PHONE_NUMBER_ID="123456", WHATSAPP_TYPING_INDICATOR="false")
        ch = bot_whatsapp.WhatsAppChannel(FakeBus(), reg, consent)
        ch.provider = "cloud"
        ch.bridge = mock.Mock(send=mock.AsyncMock(), status={"state": "open"}, line_ready=lambda line: True)
        return ch

    async def test_required_optin_keeps_text_out_of_queue(self):
        ch = self.channel("required")
        event = {"id": "wamid.1", "jid": "39333", "sender": "39333", "name": "M", "text": "Domanda", "type": "text",
                 "phone_number_id": "123456"}
        await ch.on_bridge_message(event)
        self.assertEqual(ch.bus.published, [])
        ch.bridge.send.assert_awaited_once()
        await ch.on_bridge_message({**event, "id": "wamid.2", "text": "ACCETTO"})
        await ch.on_bridge_message({**event, "id": "wamid.3"})
        [m] = ch.bus.published
        self.assertEqual((m.id, m.reply_to, m.chat_id, m.text),
                         ("whatsapp:39333:wamid.3", "whatsapp:39333", "wa-39333", "Domanda"))

    async def test_non_text_gets_notice(self):
        ch = self.channel()
        await ch.on_bridge_message({"id": "w", "jid": "39333", "sender": "39333", "text": None, "type": "audio", "phone_number_id": "123456"})
        self.assertEqual(ch.bus.published, [])
        ch.bridge.send.assert_awaited_once_with("39333", bot_whatsapp.MSG_TEXT_ONLY, "123456")

    async def test_deliver_errors(self):
        ch = self.channel()
        out = Outbound(id="r", in_reply_to="i", reply_to="whatsapp:39333", chat_id="wa-39333", text="**Ok**", user_id=1)
        await ch.deliver(out)
        ch.bridge.send.assert_awaited_once_with("39333", "*Ok*", "123456")
        ch.bridge.send.side_effect = whatsapp_cloud.CloudApiError("finestra scaduta", 131047)
        with self.assertRaises(PermanentDeliveryError):
            await ch.deliver(out)
        ch.bridge.send.side_effect = whatsapp_cloud.CloudApiError("token scaduto", 190)
        with self.assertRaises(whatsapp_cloud.CloudApiError):
            await ch.deliver(out)  # ritentata: la risposta resta in coda
        ch.consent.store.set("2:39333", "stopped")  # STOP a un altro amministratore: qui non vale
        self.assertFalse(ch.consent.stopped("1:39333"))
        ch.consent.store.set("1:39333", "stopped")
        with self.assertRaises(PermanentDeliveryError):
            await ch.deliver(out)


def echo_payload(text="Ci penso io", to="39333", msg_id="wamid.e1", phone_id="123"):
    return {"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{
        "field": "smb_message_echoes",
        "value": {"messaging_product": "whatsapp",
                  "metadata": {"display_phone_number": "390000", "phone_number_id": phone_id},
                  "message_echoes": [{"from": "390000", "to": to, "id": msg_id, "timestamp": "1700000000",
                                      "type": "text", "text": {"body": text}}]}}]}]}


class TestCoexistenceParsing(unittest.TestCase):
    def test_echoes(self):
        self.assertEqual(whatsapp_cloud.parse_echoes(echo_payload(), {"123"}), [
            {"id": "wamid.e1", "to": "39333", "text": "Ci penso io", "type": "text", "phone_number_id": "123"}])
        self.assertEqual(whatsapp_cloud.parse_echoes(echo_payload(phone_id="999"), {"123"}), [])
        # Gli echi non sono messaggi dei condomini
        self.assertEqual(whatsapp_cloud.parse_webhook(echo_payload(), {"123"}), ([], []))

    def test_account_updates(self):
        body = {"object": "whatsapp_business_account", "entry": [{"id": "77", "changes": [{
            "field": "account_update", "value": {"event": "PARTNER_REMOVED"}}]}]}
        self.assertEqual(whatsapp_cloud.parse_account_updates(body), [{"waba_id": "77", "event": "PARTNER_REMOVED"}])

    def test_token_only_needed_for_lines_without_their_own(self):
        cloud = whatsapp_cloud.WhatsAppCloud(None, settings(access_token="", tokens={"123": "suo"}))
        self.assertEqual(cloud.config_errors(), [])
        self.assertEqual(cloud.token("123"), "suo")
        cloud.config = settings(access_token="", tokens={}, phone_number_ids={"123"})
        self.assertEqual(cloud.config_errors(), ["Token d'accesso mancante"])


class TestCoexistenceWebhook(unittest.IsolatedAsyncioTestCase):
    async def test_echo_goes_to_on_echo(self):
        echoes = []

        async def on_echo(e):
            echoes.append(e)

        cloud = whatsapp_cloud.WhatsAppCloud(mock.AsyncMock(), settings(), on_echo=on_echo)
        async with TestClient(TestServer(cloud.build_app())) as client:
            body = json.dumps(echo_payload()).encode()
            r = await client.post("/whatsapp/webhook", data=body, headers={"X-Hub-Signature-256": sign(body)})
            self.assertEqual(r.status, 200)
        self.assertEqual([e["text"] for e in echoes], ["Ci penso io"])
        cloud.on_message.assert_not_awaited()


class TestLineTokens(unittest.IsolatedAsyncioTestCase):
    async def test_each_line_uses_its_token(self):
        seen = []

        async def handler(request):
            seen.append((request.path, request.headers.get("Authorization")))
            return web.json_response({"messages": [{"id": "x"}]})

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handler)
        async with TestServer(app) as server:
            cloud = whatsapp_cloud.WhatsAppCloud(None, settings(phone_number_ids={"123", "456"}, tokens={"456": "suo"}),
                                                 graph_url=str(server.make_url("")))
            await cloud.send("39333", "Ciao", "123")
            await cloud.send("39333", "Ciao", "456")
            await cloud.close()
        self.assertEqual(seen, [("/v24.0/123/messages", "Bearer tok"), ("/v24.0/456/messages", "Bearer suo")])


class FakePool:
    def acquire(self):
        pool = self

        class Ctx:
            async def __aenter__(self):
                return pool

            async def __aexit__(self, *exc):
                return False
        return Ctx()


class TestPause(unittest.IsolatedAsyncioTestCase):
    """Coesistenza: l'amministratore risponde dal telefono e il bot tace con quel condomino."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        consent = ConsentPolicy(ConsentStore(os.path.join(self.tmp.name, "c.json")), "notice")
        t = tenant(1, phone_number_id="555", WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39333")
        t.line_token, t.coexistence = "suo", True
        reg = registry(t, WHATSAPP_PHONE_NUMBER_ID="123456", WHATSAPP_TYPING_INDICATOR="false")
        reg.pool = FakePool()
        self.ch = bot_whatsapp.WhatsAppChannel(FakeBus(), reg, consent)
        self.ch.provider = "cloud"
        self.ch.bridge = mock.Mock(send=mock.AsyncMock(), status={"state": "open"}, line_ready=lambda line: True)

    def tearDown(self):
        self.tmp.cleanup()

    async def test_echo_pauses_and_is_archived(self):
        with mock.patch.object(bot_whatsapp.tenants, "pause", mock.AsyncMock(return_value=True)) as pause:
            await self.ch.on_echo({"id": "wamid.e1", "to": "39333", "text": "Ci penso io", "type": "text",
                                   "phone_number_id": "555"})
            # Chat personale (numero non autorizzato): né pausa né archivio
            await self.ch.on_echo({"id": "wamid.e2", "to": "39999", "text": "Ciao mamma", "type": "text",
                                   "phone_number_id": "555"})
        pause.assert_awaited_once()
        self.assertTrue(self.ch.registry.is_paused(1, "39333"))
        [m] = self.ch.bus.published
        self.assertEqual((m.id, m.mode, m.text, m.user_id, m.chat_id),
                         ("whatsapp:39333:wamid.e1", "echo", "Ci penso io", 1, "wa-39333"))

    async def test_paused_conversation_is_only_recorded(self):
        self.ch.registry.paused.add((1, "39333"))
        await self.ch.on_bridge_message({"id": "wamid.1", "jid": "39333", "sender": "39333", "name": "M",
                                         "text": "Grazie", "type": "text", "phone_number_id": "555"})
        [m] = self.ch.bus.published
        self.assertEqual((m.mode, m.text), ("record", "Grazie"))
        self.ch.bridge.send.assert_not_awaited()  # neanche l'informativa del primo messaggio
        out = Outbound(id="r", in_reply_to="i", reply_to="whatsapp:39333", chat_id="wa-39333", text="Ok", user_id=1)
        with self.assertRaises(PermanentDeliveryError):
            await self.ch.deliver(out)  # una risposta del bot già in coda non parte più
        self.ch.registry.paused.clear()
        await self.ch.deliver(out)
        self.ch.bridge.send.assert_awaited_once_with("39333", "Ok", "555")


class TestConnectionCheck(unittest.IsolatedAsyncioTestCase):
    """«Prova il collegamento» dell'admin: numero comune oppure app del Tech Provider."""

    async def run_with(self, values, replies):
        from condominio import impostazioni
        calls = []

        async def fake_get(url, headers=None):
            calls.append(url)
            for key, reply in replies.items():
                if key in url:
                    return reply
            return 404, {}
        with mock.patch.object(impostazioni, "_get_json", fake_get):
            return await impostazioni.run_test("whatsapp", {"WHATSAPP_PROVIDER": "cloud", **values}), calls

    async def test_tech_provider_app(self):
        fields = [{"name": f} for f in ("messages", "account_update", "history", "smb_app_state_sync")]
        replies = {"oauth/access_token": (200, {"access_token": "app|tok"}), "/1837?fields": (200, {"name": "Assistente H24"}),
                   "/1837/subscriptions": (200, {"data": [{"object": "whatsapp_business_account", "active": True,
                                                            "callback_url": "https://x/whatsapp/webhook", "fields": fields}]})}
        result, calls = await self.run_with({"META_APP_ID": "1837", "WHATSAPP_APP_SECRET": "s"}, replies)
        self.assertTrue(result["ok"])
        self.assertIn("«Assistente H24» valida", result["message"])
        self.assertIn("mancano i campi smb_message_echoes", result["message"])
        self.assertIn("manca l'ID configurazione", result["message"])
        self.assertEqual(len(calls), 3)  # niente numero comune da provare

    async def test_bad_secret_and_nothing_configured(self):
        result, _ = await self.run_with({"META_APP_ID": "1837", "WHATSAPP_APP_SECRET": "s"},
                                        {"oauth/access_token": (400, {"error": {"message": "Error validating client secret."}})})
        self.assertEqual(result, {"ok": False, "message": "App ID o App Secret non validi: Error validating client secret."})
        result, _ = await self.run_with({}, {})
        self.assertFalse(result["ok"])
        self.assertIn("App ID e App Secret", result["message"])

    async def test_common_number(self):
        result, _ = await self.run_with({"WHATSAPP_ACCESS_TOKEN": "t", "WHATSAPP_PHONE_NUMBER_ID": "123"},
                                        {"/123?fields": (200, {"display_phone_number": "+39 02", "verified_name": "Studio"})})
        self.assertEqual(result, {"ok": True, "message": "Numero comune +39 02 «Studio» (qualità: n.d.)."})


if __name__ == "__main__":
    unittest.main()
