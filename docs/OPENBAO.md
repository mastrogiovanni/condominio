# OpenBao: segreti e configurazione

Tutta la configurazione dell'assistente (token Telegram, chiavi LLM, credenziali CedHouse e Gestendo,
codice della chat web, password di `/admin`, limiti...) sta in [OpenBao](https://openbao.org), il
fork open source di HashiCorp Vault, che gira nel suo container (`openbao`). I file `.env` e
`mcp/.env` contengono solo il riferimento al server.

Restano fuori da OpenBao: `email.toml` (credenziali IMAP, montato come secret nel solo container
`email`) e le credenziali per entrare in OpenBao stesso (cartella `openbao/`, vedi sotto).

## In breve

```bash
scripts/bao up                          # avvia OpenBao e poi tutto lo stack (al posto di docker compose up -d)
scripts/bao compose logs -f core        # qualsiasi comando docker compose (al posto di docker compose ...)
scripts/bao get telegram                # mostra un percorso
scripts/bao set webchat WEBCHAT_ACCESS_CODE=K7P2Q
scripts/bao set telegram BOT_API_KEY    # chiede il valore senza mostrarlo
scripts/bao compose restart telegram    # i servizi leggono i segreti all'avvio: riavviare dopo una modifica
scripts/bao ui                          # indirizzo dell'interfaccia web e come entrare
scripts/bao shell                       # shell con la CLI "bao" già autenticata
scripts/bao help                        # tutti i comandi
```

> **Perché `scripts/bao compose` e non `docker compose`?** `compose.yaml` usa alcune variabili
> (`ACME_EMAIL`, `DASHBOARD_BASIC_AUTH`, `PUBLIC_HOST`...) che ora stanno in OpenBao. `scripts/bao`
> le legge e poi chiama `docker compose` con gli stessi argomenti. Un `docker compose` diretto si
> ferma con il messaggio "Avvia con scripts/bao".

## Come funziona

```
                       ┌──────────────── openbao (container) ─────────────────┐
 scripts/bao ─────────►│ motore KV "condominio":                              │
 (token root o AppRole │   compose  llm  cedhouse  gestendo  telegram          │
  "compose")           │   whatsapp  webchat  email  common  core  mcp         │
                       │ AppRole + policy: ogni servizio legge solo i suoi     │
                       └───────▲──────────────▲───────────────▲───────────────┘
                               │ login AppRole all'avvio (role_id + secret_id)
                        core ──┘     telegram ┘  whatsapp, web, email ...
```

- **`openbao`**: il server. Dati cifrati nel volume `openbao-data` (storage Raft integrato, un
  nodo). API e interfaccia web su `http://127.0.0.1:8200`, solo da questo computer; i container la
  raggiungono come `http://openbao:8200`. Configurazione in `openbao/config.hcl`.
- **`openbao-init`** (`openbao/bootstrap.sh`): al primo avvio inizializza OpenBao; a ogni avvio lo
  sblocca e crea o aggiorna motore KV, policy e AppRole; poi resta acceso e lo ri-sblocca se il
  server riparte (es. dopo un riavvio del computer). Gli altri servizi partono solo quando è
  `healthy`.
- **I servizi** (`core`, `telegram`, `whatsapp`, `web`, `email`) all'avvio fanno il login AppRole
  con le credenziali montate come Docker secret in `/run/secrets/`, leggono i loro percorsi e
  mettono i valori nelle variabili d'ambiente (`openbao_env.py`, chiamato da `config.py`). Se
  OpenBao non risponde ritentano per 60 secondi, poi si fermano e Docker li riavvia.
- **Policy**: ogni AppRole può solo *leggere* i propri percorsi. Il bot Telegram non può leggere la
  chiave LLM né le credenziali CedHouse, come prima con le variabili separate in `compose.yaml`; ora
  in più i segreti non compaiono in `docker inspect`.

### Percorsi e chi li legge

| Percorso | Contenuto | Letto da (AppRole) | Dopo una modifica |
|---|---|---|---|
| `compose` | `PUBLIC_HOST`, `ACME_EMAIL`, `DASHBOARD_BASIC_AUTH`, `DASHBOARD_PORT`, `POSTGRES_PASSWORD`, `COMPOSE_PROFILES` | `compose` (scripts/bao) | `scripts/bao up` |
| `llm` | `OPENROUTER_API_KEY` (o altre `*_API_KEY`), `PI_PROVIDER`, `PI_MODEL`, `PI_*` | `core` | `scripts/bao compose restart core` |
| `cedhouse` | `CEDHOUSE_ENABLED`, `CEDHOUSE_USERNAME`, `CEDHOUSE_PASSWORD`, `CEDHOUSE_PHPSESSID`, `CEDHOUSE_BASE_URL` | `core`, `mcp` | restart `core` |
| `gestendo` | `GESTENDO_ENABLED`, `GESTENDO_USERNAME`, `GESTENDO_PASSWORD`, `GESTENDO_AMMINISTRATORE`, `GESTENDO_MAX_SEGNALAZIONI_GIORNO` | `core`, `mcp` | restart `core` |
| `core` | limiti e parametri: `RATE_LIMIT_*`, `MAX_MESSAGE_CHARS`, `CORE_*`... | `core` | restart `core` |
| `telegram` | `BOT_API_KEY`, `TELEGRAM_ENABLED`, `ALLOWED_USER_IDS`, `ALLOWED_CHAT_IDS` | `telegram` | restart `telegram` |
| `whatsapp` | `WHATSAPP_ENABLED`, `WHATSAPP_ALLOWED_SENDERS`, `WHATSAPP_REPLY_DELAY_MS` | `whatsapp` | restart `whatsapp` |
| `webchat` | `WEBCHAT_ENABLED`, `WEBCHAT_ACCESS_CODE`, `WEBCHAT_SECRET` | `web` | restart `web` |
| `email` | `EMAIL_ENABLED` | `email` | restart `email` |
| `common` | `LOG_LEVEL`, `LOG_FILE` | tutti tranne `compose` e `mcp` | restart dei servizi |
| `mcp` | impostazioni dei server MCP avviati a mano: `CEDHOUSE_SOGGETTO`, `CEDHOUSE_CONDOMINIO`, `CEDHOUSE_SOLO_DATI_PERSONALI`, `GESTENDO_SOLA_LETTURA`... | `mcp` | — |

Il catalogo completo, con le spiegazioni, è in [`openbao/variabili.example.env`](../openbao/variabili.example.env);
i default in [`SICUREZZA.md`](SICUREZZA.md#variabili-di-configurazione). Le variabili impostate
esplicitamente in `compose.yaml` (`NATS_URL`, `DATABASE_URL`, `WEBCHAT_TRUST_PROXY`...) hanno la
precedenza su OpenBao. Un percorso assente viene ignorato.

### File nella cartella `openbao/`

| File | Cosa | In git |
|---|---|---|
| `config.hcl` | configurazione del server | sì |
| `bootstrap.sh` | script di `openbao-init` | sì |
| `variabili.example.env` | catalogo delle variabili | sì |
| `init/unseal.key` | **chiave di sblocco**: senza, i dati cifrati sono persi per sempre | **no** |
| `init/root.token` | **token root**: accesso completo a OpenBao | **no** |
| `approle/<servizio>/role_id`, `secret_id` | credenziali AppRole di ogni servizio (montate nei container come secret) | **no** |

I file sono creati con permessi `600` per l'uid `1000`: è l'utente `node` dei container, che deve
poterli leggere, e di solito anche il tuo. Se il tuo utente ha un altro uid, `scripts/bao` non potrà
leggerli: usarlo con `sudo -E`.

> **Fare subito una copia di `openbao/init/unseal.key` e `openbao/init/root.token`** in un posto
> sicuro fuori da questo computer (gestore di password). Se si perde la chiave di sblocco e il volume
> `openbao-data` resta, i segreti non sono più recuperabili: andrebbero reimpostati da zero.

## Prima installazione

```bash
cp .env.example .env && chmod 600 .env
cp mcp/.env.example mcp/.env            # solo se si usano i server MCP fuori da Docker
scripts/bao up openbao                  # avvia solo OpenBao: crea openbao/init e openbao/approle
# impostare i valori, a scelta:
#  a) tutti insieme da un file (poi cancellarlo)
cp openbao/variabili.example.env /tmp/variabili.env && chmod 600 /tmp/variabili.env
$EDITOR /tmp/variabili.env
scripts/bao import-env /tmp/variabili.env && rm /tmp/variabili.env
#  b) uno alla volta
scripts/bao set compose ACME_EMAIL=tu@example.com PUBLIC_HOST=mastrogiovanni.ddns.net
scripts/bao set compose DASHBOARD_BASIC_AUTH    # incollare l'output di: docker run --rm httpd:2.4-alpine htpasswd -nbB admin 'password'
scripts/bao set telegram BOT_API_KEY
# poi avviare tutto
scripts/bao up --build
```

## Migrazione da `.env` (installazione esistente)

```bash
scripts/bao up openbao          # avvia e prepara OpenBao; il resto dello stack continua a girare
scripts/bao import-env --dry-run   # mostra dove andrà ogni variabile (solo i nomi)
scripts/bao import-env          # scrive in OpenBao .env e mcp/.env, li salva in *.pre-openbao e li riscrive
scripts/bao up --build --force-recreate   # ricrea i servizi, che ora leggono da OpenBao
scripts/bao compose logs core telegram web whatsapp | grep -i openbao   # "caricate N variabili"
rm .env.pre-openbao mcp/.env.pre-openbao  # quando tutto funziona
```

Le variabili vuote non vengono importate. Ripetere `import-env` su altri file aggiunge o sostituisce
solo le chiavi presenti nel file.

## Entrare in OpenBao

### Interfaccia web

1. `scripts/bao ui` mostra indirizzo e istruzioni.
2. Aprire <http://127.0.0.1:8200/ui/> (solo da questo computer). Da un altro computer, con un
   tunnel SSH: `ssh -L 8200:127.0.0.1:8200 utente@questo-computer`, poi la stessa pagina.
3. Metodo **Token**, incollare il contenuto di `openbao/init/root.token`.
4. **Secrets Engines → condominio/**: un percorso per riga; si aprono, si modificano (**Create new
   version**) e si vede la cronologia delle versioni.

### Riga di comando

```bash
scripts/bao shell               # shell nel container, BAO_TOKEN già impostato
bao kv list condominio/
bao kv get condominio/llm
bao kv patch condominio/llm PI_MODEL=openrouter/<fornitore>/<modello>
bao kv rollback -version=2 condominio/llm     # torna a una versione precedente
bao kv metadata get condominio/llm            # cronologia delle versioni
```

Oppure, senza entrare nel container: `scripts/bao get|set|unset|paths` (vedi `scripts/bao help`).
Con la CLI `bao` installata sul computer bastano `export BAO_ADDR=http://127.0.0.1:8200` e
`export BAO_TOKEN=$(cat openbao/init/root.token)`.

## Operazioni comuni

**Cambiare un valore.** `scripts/bao set <percorso> CHIAVE=valore` (o dall'interfaccia web), poi
riavviare chi lo legge (tabella sopra). Esempio: nuovo numero WhatsApp autorizzato:

```bash
scripts/bao set whatsapp WHATSAPP_ALLOWED_SENDERS=393331234567,393407654321
scripts/bao compose restart whatsapp
```

**Eliminare una chiave.** `scripts/bao unset <percorso> CHIAVE`.

**Sblocco manuale.** Se `openbao/init/unseal.key` non c'è (vedi "Più sicurezza" sotto), dopo ogni
riavvio del computer OpenBao resta sigillato e i servizi non partono: `scripts/bao unseal` chiede la
chiave. `scripts/bao status` mostra `Sealed true/false`.

**Revocare le credenziali di un servizio** (es. sospetto furto di `openbao/approle/telegram/`):

```bash
scripts/bao cli write auth/approle/role/telegram/secret-id/destroy secret_id="$(cat openbao/approle/telegram/secret_id)"
rm openbao/approle/telegram/secret_id
scripts/bao compose restart openbao-init   # crea un nuovo secret_id
scripts/bao compose restart telegram
```

`scripts/bao cli <argomenti>` esegue un comando `bao` qualsiasi come amministratore.

**Registro di audit.** Ogni accesso ai segreti (chi, quale percorso, quando; i valori sono sostituiti
da HMAC) finisce nei log del container: `scripts/bao compose logs openbao`.

**Backup.** Copia di sicurezza dei dati cifrati (serve anche `openbao/init/unseal.key` per usarla):

```bash
scripts/bao shell
bao operator raft snapshot save /tmp/openbao.snap && exit
docker cp "$(scripts/bao compose ps -q openbao)":/tmp/openbao.snap ./openbao-$(date +%F).snap
```

Ripristino: `bao operator raft snapshot restore -force /tmp/openbao.snap` dopo averlo copiato nel
container.

**Avvio senza Docker** (`./run.sh core|telegram|...`): servono `.env` con `BAO_ADDR` e OpenBao
avviato (`scripts/bao up openbao`); `run.sh` imposta `BAO_ROLE` e il servizio usa le credenziali in
`openbao/approle/<servizio>/`. I server MCP avviati a mano (`cd mcp && uv run cedhouse-mcp`,
`gestendo stato`...) usano l'AppRole `mcp` indicato in `mcp/.env`.

## Sicurezza: cosa cambia e cosa no

Migliora:

- i segreti non sono più in file di testo sparsi né nella configurazione dei container
  (`docker inspect` mostra solo indirizzo e ruolo);
- ogni servizio può leggere solo i propri percorsi (policy), e i token durano 5 minuti;
- ogni lettura finisce nel registro di audit; ogni modifica crea una versione recuperabile;
- un solo posto da aggiornare e da proteggere, con interfaccia web.

Non cambia:

- **chi ha accesso a questo computer con il tuo utente** può leggere `openbao/init/` e
  `openbao/approle/` e quindi i segreti, come prima poteva leggere `.env`. Lo stesso vale per chi
  controlla Docker (gruppo `docker` = root di fatto);
- l'HTTP tra container e OpenBao è in chiaro sulla rete interna di Docker; la porta 8200 è
  pubblicata solo su `127.0.0.1`. Non cambiare il binding e non esporla con Traefik.

### Più sicurezza (facoltativo)

1. **Togliere la chiave di sblocco dal disco.** Copiarla altrove, poi `rm openbao/init/unseal.key`.
   Dopo ogni riavvio del computer servirà `scripts/bao unseal` (i bot restano fermi finché non lo si
   fa). In cambio, chi copia il volume `openbao-data` o il disco non può leggere i segreti.
2. **Togliere il token root dal disco.** Copiarlo altrove, poi `rm openbao/init/root.token`.
   `openbao-init` non aggiornerà più policy e AppRole (serve solo se si aggiungono servizi) e i
   comandi di `scripts/bao` chiederanno `BAO_TOKEN` nell'ambiente:
   `BAO_TOKEN=... scripts/bao get llm`. Per un nuovo token root:
   [`bao operator generate-root`](https://openbao.org/docs/commands/operator/generate-root/).
3. **TLS** su OpenBao, se un giorno i servizi gireranno su più computer.

## Problemi frequenti

| Sintomo | Causa e soluzione |
|---|---|
| `docker compose ...` si ferma con "Avvia con scripts/bao" | Usare `scripts/bao compose ...` o `scripts/bao up` |
| `secret file ... openbao/approle/... not found` | OpenBao non è ancora stato preparato: `scripts/bao up openbao`, poi `scripts/bao up` |
| Servizi in riavvio continuo, log "OpenBao non pronto" / `HTTP 503` | OpenBao sigillato: `scripts/bao status`, poi `scripts/bao unseal` |
| `HTTP 403 ... permission denied` | Il ruolo non può leggere quel percorso: controllare `BAO_ROLE` del servizio e la tabella dei percorsi |
| `HTTP 400 ... invalid role or secret ID` | Credenziali AppRole non valide: `rm openbao/approle/<servizio>/secret_id`, `scripts/bao compose restart openbao-init <servizio>` |
| Un valore modificato non ha effetto | I servizi leggono OpenBao solo all'avvio: riavviarli; e una variabile impostata in `compose.yaml` ha la precedenza |
| `openbao-init` non diventa `healthy` | `scripts/bao compose logs openbao openbao-init` |
