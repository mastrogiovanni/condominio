"""Test della lettura della configurazione da OpenBao (server finto, nessun container).
Esecuzione: ./tests/run.sh"""
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import openbao_env  # noqa: E402

SECRETS = {
    "condominio/data/common": {"LOG_LEVEL": "DEBUG"},
    "condominio/data/telegram": {"BOT_API_KEY": "123:abc", "ALLOWED_CHAT_IDS": "-100"},
}


class FakeBao(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/v1/auth/approle/login" and body == {"role_id": "rid", "secret_id": "sid"}:
            return self._send(200, {"auth": {"client_token": "tok"}})
        self._send(400, {"errors": ["invalid role or secret ID"]})

    def do_GET(self):
        if self.headers.get("X-Vault-Token") != "tok":
            return self._send(403, {"errors": ["permission denied"]})
        path = self.path.removeprefix("/v1/")
        if path in SECRETS:
            return self._send(200, {"data": {"data": SECRETS[path], "metadata": {}}})
        self._send(404, {"errors": []})


class TestOpenBao(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeBao)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addr = f"http://127.0.0.1:{cls.server.server_port}"
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name) / "openbao" / "approle" / "telegram"
        d.mkdir(parents=True)
        (d / "role_id").write_text("rid\n")
        (d / "secret_id").write_text("sid\n")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def env(self, **kw):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("BAO_")}
        return mock.patch.dict(os.environ, {**clean, **kw}, clear=True)

    def test_noop_without_addr_or_role(self):
        with self.env():
            self.assertEqual(openbao_env.fetch(), {})
        with self.env(BAO_ADDR=self.addr):  # solo BAO_ADDR, come nel .env del progetto
            self.assertEqual(openbao_env.fetch(), {})

    def test_approle_and_paths(self):
        with self.env(BAO_ADDR=self.addr, BAO_ROLE="telegram"):
            # whatsapp non esiste (404): ignorato
            self.assertEqual(openbao_env.fetch(self.tmp.name),
                             {"LOG_LEVEL": "DEBUG", "BOT_API_KEY": "123:abc", "ALLOWED_CHAT_IDS": "-100"})
            with mock.patch.dict(os.environ, {"BAO_SECRET_PATHS": "telegram,whatsapp"}):
                self.assertNotIn("LOG_LEVEL", openbao_env.fetch(self.tmp.name))

    def test_load_fills_only_missing(self):
        with self.env(BAO_ADDR=self.addr, BAO_TOKEN="tok", BAO_SECRET_PATHS="telegram",
                      BOT_API_KEY="dall-ambiente", ALLOWED_CHAT_IDS=""):
            self.assertEqual(openbao_env.load(), 1)
            self.assertEqual(os.environ["BOT_API_KEY"], "dall-ambiente")
            self.assertEqual(os.environ["ALLOWED_CHAT_IDS"], "-100")

    def test_errors(self):
        with self.env(BAO_ADDR=self.addr, BAO_TOKEN="sbagliato", BAO_SECRET_PATHS="telegram"):
            with self.assertRaises(openbao_env.OpenBaoError):
                openbao_env.fetch()
        with self.env(BAO_ADDR="http://127.0.0.1:9", BAO_TOKEN="tok", BAO_SECRET_PATHS="x", BAO_WAIT="0"):
            with self.assertRaises(openbao_env.OpenBaoError):
                openbao_env.fetch()

    def test_mcp_copy_identical(self):
        self.assertEqual((ROOT / "openbao_env.py").read_text(),
                         (ROOT / "mcp/src/cedhouse_mcp/openbao_env.py").read_text())

    def test_roles_match_bootstrap(self):
        line = re.search(r'^ROLES="([^"]+)"', (ROOT / "openbao/bootstrap.sh").read_text(), re.M).group(1)
        roles = {r.split(":")[0]: r.split(":")[1].split(",") for r in line.split()}
        self.assertEqual(roles, openbao_env.ROLE_PATHS)

    def test_compose_roles(self):
        compose = (ROOT / "compose.yaml").read_text()
        for role in re.findall(r"BAO_ROLE: (\w+)", compose):
            self.assertIn(role, openbao_env.ROLE_PATHS)

    def test_import_mapping(self):
        from openbao_import_env import path_for
        cases = {
            "OPENROUTER_API_KEY": "llm", "ANTHROPIC_API_KEY": "llm", "PI_MODEL": "llm",
            "BOT_API_KEY": "telegram", "ALLOWED_USER_IDS": "telegram", "TELEGRAM_ENABLED": "telegram",
            "WHATSAPP_ALLOWED_SENDERS": "whatsapp", "WEBCHAT_ACCESS_CODE": "webchat", "EMAIL_ENABLED": "email",
            "CEDHOUSE_PASSWORD": "cedhouse", "CEDHOUSE_SOGGETTO": "mcp", "GESTENDO_AMMINISTRATORE": "gestendo",
            "GESTENDO_SOLA_LETTURA": "mcp", "DASHBOARD_BASIC_AUTH": "compose", "POSTGRES_PASSWORD": "compose",
            "LOG_LEVEL": "common", "RATE_LIMIT_DAILY": "core", "BAO_ADDR": None,
        }
        for key, expected in cases.items():
            self.assertEqual(path_for(key), expected, key)
        self.assertEqual(path_for("CEDHOUSE_USERNAME", from_mcp=True), "mcp")


if __name__ == "__main__":
    unittest.main()
