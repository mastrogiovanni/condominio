"""Configurazione guidata: scrittura di .env/email.toml, convalida, segreti e accesso solo locale."""
import os
import stat
import tempfile
import tomllib
import unittest

from aiohttp.test_utils import TestClient, TestServer
from dotenv import dotenv_values

import configurazione as C


def complete_values(store: C.Store) -> dict:
    v = store.load()
    v.update({"PUBLIC_HOST": "chat.example.org", "ACME_EMAIL": "admin@example.org",
              "OPENROUTER_API_KEY": "sk-or-v1-abc", "WEBCHAT_ACCESS_CODE": "K7P2Q"})
    return v


class EnvFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = C.Store(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_quoting_round_trip(self):
        values = ["semplice", "con spazio", "a$b#c", "x'y", 'q"uote\\s', "", "*", "https://x.y/z?a=1"]
        with open(self.store.env_path, "w") as f:
            for i, v in enumerate(values):
                f.write(f"K{i}={C.env_quote(v)}\n")
        read = dotenv_values(self.store.env_path)
        self.assertEqual([read[f"K{i}"] for i in range(len(values))], values)
        for bad in ("a\nb", "x'$y"):
            with self.assertRaises(ValueError):
                C.env_quote(bad)

    def test_first_run_defaults(self):
        self.assertTrue(self.store.first_run())
        v = self.store.load()
        self.assertEqual(v["TELEGRAM_ENABLED"], "false")  # initial: spento finché non lo si configura
        self.assertEqual(v["WEBCHAT_ENABLED"], "true")
        self.assertEqual(v["WHATSAPP_PROVIDER"], "cloud")
        self.assertEqual(v["PI_PROVIDER"], "openrouter")

    def test_existing_env_uses_runtime_defaults_and_keeps_unknown(self):
        with open(self.store.env_path, "w") as f:
            f.write("PUBLIC_HOST=a.example.org\nWHATSAPP_REPLY_DELAY_MS=900\nPI_ENV_PASSTHROUGH=OPENROUTER_API_KEY,EXTRA\n")
        v = self.store.load()
        self.assertEqual(v["WHATSAPP_ENABLED"], "true")  # assente = acceso, come in compose.yaml
        self.assertEqual(v["WHATSAPP_PROVIDER"], "baileys")
        self.assertFalse(self.store.completed())
        v["PI_PROVIDER"] = "anthropic"
        self.store.save(v, completed=True)
        env = dotenv_values(self.store.env_path)
        self.assertEqual(env["WHATSAPP_REPLY_DELAY_MS"], "900")
        self.assertEqual(env["PI_ENV_PASSTHROUGH"], "ANTHROPIC_API_KEY,EXTRA")
        self.assertEqual(env["SETUP_COMPLETED"], "true")
        self.assertTrue(self.store.completed())
        self.assertTrue(os.path.isfile(self.store.env_path + ".bak"))
        self.assertEqual(stat.S_IMODE(os.stat(self.store.env_path).st_mode), 0o600)

    def test_save_and_reload_is_stable(self):
        v = complete_values(self.store)
        v.update({"EMAIL_ENABLED": "true", "email.username": "a@b.it", "email.password": 'p"w$', "email.port": "993",
                  "GESTENDO_ENABLED": "true", "GESTENDO_USERNAME": "u", "GESTENDO_PASSWORD": "p w"})
        self.store.save(v, completed=False)
        self.assertEqual(self.store.load(), v)
        env = dotenv_values(self.store.env_path)
        self.assertEqual(env["COMPOSE_PROFILES"], "email")
        self.assertEqual(env["EMAIL_DRAFTS_ENABLED"], "true")
        self.assertNotIn("RATE_LIMIT_MESSAGES", env)  # vuoto = commentato, non "RATE_LIMIT_MESSAGES="
        with open(self.store.email_path, "rb") as f:
            toml = tomllib.load(f)
        self.assertEqual(toml["imap"]["password"], 'p"w$')
        self.assertEqual(toml["imap"]["port"], 993)
        v["EMAIL_ENABLED"] = "false"
        self.store.save(v, completed=False)
        self.assertNotIn("COMPOSE_PROFILES", dotenv_values(self.store.env_path))
        self.assertEqual(self.store.load()["EMAIL_ENABLED"], "false")

    def test_merge_keeps_and_clears_secrets(self):
        stored = {"BOT_API_KEY": "123:abc", "PUBLIC_HOST": "x.org"}
        self.assertEqual(C.merge(stored, {"BOT_API_KEY": "", "PUBLIC_HOST": " y.org "})["BOT_API_KEY"], "123:abc")
        self.assertEqual(C.merge(stored, {"PUBLIC_HOST": " y.org "})["PUBLIC_HOST"], "y.org")
        self.assertEqual(C.merge(stored, {}, clear=["BOT_API_KEY"])["BOT_API_KEY"], "")
        self.assertEqual(C.merge({}, {"WEBCHAT_ACCESS_CODE": "k7p2q"})["WEBCHAT_ACCESS_CODE"], "K7P2Q")
        self.assertEqual(C.merge({}, {"ALLOWED_USER_IDS": " 1 , 2,,"})["ALLOWED_USER_IDS"], "1,2")


class ValidateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.v = complete_values(C.Store(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_complete_has_no_errors(self):
        r = C.validate(self.v)
        self.assertEqual(r["errors"], {})
        self.assertEqual(r["status"]["telegram"], "off")
        self.assertEqual(r["status"]["web"], "ok")

    def test_required_only_when_visible(self):
        self.v["OPENROUTER_API_KEY"] = ""
        self.assertIn("OPENROUTER_API_KEY", C.validate(self.v)["errors"])
        self.v["PI_PROVIDER"] = "anthropic"
        errors = C.validate(self.v)["errors"]
        self.assertNotIn("OPENROUTER_API_KEY", errors)
        self.assertIn("ANTHROPIC_API_KEY", errors)
        self.v["TELEGRAM_ENABLED"] = "true"
        self.assertIn("BOT_API_KEY", C.validate(self.v)["errors"])

    def test_formats(self):
        self.v.update({"PUBLIC_HOST": "https://x.org", "WEBCHAT_ACCESS_CODE": "ABC", "PI_PROVIDER": "openrouter",
                       "WHATSAPP_ENABLED": "true", "WHATSAPP_PROVIDER": "baileys",
                       "WHATSAPP_ALLOWED_SENDERS": "+39 333", "RATE_LIMIT_DAILY": "0"})
        errors = C.validate(self.v)["errors"]
        self.assertEqual(set(errors), {"PUBLIC_HOST", "WEBCHAT_ACCESS_CODE", "WHATSAPP_ALLOWED_SENDERS", "RATE_LIMIT_DAILY"})
        self.v["WHATSAPP_ALLOWED_SENDERS"] = "*"
        self.assertNotIn("WHATSAPP_ALLOWED_SENDERS", C.validate(self.v)["errors"])

    def test_cedhouse_needs_credentials_or_cookie(self):
        self.v["CEDHOUSE_ENABLED"] = "true"
        self.assertIn("CEDHOUSE_USERNAME", C.validate(self.v)["errors"])
        self.v["CEDHOUSE_PHPSESSID"] = "abc"
        self.assertEqual(C.validate(self.v)["errors"], {})


class ServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = C.Store(self.tmp.name)
        self.client = TestClient(TestServer(C.build_app(self.store)))
        await self.client.start_server()
        self.origin = f"http://{self.client.host}:{self.client.port}"

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def post(self, path, body, **headers):
        return await self.client.post(path, json=body, headers={"Origin": self.origin, **headers})

    async def test_only_local_host(self):
        r = await self.client.get("/api/config", headers={"Host": "attacker.example"})
        self.assertEqual(r.status, 403)
        r = await self.client.get("/api/config", headers={"Host": "localhost:8088"})
        self.assertEqual(r.status, 200)

    async def test_cross_origin_post_rejected(self):
        r = await self.client.post("/api/save", json={"values": {}}, headers={"Origin": "http://evil.example"})
        self.assertEqual(r.status, 403)
        self.assertFalse(os.path.exists(self.store.env_path))

    async def test_save_finish_and_secrets_not_returned(self):
        values = complete_values(self.store)
        r = await self.post("/api/save", {"values": {**values, "ACME_EMAIL": ""}, "finish": True})
        self.assertEqual(r.status, 422)
        self.assertIn("ACME_EMAIL", (await r.json())["errors"])
        self.assertFalse(os.path.exists(self.store.env_path))

        r = await self.post("/api/save", {"values": values, "finish": False})
        self.assertTrue((await r.json())["ok"])
        self.assertFalse(self.store.completed())

        data = await (await self.client.get("/api/config")).json()
        self.assertEqual(data["values"]["OPENROUTER_API_KEY"], "")
        self.assertIn("OPENROUTER_API_KEY", data["secrets_set"])
        self.assertNotIn("sk-or-v1-abc", str(data))

        # Il segreto non rimandato resta quello salvato; si termina la configurazione
        sent = {k: v for k, v in data["values"].items() if k != "OPENROUTER_API_KEY"}
        r = await self.post("/api/save", {"values": sent, "finish": True})
        self.assertTrue((await r.json())["completed"])
        self.assertTrue(self.store.completed())
        self.assertEqual(dotenv_values(self.store.env_path)["OPENROUTER_API_KEY"], "sk-or-v1-abc")

    async def test_unknown_test_and_bad_json(self):
        self.assertEqual((await self.post("/api/test/nulla", {"values": {}})).status, 404)
        r = await self.client.post("/api/check", data="x", headers={"Origin": self.origin, "Content-Type": "application/json"})
        self.assertEqual(r.status, 400)

    async def test_failed_test_reports_message(self):
        r = await self.post("/api/test/telegram", {"values": {"BOT_API_KEY": "non-valido"}})
        self.assertEqual(await r.json(), {"ok": False, "message": "Token mancante o non valido."})


if __name__ == "__main__":
    unittest.main()
