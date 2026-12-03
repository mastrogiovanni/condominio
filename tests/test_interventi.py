"""Gestione interventi (interventi/): workflow, scadenze delle manutenzioni, password, validazione e,
con INTERVENTI_TEST_DATABASE_URL (PostgreSQL usa-e-getta, vedi ./scripts/test.sh), le due API end-to-end:
credenziali dall'admin, primo accesso, segnalazioni, fatture e separazione tra AC."""
import os
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal

from condominio.interventi import auth, ricorrenze, workflow
from condominio.interventi.web_common import Invalido, data_ora, importo, intero, testo

DB_URL = os.environ.get("INTERVENTI_TEST_DATABASE_URL")


class WorkflowTest(unittest.TestCase):
    def test_every_target_exists(self):
        for da, verso in workflow.PASSAGGI.items():
            self.assertIn(da, workflow.STATI)
            for a in verso:
                self.assertIn(a, workflow.STATI)
        self.assertEqual(set(workflow.PASSAGGI), set(workflow.STATI))

    def test_every_state_reachable_from_start(self):
        seen, todo = set(), [workflow.INIZIALE]
        while todo:
            s = todo.pop()
            if s not in seen:
                seen.add(s)
                todo.extend(workflow.PASSAGGI[s])
        self.assertEqual(seen, set(workflow.STATI))

    def test_requirements(self):
        ok = dict(operaio=True, data=True, esito=True)
        workflow.controlla_passaggio("aperta", "assegnata", **ok)
        with self.assertRaisesRegex(workflow.PassaggioNonValido, "operaio"):
            workflow.controlla_passaggio("aperta", "assegnata", **{**ok, "operaio": False})
        with self.assertRaisesRegex(workflow.PassaggioNonValido, "data"):
            workflow.controlla_passaggio("assegnata", "sopralluogo", **{**ok, "data": False})
        with self.assertRaisesRegex(workflow.PassaggioNonValido, "esito"):
            workflow.controlla_passaggio("programmata", "completata", **{**ok, "esito": False})
        with self.assertRaisesRegex(workflow.PassaggioNonValido, "non si può"):
            workflow.controlla_passaggio("aperta", "pagata", **ok)
        with self.assertRaises(workflow.PassaggioNonValido):
            workflow.controlla_passaggio("aperta", "inventato", **ok)
        self.assertEqual(workflow.passaggi("pagata"), ())


class RicorrenzeTest(unittest.TestCase):
    def test_add(self):
        self.assertEqual(ricorrenze.aggiungi(date(2026, 1, 31), 1, "mesi"), date(2026, 2, 28))
        self.assertEqual(ricorrenze.aggiungi(date(2028, 1, 31), 1, "mesi"), date(2028, 2, 29))
        self.assertEqual(ricorrenze.aggiungi(date(2026, 11, 15), 3, "mesi"), date(2027, 2, 15))
        self.assertEqual(ricorrenze.aggiungi(date(2028, 2, 29), 1, "anni"), date(2029, 2, 28))
        self.assertEqual(ricorrenze.aggiungi(date(2026, 1, 1), 2, "settimane"), date(2026, 1, 15))
        with self.assertRaises(ValueError):
            ricorrenze.aggiungi(date(2026, 1, 1), 0, "giorni")

    def test_next_keeps_day_of_month(self):
        # 31 gennaio, ogni mese: dopo febbraio si torna al 31
        self.assertEqual(ricorrenze.prossima_dopo(date(2026, 2, 28), date(2026, 2, 28), 1, "mesi", date(2026, 1, 31)),
                         date(2026, 3, 31))

    def test_next_skips_missed(self):
        # Servizio spento per mesi: una sola segnalazione, poi la prossima data futura
        self.assertEqual(ricorrenze.prossima_dopo(date(2026, 1, 10), date(2026, 6, 20), 1, "mesi"), date(2026, 7, 10))

    def test_next_when_generated_early(self):
        # Generata 3 giorni prima della scadenza: la prossima è dopo la scadenza, non dopo oggi
        self.assertEqual(ricorrenze.prossima_dopo(date(2026, 12, 1), date(2026, 11, 28), 1, "mesi"), date(2027, 1, 1))


