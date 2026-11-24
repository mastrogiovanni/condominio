#!/bin/bash
# Ferma il sistema e la configurazione guidata. I dati (database, code, sessioni, collegamento
# WhatsApp) restano nei volumi Docker: ./start.sh riparte da dove si era rimasti.
source "$(dirname "$0")/scripts/lib.sh"
need_docker
stop_setup
stop_main
ok "Tutto fermo"
