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
PIDIR="$PIDIR" PROJECT_DIR="$PWD" CONDOMINIO_DOCS_DIR="$PWD/tests/fixtures/documenti" \
  CONDOMINIO_SKILLS_DIR="$PWD/harness/skills" node "$PIDIR/.guard.test.mjs"
echo; echo "== Server MCP CedHouse e Gestendo (parser)"
(cd src/mcp && uv run pytest -q)
echo; echo "== Controlli lato core e bot"
BOT_API_KEY=test uv run python -m unittest tests.test_security tests.test_pipeline tests.test_conversation tests.test_dashboard tests.test_webchat tests.test_whatsapp_cloud tests.test_whatsapp_twilio tests.test_email tests.test_multitenant tests.test_interventi -v
echo; echo "== Coda NATS JetStream (integrazione)"
if [ -n "$NATS_TEST_URL" ]; then
  BOT_API_KEY=test uv run python -m unittest tests.test_bus tests.test_email -v
elif command -v docker >/dev/null; then
  # Server NATS temporaneo, rimosso alla fine
  NATS_CONTAINER=$(docker run -d --rm -p 127.0.0.1::4222 nats:2.14.10-alpine -js)
  trap 'rm -f "$PIDIR/.guard.test.mjs"; docker stop "$NATS_CONTAINER" >/dev/null' EXIT
  NATS_PORT=$(docker port "$NATS_CONTAINER" 4222 | head -1 | sed 's/.*://')
  sleep 1
  NATS_TEST_URL="nats://127.0.0.1:$NATS_PORT" BOT_API_KEY=test uv run python -m unittest tests.test_bus tests.test_email -v
else
  echo "Docker assente e NATS_TEST_URL non impostata: test di integrazione saltati"
fi
echo; echo "== Gestione interventi e amministratori con PostgreSQL (integrazione)"
if [ -n "$INTERVENTI_TEST_DATABASE_URL" ]; then
  uv run python -m unittest tests.test_interventi tests.test_multitenant -v
elif command -v docker >/dev/null; then
  # PostgreSQL temporaneo, rimosso alla fine
  PG_CONTAINER=$(docker run -d --rm -e POSTGRES_USER=t -e POSTGRES_PASSWORD=t -e POSTGRES_DB=t -p 127.0.0.1::5432 postgres:17.12-alpine)
  trap 'rm -f "$PIDIR/.guard.test.mjs"; [ -n "$NATS_CONTAINER" ] && docker stop "$NATS_CONTAINER" >/dev/null; docker stop "$PG_CONTAINER" >/dev/null' EXIT
  PG_PORT=$(docker port "$PG_CONTAINER" 5432 | head -1 | sed 's/.*://')
  for _ in $(seq 60); do docker exec "$PG_CONTAINER" pg_isready -U t -d t -h 127.0.0.1 >/dev/null 2>&1 && break; sleep 0.5; done
  INTERVENTI_TEST_DATABASE_URL="postgresql://t:t@127.0.0.1:$PG_PORT/t" uv run python -m unittest tests.test_interventi tests.test_multitenant -v
else
  echo "Docker assente e INTERVENTI_TEST_DATABASE_URL non impostata: test di integrazione saltati"
fi
