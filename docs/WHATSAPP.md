# WhatsApp Business (Cloud API di Meta)

Il canale WhatsApp può usare la **WhatsApp Business Platform** ufficiale 
al posto del client non ufficiale Baileys (`baileys`, default storico, a rischio sospensione).
In alternativa c'è **Twilio** (`WHATSAPP_PROVIDER=twilio`): vedi [TWILIO.md](TWILIO.md). Opt-in e STOP
(sezione 3) valgono per tutti i fornitori.

Il bot invia **solo risposte di servizio**: scrive sempre in risposta a un messaggio del condomino,
entro la *finestra di assistenza* di 24 ore che ogni messaggio dell'utente apre (o rinnova). Non servono
quindi template approvati. Se una risposta parte oltre le 24 ore (es. coda ferma a lungo), Meta la
rifiuta (errore `131047`) e la risposta viene scartata con l'errore nella ricevuta.

```
Meta ──POST firmato──► https://PUBLIC_HOST/whatsapp/webhook ──► Traefik ──► whatsapp:8082 ──► coda ──► core
core ──► coda ──► whatsapp ──POST /<versione>/<PHONE_NUMBER_ID>/messages──► graph.facebook.com
```

> I valori indicati qui come `WHATSAPP_…` si inseriscono nell'**interfaccia dell'admin** (Canali → WhatsApp), che li salva in
> `.env`. L'amministratore decide solo se attivare WhatsApp e i "Numeri a cui rispondere".

## Numero comune o riservato

Il **Phone Number ID** indica il numero *a cui* i condomini scrivono, non quello di chi scrive. Con un solo account
Meta (stesso token e App Secret) si possono avere più numeri:

- **comune** (Canali → WhatsApp): lo usano tutti gli amministratori che non ne hanno uno proprio. Di chi è il
  messaggio lo dice il numero del condomino;
- **riservato** (Amministratori → Gestisci): tutto ciò che arriva è di quell'amministratore, che può anche rispondere
  a chiunque (`*`). Va aggiunto allo stesso account WhatsApp Business.

Si risponde sempre dal numero a cui il condomino ha scritto. Con il collegamento QR c'è una sola linea, comune.

## Il numero dell'amministratore, anche nell'app WhatsApp Business (Tech Provider)

Chi fornisce il servizio a più studi può registrarsi su Meta come **Tech Provider**: ogni amministratore
collega da solo il proprio numero, anche quello che usa già nell'app **WhatsApp Business** del telefono
(*coesistenza*: l'app continua a funzionare e mostra anche le risposte dell'assistente).

Una volta sola, sul portale Meta (app del fornitore, con il caso d'uso WhatsApp, portfolio verificato,
App Review con accesso avanzato a `whatsapp_business_messaging` e `whatsapp_business_management`):

1. *Facebook Login for Business → Impostazioni*: attiva *Client OAuth login*, *Web OAuth login*, *Enforce HTTPS*,
   *Login with the JavaScript SDK*; in *Allowed domains* e *Valid OAuth redirect URIs* metti `https://PUBLIC_HOST/`
   di ogni installazione.
2. *Facebook Login for Business → Configurazioni → Crea da modello* «WhatsApp Embedded Signup»: l'ID della
   configurazione va in `META_ES_CONFIG_ID`, l'ID dell'app in `META_APP_ID` (interfaccia dell'admin →
   WhatsApp → Opzioni avanzate). App Secret e verify token sono quelli dei punti 4 e 5 qui sotto.
3. *WhatsApp → Configurazione → Webhook*: oltre a `messages` attiva `account_update`, `history`,
   `smb_app_state_sync` e `smb_message_echoes`. L'URL del webhook dell'app può essere quello di una sola
   installazione: ogni numero collegato manda le notifiche al webhook dell'installazione da cui è stato
   collegato (`override_callback_uri`).

L'amministratore poi, dal suo pannello → **WhatsApp Business** → *Collega WhatsApp Business*: si apre
`https://PUBLIC_HOST/whatsapp/collega` (link monouso, 60 minuti), accede con Facebook, sceglie *collega
l'account WhatsApp Business esistente*, conferma dall'app sul telefono e condivide le chat. Il server scambia
il codice con il token del numero, iscrive l'app all'account, salva il numero come linea riservata
dell'amministratore e chiede subito la sincronizzazione di rubrica e cronologia (Meta concede 24 ore).
Restano da fare, nel pannello: attivare WhatsApp e scegliere i *Numeri a cui rispondere*: in coesistenza
il numero è quello dello studio, quindi conviene elencare i condomini invece di usare `*`.

