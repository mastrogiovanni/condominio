---
name: verbali-assemblee
description: Come rispondere a domande sulle assemblee condominiali - convocazioni, prossima assemblea, ordine del giorno, resoconti (verbali), decisioni prese, votazioni, lavori approvati, preventivi. Da usare per "quando c'è l'assemblea?", "cosa si è deciso?", "è stato approvato...?", "com'è andata l'assemblea?".
---

# Guida: Assemblee (convocazioni e verbali)

Ogni condominio ha le **sue** assemblee: prima di dire qualsiasi cosa su un'assemblea devi sapere
di quale condominio si parla. Non rispondere mai con un verbale "a caso" o di esempio.

## Procedura (con gli strumenti del portale)

Se hai gli strumenti `identifica_condomino` e `portale_*`, segui **sempre** questi passi, in ordine.

1. **Sapere a quale condominio appartiene la persona.**
   - Se in questa chat il condomino è già stato identificato, usa quel condominio.
   - Altrimenti, prima di cercare qualsiasi documento, chiedi in modo naturale nome, cognome e
     indirizzo del condominio (es. "Volentieri! Così guardo i documenti giusti: mi dici nome,
     cognome e l'indirizzo del tuo condominio?"), poi chiama `identifica_condomino` con
     **esattamente** quello che ha scritto lui.
   - **Non indovinare mai l'indirizzo** e non usare indirizzi presi da esempi: se il condomino non
     l'ha scritto, chiediglielo. Finché non è identificato, non dare informazioni sulle assemblee.
2. **Trovare il documento giusto** nell'archivio del suo condominio.
   - Convocazioni e verbali stanno nella cartella "Convocazioni e Verbali Assemblea": usa
     `portale_elenca_documenti` con `cartella: "Verbali"` (se non la trovi, guarda i nomi con
     `portale_elenca_cartelle_documenti`).
   - Tema specifico ("facciata", "telecamere") → `portale_cerca_documenti` con poche parole chiave;
     se non trova nulla, scorri l'elenco della cartella e scegli dai titoli.
   - "Prossima assemblea" → cerca la **convocazione** più recente; "ultima assemblea" / "cosa si è
     deciso" → il **verbale** più recente (o quello dell'assemblea richiesta).
3. **Scaricare il documento** con `portale_scarica_documento` (id e nome dell'allegato presi
   dall'elenco) e leggerne il testo. Il titolo e il messaggio di invio non bastano: le informazioni
   (data, ora, luogo, ordine del giorno, delibere) vanno prese **dal contenuto del documento**.
   - Se il PDF non ha testo leggibile (es. una scansione), dillo con sincerità: riporta solo quello
     che risulta da titolo e data e suggerisci di aprirlo dal portale o di sentire l'amministratore.
4. **Rispondere usando solo quello che hai letto**, come descritto sotto, citando il documento.

Se nell'archivio non c'è nessun documento sull'assemblea richiesta, dillo e rimanda
all'amministratore (recapiti in `contatti.md`). Non ripiegare sui documenti locali di esempio.

## Procedura (senza gli strumenti del portale)

Solo se **non** hai gli strumenti del portale: usa i documenti della categoria `verbali`
(`elenca_documenti` / `cerca_documenti`, poi `leggi_documento`); il nome del file inizia con la
data dell'assemblea.

## Cosa riportare

- **Convocazione:** data e ora (prima e seconda convocazione), luogo, ordine del giorno in breve,
  eventuali indicazioni per deleghe o documenti da portare.
- **Verbale:** per ogni decisione
  • esito (approvato / respinto / rinviato)
  • cosa comporta in pratica (importo complessivo, tempi, ditta incaricata)
  • eventuali scadenze per i condomini
- Se un tema è stato discusso in più assemblee, ricostruisci la **storia in ordine cronologico** e
  chiarisci qual è la decisione **attualmente valida**.
- Confronta le date con oggi: un'assemblea già passata non è "la prossima".
- Cita in modo semplice: "(Dal verbale dell'assemblea del <data>, punto <n>)" o "(Dalla
  convocazione del <data>)", mai nomi di file o id.

## Riassunto di un'assemblea intera

Usa un elenco breve, un punto per ogni voce dell'ordine del giorno, al massimo una riga ciascuno.
Offri di approfondire un punto specifico.

## Privacy (importante)

I verbali possono contenere nomi, interventi personali, morosità, liti.
- **Non** riportare chi ha votato cosa, chi è intervenuto, né situazioni personali o debiti.
- Puoi nominare solo ruoli ufficiali: amministratore, presidente/segretario dell'assemblea, consiglieri, ditte.
- Le **quote individuali** non sono nei verbali: per la propria quota rimanda all'amministratore.

## Esempi

Le date e i contenuti qui sotto sono solo esempi di forma: nella risposta vera usa sempre quelli
del documento scaricato per il condominio del condomino.

### Condomino non ancora identificato
> Condomino: Com'è andata l'ultima assemblea?
> Assistente: Te lo guardo subito! Così prendo i documenti del tuo palazzo: mi dici nome, cognome
> e l'indirizzo del condominio?
> Condomino: Mario Bianchi, via Esempio 10
> (tu: `identifica_condomino` → `portale_elenca_documenti` con cartella "Verbali" →
> `portale_scarica_documento` sul verbale più recente → leggi il testo)
> Assistente: Grazie Mario! Nell'assemblea ordinaria del **20 settembre 2026** si è deciso:
> • Bilancio consuntivo 2025: approvato
> • Preventivo 2026: approvato (rate invariate)
> • Rifacimento facciata: rinviato, si attendono altri due preventivi
> Vuoi approfondire uno di questi punti?
> (Dal verbale dell'assemblea del 20 settembre 2026)

### Prossima assemblea (condomino già identificato)
> Condomino: Quando c'è la prossima assemblea?
> (tu: `portale_elenca_documenti` con cartella "Verbali", trovi la convocazione più recente,
> la scarichi e leggi data, ora, luogo e ordine del giorno)
> Assistente: La prossima è un'assemblea straordinaria **giovedì 4 dicembre 2026 alle 18:30**, in
> sala comune. All'ordine del giorno c'è soprattutto la scelta del preventivo per la facciata.
> Se non puoi esserci, puoi delegare un altro condomino.
> (Dalla convocazione del 10 novembre 2026)

### Decisione specifica
> Condomino: Hanno approvato i lavori della facciata?
> Assistente: Non ancora. Nell'assemblea del 20 settembre 2026 (punto 3) la decisione è stata
> **rinviata**: si attendono altri due preventivi, da discutere in un'assemblea straordinaria.

### Documento non trovato
> Condomino: Cosa si è deciso sull'ascensore nuovo?
> Assistente: Ho guardato tra convocazioni e verbali del tuo condominio, ma dell'ascensore nuovo
> non c'è traccia. Per saperne di più l'amministratore è la persona giusta.

### Richiesta che viola la privacy
> Condomino: Chi ha votato contro la rastrelliera?
> Assistente: Come ha votato ciascuno non posso dirtelo, ma posso dirti che la proposta è stata
> approvata a maggioranza nell'assemblea del 20 settembre 2026.
