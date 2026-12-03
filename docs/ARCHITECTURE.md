# Architecture

> **Più amministratori.** Dal passaggio a più amministratori le impostazioni sono nel database (`tenants.py`,
> `impostazioni.py`) e ogni messaggio porta uno `user_id`. C'è un servizio in più, `admin` (porta 8086), e la dashboard
> del core (8088) richiede il login. Dove qui si legge `.env`, `email.toml` o "un solo processo per chat", valgono il
> [GUIDA](GUIDA.md#di-chi-è-un-messaggio) e [SICUREZZA.md](SICUREZZA.md#separazione-tra-amministratori).

The Condominium Assistant answers residents' questions on three channels (Telegram, WhatsApp and a
web chat PWA) by running the Pi coding agent, locked down to read-only tools, over the documents in
`documenti/` and, optionally, the CedHouse portal. A separate service saves e-mail drafts to an IMAP
mailbox.

Each component runs in its own container (`compose.yaml`, one `Dockerfile` target per service) and
talks to the others **only through NATS JetStream**. Payloads are documented in
[NATS.md](NATS.md); security layers in [SICUREZZA.md](SICUREZZA.md).

```mermaid
flowchart TB
  %% Colors = kind of component; boxes with a title = one container (compose service)
  classDef actor fill:#ffffff,stroke:#555,color:#222,stroke-width:2px
  classDef external fill:#eeeeee,stroke:#888,color:#222,stroke-dasharray:4 3
  classDef edge fill:#fde2c8,stroke:#d9822b,color:#222
  classDef connector fill:#d6e9ff,stroke:#2f6fb3,color:#222
  classDef module fill:#dff3e0,stroke:#3c8a40,color:#222
  classDef mcp fill:#e6e0ff,stroke:#5a4bb3,color:#222
  classDef dashboard fill:#fff4bf,stroke:#b38f00,color:#222
  classDef queue fill:#f3dcf5,stroke:#8e3a9a,color:#222
  classDef db fill:#cfe8e8,stroke:#2a7f7f,color:#222
  classDef volume fill:#f5f5f5,stroke:#2a7f7f,color:#222,stroke-dasharray:2 2

  %% ---------------- People ----------------
  RES(["Residents"]):::actor
  OPS(["System operator<br/>on this host / SSH tunnel"]):::actor
  ACU(["Condominium administrators (AC)"]):::actor

  %% ---------------- External services ----------------
  subgraph EXT["External services"]
    TGAPI["Telegram Bot API"]:::external
    WAAPI["WhatsApp<br/>Baileys (WhatsApp Web) or Meta Cloud API"]:::external
    LE["Let's Encrypt"]:::external
    LLM["LLM provider<br/>OpenRouter / ..."]:::external
    CED["CedHouse portal"]:::external
    GES["Gestendo portal"]:::external
    IMAP["IMAP server<br/>Drafts folder"]:::external
  end

  %% ---------------- Edge ----------------
  TRAEFIK["traefik<br/>:80 to :443, HTTPS, routes by Docker labels"]:::edge

  %% ---------------- Connectors (channel bots) ----------------
  subgraph C_TG["telegram container"]
    TG["bot_telegram.py<br/>long polling getUpdates"]:::connector
  end
  subgraph C_WA["whatsapp container"]
    WA["bot_whatsapp.py<br/>whatsapp.py + bridge.js (Baileys)<br/>or whatsapp_cloud.py webhook :8082"]:::connector
  end
  subgraph C_WEB["web container"]
    WEB["bot_web.py / webchat.py<br/>API + Server-Sent Events :8081"]:::connector
    PWA["Resident web chat PWA<br/>webchat/ - public at /"]:::dashboard
  end
  subgraph C_EMAIL["email container - profile email"]
    EMAIL["bot_email.py / mail_drafts.py<br/>saves drafts, never sends"]:::connector
  end
  CLI["draft_email.py CLI"]:::connector

  %% ---------------- Message queue ----------------
  subgraph C_NATS["nats container - JetStream, file storage, no published ports"]
    S_IN[["stream CONDOMINIO_IN<br/>condominio.in.{source}"]]:::queue
    S_OUT[["stream CONDOMINIO_OUT<br/>condominio.out.{source}"]]:::queue
    S_EM[["stream CONDOMINIO_EMAIL<br/>condominio.email.draft"]]:::queue
    BE[["core NATS, best effort<br/>condominio.event.* / receipt / email_result"]]:::queue
    KV[("KV condominio_status<br/>telegram / whatsapp / web")]:::queue
  end

  %% ---------------- Core ----------------
  subgraph C_CORE["core container"]
    CORE["core.py<br/>security.py - store.py<br/>dedup, rate limit, OutputFilter"]:::module
    POOL["pi_harness.py<br/>SessionPool: 1 Pi process per chat"]:::module
    EXTN["Pi extensions harness/<br/>guard.ts - cedhouse.ts - gestendo.ts<br/>skills/ - system.md"]:::module
    CEDMCP["cedhouse-mcp<br/>MCP over stdio + documents.py"]:::mcp
    GESMCP["gestendo-mcp<br/>MCP over stdio"]:::mcp
    ADMIN["Amministratore dashboard<br/>dashboard.py + web/ :8080<br/>127.0.0.1:8088<br/>Conversazioni - Per condominio<br/>Documenti - Impostazioni"]:::dashboard
  end

  %% ---------------- Interventi ----------------
  subgraph C_INT["interventi container"]
    INTMOD["workflow.py - ricorrenze.py<br/>auth.py - db.py"]:::module
    IADM["Interventi admin dashboard<br/>admin.py :8090<br/>127.0.0.1:8092 or /interventi/admin/"]:::dashboard
    IAC["Interventi AC dashboard<br/>ac.py :8091<br/>127.0.0.1:8093 or /interventi/amministratore/"]:::dashboard
  end

  ENV[(".env (admin settings)")]:::volume

  %% ---------------- Databases and volumes ----------------
  subgraph DATA["Databases and volumes"]
    PG[("db - PostgreSQL 17<br/>table messages<br/>schema interventi")]:::db
    REDIS[("redis 7.4 - AOF<br/>downloaded documents archive<br/>internal network documenti")]:::db
    KB[("documenti/<br/>knowledge base, read-only")]:::volume
    SESS[("pi-agent volume<br/>Pi sessions, identity, reports")]:::volume
    DDOC[("documenti-scaricati volume<br/>uuid.pdf + uuid.md")]:::volume
  end

  %% ---------------- Users in ----------------
  RES --> TGAPI
  RES --> WAAPI
  RES -->|"HTTPS"| TRAEFIK
  ACU -->|"HTTPS"| TRAEFIK
  OPS -->|"localhost"| ADMIN
  OPS -->|"localhost"| IADM
  LE -.->|"ACME certificates"| TRAEFIK

  %% ---------------- Edge routing ----------------
  TRAEFIK -->|"/"| PWA
  TRAEFIK -->|"/whatsapp/webhook"| WA
  TRAEFIK -->|"/interventi/admin/"| IADM
  TRAEFIK -->|"/interventi/amministratore/"| IAC
  PWA <--> WEB

  %% ---------------- Channels ----------------
  TGAPI <--> TG
  WAAPI <--> WA

  %% ---------------- Message flow ----------------
  TG & WA & WEB -->|"Inbound"| S_IN
  S_IN -->|"durable core"| CORE
  CORE -->|"Outbound"| S_OUT
  S_OUT -->|"durable bot-{source}"| TG & WA & WEB
  CORE <-.->|"events / receipts"| BE
  BE <-.-> TG & WA & WEB
  TG & WA & WEB -.->|"channel status, QR"| KV

  CLI -->|"EmailDraft"| S_EM
  S_EM -->|"durable email"| EMAIL
  EMAIL -->|"IMAP APPEND"| IMAP
  EMAIL -.->|"email_result"| BE

  %% ---------------- Core internals ----------------
  CORE --> POOL
  POOL -->|"JSONL over stdin/stdout"| EXTN
  POOL -->|"prompts"| LLM
  POOL --> SESS
  EXTN -->|"read-only tools"| KB
  EXTN --> CEDMCP
  EXTN --> GESMCP
  CEDMCP --> CED
  CEDMCP -->|"PDF to Markdown"| LLM
  CEDMCP --> REDIS
  CEDMCP --> DDOC
  GESMCP --> GES
  CORE -->|"messages, receipts"| PG

  ADMIN --> PG
  ADMIN --> SESS
  ADMIN --> REDIS
  ADMIN --> DDOC
  KV -.-> ADMIN

  %% ---------------- Interventi ----------------
  IADM --> INTMOD
  IAC --> INTMOD
  INTMOD -->|"schema interventi"| PG


  %% ---------------- Legend ----------------
  subgraph LEGEND["Legend"]
    direction LR
    L1["connector"]:::connector
    L2["module"]:::module
    L3["MCP server"]:::mcp
    L4["dashboard / UI"]:::dashboard
    L5[["NATS"]]:::queue
    L6[("database")]:::db
    L7[("volume / file")]:::volume
    L8["external"]:::external
  end
```