**Quando risponde l'amministratore.** Se l'amministratore scrive dal telefono a un condomino, l'assistente
smette di rispondere a quel condomino (anche le risposte già in coda e gli avvisi) finché l'amministratore
non lo riattiva dal pannello → WhatsApp Business → *Riattiva l'assistente*. I messaggi di entrambi restano
visibili nel pannello (*Per condominio*), come «Risposte dal telefono». Le chat con numeri non autorizzati
(contatti personali) non vengono né archiviate né messe in pausa.

Per scollegare il numero: app WhatsApp Business → Impostazioni → Account → Business Platform → *Disconnetti*.

## 1. Configurazione sul portale Meta

Prerequisiti: un **portfolio business** su <https://business.facebook.com> (meglio se verificato: alza i
limiti e permette il nome visualizzato) e un **numero dedicato** che non sia registrato sull'app
WhatsApp (o da cui si elimina prima l'account WhatsApp), in grado di ricevere SMS o chiamate.

1. **App** – <https://developers.facebook.com/apps> → *Crea app* → caso d'uso *Connettiti con i clienti
   tramite WhatsApp* (tipo *Business*) → collega il portfolio business.
2. **Numero** – *WhatsApp → Configurazione API* (API Setup) → *Aggiungi numero di telefono*: nome
   visualizzato (soggetto ad approvazione, es. "Condominio Via Roma 1"), categoria, verifica con codice.
   Annota il **Phone number ID** (non è il numero di telefono) → `WHATSAPP_PHONE_NUMBER_ID`.
   Il numero di test fornito da Meta funziona solo verso al massimo 5 destinatari verificati
   (altrimenti errore `131030`).
3. **Token permanente** – *Impostazioni business → Utenti → Utenti di sistema* → *Aggiungi* (ruolo
   Admin) → *Assegna risorse*: l'app e l'account WhatsApp Business (controllo completo) → *Genera
   token*: app scelta, scadenza **Mai**, autorizzazioni `whatsapp_business_messaging` e
   `whatsapp_business_management` → `WHATSAPP_ACCESS_TOKEN`. (Il token temporaneo della pagina API
   Setup scade in 24 ore: va bene solo per una prova.)
4. **App Secret** – *Impostazioni app → Di base → Chiave segreta* → `WHATSAPP_APP_SECRET`. Serve a
   verificare la firma `X-Hub-Signature-256` di ogni notifica.
5. **Webhook** – prima avvia il servizio con le variabili del punto 2 (il container deve rispondere),
   poi *WhatsApp → Configurazione → Webhook*:
   - URL di callback: `https://PUBLIC_HOST/whatsapp/webhook`; serve un certificato valido (Let's Encrypt va bene);
   - Token di verifica: la stessa stringa di `WHATSAPP_VERIFY_TOKEN` (es. `openssl rand -hex 24`);
   - *Verifica e salva*, poi in *Campi webhook* attiva **`messages`** (messaggi ricevuti e stati).
6. **Pagamento** – *WhatsApp Manager → Impostazioni di pagamento*: dal 1° ottobre 2026 le risposte di
   servizio sono gratuite solo fino a **1.000 messaggi al mese per numero**, poi si pagano a messaggio
   (tariffa del Paese, pari a quella dei template utility). Senza metodo di pagamento oltre la soglia
   i messaggi non partono. Contano anche l'avviso di attesa e i messaggi di consenso/STOP.
7. **Pubblica l'app** (modalità *Live*, serve l'URL di una informativa privacy): in modalità sviluppo
   Meta non invia i webhook dei messaggi reali.

Se i messaggi non arrivano pur con il webhook verificato, iscrivi l'app all'account WhatsApp Business:
`curl -X POST -H "Authorization: Bearer $WHATSAPP_ACCESS_TOKEN" https://graph.facebook.com/v24.0/<WABA_ID>/subscribed_apps`.

## 2. Impostazioni

| Variabile | Default | Descrizione |
|---|---|---|
| `WHATSAPP_PROVIDER` | `baileys` | `cloud` per la Cloud API |
| `WHATSAPP_ACCESS_TOKEN` | — | Token permanente dell'utente di sistema (punto 3); non serve ai numeri collegati dagli amministratori |
| `META_APP_ID` / `META_ES_CONFIG_ID` | — | App e configurazione Embedded Signup del Tech Provider (vedi sopra) |
| `WHATSAPP_PHONE_NUMBER_ID` | — | Phone number ID (punto 2) |
| `WHATSAPP_APP_SECRET` | — | App Secret (punto 4) |
| `WHATSAPP_VERIFY_TOKEN` | — | Stringa scelta da te, uguale a quella del portale (punto 5) |
| `WHATSAPP_OPTIN` | `off` | `off`, `notice` o `required` (vedi sotto) |
| `WHATSAPP_OPTIN_NOTICE` / `WHATSAPP_OPTIN_REQUEST` | testo italiano | Testi dell'informativa e della richiesta di consenso |
| `WHATSAPP_TYPING_INDICATOR` | `true` | Spunte blu e "sta scrivendo" alla ricezione |
| `WHATSAPP_API_VERSION` | `v24.0` | Versione della Graph API (Meta le ritira dopo circa due anni) |
| `WHATSAPP_WEBHOOK_PORT` | `8082` | Già impostata da compose |

Le modifiche valgono appena salvate. Nell'interfaccia dell'admin (Stato e QR)
compaiono numero e nome verificato, oppure l'errore restituito da Meta (token scaduto, ID errato…).
Senza Docker (`./condominio dev whatsapp`) il webhook ascolta su `:8082`: per le prove esponilo con un tunnel
HTTPS (es. `cloudflared tunnel --url http://localhost:8082`) e usa quell'URL nel portale.

## 3. Opt-in e opt-out

Per la policy di Meta l'opt-in è obbligatorio prima di **contattare** qualcuno di propria iniziativa
(template fuori dalla finestra di 24 ore); il bot non lo fa mai, risponde solo a chi gli scrive.
Resta comunque buona norma, e richiesto dalla policy e dal GDPR, dire chi risponde e come smettere:

- `notice` (**consigliato**): al primo messaggio arriva un'informativa (assistente automatico, IA,
  conservazione dei messaggi, come scrivere STOP), poi la risposta alla domanda;
