# CedHouse MCP

Server [MCP](https://modelcontextprotocol.io) che dà a un assistente AI (Claude Code, Claude
Desktop, il bot del condominio...) accesso in **sola lettura** al portale condomini CedHouse Suite
dello studio dell'amministratore (default `https://studiodistefano.cedhousesuite.it`, configurabile
con `CEDHOUSE_BASE_URL`).

Il server serve a rispondere a domande come queste:

| Domanda | Strumento |
|---|---|
| *Quali rate devo pagare?* | `rate_da_pagare` |
| *Quali versamenti vi risultano?* | `versamenti` |
| *Mi può spedire l'ultima detrazione fiscale?* | `ultima_detrazione_fiscale` (scarica il PDF) |
| *Cosa dice il regolamento di condominio su…?* | `regolamento_condominio` |
| *A che IBAN devo pagare?* | `info_portale`, `rate_da_pagare` (campo `conti_per_il_pagamento`: intestazione del conto e IBAN, sempre in coppia) |
| *Mi mandate l'estratto delle mie rate?* | `estratto_rate_pdf` |
| *C'è una circolare sul riscaldamento? Quando è l'assemblea?* | `cerca_documenti`, `scarica_documento` |
| *Quanto si è speso per le pulizie nel 2025?* | `spese_gestione`, `preventivo_consuntivo`, `elenco_fatture` |

Il funzionamento del portale (endpoint, parametri, formati) è descritto in
[docs/API_CEDHOUSE.md](docs/API_CEDHOUSE.md).

## Installazione

