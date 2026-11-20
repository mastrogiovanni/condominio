"""Server MCP per il portale condomini CedHouse Suite dello studio dell'amministratore.

Espone in SOLA LETTURA: rate e versamenti, situazione contabile, documenti (circolari,
verbali, detrazioni fiscali, regolamento...), fatture, spese, estratto conto e movimenti
bancari del condominio.

Configurazione (variabili d'ambiente o file .env nella cartella mcp/):
  CEDHOUSE_USERNAME / CEDHOUSE_PASSWORD   login automatico (consigliato)
  CEDHOUSE_PHPSESSID                      in alternativa: cookie di una sessione già aperta
  CEDHOUSE_CONDOMINIO                     condominio predefinito (nome o id)
  CEDHOUSE_SOGGETTO                       limita i dati personali a un solo condomino
  CEDHOUSE_SOLO_DATI_PERSONALI            true = nasconde gli strumenti con dati di tutti
  CEDHOUSE_DOWNLOAD_DIR                   dove salvare i file scaricati (se manca CONDOMINIO_DOCUMENTS_DIR)

Documenti scaricati (documents.py): archivio in Redis e conversione in Markdown con il modello.
  REDIS_URL                               es. redis://redis:6379/0 (vuota: nessun archivio)
  CONDOMINIO_DOCUMENTS_DIR                volume dei file, uno per UUID (<uuid>.pdf, <uuid>.md)
  OPENROUTER_API_KEY                      chiave per la conversione in Markdown
  CONDOMINIO_CONVERSION_MODEL             modello OpenRouter (default google/gemini-3.1-flash-lite)
  CONDOMINIO_CHAT_ID                      chat che ha chiesto il documento (salvata in Redis)
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import sys
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Any

import mcp_types as mt
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from . import openbao_env as _openbao
from . import parsers as P
from .documents import Documento, DocumentStore
from .client import DEFAULT_BASE_URL, CedHouseClient, CedHouseError

log = logging.getLogger("cedhouse_mcp")

# ---------------------------------------------------------------------------
# Configurazione
# ---------------------------------------------------------------------------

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


CONDOMINIO_DEFAULT = os.environ.get("CEDHOUSE_CONDOMINIO") or None
SOGGETTO_BLOCCATO = os.environ.get("CEDHOUSE_SOGGETTO") or None
SOLO_PERSONALI = _flag("CEDHOUSE_SOLO_DATI_PERSONALI", default=bool(SOGGETTO_BLOCCATO))
DOWNLOAD_DIR = Path(
    os.environ.get("CEDHOUSE_DOWNLOAD_DIR") or Path.home() / ".cache" / "cedhouse-mcp" / "downloads"
)
MAX_TEXT = 15_000

READ_ONLY = mt.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)

_client: CedHouseClient | None = None


def client() -> CedHouseClient:
    global _client
    if _client is None:
        try:
            _client = CedHouseClient(
                session_id=os.environ.get("CEDHOUSE_PHPSESSID") or None,
                username=os.environ.get("CEDHOUSE_USERNAME") or None,
                password=os.environ.get("CEDHOUSE_PASSWORD") or None,
                base_url=os.environ.get("CEDHOUSE_BASE_URL") or DEFAULT_BASE_URL,
            )
        except CedHouseError as e:
            raise ToolError(str(e)) from e
    return _client


@asynccontextmanager
async def lifespan(_app):
    try:
        yield {}
    finally:
        if _client is not None:
            await _client.aclose()


INSTRUCTIONS = """\
Accesso in sola lettura al portale condomini CedHouse Suite dello studio dell'amministratore.
Guida rapida alle domande tipiche:
- "Quali rate devo pagare?"            -> rate_da_pagare
- "Quali versamenti vi risultano?"     -> versamenti
- "Mi può spedire l'ultima detrazione fiscale?" -> ultima_detrazione_fiscale (scarica il PDF)
- "Cosa dice il regolamento su ...?"   -> regolamento_condominio (con parametro cerca)
- Circolari, verbali, convocazioni     -> cerca_documenti / elenca_documenti, poi scarica_documento
- Bilanci e spese                      -> spese_gestione, preventivo_consuntivo, elenco_fatture
- "A che IBAN devo pagare?"           -> rate_da_pagare / info_portale (conti_per_il_pagamento)
Per spiegare come pagare (risposta o bozza di e-mail) indicare SEMPRE sia l'intestazione del conto
sia l'IBAN, copiati esattamente: per fare un bonifico servono entrambi.
Gli importi sono in euro. Le date sono in formato ISO (AAAA-MM-GG).
Se l'utenza ha più condomini, indicare il parametro `condominio` (vedi info_portale).
"""
if SOGGETTO_BLOCCATO:
    INSTRUCTIONS += (
        f"\nQuesto server è limitato ai dati personali di: {SOGGETTO_BLOCCATO}. "
        "Non è possibile consultare dati di altri condomini.\n"
    )

mcp = MCPServer("cedhouse", instructions=INSTRUCTIONS, lifespan=lifespan)

CondominioArg = Annotated[
    str | None,
    Field(description="Nome o id del condominio (es. 'Piazza Del Fante 10'). Se omesso: quello predefinito."),
]
SoggettoArg = Annotated[
    str | None,
    Field(
        description=(
            "Nome (anche parziale, es. 'Rossi Mario') o id del condomino. Se omesso si usano le rate "
            "personali dell'utente collegato al portale."
        )
    ),
]


# ---------------------------------------------------------------------------
# Utilità comuni
# ---------------------------------------------------------------------------

def _err(e: Exception) -> ToolError:
    return ToolError(str(e)) if isinstance(e, CedHouseError) else ToolError(f"Errore imprevisto: {e}")


def _cond(condominio: str | None) -> str | None:
    """Condominio da usare. In modalità condomino (CEDHOUSE_SOGGETTO) è fisso: lo stesso nome
    potrebbe corrispondere a un'altra persona in un altro condominio."""
    if SOGGETTO_BLOCCATO:
        return CONDOMINIO_DEFAULT
    return condominio or CONDOMINIO_DEFAULT


