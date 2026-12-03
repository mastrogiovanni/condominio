"""Chat web: cookie firmato, codice d'accesso, cronologia, eventi SSE, messa in coda e consegna delle risposte."""
import asyncio
import json
import os
import tempfile
import unittest

from aiohttp.test_utils import TestClient, TestServer

from condominio import webchat
from tests.comune import registry, tenant


class WebChatTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.calls = []
        self.client = await self.make_client()

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def make_client(self, access_code=None, submit=None, welcome=None):
        async def echo(chat_id, text, msg_id):
            """Come la coda più il core: accetta il messaggio e la risposta arriva subito dopo."""
            self.calls.append((chat_id, text, msg_id))
            loop = asyncio.get_running_loop()
            loop.call_soon(self.chat.deliver, chat_id, f"Risposta a: {text}", "web:" + msg_id)

        self.chat = webchat.WebChat(self.tmp.name, submit or echo, access_code=access_code,
                                    welcome=welcome)
        client = TestClient(TestServer(self.chat.build_app()))
        await client.start_server()
        return client

    async def wait_for(self, predicate):
        for _ in range(100):
            if predicate():
                return
            await asyncio.sleep(0.01)
        self.fail("condizione non raggiunta")

    async def post(self, text, client=None):
        return await (client or self.client).post("/api/messages", json={"text": text})

    async def test_cookie_and_conversation(self):
        self.assertEqual((await self.client.get("/api/messages")).status, 401)
        res = await self.client.get("/api/session")
        self.assertEqual(await res.json(), {"authorized": True, "needs_code": False})
        cookie = res.cookies[webchat.COOKIE_NAME]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Strict")

        self.assertEqual((await self.post("Quando passa l'ascensore?")).status, 201)
        await self.wait_for(lambda: len(self.chat.conversation(self.calls[0][0]).messages) == 2)
        data = await (await self.client.get("/api/messages")).json()
        self.assertEqual([(m["id"], m["from"], m["text"]) for m in data["messages"]],
                         [(1, "user", "Quando passa l'ascensore?"), (2, "bot", "Risposta a: Quando passa l'ascensore?")])
        chat_id = self.calls[0][0]
        self.assertRegex(chat_id, r"^web-[0-9a-f]{24}$")
        self.assertNotIn(cookie.value.split(".")[0], chat_id)  # il token non finisce nei log

    async def test_welcome_message_once_per_new_conversation(self):
        await self.client.close()
        self.client = await self.make_client(welcome="Ciao! Sono l'assistente.\n")
        await self.client.get("/api/session")
        data = await (await self.client.get("/api/messages")).json()
        self.assertEqual([(m["id"], m["from"], m["text"]) for m in data["messages"]],
                         [(1, "bot", "Ciao! Sono l'assistente.")])
        await self.post("Domanda")
        await self.wait_for(lambda: len(self.chat.conversation(self.calls[0][0]).messages) == 3)
        data = await (await self.client.get("/api/messages")).json()
        self.assertEqual([m["from"] for m in data["messages"]], ["bot", "user", "bot"])
        self.assertEqual(self.calls[0][1], "Domanda")  # il benvenuto non va al core

    async def test_same_cookie_same_conversation_after_restart(self):
        await self.client.get("/api/session")
        await self.post("Prima domanda")
        await self.wait_for(lambda: len(self.chat.conversation(self.calls[0][0]).messages) == 2)
        cookie = self.client.session.cookie_jar.filter_cookies(self.client.make_url("/"))[webchat.COOKIE_NAME].value
        await self.client.close()

        self.client = await self.make_client()  # stesso segreto su disco: il cookie resta valido
        self.client.session.cookie_jar.update_cookies({webchat.COOKIE_NAME: cookie})
        data = await (await self.client.get("/api/messages")).json()
        self.assertEqual([m["text"] for m in data["messages"]][0], "Prima domanda")

        await self.post("Seconda domanda")
        await self.wait_for(lambda: len(self.calls) == 2)
        self.assertEqual(self.calls[0][0], self.calls[1][0])

    async def test_forged_cookie_rejected(self):
        for value in ("abc", "abc.def", f"abc.{'0' * 32}", ""):
            self.client.session.cookie_jar.update_cookies({webchat.COOKIE_NAME: value})
            self.assertEqual((await self.client.get("/api/messages")).status, 401, value)
        self.assertIsNone(self.chat.chat_id_of(None))

    async def test_valid_cookie_among_stale_duplicates(self):
        """Cookie omonimo vecchio con Path=/ (chat alla radice del sito con compose): il browser
        li manda entrambi e quello valido deve vincere, in qualunque ordine."""
        res = await self.client.get("/api/session")
        good = res.cookies[webchat.COOKIE_NAME].value
        self.client.session.cookie_jar.clear()
        stale = f"old.{'0' * 32}"
        for header in (f"{webchat.COOKIE_NAME}={good}; {webchat.COOKIE_NAME}={stale}",
                       f"{webchat.COOKIE_NAME}={stale}; {webchat.COOKIE_NAME}={good}"):
            res = await self.client.get("/api/messages", headers={"Cookie": header})
            self.assertEqual(res.status, 200, header)
        res = await self.client.get("/api/messages", headers={"Cookie": f"{webchat.COOKIE_NAME}={stale}"})
        self.assertEqual(res.status, 401)

    async def test_different_browsers_different_conversations(self):
        other = TestClient(self.client.server)
        try:
            for c in (self.client, other):
                await c.get("/api/session")
                await self.post("Ciao", c)
            await self.wait_for(lambda: len(self.calls) == 2)
            self.assertNotEqual(self.calls[0][0], self.calls[1][0])
            data = await (await other.get("/api/messages")).json()
            self.assertEqual(len(data["messages"]), 2)  # solo la propria domanda e risposta
        finally:
            await other.session.close()

    async def test_access_code(self):
        await self.client.close()
        self.client = await self.make_client(access_code="AB12C")
        res = await self.client.get("/api/session")
        self.assertEqual(await res.json(), {"authorized": False, "needs_code": True})
        self.assertNotIn(webchat.COOKIE_NAME, res.cookies)
        self.assertEqual((await self.post("Ciao")).status, 401)

        self.assertEqual((await self.client.post("/api/login", json={"code": "ZZ99Z"})).status, 403)
        # Le minuscole vengono accettate: il codice è sempre maiuscolo
        self.assertEqual((await self.client.post("/api/login", json={"code": " ab12c "})).status, 200)
        self.assertEqual((await self.post("Ciao")).status, 201)

        # Un cookie firmato con un altro codice non vale
        cookie = self.chat.new_cookie()
        other = webchat.WebChat(self.tmp.name, None, access_code="XY34Z")
        self.assertIsNone(other.chat_id_of(cookie))

    async def test_without_access_code_no_login(self):
        # Senza codice: cookie subito, chat utilizzabile, nessuna pagina del codice
        res = await self.client.get("/api/session")
        self.assertEqual(await res.json(), {"authorized": True, "needs_code": False})
        self.assertIn(webchat.COOKIE_NAME, res.cookies)
        self.assertEqual((await self.post("Ciao")).status, 201)
        self.assertEqual((await self.client.post("/api/login", json={"code": "AB12C"})).status, 404)

    def test_access_code_format(self):
        for ok in ("AB12C", "00000", "ZZZZZ"):
            self.assertRegex(ok, webchat.ACCESS_CODE_RE)
        for bad in ("", "AB12", "AB12CD", "ab12c", "AB-12", "1234 "):
            self.assertIsNone(webchat.ACCESS_CODE_RE.match(bad), bad)

    async def test_login_bruteforce_blocked(self):
        await self.client.close()
        self.client = await self.make_client(access_code="AB12C")
        for _ in range(webchat.LOGIN_MAX_FAILURES):
            await self.client.post("/api/login", json={"code": "x"})
        self.assertEqual((await self.client.post("/api/login", json={"code": "AB12C"})).status, 429)

    async def test_client_ip_behind_proxy(self):
        await self.client.close()
        self.client = await self.make_client(access_code="AB12C")
        self.chat.trust_proxy = True
        for _ in range(webchat.LOGIN_MAX_FAILURES):
            await self.client.post("/api/login", json={"code": "x"},
                                   headers={"X-Forwarded-For": "6.6.6.6, 1.1.1.1"})
        # Il primo IP lo sceglie il client: conta solo l'ultimo, scritto dal proxy
        blocked = await self.client.post("/api/login", json={"code": "AB12C"}, headers={"X-Forwarded-For": "1.1.1.1"})
        self.assertEqual(blocked.status, 429)
        other = await self.client.post("/api/login", json={"code": "AB12C"}, headers={"X-Forwarded-For": "2.2.2.2"})
        self.assertEqual(other.status, 200)

    async def test_invalid_requests(self):
        await self.client.get("/api/session")
        self.assertEqual((await self.client.post("/api/messages", data="text=ciao",
                                                 headers={"Content-Type": "application/x-www-form-urlencoded"})).status, 415)
        self.assertEqual((await self.post("   ")).status, 400)
        self.assertEqual((await self.post("x" * (webchat.MAX_TEXT_CHARS + 1))).status, 413)
        self.assertEqual((await self.client.post("/api/messages", json=["x"])).status, 400)
        self.assertEqual(self.calls, [])

    async def test_static_files_only(self):
        res = await self.client.get("/")
        self.assertEqual(res.status, 200)
        self.assertIn("default-src 'self'", res.headers["Content-Security-Policy"])
        for path in ("/manifest.webmanifest", "/sw.js", "/icon-192.png", "/privacy", "/privacy.css"):
            self.assertEqual((await self.client.get(path)).status, 200, path)
        for path in ("/webchat.py", "/secret", "/index.html", "/%2e%2e/webchat.py", "/api/sessions", "/privacy.html"):
            self.assertEqual((await self.client.get(path)).status, 404, path)

    async def test_events_stream(self):
        async def queue_only(chat_id, text, msg_id):
            self.calls.append((chat_id, text, msg_id))

        await self.client.close()
        self.client = await self.make_client(submit=queue_only)
        await self.client.get("/api/session")
        await self.post("Prima")  # id 1, già nella cronologia: arriva subito dallo stream
        res = await self.client.get("/api/events", params={"after": 0})
        self.assertEqual(res.headers["Content-Type"], "text/event-stream")

        async def next_event():
            lines = []
            while True:
                line = (await asyncio.wait_for(res.content.readline(), 2)).decode().rstrip("\n")
                if line.startswith(":"):
                    continue
                if not line and lines:
                    fields = dict(l.split(": ", 1) for l in lines)
                    return fields["event"], json.loads(fields["data"])
                if line:
                    lines.append(line)

        event, data = await next_event()
        self.assertEqual((event, data["text"]), ("message", "Prima"))
        self.assertEqual(await next_event(), ("typing", {"typing": False}))
        chat_id, _, msg_id = self.calls[0]
        self.chat.notify(chat_id, "typing")  # evento del core
        self.assertEqual(await next_event(), ("typing", {"typing": True}))
        self.chat.deliver(chat_id, "Fatto", "web:" + msg_id)  # risposta dalla coda
        self.assertEqual(await next_event(), ("typing", {"typing": False}))
        event, data = await next_event()
        self.assertEqual((event, data["from"], data["text"], data["id"]), ("message", "bot", "Fatto", 2))
        res.close()

    async def test_queue_down_returns_503_and_nothing_is_shown(self):
        async def down(chat_id, text, msg_id):
            raise OSError("NATS non raggiungibile")

        await self.client.close()
        self.client = await self.make_client(submit=down)
        await self.client.get("/api/session")
        self.assertEqual((await self.post("Ciao")).status, 503)
        data = await (await self.client.get("/api/messages")).json()
        self.assertEqual(data["messages"], [])

    async def test_redelivered_reply_is_not_duplicated(self):
        await self.client.get("/api/session")
        await self.post("Ciao")
        chat_id, _, msg_id = self.calls[0]
        await self.wait_for(lambda: len(self.chat.conversation(chat_id).messages) == 2)
        self.assertFalse(self.chat.deliver(chat_id, "Risposta a: Ciao", "web:" + msg_id))
        self.chat.notify(chat_id, "wait", "Un attimo…")
        texts = [m["text"] for m in self.chat.conversation(chat_id).messages]
        self.assertEqual(texts, ["Ciao", "Risposta a: Ciao", "Un attimo…"])
        with self.assertRaises(ValueError):
            self.chat.deliver("../../etc/passwd", "x")


