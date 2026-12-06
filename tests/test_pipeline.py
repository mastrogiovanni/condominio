"""Percorso di un messaggio senza NATS né database: core (controlli, Pi finto, idempotenza) e bot."""
import asyncio
import tempfile
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from telegram.error import Forbidden, InvalidToken, NetworkError, TimedOut

from condominio import bot_telegram
from condominio import bot_whatsapp
from condominio import core
from condominio.bus import Inbound, Outbound, make_reply_to, parse_reply_to
from condominio.channel import Channel, NotReady, PermanentDeliveryError
from condominio.pi_harness import PiResult
from condominio.store import FINAL
from tests.comune import registry, tenant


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

    async def finish(self, msg_id, **fields):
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
        self.fail_publish = 0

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

    async def send_message(self, prompt):
        self.prompts.append(prompt)
        await asyncio.sleep(self.delay)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def queued(inbound: Inbound, attempt: int = 1):
    """Un messaggio come arriva da JetStream."""
    return SimpleNamespace(data=inbound.to_bytes(), metadata=SimpleNamespace(num_delivered=attempt))


def inbound(**overrides) -> Inbound:
    fields = dict(id="whatsapp:39333@s.whatsapp.net:ABC", reply_to="whatsapp:39333@s.whatsapp.net",
                  chat_id="wa-39333", sender="39333", sender_name="Mario", text="Quando passa l'ascensore?", user_id=1)
    return Inbound(**{**fields, **overrides})


