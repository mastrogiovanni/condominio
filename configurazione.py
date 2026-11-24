"""Configurazione guidata: interfaccia web che scrive .env (ed email.toml) al primo avvio.

./start.sh la avvia (compose.setup.yaml, solo su http://127.0.0.1:8088/) finché in .env non c'è
SETUP_COMPLETED=true; il pulsante "Termina configurazione" scrive il flag e da quel momento
./start.sh avvia il sistema vero. ./reconfigure.sh rimette il flag a false e la riapre.

Tutte le impostazioni sono descritte in SECTIONS: la pagina (web/configurazione.js) disegna i moduli
da qui e il server convalida e scrive con le stesse regole. I segreti già salvati non tornano mai al
browser: un campo segreto lasciato vuoto conserva il valore salvato.

Sicurezza: la porta è pubblicata solo su 127.0.0.1; in più si accettano solo richieste con Host
locale (niente DNS rebinding da una pagina web qualsiasi) e le scritture solo dalla stessa origine."""
import asyncio
import imaplib
import json
import logging
import os
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import tomllib
from datetime import datetime
from urllib.parse import urlsplit

from aiohttp import ClientSession, ClientTimeout, web
from dotenv import dotenv_values

log = logging.getLogger("condominio.configurazione")

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(PROJECT_DIR, "web")
FLAG = "SETUP_COMPLETED"
TEST_TIMEOUT = 20
# Python dei server MCP (cedhouse_mcp, gestendo_mcp): i test dei connettori usano i loro client
MCP_PYTHON = os.getenv("MCP_PYTHON") or os.path.join(PROJECT_DIR, "mcp", ".venv", "bin", "python")
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

# Chiave del provider LLM per ogni PI_PROVIDER (come pi-ai: env-api-keys.js)
PROVIDER_KEYS = {
    "openrouter": "OPENROUTER_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "google": "GEMINI_API_KEY",
    "mistral": "MISTRAL_API_KEY",
}

# --- Descrizione delle impostazioni ------------------------------------------------------------
# Campo: key, label, type (text|secret|bool|select|number|list|email|url|host|info), help,
# default (valore quando la variabile manca), initial (valore proposto alla prima configurazione),
# required, show_if {campo: valore | [valori]}, options [[valore, etichetta, descrizione]],
# generate (code5|token|password), advanced, pattern + pattern_msg, min/max, placeholder.
# Le chiavi "email.*" vanno in email.toml, non in .env. Le "info" sono solo testo per la pagina.