Serve [uv](https://docs.astral.sh/uv/) con Python 3.12 o successivo.

```bash
cd mcp
uv sync
cp .env.example .env     # riferimento a OpenBao (BAO_ROLE=mcp): vedi ../docs/OPENBAO.md
uv run cedhouse-mcp      # avvio su stdio (per verificare che parta: Ctrl+C per uscire)
```

### Configurazione (OpenBao oppure variabili d'ambiente)

I server leggono `mcp/.env`, poi il `.env` del progetto, poi la cartella corrente; infine OpenBao
([../docs/OPENBAO.md](../docs/OPENBAO.md)) riempie le variabili ancora vuote. Le variabili d'ambiente
hanno la precedenza. Con `BAO_ROLE=mcp` (in `mcp/.env`) si leggono i percorsi `cedhouse` e
`gestendo` (credenziali, condivise con il bot in Docker) e `mcp` (impostazioni solo locali, es.
`CEDHOUSE_SOGGETTO`, `CEDHOUSE_SOLO_DATI_PERSONALI`, `GESTENDO_SOLA_LETTURA`):

```bash
scripts/bao set mcp CEDHOUSE_SOLO_DATI_PERSONALI=true    # dalla cartella del progetto
```

Nel bot in Docker i server MCP ricevono le variabili dal core e non leggono OpenBao.

| Variabile | Descrizione |
|---|---|
| `CEDHOUSE_USERNAME`, `CEDHOUSE_PASSWORD` | credenziali del portale. Il server fa login da solo e rifà il login quando la sessione scade. **Consigliato.** |
| `CEDHOUSE_PHPSESSID` | in alternativa: il cookie `PHPSESSID` di una sessione aperta nel browser. Scade, e va aggiornato a mano. |
| `CEDHOUSE_BASE_URL` | indirizzo del portale dello studio. Default: `https://studiodistefano.cedhousesuite.it`. |
| `CEDHOUSE_CONDOMINIO` | condominio predefinito (nome o id). Se manca, si usa il primo dell'elenco. |
| `CEDHOUSE_SOGGETTO` | **modalità condomino**: limita rate, versamenti e documenti personali a questa persona (vedi *Privacy*). |
| `CEDHOUSE_SOLO_DATI_PERSONALI` | `true` nasconde gli strumenti con dati di tutti i condomini. Vale `true` di default se `CEDHOUSE_SOGGETTO` è impostato. |
| `CEDHOUSE_DOWNLOAD_DIR` | cartella dei file scaricati. Default: `~/.cache/cedhouse-mcp/downloads`. |
| `CEDHOUSE_TRANSPORT` | `stdio` (default) oppure `http` (streamable HTTP su `CEDHOUSE_HOST:CEDHOUSE_PORT`, default `127.0.0.1:8765`). |
| `CEDHOUSE_LOG_LEVEL` | `WARNING` (default), `INFO`, `DEBUG`. I log vanno su stderr. |

> Se si usa il cookie di un browser aperto: la sessione è **condivisa**. Quando il server cambia
> condominio o soggetto, la stessa modifica compare nel browser, e viceversa. Con utente e password
> il server ha una sessione tutta sua.

### Registrazione in Claude Code

```bash
claude mcp add cedhouse -- uv run --directory /percorso/condominio/mcp cedhouse-mcp
```

Per Claude Desktop o altri client, la configurazione equivalente è:

```json
{
  "mcpServers": {
    "cedhouse": {
      "command": "uv",
      "args": ["run", "--directory", "/percorso/condominio/mcp", "cedhouse-mcp"]
    }
  }
}
```

## Strumenti

Tutti gli strumenti sono in sola lettura (`readOnlyHint`). Tutti accettano il parametro opzionale
`condominio`, che può essere un nome anche parziale (es. `"Gramsci"`) o un id. Le date restituite
sono in formato ISO e gli importi sono numeri in euro.

### Per i condomini

| Strumento | Cosa restituisce |
|---|---|
| `info_portale` | utente, condomini disponibili, C.F. e IBAN del condominio, modalità attiva |
| `rate_da_pagare(soggetto?, includi_dettaglio?)` | rate scadute non pagate, prossime rate, totale da pagare, saldo e conto per il pagamento. Con `includi_dettaglio` aggiunge lo storico completo per gestione. |
| `versamenti(soggetto?, dal?, al?)` | pagamenti registrati (data, importo, versante) con la ripartizione sulle rate |
| `estratto_rate_pdf(soggetto?, allega_file?)` | PDF ufficiale "riepilogo scadenza rate" generato dal portale |
| `ultima_detrazione_fiscale(soggetto?, allega_file?)` | ultima certificazione per detrazioni fiscali: la scarica e ne estrae il testo |
| `regolamento_condominio(cerca?)` | scarica il regolamento. Se il PDF contiene testo, restituisce il testo o i passaggi su un argomento. |
| `elenca_cartelle_documenti` | cartelle dell'archivio con il numero di documenti |
| `elenca_documenti(cartella, destinatario?, dal?, limite?)` | documenti di una cartella. Le circolari inviate a più persone sono raggruppate. |
| `cerca_documenti(testo, cartella?, destinatario?)` | ricerca su titoli, nomi degli allegati e testo delle email di invio |
| `scarica_documento(id_allegato, nome?, estrai_testo?, allega_file?)` | salva l'allegato in locale (campo `file`) ed estrae il testo dai PDF |
| `elenca_gestioni` | gestioni contabili (Ordinaria 2026, Riscaldamento 26/27, lavori straordinari…) |
| `spese_gestione(gestione?)` | spese per tabella e voce, con fornitore e fattura |
| `preventivo_consuntivo(gestione?)` | preventivo, spese effettive e sbilancio per voce |
| `elenco_fatture(anno?, fornitore?)` | fatture passive del condominio |
| `fornitori_condominio` | fornitori pubblicati sul portale |

Il parametro `soggetto` è il nome del condomino, anche parziale (`"Rossi"`, `"rossi mario"`), oppure
il suo id. Se si omette, si usano le rate **personali dell'utente collegato** (*Rate e versamenti /
Personali*), il caso normale quando il server usa le credenziali del condomino stesso.

### Solo per l'amministrazione (nascosti con `CEDHOUSE_SOLO_DATI_PERSONALI=true`)

| Strumento | Cosa restituisce |
|---|---|
| `situazione_contabile(soggetto?, solo_morosi?, rate_al?, versamenti_al?)` | saldo rate di tutti i soggetti |
| `anagrafica_soggetti(cerca?)` | nome, codice fiscale, indirizzo, telefoni, email |
| `unita_intestatari(gestione?, cerca?)` | unità, intestatari, ruoli e percentuali |
| `estratto_conto(dal?, al?, fondo?, cerca?)` | entrate e uscite dei fondi, con le fatture pagate |
| `movimenti_bancari(dal?, al?, cerca?)` | movimenti del conto corrente importati dalla banca |
| `segnalazioni(archivio?)` | ticket di manutenzione, che contengono nomi e telefoni di chi ha segnalato |

