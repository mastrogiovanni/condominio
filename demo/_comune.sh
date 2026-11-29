# Funzioni comuni a demo/demo.sh e demo/url.sh (da includere con "source", non da eseguire).
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE=(docker compose -f "$ROOT/compose.demo.yaml" --project-directory "$ROOT")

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

# Indirizzo pubblico della demo; stringa vuota se non (ancora) disponibile.
# L'ultimo annunciato da ngrok: dopo un riavvio del container i log contengono anche i vecchi
url_pubblico() {
  "${COMPOSE[@]}" --profile tunnel logs --no-color tunnel 2>/dev/null \
    | grep 'msg="started tunnel"' | grep -o 'url=https://[^ "]*' | sed 's/^url=//' | tail -n 1
}