class AuthTest(unittest.TestCase):
    def test_hash(self):
        h = auth.hash_password("una password lunga")
        self.assertTrue(auth.verify_password("una password lunga", h))
        self.assertFalse(auth.verify_password("un'altra", h))
        self.assertFalse(auth.verify_password("x", "rotto"))
        self.assertFalse(auth.verify_password("x", None))
        self.assertNotEqual(h, auth.hash_password("una password lunga"))  # sale diverso

    def test_generated(self):
        pw = auth.genera_password()
        self.assertIsNone(auth.controlla_password(pw))
        self.assertFalse(set(pw) & set("0O1lI"))
        self.assertIsNotNone(auth.controlla_password("corta"))

    def test_throttle(self):
        t = auth.Throttle(max_failures=2)
        t.fail("ip")
        self.assertFalse(t.blocked("ip"))
        t.fail("ip")
        self.assertTrue(t.blocked("ip", "altro"))
        t.reset("ip")
        self.assertFalse(t.blocked("ip"))


class ValidationTest(unittest.TestCase):
    def test_money(self):
        self.assertEqual(importo("1.234,50", "x"), Decimal("1234.50"))
        self.assertEqual(importo("€ 99.9", "x"), Decimal("99.90"))
        self.assertEqual(importo(120.5, "x"), Decimal("120.50"))
        self.assertIsNone(importo("", "x"))
        with self.assertRaises(Invalido):
            importo("abc", "x")
        with self.assertRaises(Invalido):
            importo("1e12", "x")

    def test_other(self):
        self.assertEqual(data_ora("2026-12-01T09:30", "x"), datetime(2026, 12, 1, 9, 30))
        with self.assertRaises(Invalido):
            data_ora("domani", "x")
        with self.assertRaises(Invalido):
            intero(True, "x")
        with self.assertRaises(Invalido):
            testo({"a": 1}, "x")
        with self.assertRaises(Invalido):
            testo("", "x", obbligatorio=True)
        with self.assertRaises(Invalido):
            testo("a" * 11, "x", max_len=10)


