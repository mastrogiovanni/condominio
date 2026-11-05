#!/bin/bash
# Installa il bot come servizio systemd dell'utente (si avvia da solo e si riavvia in caso di errore).
set -e
cd "$(dirname "$0")"
DIR="$(pwd)"
NODE="$(command -v node)"
[ -z "$NODE" ] && { echo "Node.js non trovato nel PATH"; exit 1; }
[ -f config.json ] || { echo "Manca config.json (copia config.example.json)"; exit 1; }
[ -f auth/creds.json ] || { echo "Collega prima WhatsApp eseguendo 'npm start' almeno una volta"; exit 1; }

mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/whatsapp-echo.service <<UNIT
[Unit]
Description=Bot WhatsApp Echo
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$DIR
ExecStart=$NODE $DIR/bot.js
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
UNIT

systemctl --user daemon-reload
systemctl --user enable --now whatsapp-echo.service
echo "Servizio installato e avviato."
echo "Log in tempo reale:  journalctl --user -u whatsapp-echo -f"
echo "Per farlo partire anche senza login:  sudo loginctl enable-linger $USER"
