#!/bin/bash
# Avvio locale di un servizio, senza Docker: ./run.sh core|admin|telegram|whatsapp|web|email
# Servono NATS con JetStream (NATS_URL, default nats://localhost:4222) e PostgreSQL
# (DATABASE_URL). Il modo più semplice per averli: docker compose up -d nats db
set -e
cd "$(dirname "$0")"
case "$1" in
  core) exec uv run core.py ;;
  admin) exec uv run admin.py ;;
  telegram|whatsapp|web|email) exec uv run "bot_$1.py" ;;
  *) echo "Uso: $0 core|admin|telegram|whatsapp|web|email" >&2; exit 2 ;;
esac
