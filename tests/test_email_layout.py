"""Impaginazione delle risposte per email (email_layout.py)."""
import unittest
from email import policy
from email.parser import BytesParser

import email_layout as L
from bus import EmailDraft
from mail_drafts import build_message

ANSWER = """Gentile Mario Rossi,

in merito alla sua richiesta, di seguito la situazione delle rate condominiali al 6 novembre 2026 per il condominio di Via Roma 1:

Rate scadute non pagate:
• Ordinaria Aprile Giugno 2026: 739,00 € (scaduta il 15/04/2026)
• Ordinaria Luglio Settembre 2026: 739,00 € (scaduta il 15/07/2026)

Totale da versare: **1.478,00 €**.
Può pagare con bonifico sull'IBAN indicato nel portale.

Fonte: portale dell'amministrazione.

Cordiali saluti,
Assistente del Condominio"""


class TestBlocks(unittest.TestCase):
    def test_structure(self):
        kinds = [k for k, _ in L.blocks(ANSWER)]
        self.assertEqual(kinds, ["p", "p", "h", "ul", "p", "p", "p"])
        self.assertEqual(L.blocks(ANSWER)[2], ("h", "Rate scadute non pagate:"))

    def test_numbered_and_dash_lists(self):
        self.assertEqual(L.blocks("Passi:\n1. uno\n2. due"), [("h", "Passi:"), ("ol", ["uno", "due"])])
        self.assertEqual(L.blocks("- a\n- b\n  continua"), [("ul", ["a", "b continua"])])

    def test_normalize(self):
        self.assertEqual(L.normalize("a\r\n\r\n\r\n\r\nb  \n"), "a\n\nb")
        self.assertEqual(L.normalize("Gentile Mario,\\n\\necco"), "Gentile Mario,\n\necco")


class TestRender(unittest.TestCase):
    def test_text(self):
        text = L.render_text(ANSWER, "Nota a piè di pagina")
        self.assertIn("Rate scadute non pagate:\n  • Ordinaria Aprile", text)
        self.assertIn("Totale da versare: 1.478,00 €.", text)       # niente asterischi
        self.assertTrue(text.endswith("-- \nNota a piè di pagina\n"))
        self.assertGreater(text.count("\n"), 15)

    def test_html(self):
        page = L.render_html(ANSWER, "Rate da pagare", "Riga 1\nRiga 2", "Via Roma 1")
        self.assertIn("<strong>1.478,00 €</strong>", page)
        self.assertEqual(page.count("<li"), 2)
        self.assertIn("Condominio Via Roma 1", page)
        self.assertIn("Riga 1<br>Riga 2", page)
        self.assertIn("Gentile Mario Rossi,</p>", page)

    def test_html_is_escaped(self):
        page = L.render_html("<script>alert(1)</script> & **<b>x</b>**", "<i>s</i>", "", "<c>")
        self.assertNotIn("<script>", page)
        self.assertNotIn("<i>s</i>", page)
        self.assertNotIn("<c>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_message_is_multipart_alternative(self):
        d = EmailDraft(id="x", subject="Rate", body=L.render_text(ANSWER), html=L.render_html(ANSWER, "Rate"),
                       to=["a@b.it"])
        msg = BytesParser(policy=policy.default).parsebytes(build_message(d, "c@d.it").as_bytes())
        self.assertEqual(msg.get_content_type(), "multipart/alternative")
        self.assertIn("\n  • Ordinaria", msg.get_body(("plain",)).get_content())
        self.assertIn("<ul", msg.get_body(("html",)).get_content())


if __name__ == "__main__":
    unittest.main()
