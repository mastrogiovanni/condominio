"""Client HTTP per Gestendo (https://app.gestendo.it), web-app JSP con sessione JSESSIONID.

Endpoint usati (vedi docs/API_GESTENDO.md):
  GET  index.jsp                                pagina di login: assegna il cookie JSESSIONID
  POST __login.jsp                              credenziali (risposta "errore" se sono sbagliate)
  POST soggetti/__soggetti_json.jsp             clienti (condomini) in JSON
  GET  prestazioni/index.jsp?query=...          lista interventi filtrata (HTML, 30 per pagina)
  GET  prestazioni/prestazione.jsp?id=N         dettaglio di un intervento (HTML)
  GET  prestazioni/_popupnuovaprestazione.jsp   form "Nuovo intervento" (valori predefiniti, tecnici)
  POST prestazioni/__nuovaprestazione.jsp       crea l'intervento, risponde con il suo id

ATTENZIONE: la lista accetta nel parametro `query` una condizione SQL costruita dal browser.
Questo client non inoltra mai testo libero: compone solo le stesse condizioni dell'interfaccia
web, con numeri validati e stringhe con apici raddoppiati (vedi `Where`), e limita sempre la
ricerca ai condomini dell'utenza.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import date

import httpx

from . import parsers as P

log = logging.getLogger("gestendo_mcp")

DEFAULT_BASE_URL = "https://app.gestendo.it"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
)
CACHE_TTL = 1800  # secondi: condomini, tecnici, situazioni
LOGIN_PAGE = "index.jsp"  # pagina di login: assegna il cookie JSESSIONID


class GestendoError(RuntimeError):
    """Errore mostrato all'utente del server MCP (messaggio in italiano)."""


# ---------------------------------------------------------------------------
# Condizioni per prestazioni/index.jsp?query=
# ---------------------------------------------------------------------------

def sql_text(value: str, max_len: int = 200) -> str:
    """Stringa per un letterale SQL tra apici: apici raddoppiati, backslash raddoppiati."""
    value = " ".join(str(value).split())[:max_len]
    if "\x00" in value:
        raise GestendoError("Testo non valido.")
    return value.replace("\\", "\\\\").replace("'", "''")


class Where:
    """Costruisce la condizione con le sole clausole che usa anche l'interfaccia web."""

    def __init__(self) -> None:
        self.parts: list[str] = []

    def ids(self, field: str, values) -> "Where":
        nums = sorted({int(v) for v in values})
        if not nums:
            raise GestendoError("Elenco di id vuoto.")
        self.parts.append(f"{field} IN ({','.join(str(n) for n in nums)})")
        return self

    def eq_int(self, field: str, value) -> "Where":
        self.parts.append(f"{field}='{int(value)}'")
        return self

    def like(self, fields: list[str], text: str) -> "Where":
        t = sql_text(text)
        self.parts.append("(" + " OR ".join(f"{f} LIKE '%{t}%'" for f in fields) + ")")
        return self

    def date_range(self, field: str, dal: date | None, al: date | None) -> "Where":
        if dal:
            self.parts.append(f"{field} >= '{dal.isoformat()} 00:00:00'")
        if al:
            self.parts.append(f"{field} <= '{al.isoformat()} 23:59:59'")
        return self

    def riferimenti(self, ids: list[int], numeri: list[tuple[int, int]]) -> "Where":
        """(id IN (...) OR (numero=N AND anno=A) OR ...): un'unica richiesta per più interventi."""
        alt = []
        if ids:
            alt.append(f"prestazioni.id IN ({','.join(str(int(i)) for i in sorted(set(ids)))})")
        for num, anno in numeri:
            alt.append(f"(prestazioni.numero='{int(num)}' AND prestazioni.anno='{int(anno)}')")
        if not alt:
            raise GestendoError("Nessun intervento indicato.")
        self.parts.append("(" + " OR ".join(alt) + ")")
        return self

    def tecnico(self, tecnico_id: int) -> "Where":
        t = int(tecnico_id)
        self.parts.append(
            f"( prestazioni.dipendente = '{t}' OR prestazioni.dipendenti REGEXP CONCAT('(^|_)',{t}, '(_|$)') )"
        )
        return self

    def build(self) -> str:
        return " " + " AND ".join(self.parts + ["prestazioni.stato='1'"]) + " "


