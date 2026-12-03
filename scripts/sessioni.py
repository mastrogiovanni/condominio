#!/usr/bin/env python3
"""Debug delle conversazioni: elenca, mostra ed elimina sessioni, identità e messaggi.

Lavora sui container di docker compose (da lanciare nella cartella del progetto o in una sua
sottocartella). Per ogni chat i dati stanno in:

  db        tabella messages (channel, chat_id, testo, risposta, stato...)
  core      /data/pi-agent/users/<user_id>/sessions/chat-<id>/   sessione Pi (*.jsonl)
                                     .../identita-portale.json      identità CedHouse
                                     .../segnalazioni-gestendo.json segnalazioni guasti
  web       /data/webchat/<user_id>/<id>.jsonl           cronologia della chat web

Ogni comando riguarda UN amministratore, indicato con il suo user_id:

  scripts/sessioni.py utenti                         elenco degli amministratori con il loro user_id
  scripts/sessioni.py list <user_id>
  scripts/sessioni.py show <user_id> <chat_id> [--pi]          messaggi dal database (--pi: trascrizione Pi)
  scripts/sessioni.py rm <user_id> <chat_id> [--solo identita|segnalazioni|messaggi|sessione|webchat] [-y]
  scripts/sessioni.py wipe <user_id> [-y]            svuota messaggi e sessioni di quell'amministratore

Dopo una cancellazione core e web vengono riavviati (tengono in memoria processi Pi, identità
e cronologie): --no-restart per evitarlo.
"""
import argparse
import io
import json
import re
import subprocess
import sys
import tarfile
from collections import defaultdict

PI_SESSIONS = WEBCHAT_DIR = USER = ""  # dell'amministratore scelto (set_user)
IDENTITY = "identita-portale.json"
REPORTS = "segnalazioni-gestendo.json"
PARTS = ("messaggi", "sessione", "identita", "segnalazioni", "webchat")
CHAT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


# --- docker ------------------------------------------------------------------

