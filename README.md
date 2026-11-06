# Assistente del Condominio

Due bot, uno su Telegram e uno su WhatsApp, e una chat web installabile sul telefono rispondono alle
domande dei condomini consultando i documenti in `documenti/`, con la stessa logica. Un'interfaccia web mostra lo stato dei bot, il QR
per collegare WhatsApp e i messaggi ricevuti con l'analisi e la risposta.

## Architettura

Ogni componente gira nel suo container e comunica con gli altri solo attraverso una coda
(NATS con JetStream, su disco):

```
 telegram ─┐                                       ┌─► telegram
 whatsapp ─┼─► condominio.in.<canale> ─► core ─► condominio.out.<canale> ─┼─► whatsapp
 web ──────┘    (stream CONDOMINIO_IN)    │    (stream CONDOMINIO_OUT)    └─► web
                                       Pi + db
```

- **Bot** (`bot_telegram.py`, `bot_whatsapp.py`, `bot_web.py`): ricevono i messaggi dal canale, decidono
  chi è autorizzato e li mettono in coda con un id stabile (`telegram:<chat>:<messaggio>`,
  `whatsapp:<jid>:<id>`, `web:<uuid>`) e l'indirizzo a cui rispondere (`reply_to`, es.
  `whatsapp:39333…@s.whatsapp.net`). Ognuno consuma solo le risposte del proprio canale.
- **Core** (`core.py`): preleva i messaggi, applica limiti e validazione, fa rispondere Pi nella sessione
  della conversazione e mette in coda la risposta con lo stesso `reply_to`. Ospita anche la dashboard.
- **db**: archivio dei messaggi e registro che impedisce di elaborare due volte lo stesso messaggio.
- **nats**: la coda.

### Cosa succede se qualcosa si ferma

| Si ferma… | Effetto |
|---|---|
| il core (anche durante una risposta) | I messaggi restano in coda. Un messaggio a cui Pi stava rispondendo viene elaborato di nuovo al riavvio: è considerato consegnato solo quando la risposta è salvata nel database. Dopo `CORE_MAX_ATTEMPTS` tentativi interrotti l'utente riceve il messaggio di errore |
| il core dopo aver calcolato la risposta | Alla riconsegna la risposta salvata viene ripubblicata **senza** interpellare di nuovo Pi |
| un bot | Le risposte per quel canale restano in coda e vengono consegnate alla ripartenza; gli altri canali funzionano |
| WhatsApp scollegato, token Telegram errato | Le risposte attendono in coda finché il canale non torna disponibile |
| NATS | La chat web risponde 503 (il messaggio non compare come inviato); Telegram non conferma gli aggiornamenti e li rilegge; WhatsApp ritenta la pubblicazione |
| il database | Il core rimette i messaggi in coda e riprova |

Un messaggio pubblicato due volte con lo stesso id (es. dopo un riavvio del bot) viene scartato da
JetStream entro `NATS_DUPLICATE_WINDOW` (24 ore) e, oltre, riconosciuto dal database. Garanzie non
assolute: se un bot si ferma tra l'invio di una risposta e la conferma alla coda, quella risposta
può arrivare due volte (la chat web lo evita: riconosce le risposte già mostrate); un messaggio
WhatsApp ricevuto mentre il container del bot si sta arrestando e NATS è irraggiungibile va perso,
perché WhatsApp non lo ripropone. "Sta scrivendo" e l'avviso di attesa non passano dalla coda
persistente: se si perdono, non è un problema.

## Avvio

```bash
cp .env.example .env     # se non esiste già; poi compila le chiavi
docker compose up -d --build
```