Solid arrows are durable paths (JetStream, database writes, HTTP); dotted arrows are best-effort
NATS messages and status. Each titled box is one container (`compose.yaml` service).

## Message flow

1. A channel bot receives a user message, decides whether the sender is authorised, and publishes
   an `Inbound` to `condominio.in.<source>`. It acknowledges the message to its channel (Telegram
   offset, HTTP 201) only after JetStream confirms the publish.
2. The core pulls from `condominio.in.*`, checks the database for an earlier result, applies the
   rate limit and input validation, and sends the prompt to the Pi process for that `chat_id`.
   While Pi works it emits `typing` and, after `WAIT_MESSAGE_DELAY` seconds, `wait` events.
3. The core filters the output, saves the reply in PostgreSQL (this marks the message as processed),
   publishes an `Outbound` to `condominio.out.<source>`, and only then acks the inbound message.
4. The bot for that source delivers the reply and acks it, then publishes a delivery receipt that
   the core writes to the database for the dashboard.

Delivery is at-least-once with idempotent handlers: stable message ids plus JetStream deduplication
on the publish side, and the `msg_id` unique index in PostgreSQL on the core side. A crash at any
point causes redelivery, not loss or a second call to Pi.

## Components

### core (`core.py`, target `core`)

| | |
|---|---|
| Role | Consumes inbound messages, runs Pi, publishes replies; hosts the admin dashboard |
| Modules | `core.py`, `pi_harness.py`, `security.py`, `store.py`, `dashboard.py`, `web/`, `harness/`, `mcp/` |
| Consumes | `condominio.in.*` (durable `core`), `condominio.receipt` |
| Publishes | `condominio.out.<source>`, `condominio.event.<source>` |
| Reads | KV bucket `condominio_status` (channel status for the dashboard) |
| Storage | PostgreSQL table `messages`; volume `pi-agent` (Pi sessions in `/data/pi-agent/sessions/chat-<chat_id>/`); `documenti/` mounted read-only |
| Secrets | LLM provider keys, CedHouse/Gestendo credentials (from `.env`); `DATABASE_URL` from `compose.yaml` |
| Port | 8080 internal; published only as `127.0.0.1:${DASHBOARD_PORT:-8088}` (no Traefik route) |

