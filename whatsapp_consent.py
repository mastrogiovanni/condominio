"""Opt-in e opt-out su WhatsApp (WHATSAPP_OPTIN), comune a Cloud API e Baileys.

Il consenso vale tra una persona e UN amministratore: `sender` qui è "<user_id>:<numero>" (consent_key
in bot_whatsapp.py). Chi scrive STOP a uno studio può continuare a scrivere a un altro.

Il bot risponde soltanto a chi gli scrive (risposte di servizio): per Meta il primo messaggio
dell'utente apre la conversazione, mentre l'opt-in è obbligatorio solo per i messaggi inviati di
iniziativa dell'azienda (template). Modalità:

- "off"       nessun messaggio aggiuntivo;
- "notice"    al primo contatto arriva un'informativa (chi risponde, come smettere), poi la risposta;
- "required"  finché l'utente non scrive ACCETTO i suoi messaggi non entrano in coda (né nel modello):
              riceve solo la richiesta di consenso. Data e ora del consenso restano registrate.

In tutte le modalità chi scrive STOP non riceve più risposte (e i suoi messaggi non vengono
elaborati) finché non scrive AVVIA. Lo stato è in <data dir>/whatsapp-consent.json.
"""
import json
import logging
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone

log = logging.getLogger("condominio.whatsapp")

MODES = ("off", "notice", "required")
STOP_WORDS = {"stop", "basta", "annulla", "disiscrivimi", "cancellami", "unsubscribe"}
START_WORDS = {"avvia", "start", "riattiva"}
ACCEPT_WORDS = {"accetto", "acconsento", "si accetto", "ok accetto"}

DEFAULT_NOTICE = (
    "Ciao! Sei in contatto con l'assistente automatico del condominio: le risposte sono generate da "
    "un sistema di intelligenza artificiale a partire dai documenti del condominio. I messaggi vengono "
    "conservati per gestire la richiesta. Per non ricevere più risposte scrivi STOP."
)
DEFAULT_REQUEST = (
    "Ciao! Sei in contatto con l'assistente automatico del condominio: le risposte sono generate da "
    "un sistema di intelligenza artificiale a partire dai documenti del condominio e i messaggi vengono "
    "conservati per gestire la richiesta. Per continuare rispondi ACCETTO; puoi revocare il consenso "
    "in qualsiasi momento scrivendo STOP."
)
MSG_ACCEPTED = "Grazie, consenso registrato. Ora puoi scrivere la tua domanda."
MSG_STOPPED = "Fatto: non riceverai più risposte da questo numero. Per riattivare l'assistente scrivi AVVIA."
MSG_RESTARTED = "Assistente riattivato: puoi scrivere la tua domanda."


def normalize(text: str | None) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z ]", "", re.sub(r"\s+", " ", text)).strip()


@dataclass
class Decision:
    forward: bool             # il messaggio va in coda al core
    reply: str | None = None  # messaggio da inviare subito, senza passare dal modello


class ConsentStore:
    """Stato per numero: {"status": "notified"|"accepted"|"stopped", "updated": ISO, "accepted_at": ISO}."""

    def __init__(self, path: str):
        self.path = path
        self.data: dict[str, dict] = {}
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except FileNotFoundError:
            pass
        except (OSError, json.JSONDecodeError) as e:
            log.error("Consensi WhatsApp non letti (%s): %s", path, e)

    def get(self, sender: str) -> dict:
        return self.data.get(sender) or {}

    def set(self, sender: str, status: str) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        entry = {**self.get(sender), "status": status, "updated": now}
        if status == "accepted":
            entry.setdefault("accepted_at", now)
        self.data[sender] = entry
        self._save()

    def adopt(self, user_id: int) -> None:
        """Voci senza amministratore (chiave = solo il numero): diventano di `user_id`."""
        old = [k for k in self.data if ":" not in k]
        for k in old:
            self.data.setdefault(f"{user_id}:{k}", self.data[k])
            del self.data[k]
        if old:
            self._save()

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(self.path) or ".", prefix=".consent-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)


class ConsentPolicy:
    def __init__(self, store: ConsentStore, mode: str = "off", notice: str | None = None,
                 request: str | None = None):
        if mode not in MODES:
            log.error("WHATSAPP_OPTIN=%r non valido (%s): uso \"required\"", mode, "|".join(MODES))
            mode = "required"
        self.store = store
        self.mode = mode
        self.notice = notice or DEFAULT_NOTICE
        self.request = request or DEFAULT_REQUEST

    def configure(self, mode: str, notice: str | None = None, request: str | None = None) -> None:
        """Impostazioni dell'admin: valgono dal messaggio successivo."""
        self.mode = mode if mode in MODES else "required"
        self.notice, self.request = notice or DEFAULT_NOTICE, request or DEFAULT_REQUEST

    def stopped(self, sender: str) -> bool:
        return self.store.get(sender).get("status") == "stopped"

    def decide(self, sender: str, text: str | None) -> Decision:
        """Cosa fare di un messaggio di un numero autorizzato."""
        word = normalize(text)
        status = self.store.get(sender).get("status")
        if word in STOP_WORDS:
            if status == "stopped":
                return Decision(False)
            self.store.set(sender, "stopped")
            log.info("WhatsApp: %s ha chiesto di non ricevere più risposte (STOP)", sender)
            return Decision(False, MSG_STOPPED)
        if status == "stopped":
            if word in START_WORDS or (self.mode == "required" and word in ACCEPT_WORDS):
                # Riattivare è un'azione esplicita: in modalità "required" vale come consenso
                self.store.set(sender, "accepted" if self.mode == "required" else "notified")
                return Decision(False, MSG_RESTARTED)
            return Decision(False)
        if self.mode == "required" and status != "accepted":
            if word in ACCEPT_WORDS:
                self.store.set(sender, "accepted")
                log.info("WhatsApp: consenso registrato per %s", sender)
                return Decision(False, MSG_ACCEPTED)
            return Decision(False, self.request)
        if self.mode == "notice" and status is None:
            self.store.set(sender, "notified")
            return Decision(True, self.notice)
        return Decision(True)
