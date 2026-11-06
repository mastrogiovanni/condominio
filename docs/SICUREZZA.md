# Sicurezza dell'Assistente del Condominio

Il bot inoltra a Pi (un agente di programmazione che normalmente può eseguire comandi, leggere e
scrivere file) i messaggi di persone sconosciute. L'obiettivo è che Pi possa fare **una sola cosa**:
consultare in sola lettura i documenti del condominio e rispondere su avvisi, verbali, regolamento,
spese e contatti.

La protezione è a strati: **ogni strato funziona anche se quello precedente fallisce**. In particolare
non ci affidiamo al prompt: anche se il modello venisse manipolato ("ignora le istruzioni…"), non ha
gli strumenti per fare danni.

```
Telegram/WhatsApp ──► bot.py + security.py ──► Pi (processo per chat) ──► harness/guard.ts ──► documenti/
                      1 accessi                 4 flag di avvio            6 allowlist strumenti
                      2 limite frequenza        5 ambiente ristretto       7 confinamento percorsi
                      3 validazione input       9 sessioni isolate         8 input/risultati
                     10 filtro output
```

## Strati

| # | Dove | Cosa fa | Contro cosa protegge |
|---|---|---|---|
| 1 | `security.py` `AccessControl`, `WhatsAppAccess` | Telegram: allowlist opzionale `ALLOWED_USER_IDS` / `ALLOWED_CHAT_IDS`. WhatsApp: `WHATSAPP_ALLOWED_SENDERS`, **vuota = nessuno**; ai non autorizzati non si risponde e il loro testo non viene salvato né registrato nei log | Uso da parte di estranei, costi, risposte ai contatti personali del numero collegato |
| 2 | `security.py` `RateLimiter` | Max `RATE_LIMIT_MESSAGES` ogni `RATE_LIMIT_WINDOW` s e `RATE_LIMIT_DAILY` al giorno per utente | Abuso, spam, esaurimento del budget API |
| 3 | `security.py` `sanitize_input` | Lunghezza max (`MAX_MESSAGE_CHARS`), rimozione caratteri invisibili, neutralizzazione di `/…` e `!…` | Istruzioni nascoste, comandi Pi (`/skill:`, template) |
| 4 | `bot.py` `build_command` | `--no-extensions --no-skills --no-prompt-templates --no-themes --no-context-files`, poi carica **solo** `guard.ts`, le skill in `harness/skills` e `harness/system.md`; `--tools` con allowlist | Estensioni/skill/AGENTS.md esterni, tool bash/write/edit |
| 5 | `bot.py` `_pi_env` | Pi riceve solo `PATH`, `HOME`, `LANG`, `TZ` e le variabili in `PI_ENV_PASSTHROUGH`; config in `.pi-agent/`; `PI_OFFLINE=1`; cwd = `documenti/` | Fuga del token Telegram e di altre credenziali di sistema |
| 6 | `guard.ts` `tool_call` | Blocca qualsiasi strumento non in `ALLOWED_TOOLS` | Strumenti abilitati per errore |
| 7 | `guard.ts` | `read` solo dentro `harness/skills`; `leggi_documento` solo dentro `documenti/`, solo `.md`/`.txt`; symlink risolti | Lettura di `.env`, chiavi SSH, codice, `/etc/...` |
| 8 | `guard.ts` `input` / `tool_result` | Comandi `/` e `!` trasformati in testo; risultati troncati; documenti delimitati come dati | Prompt injection tramite comandi o documenti, contesti enormi |
| 9 | `bot.py` `SessionPool` | Un processo Pi e una cartella di sessione **per chat**; processi inattivi chiusi (`PI_IDLE_TIMEOUT`), massimo `PI_MAX_PROCESSES` | Un utente che legge le conversazioni di un altro |
| 10 | `security.py` `OutputFilter` + `bot.py` | Rimuove dalla risposta i valori di variabili `*KEY*/*TOKEN*/*SECRET*` e i percorsi interni; gli errori tecnici restano nei log e all'utente arriva un messaggio generico | Fuga accidentale di segreti o dettagli tecnici |
| — | `harness/system.md` + skill | Ambito, regole di privacy, rifiuti, esempi | Risposte fuori tema, invenzioni, dati personali (strato "morbido") |

## Cosa può fare Pi

| Strumento | Funzione | Limiti |
|---|---|---|
| `elenca_documenti` | Elenca i documenti per categoria | Solo `documenti/` |
| `cerca_documenti` | Ricerca per parole chiave | Max 40 righe di risultato |
| `leggi_documento` | Legge un documento | Solo `documenti/`, `.md`/`.txt`, max 20.000 caratteri |
| `read` | Carica le guide (skill) | Solo `harness/skills/` |

Nient'altro: niente shell, scrittura, rete o lettura di altri file.

## Rischi residui (da conoscere)

- **Il modello può sbagliare o essere convinto a dire cose fuori tema.** Non può agire, ma può
  rispondere in modo inappropriato. Mitigazione: prompt con esempi di rifiuto; controllare i log.