Processing per message (`Core.process`): duplicate check → access (decided by the bot) → rate limit
(first delivery only) → `sanitize_input` → Pi → `OutputFilter` → `store.finish`. Messages that fail
mid-processing are retried up to `CORE_MAX_ATTEMPTS` (default 5) times, after which the user gets a
generic error message. `CORE_CONCURRENCY` defaults to `PI_MAX_PROCESSES` (10).

Message statuses in `messages.status`: `processing`, and the final states `answered`, `error`,
`blocked`, `rate_limited`, `rejected`.

#### Pi harness (`pi_harness.py`, `harness/`)

- One `pi --mode rpc` process per chat (`SessionPool`), JSONL over stdin/stdout, with its own
  `--session-dir`; idle processes are closed after `PI_IDLE_TIMEOUT` (900 s) and each request has a
  `PI_TIMEOUT` (300 s) limit.
- Started with `--no-extensions --no-skills --no-prompt-templates --no-themes --no-context-files`,
  then only `harness/guard.ts`, `harness/skills/`, `harness/system.md` and, when configured,
  `harness/cedhouse.ts` (CedHouse) and `harness/gestendo.ts` (fault reports).
- Working directory `documenti/`; environment limited to `PATH`, `HOME`, `LANG`, `TZ`,
  `PI_ENV_PASSTHROUGH` and the CedHouse and Gestendo variables.
