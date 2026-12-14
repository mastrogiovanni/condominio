"""Le impostazioni del sistema: quali sono, chi le decide, come si convalidano e si provano.

Due elenchi:
  SISTEMA  le decide l'admin (admin.py): modello AI, WhatsApp, bot Telegram comune, limiti, log. In .env
  UTENTE   le decide ogni amministratore (dashboard.py): canali, numeri, connettori, casella e-mail. Nel database

Le pagine (web/configurazione.js) disegnano i moduli da qui. I segreti salvati non tornano mai al
browser: un campo segreto lasciato vuoto conserva il valore salvato.
"""
import asyncio
import imaplib
import json
import os
import re
import ssl
import subprocess
from urllib.parse import urlsplit

from aiohttp import ClientSession, ClientTimeout

from condominio import PROJECT_DIR
from condominio.config import flag

TEST_TIMEOUT = 20
# Python dei server MCP (cedhouse_mcp, gestendo_mcp): le prove dei connettori usano i loro client
MCP_PYTHON = os.getenv("MCP_PYTHON") or os.path.join(PROJECT_DIR, "src", "mcp", ".venv", "bin", "python")

PROVIDER_KEYS = {
    "openrouter": "OPENROUTER_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "google": "GEMINI_API_KEY",
    "mistral": "MISTRAL_API_KEY",
}

# --- Descrizione delle impostazioni ------------------------------------------------------------
# Campo: key, label, type (text|textarea|secret|bool|select|number|list|email|url|host|info), help,
# default, required, show_if {campo: valore | [valori]}, options [[valore, etichetta, descrizione]],
# generate (code5|token|password), advanced, pattern + pattern_msg, min/max, placeholder.
# Le "info" sono solo testo per la pagina.

