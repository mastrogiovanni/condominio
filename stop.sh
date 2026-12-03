#!/bin/bash
# Ferma il sistema. I dati (database, code, sessioni, collegamento WhatsApp) restano nei volumi Docker:
# ./start.sh riparte da dove si era rimasti.
source "$(dirname "$0")/scripts/lib.sh"
need_docker
remove_old_setup
stop_main
ok "Tutto fermo"