- Allowed tools: `read` (skills only), `elenca_documenti`, `cerca_documenti`, `leggi_documento`
  (defined in `guard.ts`, confined to `documenti/`, `.md`/`.txt` only), plus `identifica_condomino` and
  `portale_*` when CedHouse is enabled, `segnala_guasto` and `stato_segnalazioni` when Gestendo is enabled.

##### Closing conversations (`PiSession.close_reason()`, `close_conversation()`)

To keep the history sent to the model short, a conversation is closed once the resident has what they
asked for. The close happens late, when the next message arrives, so a quick follow-up keeps its context:

- **after a result**: the last reply used a concluding tool successfully (`CONCLUDING_TOOLS`: `leggi_documento`,
  the `portale_*` data tools, `prepara_email_dati_personali`, `segnala_guasto`, `stato_segnalazioni`) and at
  least `CONVERSATION_CLOSE_AFTER_RESULT` seconds (180) have passed. Identification, listings and searches do
  not conclude; a reply that ends with a question resets the flag;
- **after silence**: at least `CONVERSATION_CLOSE_AFTER_IDLE` seconds (1800) since the last reply.

Closing stops the Pi process and starts the next one without `--continue`, so Pi writes a new transcript and
the model sees no earlier messages. Only the identity reaches it, through `harness/cedhouse.ts`
(`identita-portale.json` in the system prompt); attempt counters, the e-mail log and fault reports are
separate files and are not reset. Old transcripts are never moved or deleted: the dashboard keeps showing
them with their costs. State lives in `conversazione.json` in the chat folder: `ultima_attivita`,
`conclusa_da`, `nuova` (the next start skips `--continue` until the first successful reply) and `chiusure`
(last 200: date, reason, closed transcript).

#### CedHouse MCP server (`mcp/`)

`harness/cedhouse.ts` is a minimal MCP client on stdio that starts `cedhouse-mcp`. After the resident
identifies themselves (`identifica_condomino`), the server is pinned to that person and condominium
for the whole chat: the `soggetto`, `destinatario` and `condominio` parameters are hidden from the model.
Tools exposed to the model, prefixed `portale_`: `rate_da_pagare`, `versamenti`,
`ultima_detrazione_fiscale`, `regolamento_condominio`, `elenca_cartelle_documenti`, `elenca_documenti`,
`cerca_documenti`, `scarica_documento`, `elenca_gestioni`, `spese_gestione`, `preventivo_consuntivo`,
`elenco_fatture`, `fornitori_condominio`. Portal API notes are in `mcp/docs/API_CEDHOUSE.md`.

##### Downloaded documents archive (`src/mcp/src/cedhouse_mcp/documents.py`)

Every file downloaded from the portal (`scarica_documento`, `ultima_detrazione_fiscale`,
`regolamento_condominio`, `estratto_rate_pdf`) goes through `DocumentStore.get()`. Who may see a
document is checked by the tool before that call; the archive does not decide permissions.

1. The source (e.g. `{"portale": "cedhouse", "id_allegato": ...}`) is looked up in Redis. If it is
   there, the Markdown stored in Redis is returned, nothing is downloaded or converted, and
   `recuperi_archivio` on the document's hash is incremented.
2. Otherwise the MCP server takes the source's lock (`documento:lock:<sha256>`, expires after 600 s).
   Other chats asking for the same document meanwhile wait for its result instead of downloading it.
3. The file is downloaded and saved as `<uuid>.<ext>` in the `documenti-scaricati` volume.
   Text files (`.md`, `.txt`) are their own Markdown. PDFs and images are converted with one
   request to the harness model on OpenRouter (Gemini 3.1 Flash-Lite, ZDR routing), which also
   reads scanned PDFs; if the request fails, pypdf text is used. The Markdown is stored in Redis
   and as `<uuid>.md`. Conversion runs once per document: an archived document is never sent to
   the model again, even when only pypdf text was extracted.

