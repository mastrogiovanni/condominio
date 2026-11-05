# Bot WhatsApp "Eco"

Bot che legge i messaggi WhatsApp che ricevi e **risponde automaticamente con lo stesso identico messaggio**, ma **solo ai mittenti che scegli tu**.

- **Gratuito**: nessun abbonamento, nessuna API a pagamento, nessun account business.
- Usa il **tuo numero WhatsApp normale**, collegato come "dispositivo collegato" (come WhatsApp Web).
- Nessun browser richiesto: usa la libreria open-source [Baileys](https://github.com/WhiskeySockets/Baileys).

---

## ⚠️ Prima di iniziare: da sapere

1. **Non è un servizio ufficiale di WhatsApp.** Baileys si comporta come WhatsApp Web. Meta vieta l'uso di client non ufficiali e automatismi nei Termini di Servizio: c'è un **rischio (basso ma reale) che il numero venga sospeso**, soprattutto se il bot invia molti messaggi o scrive a sconosciuti. Questo bot risponde solo a chi ti ha scritto, con un piccolo ritardo, per ridurre il rischio. Se ti preoccupa, **usa un numero secondario** (es. una SIM economica).
2. Il telefono **non deve restare acceso**: dopo il collegamento il bot funziona in autonomia (come WhatsApp Web). Ma se il telefono resta offline per più di ~14 giorni, WhatsApp scollega i dispositivi collegati.
3. Il bot deve restare **in esecuzione** su un computer acceso e connesso a Internet (il tuo PC, un Raspberry Pi, un piccolo server…).
4. La cartella `auth/` contiene la sessione WhatsApp: **chi la possiede può leggere e inviare messaggi a tuo nome**. Non condividerla e non caricarla su Git (è già esclusa nel `.gitignore`).

---

## 1. Requisiti

- **Node.js 20 o superiore** — verifica con:
  ```bash
  node --version
  ```
  Se manca o è vecchio, su Ubuntu/Debian:
  ```bash
  curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
  sudo apt install -y nodejs
  ```
- Un telefono con WhatsApp attivo sul numero che vuoi usare.

## 2. Installazione

```bash
cd whatsapp-echo
npm install
```

## 3. Configurazione

Crea il file di configurazione partendo dall'esempio:

```bash
cp config.example.json config.json
```

Apri `config.json` e modificalo:

```json
{
  "allowedSenders": ["393331234567", "393407654321"],
  "allowAll": false,
  "replyInGroups": false,
  "echoMedia": true,
  "replyDelayMs": 1500,
  "pairingPhone": "",
  "logLevel": "info"
}
```

| Opzione | Significato |
|---|---|
| `allowedSenders` | **Elenco dei mittenti a cui il bot risponde.** Numeri in formato internazionale, **con prefisso del paese, senza `+`, spazi o zeri iniziali** (Italia: `39` + numero → `393331234567`). Spazi, `+` e trattini vengono comunque ripuliti automaticamente. |
| `allowAll` | Se `true` risponde a **tutti** ignorando `allowedSenders`. Sconsigliato. |
| `replyInGroups` | Se `true` risponde anche nei gruppi (sempre solo ai mittenti autorizzati). Di default `false`: solo chat private. |
| `echoMedia` | Se `true`, oltre al testo rimanda indietro anche foto, video, audio, vocali, sticker, documenti, posizioni (appariranno come "Inoltrato"). Se `false`, risponde solo ai messaggi di testo. |
| `replyDelayMs` | Attesa in millisecondi prima di rispondere (1500 = 1,5 s). Un piccolo ritardo rende il comportamento più "umano". |
| `pairingPhone` | Lascia vuoto per collegarti con il **QR code**. Se invece inserisci il tuo numero (es. `393331234567`) il bot ti mostrerà un **codice a 8 caratteri** da inserire sul telefono: utile se non riesci a inquadrare il QR (es. su un server remoto). |
| `logLevel` | `debug`, `info`, `warn` o `error`. |

> **Non conosci il formato esatto di un mittente?** Avvia il bot con `allowedSenders` vuoto (`[]`): ogni messaggio ricevuto viene registrato nel terminale come
> `Ignorato messaggio da 393331234567 (Mario)`. Copia quel numero in `allowedSenders` e riavvia.

## 4. Primo avvio e collegamento a WhatsApp

```bash
npm start
```

### Metodo A — QR code (predefinito)

Nel terminale compare un QR code. Sul telefono:

1. Apri **WhatsApp**
2. **Android**: menu ⋮ → **Dispositivi collegati** · **iPhone**: **Impostazioni** → **Dispositivi collegati**
3. Tocca **Collega un dispositivo** e inquadra il QR nel terminale.

> Se il QR è troppo grande o deformato, ingrandisci la finestra del terminale o riduci lo zoom (Ctrl + -). Il QR si rigenera ogni ~20 secondi: se scade, aspetta quello nuovo.

### Metodo B — Codice di abbinamento (senza QR)

Imposta `"pairingPhone": "393331234567"` (il **tuo** numero) in `config.json`, oppure avvia con:

```bash
PAIRING_PHONE=393331234567 npm start
```

Il terminale mostrerà qualcosa come `CODICE DI ABBINAMENTO: ABCD-1234`. Sul telefono: **Dispositivi collegati → Collega un dispositivo → Collega con numero di telefono** e inserisci il codice.

### Collegamento riuscito

Vedrai:

```
31/10/2026, 19:30:00 [INFO] Connesso come 393331234567. In ascolto...
31/10/2026, 19:30:00 [INFO] Mittenti autorizzati: 393331234567, 393407654321
```

La sessione viene salvata nella cartella `auth/`: **ai prossimi avvii non serve più scansionare il QR**.

## 5. Prova

Da uno dei telefoni presenti in `allowedSenders`, scrivi al numero collegato al bot, ad esempio `Ciao!`. Dopo circa 1,5 secondi riceverai in risposta `Ciao!`. Nel terminale:

```
[INFO] Eco testo a 393331234567 (Mario): Ciao!
```

> **Attenzione**: i messaggi che invii tu stesso (dal tuo telefono o da altri dispositivi) vengono ignorati, per evitare cicli infiniti. Per provare serve quindi **un altro telefono/numero** che scriva al numero del bot.

Per fermare il bot: **Ctrl + C**.

## 6. Tenerlo sempre attivo (opzionale, Linux)

Per farlo partire automaticamente all'accensione e riavviarlo in caso di problemi, dopo aver completato il collegamento (punto 4):

```bash
./install-service.sh
```

Comandi utili:

```bash
journalctl --user -u whatsapp-echo -f        # log in tempo reale
systemctl --user restart whatsapp-echo       # riavvia (es. dopo aver modificato config.json)
systemctl --user stop whatsapp-echo          # ferma
systemctl --user disable --now whatsapp-echo # disattiva l'avvio automatico
sudo loginctl enable-linger $USER            # mantiene il bot attivo anche senza login
```

> Le modifiche a `config.json` hanno effetto **solo dopo un riavvio** del bot.

Alternative: lasciarlo aperto in una sessione `tmux`/`screen`, oppure usare `pm2` (`npm i -g pm2 && pm2 start bot.js --name whatsapp-echo`).

## 7. Come funziona

```
messaggio in arrivo
   │
   ├─ inviato da me?                       → ignora (evita loop)
   ├─ stato / broadcast / canale?          → ignora
   ├─ gruppo e replyInGroups = false?      → ignora
   ├─ reazione / modifica / eliminazione?  → ignora
   ├─ mittente non in allowedSenders?      → ignora (scrive nel log chi era)
   │
   └─ attende replyDelayMs, poi
        ├─ testo        → risponde con lo stesso testo
        └─ altro media  → lo rimanda indietro (se echoMedia = true)
```

WhatsApp a volte identifica i contatti con un ID anonimo (`@lid`) invece che con il numero di telefono: il bot prova a convertirlo automaticamente nel numero. Se non ci riesce, nel log comparirà un numero lungo e "strano" (l'ID LID): puoi aggiungere **anche quello** ad `allowedSenders`, funziona lo stesso.

## 8. Risoluzione problemi

| Problema | Soluzione |
|---|---|
| `File di configurazione non trovato` | Esegui `cp config.example.json config.json`. |
| Il bot non risponde a un contatto | Controlla nel log la riga `Ignorato messaggio da …` e copia **esattamente** quel numero in `allowedSenders`, poi riavvia. |
| `Sessione disconnessa dal telefono` | Hai rimosso il dispositivo da WhatsApp (o è scaduto). Cancella la cartella `auth/` (`rm -rf auth`) e riavvia per ricollegare. |
| Il QR non si riesce a scansionare | Usa il Metodo B (codice di abbinamento). |
| `Connessione chiusa … Riconnessione` ripetuto | Normale in caso di rete instabile: il bot si riconnette da solo. Se continua all'infinito, cancella `auth/` e ricollega. |
| Non ricevo più notifiche sul telefono | Il bot è configurato per non risultare "online", quindi le notifiche dovrebbero arrivare; se non succede, chiudi eventuali sessioni di WhatsApp Web aperte. |
| Errori dopo un aggiornamento di WhatsApp | Aggiorna la libreria: `npm install @whiskeysockets/baileys@latest`. |

## File del progetto

| File | Descrizione |
|---|---|
| `bot.js` | Il bot |
| `config.example.json` | Esempio di configurazione |
| `config.json` | La tua configurazione (da creare, non versionata) |
| `auth/` | Sessione WhatsApp (creata al primo avvio, **riservata**) |
| `install-service.sh` | Installa il bot come servizio systemd |
