"""Client HTTP per il portale CedHouse Suite (host configurabile con CEDHOUSE_BASE_URL).

Il portale è una web-app PHP con stato lato server: condominio, gestione, soggetto, anno
fatture, conto ecc. sono "filtri" salvati nella sessione PHP con chiamate
``controllers/change*.php``; le schede ``controllers/scheda*.php`` poi restituiscono HTML
in base a quei filtri. Ogni operazione è quindi una sequenza "imposta filtri -> leggi
scheda" e va serializzata: per questo tutte le operazioni passano da ``self.lock``.

Il client esegue SOLO richieste di lettura. Non chiama mai gli endpoint che modificano
dati (SaveProfile.php, SaveIntervento.php, pagaMP.php, recuperaPwd.php, ...).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

import httpx

from . import parsers as P

log = logging.getLogger("cedhouse_mcp")

# Host del portale dello studio; si cambia con CEDHOUSE_BASE_URL (ogni studio ha il suo sottodominio)
DEFAULT_BASE_URL = "https://studiodistefano.cedhousesuite.it"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
)
SESSION_CHECK_INTERVAL = 120  # secondi
CACHE_TTL = 1800  # secondi, per alberi/elenchi documenti e liste soggetti


class CedHouseError(RuntimeError):
    """Errore mostrato all'utente del server MCP (messaggio in italiano)."""


class SessionExpired(CedHouseError):
    pass


@dataclass
class _Cache:
    data: dict[str, tuple[float, object]] = field(default_factory=dict)

    def get(self, key: str):
        hit = self.data.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_TTL:
            return hit[1]
        return None

    def put(self, key: str, value):
        self.data[key] = (time.monotonic(), value)
        return value

    def clear(self):
        self.data.clear()


