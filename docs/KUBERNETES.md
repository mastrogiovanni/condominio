# Kubernetes (Kind di control-plane/k8s)

> **Più amministratori.** Le impostazioni dell'admin partono da `.env` (copiato nel cluster la prima volta), quelle degli amministratori sono nel database: `make admin` apre l'interfaccia dell'admin
> (<http://127.0.0.1:8086/>), `make dashboard` quella degli amministratori. `email.toml` e le variabili dei canali nel
> Secret `condominio-env` non servono più. Le chat web sono su `/condominio/c/<nome utente>/`.

In alternativa a docker compose, l'Assistente gira sul cluster Kind di
[`../control-plane/k8s`](../../control-plane/k8s), accanto a sprar, con lo stesso schema:
il cluster espone solo Contour, ogni app aggiunge il proprio percorso su `ingress-root`.

| | docker compose | Kubernetes |
|---|---|---|
| Chat web dei condomini | `https://PUBLIC_HOST/` (Traefik) | `https://INGRESS_HOST/condominio/` (Contour) |
| Amministrazione | `http://127.0.0.1:8088/` | `make dashboard` → `http://127.0.0.1:8088/` |
| Dati | volumi Docker | `../data-plane/condominio/` |
| Configurazione e segreti | `.env` | lo stesso `.env`, copiato nel Secret `condominio-env` |

## Avvio

```bash
cd ../control-plane/k8s && make up          # cluster, Contour, namespace k8s-local (una volta)
cd ../../condominio && make up              # immagini, manifest, include /condominio
```

`make up` costruisce un'immagine per target del Dockerfile (`condominio-core`, `-telegram`,
`-whatsapp`, `-web`; `-email` con `WITH_EMAIL=1`), la carica nel registry locale di Kind
(`USE_REGISTRY=0` per `kind load`), crea il Secret `condominio-db` con una password casuale e
il Secret `condominio-env` dal `.env`,
copia `documenti/` in `../data-plane/condominio/documenti`, prepara i servizi (sotto), applica
`manifests/` e aggiunge l'include `/condominio` su `ingress-root`.

## Servizi: condivisi del control plane o propri

PostgreSQL, Redis e NATS hanno in `config.toml` un `mode`: `auto` (default) lo usa condiviso se il control
plane lo abilita (`[services.<nome>] enabled = true`, per NATS anche `jetstream = true`), `shared`
sempre all'indirizzo indicato, `local` sempre quello proprio del condominio.

| Servizio | Indirizzo in `config.toml` | Cosa fa `make up` con quello condiviso |
|---|---|---|
| PostgreSQL | `host`, `port`, `database`, `user`, `admin_*` | utente e database (default `condominio`, password del Secret `condominio-db`) creati da `psql` in `admin_pod`, senza accesso per gli altri utenti |
| Redis | `url` (`/<n>` = database), `password_secret` | solo l'URL con la password; le chiavi hanno il prefisso `documento:` |
| NATS | `url`, `token_secret` | solo l'URL con il token |

Gli altri restano del condominio (`manifests/local/<servizio>`, nomi fissi `condominio-*`).
Indirizzi e credenziali arrivano ai pod dal Secret `condominio-endpoints`, riscritto a ogni
`make up`; `make services-info` mostra la scelta in uso.

Passando un servizio al control plane `make up` toglie il deployment proprio, ma i suoi dati in
`../data-plane/condominio/` (`db`, `redis`, `nats`) restano e **non vengono copiati**:
il database condiviso parte vuoto, e l'archivio dei documenti anche. Con `mode = "local"` si
torna ai dati di prima.

Il Redis condiviso ha `maxmemory` con politica `allkeys-lru` (config del control plane): pieno,
scarta chiavi, comprese quelle dell'archivio dei documenti.

Altri comandi: `make status`, `make logs S=web`, `make redeploy` (ricostruisce),
`make redeploy-fast` (solo manifest e riavvio), `make down` (i dati restano), `make config`.

## Configurazione: config.toml

