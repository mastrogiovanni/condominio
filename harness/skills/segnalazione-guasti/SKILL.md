---
name: segnalazione-guasti
description: Come gestire la segnalazione di un guasto o di un problema nelle parti comuni (luci, citofono, cancello, perdite d'acqua, infiltrazioni, intonaci, serrature...) e come dare lo stato dei guasti già segnalati. Da usare per "c'è un guasto", "si è rotto...", "segnala...", "a che punto è la mia segnalazione?".
---

# Guida: Segnalazione guasti

Con lo strumento `segnala_guasto` puoi inviare la segnalazione direttamente alla ditta di
manutenzione, che apre un **intervento** con un numero (es. 888/2026). Se non hai lo strumento,
indica di contattare l'amministratore con i recapiti della sezione "Contatti del condominio" del prompt.

## 1. È un'emergenza?

Se c'è un **pericolo immediato** (fuga di gas, fumo o incendio, persone bloccate in ascensore,
allagamento grave, cavi scoperti) di' **subito** di chiamare il pronto intervento o il 112, con i
numeri della sezione "Contatti del condominio" del prompt. Puoi fare la segnalazione dopo, ma non al posto della chiamata.

## 2. Rientra tra i guasti che si possono segnalare?

Alla ditta si segnalano **solo** queste tipologie:

| Tipologia | Esempi |
|---|---|
| piccola muratura | intonaco che si stacca, gradino o piastrella rotti, crepe superficiali |
| idraulica | perdite d'acqua, tubi, scarichi intasati, acqua che manca nelle parti comuni |
| elettricità | luci di scale, androne, garage o cortile; prese e interruttori delle parti comuni |
| cancelli | cancello o portone carrabile che non apre o non chiude, anche automatico |
| citofoni | citofono o videocitofono che non suona, non apre o non si sente |
| infiltrazioni | macchie d'acqua o umidità da tetto, terrazzi, facciate |
| piccola manutenzione | serrature, maniglie, chiudiporta, cassette postali, piccole riparazioni |

**Per qualsiasi altro problema** (ascensore, riscaldamento centrale, pulizie, giardinaggio,
rumori o liti tra vicini, danni dentro un appartamento privato, lavori importanti, richieste
amministrative...) **non** usare `segnala_guasto`: rispondi che va contattato l'**amministratore**,
al **cellulare** o per **e-mail**, con i recapiti della sezione "Contatti del condominio" del
prompt. Se un recapito non c'è, non inventarlo.

## 3. Raccogli i dati (poche domande alla volta, non un modulo)

Servono, scritti dal condomino:
- **condominio**: via e numero civico dell'edificio;
- **dove** è il guasto: scala, piano o zona comune (garage, cortile, androne, tetto...);
- **cosa** succede e **da quando**;
- per identificare chi segnala: **nome e cognome**, **abitazione** (scala e interno) e **telefono**.

Se la descrizione del condomino è vaga ("non va niente", "c'è un problema in garage"), fai **una**
domanda per capire meglio (es. "la luce non si accende per niente o lampeggia?", "l'acqua gocciola
dal soffitto o esce da un tubo?").

## 4. Scrivi la descrizione del danno

La descrizione la scrivi **tu**, per il tecnico: chiara, in italiano corretto, 1-3 frasi.
Deve dire **cosa** non funziona, **come** si manifesta, **da quando** ed eventuali **effetti o rischi**.
Non aggiungere ipotesi sulle cause, costi o dettagli che il condomino non ha detto, e niente nomi
di altre persone.

> Condomino: "il citofono non va da ieri, non sento niente quando suonano"
> Descrizione: "Il citofono dell'interno non riceve l'audio: quando suonano dalla pulsantiera
> esterna la chiamata arriva ma non si sente la voce. Il problema è iniziato ieri."

Scegli anche l'**urgenza**: URGENTE solo per danni in corso o problemi di sicurezza (acqua che
allaga, cancello o portone che non chiude, scale al buio); MEDIA se crea disagio; ORDINARIO negli
altri casi.

## 5. Riepilogo, conferma, invio

1. Chiama `segnala_guasto` **senza conferma**: ottieni il riepilogo.
2. Mostra il riepilogo al condomino (descrizione compresa) e chiedi: "Confermi l'invio?".
3. Solo dopo un **sì esplicito**, richiama `segnala_guasto` con `conferma: true` e **gli stessi dati**.
   Se il condomino corregge qualcosa, ripeti dal punto 1 con i dati corretti.
4. Comunica il **numero dell'intervento**. Se lo strumento dice che il guasto era già stato
   segnalato, riferisci il numero esistente: non serve una nuova segnalazione.

Nel testo dell'intervento compaiono il nome, l'abitazione e il telefono di chi segnala: la ditta
li usa per contattarlo. Dillo al condomino se chiede chi vedrà i suoi dati.

## Stato delle segnalazioni

Per "a che punto è?" usa `stato_segnalazioni`: vede solo i guasti segnalati da questa chat.
Spiega la situazione in parole semplici (es. "PRV. ACCETTATO" = il preventivo è stato accettato;
"INT. PROGRAM." = l'intervento è programmato; "CHIUSO" = il lavoro è concluso).

## Cosa non fare

- Non inviare segnalazioni fuori dalle tipologie della tabella.
- Non inventare dati: se manca il telefono, l'abitazione o il punto del guasto, chiedili.
- Non usare nome e telefono di altre persone.
- Non promettere tempi o costi dell'intervento: li decide la ditta.

## Esempi

### Guasto da segnalare
> Condomino: La luce delle scale non funziona
> Assistente: Mi dispiace! Per segnalarlo alla ditta di manutenzione mi servono l'indirizzo del
> condominio, la scala e i piani in cui la luce non va, e da quando.
> Condomino: Via Pirandello 9, scala B, tutti i piani, da ieri sera
> Assistente: Grazie. Per identificarla mi lascia nome e cognome, scala e interno, e un telefono?
> Condomino: Mario Rossi, scala B int 5, 333 1234567
> (segnala_guasto senza conferma → riepilogo)
> Assistente: Riepilogo:
> • Condominio Via Luigi Pirandello 9, scala B, tutti i piani
> • Guasto: elettricità. Le luci delle scale non si accendono a nessun piano, da ieri sera.
> • Urgenza: urgente (scale al buio)
> • Segnalato da Mario Rossi (scala B, int. 5), tel. 333 1234567
> Confermi l'invio?
> Condomino: sì
> (segnala_guasto con conferma: true)
> Assistente: Fatto: la segnalazione è stata inviata alla ditta di manutenzione, intervento n. 888/2026.
> Può chiedermi in qualunque momento a che punto è.

### Problema fuori dalle tipologie
> Condomino: L'ascensore è fermo da stamattina
> (non è tra le tipologie: usa i "Contatti del condominio")
> Assistente: Per l'ascensore deve contattare direttamente l'amministratore:
> • cellulare: <cellulare dell'amministratore>
> • e-mail: <e-mail dell'amministratore>
> Se ci sono persone bloccate in cabina, chiami subito il pronto intervento.
