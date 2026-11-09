#!/bin/bash
# Avvio locale di un servizio, senza Docker: ./run.sh core|telegram|whatsapp|web|email
# Servono NATS con JetStream (NATS_URL, default nats://localhost:4222) e, per il core, PostgreSQL
# (DATABASE_URL); per email, il file email.toml (EMAIL_CONFIG). Il modo più semplice per averli:
#   scripts/bao compose up -d nats db
# Configurazione e segreti da OpenBao (docs/OPENBAO.md): BAO_ADDR in .env, credenziali AppRole del
# servizio in openbao/approle/<servizio>/ (BAO_ROLE qui sotto).
set -e
cd "$(dirname "$0")"
case "$1" in
  core) BAO_ROLE=${BAO_ROLE:-core} exec uv run core.py ;;
  telegram|whatsapp|web|email) BAO_ROLE=${BAO_ROLE:-$1} exec uv run "bot_$1.py" ;;
  *) echo "Uso: $0 core|telegram|whatsapp|web|email" >&2; exit 2 ;;
esac