Vengono avviati `nats`, `db`, `core`, `telegram`, `whatsapp`, `web` e `traefik`. Il bot Telegram si collega da solo con il token in `BOT_API_KEY`. Per WhatsApp apri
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
il bot Telegram resta spento. Non avviare anche `./run.sh telegram` con lo stesso token: Telegram
consente un solo processo in ascolto.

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
docker compose exec core rm /data/pi-agent/sessions/chat-<id>/identita-portale.json
```

### Dati personali per email, informazioni generali in chat

Con un condomino identificato, una risposta che contiene **suoi dati personali** (rate da pagare o
pagate, versamenti, saldo, detrazioni, documenti personali) **non va in chat**: diventa una bozza di
email (servizio `email`, vedi sotto) per l'indirizzo registrato nell'anagrafica del portale; in chat
arriva solo l'avviso che a breve riceverà un'email (indirizzo mascherato, es. `m•••@gmail.com`) e
la conversazione si **chiude**. Le **informazioni generali** (regolamento, avvisi, verbali,
contatti, scadenze uguali per tutti, IBAN del condominio, bilanci, fornitori) restano in chat,
anche per chi è identificato.

La regola è nella guida `harness/skills/dati-personali` ed è anche imposta dal codice:

- gli strumenti che restituiscono dati personali (`portale_rate_da_pagare`, `portale_versamenti`,
  `portale_ultima_detrazione_fiscale`, documenti di tipo "Personale") lo segnalano al modello e al
  core;
- `invia_risposta_email` rifiuta l'invio se nella conversazione non sono stati consultati dati
  personali (le informazioni generali non vanno per email);
- se il modello ha consultato dati personali ma risponde in chat, il core gli ricorda la regola una
  volta; se la risposta in chat contiene ancora importi, viene trattenuta e il condomino riceve un
  avviso di riservatezza;
- senza un'email in anagrafica i dati personali non vengono dati: il condomino viene invitato a
  comunicarne una all'amministratore.

- L'indirizzo lo legge l'harness dal portale (strumento MCP `email_condomino`), non il modello, che
  non lo vede mai: chi si spaccia per un altro condomino non riceve i suoi dati in chat, e la mail
  va al vero intestatario.
- La bozza resta nella cartella Bozze: l'amministrazione la rivede e la invia.
- L'email ha una versione HTML impaginata (intestazione, paragrafi, elenchi di importi e scadenze)
  e una in testo semplice: le webmail aprono le bozze in un editor HTML, dove il solo testo
  perderebbe gli a capo (`email_layout.py`).
- Domande di chiarimento, richiesta di identificazione e rifiuti restano in chat.
- `EMAIL_ANSWERS_ENABLED=false` torna alle risposte in chat. Avviso e firma si cambiano con
  `EMAIL_CLOSING_MESSAGE` (`{email}` = indirizzo mascherato) ed `EMAIL_FOOTER`. Serve il servizio
  `email` acceso, altrimenti le bozze restano in coda.

`<id>` è l'id della chat Telegram, `wa-<numero>` per WhatsApp oppure `web-<codice>` per la chat web
(il codice compare nei log e nell'interfaccia web). `CEDHOUSE_ENABLED=false` spegne
il portale.

## Bozze di e-mail (IMAP Aruba)

Il servizio `email` (`bot_email.py`) preleva le richieste dalla coda `condominio.email.draft` (stream
`CONDOMINIO_EMAIL`) e salva una **bozza** nella cartella Bozze della casella IMAP: non invia nulla,
la mail resta da rivedere e spedire dalla webmail o dal client di posta.

```
draft_email.py ──► condominio.email.draft ──► email ──► IMAP (imaps.aruba.it:993), cartella Bozze
```

1. Credenziali in un file di configurazione, fuori da git e dalle immagini Docker:

   ```bash
   cp email.example.toml email.toml && chmod 600 email.toml   # poi compila username e password
   ```

   Server Aruba: `imaps.aruba.it` per la posta ordinaria, `imaps.pec.aruba.it` per la PEC, porta
   **993** (IMAP su SSL). La cartella Bozze viene rilevata dal server; si può indicarla con
   `drafts_folder`.
2. Avvio: il servizio fa parte del profilo `email`, così chi non ha `email.toml` non ne è toccato:

   ```bash
   docker compose --profile email up -d --build email   # oppure COMPOSE_PROFILES=email in .env
   ```

3. Creare una bozza (NATS non ha porte pubblicate: il comando si lancia nel container):

   ```bash
   docker compose exec email /app/.venv/bin/python draft_email.py \
     --to mario.rossi@example.com --cc anna@example.com \
     --subject "Convocazione assemblea" --body "Gentili condomini, ..." --wait 30
   ```

   Il testo si può passare anche con `--body-file testo.txt` o da stdin, e una versione HTML con
   `--html-file`. Senza Docker: `./run.sh email` e `uv run draft_email.py ...` (con `NATS_URL`).

Il messaggio sulla coda è JSON:
`{"id": "...", "to": ["..."], "cc": [], "bcc": [], "subject": "...", "body": "...", "html": null}`.
Lo stesso `id` non produce mai due bozze: JetStream scarta i doppioni entro 24 ore e, oltre, il
servizio trova nella cartella Bozze il messaggio con lo stesso Message-ID. Se il server IMAP non
risponde la richiesta resta in coda e viene ritentata (fino a `EMAIL_MAX_ATTEMPTS`, circa 4 ore);
le richieste non valide vengono scartate. `--wait` mostra l'esito (`condominio.email_result`).

## Comandi utili

```bash
docker compose logs -f core whatsapp telegram web   # log
docker compose restart core   # i messaggi in arrivo nel frattempo attendono in coda
docker compose down           # ferma (dati e code conservati)
docker compose down -v        # ferma e CANCELLA messaggi, code, sessioni Pi e collegamento WhatsApp
```

Senza Docker: `./run.sh core|telegram|whatsapp|web`, con NATS e PostgreSQL raggiungibili
(`docker compose up -d nats db` e le relative porte, `NATS_URL`, `DATABASE_URL`).

### Aggiornamento dalla versione con un solo container

Il database, le sessioni Pi (volume `pi-agent`) e il collegamento WhatsApp restano validi. Le
conversazioni della chat web e la chiave dei cookie erano in `pi-agent/webchat` e ora sono nel
volume `webchat-data`: per non perderle, copiarle una volta dopo il primo avvio:

```bash
docker compose stop web
docker run --rm -v condominio_pi-agent:/old -v condominio_webchat-data:/new alpine \
  sh -c 'cp -a /old/webchat/. /new/ && chown -R 1000:1000 /new'