SISTEMA_SECTIONS = [
    {"id": "benvenuto", "group": "", "title": "Panoramica", "kind": "intro",
     "subtitle": "Impostazioni generali, valide per tutti gli amministratori."},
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
     "subtitle": "La chat dei condomini: ogni amministratore ha il suo indirizzo.",
     "fields": [
         {"key": "WEBCHAT_ENABLED", "type": "bool", "default": True, "label": "Chat web attiva"},
         {"key": "web.url", "type": "info", "label": "Indirizzo di ogni amministratore",
          "template": "https://{PUBLIC_HOST}/c/<nome utente>/"},
         {"key": "WEBCHAT_DEFAULT_USER", "label": "Amministratore dell'indirizzo principale", "type": "text",
          "pattern": r"^[a-z0-9][a-z0-9._-]{2,39}$", "pattern_msg": "Nome utente di un amministratore",
          "help": "Nome utente di chi risponde a https://{PUBLIC_HOST}/ senza /c/…. Vuoto = all'indirizzo "
                  "principale non risponde nessuno."},
     ]},
    {"id": "whatsapp", "group": "Canali", "title": "WhatsApp", "toggle": "WHATSAPP_ENABLED", "test": "whatsapp",
     "test_if": {"WHATSAPP_PROVIDER": ["cloud", "twilio"]},
     "subtitle": "Il collegamento a WhatsApp, uguale per tutti. Guida completa: docs/WHATSAPP.md.",
     "intro": "Qui si configura il collegamento. Ogni amministratore decide solo se usarlo e a quali numeri rispondere: "
              "è il numero di chi scrive a dire di quale amministratore è il messaggio.",
     "fields": [
         {"key": "WHATSAPP_ENABLED", "type": "bool", "default": False, "label": "WhatsApp attivo"},
         {"key": "WHATSAPP_PROVIDER", "label": "Collegamento", "type": "select", "display": "cards",
          "default": "cloud",
          "options": [
              ["cloud", "WhatsApp Business Platform", "Consigliato: Cloud API ufficiale di Meta. Serve un'app su "
                                                      "developers.facebook.com con il numero registrato."],
              ["twilio", "Twilio", "API ufficiali tramite Twilio: basta un account Twilio. Ogni amministratore "
                                   "può registrare il proprio cellulare con un codice SMS. Guida: docs/TWILIO.md."],
              ["baileys", "Collegamento con QR", "Non ufficiale: si inquadra un QR come per WhatsApp Web. "
                                                 "WhatsApp può sospendere il numero."],
          ]},
         {"key": "TWILIO_ACCOUNT_SID", "label": "Account SID", "type": "text", "required": True,
          "show_if": {"WHATSAPP_PROVIDER": "twilio"}, "pattern": r"^AC[0-9a-fA-F]{32}$",
          "pattern_msg": "AC seguito da 32 caratteri esadecimali", "placeholder": "AC…",
          "help": "Nella home della Console Twilio (Account Info)."},
         {"key": "TWILIO_AUTH_TOKEN", "label": "Auth Token", "type": "secret", "required": True,
          "show_if": {"WHATSAPP_PROVIDER": "twilio"}, "pattern": r"^[0-9a-fA-F]{32}$",
          "pattern_msg": "32 caratteri esadecimali",
          "help": "Accanto all'Account SID. Serve anche a verificare che i messaggi arrivino davvero da Twilio: "
                  "una API Key non basta. Se lo rigeneri su Twilio, aggiornalo subito qui."},
         {"key": "TWILIO_WHATSAPP_NUMBER", "label": "Numero WhatsApp comune", "type": "text",
          "show_if": {"WHATSAPP_PROVIDER": "twilio"}, "pattern": r"^\+?\d{6,15}$",
          "pattern_msg": "Con il prefisso internazionale, es. +393331234567", "placeholder": "+14155238886",
          "help": "Il mittente WhatsApp dell'account (Messaging → Senders → WhatsApp senders), usato dagli "
                  "amministratori che non registrano il proprio cellulare. Per le prove: +14155238886 (Sandbox)."},
         {"key": "TWILIO_SANDBOX_KEYWORD", "label": "Parola della Sandbox", "type": "text",
          "show_if": {"WHATSAPP_PROVIDER": "twilio"}, "placeholder": "join parola-parola",
          "pattern": r"^(?i:join\s+)?[A-Za-z0-9-]{2,60}$", "pattern_msg": "La frase «join …» della Sandbox",
          "help": "Solo se il numero comune è la Sandbox (Messaging → Try it out → Send a WhatsApp message). "
                  "Ognuno deve prima inviarla al numero, e di nuovo dopo 3 giorni: va bene solo per le prove."},
         {"key": "whatsapp.twilio", "type": "info", "label": "URL dei messaggi in arrivo (da inserire su Twilio)",
          "template": "https://{PUBLIC_HOST}/whatsapp/twilio", "show_if": {"WHATSAPP_PROVIDER": "twilio"}},
         {"key": "whatsapp.twilio_stato", "type": "info", "label": "URL della callback di stato",
          "template": "https://{PUBLIC_HOST}/whatsapp/twilio/stato", "show_if": {"WHATSAPP_PROVIDER": "twilio"}},
         {"key": "TWILIO_WABA_ID", "label": "ID dell'account WhatsApp Business", "type": "text", "advanced": True,
          "show_if": {"WHATSAPP_PROVIDER": "twilio"}, "pattern": r"^\d{6,20}$", "pattern_msg": "Solo cifre",
          "help": "Serve solo se l'account Twilio ha più account WhatsApp Business: quello in cui registrare i "
                  "cellulari degli amministratori. Vuoto = quello collegato all'account."},
         {"key": "WHATSAPP_ACCESS_TOKEN", "label": "Token d'accesso permanente", "type": "secret",
          "show_if": {"WHATSAPP_PROVIDER": "cloud"},
          "help": "Token di un utente di sistema con il permesso whatsapp_business_messaging "
                  "(Business Manager → Utenti di sistema). Serve per il numero comune e per quelli assegnati a "
                  "mano; i numeri collegati dagli amministratori hanno il proprio."},
         {"key": "WHATSAPP_PHONE_NUMBER_ID", "label": "Phone number ID comune", "type": "text",
          "show_if": {"WHATSAPP_PROVIDER": "cloud"}, "pattern": r"^\d{6,20}$",
          "pattern_msg": "Solo cifre: è l'ID del numero, non il numero di telefono",
          "help": "Numero usato da tutti gli amministratori che non ne hanno uno proprio (si assegna nella pagina "
                  "Amministratori). Nel portale Meta: WhatsApp → Configurazione API. Non è il numero di telefono."},
         {"key": "WHATSAPP_APP_SECRET", "label": "App Secret", "type": "secret", "required": True,
          "show_if": {"WHATSAPP_PROVIDER": "cloud"}, "pattern": r"^[0-9a-fA-F]{32}$",
          "pattern_msg": "32 caratteri esadecimali",
          "help": "Impostazioni app → Di base. Serve a verificare che i messaggi arrivino davvero da Meta."},
         {"key": "WHATSAPP_VERIFY_TOKEN", "label": "Verify token del webhook", "type": "text", "required": True,
          "show_if": {"WHATSAPP_PROVIDER": "cloud"}, "generate": "token",
          "help": "Una stringa casuale a tua scelta: genera e poi copiala nel portale Meta insieme all'URL qui sotto."},
         {"key": "whatsapp.webhook", "type": "info", "label": "URL del webhook (da inserire nel portale Meta)",
          "template": "https://{PUBLIC_HOST}/whatsapp/webhook", "show_if": {"WHATSAPP_PROVIDER": "cloud"}},
         {"key": "META_APP_ID", "label": "App ID (Tech Provider)", "type": "text", "advanced": True,
          "show_if": {"WHATSAPP_PROVIDER": "cloud"}, "pattern": r"^\d{6,20}$", "pattern_msg": "Solo cifre",
          "help": "Per far collegare a ogni amministratore il proprio WhatsApp Business (anche quello già "
                  "nell'app del telefono) con Embedded Signup. È l'ID in alto nel pannello dell'app Meta."},
         {"key": "META_ES_CONFIG_ID", "label": "ID configurazione Embedded Signup", "type": "text", "advanced": True,
          "show_if": {"WHATSAPP_PROVIDER": "cloud"}, "pattern": r"^\d{6,20}$", "pattern_msg": "Solo cifre",
          "help": "Facebook Login for Business → Configurazioni → «WhatsApp Embedded Signup». Nel portale "
                  "aggiungi anche il dominio pubblico di questo sistema ai domini consentiti."},
         {"key": "whatsapp.qr", "type": "info", "label": "Dopo l'avvio",
          "text": "Collega il numero inquadrando il QR nella pagina Stato e QR di questa interfaccia.",
          "show_if": {"WHATSAPP_PROVIDER": "baileys"}},
         {"key": "WHATSAPP_OPTIN", "label": "Consenso al primo contatto", "type": "select", "default": "notice",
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
    {"id": "telegram", "group": "Canali", "title": "Bot Telegram comune", "toggle": "TELEGRAM_ENABLED", "test": "telegram",
     "subtitle": "Un bot condiviso, per gli amministratori che non ne hanno uno proprio.",
     "fields": [
         {"key": "TELEGRAM_ENABLED", "type": "bool", "default": False, "label": "Bot comune attivo"},
         {"key": "BOT_API_KEY", "label": "Token del bot", "type": "secret", "required": True,
          "pattern": r"^\d{5,}:[A-Za-z0-9_-]{30,}$", "pattern_msg": "Formato atteso: 123456789:AA… (da @BotFather)",
          "placeholder": "123456789:AA…",
          "help": "Chi scrive al bot comune viene riconosciuto dal suo ID Telegram, tra quelli elencati dagli "
                  "amministratori. Chi non è in nessun elenco non riceve risposte dall'assistente."},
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
          "options": [["DEBUG", "DEBUG", ""], ["INFO", "INFO", ""], ["WARNING", "WARNING", ""], ["ERROR", "ERROR", ""]],
          "help": "Vale subito per tutti i servizi, senza riavviare."},
     ]},
]

UTENTE_SECTIONS = [
    {"id": "benvenuto", "group": "", "title": "Panoramica", "kind": "intro",
     "subtitle": "Conversazioni, documenti e impostazioni del tuo assistente."},
    {"id": "contatti", "group": "Di base", "title": "Contatti",
     "subtitle": "I recapiti che l'assistente comunica ai tuoi condomini.",
     "fields": [
         {"key": "CONTATTI", "label": "Contatti", "type": "textarea",
          "placeholder": "- Amministratore: Studio Rossi, tel. 06 1234567 (lun-ven 9-12)\n- Pronto intervento ascensore: …",
          "help": "Testo libero. Vuoto = si usa il file contatti.md dei tuoi documenti, se c'è."},
     ]},
    {"id": "web", "group": "Canali", "title": "Chat web", "toggle": "WEBCHAT_ENABLED",
     "subtitle": "App installabile sul telefono, in stile WhatsApp, con il tuo indirizzo.",
     "fields": [
         {"key": "WEBCHAT_ENABLED", "type": "bool", "default": False, "label": "Chat web attiva"},
         {"key": "web.url", "type": "info", "label": "Indirizzo per i tuoi condomini", "template": "{WEBCHAT_URL}"},
         {"key": "WEBCHAT_ACCESS_CODE", "label": "Codice d'accesso", "type": "text", "generate": "code5",
          "pattern": r"^[A-Z0-9]{5}$", "pattern_msg": "5 caratteri tra A-Z e 0-9, es. K7P2Q", "upper": True,
          "placeholder": "K7P2Q",
          "help": "Uguale per tutti i tuoi condomini, da comunicare con l'avviso in bacheca. Vuoto = chiunque "
                  "raggiunga l'indirizzo può scrivere. Cambiarlo disconnette tutti."},
         {"key": "WEBCHAT_WELCOME", "label": "Messaggio di benvenuto", "type": "textarea",
          "help": "Primo messaggio di ogni conversazione nuova. Vuoto = nessun benvenuto."},
     ]},
    {"id": "whatsapp", "group": "Canali", "title": "WhatsApp", "toggle": "WHATSAPP_ENABLED",
     "subtitle": "Rispondere ai condomini su WhatsApp.",
     "intro": "Il collegamento a WhatsApp è già pronto: lo gestisce chi amministra il sistema. Devi solo attivarlo e "
              "indicare i numeri dei tuoi condomini.",
     "fields": [
         {"key": "WHATSAPP_ENABLED", "type": "bool", "default": False, "label": "WhatsApp attivo"},
         {"key": "whatsapp.linea", "type": "info", "label": "Numero a cui scrivono i condomini", "text": "{WHATSAPP_LINEA}"},
         {"key": "whatsapp.attivazione", "type": "info", "label": "Link di attivazione per i condomini",
          "text": "{WHATSAPP_ATTIVAZIONE}"},
         {"key": "WHATSAPP_ALLOWED_SENDERS", "label": "Numeri a cui rispondere", "type": "list", "item": "phone",
          "placeholder": "393331234567, 393387654321",
          "help": "Con il prefisso internazionale, senza + né spazi, separati da virgola. Vuoto = non risponde a "
                  "nessuno. * = a chiunque scriva: ammesso solo se hai un numero WhatsApp riservato a te."},
     ]},
    {"id": "telegram", "group": "Canali", "title": "Telegram", "toggle": "TELEGRAM_ENABLED", "test": "telegram",
     "subtitle": "Rispondere ai condomini su Telegram.",
     "fields": [
         {"key": "TELEGRAM_ENABLED", "type": "bool", "default": False, "label": "Telegram attivo"},
         {"key": "ALLOWED_USER_IDS", "label": "ID a cui rispondere", "type": "list", "item": "int",
          "placeholder": "11111111, 22222222",
          "help": "ID numerici separati da virgola (li mostra @userinfobot). Con il bot comune sono obbligatori: "
                  "dicono quali condomini sono tuoi. Con un bot tuo, vuoto = risponde a chiunque."},
         {"key": "ALLOWED_CHAT_IDS", "label": "Gruppi a cui rispondere", "type": "list", "item": "int", "advanced": True,
          "placeholder": "-1001234567890", "help": "ID delle chat di gruppo, separati da virgola."},
         {"key": "BOT_API_KEY", "label": "Token di un bot tuo", "type": "secret", "advanced": True,
          "pattern": r"^\d{5,}:[A-Za-z0-9_-]{30,}$", "pattern_msg": "Formato atteso: 123456789:AA… (da @BotFather)",
          "placeholder": "123456789:AA…",
          "help": "Facoltativo. Vuoto = si usa il bot comune. Per averne uno tuo scrivi a @BotFather, comando /newbot."},
     ]},
    {"id": "cedhouse", "group": "Connettori", "title": "CedHouse", "toggle": "CEDHOUSE_ENABLED", "test": "cedhouse",
     "subtitle": "Portale dell'amministrazione: rate, versamenti e documenti personali del condomino.",
     "intro": "Con le credenziali dello studio il bot risponde anche sui dati personali: il condomino scrive nome, "
              "cognome e condominio, e da quel momento la chat vede solo i suoi dati.",
     "fields": [
         {"key": "CEDHOUSE_ENABLED", "type": "bool", "default": False, "label": "CedHouse attivo"},
         {"key": "CEDHOUSE_BASE_URL", "label": "Indirizzo del portale", "type": "url", "required": True,
          "placeholder": "https://studio.cedhousesuite.it",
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
              "l'e-mail nella cartella Bozze, da controllare e spedire a mano.",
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
]


_HOST_RE = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class Schema:
    """Un elenco di sezioni con le sue regole: convalida, unione dei valori, segreti."""

    def __init__(self, sections: list[dict], warn=None):
        self.sections = sections
        self.fields = {f["key"]: f for s in sections for f in s.get("fields", [])}
        self.section_of = {f["key"]: s for s in sections for f in s.get("fields", [])}
        self.value_fields = [f for f in self.fields.values() if f["type"] != "info"]
        self.keys = frozenset(f["key"] for f in self.value_fields)
        self.secret_keys = frozenset(f["key"] for f in self.value_fields if f["type"] == "secret")
        self._warn = warn

    def defaults(self) -> dict[str, str]:
        out = {}
        for f in self.value_fields:
            d = f.get("default")
            out[f["key"]] = ("true" if d else "false") if f["type"] == "bool" else ("" if d is None else str(d))
        return out

    def load(self, stored: dict[str, str]) -> dict[str, str]:
        """Valori di tutti i campi: quelli salvati, altrimenti i predefiniti."""
        return {**self.defaults(), **{k: v for k, v in stored.items() if k in self.keys and v not in (None, "")}}

    def section_enabled(self, section: dict, values: dict) -> bool:
        toggle = section.get("toggle")
        return True if not toggle else flag(values.get(toggle))

    def visible(self, f: dict, values: dict) -> bool:
        section = self.section_of[f["key"]]
        if f["key"] == section.get("toggle"):
            return True
        return self.section_enabled(section, values) and _matches(f.get("show_if"), values)

    def merge(self, stored: dict[str, str], incoming: dict, clear: list | None = None) -> dict[str, str]:
        """Valori inviati dalla pagina sopra quelli salvati. Un segreto vuoto conserva il valore salvato;
        per cancellarlo la pagina lo mette in `clear`."""
        values, clear = dict(stored), set(clear or [])
        for f in self.value_fields:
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
                v = ",".join(dict.fromkeys(i.strip() for i in v.split(",") if i.strip()))
            if f["type"] == "secret" and not v:
                continue
            values[key] = v
        return values

    def validate(self, values: dict[str, str], context: dict | None = None) -> dict:
        """Errori per campo, avvisi e stato di ogni sezione (ok, warn, err, off)."""
        errors: dict[str, str] = {}
        warnings: dict[str, list[str]] = {}
        for f in self.value_fields:
            value = (values.get(f["key"]) or "").strip()
            if not self.visible(f, values):
                continue
            if not value:
                if f.get("required"):
                    errors[f["key"]] = "Obbligatorio"
                continue
            if err := field_error(f, value):
                errors[f["key"]] = err
        if self._warn:
            self._warn(values, context or {}, errors, lambda s, m: warnings.setdefault(s, []).append(m))
        status = {}
        for s in self.sections:
            if s.get("kind"):
                continue
            keys = {f["key"] for f in s.get("fields", [])}
            if not self.section_enabled(s, values):
                status[s["id"]] = "off"
            elif keys & errors.keys():
                status[s["id"]] = "err"
            else:
                status[s["id"]] = "warn" if warnings.get(s["id"]) else "ok"
        return {"errors": errors, "warnings": warnings, "status": status}

    def public(self, values: dict[str, str]) -> tuple[dict[str, str], list[str]]:
        """Valori senza segreti (per il browser) ed elenco dei segreti impostati."""
        return ({k: "" if k in self.secret_keys else v for k, v in values.items()},
                sorted(k for k in self.secret_keys if values.get(k)))


def _matches(cond: dict | None, values: dict) -> bool:
    return all(values.get(k, "") in (w if isinstance(w, list) else [w]) for k, w in (cond or {}).items())


def field_error(f: dict, value: str) -> str | None:
    """Errore di formato di un valore non vuoto (None se va bene)."""
    t = f["type"]
    if t != "textarea" and ("\n" in value or "\r" in value):
        return "A capo non ammesso"
    if len(value) > 8000 or "\0" in value:
        return "Testo troppo lungo o non valido"
    if f.get("pattern") and not re.match(f["pattern"], value):
        return f.get("pattern_msg") or "Formato non valido"
    if t == "host" and not _HOST_RE.match(value):
        return "Nome di dominio non valido (es. condominio.example.org, senza https://)"
    if t == "email" and not _EMAIL_RE.match(value):
        return "Indirizzo e-mail non valido"
    if t == "url":
        try:
            u = urlsplit(value)
        except ValueError:
            u = None
        if u is None or u.scheme != "https" or not u.hostname:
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


def _warn_sistema(values, context, errors, warn):
    on = lambda k: flag(values.get(k))  # noqa: E731
    if not any(on(k) for k in ("WEBCHAT_ENABLED", "TELEGRAM_ENABLED", "WHATSAPP_ENABLED")):
        warn("web", "Nessun canale comune attivo: i condomini potranno usare solo i bot Telegram degli amministratori.")
    if on("WHATSAPP_ENABLED") and values.get("WHATSAPP_PROVIDER") == "baileys":
        warn("whatsapp", "Il collegamento con QR non è ufficiale: WhatsApp può sospendere il numero.")
    if on("WHATSAPP_ENABLED") and values.get("WHATSAPP_PROVIDER") == "twilio":
        if values.get("TWILIO_SANDBOX_KEYWORD"):
            warn("whatsapp", "Sandbox di Twilio: ogni condomino deve prima mandare la frase «join …» e ripeterla "
                             "dopo 3 giorni. Va bene per le prove, non per il servizio.")
        if not values.get("TWILIO_WHATSAPP_NUMBER"):
            warn("whatsapp", "Nessun numero comune: risponderanno solo gli amministratori che registrano il proprio "
                             "cellulare.")


def _warn_utente(values, context, errors, warn):
    """context: telegram_comune, whatsapp_attivo, whatsapp_riservato (dal sistema)."""
    on = lambda k: flag(values.get(k))  # noqa: E731
    if on("CEDHOUSE_ENABLED") and not values.get("CEDHOUSE_PHPSESSID") and not (
            values.get("CEDHOUSE_USERNAME") and values.get("CEDHOUSE_PASSWORD")):
        for k in ("CEDHOUSE_USERNAME", "CEDHOUSE_PASSWORD"):
            errors.setdefault(k, "Servono nome utente e password (oppure il cookie PHPSESSID)")
    if on("WEBCHAT_ENABLED") and not values.get("WEBCHAT_ACCESS_CODE"):
        warn("web", "Senza codice d'accesso chiunque trovi l'indirizzo può usare la chat.")
    if on("TELEGRAM_ENABLED"):
        ids = values.get("ALLOWED_USER_IDS") or values.get("ALLOWED_CHAT_IDS")
        if values.get("BOT_API_KEY"):
            if not ids:
                warn("telegram", "Nessun ID indicato: il tuo bot risponderà a chiunque lo trovi.")
        elif not context.get("telegram_comune", True):
            errors.setdefault("BOT_API_KEY", "Il bot comune non è attivo: serve il token di un bot tuo")
        elif not ids:
            warn("telegram", "Nessun ID indicato: il bot comune non riconoscerà nessuno dei tuoi condomini.")
    if on("WHATSAPP_ENABLED"):
        senders = (values.get("WHATSAPP_ALLOWED_SENDERS") or "").strip()
        if not context.get("whatsapp_attivo", True):
            warn("whatsapp", "Chi amministra il sistema non ha ancora attivato WhatsApp.")
        if not senders:
            warn("whatsapp", "Nessun numero indicato: il bot non risponderà a nessuno finché non ne aggiungi.")
        elif senders == "*" and not context.get("whatsapp_riservato"):
            errors.setdefault("WHATSAPP_ALLOWED_SENDERS", "* è ammesso solo con un numero WhatsApp riservato a te: "
                                                          "elenca i numeri dei tuoi condomini")
        elif senders == "*":
            warn("whatsapp", "Il bot risponderà a chiunque scriva al numero.")
    if on("GESTENDO_ENABLED"):
        warn("gestendo", "Il bot creerà interventi reali presso la ditta di manutenzione.")
    if on("EMAIL_ENABLED") and not on("CEDHOUSE_ENABLED"):
        warn("email", "Le bozze servono solo per i dati personali di CedHouse, che è spento.")


SISTEMA = Schema(SISTEMA_SECTIONS, _warn_sistema)
UTENTE = Schema(UTENTE_SECTIONS, _warn_utente)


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


GRAPH = "https://graph.facebook.com"
# Campi webhook che servono al numero dell'amministratore in coesistenza (docs/WHATSAPP.md)
COEXISTENCE_FIELDS = ("messages", "account_update", "history", "smb_app_state_sync", "smb_message_echoes")


def _meta_error(data: dict, status: int) -> str:
    return ((data.get("error") or {}).get("message") or f"Meta ha risposto {status}").rstrip(".")


async def _test_common_number(v: dict, version: str) -> str:
    token, pid = v.get("WHATSAPP_ACCESS_TOKEN", ""), v.get("WHATSAPP_PHONE_NUMBER_ID", "")
    status, data = await _get_json(
        f"{GRAPH}/{version}/{pid}?fields=display_phone_number,verified_name,quality_rating",
        {"Authorization": f"Bearer {token}"})
    if status != 200:
        raise TestFailed(f"Numero comune: {_meta_error(data, status)}.")
    return f"Numero comune {data.get('display_phone_number')} «{data.get('verified_name')}» " \
           f"(qualità: {data.get('quality_rating', 'n.d.')})."


async def _test_app(v: dict, version: str) -> str:
    """App del Tech Provider: App ID e App Secret validi, webhook con i campi della coesistenza."""
    app_id, secret = v.get("META_APP_ID", ""), v.get("WHATSAPP_APP_SECRET", "")
    status, data = await _get_json(f"{GRAPH}/{version}/oauth/access_token?client_id={app_id}"
                                   f"&client_secret={secret}&grant_type=client_credentials")
    token = data.get("access_token")
    if status != 200 or not token:
        raise TestFailed(f"App ID o App Secret non validi: {_meta_error(data, status)}.")
    auth = {"Authorization": f"Bearer {token}"}
    status, app = await _get_json(f"{GRAPH}/{version}/{app_id}?fields=name", auth)
    if status != 200:
        raise TestFailed(f"App {app_id}: {_meta_error(app, status)}.")
    parts = [f"App «{app.get('name')}» valida"]
    status, subs = await _get_json(f"{GRAPH}/{version}/{app_id}/subscriptions", auth)
    wa = next((s for s in subs.get("data") or [] if s.get("object") == "whatsapp_business_account"), None)
    if status != 200:
        parts.append(f"webhook non letto ({_meta_error(subs, status)})")
    elif wa is None or not wa.get("active", True):
        parts.append("webhook WhatsApp NON configurato sull'app")
    else:
        fields = {f.get("name") if isinstance(f, dict) else f for f in wa.get("fields") or []}
        missing = [f for f in COEXISTENCE_FIELDS if f not in fields]
        parts.append(f"webhook {wa.get('callback_url')}" + (f", mancano i campi {', '.join(missing)}" if missing else
                                                             ", campi della coesistenza attivi"))
    if not v.get("META_ES_CONFIG_ID"):
        parts.append("manca l'ID configurazione Embedded Signup: gli amministratori non possono ancora collegare "
                     "il proprio numero")
    return "; ".join(parts) + "."


async def test_twilio(v: dict) -> str:
    from condominio.whatsapp_twilio import SANDBOX_NUMBER, TwilioClient, TwilioError, digits
    sid, token = v.get("TWILIO_ACCOUNT_SID", ""), v.get("TWILIO_AUTH_TOKEN", "")
    if not (sid and token):
        raise TestFailed("Servono Account SID e Auth Token.")
    client = TwilioClient(lambda: {"account_sid": sid, "auth_token": token, "waba_id": v.get("TWILIO_WABA_ID")})
    try:
        try:
            account = await client.account()
        except TwilioError as e:
            raise TestFailed("Twilio ha rifiutato le credenziali." if e.status in (401, 403, 404)
                             else f"Twilio ha risposto: {e}.")
        parts = [f"Account «{account.get('friendly_name')}» ({account.get('status')})"]
        if account.get("type") == "Trial":
            parts.append("account DI PROVA: si può scrivere solo ai numeri verificati e i messaggi hanno un prefisso; "
                         "passa a un account a pagamento")
        number = digits(v.get("TWILIO_WHATSAPP_NUMBER"))
        if number == SANDBOX_NUMBER:
            parts.append("numero comune: Sandbox" + ("" if v.get("TWILIO_SANDBOX_KEYWORD") else
                                                     ", ma manca la parola della Sandbox"))
        try:
            senders = await client.senders()
        except TwilioError as e:
            parts.append(f"mittenti WhatsApp non letti ({e})")
        else:
            if number and number != SANDBOX_NUMBER:
                s = senders.get(number)
                parts.append(f"numero comune +{number} " + (
                    f"«{(s.get('profile') or {}).get('name')}» nello stato {s.get('status')}" if s else
                    "NON trovato tra i mittenti WhatsApp dell'account"))
            parts.append(f"{len(senders)} mittenti WhatsApp nell'account" if senders else
                         "nessun mittente WhatsApp: per registrare i cellulari degli amministratori serve prima "
                         "il Self Sign-up di WhatsApp nella Console Twilio")
        return "; ".join(parts) + "."
    finally:
        await client.close()


async def test_whatsapp(v: dict) -> str:
    if v.get("WHATSAPP_PROVIDER") == "twilio":
        return await test_twilio(v)
    if v.get("WHATSAPP_PROVIDER") != "cloud":
        raise TestFailed("La prova vale solo per la WhatsApp Business Platform e Twilio: con il QR il collegamento si fa dopo l'avvio.")
    version = v.get("WHATSAPP_API_VERSION") or "v24.0"
    common = bool(v.get("WHATSAPP_ACCESS_TOKEN")) and bool(re.fullmatch(r"\d+", v.get("WHATSAPP_PHONE_NUMBER_ID", "")))
    app = bool(v.get("META_APP_ID")) and bool(v.get("WHATSAPP_APP_SECRET"))
    if not common and not app:
        raise TestFailed("Servono il token d'accesso e il Phone number ID del numero comune, oppure (numeri collegati "
                         "dagli amministratori) App ID e App Secret dell'app Meta.")
    results = []
    if app:
        results.append(await _test_app(v, version))
    if common:
        results.append(await _test_common_number(v, version))
    return " ".join(results)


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
        raise TestFailed("Prova non disponibile: manca l'ambiente dei server MCP (src/mcp/.venv).")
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


async def run_test(name: str, values: dict[str, str]) -> dict:
    try:
        return {"ok": True, "message": await asyncio.wait_for(TESTS[name](values), TEST_TIMEOUT + 15)}
    except TestFailed as exc:
        return {"ok": False, "message": str(exc)}
    except asyncio.TimeoutError:
        return {"ok": False, "message": "Nessuna risposta in tempo utile."}
    except Exception as exc:  # noqa: BLE001 - rete, DNS, TLS...
        return {"ok": False, "message": f"Collegamento non riuscito ({type(exc).__name__})."}
