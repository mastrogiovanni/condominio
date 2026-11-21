# Sicurezza dell'Assistente del Condominio

Il bot inoltra a Pi (un agente di programmazione che normalmente può eseguire comandi, leggere e
scrivere file) i messaggi di persone sconosciute. L'obiettivo è che Pi possa fare **una sola cosa**:
consultare in sola lettura i documenti del condominio e rispondere su avvisi, verbali, regolamento,
spese e contatti.

La protezione è a strati: **ogni strato funziona anche se quello precedente fallisce**. In particolare
non ci affidiamo al prompt: anche se il modello venisse manipolato ("ignora le istruzioni…"), non ha
gli strumenti per fare danni.

```
Telegram/WhatsApp/web ──► bot_*.py ──► coda ──► core.py + security.py ──► Pi (processo per chat) ──► harness/guard.ts ──► documenti/
                         1 accessi    0 container   2 limite frequenza   4 flag di avvio            6 allowlist strumenti
                                        separati    3 validazione input  5 ambiente ristretto       7 confinamento percorsi
                                                   10 filtro output      9 sessioni isolate         8 input/risultati
```

## Strati

Strato 0, `compose.yaml`: ogni bot ha il suo container e riceve **solo** le variabili del proprio
canale (token Telegram, allowlist, codice della chat web). Chiavi del provider LLM, credenziali
CedHouse e Gestendo e password del database arrivano solo al core; il database è raggiungibile solo dal core.
Le credenziali IMAP (`email.toml`) arrivano solo al container `email`, come secret in sola
lettura; il servizio crea bozze e non invia posta. NATS non ha porte pubblicate. Il core non si fida di ciò che arriva dalla coda: messaggi malformati
o con `chat_id` non valido (diventa il nome della cartella di sessione) vengono scartati.

| # | Dove | Cosa fa | Contro cosa protegge |
|---|---|---|---|
| 1 | `security.py` `AccessControl`, `WhatsAppAccess` | Telegram: allowlist opzionale `ALLOWED_USER_IDS` / `ALLOWED_CHAT_IDS`. WhatsApp: `WHATSAPP_ALLOWED_SENDERS`, **vuota = nessuno**; ai non autorizzati non si risponde e il loro testo non viene salvato né registrato nei log | Uso da parte di estranei, costi, risposte ai contatti personali del numero collegato |
| 1b | `webchat.py` | Chat web: cookie casuale firmato (HMAC, `HttpOnly`, `SameSite=Strict`), codice d'accesso `WEBCHAT_ACCESS_CODE` (5 caratteri A-Z/0-9; vuoto = chat aperta senza pagina del codice) con blocco dopo 10 tentativi errati per IP; ogni cookie vede solo la propria conversazione; solo richieste JSON (niente CSRF da form); server separato dall'interfaccia di amministrazione | Lettura delle conversazioni altrui, uso da parte di estranei |
| 2 | `security.py` `RateLimiter` | Max `RATE_LIMIT_MESSAGES` ogni `RATE_LIMIT_WINDOW` s e `RATE_LIMIT_DAILY` al giorno per utente | Abuso, spam, esaurimento del budget API |
| 3 | `security.py` `sanitize_input` | Lunghezza max (`MAX_MESSAGE_CHARS`), rimozione caratteri invisibili, neutralizzazione di `/…` e `!…` | Istruzioni nascoste, comandi Pi (`/skill:`, template) |
| 4 | `pi_harness.py` `build_command` | `--no-extensions --no-skills --no-prompt-templates --no-themes --no-context-files`, poi carica **solo** `guard.ts`, le skill in `harness/skills` e `harness/system.md` (con i recapiti di `documenti/contatti.md` al posto di `{{CONTATTI}}`); `--tools` con allowlist | Estensioni/skill/AGENTS.md esterni, tool bash/write/edit |
| 5 | `pi_harness.py` `_pi_env` | Pi riceve solo `PATH`, `HOME`, `LANG`, `TZ` e le variabili in `PI_ENV_PASSTHROUGH`; config in `.pi-agent/`; `PI_OFFLINE=1`; cwd = `documenti/` | Fuga del token Telegram e di altre credenziali di sistema |
| 5b | `pi_harness.py` `ensure_openrouter_zdr` | All'avvio scrive in `models.json` di Pi (`.pi-agent/`, in Docker `/data/pi-agent`) `providers.openrouter.compat.openRouterRouting = {"zdr": true, "data_collection": "deny"}`: ogni richiesta a OpenRouter porta il campo `provider` che ammette solo endpoint a conservazione zero (Zero Data Retention) che non raccolgono dati; se nessuno è disponibile OpenRouter rifiuta la richiesta. Il resto del file resta com'è. Vedi [../SECURITY.md](../SECURITY.md) | Conservazione dei messaggi dei condomini o loro uso per l'addestramento da parte dei fornitori del modello |
| 6 | `guard.ts` `tool_call` | Blocca qualsiasi strumento non in `ALLOWED_TOOLS` | Strumenti abilitati per errore |
| 7 | `guard.ts` | `read` solo dentro `harness/skills`; `leggi_documento` solo dentro `documenti/`, solo `.md`/`.txt`; symlink risolti | Lettura di `.env`, chiavi SSH, codice, `/etc/...` |
| 8 | `guard.ts` `input` / `tool_result` | Comandi `/` e `!` trasformati in testo; risultati troncati; documenti delimitati come dati | Prompt injection tramite comandi o documenti, contesti enormi |
| 9 | `pi_harness.py` `SessionPool` | Un processo Pi e una cartella di sessione **per chat**; processi inattivi chiusi (`PI_IDLE_TIMEOUT`), massimo `PI_MAX_PROCESSES` | Un utente che legge le conversazioni di un altro |
| 10 | `security.py` `OutputFilter` + `core.py` | Rimuove dalla risposta i valori di variabili `*KEY*/*TOKEN*/*SECRET*` e i percorsi interni; gli errori tecnici restano nei log e all'utente arriva un messaggio generico | Fuga accidentale di segreti o dettagli tecnici |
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
- **L'interfaccia di amministrazione non ha un login suo.** Mostra le conversazioni e il QR di
  collegamento, e permette di cancellare l'identità o i messaggi di una chat (solo richieste `DELETE`
  dalla stessa origine, contro il CSRF). Per questo **non è pubblicata su internet**: Traefik instrada
  solo la chat web, e la porta `DASHBOARD_PORT` è legata a `127.0.0.1`, quindi la raggiunge solo chi è
  su questo computer (da remoto: tunnel SSH). Non cambiare il binding e non aggiungere etichette Traefik
  al servizio `core`.