SECTIONS = [
    {"id": "benvenuto", "group": "", "title": "Panoramica", "kind": "intro",
     "subtitle": "Configurazione guidata dell'Assistente del Condominio"},
    {"id": "generale", "group": "Di base", "title": "Indirizzo e sicurezza",
     "subtitle": "Dove i condomini trovano la chat e come si proteggono i dati.",
     "fields": [
         {"key": "PUBLIC_HOST", "label": "Nome di dominio della chat", "type": "host", "required": True,
          "placeholder": "condominio.example.org",
          "help": "Il nome con cui i condomini raggiungono la chat (https://…/). Il DNS deve puntare all'IP "
                  "pubblico di questo computer e il router deve inoltrargli le porte 80 e 443."},
         {"key": "ACME_EMAIL", "label": "E-mail per il certificato HTTPS", "type": "email", "required": True,
          "placeholder": "amministratore@example.org",
          "help": "Let's Encrypt la usa solo per gli avvisi sul certificato."},
         {"key": "POSTGRES_PASSWORD", "label": "Password del database", "type": "secret", "generate": "password",
          "initial_generate": True,
          "help": "Il database non è raggiungibile da fuori: basta un valore casuale. Vale solo alla PRIMA "
                  "creazione del database; vuota = password predefinita."},
         {"key": "DASHBOARD_PORT", "label": "Porta dell'amministrazione", "type": "number", "min": 1024,
          "max": 65535, "placeholder": "8088", "advanced": True,
          "help": "Porta di questa pagina e dell'interfaccia di amministrazione, solo su 127.0.0.1."},
     ]},
    {"id": "modello", "group": "Di base", "title": "Modello AI", "test": "llm",
     "subtitle": "Il modello linguistico che scrive le risposte ai condomini.",
     "fields": [
         {"key": "PI_PROVIDER", "label": "Fornitore", "type": "select", "display": "cards", "default": "openrouter",
          "options": [
              ["openrouter", "OpenRouter", "Consigliato: molti modelli con una sola chiave; il sistema accetta "
                                           "solo endpoint che non conservano i messaggi (ZDR)."],
              ["anthropic", "Anthropic", "Modelli Claude, chiave da console.anthropic.com."],
              ["openai", "OpenAI", "Chiave da platform.openai.com."],
              ["google", "Google Gemini", "Chiave da aistudio.google.com."],
              ["mistral", "Mistral", "Chiave da console.mistral.ai."],
          ]},
         {"key": "OPENROUTER_API_KEY", "label": "Chiave API OpenRouter", "type": "secret", "required": True,
          "show_if": {"PI_PROVIDER": "openrouter"}, "placeholder": "sk-or-v1-…",
          "help": "Si crea su https://openrouter.ai/keys. Conviene impostare un limite di spesa sulla chiave."},
         {"key": "ANTHROPIC_API_KEY", "label": "Chiave API Anthropic", "type": "secret", "required": True,
          "show_if": {"PI_PROVIDER": "anthropic"}, "placeholder": "sk-ant-…"},
         {"key": "OPENAI_API_KEY", "label": "Chiave API OpenAI", "type": "secret", "required": True,
          "show_if": {"PI_PROVIDER": "openai"}, "placeholder": "sk-…"},
         {"key": "GEMINI_API_KEY", "label": "Chiave API Gemini", "type": "secret", "required": True,
          "show_if": {"PI_PROVIDER": "google"}},
         {"key": "MISTRAL_API_KEY", "label": "Chiave API Mistral", "type": "secret", "required": True,
          "show_if": {"PI_PROVIDER": "mistral"}},
         {"key": "PI_MODEL", "label": "Modello", "type": "text", "required": True,
          "default": "openrouter/google/gemini-3.1-flash-lite",
          "suggestions": {"openrouter": ["openrouter/google/gemini-3.1-flash-lite", "openrouter/anthropic/claude-haiku-5.5",
                                         "openrouter/openai/gpt-5-mini"],
                          "anthropic": ["claude-haiku-5-5", "claude-sonnet-5-5"],
                          "openai": ["gpt-5-mini"], "google": ["gemini-3.1-flash-lite"],
                          "mistral": ["mistral-medium-latest"]},
          "help": "Nome del modello come lo vuole Pi. Un modello veloce ed economico basta per rispondere sui "
                  "documenti del condominio."},
     ]},
    {"id": "web", "group": "Canali", "title": "Chat web", "toggle": "WEBCHAT_ENABLED",
     "subtitle": "App installabile sul telefono, in stile WhatsApp: l'unica pagina pubblicata su internet.",
     "fields": [
         {"key": "WEBCHAT_ENABLED", "type": "bool", "default": True, "label": "Chat web attiva"},
         {"key": "web.url", "type": "info", "label": "Indirizzo per i condomini", "template": "https://{PUBLIC_HOST}/"},
         {"key": "WEBCHAT_ACCESS_CODE", "label": "Codice d'accesso", "type": "text", "generate": "code5",
          "pattern": r"^[A-Z0-9]{5}$", "pattern_msg": "5 caratteri tra A-Z e 0-9, es. K7P2Q", "upper": True,
          "placeholder": "K7P2Q",
          "help": "Uguale per tutti i condomini, da comunicare con l'avviso in bacheca. Vuoto = chiunque "
                  "raggiunga l'indirizzo può scrivere (e consumare il modello). Cambiarlo disconnette tutti."},
         {"key": "WEBCHAT_SECRET", "label": "Chiave di firma dei cookie", "type": "secret", "generate": "token",
          "advanced": True, "help": "Vuota = generata da sola al primo avvio e conservata nel volume dei dati."},
     ]},
    {"id": "telegram", "group": "Canali", "title": "Telegram", "toggle": "TELEGRAM_ENABLED", "test": "telegram",
     "subtitle": "Un bot Telegram che risponde ai condomini.",
     "fields": [
         {"key": "TELEGRAM_ENABLED", "type": "bool", "default": True, "initial": False, "label": "Telegram attivo"},
         {"key": "BOT_API_KEY", "label": "Token del bot", "type": "secret", "required": True,
          "pattern": r"^\d{5,}:[A-Za-z0-9_-]{30,}$", "pattern_msg": "Formato atteso: 123456789:AA… (da @BotFather)",
          "placeholder": "123456789:AA…",
          "help": "Su Telegram scrivi a @BotFather, comando /newbot, e incolla qui il token che ti dà."},
         {"key": "ALLOWED_USER_IDS", "label": "Utenti autorizzati", "type": "list", "item": "int",
          "placeholder": "11111111, 22222222",
          "help": "ID numerici separati da virgola (li mostra @userinfobot). Vuoto = risponde a chiunque scriva al bot."},
         {"key": "ALLOWED_CHAT_IDS", "label": "Gruppi autorizzati", "type": "list", "item": "int", "advanced": True,
          "placeholder": "-1001234567890", "help": "ID delle chat di gruppo, separati da virgola. Vuoto = tutte."},
     ]},
    {"id": "whatsapp", "group": "Canali", "title": "WhatsApp", "toggle": "WHATSAPP_ENABLED", "test": "whatsapp",
     "test_if": {"WHATSAPP_PROVIDER": "cloud"},
     "subtitle": "Il numero WhatsApp del condominio. Guida completa: docs/WHATSAPP.md.",
     "fields": [
         {"key": "WHATSAPP_ENABLED", "type": "bool", "default": True, "initial": False, "label": "WhatsApp attivo"},
         {"key": "WHATSAPP_PROVIDER", "label": "Collegamento", "type": "select", "display": "cards",
          "default": "baileys", "initial": "cloud",
          "options": [
              ["cloud", "WhatsApp Business Platform", "Consigliato: Cloud API ufficiale di Meta. Serve un'app su "
                                                      "developers.facebook.com con il numero registrato."],
              ["baileys", "Collegamento con QR", "Non ufficiale: si inquadra un QR come per WhatsApp Web. "
                                                 "WhatsApp può sospendere il numero."],
          ]},
         {"key": "WHATSAPP_ALLOWED_SENDERS", "label": "Numeri a cui rispondere", "type": "list", "item": "phone",
          "placeholder": "393331234567, 393387654321",
          "help": "Con il prefisso internazionale, senza + né spazi, separati da virgola. Vuoto = non risponde a "
                  "nessuno; * = a chiunque scriva (costi del modello inclusi)."},
         {"key": "WHATSAPP_ACCESS_TOKEN", "label": "Token d'accesso permanente", "type": "secret", "required": True,
          "show_if": {"WHATSAPP_PROVIDER": "cloud"},
          "help": "Token di un utente di sistema con il permesso whatsapp_business_messaging "
                  "(Business Manager → Utenti di sistema)."},
         {"key": "WHATSAPP_PHONE_NUMBER_ID", "label": "Phone number ID", "type": "text", "required": True,
          "show_if": {"WHATSAPP_PROVIDER": "cloud"}, "pattern": r"^\d{6,20}$",
          "pattern_msg": "Solo cifre: è l'ID del numero, non il numero di telefono",
          "help": "Nel portale Meta: WhatsApp → Configurazione API. Non è il numero di telefono."},
         {"key": "WHATSAPP_APP_SECRET", "label": "App Secret", "type": "secret", "required": True,
          "show_if": {"WHATSAPP_PROVIDER": "cloud"}, "pattern": r"^[0-9a-fA-F]{32}$",
          "pattern_msg": "32 caratteri esadecimali",
          "help": "Impostazioni app → Di base. Serve a verificare che i messaggi arrivino davvero da Meta."},
         {"key": "WHATSAPP_VERIFY_TOKEN", "label": "Verify token del webhook", "type": "text", "required": True,
          "show_if": {"WHATSAPP_PROVIDER": "cloud"}, "generate": "token",
          "help": "Una stringa casuale a tua scelta: genera e poi copiala nel portale Meta insieme all'URL qui sotto."},
         {"key": "whatsapp.webhook", "type": "info", "label": "URL del webhook (da inserire nel portale Meta)",
          "template": "https://{PUBLIC_HOST}/whatsapp/webhook", "show_if": {"WHATSAPP_PROVIDER": "cloud"}},
         {"key": "whatsapp.qr", "type": "info", "label": "Dopo l'avvio",
          "text": "Collega il numero inquadrando il QR nella pagina WhatsApp dell'amministrazione: "
                  "http://127.0.0.1:{DASHBOARD_PORT}/whatsapp",
          "show_if": {"WHATSAPP_PROVIDER": "baileys"}},
         {"key": "WHATSAPP_OPTIN", "label": "Consenso al primo contatto", "type": "select", "default": "off",
          "initial": "notice",
          "options": [["off", "Nessun messaggio", ""], ["notice", "Informativa al primo messaggio", ""],
                      ["required", "Serve rispondere ACCETTO", ""]],
          "help": "STOP e AVVIA funzionano sempre, qualunque sia la scelta."},
         {"key": "WHATSAPP_OPTIN_NOTICE", "label": "Testo dell'informativa", "type": "text", "advanced": True,
          "show_if": {"WHATSAPP_OPTIN": "notice"}, "help": "Vuoto = testo predefinito."},
         {"key": "WHATSAPP_OPTIN_REQUEST", "label": "Testo della richiesta di consenso", "type": "text",
          "advanced": True, "show_if": {"WHATSAPP_OPTIN": "required"}, "help": "Vuoto = testo predefinito."},
         {"key": "WHATSAPP_TYPING_INDICATOR", "label": "Spunte blu e \"sta scrivendo\"", "type": "bool",
          "default": True, "advanced": True, "show_if": {"WHATSAPP_PROVIDER": "cloud"}},
         {"key": "WHATSAPP_API_VERSION", "label": "Versione Graph API", "type": "text", "advanced": True,
          "placeholder": "v24.0", "pattern": r"^v\d+\.\d+$", "pattern_msg": "Formato vNN.N, es. v24.0",
          "show_if": {"WHATSAPP_PROVIDER": "cloud"}},
     ]},
    {"id": "cedhouse", "group": "Connettori", "title": "CedHouse", "toggle": "CEDHOUSE_ENABLED", "test": "cedhouse",
     "subtitle": "Portale dell'amministrazione: rate, versamenti e documenti personali del condomino.",
     "intro": "Con le credenziali dello studio il bot risponde anche sui dati personali: il condomino scrive nome, "
              "cognome e condominio, e da quel momento la chat vede solo i suoi dati.",
     "fields": [
         {"key": "CEDHOUSE_ENABLED", "type": "bool", "default": True, "initial": False, "label": "CedHouse attivo"},
         {"key": "CEDHOUSE_BASE_URL", "label": "Indirizzo del portale", "type": "url", "required": True,
          "default": "https://studiodistefano.cedhousesuite.it", "placeholder": "https://studio.cedhousesuite.it",
          "help": "Ogni studio ha il suo sottodominio di cedhousesuite.it."},
         {"key": "CEDHOUSE_USERNAME", "label": "Nome utente", "type": "text"},
         {"key": "CEDHOUSE_PASSWORD", "label": "Password", "type": "secret"},
         {"key": "CEDHOUSE_PHPSESSID", "label": "Cookie PHPSESSID", "type": "secret", "advanced": True,
          "help": "In alternativa a utente e password: cookie di una sessione aperta nel browser (scade)."},
     ]},
    {"id": "gestendo", "group": "Connettori", "title": "Gestendo", "toggle": "GESTENDO_ENABLED", "test": "gestendo",
     "subtitle": "Segnalazione dei guasti alla ditta di manutenzione (app.gestendo.it).",
     "intro": "Attenzione: il bot crea interventi REALI presso la ditta, dopo un riepilogo confermato dal condomino, "
              "e ne riferisce lo stato.",
     "fields": [
         {"key": "GESTENDO_ENABLED", "type": "bool", "default": False, "label": "Gestendo attivo"},
         {"key": "GESTENDO_USERNAME", "label": "Nome utente", "type": "text", "required": True},
         {"key": "GESTENDO_PASSWORD", "label": "Password", "type": "secret", "required": True},
         {"key": "GESTENDO_AMMINISTRATORE", "label": "Amministratore", "type": "text", "placeholder": "DI STEFANO M.",
          "help": "Valore del campo AMMINISTRATORE dei nuovi interventi."},
         {"key": "GESTENDO_MAX_SEGNALAZIONI_GIORNO", "label": "Segnalazioni al giorno per chat", "type": "number",
          "min": 1, "max": 100, "placeholder": "3", "advanced": True},
         {"key": "GESTENDO_BASE_URL", "label": "Indirizzo di Gestendo", "type": "url", "advanced": True,
          "placeholder": "https://app.gestendo.it"},
     ]},
    {"id": "email", "group": "Connettori", "title": "Bozze e-mail", "toggle": "EMAIL_ENABLED", "test": "email",
     "subtitle": "Casella IMAP dello studio (es. Aruba) in cui il bot prepara le bozze.",
     "intro": "Il bot non invia nulla: quando un condomino chiede i propri dati del portale CedHouse, prepara "
              "l'e-mail nella cartella Bozze, da controllare e spedire a mano. Le credenziali vanno in email.toml.",
     "fields": [
         {"key": "EMAIL_ENABLED", "type": "bool", "default": False, "label": "Bozze e-mail attive"},
         {"key": "email.host", "label": "Server IMAP", "type": "host", "required": True, "default": "imaps.aruba.it",
          "help": "Aruba: imaps.aruba.it (posta ordinaria) o imaps.pec.aruba.it (PEC)."},
         {"key": "email.port", "label": "Porta (SSL/TLS)", "type": "number", "default": "993", "min": 1, "max": 65535,
          "required": True},
         {"key": "email.username", "label": "Indirizzo della casella", "type": "email", "required": True,
          "placeholder": "nome@dominio.it"},
         {"key": "email.password", "label": "Password", "type": "secret", "required": True},
         {"key": "email.from", "label": "Mittente delle bozze", "type": "text",
          "placeholder": "Condominio <nome@dominio.it>", "help": "Vuoto = l'indirizzo della casella."},
         {"key": "email.drafts_folder", "label": "Cartella delle bozze", "type": "text", "advanced": True,
          "help": "Vuoto = rilevata dal server (Drafts, Bozze…)."},
         {"key": "email.timeout", "label": "Attesa massima (secondi)", "type": "number", "default": "30", "min": 1,
          "max": 600, "advanced": True},
     ]},
    {"id": "avanzate", "group": "Altro", "title": "Limiti e log",
     "subtitle": "Valori predefiniti adatti a quasi tutti: cambiali solo se serve.",
     "fields": [
         {"key": "RATE_LIMIT_MESSAGES", "label": "Messaggi per finestra", "type": "number", "min": 1, "max": 1000,
          "placeholder": "6", "help": "Quanti messaggi può mandare un utente nella finestra qui sotto."},
         {"key": "RATE_LIMIT_WINDOW", "label": "Finestra (secondi)", "type": "number", "min": 1, "max": 86400,
          "placeholder": "60"},
         {"key": "RATE_LIMIT_DAILY", "label": "Messaggi al giorno per utente", "type": "number", "min": 1,
          "max": 100000, "placeholder": "100"},
         {"key": "MAX_MESSAGE_CHARS", "label": "Lunghezza massima di un messaggio", "type": "number", "min": 50,
          "max": 20000, "placeholder": "1000"},
         {"key": "PI_TIMEOUT", "label": "Tempo massimo per una risposta (secondi)", "type": "number", "min": 10,
          "max": 3600, "placeholder": "300"},
         {"key": "LOG_LEVEL", "label": "Dettaglio dei log", "type": "select", "default": "INFO",
          "options": [["DEBUG", "DEBUG", ""], ["INFO", "INFO", ""], ["WARNING", "WARNING", ""], ["ERROR", "ERROR", ""]]},
     ]},
    {"id": "riepilogo", "group": "", "title": "Riepilogo", "kind": "summary",
     "subtitle": "Controlla e termina la configurazione."},
]