Come `../control-plane/k8s/config.toml`, [`config.toml`](../config.toml) è l'unica fonte di
`make up`: cluster e namespace, cartella dei dati, registry e tag delle immagini, percorso
`/condominio`, servizio e-mail e soprattutto gli **indirizzi di PostgreSQL, Redis e NATS**
con i Secret delle loro credenziali. La configurazione dell'app non sta qui ma in `.env` (sotto). Le chiavi vuote prendono i valori del control plane (i
default stanno in `scripts/kind_config.py`); `make config` stampa la configurazione effettiva.
A ogni `make` il file diventa `.config.mk` (ignorato da git), incluso dal Makefile.

Per una volta si può cambiare un valore da riga di comando (`make up SHARED_REDIS=0 WITH_EMAIL=1`)
o usare un altro file (`make up CONFIG=altro.toml`). Nel file non vanno segreti: solo riferimenti
`namespace/secret/chiave`. Docker compose non lo legge.

## Configurazione: .env

Configurazione e segreti dell'app (chiavi LLM, token dei bot, codice della chat web, credenziali
CedHouse e Gestendo...) stanno nello stesso `.env` di docker compose (catalogo in
[`.env.example`](../.env.example), elenco completo in [SICUREZZA.md](SICUREZZA.md)). A ogni
`make up` o `make redeploy-fast` il file diventa il Secret `condominio-env` (apici esterni e
commenti tolti, come fa compose); `make up ENV_FILE=altro.env` ne usa un altro.

Come in compose, il core riceve tutte le variabili, mentre ogni bot riceve solo quelle del proprio
canale (`manifests/base/bots.yaml`, `web.yaml`). Finché un canale non è abilitato il suo bot resta
fermo senza errori. Dopo una modifica al `.env`: `make redeploy-fast`.

**Attenzione:** non tenere accesi insieme lo stack compose e quello del cluster con gli stessi
canali abilitati: Telegram accetta un solo bot in ascolto per token e la sessione WhatsApp è una.
Anche Traefik di compose e Kind vogliono le porte 80 e 443.

## Chat web sotto /condominio

Contour inoltra `/condominio/...` senza togliere il prefisso. Il server della chat lo gestisce
con `WEBCHAT_CONTEXT_ROOT=/condominio` (impostato in `manifests/base/web.yaml`): pagine e API
stanno sotto `/condominio/`, `/condominio` rimanda a `/condominio/`, il cookie vale solo per
`/condominio/`. La PWA usa solo percorsi relativi, quindi la stessa immagine funziona anche alla
radice del sito (compose, dove la variabile non è impostata).

La route ha `authPolicy.disabled: true`: se su `ingress-root` è attiva la Basic Auth del cluster
(`make auth`), la chat ne resta fuori, perché i condomini non hanno quelle credenziali e la chat
ha già il suo codice d'accesso. Controllare con `make status` che l'HTTPProxy `condominio` sia
`valid`. Lo stream `/api/events` (Server-Sent Events) ha `timeoutPolicy.response: infinity`.

L'interfaccia di amministrazione (porta 8080 del core) non ha nessuna route: solo
`make dashboard`, che la apre su 127.0.0.1.

## Cosa c'è nel cluster

Namespace `k8s-local`, tutto con prefisso `condominio-` ed etichetta
`app.kubernetes.io/part-of=condominio`:

- solo per i servizi non condivisi: `condominio-db` (PostgreSQL), `condominio-redis` (archivio documenti), `condominio-nats` (JetStream);
- `condominio-core`, `condominio-telegram`, `condominio-whatsapp`, `condominio-web`,
  facoltativo `condominio-email` (`WITH_EMAIL=1`, Secret `condominio-email-config` da `email.toml`).

I container del condominio girano come utente `node` (1000), senza capability e senza
escalation di privilegi; core e WhatsApp hanno `shareProcessNamespace` al posto di
`init: true`. Per i servizi propri le NetworkPolicy replicano le reti di compose: database e
Redis solo dal core. I servizi condivisi di `k8s-services`
non hanno NetworkPolicy (li gestisce il control plane): lì l'isolamento è dato dalle credenziali
(utente PostgreSQL proprio), mentre la password Redis
e il token NATS sono comuni a tutte le app del cluster.
