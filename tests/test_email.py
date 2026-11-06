"""Servizio bozze e-mail: messaggio sulla coda, composizione, IMAP finto, comando draft_email.

Il test con un vero NATS JetStream richiede NATS_TEST_URL (tests/run.sh lo imposta); altrimenti saltato.
Nessun test si collega al server IMAP reale.
"""
import asyncio
import email
import imaplib
import os
import tempfile
import unittest
from email import policy
from unittest import mock

import bus as busmod
import draft_email
from bot_email import EmailService
from bus import EMAIL_STREAM, EMAIL_SUBJECT, Bus, EmailDraft, consume
from mail_drafts import (
    ConfigError, ImapConfig, ImapDrafter, ImapError, build_message, find_drafts_folder, load_config,
)

NATS_TEST_URL = os.getenv("NATS_TEST_URL")
CONFIG = ImapConfig(host="imaps.example.it", port=993, username="cond@example.it", password="segreta",
                    sender="Condominio <cond@example.it>")


class FakeImap:
    """Server IMAP in memoria: cartelle con i messaggi salvati."""

    def __init__(self, folders=None, list_lines=None, fail_append=False):
        self.folders = folders if folders is not None else {"INBOX": [], "Drafts": []}
        self.list_lines = list_lines or [b'(\\HasNoChildren) "/" "INBOX"',
                                         b'(\\HasNoChildren \\Drafts) "/" "Drafts"']
        self.fail_append = fail_append
        self.selected = None
        self.logged_in = False
        self.appends = []

    def login(self, user, password):
        if password != "segreta":
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Authentication failed.")
        self.logged_in = True
        return "OK", [b"Logged in"]

    def list(self):
        return "OK", list(self.list_lines)

    @staticmethod
    def _name(quoted):
        return quoted[1:-1].replace('\\"', '"').replace("\\\\", "\\")

    def select(self, mailbox, readonly=False):
        name = self._name(mailbox)
        if name not in self.folders:
            return "NO", [b"Mailbox doesn't exist"]
        self.selected = name
        return "OK", [str(len(self.folders[name])).encode()]

    def search(self, charset, *criteria):
        assert criteria[:2] == ("HEADER", "Message-ID")
        mid = self._name(criteria[2])
        hits = [str(i + 1).encode() for i, raw in enumerate(self.folders[self.selected])
                if email.message_from_bytes(raw)["Message-ID"] == mid]
        return "OK", [b" ".join(hits)]

    def append(self, mailbox, flags, date_time, message):
        if self.fail_append:
            raise OSError("connessione chiusa")
        name = self._name(mailbox)
        self.appends.append((name, flags))
        self.folders.setdefault(name, []).append(message)
        return "OK", [b"[APPENDUID 1 1] Append completed."]

    def logout(self):
        return "BYE", []


def sample(**kw):
    data = dict(id="d1", subject="Assemblea straordinaria", body="Gentili condomini,\nè convocata…",
                to=["mario.rossi@example.com"], cc=["anna@example.com"])
    data.update(kw)
    return EmailDraft(**data)


class TestEmailDraft(unittest.TestCase):
    def test_roundtrip(self):
        d = sample(html="<p>ciao</p>")
        self.assertEqual(EmailDraft.from_bytes(d.to_bytes()), d)

    def test_invalid(self):
        for bad in (b"[]", b'{"id": "", "subject": "a", "body": "b"}',
                    b'{"id": "x", "subject": "", "body": " "}',
                    b'{"id": "x", "subject": "a", "body": "b", "to": "non-lista@example.com"}',
                    b'{"id": "x", "subject": "a\\nBcc: x@evil", "body": "b"}',
                    b'{"id": "x", "subject": "a", "body": "b", "to": ["a@b.it\\r\\nBcc: x@evil"]}'):
            with self.subTest(bad=bad), self.assertRaises((ValueError, TypeError)):
                EmailDraft.from_bytes(bad)


