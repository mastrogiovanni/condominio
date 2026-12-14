# WhatsApp tramite Twilio

Twilio è un fornitore ufficiale di WhatsApp (Business Solution Provider): al posto dell'app e del portale di Meta
basta un account Twilio. Credenziali e configurazione sono **dell'admin**; l'amministratore, dal suo pannello,
registra il proprio numero con un codice SMS e manda ai condomini un link di attivazione.

```
Twilio ──POST firmato──► https://PUBLIC_HOST/whatsapp/twilio ──► Traefik ──► whatsapp:8082 ──► coda ──► core
core ──► coda ──► whatsapp ──POST /2010-04-01/Accounts/<SID>/Messages.json──► api.twilio.com
Twilio ──stato (consegnato, fallito…)──► https://PUBLIC_HOST/whatsapp/twilio/stato   (solo log)
```

Codice: `whatsapp_twilio.py` (webhook, invio, verifica), `twilio_cellulare.py` (cellulare dell'amministratore),
`bot_whatsapp.py` (codice di attivazione), `dashboard.py` + `web/gestione.js` (pannello).

## 1. Admin: una volta sola

1. **Account Twilio a pagamento** (<https://console.twilio.com>). Con l'account di prova (*Trial*) si scrive solo ai
   numeri verificati e i messaggi hanno un prefisso: la prova di collegamento lo segnala.
2. **WhatsApp Self Sign-up**: *Messaging → Senders → WhatsApp senders → Create new sender*. Si collega il portfolio
   Meta (Business Manager) e nasce l'account WhatsApp Business (WABA) dentro Twilio. È il passaggio obbligatorio prima
   di poter registrare altri numeri con la Senders API, quindi anche i cellulari degli amministratori. Il numero
   registrato qui può fare da **numero comune**.
3. **Geo permissions**: *Messaging → Settings → Geo permissions*: abilita l'Italia (e gli altri Paesi dei
   condomini), altrimenti l'invio fallisce con `21408`.
4. **Interfaccia dell'admin → Canali → WhatsApp**: collegamento *Twilio*, poi Account SID, Auth Token, numero comune
   (opzionale) e *Prova collegamento*. Serve l'**Auth Token** (non una API Key): con quello Twilio firma le notifiche.
5. **URL dei messaggi in arrivo**: per il numero comune, nella sua scheda su Twilio (*WhatsApp senders → numero →
   Webhook URL for incoming messages*) metti `https://PUBLIC_HOST/whatsapp/twilio` (POST) e come *status callback*
   `https://PUBLIC_HOST/whatsapp/twilio/stato`. Per i cellulari degli amministratori lo fa il sistema.
6. Attiva WhatsApp.

### Per provare: la Sandbox

Numero comune `+14155238886`, *Parola della Sandbox* = la frase `join …` della pagina *Messaging → Try it out → Send
a WhatsApp message*, e in *Sandbox settings* l'URL `https://PUBLIC_HOST/whatsapp/twilio`. Limiti: ogni telefono deve
prima mandare la frase `join …` (il pannello dà il link già pronto) e **ripeterla dopo 3 giorni**; senza, l'invio
fallisce con `63015`. Il nome mostrato è "Twilio Sandbox". Solo per le prove.

| Variabile | Descrizione |
|---|---|
| `WHATSAPP_PROVIDER` | `twilio` |
| `TWILIO_ACCOUNT_SID` | `AC…` dalla home della Console |
| `TWILIO_AUTH_TOKEN` | Auth Token (segreto). Se lo rigeneri su Twilio aggiornalo subito: fino ad allora le notifiche sono rifiutate (403) e gli invii aspettano in coda |
| `TWILIO_WHATSAPP_NUMBER` | Numero comune con prefisso (`+39…`), oppure `+14155238886` per la Sandbox. Facoltativo se ogni amministratore registra il proprio |
| `TWILIO_SANDBOX_KEYWORD` | Solo per la Sandbox: `join parola-parola` |
| `TWILIO_WABA_ID` | Solo se l'account ha più account WhatsApp Business: quello in cui registrare i cellulari |

## 2. Amministratore: il proprio numero

Pannello → **WhatsApp Business** → *Usa un tuo numero*: numero, nome da mostrare su WhatsApp, SMS o chiamata →
*Invia il codice* → scrive il codice di 6 cifre → *Conferma*. Twilio e Meta completano in qualche minuto
(`VERIFYING`, `TWILIO_REVIEW`); quando il mittente è `ONLINE` il numero diventa la sua linea riservata, anche se
nel frattempo ha chiuso la pagina (il servizio WhatsApp controlla ogni 10 minuti; il pannello ogni 10 secondi).
Poi in *Canali → WhatsApp*: attivarlo e scegliere a chi rispondere (sul proprio numero si può usare `*`).

*Scollega il numero* elimina il mittente da Twilio e l'amministratore torna sul numero comune.

**Attenzione — il numero esce da WhatsApp.** Un numero registrato con Twilio non può essere usato
contemporaneamente nell'app WhatsApp o WhatsApp Business del telefono (Twilio non offre la *coesistenza* che
abbiamo con Meta). Se il numero è già su WhatsApp, Meta rifiuta la registrazione: va prima eliminato l'account
dall'app (*Impostazioni → Account → Elimina account*), perdendo le chat. Consiglio: un **numero dedicato** (anche
una seconda SIM), non il cellulare personale. Il pannello lo chiede in conferma prima di inviare il codice.

