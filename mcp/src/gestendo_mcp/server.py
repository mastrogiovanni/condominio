"""Server MCP per Gestendo (app.gestendo.it): segnalare guasti come Interventi e seguirne lo stato.

Configurazione (variabili d'ambiente o file .env nella cartella mcp/):
  GESTENDO_USERNAME / GESTENDO_PASSWORD   credenziali: il login passa da https://app.gestendo.it/index.jsp,
                                          che assegna il JSESSIONID (rinnovato quando scade)
  GESTENDO_AMMINISTRATORE                 valore predefinito del campo AMMINISTRATORE dei nuovi interventi
  GESTENDO_SOLA_LETTURA                   true = non registra lo strumento crea_intervento
  GESTENDO_STATE_FILE                     file dell'ultimo stato visto (per aggiornamenti_interventi)
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import mcp_types as mt
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from cedhouse_mcp import openbao_env as _openbao
from . import parsers as P
from .client import GestendoClient, GestendoError, Where

log = logging.getLogger("gestendo_mcp")

_PKG_ROOT = Path(__file__).resolve().parents[2]  # .../mcp
# Configurazione: mcp/.env, poi il .env del progetto, poi la cartella corrente; infine OpenBao
# (docs/OPENBAO.md), che riempie solo le variabili ancora vuote. Le variabili già presenti
# nell'ambiente hanno la precedenza: nel container il core le passa già pronte e BAO_ADDR non c'è.
load_dotenv(_PKG_ROOT / ".env")
load_dotenv(_PKG_ROOT.parent / ".env")
load_dotenv()
_openbao.load(_PKG_ROOT.parent)


def _flag(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() not in ("0", "false", "no", "off")


SOLA_LETTURA = _flag("GESTENDO_SOLA_LETTURA")
AMMINISTRATORE_DEFAULT = os.environ.get("GESTENDO_AMMINISTRATORE", "").strip()
STATE_FILE = Path(
    os.environ.get("GESTENDO_STATE_FILE") or Path.home() / ".cache" / "gestendo-mcp" / "stato.json"
)
TZ = ZoneInfo("Europe/Rome")
DESCR_BREVE = 100

READ_ONLY = mt.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
WRITE = mt.ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)

_client: GestendoClient | None = None


def client() -> GestendoClient:
    global _client
    if _client is None:
        try:
            _client = GestendoClient(
                username=os.environ.get("GESTENDO_USERNAME") or None,
                password=os.environ.get("GESTENDO_PASSWORD") or None,
                base_url=os.environ.get("GESTENDO_BASE_URL") or "https://app.gestendo.it",
            )
        except GestendoError as e:
            raise ToolError(str(e)) from e
    return _client


@asynccontextmanager
async def lifespan(_app):
    try:
        yield {}
    finally:
        if _client is not None:
            await _client.aclose()


INSTRUCTIONS = f"""\
Gestendo è il gestionale della ditta di manutenzione: ogni guasto segnalato è un "Intervento"
(numero tipo 887/2026) legato a un condominio (cliente).
- Segnalare un guasto      -> crea_intervento (prima elenco_condomini se il condominio non è chiaro)
- Stato di interventi noti -> stato_interventi (risposta minima, più interventi in una richiesta)
- Cosa è cambiato?         -> aggiornamenti_interventi (solo le differenze dall'ultimo controllo)
- Ricerca                  -> cerca_interventi; tutti i dati di uno -> dettaglio_intervento
Situazioni (stato di lavorazione): {"; ".join(P.SITUAZIONI_DEFAULT.values())}.
Sono "chiuse" CHIUSO DA FATTURARE, CHIUSO FATTURATO, ANNULLATO/NULLO, INT. INSOLUTO, INT. PAGATO.
Sigle: R.T. = rapporto tecnico, PRV. = preventivo, INT. PROGRAM. = intervento programmato.
Date in formato ISO; "inizio"/"fine" sono l'appuntamento programmato.
"""
if SOLA_LETTURA:
    INSTRUCTIONS += "\nIl server è in sola lettura: non può creare interventi.\n"

mcp = MCPServer("gestendo", instructions=INSTRUCTIONS, lifespan=lifespan)


# ---------------------------------------------------------------------------
# Utilità
# ---------------------------------------------------------------------------

def _err(e: Exception) -> ToolError:
    return ToolError(str(e)) if isinstance(e, GestendoError) else ToolError(f"Errore imprevisto: {e}")


def _nome_breve(condominio: str | None) -> str:
    return re.sub(r"^condominio\s+", "", condominio or "", flags=re.I).strip()


def _breve(r: dict, con_condominio: bool = True) -> dict:
    """Riga essenziale: id, numero, condominio, descrizione corta, situazione, appuntamento."""
    d = r.get("descrizione", "")
    out = {"id": r["id"], "numero": r.get("numero")}
    if con_condominio:
        out["condominio"] = _nome_breve(r.get("condominio"))
    out["descrizione"] = d if len(d) <= DESCR_BREVE else d[:DESCR_BREVE - 1] + "…"
    out["situazione"] = r.get("situazione")
    for k in ("inizio", "fine"):
        if r.get(k):
            out[k] = r[k]
    return out


def _completo(r: dict) -> dict:
    out = dict(r)
    out["condominio"] = _nome_breve(r.get("condominio"))
    if out.get("importo") == 0:
        out.pop("importo")
    return out


def _parse_date(s: str | None, campo: str) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(s.strip()[:10])
    except ValueError as e:
        raise GestendoError(f"{campo}: data non valida '{s}', usare AAAA-MM-GG.") from e


def _parse_datetime(s: str | None, campo: str) -> tuple[str, str]:
    """'2026-11-09T10:30' o '2026-11-09 10:30' o '2026-11-09' -> ('2026-11-09', '10:30')."""
    if not s:
        return "", ""
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:[T ](\d{1,2}):(\d{2}))?", s.strip())
    if not m:
        raise GestendoError(f"{campo}: valore non valido '{s}', usare AAAA-MM-GG oppure AAAA-MM-GGTHH:MM.")
    giorno = date.fromisoformat(m.group(1)).isoformat()
    ora = f"{int(m.group(2)):02d}:{m.group(3)}" if m.group(2) else "00:00"
    return giorno, ora


# --- stato salvato per aggiornamenti_interventi ----------------------------

def _firma(r: dict) -> dict:
    return {"situazione": r.get("situazione"), "inizio": r.get("inizio"), "fine": r.get("fine"),
            "tecnici": r.get("tecnici")}


def _load_state() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}
    return data.get(os.environ.get("GESTENDO_USERNAME", ""), {})


def _save_state(snap: dict) -> None:
    try:
        data = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    except (OSError, ValueError):
        data = {}
    data[os.environ.get("GESTENDO_USERNAME", "")] = snap
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    tmp.replace(STATE_FILE)


# ---------------------------------------------------------------------------
# Strumenti di consultazione
# ---------------------------------------------------------------------------

@mcp.tool(annotations=READ_ONLY)
async def elenco_condomini(
    cerca: Annotated[str | None, Field(description="Filtro su nome o indirizzo (es. 'Pirandello').")] = None,
) -> dict:
    """Condomini (clienti) per cui si possono segnalare interventi: id, nome, indirizzo."""
    try:
        lista = await client().condomini()
    except Exception as e:
        raise _err(e) from e
    if cerca:
        q = P.normalize_name(cerca).split()
        lista = [c for c in lista if all(t in P.normalize_name(c["nome"] + " " + c["indirizzo"]) for t in q)]
    return {"condomini": [{**c, "nome": _nome_breve(c["nome"])} for c in lista]}


@mcp.tool(annotations=READ_ONLY)
async def elenco_tecnici() -> dict:
    """Tecnici/operatori assegnabili a un intervento e quello proposto di default."""
    try:
        return await client().tecnici()
    except Exception as e:
        raise _err(e) from e


@mcp.tool(annotations=READ_ONLY)
async def cerca_interventi(
    condominio: Annotated[str | None, Field(description="Nome (anche parziale) o id del condominio.")] = None,
    situazione: Annotated[list[str] | None, Field(
        description="Situazioni da includere: nomi (anche parziali, es. 'preventivo'), id, "
                    "oppure i gruppi 'aperti' e 'chiusi'.")] = None,
    testo: Annotated[str | None, Field(description="Testo da cercare nella descrizione e nei campi aggiuntivi.")] = None,
    tecnico: Annotated[str | None, Field(description="Nome o id del tecnico assegnato.")] = None,
    inseriti_dal: Annotated[str | None, Field(description="Data inserimento minima, AAAA-MM-GG.")] = None,
    inseriti_al: Annotated[str | None, Field(description="Data inserimento massima, AAAA-MM-GG.")] = None,
    ordinamento: Annotated[str, Field(
        description="'numero' (più recenti prima), 'modifica' (ultimi modificati), 'inserimento', 'inizio'.")] = "numero",
    pagina: Annotated[int, Field(description="Pagina, da 0. Ogni pagina ha 30 interventi.", ge=0)] = 0,
    completo: Annotated[bool, Field(
        description="false (default): solo i campi essenziali. true: anche indirizzo, tecnici, "
                    "categoria, criticità, amministratore, referente, date.")] = False,
) -> dict:
    """Ricerca interventi. Restituisce 30 risultati per pagina, dal più recente."""
    c = client()
    try:
        w = Where()
        cond = None
        if condominio:
            cond = await c.resolve_condominio(condominio)
            w.eq_int("prestazioni.cliente", cond["id"])
        if situazione:
            ids_sit = c.resolve_situazioni(situazione)
            w.parts.append("(" + " OR ".join(f"prestazioni.situazione='{int(s)}'" for s in ids_sit) + ")")
        if testo:
            w.like(["prestazioni.descrizione", "prestazioni.libero1", "prestazioni.libero2",
                    "prestazioni.libero3", "prestazioni.libero4"], testo)
        if tecnico:
            w.tecnico((await c.resolve_tecnico(tecnico))["id"])
        w.date_range("prestazioni.datainserimento",
                     _parse_date(inseriti_dal, "inseriti_dal"), _parse_date(inseriti_al, "inseriti_al"))
        res = await c.lista(w, ordinamento=ordinamento, pagina=pagina)
    except Exception as e:
        raise _err(e) from e
    righe = [(_completo(r) if completo else _breve(r, con_condominio=cond is None)) for r in res["righe"]]
    out: dict = {"pagina": res["pagina"], "pagine": res["pagine"], "interventi": righe}
    if cond:
        out["condominio"] = _nome_breve(cond["nome"])
    return out


@mcp.tool(annotations=READ_ONLY)
async def stato_interventi(
    interventi: Annotated[list[str], Field(
        description="Interventi da controllare: numero (es. '887/2026') oppure id interno (es. '7171').",
        min_length=1, max_length=200)],
) -> dict:
    """Stato attuale di uno o più interventi, con il minimo di dati: numero, situazione,
    appuntamento (inizio/fine) e se è chiuso. Usa una sola richiesta ogni 30 interventi."""
    try:
        righe = await client().per_riferimento(interventi)
    except Exception as e:
        raise _err(e) from e
    chiuse = {P.SITUAZIONI_DEFAULT[k] for k in P.SITUAZIONI_CHIUSE}
    out = []
    for r in righe:
        x = {"id": r["id"], "numero": r.get("numero"), "situazione": r.get("situazione"),
             "chiuso": r.get("situazione") in chiuse}
        for k in ("inizio", "fine"):
            if r.get(k):
                x[k] = r[k]
        out.append(x)
    trovati = {str(x["id"]) for x in out} | {x["numero"] for x in out}
    mancanti = [str(i) for i in interventi if str(i).replace(" ", "") not in trovati]
    res: dict = {"interventi": out}
    if mancanti:
        res["non_trovati"] = mancanti
    return res


@mcp.tool(annotations=READ_ONLY)
async def aggiornamenti_interventi(
    pagine: Annotated[int, Field(
        description="Quante pagine (30 interventi l'una) degli ultimi modificati controllare.", ge=1, le=10)] = 1,
) -> dict:
    """Novità dall'ultimo controllo: interventi nuovi e interventi con situazione, appuntamento o
    tecnici cambiati. Restituisce SOLO le differenze. La prima chiamata memorizza lo stato attuale
    di tutti gli interventi e non riporta novità."""
    c = client()
    snap = _load_state()
    primo = not snap
    try:
        righe: list[dict] = []
        p, tot = 0, (99 if primo else pagine)
        while p < tot:
            res = await c.lista(Where(), ordinamento="modifica", pagina=p)
            righe += res["righe"]
            p += 1
            if p >= res["pagine"]:
                break
    except Exception as e:
        raise _err(e) from e

    nuovi, cambiati = [], []
    for r in righe:
        key, cur = str(r["id"]), _firma(r)
        old = snap.get(key)
        if old is None:
            if not primo:
                nuovi.append(_breve(r))
        elif old != cur:
            diff = {k: {"prima": old.get(k), "ora": v} for k, v in cur.items() if old.get(k) != v}
            cambiati.append({**_breve(r), "modifiche": diff})
        snap[key] = cur
    try:
        _save_state(snap)
    except OSError as e:
        log.warning("impossibile salvare lo stato in %s: %s", STATE_FILE, e)
    if primo:
        return {"primo_controllo": True, "interventi_memorizzati": len(righe),
                "nota": "Stato iniziale salvato: dalle prossime chiamate si vedranno solo le novità."}
    return {"controllati": len(righe), "nuovi": nuovi, "cambiati": cambiati}


@mcp.tool(annotations=READ_ONLY)
async def dettaglio_intervento(
    intervento: Annotated[str, Field(description="Numero (es. '887/2026') oppure id interno.")],
    includi_relazione: Annotated[bool, Field(
        description="Aggiunge la relazione tecnica (testo delle lavorazioni, può essere lungo).")] = False,
    includi_allegati: Annotated[bool, Field(description="Aggiunge i nomi dei file allegati (foto, video).")] = False,
) -> dict:
    """Tutti i dati di un intervento: descrizione completa, note, situazione, appuntamento,
    campi aggiuntivi. Relazione tecnica e allegati solo se richiesti."""
    c = client()
    try:
        s = str(intervento).strip()
        if s.isdigit():
            iid = int(s)
        else:
            righe = await c.per_riferimento([s])
            if not righe:
                raise GestendoError(f"Intervento {s} non trovato.")
            iid = righe[0]["id"]
        d = await c.dettaglio(iid)
    except Exception as e:
        raise _err(e) from e
    d["condominio"] = _nome_breve(d.get("condominio"))
    d.pop("id_situazione", None)
    if not includi_relazione:
        if d.pop("relazione", None):
            d["relazione_presente"] = True
    if not includi_allegati:
        n = len(d.pop("allegati", []) or [])
        if n:
            d["numero_allegati"] = n
    return d


# ---------------------------------------------------------------------------
# Creazione
# ---------------------------------------------------------------------------

async def crea_intervento(
    condominio: Annotated[str, Field(description="Nome (anche parziale) o id del condominio.")],
    descrizione: Annotated[str, Field(
        description="Descrizione del guasto: cosa, dove (scala, piano, interno), da quando. Diventa il "
                    "titolo dell'intervento.", min_length=5, max_length=4000)],
    categoria: Annotated[str | None, Field(
        description="Tipo di lavoro, es. IDRAULICO, ELETTRICO, FABBRILE, EDILE.")] = None,
    criticita: Annotated[str | None, Field(description="BASSA, MEDIA o ALTA.")] = None,
    referente: Annotated[str | None, Field(
        description="Persona da contattare sul posto, con telefono (es. 'Rossi Mario, int. 5, 333...').")] = None,
    amministratore: Annotated[str | None, Field(
        description="Campo AMMINISTRATORE. Se omesso: GESTENDO_AMMINISTRATORE.")] = None,
    tecnico: Annotated[str | None, Field(
        description="Nome o id del tecnico assegnato. Se omesso: quello proposto da Gestendo.")] = None,
    inizio: Annotated[str | None, Field(
        description="Appuntamento, AAAA-MM-GG oppure AAAA-MM-GGTHH:MM. Di solito omesso: lo fissa la ditta.")] = None,
    fine: Annotated[str | None, Field(description="Fine prevista, stesso formato di inizio.")] = None,
    anteprima: Annotated[bool, Field(
        description="true: mostra cosa verrebbe inviato, senza creare nulla.")] = False,
    forza: Annotated[bool, Field(
        description="true: crea anche se esiste già un intervento aperto molto simile.")] = False,
) -> dict:
    """Segnala un guasto creando un Intervento in Gestendo (situazione APERTO/IN LAVORAZ.).
    Prima di creare controlla che non esista già un intervento aperto con la stessa descrizione
    sullo stesso condominio negli ultimi 30 giorni. Restituisce id e numero (es. 888/2026)."""
    c = client()
    try:
        cond = await c.resolve_condominio(condominio)
        tec = await c.resolve_tecnico(tecnico) if tecnico else None
        dal_d, dal_o = _parse_datetime(inizio, "inizio")
        al_d, al_o = _parse_datetime(fine, "fine")
        if dal_d and al_d and (al_d, al_o) < (dal_d, dal_o):
            raise GestendoError("La fine è precedente all'inizio.")
        descrizione = descrizione.strip()

        if not forza:
            oggi = datetime.now(TZ).date()
            w = (Where().eq_int("prestazioni.cliente", cond["id"])
                 .like(["prestazioni.descrizione"], descrizione[:80])
                 .date_range("prestazioni.datainserimento", date.fromordinal(oggi.toordinal() - 30), None))
            simili = [r for r in (await c.lista(w))["righe"]
                      if r.get("situazione") not in {P.SITUAZIONI_DEFAULT[k] for k in P.SITUAZIONI_CHIUSE}]
            if simili:
                return {"creato": False, "possibile_duplicato": [_breve(r, False) for r in simili[:5]],
                        "nota": "Esiste già un intervento aperto simile. Per crearlo comunque: forza=true."}

        fields = P.parse_form(await c.form_nuovo(cond["id"]))
        f = dict(fields)
        if "descrizione" not in f or "cliente" not in f:
            raise GestendoError("Il form 'Nuovo intervento' di Gestendo è cambiato: creazione interrotta.")
        now = datetime.now(TZ)
        f.update({
            "cliente": str(cond["id"]),
            "descrizione": descrizione,
            "datainserimento_data": now.date().isoformat(),
            "datainserimento_orario": now.strftime("%H:%M"),
            "dal_data": dal_d, "dal_orario": dal_o if dal_d else "",
            "al_data": al_d, "al_orario": al_o if al_d else "",
            "libero5": now.strftime("%d/%m/%Y"),  # DATA APERTURA
        })
        if categoria:
            f["libero1"] = categoria.strip().upper()
        if criticita:
            f["libero2"] = criticita.strip().upper()
        if amministratore or AMMINISTRATORE_DEFAULT:
            f["libero3"] = (amministratore or AMMINISTRATORE_DEFAULT).strip()
        if referente:
            f["libero4"] = referente.strip()
        if tec:
            f["dipendente"] = str(tec["id"])
        payload = [(k, f[k]) for k, _ in fields]

        riepilogo = {
            "condominio": _nome_breve(cond["nome"]), "id_condominio": cond["id"],
            "descrizione": descrizione,
            **{P.CAMPI_LIBERI[k]: f[k] for k in ("libero1", "libero2", "libero3", "libero4", "libero5") if f.get(k)},
            "id_tecnico": f.get("dipendente") or None,
            "inizio": f"{dal_d}T{dal_o}" if dal_d else None,
            "fine": f"{al_d}T{al_o}" if al_d else None,
        }
        riepilogo = {k: v for k, v in riepilogo.items() if v}
        if anteprima:
            return {"creato": False, "anteprima": riepilogo}

        new_id, avviso = await c.crea(payload)
        righe = await c.per_riferimento([str(new_id)])
    except Exception as e:
        raise _err(e) from e

    out: dict = {"creato": True, "id": new_id, **riepilogo}
    if righe:
        r = righe[0]
        out["numero"] = r.get("numero")
        out["situazione"] = r.get("situazione")
        snap = _load_state()
        if snap:
            snap[str(new_id)] = _firma(r)
            try:
                _save_state(snap)
            except OSError:
                pass
    if avviso:
        out["avviso_gestendo"] = avviso
    return out


if not SOLA_LETTURA:
    mcp.tool(annotations=WRITE)(crea_intervento)


def main() -> None:
    logging.basicConfig(level=os.environ.get("GESTENDO_LOG_LEVEL", "WARNING"), stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    transport = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("GESTENDO_TRANSPORT", "stdio")).lower()
    if transport in ("http", "streamable-http"):
        mcp.run(
            "streamable-http",
            host=os.environ.get("GESTENDO_HOST", "127.0.0.1"),
            port=int(os.environ.get("GESTENDO_PORT", "8766")),
        )
    else:
        mcp.run("stdio")


if __name__ == "__main__":
    main()