def _soggetto_effettivo(soggetto: str | None) -> str | None:
    if SOGGETTO_BLOCCATO:
        if soggetto and P.normalize_name(soggetto) not in P.normalize_name(SOGGETTO_BLOCCATO) and soggetto != SOGGETTO_BLOCCATO:
            raise ToolError("Questo server può consultare solo i dati personali del condomino configurato.")
        return SOGGETTO_BLOCCATO
    return soggetto


def _name_matches(query: str, name: str | None) -> bool:
    if not name:
        return False
    q, n = P.normalize_name(query).split(), P.normalize_name(name)
    return bool(q) and all(t in n for t in q)


def _visibile(doc: dict) -> bool:
    """In modalità 'dati personali' i documenti personali di altri non vengono mostrati."""
    if not SOLO_PERSONALI or doc.get("tipo", "").lower() != "personale":
        return True
    return bool(SOGGETTO_BLOCCATO) and _name_matches(SOGGETTO_BLOCCATO, doc.get("destinatario"))


def _group_docs(docs: list[dict], max_testo: int = 400) -> list[dict]:
    """Le circolari vengono inviate una per destinatario: si raggruppano per (data, titolo)."""
    groups: dict[tuple, dict] = {}
    for d in docs:
        key = (d["cartella"], d["data"], d["titolo"])
        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "cartella": d["cartella"],
                "data": d["data"],
                "titolo": d["titolo"],
                "tipo": d["tipo"],
                "allegati": d["allegati"],
                "testo": (d["testo"] or "")[:max_testo],
                "destinatari": [],
            }
        if d.get("destinatario"):
            g["destinatari"].append(d["destinatario"])
    out = list(groups.values())
    for g in out:
        g["numero_destinatari"] = len(g["destinatari"])
        if len(g["destinatari"]) > 5:
            g["destinatari"] = g["destinatari"][:5] + ["..."]
    return sorted(out, key=lambda x: x["data"] or "", reverse=True)


async def _all_docs(c: CedHouseClient, cartella: str | None = None) -> list[dict]:
    tree = await c.doc_tree()
    if cartella:
        sel = [f for f in tree if _name_matches(cartella, f["nome"]) or f["id"].lower() == cartella.lower()]
        if not sel:
            raise CedHouseError(
                f"Cartella '{cartella}' non trovata. Disponibili: "
                + ", ".join(f["nome"] for f in tree if not f.get("padre"))
            )
        tree = P.folder_with_descendants(tree, sel)
    docs = []
    for f in tree:
        docs.extend(await c.doc_folder(f))
    return [d for d in docs if _visibile(d)]


# --- Archivio dei documenti scaricati (documents.py: Redis + volume + Markdown) -------------

RICHIEDENTE = SOGGETTO_BLOCCATO or "Amministratore"
CHAT_ID = os.environ.get("CONDOMINIO_CHAT_ID", "")
_store: DocumentStore | None = None


def store() -> DocumentStore:
    global _store
    if _store is None:
        _store = DocumentStore.from_env(DOWNLOAD_DIR)
    return _store


async def _documento_allegato(att_id: str, nome: str, ext: str | None, condominio: str | None,
                              cond_nome: str, richiesto_da: str) -> Documento:
    """Allegato dell'archivio del portale, passando dall'archivio dei documenti scaricati.
    Chi chiama deve aver già verificato che il documento sia consultabile."""
    c = client()

    async def fetch():
        async with c.lock:
            await c.use_condominio(_cond(condominio))
            data, mime = await c.download_attachment(att_id, nome, ext or (Path(nome).suffix or ".pdf"))
        return data, mime, nome

    return await store().get(
        identita={"portale": "cedhouse", "id_allegato": att_id.lower()},
        sorgente={"metodo": "scarica_documento",
                  "parametri": {"id_allegato": att_id, "nome": nome, "condominio": cond_nome},
                  "richiesto_da": richiesto_da},
        fetch=fetch, richiedente=RICHIEDENTE, chat_id=CHAT_ID,
    )


def _describe(doc: Documento, estrai_testo: bool, max_caratteri: int, allega_file: bool) -> list[mt.TextContent | mt.EmbeddedResource]:
    info: dict[str, Any] = {"file": doc.file_originale, **doc.info()}
    if estrai_testo:
        info["testo"] = doc.markdown[:max_caratteri] or None
        info["troncato"] = len(doc.markdown) > max_caratteri
        if not doc.markdown:
            info["nota"] = ("Non è stato possibile ricavare il testo del documento: "
                            "suggerire di aprirlo dal portale o di chiederlo all'amministratore.")
    blocks: list[mt.TextContent | mt.EmbeddedResource] = [
        mt.TextContent(type="text", text=json.dumps(info, ensure_ascii=False, indent=1))
    ]
    if allega_file:
        path = Path(doc.file_originale)
        blocks.append(
            mt.EmbeddedResource(
                type="resource",
                resource=mt.BlobResourceContents(
                    uri=path.as_uri(), mime_type=doc.mime, blob=base64.b64encode(path.read_bytes()).decode()
                ),
            )
        )
    return blocks


# ---------------------------------------------------------------------------
# Strumenti: informazioni generali
# ---------------------------------------------------------------------------

