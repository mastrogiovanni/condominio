#!/bin/bash
# Avvio locale di un servizio, senza Docker: ./run.sh core|telegram|whatsapp|web
# Servono NATS con JetStream (NATS_URL, default nats://localhost:4222) e, per il core, PostgreSQL
# (DATABASE_URL). Il modo più semplice per averli: docker compose up -d nats db
set -e
cd "$(dirname "$0")"
case "$1" in
  core) exec uv run core.py ;;
  telegram|whatsapp|web) exec uv run "bot_$1.py" ;;
  *) echo "Uso: $0 core|telegram|whatsapp|web" >&2; exit 2 ;;
esac
