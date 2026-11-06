"""Impaginazione delle risposte inviate per email: testo semplice ordinato + versione HTML.

Le webmail (es. Aruba) aprono le bozze in un editor HTML: una bozza solo testo vi perde gli a capo
e diventa un'unica riga. Per questo ogni risposta ha anche una versione HTML, con stili in linea
(gli editor e molti client ignorano i blocchi <style>).

Il testo del modello viene interpretato in modo tollerante:
- paragrafi separati da una riga vuota; gli a capo singoli restano a capo;
- righe che iniziano con "•", "-", "*" o "1." diventano elenchi;
- una riga breve che termina con ":" seguita da un elenco diventa un titoletto;
- **grassetto** markdown diventa grassetto in HTML e viene tolto dal testo semplice.
"""
import html
import re

_BULLET = re.compile(r"^\s*(?:[•\-*–]|\d{1,2}[.)])\s+")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ESCAPED_NL = re.compile(r"(?:\\r)?\\n")

FONT = "Helvetica,Arial,sans-serif"
ACCENT = "#1f5f8b"


def normalize(body: str) -> str:
    """A capo coerenti, niente spazi in coda, al massimo una riga vuota tra i paragrafi."""
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    if "\n" not in text and "\\n" in text:   # a capo arrivati come sequenze letterali "\n"
        text = _ESCAPED_NL.sub("\n", text)
    lines = [line.rstrip() for line in text.split("\n")]
    text = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", text)


def blocks(body: str) -> list[tuple[str, object]]:
    """[("p", [righe]), ("ul", [voci]), ("ol", [voci]), ("h", testo)]"""
    out: list[tuple[str, object]] = []
    for chunk in normalize(body).split("\n\n"):
        para: list[str] = []
        items: list[str] = []
        kind = ""

        def flush_para():
            if para:
                out.append(("p", list(para)))
                para.clear()

        def flush_list():
            nonlocal kind
            if items:
                out.append((kind, list(items)))
                items.clear()
            kind = ""

        for line in chunk.split("\n"):
            m = _BULLET.match(line)
            if m:
                if not items:
                    # "Rate scadute:" subito prima di un elenco: titoletto
                    if para and para[-1].endswith(":") and len(para[-1]) <= 80:
                        heading = para.pop()
                        flush_para()
                        out.append(("h", heading))
                    else:
                        flush_para()
                    kind = "ol" if m.group(0).strip()[0].isdigit() else "ul"
                items.append(line[m.end():].strip())
            elif items and line.startswith((" ", "\t")):
                items[-1] += " " + line.strip()   # continuazione della voce precedente
            else:
                flush_list()
                if line.strip():
                    para.append(line.strip())
        flush_list()
        flush_para()
    return out


def _inline(text: str) -> str:
    return _BOLD.sub(r"<strong>\1</strong>", html.escape(text))


def _plain(text: str) -> str:
    return _BOLD.sub(r"\1", text)


def render_text(body: str, footer: str = "") -> str:
    parts: list[str] = []
    previous = ""
    for kind, value in blocks(body):
        if kind == "p":
            block = "\n".join(_plain(line) for line in value)
        elif kind == "h":
            block = _plain(value)
        else:
            marks = [f"{i}." for i in range(1, len(value) + 1)] if kind == "ol" else ["•"] * len(value)
            block = "\n".join(f"  {mark} {_plain(item)}" for mark, item in zip(marks, value))
        if previous == "h":
            parts[-1] += "\n" + block   # il titoletto resta attaccato al suo elenco
        else:
            parts.append(block)
        previous = kind
    text = "\n\n".join(parts)
    footer = footer.strip()
    return f"{text}\n\n-- \n{footer}\n" if footer else text + "\n"


def render_html(body: str, subject: str, footer: str = "", condominio: str | None = None) -> str:
    p_style = f"margin:0 0 14px 0;font-family:{FONT};font-size:15px;line-height:1.55;color:#222222;"
    body_html = []
    for kind, value in blocks(body):
        if kind == "p":
            body_html.append(f'<p style="{p_style}">' + "<br>".join(_inline(x) for x in value) + "</p>")
        elif kind == "h":
            body_html.append(f'<p style="{p_style}margin-bottom:6px;font-weight:bold;color:{ACCENT};">'
                             f"{_inline(value)}</p>")
        else:
            items = "".join(f'<li style="margin:0 0 6px 0;">{_inline(i)}</li>' for i in value)
            body_html.append(f'<{kind} style="{p_style}padding-left:22px;">{items}</{kind}>')
    sottotitolo = f"Condominio {html.escape(condominio)}" if condominio else "Risposta alla sua richiesta"
    footer_html = "<br>".join(html.escape(x) for x in footer.strip().splitlines() if x.strip())
    return f"""<!DOCTYPE html>
<html lang="it">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(subject)}</title></head>
<body style="margin:0;padding:0;background:#f2f4f6;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#f2f4f6;">
<tr><td align="center" style="padding:24px 12px;">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="width:100%;max-width:600px;background:#ffffff;border:1px solid #dde3e8;border-radius:6px;">
<tr><td style="background:{ACCENT};padding:18px 28px;border-radius:6px 6px 0 0;">
<div style="font-family:{FONT};font-size:12px;letter-spacing:1px;text-transform:uppercase;color:#cfe3f1;">Assistente del Condominio</div>
<div style="font-family:{FONT};font-size:20px;font-weight:bold;color:#ffffff;margin-top:4px;">{html.escape(subject)}</div>
<div style="font-family:{FONT};font-size:13px;color:#e3eef6;margin-top:2px;">{sottotitolo}</div>
</td></tr>
<tr><td style="padding:26px 28px 12px 28px;">
{"".join(body_html)}
</td></tr>
{f'<tr><td style="padding:14px 28px 20px 28px;border-top:1px solid #e6eaee;font-family:{FONT};font-size:12px;line-height:1.5;color:#6b7680;">{footer_html}</td></tr>' if footer_html else ""}
</table>
</td></tr>
</table>
</body>
</html>
"""