@mcp.tool(annotations=READ_ONLY)
async def info_portale(condominio: CondominioArg = None) -> dict:
    """Utente collegato, condomini disponibili, condominio selezionato, codice fiscale e conto
    condominiale (utile per "a che IBAN devo pagare?"). `conti_per_il_pagamento` riporta IBAN e
    intestazione del conto: per indicare come pagare (in chat o in una e-mail) riportali sempre entrambi.
    Il campo `intestazione` è il destinatario della dashboard (l'utente), non l'intestatario del conto."""
    c = client()
    try:
        async with c.lock:
            await c.use_condominio(_cond(condominio))
            w = await c.welcome(refresh=True)
    except Exception as e:
        raise _err(e) from e
    w = dict(w)
    sel = w.get("condominio_selezionato")
    nome = sel["nome"] if sel else ""
    # Per un bonifico servono IBAN e intestatario insieme: si restituiscono in coppia.
    w["conti_per_il_pagamento"] = [
        {"intestazione_conto": P.intestazione_condominio(nome), "iban": iban} for iban in w["iban"]
    ]
    w["modalita"] = (
        f"solo dati personali di {SOGGETTO_BLOCCATO}" if SOGGETTO_BLOCCATO
        else "solo dati personali" if SOLO_PERSONALI else "completa"
    )
    return w


@mcp.tool(annotations=READ_ONLY)
async def elenca_gestioni(condominio: CondominioArg = None) -> dict:
    """Gestioni contabili del condominio (es. 'Ordinaria 2026', 'Riscaldamento 26/27', lavori
    straordinari), dalla più recente. Il nome si usa come parametro `gestione` negli altri strumenti."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            g = await c.gestioni()
    except Exception as e:
        raise _err(e) from e
    return {"condominio": cond["nome"], "gestioni": [{"id": x["id"], "nome": x["nome"]} for x in g]}


# ---------------------------------------------------------------------------
# Strumenti: rate e versamenti
# ---------------------------------------------------------------------------

async def _load_rate(c: CedHouseClient, soggetto: str | None, solo_scadute: bool) -> tuple[dict, dict | None]:
    sogg = None
    await c.set_solo_scadute(solo_scadute)
    try:
        if soggetto:
            sogg = await c.resolve_soggetto(soggetto)
            await c.set_soggetto(sogg["id"])
            markup = await c.get("controllers/rateAltriSog.php")
        else:
            markup = await c.get("controllers/ratePers2.php")
    finally:
        if solo_scadute:
            await c.set_solo_scadute(False)
    parsed = P.parse_rate(markup)
    if sogg and not parsed.get("soggetto"):
        parsed["soggetto"] = sogg["nome"]
    return parsed, sogg


@mcp.tool(annotations=READ_ONLY)
async def rate_da_pagare(
    soggetto: SoggettoArg = None,
    condominio: CondominioArg = None,
    includi_dettaglio: Annotated[bool, Field(description="Includere tutte le rate per gestione (anche saldate)")] = False,
) -> dict:
    """Risponde a "Quali rate devo pagare?": rate scadute non pagate, prossime rate in scadenza,
    totale da pagare e conto su cui versare. `conti_per_il_pagamento` riporta per ogni conto
    intestazione_conto e IBAN: quando si spiega come pagare (in chat o in una e-mail) vanno indicati
    sempre entrambi, perché per il bonifico servono tutti e due. Con includi_dettaglio=true
    restituisce anche lo storico completo delle rate per gestione con importo, versato, residuo e stato."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            parsed, _ = await _load_rate(c, _soggetto_effettivo(soggetto), solo_scadute=False)
    except ToolError:
        raise
    except Exception as e:
        raise _err(e) from e
    out: dict[str, Any] = {
        "condominio": cond["nome"],
        "soggetto": parsed.get("soggetto") or "utente collegato",
        "data_riferimento": date.today().isoformat(),
    }
    if parsed["vuoto"]:
        out["messaggio"] = "Nessuna rata da mostrare per questo soggetto/condominio." + (
            "" if soggetto or SOGGETTO_BLOCCATO else
            " L'utenza collegata non ha rate personali: indicare il parametro `soggetto`."
        )
        return out
    out.update(P.summarize_rate(parsed))
    conti: dict[str, dict] = {}
    for g in parsed["gestioni"]:
        if not g["conto"]:
            continue
        conto = P.parse_conto(g["conto"], cond["nome"]) or {
            "intestazione_conto": P.intestazione_condominio(cond["nome"]),
            "iban": None,  # IBAN non riconosciuto: resta la descrizione originale
            "banca": None,
            "descrizione": g["conto"],
        }
        key = conto["iban"] or conto["descrizione"]
        conti.setdefault(key, {**conto, "gestioni": []})["gestioni"].append(g["gestione"])
    out["conti_per_il_pagamento"] = sorted(conti.values(), key=lambda c: c["iban"] or c["descrizione"])
    if includi_dettaglio:
        out["gestioni"] = [
            {**g, "rate": [{k: v for k, v in r.items() if k != "versamenti"} for r in g["rate"]]}
            for g in parsed["gestioni"]
        ]
    return out


