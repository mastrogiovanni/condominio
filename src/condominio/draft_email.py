"""Crea una bozza di e-mail mettendo in coda la richiesta per il servizio e-mail (bot_email.py).

Esempi:
    uv run python -m condominio.draft_email --user-id 1 --to mario.rossi@example.com --subject "Assemblea" --body "Gentile..."
    echo "Testo della mail" | uv run python -m condominio.draft_email --user-id 1 --to a@example.com --subject "Prova"
    uv run python -m condominio.draft_email --user-id 1 --to a@example.com --subject "Avviso" --body-file avviso.txt --wait 30

Con Docker (NATS non ha porte pubblicate, quindi si lancia dentro il container del servizio):
    docker compose exec email /app/.venv/bin/python -m condominio.draft_email --user-id 1 --to ... --subject ... --body ...

Il comando termina quando JetStream ha salvato la richiesta. Con --wait attende anche l'esito del
salvataggio sul server IMAP (serve che il servizio e-mail sia acceso).
"""
import argparse
import asyncio
import json
import sys

from condominio.config import setup_logging

setup_logging()

from condominio.bus import EMAIL_RESULT_SUBJECT, NATS_URL, Bus, EmailDraft, new_id, redact_url  # noqa: E402


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Crea una bozza di e-mail (tramite la coda NATS).")
    p.add_argument("--to", action="append", default=[], metavar="INDIRIZZO",
                   help="destinatario (ripetibile, oppure separati da virgola)")
    p.add_argument("--cc", action="append", default=[], metavar="INDIRIZZO", help="copia (ripetibile)")
    p.add_argument("--bcc", action="append", default=[], metavar="INDIRIZZO", help="copia nascosta (ripetibile)")
    p.add_argument("--subject", "-s", default="", help="oggetto")
    body = p.add_mutually_exclusive_group()
    body.add_argument("--body", "-b", help="testo della mail")
    body.add_argument("--body-file", metavar="FILE", help="file con il testo della mail (- = stdin)")
    p.add_argument("--html-file", metavar="FILE", help="versione HTML facoltativa")
    p.add_argument("--id", help="id della richiesta (stesso id = nessun doppione); default casuale")
    p.add_argument("--user-id", type=int, required=True, metavar="ID",
                   help="amministratore nella cui casella salvare la bozza")
    p.add_argument("--nats-url", default=NATS_URL, help=f"default {redact_url(NATS_URL)} (variabile NATS_URL)")
    p.add_argument("--wait", type=float, default=0, metavar="SECONDI",
                   help="attende l'esito del salvataggio sul server IMAP")
    return p.parse_args(argv)


def _addresses(values: list[str]) -> list[str]:
    return [a.strip() for v in values for a in v.split(",") if a.strip()]


def _read(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    with open(path, encoding="utf-8") as f:
        return f.read()


def build_draft(args) -> EmailDraft:
    if args.body is not None:
        body = args.body
    elif args.body_file:
        body = _read(args.body_file)
    elif not sys.stdin.isatty():
        body = sys.stdin.read()
    else:
        body = ""
    return EmailDraft(
        id=args.id or new_id(),
        user_id=args.user_id,
        subject=args.subject,
        body=body,
        to=_addresses(args.to),
        cc=_addresses(args.cc),
        bcc=_addresses(args.bcc),
        html=_read(args.html_file) if args.html_file else None,
    ).validate()


async def send(draft: EmailDraft, nats_url: str, wait: float) -> int:
    bus = Bus("cli-email", nats_url)
    try:
        await asyncio.wait_for(bus.connect(), 15)
    except asyncio.TimeoutError:
        print(f"NATS non raggiungibile ({redact_url(nats_url)})", file=sys.stderr)
        return 1
    try:
        results: asyncio.Queue = asyncio.Queue()
        if wait > 0:
            # Prima di pubblicare, per non perdere un esito molto rapido
            async def on_result(msg):
                data = json.loads(msg.data)
                if data.get("id") == draft.id:
                    await results.put(data)
            await bus.nc.subscribe(EMAIL_RESULT_SUBJECT, cb=on_result)
        ack = await bus.publish_email_draft(draft)
        print(f"Bozza {draft.id} in coda" + (" (già presente in coda)" if ack.duplicate else ""))
        if wait <= 0:
            return 0
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        while True:
            try:
                result = await asyncio.wait_for(results.get(), max(deadline - loop.time(), 0))
            except asyncio.TimeoutError:
                print(f"Nessun esito entro {wait:g} s: la richiesta resta in coda "
                      "(il servizio e-mail è acceso?)", file=sys.stderr)
                return 2
            if result.get("ok"):
                note = " (era già presente)" if result.get("existing") else ""
                print(f"Bozza salvata nella cartella {result.get('folder')}{note}")
                return 0
            if not result.get("retrying"):
                print(f"Errore: {result.get('error')}", file=sys.stderr)
                return 1
            print(f"{result.get('error')}: la richiesta resta in coda, nuovo tentativo più tardi",
                  file=sys.stderr)
    finally:
        await bus.close()


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        draft = build_draft(args)
    except (ValueError, OSError) as e:
        print(f"Richiesta non valida: {e}", file=sys.stderr)
        return 2
    return asyncio.run(send(draft, args.nats_url, args.wait))


if __name__ == "__main__":
    sys.exit(main())
