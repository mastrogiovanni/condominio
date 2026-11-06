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


def _int_set(value: str | None) -> set[int]:
    return {int(x) for x in re.split(r"[,\s]+", value or "") if x.strip()}


# ---------------------------------------------------------------------------
# Controllo accessi
# ---------------------------------------------------------------------------

class AccessControl:
    """Allowlist opzionale di utenti/chat Telegram (ALLOWED_USER_IDS, ALLOWED_CHAT_IDS).

    Se entrambe le liste sono vuote il bot risponde a chiunque (con un warning all'avvio).
    """

    def __init__(self):
        self.users = _int_set(os.getenv("ALLOWED_USER_IDS"))
        self.chats = _int_set(os.getenv("ALLOWED_CHAT_IDS"))
        if not self.users and not self.chats:
            log.warning("ALLOWED_USER_IDS/ALLOWED_CHAT_IDS vuoti: il bot risponde a chiunque")

    def is_allowed(self, user_id: int | None, chat_id: int) -> bool:
        if not self.users and not self.chats:
            return True
        return (user_id in self.users) or (chat_id in self.chats)


class WhatsAppAccess:
    """Allowlist dei numeri WhatsApp (WHATSAPP_ALLOWED_SENDERS).

    A differenza di Telegram, vuota significa NESSUNO: il numero collegato può essere personale
    e il bot non deve rispondere ai suoi contatti. "*" autorizza esplicitamente chiunque.
    """

    def __init__(self):
        raw = os.getenv("WHATSAPP_ALLOWED_SENDERS", "")
        self.allow_all = raw.strip() == "*"
        self.senders = set() if self.allow_all else {
            digits for digits in (re.sub(r"\D", "", x) for x in raw.split(",")) if digits
        }
        if not self.configured:
            log.warning("WHATSAPP_ALLOWED_SENDERS vuoto: il bot non risponderà su WhatsApp")

    @property
    def configured(self) -> bool:
        return self.allow_all or bool(self.senders)

    def is_allowed(self, sender: str) -> bool:
        return self.allow_all or sender in self.senders


# ---------------------------------------------------------------------------
# Limite di frequenza
# ---------------------------------------------------------------------------

class RateLimiter:
    """Finestra scorrevole: al massimo `max_messages` per utente ogni `window` secondi,
    e al massimo `max_daily` al giorno."""

    def __init__(self):
        self.max_messages = int(os.getenv("RATE_LIMIT_MESSAGES", "6"))
        self.window = float(os.getenv("RATE_LIMIT_WINDOW", "60"))
        self.max_daily = int(os.getenv("RATE_LIMIT_DAILY", "100"))
        self._recent: dict[int, deque] = defaultdict(deque)
        self._daily: dict[int, tuple[str, int]] = {}

    def check(self, user_id: int) -> str | None:
        """None se consentito, altrimenti il motivo del rifiuto."""
        now = time.monotonic()
        q = self._recent[user_id]
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.max_messages:
            return "troppi messaggi ravvicinati"

        today = time.strftime("%Y-%m-%d")
        day, count = self._daily.get(user_id, (today, 0))
        if day != today:
            count = 0
        if count >= self.max_daily:
            return "limite giornaliero raggiunto"

        q.append(now)
        self._daily[user_id] = (today, count + 1)
        return None


# ---------------------------------------------------------------------------
# Validazione dell'input
# ---------------------------------------------------------------------------

MAX_MESSAGE_CHARS = int(os.getenv("MAX_MESSAGE_CHARS", "1000"))


def sanitize_input(text: str) -> tuple[str | None, str | None]:
    """Normalizza il messaggio dell'utente. Ritorna (testo, None) o (None, motivo_rifiuto)."""
    # Rimuove caratteri di controllo/invisibili (usati per nascondere istruzioni), tiene gli a capo
    text = "".join(
        ch for ch in unicodedata.normalize("NFKC", text)
        if ch in "\n\t" or unicodedata.category(ch)[0] != "C"
    ).strip()
    if not text:
        return None, "messaggio vuoto"
    if len(text) > MAX_MESSAGE_CHARS:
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
    """Ultima barriera prima di Telegram: rimuove segreti e percorsi interni."""

    def __init__(self, project_dir: str):
        self.secrets = [v for k, v in os.environ.items() if _SECRET_ENV.search(k) and v and len(v) >= 8]
        self.paths = sorted({project_dir, os.path.expanduser("~")}, key=len, reverse=True)

    def apply(self, text: str) -> str:
        redacted = False
        for s in self.secrets:
            if s in text:
                text = text.replace(s, "[RIMOSSO]")
                redacted = True
        for p in self.paths:
            if p and p in text:
                text = text.replace(p, "…")
                redacted = True
        if redacted:
            log.warning("OUTPUT FILTER: rimossi segreti/percorsi dalla risposta")
        return text
