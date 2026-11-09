---
name: branch-completato
description: Chiude il lavoro in corso con un giro completo su GitHub - commit su un nuovo ramo, push, pull request con i dettagli, merge, ritorno su main e fetch/pull. Da usare quando l'utente dice che il branch (o il lavoro, la modifica) è completato, finito, pronto, "chiudi il branch", "branch completato", "fai PR e merge".
---

# Branch completato: commit, PR, merge e ritorno su main

Quando l'utente dice che il branch è completato, esegui **tutti** i passi qui sotto, in ordine,
senza chiedere conferma a ogni passo: la frase dell'utente vale come autorizzazione a fare commit,
push, aprire la PR e fare il merge. Fermati e chiedi solo nei casi indicati in "Quando fermarsi".

## 1. Controlla cosa c'è da salvare

```
git status --short
git diff --stat
git branch --show-current
```

- Includi **tutte** le modifiche della cartella di lavoro, anche i file nuovi.
- Non includere mai segreti o file locali: `.env`, `*.env` con valori veri, `email.toml`,
  `openbao/init/`, `openbao/approle/`, token, chiavi, dump del portale con dati personali.
  Se ne vedi uno non ignorato da `.gitignore`, lascialo fuori e dillo all'utente.
- Se non c'è niente da salvare e il ramo corrente non ha commit da unire, dillo e fermati.

## 2. Ramo

- Se sei su `main`, crea un ramo nuovo con un nome breve e descrittivo, nello stile del
  repository: `feature/<argomento-in-italiano>` (es. `feature/dashboard-markdown`,
  `feature/assemblee-e-dati-personali`). Usa `fix/...` solo per correzioni di bug.
  `git switch -c feature/<nome>`
- Se sei già su un ramo diverso da `main`, resta su quello.

## 3. Test

Lancia i test che riguardano i file modificati:

- `bash tests/run.sh` se hai toccato `harness/`, `mcp/`, i servizi Python o `tests/`;
- per sole modifiche a `web/`: `node --check` sugli script e
  `BOT_API_KEY=test uv run python -m unittest tests.test_dashboard`;
- per sole modifiche alla documentazione: nessun test.

Se un test fallisce, **fermati**: riporta l'errore e non fare commit né merge. Se il test fallisce
anche senza le modifiche (verificalo con `git stash`), dillo all'utente e chiedi come procedere.

## 4. Commit

- Raggruppa in **commit separati** le modifiche indipendenti (un argomento per commit); se è un
  solo argomento, un commit solo.
- Messaggio in italiano, come nella cronologia del repository:
  - prima riga breve (massimo ~70 caratteri), con il prefisso dell'area se utile
    ("Dashboard: ...", "Assemblee: ...", "System prompt: ...");
  - riga vuota, poi il **perché** (il problema di partenza) e il **cosa** (elenco puntato con
    i file o le parti toccate);
  - in fondo le righe di attribuzione indicate dal sistema per i commit.
- Usa un heredoc (`git commit -F - <<'EOF'`) per i messaggi su più righe.

## 5. Push e pull request

```
git push -u origin <ramo>
gh pr create --base main --head <ramo> --title "<titolo>" --body-file - <<'EOF'
...
EOF
```

Il corpo della PR, in italiano, ha queste sezioni:

- **Perché**: il problema o la richiesta di partenza (es. la chat in cui si è visto il bug).
- **Cosa cambia**: elenco puntato per area/file, con le scelte importanti (es. sicurezza, privacy).
- **Test**: cosa hai eseguito e con che esito; cosa **non** è stato provato e perché.
- Se dopo il merge serve un'azione (es. `scripts/bao compose up -d --build core`), scrivila.
- In fondo la riga di attribuzione indicata dal sistema per le pull request.

Non scrivere mai nella PR dati personali veri (nomi di condomini, e-mail, importi delle chat).

## 6. Merge

```
gh pr checks <numero>
gh pr merge <numero> --merge
gh pr view <numero> --json state,mergeCommit -q '.state + " " + .mergeCommit.oid'
```

- Usa sempre `--merge` (merge commit), come le PR precedenti; non `--squash` né `--rebase`.
- Se ci sono controlli in corso, aspettali; se un controllo fallisce o GitHub segnala conflitti,
  **fermati** e riporta il problema senza forzare il merge.
- Non cancellare il ramo, salvo richiesta dell'utente.

## 7. Ritorno su main e aggiornamento

```
git switch main
git fetch --prune origin
git pull --ff-only
git log --oneline -3
git status --short
```

## 8. Resoconto all'utente

In poche righe: nome del ramo, commit creati (hash e titolo), link della PR, hash del merge
commit, conferma che `main` è aggiornato e la cartella di lavoro pulita (o cosa è rimasto fuori e
perché), più eventuali azioni da fare dopo il merge.

## Quando fermarsi e chiedere

- Test che falliscono per colpa delle modifiche.
- Conflitti, controlli falliti o merge rifiutato da GitHub.
- File che sembrano segreti o dati personali tra le modifiche.
- Modifiche che chiaramente non c'entrano con il lavoro (es. file di prova): chiedi se includerle.
- `git pull --ff-only` che non riesce (main locale divergente): non fare reset, chiedi.
