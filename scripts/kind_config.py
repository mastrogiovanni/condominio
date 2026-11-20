#!/usr/bin/env python3
"""Legge config.toml (deploy su Kubernetes) e lo passa al Makefile, come fa il control plane.

Uso:
  kind_config.py [-c config.toml] mk          variabili per il Makefile (.config.mk)
  kind_config.py [-c config.toml] get CHIAVE  un valore, es. services.redis.url
  kind_config.py [-c config.toml] show        configurazione effettiva (default + file)

Le chiavi assenti o vuote prendono i DEFAULTS qui sotto o i valori del control plane
(<cluster.control_plane>/config.toml, letto con il suo scripts/config.py).
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import re
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    sys.exit("kind_config.py richiede Python 3.11+ (tomllib)")

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict = {
    "cluster": {
        "control_plane": "../control-plane/k8s",
        "context": "",
        "kind_cluster": "",
        "namespace": "",
        "data_dir": "",
        "node_data_dir": "/data-plane/condominio",
    },
    "images": {"registry": True, "registry_port": 5001, "tag": "kind"},
    "ingress": {"context_root": "/condominio", "ingress_root": "ingress-root", "tls_secret": ""},
    "dashboard": {"local_port": 8088},
    "email": {"enabled": False, "config": "email.toml"},
    "services": {
        "namespace": "k8s-services",
        "openbao": {"mode": "auto", "url": "", "admin_pod": ""},
        "postgres": {
            "mode": "auto", "host": "", "port": 5432, "database": "condominio", "user": "condominio",
            "admin_pod": "postgres-0", "admin_user": "", "admin_database": "",
        },
        "redis": {"mode": "auto", "url": "", "password_secret": ""},
        "nats": {"mode": "auto", "url": "", "token_secret": ""},
    },
}

SERVICES = ("openbao", "postgres", "redis", "nats")
MODES = ("auto", "shared", "local")
SECRET_REF = re.compile(r"^[a-z0-9-]+/[a-z0-9.-]+/[A-Za-z0-9._-]+$")


def fail(msg: str) -> None:
    sys.exit(f"config.toml: {msg}")


def merge(base: dict, override: dict, path: str = "") -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        where = f"{path}.{key}" if path else key
        if key not in out:
            fail(f"chiave sconosciuta {where}")
        if isinstance(out[key], dict):
            if not isinstance(value, dict):
                fail(f"{where} deve essere una tabella")
            out[key] = merge(out[key], value, where)
        else:
            out[key] = value
    return out


def resolve(p: str) -> Path:
    path = Path(p).expanduser()
    return path if path.is_absolute() else (ROOT / path).resolve()


def control_plane(k8s_dir: Path) -> dict:
    """Configurazione effettiva del control plane (vuota se manca: tutto resta "local")."""
    loader = k8s_dir / "scripts" / "config.py"
    if not (loader.exists() and (k8s_dir / "config.toml").exists()):
        print(f"config.toml: control plane non trovato in {k8s_dir}, servizi tutti propri", file=sys.stderr)
        return {}
    spec = importlib.util.spec_from_file_location("control_plane_config", loader)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.load(k8s_dir / "config.toml")


def load(path: Path) -> dict:
    if not path.exists():
        fail(f"{path} non trovato")
    try:
        cfg = merge(DEFAULTS, tomllib.loads(path.read_text()))
    except tomllib.TOMLDecodeError as exc:
        fail(str(exc))

    c, s = cfg["cluster"], cfg["services"]
    k8s_dir = resolve(c["control_plane"])
    c["control_plane"] = str(k8s_dir)
    cp = control_plane(k8s_dir)
    cp_cluster, cp_services = cp.get("cluster", {}), cp.get("services", {})

    c["kind_cluster"] = c["kind_cluster"] or cp_cluster.get("name", "k8s")
    c["context"] = c["context"] or f"kind-{c['kind_cluster']}"
    c["namespace"] = c["namespace"] or cp_cluster.get("namespace", "k8s-local")
    cp_data = Path(cp_cluster.get("data_plane_dir") or ROOT.parent / "data-plane")
    c["control_plane_data_dir"] = str(cp_data)
    c["data_dir"] = str(resolve(c["data_dir"])) if c["data_dir"] else str(cp_data / "condominio")
    cfg["ingress"]["tls_secret"] = cfg["ingress"]["tls_secret"] or cp.get("ingress", {}).get("tls_secret", "")
    cfg["email"]["config"] = str(resolve(cfg["email"]["config"]))

    ns = s["namespace"]
    for name in SERVICES:
        svc = s[name]
        if svc["mode"] not in MODES:
            fail(f"services.{name}.mode deve essere uno fra {', '.join(MODES)}")
        offered = bool(cp_services.get(name, {}).get("enabled")) and cp_services.get("namespace", ns) == ns
        if name == "nats":  # il bus del condominio usa JetStream
            offered = offered and bool(cp_services["nats"].get("jetstream"))
        svc["shared"] = svc["mode"] == "shared" or (svc["mode"] == "auto" and offered)

    cp_bao = cp_services.get("openbao", {})
    s["openbao"]["url"] = s["openbao"]["url"] or f"http://openbao.{ns}.svc.cluster.local:8200"
    s["openbao"]["control_plane_mode"] = cp_bao.get("mode", "standalone")
    s["openbao"]["admin_pod"] = s["openbao"]["admin_pod"] or (
        "deployment/openbao" if cp_bao.get("mode") == "dev" else "openbao-0")
    pg, cp_pg = s["postgres"], cp_services.get("postgres", {})
    pg["host"] = pg["host"] or f"postgres.{ns}.svc.cluster.local"
    pg["admin_user"] = pg["admin_user"] or cp_pg.get("user", "postgres")
    pg["admin_database"] = pg["admin_database"] or cp_pg.get("database", "postgres")
    s["redis"]["url"] = s["redis"]["url"] or f"redis://redis.{ns}.svc.cluster.local:6379/0"
    s["redis"]["password_secret"] = s["redis"]["password_secret"] or f"{ns}/redis/password"
    s["nats"]["url"] = s["nats"]["url"] or f"nats://nats.{ns}.svc.cluster.local:4222"
    s["nats"]["token_secret"] = s["nats"]["token_secret"] or f"{ns}/nats/token"

    for ref in ("redis.password_secret", "nats.token_secret"):
        name, key = ref.split(".")
        if not SECRET_REF.match(s[name][key]):
            fail(f"services.{ref} deve essere \"namespace/secret/chiave\"")
    for ref in ("redis.url", "nats.url", "openbao.url"):
        name, key = ref.split(".")
        if "@" in s[name][key]:
            fail(f"services.{ref}: niente credenziali nell'indirizzo, vanno nel Secret indicato")
    return cfg


def scalar(value) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def make_escape(value: str) -> str:
    return value.replace("$", "$$").replace("#", "\\#")


def cmd_mk(cfg: dict) -> str:
    c, s, i = cfg["cluster"], cfg["services"], cfg["ingress"]
    bao, pg, redis, nats = (s[n] for n in SERVICES)
    rows = {
        "K8S_DIR": c["control_plane"],
        "KUBE_CONTEXT": c["context"],
        "KIND_CLUSTER": c["kind_cluster"],
        "NAMESPACE": c["namespace"],
        "DATA_DIR": c["data_dir"],
        "NODE_DATA_DIR": c["node_data_dir"],
        "CP_DATA_PLANE_DIR": c["control_plane_data_dir"],
        "USE_REGISTRY": cfg["images"]["registry"],
        "REGISTRY_PORT": cfg["images"]["registry_port"],
        "TAG": cfg["images"]["tag"],
        "CONTEXT_ROOT": i["context_root"],
        "INGRESS_ROOT": i["ingress_root"],
        "CONDOMINIO_TLS_SECRET": i["tls_secret"],
        "DASHBOARD_PORT": cfg["dashboard"]["local_port"],
        "WITH_EMAIL": cfg["email"]["enabled"],
        "EMAIL_CONFIG": cfg["email"]["config"],
        "SERVICES_NS": s["namespace"],
        "SHARED_OPENBAO": bao["shared"],
        "SHARED_POSTGRES": pg["shared"],
        "SHARED_REDIS": redis["shared"],
        "SHARED_NATS": nats["shared"],
        "BAO_URL": bao["url"],
        "BAO_ADMIN_POD": bao["admin_pod"],
        "OPENBAO_MODE": bao["control_plane_mode"],
        "PG_HOST": pg["host"],
        "PG_PORT": pg["port"],
        "PG_DATABASE": pg["database"],
        "PG_USER": pg["user"],
        "PG_ADMIN_POD": pg["admin_pod"],
        "PG_ADMIN_USER": pg["admin_user"],
        "PG_ADMIN_DB": pg["admin_database"],
        "REDIS_URL_BASE": redis["url"],
        "REDIS_PASSWORD_SECRET": redis["password_secret"],
        "NATS_URL_BASE": nats["url"],
        "NATS_TOKEN_SECRET": nats["token_secret"],
    }
    lines = ["# Generato da config.toml con scripts/kind_config.py: non modificare.",
             "# Le variabili da riga di comando (make up SHARED_REDIS=0) hanno la precedenza."]
    lines += [f"{k} := {make_escape(scalar(v))}" for k, v in rows.items()]
    return "\n".join(lines) + "\n"


def lookup(cfg: dict, dotted: str):
    node = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            raise KeyError(dotted)
        node = node[part]
    return node


def cmd_show(cfg: dict, prefix: str = "") -> str:
    out = []
    for key, value in cfg.items():
        dotted = f"{prefix}.{key}" if prefix else key
        out.append(cmd_show(value, dotted) if isinstance(value, dict) else f"{dotted} = {value!r}")
    return "\n".join(x for x in out if x)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-c", "--config", default=str(ROOT / "config.toml"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("mk")
    sub.add_parser("show")
    sub.add_parser("get").add_argument("key")
    args = ap.parse_args()

    cfg = load(resolve(args.config))
    if args.cmd == "mk":
        sys.stdout.write(cmd_mk(cfg))
    elif args.cmd == "show":
        print(cmd_show(cfg))
    else:
        try:
            print(scalar(lookup(cfg, args.key)))
        except KeyError:
            fail(f"chiave sconosciuta {args.key}")


if __name__ == "__main__":
    main()
