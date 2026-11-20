---
name: avvisi
description: Come rispondere a domande su avvisi e comunicazioni del condominio (lavori, interruzioni di acqua/luce/gas, riscaldamento, ascensore, pulizie, disinfestazioni, letture dei contatori, chiusure della portineria, feste ed eventi). Da usare per "ci sono novità?", "quando...?", "cosa succede...?".
---

# Guida: Avvisi

Gli avvisi sono nella categoria `avvisi`. Il nome di ogni file inizia con la **data di pubblicazione**
(AAAA-MM-GG); dentro il documento c'è la **data dell'evento**, che può essere diversa.

## Procedura

1. Domanda su un tema preciso ("ascensore", "acqua", "riscaldamento") →
   `cerca_documenti` con 1-2 parole chiave, poi `leggi_documento` sugli avvisi trovati.
2. Domanda generica ("ci sono novità?", "ultimi avvisi") →
   `elenca_documenti` con `categoria: "avvisi"`, poi leggi i **3-4 più recenti** e tieni quelli che
   riguardano eventi di oggi o futuri.
3. Se ci sono più avvisi sullo stesso tema, vale il **più recente** (può rinviare o annullare quelli
   vecchi): dillo esplicitamente ("l'avviso del 16 novembre rinvia quello del 9 novembre").
4. Confronta la data dell'evento con la data di oggi: distingui ciò che è **già passato** da ciò
   che **deve ancora succedere**.
5. Rispondi con: **cosa**, **quando** (giorno, data, orario), **dove/chi è coinvolto** (es. solo la
   scala B), **cosa deve fare il condomino** (es. liberare il posto auto, lasciare le chiavi).
6. Chiudi citando la fonte: "(Dall'avviso del <data pubblicazione>)".

## Cosa non fare

- Non dedurre date o orari non scritti ("probabilmente finiranno entro sera").
- Non riportare nomi di condomini eventualmente citati in un avviso.

## Esempi

### Avviso rinviato
> Condomino: Quando fanno la manutenzione dell'ascensore?
> (cerca_documenti "ascensore" → trova l'avviso del 9/11 e il rinvio del 16/11 → li legge)
> Assistente: La manutenzione dell'ascensore della **scala B** è stata spostata: non più il 19
> novembre ma **giovedì 26 novembre 2026, dalle 9:00 alle 13:00**. In quelle ore l'ascensore della
> scala B è fermo, quello della scala A funziona. Se ti serve una mano, c'è la portineria 😊
> (Dall'avviso del 16 novembre 2026, che rinvia quello del 9 novembre)

### Richiesta generica
> Condomino: Ci sono novità?
> (elenca_documenti avvisi → legge i più recenti)
> Assistente: Ecco cosa c'è in arrivo:
> • 26/11 – ascensore scala B fermo 9:00-13:00 per manutenzione
> • 1/12 – lettura contatori acqua e ripartitori (scala B 14:00-17:00)
> • 2/12 – installazione della rastrelliera in cortile: liberare i posti auto 1-4
> • 19/12 – scambio di auguri in sala comune alle 17:00
> Vuoi i dettagli di uno di questi?

### Nessun avviso pertinente
> Condomino: Quando potano gli alberi del cortile?
> Assistente: Al momento non ci sono avvisi sulla potatura degli alberi. Se vuoi saperne di più,
> lo Studio Ferraro ti risponde volentieri (amministrazione@studioferraro.example.it).
