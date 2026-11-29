# Assistente del Condominio

Due bot, uno su Telegram e uno su WhatsApp, e una chat web installabile sul telefono rispondono alle
domande dei condomini consultando i documenti in `documenti/`, con la stessa logica. Un'interfaccia di amministrazione (solo locale) mostra lo stato dei bot,
il QR per collegare WhatsApp, le conversazioni (anche per condominio e condomino, da cellulare, in
`/condomini`) e il dettaglio tecnico di ogni risposta.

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

Servono Docker e il plugin `docker compose`. Tutto si gestisce con quattro script:

| Script | Cosa fa |
|---|---|
| `./start.sh` | Senza `.env` (o se in `.env` manca `SETUP_COMPLETED=true`) apre la **configurazione guidata**; altrimenti avvia il sistema |
| `./stop.sh` | Ferma il sistema e la configurazione guidata (i dati restano nei volumi) |
| `./restart.sh` | Ferma tutto e riavvia: si usa dopo la configurazione guidata o dopo una modifica a mano di `.env` |
| `./reconfigure.sh` | Ferma il sistema e riapre la configurazione guidata con i valori attuali |

Al primo avvio:

```bash
./start.sh        # apre la configurazione guidata su http://127.0.0.1:8088/
# nel browser: compila le sezioni, "Prova il collegamento", poi "Termina configurazione"
./restart.sh      # chiude la configurazione e avvia il sistema
```

La **configurazione guidata** (`configurazione.py`, `web/configurazione.*`, `compose.setup.yaml`) è
raggiungibile solo da questo computer (da un altro: `ssh -L 8088:127.0.0.1:8088 utente@server`). Copre
indirizzo pubblico e certificato, modello AI (OpenRouter, Anthropic, OpenAI, Gemini, Mistral), i canali
(chat web, Telegram, WhatsApp con Cloud API o QR), i connettori (CedHouse, Gestendo, bozze e-mail IMAP) e
i limiti; per ognuno controlla i valori e, dove possibile, prova le credenziali (token Telegram, numero
WhatsApp, login a CedHouse, Gestendo e IMAP, chiave del modello). Scrive `.env` (copia precedente in
`.env.bak`) ed `email.toml`, con permessi 600; le variabili aggiunte a mano a `.env` restano. I segreti già
salvati non vengono mai rimandati al browser: un campo segreto lasciato vuoto conserva il valore.
"Termina configurazione" scrive `SETUP_COMPLETED=true`, e da quel momento `./start.sh` avvia il sistema.

`.env` resta un file di testo: si può anche modificare a mano (vedi `.env.example`) e poi `./restart.sh`.
`docker compose up -d --build` continua a funzionare, ma non guarda `SETUP_COMPLETED`.

**Demo:** `docker compose -f compose.demo.yaml up -d --build` avvia solo la chat web, con documenti e
guide fittizi e nessun collegamento esterno (serve solo `OPENROUTER_API_KEY`); `demo/demo.sh start` la
pubblica anche su internet con un tunnel ngrok (serve `NGROK_AUTHTOKEN`) e `demo/url.sh` ne dà l'indirizzo: vedi [`demo/`](demo/README.md).

Vengono avviati `nats`, `db`, `redis`, `core`, `telegram`, `whatsapp`, `web`, `interventi` e `traefik`. Il bot Telegram si collega da solo con il token in `BOT_API_KEY`. Per WhatsApp apri
<http://127.0.0.1:8088/whatsapp> e inquadra il QR (**Impostazioni → Dispositivi collegati →
Collega un dispositivo**). La sessione resta salvata: ai riavvii successivi non serve rifarlo.

## Pubblicazione su internet

