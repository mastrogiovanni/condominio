"""Bozze di e-mail su un server IMAP (Aruba): configurazione, composizione e salvataggio.

La bozza viene salvata con IMAP APPEND nella cartella Bozze, con il flag \\Draft: compare tra le
bozze della webmail e dei client di posta, pronta da rivedere e inviare a mano. Nulla viene inviato.

Ogni bozza ha un Message-ID ricavato dall'id della richiesta: prima di salvarla si cerca nella
cartella Bozze un messaggio con lo stesso Message-ID, così una richiesta riconsegnata dalla coda
(es. dopo un riavvio a metà) non crea un doppione.
"""
import hashlib
import imaplib
import logging
import re
import time
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, parseaddr

from condominio.bus import EmailDraft

log = logging.getLogger("condominio.email")

DEFAULT_DRAFTS = "Drafts"
# Nomi comuni della cartella Bozze, se il server non la indica con l'attributo \Drafts (RFC 6154)
DRAFTS_CANDIDATES = ("Drafts", "INBOX.Drafts", "Bozze", "INBOX.Bozze", "Draft")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class ImapConfig:
    host: str
    port: int
    username: str
    password: str
    sender: str                  # mittente della bozza (From)
    drafts_folder: str = ""      # vuoto: rilevata dal server
    timeout: float = 30

    def __repr__(self) -> str:   # mai la password nei log
        return f"ImapConfig(host={self.host!r}, port={self.port}, username={self.username!r})"


def config_from_settings(get) -> ImapConfig:
    """Casella di un amministratore dalle sue impostazioni; `get("email.host")` ne legge una."""
    missing = [k for k in ("email.host", "email.username", "email.password") if not (get(k) or "").strip()]
    if missing:
        raise ConfigError("mancano: " + ", ".join(missing))
    try:
        port, timeout = int(get("email.port") or 993), float(get("email.timeout") or 30)
    except ValueError:
        raise ConfigError("porta e attesa massima devono essere numeri") from None
    username = get("email.username").strip()
    return ImapConfig(host=get("email.host").strip(), port=port, username=username, password=get("email.password"),
                      sender=(get("email.from") or username).strip(),
                      drafts_folder=(get("email.drafts_folder") or "").strip(), timeout=timeout)


# ---------------------------------------------------------------------------
# Composizione
# ---------------------------------------------------------------------------

def message_id(draft_id: str, sender: str) -> str:
    """Message-ID stabile per una richiesta: serve a riconoscere la bozza già salvata."""
    domain = parseaddr(sender)[1].rpartition("@")[2] or "condominio.local"
    digest = hashlib.sha256(draft_id.encode()).hexdigest()[:32]
    return f"<draft-{digest}@{domain}>"


def build_message(draft: EmailDraft, sender: str) -> EmailMessage:
    msg = EmailMessage()  # policy di default: rifiuta a capo nelle intestazioni
    msg["From"] = sender
    if draft.to:
        msg["To"] = ", ".join(a.strip() for a in draft.to)
    if draft.cc:
        msg["Cc"] = ", ".join(a.strip() for a in draft.cc)
    if draft.bcc:
        msg["Bcc"] = ", ".join(a.strip() for a in draft.bcc)
    msg["Subject"] = draft.subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = message_id(draft.id, sender)
    msg["X-Condominio-Draft-Id"] = draft.id
    msg.set_content(draft.body)
    if draft.html:
        msg.add_alternative(draft.html, subtype="html")
    return msg


# ---------------------------------------------------------------------------
# IMAP
# ---------------------------------------------------------------------------

_LIST_LINE = re.compile(rb'\((?P<flags>[^)]*)\) (?:"(?:[^"\\]|\\.)*"|NIL) (?P<name>.+)$')


def _unquote(name: bytes) -> str:
    name = name.strip()
    if name.startswith(b'"') and name.endswith(b'"'):
        name = re.sub(rb'\\(.)', rb'\1', name[1:-1])
    return name.decode("ascii", "replace")


def _quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def find_drafts_folder(list_lines: list) -> str:
    """Cartella Bozze dalla risposta a LIST: attributo \\Drafts, altrimenti un nome noto."""
    folders = []
    for line in list_lines:
        if not isinstance(line, bytes):
            continue
        m = _LIST_LINE.match(line)
        if not m:
            continue
        name = _unquote(m.group("name"))
        if b"\\drafts" in m.group("flags").lower():
            return name
        folders.append(name)
    by_lower = {f.lower(): f for f in folders}
    for candidate in DRAFTS_CANDIDATES:
        if candidate.lower() in by_lower:
            return by_lower[candidate.lower()]
    return DEFAULT_DRAFTS


class ImapError(Exception):
    pass


class ImapDrafter:
    """Salva bozze su IMAP. Sincrono (imaplib): il servizio lo chiama in un thread."""

    def __init__(self, config: ImapConfig, imap_factory=None):
        self.config = config
        self._factory = imap_factory or (lambda: imaplib.IMAP4_SSL(config.host, config.port,
                                                                   timeout=config.timeout))

    def save(self, draft: EmailDraft) -> tuple[str, bool]:
        """Salva la bozza; ritorna (cartella, già_presente). Solleva ImapError se non riesce."""
        msg = build_message(draft, self.config.sender)
        mid = msg["Message-ID"]
        try:
            imap = self._factory()
        except (OSError, imaplib.IMAP4.error) as e:
            raise ImapError(f"collegamento a {self.config.host}:{self.config.port} non riuscito: {e}") from e
        try:
            self._check(imap.login(self.config.username, self.config.password), "login")
            folder = self.config.drafts_folder or self._detect_folder(imap)
            if self._exists(imap, folder, mid):
                log.info("Bozza %s già presente in %s: non viene duplicata", draft.id, folder)
                return folder, True
            self._check(imap.append(_quote(folder), r"(\Draft \Seen)",
                                    imaplib.Time2Internaldate(time.time()), msg.as_bytes()),
                        f"salvataggio in {folder}")
            log.info("Bozza %s salvata in %s", draft.id, folder)
            return folder, False
        except imaplib.IMAP4.error as e:
            raise ImapError(str(e)) from e
        except OSError as e:
            raise ImapError(f"connessione IMAP interrotta: {e}") from e
        finally:
            try:
                imap.logout()
            except Exception:  # noqa: BLE001 - la bozza è già salvata (o l'errore già sollevato)
                pass

    @staticmethod
    def _check(result, what: str):
        typ, data = result
        if typ != "OK":
            detail = b" ".join(d for d in (data or []) if isinstance(d, bytes)).decode("utf-8", "replace")
            raise ImapError(f"{what}: {typ} {detail}".strip())
        return data

    def _detect_folder(self, imap) -> str:
        data = self._check(imap.list(), "elenco cartelle")
        folder = find_drafts_folder(data or [])
        log.debug("Cartella Bozze rilevata: %s", folder)
        return folder

    def _exists(self, imap, folder: str, mid: str) -> bool:
        self._check(imap.select(_quote(folder), readonly=True), f"apertura di {folder}")
        data = self._check(imap.search(None, "HEADER", "Message-ID", _quote(mid)), "ricerca")
        return bool(data and data[0] and data[0].split())