@mcp.tool(annotations=READ_ONLY)
async def versamenti(
    soggetto: SoggettoArg = None,
    condominio: CondominioArg = None,
    dal: Annotated[str | None, Field(description="Data iniziale AAAA-MM-GG (opzionale)")] = None,
    al: Annotated[str | None, Field(description="Data finale AAAA-MM-GG (opzionale)")] = None,
) -> dict:
    """Risponde a "Quali versamenti vi risultano?": elenco dei pagamenti registrati
    dall'amministrazione (data, importo, versante) con la ripartizione sulle rate a cui sono
    stati imputati, dal più recente."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            parsed, _ = await _load_rate(c, _soggetto_effettivo(soggetto), solo_scadute=False)
    except ToolError:
        raise
    except Exception as e:
        raise _err(e) from e
    vers = P.collect_payments(parsed)
    if dal:
        vers = [v for v in vers if (v["data"] or "") >= dal]
    if al:
        vers = [v for v in vers if (v["data"] or "") <= al]
    return {
        "condominio": cond["nome"],
        "soggetto": parsed.get("soggetto") or "utente collegato",
        "numero_versamenti": len(vers),
        "totale_versato": round(sum(v["importo"] for v in vers), 2),
        "versamenti": vers,
        "nota": "I versamenti sono ricostruiti dalle imputazioni sulle rate presenti nel portale.",
    }


@mcp.tool(annotations=READ_ONLY)
async def estratto_rate_pdf(
    soggetto: SoggettoArg = None,
    condominio: CondominioArg = None,
    allega_file: Annotated[bool, Field(description="Restituire anche il PDF come risorsa incorporata")] = False,
) -> list[mt.TextContent | mt.EmbeddedResource]:
    """Scarica il PDF ufficiale "riepilogo scadenza rate" generato dal portale (lettera
    intestata con rate, versato e residuo), da inviare al condomino."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            sogg_q = _soggetto_effettivo(soggetto)
            sogg = await c.resolve_soggetto(sogg_q) if sogg_q else None
    except ToolError:
        raise
    except Exception as e:
        raise _err(e) from e
    nome = f"Riepilogo rate {sogg['nome'] if sogg else 'personali'} - {cond['nome']}.pdf"

    async def fetch():
        async with c.lock:
            await c.use_condominio(_cond(condominio))
            if sogg:
                await c.set_soggetto(sogg["id"])
                await c.get("controllers/rateAltriSog.php")
                return await c.print_pdf("o"), "application/pdf", nome
            await c.get("controllers/ratePers2.php")
            return await c.print_pdf("p"), "application/pdf", nome

    oggi = date.today().isoformat()  # il riepilogo cambia nel tempo: uno al giorno
    try:
        doc = await store().get(
            identita={"portale": "cedhouse", "estratto_rate": sogg["id"] if sogg else "personali",
                      "condominio": cond["nome"], "data": oggi},
            sorgente={"metodo": "estratto_rate_pdf",
                      "parametri": {"soggetto": sogg["nome"] if sogg else None, "condominio": cond["nome"]},
                      "data": oggi},
            fetch=fetch, richiedente=RICHIEDENTE, chat_id=CHAT_ID,
        )
    except Exception as e:
        raise _err(e) from e
    return _describe(doc, False, 0, allega_file)


# ---------------------------------------------------------------------------
# Strumenti: documenti
# ---------------------------------------------------------------------------

@mcp.tool(annotations=READ_ONLY)
async def elenca_cartelle_documenti(condominio: CondominioArg = None) -> dict:
    """Cartelle dell'archivio documenti del condominio (es. Circolari, Convocazioni e Verbali
    Assemblea, Detrazioni, Regolamento di Condominio, Assicurazione, C.U.) con il numero di documenti.
    Le sottocartelle hanno `padre` (id della cartella madre) e `livello` > 0: elenca_documenti e
    cerca_documenti su una cartella includono anche le sue sottocartelle."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            tree = await c.doc_tree()
    except Exception as e:
        raise _err(e) from e
    return {"condominio": cond["nome"], "cartelle": tree}


@mcp.tool(annotations=READ_ONLY)
async def elenca_documenti(
    cartella: Annotated[str, Field(description="Nome (anche parziale) o id della cartella, es. 'Circolari', 'Verbali'")],
    condominio: CondominioArg = None,
    destinatario: Annotated[str | None, Field(description="Solo documenti personali di questo condomino")] = None,
    dal: Annotated[str | None, Field(description="Data minima AAAA-MM-GG")] = None,
    limite: Annotated[int, Field(ge=1, le=200)] = 30,
) -> dict:
    """Documenti di una cartella, dal più recente, con id degli allegati da passare a
    scarica_documento. Gli invii identici a più condomini sono raggruppati."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            docs = await _all_docs(c, cartella)
    except Exception as e:
        raise _err(e) from e
    dest = _soggetto_effettivo(destinatario) if (destinatario or SOGGETTO_BLOCCATO) else None
    if dest:
        docs = [d for d in docs if d["tipo"].lower() != "personale" or _name_matches(dest, d["destinatario"])]
    if dal:
        docs = [d for d in docs if (d["data"] or "") >= dal]
    grouped = _group_docs(docs)
    return {"condominio": cond["nome"], "totale": len(grouped), "documenti": grouped[:limite]}