class TestBuildMessage(unittest.TestCase):
    def test_headers_and_body(self):
        msg = build_message(sample(bcc=["b@example.com"]), CONFIG.sender)
        parsed = email.message_from_bytes(msg.as_bytes(), policy=policy.default)
        self.assertEqual(parsed["From"], "Condominio <cond@example.it>")
        self.assertEqual(parsed["To"], "mario.rossi@example.com")
        self.assertEqual(parsed["Cc"], "anna@example.com")
        self.assertEqual(parsed["Bcc"], "b@example.com")
        self.assertEqual(parsed["Subject"], "Assemblea straordinaria")
        self.assertTrue(parsed["Message-ID"].endswith("@example.it>"))
        self.assertIn("è convocata", parsed.get_body(("plain",)).get_content())

    def test_message_id_is_stable(self):
        a = build_message(sample(), CONFIG.sender)["Message-ID"]
        self.assertEqual(a, build_message(sample(subject="altro"), CONFIG.sender)["Message-ID"])
        self.assertNotEqual(a, build_message(sample(id="d2"), CONFIG.sender)["Message-ID"])

    def test_html_alternative(self):
        msg = build_message(sample(html="<p>Ciao</p>"), CONFIG.sender)
        self.assertEqual(msg.get_content_type(), "multipart/alternative")


class TestFolderDetection(unittest.TestCase):
    def test_special_use(self):
        self.assertEqual(find_drafts_folder([b'(\\HasNoChildren) "." "INBOX"',
                                             b'(\\HasNoChildren \\Drafts) "." "INBOX.Bozze"']), "INBOX.Bozze")

    def test_known_names(self):
        self.assertEqual(find_drafts_folder([b'(\\HasNoChildren) "." INBOX',
                                             b'(\\HasNoChildren) "." "INBOX.Drafts"']), "INBOX.Drafts")

    def test_default(self):
        self.assertEqual(find_drafts_folder([b'(\\HasNoChildren) "/" "INBOX"', None]), "Drafts")


class TestImapDrafter(unittest.TestCase):
    def test_saves_with_draft_flag(self):
        server = FakeImap()
        folder, existing = ImapDrafter(CONFIG, lambda: server).save(sample())
        self.assertEqual((folder, existing), ("Drafts", False))
        self.assertEqual(server.appends, [("Drafts", r"(\Draft \Seen)")])

    def test_no_duplicate_on_redelivery(self):
        server = FakeImap()
        drafter = ImapDrafter(CONFIG, lambda: server)
        drafter.save(sample())
        self.assertEqual(drafter.save(sample()), ("Drafts", True))
        self.assertEqual(len(server.folders["Drafts"]), 1)

    def test_configured_folder(self):
        server = FakeImap(folders={"INBOX": [], "Bozze condominio": []})
        cfg = ImapConfig(**{**CONFIG.__dict__, "drafts_folder": "Bozze condominio"})
        self.assertEqual(ImapDrafter(cfg, lambda: server).save(sample())[0], "Bozze condominio")

    def test_errors(self):
        wrong = ImapConfig(**{**CONFIG.__dict__, "password": "sbagliata"})
        with self.assertRaisesRegex(ImapError, "AUTHENTICATIONFAILED"):
            ImapDrafter(wrong, FakeImap).save(sample())
        with self.assertRaisesRegex(ImapError, "interrotta"):
            ImapDrafter(CONFIG, lambda: FakeImap(fail_append=True)).save(sample())
        with self.assertRaisesRegex(ImapError, "apertura"):
            ImapDrafter(CONFIG, lambda: FakeImap(folders={"INBOX": []}, list_lines=[b'() "/" INBOX'])).save(sample())

        def refuse():
            raise ConnectionRefusedError("rifiutata")
        with self.assertRaisesRegex(ImapError, "collegamento"):
            ImapDrafter(CONFIG, refuse).save(sample())

    def test_password_not_in_repr(self):
        self.assertNotIn("segreta", repr(CONFIG))