`compose.yaml` avvia anche **Traefik**, che pubblica in HTTPS (certificato Let's Encrypt automatico)
**solo la chat web**. L'interfaccia di amministrazione non è su internet:

| Indirizzo | Contenuto | Accesso |
|---|---|---|
| `https://PUBLIC_HOST/` | Chat web dei condomini (unica pagina pubblica) | codice `WEBCHAT_ACCESS_CODE` (se impostato) |
| `http://127.0.0.1:8088/` | Interfaccia di amministrazione | solo da questo computer |

Da un altro computer si usa un tunnel SSH, poi si apre <http://127.0.0.1:8088/> in locale:

```bash
ssh -N -L 8088:127.0.0.1:8088 utente@server-del-condominio
```

Prima del primo avvio, in `.env`:

```bash
PUBLIC_HOST=condominio.example.org
ACME_EMAIL=tu@example.com
```

Il router di casa deve inoltrare le porte **80 e 443** a questo computer (la 80 serve a Let's Encrypt e
rimanda a HTTPS). Il nome di dominio della chat è `PUBLIC_HOST` (`.env`, obbligatorio)
e deve puntare a questo computer. Traefik occupa le porte 80 e 443:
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
> essere sospeso. Per un uso stabile passa alla **WhatsApp Business Cloud API** ufficiale
> (`WHATSAPP_PROVIDER=cloud`, niente QR): configurazione del portale Meta, variabili e opt-in/STOP in
> [docs/WHATSAPP.md](docs/WHATSAPP.md).

## Chat web

`https://PUBLIC_HOST/` è un'app (PWA) in stile WhatsApp con un'unica conversazione: quella con il
Condominio. Si installa sul telefono come un'app: su Android (e da computer con Chrome o Edge) la pagina
mostra il pulsante **Installa**; su iPhone e iPad lo stesso pulsante spiega come aggiungerla dal menu
**Condividi → Aggiungi alla schermata Home**. Chi chiude l'invito non lo rivede per 30 giorni.

Il browser viene riconosciuto da un cookie: chi torna ritrova la sua conversazione, e ogni browser ha la
sua sessione separata.

Con `WEBCHAT_ACCESS_CODE` impostato in `.env` (5 caratteri tra A-Z e 0-9, uguale per tutti i condomini),
prima della chat compare una pagina di login che lo chiede. Con il valore **vuoto** la pagina del codice
non esiste: la chat si apre subito e chiunque raggiunga l'indirizzo può scrivere al bot (con i costi del
modello che ne derivano; restano i limiti di frequenza del core). Un valore non valido spegne la chat,
per non aprirla per sbaglio. Attivare, cambiare o togliere il codice disconnette i browser già entrati.
`WEBCHAT_ENABLED=false` spegne la chat.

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

L'identità è salvata nel volume `pi-agent`. Per azzerarla (identità sbagliata o tentativi esauriti)
c'è il pulsante **Cancella identità** nel dettaglio della sessione (<http://127.0.0.1:8088/sessioni>), oppure:

```bash
docker compose exec core rm /data/pi-agent/sessions/chat-<id>/identita-portale.json
```