### File scaricati

Gli strumenti che scaricano un file (`scarica_documento`, `ultima_detrazione_fiscale`,
`estratto_rate_pdf`) lo salvano in `CEDHOUSE_DOWNLOAD_DIR` e restituiscono il percorso nel campo
`file`, da usare per inviarlo (per esempio come allegato su Telegram o WhatsApp). Con
`allega_file=true` il file viene restituito anche come risorsa MCP incorporata (base64), che un
client come Claude può leggere direttamente. Questo serve per i PDF **scansionati**, come molte
certificazioni e il regolamento di Via Gramsci 7, da cui non si può estrarre testo.

## Privacy: leggere prima di collegarlo a un bot

Le credenziali di **amministrazione** vedono i dati di **tutti** i condomini: codici fiscali,
telefoni, email, morosità, versamenti e documenti personali. In modalità completa il server espone
tutto questo a chi lo usa.

Se il server risponde ai condomini (per esempio tramite il bot Telegram/WhatsApp di questo
repository), conviene:

1. usare **le credenziali del condomino** (il portale gli mostra solo i suoi dati), oppure
2. avviare **un'istanza per condomino** con `CEDHOUSE_SOGGETTO="Cognome Nome"`. In questa modalità:
   - gli strumenti dell'amministrazione non vengono registrati;
   - le richieste su un altro soggetto vengono rifiutate;
   - i documenti personali di altri non compaiono nelle ricerche e non si possono scaricare;
   - ci sono due strumenti in più: `verifica_identita` (la persona esiste, in modo univoco, nel
     condominio) ed `email_condomino` (gli indirizzi e-mail che ha in anagrafica). Il bot usa il
     secondo per mandare i dati personali solo per e-mail, all'indirizzo registrato in
     amministrazione, e mai in chat (`harness/cedhouse.ts`, strumento `prepara_email_dati_personali`).

Il `soggetto` passato agli strumenti è un parametro scelto dal modello. Non è un'autenticazione:
non basta a impedire che un utente chieda i dati di un altro. Il vincolo affidabile è
`CEDHOUSE_SOGGETTO`, che va legato all'identità verificata di chi scrive (per esempio il numero
WhatsApp autorizzato).

## Prestazioni

- Le richieste allo stesso portale vengono serializzate, perché i filtri sono stato di sessione.
- La prima ricerca su tutto l'archivio documenti può richiedere fino a circa un minuto: la cartella
  "Circolari" di un condominio può contenere migliaia di voci e pesare diversi MB. Alberi ed elenchi
  restano poi in cache per 30 minuti.
- Le altre chiamate richiedono in genere da 1 a 6 secondi.

## Sviluppo

```bash
uv run pytest -q          # test dei parser su HTML sintetico (senza rete)
```

Struttura:

```
mcp/
├── README.md
├── docs/API_CEDHOUSE.md       # descrizione del portale (endpoint, parametri, formati)
├── pyproject.toml
├── .env.example
├── src/cedhouse_mcp/
│   ├── client.py              # HTTP, login, sessione, filtri, cache
│   ├── parsers.py             # HTML -> dati strutturati (funzioni pure)
│   ├── openbao_env.py         # configurazione da OpenBao (copia di ../openbao_env.py)
│   └── server.py              # definizione degli strumenti MCP
└── tests/test_parsers.py
```

Non salvare pagine reali del portale nel repository come fixture: contengono dati personali.

### Limiti noti

- Il portale non ha un'API ufficiale, quindi un cambio di layout può rompere i parser. I test
  coprono la struttura nota.
