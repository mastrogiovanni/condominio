# Un'immagine per servizio, da un unico Dockerfile (compose.yaml sceglie il target):
#   core       Pi + harness + server MCP CedHouse + dashboard
#   whatsapp   bot Python: Cloud API di Meta (webhook) oppure ponte Baileys (Node)
#   telegram   bot Python
#   web        chat web (PWA) Python
#   email      bozze di e-mail su IMAP (Aruba) + comando draft_email.py
#   admin      interfaccia dell'admin: impostazioni generali e amministratori
#   interventi gestione interventi per gli amministratori di condominio (due dashboard, due porte)
# Tutte partono dalla stessa base (Node + Python con uv): i livelli comuni sono condivisi.

FROM node:22-bookworm-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
# Certificati delle CA di sistema: la slim non li ha e aiohttp (Cloud API di Meta su
# graph.facebook.com) usa il deposito di sistema, a differenza di Node e httpx che hanno il proprio
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*
ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    HOME=/home/node \
    LANG=C.UTF-8 \
    TZ=Europe/Rome \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --python 3.12
# Codice comune a tutti i servizi
COPY src/condominio/__init__.py src/condominio/config.py src/condominio/impostazioni.py src/condominio/tenants.py src/condominio/bus.py src/condominio/security.py src/condominio/
# Twilio: prova dell'admin (impostazioni), cellulari degli amministratori (dashboard e bot WhatsApp)
COPY src/condominio/whatsapp_twilio.py src/condominio/twilio_cellulare.py src/condominio/
# Account degli amministratori e password, comuni a tutti (interventi/accounts.py)
COPY src/condominio/interventi/__init__.py src/condominio/interventi/accounts.py src/condominio/interventi/auth.py \
     src/condominio/interventi/
# Il pacchetto è "editable": ogni immagine vi aggiunge solo i moduli del proprio servizio
RUN uv sync --frozen --no-dev --python 3.12
# Copia delle impostazioni dell'admin (.env): volume condiviso, la scrive solo il servizio admin. 770: l'admin
# gira con l'utente di chi possiede .env e il gruppo "node" (compose.yaml)
ENV SYSTEM_DIR=/data/sistema \
    ENV_FILE=/data/sistema/.env
RUN mkdir -p /data/sistema && chown -R node:node /data && chmod 770 /data/sistema

# --- Server MCP (per il core) -----------------------------------------
# Server MCP del portale CedHouse e di Gestendo: Pi li avvia (harness/cedhouse.ts, harness/gestendo.ts)
# come /app/src/mcp/.venv/bin/cedhouse-mcp e /app/src/mcp/.venv/bin/gestendo-mcp; la dashboard
# usa i loro client per provare le credenziali
FROM base AS mcp
COPY src/mcp/pyproject.toml src/mcp/uv.lock src/mcp/
RUN cd src/mcp && uv sync --frozen --no-dev --no-install-project --python 3.12
COPY src/mcp/src src/mcp/src
RUN cd src/mcp && uv sync --frozen --no-dev --python 3.12 && /app/src/mcp/.venv/bin/python -c "import cedhouse_mcp.server, gestendo_mcp.server"

# --- Core ----------------------------------------------------------------------
FROM mcp AS core
# Stessa versione di Pi con cui l'harness è stato provato
ARG PI_VERSION=1.8.0
RUN npm install -g "@earendil-works/pi-coding-agent@${PI_VERSION}"
COPY src/condominio/core.py src/condominio/pi_harness.py src/condominio/trascrizioni.py src/condominio/documenti_redis.py src/condominio/store.py src/condominio/dashboard.py src/condominio/draft_email.py src/condominio/
COPY web web
COPY harness harness
# Punti di montaggio: i volumi nominati ereditano il proprietario da qui
RUN mkdir -p documenti /data/pi-agent /data/documenti-scaricati && chown -R node:node /data
ENV PI_CODING_AGENT_DIR=/data/pi-agent \
    DASHBOARD_PORT=8080 \
    MCP_PYTHON=/app/src/mcp/.venv/bin/python \
    CEDHOUSE_MCP_COMMAND=/app/src/mcp/.venv/bin/cedhouse-mcp \
    GESTENDO_MCP_COMMAND=/app/src/mcp/.venv/bin/gestendo-mcp
