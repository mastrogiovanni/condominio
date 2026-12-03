"""Integrazione con un vero NATS JetStream: deduplica, crash del core, consegna al bot giusto.

Richiede NATS_TEST_URL (./scripts/test.sh avvia un server temporaneo con Docker); altrimenti saltati.
Pi e database sono finti (vedi test_pipeline).
"""
import asyncio
import os
import unittest
from unittest import mock

from condominio import bus as busmod
from condominio import core
from condominio.bus import IN_PREFIX, IN_STREAM, OUT_PREFIX, OUT_STREAM, Bus, Inbound, consume
from condominio.pi_harness import PiResult
from tests.comune import registry, tenant
from tests.test_pipeline import EchoChannel, FakeStore

NATS_TEST_URL = os.getenv("NATS_TEST_URL")


class BlockingSession:
    """Pi finto: risponde solo quando `release` è impostato."""

    def __init__(self):
        self.prompts = []
        self.release = asyncio.Event()

    async def send_message(self, prompt):
        self.prompts.append(prompt)
        await self.release.wait()
        return PiResult(text=f"Risposta a: {prompt}")


@unittest.skipUnless(NATS_TEST_URL, "NATS_TEST_URL non impostata")
class TestBus(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Riconsegna rapida dopo un crash (in produzione 60 s)
        patcher = mock.patch.object(busmod, "ACK_WAIT", 1)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.buses = []
        admin = await self.bus("admin")
        for stream in (IN_STREAM, OUT_STREAM):
            await admin.js.delete_stream(stream)
        await admin.connect()  # ricrea gli stream vuoti
        self.store = FakeStore()
        self.session = BlockingSession()

    async def asyncTearDown(self):
        for b in self.buses:
            if b.nc and not b.nc.is_closed:
                await b.nc.close()

    async def bus(self, name):
        b = Bus(name, NATS_TEST_URL)
        await b.connect()
        self.buses.append(b)
        return b

    def make_core(self, b):
        return core.Core(self.store, b, mock.Mock(get=lambda user_id, chat_id: self.session),
                         mock.Mock(check=lambda _: None), mock.Mock(apply=lambda t: t), registry(tenant(1)))

    async def start_core(self, b):
        stop = asyncio.Event()
        sub = await b.pull(IN_STREAM, f"{IN_PREFIX}.*", durable="core", max_ack_pending=10)
        task = asyncio.create_task(consume(sub, self.make_core(b).handle, stop=stop, concurrency=2))
        return stop, task

    async def until(self, predicate, timeout=10):
        for _ in range(int(timeout / 0.05)):
            if predicate():
                return
            await asyncio.sleep(0.05)
        self.fail("condizione non raggiunta")

    async def pending(self, b, stream):
        return (await b.js.stream_info(stream)).state.messages

    def msg(self, n=1, source="web"):
        chat = "web-" + "a" * 24
        return Inbound(id=f"{source}:m{n}", reply_to=f"{source}:{chat}", chat_id=chat, text=f"domanda {n}", user_id=1)

    async def test_duplicate_publish_is_discarded(self):
        b = await self.bus("bot")
        await b.publish_inbound(self.msg())
        await b.publish_inbound(self.msg())  # es. il bot è ripartito e ha ripubblicato
        self.assertEqual(await self.pending(b, IN_STREAM), 1)

    async def test_core_crash_during_pi_then_reply_reaches_bot(self):
        bot_bus = await self.bus("bot")
        await bot_bus.publish_inbound(self.msg())

        # 1. Il core preleva il messaggio e muore mentre Pi lavora: nessun ack, nessuna nak
        crashed = await self.bus("core-1")
        stop1, task1 = await self.start_core(crashed)
        await self.until(lambda: len(self.session.prompts) == 1)
        await crashed.nc.close()
        task1.cancel()
        await asyncio.gather(task1, return_exceptions=True)
        self.assertEqual(self.store.rows["web:m1"]["status"], "processing")
        self.assertEqual(await self.pending(bot_bus, IN_STREAM), 1)  # ancora in coda

        # 2. Un nuovo core lo riceve di nuovo (dopo ACK_WAIT) e completa la risposta
        self.session.release.set()
        b2 = await self.bus("core-2")
        stop2, task2 = await self.start_core(b2)
        await self.until(lambda: self.store.rows["web:m1"]["status"] == "answered")
        self.assertEqual(len(self.session.prompts), 2)  # Pi non aveva finito: seconda elaborazione
        self.assertEqual(self.store.rows["web:m1"]["attempts"], 2)

        # 3. Il bot giusto riceve la risposta, una volta sola; le code si svuotano
        channel = EchoChannel(bot_bus)
        sub = await bot_bus.pull(OUT_STREAM, f"{OUT_PREFIX}.web", durable="bot-web", max_ack_pending=4)
        stop_bot = asyncio.Event()
        bot_task = asyncio.create_task(consume(sub, channel.handle_outbound, stop=stop_bot))
        await self.until(lambda: channel.sent == ["Risposta a: domanda 1"])
        for stop, task in ((stop2, task2), (stop_bot, bot_task)):
            stop.set()
            await task
        self.assertEqual(await self.pending(bot_bus, IN_STREAM), 0)
        self.assertEqual(await self.pending(bot_bus, OUT_STREAM), 0)

    async def test_crash_after_answer_does_not_call_pi_again(self):
        """Risposta salvata, ma il core muore prima di pubblicarla: alla riconsegna si ripubblica."""
        self.session.release.set()
        b = await self.bus("bot")
        await b.publish_inbound(self.msg(2))
        c = self.make_core(b)
        original = b.publish_outbound
        b.publish_outbound = mock.AsyncMock(side_effect=OSError("crash"))
        sub = await b.pull(IN_STREAM, f"{IN_PREFIX}.*", durable="core", max_ack_pending=10)
        [m] = await sub.fetch(1, timeout=5)
        with self.assertRaises(OSError):
            await c.handle(m)  # nessun ack: il messaggio resta in coda
        b.publish_outbound = original
        await asyncio.sleep(1.2)  # ACK_WAIT
        [m] = await sub.fetch(1, timeout=5)
        self.assertEqual(m.metadata.num_delivered, 2)
        await c.handle(m)
        await m.ack_sync()
        self.assertEqual(len(self.session.prompts), 1)
        self.assertEqual(await self.pending(b, OUT_STREAM), 1)

    async def test_replies_are_routed_by_source(self):
        self.session.release.set()
        b = await self.bus("bot")
        for n, source in enumerate(("web", "telegram"), 1):
            m = self.msg(n, source)
            if source == "telegram":
                m.reply_to, m.chat_id = "telegram:42", "42"
            await b.publish_inbound(m)
        stop, task = await self.start_core(b)
        await self.until(lambda: len(self.store.rows) == 2 and all(
            r["status"] == "answered" for r in self.store.rows.values()))
        await asyncio.sleep(0.2)
        stop.set()
        await task
        tg = await b.pull(OUT_STREAM, f"{OUT_PREFIX}.telegram", durable="bot-telegram", max_ack_pending=4)
        [out] = await tg.fetch(5, timeout=2)
        self.assertIn(b'"reply_to": "telegram:42"', out.data)

    async def test_channel_status_in_kv(self):
        b = await self.bus("bot")
        await b.put_status("whatsapp", {"state": "qr", "qr": "data:...", "me": None})
        reg = registry(tenant(1, WHATSAPP_ENABLED="true"), tenant(2), WHATSAPP_PROVIDER="baileys")
        status = await core.dashboard_status(b, self.store, reg, 1)
        self.assertEqual((status["state"], status["telegram"]["state"]), ("qr", "disabled"))
        self.assertNotIn("qr", status)  # il QR lo vede solo l'admin
        self.assertEqual((await core.dashboard_status(b, self.store, reg, 2))["state"], "disabled")

    async def test_limits_of_an_existing_consumer_are_updated(self):
        b = await self.bus("bot")
        for limit in (2, busmod.MAX_PENDING):
            await b.pull(OUT_STREAM, f"{OUT_PREFIX}.web", durable="bot-web", max_ack_pending=limit)
        info = await b.js.consumer_info(OUT_STREAM, "bot-web")
        self.assertEqual(info.config.max_ack_pending, busmod.MAX_PENDING)


if __name__ == "__main__":
    unittest.main()
