"""Ispezione delle sessioni Pi dalla dashboard: totali e accesso ai soli file di sessione."""
import json
import os
import tempfile
import unittest

import dashboard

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
        [s] = dashboard.list_sessions(self.dir)
        self.assertEqual((s["chat"], s["file"]), ("chat-1", "s.jsonl"))
        self.assertAlmostEqual(s["cost"], 0.015)
        self.assertEqual(s["tokens"], {"input": 150, "output": 10, "cacheRead": 5, "cacheWrite": 0})
        self.assertEqual((s["user_messages"], s["assistant_messages"], s["tool_calls"]), (1, 2, 1))
        self.assertEqual((s["errors"], s["tool_errors"]), (1, 1))
        self.assertEqual(s["models"], ["m1", "m2"])
        self.assertEqual(s["first_request"], "Ci sono novità?")

    def test_truncated_line_is_kept_as_invalid(self):
        entries = dashboard.read_session(self.dir, "chat-1", "s.jsonl")
        self.assertEqual(entries[-1], {"type": "invalid", "raw": "{troncata"})

    def test_only_session_files_are_readable(self):
        for chat, name in [("chat-1", "identita-portale.json"), ("..", "s.jsonl"), (".", "s.jsonl"),
                           ("chat-1", "../chat-1/s.jsonl"), ("chat-2", "s.jsonl")]:
            self.assertIsNone(dashboard.read_session(self.dir, chat, name), (chat, name))

    def test_missing_dir(self):
        self.assertEqual(dashboard.list_sessions(os.path.join(self.dir, "assente")), [])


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
        conv = dashboard.conversation(CHAT)
        self.assertEqual([(m["role"], m["text"]) for m in conv], [
            ("user", "Quanto devo pagare?"), ("bot", "Deve pagare 120 €."),
            ("user", "Grazie"), ("bot", ""), ("user", "Ci sei?")])  # l'ultima è ancora senza risposta
        self.assertTrue(conv[3]["error"])
        self.assertNotIn("error", conv[1])
        dump = json.dumps(conv)
        for hidden in ("IBAN segreto", "devo cercare", "Controllo", "portale_rate_da_pagare"):
            self.assertNotIn(hidden, dump)


class FakePool:
    def __init__(self):
        self.calls = []

    def exclusive(self, chat_id):
        pool = self

        class Ctx:
            async def __aenter__(self):
                pool.calls.append(chat_id)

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
        self.assertEqual(dashboard.read_identity(self.dir, "chat-web-abc")["soggetto"], "ROSSI MARIO")
        self.assertTrue(dashboard.clear_identity(self.dir, "chat-web-abc"))
        self.assertFalse(dashboard.clear_identity(self.dir, "chat-web-abc"))
        self.assertIsNone(dashboard.read_identity(self.dir, "chat-web-abc"))
        self.assertEqual(sorted(os.listdir(self.chat)), ["a.jsonl", "b.jsonl", "segnalazioni-gestendo.json"])

    def test_messages_only(self):
        self.assertEqual(dashboard.clear_messages(self.dir, "chat-web-abc"), 2)
        self.assertEqual(sorted(os.listdir(self.chat)), ["identita-portale.json", "segnalazioni-gestendo.json"])

    def test_invalid_chat_names(self):
        for chat in ("..", ".", "chat-", "altro", "chat-../x", "chat-assente"):
            self.assertIsNone(dashboard.clear_messages(self.dir, chat), chat)
            self.assertIsNone(dashboard.clear_identity(self.dir, chat), chat)

    async def _client(self, pool):
        from aiohttp.test_utils import TestClient, TestServer
        client = TestClient(TestServer(dashboard.build_app(lambda: {}, self.dir, pool)))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def test_http_stops_pi_then_deletes(self):
        pool = FakePool()
        client = await self._client(pool)
        r = await client.delete("/api/chats/chat-web-abc/identity")
        self.assertEqual((r.status, await r.json()), (200, {"removed": True}))
        r = await client.delete("/api/chats/chat-web-abc/messages")
        self.assertEqual((r.status, await r.json()), (200, {"removed_files": 2}))
        self.assertEqual(pool.calls, ["web-abc", "web-abc"])  # Pi della chat fermato prima di ogni cancellazione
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
        data = await (await client.get("/api/sessions/chat-web-abc/a.jsonl")).json()
        self.assertEqual(data["identity"]["condominio"], "Anemoni 18")
        self.assertTrue(data["can_clear"])
        conv = await (await client.get("/api/conversations/chat-web-abc/a.jsonl")).json()
        self.assertEqual(conv["messages"][0]["text"], "Quanto devo pagare?")
        for page in ("/", "/whatsapp", "/sessioni", "/conversazioni", "/admin.css", "/admin.js"):
            self.assertEqual((await client.get(page)).status, 200, page)
        for missing in ("/api/messages", "/home.html", "/dashboard.py", "/admin.html"):
            self.assertEqual((await client.get(missing)).status, 404, missing)
        self.assertIn("text/css", (await client.get("/admin.css")).headers["Content-Type"])


class ExclusiveTest(unittest.IsolatedAsyncioTestCase):
    async def test_stops_process_and_holds_lock(self):
        import asyncio
        from pi_harness import SessionPool
        pool = SessionPool()
        session = pool.get("42")
        session.process = await asyncio.create_subprocess_exec("sleep", "30")
        async with pool.exclusive("42"):
            self.assertFalse(session.alive)
            self.assertTrue(session.lock.locked())  # nessun nuovo messaggio può riavviare Pi
        self.assertFalse(session.lock.locked())

    async def test_timeout_while_busy(self):
        from pi_harness import SessionPool
        pool = SessionPool()
        session = pool.get("7")
        await session.lock.acquire()  # risposta in corso
        with self.assertRaises(TimeoutError):
            async with pool.exclusive("7", timeout=0.05):
                pass
        session.lock.release()


if __name__ == "__main__":
    unittest.main()