- **Il volume `whatsapp-auth` equivale all'accesso al numero**: chi lo possiede può leggere e inviare
  messaggi a nome di quel numero.
  Con la Cloud API (`WHATSAPP_PROVIDER=cloud`) lo stesso vale per `WHATSAPP_ACCESS_TOKEN`; con
  `WHATSAPP_APP_SECRET` si possono falsificare notifiche al webhook pubblico, che rifiuta quelle non
  firmate. Il volume contiene anche il registro dei consensi (`whatsapp-consent.json`). Vedi
  [WHATSAPP.md](WHATSAPP.md).
- **Le barriere di Pi sono dentro Pi** (`guard.ts`). Con Docker il processo gira in un container senza
  privilegi con `documenti/` in sola lettura, ma condivide il container con il bot; senza Docker gira con
  il tuo utente.
- **Il codice della chat web è breve** (5 caratteri, circa 60 milioni di combinazioni): il blocco dopo
  10 tentativi errati per IP lo protegge dai tentativi a raffica, ma non da chi lo riceve da un condomino.
  Il limite di frequenza vale per cookie: cancellando i cookie se ne ottiene uno nuovo. Il codice è condiviso tra tutti i condomini, non identifica la persona: per il
  portale CedHouse vale lo stesso avvertimento del README.
- **Le segnalazioni guasti creano interventi reali** presso la ditta di manutenzione
  (`GESTENDO_ENABLED=true`). Nome e telefono di chi segnala sono dichiarati in chat e non verificati:
  chiunque possa scrivere al bot può inviare segnalazioni, al massimo `GESTENDO_MAX_SEGNALAZIONI_GIORNO`
  al giorno per chat, ciascuna dopo un riepilogo confermato. Al modello arrivano solo `segnala_guasto` e
  `stato_segnalazioni` (le segnalazioni della sua chat): ricerca e dettaglio degli interventi, che
  contengono nomi e telefoni di altri, non sono esposti.
