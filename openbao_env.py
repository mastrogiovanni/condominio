"""Configurazione da OpenBao: legge i segreti del servizio e li mette nelle variabili d'ambiente.

Solo libreria standard, così funziona in ogni container e sul computer. Vedi docs/OPENBAO.md.

Variabili (tutte facoltative; senza BAO_ADDR, o senza BAO_ROLE/BAO_TOKEN, il modulo non fa nulla):
  BAO_ADDR            indirizzo del server, es. http://openbao:8200 o http://127.0.0.1:8200
  BAO_ROLE            servizio: core, telegram, whatsapp, web, email, compose, mcp
  BAO_ROLE_ID_FILE    file con il role_id AppRole   (default openbao/approle/<BAO_ROLE>/role_id)
  BAO_SECRET_ID_FILE  file con il secret_id AppRole (default openbao/approle/<BAO_ROLE>/secret_id)
  BAO_TOKEN           in alternativa all'AppRole: un token OpenBao già pronto
  BAO_SECRET_PATHS    percorsi KV da leggere, separati da virgola (default: quelli di BAO_ROLE)
  BAO_KV_MOUNT        motore KV (default "condominio")
  BAO_WAIT            secondi di attesa se OpenBao non risponde o è sigillato (default 60)

I valori di OpenBao riempiono solo le variabili assenti o vuote: un valore impostato
esplicitamente nell'ambiente ha la precedenza. Se più percorsi hanno la stessa chiave vince
l'ultimo dell'elenco.

Da riga di comando stampa i valori come "export K=V" per la shell (lo usa scripts/bao):
  python3 openbao_env.py --export

Una copia identica sta in mcp/src/cedhouse_mcp/openbao_env.py (tests/test_openbao.py lo verifica).
"""
from __future__ import annotations

import json
import logging
import os
import shlex
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

log = logging.getLogger("openbao")

# Percorsi KV leggibili da ogni servizio. Tenere allineato con ROLES in openbao/bootstrap.sh.
ROLE_PATHS = {
    "core": ["common", "core", "llm", "cedhouse", "gestendo"],
    "telegram": ["common", "telegram"],
    "whatsapp": ["common", "whatsapp"],
    "web": ["common", "webchat"],
    "email": ["common", "email"],
    "compose": ["compose"],
    "mcp": ["cedhouse", "gestendo", "mcp"],
}


class OpenBaoError(RuntimeError):
    pass


class _Retry(Exception):
    """OpenBao non raggiungibile o sigillato: vale la pena riprovare."""


def _request(addr: str, method: str, path: str, token: str | None = None, body: dict | None = None) -> dict | None:
    req = urllib.request.Request(
        f"{addr.rstrip('/')}/v1/{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", **({"X-Vault-Token": token} if token else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        if e.code in (500, 502, 503):  # 503 = sigillato
            raise _Retry(f"HTTP {e.code} su {path}") from e
        detail = e.read().decode(errors="replace")[:200]
        raise OpenBaoError(f"OpenBao: HTTP {e.code} su {path}: {detail}") from e
    except (urllib.error.URLError, OSError) as e:
        raise _Retry(f"{addr} non raggiungibile: {e}") from e


def _read_file(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError as e:
        raise OpenBaoError(f"OpenBao: impossibile leggere {path}: {e}") from e


def _resolve(value: str, base_dir: Path) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else base_dir / p


def _token(addr: str, role: str | None, base_dir: Path) -> str:
    if os.environ.get("BAO_TOKEN"):
        return os.environ["BAO_TOKEN"]
    role_id_file = os.environ.get("BAO_ROLE_ID_FILE") or (role and f"openbao/approle/{role}/role_id")
    secret_id_file = os.environ.get("BAO_SECRET_ID_FILE") or (role and f"openbao/approle/{role}/secret_id")
    if not (role_id_file and secret_id_file):
        raise OpenBaoError("OpenBao: mancano BAO_ROLE (o BAO_ROLE_ID_FILE/BAO_SECRET_ID_FILE) e BAO_TOKEN")
    body = {
        "role_id": _read_file(_resolve(role_id_file, base_dir)),
        "secret_id": _read_file(_resolve(secret_id_file, base_dir)),
    }
    res = _request(addr, "POST", "auth/approle/login", body=body)
    if not res or "auth" not in res:
        raise OpenBaoError("OpenBao: login AppRole fallito")
    return res["auth"]["client_token"]


def fetch(base_dir: str | Path | None = None) -> dict[str, str]:
    """Legge da OpenBao i percorsi del servizio e restituisce le variabili (vuoto senza BAO_ADDR)."""
    addr = os.environ.get("BAO_ADDR", "").strip()
    if not addr:
        return {}
    base = Path(base_dir) if base_dir else Path.cwd()
    role = os.environ.get("BAO_ROLE", "").strip() or None
    if not (role or os.environ.get("BAO_TOKEN") or os.environ.get("BAO_ROLE_ID_FILE")):
        # Solo BAO_ADDR (es. dal .env del progetto, per test e comandi a mano): nessun servizio da servire
        log.debug("OpenBao: BAO_ADDR senza BAO_ROLE né BAO_TOKEN, nulla da caricare")
        return {}
    paths_env = os.environ.get("BAO_SECRET_PATHS", "").strip()
    paths = [p.strip() for p in paths_env.split(",") if p.strip()] if paths_env else ROLE_PATHS.get(role or "", [])
    if not paths:
        raise OpenBaoError(f"OpenBao: nessun percorso da leggere (BAO_ROLE={role!r}, BAO_SECRET_PATHS vuota)")
    mount = os.environ.get("BAO_KV_MOUNT", "condominio")
    deadline = time.monotonic() + float(os.environ.get("BAO_WAIT", "60"))

    while True:
        try:
            token = _token(addr, role, base)
            values: dict[str, str] = {}
            for p in paths:
                res = _request(addr, "GET", f"{mount}/data/{p}", token=token)
                if res is None:
                    log.debug("OpenBao: percorso %s/%s assente, ignorato", mount, p)
                    continue
                data = (res.get("data") or {}).get("data") or {}
                values.update({str(k): "" if v is None else str(v) for k, v in data.items()})
            return values
        except _Retry as e:
            if time.monotonic() >= deadline:
                raise OpenBaoError(f"OpenBao: {e}") from e
            log.warning("OpenBao non pronto (%s): riprovo", e)
            time.sleep(2)


def load(base_dir: str | Path | None = None) -> int:
    """Mette in os.environ i valori di OpenBao (solo variabili assenti o vuote). Restituisce quante."""
    n = 0
    for k, v in fetch(base_dir).items():
        if not os.environ.get(k):
            os.environ[k] = v
            n += 1
    if n:
        log.info("OpenBao: caricate %d variabili", n)
    return n


if __name__ == "__main__":
    if sys.argv[1:] != ["--export"]:
        print("Uso: python3 openbao_env.py --export", file=sys.stderr)
        sys.exit(2)
    try:
        for key, value in sorted(fetch(Path(__file__).resolve().parent).items()):
            if key.isidentifier():
                print(f"export {key}={shlex.quote(value)}")
    except OpenBaoError as e:
        print(e, file=sys.stderr)
        sys.exit(1)
