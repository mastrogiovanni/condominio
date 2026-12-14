"""Amministratori e impostazioni su un PostgreSQL vero (INTERVENTI_TEST_DATABASE_URL, lo imposta
./scripts/test.sh): unicità dei numeri, interfaccia dell'admin, accessi, importazione da .env."""
import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from condominio import admin
from condominio import config
from condominio import dashboard
from condominio import documenti_redis
from condominio import pi_harness
from condominio import tenants
from condominio import trascrizioni
from condominio import whatsapp_onboarding
from condominio import bot_whatsapp
from condominio import twilio_cellulare
from condominio import whatsapp_twilio
from condominio.whatsapp_consent import ConsentPolicy, ConsentStore
from condominio.impostazioni import SISTEMA, UTENTE
from condominio.store import Store

URL = os.getenv("INTERVENTI_TEST_DATABASE_URL")

ENV = {"PI_PROVIDER": "openrouter", "PI_MODEL": "openrouter/x/y", "OPENROUTER_API_KEY": "sk-or-1", "BOT_API_KEY": "123456:" + "A" * 35,
       "WHATSAPP_PROVIDER": "cloud", "WHATSAPP_ACCESS_TOKEN": "tok", "WHATSAPP_PHONE_NUMBER_ID": "111111",
       "WHATSAPP_APP_SECRET": "a" * 32, "WHATSAPP_VERIFY_TOKEN": "v", "WHATSAPP_ALLOWED_SENDERS": "+39 333 1234567,393400000000",
       "WEBCHAT_ACCESS_CODE": "K7P2Q", "CEDHOUSE_BASE_URL": "https://x.cedhousesuite.it", "CEDHOUSE_USERNAME": "u",
       "CEDHOUSE_PASSWORD": "p", "COMPOSE_PROFILES": "email", "LOG_LEVEL": "WARNING", "RATE_LIMIT_DAILY": "zero"}
TOML = '[imap]\nhost="imaps.aruba.it"\nport=993\nusername="a@b.it"\npassword="imap"\n[draft]\nfrom="Studio <a@b.it>"\n'


class SplitLegacyTest(unittest.TestCase):
    def test_split(self):
        system, user, line, notes = admin.split_legacy(ENV, TOML, "# Contatti\n\n- Tel. 06")
        self.assertEqual((system["PI_MODEL"], system["WHATSAPP_APP_SECRET"], system["LOG_LEVEL"], line),
                         ("openrouter/x/y", "a" * 32, "WARNING", ""))
        self.assertEqual((user["WHATSAPP_ALLOWED_SENDERS"], user["email.password"], user["EMAIL_ENABLED"], user["CONTATTI"]),
                         ("393331234567,393400000000", "imap", "true", "- Tel. 06"))
        # Il bot Telegram esistente resta di questo amministratore, non diventa comune
        self.assertEqual((user["BOT_API_KEY"], user["TELEGRAM_ENABLED"]), (ENV["BOT_API_KEY"], "true"))
        self.assertNotIn("BOT_API_KEY", system)
        # Accesi se la variabile mancava, come nella versione precedente
        self.assertEqual((user["WEBCHAT_ENABLED"], user["CEDHOUSE_ENABLED"], user["WHATSAPP_ENABLED"]), ("true",) * 3)
        self.assertNotIn("RATE_LIMIT_DAILY", system)
        self.assertEqual(len(notes), 1)

    def test_star_becomes_a_reserved_number(self):
        system, user, line, _ = admin.split_legacy({**ENV, "WHATSAPP_ALLOWED_SENDERS": "*"})
        self.assertEqual((line, user["WHATSAPP_ALLOWED_SENDERS"]), ("111111", "*"))
        self.assertNotIn("WHATSAPP_PHONE_NUMBER_ID", system)
        _, user, line, _ = admin.split_legacy({**ENV, "WHATSAPP_ALLOWED_SENDERS": "*", "WHATSAPP_PROVIDER": "baileys"})
        self.assertEqual((line, "WHATSAPP_ALLOWED_SENDERS" in user), ("", False))