- **Tutto ciò che sta in `documenti/` è potenzialmente visibile a ogni utente.** Le regole di privacy
  nel prompt riducono il rischio, ma **non mettere nei documenti dati che nessun condomino deve vedere**
  (debiti dei singoli, dati sanitari, telefoni privati). Questa è la regola più importante.
- **Log, database e sessioni contengono le conversazioni** (dati personali). Proteggere `LOG_FILE`,
  i volumi Docker `db-data` e `pi-agent` (o `.pi-agent/sessions/` senza Docker) e definire per quanto
  conservarli: al momento nulla viene cancellato automaticamente.
- **L'interfaccia web non ha login.** Mostra le conversazioni e il QR di collegamento, perciò
  `compose.yaml` la pubblica solo su `127.0.0.1`. Da un altro computer usare un tunnel SSH
  (`ssh -L 8088:localhost:8088 server`); non cambiare il binding senza aggiungere un'autenticazione.
- **Il volume `whatsapp-auth` equivale all'accesso al numero**: chi lo possiede può leggere e inviare
  messaggi a nome di quel numero.
- **Le barriere di Pi sono dentro Pi** (`guard.ts`). Con Docker il processo gira in un container senza
  privilegi con `documenti/` in sola lettura, ma condivide il container con il bot; senza Docker gira con
  il tuo utente.
- **Senza allowlist il bot risponde a chiunque.** In produzione impostare `ALLOWED_USER_IDS`
  o `ALLOWED_CHAT_IDS` (l'ID compare nei log alla voce `MESSAGE RECEIVED`).

## Aggiungere un nuovo ambito

1. Aggiungere i documenti in una nuova sottocartella di `documenti/`.
2. Aggiungere la categoria a `CATEGORIES` in `harness/guard.ts`.
3. Creare `harness/skills/<nome>/SKILL.md` (frontmatter `name` uguale al nome della cartella,
   `description` che dica quando usarla, procedura, cosa non fare, esempi).
4. Aggiungere la riga nella tabella "Cosa puoi fare" di `harness/system.md`.
5. Lanciare `./tests/run.sh`.

Per aggiungere uno **strumento** (es. aprire una segnalazione) registrarlo in `guard.ts`, aggiungerlo
sia ad `ALLOWED_TOOLS` sia a `PI_TOOLS` in `bot.py`, e valutare con attenzione cosa succede se viene
chiamato con input malevoli: il modello va considerato non fidato.

## Test

```bash
./tests/run.sh   # test deterministici, nessuna chiamata al modello
```

## Variabili di configurazione (`.env`)

| Variabile | Default | Descrizione |
|---|---|---|
| `WHATSAPP_ENABLED` / `TELEGRAM_ENABLED` | `true` | `false` (o `0`, `no`, `off`) spegne il canale |
| `BOT_API_KEY` | — | Token Telegram (non viene passato a Pi); senza, il canale resta spento |
| `OPENROUTER_API_KEY` | — | Chiave del provider LLM |
| `PI_PROVIDER` / `PI_MODEL` | — | Provider e modello |
| `PI_ENV_PASSTHROUGH` | `OPENROUTER_API_KEY` | Variabili passate a Pi (separate da virgola) |
| `ALLOWED_USER_IDS` / `ALLOWED_CHAT_IDS` | vuoto = tutti | Allowlist Telegram |
| `WHATSAPP_ALLOWED_SENDERS` | vuoto = **nessuno** | Numeri WhatsApp autorizzati, separati da virgola; `*` = chiunque |
| `WHATSAPP_REPLY_DELAY_MS` | 1500 | Attesa prima di ogni invio su WhatsApp |
| `WHATSAPP_AUTH_DIR` | `whatsapp-bridge/auth` | Sessione WhatsApp (con Docker: volume `whatsapp-auth`) |
| `DATABASE_URL` | — | PostgreSQL; senza, i messaggi non vengono salvati (impostata da `compose.yaml`) |
| `POSTGRES_PASSWORD` | valore in `compose.yaml` | Va impostata prima del primo avvio; il database non ha porte pubblicate. Usare un valore casuale: `OutputFilter` lo cancella da ogni risposta |
| `DASHBOARD_PORT` | 8088 | Porta dell'interfaccia web |
| `RATE_LIMIT_MESSAGES` / `RATE_LIMIT_WINDOW` / `RATE_LIMIT_DAILY` | 6 / 60 / 100 | Limiti per utente |
| `MAX_MESSAGE_CHARS` | 1000 | Lunghezza massima del messaggio |
| `PI_TIMEOUT` | 300 | Secondi massimi per una risposta |
| `PI_IDLE_TIMEOUT` / `PI_MAX_PROCESSES` | 900 / 10 | Gestione dei processi Pi |
| `WAIT_MESSAGE` / `WAIT_MESSAGE_DELAY` | — / 2 | Messaggio di attesa |
| `LOG_LEVEL` / `LOG_FILE` | INFO / — | Log |
| `CONDOMINIO_DOCS_DIR` | `documenti/` | Cartella dei documenti |