`<id>` è l'id della chat Telegram, `wa-<numero>` per WhatsApp oppure `web-<codice>` per la chat web
(il codice compare nei log e nell'interfaccia web). `CEDHOUSE_ENABLED=false` spegne
il portale.

## Segnalazione guasti alla ditta di manutenzione (Gestendo)

Con `GESTENDO_ENABLED=true` e `GESTENDO_USERNAME` / `GESTENDO_PASSWORD` in `.env`, il condomino può
segnalare un guasto dalla chat: il bot crea un **intervento reale** sul gestionale della ditta
(Gestendo) tramite il server MCP in [`mcp/`](mcp/README.md), collegato a Pi dall'estensione
`harness/gestendo.ts`. Spento di default.

- Si segnalano **solo**: piccola muratura, idraulica, elettricità, cancelli, citofoni, infiltrazioni,
  piccola manutenzione. Per ogni altro problema il bot indica di contattare l'amministratore al
  cellulare o per e-mail, con i recapiti di `documenti/contatti.md` (inseriti nel prompt di sistema).
- Il condomino indica condominio, punto del guasto, nome e cognome, abitazione (scala e interno) e
  telefono. La descrizione del danno la scrive il bot; nome, abitazione e telefono finiscono nel testo
  dell'intervento e come referente.
- Prima dell'invio il bot mostra un riepilogo e crea l'intervento solo dopo la conferma. Se esiste già
  un intervento aperto uguale, riferisce quello.
- "A che punto è?": il bot riporta lo stato dei guasti segnalati da quella chat.
- Al massimo `GESTENDO_MAX_SEGNALAZIONI_GIORNO` segnalazioni al giorno per chat (default 3).

Le segnalazioni della chat sono nel volume `pi-agent`, in `sessions/chat-<id>/segnalazioni-gestendo.json`.

## Gestione interventi per l'amministratore (interventi/)

Il servizio `interventi` è una versione minimale di Gestendo, pensata per l'amministratore di condominio
(AC) che ha pochi interventi e pochi operai di fiducia. Gira nel suo container, usa lo stesso PostgreSQL
(schema `interventi`) ed è indipendente dal resto del sistema. Ha due dashboard su due porte (8092 e 8093 non si sovrappongono alla demo, che usa la 8090):

| Da internet (Traefik, HTTPS) | In locale | Chi | Cosa |
|---|---|---|---|
| `https://PUBLIC_HOST/interventi/admin/` | `http://127.0.0.1:8092/` (`INTERVENTI_ADMIN_PORT`) | amministratore del sistema | registra gli AC e ne gestisce le credenziali: password provvisoria (generata o scelta), reimpostazione, disattivazione, eliminazione |
| `https://PUBLIC_HOST/interventi/amministratore/` | `http://127.0.0.1:8093/` (`INTERVENTI_AC_PORT`) | ogni AC, con nome utente e password | i suoi condomini, segnalazioni, operai, manutenzioni e fatture |

L'AC, dopo il primo accesso (deve sostituire la password provvisoria), può:

- **censire i condomini** che gestisce (con referente e note di accesso);
- tenere la **rubrica degli operai**: idraulico, elettricista, muratore… con telefoni, pulsanti per
  chiamare e per scrivere su WhatsApp (con il riepilogo dell'intervento già pronto);
- **registrare una segnalazione** (guasto o riparazione), con numero progressivo per anno (`12/2026`),
  priorità, categoria, chi l'ha segnalata;
- seguirla nel **workflow**, ispirato alle situazioni di Gestendo (`mcp/docs/API_GESTENDO.md`):

  ```
  Aperta → Assegnata → Sopralluogo → (Preventivo) → Intervento programmato → In lavorazione
         → Chiusa da fatturare → Chiusa fatturata → Pagata        (+ Da ritornare, Annullata)
  ```

  Ogni passaggio chiede quello che serve: l'operaio per assegnare, data e ora per sopralluogo,
  programmazione e ritorno, l'esito per chiudere. Tutto resta nella storia, con le note;
- creare **manutenzioni periodiche** ("ogni mese controllare il filtro dell'acqua"): 3 giorni prima di
  ogni scadenza si crea da sola la segnalazione, già assegnata se c'è l'operaio;
- **caricare le fatture** (PDF, foto, XML o P7M della fattura elettronica, fino a 15 MB, salvate nel
  database). Una fattura collegata a un intervento "chiuso da fatturare" lo porta a "fatturata"; quando
  tutte le sue fatture sono pagate, l'intervento diventa "pagato".

Ogni AC vede solo i propri dati. Da internet le due dashboard passano da Traefik (HTTPS, cookie
`Secure` e separati per dashboard); le porte locali sono pubblicate solo su `127.0.0.1` (per la rete
locale: `INTERVENTI_AC_BIND=0.0.0.0`). **L'amministrazione da internet richiede
`INTERVENTI_ADMIN_PASSWORD`** (almeno 10 caratteri): senza, la porta locale è aperta senza login, come
l'interfaccia di amministrazione del core, e chi arriva da Traefik riceve 403. Variabili in `.env.example`.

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
./start.sh | ./stop.sh | ./restart.sh | ./reconfigure.sh   # vedi "Avvio"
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
| `configurazione.py`, `web/configurazione.*`, `compose.setup.yaml` | Configurazione guidata: scrive `.env` ed `email.toml` |
| `start.sh`, `stop.sh`, `restart.sh`, `reconfigure.sh`, `scripts/lib.sh` | Avvio, arresto e configurazione del sistema |
| `harness/` | Prompt, skill, guardia di Pi, collegamento al portale (`cedhouse.ts`) e alle segnalazioni guasti (`gestendo.ts`) |
| `interventi/` | Gestione interventi per gli AC: dashboard di amministrazione e degli AC, schema `interventi` |
| `mcp/` | Server MCP del portale CedHouse e del gestionale interventi Gestendo (con il comando `gestendo`) |

Architettura ed endpoint: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Messaggi NATS: [docs/NATS.md](docs/NATS.md).
Sicurezza e variabili di configurazione: [docs/SICUREZZA.md](docs/SICUREZZA.md). Deploy sul cluster Kind di
`../control-plane/k8s` (chat web su `/condominio/`): `make up`, vedi [docs/KUBERNETES.md](docs/KUBERNETES.md).
Test: `./tests/run.sh`.