FIELDS = {f["key"]: f for s in SECTIONS for f in s.get("fields", [])}
SECTION_OF = {f["key"]: s for s in SECTIONS for f in s.get("fields", [])}
VALUE_FIELDS = [f for f in FIELDS.values() if f["type"] != "info"]
ENV_FIELDS = [f for f in VALUE_FIELDS if not f["key"].startswith("email.")]
SECRET_KEYS = {f["key"] for f in VALUE_FIELDS if f["type"] == "secret"}
# Scritte dalla configurazione insieme ai campi (derivate dalle scelte): non vanno tra le "altre"
DERIVED_KEYS = {FLAG, "COMPOSE_PROFILES", "EMAIL_DRAFTS_ENABLED", "PI_ENV_PASSTHROUGH"}

_HOST_RE = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SAFE_VALUE = re.compile(r"^[A-Za-z0-9_./:@,+*=-]*$")


def _bool(value, default: bool) -> bool:
    v = str(value if value is not None else "").strip().lower()
    if not v:
        return default
    return v not in ("0", "false", "no", "off")


# --- Lettura e scrittura dei file --------------------------------------------------------------

class Store:
    """.env ed email.toml nella cartella `config_dir` (in Docker la cartella del progetto montata)."""

    def __init__(self, config_dir: str):
        self.dir = config_dir
        self.env_path = os.path.join(config_dir, ".env")
        self.email_path = os.path.join(config_dir, "email.toml")

    def read_env(self) -> dict[str, str]:
        if not os.path.isfile(self.env_path):
            return {}
        return {k: (v or "") for k, v in dotenv_values(self.env_path).items()}

    def read_email(self) -> dict:
        try:
            with open(self.email_path, "rb") as f:
                return tomllib.load(f)
        except (OSError, tomllib.TOMLDecodeError):
            return {}

    def first_run(self) -> bool:
        return not os.path.isfile(self.env_path)

    def completed(self) -> bool:
        return _bool(self.read_env().get(FLAG), False)

    def load(self) -> dict[str, str]:
        """Valori di tutti i campi, come stringhe ("true"/"false" per i booleani)."""
        env, first = self.read_env(), self.first_run()
        email = self.read_email()
        imap, draft = email.get("imap") or {}, email.get("draft") or {}
        email_values = {"email.host": imap.get("host"), "email.port": imap.get("port"),
                        "email.username": imap.get("username"), "email.password": imap.get("password"),
                        "email.drafts_folder": imap.get("drafts_folder"), "email.timeout": imap.get("timeout"),
                        "email.from": draft.get("from")}
        values = {}
        for f in VALUE_FIELDS:
            key = f["key"]
            raw = email_values.get(key) if key.startswith("email.") else env.get(key)
            if f["type"] == "bool":
                default = f.get("initial", f.get("default")) if first else f.get("default")
                values[key] = "true" if _bool(raw, bool(default)) else "false"
            elif raw not in (None, ""):
                values[key] = str(raw)
            else:
                default = f.get("initial", f.get("default")) if first else f.get("default")
                values[key] = "" if default is None else str(default)
        # Il servizio e-mail parte solo con il profilo "email" di compose
        if not first:
            profiles = [p.strip() for p in env.get("COMPOSE_PROFILES", "").split(",")]
            values["EMAIL_ENABLED"] = "true" if ("email" in profiles and _bool(env.get("EMAIL_ENABLED"), True)) else "false"
        return values

    def others(self) -> dict[str, str]:
        """Variabili di .env che la configurazione non gestisce: si conservano così come sono."""
        return {k: v for k, v in self.read_env().items() if k not in FIELDS and k not in DERIVED_KEYS}

    def save(self, values: dict[str, str], completed: bool) -> None:
        env = self.read_env()
        text = render_env(values, completed, self.others(), env)
        if os.path.isfile(self.env_path):
            with open(self.env_path, encoding="utf-8") as f:
                _write_private(self.env_path + ".bak", f.read())
        _write_private(self.env_path, text)
        if _bool(values.get("EMAIL_ENABLED"), False) or os.path.isfile(self.email_path):
            _write_private(self.email_path, render_email_toml(values))