@mcp.tool(annotations=READ_ONLY)
async def cerca_documenti(
    testo: Annotated[str, Field(description="Parole da cercare in titolo, nome allegato e testo del messaggio")],
    condominio: CondominioArg = None,
    cartella: Annotated[str | None, Field(description="Limita la ricerca a una cartella")] = None,
    destinatario: Annotated[str | None, Field(description="Solo documenti personali di questo condomino")] = None,
    limite: Annotated[int, Field(ge=1, le=100)] = 20,
) -> dict:
    """Ricerca nell'archivio documenti (circolari, verbali, convocazioni, comunicazioni...).
    Tutte le parole devono comparire; ordinati dal più recente. Nota: cerca nei metadati e nel
    testo del messaggio di invio, non dentro i PDF (per quello usare scarica_documento)."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            docs = await _all_docs(c, cartella)
    except Exception as e:
        raise _err(e) from e
    dest = _soggetto_effettivo(destinatario) if (destinatario or SOGGETTO_BLOCCATO) else None
    if dest:
        docs = [d for d in docs if d["tipo"].lower() != "personale" or _name_matches(dest, d["destinatario"])]
    terms = P.normalize_name(testo).split()

    def hay(d):
        return P.normalize_name(
            " ".join([d["titolo"] or "", d["cartella"] or "", d["testo"] or ""] + [a["nome"] for a in d["allegati"]])
        )

    hits = [d for d in docs if all(t in hay(d) for t in terms)]
    grouped = _group_docs(hits)
    return {"condominio": cond["nome"], "query": testo, "totale": len(grouped), "documenti": grouped[:limite]}


@mcp.tool(annotations=READ_ONLY)
async def scarica_documento(
    id_allegato: Annotated[str, Field(description="Id dell'allegato (campo allegati[].id)")],
    nome: Annotated[str | None, Field(description="Nome del file (campo allegati[].nome)")] = None,
    condominio: CondominioArg = None,
    estrai_testo: Annotated[bool, Field(description="Estrarre il testo del PDF")] = True,
    max_caratteri: Annotated[int, Field(ge=0, le=100_000)] = MAX_TEXT,
    allega_file: Annotated[bool, Field(description="Restituire anche il file come risorsa incorporata")] = False,
) -> list[mt.TextContent | mt.EmbeddedResource]:
    """Scarica un allegato dall'archivio documenti e ne restituisce il testo in Markdown (anche
    dei PDF scansionati). I documenti già scaricati vengono ripresi dall'archivio locale."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            doc = None
            if SOLO_PERSONALI or not nome:
                docs = await _all_docs(c)  # già filtrati per visibilità
                doc = next((d for d in docs for a in d["allegati"] if a["id"].lower() == id_allegato.lower()), None)
                if doc is None and SOLO_PERSONALI:
                    raise ToolError("Allegato non trovato tra i documenti consultabili.")
            att = next((a for a in (doc or {}).get("allegati", []) if a["id"].lower() == id_allegato.lower()), None)
            nome_file = nome or (att["nome"] if att else id_allegato)
            ext = (att["estensione"] if att else None) or (Path(nome_file).suffix or ".pdf")
    except ToolError:
        raise
    except Exception as e:
        raise _err(e) from e
    try:
        documento = await _documento_allegato(id_allegato, nome_file, ext, condominio, cond["nome"], "scarica_documento")
    except Exception as e:
        raise _err(e) from e
    return _describe(documento, estrai_testo, max_caratteri, allega_file)


