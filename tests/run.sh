#!/bin/bash
# Esegue i test di sicurezza (non chiamano il modello, nessun costo).
set -e
cd "$(dirname "$0")/.."
PIDIR="$(dirname "$(dirname "$(readlink -f "$(command -v pi)")")")"
# Pi installato come binario a sé (es. ~/.pi/agent/bin/pi): si usa il pacchetto npm globale
[ -d "$PIDIR/node_modules/jiti" ] || PIDIR="$(npm root -g)/@earendil-works/pi-coding-agent"
echo "== Estensione harness/guard.ts"
# Il test va eseguito dalla cartella di Pi per risolvere jiti/typebox
cp tests/guard.test.mjs "$PIDIR/.guard.test.mjs"
trap 'rm -f "$PIDIR/.guard.test.mjs"' EXIT
PIDIR="$PIDIR" PROJECT_DIR="$PWD" CONDOMINIO_DOCS_DIR="$PWD/documenti" \
  CONDOMINIO_SKILLS_DIR="$PWD/harness/skills" node "$PIDIR/.guard.test.mjs"
echo; echo "== Server MCP CedHouse (parser)"
(cd mcp && uv run pytest -q)
echo; echo "== Controlli lato bot"
BOT_API_KEY=test uv run python -m unittest tests.test_security tests.test_pipeline tests.test_dashboard tests.test_webchat -v
