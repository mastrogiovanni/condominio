# Portale CedHouse Suite: API ricostruite

Descrizione delle chiamate HTTP usate dal portale condomini di **Amministrazione CFP**
(`https://cfp.cedhousesuite.it`). È stata ricostruita esplorando il sito il 06/11/2026 con
un'utenza di amministrazione. Il portale non ha un'API pubblica né documentata, quindi tutto
quello che segue può cambiare senza preavviso.
Ogni studio ha il suo sottodominio di `cedhousesuite.it` con le stesse chiamate: il client usa
`CEDHOUSE_BASE_URL` (default `https://studiodistefano.cedhousesuite.it`).

Tecnologia: PHP 7.4 su IIS 10, sessione `PHPSESSID`, front-end Bootstrap (SB Admin 2) e
jQuery DataTables. La logica di navigazione sta in `/js/contentLoader.js`.

---

## 1. Modello di funzionamento

- Gli endpoint `controllers/*.php` restituiscono **frammenti HTML**, non JSON.
  `welcome.php` li carica nel `div#requestPageRender` (funzione `loadMe(scheda, target)`).
- I **filtri sono salvati nella sessione PHP**. Le chiamate `controllers/change*.php` impostano
  il filtro e rispondono con un corpo vuoto (`200`, oppure `302` per `changeCond.php`).
  La chiamata successiva alla scheda restituisce i dati filtrati.
  Conseguenze:
  - ogni lettura è una sequenza "imposta filtro, poi leggi scheda", e le richieste che usano
    la stessa sessione vanno **serializzate**;
  - un browser aperto con lo stesso `PHPSESSID` condivide (e si vede cambiare) gli stessi filtri.
- `controllers/checkSession.php` restituisce `1` se la sessione è valida.
- Tutti gli endpoint qui descritti usano `GET`, tranne il login.

## 2. Autenticazione

| Passo | Richiesta | Note |
|---|---|---|
| 1 | `GET /index.php` | assegna un `PHPSESSID` nuovo |
| 2 | `POST /controllers/login.php` (multipart: `username`, `password`) | il corpo `0` indica credenziali errate; altrimenti il JS va su `welcome.php` |
| 3 | `GET /controllers/checkSession.php` | `1` = sessione attiva |

Il JS accetta solo username e password che rispettano `^[a-zA-Z0-9@]+$`.
In alternativa al login si può riusare il cookie `PHPSESSID` di una sessione aperta nel browser.

> Il login automatico (passo 2) è implementato seguendo `/js/loginMe.js` ma **non è stato provato**,
> perché l'esplorazione è avvenuta con un cookie di sessione e senza credenziali.

## 3. Selettori (filtri di sessione)

| Endpoint | Parametri | Effetto |
|---|---|---|
| `controllers/changeCond.php` | `v`=id condominio, `t`=nome | cambia condominio (risposta `302`) |
| `controllers/changeGest.php` | `v`=id gestione, `t`=nome | gestione per Intestatari, Spese, Preventivo/Consuntivo |
| `controllers/changeUnita.php` | `v`=id unità (anche più id separati da virgola), `t`; `for`=*(vuoto)* | unità per le rate personali |
| `controllers/changeUnita.php` | `for=i`, `v`, `t` | unità per le rate inquilini |
| `controllers/changeUnita.php` | `for=other`, `v`=**id soggetto** | soggetto per "Rate / Altri soggetti" (è anche il dettaglio aperto da Situazione contabile, `detRateUser(id)`) |
| `controllers/changeUnita.php` | `for=otherUnit`, `v`=id unità | unità del soggetto selezionato |
| `controllers/changeRaSca.php` | `v`=`1`/`0` | mostra solo le rate scadute (sì/no) |
| `controllers/changeAnnoFatt.php` | `v`=anno, `t`=anno | anno dell'elenco fatture |
| `controllers/changeFondo.php` | `v`=id fondo, `t` | fondo/risorsa per l'Estratto conto |
| `controllers/changeConto.php` | `v`=id conto, `t` | conto per i Movimenti bancari |
| `controllers/changeTipoInterventi.php` | `tipoInt`=`1` aperti / `0` archivio | vista Segnalazioni |