- **Chi ha il cookie ha la conversazione**: chi usa lo stesso browser (o ne copia il cookie) vede la
  chat e, se il condomino si è identificato, i suoi dati del portale. Il segreto che firma i cookie è in
  `pi-agent/webchat/secret` (o `WEBCHAT_SECRET`).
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
sia ad `ALLOWED_TOOLS` sia a `PI_TOOLS` in `pi_harness.py`, e valutare con attenzione cosa succede se viene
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
| `WHATSAPP_PROVIDER` | `baileys` | `cloud` = WhatsApp Business Cloud API (variabili `WHATSAPP_ACCESS_TOKEN`, `_PHONE_NUMBER_ID`, `_APP_SECRET`, `_VERIFY_TOKEN`: [WHATSAPP.md](WHATSAPP.md)) |
| `WHATSAPP_OPTIN` | `off` | `notice` informativa al primo contatto, `required` serve ACCETTO; STOP/AVVIA sempre attivi |
| `WHATSAPP_REPLY_DELAY_MS` | 1500 | Attesa prima di ogni invio su WhatsApp |
| `WHATSAPP_AUTH_DIR` | `whatsapp-bridge/auth` | Sessione WhatsApp (con Docker: volume `whatsapp-auth`) |
| `DATABASE_URL` | — | PostgreSQL, **obbligatoria** per il core: è il registro che evita di elaborare due volte un messaggio (impostata da `compose.yaml`) |
| `NATS_URL` | `nats://localhost:4222` | Coda dei messaggi (impostata da `compose.yaml`) |
| `NATS_DUPLICATE_WINDOW` | 86400 | Secondi in cui JetStream scarta i messaggi ripubblicati con lo stesso id |
| `CORE_CONCURRENCY` | `PI_MAX_PROCESSES` | Messaggi elaborati in parallelo dal core |
| `CORE_MAX_ATTEMPTS` | 5 | Elaborazioni interrotte (crash del core) dopo cui si risponde con il messaggio di errore |
| `OUT_MAX_ATTEMPTS` | 50 | Tentativi di consegna falliti (con attesa crescente fino a 5 minuti) prima che un bot rinunci; finché il canale è scollegato non si consumano |
| `WEBCHAT_DATA_DIR` | `.pi-agent/webchat` | Conversazioni della chat web (con Docker: volume `webchat-data`) |
| `POSTGRES_PASSWORD` | valore in `compose.yaml` | Va impostata prima del primo avvio; il database non ha porte pubblicate. Usare un valore casuale: `OutputFilter` lo cancella da ogni risposta |
| `DASHBOARD_PORT` | 8088 | Porta dell'interfaccia di amministrazione, solo su `127.0.0.1` |
| `WEBCHAT_ENABLED` | `true` | `false` spegne la chat web |
| `WEBCHAT_PORT` | 8089 | Porta della chat web (con Docker è raggiungibile solo da Traefik) |
| `WEBCHAT_CONTEXT_ROOT` | (vuoto) | Prefisso della chat web, es. `/condominio` dietro Contour (docs/KUBERNETES.md); vuoto = radice del sito |
| `WEBCHAT_WELCOME_FILE` | (vuoto) | File con il messaggio di benvenuto mostrato all'apertura di ogni nuova conversazione (demo: `demo/benvenuto.md`); vuoto = nessun benvenuto |
| `WEBCHAT_TRUST_PROXY` | `false` (`true` in `compose.yaml`) | Legge l'IP del client da `X-Forwarded-For`: solo dietro un proxy |
| `PUBLIC_HOST` | — (obbligatoria) | Nome pubblicato da Traefik per la chat web |
| `ACME_EMAIL` | — (obbligatoria) | E-mail per Let's Encrypt |
| `WEBCHAT_ACCESS_CODE` | (vuoto) | Codice di 5 caratteri (A-Z, 0-9) chiesto nella pagina di login della chat web. Vuoto = nessuna pagina del codice, chat aperta a chiunque la raggiunga (`/api/login` risponde 404); un valore non valido spegne la chat; cambiarlo invalida i cookie emessi |
| `WEBCHAT_SECRET` | generato in `WEBCHAT_DATA_DIR/secret` | Chiave che firma i cookie della chat web |
| `RATE_LIMIT_MESSAGES` / `RATE_LIMIT_WINDOW` / `RATE_LIMIT_DAILY` | 6 / 60 / 100 | Limiti per utente |
| `MAX_MESSAGE_CHARS` | 1000 | Lunghezza massima del messaggio |
| `PI_TIMEOUT` | 300 | Secondi massimi per una risposta |
| `PI_IDLE_TIMEOUT` / `PI_MAX_PROCESSES` | 900 / 10 | Gestione dei processi Pi |
| `WAIT_MESSAGE` / `WAIT_MESSAGE_DELAY` | — / 300 | Messaggio di attesa, inviato solo se la risposta non è arrivata entro WAIT_MESSAGE_DELAY secondi |
| `LOG_LEVEL` / `LOG_FILE` | INFO / — | Log |
| `CONDOMINIO_DOCS_DIR` | `documenti/` | Cartella dei documenti |
| `CONDOMINIO_SKILLS_DIR` | `harness/skills/` | Cartella delle guide (skill) caricate da Pi; il tool `read` è confinato qui |
| `CONDOMINIO_SYSTEM_APPEND` | (vuoto) | File aggiunto in fondo a `harness/system.md` (demo: `demo/contesto.md`), dopo la sostituzione di `{{CONTATTI}}` |
