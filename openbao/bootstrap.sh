#!/bin/sh
# Servizio openbao-init: prepara OpenBao e lo tiene sbloccato. Idempotente: gira a ogni avvio.
#   1. al primo avvio inizializza OpenBao (1 chiave di sblocco) e salva chiave e token root in
#      /bootstrap/init (sul computer: openbao/init/, mai in git)
#   2. sblocca il server con openbao/init/unseal.key, se il file c'è
#   3. con il token root (openbao/init/root.token, se c'è) crea, o aggiorna, il motore KV
#      "condominio", le policy e un AppRole per ogni servizio; le credenziali
#      AppRole (role_id, secret_id) finiscono in openbao/approle/<servizio>/
#   4. resta in esecuzione e ri-sblocca il server se viene riavviato (es. dopo un reboot)
#
# Con BAO_BOOTSTRAP_MODE=configure (OpenBao condiviso del control plane Kubernetes, che lo
# inizializza e sblocca da sé) fa solo il punto 3 ed esce; il token root lo legge da
# BAO_ROOT_TOKEN_FILE.
set -eu

export BAO_ADDR="${BAO_ADDR:-http://openbao:8200}"
OUT=/bootstrap
OWNER="${BAO_FILES_OWNER:-1000:1000}"   # utente "node" dei container e, di solito, il tuo utente
KV=condominio
MODE="${BAO_BOOTSTRAP_MODE:-full}"
ROOT_TOKEN_FILE="${BAO_ROOT_TOKEN_FILE:-$OUT/init/root.token}"

# Servizio:percorsi KV leggibili. Tenere allineato con ROLE_PATHS in openbao_env.py.
ROLES="core:common,core,llm,cedhouse,gestendo telegram:common,telegram whatsapp:common,whatsapp web:common,webchat email:common,email compose:compose mcp:cedhouse,gestendo,mcp"

log() { echo "[openbao-init] $*"; }

private_file() {  # private_file <percorso> <contenuto>
  umask 077
  printf '%s\n' "$2" > "$1"
  chown "$OWNER" "$1"
  chmod 600 "$1"
}

wait_server() {
  i=0
  until bao status >/dev/null 2>&1 || [ $? -eq 2 ]; do
    i=$((i + 1)); [ $i -gt 60 ] && { log "OpenBao non risponde su $BAO_ADDR"; exit 1; }
    sleep 1
  done
}

initialize() {
  set +e; bao operator init -status >/dev/null 2>&1; rc=$?; set -e
  [ $rc -eq 0 ] && return 0
  [ $rc -ne 2 ] && { log "impossibile leggere lo stato di inizializzazione"; exit 1; }
  log "primo avvio: inizializzo OpenBao"
  mkdir -p "$OUT/init"; chown "$OWNER" "$OUT/init"; chmod 700 "$OUT/init"
  res=$(bao operator init -key-shares=1 -key-threshold=1)
  private_file "$OUT/init/unseal.key" "$(echo "$res" | awk -F': ' '/^Unseal Key 1:/ {print $2}')"
  private_file "$OUT/init/root.token" "$(echo "$res" | awk -F': ' '/^Initial Root Token:/ {print $2}')"
  log "chiave di sblocco e token root salvati in openbao/init/ (copiarli in un posto sicuro)"
}

unseal() {  # 0 = sbloccato
  set +e; bao status >/dev/null 2>&1; rc=$?; set -e
  [ $rc -eq 0 ] && return 0
  if [ -s "$OUT/init/unseal.key" ]; then
    bao operator unseal "$(cat "$OUT/init/unseal.key")" >/dev/null && log "server sbloccato" && return 0
  fi
  return 1
}

configure() {
  if [ ! -s "$ROOT_TOKEN_FILE" ]; then
    log "$ROOT_TOKEN_FILE assente: salto la configurazione di policy e AppRole"
    [ "$MODE" = configure ] && exit 1
    return 0
  fi
  BAO_TOKEN=$(cat "$ROOT_TOKEN_FILE"); export BAO_TOKEN

  bao secrets list | grep -q "^$KV/" || bao secrets enable -path="$KV" -version=2 kv >/dev/null
  bao auth list | grep -q '^approle/' || bao auth enable approle >/dev/null

  mkdir -p "$OUT/approle"; chown "$OWNER" "$OUT/approle"; chmod 700 "$OUT/approle"
  for entry in $ROLES; do
    role=${entry%%:*}; paths=${entry#*:}
    policy=""
    for p in $(echo "$paths" | tr ',' ' '); do
      policy="${policy}path \"$KV/data/$p\" { capabilities = [\"read\"] }
"
    done
    echo "$policy" | bao policy write "condominio-$role" - >/dev/null
    # Token brevi: i servizi lo usano solo all'avvio per leggere la configurazione
    bao write "auth/approle/role/$role" token_policies="condominio-$role" \
      token_ttl=5m token_max_ttl=15m secret_id_ttl=0 secret_id_num_uses=0 >/dev/null
    dir="$OUT/approle/$role"
    mkdir -p "$dir"; chown "$OWNER" "$dir"; chmod 700 "$dir"
    private_file "$dir/role_id" "$(bao read -field=role_id "auth/approle/role/$role/role-id")"
    # secret_id di un altro server (es. passaggio fra OpenBao proprio e condiviso): se ne crea uno nuovo
    if [ -s "$dir/secret_id" ] && ! tr -d '\n' < "$dir/secret_id" \
        | bao write -format=json "auth/approle/role/$role/secret-id/lookup" secret_id=- 2>/dev/null \
        | grep -q '"secret_id_accessor"'; then
      log "secret_id di $role non valido su questo server: lo rigenero"
      rm -f "$dir/secret_id"
    fi
    if [ ! -s "$dir/secret_id" ]; then
      private_file "$dir/secret_id" "$(bao write -f -field=secret_id "auth/approle/role/$role/secret-id")"
      log "creato AppRole $role"
    fi
  done
  unset BAO_TOKEN
}

rm -f /tmp/ready
wait_server
if [ "$MODE" = configure ]; then
  set +e; bao status >/dev/null 2>&1; rc=$?; set -e
  [ $rc -eq 0 ] || { log "OpenBao su $BAO_ADDR non è inizializzato o è sigillato"; exit 1; }
  configure
  log "configurazione completata"
  exit 0
fi
initialize
until unseal; do
  log "OpenBao è sigillato e openbao/init/unseal.key non c'è: sbloccarlo con 'scripts/bao unseal'"
  sleep 10
done
configure
touch /tmp/ready
log "pronto"

# Sorveglianza: se il server riparte sigillato lo sblocca di nuovo
while true; do
  sleep 15
  unseal || log "OpenBao è sigillato: sbloccarlo con 'scripts/bao unseal'"
done