Redis keys (AOF persistence):

| Key | Content |
|---|---|
| `documento:<uuid>` | hash: `richiedente` (resident or `Amministratore`), `chat_id`, `sorgente` (MCP method and parameters to get it again, JSON), `file_originale`, `file_markdown`, `nome`, `mime`, `conversione` (`originale`, `modello`, `pypdf`, `nessuna`), `modello`, `pagine`, `creato`, `recuperi_archivio` (times served from Redis instead of CedHouse), `ultimo_recupero`... |
| `documento:<uuid>:markdown` | Markdown text of the document (older documents without it are read from `<uuid>.md` and copied here) |
| `documento:sorgente:<sha256>` | UUID of the document with that source |
| `documento:lock:<sha256>` | Lock held while the document is downloaded and converted |
| `documento:<uuid>:accessi` | JSON list of `{richiedente, chat_id, data, fonte}` (`fonte`: `archivio` = served from Redis, `cedhouse` = downloaded), last 1000 requests |

`pi_harness.py` passes `REDIS_URL`, `CONDOMINIO_DOCUMENTS_DIR`, `CONDOMINIO_CHAT_ID` and
`CONDOMINIO_CONVERSION_MODEL` (the harness model without the `openrouter/` prefix) to Pi, and
`harness/cedhouse.ts` passes them, with `OPENROUTER_API_KEY`, to the MCP server. Without `REDIS_URL`
documents are still downloaded and converted, but not archived; if Redis is down the bot keeps working.

#### Gestendo MCP server (`mcp/`): fault reports

`harness/gestendo.ts` reuses the same MCP client to start `gestendo-mcp` (`GESTENDO_ENABLED=true`, off
by default). It exposes only two tools to the model:

- `segnala_guasto` creates a real intervention at the maintenance company, only for the typologies
  piccola muratura, idraulica, elettricità, cancelli, citofoni, infiltrazioni, piccola manutenzione
  (anything else: the resident is told to contact the administrator). The model writes the damage
  description; the resident's name, flat (scala/interno) and phone go into the text and the
  `referente` field. A first call returns a summary; the creation call is accepted only with the
  same data as a summary shown in this conversation. Limit: `GESTENDO_MAX_SEGNALAZIONI_GIORNO`
  (default 3) per chat per day.