@mcp.tool(annotations=READ_ONLY)
async def ultima_detrazione_fiscale(
    soggetto: Annotated[
        str | None,
        Field(description="Condomino destinatario della certificazione. Se omesso: l'ultima certificazione generale del condominio."),
    ] = None,
    condominio: CondominioArg = None,
    allega_file: Annotated[bool, Field(description="Restituire anche il PDF come risorsa incorporata")] = False,
) -> list[mt.TextContent | mt.EmbeddedResource]:
    """Risponde a "Mi può spedire l'ultima detrazione fiscale?": trova la certificazione per
    detrazioni fiscali più recente (cartella Detrazione/Detrazioni Fiscali) per il condomino,
    la scarica e restituisce il percorso del file da inviare."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            tree = await c.doc_tree()
            folders = P.folder_with_descendants(tree, [f for f in tree if "detraz" in P.normalize_name(f["nome"])])
            if not folders:
                raise CedHouseError("Nel condominio non c'è una cartella di detrazioni fiscali.")
            docs = []
            for f in folders:
                docs.extend(await c.doc_folder(f))
            docs = [d for d in docs if _visibile(d) and d["allegati"]]
            sogg = _soggetto_effettivo(soggetto)
            if sogg:
                personali = [d for d in docs if d["tipo"].lower() == "personale" and _name_matches(sogg, d["destinatario"])]
                if not personali:
                    # prova con il nome canonico del soggetto (anagrafica rate)
                    try:
                        s = await c.resolve_soggetto(sogg)
                        personali = [d for d in docs if d["tipo"].lower() == "personale" and _name_matches(s["nome"], d["destinatario"])]
                    except CedHouseError:
                        pass
                docs = personali
            else:
                docs = [d for d in docs if d["tipo"].lower() != "personale"] or docs
            if not docs:
                raise CedHouseError(
                    f"Nessuna certificazione per detrazioni fiscali trovata{' per ' + sogg if sogg else ''}."
                )
            docs.sort(key=lambda d: d["data"] or "", reverse=True)
            doc = docs[0]
            att = doc["allegati"][0]
    except ToolError:
        raise
    except Exception as e:
        raise _err(e) from e
    try:
        documento = await _documento_allegato(att["id"], att["nome"], att["estensione"], condominio, cond["nome"],
                                              "ultima_detrazione_fiscale")
    except Exception as e:
        raise _err(e) from e
    blocks = _describe(documento, True, 4000, allega_file)
    meta = json.loads(blocks[0].text)
    meta.update(
        {
            "condominio": cond["nome"],
            "data_documento": doc["data"],
            "titolo": doc["titolo"],
            "destinatario": doc.get("destinatario"),
            "altri_allegati": [{"id": a["id"], "nome": a["nome"]} for a in doc["allegati"][1:]],
        }
    )
    blocks[0] = mt.TextContent(type="text", text=json.dumps(meta, ensure_ascii=False, indent=1))
    return blocks


@mcp.tool(annotations=READ_ONLY)
async def regolamento_condominio(
    condominio: CondominioArg = None,
    cerca: Annotated[
        str | None, Field(description="Argomento da cercare nel regolamento (es. 'animali', 'rumori', 'parcheggio')")
    ] = None,
    max_caratteri: Annotated[int, Field(ge=1000, le=100_000)] = 30_000,
) -> dict:
    """Risponde a domande sul regolamento di condominio: scarica il regolamento dall'archivio
    (cartella 'Regolamento di Condominio' o documenti con 'regolamento' nel titolo), ne estrae
    il testo e, se indicato `cerca`, restituisce i passaggi pertinenti."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            tree = await c.doc_tree()
            folders = P.folder_with_descendants(tree, [f for f in tree if "regolament" in P.normalize_name(f["nome"])])
            docs: list[dict] = []
            for f in folders:
                docs.extend(await c.doc_folder(f))
            if not docs:
                for f in tree:
                    for d in await c.doc_folder(f):
                        names = " ".join([d["titolo"]] + [a["nome"] for a in d["allegati"]])
                        if "regolament" in P.normalize_name(names):
                            docs.append(d)
            docs = [d for d in docs if _visibile(d) and d["allegati"]]
            scelti = []
            seen = set()
            for d in sorted(docs, key=lambda x: x["data"] or "", reverse=True):
                for a in d["allegati"]:
                    if a["nome"] in seen or len(scelti) >= 3:
                        continue
                    seen.add(a["nome"])
                    scelti.append((d, a))
    except Exception as e:
        raise _err(e) from e
    try:
        files = [(d, a, await _documento_allegato(a["id"], a["nome"], a["estensione"], condominio, cond["nome"],
                                                  "regolamento_condominio"))
                 for d, a in scelti]
    except Exception as e:
        raise _err(e) from e
    if not files:
        return {
            "condominio": cond["nome"],
            "trovato": False,
            "messaggio": (
                "Nell'archivio del portale non risulta un regolamento di condominio per questo "
                "condominio. Provare cerca_documenti con 'regolamento' (es. verbali che lo citano) "
                "o chiedere all'amministratore."
            ),
            "cartelle_disponibili": [f["nome"] for f in tree],
        }
    risultati = []
    for d, a, documento in files:
        testo = documento.markdown
        item: dict[str, Any] = {
            "titolo": d["titolo"],
            "data": d["data"],
            "allegato": a["nome"],
            "id_allegato": a["id"],
            "uuid_documento": documento.uuid,
            "file": documento.file_originale,
            "pagine": documento.pagine,
        }
        if not testo:
            item["nota"] = (
                "Non è stato possibile ricavare il testo del regolamento: suggerire di aprirlo dal "
                "portale o di chiederlo all'amministratore."
            )
        elif cerca:
            terms = [t for t in P.normalize_name(cerca).split() if len(t) > 2]
            paras = [p.strip() for p in re.split(r"\n\s*\n|(?=\bArt(?:icolo|\.)\s*\d)", testo) if p.strip()]
            hits = [p for p in paras if any(t in P.normalize_name(p) for t in terms)]
            item["passaggi_pertinenti"] = [h[:2000] for h in hits[:15]]
            if not hits:
                item["nota"] = f"Nessun passaggio contiene '{cerca}'. Testo iniziale riportato sotto."
                item["testo"] = testo[:5000]
        else:
            item["testo"] = testo[:max_caratteri]
            item["troncato"] = len(testo) > max_caratteri
        risultati.append(item)
    return {"condominio": cond["nome"], "trovato": True, "documenti": risultati}


# ---------------------------------------------------------------------------
# Strumenti: contabilità del condominio
# ---------------------------------------------------------------------------

async def _scheda_gestione(path: str, gestione: str | None, condominio: str | None) -> dict:
    c = client()
    async with c.lock:
        cond = await c.use_condominio(_cond(condominio))
        g = await c.resolve_gestione(gestione)
        if g is None:
            lista = await c.gestioni()
            g = lista[0] if lista else None
        if g:
            await c.set_gestione(g["id"], g["nome"])
        markup = await c.get(path)
    text = P.page_text(markup, MAX_TEXT * 2)
    # rimuove l'elenco delle gestioni del menu a tendina in testa alla pagina
    if g and g["nome"] in text:
        idx = text.rfind(g["nome"] + " Dal")
        if idx > 0:
            text = text[idx:]
    return {"condominio": cond["nome"], "gestione": g["nome"] if g else None, "contenuto": text}


@mcp.tool(annotations=READ_ONLY)
async def spese_gestione(
    gestione: Annotated[str | None, Field(description="Nome della gestione, es. 'Ordinaria 2025'. Default: la più recente")] = None,
    condominio: CondominioArg = None,
) -> dict:
    """Spese registrate in una gestione, raggruppate per tabella e voce di spesa, con fornitore,
    numero fattura, data documento e data pagamento."""
    try:
        return await _scheda_gestione("controllers/schedaSpese.php", gestione, condominio)
    except Exception as e:
        raise _err(e) from e


@mcp.tool(annotations=READ_ONLY)
async def preventivo_consuntivo(
    gestione: Annotated[str | None, Field(description="Nome della gestione, es. 'Ordinaria 2025'. Default: la più recente")] = None,
    condominio: CondominioArg = None,
) -> dict:
    """Confronto preventivo / consuntivo per voce di spesa di una gestione (preventivo, spese
    effettive e sbilancio)."""
    try:
        return await _scheda_gestione("controllers/schedaPreCons.php", gestione, condominio)
    except Exception as e:
        raise _err(e) from e


