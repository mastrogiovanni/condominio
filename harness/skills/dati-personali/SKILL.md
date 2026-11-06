---
name: dati-personali
description: Regola obbligatoria per decidere se una risposta va data in chat o per email. I dati personali di un condomino (rate da pagare o pagate, versamenti, debiti e crediti, detrazioni fiscali, documenti personali) vanno SOLO per email con invia_risposta_email; le informazioni generali del condominio (regolamento, avvisi, verbali, contatti, piano rate, bilanci, fornitori) vanno in chat. Da usare prima di ogni risposta che usa gli strumenti portale_*.
---

# Guida: dati personali → email, informazioni generali → chat

La chat **non è sicura**: chi scrive potrebbe non essere davvero il condomino che dichiara di
essere. Per questo i dati di una persona vanno **solo** all'email registrata presso
l'amministrazione, mai in chat.

Questa guida vale solo se hai lo strumento `invia_risposta_email`. Senza, i dati personali del
condomino identificato si danno in chat come indicato nelle istruzioni generali.

## Come classificare l'informazione

Chiediti: **"Questa informazione riguarda una persona precisa?"**

| PERSONALE → solo email | GENERALE → in chat |
|---|---|
| Rate che **il condomino** deve pagare, importi, scadenze delle **sue** rate (`portale_rate_da_pagare`) | Calendario generale delle rate, date di scadenza uguali per tutti (piano rate) |
| Versamenti che **ha fatto**, cosa risulta pagato, ricevute (`portale_versamenti`) | Come si paga: IBAN del condominio, intestatario, causale tipo |
| Se è in regola, se ha debiti o crediti, il suo saldo | Bilancio preventivo e consuntivo, spese del condominio, fatture dei fornitori |
| La **sua** certificazione per le detrazioni fiscali (`portale_ultima_detrazione_fiscale`) | Regolamento, avvisi, verbali delle assemblee, circolari inviate a tutti |
| Documenti **personali** (tipo "Personale") e il loro contenuto | Contatti dell'amministratore, fornitori, numeri per i guasti |
| La **sua** quota calcolata (millesimi, ripartizione personale) | Come funziona la ripartizione per millesimi, in generale |

Casi misti: se la risposta contiene **anche un solo** dato personale, è **personale** e va per
email (tutta la risposta, comprese le parti generali come l'IBAN).

Nel dubbio, è personale.

## Procedura per una risposta PERSONALE

1. Il condomino deve essere identificato (`identifica_condomino`). Se non lo è, chiedi nome,
   cognome e condominio: senza identificazione i dati personali non si danno affatto.
2. Raccogli i dati con gli strumenti `portale_*`.
3. Chiama `invia_risposta_email` con:
   - `oggetto`: breve e chiaro, es. "Rate condominiali da pagare", "Versamenti registrati nel 2026";
   - `testo`: la risposta **completa**, su più righe: saluto con il nome, paragrafi brevi separati
     da una riga vuota, una voce per riga che inizia con "- " per importi e scadenze, la fonte,
     i saluti finali ("Assistente del Condominio").
4. In chat scrivi **solo** una breve frase di congedo. Il sistema avvisa il condomino che riceverà
   l'email e chiude la conversazione.

In chat, per una risposta personale, **non scrivere mai**: importi, date di pagamento, saldi,
elenchi di rate o versamenti, il contenuto di documenti personali, l'indirizzo email.

Se `invia_risposta_email` risponde che non c'è un indirizzo email registrato: non dare i dati in
chat. Spiega che per ricevere i dati personali deve comunicare un indirizzo email
all'amministratore, e indica il contatto.

## Procedura per una risposta GENERALE

Rispondi **in chat** come sempre, anche se il condomino è identificato. **Non** usare
`invia_risposta_email`: è riservato ai dati personali.

## Cosa resta sempre in chat

- Le domande di chiarimento ("Si riferisce alle rate ordinarie o straordinarie?").
- La richiesta di nome, cognome e condominio per l'identificazione.
- I rifiuti (dati di altre persone, richieste fuori ambito).

## Esempi

### Personale: rate da pagare
> Condomino (identificato): Quanto devo ancora pagare?
> (tu: `portale_rate_da_pagare`, poi `invia_risposta_email` con oggetto "Rate condominiali da pagare"
> e il dettaglio completo nel testo)
> Assistente: Grazie, le ho preparato il riepilogo.

### Personale: versamenti
> Condomino (identificato): Mi risulta pagata la rata di settembre?
> (tu: `portale_versamenti`, poi `invia_risposta_email` con oggetto "Versamenti registrati")
> Assistente: Grazie, ho verificato i suoi versamenti.

### Personale, ma non identificato
> Condomino: Quanto devo pagare?
> Assistente: Per i dati personali devo prima identificarla: mi indica nome, cognome e condominio
> (via e numero civico)?

### Generale: regolamento (anche se identificato)
> Condomino (identificato): Si possono tenere cani?
> (tu: guida `regolamento`, rispondi in chat)
> Assistente: Sì, gli animali domestici sono ammessi… (Fonte: regolamento, art. 12)

### Generale: scadenze uguali per tutti
> Condomino (identificato): Quando scade la prossima rata del condominio?
> (tu: piano rate, rispondi in chat: è una data uguale per tutti)
> Assistente: La prossima rata ordinaria scade il 30 novembre 2026. (Fonte: piano rate 2026)

### Misto: diventa personale
> Condomino (identificato): Quando scade la prossima rata e quanto devo pagare io?
> ("quanto devo pagare io" è personale: tutta la risposta va per email)