def _write_private(path: str, text: str) -> None:
    """Scrittura atomica con permessi 600 (i file contengono segreti)."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-" + os.path.basename(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def env_quote(value: str) -> str:
    """Valore per .env letto allo stesso modo da docker compose e da python-dotenv.

    Tra apici singoli il testo è letterale per entrambi (niente $VAR né escape); tra doppi apici
    servono gli escape, e "\\$" si legge in modo diverso: per questo convalida rifiuta ' insieme a $."""
    if "\n" in value or "\r" in value:
        raise ValueError("a capo non ammesso")
    if _SAFE_VALUE.match(value):
        return value
    if "'" not in value:
        return f"'{value}'"
    if "$" in value:
        raise ValueError("' e $ insieme non sono ammessi")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_env(values: dict[str, str], completed: bool, others: dict[str, str] | None = None,
               previous: dict[str, str] | None = None) -> str:
    previous = previous or {}
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    out = [
        "# Configurazione dell'Assistente del Condominio.",
        f"# Scritta dalla configurazione guidata il {now}: per cambiarla ./reconfigure.sh, oppure modificare",
        "# a mano e poi ./restart.sh. Contiene segreti: resta fuori da git (permessi 600).",
        "# Elenco completo delle variabili: docs/SICUREZZA.md e .env.example.",
        "",
        "# true = ./start.sh avvia il sistema; false = avvia la configurazione guidata (http://127.0.0.1:8088/)",
        f"{FLAG}={'true' if completed else 'false'}",
    ]

    def line(key: str, value: str, label: str = "") -> None:
        if label:
            out.append(f"# {label}")
        out.append(f"{key}={env_quote(value)}" if value != "" else f"# {key}=")

    for s in SECTIONS:
        fields = [f for f in s.get("fields", []) if f in ENV_FIELDS]
        if not fields:
            continue
        out += ["", f"# --- {s['title']} ---"]
        for f in fields:
            line(f["key"], values.get(f["key"], ""), f.get("label", ""))
        if s["id"] == "modello":
            # Variabili consegnate a Pi: la chiave del fornitore scelto più quelle aggiunte a mano
            key_var = PROVIDER_KEYS.get(values.get("PI_PROVIDER", ""))
            extra = [v.strip() for v in previous.get("PI_ENV_PASSTHROUGH", "").split(",")
                     if v.strip() and v.strip() not in PROVIDER_KEYS.values()]
            line("PI_ENV_PASSTHROUGH", ",".join(([key_var] if key_var else []) + extra),
                 "Variabili consegnate a Pi (la chiave del fornitore scelto)")
        if s["id"] == "email":
            email_on = _bool(values.get("EMAIL_ENABLED"), False)
            profiles = [p.strip() for p in previous.get("COMPOSE_PROFILES", "").split(",") if p.strip() and p.strip() != "email"]
            line("COMPOSE_PROFILES", ",".join(profiles + (["email"] if email_on else [])),
                 "Servizi facoltativi di compose: \"email\" avvia il servizio delle bozze (credenziali in email.toml)")
            line("EMAIL_DRAFTS_ENABLED", "true" if email_on else "false",
                 "Il bot può preparare bozze di e-mail con i dati del portale")
    if others:
        out += ["", "# --- Altre impostazioni (aggiunte a mano, conservate dalla configurazione guidata) ---"]
        for k, v in others.items():
            try:
                out.append(f"{k}={env_quote(v)}")
            except ValueError:
                log.warning("Variabile %s non riscritta: valore non rappresentabile", k)
    return "\n".join(out) + "\n"