class CedHouseClient:
    def __init__(
        self,
        session_id: str | None = None,
        username: str | None = None,
        password: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 90.0,
    ):
        if not session_id and not (username and password):
            raise CedHouseError(
                "Configurazione mancante: impostare CEDHOUSE_USERNAME e CEDHOUSE_PASSWORD "
                "oppure CEDHOUSE_PHPSESSID."
            )
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.http = httpx.AsyncClient(
            base_url=self.base_url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept-Language": "it-IT,it;q=0.9",
                "Referer": f"{self.base_url}/welcome.php",
            },
            timeout=timeout,
            follow_redirects=False,
        )
        if session_id:
            host = httpx.URL(self.base_url).host
            self.http.cookies.set("PHPSESSID", session_id, domain=host, path="/")
        self.lock = asyncio.Lock()
        self.cache = _Cache()
        self._last_check = 0.0
        self._condominio_id: str | None = None
        self._welcome: dict | None = None

    async def aclose(self):
        await self.http.aclose()

    # ------------------------------------------------------------------
    # HTTP di basso livello
    # ------------------------------------------------------------------

    async def _raw_get(self, path: str, params: dict | None = None) -> httpx.Response:
        try:
            r = await self.http.get("/" + path.lstrip("/"), params=params)
        except httpx.HTTPError as e:
            raise CedHouseError(f"Errore di rete verso il portale: {e}") from e
        if r.status_code >= 400:
            raise CedHouseError(f"Il portale ha risposto {r.status_code} per {path}")
        return r

    async def login(self) -> None:
        """POST controllers/login.php (username, password). Risposta '0' = credenziali errate."""
        if not (self.username and self.password):
            raise SessionExpired(
                "La sessione sul portale è scaduta. Aggiornare CEDHOUSE_PHPSESSID con un nuovo "
                "cookie, oppure configurare CEDHOUSE_USERNAME/CEDHOUSE_PASSWORD per il login automatico."
            )
        log.info("login al portale come %s", self.username)
        self.http.cookies.clear()
        await self._raw_get("index.php")  # ottiene un PHPSESSID nuovo
        try:
            r = await self.http.post(
                "/controllers/login.php",
                files={"username": (None, self.username), "password": (None, self.password)},
            )
        except httpx.HTTPError as e:
            raise CedHouseError(f"Errore di rete durante il login: {e}") from e
        if r.status_code != 200 or r.text.strip() in ("", "0"):
            raise CedHouseError("Login al portale fallito: username o password errati.")
        self._condominio_id = None
        self._welcome = None
        self.cache.clear()
        self._last_check = time.monotonic()

    async def ensure_session(self, force: bool = False) -> None:
        if not force and time.monotonic() - self._last_check < SESSION_CHECK_INTERVAL:
            return
        r = await self._raw_get("controllers/checkSession.php")
        if r.text.strip() != "1":
            await self.login()
        self._last_check = time.monotonic()

    async def get(self, path: str, params: dict | None = None) -> str:
        """GET autenticato; se la sessione risulta scaduta, rifà il login una volta."""
        await self.ensure_session()
        r = await self._raw_get(path, params)
        redirected_to_login = r.status_code in (301, 302) and "index.php" in r.headers.get("location", "")
        if redirected_to_login or P.is_login_page(r.text):
            await self.ensure_session(force=True)
            r = await self._raw_get(path, params)
        return r.text

    async def get_bytes(self, path: str, params: dict | None = None) -> httpx.Response:
        await self.ensure_session()
        return await self._raw_get(path, params)

    # ------------------------------------------------------------------
    # Condominio corrente
    # ------------------------------------------------------------------

    async def welcome(self, refresh: bool = False) -> dict:
        if self._welcome is None or refresh:
            self._welcome = P.parse_welcome(await self.get("welcome.php"))
            sel = self._welcome.get("condominio_selezionato")
            self._condominio_id = sel["id"] if sel else None
        return self._welcome

    async def condomini(self) -> list[dict]:
        return (await self.welcome())["condomini"]

    async def resolve_condominio(self, condominio: str | None) -> dict:
        lista = await self.condomini()
        if not lista:
            raise CedHouseError("Nessun condominio associato all'utenza.")
        if not condominio:
            # Predefinito stabile: il primo dell'elenco. Non si usa quello "selezionato" perché è
            # stato di sessione lato server e dipende dall'ultimo strumento (o browser) che l'ha cambiato.
            return lista[0]
        q = P.normalize_name(condominio)
        for c in lista:
            if c["id"].lower() == condominio.lower() or P.normalize_name(c["nome"]) == q:
                return c
        hits = [c for c in lista if q in P.normalize_name(c["nome"])]
        if len(hits) == 1:
            return hits[0]
        nomi = ", ".join(c["nome"] for c in lista)
        raise CedHouseError(f"Condominio '{condominio}' non trovato o ambiguo. Disponibili: {nomi}")

    async def use_condominio(self, condominio: str | None) -> dict:
        """Seleziona il condominio nella sessione (controllers/changeCond.php) se serve."""
        c = await self.resolve_condominio(condominio)
        if c["id"] != self._condominio_id:
            await self.get("controllers/changeCond.php", {"v": c["id"], "t": c["nome"]})
            self._condominio_id = c["id"]
            self._welcome = None
        return c

    # ------------------------------------------------------------------
    # Filtri di sessione
    # ------------------------------------------------------------------

    async def set_soggetto(self, soggetto_id: str) -> None:
        await self.get("controllers/changeUnita.php", {"for": "other", "v": soggetto_id})

    async def set_unita_altri(self, unita_ids: str) -> None:
        await self.get("controllers/changeUnita.php", {"for": "otherUnit", "v": unita_ids})

    async def set_solo_scadute(self, flag: bool) -> None:
        await self.get("controllers/changeRaSca.php", {"v": 1 if flag else 0})

    async def set_gestione(self, gestione_id: str, nome: str = "") -> None:
        await self.get("controllers/changeGest.php", {"v": gestione_id, "t": nome})

    async def set_fondo(self, fondo_id: str, nome: str = "") -> None:
        await self.get("controllers/changeFondo.php", {"v": fondo_id, "t": nome})

    async def set_conto(self, conto_id: str, nome: str = "") -> None:
        await self.get("controllers/changeConto.php", {"v": conto_id, "t": nome})

    async def set_anno_fatture(self, anno: int) -> None:
        await self.get("controllers/changeAnnoFatt.php", {"v": anno, "t": anno})

    async def set_tipo_interventi(self, archivio: bool) -> None:
        # Nel portale: tipoInt=1 -> "Interventi Aperti", tipoInt=0 -> "Archivio"
        await self.get("controllers/changeTipoInterventi.php", {"tipoInt": 0 if archivio else 1})

    # ------------------------------------------------------------------
    # Liste con cache
    # ------------------------------------------------------------------

    async def soggetti_rate(self) -> list[dict]:
        """Soggetti selezionabili in 'Rate e versamenti / Altri soggetti'."""
        key = f"sogg:{self._condominio_id}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        markup = await self.get("controllers/rateAltriSog.php")
        lista = [o for o in P.select_options(markup, "otherUser") if o["nome"].lower() != "tutte"]
        return self.cache.put(key, lista)

    async def resolve_soggetto(self, soggetto: str) -> dict:
        lista = await self.soggetti_rate()
        s = soggetto.strip()
        for o in lista:
            if o["id"].lower() == s.lower():
                return o
        q = P.normalize_name(s)
        exact = [o for o in lista if P.normalize_name(o["nome"]) == q]
        if len(exact) == 1:
            return exact[0]
        tokens = q.split()
        hits = [o for o in lista if all(t in P.normalize_name(o["nome"]).split() or t in P.normalize_name(o["nome"]) for t in tokens)]
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise CedHouseError(f"Nessun soggetto corrisponde a '{soggetto}' in questo condominio.")
        nomi = "; ".join(o["nome"] for o in hits[:15])
        raise CedHouseError(f"'{soggetto}' è ambiguo, specificare meglio. Possibili: {nomi}")

    async def gestioni(self) -> list[dict]:
        key = f"gest:{self._condominio_id}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        markup = await self.get("controllers/schedaSpese.php")
        return self.cache.put(key, P.select_options(markup, "tG"))

    async def resolve_gestione(self, gestione: str | None) -> dict | None:
        if not gestione:
            return None
        lista = await self.gestioni()
        q = P.normalize_name(gestione)
        for g in lista:
            if g["id"].lower() == gestione.lower() or P.normalize_name(g["nome"]) == q:
                return g
        hits = [g for g in lista if q in P.normalize_name(g["nome"])]
        if len(hits) >= 1:
            return hits[0]  # le gestioni sono in ordine dalla più recente
        nomi = "; ".join(g["nome"] for g in lista[:20])
        raise CedHouseError(f"Gestione '{gestione}' non trovata. Esempi: {nomi}")

    async def doc_tree(self) -> list[dict]:
        key = f"tree:{self._condominio_id}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        return self.cache.put(key, P.parse_doc_tree(await self.get("controllers/schedaDocAllView.php")))

    async def doc_folder(self, folder: dict) -> list[dict]:
        key = f"docs:{self._condominio_id}:{folder['id']}"
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        markup = await self.get("controllers/loadDocs.php", {"id": folder["id"]})
        return self.cache.put(key, P.parse_doc_list(markup, folder["nome"]))

    async def download_attachment(self, att_id: str, nome: str, ext: str) -> tuple[bytes, str]:
        """controllers/loadAllegatoIntervento.php -> data-URI base64."""
        r = await self.get_bytes(
            "controllers/loadAllegatoIntervento.php",
            {"id": att_id, "name": nome, "ext": ext, "codint": "", "isMobile": "false"},
        )
        decoded = P.decode_attachment(r.text)
        if decoded is None:
            raise CedHouseError("Il portale non ha restituito il file richiesto (id allegato non valido?).")
        return decoded

    async def print_pdf(self, target: str) -> bytes:
        """controllers/print.php?target=p|i|o|s -> PDF (estratto rate personale/inquilini/altri/spese)."""
        r = await self.get_bytes("controllers/print.php", {"target": target})
        if not r.content.startswith(b"%PDF"):
            raise CedHouseError("Il portale non ha generato il PDF richiesto.")
        return r.content
