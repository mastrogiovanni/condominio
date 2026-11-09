"""Impostazioni comuni a tutti i servizi (core e bot): .env, OpenBao, logging, flag booleani."""
import logging
import os

from dotenv import load_dotenv

import openbao_env

load_dotenv()
# Configurazione e segreti da OpenBao (docs/OPENBAO.md): senza BAO_ADDR non fa nulla.
# Se OpenBao è configurato ma non risponde il servizio non parte (Docker lo riavvia).
openbao_env.load(os.path.dirname(os.path.abspath(__file__)))


def env_flag(name: str, default: bool = True) -> bool:
    value = os.getenv(name, "").strip().lower()
    if not value:
        return default
    return value not in ("0", "false", "no", "off")


def setup_logging() -> None:
    handlers = [logging.StreamHandler()]
    if os.getenv("LOG_FILE"):
        handlers.append(logging.FileHandler(os.getenv("LOG_FILE"), encoding="utf-8"))
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=handlers,
    )
    # httpx logga ogni richiesta a Telegram (incluso il token nell'URL): silenziamolo
    logging.getLogger("httpx").setLevel(logging.WARNING)
