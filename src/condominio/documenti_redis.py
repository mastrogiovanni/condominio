"""Archivio dei documenti scaricati: collegamento a Redis e passaggio dei documenti precedenti al
multi-amministratore (chiavi "documento:*") al loro nuovo proprietario ("u<id>:documento:*")."""
import logging
import os
import re
import shutil

from condominio.pi_harness import DOCUMENTS_ROOT, downloads_dir, redis_prefix

log = logging.getLogger("condominio.documenti")

_FILE_RE = re.compile(r"^[0-9a-f-]{36}\.[A-Za-z0-9]{1,8}$")


def client_from_env():
    url = os.getenv("REDIS_URL")
    if not url or not DOCUMENTS_ROOT:
        log.info("Archivio dei documenti non configurato (REDIS_URL / CONDOMINIO_DOCUMENTS_DIR)")
        return None
    import redis.asyncio as redis_async
    return redis_async.from_url(url, socket_timeout=10, socket_connect_timeout=5)


async def adopt(client, user_id: int) -> int:
    """Sposta file e chiavi. Prima i file: se ci si ferma a metà, la volta dopo si completa."""
    target = downloads_dir(user_id)
    if DOCUMENTS_ROOT and os.path.isdir(DOCUMENTS_ROOT):
        for name in os.listdir(DOCUMENTS_ROOT):
            if _FILE_RE.match(name):
                os.makedirs(target, exist_ok=True)
                shutil.move(os.path.join(DOCUMENTS_ROOT, name), os.path.join(target, name))
    count = 0
    keys = [k async for k in client.scan_iter(match="documento:*", count=500)]
    for key in keys:
        name = key.decode() if isinstance(key, bytes) else key
        new = redis_prefix(user_id) + name[len("documento"):]
        kind = await client.type(key)
        if kind in (b"hash", "hash"):
            count += 1
            for f in ("file_originale", "file_markdown"):
                stored = await client.hget(key, f)
                stored = stored.decode() if isinstance(stored, bytes) else stored
                if stored:
                    await client.hset(key, f, os.path.join(target, os.path.basename(stored)))
        await client.renamenx(key, new)
    return count
