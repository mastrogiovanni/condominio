"""Percorso di un messaggio senza NATS né database: core (controlli, Pi finto, idempotenza) e bot."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from telegram.error import Forbidden, InvalidToken, NetworkError, TimedOut

import bot_telegram
import bot_whatsapp
import core
from bus import Inbound, Outbound, make_reply_to, parse_reply_to
from channel import Channel, PermanentDeliveryError
from pi_harness import PiResult
from store import FINAL


class FakeStore:
    """Come store.Store, in memoria: una riga per msg_id."""

    pool = "collegato"

    def __init__(self):
        self.rows: dict[str, dict] = {}
        self.fail_finish = 0

    async def get(self, msg_id):
        row = self.rows.get(msg_id)
        return dict(row) if row else None

    async def record(self, *, msg_id, status, reply=None, error=None, **fields):
        if msg_id not in self.rows:
            self.rows[msg_id] = dict(msg_id=msg_id, status=status, reply=reply, error=error, attempts=1, **fields)
        return dict(self.rows[msg_id])

    async def retry(self, msg_id, attempt):
        self.rows[msg_id]["attempts"] = attempt

    async def finish(self, msg_id, *, status, reply, error, model=None, tools=None, tokens_in=None,
                     tokens_out=None, cost=None):
        """Stessa firma di store.Store.finish: un argomento mancante deve far fallire i test."""
        fields = dict(status=status, reply=reply, error=error, model=model, tools=tools,
                      tokens_in=tokens_in, tokens_out=tokens_out, cost=cost)
        if self.fail_finish:
            self.fail_finish -= 1
            raise OSError("database giù")
        self.rows[msg_id].update(fields)

    async def delivery(self, msg_id, error):
        self.rows[msg_id]["delivery_error"] = error


class FakeBus:
    def __init__(self):
        self.outbound: list[Outbound] = []
        self.events: list[tuple[str, str]] = []
        self.receipts: list[tuple[str, str | None]] = []
        self.inbound: list[Inbound] = []
        self.drafts = []
        self.fail_publish = 0
        self.fail_email = 0

    async def publish_email_draft(self, draft):
        if self.fail_email:
            self.fail_email -= 1
            raise OSError("NATS giù")
        self.drafts.append(draft.validate())

    async def publish_outbound(self, msg):
        self.outbound.append(msg)

    async def publish_inbound(self, msg):
        if self.fail_publish:
            self.fail_publish -= 1
            raise OSError("NATS giù")
        self.inbound.append(msg)

    async def event(self, inbound, kind, text=None):
        self.events.append((kind, text))

    async def receipt(self, out, error=None):
        self.receipts.append((out.in_reply_to, error))

    async def put_status(self, source, status):
        pass


class FakeSession:
    def __init__(self, result):
        self.result = result
        self.prompts = []
        self.delay = 0
        self.closed = 0

    async def new_conversation(self):
        self.closed += 1
        return True

    async def send_message(self, prompt):
        self.prompts.append(prompt)
        await asyncio.sleep(self.delay)
        result = self.result.pop(0) if isinstance(self.result, list) else self.result
        if isinstance(result, Exception):
            raise result
        return result


def queued(inbound: Inbound, attempt: int = 1):
    """Un messaggio come arriva da JetStream."""
    return SimpleNamespace(data=inbound.to_bytes(), metadata=SimpleNamespace(num_delivered=attempt))


def inbound(**overrides) -> Inbound:
    fields = dict(id="whatsapp:39333@s.whatsapp.net:ABC", reply_to="whatsapp:39333@s.whatsapp.net",
                  chat_id="wa-39333", sender="39333", sender_name="Mario", text="Quando passa l'ascensore?")
    return Inbound(**{**fields, **overrides})


class TestCore(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = FakeStore()
        self.bus = FakeBus()
        self.session = FakeSession(PiResult(text="Risposta", model="m", tokens_in=1, tokens_out=2, cost=0.1,
                                            tools=["leggi_documento: avvisi/a.md"]))
        pool = mock.Mock(get=lambda chat_id: self.session)
        self.core = core.Core(self.store, self.bus, pool, mock.Mock(check=lambda _: None),
                              mock.Mock(apply=lambda text: text))

    async def test_answered_and_queued(self):
        m = inbound()
        await self.core.handle(queued(m))
        row = self.store.rows[m.id]
        self.assertEqual((row["status"], row["reply"], row["text"]), ("answered", "Risposta", m.text))
        self.assertEqual(row["tools"], ["leggi_documento: avvisi/a.md"])
        [out] = self.bus.outbound
        self.assertEqual((out.id, out.in_reply_to, out.reply_to, out.chat_id, out.text),
                         ("reply:" + m.id, m.id, m.reply_to, "wa-39333", "Risposta"))
        self.assertEqual(self.bus.events[0], ("typing", None))

    async def test_redelivered_after_answer_is_not_processed_again(self):
        """Crash dopo aver salvato la risposta ma prima dell'ack: la risposta viene solo ripubblicata."""
        m = inbound()
        await self.core.handle(queued(m))
        await self.core.handle(queued(m, attempt=2))
        self.assertEqual(len(self.session.prompts), 1)
        self.assertEqual([o.id for o in self.bus.outbound], ["reply:" + m.id] * 2)  # JetStream scarta il doppione

    async def test_interrupted_message_is_processed_again(self):
        """Crash mentre Pi rispondeva: la risposta non esiste ancora, il messaggio non è consegnato."""
        m = inbound()
        await self.store.record(msg_id=m.id, status="processing", text=m.text)
        await self.core.handle(queued(m, attempt=2))
        self.assertEqual(len(self.session.prompts), 1)
        self.assertEqual(self.store.rows[m.id]["status"], "answered")
        self.assertEqual(self.store.rows[m.id]["attempts"], 2)

    async def test_gives_up_after_max_attempts(self):
        m = inbound()
        await self.store.record(msg_id=m.id, status="processing", text=m.text)
        await self.core.handle(queued(m, attempt=core.MAX_ATTEMPTS + 1))
        self.assertEqual(self.session.prompts, [])
        self.assertEqual(self.store.rows[m.id]["status"], "error")
        self.assertEqual(self.bus.outbound[0].text, core.ERROR_MESSAGE)

    async def test_rate_limit_only_on_first_delivery(self):
        self.core.rate_limiter = mock.Mock(check=mock.Mock(return_value="troppi messaggi ravvicinati"))
        m = inbound()
        await self.store.record(msg_id=m.id, status="processing", text=m.text)
        await self.core.handle(queued(m, attempt=2))
        self.core.rate_limiter.check.assert_not_called()
        self.assertEqual(self.store.rows[m.id]["status"], "answered")

        other = inbound(id="whatsapp:x:2")
        await self.core.handle(queued(other))
        self.assertEqual(self.store.rows[other.id]["status"], "rate_limited")
        self.assertEqual(self.bus.outbound[-1].text, core.MSG_RATE_LIMIT)

    async def test_unauthorized_is_silent_and_text_not_stored(self):
        m = inbound(allowed=False, text=None)
        await self.core.handle(queued(m))
        self.assertEqual(self.bus.outbound, [])
        self.assertEqual(self.session.prompts, [])
        self.assertEqual(self.store.rows[m.id]["status"], "blocked")
        self.assertIsNone(self.store.rows[m.id]["text"])

    async def test_unauthorized_telegram_gets_notice(self):
        m = inbound(id="telegram:1:1", reply_to="telegram:1", chat_id="1", allowed=False, text=None,
                    notify_blocked=True)
        await self.core.handle(queued(m))
        self.assertEqual([o.text for o in self.bus.outbound], [core.MSG_NOT_ALLOWED])

    async def test_pi_error_details_stay_internal(self):
        self.session.result = PiResult(error="dettaglio tecnico")
        m = inbound()
        await self.core.handle(queued(m))
        self.assertEqual(self.bus.outbound[0].text, core.ERROR_MESSAGE)
        self.assertEqual((self.store.rows[m.id]["status"], self.store.rows[m.id]["error"]),
                         ("error", "dettaglio tecnico"))

    async def test_pi_exception(self):
        self.session.result = RuntimeError("guasto")
        m = inbound()
        await self.core.handle(queued(m))
        self.assertEqual(self.bus.outbound[0].text, core.ERROR_MESSAGE)
        self.assertEqual(self.store.rows[m.id]["status"], "error")

    async def test_too_long_never_reaches_pi(self):
        m = inbound(text="x" * 5000)
        await self.core.handle(queued(m))
        self.assertEqual(self.session.prompts, [])
        self.assertEqual(self.store.rows[m.id]["status"], "rejected")
        self.assertEqual(self.bus.outbound[0].text, core.MSG_TOO_LONG)

    async def test_invalid_messages_are_dropped(self):
        for data in (b"non json", b"{}", inbound(chat_id="../etc").to_bytes(),
                     inbound(reply_to="sms:123").to_bytes()):
            await self.core.handle(SimpleNamespace(data=data, metadata=SimpleNamespace(num_delivered=1)))
        self.assertEqual((self.session.prompts, self.store.rows, self.bus.outbound), ([], {}, []))

    async def test_concurrent_copy_is_requeued(self):
        self.session.delay = 0.05
        m = inbound()
        first = asyncio.create_task(self.core.handle(queued(m)))
        await asyncio.sleep(0.01)
        with self.assertRaises(RuntimeError):
            await self.core.handle(queued(m, attempt=2))
        await first
        self.assertEqual(len(self.session.prompts), 1)

    async def test_wait_message_when_slow(self):
        self.session.delay = 0.05
        with mock.patch.object(core, "WAIT_MESSAGE_DELAY", 0.01):
            await self.core.handle(queued(inbound()))
        self.assertIn(("wait", core.WAIT_MESSAGE), self.bus.events)

    async def test_answer_is_saved_even_if_database_hiccups(self):
        self.store.fail_finish = 2
        m = inbound()
        with mock.patch.object(core.asyncio, "sleep", mock.AsyncMock()):
            await self.core.handle(queued(m))
        self.assertEqual(self.store.rows[m.id]["status"], "answered")
        self.assertEqual(len(self.session.prompts), 1)

    async def test_publish_failure_requeues_without_reprocessing(self):
        m = inbound()
        self.bus.publish_outbound = mock.AsyncMock(side_effect=OSError("NATS giù"))
        with self.assertRaises(OSError):  # nak: il messaggio torna in coda
            await self.core.handle(queued(m))
        self.bus.publish_outbound = FakeBus.publish_outbound.__get__(self.bus)
        await self.core.handle(queued(m, attempt=2))
        self.assertEqual(len(self.session.prompts), 1)
        self.assertEqual(self.bus.outbound[0].text, "Risposta")

    def test_final_statuses(self):
        self.assertNotIn("processing", FINAL)


