"""WhatsApp tramite Twilio: firma del webhook, messaggi, invio, errori, verifica delle linee, canale."""
import asyncio
import base64
import os
import tempfile
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from condominio import bot_whatsapp, twilio_cellulare, whatsapp_twilio
from condominio.bus import Outbound
from condominio.channel import PermanentDeliveryError
from condominio.whatsapp_consent import ConsentPolicy, ConsentStore
from tests.comune import registry, tenant

SID, TOKEN = "AC" + "a" * 32, "b" * 32


def settings(**kw):
    return lambda: {"account_sid": SID, "auth_token": TOKEN, "phone_number_ids": {"14155238886", "393330000000"},
                    "common": "14155238886", "sandbox": "", **kw}


def form(**kw):
    return {"MessageSid": "SM1", "AccountSid": SID, "From": "whatsapp:+393331234567", "To": "whatsapp:+14155238886",
            "Body": "Ciao", "NumMedia": "0", "ProfileName": "Mario", "MessageType": "text", **kw}


class TestParsing(unittest.TestCase):
    def test_signature_matches_twilio_library(self):
        """Valore calcolato con twilio.request_validator.RequestValidator (libreria ufficiale)."""
        params = {"MessageSid": "SM1", "From": "whatsapp:+393331234567", "To": "whatsapp:+14155238886",
                  "Body": "Ciao è", "NumMedia": "0"}
        self.assertEqual(whatsapp_twilio.signature("12345", "https://esempio.it/whatsapp/twilio", params.items()),
                         "Kc7h0ip5HZGFg7l0qDtiNZoSTGc=")
        url = "https://esempio.it/whatsapp/twilio"
        good = whatsapp_twilio.signature(TOKEN, url, params.items())
        self.assertTrue(whatsapp_twilio.verify_signature(TOKEN, ["https://altro", url], params.items(), good))
        self.assertFalse(whatsapp_twilio.verify_signature("", [url], params.items(), good))
        self.assertFalse(whatsapp_twilio.verify_signature(TOKEN, [url], {**params, "Body": "x"}.items(), good))

    def test_parse_message(self):
        self.assertEqual(whatsapp_twilio.parse_message(form()), {
            "id": "SM1", "jid": "393331234567", "sender": "393331234567", "name": "Mario", "text": "Ciao",
            "type": "text", "phone_number_id": "14155238886"})
        self.assertIsNone(whatsapp_twilio.parse_message(form(NumMedia="1", MessageType="image"))["text"])
        self.assertIsNone(whatsapp_twilio.parse_message(form(Body="", MessageType="location"))["text"])
        self.assertEqual(whatsapp_twilio.parse_message(form(MessageType="button", Body="Sì"))["text"], "Sì")
        self.assertIsNone(whatsapp_twilio.parse_message(form(MessageType="reaction")))      # emoji su un messaggio
        self.assertIsNone(whatsapp_twilio.parse_message(form(From="+393331234567")))       # SMS, non WhatsApp

    def test_helpers(self):
        self.assertEqual(whatsapp_twilio.sandbox_keyword("  join  vento-sole "), "vento-sole")
        self.assertEqual(whatsapp_twilio.digits("whatsapp:+39 333 123"), "39333123")
        self.assertIn("Sandbox", whatsapp_twilio.describe("63015"))
        self.assertEqual(twilio_cellulare.normalize("333 123 4567"), "393331234567")
        self.assertEqual(twilio_cellulare.normalize("+44 7700 900123"), "447700900123")
        self.assertEqual(twilio_cellulare.normalize("0039 333 1234567"), "393331234567")
        with self.assertRaises(twilio_cellulare.RegistrationError):
            twilio_cellulare.normalize("123")
        with self.assertRaises(twilio_cellulare.RegistrationError):
            twilio_cellulare.check_name("www.studio.it")


