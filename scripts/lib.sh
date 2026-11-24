# Funzioni comuni a start.sh, stop.sh, restart.sh e reconfigure.sh (da includere con "source").
#
# Due progetti docker compose che usano la stessa porta locale (DASHBOARD_PORT, default 8088):
#   compose.yaml        il sistema (core, bot, database, Traefik...)
#   compose.setup.yaml  la configurazione guidata, che scrive .env
# Si avvia il sistema solo se .env contiene SETUP_COMPLETED=true; altrimenti la configurazione.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$ROOT/.env"
cd "$ROOT"

if [ -t 1 ]; then
  B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; N=$'\e[0m'
else
  B=; G=; Y=; R=; N=
fi
info() { printf '%s\n' "$*"; }
ok() { printf '%s✓%s %s\n' "$G" "$N" "$*"; }
warn() { printf '%s!%s %s\n' "$Y" "$N" "$*" >&2; }
die() { printf '%s✕ %s%s\n' "$R" "$*" "$N" >&2; exit 1; }

need_docker() {
  command -v docker >/dev/null 2>&1 || die "Docker non è installato: https://docs.docker.com/engine/install/"
  docker compose version >/dev/null 2>&1 || die "Manca il plugin docker compose (v2): https://docs.docker.com/compose/install/"
  docker info >/dev/null 2>&1 || die "Docker non risponde: è avviato? L'utente $(id -un) può usarlo (gruppo docker)?"
}

# Valore di una variabile in .env (ultima occorrenza, senza apici); vuoto se manca
env_value() {
  [ -f "$ENV_FILE" ] || return 0
  sed -n -E "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "$ENV_FILE" | tail -n 1 | sed -E "s/^['\"]//; s/['\"][[:space:]]*$//"
}

setup_completed() {
  case "$(env_value SETUP_COMPLETED | tr '[:upper:]' '[:lower:]')" in
    true|1|yes|on) return 0 ;;
    *) return 1 ;;
  esac
}

dashboard_port() {
  local p
  p="$(env_value DASHBOARD_PORT)"
  printf '%s' "${p:-8088}"
}

# Nome del progetto compose del sistema (come lo calcola docker compose: cartella in minuscolo)
main_project() {
  local p
  p="$(env_value COMPOSE_PROJECT_NAME)"
  [ -n "$p" ] || p="$(basename "$ROOT")"
  printf '%s' "$p" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9_-]//g'
}

running() { [ -n "$(docker ps -q --filter "label=com.docker.compose.project=$1")" ]; }
main_running() { running "$(main_project)"; }
setup_running() { running condominio-setup; }

setup_compose() { docker compose -f "$ROOT/compose.setup.yaml" "$@"; }
# Tutti i profili (anche "email"), così si fermano anche i servizi facoltativi
main_compose() { docker compose -f "$ROOT/compose.yaml" "$@"; }

wait_http() {
  command -v curl >/dev/null 2>&1 || return 0
  local i
  for i in $(seq 1 60); do
    curl -fsS -o /dev/null "$1" 2>/dev/null && return 0
    sleep 0.5
  done
  return 1
}

start_setup() {
  local port url
  port="$(dashboard_port)"
  url="http://127.0.0.1:$port/"
  SETUP_UID="$(id -u)" SETUP_GID="$(id -g)" \
  CONDOMINIO_DB_EXISTS="$(docker volume inspect "$(main_project)_db-data" >/dev/null 2>&1 && echo 1 || echo 0)" \
    setup_compose up -d --build --remove-orphans
  if wait_http "$url"; then
    ok "Configurazione guidata pronta"
  else
    warn "La configurazione non risponde ancora: log con  docker compose -f compose.setup.yaml logs"
  fi
  info ""
  info "  Apri nel browser di questo computer:  ${B}$url${N}"
  info "  (da un altro computer: ssh -L $port:127.0.0.1:$port utente@server, poi lo stesso indirizzo)"
  info ""
  info "  Alla fine premi ${B}Termina configurazione${N}, poi esegui ${B}./restart.sh${N} per avviare il sistema."
}

stop_setup() {
  if setup_running || [ -n "$(docker ps -aq --filter label=com.docker.compose.project=condominio-setup)" ]; then
    info "Chiusura della configurazione guidata…"
    setup_compose down --remove-orphans >/dev/null 2>&1 || setup_compose down
  fi
}

stop_main() {
  [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$(main_project)")" ] || return 0
  info "Arresto del sistema (i dati restano nei volumi)…"
  # Per fermare bastano i nomi dei servizi: valori segnaposto se .env è ancora incompleto
  local host acme
  host="$(env_value PUBLIC_HOST)"; acme="$(env_value ACME_EMAIL)"
  PUBLIC_HOST="${host:-arresto.invalid}" ACME_EMAIL="${acme:-arresto@invalid}" \
    main_compose --profile '*' down --remove-orphans
}

start_main() {
  [ -f "$ROOT/documenti/README.md" ] || mkdir -p "$ROOT/documenti"
  if [ -n "$(env_value COMPOSE_PROFILES | grep -w email || true)" ] && [ ! -f "$ROOT/email.toml" ]; then
    die "Il servizio e-mail è attivo ma manca email.toml: ./reconfigure.sh per completarlo"
  fi
  info "Avvio del sistema (la prima volta la costruzione delle immagini richiede qualche minuto)…"
  main_compose up -d --build --remove-orphans
  local port host
  port="$(dashboard_port)"; host="$(env_value PUBLIC_HOST)"
  wait_http "http://127.0.0.1:$port/" || warn "L'amministrazione non risponde ancora: log con  docker compose logs -f core"
  ok "Sistema avviato"
  info ""
  info "  Amministrazione (solo da questo computer):  ${B}http://127.0.0.1:$port/${N}"
  case "$(env_value WEBCHAT_ENABLED | tr '[:upper:]' '[:lower:]')" in
    false|0|no|off) ;;
    *) info "  Chat dei condomini:                          ${B}https://$host/${N}" ;;
  esac
  info ""
  info "  Log: docker compose logs -f   ·   Ferma: ./stop.sh   ·   Riavvia: ./restart.sh   ·   Modifica: ./reconfigure.sh"
}

# Rimette SETUP_COMPLETED=false: al prossimo ./start.sh si riapre la configurazione guidata.
# Il file si riscrive al suo posto (cat >), così restano proprietario e permessi.
mark_incomplete() {
  [ -f "$ENV_FILE" ] || return 0
  local tmp
  tmp="$(mktemp)"
  awk 'BEGIN { done = 0 }
       /^[[:space:]]*SETUP_COMPLETED[[:space:]]*=/ { if (!done) print "SETUP_COMPLETED=false"; done = 1; next }
       { print }
       END { if (!done) print "SETUP_COMPLETED=false" }' "$ENV_FILE" >"$tmp"
  cat "$tmp" >"$ENV_FILE"
  rm -f "$tmp"
}