def env_dir(test) -> str:
    """Cartella temporanea per .env e per la copia dei servizi."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    for p in (mock.patch.object(config, "SYSTEM_DIR", os.path.join(tmp.name, "sistema")),
              mock.patch.object(config, "ENV_FILE", os.path.join(tmp.name, ".env"))):
        p.start()
        test.addCleanup(p.stop)
    return tmp.name


class EnvFileTest(unittest.TestCase):
    def setUp(self):
        self.dir = env_dir(self)

    def put(self, text):
        with open(config.ENV_FILE, "w") as f:
            f.write(text)

    def text(self):
        with open(config.ENV_FILE) as f:
            return f.read()

    def test_quoting_round_trip(self):
        values = ["semplice", "con spazio", "a$b#c", "x'y", 'q"uote\\s', "*", "https://x.y/z?a=1", "${HOME}", "scrypt$1$2$ab"]
        config.write_env({f"K{i}": v for i, v in enumerate(values)})
        self.assertEqual(list(config.read_env().values()), values)
        for bad in ("a\nb", "x'$y", "a\\$b"):
            with self.assertRaises(ValueError):
                config.write_env({"K0": bad})
        self.assertEqual(config.read_env()["K0"], "semplice")

    def test_only_the_given_keys_change(self):
        self.put("# mio commento\nNGROK_AUTHTOKEN='x y'\n\nPI_MODEL=vecchio\n# fine\nLOG_LEVEL=INFO")
        config.write_env({"PI_MODEL": "nuovo", "LOG_LEVEL": "", "PI_PROVIDER": "openai"})
        self.assertEqual(self.text(), "# mio commento\nNGROK_AUTHTOKEN='x y'\n\nPI_MODEL=nuovo\n# fine\nPI_PROVIDER=openai\n")
        self.assertEqual(os.stat(config.ENV_FILE).st_mode & 0o777, 0o600)
        self.assertIn("vecchio", open(config.ENV_FILE + ".bak").read())

    def test_duplicates_become_one(self):
        self.put("A=1\nA=2\n")
        config.write_env({"A": "3"})
        self.assertEqual(self.text(), "A=3\n")

    def test_copy_for_the_services(self):
        self.put("PI_MODEL=a\nADMIN_PASSWORD_HASH='h'\n")
        self.assertEqual(config.read_system()["PI_MODEL"], "a")  # admin mai partito: si legge .env
        self.assertTrue(config.publish())
        self.assertFalse(config.publish())
        self.assertNotIn("ADMIN_PASSWORD_HASH", config.read_system())
        self.put("PI_MODEL=b\nMAX_MESSAGE_CHARS=boh\n")  # modifica a mano, con un errore
        self.assertTrue(config.publish())
        self.assertEqual(tenants.load_system(), {"PI_MODEL": "b"})

    def test_database_url(self):
        with mock.patch.dict(os.environ, {"DATABASE_URL": "postgresql://predefinito"}):
            self.assertEqual(config.database_url(), "postgresql://predefinito")
            config.write_env({"DB_HOST": "h", "DB_PORT": "5433", "DB_NAME": "n", "DB_USER": "u@x", "DB_PASSWORD": "p/w:@"})
            self.assertEqual(config.database_url(), "postgresql://u%40x:p%2Fw%3A%40@h:5433/n")


@unittest.skipUnless(URL, "INTERVENTI_TEST_DATABASE_URL non impostata")
class DbCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = env_dir(self)
        p = mock.patch.dict(os.environ, {"DATABASE_URL": URL})
        p.start()
        self.addCleanup(p.stop)
        conn = await asyncpg.connect(URL)
        await conn.execute("DROP SCHEMA IF EXISTS gestione CASCADE; DROP SCHEMA IF EXISTS interventi CASCADE; "
                           "DROP TABLE IF EXISTS messages")
        await conn.close()
        self.registry = tenants.Registry()
        await self.registry.connect(URL)
        self.addAsyncCleanup(self.registry.close)

    async def user(self, username, **values):
        async with self.registry.pool.acquire() as conn:
            uid, pw = await admin.create_user(conn, {"nome": username.title(), "username": username, "password": "password-" + username})
        if values:
            await self.save(uid, **values)
        await self.registry.refresh()
        return uid

    async def save(self, uid, **values):
        async with self.registry.pool.acquire() as conn:
            await tenants.save_user(conn, uid, values)
        await self.registry.refresh()

    async def system(self, **values):
        async with self.registry.pool.acquire() as conn:
            await tenants.set_system(conn, values)
        await self.registry.refresh()

    async def state(self, **values):
        async with self.registry.pool.acquire() as conn:
            await tenants.set_state(conn, values)
        await self.registry.refresh()

    async def line(self, uid, value):
        async with self.registry.pool.acquire() as conn:
            await tenants.set_line(conn, uid, value)
        await self.registry.refresh()


class RegistryTest(DbCase):
    async def test_new_database_never_reuses_ids(self):
        """Cartelle, Redis e coda restano se si cambia database: un id ripetuto darebbe i dati di un altro."""
        a = await self.user("rossi")
        async with self.registry.pool.acquire() as conn:
            await conn.execute("DROP SCHEMA gestione CASCADE; DROP SCHEMA interventi CASCADE")
            await tenants.ensure_schema(conn)
            await tenants.ensure_schema(conn)  # ripetibile
        b = await self.user("bianchi")
        c = await self.user("verdi")
        self.assertGreater(b, a)
        self.assertEqual(c, b + 1)

    async def test_number_belongs_to_one_amministratore(self):
        a = await self.user("rossi", WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39333,39334")
        b = await self.user("bianchi")
        with self.assertRaises(tenants.Conflitto) as cm:
            await self.save(b, WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39555,39333")
        self.assertEqual(cm.exception.key, "WHATSAPP_ALLOWED_SENDERS")
        self.assertNotIn("rossi", str(cm.exception).lower())  # non si rivela di chi è
        # Niente a metà: né le impostazioni né i numeri sono cambiati
        await self.registry.refresh()
        self.assertEqual(self.registry.get(b).get("WHATSAPP_ALLOWED_SENDERS"), "")
        self.assertEqual(self.registry.whatsapp_route("39333", None)[0].id, a)
        self.assertIsNone(self.registry.owner_of_number("whatsapp", "39555"))
        # Spento, il numero torna libero
        await self.save(a, WHATSAPP_ENABLED="false", WHATSAPP_ALLOWED_SENDERS="39333")
        await self.save(b, WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39333")
        self.assertEqual(self.registry.whatsapp_route("39333", None)[0].id, b)

    async def test_concurrent_claims(self):
        ids = [await self.user(f"amm{i}") for i in range(4)]
        results = await asyncio.gather(*(self.save(i, WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39333,39444")
                                         for i in ids), return_exceptions=True)
        self.assertEqual(sum(r is None for r in results), 1)
        self.assertEqual(sum(isinstance(r, tenants.Conflitto) for r in results), 3)

    async def test_reserved_line(self):
        a = await self.user("rossi", WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39333")
        b = await self.user("bianchi")
        await self.system(WHATSAPP_PROVIDER="cloud", WHATSAPP_PHONE_NUMBER_ID="111111")
        await self.line(b, "222222")
        # Sulla sua linea può rispondere a chi è anche di un altro
        await self.save(b, WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39333")
        self.assertEqual(self.registry.whatsapp_route("39333", "222222")[0].id, b)
        self.assertEqual(self.registry.whatsapp_route("39333", "111111")[0].id, a)
        self.assertEqual(self.registry.whatsapp_lines(), {"111111", "222222"})
        self.assertEqual((self.registry.whatsapp_line(self.registry.get(a)), self.registry.whatsapp_line(self.registry.get(b))),
                         ("111111", "222222"))
        for uid, pid in ((a, "222222"), (a, "111111")):  # già di un altro; è quella comune
            with self.assertRaises(tenants.Conflitto):
                await self.line(uid, pid)
        with self.assertRaises(tenants.Conflitto):  # senza la sua linea i numeri si scontrano
            await self.line(b, "")

    async def test_same_bot_cannot_be_used_twice(self):
        await self.user("rossi", TELEGRAM_ENABLED="true", BOT_API_KEY="1:a")
        b = await self.user("bianchi")
        with self.assertRaises(tenants.Conflitto):
            await self.save(b, BOT_API_KEY="1:a")
        async with self.registry.pool.acquire() as conn:
            with self.assertRaises(tenants.Conflitto):
                await tenants.check_system(conn, {"BOT_API_KEY": "1:a"})

    async def test_change_is_seen_at_once_by_other_services(self):
        a = await self.user("rossi")
        other = tenants.Registry({"WEBCHAT_ENABLED"})
        await other.connect(URL)
        self.addAsyncCleanup(other.close)
        changed = asyncio.Event()
        other.on_change.append(changed.set)
        async with self.registry.pool.acquire() as conn:
            await tenants.save_user(conn, a, {"WEBCHAT_ENABLED": "true", "email.password": "segreta"})
        await asyncio.wait_for(changed.wait(), 5)
        self.assertTrue(other.get(a).flag("WEBCHAT_ENABLED"))
        self.assertEqual(other.get(a).get("email.password"), "")  # ogni servizio tiene solo le sue impostazioni

    async def test_unknown_ids(self):
        a = await self.user("rossi")
        self.assertIsNone(self.registry.get(0))
        self.assertIsNone(self.registry.get(None))
        await self.state(LEGACY_OWNER=str(a))
        self.assertEqual(self.registry.get(None).id, a)
        self.assertIsNone(self.registry.get(0))
        async with self.registry.pool.acquire() as conn:
            await conn.execute("UPDATE interventi.amministratori SET attivo = false")
        await self.registry.refresh()
        self.assertIsNone(self.registry.get(a))

    async def test_messages_before_the_upgrade(self):
        store = Store()
        await store.connect(URL)
        self.addAsyncCleanup(store.close)
        common = dict(reply_to="web:x", channel="web", chat_id="x", sender="s", sender_name=None, text="t", status="answered")
        await store.record(msg_id="vecchio", **common)
        await self.state(LEGACY_BEFORE="2999-01-01T00:00:00+00:00")
        await store.record(msg_id="mio", user_id=5, **common)
        self.assertEqual(await store.adopt(7), 1)
        self.assertEqual(((await store.get("vecchio"))["user_id"], (await store.get("mio"))["user_id"]), (7, 5))


class AdminTest(DbCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.admin = admin.Admin(self.registry)
        self.client = TestClient(TestServer(admin.build_app(self.admin)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def call(self, method, path, body=None, status=200):
        r = await self.client.request(method, path, **({} if body is None else {"json": body}))
        text = await r.text()
        self.assertEqual(r.status, status, text)
        return json.loads(text)

    async def enter(self):
        await self.call("POST", "/api/prima-password", {"password": "password-admin"})

    async def test_access(self):
        for path in ("/api/config", "/api/amministratori", "/api/numeri", "/api/stato", "/api/schema"):
            await self.call("GET", path, status=401)
        r = await self.client.get("/", allow_redirects=False)
        self.assertEqual((r.status, r.headers["Location"]), (302, "login"))
        await self.call("POST", "/api/prima-password", {"password": "corta"}, 400)
        await self.enter()
        await self.call("POST", "/api/prima-password", {"password": "un'altra password"}, 409)  # solo la prima volta
        self.assertEqual((await self.client.get("/")).status, 200)
        await self.call("POST", "/api/logout", {})
        await self.call("GET", "/api/config", status=401)
        await self.call("POST", "/api/login", {"password": "sbagliata"}, 403)
        await self.call("POST", "/api/login", {"password": "password-admin"})
        self.assertNotIn("password-admin", open(config.ENV_FILE).read())

    async def test_session_details(self):
        """Costi e passaggi interni: solo dell'amministratore indicato, solo dopo l'accesso, solo lettura."""
        a, b = await self.user("rossi"), await self.user("bianchi")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(trascrizioni, "PI_AGENT_DIR", tmp):
            chat = os.path.join(trascrizioni.sessions_dir(a), "chat-1")
            os.makedirs(chat)
            with open(os.path.join(chat, "s.jsonl"), "w") as f:
                f.write(json.dumps({"type": "message", "timestamp": "2026-12-01T10:00:00Z", "message": {
                    "role": "assistant", "model": "m1", "content": [], "usage": {"cost": {"total": 0.5}}}}) + "\n")
            with open(os.path.join(chat, "identita-portale.json"), "w") as f:
                f.write("{}")
            base = f"/api/amministratori/{a}/sessioni"
            await self.call("GET", base, status=401)
            await self.call("GET", base + "/chat-1/s.jsonl", status=401)
            await self.enter()
            [s] = await self.call("GET", base)
            self.assertEqual((s["chat"], s["cost"], s["models"]), ("chat-1", 0.5, ["m1"]))
            detail = await self.call("GET", base + "/chat-1/s.jsonl")
            self.assertEqual(detail["summary"]["cost"], 0.5)
            self.assertEqual(len(detail["entries"]), 1)
            self.assertEqual(await self.call("GET", f"/api/amministratori/{b}/sessioni"), [])
            for path in (f"/api/amministratori/{b}/sessioni/chat-1/s.jsonl", "/api/amministratori/999999/sessioni",
                         base + "/chat-1/identita-portale.json", f"{base}/..%2f..%2f{a}%2fsessions%2fchat-1/s.jsonl"):
                await self.call("GET", path, status=404)

    async def test_only_from_this_computer(self):
        await self.enter()
        r = await self.client.get("/api/config", headers={"Host": "admin.evil.example"})
        self.assertEqual(r.status, 403)
        r = await self.client.post("/api/amministratori", json={}, headers={"Origin": "http://evil.example"})
        self.assertEqual(r.status, 403)
        r = await self.client.post("/api/amministratori", data="x=1", headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(r.status, 403)

    async def test_amministratore_session_does_not_open_the_admin(self):
        await self.enter()
        uid = await self.user("rossi")
        dash = dashboard.Dashboard(self.registry, None, lambda u: {})
        token = await dash.login("rossi", "password-rossi", "ip")
        self.client.session.cookie_jar.clear()
        for cookie in ("gi_sessione", "gi_admin", admin.COOKIE):
            r = await self.client.get("/api/config", headers={"Cookie": f"{cookie}={token}"})
            self.assertEqual(r.status, 401, cookie)
        self.assertTrue(uid)

    async def test_lifecycle_and_login(self):
        await self.enter()
        created = await self.call("POST", "/api/amministratori", {"nome": "Mario Rossi", "username": "Rossi"}, 201)
        self.assertEqual(created["username"], "rossi")
        await self.call("POST", "/api/amministratori", {"nome": "Altro", "username": "rossi"}, 409)
        await self.call("POST", "/api/amministratori", {"nome": "Altro", "username": "../x"}, 400)
        dash = dashboard.Dashboard(self.registry, None, mock.AsyncMock(return_value={"me": None}))
        c = TestClient(TestServer(dashboard.build_app(dash)))
        await c.start_server()
        self.addAsyncCleanup(c.close)
        self.assertEqual((await c.post("/api/login", json={"username": "rossi", "password": "no"})).status, 403)
        self.assertEqual((await c.post("/api/login", json={"username": "rossi", "password": created["password"]})).status, 200)
        self.assertEqual((await c.get("/api/config")).status, 401)  # prima cambia la password provvisoria
        r = await c.post("/api/password", json={"vecchia": created["password"], "nuova": "nuova password"})
        self.assertEqual(r.status, 200)
        self.assertEqual((await c.get("/api/config")).status, 200)
        r = await c.post("/api/save", json={"values": {"CONTATTI": "Tel. 06"}})
        self.assertTrue((await r.json())["ok"])
        # Disattivato: esce subito
        await self.call("PUT", f"/api/amministratori/{created['id']}", {"nome": "Mario Rossi", "attivo": False})
        self.assertEqual((await c.get("/api/config")).status, 401)
        self.assertEqual((await c.post("/api/login", json={"username": "rossi", "password": "nuova password"})).status, 403)
        await self.call("DELETE", f"/api/amministratori/{created['id']}?conferma=altro", status=400)
        await self.call("DELETE", f"/api/amministratori/{created['id']}?conferma=rossi")
        self.assertEqual(await self.registry.pool.fetchval("SELECT count(*) FROM gestione.impostazioni"), 0)

    async def test_numbers(self):
        await self.enter()
        a = await self.user("rossi", WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="393331111111")
        b = await self.user("bianchi", WHATSAPP_ENABLED="true", TELEGRAM_ENABLED="true")
        c = await self.user("verdi")
        n = {"canale": "whatsapp", "numero": "+39 333 2222222", "user_id": b}
        await self.call("POST", "/api/numeri", n)
        await self.call("POST", "/api/numeri", {**n, "user_id": a}, 409)
        await self.call("POST", "/api/numeri", {**n, "numero": "393339999999", "user_id": c}, 400)  # canale non attivato
        await self.call("POST", "/api/numeri", {"canale": "telegram", "numero": "-100", "user_id": b})
        await self.registry.refresh()
        self.assertEqual(self.registry.get(b).get("WHATSAPP_ALLOWED_SENDERS"), "393332222222")
        self.assertEqual(self.registry.get(b).get("ALLOWED_CHAT_IDS"), "-100")
        data = await self.call("GET", "/api/numeri")
        self.assertEqual({(x["numero"], x["username"]) for x in data["assegnati"]},
                         {("393331111111", "rossi"), ("393332222222", "bianchi"), ("-100", "bianchi")})
        await self.call("POST", "/api/numeri/togli", n)
        await self.call("POST", "/api/numeri", {**n, "user_id": a})

    async def test_unknown_senders_are_listed(self):
        await self.enter()
        store = Store()
        await store.connect(URL)
        self.addAsyncCleanup(store.close)
        await store.record(msg_id="1", reply_to="whatsapp:39", channel="whatsapp", chat_id="wa-39", sender="39333",
                           sender_name="Anna", text=None, status="blocked")
        data = await self.call("GET", "/api/numeri")
        self.assertEqual([(x["numero"], x["nome"], x["messaggi"]) for x in data["sconosciuti"]], [("39333", "Anna", 1)])

    async def test_system_settings(self):
        await self.enter()
        r = await self.call("POST", "/api/save", {"values": {"OPENROUTER_API_KEY": "sk-segreta", "LOG_LEVEL": "WARNING",
                                                             "email.password": "x"}})
        self.assertTrue(r["ok"])
        data = await self.call("GET", "/api/config")
        self.assertIn("OPENROUTER_API_KEY", data["secrets_set"])
        self.assertIn("DB_PASSWORD", data["secrets_set"])
        self.assertNotIn("sk-segreta", json.dumps(data))
        await self.registry.refresh()
        self.assertEqual(self.registry.system["OPENROUTER_API_KEY"], "sk-segreta")
        # In .env, non nel database; le voci degli amministratori non ci finiscono
        self.assertEqual(config.read_env()["OPENROUTER_API_KEY"], "sk-segreta")
        self.assertNotIn("email.password", config.read_env())
        self.assertEqual(await self.registry.pool.fetchval("SELECT count(*) FROM gestione.sistema"), 0)
        # Un database che non risponde non si salva: si resta su quello attuale
        r = await self.call("POST", "/api/save", {"values": {"DB_PORT": "1"}}, 422)
        self.assertIn("DB_HOST", r["errors"])
        self.assertNotIn("DB_HOST", config.read_env())
        r = await self.call("POST", "/api/save", {"values": {"WEBCHAT_DEFAULT_USER": "nessuno"}}, 422)
        self.assertIn("WEBCHAT_DEFAULT_USER", r["errors"])
        self.assertTrue((await self.call("POST", "/api/test/database", {"values": {}}))["ok"])

    async def test_opens_without_database(self):
        a = admin.Admin(tenants.Registry())
        c = TestClient(TestServer(admin.build_app(a)))
        await c.start_server()
        self.addAsyncCleanup(c.close)
        self.assertEqual((await c.post("/api/prima-password", json={"password": "password-admin"})).status, 200)
        self.assertFalse((await (await c.get("/api/config")).json())["database_ok"])
        self.assertEqual((await c.get("/api/amministratori")).status, 503)

    async def test_hand_edit_is_applied_without_restart(self):
        stop = asyncio.Event()
        task = asyncio.create_task(self.admin.follow_env(stop))
        other = tenants.Registry()
        await other.connect(URL)
        self.addAsyncCleanup(other.close)
        with open(config.ENV_FILE, "w") as f:
            f.write("PI_MODEL=scritto-a-mano\n")
        for _ in range(100):
            if other.system["PI_MODEL"] == "scritto-a-mano":
                break
            await asyncio.sleep(0.1)
        stop.set()
        await task
        self.assertEqual(other.system["PI_MODEL"], "scritto-a-mano")

    async def test_save_with_database_down(self):
        await self.enter()
        with mock.patch.object(admin, "open_database", side_effect=admin.impostazioni.TestFailed("giù")):
            r = await self.call("POST", "/api/save", {"values": {"PI_MODEL": "x", "PUBLIC_HOST": "a.example.org"}})
            self.assertTrue(r["ok"])
            await self.call("POST", "/api/save", {"values": {"DB_HOST": "altro"}}, 422)
        env = config.read_env()
        self.assertEqual((env["PI_MODEL"], env["PUBLIC_HOST"], "DB_HOST" in env), ("x", "a.example.org", False))

    async def test_failed_import_leaves_env_alone(self):
        await self.enter()
        uid = await self.user("rossi")
        await self.user("bianchi", WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="393331234567")
        before = config.read_env()
        env = "\n".join(f"{k}='{v}'" for k, v in ENV.items())
        await self.call("POST", f"/api/amministratori/{uid}/importa", {"env": env}, 409)
        self.assertEqual(config.read_env(), before)

    async def test_import(self):
        await self.enter()
        uid, other = await self.user("rossi"), await self.user("bianchi")
        env = "\n".join(f"{k}='{v}'" for k, v in ENV.items())
        r = await self.call("POST", f"/api/amministratori/{uid}/importa",
                            {"env": env, "email_toml": TOML, "contatti": "# C\n- Tel", "dati": True})
        self.assertEqual(len(r["avvisi"]), 1)
        await self.registry.refresh()
        t, reg = self.registry.get(uid), self.registry
        self.assertEqual((t.get("CEDHOUSE_PASSWORD"), t.get("email.from"), t.telegram_token),
                         ("p", "Studio <a@b.it>", ENV["BOT_API_KEY"]))
        self.assertEqual((reg.system["WEBCHAT_DEFAULT_USER"], reg.legacy_owner, reg.whatsapp_lines()), ("rossi", uid, {"111111"}))
        self.assertEqual(reg.whatsapp_route("393331234567", "111111")[0].id, uid)
        self.assertEqual(UTENTE.validate(t.values)["errors"], {})
        self.assertEqual(SISTEMA.validate(reg.system)["errors"], {})
        await self.call("POST", f"/api/amministratori/{other}/importa", {"env": "PI_MODEL=x", "dati": True}, 409)

    async def test_import_with_star_twice(self):
        await self.enter()
        uid = await self.user("rossi")
        env = "\n".join(f"{k}='{v}'" for k, v in {**ENV, "WHATSAPP_ALLOWED_SENDERS": "*"}.items())
        for _ in range(2):  # ripetibile
            await self.call("POST", f"/api/amministratori/{uid}/importa", {"env": env, "dati": True})
        await self.registry.refresh()
        self.assertEqual(self.registry.get(uid).phone_number_id, "111111")
        self.assertEqual(self.registry.whatsapp_route("39999", "111111"), (self.registry.get(uid), True))


class LegacyFilesTest(unittest.IsolatedAsyncioTestCase):
    def test_sessions(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pi_harness, "PI_AGENT_DIR", tmp), \
                mock.patch.object(trascrizioni, "PI_AGENT_DIR", tmp):
            for name in ("chat-1", "chat-2"):
                os.makedirs(os.path.join(tmp, "sessions", name))
            os.makedirs(os.path.join(pi_harness.sessions_dir(5), "chat-2"))  # già ripartita: non si sovrascrive
            self.assertEqual(pi_harness.adopt_legacy_sessions(5), 1)
            self.assertEqual(pi_harness.adopt_legacy_sessions(5), 0)
            self.assertEqual(sorted(os.listdir(pi_harness.sessions_dir(5))), ["chat-1", "chat-2"])

    async def test_documents(self):
        uid = "0" * 8 + "-0000-4000-8000-" + "0" * 12

        class Redis:
            hashes = {f"documento:{uid}": {"file_originale": f"/data/{uid}.pdf", "file_markdown": f"/data/{uid}.md"}}
            renamed = {}

            async def scan_iter(self, match, count):
                for k in (f"documento:{uid}", f"documento:{uid}:markdown", "documento:sorgente:abc"):
                    if k not in self.renamed:
                        yield k.encode()

            async def type(self, key):
                return b"hash" if key.decode() in self.hashes else b"string"

            async def hget(self, key, f):
                return self.hashes[key.decode()][f].encode()

            async def hset(self, key, f, v):
                self.hashes[key.decode()][f] = v

            async def renamenx(self, key, new):
                self.renamed[key.decode()] = new

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pi_harness, "DOCUMENTS_ROOT", tmp), \
             mock.patch.object(documenti_redis, "DOCUMENTS_ROOT", tmp):
            open(os.path.join(tmp, f"{uid}.pdf"), "w").close()
            r = Redis()
            self.assertEqual(await documenti_redis.adopt(r, 5), 1)
            self.assertEqual(r.renamed["documento:sorgente:abc"], "u5:documento:sorgente:abc")
            self.assertEqual(r.hashes[f"documento:{uid}"]["file_originale"], os.path.join(tmp, "5", f"{uid}.pdf"))
            self.assertTrue(os.path.isfile(os.path.join(tmp, "5", f"{uid}.pdf")))
            self.assertEqual(await documenti_redis.adopt(r, 5), 0)


class WhatsAppBusinessTest(DbCase):
    """Collegamento del WhatsApp Business dell'amministratore (Embedded Signup, coesistenza) e bot in pausa."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.graph = []

        async def handler(request):
            body = await request.json() if request.can_read_body else None
            self.graph.append((request.method, request.path, dict(request.query), body,
                               request.headers.get("Authorization")))
            path = request.path.split("/", 2)[2]
            if path == "oauth/access_token":
                if request.query.get("redirect_uri", "").startswith("https://sbagliato"):
                    return web.json_response({"error": {"message": "Error validating verification code",
                                                        "code": 100, "error_subcode": 36008}}, status=400)
                return web.json_response({"access_token": "token-cliente", "token_type": "bearer"})
            if path == "debug_token":
                return web.json_response({"data": {"is_valid": True, "granular_scopes": [
                    {"scope": "business_management"},
                    {"scope": "whatsapp_business_management", "target_ids": ["999"]},
                    {"scope": "whatsapp_business_messaging", "target_ids": ["999"]}]}})
            if path == "999/phone_numbers":
                return web.json_response({"data": [{"id": "555555"}]})
            if path == "555555":
                return web.json_response({"display_phone_number": "+39 391 115 7714", "verified_name": "Studio",
                                          "is_on_biz_app": True, "platform_type": "CLOUD_API", "id": "555555"})
            return web.json_response({"success": True})

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handler)
        self.meta = TestServer(app)
        await self.meta.start_server()
        self.addAsyncCleanup(self.meta.close)
        self.config = lambda: {"meta_app_id": "1837905970796446", "meta_config_id": "42", "app_secret": "s" * 32,
                               "verify_token": "vt", "api_version": "v24.0"}

    async def test_link_is_single_use_and_personal(self):
        a = await self.user("rossi")
        b = await self.user("bianchi")
        async with self.registry.pool.acquire() as conn:
            token = await tenants.create_link(conn, a)
            self.assertEqual(await tenants.link_owner(conn, token), a)
            self.assertIsNone(await tenants.link_owner(conn, token + "x"))
            other = await tenants.create_link(conn, b)
            self.assertEqual(await tenants.link_owner(conn, token, consume=True), a)
            self.assertIsNone(await tenants.link_owner(conn, token))  # usato
            await conn.execute("UPDATE gestione.whatsapp_link SET scade = now() - interval '1 second'")
            self.assertIsNone(await tenants.link_owner(conn, other))  # scaduto

    async def test_coexistence_onboarding(self):
        a = await self.user("rossi")
        await self.system(WHATSAPP_PROVIDER="cloud", WHATSAPP_PHONE_NUMBER_ID="111111")
        linked = []
        onb = whatsapp_onboarding.Onboarding(self.registry, self.config, graph_url=str(self.meta.make_url("")),
                                             on_linked=lambda: linked.append(True))
        self.addAsyncCleanup(onb.close)
        result = await onb.onboard(a, "codice", "999", "", whatsapp_onboarding.COEXISTENCE_EVENT, "esempio.it")
        self.assertEqual(result, {"numero": "+39 391 115 7714", "nome": "Studio", "coesistenza": True,
                                  "errori_sincronizzazione": []})
        calls = [(m, p) for m, p, *_ in self.graph]
        self.assertEqual(calls, [("GET", "/v24.0/oauth/access_token"), ("GET", "/v24.0/999/phone_numbers"),
                                 ("GET", "/v24.0/555555"), ("POST", "/v24.0/999/subscribed_apps"),
                                 ("POST", "/v24.0/555555/smb_app_data"), ("POST", "/v24.0/555555/smb_app_data")])
        self.assertEqual(self.graph[0][2], {"client_id": "1837905970796446", "client_secret": "s" * 32, "code": "codice"})
        self.assertEqual(self.graph[3][3], {"override_callback_uri": "https://esempio.it/whatsapp/webhook",
                                            "verify_token": "vt"})
        self.assertEqual([g[3]["sync_type"] for g in self.graph[4:]], ["smb_app_state_sync", "history"])
        self.assertTrue(all(g[4] == "Bearer token-cliente" for g in self.graph[1:]))  # mai registrato: già nell'app
        self.assertEqual(linked, [True])
        t = self.registry.get(a)
        self.assertEqual((t.phone_number_id, t.line_token, t.coexistence), ("555555", "token-cliente", True))
        self.assertEqual(self.registry.whatsapp_tokens(), {"555555": "token-cliente"})
        self.assertIn("token-cliente", self.registry.secrets)
        self.assertIn("555555", self.registry.whatsapp_lines())
        async with self.registry.pool.acquire() as conn:
            line = await tenants.get_line(conn, a)
        self.assertEqual((line["numero"], line["proprio"], line["coesistenza"]), ("+39 391 115 7714", True, True))
        self.assertNotIn("access_token", line)
        # L'admin salva la scheda dell'amministratore con lo stesso numero: il collegamento resta
        await self.line(a, "555555")
        self.assertEqual(self.registry.get(a).line_token, "token-cliente")
        await self.line(a, "")  # tolto dall'admin: torna al numero comune
        self.assertEqual(self.registry.whatsapp_tokens(), {})

    async def test_onboarding_page(self):
        a = await self.user("rossi")
        onb = whatsapp_onboarding.Onboarding(self.registry, self.config, graph_url=str(self.meta.make_url("")))
        app = web.Application()
        onb.routes(app)
        async with TestClient(TestServer(app)) as client:
            async with self.registry.pool.acquire() as conn:
                token = await tenants.create_link(conn, a)
            self.assertEqual((await client.get("/whatsapp/collega", params={"t": "falso"})).status, 403)
            page = await client.get("/whatsapp/collega", params={"t": token})
            text = await page.text()
            self.assertEqual(page.status, 200)
            self.assertIn("1837905970796446", text)
            self.assertIn("connect.facebook.net", page.headers["Content-Security-Policy"])
            bad = await client.post("/whatsapp/collega", json={"t": token, "code": "c", "waba_id": "x"})
            self.assertEqual(bad.status, 400)
            foreign = await client.post("/whatsapp/collega", json={"t": token, "code": "c", "waba_id": "999"},
                                        headers={"Origin": "https://altro.example"})
            self.assertEqual(foreign.status, 403)
            ok = await client.post("/whatsapp/collega", json={"t": token, "code": "c", "waba_id": "999",
                                                              "phone_number_id": "555555", "event": "FINISH"})
            self.assertEqual(((await ok.json())["numero"], ok.status), ("+39 391 115 7714", 200))
            again = await client.post("/whatsapp/collega", json={"t": token, "code": "c", "waba_id": "999"})
            self.assertEqual(again.status, 403)  # il link vale una volta sola

    async def test_onboarding_without_session_info(self):
        """La finestra di Meta non ha mandato l'account: lo si ricava dai permessi del token."""
        a = await self.user("rossi")
        onb = whatsapp_onboarding.Onboarding(self.registry, self.config, graph_url=str(self.meta.make_url("")))
        app = web.Application()
        onb.routes(app)
        async with TestClient(TestServer(app)) as client:
            async with self.registry.pool.acquire() as conn:
                token = await tenants.create_link(conn, a)
            dialog = "https://staticxx.facebook.com/x/connect/xd_arbiter/?version=46#cb=f1&origin=https%3A%2F%2Fx"
            ok = await client.post("/whatsapp/collega", json={"t": token, "code": "c", "waba_id": "",
                                                              "phone_number_id": "", "event": "",
                                                              "redirect_uri": dialog})
            self.assertEqual(((await ok.json())["numero"], ok.status), ("+39 391 115 7714", 200))
        await onb.close()
        calls = [(m, p) for m, p, *_ in self.graph]
        self.assertEqual(calls[:3], [("GET", "/v24.0/oauth/access_token"), ("GET", "/v24.0/debug_token"),
                                     ("GET", "/v24.0/999/phone_numbers")])
        self.assertEqual(self.graph[0][2]["redirect_uri"], dialog)  # identico, frammento compreso
        self.assertEqual(self.graph[1][2], {"input_token": "token-cliente",
                                            "access_token": "1837905970796446|" + "s" * 32})
        self.assertEqual(self.registry.get(a).phone_number_id, "555555")

    async def test_rejected_redirect_uri_falls_back(self):
        a = await self.user("rossi")
        onb = whatsapp_onboarding.Onboarding(self.registry, self.config, graph_url=str(self.meta.make_url("")))
        self.addAsyncCleanup(onb.close)
        await onb.onboard(a, "c", "999", "555555", "FINISH", "esempio.it", "https://sbagliato.facebook.com/")
        exchanges = [g[2] for g in self.graph if g[1].endswith("oauth/access_token")]
        self.assertEqual([e.get("redirect_uri") for e in exchanges], ["https://sbagliato.facebook.com/", None])

    async def test_dashboard(self):
        a = await self.user("rossi")
        dash = dashboard.Dashboard(self.registry, None, mock.AsyncMock(return_value={"linea": None, "state": None}))
        c = TestClient(TestServer(dashboard.build_app(dash)))
        await c.start_server()
        self.addAsyncCleanup(c.close)
        await c.post("/api/login", json={"username": "rossi", "password": "password-rossi"})
        await c.post("/api/password", json={"vecchia": "password-rossi", "nuova": "nuova password"})
        d = await (await c.get("/api/whatsapp")).json()
        self.assertEqual((d["linea"], d["pausa"]), (None, []))
        self.assertIn("non è attiva", d["non_disponibile"])
        self.assertEqual((await c.post("/api/whatsapp/collega")).status, 409)
        await self.system(WHATSAPP_ENABLED="true", WHATSAPP_PROVIDER="cloud", META_APP_ID="1837905970796446",
                          META_ES_CONFIG_ID="4242424")
        with mock.patch.dict(os.environ, {"PUBLIC_HOST": "esempio.it"}):
            self.assertIsNone((await (await c.get("/api/whatsapp")).json())["non_disponibile"])
            r = await c.post("/api/whatsapp/collega")
            url = (await r.json())["url"]
        self.assertTrue(url.startswith("https://esempio.it/whatsapp/collega?t="))
        async with self.registry.pool.acquire() as conn:
            self.assertEqual(await tenants.link_owner(conn, url.partition("t=")[2]), a)
            await tenants.pause(conn, a, "39333")
        d = await (await c.get("/api/whatsapp")).json()
        self.assertEqual([p["numero"] for p in d["pausa"]], ["39333"])
        self.assertEqual((await c.delete("/api/whatsapp/pausa/39333")).status, 200)
        self.assertEqual((await c.delete("/api/whatsapp/pausa/39333")).status, 404)

    async def test_pause_and_resume(self):
        a = await self.user("rossi")
        async with self.registry.pool.acquire() as conn:
            self.assertTrue(await tenants.pause(conn, a, "39333"))
            self.assertFalse(await tenants.pause(conn, a, "39333"))
        await self.registry.refresh()
        self.assertTrue(self.registry.is_paused(a, "39333"))
        self.assertFalse(self.registry.is_paused(a + 1, "39333"))
        async with self.registry.pool.acquire() as conn:
            self.assertEqual([p["numero"] for p in await tenants.paused(conn, a)], ["39333"])
            self.assertTrue(await tenants.resume(conn, a, "39333"))
            self.assertFalse(await tenants.resume(conn, a, "39333"))
        await self.registry.refresh()
        self.assertFalse(self.registry.is_paused(a, "39333"))