class TestCore(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = FakeStore()
        self.bus = FakeBus()
        self.session = FakeSession(PiResult(text="Risposta", model="m", tokens_in=1, tokens_out=2, cost=0.1,
                                            tools=["leggi_documento: avvisi/a.md"]))
        self.asked = []

        def get(user_id, chat_id):
            self.asked.append((user_id, chat_id))
            return self.session
        self.registry = registry(tenant(1), tenant(2, attivo=False))
        pool = mock.Mock(get=get)
        self.core = core.Core(self.store, self.bus, pool, mock.Mock(check=lambda _: None),
                              mock.Mock(apply=lambda text: text), self.registry)

    async def test_each_message_goes_to_its_amministratore(self):
        self.registry.tenants[3] = tenant(3)
        await self.core.handle(queued(inbound(user_id=3)))
        self.assertEqual(self.asked, [(3, "wa-39333")])
        self.assertEqual(self.bus.outbound[0].user_id, 3)  # la risposta parte con il suo bot o numero
        self.assertEqual([r["user_id"] for r in self.store.rows.values()], [3])

    async def test_unknown_or_disabled_amministratore_never_reaches_pi(self):
        for i, user_id in enumerate((0, 2, 99)):
            m = inbound(id=f"whatsapp:x:{i}", user_id=user_id)
            await self.core.handle(queued(m))
            self.assertEqual((self.store.rows[m.id]["status"], self.store.rows[m.id]["text"]), ("blocked", None))
        self.assertEqual((self.session.prompts, self.bus.outbound), ([], []))

    async def test_messages_queued_before_the_upgrade_go_to_the_legacy_owner(self):
        m = inbound(user_id=None)
        await self.core.handle(queued(m))
        self.assertEqual(self.store.rows[m.id]["status"], "blocked")  # nessuno ha ereditato i dati
        self.registry.legacy_owner = 1
        m = inbound(id="whatsapp:x:2", user_id=None)
        await self.core.handle(queued(m))
        self.assertEqual((self.asked, self.bus.outbound[0].user_id), ([(1, "wa-39333")], 1))

    async def test_rate_limit_is_per_amministratore(self):
        self.core.rate_limiter = mock.Mock(check=mock.Mock(return_value=None))
        await self.core.handle(queued(inbound()))
        self.core.rate_limiter.check.assert_called_once_with((1, "39333"))

    async def test_coexistence_messages_are_archived_without_reply(self):
        """Bot in pausa: il messaggio del condomino e quello dell'amministratore dal telefono si archiviano."""
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(core.trascrizioni, "sessions_dir", lambda user_id: os.path.join(tmp, str(user_id))):
            await self.core.handle(queued(inbound(id="whatsapp:39333:a", mode="record", text="Grazie")))
            await self.core.handle(queued(inbound(id="whatsapp:39333:b", mode="echo", text="Prego!")))
            await self.core.handle(queued(inbound(id="whatsapp:39333:b", mode="echo", text="Prego!")))  # doppione
            convs = core.trascrizioni.chat_conversations(os.path.join(tmp, "1"), "chat-wa-39333")
        self.assertEqual((self.asked, self.bus.outbound), ([], []))
        self.assertEqual([self.store.rows[i]["status"] for i in ("whatsapp:39333:a", "whatsapp:39333:b")],
                         ["paused", "manual"])
        [conv] = convs
        self.assertTrue(conv["manuale"])
        self.assertEqual([(m["role"], m["text"]) for m in conv["messages"]], [("user", "Grazie"), ("admin", "Prego!")])

    async def test_unknown_mode_is_discarded(self):
        await self.core.handle(queued(inbound(mode="altro")))
        self.assertEqual((self.store.rows, self.asked), ({}, []))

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
        super().__init__(bus, registry(tenant(1)))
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

    async def test_not_ready_waits_without_giving_up(self):
        bus = FakeBus()
        with self.assertRaises(NotReady):  # nak: aspetta in coda, gli altri amministratori proseguono
            await EchoChannel(bus, NotReady("bot giù")).handle_outbound(queued_out(attempt=1000))
        self.assertEqual(bus.receipts, [])

    async def test_wrong_source_or_garbage_dropped(self):
        ch = EchoChannel(FakeBus())
        await ch.handle_outbound(queued_out(source="telegram"))
        await ch.handle_outbound(SimpleNamespace(data=b"xx", metadata=SimpleNamespace(num_delivered=1)))
        self.assertEqual(ch.sent, [])

    async def test_submit_until_done(self):
        bus = FakeBus()
        bus.fail_publish = 2
        with mock.patch("condominio.channel.asyncio.sleep", mock.AsyncMock()):
            self.assertTrue(await EchoChannel(bus).submit_until_done(inbound()))
        self.assertEqual(len(bus.inbound), 1)


def tg_update(update_id, text, chat_id=42, user_id=7, command=False):
    entity = SimpleNamespace(type="bot_command", offset=0) if command else None
    message = SimpleNamespace(text=text, chat_id=chat_id, message_id=update_id * 10,
                              entities=(entity,) if entity else (),
                              from_user=SimpleNamespace(id=user_id, full_name="Anna", username="anna"))
    return SimpleNamespace(update_id=update_id, message=message)


class TestTelegram(unittest.IsolatedAsyncioTestCase):
    def channel(self, *tenants, bot=None, bus=None, **system):
        ch = bot_telegram.TelegramChannel(bus or FakeBus(), registry(*tenants, **system), make_bot=lambda token: bot)
        return ch

    def bot(self, bot, owner=1, bus=None):
        """Il bot riservato all'amministratore 1, già creato ma non avviato."""
        ch = self.channel(tenant(1, TELEGRAM_ENABLED="true", BOT_API_KEY="1:a"), bot=bot, bus=bus)
        b = ch.bots[owner] = bot_telegram.TelegramBot(ch, owner, "1:a", bot)
        return ch, b

    def test_reserved_bot(self):
        r = registry(tenant(1, TELEGRAM_ENABLED="true", BOT_API_KEY="1:a"),
                     tenant(2, TELEGRAM_ENABLED="true", BOT_API_KEY="2:b", ALLOWED_USER_IDS="8"))
        m = bot_telegram.to_inbound(tg_update(1, "Ciao"), r, 1)
        self.assertEqual((m.id, m.reply_to, m.chat_id, m.text, m.sender, m.sender_name, m.user_id),
                         ("telegram:1:42:10", "telegram:42", "42", "Ciao", "7", "Anna", 1))
        blocked = bot_telegram.to_inbound(tg_update(1, "Ciao"), r, 2)
        self.assertEqual((blocked.allowed, blocked.text, blocked.notify_blocked, blocked.user_id), (False, None, True, 2))
        self.assertNotEqual(m.id, blocked.id)  # stesso numero di messaggio su due bot: non è un doppione
        self.assertIsNone(bot_telegram.to_inbound(tg_update(1, "/start", command=True), r, 1))

    def test_shared_bot_uses_the_sender_id(self):
        r = registry(tenant(1, TELEGRAM_ENABLED="true", ALLOWED_USER_IDS="7"),
                     tenant(2, TELEGRAM_ENABLED="true", ALLOWED_USER_IDS="8", ALLOWED_CHAT_IDS="-5"),
                     tenant(3, TELEGRAM_ENABLED="true"))  # nessun elenco: sul bot comune non è di nessuno
        self.assertEqual(bot_telegram.to_inbound(tg_update(1, "x", user_id=7), r).user_id, 1)
        self.assertEqual(bot_telegram.to_inbound(tg_update(1, "x", user_id=8), r).user_id, 2)
        self.assertEqual(bot_telegram.to_inbound(tg_update(1, "x", user_id=7, chat_id=-5), r).user_id, 2)  # gruppo
        unknown = bot_telegram.to_inbound(tg_update(1, "x", user_id=9), r)
        self.assertEqual((unknown.user_id, unknown.allowed, unknown.text), (0, False, None))

    async def test_bots_follow_the_settings(self):
        ch = self.channel(tenant(1, TELEGRAM_ENABLED="true", BOT_API_KEY="1:a"), bot=self.fake_bot(),
                          TELEGRAM_ENABLED="true", BOT_API_KEY="9:z")
        with mock.patch.object(bot_telegram.TelegramBot, "run", lambda b: b.stop.wait()):
            await ch.sync()
            self.assertEqual({k: b.token for k, b in ch.bots.items()}, {1: "1:a", bot_telegram.SHARED: "9:z"})
            first = ch.bots[1]
            ch.registry.tenants[1].values["BOT_API_KEY"] = "1:nuovo"
            ch.registry.system["TELEGRAM_ENABLED"] = "false"
            await ch.sync()
            self.assertEqual({k: b.token for k, b in ch.bots.items()}, {1: "1:nuovo"})
            self.assertTrue(first.task.done())
            ch.registry.tenants.clear()
            await ch.sync()
            self.assertEqual(ch.bots, {})

    async def test_malformed_token_does_not_stop_the_others(self):
        def make(token):
            if token == "rotto":
                raise InvalidToken("no")
            return self.fake_bot()
        ch = self.channel(tenant(1, TELEGRAM_ENABLED="true", BOT_API_KEY="rotto"),
                          tenant(2, TELEGRAM_ENABLED="true", BOT_API_KEY="2:b"))
        ch.make_bot = make
        with mock.patch.object(bot_telegram.TelegramBot, "run", lambda b: b.stop.wait()):
            await ch.sync()
            self.assertEqual(list(ch.bots), [2])
            ch.registry.tenants.clear()
            await ch.sync()

    async def test_reply_uses_the_right_bot(self):
        own, shared = self.fake_bot(), self.fake_bot()
        ch = self.channel(tenant(1, TELEGRAM_ENABLED="true", BOT_API_KEY="1:a"), tenant(2, TELEGRAM_ENABLED="true"))
        for owner, bot in ((1, own), (bot_telegram.SHARED, shared)):
            ch.bots[owner] = bot_telegram.TelegramBot(ch, owner, "t", bot)
            ch.bots[owner].state = "open"
        for user_id, bot in ((1, own), (2, shared), (0, shared)):
            bot.send_message.reset_mock()
            await ch.deliver(Outbound("r", "i", "telegram:42", "42", "ciao", user_id=user_id))
            bot.send_message.assert_awaited_once()
        with self.assertRaises(PermanentDeliveryError):
            await ch.deliver(Outbound("r", "i", "telegram:42", "42", "ciao", user_id=99))

    def fake_bot(self, initialize_effects=(None,)):
        bot = mock.MagicMock(username="condominio_bot")
        bot.initialize = mock.AsyncMock(side_effect=list(initialize_effects))
        bot.shutdown = mock.AsyncMock()
        bot.send_message = mock.AsyncMock()
        return bot

    async def test_connect_retries_after_timeout(self):
        bot = self.fake_bot([TimedOut(), NetworkError("rete"), None])
        _, ch = self.bot(bot)
        with mock.patch.object(bot_telegram, "RETRY_MIN", 0):
            self.assertTrue(await ch.connect(asyncio.Event()))
        self.assertEqual(bot.initialize.await_count, 3)
        self.assertEqual(ch.status(), {"state": "open", "username": "condominio_bot"})

    async def test_invalid_token_keeps_replies_queued(self):
        channel, ch = self.bot(self.fake_bot([InvalidToken("token errato")]))
        self.assertFalse(await ch.connect(asyncio.Event()))
        self.assertEqual(ch.status()["state"], "error")
        with self.assertRaises(NotReady):
            channel.bot_for(1)  # le risposte restano in coda finché il token non viene corretto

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
        _, ch = self.bot(bot, bus=bus)
        with mock.patch.object(bot_telegram, "RETRY_MIN", 0):
            await ch.poll(stop)
        # Primo giro: la coda non risponde, l'offset non avanza; secondo giro: tutto in coda
        self.assertEqual(offsets, [None, None, 7])
        self.assertEqual([m.text for m in bus.inbound], ["uno", "due"])

    async def test_deliver_splits_and_detects_blocked_user(self):
        bot = self.fake_bot()
        ch, b = self.bot(bot)
        b.state = "open"
        out = Outbound(id="reply:telegram:42:1", in_reply_to="telegram:42:1", reply_to="telegram:42", chat_id="42",
                       user_id=1, text="y" * (bot_telegram.MAX_REPLY_CHARS + 1))
        await ch.deliver(out)
        self.assertEqual([len(c.kwargs["text"]) for c in bot.send_message.await_args_list],
                         [bot_telegram.MAX_REPLY_CHARS, 1])
        bot.send_message.side_effect = Forbidden("bot was blocked by the user")
        with self.assertRaises(PermanentDeliveryError):
            await ch.deliver(out)


class TestWhatsApp(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.registry = registry(
            tenant(1, WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39333"),
            tenant(2, WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="39555"),
            tenant(3, WHATSAPP_ENABLED="true", WHATSAPP_ALLOWED_SENDERS="*", phone_number_id="777777"),
            tenant(4, WHATSAPP_ENABLED="false", WHATSAPP_ALLOWED_SENDERS="39666"),
            WHATSAPP_ENABLED="true", WHATSAPP_PHONE_NUMBER_ID="111111")

    def inbound(self, sender, line=None):
        event = {"id": "M1", "jid": sender + "@s.whatsapp.net", "sender": sender, "name": "M", "text": "Ciao"}
        if line:
            event["phone_number_id"] = line
        return bot_whatsapp.to_inbound(event, self.registry)

    def test_sender_number_decides_on_the_shared_line(self):
        ok = self.inbound("39333")
        self.assertEqual((ok.id, ok.reply_to, ok.chat_id, ok.text, ok.user_id),
                         ("whatsapp:39333@s.whatsapp.net:M1", "whatsapp:39333@s.whatsapp.net", "wa-39333", "Ciao", 1))
        self.assertEqual(self.inbound("39555", "111111").user_id, 2)
        for sender in ("39444", "39666"):  # di nessuno; di chi ha spento WhatsApp
            blocked = self.inbound(sender, "111111")
            self.assertEqual((blocked.user_id, blocked.allowed, blocked.text, blocked.notify_blocked), (0, False, None, False))

    def test_reserved_line_decides_before_the_sender(self):
        self.assertEqual(self.inbound("39333", "777777").user_id, 3)  # numero di un altro, ma scrive alla linea di 3
        self.assertEqual(self.inbound("39999", "777777").user_id, 3)
        self.assertEqual(self.inbound("39333", "888888").user_id, 0)

    def channel(self):
        ch = bot_whatsapp.WhatsAppChannel(FakeBus(), self.registry, mock.Mock(stopped=lambda key: False))
        ch.provider = "baileys"
        ch.bridge = mock.Mock(send=mock.AsyncMock(), status={"state": "open"})
        return ch

    async def test_deliver_converts_bold(self):
        ch = self.channel()
        out = Outbound(id="r", in_reply_to="i", reply_to="whatsapp:39333@s.whatsapp.net", chat_id="wa-39333",
                       text="Il **6 novembre**", user_id=1)
        await ch.deliver(out)
        ch.bridge.send.assert_awaited_once_with("39333@s.whatsapp.net", "Il *6 novembre*", "")
        self.assertTrue(ch.ready())
        ch.bridge.status = {"state": "qr"}
        self.assertFalse(ch.ready())  # scollegato: le risposte aspettano in coda

    async def test_reply_from_the_right_line(self):
        ch = self.channel()
        ch.provider = "cloud"
        ch.bridge.line_ready = lambda line: line != "111111"
        out = lambda uid: Outbound("r", "i", "whatsapp:39333", "wa-39333", "ok", user_id=uid)  # noqa: E731
        await ch.deliver(out(3))
        ch.bridge.send.assert_awaited_once_with("39333", "ok", "777777")
        with self.assertRaises(NotReady):  # la linea comune è giù: aspetta, senza fermare la 3
            await ch.deliver(out(1))
        with self.assertRaises(PermanentDeliveryError):
            await ch.deliver(out(4))


if __name__ == "__main__":
    unittest.main()
