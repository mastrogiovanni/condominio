#!/bin/bash
# Stampa l'indirizzo pubblico della demo (quello da dare a chi la prova), oppure esce con 1 se il
# tunnel non è attivo. Uso in uno script: URL="$(demo/url.sh)"
set -euo pipefail
source "$(dirname "$0")/_comune.sh"

url="$(url_pubblico)"
if [ -z "$url" ]; then
  echo "Tunnel non attivo o indirizzo non ancora pronto: avvia con demo/demo.sh start" >&2
  exit 1
fi
if [ "$(profilo_tunnel)" = tunnel ] && [ -z "$("${COMPOSE[@]}" --profile tunnel ps -q --status running tunnel)" ]; then
  echo "Il tunnel è fermo (l'ultimo indirizzo, $url, non funziona più): demo/demo.sh start" >&2
  exit 1
fi
echo "$url"