@mcp.tool(annotations=READ_ONLY)
async def elenco_fatture(
    anno: Annotated[int | None, Field(description="Anno delle fatture. Default: anno corrente")] = None,
    condominio: CondominioArg = None,
    fornitore: Annotated[str | None, Field(description="Filtra per fornitore (anche parziale)")] = None,
) -> dict:
    """Fatture passive del condominio per anno: protocollo, numero, data, fornitore, totale,
    ritenute, importo da pagare e pagato."""
    c = client()
    anno = anno or date.today().year
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            await c.set_anno_fatture(anno)
            fatture = P.parse_fatture(await c.get("controllers/schedaFatture.php"))
    except Exception as e:
        raise _err(e) from e
    if fornitore:
        fatture = [f for f in fatture if _name_matches(fornitore, f["fornitore"])]
    return {
        "condominio": cond["nome"],
        "anno": anno,
        "numero_fatture": len(fatture),
        "totale": round(sum(f["totale"] or 0 for f in fatture), 2),
        "da_pagare": round(sum(f["da_pagare"] or 0 for f in fatture), 2),
        "fatture": fatture,
    }


async def segnalazioni(
    archivio: Annotated[bool, Field(description="true = interventi archiviati/chiusi, false = aperti")] = False,
    condominio: CondominioArg = None,
) -> dict:
    """Segnalazioni e interventi di manutenzione (aperti o in archivio), con fornitore assegnato
    e stato. Contengono nomi e recapiti di chi ha segnalato: solo per l'amministrazione."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            await c.set_tipo_interventi(archivio)
            markup = await c.get("controllers/schedaSegnalazioni.php")
            await c.set_tipo_interventi(False)  # ripristina la vista predefinita (aperti)
    except Exception as e:
        raise _err(e) from e
    return {"condominio": cond["nome"], "archivio": archivio, "contenuto": P.page_text(markup, MAX_TEXT)}


@mcp.tool(annotations=READ_ONLY)
async def fornitori_condominio(condominio: CondominioArg = None) -> dict:
    """Fornitori del condominio (ascensore, pulizie, manutenzioni...) con i recapiti pubblicati."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            markup = await c.get("controllers/schedaFornitori.php")
    except Exception as e:
        raise _err(e) from e
    testo = P.page_text(markup, MAX_TEXT)
    if not re.sub(r"[|\s]+", "", testo):
        testo = "Nessun fornitore pubblicato per questo condominio."
    return {"condominio": cond["nome"], "contenuto": testo}


# ---------------------------------------------------------------------------
# Strumenti con dati di TUTTI i condomini (solo per l'amministrazione)
# ---------------------------------------------------------------------------

async def situazione_contabile(
    condominio: CondominioArg = None,
    soggetto: Annotated[str | None, Field(description="Filtra per condomino (anche parziale)")] = None,
    solo_morosi: Annotated[bool, Field(description="Solo soggetti con saldo rate positivo (da pagare)")] = False,
    rate_al: Annotated[str | None, Field(description="Considera le rate scadute entro questa data AAAA-MM-GG")] = None,
    versamenti_al: Annotated[str | None, Field(description="Considera i versamenti fino a questa data AAAA-MM-GG")] = None,
) -> dict:
    """Situazione contabile di tutti i condomini: saldo rate, totale rate, rate scadute,
    versato e data dell'ultimo versamento."""
    c = client()
    params = {}
    if rate_al or versamenti_al:
        oggi = date.today().isoformat()
        params = {"scadRate": rate_al or oggi, "scadVers": versamenti_al or oggi}
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            righe = P.parse_situazione_contabile(await c.get("controllers/sitCont.php", params or None))
    except Exception as e:
        raise _err(e) from e
    if soggetto:
        righe = [r for r in righe if _name_matches(soggetto, r["soggetto"])]
    if solo_morosi:
        righe = [r for r in righe if (r["saldo_rate"] or 0) > 0.005]
    return {
        "condominio": cond["nome"],
        "totale_saldo_rate": round(sum(r["saldo_rate"] or 0 for r in righe), 2),
        "soggetti": righe,
    }


async def anagrafica_soggetti(
    cerca: Annotated[str | None, Field(description="Filtra per nome")] = None,
    condominio: CondominioArg = None,
) -> dict:
    """Anagrafica dei soggetti del condominio: nome, codice fiscale, indirizzo, telefoni, email."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            tables = P.parse_tables(await c.get("controllers/schedaSoggetti.php"))
    except Exception as e:
        raise _err(e) from e
    righe = tables[0]["righe"] if tables else []
    if cerca:
        righe = [r for r in righe if _name_matches(cerca, r.get("Nome"))]
    return {"condominio": cond["nome"], "soggetti": righe}


async def unita_intestatari(
    gestione: Annotated[str | None, Field(description="Gestione di riferimento per ruoli e percentuali")] = None,
    condominio: CondominioArg = None,
    cerca: Annotated[str | None, Field(description="Filtra per intestatario o unità")] = None,
) -> dict:
    """Unità immobiliari con intestatari, ruolo (P=proprietario, I=inquilino, U=usufruttuario,
    N=nudo proprietario) e percentuali di ripartizione delle spese."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            g = await c.resolve_gestione(gestione)
            if g:
                await c.set_gestione(g["id"], g["nome"])
            markup = await c.get("controllers/schedaIntest.php")
    except Exception as e:
        raise _err(e) from e
    tables = P.parse_tables(markup)
    righe = tables[0]["righe"] if tables else []
    if cerca:
        righe = [r for r in righe if _name_matches(cerca, f"{r.get('Intestatario')} {r.get('Unita')}")]
    return {"condominio": cond["nome"], "gestione": g["nome"] if g else P.card_title_period(markup), "unita": righe}


async def _fondi(c: CedHouseClient, path: str) -> list[dict]:
    return P.select_options(await c.get(path), "tG")