def compose(*args, input: bytes | None = None, check=True) -> bytes:
    r = subprocess.run(["docker", "compose", *args], input=input, capture_output=True)
    if check and r.returncode != 0:
        sys.exit(f"docker compose {' '.join(args[:3])}...: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout


def sh(service: str, script: str, check=True) -> bytes:
    return compose("exec", "-T", service, "sh", "-c", script, check=check)


def sql(query: str, *params: str) -> list:
    """Esegue una query che restituisce json; i parametri vanno come variabili psql (:'p1'...)."""
    args = ["exec", "-T", "db", "psql", "-U", "condominio", "-d", "condominio", "-qAt", "-v", "ON_ERROR_STOP=1"]
    for i, p in enumerate(params, 1):
        args += ["-v", f"p{i}={p}"]
    out = compose(*args, input=query.encode()).decode().strip()
    return json.loads(out) if out else []


def read_tar(service: str, directory: str) -> dict[str, bytes]:
    """Tutti i file di una cartella del container: {percorso relativo: contenuto}."""
    data = sh(service, f"[ -d {directory} ] && tar -C {directory} -cf - . || true")
    files = {}
    if not data:
        return files
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for m in tar.getmembers():
            if m.isfile():
                files[m.name.removeprefix("./")] = tar.extractfile(m).read()
    return files


def set_user(user_id: int):
    global PI_SESSIONS, WEBCHAT_DIR, USER
    USER = str(user_id)
    PI_SESSIONS, WEBCHAT_DIR = f"/data/pi-agent/users/{USER}/sessions", f"/data/webchat/{USER}"


# --- raccolta dati -----------------------------------------------------------

def norm(chat_id: str) -> str:
    chat_id = chat_id.removeprefix("chat-").removesuffix(".jsonl")
    if not CHAT_ID_RE.match(chat_id):
        sys.exit(f"chat_id non valido: {chat_id!r}")
    return chat_id


def collect() -> dict[str, dict]:
    chats: dict[str, dict] = defaultdict(lambda: {"channel": "", "messaggi": 0, "ultimo": "", "pi": 0,
                                                  "identita": None, "segnalazioni": [], "webchat": 0})
    rows = sql("SELECT coalesce(json_agg(t), '[]') FROM (SELECT channel, chat_id, count(*) AS n, "
               "max(received_at) AS ultimo FROM messages WHERE user_id = :'p1'::bigint GROUP BY 1, 2) t;", USER)
    for r in rows:
        c = chats[r["chat_id"]]
        c.update(channel=r["channel"], messaggi=r["n"], ultimo=r["ultimo"][:19].replace("T", " "))
    for path, content in read_tar("core", PI_SESSIONS).items():
        folder, _, name = path.partition("/")
        if not folder.startswith("chat-") or "/" in name:
            continue
        c = chats[folder.removeprefix("chat-")]
        if name == IDENTITY:
            c["identita"] = _json(content)
        elif name == REPORTS:
            c["segnalazioni"] = _json(content) or []
        elif name.endswith(".jsonl"):
            c["pi"] += 1
    for path in read_tar("web", WEBCHAT_DIR):
        if path.endswith(".jsonl") and "/" not in path:
            chats[path.removesuffix(".jsonl")]["webchat"] += 1
    return chats


def _json(content: bytes):
    try:
        return json.loads(content)
    except ValueError:
        return {"errore": "json non valido"}


def describe_identity(ident) -> str:
    if not ident:
        return "-"
    if ident.get("soggetto"):
        return f"{ident['soggetto']} ({ident.get('condominio', '?')})"
    return f"non identificato, {ident.get('tentativi', 0)} tentativi"


# --- comandi -----------------------------------------------------------------

def cmd_list(args):
    chats = collect()
    if not chats:
        print("Nessuna conversazione.")
        return
    header = ("CHAT_ID", "CANALE", "MSG DB", "ULTIMO", "PI", "WEB", "SEGN.", "IDENTITÀ")
    rows = [(cid, c["channel"] or "?", str(c["messaggi"]), c["ultimo"] or "-", str(c["pi"]),
             "sì" if c["webchat"] else "-", str(len(c["segnalazioni"])), describe_identity(c["identita"]))
            for cid, c in sorted(chats.items(), key=lambda kv: kv[1]["ultimo"], reverse=True)]
    widths = [max(len(r[i]) for r in [header, *rows]) for i in range(len(header) - 1)]
    for r in [header, *rows]:
        print("  ".join(v.ljust(w) for v, w in zip(r, widths)) + "  " + r[-1])


def cmd_show(args):
    chat_id = norm(args.chat_id)
    folder = f"{PI_SESSIONS}/chat-{chat_id}"
    files = read_tar("core", folder)
    print(f"== Chat {chat_id}")
    print(f"Identità: {json.dumps(_json(files[IDENTITY]), ensure_ascii=False) if IDENTITY in files else '-'}")
    for s in _json(files[REPORTS]) if REPORTS in files else []:
        print(f"Segnalazione {s.get('numero')} ({s.get('tipo')}, {s.get('data', '')[:16]}): {s.get('descrizione')}")
    sessions = sorted(n for n in files if n.endswith(".jsonl") and "/" not in n)
    print(f"Sessioni Pi: {', '.join(sessions) or '-'}")

    if args.pi:
        for name in sessions:
            print(f"\n--- {name}")
            for line in files[name].decode(errors="replace").splitlines():
                print_pi_entry(_json(line.encode()), args.full)
        return

    rows = sql("SELECT coalesce(json_agg(t ORDER BY t.id), '[]') FROM (SELECT id, msg_id, sender, sender_name, "
               "text, status, reply, error, model, tools, tokens_in, tokens_out, cost, received_at, replied_at, "
               "delivery_error FROM messages WHERE chat_id = :'p1' AND user_id = :'p2'::bigint) t;", chat_id, USER)
    print(f"Messaggi nel database: {len(rows)}")
    for r in rows:
        who = r["sender_name"] or r["sender"] or "?"
        print(f"\n[{r['received_at'][:19].replace('T', ' ')}] #{r['id']} {who} — {r['status']}"
              + (f" · {r['model']}" if r["model"] else "")
              + (f" · {r['tokens_in']}/{r['tokens_out']} token" if r["tokens_in"] else "")
              + (f" · ${r['cost']:.4f}" if r["cost"] else ""))
        print(f"  > {indent(r['text'])}")
        if r["tools"]:
            print(f"  strumenti: {', '.join(r['tools'])}")
        if r["reply"]:
            print(f"  < {indent(r['reply'])}")
        for k in ("error", "delivery_error"):
            if r[k]:
                print(f"  {k}: {r[k]}")


def indent(text: str | None) -> str:
    return (text or "").replace("\n", "\n    ")


def print_pi_entry(e: dict, full: bool):
    if e.get("type") != "message":
        return
    m = e["message"]
    role, ts = m.get("role"), e.get("timestamp", "")[11:19]
    if role == "system":
        return
    if role == "toolResult":
        text = " ".join(c.get("text", "") for c in m.get("content", []) if c.get("type") == "text")
        if not full and len(text) > 300:
            text = text[:300] + "…"
        print(f"[{ts}] ⇠ {m.get('toolName')}: {indent(text)}")
        return
    content = m.get("content")
    for c in content if isinstance(content, list) else [{"type": "text", "text": content or ""}]:
        if c.get("type") == "text" and c.get("text"):
            print(f"[{ts}] {'>' if role == 'user' else '<'} {indent(c['text'])}")
        elif c.get("type") == "toolCall":
            print(f"[{ts}] ⇢ {c.get('name')} {json.dumps(c.get('arguments'), ensure_ascii=False)}")


def confirm(question: str, yes: bool):
    if yes:
        return
    if input(f"{question} [s/N] ").strip().lower() not in ("s", "si", "sì", "y", "yes"):
        sys.exit("Annullato.")


def restart(args, services=("core", "web")):
    if args.no_restart:
        print("Ricorda: core e web tengono in memoria processi Pi, identità e cronologie fino al riavvio.")
        return
    print(f"Riavvio {', '.join(services)}...")
    compose("restart", *services)


def cmd_rm(args):
    chat_id = norm(args.chat_id)
    parts = [args.solo] if args.solo else list(PARTS)
    confirm(f"Eliminare {', '.join(parts)} della chat {chat_id} dell'amministratore {USER}?", args.yes)
    folder = f"{PI_SESSIONS}/chat-{chat_id}"
    if "messaggi" in parts:
        n = sql("WITH d AS (DELETE FROM messages WHERE chat_id = :'p1' AND user_id = :'p2'::bigint RETURNING 1) "
                "SELECT json_build_array(count(*)) FROM d;", chat_id, USER)[0]
        print(f"messaggi: {n} righe eliminate dal database")
    if "sessione" in parts:
        sh("core", f"rm -f {folder}/*.jsonl")
        print("sessione: file Pi eliminati")
    if "identita" in parts:
        sh("core", f"rm -f {folder}/{IDENTITY}")
        print("identita: eliminata")
    if "segnalazioni" in parts:
        sh("core", f"rm -f {folder}/{REPORTS}")
        print("segnalazioni: elenco della chat eliminato (su Gestendo restano)")
    if "webchat" in parts:
        sh("web", f"rm -f {WEBCHAT_DIR}/{chat_id}.jsonl")
        print("webchat: cronologia eliminata")
    sh("core", f"rmdir {folder} 2>/dev/null || true")
    if parts != ["messaggi"]:
        restart(args, ("core", "web") if "webchat" in parts else ("core",))


def cmd_wipe(args):
    confirm(f"Eliminare messaggi e TUTTE le sessioni (Pi, identità, segnalazioni, chat web) dell'amministratore {USER}?", args.yes)
    sql("WITH d AS (DELETE FROM messages WHERE user_id = :'p1'::bigint RETURNING 1) SELECT json_build_array(count(*)) FROM d;", USER)
    print("database: messaggi eliminati")
    sh("core", f"rm -rf {PI_SESSIONS}/*")
    print("core: sessioni Pi, identità e segnalazioni eliminate")
    sh("web", f"rm -f {WEBCHAT_DIR}/*.jsonl")
    print("web: cronologie della chat eliminate (il segreto dei cookie resta)")
    restart(args)


def cmd_users(args):
    for r in sql("SELECT coalesce(json_agg(t ORDER BY t.id), '[]') FROM (SELECT id, username, nome FROM "
                 "interventi.amministratori) t;"):
        print(f"{r['id']}  {r['username']}  {r['nome']}")


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("utenti", help="elenca gli amministratori").set_defaults(func=cmd_users)
    s = sub.add_parser("list", help="elenca le conversazioni")
    s.add_argument("user_id", type=int)
    s.set_defaults(func=cmd_list)
    s = sub.add_parser("show", help="mostra una conversazione")
    s.add_argument("user_id", type=int)
    s.add_argument("chat_id")
    s.add_argument("--pi", action="store_true", help="trascrizione della sessione Pi (con strumenti)")
    s.add_argument("--full", action="store_true", help="con --pi: risultati degli strumenti per intero")
    s.set_defaults(func=cmd_show)
    s = sub.add_parser("rm", help="elimina una conversazione (o solo una parte)")
    s.add_argument("user_id", type=int)
    s.add_argument("chat_id")
    s.add_argument("--solo", choices=PARTS)
    s.set_defaults(func=cmd_rm)
    s = sub.add_parser("wipe", help="svuota messaggi e sessioni di un amministratore")
    s.add_argument("user_id", type=int)
    s.set_defaults(func=cmd_wipe)
    for s in sub.choices.values():
        if s.prog.split()[-1] in ("rm", "wipe"):
            s.add_argument("-y", "--yes", action="store_true", help="non chiedere conferma")
            s.add_argument("--no-restart", action="store_true", help="non riavviare core/web")
    args = p.parse_args()
    if args.cmd != "utenti":
        set_user(args.user_id)
    args.func(args)


if __name__ == "__main__":
    main()
