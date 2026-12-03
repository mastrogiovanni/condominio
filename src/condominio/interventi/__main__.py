"""Avvio del servizio: `python -m interventi`.

Variabili d'ambiente:
  DATABASE_URL                  PostgreSQL, se l'admin non ne ha scelto un altro (lo stesso del sistema; tabelle nello schema "interventi")
  INTERVENTI_ADMIN_PORT         porta dell'interfaccia di amministrazione (8090 nel container; 8092 sull'host)
  INTERVENTI_AC_PORT            porta della dashboard degli AC (8091 nel container; 8093 sull'host)
  INTERVENTI_BIND               indirizzo di ascolto (0.0.0.0 nel container; le porte pubblicate da compose
                                sono su 127.0.0.1)
  INTERVENTI_ADMIN_PASSWORD     password dell'amministrazione (vuota = nessun login, solo accesso locale)
  INTERVENTI_AC_URL             indirizzo della dashboard AC da mostrare all'admin (per comunicarlo agli AC)
  INTERVENTI_SECURE_COOKIE      true se le dashboard sono servite in HTTPS (cookie Secure; dietro Traefik
                                lo dice già X-Forwarded-Proto)
  INTERVENTI_TRUST_PROXY        true dietro Traefik: l'IP del client (limite ai login) da X-Forwarded-For
"""
import asyncio
import logging
import os
import signal

from aiohttp import web

from condominio.config import database_url, watch_database

from . import admin, ac, db

log = logging.getLogger("interventi")

ROUTINE_INTERVAL = 3600  # ogni ora: nuove segnalazioni dalle manutenzioni in scadenza


async def periodic(pool, stop: asyncio.Event):
    while not stop.is_set():
        try:
            await db.genera_scadute(pool)
            await pool.execute("DELETE FROM interventi.sessioni WHERE scade < now()")
        except Exception:  # il servizio resta su anche se un giro fallisce (es. db riavviato)
            log.exception("Generazione delle manutenzioni periodiche non riuscita")
        try:
            await asyncio.wait_for(stop.wait(), ROUTINE_INTERVAL)
        except asyncio.TimeoutError:
            pass


async def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    env = os.environ.get
    bind = env("INTERVENTI_BIND", "127.0.0.1")
    admin_port = int(env("INTERVENTI_ADMIN_PORT", "8090"))
    ac_port = int(env("INTERVENTI_AC_PORT", "8091"))
    secure = env("INTERVENTI_SECURE_COOKIE", "false").lower() == "true"
    trust_proxy = env("INTERVENTI_TRUST_PROXY", "false").lower() == "true"
    admin_password = env("INTERVENTI_ADMIN_PASSWORD", "")
    if admin_password and len(admin_password) < 10:
        raise SystemExit("INTERVENTI_ADMIN_PASSWORD deve avere almeno 10 caratteri")

    pool = await db.connect(database_url())
    runners = []
    for app, port, nome in (
            (admin.make_app(pool, password=admin_password, url_ac=env("INTERVENTI_AC_URL", ""),
                            secure_cookie=secure, trust_proxy=trust_proxy), admin_port, "Amministrazione"),
            (ac.make_app(pool, secure_cookie=secure, trust_proxy=trust_proxy), ac_port, "Dashboard AC")):
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, bind, port).start()
        runners.append(runner)
        log.info("%s in ascolto su %s:%s", nome, bind, port)
    if not admin_password:
        log.warning("INTERVENTI_ADMIN_PASSWORD vuota: l'amministrazione non chiede la password "
                    "da questo computer e non è raggiungibile da internet")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    job = asyncio.create_task(periodic(pool, stop))
    watcher = asyncio.create_task(watch_database(stop))
    await stop.wait()
    log.info("Arresto")
    watcher.cancel()
    await job
    for runner in runners:
        await runner.cleanup()
    await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
