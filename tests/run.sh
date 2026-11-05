#!/bin/bash
# Esegue i test di sicurezza (non chiamano il modello, nessun costo).
set -e
cd "$(dirname "$0")/.."
PIDIR="$(dirname "$(dirname "$(readlink -f "$(command -v pi)")")")"
echo "== Estensione harness/guard.ts"
# Il test va eseguito dalla cartella di Pi per risolvere jiti/typebox
cp tests/guard.test.mjs "$PIDIR/.guard.test.mjs"
trap 'rm -f "$PIDIR/.guard.test.mjs"' EXIT
PIDIR="$PIDIR" PROJECT_DIR="$PWD" CONDOMINIO_DOCS_DIR="$PWD/documenti" \
  CONDOMINIO_SKILLS_DIR="$PWD/harness/skills" node "$PIDIR/.guard.test.mjs"
echo; echo "== Controlli lato bot"
BOT_API_KEY=test uv run python -m unittest tests.test_security tests.test_pipeline -v
