"""Assistente del Condominio: ogni servizio si avvia con `python -m condominio.<servizio>`."""
import os

# Radice del progetto (in Docker /app): vi stanno harness/, web/, webchat/, documenti/, .env
PROJECT_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
