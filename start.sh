#!/bin/bash
# Avvia l'Assistente del Condominio. Al primo avvio crea .env; tutto il resto si imposta, anche dopo,
# nell'interfaccia dell'admin (http://127.0.0.1:8086/). Vedi anche ./stop.sh e ./restart.sh.
source "$(dirname "$0")/scripts/lib.sh"
need_docker
ensure_env
remove_old_setup
start_main
