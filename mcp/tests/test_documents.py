"""Archivio dei documenti scaricati (documents.py) con un Redis finto in memoria e un convertitore
finto: nessuna rete, nessun Redis vero. Dati inventati."""

import asyncio
import json

from cedhouse_mcp import documents as D


class FakeRedis:
    """Il minimo di redis.asyncio usato da DocumentStore."""

    def __init__(self):
        self.kv, self.hashes, self.lists = {}, {}, {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def hset(self, k, mapping):
        self.hashes.setdefault(k, {}).update(mapping)

    async def hincrby(self, k, field, n):
        h = self.hashes.setdefault(k, {})
        h[field] = str(int(h.get(field, 0)) + n)
        return int(h[field])

    async def hgetall(self, k):
        return dict(self.hashes.get(k, {}))

    async def delete(self, k):
        self.hashes.pop(k, None)
        self.kv.pop(k, None)

    async def rpush(self, k, v):
        self.lists.setdefault(k, []).append(v)

    async def ltrim(self, k, start, end):
        self.lists[k] = self.lists[k][start:] if end == -1 else self.lists[k][start:end + 1]


class BrokenRedis:
    def __getattr__(self, name):
        async def fail(*a, **k):
            raise ConnectionError("Redis giù")
        return fail


class FakeConverter(D.MarkdownConverter):
    def __init__(self, fail=False):
        super().__init__("chiave-finta", "google/gemini-3.1-flash-lite")
        self.calls, self.fail = 0, fail

    async def convert(self, data, mime, nome):
        self.calls += 1
        if self.fail:
            raise RuntimeError("OpenRouter HTTP 503")
        return f"# {nome}\n\nContenuto convertito ({len(data)} byte)"


PDF = b"%PDF-1.4 documento finto"
IDENTITA = {"portale": "cedhouse", "id_allegato": "a1"}
SORGENTE = {"metodo": "scarica_documento", "parametri": {"id_allegato": "A1", "nome": "Verbale.pdf"}}


def fetcher(data=PDF, mime="application/pdf", nome="Verbale.pdf"):
    calls = []

    async def fetch():
        calls.append(1)
        return data, mime, nome

    return fetch, calls


def run(coro):
    return asyncio.run(coro)


def test_first_download_is_converted_and_saved(tmp_path):
    r, conv = FakeRedis(), FakeConverter()
    store = D.DocumentStore(r, tmp_path, conv)
    fetch, calls = fetcher()
    doc = run(store.get(IDENTITA, SORGENTE, fetch, "Rossi Mario", "web-abc"))

    assert calls == [1] and conv.calls == 1
    assert doc.conversione == "modello" and doc.modello == "google/gemini-3.1-flash-lite"
    assert doc.markdown.startswith("# Verbale.pdf")
    # File nel volume identificati dall'UUID, con estensioni diverse
    assert (tmp_path / f"{doc.uuid}.pdf").read_bytes() == PDF
    assert (tmp_path / f"{doc.uuid}.md").read_text() == doc.markdown
    # Dati in Redis
    h = r.hashes[f"documento:{doc.uuid}"]
    assert h["richiedente"] == "Rossi Mario" and h["chat_id"] == "web-abc"
    assert json.loads(h["sorgente"]) == SORGENTE
    assert h["file_originale"] == str(tmp_path / f"{doc.uuid}.pdf")
    assert h["file_markdown"] == str(tmp_path / f"{doc.uuid}.md")
    assert r.kv[f"documento:sorgente:{D.source_key(IDENTITA)}"] == doc.uuid
    assert r.kv[f"documento:{doc.uuid}:markdown"] == doc.markdown  # il Markdown è in Redis
    assert h["recuperi_archivio"] == "0"
    assert [json.loads(a)["fonte"] for a in r.lists[f"documento:{doc.uuid}:accessi"]] == ["cedhouse"]
    assert not any(k.startswith("documento:lock:") for k in r.kv)  # lock rilasciato


def test_second_request_comes_from_archive(tmp_path):
    r, conv = FakeRedis(), FakeConverter()
    store = D.DocumentStore(r, tmp_path, conv)
    first = run(store.get(IDENTITA, SORGENTE, fetcher()[0], "Rossi Mario", "web-abc"))
    fetch, calls = fetcher()
    second = run(store.get(IDENTITA, SORGENTE, fetch, "Bianchi Anna", "web-def"))

    assert calls == [] and conv.calls == 1  # né scaricato né convertito di nuovo
    assert second.uuid == first.uuid and second.dall_archivio and second.markdown == first.markdown
    assert r.hashes[f"documento:{first.uuid}"]["richiedente"] == "Rossi Mario"  # resta il primo
    accessi = [json.loads(a) for a in r.lists[f"documento:{first.uuid}:accessi"]]
    assert [(a["chat_id"], a["fonte"]) for a in accessi] == [("web-abc", "cedhouse"), ("web-def", "archivio")]
    assert second.recuperi_archivio == 1
    run(store.get(IDENTITA, SORGENTE, fetch, "Bianchi Anna", "web-def"))
    h = r.hashes[f"documento:{first.uuid}"]
    assert h["recuperi_archivio"] == "2" and h["ultimo_recupero"]
    assert calls == [] and conv.calls == 1


def test_markdown_comes_from_redis_not_from_the_file(tmp_path):
    r = FakeRedis()
    store = D.DocumentStore(r, tmp_path, FakeConverter())
    first = run(store.get(IDENTITA, SORGENTE, fetcher()[0], "Rossi Mario", "web-abc"))
    (tmp_path / f"{first.uuid}.md").unlink()
    fetch, calls = fetcher()
    again = run(store.get(IDENTITA, SORGENTE, fetch, "Rossi Mario", "web-abc"))
    assert calls == [] and again.markdown == first.markdown


def test_legacy_document_markdown_is_copied_into_redis(tmp_path):
    r = FakeRedis()
    store = D.DocumentStore(r, tmp_path, FakeConverter())
    first = run(store.get(IDENTITA, SORGENTE, fetcher()[0], "Rossi Mario", "web-abc"))
    del r.kv[f"documento:{first.uuid}:markdown"]  # archiviato prima che il Markdown andasse in Redis
    again = run(store.get(IDENTITA, SORGENTE, fetcher()[0], "Rossi Mario", "web-abc"))
    assert again.dall_archivio and r.kv[f"documento:{first.uuid}:markdown"] == first.markdown


def test_concurrent_requests_convert_only_once(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "LOCK_POLL", 0.01)
    r, conv = FakeRedis(), FakeConverter()
    store = D.DocumentStore(r, tmp_path, conv)
    calls = []

    async def slow_fetch():
        calls.append(1)
        await asyncio.sleep(0.05)
        return PDF, "application/pdf", "Verbale.pdf"

    async def both():
        return await asyncio.gather(*(store.get(IDENTITA, SORGENTE, slow_fetch, "Rossi Mario", f"web-{i}")
                                      for i in range(3)))

    docs = run(both())
    assert calls == [1] and conv.calls == 1
    assert len({d.uuid for d in docs}) == 1
    assert sorted(d.dall_archivio for d in docs) == [False, True, True]
    assert r.hashes[f"documento:{docs[0].uuid}"]["recuperi_archivio"] == "2"


def test_text_document_markdown_is_the_original(tmp_path):
    store = D.DocumentStore(FakeRedis(), tmp_path, FakeConverter())
    fetch, _ = fetcher(b"# Avviso\n\nTesto", "text/markdown", "avviso.md")
    doc = run(store.get({"id": "t1"}, SORGENTE, fetch, "Amministratore", ""))
    assert doc.conversione == "originale"
    assert doc.file_markdown == doc.file_originale == str(tmp_path / f"{doc.uuid}.md")
    assert doc.markdown == "# Avviso\n\nTesto"


def test_failed_conversion_falls_back_and_is_not_repeated(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "pdf_text", lambda data, max_chars=1_000_000: ("testo pypdf", 2))
    r, conv = FakeRedis(), FakeConverter(fail=True)
    store = D.DocumentStore(r, tmp_path, conv)
    doc = run(store.get(IDENTITA, SORGENTE, fetcher()[0], "Rossi Mario", "web-abc"))
    assert doc.conversione == "pypdf" and doc.markdown == "testo pypdf" and "503" in doc.errore_conversione
    assert conv.calls == 1

    conv.fail = False  # la conversione non si ripete: il documento resta quello in archivio
    fetch, calls = fetcher()
    again = run(store.get(IDENTITA, SORGENTE, fetch, "Rossi Mario", "web-abc"))
    assert calls == [] and conv.calls == 1
    assert again.uuid == doc.uuid and again.conversione == "pypdf" and again.markdown == "testo pypdf"


def test_without_redis_or_with_redis_down_still_works(tmp_path):
    for client in (None, BrokenRedis()):
        store = D.DocumentStore(client, tmp_path, FakeConverter())
        doc = run(store.get(IDENTITA, SORGENTE, fetcher()[0], "Rossi Mario", "web-abc"))
        assert doc.markdown and not doc.dall_archivio


def test_missing_markdown_is_downloaded_again(tmp_path):
    r = FakeRedis()
    store = D.DocumentStore(r, tmp_path, FakeConverter())
    first = run(store.get(IDENTITA, SORGENTE, fetcher()[0], "Rossi Mario", "web-abc"))
    (tmp_path / f"{first.uuid}.md").unlink()
    del r.kv[f"documento:{first.uuid}:markdown"]
    fetch, calls = fetcher()
    run(store.get(IDENTITA, SORGENTE, fetch, "Rossi Mario", "web-abc"))
    assert calls == [1]


def test_race_keeps_the_first_document(tmp_path):
    r = FakeRedis()
    store = D.DocumentStore(r, tmp_path, FakeConverter())
    first = run(store.get(IDENTITA, SORGENTE, fetcher()[0], "Rossi Mario", "web-abc"))
    # Simula un'altra chat che arriva dopo il controllo ma prima del salvataggio
    orig_find = store.find
    calls = {"n": 0}

    async def find_once_missing(identita):
        calls["n"] += 1
        return None if calls["n"] == 1 else await orig_find(identita)

    store.find = find_once_missing
    other = run(store.get(IDENTITA, SORGENTE, fetcher()[0], "Bianchi Anna", "web-def"))
    assert other.uuid == first.uuid
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([f"{first.uuid}.pdf", f"{first.uuid}.md"])


def test_converter_request_format(monkeypatch):
    sent = {}

    class Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": "```markdown\n# Titolo\n```"}}]}

    class Client:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json, headers):
            sent.update(url=url, body=json, headers=headers)
            return Resp()

    monkeypatch.setattr(D.httpx, "AsyncClient", Client)
    conv = D.MarkdownConverter("sk-finta", "google/gemini-3.1-flash-lite")
    assert run(conv.convert(PDF, "application/pdf", "v.pdf")) == "# Titolo"
    body = sent["body"]
    assert body["model"] == "google/gemini-3.1-flash-lite"
    assert body["provider"] == {"zdr": True, "data_collection": "deny"}
    part = body["messages"][0]["content"][1]
    assert part["type"] == "file" and part["file"]["filename"] == "v.pdf"
    assert part["file"]["file_data"].startswith("data:application/pdf;base64,")
    assert sent["headers"]["Authorization"] == "Bearer sk-finta"
