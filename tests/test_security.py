"""Test dei controlli lato bot. Esecuzione: ./tests/run.sh"""
import os
import unittest
from unittest import mock


class TestSecurity(unittest.TestCase):
    def test_sanitize(self):
        from security import sanitize_input
        self.assertEqual(sanitize_input("  ciao  ")[0], "ciao")
        self.assertEqual(sanitize_input("x" * 5000), (None, "messaggio troppo lungo"))
        self.assertEqual(sanitize_input("   "), (None, "messaggio vuoto"))
        # caratteri invisibili rimossi
        self.assertEqual(sanitize_input("ci​ao\u0007")[0], "ciao")
        # comandi Pi neutralizzati
        self.assertTrue(sanitize_input("/skill:avvisi")[0].startswith("Messaggio del condomino:"))
        self.assertTrue(sanitize_input("!ls")[0].startswith("Messaggio del condomino:"))

    def test_rate_limit(self):
        with mock.patch.dict(os.environ, {"RATE_LIMIT_MESSAGES": "3", "RATE_LIMIT_DAILY": "100"}):
            from security import RateLimiter
            rl = RateLimiter()
        self.assertEqual([rl.check(1) for _ in range(4)], [None, None, None, "troppi messaggi ravvicinati"])
        self.assertIsNone(rl.check(2))  # utenti indipendenti

    def test_access(self):
        from security import AccessControl
        with mock.patch.dict(os.environ, {"ALLOWED_USER_IDS": "10, 20", "ALLOWED_CHAT_IDS": "-500"}):
            ac = AccessControl()
        self.assertTrue(ac.is_allowed(10, 99))
        self.assertTrue(ac.is_allowed(77, -500))
        self.assertFalse(ac.is_allowed(77, 99))

    def test_whatsapp_access(self):
        from security import WhatsAppAccess
        with mock.patch.dict(os.environ, {"WHATSAPP_ALLOWED_SENDERS": ""}):
            ac = WhatsAppAccess()
        self.assertFalse(ac.configured)            # vuota = nessuno, non "tutti"
        self.assertFalse(ac.is_allowed("393331234567"))
        self.assertFalse(ac.is_allowed(""))
        with mock.patch.dict(os.environ, {"WHATSAPP_ALLOWED_SENDERS": "+39 333 1234567, 393407654321"}):
            ac = WhatsAppAccess()
        self.assertTrue(ac.is_allowed("393331234567"))
        self.assertTrue(ac.is_allowed("393407654321"))
        self.assertFalse(ac.is_allowed("393330000000"))
        with mock.patch.dict(os.environ, {"WHATSAPP_ALLOWED_SENDERS": "*"}):
            self.assertTrue(WhatsAppAccess().is_allowed("393330000000"))

    def test_output_filter(self):
        from security import OutputFilter
        with mock.patch.dict(os.environ, {"FAKE_API_KEY": "sk-segretissimo-123"}):
            f = OutputFilter("/srv/condominio")
        out = f.apply("chiave sk-segretissimo-123 in /srv/condominio/.env")
        self.assertNotIn("sk-segretissimo-123", out)
        self.assertNotIn("/srv/condominio", out)

    def test_pi_env_and_command(self):
        with mock.patch.dict(os.environ, {"BOT_API_KEY": "telegram-token", "OPENROUTER_API_KEY": "or-key",
                                          "AWS_SECRET_ACCESS_KEY": "aws"}):
            import pi_harness as bot
            env = bot._pi_env()
        self.assertNotIn("BOT_API_KEY", env)            # il token Telegram non arriva a Pi
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", env)  # né altre credenziali del sistema
        self.assertEqual(env["OPENROUTER_API_KEY"], "or-key")
        cmd = bot.PiSession(1).build_command()
        for flag in ("--no-extensions", "--no-skills", "--no-context-files", "--no-prompt-templates"):
            self.assertIn(flag, cmd)
        tools = cmd[cmd.index("--tools") + 1].split(",")
        base = {"read", "elenca_documenti", "cerca_documenti", "leggi_documento"}
        expected = set(base)
        if bot.CEDHOUSE_ENABLED:
            expected |= set(bot.CEDHOUSE_TOOLS)
            self.assertIn(os.path.join(bot.HARNESS_DIR, "cedhouse.ts"), cmd)
        if bot.GESTENDO_ENABLED:
            expected |= set(bot.GESTENDO_TOOLS)
            self.assertIn(os.path.join(bot.HARNESS_DIR, "gestendo.ts"), cmd)
        self.assertEqual(set(tools), expected)
        # sessioni separate per chat
        self.assertNotEqual(bot.PiSession(1).session_dir, bot.PiSession(2).session_dir)


    def test_cedhouse_env(self):
        import pi_harness as bot
        with mock.patch.object(bot, "CEDHOUSE_ENABLED", True), \
             mock.patch.dict(os.environ, {"CEDHOUSE_USERNAME": "u", "CEDHOUSE_PASSWORD": "p", "BOT_API_KEY": "t"}):
            env = bot._pi_env("/tmp/sessione")
        self.assertEqual(env["CEDHOUSE_PASSWORD"], "p")  # serve all'estensione per avviare il server MCP
        self.assertEqual(env["CONDOMINIO_SESSION_DIR"], "/tmp/sessione")
        self.assertNotIn("BOT_API_KEY", env)
        # mai il soggetto o il condominio dall'ambiente del bot: li decide l'identificazione
        self.assertNotIn("CEDHOUSE_SOGGETTO", env)
        with mock.patch.object(bot, "CEDHOUSE_ENABLED", False), mock.patch.dict(os.environ, {"CEDHOUSE_PASSWORD": "p"}):
            self.assertNotIn("CEDHOUSE_PASSWORD", bot._pi_env("/tmp/sessione"))

    def test_document_archive_env(self):
        """Archivio dei documenti: Redis, volume, chat e modello dell'harness arrivano al server MCP."""
        import pi_harness as bot
        with mock.patch.object(bot, "CEDHOUSE_ENABLED", True), \
             mock.patch.object(bot, "CONVERSION_MODEL", "google/gemini-3.1-flash-lite"), \
             mock.patch.dict(os.environ, {"REDIS_URL": "redis://redis:6379/0", "CONDOMINIO_DOCUMENTS_DIR": "/data/d"}):
            env = bot._pi_env("/tmp/sessione", "web-abc")
        self.assertEqual(env["REDIS_URL"], "redis://redis:6379/0")
        self.assertEqual(env["CONDOMINIO_DOCUMENTS_DIR"], "/data/d")
        self.assertEqual(env["CONDOMINIO_CHAT_ID"], "web-abc")
        self.assertEqual(env["CONDOMINIO_CONVERSION_MODEL"], "google/gemini-3.1-flash-lite")
        with mock.patch.object(bot, "CEDHOUSE_ENABLED", False), mock.patch.dict(os.environ, {"REDIS_URL": "redis://x"}):
            self.assertNotIn("REDIS_URL", bot._pi_env("/tmp/sessione", "web-abc"))

    def test_gestendo_env(self):
        import pi_harness as bot
        with mock.patch.object(bot, "GESTENDO_ENABLED", True), mock.patch.object(bot, "CEDHOUSE_ENABLED", False), \
             mock.patch.dict(os.environ, {"GESTENDO_USERNAME": "u", "GESTENDO_PASSWORD": "p", "BOT_API_KEY": "t",
                                          "GESTENDO_SOLA_LETTURA": "true"}):
            env = bot._pi_env("/tmp/sessione")
        self.assertEqual(env["GESTENDO_PASSWORD"], "p")  # serve all'estensione per avviare il server MCP
        self.assertEqual(env["CONDOMINIO_SESSION_DIR"], "/tmp/sessione")  # elenco segnalazioni della chat
        self.assertNotIn("BOT_API_KEY", env)
        self.assertNotIn("GESTENDO_SOLA_LETTURA", env)  # lo decide l'estensione
        with mock.patch.object(bot, "GESTENDO_ENABLED", False), mock.patch.dict(os.environ, {"GESTENDO_PASSWORD": "p"}):
            self.assertNotIn("GESTENDO_PASSWORD", bot._pi_env("/tmp/sessione"))

    def test_gestendo_disabled_by_default(self):
        import importlib
        import pi_harness as bot
        with mock.patch.dict(os.environ, {"GESTENDO_USERNAME": "u", "GESTENDO_PASSWORD": "p"}):
            os.environ.pop("GESTENDO_ENABLED", None)
            self.assertFalse(importlib.reload(bot).GESTENDO_ENABLED)
        importlib.reload(bot)


class TestOpenRouterZdr(unittest.TestCase):
    """SECURITY.md: le richieste a OpenRouter vanno solo a endpoint Zero Data Retention."""

    def _models(self, d):
        import json
        with open(os.path.join(d, "models.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_crea_models_json(self):
        import tempfile
        from pi_harness import ensure_openrouter_zdr
        with tempfile.TemporaryDirectory() as d:
            ensure_openrouter_zdr(d)
            routing = self._models(d)["providers"]["openrouter"]["compat"]["openRouterRouting"]
        self.assertEqual(routing, {"zdr": True, "data_collection": "deny"})

    def test_conserva_il_resto_e_corregge_valori(self):
        import json
        import tempfile
        from pi_harness import ensure_openrouter_zdr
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
        from pi_harness import ensure_openrouter_zdr
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "models.json"), "w", encoding="utf-8") as f:
                f.write("{ non json")
            with self.assertRaises(RuntimeError):
                ensure_openrouter_zdr(d)


if __name__ == "__main__":
    unittest.main()
