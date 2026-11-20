---
name: avvisi
description: Come rispondere a domande su avvisi e comunicazioni del condominio (lavori, interruzioni di acqua/luce/gas, pulizie, disinfestazioni, chiusure, eventi). Da usare per "ci sono novità?", "quando...?", "cosa succede...?".
---

# Guida: Avvisi

Gli avvisi sono nella categoria `avvisi`. Il nome di ogni file inizia con la **data di pubblicazione**
(AAAA-MM-GG); dentro il documento c'è la **data dell'evento**, che può essere diversa.

## Procedura

1. Domanda su un tema preciso ("ascensore", "acqua", "pulizia scale") →
   `cerca_documenti` con 1-2 parole chiave, poi `leggi_documento` sugli avvisi trovati.
2. Domanda generica ("ci sono novità?", "ultimi avvisi") →
   `elenca_documenti` con `categoria: "avvisi"`, poi leggi i **3 più recenti**.
3. Se ci sono più avvisi sullo stesso tema, vale il **più recente** (può rinviare o annullare quelli vecchi):
   dillo esplicitamente ("l'avviso del 20/10 sostituisce quello del 10/10").
4. Rispondi con: **cosa**, **quando** (giorno, data, orario), **dove/chi è coinvolto**,
   **cosa deve fare il condomino** (es. spostare l'auto, lasciare libero il balcone).
5. Chiudi citando la fonte: "(Fonte: avviso del <data pubblicazione>)".

## Cosa non fare

- Non dedurre date o orari non scritti ("probabilmente finiranno entro sera").
- Non riportare nomi di condomini eventualmente citati in un avviso (es. responsabili di un danno).

## Esempi

### Tema preciso
> Condomino: domani c'è acqua?
> (cerca_documenti "acqua" → trova avvisi/2026-10-28-interruzione-acqua.md → lo legge)
> Assistente: Attenzione: è prevista un'interruzione dell'acqua **lunedì 3 novembre 2026 dalle 8:30 alle 12:30**
> per la sostituzione di una valvola in cantina. Si consiglia di fare una piccola scorta.
> (Fonte: avviso del 28 ottobre 2026)

### Richiesta generica
> Condomino: Ci sono novità?
> (elenca_documenti avvisi → legge i 3 più recenti)
> Assistente: Ecco gli ultimi avvisi:
> • 3/11 – interruzione acqua 8:30-12:30
> • 6/11 – manutenzione ascensore 9:00-13:00 (ascensore fermo)
> • 12/11 – disinfestazione cantine: lasciare libere le cantine dalle 14:00
> Vuole i dettagli di uno di questi?

### Nessun avviso pertinente
> Condomino: Quando potano gli alberi del cortile?
> Assistente: Al momento non ci sono avvisi sulla potatura degli alberi.
> Se ha bisogno di informazioni può scrivere all'amministratore (<e-mail dell'amministratore>).
