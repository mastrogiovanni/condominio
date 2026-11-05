"""Percorso di un messaggio: controlli, Pi (finto), filtro, archivio (finto)."""
import asyncio
import unittest
from unittest import mock

from telegram.error import InvalidToken, NetworkError, TimedOut

import bot


class FakeStore:
    def __init__(self):
        self.rows = []

    async def add(self, **row):
        self.rows.append(row)
        return len(self.rows)

    async def finish(self, message_id, **fields):
        self.rows[message_id - 1].update(fields)


class FakeSession:
    def __init__(self, result):
        self.result = result
        self.prompts = []

    async def send_message(self, prompt):
        self.prompts.append(prompt)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class TestPipeline(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = FakeStore()
        self.sent = []
        self.session = FakeSession(bot.PiResult(text="Risposta", model="m", tokens_in=1, tokens_out=2,
                                                cost=0.1, tools=["leggi_documento: avvisi/a.md"]))
        for patcher in (
            mock.patch.object(bot, "store", self.store),
            mock.patch.object(bot.pool, "get", lambda chat_id: self.session),
            mock.patch.object(bot, "rate_limiter", mock.Mock(check=lambda _: None)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def incoming(self, **overrides):
        async def send(text):
            self.sent.append(text)
        fields = dict(channel="whatsapp", chat_id="wa-1", sender="1", sender_name="Mario",
                      text="Quando passa l'ascensore?", allowed=True, send=send)
        return bot.Incoming(**{**fields, **overrides})

    async def test_answered(self):
        await bot.process_message(self.incoming())
        self.assertEqual(self.sent, ["Risposta"])
        row = self.store.rows[0]
        self.assertEqual(row["status"], "answered")
        self.assertEqual(row["text"], "Quando passa l'ascensore?")
        self.assertEqual(row["reply"], "Risposta")
        self.assertEqual(row["tools"], ["leggi_documento: avvisi/a.md"])

    async def test_unauthorized_is_silent_and_text_not_stored(self):
        await bot.process_message(self.incoming(allowed=False))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.session.prompts, [])
        self.assertEqual(self.store.rows[0]["status"], "blocked")
        self.assertIsNone(self.store.rows[0]["text"])

    async def test_unauthorized_telegram_gets_notice(self):
        await bot.process_message(self.incoming(allowed=False, not_allowed_reply="No"))
        self.assertEqual(self.sent, ["No"])
        self.assertIsNone(self.store.rows[0]["text"])

    async def test_pi_error_details_stay_internal(self):
        self.session.result = bot.PiResult(error="dettaglio tecnico")
        await bot.process_message(self.incoming())
        self.assertEqual(self.sent, [bot.ERROR_MESSAGE])
        self.assertEqual(self.store.rows[0]["status"], "error")
        self.assertEqual(self.store.rows[0]["error"], "dettaglio tecnico")

    async def test_pi_exception(self):
        self.session.result = RuntimeError("guasto")
        await bot.process_message(self.incoming())
        self.assertEqual(self.sent, [bot.ERROR_MESSAGE])
        self.assertEqual(self.store.rows[0]["status"], "error")

    async def test_failed_delivery_is_recorded(self):
        async def send(_text):
            raise RuntimeError("WhatsApp non connesso")
        await bot.process_message(self.incoming(send=send))
        row = self.store.rows[0]
        self.assertEqual(row["status"], "error")
        self.assertEqual(row["reply"], "Risposta")
        self.assertIn("invio non riuscito", row["error"])

    async def test_telegram_handler(self):
        reply_text = mock.AsyncMock()
        update = mock.Mock()
        update.message.chat_id = 42
        update.message.text = "Ciao"
        update.message.reply_text = reply_text
        update.effective_user.id = 7
        update.effective_user.full_name = "Anna"
        context = mock.Mock()
        context.bot.send_chat_action = mock.AsyncMock()
        with mock.patch.object(bot, "access", mock.Mock(is_allowed=lambda user, chat: True)):
            await bot.handle_telegram(update, context)
        reply_text.assert_awaited_once_with("Risposta")
        context.bot.send_chat_action.assert_awaited_once_with(chat_id=42, action="typing")
        self.assertEqual(self.store.rows[0]["channel"], "telegram")
        self.assertEqual(self.store.rows[0]["sender_name"], "Anna")

    async def test_whatsapp_handler(self):
        fake = mock.Mock(send=mock.AsyncMock())
        self.session.result = bot.PiResult(text="Il **6 novembre**")
        with mock.patch.object(bot, "whatsapp", fake), \
                mock.patch.object(bot, "whatsapp_access", mock.Mock(is_allowed=lambda s: s == "39333")):
            await bot.handle_whatsapp({"jid": "39333@s.whatsapp.net", "sender": "39333", "name": "M", "text": "Ciao"})
            await bot.handle_whatsapp({"jid": "39444@s.whatsapp.net", "sender": "39444", "name": "X", "text": "Ciao"})
        fake.send.assert_awaited_once_with("39333@s.whatsapp.net", "Il *6 novembre*")
        self.assertEqual(self.store.rows[0]["chat_id"], "wa-39333")
        self.assertEqual(self.store.rows[1]["status"], "blocked")

    async def test_too_long_never_reaches_pi(self):
        await bot.process_message(self.incoming(text="x" * 5000))
        self.assertEqual(self.sent, [bot.MSG_TOO_LONG])
        self.assertEqual(self.session.prompts, [])
        self.assertEqual(self.store.rows[0]["status"], "rejected")

    async def test_long_reply_is_split(self):
        self.session.result = bot.PiResult(text="y" * (bot.MAX_REPLY_CHARS + 1))
        await bot.process_message(self.incoming())
        self.assertEqual([len(t) for t in self.sent], [bot.MAX_REPLY_CHARS, 1])


class TestTelegramStartup(unittest.IsolatedAsyncioTestCase):
    """Un guasto di Telegram all'avvio non deve mai far cadere il resto del bot."""

    def fake_app(self, initialize_effects):
        app = mock.MagicMock(running=False)
        app.initialize = mock.AsyncMock(side_effect=initialize_effects)
        app.start = mock.AsyncMock()
        app.stop = mock.AsyncMock()
        app.shutdown = mock.AsyncMock()
        app.updater.running = False
        app.bot.username = "condominio_bot"
        app.updater.start_polling = mock.AsyncMock()
        app.updater.stop = mock.AsyncMock()
        return app

    async def run_until_polling(self, app):
        with mock.patch.object(bot, "build_telegram", lambda: app), \
                mock.patch.object(bot, "TELEGRAM_RETRY_MIN", 0):
            task = asyncio.create_task(bot.run_telegram())
            for _ in range(100):
                if app.updater.start_polling.await_count or task.done():
                    break
                await asyncio.sleep(0.01)
            return task

    async def test_retries_after_timeout(self):
        app = self.fake_app([TimedOut(), NetworkError("rete"), None])
        task = await self.run_until_polling(app)
        self.assertEqual(app.initialize.await_count, 3)
        app.updater.start_polling.assert_awaited_once()
        self.assertFalse(task.done())
        self.assertEqual(bot.telegram_status, {"state": "open", "username": "condominio_bot"})
        self.assertEqual(bot.dashboard_status()["telegram"]["state"], "open")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        app.shutdown.assert_awaited_once()

    async def test_invalid_token_disables_channel_without_crashing(self):
        app = self.fake_app([InvalidToken("token errato")])
        task = await self.run_until_polling(app)
        await task  # termina senza sollevare eccezioni
        self.assertEqual(app.initialize.await_count, 1)
        app.updater.start_polling.assert_not_awaited()
        self.assertEqual(bot.telegram_status["state"], "error")


if __name__ == "__main__":
    unittest.main()