USER node
EXPOSE 8080
CMD ["/app/.venv/bin/python", "-m", "condominio.core"]

# --- Bot WhatsApp --------------------------------------------------------------
FROM base AS whatsapp
COPY whatsapp-bridge/package.json whatsapp-bridge/package-lock.json whatsapp-bridge/
RUN cd whatsapp-bridge && npm ci --omit=dev
COPY whatsapp-bridge/bridge.js whatsapp-bridge/
COPY src/condominio/channel.py src/condominio/whatsapp.py src/condominio/whatsapp_cloud.py src/condominio/whatsapp_consent.py src/condominio/whatsapp_onboarding.py src/condominio/bot_whatsapp.py src/condominio/
RUN mkdir -p /data/whatsapp-auth && chown -R node:node /data
ENV WHATSAPP_AUTH_DIR=/data/whatsapp-auth \
    WHATSAPP_WEBHOOK_PORT=8082
USER node
EXPOSE 8082
CMD ["/app/.venv/bin/python", "-m", "condominio.bot_whatsapp"]

# --- Bot Telegram --------------------------------------------------------------
FROM base AS telegram
COPY src/condominio/channel.py src/condominio/bot_telegram.py src/condominio/
USER node
CMD ["/app/.venv/bin/python", "-m", "condominio.bot_telegram"]

# --- Chat web ------------------------------------------------------------------
FROM base AS web
COPY src/condominio/channel.py src/condominio/webchat.py src/condominio/bot_web.py src/condominio/
COPY webchat webchat
RUN mkdir -p /data/webchat && chown -R node:node /data
ENV WEBCHAT_DATA_DIR=/data/webchat \
    WEBCHAT_PORT=8081
USER node
EXPOSE 8081
CMD ["/app/.venv/bin/python", "-m", "condominio.bot_web"]

# --- Bozze e-mail (IMAP) -------------------------------------------------------
FROM base AS email
COPY src/condominio/mail_drafts.py src/condominio/bot_email.py src/condominio/draft_email.py src/condominio/
USER node
CMD ["/app/.venv/bin/python", "-m", "condominio.bot_email"]

# --- Admin ---------------------------------------------------------------------
# Interfaccia dell'admin (8086): impostazioni generali, amministratori, numeri, collegamento al database
FROM base AS admin
COPY src/condominio/admin.py src/condominio/trascrizioni.py src/condominio/
COPY web/amministrazione.html web/amministrazione.js web/configurazione.css web/configurazione.js \
     web/admin_login.html web/login.js web/accesso.css web/comune.js web/pagine.css web/sessioni.js web/
# Punto di montaggio delle sessioni Pi (volume del core, in sola lettura)
RUN mkdir -p /data/pi-agent && chown node:node /data/pi-agent
ENV PI_CODING_AGENT_DIR=/data/pi-agent \
    ADMIN_PORT=8086 \
    ADMIN_BIND=0.0.0.0
USER node
EXPOSE 8086
CMD ["/app/.venv/bin/python", "-m", "condominio.admin"]

# --- Gestione interventi -------------------------------------------------------
# Versione minimale di Gestendo: dashboard di amministrazione (8090) e degli AC (8091), dati nello
# schema "interventi" dello stesso PostgreSQL (interventi/__init__.py)
FROM base AS interventi
COPY src/condominio/interventi src/condominio/interventi
ENV INTERVENTI_BIND=0.0.0.0 \
    INTERVENTI_ADMIN_PORT=8090 \
    INTERVENTI_AC_PORT=8091
USER node
EXPOSE 8090 8091
CMD ["/app/.venv/bin/python", "-m", "condominio.interventi"]