- `required`: finché il condomino non risponde **ACCETTO**, i suoi messaggi non entrano in coda né
  arrivano al modello; data e ora del consenso vengono registrate;
- `off`: nessun messaggio aggiuntivo.

In ogni modalità **STOP** (anche *basta*, *annulla*, *disiscrivimi*) blocca le risposte, comprese
quelle già in coda, e **AVVIA** le riattiva. Il registro è `whatsapp-consent.json` nel volume
`whatsapp-auth` (`WHATSAPP_DATA_DIR`). Il testo dell'informativa va adattato con l'amministratore:
non sostituisce l'informativa privacy del condominio.

Policy da tenere presente (<https://business.whatsapp.com/policy>): Meta ammette assistenti IA dedicati
a un servizio specifico come questo, non chatbot generici; numeri con molte segnalazioni o blocchi
perdono qualità (`quality_rating` in dashboard) e possono essere limitati.

## 4. Comportamento

- Notifiche con firma non valida → `401`; messaggi per un altro Phone number ID ignorati.
- Il webhook risponde `200` solo dopo che il messaggio è in coda; se NATS non risponde dà `503` e Meta
  ripete la notifica (fino a 7 giorni). I doppioni sono scartati (id `whatsapp:<numero>:<wamid>`).
- Foto, vocali, posizione… ricevono "Posso leggere solo messaggi di testo"; pulsanti e liste valgono
  come testo.
- Risposte oltre 4096 caratteri divise in più messaggi; `**grassetto**` → `*grassetto*`.
- Errori permanenti (finestra scaduta `131047`, numero non raggiungibile `131026`, utente che ha
  bloccato il numero, parametri errati) → risposta scartata; gli altri (token scaduto `190`, limiti
  di frequenza `130429`/`131056`, errori del server) → la risposta resta in coda e viene ritentata.
- Il bot verifica token e numero all'avvio e ogni 10 minuti: con un errore le risposte aspettano in coda.

Sicurezza: il token permette di scrivere a nome del numero e l'App Secret di falsificare notifiche;
arrivano solo al container `whatsapp`. In caso di fuga, revocali dal portale (utente di sistema →
*Revoca token*; *Reimposta* l'App Secret).

Riferimenti: [Cloud API](https://developers.facebook.com/documentation/business-messaging/whatsapp),
[webhook](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/create-webhook-endpoint),
[opt-in](https://developers.facebook.com/documentation/business-messaging/whatsapp/getting-opt-in),
[prezzi](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing),
[codici di errore](https://developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes).
