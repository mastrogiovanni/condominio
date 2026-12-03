# Gestendo (app.gestendo.it): come funziona

Gestendo è il gestionale della ditta di manutenzione. Ogni guasto è un **Intervento**
(tabella `prestazioni`, numero tipo `887/2026`) legato a un **cliente** (il condominio). È una
web-app JSP senza API ufficiale: il server MCP usa le stesse chiamate del browser.

## Sessione

| Chiamata | Note |
|---|---|
| `GET /index.jsp` | pagina di login: assegna il cookie `JSESSIONID` (`Secure; HttpOnly`) e mostra il form `#nomeutente` / `#password` |
| `POST /__login.jsp` | quello che fa lo script della pagina (AJAX): `nomeutente`, `password`, `memorizza=false`, `id_intervento=`, `id_documento=`, `id_contratto=`. Risponde `errore` se le credenziali sono sbagliate, altrimenti con l'URL della pagina da aprire (es. `https://app.gestendo.it/prestazioni/home_interventi.jsp`). Da quel momento il `JSESSIONID` è autenticato. |

Le credenziali si leggono dai file di configurazione: `GESTENDO_USERNAME` e `GESTENDO_PASSWORD` in
`src/mcp/.env`, oppure nel `.env` del progetto. Le variabili d'ambiente hanno la precedenza.

A sessione scaduta Gestendo risponde `302` verso `errore.jsp?errore=Sessione Scaduta` (alcune
pagine mostrano invece il form di login). In entrambi i casi il client rifà il login da
`index.jsp` e ripete la richiesta una volta.

Codifica: le pagine principali sono UTF-8, il popup "Nuovo intervento" è Windows-1252.

## Clienti (condomini)

`POST /soggetti/__soggetti_json.jsp` con `da_cercare`, `tipologia=c`, `preferiti`. Restituisce un
array JSON di soggetti (`id`, `codice`, `denominazione`, `indirizzo`, `numerocivico`, `comune`,
`referente`, `telefono`...). La ricerca è un `LIKE`: `da_cercare=%%%` restituisce tutti i clienti
visibili all'utenza (30 condomini alla data dell'esplorazione).

## Lista interventi

`GET /prestazioni/index.jsp?query=<condizione>&ordinamento=<ORDER BY>&pagina=<n>&back=`

- `query` è una **condizione SQL composta dal browser** (`ricercaprestazioni()` in index.jsp),
  per esempio `prestazioni.cliente='1493' AND prestazioni.stato='1'`. È una vulnerabilità di
  Gestendo (SQL injection lato server). Il client MCP genera solo le clausole dell'interfaccia,
  con numeri validati e stringhe con apici raddoppiati (`client.Where`), e aggiunge sempre
  `prestazioni.cliente IN (<condomini dell'utenza>)`.
- 30 interventi per pagina. `<select id="pagina">` contiene una opzione per pagina.
- Ordinamenti: `prestazioni.anno DESC,prestazioni.numero desc`, `prestazioni.data_modifica desc`,
  `prestazioni.datainserimento desc`, `prestazioni.dal desc`...
- Ogni intervento è un `<div class="box">` con: link `prestazione.jsp?id=N`, tag numero,
  descrizione, cliente e indirizzo, tag blu = data di inserimento, tag arancioni = data/ora di
  inizio e di fine, tag viola = importo, tecnici, tag `float-right` = situazione, campi liberi
  (`<h6>CATEGORIA</h6> IDRAULICO`).
- La pagina pesa 200-550 KB qualunque sia il filtro (layout completo). Per questo il server
  restituisce al modello solo i campi utili.

Colonne usate nei filtri: `prestazioni.id`, `numero`, `anno`, `cliente`, `situazione`,
`descrizione`, `datainserimento`, `dal`, `al`, `dipendente`/`dipendenti`, `libero1..8`, `stato`
(`'1'` = non cancellato).

### Situazioni

| id | nome | | id | nome |
|---|---|---|---|---|
| 1 | APERTO/IN LAVORAZ. | | 21 | INT. PROGRAM. |
| 6 | APPUNT./SOPRALL. | | 22 | CHIUSO DA FATTURARE. * |
| 7 | DA RITORNARE | | 24 | CHIUSO FATTURATO * |
| 9 | R.T. IN LAVORAZIONE | | 26 | ANNULLATO/NULLO * |
| 10 | R.T. INVIATA | | 27 | INT. INSOLUTO * |
| 13 | PRV. IN LAVORAZIONE | | 28 | INT. PAGATO * |
| 14 | PRV. INVIATO | | | |
| 17 | PRV. ACCETTATO | | | (* = considerate "chiuse") |

### Campi liberi

`libero1` CATEGORIA, `libero2` CRITICITA', `libero3` AMMINISTRATORE, `libero4` REFERENTE,
`libero5` DATA APERTURA (gg/mm/aaaa), `libero8` FATTURA N. IN DATA.

## Dettaglio

`GET /prestazioni/prestazione.jsp?id=N` (circa 220 KB). I valori sono negli `<input>` modificabili
(`numero`, `anno`, `datainserimento`, `dal_data`/`dal_orario`, `al_data`/`al_orario`, `cliente`,
`libero*`). La situazione corrente è il pulsante `modifica_situazione_intervento('N',...)` con
`background-color`. Descrizione e note sono nei blocchi `.label` + `.valore`. La relazione tecnica è
nelle descrizioni dei prodotti/servizi associati, gli allegati sono i link `/allegati/...`.

## Creazione

1. `GET /prestazioni/_popupnuovaprestazione.jsp?cliente=<id>&id_impresa=&dal=&al=` restituisce il form
   `#formnuovaprestazione` già compilato per quel cliente: `stato=1`, `datainserimento_data/orario`,
   `dal_*`, `al_*`, `cliente`, `id_indirizzo_intervento`, `latitudine/longitudine`,
   `diritto_chiamata`, `situazione=1`, `descrizione`, `libero1..8`, `dipendente` (tecnico, default
   l'utente collegato), `mailpromemoria`, `datapromemoria`, `orapromemoria`.
2. `POST /prestazioni/__nuovaprestazione.jsp` con il form serializzato (urlencoded, UTF-8). Risponde
   con l'**id** del nuovo intervento, oppure `<messaggio>_errore_<id>` se è stato creato con un
   avviso.

Il server rilegge il form a ogni creazione e sostituisce solo i campi noti, così i campi nascosti
restano quelli che invierebbe il browser.

## Altro

- `GET /prestazioni/__ricerca_interventi_mappa.jsp?dal_inizio=&dal_fine=&situazione=&dipendente=`
  restituisce un JSON per la mappa (coordinate e HTML del fumetto), solo per gli interventi programmati
  e senza il nome della situazione. Non è usato.
- Endpoint di modifica (`__modifica.jsp`, `__cancellaprestazione.jsp`, `__query.jsp`...) non sono
  usati: il server non modifica né cancella interventi esistenti.
