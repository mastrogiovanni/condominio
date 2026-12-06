"""Ispezione delle sessioni Pi dalla dashboard: totali e accesso ai soli file di sessione."""
import json
import os
import tempfile
import unittest
from unittest import mock

from condominio import dashboard
from condominio import trascrizioni
from tests.comune import registry, tenant

ENTRIES = [
    {"type": "session", "timestamp": "2026-10-31T10:00:00.000Z", "cwd": "/docs"},
    {"type": "message", "timestamp": "2026-10-31T10:00:01.000Z",
     "message": {"role": "user", "content": [{"type": "text", "text": "Ci sono novità?"}]}},
    {"type": "message", "timestamp": "2026-10-31T10:00:02.000Z",
     "message": {"role": "assistant", "model": "m1", "stopReason": "toolUse",
                 "content": [{"type": "toolCall", "id": "c1", "name": "cerca", "arguments": {}}],
                 "usage": {"input": 100, "output": 10, "cacheRead": 5, "cacheWrite": 0, "cost": {"total": 0.01}}}},
    {"type": "message", "timestamp": "2026-10-31T10:00:03.000Z",
     "message": {"role": "toolResult", "toolCallId": "c1", "isError": True, "content": []}},
    {"type": "message", "timestamp": "2026-10-31T10:00:04.000Z",
     "message": {"role": "assistant", "model": "m2", "stopReason": "error", "errorMessage": "404", "content": [],
                 "usage": {"input": 50, "output": 0, "cost": {"total": 0.005}}}},
]


class FakeDashboard(dashboard.Dashboard):
    """Dashboard senza database: un accesso già fatto per amministratore ("sessione-<id>")."""

    def __init__(self, sessions=None, pool=None, documents=None, tenants=None):
        super().__init__(registry(*(tenants or [tenant(1), tenant(2)])), pool, self.channels)
        self._sessions, self._documents = sessions or {}, documents
        self.must_change = set()
        self.settings = {}

    async def channels(self, user_id):
        return {"user": user_id, "me": None}

    def sessions_dir(self, t):
        return self._sessions.get(t.id, "/nonesiste")

    def documents(self, t):
        return self._documents if t.id == 1 else None

    async def account(self, request):
        user_id = int((request.cookies.get("gi_sessione") or "x-0").rpartition("-")[2])
        return {"id": user_id, "cambia_password": user_id in self.must_change} if user_id else None

    async def load_settings(self, user_id):
        from condominio.impostazioni import UTENTE
        return UTENTE.load(self.settings.get(user_id, {}))

    async def save_settings(self, user_id, values):
        self.settings[user_id] = values


async def client_for(test, dash, user_id=1):
    from aiohttp.test_utils import TestClient, TestServer
    client = TestClient(TestServer(dashboard.build_app(dash)),
                        cookies={"gi_sessione": f"sessione-{user_id}"} if user_id else None)
    await client.start_server()
    test.addAsyncCleanup(client.close)
    return client


class SessionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        os.makedirs(os.path.join(self.dir, "chat-1"))
        with open(os.path.join(self.dir, "chat-1", "s.jsonl"), "w") as f:
            f.write("\n".join(json.dumps(e) for e in ENTRIES) + "\n{troncata")
        with open(os.path.join(self.dir, "chat-1", "identita-portale.json"), "w") as f:
            f.write('{"segreto": 1}')

    def tearDown(self):
        self.tmp.cleanup()

    def test_summary(self):
        [s] = trascrizioni.list_sessions(self.dir)
        self.assertEqual((s["chat"], s["file"]), ("chat-1", "s.jsonl"))
        self.assertAlmostEqual(s["cost"], 0.015)
        self.assertEqual(s["tokens"], {"input": 150, "output": 10, "cacheRead": 5, "cacheWrite": 0})
        self.assertEqual((s["user_messages"], s["assistant_messages"], s["tool_calls"]), (1, 2, 1))
        self.assertEqual((s["errors"], s["tool_errors"]), (1, 1))
        self.assertEqual(s["models"], ["m1", "m2"])
        self.assertEqual(s["first_request"], "Ci sono novità?")

    def test_closed_conversations_stay_listed_with_reason(self):
        """Dopo una chiusura (pi_harness) la vecchia trascrizione resta, con costi e motivo."""
        chat = os.path.join(self.dir, "chat-1")
        with open(os.path.join(chat, "t.jsonl"), "w") as f:
            f.write(json.dumps(ENTRIES[0]) + "\n")
        with open(os.path.join(chat, "conversazione.json"), "w") as f:
            json.dump({"chiusure": [{"data": "2026-11-10T10:00:00+0100", "motivo": "inattività",
                                     "trascrizione": "s.jsonl"}]}, f)
        by_file = {s["file"]: s for s in trascrizioni.list_sessions(self.dir)}
        self.assertEqual(set(by_file), {"s.jsonl", "t.jsonl"})
        self.assertEqual(by_file["s.jsonl"]["chiusura"], {"data": "2026-11-10T10:00:00+0100", "motivo": "inattività"})
        self.assertAlmostEqual(by_file["s.jsonl"]["cost"], 0.015)
        self.assertIsNone(by_file["t.jsonl"]["chiusura"])  # conversazione in corso
        self.assertIsNone(trascrizioni.read_session(self.dir, "chat-1", "conversazione.json"))

    def test_truncated_line_is_kept_as_invalid(self):
        entries = trascrizioni.read_session(self.dir, "chat-1", "s.jsonl")
        self.assertEqual(entries[-1], {"type": "invalid", "raw": "{troncata"})

    def test_only_session_files_are_readable(self):
        for chat, name in [("chat-1", "identita-portale.json"), ("..", "s.jsonl"), (".", "s.jsonl"),
                           ("chat-1", "../chat-1/s.jsonl"), ("chat-2", "s.jsonl")]:
            self.assertIsNone(trascrizioni.read_session(self.dir, chat, name), (chat, name))

    def test_missing_dir(self):
        self.assertEqual(trascrizioni.list_sessions(os.path.join(self.dir, "assente")), [])


CHAT = [
    {"type": "session", "timestamp": "2026-11-09T10:00:00.000Z"},
    {"type": "message", "timestamp": "2026-11-09T10:00:01.000Z",
     "message": {"role": "user", "content": [{"type": "text", "text": "Quanto devo pagare?"}]}},
    {"type": "message", "timestamp": "2026-11-09T10:00:02.000Z",
     "message": {"role": "assistant", "stopReason": "toolUse", "content": [
         {"type": "thinking", "thinking": "devo cercare"}, {"type": "text", "text": "Controllo…"},
         {"type": "toolCall", "id": "c1", "name": "portale_rate_da_pagare", "arguments": {}}]}},
    {"type": "message", "timestamp": "2026-11-09T10:00:03.000Z",
     "message": {"role": "toolResult", "toolCallId": "c1", "content": [{"type": "text", "text": "IBAN segreto"}]}},
    {"type": "message", "timestamp": "2026-11-09T10:00:04.000Z",
     "message": {"role": "assistant", "stopReason": "stop", "content": [{"type": "text", "text": "Deve pagare 120 €."}]}},
    {"type": "message", "timestamp": "2026-11-09T10:01:00.000Z",
     "message": {"role": "user", "content": [{"type": "text", "text": "Grazie"}]}},
    {"type": "message", "timestamp": "2026-11-09T10:01:01.000Z",
     "message": {"role": "assistant", "stopReason": "error", "errorMessage": "429", "content": []}},
    {"type": "message", "timestamp": "2026-11-09T10:02:00.000Z",
     "message": {"role": "user", "content": [{"type": "text", "text": "Ci sei?"}]}},
]


class ConversationTest(unittest.TestCase):
    def test_only_text_exchanged(self):
        conv = trascrizioni.conversation(CHAT)
        self.assertEqual([(m["role"], m["text"]) for m in conv], [
            ("user", "Quanto devo pagare?"), ("bot", "Deve pagare 120 €."),
            ("user", "Grazie"), ("bot", ""), ("user", "Ci sei?")])  # l'ultima è ancora senza risposta
        self.assertTrue(conv[3]["error"])
        self.assertNotIn("error", conv[1])
        dump = json.dumps(conv)
        for hidden in ("IBAN segreto", "devo cercare", "Controllo", "portale_rate_da_pagare"):
            self.assertNotIn(hidden, dump)