def render_email_toml(values: dict[str, str]) -> str:
    def s(key: str) -> str:
        return json.dumps(values.get(key, "") or "", ensure_ascii=False)

    def n(key: str, default: int) -> int:
        try:
            return int(values.get(key) or default)
        except ValueError:
            return default

    return "\n".join([
        "# Servizio e-mail (bot_email.py): scritto dalla configurazione guidata. Contiene la password:",
        "# resta fuori da git e dalle immagini Docker (compose.yaml lo monta come secret).",
        "",
        "[imap]",
        f"host = {s('email.host')}",
        f"port = {n('email.port', 993)}",
        f"username = {s('email.username')}",
        f"password = {s('email.password')}",
        f"drafts_folder = {s('email.drafts_folder')}",
        f"timeout = {n('email.timeout', 30)}",
        "",
        "[draft]",
        f"from = {s('email.from')}",
        "",
    ])


# --- Convalida ---------------------------------------------------------------------------------

def section_enabled(section: dict, values: dict) -> bool:
    toggle = section.get("toggle")
    return True if not toggle else _bool(values.get(toggle), False)


def _matches(cond: dict | None, values: dict) -> bool:
    for k, want in (cond or {}).items():
        wants = want if isinstance(want, list) else [want]
        if values.get(k, "") not in wants:
            return False
    return True


def visible(field: dict, values: dict) -> bool:
    if field["key"] == SECTION_OF[field["key"]].get("toggle"):
        return True
    return section_enabled(SECTION_OF[field["key"]], values) and _matches(field.get("show_if"), values)


def field_error(f: dict, value: str) -> str | None:
    """Errore di formato di un valore non vuoto (None se va bene)."""
    t = f["type"]
    try:
        env_quote(value)
    except ValueError as exc:
        return f"Carattere non ammesso ({exc})"
    if f.get("pattern") and not re.match(f["pattern"], value):
        return f.get("pattern_msg") or "Formato non valido"
    if t == "host" and not _HOST_RE.match(value):
        return "Nome di dominio non valido (es. condominio.example.org, senza https://)"
    if t == "email" and not _EMAIL_RE.match(value):
        return "Indirizzo e-mail non valido"
    if t == "url":
        u = urlsplit(value)
        if u.scheme != "https" or not u.hostname:
            return "Indirizzo non valido: deve iniziare con https://"
    if t == "number":
        if not re.fullmatch(r"\d+", value):
            return "Serve un numero intero"
        if not f.get("min", 0) <= int(value) <= f.get("max", 10 ** 9):
            return f"Valore tra {f.get('min', 0)} e {f.get('max')}"
    if t == "select" and value not in [o[0] for o in f["options"]]:
        return "Scelta non valida"
    if t == "list":
        items = [i.strip() for i in value.split(",") if i.strip()]
        if f.get("item") == "int" and not all(re.fullmatch(r"-?\d+", i) for i in items):
            return "Solo numeri separati da virgola"
        if f.get("item") == "phone" and items != ["*"] and not all(re.fullmatch(r"\d{6,15}", i) for i in items):
            return "Numeri con prefisso, senza + né spazi (es. 393331234567), separati da virgola; oppure *"
    return None