class TestEmailAnswer(unittest.IsolatedAsyncioTestCase):
    """Risposta definitiva per email: bozza in coda, avviso in chat, conversazione chiusa."""

    EMAIL = {"to": "mario.rossi@gmail.com", "subject": "Rate da pagare",
             "body": "Gentile Mario,\nla prossima rata è di 120 € entro il 30/11.", "soggetto": "ROSSI MARIO"}

    def setUp(self):
        self.store = FakeStore()
        self.bus = FakeBus()
        self.session = FakeSession(PiResult(text="Arrivederci!", model="m", email=dict(self.EMAIL),
                                            tools=["invia_risposta_email: Rate da pagare"]))
        pool = mock.Mock(get=lambda chat_id: self.session)
        self.core = core.Core(self.store, self.bus, pool, mock.Mock(check=lambda _: None),
                              mock.Mock(apply=lambda text: text.replace("SEGRETO", "[RIMOSSO]")))

    async def test_draft_queued_chat_notified_conversation_closed(self):
        m = inbound()
        await self.core.handle(queued(m))
        [draft] = self.bus.drafts
        self.assertEqual((draft.id, draft.to, draft.subject),
                         ("answer:" + m.id, ["mario.rossi@gmail.com"], "Rate da pagare"))
        self.assertTrue(draft.body.startswith(self.EMAIL["body"]))
        [out] = self.bus.outbound
        self.assertIn("m•••@gmail.com", out.text)
        self.assertIn("email", out.text)
        self.assertNotIn("120 €", out.text)          # la risposta non va in chat
        self.assertNotIn("mario.rossi", out.text)    # né l'indirizzo completo
        self.assertEqual(self.session.closed, 1)
        row = self.store.rows[m.id]
        self.assertEqual((row["status"], row["reply"]), ("answered", out.text))
        self.assertIn("email: m•••@gmail.com", row["tools"])

    async def test_redelivery_does_not_duplicate(self):
        m = inbound()
        await self.core.handle(queued(m))
        await self.core.handle(queued(m, attempt=2))
        self.assertEqual(len(self.bus.drafts), 1)
        self.assertEqual(len(self.session.prompts), 1)
        self.assertEqual(self.session.closed, 1)

    async def test_queue_failure_requeues_message(self):
        self.bus.fail_email = 1
        m = inbound()
        with self.assertRaises(OSError):
            await self.core.handle(queued(m))
        self.assertEqual(self.store.rows[m.id]["status"], "processing")
        self.assertEqual((self.bus.outbound, self.session.closed), ([], 0))
        await self.core.handle(queued(m, attempt=2))
        self.assertEqual(len(self.bus.drafts), 1)

    async def test_email_sent_even_if_final_text_fails(self):
        self.session.result = PiResult(error="errore dopo lo strumento", email=dict(self.EMAIL))
        await self.core.handle(queued(inbound()))
        self.assertEqual(len(self.bus.drafts), 1)
        self.assertIn("m•••@gmail.com", self.bus.outbound[0].text)

    async def test_output_filter_applies_to_email(self):
        self.session.result = PiResult(text="ok", email={**self.EMAIL, "body": "token SEGRETO qui"})
        await self.core.handle(queued(inbound()))
        self.assertIn("[RIMOSSO]", self.bus.drafts[0].body)
        self.assertNotIn("SEGRETO", self.bus.drafts[0].body)

    async def test_without_email_answer_stays_in_chat(self):
        self.session.result = PiResult(text="Risposta in chat")
        await self.core.handle(queued(inbound()))
        self.assertEqual((self.bus.drafts, self.bus.outbound[0].text, self.session.closed),
                         ([], "Risposta in chat", 0))