class ContextRootTest(unittest.IsolatedAsyncioTestCase):
    """Dietro Contour (Kubernetes) l'app sta sotto /condominio e il prefisso non viene tolto."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()

        async def submit(chat_id, text, msg_id):
            pass

        self.chat = webchat.WebChat(self.tmp.name, submit, context_root="condominio/")
        self.client = TestClient(TestServer(self.chat.build_app()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    def test_normalize(self):
        self.assertEqual(webchat.normalize_context_root(""), "")
        self.assertEqual(webchat.normalize_context_root("/"), "")
        self.assertEqual(webchat.normalize_context_root("/condominio/"), "/condominio")
        with self.assertRaises(ValueError):
            webchat.normalize_context_root("/con dominio")

    async def test_served_under_prefix(self):
        res = await self.client.get("/condominio", allow_redirects=False)
        self.assertEqual(res.status, 308)
        self.assertEqual(res.headers["Location"], "/condominio/")
        res = await self.client.get("/condominio/")
        self.assertEqual(res.status, 200)
        page = await res.text()
        self.assertIn('src="app.js"', page)
        self.assertNotIn('src="/', page)  # solo percorsi relativi
        self.assertEqual((await self.client.get("/condominio/sw.js")).status, 200)
        self.assertEqual((await self.client.get("/")).status, 404)
        self.assertEqual((await self.client.get("/api/session")).status, 404)

        res = await self.client.get("/condominio/api/session")
        self.assertEqual(res.status, 200)
        self.assertEqual(res.cookies[webchat.COOKIE_NAME]["path"], "/condominio/")
        res = await self.client.post("/condominio/api/messages", json={"text": "Ciao"})
        self.assertEqual(res.status, 201)


class MultiWebChatTest(unittest.IsolatedAsyncioTestCase):
    """Una chat per amministratore: è l'indirizzo a dire quale."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.calls = []
        self.registry = registry(tenant(1, "rossi", WEBCHAT_ENABLED="true", WEBCHAT_WELCOME="Ciao da Rossi"),
                                 tenant(2, "bianchi", WEBCHAT_ENABLED="true", WEBCHAT_ACCESS_CODE="K7P2Q"),
                                 tenant(3, "verdi", WEBCHAT_ENABLED="false"),
                                 tenant(4, "neri", WEBCHAT_ENABLED="true", WEBCHAT_ACCESS_CODE="sbagliato"),
                                 WEBCHAT_DEFAULT_USER="rossi")

        async def submit(user_id, chat_id, text, msg_id):
            self.calls.append((user_id, chat_id, text))
        self.chat = webchat.MultiWebChat(self.tmp.name, submit, self.registry)
        self.client = TestClient(TestServer(self.chat.build_app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_address_chooses_the_amministratore(self):
        await self.client.get("/c/rossi/api/session")
        self.assertEqual((await self.client.post("/c/rossi/api/messages", json={"text": "Ciao"})).status, 201)
        self.assertEqual((await self.client.get("/c/bianchi/api/session")).status, 200)
        self.assertEqual((await self.client.post("/c/bianchi/api/messages", json={"text": "x"})).status, 401)  # serve il codice
        self.assertEqual((await self.client.post("/c/bianchi/api/login", json={"code": "k7p2q"})).status, 200)
        self.assertEqual((await self.client.post("/c/bianchi/api/messages", json={"text": "Salve"})).status, 201)
        self.assertEqual([(u, t) for u, _, t in self.calls], [(1, "Ciao"), (2, "Salve")])

    async def test_closed_or_unknown_addresses(self):
        for path in ("/c/verdi/", "/c/neri/", "/c/nessuno/", "/c/nessuno/api/session", "/c/", "/c/../x"):
            self.assertEqual((await self.client.get(path)).status, 404, path)
        self.registry.tenants[1].attivo = False
        self.assertEqual((await self.client.get("/c/rossi/")).status, 404)
        self.assertEqual((await self.client.get("/")).status, 404)
        self.assertEqual((await self.client.get("/privacy")).status, 200)  # la richiede Meta

    async def test_static_files_and_redirect(self):
        for path in ("/c/rossi/", "/c/rossi/app.js", "/c/rossi/manifest.webmanifest", "/", "/app.js"):
            self.assertEqual((await self.client.get(path)).status, 200, path)
        r = await self.client.get("/c/rossi", allow_redirects=False)
        self.assertEqual((r.status, r.headers["Location"]), (308, "/c/rossi/"))
        manifest = json.loads(await (await self.client.get("/c/rossi/manifest.webmanifest")).text())
        self.assertNotIn("id", manifest)  # due chat installate sullo stesso telefono restano due app

    async def test_cookie_of_one_chat_is_worthless_in_another(self):
        self.registry.tenants[2].values["WEBCHAT_ACCESS_CODE"] = ""
        res = await self.client.get("/c/rossi/api/session")
        value = res.cookies[webchat.COOKIE_NAME]
        self.assertEqual(value["path"], "/c/rossi/")
        stolen = {"Cookie": f"{webchat.COOKIE_NAME}={value.value}"}
        other = TestClient(TestServer(self.chat.build_app()))
        await other.start_server()
        self.addAsyncCleanup(other.close)
        self.assertEqual((await other.get("/c/rossi/api/messages", headers=stolen)).status, 200)
        self.assertEqual((await other.get("/c/bianchi/api/messages", headers=stolen)).status, 401)

    async def test_default_address_shares_the_conversations_of_its_amministratore(self):
        await self.client.get("/api/session")
        await self.client.post("/api/messages", json={"text": "dalla radice"})
        user_id, chat_id, _ = self.calls[0]
        self.assertEqual(user_id, 1)
        self.assertTrue(self.chat.chat(self.registry.get(1)).deliver(chat_id, "risposta", "web:1"))
        data = await (await self.client.get("/api/messages")).json()
        self.assertEqual([m["text"] for m in data["messages"]], ["dalla radice", "risposta"])
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, "1", f"{chat_id}.jsonl")))

    async def test_changed_code_disconnects(self):
        await self.client.get("/c/rossi/api/session")
        self.assertEqual((await self.client.get("/c/rossi/api/messages")).status, 200)
        self.registry.tenants[1].values["WEBCHAT_ACCESS_CODE"] = "AAAAA"
        self.assertEqual((await self.client.get("/c/rossi/api/messages")).status, 401)

    async def test_conversations_before_the_upgrade(self):
        """Cookie già emessi e conversazioni restano validi per chi ha ereditato i dati."""
        old_dir = tempfile.mkdtemp()
        old = webchat.WebChat(old_dir, None)
        cookie = old.new_cookie()
        chat_id = old.chat_id_of(cookie)
        old.conversation(chat_id).append("user", "di prima")
        chat = webchat.MultiWebChat(old_dir, None, self.registry)
        chat.adopt_legacy()  # nessun erede: non si tocca nulla
        self.assertTrue(os.path.isfile(os.path.join(old_dir, "secret")))
        self.registry.legacy_owner = 1
        chat.adopt_legacy()
        chat.adopt_legacy()
        root = chat.resolve("/")[0]
        self.assertEqual(root.chat_id_of(cookie), chat_id)
        self.assertEqual(root.conversation(chat_id).messages[0]["text"], "di prima")


if __name__ == "__main__":
    unittest.main()
