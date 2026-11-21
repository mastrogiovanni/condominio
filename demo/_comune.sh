# Funzioni comuni a demo/demo.sh e demo/url.sh (da includere con "source", non da eseguire).
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE=(docker compose -f "$ROOT/compose.demo.yaml" --project-directory "$ROOT")

# Vero se la variabile esiste (anche vuota) nell'ambiente o nel file .env
definita() {
  [ -n "${!1+x}" ] || grep -qs "^[[:space:]]*\(export[[:space:]]\+\)\?$1=" "$ROOT/.env"
}

# Valore di una variabile: dall'ambiente, altrimenti dal file .env della cartella del progetto
# (lo stesso che legge docker compose)
valore() {
  local nome="$1"
  if [ -n "${!nome+x}" ]; then
    printf '%s' "${!nome}"
  elif [ -f "$ROOT/.env" ]; then
    sed -n "s/^[[:space:]]*\(export[[:space:]]\+\)\?$nome=//p" "$ROOT/.env" | tail -n 1 \
      | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
  fi
}

# Profilo del tunnel: con un token il tunnel del proprio account, altrimenti il quick tunnel
profilo_tunnel() {
  if [ -n "$(valore CLOUDFLARE_TUNNEL_TOKEN)" ]; then echo tunnel-named; else echo tunnel; fi
}

# Indirizzo pubblico della demo; stringa vuota se non (ancora) disponibile
url_pubblico() {
  if [ "$(profilo_tunnel)" = tunnel-named ]; then
    valore DEMO_PUBLIC_URL
  else
    # L'ultimo indirizzo annunciato: dopo un riavvio del container i log contengono anche i vecchi
    "${COMPOSE[@]}" --profile tunnel logs --no-color tunnel 2>/dev/null \
      | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -n 1
  fi
}
