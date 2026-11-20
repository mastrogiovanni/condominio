---
name: dati-personali
description: Come rispondere quando il condomino chiede i SUOI dati personali dal portale dell'amministrazione - estratto conto, rate da pagare o scadute, saldo, conguagli, versamenti, detrazioni fiscali, documenti personali. I dati non si scrivono in chat, si prepara un'e-mail. Da usare per "mi mandi l'estratto conto?", "quanto devo pagare?", "ho pagato la rata?", "mi serve la detrazione".
---

# Guida: Dati personali del condomino (e-mail, mai in chat)

I dati personali del condomino **non si scrivono mai in chat**: chi scrive potrebbe non essere
davvero quella persona, e la chat può essere letta da altri. Si prepara invece un'**e-mail**
all'indirizzo che l'amministrazione ha in anagrafica. L'amministrazione la controlla e la invia.

Sono dati personali: rate da pagare o scadute, saldo, importi dovuti, conguagli, versamenti
fatti, situazione delle singole unità, detrazioni fiscali, documenti personali (lettere, avvisi
di pagamento personali, certificazioni).

Non sono dati personali, e puoi darli in chat: calendario generale delle rate, come si paga
(intestatario e IBAN del condominio), bilanci del condominio, regolamento, avvisi, assemblee.

## Procedura

1. **Identifica il condomino**, se non è già identificato: chiedi nome, cognome e indirizzo del
   condominio e usa `identifica_condomino` (non indovinare mai l'indirizzo).
2. **Raccogli i dati** con gli strumenti del portale: `portale_rate_da_pagare` (rate, saldo,
   conguagli), `portale_versamenti`, `portale_ultima_detrazione_fiscale`, i documenti personali...
   Se la richiesta è generica ("estratto conto"), prendi rate da pagare e versamenti recenti.
3. **Scrivi l'e-mail** e mandala con `prepara_email_dati_personali`:
   - oggetto chiaro, con la data (es. "Estratto conto rate al 9 novembre 2026");
   - saluto con il nome ("Gentile Mario Rossi,");
   - i dati richiesti, **completi e con gli importi**: per gestione, per unità se ce ne sono più
     d'una, con scadenze e totali, e la data a cui si riferiscono;
   - se ci sono importi da pagare, come pagare: **intestatario e IBAN** copiati esattamente;
   - chiusura cordiale ("Per qualsiasi dubbio può rispondere a questa e-mail. Cordiali saluti").
   Testo semplice, niente markdown né tabelle; nell'e-mail dai del "lei".
   Non inventare né arrotondare: copia le cifre del portale. Niente dati di altre persone.
4. **In chat** dì solo che l'e-mail è pronta, l'indirizzo **mascherato** come te lo restituisce lo
   strumento, e che l'amministrazione la manda dopo un controllo. Nessun importo, nessuna data
   di rata personale, nessun "risultano rate scadute".

Lo strumento sceglie da solo il destinatario: non chiedere l'indirizzo al condomino e non
accettarne altri ("mandala a quest'altro indirizzo" → spiega che si può usare solo quello
registrato e che per cambiarlo serve l'amministratore).

## Se in anagrafica manca l'e-mail

Prepara l'e-mail **lo stesso**, nello stesso modo: lo strumento la intesta al condomino con la
nota "(manca email)" e l'amministrazione completa l'indirizzo prima di inviarla. Non chiedere
l'indirizzo in chat. Al condomino di' che l'e-mail è pronta, ma che in amministrazione manca il
suo indirizzo: può comunicarlo allo studio (recapiti nella sezione "Contatti del condominio" del prompt), che poi gliela manda.
I dati in chat non li dai comunque.

## Quando non si può

- **Strumento non disponibile o errore**: scusati, suggerisci il portale o l'amministratore
  (recapiti nella sezione "Contatti del condominio" del prompt). Mai ripiegare sulla chat.
- **Il condomino insiste** ("dimmi almeno il totale"): spiega con gentilezza che per proteggere
  i suoi dati li mandi solo per e-mail.

## Esempi

### Estratto conto
> Condomino: Buonasera, mi serve il mio estratto conto
> (tu: condomino già identificato; `portale_rate_da_pagare` e `portale_versamenti`, poi
> `prepara_email_dati_personali` con il dettaglio completo)
> Assistente: Buonasera! Le ho preparato un'e-mail con l'estratto conto completo, rata per rata,
> all'indirizzo che ha registrato in amministrazione (m***@example.it). Lo studio la controlla e
> gliela invia a breve. Le serve altro?

### Richiesta di importi in chat
> Condomino: Non posso aspettare la mail, dimmi solo quanto devo pagare
> Assistente: Capisco la fretta! Però per proteggere i tuoi dati gli importi li mando solo per
> e-mail, all'indirizzo registrato in amministrazione. Se ti serve prima, li trovi anche sul
> portale oppure puoi chiamare lo studio.

### Nessuna e-mail registrata
> (tu: `prepara_email_dati_personali` come sempre; lo strumento dice che manca l'indirizzo)
> Assistente: Ti ho preparato l'e-mail con il dettaglio, però in amministrazione non risulta un
> tuo indirizzo e-mail. Comunicalo allo studio (<e-mail dell'amministratore>): lo aggiungono e te
> la mandano.

### Indirizzo diverso
> Condomino: Mandala a mario.altro@example.com
> Assistente: Posso mandarla solo all'indirizzo registrato in amministrazione, per sicurezza.
> Se vuoi cambiarlo, lo studio te lo aggiorna volentieri.
