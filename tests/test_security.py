"""Test dei controlli lato bot. Esecuzione: ./scripts/test.sh"""
import json
import os
import tempfile
import unittest
from unittest import mock

from tests.comune import tenant


class TestSecurity(unittest.TestCase):
    def test_sanitize(self):
        from condominio.security import sanitize_input
        self.assertEqual(sanitize_input("  ciao  ")[0], "ciao")
        self.assertEqual(sanitize_input("x" * 5000), (None, "messaggio troppo lungo"))
        self.assertEqual(sanitize_input("   "), (None, "messaggio vuoto"))
        # caratteri invisibili rimossi
        self.assertEqual(sanitize_input("ci​ao\u0007")[0], "ciao")
        # comandi Pi neutralizzati
        self.assertTrue(sanitize_input("/skill:avvisi")[0].startswith("Messaggio del condomino:"))
        self.assertTrue(sanitize_input("!ls")[0].startswith("Messaggio del condomino:"))

    def test_rate_limit(self):
        from condominio.security import RateLimiter
        rl = RateLimiter(lambda: {"RATE_LIMIT_MESSAGES": "3", "RATE_LIMIT_DAILY": "100"})
        self.assertEqual([rl.check(1) for _ in range(4)], [None, None, None, "troppi messaggi ravvicinati"])
        self.assertIsNone(rl.check(2))  # utenti indipendenti

    def test_output_filter(self):
        from condominio.security import OutputFilter
        with mock.patch.dict(os.environ, {"FAKE_API_KEY": "sk-segretissimo-123"}):
            f = OutputFilter("/srv/condominio")
        out = f.apply("chiave sk-segretissimo-123 in /srv/condominio/.env")
        self.assertNotIn("sk-segretissimo-123", out)
        self.assertNotIn("/srv/condominio", out)
        # Anche i segreti degli amministratori (database), aggiornati a ogni risposta
        secrets = ["password-imap-1"]
        f = OutputFilter("/srv/condominio", lambda: secrets)
        self.assertNotIn("password-imap-1", f.apply("è password-imap-1"))
        secrets.append("password-imap-2")
        self.assertNotIn("password-imap-2", f.apply("è password-imap-2"))



CEDHOUSE = dict(CEDHOUSE_ENABLED="true", CEDHOUSE_USERNAME="u", CEDHOUSE_PASSWORD="p")
GESTENDO = dict(GESTENDO_ENABLED="true", GESTENDO_USERNAME="gu", GESTENDO_PASSWORD="gp")


