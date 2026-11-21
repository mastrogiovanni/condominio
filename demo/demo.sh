#!/bin/bash
# Avvio e arresto della demo, pubblicata su internet con un tunnel Cloudflare.
#
#   demo/demo.sh start     costruisce e avvia la demo e il tunnel, poi stampa l'indirizzo pubblico
#   demo/demo.sh stop      ferma tutto (conversazioni e dati restano)
#   demo/demo.sh restart   stop + start (con il quick tunnel l'indirizzo cambia)
#   demo/demo.sh status    stato dei container e indirizzo pubblico
#   demo/demo.sh logs [servizio]   log in tempo reale (es. tunnel, web, core)
#   demo/demo.sh reset     ferma tutto e cancella conversazioni e dati (down -v)
#
# Senza CLOUDFLARE_TUNNEL_TOKEN si usa un quick tunnel (https://....trycloudflare.com, nessun
# account, indirizzo nuovo a ogni avvio). Con CLOUDFLARE_TUNNEL_TOKEN (ambiente o .env) si usa il
# tunnel del proprio account e DEMO_PUBLIC_URL indica il suo indirizzo fisso.
set -euo pipefail
source "$(dirname "$0")/_comune.sh"

PROFILO="$(profilo_tunnel)"
# Tutti i profili, così stop/status/reset trovano il tunnel qualunque sia stato avviato
TUTTI=(--profile tunnel --profile tunnel-named)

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
  local url="$1" codice=DEMO1 porta
  # Come in compose.demo.yaml: DEMO1 solo se la variabile non esiste, vuota = nessun codice
  definita DEMO_ACCESS_CODE && codice="$(valore DEMO_ACCESS_CODE)"
  porta="$(valore DEMO_ADMIN_PORT)"
  echo
  echo "Chat pubblica:   ${url:-(indirizzo non disponibile: demo/demo.sh logs tunnel)}"
  if [ -n "$codice" ]; then
    echo "Codice d'accesso: $codice"
  else
    echo "Codice d'accesso: nessuno (DEMO_ACCESS_CODE vuota: la chat è aperta a chiunque abbia l'indirizzo)"
  fi
  echo "Amministrazione: http://127.0.0.1:${porta:-8098}/ (solo da questo computer)"
}

case "${1:-}" in
  start)
    if [ "$PROFILO" = tunnel-named ] && [ -z "$(valore DEMO_PUBLIC_URL)" ]; then
      echo "Attenzione: CLOUDFLARE_TUNNEL_TOKEN è impostato ma DEMO_PUBLIC_URL no: non saprò dire l'indirizzo." >&2
    fi
    # Dietro il tunnel l'IP vero del visitatore arriva in X-Forwarded-For
    DEMO_TRUST_PROXY=true "${COMPOSE[@]}" --profile "$PROFILO" up -d --build --remove-orphans
    # Se si passa da un tipo di tunnel all'altro, quello vecchio non deve restare acceso
    if [ "$PROFILO" = tunnel ]; then ALTRO=tunnel-named; else ALTRO=tunnel; fi
    "${COMPOSE[@]}" --profile "$ALTRO" stop "$ALTRO" >/dev/null 2>&1 || true
    "${COMPOSE[@]}" --profile "$ALTRO" rm -f "$ALTRO" >/dev/null 2>&1 || true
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
    sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//' >&2
    exit 2
    ;;
esac