def split_riferimenti(riferimenti: list[str | int]) -> tuple[list[int], list[tuple[int, int]]]:
    """'887/2026' -> numero e anno; '7171' -> id interno."""
    ids: list[int] = []
    numeri: list[tuple[int, int]] = []
    for r in riferimenti:
        s = str(r).strip()
        m = re.fullmatch(r"(\d+)\s*/\s*(\d{4})", s)
        if m:
            numeri.append((int(m.group(1)), int(m.group(2))))
        elif s.isdigit():
            ids.append(int(s))
        else:
            raise GestendoError(f"Riferimento '{r}' non valido: usare l'id oppure il numero (es. 887/2026).")
    return ids, numeri


# Parole comuni -> sigle usate nei nomi delle situazioni (dopo normalize_name)
SINONIMI_SITUAZIONI = {
    "preventivi": "prv", "preventivo": "prv",
    "rapporto tecnico": "r t", "rapportino": "r t",
    "appuntamento": "appunt", "sopralluogo": "soprall",
    "programmato": "int program", "insoluto": "int insoluto", "pagato": "int pagato",
}


ORDINAMENTI = {
    "numero": "prestazioni.anno DESC,prestazioni.numero desc",
    "modifica": "prestazioni.data_modifica desc",
    "inserimento": "prestazioni.datainserimento desc",
    "inizio": "prestazioni.dal desc",
}


class _Cache:
    def __init__(self) -> None:
        self.data: dict[str, tuple[float, object]] = {}

    def get(self, key: str):
        hit = self.data.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_TTL:
            return hit[1]
        return None

    def put(self, key: str, value):
        self.data[key] = (time.monotonic(), value)
        return value