class TestHarness(unittest.TestCase):
    def harness(self, user_id=1, system=None, **values):
        from condominio.pi_harness import Harness
        from condominio.impostazioni import SISTEMA
        return Harness(tenant(user_id, **values), SISTEMA.load(system or {"OPENROUTER_API_KEY": "or-key"}))

    def test_env_and_command(self):
        from condominio import pi_harness as bot
        with mock.patch.dict(os.environ, {"DATABASE_URL": "postgresql://x", "AWS_SECRET_ACCESS_KEY": "aws"}):
            env = self.harness(BOT_API_KEY="telegram-token", **{"email_password": "imap"}).env()
        for secret in ("postgresql://x", "aws", "telegram-token", "imap"):
            self.assertNotIn(secret, env.values())  # Pi non riceve credenziali che non gli servono
        self.assertEqual(env["OPENROUTER_API_KEY"], "or-key")
        session = bot.PiSession(1, self.harness(**CEDHOUSE, **GESTENDO))
        cmd = session.build_command()
        for flag in ("--no-extensions", "--no-skills", "--no-context-files", "--no-prompt-templates"):
            self.assertIn(flag, cmd)
        tools = cmd[cmd.index("--tools") + 1].split(",")
        base = {"read", "elenca_documenti", "cerca_documenti", "leggi_documento"}
        self.assertEqual(set(tools), base | set(bot.CEDHOUSE_TOOLS) | set(bot.GESTENDO_TOOLS))
        self.assertEqual(set(self.harness().tools), base)
        for ext in ("cedhouse.ts", "gestendo.ts"):
            self.assertIn(os.path.join(bot.HARNESS_DIR, ext), cmd)
        # sessioni separate per chat e per amministratore, anche con lo stesso id di chat
        dirs = {bot.PiSession(c, self.harness(u)).session_dir for c in (1, 2) for u in (1, 2)}
        self.assertEqual(len(dirs), 4)

    def test_only_the_model_key_in_use(self):
        from condominio import pi_harness as bot
        with mock.patch.object(bot, "PI_ENV_PASSTHROUGH", []):  # può venire dal .env locale
            env = self.harness(system={"PI_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "a", "OPENROUTER_API_KEY": "o"}).env()
        self.assertEqual((env["ANTHROPIC_API_KEY"], "OPENROUTER_API_KEY" in env), ("a", False))

    def test_connectors_use_the_credentials_of_their_amministratore(self):
        one = self.harness(1, **CEDHOUSE, **GESTENDO).env("/tmp/s", "web-abc")
        two = self.harness(2, **{**CEDHOUSE, "CEDHOUSE_PASSWORD": "altra"}).env("/tmp/s")
        self.assertEqual((one["CEDHOUSE_PASSWORD"], one["GESTENDO_PASSWORD"]), ("p", "gp"))
        self.assertEqual(two["CEDHOUSE_PASSWORD"], "altra")
        self.assertNotIn("GESTENDO_PASSWORD", two)
        self.assertEqual(one["CONDOMINIO_SESSION_DIR"], "/tmp/s")
        # mai il soggetto o il condominio: li decide l'identificazione
        self.assertNotIn("CEDHOUSE_SOGGETTO", one)
        self.assertNotIn("GESTENDO_SOLA_LETTURA", one)
        off = self.harness(**{**CEDHOUSE, "CEDHOUSE_ENABLED": "false"}).env("/tmp/s")
        self.assertNotIn("CEDHOUSE_PASSWORD", off)

    def test_email_drafts_carry_the_user_id(self):
        h = self.harness(7, EMAIL_ENABLED="true", **CEDHOUSE)
        self.assertIn("prepara_email_dati_personali", h.tools)
        self.assertEqual(json.loads(h.env()["EMAIL_DRAFT_COMMAND"])[-2:], ["--user-id", "7"])
        self.assertNotIn("prepara_email_dati_personali", self.harness(EMAIL_ENABLED="true").tools)  # senza portale non serve

    def test_document_archive_is_separate(self):
        from condominio import pi_harness as bot
        with mock.patch.object(bot, "DOCUMENTS_ROOT", "/data/d"), \
             mock.patch.dict(os.environ, {"REDIS_URL": "redis://redis:6379/0"}):
            env = self.harness(3, **CEDHOUSE).env("/tmp/s", "web-abc")
        self.assertEqual((env["CONDOMINIO_DOCUMENTS_DIR"], env["CONDOMINIO_REDIS_PREFIX"], env["CONDOMINIO_CHAT_ID"]),
                         ("/data/d/3", "u3:documento", "web-abc"))
        self.assertEqual(env["CONDOMINIO_CONVERSION_MODEL"], "google/gemini-3.1-flash-lite")

    def test_documents_folder_never_falls_back_to_another_one(self):
        from condominio import pi_harness as bot
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bot, "DOCS_ROOT", tmp):
            with open(os.path.join(tmp, "contatti.md"), "w") as f:
                f.write("di un altro")
            os.mkdir(os.path.join(tmp, "amm1"))
            self.assertEqual(self.harness(1).docs_dir, os.path.join(tmp, "amm1"))
            other = self.harness(2).docs_dir
            self.assertFalse(other.startswith(tmp))
            self.assertEqual(os.listdir(other), [])

    def test_fingerprint_follows_the_settings(self):
        a, b = self.harness(**CEDHOUSE), self.harness(**CEDHOUSE)
        self.assertEqual(a.fingerprint(), b.fingerprint())
        self.assertNotEqual(a.fingerprint(), self.harness(**{**CEDHOUSE, "CEDHOUSE_PASSWORD": "x"}).fingerprint())
        self.assertNotEqual(a.fingerprint(), self.harness(CONTATTI="nuovi", **CEDHOUSE).fingerprint())


class TestOpenRouterZdr(unittest.TestCase):
    """SECURITY.md: le richieste a OpenRouter vanno solo a endpoint Zero Data Retention."""

    def _models(self, d):
        import json
        with open(os.path.join(d, "models.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_crea_models_json(self):
        import tempfile
        from condominio.pi_harness import ensure_openrouter_zdr
        with tempfile.TemporaryDirectory() as d:
            ensure_openrouter_zdr(d)
            routing = self._models(d)["providers"]["openrouter"]["compat"]["openRouterRouting"]
        self.assertEqual(routing, {"zdr": True, "data_collection": "deny"})

    def test_conserva_il_resto_e_corregge_valori(self):
        import json
        import tempfile
        from condominio.pi_harness import ensure_openrouter_zdr
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "models.json"), "w", encoding="utf-8") as f:
                json.dump({"providers": {
                    "ollama": {"baseUrl": "http://localhost:11434/v1", "models": [{"id": "x"}]},
                    "openrouter": {"compat": {"openRouterRouting": {
                        "zdr": False, "data_collection": "allow", "order": ["google-vertex"]}}},
                }}, f)
            ensure_openrouter_zdr(d)
            cfg = self._models(d)
        self.assertEqual(cfg["providers"]["ollama"]["models"], [{"id": "x"}])
        self.assertEqual(cfg["providers"]["openrouter"]["compat"]["openRouterRouting"],
                         {"zdr": True, "data_collection": "deny", "order": ["google-vertex"]})

    def test_json_non_valido(self):
        import tempfile
        from condominio.pi_harness import ensure_openrouter_zdr
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "models.json"), "w", encoding="utf-8") as f:
                f.write("{ non json")
            with self.assertRaises(RuntimeError):
                ensure_openrouter_zdr(d)


if __name__ == "__main__":
    unittest.main()