docker compose start web
```

I documenti in `documenti/` sono montati in sola lettura: le modifiche valgono subito, senza ricostruire.

## Struttura

| Percorso | Contenuto |
|---|---|
| `bus.py` | Coda NATS JetStream: stream, formato dei messaggi, consumo affidabile |
| `core.py` | Core: dalla coda a Pi e ritorno, idempotenza |
| `pi_harness.py` | Processi Pi in modalità RPC, uno per conversazione |
| `channel.py` | Parte comune dei bot: consegna delle risposte, eventi, stato |
| `bot_telegram.py` | Bot Telegram |
| `bot_whatsapp.py`, `whatsapp.py`, `whatsapp-bridge/` | Bot WhatsApp e ponte Baileys (Node) come sottoprocesso |
| `bot_web.py`, `webchat.py`, `webchat/` | Chat web per i condomini (PWA) |
| `security.py` | Accessi, limiti, validazione, filtro dell'output |
| `store.py` | Archivio dei messaggi su PostgreSQL |
| `dashboard.py`, `web/` | Interfaccia web di amministrazione (nel core) |
| `harness/` | Prompt, skill, guardia di Pi e collegamento al portale (`cedhouse.ts`) |
| `mcp/` | Server MCP del portale CedHouse |
| `whatsapp-echo/` | Vecchio bot "eco", indipendente da questo |

Sicurezza e variabili di configurazione: [docs/SICUREZZA.md](docs/SICUREZZA.md). Test: `./tests/run.sh`.