async def estratto_conto(
    dal: Annotated[str | None, Field(description="Data iniziale AAAA-MM-GG (default: 1 gennaio)")] = None,
    al: Annotated[str | None, Field(description="Data finale AAAA-MM-GG (default: oggi)")] = None,
    fondo: Annotated[str | None, Field(description="Conto/fondo, es. 'INTESA', 'Cassa'. Default: conto corrente")] = None,
    cerca: Annotated[str | None, Field(description="Filtra le righe per testo nella descrizione")] = None,
    condominio: CondominioArg = None,
) -> dict:
    """Estratto conto delle risorse del condominio (conto corrente, casse, fondi): entrate
    (versamenti dei condomini) e uscite (pagamenti fornitori con fatture collegate), con saldo."""
    c = client()
    oggi = date.today()
    params = {"dal": dal or f"{oggi.year}-01-01", "al": al or oggi.isoformat()}
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            fondi = await _fondi(c, "controllers/schedaEC.php")
            attivi = [f for f in fondi if "chiuso" not in f["nome"].lower()]
            sel = next((f for f in fondi if f["selezionato"]), None) or (attivi or fondi or [None])[0]
            if sel and "chiuso" in sel["nome"].lower() and attivi:
                sel = attivi[0]
            if fondo:
                sel = next((f for f in fondi if _name_matches(fondo, f["nome"])), None)
                if sel is None:
                    raise CedHouseError("Fondo non trovato. Disponibili: " + "; ".join(f["nome"] for f in fondi))
            if sel:
                await c.set_fondo(sel["id"], sel["nome"])
            righe = P.parse_estratto_conto(await c.get("controllers/schedaEC.php", params))
    except Exception as e:
        raise _err(e) from e
    if cerca:
        righe = [r for r in righe if _name_matches(cerca, r["descrizione"])]
    return {
        "condominio": cond["nome"],
        "fondo": sel["nome"] if sel else None,
        "fondi_disponibili": [f["nome"] for f in fondi],
        "periodo": params,
        "movimenti": righe,
    }


async def movimenti_bancari(
    dal: Annotated[str | None, Field(description="Data iniziale AAAA-MM-GG (default: 1 gennaio)")] = None,
    al: Annotated[str | None, Field(description="Data finale AAAA-MM-GG (default: oggi)")] = None,
    cerca: Annotated[str | None, Field(description="Filtra per testo nella descrizione (es. nome di chi ha pagato)")] = None,
    condominio: CondominioArg = None,
    limite: Annotated[int, Field(ge=1, le=1000)] = 200,
) -> dict:
    """Movimenti del conto corrente bancario del condominio così come importati dalla banca
    (data contabile, valuta, causale completa, entrate e uscite)."""
    c = client()
    oggi = date.today()
    params = {"dal": dal or f"{oggi.year}-01-01", "al": al or oggi.isoformat()}
    try:
        async with c.lock:
            cond = await c.use_condominio(_cond(condominio))
            righe = P.parse_movimenti_bancari(await c.get("controllers/schedaMovBanca.php", params))
    except Exception as e:
        raise _err(e) from e
    if cerca:
        righe = [r for r in righe if _name_matches(cerca, r["descrizione"])]
    return {"condominio": cond["nome"], "periodo": params, "totale": len(righe), "movimenti": righe[:limite]}


async def verifica_identita() -> dict:
    """Verifica che il condomino configurato (CEDHOUSE_SOGGETTO) esista, in modo univoco, nel
    condominio configurato (CEDHOUSE_CONDOMINIO) e ne restituisce i nomi ufficiali."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(CONDOMINIO_DEFAULT)
            sogg = await c.resolve_soggetto(SOGGETTO_BLOCCATO)
    except Exception as e:
        raise _err(e) from e
    return {"condominio": cond["nome"], "soggetto": sogg["nome"]}


async def email_condomino() -> dict:
    """Indirizzi e-mail registrati in anagrafica per il condomino configurato (CEDHOUSE_SOGGETTO).

    Serve a preparare le bozze di e-mail con i suoi dati personali: si scrive solo all'indirizzo che
    l'amministrazione conosce, mai a uno indicato in chat."""
    c = client()
    try:
        async with c.lock:
            cond = await c.use_condominio(CONDOMINIO_DEFAULT)
            tables = P.parse_tables(await c.get("controllers/schedaSoggetti.php"))
    except Exception as e:
        raise _err(e) from e
    righe = [r for r in (tables[0]["righe"] if tables else []) if _name_matches(SOGGETTO_BLOCCATO, r.get("Nome"))]
    if len(righe) != 1:
        raise ToolError("Anagrafica del condomino non trovata in modo univoco.")
    emails = P.extract_emails(" ".join(str(v) for v in righe[0].values()))
    return {"condominio": cond["nome"], "soggetto": SOGGETTO_BLOCCATO, "email": emails}


if SOGGETTO_BLOCCATO:
    mcp.tool(annotations=READ_ONLY)(verifica_identita)
    mcp.tool(annotations=READ_ONLY)(email_condomino)

if not SOLO_PERSONALI:
    for _fn in (situazione_contabile, anagrafica_soggetti, unita_intestatari, estratto_conto, movimenti_bancari, segnalazioni):
        mcp.tool(annotations=READ_ONLY)(_fn)


# ---------------------------------------------------------------------------

def main() -> None:
    logging.basicConfig(level=os.environ.get("CEDHOUSE_LOG_LEVEL", "WARNING"), stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    transport = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("CEDHOUSE_TRANSPORT", "stdio")).lower()
    if transport in ("http", "streamable-http"):
        mcp.run(
            "streamable-http",
            host=os.environ.get("CEDHOUSE_HOST", "127.0.0.1"),
            port=int(os.environ.get("CEDHOUSE_PORT", "8765")),
        )
    else:
        mcp.run("stdio")


if __name__ == "__main__":
    main()