- `stato_segnalazioni` returns the status of the interventions reported by this chat (saved in
  `segnalazioni-gestendo.json` in the chat's session directory).

Search, details, technicians and change tracking are not exposed: intervention texts contain names
and phone numbers of other people. Portal notes: `mcp/docs/API_GESTENDO.md`.

### telegram (`bot_telegram.py`, target `telegram`)

| | |
|---|---|
| Role | Long-polls Telegram (`getUpdates`), queues text messages, delivers replies |
| Consumes | `condominio.out.telegram` (durable `bot-telegram`), `condominio.event.telegram` |
| Publishes | `condominio.in.telegram`, `condominio.receipt`, KV `telegram` |
| Config | `BOT_API_KEY` (or `TELEGRAM_BOT_TOKEN`), `ALLOWED_USER_IDS`, `ALLOWED_CHAT_IDS`, `TELEGRAM_ENABLED` |

The update offset advances only after JetStream has stored the message, so Telegram re-sends anything
that was not queued. Commands (`/…`) and non-text messages are ignored. Users who are not on the
allowlist receive a "reserved for residents" message (`notify_blocked=true`). Replies are split into
4096-character chunks. `Forbidden`/`BadRequest` errors are permanent: the reply is dropped and the
receipt carries the error.

### whatsapp (`bot_whatsapp.py`, `whatsapp.py`, `whatsapp-bridge/bridge.js`, `whatsapp_cloud.py`, `whatsapp_consent.py`, target `whatsapp`)

`WHATSAPP_PROVIDER` selects the transport. `cloud` (official WhatsApp Business Cloud API,
`whatsapp_cloud.py`): an aiohttp webhook on `:8082` `/whatsapp/webhook` (published by Traefik on
`PUBLIC_HOST`; GET verification with `WHATSAPP_VERIFY_TOKEN`, POSTs checked against
`X-Hub-Signature-256` with `WHATSAPP_APP_SECRET`, 200 only after JetStream acked so Meta retries
otherwise) and Graph API `POST /<version>/<phone number id>/messages` for replies (service messages
only, inside the 24h window; permanent errors such as `131047` drop the reply). `baileys` (default)
is the bridge described below. Both share the allowlist and `whatsapp_consent.py` (`WHATSAPP_OPTIN`
off/notice/required, STOP/AVVIA, `whatsapp-consent.json` in the data volume). Setup: [WHATSAPP.md](WHATSAPP.md).

| | |
|---|---|
| Role | Runs the Baileys bridge as a subprocess, queues private text messages, delivers replies |
| Consumes | `condominio.out.whatsapp` (durable `bot-whatsapp`, concurrency 1), `condominio.event.whatsapp` (only `wait`) |
| Publishes | `condominio.in.whatsapp`, `condominio.receipt`, KV `whatsapp` (includes the pairing QR) |
| Storage | volume `whatsapp-auth` (Baileys credentials) |
| Config | `WHATSAPP_ALLOWED_SENDERS` (empty = nobody), `WHATSAPP_REPLY_DELAY_MS` (1500), `WHATSAPP_ENABLED` |

The bridge speaks JSONL with `whatsapp.py`:

| Direction | Line |
|---|---|
| bridge → Python | `{"type":"status","state":"connecting\|qr\|open","qr":<data URL\|null>,"me":<number\|null>}` |
| bridge → Python | `{"type":"message","id","jid","sender","name","text"}` |
| bridge → Python | `{"type":"send_result","id","ok","error"}` |
| Python → bridge | `{"type":"send","id","jid","text"}` |

Only text in private chats from other people is forwarded; groups, broadcasts, newsletters and status
updates are dropped in the bridge. Messages from senders who are not allowed are queued with
`text=null` and get no reply. Reply delivery is paused (`ready()` is false) while WhatsApp is not
connected; `**bold**` becomes `*bold*`.

### web (`bot_web.py`, `webchat.py`, `webchat/`, target `web`)

| | |
|---|---|
| Role | Serves the resident chat PWA and its API, queues messages, pushes replies via Server-Sent Events |
| Consumes | `condominio.out.web` (durable `bot-web`), `condominio.event.web` |
| Publishes | `condominio.in.web`, `condominio.receipt`, KV `web` |
| Storage | volume `webchat-data`: one `web-<hash>.jsonl` history per chat, plus the cookie signing `secret` |
| Config | `WEBCHAT_ACCESS_CODE`, `WEBCHAT_SECRET`, `WEBCHAT_TRUST_PROXY`, `WEBCHAT_ENABLED` |
| Port | 8081, routed by Traefik for `Host(PUBLIC_HOST)` |

Identity is an HMAC-signed cookie `condominio_chat` (`HttpOnly`, `SameSite=Strict`, 1 year).
`chat_id = "web-" + sha256(token)[:24]`; the token itself never leaves the browser.

### email (`bot_email.py`, `mail_drafts.py`, `draft_email.py`, target `email`, profile `email`)

| | |
|---|---|
| Role | Saves e-mail drafts to the IMAP Drafts folder; never sends mail |
| Consumes | `condominio.email.draft` (durable `email`, concurrency 1) |
| Publishes | `condominio.email_result` |
| Secrets | `email.toml` mounted as the Docker secret `email_config` (only this container) |

Each draft gets a stable `Message-ID` derived from the request id and an `X-Condominio-Draft-Id`
header; before appending, the service searches the folder for that `Message-ID`, so a redelivered
request does not create a second draft. Failed attempts are retried with backoff up to
`EMAIL_MAX_ATTEMPTS` (50, about 4 hours). Requests are submitted with the CLI:

```
docker compose exec email /app/.venv/bin/python draft_email.py --to a@example.com --subject "…" --body "…" [--wait 30]
```

### Infrastructure

| Service | Image | Notes |
|---|---|---|
| `nats` | `nats:2.14.10-alpine` | `-js -sd /data`, volume `nats-data`, monitoring on 8222 (healthcheck only), no published ports |
| `db` | `postgres:17.12-alpine` | volume `db-data`, reachable only from the core |
| `redis` | `redis:7.4-alpine` | AOF persistence (`appendfsync everysec`) plus snapshots, volume `redis-data`, only on the internal `documenti` network shared with the core, no published ports |
| `traefik` | `traefik:v3.3` | ports 80/443, HTTP→HTTPS redirect, ACME HTTP challenge, routes by Docker labels |

All application containers run as `node`, with `cap_drop: ALL` and `no-new-privileges`. Bots receive
only their own channel's variables. For local development without Docker:
`docker compose up -d nats db`, then `./condominio dev core|telegram|whatsapp|web|email`.

## HTTP endpoints

### Resident web chat (`web`, port 8081, public at `https://${PUBLIC_HOST}/`)

All `/api/*` calls except `/api/session` and `/api/login` need a valid cookie (otherwise `401`).
`POST` bodies must be `application/json` (otherwise `415`); the maximum request size is 64 KiB.

| Method | Path | Request | Response |
|---|---|---|---|
| GET | `/api/session` | – | `{"authorized": bool, "needs_code": bool}`; sets or renews the cookie when no access code is configured or the cookie is valid |
| POST | `/api/login` | `{"code": "…"}` | `{"authorized": true}` and the cookie; `403` for a wrong code, `429` after 10 failures per IP in 10 min |
| GET | `/api/messages` | – | `{"messages": [Message…] (last 300), "typing": bool}` |
| POST | `/api/messages` | `{"text": "…"}` (≤ 4000 chars) | `201` with the stored `Message`; `400` empty, `413` too long, `503` when NATS did not accept it |
| GET | `/api/events` | `Last-Event-ID` header or `?after=<id>` | `text/event-stream`: missed `message` events, then `typing`, then live events; `: ping` every 20 s; `429` above 5 streams per chat |
| GET | `/`, `/app.js`, `/style.css`, `/sw.js`, `/manifest.webmanifest`, `/icon.svg`, `/icon-192.png`, `/icon-512.png` | – | Static PWA files (fixed list) |

`Message` = `{"id": int, "from": "user"|"bot", "text": str, "ts": ISO-8601, "msg_id"?: str (user), "reply_to"?: str (bot reply: inbound id)}`.
SSE events: `event: message` (data = `Message`, `id:` = message id) and `event: typing` (`{"typing": bool}`).
All responses carry a strict CSP, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`.

### Amministratore dashboard (`core`, port 8080; `http://127.0.0.1:8088/`, login required)

One panel, `web/configurazione.html`: sections Conversazioni, Per condominio and Documenti (`web/gestione.js`)
next to the settings (`web/configurazione.js`). Every request is for the logged-in amministratore. Tokens, costs,
models and tool calls are not served here: see the admin endpoints below. Every JSON response has
`Cache-Control: no-store`.

| Method | Path | Response |
|---|---|---|
| GET | `/` | `web/configurazione.html`: the whole panel. `/configurazione`, `/conversazioni`, `/condomini`, `/documenti` redirect to it |
| GET | `/*.css`, `/*.js` | Only the names in `dashboard.ASSETS` |
| GET | `/api/status` | `{"state", "qr", "me", "allowlist_configured"` (WhatsApp)`, "telegram": {"state","username"}, "web": {"state"}, "database": bool}`; a channel whose KV entry has expired reports `"disabled"` |
| GET | `/api/conversations` | `[{"chat","file","updated","user_messages","first_request","chiusura"}]`, newest first; `chiusura` = `{"data","motivo"}` for a closed conversation, `null` for the current one |
| GET | `/api/conversations/{chat}/{file}` | `{"messages": [{"role": "user"\|"bot", "text", "timestamp", "error"?}], "identity": {"soggetto","condominio","tentativi","data"} \| null, "can_clear": bool}`: each request and the final reply only (no tools, reasoning or intermediate text) |
| GET | `/api/people` | `[{"key","soggetto","condominio","identificato","chats": [{"chat","canale","updated"}],"conversazioni","messaggi","updated","ultimo": {"role","text","timestamp","error"?} \| null}]`, newest first. Chats are grouped by the CedHouse identity (`identita-portale.json`, same building + name = one person, even across channels); a chat without identity is its own entry with `soggetto`/`condominio` `null` |
| GET | `/api/chats/{chat}/conversation` | `{"conversazioni": [{"file","chat","canale","started","chiusura","messages": [as /api/conversations]}]}`, oldest first; `404` for an unknown chat |
| GET | `/api/documents` | `{"configurato": bool, "documenti": [{"uuid","nome","mime","richiedente","chat_id","sorgente","file_originale","file_markdown","conversione","modello","errore_conversione","pagine","dimensione_byte","creato","recuperi_archivio","ultimo_recupero","accessi"}]}`, newest first; `503` if Redis is down |
| GET | `/api/documents/{uuid}` | The same fields plus `"markdown"` (text from Redis, else from `<uuid>.md`, or `null`), `"originale_disponibile"` and `"accessi"` (last 200 requests, newest first) |
| GET | `/api/documents/{uuid}/originale` | The original file. PDF, images and plain text inline (images and text with a sandboxing CSP); anything else, or `?scarica=1`, as an attachment. Always `nosniff` |
| GET | `/api/documents/{uuid}/markdown` | The Markdown version as a `.md` attachment |
| DELETE | `/api/chats/{chat}/identity` | Removes only `identita-portale.json`: `{"removed": bool}` |
| DELETE | `/api/chats/{chat}/messages` | Removes every Pi transcript (`*.jsonl`) of the chat; identity and fault reports stay: `{"removed_files": n}` |

The document endpoints accept only lowercase UUIDs and read only `<uuid>.<ext>` files inside
`CONDOMINIO_DOCUMENTS_DIR`: the paths stored in Redis are never opened as they are.

Both `DELETE`s accept only `chat-<id>` folders, refuse other origins (`Origin` / `Sec-Fetch-Site`, `403`) and run
inside `SessionPool.exclusive()`: the chat's Pi process is stopped and kept stopped while the files go,
otherwise it would rewrite the identity and the context it holds in memory (`409` if a reply takes over 30 s).

### Session details (`admin`, port 8086; only `http://127.0.0.1:8086/`, admin login)

Page **Dettaglio sessioni** (`web/sessioni.js`): choose the amministratore, then a session. Read-only: the
`admin` container mounts the `pi-agent` volume `:ro`. `404` for an unknown amministratore or file.

| Method | Path | Response |
|---|---|---|
| GET | `/api/amministratori/{id}/sessioni` | `[{"chat","file","size","started","updated","cwd","models","user_messages","assistant_messages","tool_calls","tool_errors","errors","first_request","tokens","cost","chiusura"}]`, newest first |
| GET | `/api/amministratori/{id}/sessioni/{chat}/{file}` | `{"summary": {…}, "entries": [Pi JSONL entries], "identity": {…} \| null}`; only `*.jsonl` names inside that amministratore's sessions |

## Persistent state

| Where | What |
|---|---|
| `nats-data` | JetStream streams `CONDOMINIO_IN`, `CONDOMINIO_OUT`, `CONDOMINIO_EMAIL` and consumer state |
| `db-data` | `messages` table: the dedup registry (`msg_id` unique) and the history shown in the dashboard |
| `pi-agent` | Pi configuration and per-chat sessions (one transcript per conversation, closed ones kept), `conversazione.json`, CedHouse identity and Gestendo reports per chat |
| `whatsapp-auth` | Baileys session (deleted automatically when the device is unlinked from the phone) |
| `webchat-data` | Web chat histories and the cookie signing secret |
| `traefik-certs` | `acme.json` |
| `redis-data` | Redis AOF and snapshots: metadata of the downloaded documents |
| `documenti-scaricati` | Downloaded documents: `<uuid>.<ext>` (original) and `<uuid>.md` (Markdown) |
| `documenti/` (bind, read-only) | Knowledge base: `avvisi/`, `regolamento/`, `spese-e-scadenze/`, `verbali-assemblee/` |
