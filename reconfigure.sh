#!/bin/bash
# Riapre la configurazione guidata: ferma il sistema e rimette SETUP_COMPLETED=false in .env
# (gli altri valori restano e la pagina li propone). Alla fine "Termina configurazione", poi ./restart.sh.
source "$(dirname "$0")/scripts/lib.sh"
need_docker
stop_main
mark_incomplete
start_setup
