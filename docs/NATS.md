# NATS payloads

> **`user_id`.** Messaggi in arrivo, risposte, eventi e bozze portano l'id dell'amministratore. `0` = mittente non
> riconosciuto su una linea comune; assente = messaggio in coda da prima del passaggio a più amministratori. Le bozze
> sono deduplicate per coppia `user_id` + `id`. I consumatori hanno `max_ack_pending` alto (`MAX_PENDING`): i nuovi
> tentativi di un amministratore non fermano gli altri.

All inter-service traffic goes through one NATS server with JetStream (`NATS_URL`, default
`nats://localhost:4222`; `nats://nats:4222` in Compose). The source of truth is `bus.py`. Every
payload is UTF-8 JSON (`ensure_ascii=False`); timestamps are ISO-8601 UTC with seconds precision
(`2026-11-07T09:15:02+00:00`). See [ARCHITECTURE.md](ARCHITECTURE.md) for the services.

## Overview

| Subject | Kind | Producer | Consumer | Payload |
|---|---|---|---|---|
| `condominio.in.<source>` | JetStream `CONDOMINIO_IN` | channel bot | core (durable `core`, filter `condominio.in.*`) | [Inbound](#inbound) |
| `condominio.out.<source>` | JetStream `CONDOMINIO_OUT` | core | channel bot (durable `bot-<source>`) | [Outbound](#outbound) |
| `condominio.email.draft` | JetStream `CONDOMINIO_EMAIL` | `draft_email.py` or any service | email (durable `email`) | [EmailDraft](#emaildraft) |
| `condominio.event.<source>` | core NATS, best effort | core | channel bot | [Event](#event) |
| `condominio.receipt` | core NATS, best effort | channel bots | core | [Receipt](#receipt) |
| `condominio.email_result` | core NATS, best effort | email | `draft_email.py --wait` | [EmailResult](#emailresult) |
| KV `condominio_status`, key `<source>` | KV bucket | channel bots | core (dashboard) | [Channel status](#channel-status) |

`<source>` is one of `telegram`, `whatsapp`, `web`.

## Streams and consumers

All three streams are created (or updated) by every service at connect time with the same config:

| Setting | Value |
|---|---|
| Retention | `WorkQueue`: a message is removed once acked |
| Storage | `File` |
| Duplicate window | `NATS_DUPLICATE_WINDOW` seconds, default 86400 (24 h) |
| Subjects | `CONDOMINIO_IN`: `condominio.in.*` · `CONDOMINIO_OUT`: `condominio.out.*` · `CONDOMINIO_EMAIL`: `condominio.email.draft` |

Consumers are durable pull consumers (`Bus.pull`):

| Durable | Stream / filter | `max_ack_pending` | Concurrency |
|---|---|---|---|
| `core` | `CONDOMINIO_IN` / `condominio.in.*` | `CORE_CONCURRENCY × 2` (default 20) | `CORE_CONCURRENCY` (default `PI_MAX_PROCESSES` = 10) |
| `bot-telegram` | `CONDOMINIO_OUT` / `condominio.out.telegram` | 8 | 4 |
| `bot-web` | `CONDOMINIO_OUT` / `condominio.out.web` | 8 | 4 |
| `bot-whatsapp` | `CONDOMINIO_OUT` / `condominio.out.whatsapp` | 2 | 1 |
| `email` | `CONDOMINIO_EMAIL` / `condominio.email.draft` | 2 | 1 |

Common settings: `AckPolicy.Explicit`, `ack_wait` 60 s, `max_deliver` unlimited, `DeliverPolicy.All`.

### Processing contract (`bus.consume`)

- Handler returns normally → `ack` (synchronous), and the message leaves the stream.
- Handler raises → `nak` with delay `min(5 × 2^(n-1), 300)` s, where `n` = `num_delivered`
  (5 s, 10 s, 20 s … capped at 5 min).
- While the handler runs → `in_progress` every 20 s, so long Pi calls don't hit `ack_wait`.
- Shutdown mid-handler → immediate `nak` (no delay); crash → redelivered after `ack_wait`.
- Malformed payloads are logged and **acked** (dropped), because retrying cannot fix them.
- A bot consumer stops fetching while `Channel.ready()` is false (e.g. WhatsApp not connected,
  Telegram not logged in), so pending replies don't use up delivery attempts.

### Publishing and deduplication

Reliable publishes wait for the JetStream `PubAck` (timeout 10 s) and set the `Nats-Msg-Id` header.
A republish of the same id within the duplicate window is dropped by the server (`ack.duplicate`).

| Payload | `Nats-Msg-Id` |
|---|---|
| Inbound | `Inbound.id` |
| Outbound | `Outbound.id` (`reply:<inbound id>`) |
| EmailDraft | `email:<EmailDraft.id>` |

Best-effort subjects use plain `nc.publish`: no headers, no acknowledgement, and they are lost if
nobody is subscribed.

## Address format: `reply_to`

`"<source>:<native address>"`, built with `make_reply_to` and parsed with `parse_reply_to` (split on
the first `:`). The core never interprets it; it copies it into the reply.

| Source | Native address | Example |
|---|---|---|
| `telegram` | Telegram chat id | `telegram:123456789` |
| `whatsapp` | WhatsApp JID | `whatsapp:393331234567@s.whatsapp.net` |
| `web` | web chat id | `web:web-3f2a9c0d1e4b5a6978c0d1e2` |

## Payloads

### Inbound

A user message, published by a bot to `condominio.in.<source>` (`bus.Inbound`).

| Field | Type | Required | Description |
|---|---|---|---|
| `id` | string | yes | Stable message id, also used for deduplication and as `messages.msg_id` |
| `reply_to` | string | yes | Destination address, see above; its prefix must equal the subject's `<source>` |
| `chat_id` | string | yes | Conversation id, used as the Pi session folder name (`chat-<chat_id>`). Core rejects values not matching `^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}$` |
| `text` | string \| null | yes | Message text; **null when `allowed` is false** (the text of senders who are not allowed is never queued) |
| `sender` | string \| null | no | Sender id: Telegram user id, WhatsApp phone number (or LID), web chat id |
| `sender_name` | string \| null | no | Display name (Telegram full name / username, WhatsApp push name) |
| `allowed` | bool | no (default `true`) | Access decision made by the bot |
| `notify_blocked` | bool | no (default `false`) | If not allowed: `true` → core replies with "reserved for residents"; `false` → no reply |
| `received_at` | string | no (default now) | ISO-8601 time the bot received it |

Ids and chat ids per source:

| Source | `id` | `chat_id` |
|---|---|---|
| telegram | `telegram:<chat id>:<message id>` | `<chat id>` |
| whatsapp | `whatsapp:<jid>:<Baileys message id>` | `wa-<jid user part, [^0-9A-Za-z_.-] → _>` |
| web | `web:<uuid4 hex>` | `web-<24 hex>` |

Unknown fields are ignored on decode. Example:

```json
{
  "id": "whatsapp:393331234567@s.whatsapp.net:3EB0C4A1F2",
  "reply_to": "whatsapp:393331234567@s.whatsapp.net",
  "chat_id": "wa-393331234567",
  "text": "Quando scade la prossima rata?",
  "sender": "393331234567",
  "sender_name": "Mario",
  "allowed": true,
  "notify_blocked": false,
  "received_at": "2026-11-07T09:15:02+00:00"
}
```

### Outbound

The core's reply, published to `condominio.out.<source>` (`bus.Outbound`, built with `Outbound.answer`).

| Field | Type | Description |
|---|---|---|
| `id` | string | `reply:<inbound id>` |
| `in_reply_to` | string | Inbound `id` |
| `reply_to` | string | Copied from the inbound message |
| `chat_id` | string | Copied from the inbound message |
| `text` | string | Reply text (already passed through `OutputFilter`); may be Markdown |
| `created_at` | string | ISO-8601 |

The core publishes nothing when there is nothing to send: blocked senders with `notify_blocked=false`,
and messages rejected for reasons other than length. A bot drops (acks) an Outbound whose source
differs from its own.

```json
{
  "id": "reply:telegram:123456789:42",
  "in_reply_to": "telegram:123456789:42",
  "reply_to": "telegram:123456789",
  "chat_id": "123456789",
  "text": "La prossima rata scade il 30 novembre.",
  "created_at": "2026-11-07T09:15:20+00:00"
}
```

### Event

Progress hints from the core to `condominio.event.<source>` (`Bus.event`). Best effort.

| Field | Type | Description |
|---|---|---|
| `type` | `"typing"` \| `"wait"` | `typing`: sent when Pi starts. `wait`: sent once if Pi takes longer than `WAIT_MESSAGE_DELAY` (300 s); never sent if the reply arrives first |
| `reply_to` | string | Destination address |
| `chat_id` | string | Conversation id |
| `in_reply_to` | string | Inbound `id` |
| `text` | string \| null | `wait` only: the notice to show (`WAIT_MESSAGE`) |

How each bot handles events: Telegram sends a chat action for `typing` and a message for `wait`;
WhatsApp sends only `wait`; the web chat appends `wait` to the history and turns on the typing
indicator (it turns off on the reply or after 360 s).

```json
{"type": "wait", "reply_to": "web:web-3f2a9c0d1e4b5a6978c0d1e2", "chat_id": "web-3f2a9c0d1e4b5a6978c0d1e2",
 "in_reply_to": "web:9b1f…", "text": "Grazie per la tua domanda! Ci stiamo lavorando, ti rispondiamo tra pochi istanti. ⏳"}
```

### Receipt

Delivery outcome from a bot to `condominio.receipt` (`Bus.receipt`). Best effort; the core stores it in
`messages.delivered_at` / `messages.delivery_error`.

| Field | Type | Description |
|---|---|---|
| `id` | string | Inbound `id` (the Outbound's `in_reply_to`) |
| `ok` | bool | `true` if delivered |
| `error` | string \| null | Reason when giving up: a permanent error (e.g. the user blocked the bot) or `"<n> tentativi falliti: …"` after `OUT_MAX_ATTEMPTS` (50) |

Transient failures produce no receipt; the reply is nak'd and retried.

```json
{"id": "telegram:123456789:42", "ok": false, "error": "Forbidden: bot was blocked by the user"}
```

### EmailDraft

A request to save a draft, published to `condominio.email.draft` (`bus.EmailDraft`).

| Field | Type | Required | Description |
|---|---|---|---|
| `id` | string | yes | Stable request id; the same id never creates a second draft (dedup header `email:<id>` plus an IMAP `Message-ID` search) |
| `subject` | string | yes | Single line (no `\r`/`\n`) |
| `body` | string | yes | Plain-text body. `subject` and `body` cannot both be blank |
| `to` | string[] | no (default `[]`) | Non-empty addresses without line breaks |
| `cc` | string[] | no (default `[]`) | As `to` |
| `bcc` | string[] | no (default `[]`) | As `to` |
| `html` | string \| null | no | Optional HTML alternative |
| `created_at` | string | no (default now) | ISO-8601 |

`validate()` runs on publish and again on consume; invalid requests are dropped and produce no result.

```json
{
  "id": "assemblea-2026-12",
  "subject": "Convocazione assemblea",
  "body": "Gentili condomini, …",
  "to": ["mario.rossi@example.com"],
  "cc": [],
  "bcc": [],
  "html": null,
  "created_at": "2026-11-07T10:00:00+00:00"
}
```

### EmailResult

Outcome of a save attempt, from the email service to `condominio.email_result` (`Bus.email_result`).
Best effort. One is published per attempt.

| Field | Type | Description |
|---|---|---|
| `id` | string | `EmailDraft.id` |
| `ok` | bool | `true` when the draft is in the mailbox |
| `error` | string \| null | Failure reason |
| `folder` | string \| null | IMAP folder used (on success) |
| `existing` | bool | `true` if a draft with the same `Message-ID` was already there |
| `retrying` | bool | `true` when the request stays queued for another attempt; `false` with `ok=false` means it gave up after `EMAIL_MAX_ATTEMPTS` (50) |

```json
{"id": "assemblea-2026-12", "ok": true, "error": null, "folder": "INBOX.Drafts", "existing": false, "retrying": false}
```

### Channel status

Each bot writes its state every 15 s to the KV bucket `condominio_status` (memory storage,
`history=1`, `ttl=60` s) under the key `<source>`. When a bot stops, its key expires and the dashboard
shows the channel as `disabled`. Every value has an `updated` field (Unix time, float) added by
`Bus.put_status`.

| Key | Value |
|---|---|
| `telegram` | `{"state": "connecting"\|"open"\|"error", "username": str\|null, "updated"}` |
| `whatsapp` | `{"state": "connecting"\|"qr"\|"open", "qr": "data:image/png;base64,…"\|null, "me": "<number>"\|null, "allowlist_configured": bool, "updated"}` |
| `web` | `{"state": "open", "updated"}` |
