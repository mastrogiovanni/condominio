# Funzioni comuni a start.sh, stop.sh e restart.sh (da includere con "source").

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

# Con COMPOSE_FILE in .env (es. compose.dashboard-pubblica.yaml) si usano i file indicati lì
main_compose() { docker compose --project-directory "$ROOT" "$@"; }

wait_http() {
  command -v curl >/dev/null 2>&1 || return 0
  local i
  for i in $(seq 1 60); do
    curl -fsS -o /dev/null "$1" 2>/dev/null && return 0
    sleep 0.5
  done
  return 1
}

# Primo avvio: .env con una password del database casuale. Il resto si imposta nell'interfaccia dell'admin.
ensure_env() {
  [ -f "$ENV_FILE" ] && return 0
  if docker volume inspect "$(main_project)_db-data" >/dev/null 2>&1; then
    die "Manca .env ma il database esiste già: rimetti .env (o .env.bak), che contiene la sua password"
  fi
  (umask 077
   printf '# Impostazioni dell'"'"'admin: si cambiano da http://127.0.0.1:8086/ oppure a mano\nPOSTGRES_PASSWORD=%s\n' \
     "$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')" >"$ENV_FILE")
  ok "Creato .env"
}

# La prima configurazione delle versioni precedenti usava la porta della dashboard
remove_old_setup() {
  local ids
  ids="$(docker ps -aq --filter label=com.docker.compose.project=condominio-setup)"
  [ -z "$ids" ] || docker rm -f $ids >/dev/null
}

public_ready() { [ -n "$(env_value PUBLIC_HOST)" ] && [ -n "$(env_value ACME_EMAIL)" ]; }

stop_main() {
  [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$(main_project)")" ] || return 0
  info "Arresto del sistema (i dati restano nei volumi)…"
  main_compose --profile '*' down --remove-orphans
}

start_main() {
  [ -f "$ROOT/documenti/README.md" ] || mkdir -p "$ROOT/documenti"
  info "Avvio del sistema (la prima volta la costruzione delle immagini richiede qualche minuto)…"
  CONDOMINIO_UID="$(stat -c %u "$ENV_FILE" 2>/dev/null || stat -f %u "$ENV_FILE")"
  export CONDOMINIO_UID
  if public_ready; then
    main_compose up -d --build --remove-orphans
  else
    # Senza dominio niente Traefik (porte 80 e 443): il sistema funziona solo su questo computer
    main_compose up -d --build --remove-orphans $(main_compose config --services | grep -vx traefik)
  fi
  local port host
  port="$(dashboard_port)"; host="$(env_value PUBLIC_HOST)"
  local admin_port
  admin_port="$(env_value ADMIN_PORT)"; admin_port="${admin_port:-8086}"
  wait_http "http://127.0.0.1:$admin_port/login" || warn "L'interfaccia dell'admin non risponde ancora: log con  docker compose logs -f admin"
  wait_http "http://127.0.0.1:$port/login" || warn "La dashboard non risponde ancora: log con  docker compose logs -f core"
  ok "Sistema avviato"
  info ""
  info "  Admin (solo da questo computer):      ${B}http://127.0.0.1:$admin_port/${N}"
  info "  Dashboard degli amministratori:       ${B}http://127.0.0.1:$port/${N}"
  if public_ready; then
    info "  Chat dei condomini:                   ${B}https://$host/c/<amministratore>/${N}"
  else
    warn "Chat non pubblicata: imposta dominio ed e-mail in «Indirizzo e porte» dell'admin, poi ./restart.sh"
  fi
  info ""
  info "  Log: docker compose logs -f   ·   Ferma: ./stop.sh   ·   Riavvia: ./restart.sh"
}