class GestendoClient:
    def __init__(self, username: str | None, password: str | None,
                 base_url: str = DEFAULT_BASE_URL, timeout: float = 60.0):
        if not (username and password):
            raise GestendoError("Configurazione mancante: impostare GESTENDO_USERNAME e GESTENDO_PASSWORD.")
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.http = httpx.AsyncClient(
            base_url=self.base_url,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "it-IT,it;q=0.9"},
            timeout=timeout,
            follow_redirects=True,
        )
        self.lock = asyncio.Lock()
        self.cache = _Cache()
        self._logged_in = False

    async def aclose(self) -> None:
        await self.http.aclose()

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    async def _send(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            r = await self.http.request(method, "/" + path.lstrip("/"), **kw)
        except httpx.HTTPError as e:
            raise GestendoError(f"Errore di rete verso Gestendo: {e}") from e
        if r.status_code >= 400:
            raise GestendoError(f"Gestendo ha risposto {r.status_code} per {path}")
        return r

    async def login(self) -> None:
        """Login come nel browser: la pagina di login index.jsp assegna il JSESSIONID, poi lo
        script della pagina invia le credenziali a __login.jsp con una POST AJAX."""
        log.info("login a Gestendo come %s", self.username)
        self.http.cookies.clear()
        r = await self._send("GET", LOGIN_PAGE)
        if not self.session_id():
            raise GestendoError(f"Gestendo non ha assegnato il cookie JSESSIONID su {LOGIN_PAGE}.")
        if not P.is_login_page(P.decode(r.content)):
            log.warning("%s non mostra il form di login: il layout potrebbe essere cambiato", LOGIN_PAGE)
        r = await self._send("POST", "__login.jsp", data={
            "nomeutente": self.username, "password": self.password, "memorizza": "false",
            "id_intervento": "", "id_documento": "", "id_contratto": "",
        }, headers={
            "Referer": f"{self.base_url}/{LOGIN_PAGE}",
            "Origin": self.base_url,
            "X-Requested-With": "XMLHttpRequest",
        })
        esito = r.text.strip()
        if esito == "errore":
            raise GestendoError("Login a Gestendo fallito: nome utente o password errati.")
        # In caso di successo Gestendo risponde con l'URL della pagina da aprire
        if not esito.startswith(self.base_url):
            raise GestendoError(f"Risposta inattesa dal login di Gestendo: {esito[:120]!r}")
        self._logged_in = True

    def session_id(self) -> str | None:
        """JSESSIONID della sessione corrente (None se non ancora assegnato)."""
        return self.http.cookies.get("JSESSIONID")

    @staticmethod
    def _sessione_scaduta(r: httpx.Response, text: str) -> bool:
        """A sessione scaduta Gestendo reindirizza a errore.jsp?errore=Sessione Scaduta
        (oppure, per alcune pagine, mostra il form di login)."""
        return r.url.path.endswith("/errore.jsp") or P.is_login_page(text)

    async def request(self, method: str, path: str, **kw) -> str:
        """Richiesta autenticata. Se la sessione è scaduta rifà il login da index.jsp e ripete una volta."""
        if not self._logged_in:
            await self.login()
        r = await self._send(method, path, **kw)
        text = P.decode(r.content)
        if self._sessione_scaduta(r, text):
            log.info("sessione Gestendo scaduta: nuovo login")
            await self.login()
            r = await self._send(method, path, **kw)
            text = P.decode(r.content)
            if self._sessione_scaduta(r, text):
                raise GestendoError("Sessione Gestendo non valida anche dopo un nuovo login.")
        return text

    # ------------------------------------------------------------------
    # Dati di riferimento (con cache)
    # ------------------------------------------------------------------

    async def condomini(self) -> list[dict]:
        hit = self.cache.get("condomini")
        if hit is not None:
            return hit
        # La ricerca è un LIKE lato server: "%%%" restituisce tutti i clienti visibili all'utenza.
        text = await self.request("POST", "soggetti/__soggetti_json.jsp",
                                  data={"da_cercare": "%%%", "tipologia": "c", "preferiti": "false"})
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as e:
            raise GestendoError("Risposta non valida dall'elenco clienti di Gestendo.") from e
        lista = sorted((P.compact_cliente(s) for s in raw if str(s.get("stato", "1")) == "1"),
                       key=lambda c: c["nome"].lower())
        return self.cache.put("condomini", lista)

    async def resolve_condominio(self, condominio: str | int) -> dict:
        lista = await self.condomini()
        q = str(condominio).strip()
        if q.isdigit():
            for c in lista:
                if c["id"] == int(q):
                    return c
        nq = P.normalize_name(q)
        exact = [c for c in lista if P.normalize_name(c["nome"]) == nq]
        if len(exact) == 1:
            return exact[0]
        tokens = nq.replace("condominio", "").split()
        hits = [c for c in lista
                if all(t in P.normalize_name(c["nome"] + " " + c["indirizzo"]) for t in tokens)]
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise GestendoError(f"Nessun condominio corrisponde a '{condominio}'. Usare elenco_condomini.")
        nomi = "; ".join(f"{c['nome']} (id {c['id']})" for c in hits[:10])
        raise GestendoError(f"'{condominio}' è ambiguo, specificare meglio. Possibili: {nomi}")

    async def form_nuovo(self, cliente_id: int | None = None) -> str:
        params = {"cliente": cliente_id, "id_impresa": "", "dal": "", "al": ""} if cliente_id else None
        return await self.request("GET", "prestazioni/_popupnuovaprestazione.jsp", params=params)

    async def tecnici(self) -> dict:
        hit = self.cache.get("tecnici")
        if hit is not None:
            return hit
        return self.cache.put("tecnici", P.parse_tecnici(await self.form_nuovo()))

    async def resolve_tecnico(self, tecnico: str | int) -> dict:
        info = await self.tecnici()
        q = str(tecnico).strip()
        for t in info["tecnici"]:
            if q.isdigit() and t["id"] == int(q):
                return t
        nq = P.normalize_name(q)
        hits = [t for t in info["tecnici"] if all(x in P.normalize_name(t["nome"]) for x in nq.split())]
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise GestendoError(f"Nessun tecnico corrisponde a '{tecnico}'. Usare elenco_tecnici.")
        raise GestendoError(f"'{tecnico}' è ambiguo: " + "; ".join(t["nome"] for t in hits[:10]))

    def situazioni(self) -> dict[str, str]:
        return self.cache.get("situazioni") or P.SITUAZIONI_DEFAULT

    def resolve_situazioni(self, valori: list[str]) -> list[str]:
        """Accetta id, nomi (anche parziali) e i gruppi 'aperti' / 'chiusi'."""
        sit = self.situazioni()
        out: list[str] = []
        for v in valori:
            q = str(v).strip()
            nq = P.normalize_name(q)
            if nq in ("aperti", "aperto", "aperte", "in corso"):
                out += [k for k in sit if k not in P.SITUAZIONI_CHIUSE]
                continue
            if nq in ("chiusi", "chiuso", "chiuse", "conclusi"):
                out += [k for k in sit if k in P.SITUAZIONI_CHIUSE]
                continue
            if q in sit:
                out.append(q)
                continue
            for parola, sigla in SINONIMI_SITUAZIONI.items():
                nq = nq.replace(parola, sigla)
            hits = [k for k, n in sit.items() if nq and nq in P.normalize_name(n)]
            if not hits:
                raise GestendoError(f"Situazione '{v}' sconosciuta. Valori: " + "; ".join(sit.values()))
            out += hits
        return sorted(set(out), key=int)

    async def scope_ids(self) -> list[int]:
        return [c["id"] for c in await self.condomini()]

    # ------------------------------------------------------------------
    # Interventi
    # ------------------------------------------------------------------

    async def lista(self, where: Where, ordinamento: str = "numero", pagina: int = 0) -> dict:
        """Lista filtrata, sempre limitata ai condomini dell'utenza."""
        where.ids("prestazioni.cliente", await self.scope_ids())
        markup = await self.request("GET", "prestazioni/index.jsp", params={
            "query": where.build(),
            "ordinamento": ORDINAMENTI.get(ordinamento, ORDINAMENTI["numero"]),
            "pagina": max(int(pagina), 0),
            "back": "",
        })
        sit = P.parse_situazioni(markup)
        if sit:
            self.cache.put("situazioni", sit)
        return P.parse_list(markup)

    async def dettaglio(self, intervento_id: int) -> dict:
        markup = await self.request("GET", "prestazioni/prestazione.jsp", params={"id": int(intervento_id)})
        d = P.parse_detail(markup)
        if not d.get("numero"):
            raise GestendoError(f"Intervento {intervento_id} non trovato.")
        if d.get("id_condominio") not in await self.scope_ids():
            raise GestendoError(f"L'intervento {intervento_id} non riguarda i condomini di questa utenza.")
        d["id"] = int(intervento_id)
        return d

    async def per_riferimento(self, riferimenti: list[str | int]) -> list[dict]:
        """Righe della lista per id interni o numeri '887/2026', con una richiesta ogni 30."""
        ids, numeri = split_riferimenti(riferimenti)
        righe: list[dict] = []
        pagina = 0
        while True:
            res = await self.lista(Where().riferimenti(ids, numeri), pagina=pagina)
            righe += res["righe"]
            pagina += 1
            if pagina >= res["pagine"] or not res["righe"]:
                return righe

    async def crea(self, fields: list[tuple[str, str]]) -> tuple[int, str | None]:
        # I nomi dei campi del form sono univoci: un dict mantiene l'ordine di serializzazione.
        text = await self.request("POST", "prestazioni/__nuovaprestazione.jsp", data=dict(fields))
        new_id, errore = P.parse_new_id(text)
        if new_id is None:
            raise GestendoError(f"Gestendo non ha confermato la creazione dell'intervento: {text.strip()[:200]!r}")
        return new_id, errore