- Il login automatico con utente e password segue lo script `/js/loginMe.js` del portale ma
  **non è stato provato** (l'esplorazione è stata fatta con un cookie di sessione).
- L'esplorazione è stata fatta con un'utenza di amministrazione. Con l'utenza di un condomino le
  pagine *Personali* dovrebbero avere lo stesso markup di *Altri soggetti*, ma non è verificato.
- La ricerca nei documenti guarda i metadati e il testo delle email, non il contenuto dei PDF.

---

# Gestendo MCP

Secondo server della stessa cartella: collega l'assistente a **Gestendo** (`https://app.gestendo.it`),
il gestionale della ditta di manutenzione. Serve a **segnalare guasti** creando *Interventi* e a
**seguirne lo stato**. Funzionamento del portale: [docs/API_GESTENDO.md](docs/API_GESTENDO.md).

### Configurazione

| Variabile | Descrizione |
|---|---|
| `GESTENDO_USERNAME`, `GESTENDO_PASSWORD` | credenziali, in OpenBao (percorso `gestendo`) o nelle variabili d'ambiente. Il server apre la pagina di login `https://app.gestendo.it/index.jsp`, che assegna il `JSESSIONID`, poi invia le credenziali. Quando la sessione scade ripete il login da solo. |
| `GESTENDO_AMMINISTRATORE` | valore predefinito del campo AMMINISTRATORE dei nuovi interventi (es. `DI STEFANO M.`). |
| `GESTENDO_SOLA_LETTURA` | `true`: lo strumento `crea_intervento` non viene registrato e il comando `crea` è disabilitato. |
| `GESTENDO_STATE_FILE` | ultimo stato visto da `aggiornamenti_interventi`. Default: `~/.cache/gestendo-mcp/stato.json`. |
| `GESTENDO_TRANSPORT` | `stdio` (default) oppure `http` (su `GESTENDO_HOST:GESTENDO_PORT`, default `127.0.0.1:8766`). |

```bash
claude mcp add gestendo -- uv run --directory /percorso/condominio/mcp gestendo-mcp
```

### Strumenti

| Strumento | Cosa fa |
|---|---|
| `crea_intervento(condominio, descrizione, categoria?, criticita?, referente?, amministratore?, tecnico?, inizio?, fine?, anteprima?, forza?)` | crea l'intervento (situazione APERTO/IN LAVORAZ.) e restituisce id e numero. Si ferma se trova un intervento aperto con la stessa descrizione sullo stesso condominio negli ultimi 30 giorni (`forza=true` per crearlo comunque). `anteprima=true` mostra cosa verrebbe inviato. |
| `stato_interventi(interventi)` | per ogni numero (`887/2026`) o id: situazione, appuntamento, `chiuso`. Una richiesta ogni 30 interventi, circa 100 caratteri per intervento. |
| `aggiornamenti_interventi(pagine?)` | solo le **differenze** dall'ultimo controllo: interventi nuovi e cambi di situazione, appuntamento o tecnici. La prima chiamata memorizza lo stato di tutti gli interventi. |
| `cerca_interventi(condominio?, situazione?, testo?, tecnico?, inseriti_dal?, inseriti_al?, ordinamento?, pagina?, completo?)` | ricerca, 30 per pagina. `situazione` accetta nomi, id, `aperti` e `chiusi`. |
| `dettaglio_intervento(intervento, includi_relazione?, includi_allegati?)` | tutti i dati di un intervento. Relazione tecnica e allegati solo se richiesti. |
| `elenco_condomini(cerca?)`, `elenco_tecnici()` | dati di riferimento (in cache per 30 minuti). |

Tutte le ricerche sono limitate ai condomini visibili all'utenza. Il server non modifica né cancella
interventi esistenti.

### Riga di comando

Il comando `gestendo` usa le stesse funzioni:

```bash
cd mcp
uv run gestendo condomini pirandello
uv run gestendo crea "Pirandello 9" "Perdita acqua scala B piano 2, int. 5" --categoria idraulico --criticita alta --referente "Rossi 333 1234567"
uv run gestendo stato 887/2026 873/2026
uv run gestendo cerca --condominio "Casal Bianco" --situazione aperti
uv run gestendo dettaglio 887/2026 --relazione
uv run gestendo novita              # cosa è cambiato dall'ultimo controllo
uv run gestendo tecnici
```

`crea` mostra prima il riepilogo e chiede conferma (`-y` per saltarla, `--anteprima` per non creare
nulla). Con `--json` l'output è JSON.

### Limiti noti

- Senza API ufficiale, un cambio di layout può rompere i parser (test in `tests/test_gestendo.py`).
- Ogni richiesta a Gestendo scarica la pagina completa (200-550 KB). Il server ne estrae solo i campi utili.
- `aggiornamenti_interventi` guarda gli ultimi modificati (`data_modifica`). Un cambio su un intervento
  fuori dalle prime `pagine` × 30 posizioni non viene visto.
- La creazione segue il form del browser, ma alla data della scrittura non era ancora stata provata
  creando un intervento reale.
