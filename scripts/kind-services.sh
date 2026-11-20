#!/usr/bin/env bash
# Collega il condominio ai servizi condivisi (indirizzi e Secret in config.toml, [services.*]) o ai
# suoi servizi propri, secondo SHARED_* (calcolati da scripts/kind_config.py).
#
#   endpoints     Secret condominio-endpoints: NATS_URL, DATABASE_URL, REDIS_URL
#   env FILE      Secret condominio-env dal .env (come env_file di compose: apici tolti)
#   postgres      utente e database "condominio" nel PostgreSQL condiviso (idempotente)
#
# Variabili (le esporta il Makefile da .config.mk): KUBE_CONTEXT NAMESPACE MANIFEST_DIR K8S_DIR
# SERVICES_NS SHARED_{POSTGRES,REDIS,NATS}
# PG_{HOST,PORT,DATABASE,USER,ADMIN_POD,ADMIN_USER,ADMIN_DB} REDIS_URL_BASE REDIS_PASSWORD_SECRET
# NATS_URL_BASE NATS_TOKEN_SECRET
# Le password non passano mai dagli argomenti dei comandi: solo da stdin o da file.
set -euo pipefail

k() { kubectl --context "$KUBE_CONTEXT" -n "$NAMESPACE" "$@"; }
svc() { kubectl --context "$KUBE_CONTEXT" -n "$SERVICES_NS" "$@"; }
die() { echo "$*" >&2; exit 1; }
secret_value() {  # secret_value <namespace> <secret> <chiave>
	local v
	v="$(kubectl --context "$KUBE_CONTEXT" -n "$1" get secret "$2" -o "jsonpath={.data.$3}" 2>/dev/null)" \
		|| die "Manca il Secret $1/$2"
	[ -n "$v" ] || die "Il Secret $1/$2 non ha la chiave $3"
	printf '%s' "$v" | base64 -d
}

secret_ref() {  # secret_ref namespace/secret/chiave
	local ns name key
	IFS=/ read -r ns name key <<<"$1"
	secret_value "$ns" "$name" "$key"
}

urlencode() {  # da stdin
	python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.stdin.read(), safe=""), end="")'
}

with_credentials() {  # with_credentials URL [utente]: credenziale da stdin -> URL con utente:credenziale@
	python3 -c '
import sys, urllib.parse
url, user = sys.argv[1], sys.argv[2]
secret = urllib.parse.quote(sys.stdin.read(), safe="")
u = urllib.parse.urlsplit(url)
userinfo = f"{user}:{secret}" if user is not None and user != "-" else secret
print(urllib.parse.urlunsplit(u._replace(netloc=f"{userinfo}@{u.netloc}")), end="")' "$1" "${2--}"
}

require_service() {  # require_service URL-o-host VARIABILE: se è un Service di questo cluster, deve esistere
	local host name ns
	host="$(python3 -c 'import sys, urllib.parse; a = sys.argv[1]; print(urllib.parse.urlsplit(a if "//" in a else "//" + a).hostname)' "$1")"
	case "$host" in
		*.*.svc.cluster.local|*.*.svc) ;;
		*) return 0 ;;
	esac
	name="${host%%.*}"; ns="${host#*.}"; ns="${ns%%.*}"
	kubectl --context "$KUBE_CONTEXT" -n "$ns" get service "$name" >/dev/null 2>&1 || die \
		"Manca il Service $ns/$name ($1): eseguire make up in $K8S_DIR, o $2=0 per usare quello del condominio"
}

endpoints() {
	local db_pw
	env_file="$(mktemp)"
	trap 'rm -f "$env_file"' EXIT
	chmod 600 "$env_file"
	db_pw="$(secret_value "$NAMESPACE" condominio-db password | urlencode)"

	if [ "$SHARED_POSTGRES" = 1 ]; then
		require_service "$PG_HOST" SHARED_POSTGRES
		echo "DATABASE_URL=postgresql://$PG_USER:$db_pw@$PG_HOST:$PG_PORT/$PG_DATABASE"
	else
		echo "DATABASE_URL=postgresql://condominio:$db_pw@condominio-db:5432/condominio"
	fi >>"$env_file"

	if [ "$SHARED_REDIS" = 1 ]; then
		require_service "$REDIS_URL_BASE" SHARED_REDIS
		echo "REDIS_URL=$(secret_ref "$REDIS_PASSWORD_SECRET" | with_credentials "$REDIS_URL_BASE" "")"
	else
		echo "REDIS_URL=redis://condominio-redis:6379/0"
	fi >>"$env_file"

	if [ "$SHARED_NATS" = 1 ]; then
		require_service "$NATS_URL_BASE" SHARED_NATS
		echo "NATS_URL=$(secret_ref "$NATS_TOKEN_SECRET" | with_credentials "$NATS_URL_BASE")"
	else
		echo "NATS_URL=nats://condominio-nats:4222"
	fi >>"$env_file"

	k create secret generic condominio-endpoints --from-env-file="$env_file" --dry-run=client -o yaml \
		| kubectl apply --context "$KUBE_CONTEXT" -f - >/dev/null
	echo "Secret condominio-endpoints aggiornato"
}

app_env() {  # app_env FILE: righe CHIAVE=valore, commenti e righe vuote ignorati, apici esterni tolti
	[ -f "${1:-}" ] || die "Manca ${1:-il file .env}: cp .env.example .env e compilarlo"
	python3 - "$1" <<'PY' | k create secret generic condominio-env --from-env-file=/dev/stdin \
		--dry-run=client -o yaml | kubectl apply --context "$KUBE_CONTEXT" -f - >/dev/null
import re, sys
for line in open(sys.argv[1], encoding="utf-8"):
    m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$", line)
    if not m:
        continue
    key, value = m.groups()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    else:
        value = re.sub(r"\s+#.*$", "", value)  # commento in fondo alla riga
    print(f"{key}={value}")
PY
	echo "Secret condominio-env aggiornato da $1"
}

postgres() {
	local pw
	require_service "$PG_HOST" SHARED_POSTGRES
	[[ "$PG_USER$PG_DATABASE" =~ ^[a-z_][a-z0-9_]*$ ]] || die "services.postgres: user e database solo con a-z, 0-9 e _"
	svc wait --for=condition=Ready "pod/$PG_ADMIN_POD" --timeout=180s >/dev/null
	pw="$(secret_value "$NAMESPACE" condominio-db password)"
	pw="${pw//\'/\'\'}"
	# psql legge lo script da stdin: la password non compare fra gli argomenti
	svc exec -i "$PG_ADMIN_POD" -- \
		psql -v ON_ERROR_STOP=1 -q -U "$PG_ADMIN_USER" -d "$PG_ADMIN_DB" <<SQL
SELECT 'CREATE ROLE $PG_USER LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$PG_USER')\gexec
ALTER ROLE $PG_USER WITH LOGIN PASSWORD '$pw';
SELECT 'CREATE DATABASE $PG_DATABASE OWNER $PG_USER' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = '$PG_DATABASE')\gexec
REVOKE ALL ON DATABASE $PG_DATABASE FROM PUBLIC;
GRANT ALL ON DATABASE $PG_DATABASE TO $PG_USER;
SQL
	echo "PostgreSQL condiviso: utente $PG_USER e database $PG_DATABASE pronti"
}

cmd="${1:-}"
[ $# -gt 0 ] && shift
case "$cmd" in
	endpoints) endpoints ;;
	env) app_env "$@" ;;
	postgres) postgres ;;
	*) sed -n '2,13p' "$0" >&2; exit 2 ;;
esac
