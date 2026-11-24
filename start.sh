#!/bin/bash
# Avvia l'Assistente del Condominio.
#   - .env assente o senza SETUP_COMPLETED=true: avvia la configurazione guidata su
#     http://127.0.0.1:8088/ (scrive .env; alla fine "Termina configurazione", poi ./restart.sh)
#   - configurazione completata: chiude la configurazione guidata e avvia il sistema
# Vedi anche ./stop.sh, ./restart.sh, ./reconfigure.sh.
source "$(dirname "$0")/scripts/lib.sh"
need_docker

if setup_completed; then
  stop_setup
  start_main
  exit 0
fi

if [ ! -f "$ENV_FILE" ]; then
  info "Primo avvio: manca il file .env, si apre la configurazione guidata."
else
  info "La configurazione non risulta completata (in .env manca SETUP_COMPLETED=true): si apre la configurazione guidata."
fi
if main_running; then
  # Stessa porta locale: per aprire la configurazione il sistema va fermato
  if [ -t 0 ]; then
    read -r -p "Il sistema è in esecuzione e va fermato per aprire la configurazione. Procedo? [s/N] " answer
    case "$answer" in s|S|si|sì|SI|y|Y) ;; *) die "Annullato. Per avviare comunque il sistema aggiungi SETUP_COMPLETED=true a .env" ;; esac
  fi
  stop_main
fi
start_setup
