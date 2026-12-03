"""Controlli di sicurezza lato bot (prima e dopo Pi).

Vedi docs/SICUREZZA.md per il quadro completo.
"""
import logging
import os
import re
import time
import unicodedata
from collections import defaultdict, deque

log = logging.getLogger("condominio.security")


# ---------------------------------------------------------------------------
# Limite di frequenza
# ---------------------------------------------------------------------------

class RateLimiter:
    """Finestra scorrevole: al massimo `max_messages` per utente ogni `window` secondi,
    e al massimo `max_daily` al giorno."""

    def __init__(self, settings=None):
        """`settings()` restituisce le impostazioni di sistema: rilette a ogni messaggio."""
        self.settings = settings or dict
        self._recent: dict[str, deque] = defaultdict(deque)
        self._daily: dict[str, tuple[str, int]] = {}

    def check(self, user_id) -> str | None:
        """None se consentito, altrimenti il motivo del rifiuto."""
        settings = self.settings()
        max_messages = int(settings.get("RATE_LIMIT_MESSAGES") or 6)
        window = float(settings.get("RATE_LIMIT_WINDOW") or 60)
        max_daily = int(settings.get("RATE_LIMIT_DAILY") or 100)
        now = time.monotonic()
        q = self._recent[user_id]
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= max_messages:
            return "troppi messaggi ravvicinati"

        today = time.strftime("%Y-%m-%d")
        day, count = self._daily.get(user_id, (today, 0))
        if day != today:
            count = 0
        if count >= max_daily:
            return "limite giornaliero raggiunto"

        q.append(now)
        self._daily[user_id] = (today, count + 1)
        return None


# ---------------------------------------------------------------------------
# Validazione dell'input
# ---------------------------------------------------------------------------

MAX_MESSAGE_CHARS = 1000


def sanitize_input(text: str, max_chars: int = MAX_MESSAGE_CHARS) -> tuple[str | None, str | None]:
    """Normalizza il messaggio dell'utente. Ritorna (testo, None) o (None, motivo_rifiuto)."""
    # Rimuove caratteri di controllo/invisibili (usati per nascondere istruzioni), tiene gli a capo
    text = "".join(
        ch for ch in unicodedata.normalize("NFKC", text)
        if ch in "\n\t" or unicodedata.category(ch)[0] != "C"
    ).strip()
    if not text:
        return None, "messaggio vuoto"
    if len(text) > max_chars:
        return None, "messaggio troppo lungo"
    # I comandi di Pi (/skill:..., /template, !bash) non devono mai arrivare come tali
    if text[0] in "/!":
        text = "Messaggio del condomino: " + text
    return text, None


# ---------------------------------------------------------------------------
# Filtro dell'output
# ---------------------------------------------------------------------------

_SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|SESSID)", re.I)


class OutputFilter:
    """Ultima barriera prima del condomino: rimuove segreti e percorsi interni."""

    def __init__(self, project_dir: str, settings_secrets=None):
        """`settings_secrets()`: i segreti di TUTTI gli amministratori e del sistema, sempre aggiornati."""
        self.env_secrets = [v for k, v in os.environ.items() if _SECRET_ENV.search(k) and v]
        self.settings_secrets = settings_secrets or list
        self.paths = sorted({project_dir, os.path.expanduser("~")}, key=len, reverse=True)

    def apply(self, text: str) -> str:
        redacted = False
        for s in {*self.env_secrets, *self.settings_secrets()}:
            if len(s) >= 8 and s in text:
                text = text.replace(s, "[RIMOSSO]")
                redacted = True
        for p in self.paths:
            if p and p in text:
                text = text.replace(p, "…")
                redacted = True
        if redacted:
            log.warning("OUTPUT FILTER: rimossi segreti/percorsi dalla risposta")
        return text
