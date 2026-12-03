#!/bin/bash
# Avvio e arresto della demo, pubblicata su internet con un tunnel ngrok.
#
#   demo/demo.sh start     costruisce e avvia la demo e il tunnel, poi stampa l'indirizzo pubblico
#   demo/demo.sh stop      ferma tutto (conversazioni e dati restano)
#   demo/demo.sh restart   stop + start
#   demo/demo.sh status    stato dei container e indirizzo pubblico
#   demo/demo.sh logs [servizio]   log in tempo reale (es. tunnel, web, core)
#   demo/demo.sh reset     ferma tutto e cancella conversazioni e dati (down -v)
#
# Serve NGROK_AUTHTOKEN (ambiente o .env), da un account ngrok anche gratuito. L'indirizzo è il
# dominio di sviluppo dell'account (fisso), oppure NGROK_URL se impostato (dominio riservato).
set -euo pipefail
source "$(dirname "$0")/_comune.sh"

# Con il profilo, così stop/status/logs/reset trovano anche il tunnel
TUTTI=(--profile tunnel)

attendi_url() {
  local url=""
  for _ in $(seq 1 60); do
    url="$(url_pubblico)"
    [ -n "$url" ] && break
    sleep 1
  done
  printf '%s' "$url"
}

stampa_accesso() {
  local url="$1" porta
  porta="$(valore DEMO_ADMIN_PORT)"
  echo
  echo "Chat pubblica:   ${url:-(indirizzo non disponibile: demo/demo.sh logs tunnel)}"
  echo "Accesso:         libero, senza codice (la chat è aperta a chiunque abbia l'indirizzo)"
  echo "Dashboard:       http://127.0.0.1:${porta:-8098}/ (solo da questo computer; utente demo, password condominio-demo o DEMO_PASSWORD)"
}

case "${1:-}" in
  start)
    if [ -z "$(valore NGROK_AUTHTOKEN)" ]; then
      echo "Manca NGROK_AUTHTOKEN (ambiente o .env): https://dashboard.ngrok.com/get-started/your-authtoken" >&2
      exit 1
    fi
    # Dietro ngrok l'IP vero del visitatore arriva in X-Forwarded-For.
    # --remove-orphans toglie anche i container di servizi non più definiti (es. vecchi tunnel)
    DEMO_TRUST_PROXY=true "${COMPOSE[@]}" "${TUTTI[@]}" up -d --build --remove-orphans
    echo "Attendo l'indirizzo del tunnel..."
    stampa_accesso "$(attendi_url)"
    ;;
  stop)
    "${COMPOSE[@]}" "${TUTTI[@]}" stop
    ;;
  restart)
    "$0" stop
    "$0" start
    ;;
  status)
    "${COMPOSE[@]}" "${TUTTI[@]}" ps
    stampa_accesso "$(url_pubblico)"
    ;;
  logs)
    shift
    "${COMPOSE[@]}" "${TUTTI[@]}" logs -f --tail 100 "$@"
    ;;
  reset)
    "${COMPOSE[@]}" "${TUTTI[@]}" down -v --remove-orphans
    ;;
  *)
    sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//' >&2
    exit 2
    ;;
esac