## 3. Condomini: link di attivazione

Ogni amministratore ha un codice (es. `K7P2QM`) e un link `https://wa.me/<numero>?text=ATTIVA%20K7P2QM`, nel
pannello (WhatsApp Business) e in *Canali → WhatsApp*. Il condomino apre il link dal telefono e preme invio: il suo
numero va nei *Numeri a cui rispondere* di quell'amministratore e riceve una conferma. Vale anche con Meta e con il
QR. Con la Sandbox il pannello mostra prima il link `join …`.

- Il codice non arriva al modello né all'archivio; 5 codici sbagliati in un'ora dallo stesso numero → bloccato
  per un'ora.
- Va usato scrivendo al numero dell'amministratore (il suo cellulare, o il comune se non ne ha uno): un codice
  mandato a un altro numero viene rifiutato.
- Un numero già associato a un altro amministratore sul numero comune non viene spostato: il condomino è invitato
  a rivolgersi all'amministratore (resta la pagina **Numeri** dell'admin).
- Chiunque abbia il link può attivarsi: è come il codice della chat web. *Nuovo codice* invalida il link vecchio
  (chi è già attivo resta).

## 4. Casi limite e problemi noti

| Situazione | Cosa succede |
|---|---|
| Twilio non ripete i messaggi | Diversamente da Meta, se il webhook non risponde il messaggio è perso. Il webhook risponde subito 200 e mette in coda in sottofondo, ritentando finché NATS risponde. Si perde solo se il container si arresta proprio in quel momento |
| Webhook lento | Twilio aspetta al massimo 15 secondi (`11200`); per questo la risposta è immediata |
| Firma non valida (403) | L'URL configurato su Twilio deve essere esattamente `https://PUBLIC_HOST/whatsapp/twilio` (niente `/` finale, niente `http`, stesso dominio). Il log indica gli URL attesi. Anche un Auth Token cambiato dà 403 |
| Finestra di 24 ore | Si risponde solo entro 24 ore dall'ultimo messaggio del condomino. Twilio accetta l'invio e lo rifiuta dopo (`63016`): lo si vede solo nel log della callback di stato, la risposta non torna in coda |
| Sandbox | `join` obbligatorio e scadenza dopo 3 giorni (`63015`); un solo numero condiviso da tutti; nome "Twilio Sandbox" |
| Account di prova | Solo numeri verificati (`21608`), prefisso nei messaggi |
| Paesi non abilitati | `21408`: abilitare le Geo permissions. La risposta resta in coda e riparte appena abilitate |
| Credenziali errate o account sospeso | Linee in errore nello stato dell'admin; le risposte aspettano in coda (fino a ~4 ore di tentativi) |
| Testi lunghi | Twilio accetta al massimo 1600 caratteri per messaggio WhatsApp: le risposte si dividono |
| Foto, vocali, posizione | «Posso leggere solo messaggi di testo»; le reazioni (emoji) si ignorano |
| Spunte blu e "sta scrivendo" | Twilio non le offre su questi messaggi: niente spunte |
| Codice di registrazione che non arriva | Aspettare qualche minuto e chiederne un altro dal pannello (`63113` se il codice è sbagliato), oppure scegliere la chiamata. Numeri solo in uscita o fissi senza SMS: usare la chiamata |
| Nome rifiutato da Meta | Il mittente resta `OFFLINE`/`DRAFT` con il motivo nel pannello: niente nomi generici, persone senza attività, URL |
| Cambio di fornitore | Le linee riservate sono per fornitore: passando da Meta a Twilio gli amministratori tornano sul numero comune finché non registrano un numero Twilio. Il numero riservato Meta resta salvato finché non ne registrano uno Twilio (ne vale uno per amministratore) |
| Costi | Twilio aggiunge la sua tariffa per messaggio (ricevuto e inviato) a quella di Meta per le conversazioni; dal 1° ottobre 2026 Meta fa pagare anche le risposte di servizio oltre 1.000 al mese per numero. Contano anche consenso, STOP, «solo testo» e conferme di attivazione |
| STOP | Gestito da noi (`WHATSAPP_OPTIN`, come per Meta): STOP blocca le risposte, AVVIA le riattiva |
| Echo dell'amministratore | Senza coesistenza non arrivano i messaggi scritti dall'amministratore dal telefono: la "pausa" dell'assistente non scatta mai con Twilio |

Riferimenti: [Sandbox](https://www.twilio.com/docs/whatsapp/sandbox),
[Senders API](https://www.twilio.com/docs/whatsapp/register-senders-using-api),
[Self Sign-up](https://www.twilio.com/docs/whatsapp/self-sign-up),
[sicurezza dei webhook](https://www.twilio.com/docs/usage/webhooks/webhooks-security),
[codici di errore](https://www.twilio.com/docs/api/errors).