def validate(values: dict[str, str]) -> dict:
    """Errori per campo, avvisi e stato di ogni sezione (ok, warn, err, off)."""
    errors: dict[str, str] = {}
    warnings: dict[str, list[str]] = {}

    def warn(section: str, msg: str) -> None:
        warnings.setdefault(section, []).append(msg)

    for f in VALUE_FIELDS:
        key = f["key"]
        value = (values.get(key) or "").strip()
        if not visible(f, values):
            continue
        if not value:
            if f.get("required"):
                errors[key] = "Obbligatorio"
            continue
        err = field_error(f, value)
        if err:
            errors[key] = err

    on = lambda k: _bool(values.get(k), False)  # noqa: E731
    if on("CEDHOUSE_ENABLED") and not values.get("CEDHOUSE_PHPSESSID") and not (
            values.get("CEDHOUSE_USERNAME") and values.get("CEDHOUSE_PASSWORD")):
        for k in ("CEDHOUSE_USERNAME", "CEDHOUSE_PASSWORD"):
            errors.setdefault(k, "Servono nome utente e password (oppure il cookie PHPSESSID)")
    if not any(on(k) for k in ("WEBCHAT_ENABLED", "TELEGRAM_ENABLED", "WHATSAPP_ENABLED")):
        warn("riepilogo", "Nessun canale attivo: i condomini non avranno modo di scrivere al bot.")
    if on("WEBCHAT_ENABLED") and not values.get("WEBCHAT_ACCESS_CODE"):
        warn("web", "Senza codice d'accesso chiunque trovi l'indirizzo può usare la chat (e consumare il modello).")
    if on("TELEGRAM_ENABLED") and not values.get("ALLOWED_USER_IDS") and not values.get("ALLOWED_CHAT_IDS"):
        warn("telegram", "Nessun utente autorizzato: il bot risponderà a chiunque lo trovi su Telegram.")
    if on("WHATSAPP_ENABLED"):
        senders = (values.get("WHATSAPP_ALLOWED_SENDERS") or "").strip()
        if not senders:
            warn("whatsapp", "Nessun numero autorizzato: il bot non risponderà a nessuno finché non ne aggiungi.")
        elif senders == "*":
            warn("whatsapp", "Il bot risponderà a chiunque scriva al numero: valuta un limite di spesa sul modello.")
        if values.get("WHATSAPP_PROVIDER") == "baileys":
            warn("whatsapp", "Il collegamento con QR non è ufficiale: WhatsApp può sospendere il numero.")
    if on("GESTENDO_ENABLED"):
        warn("gestendo", "Il bot creerà interventi reali presso la ditta di manutenzione.")
    if on("EMAIL_ENABLED") and not on("CEDHOUSE_ENABLED"):
        warn("email", "Le bozze servono solo per i dati personali di CedHouse, che è spento.")
    if not values.get("POSTGRES_PASSWORD"):
        warn("generale", "Database con la password predefinita: meglio generarne una prima del primo avvio.")

    status = {}
    for s in SECTIONS:
        if s.get("kind"):
            continue
        keys = {f["key"] for f in s.get("fields", [])}
        if not section_enabled(s, values):
            status[s["id"]] = "off"
        elif keys & errors.keys():
            status[s["id"]] = "err"
        elif warnings.get(s["id"]):
            status[s["id"]] = "warn"
        else:
            status[s["id"]] = "ok"
    return {"errors": errors, "warnings": warnings, "status": status}


def merge(stored: dict[str, str], incoming: dict, clear: list | None = None) -> dict[str, str]:
    """Valori inviati dalla pagina sopra quelli salvati. Un segreto vuoto conserva il valore salvato;
    per cancellarlo la pagina lo mette in `clear`."""
    values = dict(stored)
    clear = set(clear or [])
    for f in VALUE_FIELDS:
        key = f["key"]
        if key in clear:
            values[key] = ""
            continue
        if key not in incoming:
            continue
        v = incoming[key]
        if isinstance(v, bool):
            v = "true" if v else "false"
        v = "" if v is None else str(v).strip()
        if f.get("upper"):
            v = v.upper()
        if f["type"] == "list":
            v = ",".join(i.strip() for i in v.split(",") if i.strip())
        if f["type"] == "secret" and not v:
            continue
        values[key] = v
    return values


# --- Prove di collegamento ---------------------------------------------------------------------

class TestFailed(Exception):
    pass


async def _get_json(url: str, headers: dict | None = None) -> tuple[int, dict]:
    async with ClientSession(timeout=ClientTimeout(total=TEST_TIMEOUT)) as http:
        async with http.get(url, headers=headers or {}) as r:
            try:
                data = await r.json(content_type=None)
            except (json.JSONDecodeError, ValueError):
                data = {}
            return r.status, data if isinstance(data, dict) else {"data": data}


async def test_llm(v: dict) -> str:
    provider = v.get("PI_PROVIDER")
    key = v.get(PROVIDER_KEYS.get(provider, ""), "")
    if not key:
        raise TestFailed("Manca la chiave API.")
    if provider == "openrouter":
        status, data = await _get_json("https://openrouter.ai/api/v1/key", {"Authorization": f"Bearer {key}"})
        if status != 200:
            raise TestFailed("OpenRouter ha rifiutato la chiave." if status in (401, 403) else f"OpenRouter ha risposto {status}.")
        info = data.get("data") or {}
        limit = info.get("limit")
        msg = "Chiave valida" + (f", limite di spesa {limit} $" if limit else ", senza limite di spesa")
        model = (v.get("PI_MODEL") or "").removeprefix("openrouter/")
        status, models = await _get_json("https://openrouter.ai/api/v1/models")
        if status == 200 and model:
            ids = {m.get("id") for m in models.get("data") or [] if isinstance(m, dict)}
            msg += ". Modello trovato." if model in ids else f". Attenzione: il modello «{model}» non risulta su OpenRouter."
        return msg
    urls = {
        "anthropic": ("https://api.anthropic.com/v1/models", {"x-api-key": key, "anthropic-version": "2023-06-01"}),
        "openai": ("https://api.openai.com/v1/models", {"Authorization": f"Bearer {key}"}),
        "google": ("https://generativelanguage.googleapis.com/v1beta/models", {"x-goog-api-key": key}),
        "mistral": ("https://api.mistral.ai/v1/models", {"Authorization": f"Bearer {key}"}),
    }
    if provider not in urls:
        raise TestFailed("Prova non disponibile per questo fornitore.")
    status, _ = await _get_json(*urls[provider])
    if status != 200:
        raise TestFailed("La chiave è stata rifiutata." if status in (400, 401, 403) else f"Il fornitore ha risposto {status}.")
    return "Chiave valida."


