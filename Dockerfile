# Bot del condominio: Python (bot, interfaccia web), Node (ponte WhatsApp, Pi).
FROM node:22-bookworm-slim

# Stessa versione di Pi con cui l'harness è stato provato
ARG PI_VERSION=1.4.0

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1

RUN npm install -g "@earendil-works/pi-coding-agent@${PI_VERSION}"

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --python 3.12

COPY whatsapp-bridge/package.json whatsapp-bridge/package-lock.json whatsapp-bridge/
RUN cd whatsapp-bridge && npm ci --omit=dev

COPY bot.py security.py store.py whatsapp.py dashboard.py ./
COPY web web
COPY harness harness
COPY whatsapp-bridge/bridge.js whatsapp-bridge/

# Punti di montaggio: i volumi nominati ereditano il proprietario da qui
RUN mkdir -p documenti /data/pi-agent /data/whatsapp-auth && chown -R node:node /data

ENV HOME=/home/node \
    LANG=C.UTF-8 \
    TZ=Europe/Rome \
    PYTHONUNBUFFERED=1 \
    PI_CODING_AGENT_DIR=/data/pi-agent \
    WHATSAPP_AUTH_DIR=/data/whatsapp-auth \
    DASHBOARD_PORT=8080

USER node
EXPOSE 8080
CMD ["/app/.venv/bin/python", "bot.py"]