class TwilioTest(DbCase):
    """Twilio: linee per fornitore, codice di attivazione dei condomini, cellulare dell'amministratore."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.calls = []
        self.sender_status = "PENDING_VERIFICATION"

        async def handler(request):
            body = await request.json() if request.can_read_body else None
            self.calls.append((request.method, request.path, body))
            if request.path == "/v2/Channels/Senders" and request.method == "POST":
                return web.json_response({"sid": "XE1", "status": "CREATING"}, status=201)
            if request.path == "/v2/Channels/Senders/XE1" and request.method == "POST":
                if body["configuration"]["verification_code"] != "123456":
                    return web.json_response({"code": 63113, "message": "Verification failed"}, status=400)
                return web.json_response({"sid": "XE1", "status": "VERIFYING"})
            if request.path == "/v2/Channels/Senders/XE1" and request.method == "GET":
                return web.json_response({"sid": "XE1", "status": self.sender_status})
            if request.path == "/v2/Channels/Senders" and request.method == "GET":
                return web.json_response({"senders": [{"sid": "XE1", "sender_id": "whatsapp:+393331112222",
                                                       "status": "ONLINE"}], "meta": {}})
            return web.json_response({}, status=204 if request.method == "DELETE" else 200)

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handler)
        self.twilio = TestServer(app)
        await self.twilio.start_server()
        self.addAsyncCleanup(self.twilio.close)
        base = str(self.twilio.make_url(""))
        self.client = whatsapp_twilio.TwilioClient(lambda: {"account_sid": "AC1", "auth_token": "t"},
                                                   api_url=base, messaging_url=base)
        self.addAsyncCleanup(self.client.close)
        p = mock.patch.dict(os.environ, {"PUBLIC_HOST": "esempio.it"})
        p.start()
        self.addCleanup(p.stop)

    async def test_lines_belong_to_their_provider(self):
        a = await self.user("rossi", WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39333")
        await self.system(WHATSAPP_PROVIDER="cloud", WHATSAPP_PHONE_NUMBER_ID="111111")
        await self.line(a, "222222")
        self.assertEqual(self.registry.whatsapp_line(self.registry.get(a)), "222222")
        # Con Twilio la linea di Meta non vale: l'amministratore torna sul numero comune
        await self.system(WHATSAPP_PROVIDER="twilio", TWILIO_WHATSAPP_NUMBER="+14155238886")
        self.assertEqual(self.registry.whatsapp_line(self.registry.get(a)), "14155238886")
        self.assertEqual(self.registry.whatsapp_route("39333", "14155238886")[0].id, a)
        self.assertEqual(self.registry.whatsapp_lines(), {"14155238886"})
        async with self.registry.pool.acquire() as conn:
            self.assertIsNone(await tenants.get_line(conn, a))
            with self.assertRaises(tenants.Conflitto):  # è il numero comune
                await tenants.set_line(conn, a, "+1 415 523 8886")

    async def test_activation_code(self):
        a = await self.user("rossi", WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39333")
        b = await self.user("bianchi", WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39444")
        await self.system(WHATSAPP_ENABLED="true", WHATSAPP_PROVIDER="twilio", TWILIO_WHATSAPP_NUMBER="+14155238886")
        async with self.registry.pool.acquire() as conn:
            code = await tenants.activation_code(conn, a)
            self.assertEqual(await tenants.activation_code(conn, a), code)
            self.assertEqual(await tenants.activation_owner(conn, code.lower()), a)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        consent = ConsentPolicy(ConsentStore(os.path.join(tmp.name, "c.json")), "off")
        bus = mock.Mock(publish_inbound=mock.AsyncMock())
        ch = bot_whatsapp.WhatsAppChannel(bus, self.registry, consent)
        ch.provider = "twilio"
        ch.bridge = mock.Mock(send=mock.AsyncMock(), status={"state": "open"}, line_ready=lambda line: True)

        async def write(sender, text):
            await ch.on_bridge_message({"id": "SM" + sender + text[-2:], "jid": sender, "sender": sender, "text": text,
                                        "type": "text", "phone_number_id": "14155238886"})
            return ch.bridge.send.await_args.args[1]

        self.assertIn("Fatto", await write("39555", f"Attiva {code.lower()}"))
        self.assertEqual(self.registry.whatsapp_route("39555", "14155238886"), (self.registry.get(a), True))
        self.assertEqual(self.registry.get(a).get("WHATSAPP_ALLOWED_SENDERS"), "39333,39555")
        self.assertEqual(await write("39555", f"ATTIVA {code}"), bot_whatsapp.MSG_ALREADY_ACTIVE)
        self.assertEqual(await write("39444", f"ATTIVA {code}"), bot_whatsapp.MSG_TAKEN)  # già di Bianchi
        self.assertEqual(self.registry.whatsapp_route("39444", "14155238886")[0].id, b)
        bus.publish_inbound.assert_not_awaited()  # i codici non arrivano al modello
        async with self.registry.pool.acquire() as conn:
            new = await tenants.activation_code(conn, a, renew=True)
            self.assertIsNone(await tenants.activation_owner(conn, code))
        self.assertNotEqual(new, code)
        self.assertEqual(await write("39666", f"ATTIVA {code}"), bot_whatsapp.MSG_BAD_CODE)

    async def test_mobile_registration(self):
        a = await self.user("rossi", WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="*")
        b = await self.user("bianchi")
        await self.system(WHATSAPP_ENABLED="true", WHATSAPP_PROVIDER="twilio", TWILIO_WHATSAPP_NUMBER="+14155238886")
        pool = self.registry.pool
        with self.assertRaises(tenants.Conflitto):
            await twilio_cellulare.start(pool, self.client, a, "+14155238886", "Studio Rossi", "sms")
        reg = await twilio_cellulare.start(pool, self.client, a, "333 111 2222", "Studio Rossi", "sms")
        self.assertEqual((reg["numero"], reg["stato"]), ("+393331112222", "CREATING"))
        self.assertEqual(self.calls[-1][2]["webhook"]["callback_url"], "https://esempio.it/whatsapp/twilio")
        with self.assertRaises(tenants.Conflitto):  # lo stesso numero per un altro amministratore
            await twilio_cellulare.start(pool, self.client, b, "+393331112222", "Studio Bianchi", "sms")
        self.sender_status = "PENDING_VERIFICATION"
        self.assertTrue((await twilio_cellulare.refresh(pool, self.client, a))["attende_codice"])
        with self.assertRaises(twilio_cellulare.RegistrationError):
            await twilio_cellulare.verify(pool, self.client, a, "000000")
        self.sender_status = "TWILIO_REVIEW"
        reg = await twilio_cellulare.verify(pool, self.client, a, "123 456")
        self.assertEqual(reg["stato"], "TWILIO_REVIEW")
        # Diventa ONLINE mentre il pannello è chiuso: lo attiva il servizio WhatsApp
        self.sender_status = "ONLINE"
        await twilio_cellulare.refresh_all(pool, self.client)
        await self.registry.refresh()
        t = self.registry.get(a)
        self.assertEqual(self.registry.whatsapp_line(t), "393331112222")
        self.assertEqual(self.registry.whatsapp_route("39999", "393331112222"), (t, True))
        async with pool.acquire() as conn:
            line = await tenants.get_line(conn, a)
            self.assertIsNone(await tenants.twilio_registration(conn, a))
        self.assertEqual((line["numero"], line["proprio"]), ("+393331112222", True))
        await twilio_cellulare.cancel(pool, self.client, a)
        self.assertIn(("DELETE", "/v2/Channels/Senders/XE1", None), self.calls)
        await self.registry.refresh()
        self.assertEqual(self.registry.whatsapp_line(self.registry.get(a)), "14155238886")

    async def test_dashboard(self):
        a = await self.user("rossi", WHATSAPP_ENABLED="true")
        await self.system(WHATSAPP_ENABLED="true", WHATSAPP_PROVIDER="twilio", TWILIO_WHATSAPP_NUMBER="+14155238886",
                          TWILIO_SANDBOX_KEYWORD="join vento-sole", TWILIO_ACCOUNT_SID="AC" + "1" * 32,
                          TWILIO_AUTH_TOKEN="2" * 32)
        dash = dashboard.Dashboard(self.registry, None, mock.AsyncMock(return_value={"linea": "+14155238886",
                                                                                     "state": "open"}))
        dash._twilio = self.client
        c = TestClient(TestServer(dashboard.build_app(dash)))
        await c.start_server()
        self.addAsyncCleanup(c.close)
        await c.post("/api/login", json={"username": "rossi", "password": "password-rossi"})
        await c.post("/api/password", json={"vecchia": "password-rossi", "nuova": "nuova password"})
        d = await (await c.get("/api/whatsapp")).json()
        self.assertEqual((d["fornitore"], d["non_disponibile"], d["registrazione"]), ("twilio", None, None))
        act = d["attivazione"]
        self.assertEqual(act["join_link"], "https://wa.me/14155238886?text=join%20vento-sole")
        self.assertEqual(act["link"], f"https://wa.me/14155238886?text=ATTIVA%20{act['codice']}")
        self.assertIn(act["link"], (await (await c.get("/api/config")).json())["vars"]["WHATSAPP_ATTIVAZIONE"])
        r = await c.post("/api/whatsapp/cellulare", json={"numero": "123", "nome": "Studio", "metodo": "sms"})
        self.assertEqual(r.status, 400)
        r = await c.post("/api/whatsapp/cellulare", json={"numero": "+39 333 111 2222", "nome": "Studio Rossi"})
        self.assertEqual((await r.json())["registrazione"]["numero"], "+393331112222")
        r = await c.post("/api/whatsapp/cellulare/codice", json={"codice": "123456"})
        self.assertEqual(r.status, 200)
        self.assertEqual((await c.post("/api/whatsapp/attivazione")).status, 200)
        self.assertNotEqual((await (await c.get("/api/whatsapp")).json())["attivazione"]["codice"], act["codice"])
        self.assertEqual((await c.delete("/api/whatsapp/cellulare")).status, 200)


if __name__ == "__main__":
    unittest.main()