class TestPersonalDataByEmail(unittest.IsolatedAsyncioTestCase):
    """Dati personali solo per email; informazioni generali in chat."""

    EMAIL = TestEmailAnswer.EMAIL

    def setUp(self):
        patcher = mock.patch.object(core.pi_harness, "EMAIL_ANSWERS_ENABLED", True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = FakeStore()
        self.bus = FakeBus()
        self.session = FakeSession(None)
        pool = mock.Mock(get=lambda chat_id: self.session)
        self.core = core.Core(self.store, self.bus, pool, mock.Mock(check=lambda _: None),
                              mock.Mock(apply=lambda text: text))

    async def test_personal_in_chat_gets_reminder_then_email(self):
        self.session.result = [
            PiResult(text="Deve pagare 739,00 € entro il 15/04.", personal=True, tools=["portale_rate_da_pagare"],
                     tokens_in=10, cost=0.1),
            PiResult(text="Arrivederci", email=dict(self.EMAIL), tools=["invia_risposta_email: Rate"],
                     tokens_in=5, cost=0.1),
        ]
        await self.core.handle(queued(inbound()))
        self.assertEqual(self.session.prompts[1], core.PERSONAL_REMINDER)
        self.assertEqual(len(self.bus.drafts), 1)
        [out] = self.bus.outbound
        self.assertNotIn("739", out.text)
        row = self.store.rows[inbound().id]
        self.assertEqual(row["tools"][:2], ["portale_rate_da_pagare", "invia_risposta_email: Rate"])
        self.assertEqual((row["tokens_in"], round(row["cost"], 2)), (15, 0.2))

    async def test_personal_amounts_withheld_if_model_insists(self):
        self.session.result = [PiResult(text="Deve pagare 739,00 €.", personal=True),
                               PiResult(text="Le confermo: 739 euro da pagare.")]
        await self.core.handle(queued(inbound()))
        [out] = self.bus.outbound
        self.assertEqual(out.text, core.MSG_PERSONAL_WITHHELD)
        self.assertEqual(self.bus.drafts, [])

    async def test_personal_reminder_failure_withholds(self):
        self.session.result = [PiResult(text="Deve pagare 739,00 €.", personal=True), RuntimeError("guasto")]
        await self.core.handle(queued(inbound()))
        self.assertEqual(self.bus.outbound[0].text, core.MSG_PERSONAL_WITHHELD)

    async def test_clarification_after_personal_data_stays_in_chat(self):
        q = "Si riferisce alle rate ordinarie o a quelle straordinarie?"
        self.session.result = [PiResult(text=q, personal=True), PiResult(text=q)]
        await self.core.handle(queued(inbound()))
        self.assertEqual(self.bus.outbound[0].text, q)

    async def test_general_information_in_chat_without_reminder(self):
        self.session.result = PiResult(text="Gli animali sono ammessi (regolamento, art. 12). La quota è 50 €.")
        await self.core.handle(queued(inbound()))
        self.assertEqual(len(self.session.prompts), 1)
        self.assertIn("animali", self.bus.outbound[0].text)

    async def test_disabled_email_answers_leave_chat_unchanged(self):
        with mock.patch.object(core.pi_harness, "EMAIL_ANSWERS_ENABLED", False):
            self.session.result = PiResult(text="Deve pagare 739,00 €.", personal=True)
            await self.core.handle(queued(inbound()))
        self.assertEqual((len(self.session.prompts), self.bus.outbound[0].text), (1, "Deve pagare 739,00 €."))

    def test_money_regex(self):
        for t in ("739,00 €", "€ 1.478,00", "120 euro", "EUR 50"):
            self.assertRegex(t, core.MONEY_RE)
        for t in ("Si riferisce alle rate 2026?", "scade il 15/04/2026", "articolo 12"):
            self.assertNotRegex(t, core.MONEY_RE)


class TestEmailRequest(unittest.TestCase):
    def event(self, **kw):
        ev = {"type": "tool_execution_end", "toolName": "invia_risposta_email", "isError": False,
              "result": {"content": [], "details": {"email": {"to": "a@b.it", "subject": "S", "body": "B"}}}}
        ev.update(kw)
        return ev

    def test_valid(self):
        from pi_harness import _email_request
        self.assertEqual(_email_request(self.event())["to"], "a@b.it")

    def test_personal_flag(self):
        from pi_harness import _is_personal
        self.assertTrue(_is_personal({"result": {"details": {"personal": True}}}))
        self.assertFalse(_is_personal({"isError": True, "result": {"details": {"personal": True}}}))
        self.assertFalse(_is_personal({"result": {"details": {}}}))

    def test_ignored(self):
        from pi_harness import _email_request
        self.assertIsNone(_email_request(self.event(isError=True)))
        self.assertIsNone(_email_request(self.event(toolName="portale_versamenti")))
        self.assertIsNone(_email_request(self.event(result={"details": {}})))
        self.assertIsNone(_email_request(self.event(result={"details": {"email": {"to": "a@b.it", "subject": "S"}}})))


class TestNewConversation(unittest.IsolatedAsyncioTestCase):
    async def test_new_session_command(self):
        import json as _json

        import pi_harness
        session = pi_harness.PiSession("test")
        reader = asyncio.StreamReader()
        sent = []
        session.process = SimpleNamespace(returncode=None, stdout=reader, kill=lambda: None)
        session.start_process = mock.AsyncMock()

        async def send(cmd):
            sent.append(cmd)
            reader.feed_data(b'{"type":"extension_ui_request","method":"notify"}\n')
            reader.feed_data((_json.dumps({"type": "response", "command": "new_session", "success": True,
                                           "data": {"cancelled": False}}) + "\n").encode())
        session._send = send
        self.assertTrue(await session.new_conversation())
        self.assertEqual(sent, [{"type": "new_session"}])


class TestEnvelope(unittest.TestCase):
    def test_reply_to_roundtrip(self):
        for source, address in (("telegram", "-1001"), ("whatsapp", "39333@s.whatsapp.net"),
                                ("web", "web-" + "a" * 24)):
            self.assertEqual(parse_reply_to(make_reply_to(source, address)), (source, address))
        for bad in ("telegram", "sms:1", "web:", ""):
            with self.assertRaises(ValueError):
                parse_reply_to(bad)

    def test_bytes_roundtrip(self):
        m = inbound()
        self.assertEqual(Inbound.from_bytes(m.to_bytes()), m)
        out = Outbound.answer(m, "ok")
        self.assertEqual(Outbound.from_bytes(out.to_bytes()), out)
        self.assertEqual(out.source, "whatsapp")


class EchoChannel(Channel):
    source = "web"

    def __init__(self, bus, error=None):
        super().__init__(bus)
        self.error = error
        self.sent = []

    async def deliver(self, out):
        if self.error:
            raise self.error
        self.sent.append(out.text)


def queued_out(text="ciao", source="web", attempt=1):
    m = inbound(id=f"{source}:1", reply_to=f"{source}:web-{'a' * 24}", chat_id="web-" + "a" * 24)
    out = Outbound.answer(m, text)
    return SimpleNamespace(data=out.to_bytes(), metadata=SimpleNamespace(num_delivered=attempt))


class TestChannel(unittest.IsolatedAsyncioTestCase):
    async def test_delivered_with_receipt(self):
        bus = FakeBus()
        ch = EchoChannel(bus)
        await ch.handle_outbound(queued_out())
        self.assertEqual((ch.sent, bus.receipts), (["ciao"], [("web:1", None)]))

    async def test_failure_requeues(self):
        ch = EchoChannel(FakeBus(), RuntimeError("rete"))
        with self.assertRaises(RuntimeError):
            await ch.handle_outbound(queued_out())

    async def test_gives_up_after_max_attempts_or_permanent_error(self):
        bus = FakeBus()
        await EchoChannel(bus, RuntimeError("rete")).handle_outbound(queued_out(attempt=1000))
        await EchoChannel(bus, PermanentDeliveryError("bloccato")).handle_outbound(queued_out())
        self.assertEqual([e for _, e in bus.receipts], ["1000 tentativi falliti: rete", "bloccato"])

    async def test_wrong_source_or_garbage_dropped(self):
        ch = EchoChannel(FakeBus())
        await ch.handle_outbound(queued_out(source="telegram"))
        await ch.handle_outbound(SimpleNamespace(data=b"xx", metadata=SimpleNamespace(num_delivered=1)))
        self.assertEqual(ch.sent, [])

    async def test_submit_until_done(self):
        bus = FakeBus()
        bus.fail_publish = 2
        with mock.patch("channel.asyncio.sleep", mock.AsyncMock()):
            self.assertTrue(await EchoChannel(bus).submit_until_done(inbound()))
        self.assertEqual(len(bus.inbound), 1)


def tg_update(update_id, text, chat_id=42, user_id=7, command=False):
    entity = SimpleNamespace(type="bot_command", offset=0) if command else None
    message = SimpleNamespace(text=text, chat_id=chat_id, message_id=update_id * 10,
                              entities=(entity,) if entity else (),
                              from_user=SimpleNamespace(id=user_id, full_name="Anna", username="anna"))
    return SimpleNamespace(update_id=update_id, message=message)


class TestTelegram(unittest.IsolatedAsyncioTestCase):
    def access(self, allowed=True):
        return mock.Mock(is_allowed=lambda user, chat: allowed)

    def test_to_inbound(self):
        m = bot_telegram.to_inbound(tg_update(1, "Ciao"), self.access())
        self.assertEqual((m.id, m.reply_to, m.chat_id, m.text, m.sender, m.sender_name),
                         ("telegram:42:10", "telegram:42", "42", "Ciao", "7", "Anna"))
        blocked = bot_telegram.to_inbound(tg_update(1, "Ciao"), self.access(False))
        self.assertEqual((blocked.allowed, blocked.text, blocked.notify_blocked), (False, None, True))
        self.assertIsNone(bot_telegram.to_inbound(tg_update(1, "/start", command=True), self.access()))

    def fake_bot(self, initialize_effects=(None,)):
        bot = mock.MagicMock(username="condominio_bot")
        bot.initialize = mock.AsyncMock(side_effect=list(initialize_effects))
        bot.shutdown = mock.AsyncMock()
        bot.send_message = mock.AsyncMock()
        return bot

    async def test_connect_retries_after_timeout(self):
        bot = self.fake_bot([TimedOut(), NetworkError("rete"), None])
        ch = bot_telegram.TelegramChannel(FakeBus(), bot, self.access())
        with mock.patch.object(bot_telegram, "RETRY_MIN", 0):
            self.assertTrue(await ch.connect(asyncio.Event()))
        self.assertEqual(bot.initialize.await_count, 3)
        self.assertEqual(ch.status(), {"state": "open", "username": "condominio_bot"})
        self.assertTrue(ch.ready())

    async def test_invalid_token_keeps_replies_queued(self):
        ch = bot_telegram.TelegramChannel(FakeBus(), self.fake_bot([InvalidToken("token errato")]), self.access())
        self.assertFalse(await ch.connect(asyncio.Event()))
        self.assertEqual(ch.status()["state"], "error")
        self.assertFalse(ch.ready())  # le risposte restano in coda finché il token non viene corretto

    async def test_offset_advances_only_after_queueing(self):
        bus = FakeBus()
        bus.fail_publish = 1
        bot = self.fake_bot()
        stop = asyncio.Event()
        offsets = []

        async def get_updates(offset=None, **_):
            offsets.append(offset)
            if len(offsets) == 3:
                stop.set()
            return [tg_update(5, "uno"), tg_update(6, "due")] if offset in (None, 5) else []

        bot.get_updates = get_updates
        ch = bot_telegram.TelegramChannel(bus, bot, self.access())
        with mock.patch.object(bot_telegram, "RETRY_MIN", 0):
            await ch.poll(stop)
        # Primo giro: la coda non risponde, l'offset non avanza; secondo giro: tutto in coda
        self.assertEqual(offsets, [None, None, 7])
        self.assertEqual([m.text for m in bus.inbound], ["uno", "due"])

    async def test_deliver_splits_and_detects_blocked_user(self):
        bot = self.fake_bot()
        ch = bot_telegram.TelegramChannel(FakeBus(), bot, self.access())
        out = Outbound(id="reply:telegram:42:1", in_reply_to="telegram:42:1", reply_to="telegram:42", chat_id="42",
                       text="y" * (bot_telegram.MAX_REPLY_CHARS + 1))
        await ch.deliver(out)
        self.assertEqual([len(c.kwargs["text"]) for c in bot.send_message.await_args_list],
                         [bot_telegram.MAX_REPLY_CHARS, 1])
        bot.send_message.side_effect = Forbidden("bot was blocked by the user")
        with self.assertRaises(PermanentDeliveryError):
            await ch.deliver(out)


class TestWhatsApp(unittest.IsolatedAsyncioTestCase):
    def test_to_inbound(self):
        access = mock.Mock(is_allowed=lambda s: s == "39333")
        ok = bot_whatsapp.to_inbound({"id": "M1", "jid": "39333@s.whatsapp.net", "sender": "39333", "name": "M",
                                      "text": "Ciao"}, access)
        self.assertEqual((ok.id, ok.reply_to, ok.chat_id, ok.text),
                         ("whatsapp:39333@s.whatsapp.net:M1", "whatsapp:39333@s.whatsapp.net", "wa-39333", "Ciao"))
        blocked = bot_whatsapp.to_inbound({"id": "M2", "jid": "39444@s.whatsapp.net", "sender": "39444",
                                           "text": "Ciao"}, access)
        self.assertEqual((blocked.allowed, blocked.text, blocked.notify_blocked), (False, None, False))

    async def test_deliver_converts_bold(self):
        ch = bot_whatsapp.WhatsAppChannel(FakeBus(), mock.Mock(configured=True))
        ch.bridge = mock.Mock(send=mock.AsyncMock(), status={"state": "open"})
        out = Outbound(id="r", in_reply_to="i", reply_to="whatsapp:39333@s.whatsapp.net", chat_id="wa-39333",
                       text="Il **6 novembre**")
        await ch.deliver(out)
        ch.bridge.send.assert_awaited_once_with("39333@s.whatsapp.net", "Il *6 novembre*")
        self.assertTrue(ch.ready())
        ch.bridge.status = {"state": "qr"}
        self.assertFalse(ch.ready())  # scollegato: le risposte aspettano in coda


if __name__ == "__main__":
    unittest.main()
