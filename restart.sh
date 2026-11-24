#!/bin/bash
# Ferma tutto e riavvia con ./start.sh: dopo la configurazione guidata avvia il sistema, e dopo una
# modifica a mano di .env applica i nuovi valori.
source "$(dirname "$0")/scripts/lib.sh"
need_docker
stop_setup
stop_main
exec "$ROOT/start.sh"