def _msg(ts, role, text):
    return {"type": "message", "timestamp": ts,
            "message": {"role": role, "stopReason": "stop", "content": [{"type": "text", "text": text}]}}


class PeopleTest(unittest.IsolatedAsyncioTestCase):
    """Pagina Condomini: chat raggruppate per identità CedHouse, conversazioni in ordine."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

        def chat(name, transcripts, identity=None, closures=None):
            path = os.path.join(self.dir, name)
            os.makedirs(path)
            for file, entries in transcripts.items():
                with open(os.path.join(path, file), "w") as f:
                    f.write("\n".join(json.dumps(e) for e in entries) + "\n")
            if identity is not None:
                with open(os.path.join(path, "identita-portale.json"), "w") as f:
                    f.write(identity if isinstance(identity, str) else json.dumps(identity))
            if closures:
                with open(os.path.join(path, "conversazione.json"), "w") as f:
                    json.dump({"chiusure": closures}, f)

        rossi = {"soggetto": "ROSSI MARIO", "condominio": "Anemoni 18", "tentativi": 0, "data": "2026-11-01"}
        # Stessa persona da Telegram e WhatsApp (spazi e maiuscole diversi): una sola voce
        chat("chat-123", {"vecchia.jsonl": [_msg("2026-11-01T09:00:00Z", "user", "Prima"),
                                            _msg("2026-11-01T09:00:05Z", "assistant", "Risposta 1")],
                          "nuova.jsonl": [_msg("2026-11-03T09:00:00Z", "user", "Seconda")]},
             rossi, [{"trascrizione": "vecchia.jsonl", "motivo": "inattività", "data": "2026-11-02"}])
        chat("chat-wa-39333", {"a.jsonl": [_msg("2026-11-02T09:00:00Z", "user", "Da WhatsApp"),
                                           _msg("2026-11-02T09:00:05Z", "assistant", "**Ok**")]},
             {**rossi, "soggetto": "Rossi  Mario", "condominio": "anemoni 18"})
        chat("chat-web-abc", {"a.jsonl": [_msg("2026-11-04T09:00:00Z", "user", "Chi sono?")]})
        chat("chat-web-bad", {"a.jsonl": [_msg("2026-10-01T09:00:00Z", "user", "Rotto")]}, "{non json")
        chat("chat-web-vuota", {}, rossi)  # nessuna trascrizione: non compare

    def tearDown(self):
        self.tmp.cleanup()

    def test_grouped_by_identity(self):
        people = trascrizioni.list_people(self.dir)
        self.assertEqual([p["key"] for p in people],
                         ["chat:chat-web-abc", "id:anemoni 18|rossi mario", "chat:chat-web-bad"])
        rossi = people[1]
        self.assertEqual([c["chat"] for c in rossi["chats"]], ["chat-123", "chat-wa-39333"])
        self.assertEqual([c["canale"] for c in rossi["chats"]], ["Telegram", "WhatsApp"])
        self.assertEqual((rossi["conversazioni"], rossi["messaggi"]), (3, 3))
        self.assertEqual(rossi["ultimo"]["text"], "Seconda")
        self.assertEqual(rossi["updated"], "2026-11-03T09:00:00Z")
        anon = people[0]
        self.assertIsNone(anon["soggetto"])
        self.assertEqual(anon["chats"][0]["canale"], "Chat web")
        self.assertIsNone(people[2]["condominio"])  # identità illeggibile = non identificato

    def test_messages_written_without_the_bot(self):
        """Coesistenza: i messaggi con il bot in pausa contano per la persona e si leggono come una conversazione."""
        for e in ({"id": "a", "role": "user", "text": "Grazie", "timestamp": "2026-11-05T09:00:00Z"},
                  {"id": "b", "role": "admin", "text": "Prego!", "timestamp": "2026-11-05T09:01:00Z"},
                  {"id": "b", "role": "admin", "text": "Prego!", "timestamp": "2026-11-05T09:01:00Z"}):
            trascrizioni.append_manual(self.dir, "wa-39333", e)
        trascrizioni.append_manual(self.dir, "wa-39444", {"id": "c", "role": "user", "text": "Solo qui",
                                                          "timestamp": "2026-11-06T09:00:00Z"})
        people = trascrizioni.list_people(self.dir)
        self.assertEqual(people[0]["chats"][0]["chat"], "chat-wa-39444")  # solo messaggi senza bot: compare
        rossi = next(p for p in people if p["key"] == "id:anemoni 18|rossi mario")
        self.assertEqual((rossi["conversazioni"], rossi["messaggi"]), (4, 4))
        self.assertEqual((rossi["ultimo"]["role"], rossi["ultimo"]["text"]), ("admin", "Prego!"))
        convs = trascrizioni.chat_conversations(self.dir, "chat-wa-39333")
        self.assertEqual([c["file"] for c in convs], ["a.jsonl", trascrizioni.MANUAL_FILE])
        self.assertEqual([m["text"] for m in convs[1]["messages"]], ["Grazie", "Prego!"])
        self.assertEqual(trascrizioni.clear_messages(self.dir, "chat-wa-39333"), 2)
        self.assertEqual(trascrizioni.chat_conversations(self.dir, "chat-wa-39333"), [])

    def test_chat_conversations_in_order_with_closures(self):
        convs = trascrizioni.chat_conversations(self.dir, "chat-123")
        self.assertEqual([c["file"] for c in convs], ["vecchia.jsonl", "nuova.jsonl"])
        self.assertEqual(convs[0]["chiusura"]["motivo"], "inattività")
        self.assertIsNone(convs[1]["chiusura"])
        self.assertEqual([m["text"] for m in convs[0]["messages"]], ["Prima", "Risposta 1"])
        for bad in ("..", ".", "chat-assente", "chat-123/../chat-123"):
            self.assertIsNone(trascrizioni.chat_conversations(self.dir, bad), bad)

    async def test_http(self):
        client = await client_for(self, FakeDashboard({1: self.dir}))
        people = await (await client.get("/api/people")).json()
        self.assertEqual(len(people), 3)
        self.assertNotIn("tentativi", json.dumps(people))
        r = await client.get("/api/chats/chat-wa-39333/conversation")
        self.assertEqual((await r.json())["conversazioni"][0]["messages"][1]["text"], "**Ok**")
        self.assertEqual((await client.get("/api/chats/chat-assente/conversation")).status, 404)
        empty = await client_for(self, FakeDashboard())
        self.assertEqual(await (await empty.get("/api/people")).json(), [])


class FakePool:
    def __init__(self):
        self.calls = []

    def exclusive(self, user_id, chat_id):
        pool = self

        class Ctx:
            async def __aenter__(self):
                pool.calls.append((user_id, chat_id))

            async def __aexit__(self, *exc):
                return False
        return Ctx()


class ClearTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.chat = os.path.join(self.dir, "chat-web-abc")
        os.makedirs(self.chat)
        for name in ("a.jsonl", "b.jsonl"):
            with open(os.path.join(self.chat, name), "w") as f:
                f.write(json.dumps(CHAT[1]) + "\n")
        with open(os.path.join(self.chat, "identita-portale.json"), "w") as f:
            json.dump({"soggetto": "ROSSI MARIO", "condominio": "Anemoni 18", "tentativi": 1, "data": "2026-11-09"}, f)
        with open(os.path.join(self.chat, "segnalazioni-gestendo.json"), "w") as f:
            f.write("[]")

    def tearDown(self):
        self.tmp.cleanup()

    def test_identity_only(self):
        self.assertEqual(trascrizioni.read_identity(self.dir, "chat-web-abc")["soggetto"], "ROSSI MARIO")
        self.assertTrue(trascrizioni.clear_identity(self.dir, "chat-web-abc"))
        self.assertFalse(trascrizioni.clear_identity(self.dir, "chat-web-abc"))
        self.assertIsNone(trascrizioni.read_identity(self.dir, "chat-web-abc"))
        self.assertEqual(sorted(os.listdir(self.chat)), ["a.jsonl", "b.jsonl", "segnalazioni-gestendo.json"])

    def test_messages_only(self):
        self.assertEqual(trascrizioni.clear_messages(self.dir, "chat-web-abc"), 2)
        self.assertEqual(sorted(os.listdir(self.chat)), ["identita-portale.json", "segnalazioni-gestendo.json"])

    def test_invalid_chat_names(self):
        for chat in ("..", ".", "chat-", "altro", "chat-../x", "chat-assente"):
            self.assertIsNone(trascrizioni.clear_messages(self.dir, chat), chat)
            self.assertIsNone(trascrizioni.clear_identity(self.dir, chat), chat)

    async def _client(self, pool):
        return await client_for(self, FakeDashboard({1: self.dir}, pool))

    async def test_http_stops_pi_then_deletes(self):
        pool = FakePool()
        client = await self._client(pool)
        r = await client.delete("/api/chats/chat-web-abc/identity")
        self.assertEqual((r.status, await r.json()), (200, {"removed": True}))
        r = await client.delete("/api/chats/chat-web-abc/messages")
        self.assertEqual((r.status, await r.json()), (200, {"removed_files": 2}))
        self.assertEqual(pool.calls, [(1, "web-abc"), (1, "web-abc")])  # Pi della chat fermato prima di ogni cancellazione
        r = await client.delete("/api/chats/chat-assente/messages")
        self.assertEqual(r.status, 404)

    async def test_http_rejects_other_origins(self):
        client = await self._client(FakePool())
        r = await client.delete("/api/chats/chat-web-abc/messages", headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status, 403)
        r = await client.delete("/api/chats/chat-web-abc/messages", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(r.status, 403)
        self.assertEqual(len(os.listdir(self.chat)), 4)

    async def test_session_api_shows_identity_and_conversation(self):
        client = await self._client(FakePool())
        conv = await (await client.get("/api/conversations/chat-web-abc/a.jsonl")).json()
        self.assertEqual(conv["identity"]["condominio"], "Anemoni 18")
        self.assertTrue(conv["can_clear"])
        self.assertEqual(conv["messages"][0]["text"], "Quanto devo pagare?")
        for page in ("/", "/accesso.css", "/pagine.css", "/comune.js", "/gestione.js", "/configurazione.js"):
            self.assertEqual((await client.get(page)).status, 200, page)
        for missing in ("/api/messages", "/configurazione.html", "/dashboard.py", "/sessioni.js", "/amministrazione.js", "/whatsapp"):
            self.assertEqual((await client.get(missing)).status, 404, missing)
        self.assertIn("text/css", (await client.get("/pagine.css")).headers["Content-Type"])
        for old, new in (("/configurazione", "./"), ("/conversazioni", "./#conversazioni"),
                         ("/condomini", "./#condomini"), ("/documenti", "./#documenti")):
            r = await client.get(old, allow_redirects=False)
            self.assertEqual((r.status, r.headers["Location"]), (302, new), old)

    async def test_costs_and_internals_are_only_for_the_admin(self):
        with open(os.path.join(self.chat, "c.jsonl"), "w") as f:
            f.write("\n".join(json.dumps(e) for e in ENTRIES) + "\n")
        client = await self._client(FakePool())
        for path in ("/sessioni", "/api/sessions", "/api/sessions/chat-web-abc/c.jsonl"):
            self.assertEqual((await client.get(path)).status, 404, path)
        listed = await (await client.get("/api/conversations")).json()
        self.assertEqual({tuple(sorted(c)) for c in listed},
                         {("chat", "chiusura", "file", "first_request", "updated", "user_messages")})
        detail = await (await client.get("/api/conversations/chat-web-abc/c.jsonl")).text()
        for hidden in ("cost", "usage", "toolCall", "m1"):
            self.assertNotIn(hidden, detail)


class IsolationTest(unittest.IsolatedAsyncioTestCase):
    """Ogni richiesta vale per l'amministratore della sessione."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dirs = {n: os.path.join(self.tmp.name, str(n)) for n in (1, 2)}
        for n, d in self.dirs.items():
            os.makedirs(os.path.join(d, f"chat-web-{n}"))
            with open(os.path.join(d, f"chat-web-{n}", "a.jsonl"), "w") as f:
                f.write(json.dumps(CHAT[1]) + "\n")
        self.pool = FakePool()
        self.dash = FakeDashboard(self.dirs, self.pool)

    async def test_sees_only_own_data(self):
        for me, other in ((1, 2), (2, 1)):
            c = await client_for(self, self.dash, me)
            self.assertEqual([s["chat"] for s in await (await c.get("/api/conversations")).json()], [f"chat-web-{me}"])
            self.assertEqual((await c.get("/api/status")).status, 200)
            self.assertEqual((await (await c.get("/api/status")).json())["user"], me)
            for path in (f"/api/conversations/chat-web-{other}/a.jsonl",
                         f"/api/chats/chat-web-{other}/conversation", f"/api/conversations/..%2f{other}%2fchat-web-{other}/a.jsonl"):
                self.assertEqual((await c.get(path)).status, 404, path)
            self.assertEqual((await c.delete(f"/api/chats/chat-web-{other}/messages")).status, 404)
        self.assertEqual(self.pool.calls, [])

    async def test_login_required(self):
        c = await client_for(self, self.dash, 0)
        for path in ("/api/status", "/api/conversations", "/api/people", "/api/documents", "/api/config", "/api/schema"):
            self.assertEqual((await c.get(path)).status, 401, path)
        for path in ("/", "/conversazioni", "/configurazione", "/configurazione.js"):
            r = await c.get(path, allow_redirects=False)
            self.assertEqual((r.status, r.headers["Location"]), (302, "login"), path)
        for path in ("/api/save", "/api/check", "/api/test/email", "/api/password"):
            self.assertEqual((await c.post(path, json={})).status, 401, path)
        self.assertEqual((await c.get("/login")).status, 200)

    async def test_disabled_account_is_out(self):
        c = await client_for(self, self.dash, 1)
        self.dash.registry.tenants[1].attivo = False
        self.dash.registry.refresh = mock.AsyncMock()
        self.assertEqual((await c.get("/api/conversations")).status, 401)

    async def test_provisional_password_must_be_changed_first(self):
        self.dash.must_change = {1}
        c = await client_for(self, self.dash, 1)
        self.assertEqual((await c.get("/api/conversations")).status, 401)
        r = await c.get("/", allow_redirects=False)
        self.assertEqual(r.headers["Location"], "login?cambia=1")
        self.assertEqual((await c.post("/api/password", json={"vecchia": "x", "nuova": "corta"})).status, 400)

    async def test_settings(self):
        c1, c2 = await client_for(self, self.dash, 1), await client_for(self, self.dash, 2)
        values = {"EMAIL_ENABLED": "true", "email.host": "imap.a.it", "email.username": "a@a.it",
                  "email.password": "segretissima", "PI_MODEL": "x", "OPENROUTER_API_KEY": "y"}
        r = await c1.post("/api/save", json={"values": values})
        self.assertTrue((await r.json())["ok"])
        self.assertEqual(self.dash.settings[1]["email.password"], "segretissima")
        self.assertNotIn("PI_MODEL", self.dash.settings[1])  # le impostazioni dell'admin non si toccano da qui
        data = await (await c1.get("/api/config")).json()
        self.assertIn("email.password", data["secrets_set"])
        self.assertNotIn("segretissima", json.dumps(data))
        self.assertEqual((await (await c2.get("/api/config")).json())["values"]["email.username"], "")
        self.assertNotIn(2, self.dash.settings)
        keys = {f["key"] for s in (await (await c1.get("/api/schema")).json())["sections"] for f in s.get("fields", [])}
        self.assertFalse(keys & {"PI_MODEL", "OPENROUTER_API_KEY", "WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "LOG_LEVEL"})

    async def test_star_needs_a_reserved_whatsapp_number(self):
        c = await client_for(self, self.dash, 1)
        body = {"values": {"WHATSAPP_ENABLED": "true", "WHATSAPP_ALLOWED_SENDERS": "*"}}
        r = await c.post("/api/save", json=body)
        self.assertEqual(r.status, 422)
        self.assertIn("WHATSAPP_ALLOWED_SENDERS", (await r.json())["errors"])
        self.dash.registry.tenants[1].phone_number_id = "777777"
        self.assertEqual((await c.post("/api/save", json=body)).status, 200)


class ExclusiveTest(unittest.IsolatedAsyncioTestCase):
    async def test_stops_process_and_holds_lock(self):
        import asyncio
        from condominio.pi_harness import SessionPool
        pool = SessionPool(registry(tenant(1)))
        session = pool.get(1, "42")
        session.process = await asyncio.create_subprocess_exec("sleep", "30")
        async with pool.exclusive(1, "42"):
            self.assertFalse(session.alive)
            self.assertTrue(session.lock.locked())  # nessun nuovo messaggio può riavviare Pi
        self.assertFalse(session.lock.locked())

    async def test_timeout_while_busy(self):
        from condominio.pi_harness import SessionPool
        pool = SessionPool(registry(tenant(1)))
        session = pool.get(1, "7")
        await session.lock.acquire()  # risposta in corso
        with self.assertRaises(TimeoutError):
            async with pool.exclusive(1, "7", timeout=0.05):
                pass
        session.lock.release()


class FakeRedis:
    """Il minimo di redis.asyncio letto da DocumentArchive (stesse chiavi di documents.py)."""

    def __init__(self, hashes=None, lists=None, kv=None, broken=False):
        self.hashes, self.lists, self.kv, self.broken = hashes or {}, lists or {}, kv or {}, broken

    def _check(self):
        if self.broken:
            raise ConnectionError("Redis giù")

    async def scan_iter(self, match=None, count=None):
        self._check()
        for k in list(self.hashes) + list(self.lists) + list(self.kv) + ["documento:sorgente:abc"]:
            yield k.encode()

    async def hgetall(self, k):
        self._check()
        return {a.encode(): b.encode() for a, b in self.hashes.get(k, {}).items()}

    async def get(self, k):
        self._check()
        v = self.kv.get(k)
        return v.encode() if v is not None else None

    async def llen(self, k):
        return len(self.lists.get(k, []))

    async def lrange(self, k, start, end):
        return [x.encode() for x in self.lists.get(k, [])[start:]]


U1 = "11111111-2222-4333-8444-555555555555"
U2 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


class DocumentsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        with open(os.path.join(self.dir, f"{U1}.pdf"), "wb") as f:
            f.write(b"%PDF-1.4 finto")
        with open(os.path.join(self.dir, f"{U1}.md"), "w") as f:
            f.write("# Verbale\n\nApprovato.")
        with open(os.path.join(self.dir, f"{U2}.html"), "w") as f:
            f.write("<script>alert(1)</script>")
        with open(os.path.join(self.tmp.name, "..", "segreto.txt"), "w") as f:
            f.write("non esporre")
        self.addCleanup(os.remove, os.path.join(self.tmp.name, "..", "segreto.txt"))

        def h(uid, **kw):
            base = {"uuid": uid, "nome": "Verbale 2020.pdf", "mime": "application/pdf", "richiedente": "Rossi Mario",
                    "chat_id": "web-abc", "conversione": "modello", "modello": "google/gemini-3.1-flash-lite",
                    "pagine": "2", "dimensione_byte": "14", "creato": "2026-11-10T10:00:00+00:00",
                    "file_originale": f"/data/documenti-scaricati/{uid}.pdf",
                    "file_markdown": f"/data/documenti-scaricati/{uid}.md",
                    "sorgente": json.dumps({"metodo": "scarica_documento", "parametri": {"id_allegato": "A1", "condominio": "Via Esempio 10"}})}
            base.update(kw)
            return base

        self.redis = FakeRedis(
            hashes={f"documento:{U1}": h(U1, recuperi_archivio="3", ultimo_recupero="2026-11-10T12:00:00+00:00"),
                    f"documento:{U2}": h(U2, nome="pagina.html", mime="text/html", creato="2026-11-10T11:00:00+00:00",
                                        file_originale=f"/altrove/{U2}.html", file_markdown="/etc/passwd",
                                        conversione="nessuna")},
            lists={f"documento:{U1}:accessi": [json.dumps({"richiedente": "Rossi Mario", "chat_id": "web-abc", "data": "1",
                                                          "fonte": "cedhouse"}),
                                               json.dumps({"richiedente": "Bianchi Anna", "chat_id": "web-def", "data": "2",
                                                          "fonte": "archivio"})]},
            kv={f"documento:{U1}:markdown": "# Verbale\n\nApprovato (da Redis)."})
        self.archive = dashboard.DocumentArchive(self.redis, self.dir)

    async def _client(self, documents):
        return await client_for(self, FakeDashboard(documents=documents))

    async def test_list_and_detail(self):
        client = await self._client(self.archive)
        data = await (await client.get("/api/documents")).json()
        self.assertTrue(data["configurato"])
        self.assertEqual([d["uuid"] for d in data["documenti"]], [U2, U1])  # più recenti prima, niente chiavi "sorgente"
        d1 = data["documenti"][1]
        self.assertEqual((d1["richiedente"], d1["chat_id"], d1["accessi"], d1["pagine"]), ("Rossi Mario", "web-abc", 2, 2))
        self.assertEqual(d1["sorgente"]["metodo"], "scarica_documento")
        self.assertNotIn("markdown", d1)
        self.assertEqual((d1["recuperi_archivio"], d1["ultimo_recupero"]), (3, "2026-11-10T12:00:00+00:00"))
        self.assertEqual(data["documenti"][0]["recuperi_archivio"], 0)  # mai recuperato dall'archivio

        doc = await (await client.get(f"/api/documents/{U1}")).json()
        self.assertEqual(doc["markdown"], "# Verbale\n\nApprovato (da Redis).")  # Redis prima del file
        self.assertEqual(doc["recuperi_archivio"], 3)
        self.assertEqual([a["fonte"] for a in doc["accessi"]], ["archivio", "cedhouse"])
        self.assertTrue(doc["originale_disponibile"])
        self.assertEqual([a["chat_id"] for a in doc["accessi"]], ["web-def", "web-abc"])
        self.assertEqual((await client.get("/documenti")).status, 200)

    async def test_original_and_markdown_files(self):
        client = await self._client(self.archive)
        r = await client.get(f"/api/documents/{U1}/originale")
        self.assertEqual((r.status, await r.read()), (200, b"%PDF-1.4 finto"))
        self.assertEqual(r.headers["Content-Type"], "application/pdf")
        self.assertTrue(r.headers["Content-Disposition"].startswith("inline"))
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        r = await client.get(f"/api/documents/{U1}/originale?scarica=1")
        self.assertTrue(r.headers["Content-Disposition"].startswith("attachment"))
        r = await client.get(f"/api/documents/{U1}/markdown")
        self.assertEqual(await r.text(), "# Verbale\n\nApprovato (da Redis).")
        del self.redis.kv[f"documento:{U1}:markdown"]  # documento archiviato prima: si legge il file
        r = await client.get(f"/api/documents/{U1}/markdown")
        self.assertEqual(await r.text(), "# Verbale\n\nApprovato.")
        self.assertIn("Verbale 2020.md", r.headers["Content-Disposition"])

    async def test_unsafe_files_are_never_served_inline_or_outside_the_volume(self):
        client = await self._client(self.archive)
        # HTML: mai mostrato nel browser dell'amministrazione (potrebbe eseguire script)
        r = await client.get(f"/api/documents/{U2}/originale")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.headers["Content-Type"], "application/octet-stream")
        self.assertTrue(r.headers["Content-Disposition"].startswith("attachment"))
        # Il percorso in Redis (/etc/passwd) non conta: si legge solo <uuid>.<ext> nella cartella dei documenti
        doc = await (await client.get(f"/api/documents/{U2}")).json()
        self.assertIsNone(doc["markdown"])
        self.assertEqual((await client.get(f"/api/documents/{U2}/markdown")).status, 404)
        for bad in ("../segreto", "documento:x", "%2e%2e%2fsegreto.txt", U2.upper(), "12345"):
            self.assertEqual((await client.get(f"/api/documents/{bad}/originale")).status, 404, bad)
            self.assertEqual((await client.get(f"/api/documents/{bad}")).status, 404, bad)

    async def test_not_configured_or_redis_down(self):
        client = await self._client(None)
        self.assertEqual(await (await client.get("/api/documents")).json(), {"configurato": False, "documenti": []})
        self.assertEqual((await client.get(f"/api/documents/{U1}")).status, 503)
        client = await self._client(dashboard.DocumentArchive(FakeRedis(broken=True), self.dir))
        r = await client.get("/api/documents")
        self.assertEqual(r.status, 503)
        self.assertIn("Redis", await r.text())


if __name__ == "__main__":
    unittest.main()
