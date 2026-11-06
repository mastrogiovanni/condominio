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


if __name__ == "__main__":
    unittest.main()
