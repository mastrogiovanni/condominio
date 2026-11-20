"""Importa in OpenBao le variabili di file .env. Si usa tramite: scripts/bao import-env [file...]

Senza argomenti migra la configurazione del progetto: legge .env e mcp/.env, scrive ogni variabile
nel suo percorso del motore "condominio" (tabella in docs/OPENBAO.md), salva una copia dei due
file come .env.pre-openbao e mcp/.env.pre-openbao (da cancellare dopo aver verificato che tutto
funziona) e li riscrive con il solo riferimento a OpenBao.

Con uno o più file li importa e basta (es. openbao/variabili.example.env compilato a mano).

Le variabili vuote non vengono importate; i valori già presenti in OpenBao con altre chiavi restano.
Servono BAO_ADDR e BAO_TOKEN (li imposta scripts/bao).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
KV = "condominio"

# Variabili che servono a Docker stesso (interpolate in compose.yaml da scripts/bao)
COMPOSE_KEYS = {"PUBLIC_HOST", "ACME_EMAIL", "DASHBOARD_PORT", "POSTGRES_PASSWORD",
                "COMPOSE_PROFILES", "BAO_PORT", "BAO_FILES_OWNER"}
LLM_KEYS = {"PI_PROVIDER", "PI_MODEL", "PI_ENV_PASSTHROUGH", "PI_TIMEOUT", "PI_IDLE_TIMEOUT", "PI_MAX_PROCESSES"}
TELEGRAM_KEYS = {"BOT_API_KEY", "ALLOWED_USER_IDS", "ALLOWED_CHAT_IDS"}
COMMON_KEYS = {"LOG_LEVEL", "LOG_FILE", "NATS_URL"}
# Variabili CedHouse/Gestendo usate dal core (e passate da lui ai server MCP); le altre servono solo
# ai server MCP avviati a mano e vanno nel percorso "mcp"
CEDHOUSE_CORE = {"CEDHOUSE_ENABLED", "CEDHOUSE_USERNAME", "CEDHOUSE_PASSWORD", "CEDHOUSE_PHPSESSID",
                 "CEDHOUSE_BASE_URL", "CEDHOUSE_LOG_LEVEL"}
GESTENDO_CORE = {"GESTENDO_ENABLED", "GESTENDO_USERNAME", "GESTENDO_PASSWORD", "GESTENDO_BASE_URL",
                 "GESTENDO_AMMINISTRATORE", "GESTENDO_LOG_LEVEL", "GESTENDO_MAX_SEGNALAZIONI_GIORNO"}

NEW_ENV = """\
# Tutta la configurazione e i segreti stanno in OpenBao: vedi docs/OPENBAO.md
#   scripts/bao get <percorso>                  per leggerli
#   scripts/bao set <percorso> CHIAVE=valore    per cambiarli
# Qui resta solo l'indirizzo del server, usato da scripts/bao e da ./run.sh (avvio senza Docker).
BAO_ADDR=http://127.0.0.1:8200
"""

NEW_MCP_ENV = """\
# Server MCP avviati a mano (fuori da Docker): configurazione da OpenBao, percorsi cedhouse,
# gestendo e mcp, con le credenziali AppRole in ../openbao/approle/mcp/ (docs/OPENBAO.md).
# BAO_ADDR sta nel .env del progetto. In Docker questo file non serve: il core passa le variabili.
BAO_ROLE=mcp
"""


# Non più usate: non vanno importate (l'amministrazione non è più pubblicata con password su /admin)
OBSOLETE_KEYS = {"DASHBOARD_BASIC_AUTH", "DASHBOARD_HOST"}


def path_for(key: str, from_mcp: bool = False) -> str | None:
    if key in OBSOLETE_KEYS:
        return None
    if key.startswith("BAO_") and key not in COMPOSE_KEYS:
        return None  # riferimenti a OpenBao stesso
    if key == "DATABASE_URL":
        return "core"
    if key in COMPOSE_KEYS:
        return "compose"
    if key.startswith("CEDHOUSE_"):
        return "cedhouse" if key in CEDHOUSE_CORE and not from_mcp else "mcp"
    if key.startswith("GESTENDO_"):
        return "gestendo" if key in GESTENDO_CORE and not from_mcp else "mcp"
    if from_mcp:
        return "mcp"
    if key in LLM_KEYS or (key.endswith("_API_KEY") and key != "BOT_API_KEY"):
        return "llm"
    if key in TELEGRAM_KEYS or key.startswith("TELEGRAM_"):
        return "telegram"
    if key.startswith("WHATSAPP_"):
        return "whatsapp"
    if key.startswith("WEBCHAT_"):
        return "webchat"
    if key.startswith("EMAIL_"):
        return "email"
    if key in COMMON_KEYS:
        return "common"
    return "core"  # limiti e parametri del core (RATE_LIMIT_*, CORE_*, MAX_MESSAGE_CHARS...)


def api(method: str, path: str, body: dict | None = None) -> dict | None:
    addr = os.environ["BAO_ADDR"].rstrip("/")
    req = urllib.request.Request(
        f"{addr}/v1/{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Vault-Token": os.environ["BAO_TOKEN"], "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        sys.exit(f"OpenBao: HTTP {e.code} su {path}: {e.read().decode(errors='replace')[:300]}")
    except urllib.error.URLError as e:
        sys.exit(f"OpenBao non raggiungibile su {addr} ({e}). Avviarlo con: scripts/bao up openbao")


def collect(files: list[tuple[Path, bool]]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = defaultdict(dict)
    for file, from_mcp in files:
        for key, value in dotenv_values(file).items():
            if value is None or value == "":
                continue
            p = path_for(key, from_mcp)
            if p:
                out[p][key] = value
    return out


def write(values: dict[str, dict[str, str]]) -> None:
    for p, data in sorted(values.items()):
        current = api("GET", f"{KV}/data/{p}")
        merged = {**(((current or {}).get("data") or {}).get("data") or {}), **data}
        api("POST", f"{KV}/data/{p}", {"data": merged})
        print(f"  {KV}/{p}: {', '.join(sorted(data))}")


def backup_and_rewrite(file: Path, content: str) -> None:
    backup = file.with_name(file.name + ".pre-openbao")
    if backup.exists():
        sys.exit(f"{backup} esiste già: probabilmente la migrazione è già stata fatta. Cancellarlo per ripeterla.")
    shutil.copy2(file, backup)
    os.chmod(backup, 0o600)
    file.write_text(content)
    os.chmod(file, 0o600)
    print(f"  {file.relative_to(ROOT)} riscritto (copia del vecchio in {backup.relative_to(ROOT)})")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", type=Path, help="file .env da importare (default: .env e mcp/.env)")
    ap.add_argument("--dry-run", action="store_true", help="mostra solo dove andrebbe ogni variabile")
    args = ap.parse_args()

    migrate = not args.files
    if migrate:
        files = [(f, f.parent.name == "mcp") for f in (ROOT / ".env", ROOT / "mcp" / ".env") if f.exists()]
        if not files:
            sys.exit("Né .env né mcp/.env esistono: niente da importare.")
    else:
        for f in args.files:
            if not f.exists():
                sys.exit(f"{f} non esiste")
        files = [(f, f.resolve().parent == ROOT / "mcp") for f in args.files]

    values = collect(files)
    if not values:
        sys.exit("Nessuna variabile da importare (sono tutte vuote o riferimenti a OpenBao).")

    if args.dry_run:
        for p, data in sorted(values.items()):
            print(f"  {KV}/{p}: {', '.join(sorted(data))}")
        return

    if api("GET", "sys/mounts/" + KV) is None:
        sys.exit(f'Il motore "{KV}" non esiste: OpenBao non è stato preparato (scripts/bao up openbao)')

    print("Variabili scritte in OpenBao (solo i nomi):")
    write(values)

    if migrate:
        print("File di configurazione:")
        for file, from_mcp in files:
            backup_and_rewrite(file, NEW_MCP_ENV if from_mcp else NEW_ENV)
        print("\nFatto. Ricreare i servizi con: scripts/bao up --force-recreate")
        print("Quando tutto funziona cancellare le copie: rm .env.pre-openbao mcp/.env.pre-openbao")
    else:
        print("\nFatto. Cancellare il file importato se contiene segreti.")


if __name__ == "__main__":
    main()