class TestWebhook(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        p = mock.patch.dict(os.environ, {"PUBLIC_HOST": "esempio.it"})
        p.start()
        self.addCleanup(p.stop)

        async def on_message(event):
            self.events.append(event)

        self.twilio = whatsapp_twilio.WhatsAppTwilio(on_message, settings())
        self.client = TestClient(TestServer(self.twilio.build_app()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.twilio.close()

    async def post(self, data, path=whatsapp_twilio.PATH, url=None):
        sig = whatsapp_twilio.signature(TOKEN, url or f"https://esempio.it{path}", data.items())
        return await self.client.post(path, data=data, headers={"X-Twilio-Signature": sig})

    async def test_signed_message_is_accepted_immediately(self):
        unsigned = await self.client.post(whatsapp_twilio.PATH, data=form())
        self.assertEqual(unsigned.status, 403)
        wrong_url = await self.post(form(), url="https://altro.it/whatsapp/twilio")
        self.assertEqual(wrong_url.status, 403)
        r = await self.post(form())
        self.assertEqual(r.status, 200)
        self.assertIn("<Response></Response>", await r.text())
        await asyncio.sleep(0)  # il messaggio va in coda in sottofondo
        self.assertEqual([e["text"] for e in self.events], ["Ciao"])

    async def test_url_seen_by_the_proxy_is_accepted(self):
        data = form()
        sig = whatsapp_twilio.signature(TOKEN, "https://chat.esempio.it/whatsapp/twilio", data.items())
        r = await self.client.post(whatsapp_twilio.PATH, data=data, headers={
            "X-Twilio-Signature": sig, "X-Forwarded-Proto": "https", "X-Forwarded-Host": "chat.esempio.it"})
        self.assertEqual(r.status, 200)

    async def test_other_numbers_and_status_callbacks(self):
        await self.post(form(To="whatsapp:+19999999999"))
        r = await self.post({"MessageSid": "SM2", "MessageStatus": "undelivered", "ErrorCode": "63016",
                             "To": "whatsapp:+393331234567"}, path=whatsapp_twilio.STATUS_PATH)
        self.assertEqual(r.status, 204)
        r = await self.post({"MessageSid": "SM3", "MessageStatus": "failed", "ErrorCode": "63015"})
        self.assertEqual(r.status, 204)  # stato mandato all'URL dei messaggi: non è un messaggio
        await asyncio.sleep(0)
        self.assertEqual(self.events, [])


class TestRest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.replies = {}

        async def handler(request):
            body = dict(await request.post()) if request.content_type.endswith("urlencoded") else (
                await request.json() if request.can_read_body else None)
            self.requests.append((request.method, request.path, request.headers.get("Authorization"), body))
            for key, (status, data) in self.replies.items():
                if key in request.path:
                    return web.json_response(data, status=status)
            return web.json_response({"sid": "SMout"}, status=201)

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handler)
        self.server = TestServer(app)
        await self.server.start_server()
        base = str(self.server.make_url(""))
        self.client = whatsapp_twilio.TwilioClient(settings(), api_url=base, messaging_url=base)
        self.twilio = whatsapp_twilio.WhatsAppTwilio(None, settings(), client=self.client)

    async def asyncTearDown(self):
        await self.twilio.close()
        await self.server.close()

    async def test_send(self):
        await self.twilio.send("393331234567", "a" * 1700, "14155238886")
        (m1, path, auth, body), second = self.requests[0], self.requests[1]
        self.assertEqual((m1, path), ("POST", f"/2010-04-01/Accounts/{SID}/Messages.json"))
        self.assertEqual(auth, "Basic " + base64.b64encode(f"{SID}:{TOKEN}".encode()).decode())
        self.assertEqual((body["From"], body["To"], len(body["Body"])),
                         ("whatsapp:+14155238886", "whatsapp:+393331234567", 1600))
        self.assertEqual(len(second[3]["Body"]), 100)

    async def test_errors(self):
        self.replies["Messages"] = (400, {"code": 63016, "message": "Outside window", "status": 400})
        with self.assertRaises(whatsapp_twilio.TwilioError) as cm:
            await self.twilio.send("39333", "Ciao", "14155238886")
        self.assertTrue(cm.exception.permanent)
        self.replies["Messages"] = (401, {"code": 20003, "message": "Authenticate", "status": 401})
        with self.assertRaises(whatsapp_twilio.TwilioError) as cm:
            await self.twilio.send("39333", "Ciao", "14155238886")
        self.assertFalse(cm.exception.permanent)  # credenziali da correggere: la risposta aspetta in coda

    async def test_check(self):
        self.replies[f"Accounts/{SID}"] = (200, {"status": "active", "type": "Full", "friendly_name": "Studio"})
        self.replies["Channels/Senders"] = (200, {"senders": [
            {"sid": "XE1", "sender_id": "whatsapp:+14155238886", "status": "ONLINE", "profile": {"name": "Comune"}},
            {"sid": "XE2", "sender_id": "whatsapp:+393330000000", "status": "OFFLINE"}], "meta": {}})
        await self.twilio.check()
        self.assertTrue(self.twilio.line_ready("14155238886"))
        self.assertFalse(self.twilio.line_ready("393330000000"))
        self.assertEqual((self.twilio.status["state"], self.twilio.status["me"], self.twilio.status["verified_name"]),
                         ("open", "+14155238886", "Comune"))
        self.assertIn("OFFLINE", self.twilio.status["error"])
        # Sandbox: non è tra i mittenti, ma funziona
        self.twilio.config = settings(phone_number_ids={"14155238886"}, sandbox="vento-sole")
        self.replies[f"Accounts/{SID}"] = (200, {"status": "active", "type": "Trial"})
        await self.twilio.check()
        self.assertTrue(self.twilio.line_ready("14155238886"))
        self.assertTrue(self.twilio.status["trial"])
        self.assertIn("prova", self.twilio.status["error"])
        self.replies[f"Accounts/{SID}"] = (401, {"code": 20003, "message": "Authenticate"})
        await self.twilio.check()
        self.assertEqual(self.twilio.status["state"], "error")
        self.assertFalse(self.twilio.line_ready("14155238886"))

    async def test_senders_api(self):
        await self.client.create_sender("393331234567", "Studio Rossi", "sms", "https://h/whatsapp/twilio",
                                        "https://h/whatsapp/twilio/stato")
        method, path, _, body = self.requests[-1]
        self.assertEqual((method, path), ("POST", "/v2/Channels/Senders"))
        self.assertEqual(body, {"sender_id": "whatsapp:+393331234567", "profile": {"name": "Studio Rossi"},
                                "configuration": {"verification_method": "sms"},
                                "webhook": {"callback_url": "https://h/whatsapp/twilio", "callback_method": "POST",
                                            "status_callback_url": "https://h/whatsapp/twilio/stato"}})
        await self.client.verify_sender("XE1", "123456", "sms")
        self.assertEqual(self.requests[-1][1:4:2], ("/v2/Channels/Senders/XE1",
                                                    {"configuration": {"verification_code": "123456",
                                                                       "verification_method": "sms"}}))
        self.replies["Senders/XE9"] = (404, {"code": 20404, "message": "Not found"})
        await self.client.delete_sender("XE9")  # già eliminato: va bene


class TestTwilioChannel(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def channel(self, *tenants):
        consent = ConsentPolicy(ConsentStore(os.path.join(self.tmp.name, "c.json")), "off")
        reg = registry(*(tenants or [tenant(1, WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39333")]),
                       WHATSAPP_PROVIDER="twilio", TWILIO_WHATSAPP_NUMBER="+1 415 523 8886")
        ch = bot_whatsapp.WhatsAppChannel(FakeBus(), reg, consent)
        ch.provider = "twilio"
        ch.bridge = mock.Mock(send=mock.AsyncMock(), status={"state": "open"}, line_ready=lambda line: True)
        return ch

    async def test_routing_and_delivery(self):
        ch = self.channel(tenant(1, WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39333"),
                          tenant(2, phone_number_id="393330000000", WHATSAPP_ENABLED="true",
                                 WHATSAPP_ALLOWED_SENDERS="*"))
        self.assertEqual(ch.registry.whatsapp_lines(), {"14155238886", "393330000000"})
        await ch.on_bridge_message({"id": "SM1", "jid": "39333", "sender": "39333", "text": "Ciao", "type": "text",
                                    "phone_number_id": "14155238886"})
        await ch.on_bridge_message({"id": "SM2", "jid": "39777", "sender": "39777", "text": "Ciao", "type": "text",
                                    "phone_number_id": "393330000000"})
        self.assertEqual([(m.user_id, m.allowed) for m in ch.bus.published], [(1, True), (2, True)])
        out = Outbound(id="r", in_reply_to="i", reply_to="whatsapp:39777", chat_id="wa-39777", text="Ok", user_id=2)
        await ch.deliver(out)
        ch.bridge.send.assert_awaited_with("39777", "Ok", "393330000000")
        ch.bridge.send.side_effect = whatsapp_twilio.TwilioError("finestra", 63016)
        with self.assertRaises(PermanentDeliveryError):
            await ch.deliver(out)

    async def test_wrong_activation_codes_are_throttled(self):
        ch = self.channel()
        event = {"id": "SM1", "jid": "39555", "sender": "39555", "text": "ATTIVA ABC234", "type": "text",
                 "phone_number_id": "14155238886"}
        for _ in range(bot_whatsapp.ACTIVATION_TRIES + 1):
            await ch.on_bridge_message(event)
        texts = [c.args[1] for c in ch.bridge.send.await_args_list]
        self.assertEqual(texts[:-1], [bot_whatsapp.MSG_BAD_CODE] * bot_whatsapp.ACTIVATION_TRIES)
        self.assertEqual(texts[-1], bot_whatsapp.MSG_TOO_MANY)
        self.assertEqual(ch.bus.published, [])  # il codice non arriva al modello


class FakeBus:
    def __init__(self):
        self.published = []

    async def publish_inbound(self, m):
        self.published.append(m)


if __name__ == "__main__":
    unittest.main()