class TestConfig(unittest.TestCase):
    def write(self, text):
        f = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False)
        f.write(text)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_example_is_valid_except_password(self):
        with self.assertRaisesRegex(ConfigError, "password"):
            load_config("email.example.toml")

    def test_load(self):
        cfg = load_config(self.write('[imap]\nhost = "imaps.aruba.it"\nusername = "a@b.it"\npassword = "x"\n'))
        self.assertEqual((cfg.host, cfg.port, cfg.sender, cfg.drafts_folder), ("imaps.aruba.it", 993, "a@b.it", ""))

    def test_errors(self):
        with self.assertRaisesRegex(ConfigError, "non trovato"):
            load_config("/nonesiste/email.toml")
        with self.assertRaisesRegex(ConfigError, "port"):
            load_config(self.write('[imap]\nhost="h"\nusername="u"\npassword="p"\nport="x"\n'))


class TestCli(unittest.TestCase):
    def test_build_draft(self):
        args = draft_email.parse_args(["--to", "a@x.it, b@x.it", "--to", "c@x.it", "--cc", "d@x.it",
                                       "-s", "Oggetto", "-b", "Testo", "--id", "fisso"])
        d = draft_email.build_draft(args)
        self.assertEqual((d.id, d.to, d.cc, d.subject, d.body),
                         ("fisso", ["a@x.it", "b@x.it", "c@x.it"], ["d@x.it"], "Oggetto", "Testo"))

    def test_empty_draft_rejected(self):
        with mock.patch("sys.stdin") as stdin:
            stdin.isatty.return_value = True
            self.assertEqual(draft_email.main(["--to", "a@x.it"]), 2)


class FakeMsg:
    def __init__(self, data, delivered=1):
        self.data = data
        self.metadata = mock.Mock(num_delivered=delivered)


class TestEmailService(unittest.IsolatedAsyncioTestCase):
    async def test_handle(self):
        server = FakeImap()
        fake_bus = mock.AsyncMock()
        service = EmailService(fake_bus, ImapDrafter(CONFIG, lambda: server))
        await service.handle(FakeMsg(sample().to_bytes()))
        self.assertEqual(len(server.folders["Drafts"]), 1)
        fake_bus.email_result.assert_awaited_with("d1", folder="Drafts", existing=False)

    async def test_invalid_message_is_dropped(self):
        fake_bus = mock.AsyncMock()
        await EmailService(fake_bus, ImapDrafter(CONFIG, FakeImap)).handle(FakeMsg(b"non json"))
        fake_bus.email_result.assert_not_awaited()

    async def test_imap_failure_is_retried(self):
        fake_bus = mock.AsyncMock()
        service = EmailService(fake_bus, ImapDrafter(CONFIG, lambda: FakeImap(fail_append=True)))
        with self.assertRaises(ImapError):
            await service.handle(FakeMsg(sample().to_bytes()))
        self.assertTrue(fake_bus.email_result.await_args.kwargs["retrying"])


@unittest.skipUnless(NATS_TEST_URL, "NATS_TEST_URL non impostata")
class TestEmailBus(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bus = Bus("test-email", NATS_TEST_URL)
        await self.bus.connect()
        await self.bus.js.delete_stream(EMAIL_STREAM)
        await self.bus.connect()

    async def asyncTearDown(self):
        await self.bus.nc.close()

    async def test_cli_to_imap(self):
        server = FakeImap()
        sub = await self.bus.pull(EMAIL_STREAM, EMAIL_SUBJECT, durable="email", max_ack_pending=2)
        stop = asyncio.Event()
        service = EmailService(self.bus, ImapDrafter(CONFIG, lambda: server))
        worker = asyncio.create_task(consume(sub, service.handle, stop=stop))
        try:
            with mock.patch.object(busmod, "NATS_URL", NATS_TEST_URL):
                args = draft_email.parse_args(["--to", "a@x.it", "-s", "Prova", "-b", "Testo", "--id", "cli-1"])
                code = await draft_email.send(draft_email.build_draft(args), NATS_TEST_URL, wait=20)
                # Stesso id: scartato da JetStream, nessuna seconda bozza
                await draft_email.send(draft_email.build_draft(args), NATS_TEST_URL, wait=0)
            self.assertEqual(code, 0)
            await asyncio.sleep(1)
            self.assertEqual(len(server.folders["Drafts"]), 1)
        finally:
            stop.set()
            await worker


if __name__ == "__main__":
    unittest.main()