async def test_telegram(v: dict) -> str:
    token = v.get("BOT_API_KEY", "")
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token):
        raise TestFailed("Token mancante o non valido.")
    status, data = await _get_json(f"https://api.telegram.org/bot{token}/getMe")
    if status != 200 or not data.get("ok"):
        raise TestFailed("Telegram ha rifiutato il token." if status in (401, 404) else f"Telegram ha risposto {status}.")
    bot = data.get("result") or {}
    return f"Collegato al bot @{bot.get('username')} ({bot.get('first_name')})."


async def test_whatsapp(v: dict) -> str:
    if v.get("WHATSAPP_PROVIDER") != "cloud":
        raise TestFailed("La prova vale solo per la WhatsApp Business Platform: con il QR il collegamento si fa dopo l'avvio.")
    token, pid = v.get("WHATSAPP_ACCESS_TOKEN", ""), v.get("WHATSAPP_PHONE_NUMBER_ID", "")
    if not token or not re.fullmatch(r"\d+", pid):
        raise TestFailed("Servono il token d'accesso e il Phone number ID.")
    version = v.get("WHATSAPP_API_VERSION") or "v24.0"
    status, data = await _get_json(
        f"https://graph.facebook.com/{version}/{pid}?fields=display_phone_number,verified_name,quality_rating",
        {"Authorization": f"Bearer {token}"})
    if status != 200:
        err = (data.get("error") or {}).get("message") or f"Meta ha risposto {status}"
        raise TestFailed(f"{err}.")
    return f"Numero {data.get('display_phone_number')} «{data.get('verified_name')}» (qualità: {data.get('quality_rating', 'n.d.')})."


# Eseguito con il Python dei server MCP; credenziali dall'ambiente, risultato in JSON su stdout
_CONNECTOR_TEST = r"""
import asyncio, json, os, sys
async def main(kind):
    if kind == "cedhouse":
        from cedhouse_mcp.client import CedHouseClient as C
        c = C(session_id=os.environ.get("CEDHOUSE_PHPSESSID") or None, username=os.environ.get("CEDHOUSE_USERNAME") or None,
              password=os.environ.get("CEDHOUSE_PASSWORD") or None, base_url=os.environ["CEDHOUSE_BASE_URL"], timeout=20)
        try:
            if c.username and c.password:
                await c.login()
            else:
                await c.ensure_session(force=True)
            n = len(await c.condomini())
            return f"Accesso riuscito: {n} condomini visibili sul portale."
        finally:
            await c.aclose()
    from gestendo_mcp.client import GestendoClient as G
    c = G(os.environ.get("GESTENDO_USERNAME"), os.environ.get("GESTENDO_PASSWORD"),
          base_url=os.environ.get("GESTENDO_BASE_URL") or "https://app.gestendo.it", timeout=20)
    try:
        await c.login()
        n = len(await c.condomini())
        return f"Accesso riuscito: {n} condomini su Gestendo."
    finally:
        await c.aclose()
try:
    print(json.dumps({"ok": True, "message": asyncio.run(main(sys.argv[1]))}))
except Exception as e:
    print(json.dumps({"ok": False, "message": str(e) or type(e).__name__}))
"""


