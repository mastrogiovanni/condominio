"""Archivio dei documenti scaricati: Redis per i dati e il Markdown, un volume per i file.

Ogni documento scaricato dal portale passa da `DocumentStore.get()`:

  1. si cerca in Redis la sorgente (es. metodo MCP `scarica_documento` + id dell'allegato);
  2. se c'è, si restituisce il Markdown salvato in Redis, senza scaricare né convertire, e si
     conta il recupero (`recuperi_archivio`);
  3. altrimenti, preso il lock della sorgente (una sola conversione anche con più chat insieme),
     si scarica, si salva l'originale come <uuid>.<estensione> e, se non è già testo, lo si
     converte in Markdown con una sola richiesta al modello dell'harness (Gemini 3.1 Flash-Lite
     su OpenRouter, che legge anche le scansioni). Il Markdown va in Redis e in <uuid>.md.
     La conversione non si ripete più: un documento già in archivio non torna al modello.

Chiavi Redis (con persistenza AOF, vedi compose.yaml):
  documento:<uuid>                 hash: richiedente, chat_id, sorgente (JSON), file_originale,
                                   file_markdown, nome, mime, conversione, modello, creato,
                                   recuperi_archivio, ultimo_recupero...
  documento:<uuid>:markdown        testo Markdown del documento
  documento:sorgente:<sha256>      uuid del documento con quella sorgente
  documento:lock:<sha256>          lock durante download e conversione (scade da solo)
  documento:<uuid>:accessi         lista JSON di {richiedente, chat_id, data, fonte} (ultimi 1000);
                                   fonte = "archivio" (da Redis) o "cedhouse" (scaricato)

Il controllo di chi può vedere un documento resta a chi chiama `get()` (server.py), PRIMA della
richiesta: l'archivio non decide i permessi.

Variabili d'ambiente:
  CONDOMINIO_REDIS_PREFIX      prefisso delle chiavi, uno per amministratore (default "documento")
  REDIS_URL                    es. redis://redis:6379/0 (vuota: nessun archivio, solo conversione)
  CONDOMINIO_DOCUMENTS_DIR     cartella dei file (default: CEDHOUSE_DOWNLOAD_DIR)
  OPENROUTER_API_KEY           chiave per la conversione in Markdown
  CONDOMINIO_CONVERSION_MODEL  modello OpenRouter (default google/gemini-3.1-flash-lite)
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import re
import uuid as uuid_lib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

log = logging.getLogger("cedhouse_mcp.documents")

OPENROUTER_URL = os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/") + "/chat/completions"
DEFAULT_MODEL = "google/gemini-3.1-flash-lite"
# Come per Pi (pi_harness.py, SECURITY.md): solo fornitori a conservazione zero dei dati
OPENROUTER_ROUTING = {"zdr": True, "data_collection": "deny"}
CONVERSION_TIMEOUT = 180.0
MAX_ACCESSI = 1000
# Lock della sorgente: dura più di download + conversione; chi aspetta smette prima del timeout
# delle chiamate dell'harness (CALL_TIMEOUT_MS in harness/cedhouse.ts, 240 s)
LOCK_TTL = 600
LOCK_WAIT = 200.0
LOCK_POLL = 0.5
# Un prefisso per amministratore (lo passa pi_harness): i documenti di uno studio non si vedono dagli altri
KEY_PREFIX = os.environ.get("CONDOMINIO_REDIS_PREFIX") or "documento"

TEXT_EXT = {".md", ".markdown", ".txt", ".csv"}
IMAGE_MIME = {"image/png", "image/jpeg", "image/gif", "image/webp"}
EXT_FOR_MIME = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
                "image/webp": ".webp", "text/plain": ".txt", "text/markdown": ".md"}

# Richiesta unica al modello: trascrizione fedele, non riassunto
CONVERSION_PROMPT = """\
Trascrivi integralmente in Markdown il documento allegato (un documento dell'amministrazione di un condominio).

Regole:
- Riporta tutto il testo, nello stesso ordine, senza riassumere, correggere o aggiungere nulla.
- Usa i titoli (#, ##) per intestazioni e sezioni, elenchi puntati o numerati dove ci sono, e tabelle Markdown per le tabelle.
- Copia esattamente date, importi, numeri, IBAN, nomi e codici.
- Per firme, timbri, loghi o immagini scrivi [firma], [timbro], [logo] o [immagine: breve descrizione].
- Se una parte non si legge scrivi [illeggibile].
- Separa le pagine con una riga "---".
- Rispondi solo con il Markdown, senza commenti e senza blocchi di codice intorno."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def source_key(identita: dict) -> str:
    """Chiave stabile della sorgente: stessi dati identificativi -> stesso documento."""
    canon = json.dumps(identita, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


def extension_for(nome: str, mime: str) -> str:
    ext = Path(nome or "").suffix.lower()
    if re.fullmatch(r"\.[a-z0-9]{1,5}", ext or ""):
        return ext
    return EXT_FOR_MIME.get((mime or "").split(";")[0].strip().lower(), ".bin")


def is_text(nome: str, mime: str) -> bool:
    m = (mime or "").split(";")[0].strip().lower()
    return m in ("text/plain", "text/markdown", "text/csv") or extension_for(nome, mime) in TEXT_EXT


def pdf_text(data: bytes, max_chars: int = 1_000_000) -> tuple[str, int | None]:
    """Testo di un PDF con pypdf (ripiego se la conversione con il modello non riesce)."""
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        parts = []
        for page in reader.pages:
            parts.append(page.extract_text() or "")
            if sum(len(p) for p in parts) > max_chars:
                break
        return "\n".join(parts).strip()[:max_chars], len(reader.pages)
    except Exception as e:  # PDF corrotti o cifrati
        log.warning("estrazione testo PDF fallita: %s", e)
        return "", None


def _strip_fences(text: str) -> str:
    t = text.strip()
    m = re.fullmatch(r"```(?:markdown|md)?\s*\n(.*?)\n?```", t, re.S | re.I)
    return (m.group(1) if m else t).strip()


@dataclass
class Documento:
    uuid: str
    richiedente: str
    chat_id: str
    sorgente: dict
    file_originale: str
    file_markdown: str
    nome: str
    mime: str
    dimensione_byte: int
    conversione: str            # originale | modello | pypdf | nessuna
    modello: str = ""
    pagine: int | None = None
    creato: str = field(default_factory=_now)
    errore_conversione: str = ""
    chiave_sorgente: str = ""
    recuperi_archivio: int = 0  # volte in cui è stato restituito da Redis invece che da CedHouse
    ultimo_recupero: str = ""
    # Solo in memoria (non in Redis): contenuto Markdown e se veniva dall'archivio
    markdown: str = field(default="", repr=False)
    dall_archivio: bool = False

    def to_redis(self) -> dict[str, str]:
        d = asdict(self)
        d.pop("markdown")
        d.pop("dall_archivio")
        d["sorgente"] = json.dumps(self.sorgente, ensure_ascii=False, sort_keys=True)
        d["pagine"] = "" if self.pagine is None else str(self.pagine)
        return {k: str(v) for k, v in d.items()}

    @classmethod
    def from_redis(cls, h: dict) -> "Documento":
        h = {(k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v) for k, v in h.items()}
        return cls(
            uuid=h["uuid"], richiedente=h.get("richiedente", ""), chat_id=h.get("chat_id", ""),
            sorgente=json.loads(h.get("sorgente") or "{}"), file_originale=h.get("file_originale", ""),
            file_markdown=h.get("file_markdown", ""), nome=h.get("nome", ""), mime=h.get("mime", ""),
            dimensione_byte=int(h.get("dimensione_byte") or 0), conversione=h.get("conversione", ""),
            modello=h.get("modello", ""), pagine=int(h["pagine"]) if h.get("pagine") else None,
            creato=h.get("creato", ""), errore_conversione=h.get("errore_conversione", ""),
            chiave_sorgente=h.get("chiave_sorgente", ""),
            recuperi_archivio=int(h.get("recuperi_archivio") or 0), ultimo_recupero=h.get("ultimo_recupero", ""),
        )

    def info(self) -> dict[str, Any]:
        """Dati da mostrare al modello (senza percorsi locali: li toglie comunque l'harness)."""
        return {"uuid_documento": self.uuid, "nome": self.nome, "mime": self.mime, "pagine": self.pagine,
                "dimensione_byte": self.dimensione_byte, "conversione": self.conversione,
                "dall_archivio": self.dall_archivio}


Fetcher = Callable[[], Awaitable[tuple[bytes, str, str]]]  # -> (contenuto, mime, nome del file)


class MarkdownConverter:
    """Una richiesta a OpenRouter con il documento allegato; risposta = Markdown."""

    def __init__(self, api_key: str | None, model: str, url: str = OPENROUTER_URL, timeout: float = CONVERSION_TIMEOUT):
        self.api_key, self.model, self.url, self.timeout = api_key, model, url, timeout

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def _part(self, data: bytes, mime: str, nome: str) -> dict:
        b64 = base64.b64encode(data).decode()
        if mime in IMAGE_MIME:
            return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}
        return {"type": "file", "file": {"filename": nome or "documento", "file_data": f"data:{mime};base64,{b64}"}}

    async def convert(self, data: bytes, mime: str, nome: str) -> str:
        if not self.api_key:
            raise RuntimeError("OPENROUTER_API_KEY non impostata")
        body = {
            "model": self.model,
            "provider": OPENROUTER_ROUTING,
            "temperature": 0,
            "messages": [{"role": "user", "content": [{"type": "text", "text": CONVERSION_PROMPT},
                                                      self._part(data, mime, nome)]}],
        }
        async with httpx.AsyncClient(timeout=self.timeout) as http:
            r = await http.post(self.url, json=body, headers={"Authorization": f"Bearer {self.api_key}"})
        if r.status_code != 200:
            raise RuntimeError(f"OpenRouter HTTP {r.status_code}: {r.text[:300]}")
        try:
            text = r.json()["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise RuntimeError(f"risposta di OpenRouter non valida: {r.text[:300]}") from e
        text = _strip_fences(text)
        if not text:
            raise RuntimeError("il modello ha restituito un testo vuoto")
        return text


class DocumentStore:
    def __init__(self, redis_client: Any | None, base_dir: Path, converter: MarkdownConverter):
        self.redis = redis_client
        self.base_dir = Path(base_dir)
        self.converter = converter

    @classmethod
    def from_env(cls, default_dir: Path) -> "DocumentStore":
        client = None
        url = os.environ.get("REDIS_URL")
        if url:
            import redis.asyncio as redis_async

            client = redis_async.from_url(url, socket_timeout=10, socket_connect_timeout=5)
        base = Path(os.environ.get("CONDOMINIO_DOCUMENTS_DIR") or default_dir)
        model = os.environ.get("CONDOMINIO_CONVERSION_MODEL") or DEFAULT_MODEL
        return cls(client, base, MarkdownConverter(os.environ.get("OPENROUTER_API_KEY"), model))

    # --- Redis (con degrado: se Redis non risponde il documento si scarica lo stesso) ----------

    async def _redis(self, op: str, *args, **kwargs):
        if self.redis is None:
            return None
        try:
            return await getattr(self.redis, op)(*args, **kwargs)
        except Exception as e:  # noqa: BLE001 - Redis giù non deve fermare il bot
            log.warning("Redis non disponibile (%s): %s", op, e)
            return None

    async def find(self, identita: dict) -> Documento | None:
        uid = await self._redis("get", f"{KEY_PREFIX}:sorgente:{source_key(identita)}")
        if not uid:
            return None
        uid = uid.decode() if isinstance(uid, bytes) else uid
        h = await self._redis("hgetall", f"{KEY_PREFIX}:{uid}")
        if not h:
            return None
        doc = Documento.from_redis(h)
        md = await self._redis("get", f"{KEY_PREFIX}:{uid}:markdown")
        if md is not None:
            doc.markdown = md.decode("utf-8", errors="replace") if isinstance(md, bytes) else md
        else:
            # Documenti archiviati prima che il Markdown andasse in Redis: si legge il file e lo si copia
            path = Path(doc.file_markdown)
            if not path.is_file():
                log.warning("documento %s: Markdown assente in Redis e nel volume (%s), si riscarica", uid, path)
                return None
            doc.markdown = path.read_text(encoding="utf-8", errors="replace")
            await self._redis("set", f"{KEY_PREFIX}:{uid}:markdown", doc.markdown)
        doc.dall_archivio = True
        return doc

    async def _log_access(self, uid: str, richiedente: str, chat_id: str, fonte: str) -> None:
        key = f"{KEY_PREFIX}:{uid}:accessi"
        await self._redis("rpush", key, json.dumps({"richiedente": richiedente, "chat_id": chat_id, "data": _now(),
                                                    "fonte": fonte}, ensure_ascii=False))
        await self._redis("ltrim", key, -MAX_ACCESSI, -1)

    async def _from_archive(self, doc: Documento, richiedente: str, chat_id: str) -> Documento:
        """Documento restituito da Redis: si contano i recuperi (nessun accesso a CedHouse)."""
        key = f"{KEY_PREFIX}:{doc.uuid}"
        n = await self._redis("hincrby", key, "recuperi_archivio", 1)
        doc.recuperi_archivio = int(n) if n is not None else doc.recuperi_archivio + 1
        doc.ultimo_recupero = _now()
        await self._redis("hset", key, mapping={"ultimo_recupero": doc.ultimo_recupero})
        await self._log_access(doc.uuid, richiedente, chat_id, "archivio")
        log.info("documento %s dall'archivio (recupero n. %d)", doc.uuid, doc.recuperi_archivio)
        return doc

    # --- Lock della sorgente: una sola conversione per documento ------------------------------

    async def _try_lock(self, key: str, token: str) -> str:
        """-> "acquired", "busy" (un'altra chat lo sta scaricando) o "unavailable" (niente Redis)."""
        if self.redis is None:
            return "unavailable"
        try:
            ok = await self.redis.set(f"{KEY_PREFIX}:lock:{key}", token, nx=True, ex=LOCK_TTL)
        except Exception as e:  # noqa: BLE001
            log.warning("Redis non disponibile (lock): %s", e)
            return "unavailable"
        return "acquired" if ok else "busy"

    async def _unlock(self, key: str, token: str) -> None:
        held = await self._redis("get", f"{KEY_PREFIX}:lock:{key}")
        if (held.decode() if isinstance(held, bytes) else held) == token:
            await self._redis("delete", f"{KEY_PREFIX}:lock:{key}")

    # --- Conversione -------------------------------------------------------------------------

    async def _to_markdown(self, data: bytes, mime: str, nome: str) -> tuple[str, str, str, int | None]:
        """-> (markdown, conversione, errore, pagine)"""
        pagine = pdf_text(data, 0)[1] if mime == "application/pdf" else None
        errore = ""
        if self.converter.available and (mime == "application/pdf" or mime in IMAGE_MIME):
            try:
                return await self.converter.convert(data, mime, nome), "modello", "", pagine
            except Exception as e:  # noqa: BLE001
                errore = str(e)[:500]
                log.warning("conversione in Markdown con il modello fallita (%s): %s", nome, errore)
        elif not self.converter.available:
            errore = "conversione con il modello non configurata (OPENROUTER_API_KEY)"
        if mime == "application/pdf":
            testo, pagine = pdf_text(data)
            if testo:
                return testo, "pypdf", errore, pagine
        return "", "nessuna", errore or f"formato non convertibile ({mime})", pagine

    # --- Punto di ingresso -------------------------------------------------------------------

    async def get(self, identita: dict, sorgente: dict, fetch: Fetcher, richiedente: str, chat_id: str) -> Documento:
        """Markdown del documento: da Redis se c'è, altrimenti scaricato, convertito una volta e salvato.

        `identita`: dati che identificano il documento (es. {"portale": "cedhouse", "id_allegato": ...});
        `sorgente`: come riottenerlo (metodo MCP e parametri), salvato così com'è."""
        doc = await self.find(identita)
        if doc is not None:
            return await self._from_archive(doc, richiedente, chat_id)

        key = source_key(identita)
        token = uuid_lib.uuid4().hex
        deadline = asyncio.get_running_loop().time() + LOCK_WAIT
        while (state := await self._try_lock(key, token)) == "busy":
            # Un'altra chat sta scaricando e convertendo lo stesso documento: si aspetta il suo risultato
            if asyncio.get_running_loop().time() > deadline:
                log.warning("documento %s: lock ancora occupato dopo %.0f s, si scarica comunque", key[:12], LOCK_WAIT)
                break
            await asyncio.sleep(LOCK_POLL)
            doc = await self.find(identita)
            if doc is not None:
                return await self._from_archive(doc, richiedente, chat_id)
        try:
            if state == "acquired":
                doc = await self.find(identita)  # salvato da altri tra il primo controllo e il lock
                if doc is not None:
                    return await self._from_archive(doc, richiedente, chat_id)
            return await self._download(identita, key, sorgente, fetch, richiedente, chat_id)
        finally:
            if state == "acquired":
                await self._unlock(key, token)

    async def _download(self, identita: dict, key: str, sorgente: dict, fetch: Fetcher,
                        richiedente: str, chat_id: str) -> Documento:
        data, mime, nome = await fetch()
        mime = (mime or "application/octet-stream").split(";")[0].strip().lower()
        uid = str(uuid_lib.uuid4())
        self.base_dir.mkdir(parents=True, exist_ok=True)
        orig = self.base_dir / f"{uid}{extension_for(nome, mime)}"
        orig.write_bytes(data)
        if is_text(nome, mime):
            md_path, markdown, conv, err, pagine = orig, data.decode("utf-8", errors="replace"), "originale", "", None
        else:
            markdown, conv, err, pagine = await self._to_markdown(data, mime, nome)
            md_path = self.base_dir / f"{uid}.md"
            md_path.write_text(markdown, encoding="utf-8")
        doc = Documento(
            uuid=uid, richiedente=richiedente, chat_id=chat_id, sorgente=sorgente, file_originale=str(orig),
            file_markdown=str(md_path), nome=nome, mime=mime, dimensione_byte=len(data), conversione=conv,
            modello=self.converter.model if conv == "modello" else "", pagine=pagine, errore_conversione=err,
            chiave_sorgente=key, markdown=markdown,
        )
        if self.redis is not None:
            # Prima il Markdown e i dati, poi il puntatore della sorgente: chi lo trova ha già tutto
            await self._redis("set", f"{KEY_PREFIX}:{uid}:markdown", markdown)
            await self._redis("hset", f"{KEY_PREFIX}:{uid}", mapping=doc.to_redis())
            won = await self._redis("set", f"{KEY_PREFIX}:sorgente:{key}", uid, nx=True)
            if won is None:
                # Un'altra chat ha salvato lo stesso documento nel frattempo (o Redis non risponde)
                other = await self.find(identita)
                if other is not None and other.uuid != uid:
                    for k in (f"{KEY_PREFIX}:{uid}", f"{KEY_PREFIX}:{uid}:markdown"):
                        await self._redis("delete", k)
                    for p in {orig, md_path}:
                        p.unlink(missing_ok=True)
                    await self._log_access(other.uuid, richiedente, chat_id, "cedhouse")
                    return other
            await self._log_access(uid, richiedente, chat_id, "cedhouse")
        return doc
