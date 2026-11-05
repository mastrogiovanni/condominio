# Assistente del Condominio

Due bot, uno su Telegram e uno su WhatsApp, rispondono alle domande dei condomini consultando i
documenti in `documenti/`, con la stessa logica. Un'interfaccia web mostra lo stato dei due bot, il QR
per collegare WhatsApp e i messaggi ricevuti con l'analisi e la risposta.

## Avvio

```bash
cp .env.example .env     # se non esiste già; poi compila le chiavi
docker compose up -d --build
```

Il bot Telegram si collega da solo con il token in `BOT_API_KEY`. Per WhatsApp apri
<http://localhost:8088> e inquadra il QR (**Impostazioni → Dispositivi collegati →
Collega un dispositivo**). La sessione resta salvata: ai riavvii successivi non serve rifarlo.

## Chi riceve risposta

Su WhatsApp il bot risponde **solo** ai numeri in `.env`, con prefisso internazionale e senza `+`:

```
WHATSAPP_ALLOWED_SENDERS=393331234567,393407654321
```

Poi applica la modifica con `docker compose up -d`. Chi non è in elenco non riceve nulla: nella pagina
compaiono solo numero e nome, senza il testo, così si può copiare il numero da autorizzare. Vengono
gestiti solo i messaggi di testo in chat private: gruppi, foto e vocali sono ignorati.

Su Telegram valgono `ALLOWED_USER_IDS` e `ALLOWED_CHAT_IDS` (vuote = chiunque). Senza `BOT_API_KEY`
il bot Telegram resta spento. Non avviare anche `./run.sh` con lo stesso token: Telegram consente un
solo processo in ascolto.

> **Numero WhatsApp:** Baileys è un client non ufficiale e Meta ne vieta l'uso, quindi il numero può
> essere sospeso. Meglio un numero dedicato.

## Comandi utili

```bash
docker compose logs -f bot    # log
docker compose down           # ferma (dati conservati)
docker compose down -v        # ferma e CANCELLA messaggi, sessioni Pi e collegamento WhatsApp
```

I documenti in `documenti/` sono montati in sola lettura: le modifiche valgono subito, senza ricostruire.

## Struttura

| Percorso | Contenuto |
|---|---|
| `bot.py` | Avvio e percorso dei messaggi, sessioni Pi |
| `security.py` | Accessi, limiti, validazione, filtro dell'output |
| `whatsapp.py`, `whatsapp-bridge/` | Ponte WhatsApp (Baileys, Node) come sottoprocesso |
| `store.py` | Archivio dei messaggi su PostgreSQL |
| `dashboard.py`, `web/` | Interfaccia web |
| `harness/` | Prompt, skill e guardia di Pi |
| `whatsapp-echo/` | Vecchio bot "eco", indipendente da questo |

Sicurezza e variabili di configurazione: [docs/SICUREZZA.md](docs/SICUREZZA.md). Test: `./tests/run.sh`.