async def _connector(kind: str, env: dict) -> str:
    if not os.path.isfile(MCP_PYTHON):
        raise TestFailed("Prova non disponibile: manca l'ambiente dei server MCP (mcp/.venv).")
    full_env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TZ", "SSL_CERT_FILE") if k in os.environ}
    full_env.update({k: v for k, v in env.items() if v})
    proc = await asyncio.create_subprocess_exec(
        MCP_PYTHON, "-c", _CONNECTOR_TEST, kind, env=full_env,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), TEST_TIMEOUT + 10)
    except asyncio.TimeoutError:
        proc.kill()
        raise TestFailed("Nessuna risposta in tempo utile.")
    try:
        result = json.loads(out.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise TestFailed("Prova non riuscita (risposta inattesa).")
    if not result.get("ok"):
        raise TestFailed(result.get("message") or "Accesso non riuscito.")
    return result["message"]


async def test_cedhouse(v: dict) -> str:
    return await _connector("cedhouse", {k: v.get(k, "") for k in (
        "CEDHOUSE_BASE_URL", "CEDHOUSE_USERNAME", "CEDHOUSE_PASSWORD", "CEDHOUSE_PHPSESSID")})


async def test_gestendo(v: dict) -> str:
    if not (v.get("GESTENDO_USERNAME") and v.get("GESTENDO_PASSWORD")):
        raise TestFailed("Servono nome utente e password.")
    return await _connector("gestendo", {k: v.get(k, "") for k in (
        "GESTENDO_USERNAME", "GESTENDO_PASSWORD", "GESTENDO_BASE_URL")})


def _imap_login(v: dict) -> str:
    port = int(v.get("email.port") or 993)
    timeout = int(v.get("email.timeout") or 30)
    with imaplib.IMAP4_SSL(v["email.host"], port, ssl_context=ssl.create_default_context(), timeout=timeout) as imap:
        imap.login(v.get("email.username", ""), v.get("email.password", ""))
        status, folders = imap.list()
        imap.logout()
    names = [f.decode(errors="replace") for f in folders or []]
    drafts = [n for n in names if "\\Drafts" in n or "Bozze" in n or "Drafts" in n]
    return "Accesso riuscito" + (", cartella delle bozze trovata." if drafts else ", ma non trovo la cartella delle bozze: indicala nelle opzioni avanzate.")


async def test_email(v: dict) -> str:
    if not (v.get("email.host") and v.get("email.username") and v.get("email.password")):
        raise TestFailed("Servono server, indirizzo e password.")
    try:
        return await asyncio.to_thread(_imap_login, v)
    except imaplib.IMAP4.error as exc:
        raise TestFailed(f"Accesso rifiutato: {exc}")
    except (OSError, ssl.SSLError) as exc:
        raise TestFailed(f"Server non raggiungibile: {exc}")


TESTS = {"llm": test_llm, "telegram": test_telegram, "whatsapp": test_whatsapp, "cedhouse": test_cedhouse,
         "gestendo": test_gestendo, "email": test_email}


# --- Server web --------------------------------------------------------------------------------

def _client_schema() -> list[dict]:
    return SECTIONS


def _local_host(request: web.Request) -> bool:
    try:
        host = urlsplit("//" + request.host).hostname
    except ValueError:
        return False
    return host in LOCAL_HOSTS


def _same_origin(request: web.Request) -> bool:
    origin = request.headers.get("Origin")
    if origin is None:
        return request.headers.get("Sec-Fetch-Site") in (None, "same-origin")
    return urlsplit(origin).netloc == request.host


@web.middleware
async def guard(request: web.Request, handler):
    # Solo da questo computer: blocca anche il DNS rebinding (Host di un altro sito risolto a 127.0.0.1)
    if not _local_host(request):
        return web.Response(status=403, text="Configurazione raggiungibile solo da http://127.0.0.1")
    if request.method != "GET" and (not _same_origin(request) or request.content_type != "application/json"):
        return web.json_response({"error": "Richiesta non ammessa"}, status=403)
    response = await handler(request)
    response.headers.setdefault("Cache-Control", "no-store")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


def build_app(store: Store, db_exists: bool = False) -> web.Application:
    def stored() -> dict[str, str]:
        return store.load()

    async def body(request) -> dict:
        try:
            data = await request.json()
        except (json.JSONDecodeError, ValueError):
            raise web.HTTPBadRequest(text="JSON non valido")
        if not isinstance(data, dict) or not isinstance(data.get("values", {}), dict):
            raise web.HTTPBadRequest(text="JSON non valido")
        return data

    def values_from(data: dict) -> dict[str, str]:
        clear = data.get("clear") if isinstance(data.get("clear"), list) else []
        return merge(stored(), data.get("values") or {}, clear)

    async def page(_request):
        return web.FileResponse(os.path.join(WEB_DIR, "configurazione.html"))

    async def asset(request):
        name = request.match_info["name"]
        types = {"configurazione.css": "text/css", "configurazione.js": "text/javascript"}
        if name not in types:
            raise web.HTTPNotFound()
        return web.FileResponse(os.path.join(WEB_DIR, name), headers={"Content-Type": types[name]})

    async def schema(_request):
        return web.json_response({"sections": _client_schema(), "provider_keys": PROVIDER_KEYS})

    async def config(_request):
        values = stored()
        secrets_set = sorted(k for k in SECRET_KEYS if values.get(k)) if not store.first_run() else []
        for k in SECRET_KEYS:
            values[k] = ""  # i segreti salvati non tornano al browser
        return web.json_response({
            "values": values, "secrets_set": secrets_set, "first_run": store.first_run(),
            "completed": store.completed(), "db_exists": db_exists,
            **validate(stored()),
        })

    async def check(request):
        return web.json_response(validate(values_from(await body(request))))

    async def save(request):
        data = await body(request)
        values = values_from(data)
        result = validate(values)
        finish = bool(data.get("finish"))
        if finish and result["errors"]:
            return web.json_response({"ok": False, **result}, status=422)
        # Una bozza si salva anche incompleta, ma ogni valore deve poter stare in .env
        bad = {k: e for k, e in result["errors"].items() if e.startswith("Carattere non ammesso")}
        if bad:
            return web.json_response({"ok": False, **result}, status=422)
        try:
            await asyncio.to_thread(store.save, values, finish)
        except OSError as exc:
            log.error("Scrittura della configurazione non riuscita: %s", exc)
            return web.json_response({"ok": False, "error": f"Scrittura non riuscita: {exc.strerror}"}, status=500)
        log.info("Configurazione salvata%s", " e completata" if finish else "")
        return web.json_response({"ok": True, "completed": finish,
                                  "secrets_set": sorted(k for k in SECRET_KEYS if values.get(k)), **result})

    async def run_test(request):
        name = request.match_info["name"]
        if name not in TESTS:
            raise web.HTTPNotFound()
        values = values_from(await body(request))
        try:
            message = await asyncio.wait_for(TESTS[name](values), TEST_TIMEOUT + 15)
            return web.json_response({"ok": True, "message": message})
        except TestFailed as exc:
            return web.json_response({"ok": False, "message": str(exc)})
        except asyncio.TimeoutError:
            return web.json_response({"ok": False, "message": "Nessuna risposta in tempo utile."})
        except Exception as exc:  # rete, DNS, TLS...
            log.info("Prova %s non riuscita: %s", name, type(exc).__name__)
            return web.json_response({"ok": False, "message": f"Collegamento non riuscito ({type(exc).__name__})."})

    app = web.Application(middlewares=[guard], client_max_size=256 * 1024)
    app.router.add_get("/", page)
    app.router.add_get("/{name:[a-z]+\\.(?:css|js)}", asset)
    app.router.add_get("/api/schema", schema)
    app.router.add_get("/api/config", config)
    app.router.add_post("/api/check", check)
    app.router.add_post("/api/save", save)
    app.router.add_post("/api/test/{name}", run_test)
    return app


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    store = Store(os.path.abspath(os.getenv("CONFIG_DIR", PROJECT_DIR)))
    port = int(os.getenv("SETUP_PORT", "8088"))
    bind = os.getenv("SETUP_BIND", "127.0.0.1")
    public = os.getenv("SETUP_PUBLIC_PORT", str(port))
    log.info("Configurazione guidata su http://127.0.0.1:%s/ (file: %s)", public, store.env_path)
    web.run_app(build_app(store, db_exists=os.getenv("CONDOMINIO_DB_EXISTS") == "1"),
                host=bind, port=port, access_log=None, print=None)


if __name__ == "__main__":
    sys.exit(main())