Gli id sono GUID e si leggono dalle `<option>` dei `<select>` presenti nelle schede:
`#thiscond` (welcome), `#tG` (gestioni, fondi, conti), `#otherUser` (soggetti), `#unita`, `#annoFatt`.

## 4. Schede (lettura)

| Menu | Endpoint | Parametri GET | Contenuto |
|---|---|---|---|
| Dashboard | `welcome.php` | – | condomini dell'utenza, intestazione, C.F. e IBAN del condominio, comunicazioni, scadenze |
| Anagrafiche / Soggetti | `controllers/schedaSoggetti.php` | – | tabella Nome+CF, Indirizzo, Contatti (telefoni, email) |
| Anagrafiche / Intestatari | `controllers/schedaIntest.php` | (gestione in sessione) | Corpo, Piano, Unità, Intestatario, Ruolo (P, I, P/I, U, N con %), Spese |
| Rate / Personali | `controllers/ratePers2.php` | (unità in sessione) | rate dell'utente collegato |
| Rate / Inquilini | `controllers/rateInq.php` | – | rate degli inquilini delle proprie unità |
| Rate / Altri soggetti | `controllers/rateAltriSog.php` | (soggetto e unità in sessione) | rate di qualsiasi soggetto (solo per l'amministrazione) |
| Rate / Situazione contabile | `controllers/sitCont.php` | `scadRate`, `scadVers` (AAAA-MM-GG, opzionali) | per soggetto: saldo rate, totale rate, rate scadute, versato, ultimo versamento |
| Contabilità / Fatture | `controllers/schedaFatture.php` | (anno in sessione) | Prot., Numero, Data, Fornitore, Totale, Ritenute, Da pagare, Pagato, allegati |
| Contabilità / Spese | `controllers/schedaSpese.php` | (gestione in sessione) | spese per tabella e voce: data documento, rif., data pagamento, fornitore, importo |
| Contabilità / Estratto conto | `controllers/schedaEC.php` | `dal`, `al` (AAAA-MM-GG) + fondo in sessione | Data, Descrizione, Entrata, Uscita, Saldo; per i pagamenti, popup con le fatture saldate |
| Contabilità / Movimenti bancari | `controllers/schedaMovBanca.php` | `dal`, `al` + conto in sessione | movimenti importati dalla banca (causale completa) |
| Contabilità / Preventivo-Consuntivo | `controllers/schedaPreCons.php` | (gestione in sessione) | per voce: Preventivo, Spese, Sbilancio |
| Documenti / Condominio | `controllers/schedaDocAll.php` → iframe `controllers/schedaDocAllView.php` | – | albero delle cartelle in JSON (vedi §5) |
| Documenti / Personali | `controllers/schedaDocPers.php` | `dal`, `al` | documenti personali dell'utente nel periodo |
| Interventi / Fornitori | `controllers/schedaFornitori.php`; dettaglio `controllers/dettFornitori.php?id=`, `controllers/popupFornitori.php?id=` | – | fornitori del condominio |
| Interventi / Segnalazioni | `controllers/schedaSegnalazioni.php` | (tipo in sessione) | ticket con stato, fornitore assegnato, date |
| Comunicazioni (dashboard) | `controllers/getCom.php?id=` | – | testo di una comunicazione |
| Profilo | `controllers/Profile.php` | – | utente, ultima login, form di cambio password |
| Privacy | `controllers/privacy.php` | – | informativa |

### Stampe (PDF)

| Endpoint | Note |
|---|---|
| `controllers/print.php?target=p` | riepilogo rate personali (`application/pdf`) |
| `controllers/print.php?target=i` | riepilogo rate inquilini |
| `controllers/print.php?target=o` | riepilogo rate del soggetto selezionato in "Altri soggetti" (lettera intestata) |
| `controllers/print.php?target=s` | spese per gestione |
| `controllers/ratePersPrint.php`, `rateInqPrint.php`, `rateOthPrint.php` | anteprima HTML delle stesse stampe |

## 5. Archivio documenti

1. `GET controllers/schedaDocAllView.php` contiene un campo nascosto `#txt_folderjsondata` con
   l'albero delle cartelle per jsTree:
   ```json
   [{"id":"<GUID>","text":"Circolari (708)","parent_id":null,"level":"0","path":"/Circolari/",
     "numdocs":708,"numdocsPermessi":708,"docs":"'<GUID>','<GUID>',...","isLeaf":1,"isVisible":true}]
   ```
   Le cartelle variano da condominio a condominio. Alcuni esempi: Assicurazione, C.U., Circolari,
   Convocazioni e Verbali Assemblea, Corrispondenza, Detrazione / Detrazioni Fiscali,
   Regolamento di Condominio, Verbali verifiche ascensore, Fascicolo del fabbricato.
2. `GET controllers/loadDocs.php?id=<id cartella>` restituisce un elenco di `div.card.border-bottom`.
   Nell'intestazione di ogni card ci sono, nell'ordine: data, tipo (`Personale` o `Condominio`),
   destinatario (solo per i documenti personali), titolo, e gli allegati come link
   `loadMeAllegatoIntervento('<id>','<nome>','<ext>','')`. Nel corpo della card c'è il testo
   dell'email di invio.
   Le circolari vengono inviate **una per destinatario**, quindi la stessa circolare compare tante
   volte quanti sono i condomini (per esempio 2.282 voci in "Circolari" a Via Gramsci 7). Le cartelle
   grandi pesano diversi MB.
3. `GET controllers/loadAllegatoIntervento.php?id=<id allegato>&name=<nome>&ext=<.pdf>&codint=&isMobile=false`
   restituisce il file come **data-URI base64** (`data:application/pdf;base64,...`), preceduto da
   alcune righe vuote. Per le immagini il data-URI è dentro un `<img>`.
   `controllers/loadPdf.php?id=...` restituisce lo stesso contenuto.

Molti PDF, come le certificazioni per detrazioni fiscali e il regolamento di Via Gramsci 7,
sono **scansioni** senza testo estraibile.

## 6. Formati e particolarità

- Importi: `€ 1.816,23`, con `-` al posto dello zero o del valore assente. I negativi sono crediti (`€ -234,83`).
- Date: `dd/mm/yy` nelle rate, `dd/mm/yyyy` altrove. I form di filtro usano `AAAA-MM-GG`.
- **Rate**: sono costruite con `div.row.no-gutters`, non con tabelle.
  - Il titolo della gestione è in `span.h6`, seguito da periodo e conto/IBAN.
  - Ogni rata è una riga di 6 colonne: unità, scadenza, descrizione con badge di stato
    (`Saldata`, `Scaduta`, `In scadenza`), importo, versato, residuo.
  - Ogni gestione ha una riga di subtotale `col-6`. In fondo c'è la riga "Totale Complessivo".
  - I **versamenti** compaiono solo come tooltip sulla colonna "Versato":
    `title="Versamento del 29/12/23 per € 696,99 da Mario Rossi"`. Se una rata è stata pagata con
    più bonifici, i tooltip sono concatenati.
  - Le rate con residuo negativo sono conguagli a credito o acconti.
- `rateAltriSog.php` include nella pagina, come testo visibile, la query SQL usata per l'elenco
  dei soggetti. Non ha effetto sul funzionamento, ma è da sapere se si fa il parsing del testo.

## 7. Endpoint che modificano dati (NON usati dal server MCP)

| Endpoint | Funzione |
|---|---|
| `controllers/SaveProfile.php?p=` | cambio password |
| `controllers/SaveIntervento.php?...` | apertura di una segnalazione |
| `controllers/nuovoInterv.php` | form per una nuova segnalazione |
| `controllers/pagaMP.php` | pagamento online delle rate selezionate |
| `controllers/recuperaPwd.php` (POST) | recupero password |
| `controllers/login.php` (POST) | login (usato solo per autenticarsi) |

## 8. Permessi

Con un'utenza di **amministrazione** si vedono i dati di tutti i condomini: anagrafiche con codice
fiscale e recapiti, rate e versamenti di chiunque, documenti personali di tutti e movimenti bancari.
Con l'utenza di un **singolo condomino** il portale mostra presumibilmente solo le sue rate (Rate /
Personali) e i suoi documenti, ma questo non è stato verificato.
