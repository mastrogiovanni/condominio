# Assistente del Condominio

Due bot, uno su Telegram e uno su WhatsApp, e una chat web installabile sul telefono rispondono alle
domande dei condomini consultando i documenti in `documenti/`, con la stessa logica. Un'interfaccia web mostra lo stato dei due bot, il QR
per collegare WhatsApp e i messaggi ricevuti con l'analisi e la risposta.

## Avvio

```bash
cp .env.example .env     # se non esiste già; poi compila le chiavi
docker compose up -d --build
```

Il bot Telegram si collega da solo con il token in `BOT_API_KEY`. Per WhatsApp apri
<http://localhost:8088> (o `https://mastrogiovanni.ddns.net/admin/`) e inquadra il QR (**Impostazioni → Dispositivi collegati →
Collega un dispositivo**). La sessione resta salvata: ai riavvii successivi non serve rifarlo.

## Pubblicazione su internet

`compose.yaml` avvia anche **Traefik**, che pubblica in HTTPS (certificato Let's Encrypt automatico):

| Indirizzo | Contenuto | Accesso |
|---|---|---|
| `https://mastrogiovanni.ddns.net/` | Chat web dei condomini | `WEBCHAT_ACCESS_CODE`, se impostato |
| `https://mastrogiovanni.ddns.net/admin/` | Interfaccia di amministrazione | utente e password (`DASHBOARD_BASIC_AUTH`) |

Prima del primo avvio, in `.env`:

```bash
ACME_EMAIL=tu@example.com
DASHBOARD_BASIC_AUTH='admin:$2y$05$...'   # output di: docker run --rm httpd:2.4-alpine htpasswd -nbB admin 'password'
```

Il router di casa deve inoltrare le porte **80 e 443** a questo computer (la 80 serve a Let's Encrypt e
rimanda a HTTPS). Il nome di dominio si cambia con `PUBLIC_HOST`. Traefik occupa le porte 80 e 443:
non può girare insieme a un altro stack con il suo Traefik sullo stesso computer (es. `nuoto`).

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

## Chat web

<https://mastrogiovanni.ddns.net> è un'app (PWA) in stile WhatsApp con un'unica conversazione: quella con il
Condominio. Dal telefono si installa con **Aggiungi a schermata Home**. Il browser viene riconosciuto da
un cookie: chi torna ritrova la sua conversazione, e ogni browser ha la sua sessione separata.

Senza `WEBCHAT_ACCESS_CODE` chiunque raggiunga la pagina può scrivere al bot: impostare un codice da
comunicare ai condomini (lo chiede al primo accesso). `WEBCHAT_ENABLED=false` spegne la chat.

Le conversazioni sono nel volume `pi-agent`, in `webchat/`.

## Dati personali dal portale CedHouse

Con `CEDHOUSE_USERNAME` e `CEDHOUSE_PASSWORD` in `.env`, il bot consulta anche il portale
dell'amministrazione (rate, versamenti, detrazioni, spese, circolari) tramite il server MCP in
[`mcp/`](mcp/README.md). Pi non supporta MCP: lo collega l'estensione `harness/cedhouse.ts`, che avvia
il server come sottoprocesso.

1. Il condomino chiede, per esempio, *"Quali rate devo pagare?"*. Il bot gli chiede nome, cognome e
   condominio.
2. Il bot verifica sul portale che quella persona esista, una sola, in quel condominio.
3. Da quel momento, per quella chat, il server MCP gira **bloccato** su quella persona e quel
   condominio: gli strumenti non accettano altri nomi, e la chat non può cambiare identità. Dopo 5
   tentativi non riusciti l'identificazione si blocca.

> **Attenzione:** il nome dichiarato non è un'autenticazione. Chiunque possa scrivere al bot può
> dichiararsi un altro condomino, se ne conosce nome e condominio. Tenere quindi stretti gli
> elenchi `WHATSAPP_ALLOWED_SENDERS` / `ALLOWED_USER_IDS`.

L'identità è salvata nel volume `pi-agent`. Per azzerarla (identità sbagliata o tentativi esauriti):

```bash
docker compose exec bot rm /data/pi-agent/sessions/chat-<id>/identita-portale.json
```

`<id>` è l'id della chat Telegram, `wa-<numero>` per WhatsApp oppure `web-<codice>` per la chat web
(il codice compare nei log e nell'interfaccia web). `CEDHOUSE_ENABLED=false` spegne
il portale.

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
| `dashboard.py`, `web/` | Interfaccia web di amministrazione |
| `webchat.py`, `webchat/` | Chat web per i condomini (PWA) |
| `harness/` | Prompt, skill, guardia di Pi e collegamento al portale (`cedhouse.ts`) |
| `mcp/` | Server MCP del portale CedHouse |
| `whatsapp-echo/` | Vecchio bot "eco", indipendente da questo |

Sicurezza e variabili di configurazione: [docs/SICUREZZA.md](docs/SICUREZZA.md). Test: `./tests/run.sh`.
