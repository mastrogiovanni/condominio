#!/bin/bash
# Ferma e riavvia. Serve solo dopo aver cambiato dominio, e-mail del certificato o porte: le altre
# impostazioni si applicano da sole.
source "$(dirname "$0")/scripts/lib.sh"
need_docker
stop_main
exec "$ROOT/start.sh"