@unittest.skipUnless(DB_URL, "INTERVENTI_TEST_DATABASE_URL non impostata")
class ApiTest(unittest.IsolatedAsyncioTestCase):
    """Le due interfacce contro un PostgreSQL vero, come le usa il browser."""

    H = {"X-Requested-With": "gi"}

    async def asyncSetUp(self):
        import asyncpg
        from aiohttp.test_utils import TestClient, TestServer

        from condominio.interventi import ac, admin, db
        conn = await asyncpg.connect(DB_URL)
        await conn.execute("DROP SCHEMA IF EXISTS interventi CASCADE")
        await conn.close()
        self.pool = await db.connect(DB_URL)
        self.admin = TestClient(TestServer(admin.make_app(self.pool)))
        await self.admin.start_server()
        self.clients = [self.admin]

        async def ac_client():
            c = TestClient(TestServer(ac.make_app(self.pool)))
            await c.start_server()
            self.clients.append(c)
            return c
        self.ac_client = ac_client

    async def asyncTearDown(self):
        for c in self.clients:
            await c.close()
        await self.pool.close()

    async def call(self, client, method, path, json=None, status=200, **kw):
        r = await client.request(method, path, json=json, headers=self.H, **kw)
        out = await r.json()
        self.assertEqual(r.status, status, out)
        return out

    async def new_ac(self, username="mario.rossi"):
        """Admin registra l'AC; l'AC entra e cambia la password provvisoria."""
        cred = await self.call(self.admin, "POST", "/api/amministratori",
                               {"nome": "Mario Rossi", "username": username}, status=201)
        c = await self.ac_client()
        await self.call(c, "POST", "/api/login", {"username": username, "password": cred["password"]})
        await self.call(c, "GET", "/api/condomini", status=403)  # prima va cambiata la password
        await self.call(c, "POST", "/api/password", {"attuale": cred["password"], "nuova": "nuova-password-1"})
        return c

    async def test_admin_and_first_login(self):
        c = await self.new_ac()
        s = await self.call(c, "GET", "/api/sessione")
        self.assertEqual(s["ac"]["username"], "mario.rossi")
        self.assertFalse(s["ac"]["cambia_password"])
        await self.call(self.admin, "POST", "/api/amministratori", {"nome": "X", "username": "mario.rossi"},
                        status=409)
        await self.call(self.admin, "POST", "/api/amministratori", {"nome": "X", "username": "A B"}, status=400)
        [a] = await self.call(self.admin, "GET", "/api/amministratori")
        # Disattivato: la sessione aperta non vale più e il login fallisce
        await self.call(self.admin, "PUT", f"/api/amministratori/{a['id']}", {"nome": "Mario Rossi", "attivo": False})
        await self.call(c, "GET", "/api/condomini", status=401)
        await self.call(c, "POST", "/api/login", {"username": "mario.rossi", "password": "nuova-password-1"},
                        status=401)
        # Eliminazione solo riscrivendo il nome utente
        await self.call(self.admin, "DELETE", f"/api/amministratori/{a['id']}", status=400)
        await self.call(self.admin, "DELETE", f"/api/amministratori/{a['id']}?conferma=mario.rossi")
        self.assertEqual(await self.call(self.admin, "GET", "/api/amministratori"), [])

    async def test_requires_header_and_login(self):
        c = await self.ac_client()
        r = await c.post("/api/login", json={"username": "x", "password": "y"})  # senza X-Requested-With
        self.assertEqual(r.status, 403)
        await self.call(c, "GET", "/api/segnalazioni", status=401)
        await self.call(c, "POST", "/api/login", {"username": "nessuno", "password": "sbagliata"}, status=401)

    async def test_admin_password(self):
        from aiohttp.test_utils import TestClient, TestServer

        from condominio.interventi import admin
        c = TestClient(TestServer(admin.make_app(self.pool, password="segreto-lungo")))
        await c.start_server()
        self.clients.append(c)
        await self.call(c, "GET", "/api/amministratori", status=401)
        await self.call(c, "POST", "/api/login", {"password": "sbagliata"}, status=401)
        await self.call(c, "POST", "/api/login", {"password": "segreto-lungo"})
        await self.call(c, "GET", "/api/amministratori")

    async def test_behind_traefik(self):
        from aiohttp.test_utils import TestClient, TestServer

        from condominio.interventi import admin
        proxy = {"X-Forwarded-For": "203.0.113.7", "X-Forwarded-Proto": "https",
                 "X-Forwarded-Prefix": "/interventi/admin"}
        # Senza password l'amministrazione non è mai servita a chi arriva da Traefik (pagina compresa)
        self.assertEqual((await self.admin.get("/", headers=proxy)).status, 403)
        self.assertEqual((await self.admin.get("/api/amministratori", headers={**self.H, **proxy})).status, 403)
        await self.call(self.admin, "GET", "/api/amministratori")  # in locale sì
        # Con password: cookie proprio dell'amministrazione, Secure e limitato al prefisso
        c = TestClient(TestServer(admin.make_app(self.pool, password="segreto-lungo", trust_proxy=True)))
        await c.start_server()
        self.clients.append(c)
        self.assertEqual((await c.get("/", headers=proxy)).status, 200)
        r = await c.post("/api/login", json={"password": "segreto-lungo"}, headers={**self.H, **proxy})
        self.assertEqual(r.status, 200)
        cookie = r.cookies["gi_admin"]
        self.assertEqual(cookie["path"], "/interventi/admin/")
        self.assertTrue(cookie["secure"])
        # Tentativi falliti contati per l'IP vero (X-Forwarded-For), non per quello di Traefik
        for _ in range(8):
            await c.post("/api/login", json={"password": "no"}, headers={**self.H, **proxy})
        blocked = await c.post("/api/login", json={"password": "segreto-lungo"}, headers={**self.H, **proxy})
        self.assertEqual(blocked.status, 429)
        other = await c.post("/api/login", json={"password": "segreto-lungo"},
                             headers={**self.H, **proxy, "X-Forwarded-For": "198.51.100.1"})
        self.assertEqual(other.status, 200)
        # La dashboard AC usa il suo cookie: le due sessioni non si sovrascrivono
        cred = await self.call(self.admin, "POST", "/api/amministratori",
                               {"nome": "Mario Rossi", "username": "mario.rossi"}, status=201)
        ac = await self.ac_client()
        r = await ac.post("/api/login", json={"username": "mario.rossi", "password": cred["password"]},
                          headers={**self.H, **proxy, "X-Forwarded-Prefix": "/interventi/amministratore"})
        self.assertEqual(r.status, 200)
        self.assertNotIn("gi_admin", r.cookies)
        self.assertEqual(r.cookies["gi_sessione"]["path"], "/interventi/amministratore/")

    async def test_workflow_and_invoice(self):
        c = await self.new_ac()
        cond = await self.call(c, "POST", "/api/condomini", {"nome": "Via Roma 12"}, status=201)
        op = await self.call(c, "POST", "/api/operai", {"nome": "Luigi", "mestiere": "Idraulico",
                                                         "telefono": "333 1234567"}, status=201)
        s = await self.call(c, "POST", "/api/segnalazioni", {"condominio_id": cond["id"], "titolo": "Perdita",
                                                             "priorita": "urgente"}, status=201)
        d = await self.call(c, "GET", f"/api/segnalazioni/{s['id']}")
        self.assertEqual((d["stato"], d["numero"], d["anno"]), ("aperta", 1, date.today().year))
        sid = s["id"]
        url = f"/api/segnalazioni/{sid}/stato"
        await self.call(c, "POST", url, {"stato": "assegnata"}, status=409)  # manca l'operaio
        await self.call(c, "POST", url, {"stato": "pagata"}, status=409)
        await self.call(c, "POST", url, {"stato": "assegnata", "operaio_id": op["id"]})
        domani = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT09:30")
        await self.call(c, "POST", url, {"stato": "sopralluogo", "appuntamento": domani, "nota": "Al citofono"})
        await self.call(c, "POST", url, {"stato": "completata"}, status=409)  # manca l'esito
        await self.call(c, "POST", url, {"stato": "completata", "esito": "Sostituito il raccordo"})
        # La fattura caricata porta a "fatturata", il pagamento a "pagata"
        from aiohttp import FormData
        form = FormData()
        form.add_field("segnalazione_id", str(sid))
        form.add_field("numero", "45/A")
        form.add_field("importo", "180,00")
        form.add_field("file", b"%PDF-1.4 prova", filename="fattura 45.pdf", content_type="application/pdf")
        f = await self.call(c, "POST", "/api/fatture", data=form, status=201)
        d = await self.call(c, "GET", f"/api/segnalazioni/{sid}")
        self.assertEqual(d["stato"], "fatturata")
        [fat] = d["fatture"]
        self.assertEqual((fat["importo"], fat["operaio_id"], fat["condominio_id"]), (180.0, op["id"], cond["id"]))
        r = await c.get(f"/api/fatture/{f['id']}/file")
        self.assertEqual(await r.read(), b"%PDF-1.4 prova")
        self.assertIn("attachment", r.headers["Content-Disposition"])
        await self.call(c, "PUT", f"/api/fatture/{f['id']}", {**fat, "stato": "pagata"})
        d = await self.call(c, "GET", f"/api/segnalazioni/{sid}")
        self.assertEqual(d["stato"], "pagata")
        self.assertEqual([e["stato_a"] for e in d["eventi"]],
                         ["aperta", "assegnata", "sopralluogo", "completata", "fatturata", "pagata"])
        # File non ammesso
        bad = FormData()
        bad.add_field("file", b"<script>", filename="x.html", content_type="text/html")
        await self.call(c, "POST", "/api/fatture", data=bad, status=400)
        # Condominio con segnalazioni: si archivia, non si elimina
        await self.call(c, "DELETE", f"/api/condomini/{cond['id']}", status=409)
        p = await self.call(c, "GET", "/api/panoramica")
        self.assertEqual(p["conteggi"], {"pagata": 1})
        found = await self.call(c, "GET", f"/api/segnalazioni?q=1/{date.today().year}")
        self.assertEqual([x["id"] for x in found], [sid])

    async def test_tenants_are_separated(self):
        a = await self.new_ac("anna")
        b = await self.new_ac("bruno")
        cond = await self.call(a, "POST", "/api/condomini", {"nome": "Di Anna"}, status=201)
        s = await self.call(a, "POST", "/api/segnalazioni", {"condominio_id": cond["id"], "titolo": "Guasto"},
                            status=201)
        self.assertEqual(await self.call(b, "GET", "/api/condomini"), [])
        self.assertEqual(await self.call(b, "GET", "/api/segnalazioni"), [])
        await self.call(b, "GET", f"/api/segnalazioni/{s['id']}", status=404)
        await self.call(b, "PUT", f"/api/condomini/{cond['id']}", {"nome": "Mio"}, status=404)
        await self.call(b, "DELETE", f"/api/segnalazioni/{s['id']}", status=404)
        await self.call(b, "POST", f"/api/segnalazioni/{s['id']}/stato", {"stato": "annullata"}, status=404)
        # Non si può creare nulla che punti ai dati di un altro AC
        await self.call(b, "POST", "/api/segnalazioni", {"condominio_id": cond["id"], "titolo": "X"}, status=400)
        from aiohttp import FormData
        form = FormData()
        form.add_field("segnalazione_id", str(s["id"]))
        form.add_field("numero", "1")
        await self.call(b, "POST", "/api/fatture", data=form, status=400)
        # Ogni AC ha la sua numerazione
        cb = await self.call(b, "POST", "/api/condomini", {"nome": "Di Bruno"}, status=201)
        sb = await self.call(b, "POST", "/api/segnalazioni", {"condominio_id": cb["id"], "titolo": "Guasto"},
                             status=201)
        self.assertEqual((await self.call(b, "GET", f"/api/segnalazioni/{sb['id']}"))["numero"], 1)

    async def test_routine(self):
        from condominio.interventi import db
        c = await self.new_ac()
        cond = await self.call(c, "POST", "/api/condomini", {"nome": "Via Roma 12"}, status=201)
        op = await self.call(c, "POST", "/api/operai", {"nome": "Luigi"}, status=201)
        oggi = date.today()
        r = await self.call(c, "POST", "/api/routine", {
            "condominio_id": cond["id"], "titolo": "Controllo filtro acqua", "ogni": 1, "unita": "mesi",
            "inizio": (oggi + timedelta(days=2)).isoformat(), "operaio_id": op["id"]}, status=201)
        self.assertEqual(await db.genera_scadute(self.pool, oggi - timedelta(days=10)), 0)
        self.assertEqual(await db.genera_scadute(self.pool, oggi), 1)  # entro i 3 giorni di anticipo
        self.assertEqual(await db.genera_scadute(self.pool, oggi), 0)  # non due volte
        [s] = await self.call(c, "GET", f"/api/segnalazioni?routine={r['id']}")
        self.assertEqual((s["titolo"], s["stato"], s["operaio_id"]), ("Controllo filtro acqua", "assegnata", op["id"]))
        [rr] = await self.call(c, "GET", "/api/routine")
        self.assertEqual(rr["prossima"], ricorrenze.aggiungi(oggi + timedelta(days=2), 1, "mesi").isoformat())
        await self.call(c, "POST", f"/api/routine/{r['id']}/genera", status=201)
        self.assertEqual(len(await self.call(c, "GET", f"/api/segnalazioni?routine={r['id']}")), 2)


if __name__ == "__main__":
    unittest.main()
