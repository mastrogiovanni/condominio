# Assistente del Condominio

Un assistente che risponde ai condomini su Telegram, WhatsApp e in una chat web installabile sul telefono.
Lo usano **più amministratori** insieme: ognuno ha le sue credenziali, le sue impostazioni e vede solo i suoi
dati.

| Chi | Dove | Cosa fa |
|---|---|---|
| **Admin** (chi gestisce il sistema) | `http://127.0.0.1:8086/` | Database, modello AI e chiavi, WhatsApp, limiti, log. Crea gli amministratori e associa i numeri |
| **Amministratore** | `http://127.0.0.1:8088/` | Entra con nome utente e password. Le sue conversazioni, i suoi documenti, le sue impostazioni (canali, numeri, CedHouse, Gestendo, e-mail) |
| **Condomino** | WhatsApp, Telegram, `https://PUBLIC_HOST/c/<amministratore>/` | Fa domande |

## Per iniziare

Serve [Docker](https://docs.docker.com/engine/install/) con il plugin `docker compose`.

```bash
./condominio start
```

La prima volta crea da solo il file `.env` e costruisce le immagini (alcuni minuti). Poi:

1. apri <http://127.0.0.1:8086/> e scegli la password dell'admin;
2. imposta modello AI e canali;
3. in **Amministratori** crea chi userà il sistema: riceve nome utente e password;
4. l'amministratore entra da <http://127.0.0.1:8088/>.

Per pubblicare la chat su internet imposta anche dominio ed e-mail, poi `./condominio restart`
([dettagli](docs/GUIDA.md#pubblicazione-su-internet)).

## Comandi

| | Sistema | Demo | Gestione interventi |
|---|---|---|---|
| Avvia | `./condominio start` | `./condominio demo start` | `./condominio interventi start` |
| Ferma | `./condominio stop` | `./condominio demo stop` | `./condominio interventi stop` |
| Riavvia | `./condominio restart` | `./condominio demo restart` | `./condominio interventi restart` |
| Stato e indirizzi | `./condominio status` | `./condominio demo status` | `./condominio interventi status` |
| Log | `./condominio logs` | `./condominio demo logs` | `./condominio interventi logs` |

- `./condominio demo url` dà l'indirizzo pubblico della demo. `./condominio demo reset` ne cancella i dati.
- La demo richiede `OPENROUTER_API_KEY`, e per andare su internet `NGROK_AUTHTOKEN` (in `.env`): vedi [docs/DEMO.md](docs/DEMO.md).
- Il sistema comprende già la gestione interventi: `interventi` serve a usarla da sola.
- `./condominio test` esegue i test; `./condominio help` elenca tutto.

## Struttura

| Cartella | Contenuto |
|---|---|
| `src/condominio/` | Codice Python, un modulo per servizio (`python -m condominio.core`); `interventi/` è la gestione interventi |
| `src/mcp/` | Server MCP di CedHouse e Gestendo, con le loro dipendenze |
| `scripts/` | Tutti gli script; `./condominio` è un collegamento a `scripts/condominio` |
| `docs/` | Documentazione |
| `tests/` | Test |
| `web/`, `webchat/` | Pagine delle dashboard e della chat |
| `harness/` | Prompt, guide ed estensioni di Pi |
| `whatsapp-bridge/` | Ponte WhatsApp (Node) |
| `demo/` | Documenti e guide della demo |
| `documenti/` | Documenti degli amministratori, in `documenti/<nome utente>/` |
| `manifests/`, `Makefile`, `config.toml` | Kubernetes |

## Documentazione

[Guida completa](docs/GUIDA.md) · [Architettura](docs/ARCHITECTURE.md) · [Sicurezza](docs/SICUREZZA.md) ·
[WhatsApp](docs/WHATSAPP.md) · [Coda NATS](docs/NATS.md) · [Kubernetes](docs/KUBERNETES.md) · [Demo](docs/DEMO.md) ·
[Server MCP](docs/mcp/README.md)
