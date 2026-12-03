"""Parser HTML per le pagine del portale CedHouse Suite.

Il portale non espone API JSON: ogni sezione è un frammento HTML (Bootstrap + DataTables)
restituito da ``controllers/*.php``. Queste funzioni trasformano quei frammenti in dati
strutturati. Sono funzioni pure (stringa HTML -> dict/list) così da poterle testare
senza rete.
"""

from __future__ import annotations

import base64
import html as html_lib
import json
import re
from datetime import date, datetime

from bs4 import BeautifulSoup, Tag

GUID = r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"


# ---------------------------------------------------------------------------
# Utilità
# ---------------------------------------------------------------------------

def soup(markup: str) -> BeautifulSoup:
    return BeautifulSoup(markup, "html.parser")


def clean(text: str | None) -> str:
    """Testo normalizzato: entità decodificate, spazi compressi."""
    if text is None:
        return ""
    text = html_lib.unescape(text).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def text_of(node: Tag | None, sep: str = " ") -> str:
    return clean(node.get_text(sep)) if node is not None else ""


def parse_money(text: str | None) -> float | None:
    """'€ 1.816,23' -> 1816.23 ; '€ -0,51' -> -0.51 ; '-' o '' -> None."""
    t = clean(text).replace("€", "").replace("EUR", "").strip()
    if not t or t == "-":
        return None
    m = re.search(r"-?\s*\d[\d.]*(?:,\d+)?", t)
    if not m:
        return None
    num = m.group(0).replace(" ", "").replace(".", "").replace(",", ".")
    try:
        return round(float(num), 2)
    except ValueError:
        return None


def parse_date(text: str | None) -> str | None:
    """'15/09/24' o '15/09/2024' -> '2024-09-15'. Restituisce None se non è una data."""
    t = clean(text)
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", t)
    if not m:
        return None
    d, mth, y = (int(x) for x in m.groups())
    if y < 100:
        y += 2000
    try:
        return date(y, mth, d).isoformat()
    except ValueError:
        return None


EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


def extract_emails(text: str | None) -> list[str]:
    """Indirizzi e-mail in un testo (es. la colonna Contatti dell'anagrafica), senza doppioni."""
    out: list[str] = []
    for e in EMAIL_RE.findall(text or ""):
        if e.lower() not in (x.lower() for x in out):
            out.append(e)
    return out


def normalize_name(name: str) -> str:
    """Per confronti tolleranti: minuscolo, senza accenti/punteggiatura."""
    import unicodedata

    n = unicodedata.normalize("NFKD", clean(name).lower())
    n = "".join(c for c in n if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", n).strip()


def is_login_page(markup: str) -> bool:
    return 'id="form_login"' in markup or "controllers/login.php" in markup


# ---------------------------------------------------------------------------
# Tabelle generiche
# ---------------------------------------------------------------------------

def parse_tables(markup: str, min_cols: int = 2) -> list[dict]:
    """Ogni <table> con intestazione -> {'colonne': [...], 'righe': [{col: valore}]}.

    Le tabelle annidate nei popup modali (es. 'Elenco Fatture' dentro l'estratto conto)
    vengono ignorate se non hanno intestazione propria.
    """
    s = soup(markup)
    out = []
    for table in s.find_all("table"):
        if table.find_parent("table") is not None:
            continue
        header_cells = []
        thead = table.find("thead")
        if thead is not None:
            header_cells = [text_of(th) for th in thead.find_all(["th", "td"])]
        rows = [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]
        if not header_cells and rows:
            first = rows[0]
            if first.find("th") is not None:
                header_cells = [text_of(c) for c in first.find_all(["th", "td"], recursive=False)]
                rows = rows[1:]
        if len([h for h in header_cells if h]) < min_cols:
            continue
        cols = [h or f"col{i}" for i, h in enumerate(header_cells)]
        righe = []
        for tr in rows:
            if tr.find_parent("thead") is not None:
                continue
            cells = tr.find_all(["td", "th"], recursive=False)
            if not cells:
                continue
            values = [text_of(c, sep="\n").replace(" \n ", "\n") for c in cells]
            if not any(values):
                continue
            row = {cols[i] if i < len(cols) else f"col{i}": v for i, v in enumerate(values)}
            ids = re.findall(GUID, str(tr))
            if ids:
                row["_id"] = ids[0]
            righe.append(row)
        out.append({"colonne": cols, "righe": righe})
    return out


def select_options(markup: str, select_id: str) -> list[dict]:
    """Opzioni di un <select id=...> -> [{'id', 'nome', 'selezionato'}]."""
    s = soup(markup)
    sel = s.find("select", id=select_id)
    if sel is None:
        return []
    return [
        {
            "id": opt.get("value", ""),
            "nome": text_of(opt),
            "selezionato": opt.has_attr("selected"),
        }
        for opt in sel.find_all("option")
        if opt.get("value", "") not in ("", "0") or text_of(opt)
    ]


def card_title_period(markup: str) -> str:
    """Testo 'X Dal dd/mm/yyyy al dd/mm/yyyy' che le schede mostrano sopra i dati."""
    m = re.search(r"Dal\s+\d{2}/\d{2}/\d{4}\s+al\s+\d{2}/\d{2}/\d{4}", clean(soup(markup).get_text(" ")))
    return m.group(0) if m else ""


# ---------------------------------------------------------------------------
# welcome.php
# ---------------------------------------------------------------------------

_IBAN_RE = re.compile(r"(IT\s?\d{2}\s?[A-Z](?:\s?\d){10}(?:\s?[0-9A-Z]){12})")


def intestazione_condominio(nome: str) -> str:
    """Intestatario del conto condominiale: il condominio stesso (art. 1129 c.c.).

    Il portale non mostra l'intestatario accanto all'IBAN: si ricava dal nome del condominio
    ('Via Roma 1' -> 'Condominio Via Roma 1'), senza duplicare il prefisso se c'è già.
    """
    nome = clean(nome)
    if not nome or re.match(r"(?i)cond(ominio|\.)\s", nome):
        return nome
    return f"Condominio {nome}"


def parse_conto(testo: str, condominio: str) -> dict | None:
    """'C/C BANCA - IT 00 X ...' -> {'intestazione_conto', 'iban', 'banca', 'descrizione'}.

    Sempre IBAN e intestatario insieme: per fare un bonifico servono entrambi.
    """
    testo = clean(testo)
    m = _IBAN_RE.search(testo)
    if not m:
        return None
    banca = clean(re.sub(r"^C/?C\b", "", testo[: m.start()]).strip(" -:"))
    return {
        "intestazione_conto": intestazione_condominio(condominio),
        "iban": re.sub(r"\s+", " ", m.group(1)),
        "banca": banca or None,
        "descrizione": testo,
    }


def parse_welcome(markup: str) -> dict:
    s = soup(markup)
    condomini = select_options(markup, "thiscond")
    user = text_of(s.select_one("#userDropdown span"))
    text = clean(s.get_text(" "))
    destinatario = ""
    m = re.search(r"Spett\.le\s+(.+?)\s+Dashboard", text)
    if m:
        destinatario = m.group(1)
    conti = []
    for m in _IBAN_RE.finditer(text):
        conti.append(re.sub(r"\s+", " ", m.group(1)))
    cf = re.search(r"C\.F\.\s*(\w+)", text)
    return {
        "utente": user,
        "intestazione": destinatario,
        "condomini": condomini,
        "condominio_selezionato": next((c for c in condomini if c["selezionato"]), None),
        "codice_fiscale_condominio": cf.group(1) if cf else None,
        "iban": sorted(set(conti)),
        "nessuna_comunicazione": "Non ci sono comunicazioni per te" in text,
        "nessuna_scadenza": "Non ci sono scadenze" in text,
    }


# ---------------------------------------------------------------------------
# Rate e versamenti (ratePers2.php, rateInq.php, rateAltriSog.php)
# ---------------------------------------------------------------------------

_VERS_RE = re.compile(
    r"Versamento del\s+(\d{1,2}/\d{1,2}/\d{2,4})\s+per\s+€\s*(-?[\d.]+,\d{2})\s+da\s+(.*?)(?=Versamento del|$)",
    re.S,
)


def parse_payment_tooltip(title: str) -> list[dict]:
    """'Versamento del 29/12/23 per € 696,99 da Mario Rossi[Versamento del ...]'."""
    t = clean(title)
    return [
        {"data": parse_date(d), "importo": parse_money(i), "da": clean(who)}
        for d, i, who in _VERS_RE.findall(t)
    ]


def _direct_divs(row: Tag) -> list[Tag]:
    return [c for c in row.find_all("div", recursive=False)]


def parse_rate(markup: str) -> dict:
    """Pagina rate: gestioni -> rate con importo, versato, residuo, stato e versamenti."""
    s = soup(markup)
    gestioni: list[dict] = []
    current: dict | None = None
    totale_complessivo: dict | None = None
    for row in s.find_all("div", class_="row"):
        classes = row.get("class", [])
        if "no-gutters" not in classes:
            continue
        h6 = row.find("span", class_="h6")
        if h6 is not None:
            info = row.find_all("span", class_="text-xs")
            periodo = text_of(info[0]) if info else ""
            conto = text_of(info[1]) if len(info) > 1 else ""
            current = {
                "gestione": text_of(h6),
                "periodo": periodo,
                "conto": conto,
                "rate": [],
                "totale": None,
            }
            gestioni.append(current)
            continue
        if current is None:
            continue
        cells = _direct_divs(row)
        if not cells:
            continue
        first_cls = cells[0].get("class", [])
        if "col-6" in first_cls and len(cells) == 4:
            tot = {
                "importo": parse_money(text_of(cells[1])),
                "versato": parse_money(text_of(cells[2])),
                "residuo": parse_money(text_of(cells[3])),
            }
            if text_of(cells[0]).lower().startswith("totale complessivo"):
                totale_complessivo = tot
            else:
                current["totale"] = tot
            continue
        if "col-1" in first_cls and len(cells) == 6:
            if text_of(cells[1]) == "Scadenza":
                continue  # riga di intestazione
            desc_cell = cells[2]
            badges = [sp for sp in desc_cell.find_all("span") if any(c.startswith("bg-") for c in sp.get("class", []))]
            stato = text_of(badges[0]) if badges else ""
            descr_span = desc_cell.find("span")
            descrizione = text_of(descr_span) if descr_span is not None and descr_span not in badges else text_of(desc_cell)
            if stato and descrizione.endswith(stato):
                descrizione = descrizione[: -len(stato)].strip()
            versamenti = []
            for icon in cells[4].find_all(attrs={"title": True}):
                versamenti.extend(parse_payment_tooltip(icon["title"]))
            current["rate"].append(
                {
                    "unita": text_of(cells[0]),
                    "scadenza": parse_date(text_of(cells[1])),
                    "descrizione": descrizione,
                    "stato": stato or None,
                    "importo": parse_money(text_of(cells[3])),
                    "versato": parse_money(text_of(cells[4])),
                    "residuo": parse_money(text_of(cells[5])),
                    "versamenti": versamenti,
                }
            )
    text = clean(s.get_text(" "))
    empty = "Nessuna rata da mostrare" in text or "Nessun movimento da visualizzare" in text
    return {
        "soggetto": next((o["nome"] for o in select_options(markup, "otherUser") if o["selezionato"]), None),
        "unita": [o for o in select_options(markup, "unita")],
        "gestioni": gestioni,
        "totale_complessivo": totale_complessivo,
        "vuoto": empty and not gestioni,
    }


def summarize_rate(parsed: dict, oggi: str | None = None) -> dict:
    """Riepilogo: totale residuo, rate scadute non pagate, prossime rate."""
    oggi = oggi or date.today().isoformat()
    da_pagare, scadute, prossime = [], [], []
    tot_residuo = 0.0
    for g in parsed["gestioni"]:
        for r in g["rate"]:
            res = r["residuo"] or 0.0
            if res > 0.005:
                item = {"gestione": g["gestione"], **{k: r[k] for k in ("unita", "scadenza", "descrizione", "stato", "importo", "versato", "residuo")}}
                da_pagare.append(item)
                tot_residuo += res
                if r["scadenza"] and r["scadenza"] <= oggi:
                    scadute.append(item)
                else:
                    prossime.append(item)
    if parsed.get("totale_complessivo"):
        saldo = parsed["totale_complessivo"].get("residuo") or 0.0
    else:
        saldo = round(sum((g["totale"] or {}).get("residuo") or 0.0 for g in parsed["gestioni"]), 2)
    return {
        "totale_da_pagare": round(tot_residuo, 2),
        "saldo_complessivo": saldo,
        "nota_saldo": "saldo_complessivo include eventuali crediti (residui negativi, es. conguagli o acconti)",
        "rate_scadute_non_pagate": sorted(scadute, key=lambda x: x["scadenza"] or ""),
        "prossime_rate": sorted(prossime, key=lambda x: x["scadenza"] or "9999"),
    }


def collect_payments(parsed: dict) -> list[dict]:
    """Versamenti ricostruiti dai tooltip delle rate.

    Un singolo bonifico può essere ripartito su più rate: si raggruppa per (data, versante)
    sommando le quote e riportando a quali rate sono state imputate.
    """
    groups: dict[tuple, dict] = {}
    for g in parsed["gestioni"]:
        for r in g["rate"]:
            for v in r["versamenti"]:
                key = (v["data"], v["da"])
                grp = groups.setdefault(key, {"data": v["data"], "da": v["da"], "importo": 0.0, "imputazioni": []})
                grp["importo"] = round(grp["importo"] + (v["importo"] or 0.0), 2)
                grp["imputazioni"].append(
                    {"gestione": g["gestione"], "rata": r["descrizione"] or "Acconto", "scadenza": r["scadenza"], "unita": r["unita"], "importo": v["importo"]}
                )
    return sorted(groups.values(), key=lambda x: x["data"] or "", reverse=True)


# ---------------------------------------------------------------------------
# Situazione contabile (sitCont.php)
# ---------------------------------------------------------------------------

def parse_situazione_contabile(markup: str) -> list[dict]:
    out = []
    for table in parse_tables(markup):
        if "Soggetto" not in table["colonne"]:
            continue
        for r in table["righe"]:
            out.append(
                {
                    "id_soggetto": r.get("_id"),
                    "soggetto": r.get("Soggetto"),
                    "saldo_rate": parse_money(r.get("Sit. Saldo Rate")),
                    "totale_rate": parse_money(r.get("Tot. Rate")),
                    "totale_rate_scadute": parse_money(r.get("Tot. Rate Scad.")),
                    "versato_su_rate": parse_money(r.get("Vers. Rate")),
                    "totale_versato": parse_money(r.get("Tot. Vers.")),
                    "ultimo_versamento": parse_date(r.get("Ultimo Vers.")),
                }
            )
    return out


# ---------------------------------------------------------------------------
# Documenti (schedaDocAllView.php, loadDocs.php, loadAllegatoIntervento.php)
# ---------------------------------------------------------------------------

_TREE_TEXTAREA_RE = re.compile(r"<textarea[^>]*\bid=[\"']txt_folderjsondata[\"'][^>]*>(.*?)</textarea>", re.S | re.I)
_TREE_VALUE_RE = re.compile(r"\bvalue=[\"'](\[\{.*)", re.S)


def _tree_json(markup: str) -> list:
    """JSON dell'albero delle cartelle. Si legge per intero: le cartelle hanno sottocartelle
    (`children`) e documenti (`docs`) annidati, quindi una regex che si ferma al primo "}]"
    taglierebbe il JSON a metà."""
    m = _TREE_TEXTAREA_RE.search(markup)
    if m:
        return json.loads(html_lib.unescape(m.group(1)).strip() or "[]")
    m = _TREE_VALUE_RE.search(markup)
    start = None
    text = markup
    if m:
        text, start = html_lib.unescape(m.group(1)), 0
    else:
        i = markup.find('[{"id"')
        start = i if i >= 0 else None
    if start is None:
        return []
    data, _ = json.JSONDecoder().raw_decode(text, start)  # si ferma alla fine dell'array, non prima
    return data


def parse_doc_tree(markup: str) -> list[dict]:
    """Cartelle dell'archivio, sottocartelle comprese (in profondità, dopo la cartella madre)."""
    out: list[dict] = []

    def walk(nodes, padre=None, livello=0):
        for n in nodes or []:
            if not isinstance(n, dict) or "id" not in n:
                continue
            nome = re.sub(r"\s*\(\d+\)\s*$", "", n.get("text", "")).strip()
            out.append(
                {
                    "id": n["id"],
                    "nome": nome,
                    "percorso": n.get("path"),
                    "padre": n.get("parent_id") or padre,
                    "livello": livello,
                    "numero_documenti": int(n.get("numdocsPermessi") or n.get("numdocs") or 0),
                }
            )
            walk(n.get("children"), n["id"], livello + 1)

    walk(_tree_json(markup))
    return out


def folder_with_descendants(tree: list[dict], selected: list[dict]) -> list[dict]:
    """Le cartelle scelte più tutte le loro sottocartelle, senza doppioni, nell'ordine dell'albero."""
    ids = {f["id"] for f in selected}
    changed = True
    while changed:
        changed = False
        for f in tree:
            if f["id"] not in ids and f.get("padre") in ids:
                ids.add(f["id"])
                changed = True
    return [f for f in tree if f["id"] in ids]


_ATT_RE = re.compile(r"loadMeAllegatoIntervento\('([^']*)','([^']*)','([^']*)'")


def parse_doc_list(markup: str, cartella: str | None = None) -> list[dict]:
    s = soup(markup)
    out = []
    for card in s.select("div.card.border-bottom"):
        header = card.find("div", class_="card-header")
        if header is None:
            continue
        spans = header.find_all("span", class_="my-auto", recursive=False)
        labels = [text_of(sp) for sp in spans]
        data = parse_date(labels[0]) if labels else None
        tipo = labels[1] if len(labels) > 1 else ""
        destinatario = None
        titolo = ""
        rest = labels[2:]
        # Struttura: data | tipo | [destinatario] | titolo | allegati (span bg-white)
        att_spans = [sp for sp in spans if "bg-white" in sp.get("class", [])]
        rest = [text_of(sp) for sp in spans[2:] if sp not in att_spans]
        if tipo.lower() == "personale" and len(rest) >= 2:
            destinatario, titolo = rest[0], rest[1]
        elif rest:
            titolo = rest[-1]
        allegati = [
            {"id": i, "nome": html_lib.unescape(n), "estensione": e}
            for i, n, e in _ATT_RE.findall(str(card))
        ]
        body = card.find("div", class_="card-body")
        testo = clean(body.get_text("\n")) if body is not None else ""
        out.append(
            {
                "cartella": cartella,
                "data": data,
                "tipo": tipo,
                "destinatario": destinatario,
                "titolo": titolo,
                "allegati": allegati,
                "testo": testo,
            }
        )
    return out


def decode_attachment(body: str) -> tuple[bytes, str] | None:
    """Il portale restituisce il file come data-URI base64 (anche dentro un <img>)."""
    m = re.search(r"data:([\w/+.-]+);base64,([A-Za-z0-9+/=\s]+)", body)
    if not m:
        return None
    mime = m.group(1)
    data = base64.b64decode(re.sub(r"\s+", "", m.group(2)))
    return data, mime


# ---------------------------------------------------------------------------
# Altre schede: estratto conto, movimenti bancari, spese, fatture, ecc.
# ---------------------------------------------------------------------------

def parse_estratto_conto(markup: str) -> list[dict]:
    """Estratto conto risorse: righe Data | Descrizione | Entrata | Uscita | Saldo.

    È costruito a div e contiene, per ogni pagamento a fornitore, un popup con l'elenco
    fatture: quei popup vengono letti come 'fatture' della riga.
    """
    s = soup(markup)
    righe = []
    for row in s.find_all("div", class_="row"):
        if row.find_parent("div", class_="modal") is not None:
            continue
        cells = _direct_divs(row)
        if len(cells) != 6:
            continue
        d = parse_date(text_of(cells[1]))
        if not d:
            continue
        fatture = []
        for modal in cells[0].find_all("div", class_="modal"):
            for tb in parse_tables(str(modal)):
                fatture.extend(tb["righe"])
        descr = "\n".join(
            clean(x.get_text(" ")) for x in (cells[2].find_all("div") or [cells[2]]) if clean(x.get_text(" "))
        )
        righe.append(
            {
                "data": d,
                "descrizione": descr,
                "entrata": parse_money(text_of(cells[3])),
                "uscita": parse_money(text_of(cells[4])),
                "saldo": parse_money(text_of(cells[5])),
                **({"fatture": fatture} if fatture else {}),
            }
        )
    return righe


def parse_movimenti_bancari(markup: str) -> list[dict]:
    out = []
    for table in parse_tables(markup):
        if "Data Contabile" not in table["colonne"]:
            continue
        for r in table["righe"]:
            out.append(
                {
                    "data_contabile": parse_date(r.get("Data Contabile")),
                    "data_valuta": parse_date(r.get("Data Valuta")),
                    "descrizione": r.get("Descrizione"),
                    "entrata": parse_money(r.get("Entrata")),
                    "uscita": parse_money(r.get("Uscita")),
                }
            )
    return out


def parse_fatture(markup: str) -> list[dict]:
    out = []
    for table in parse_tables(markup):
        if "Fornitore" not in table["colonne"] or "Numero" not in table["colonne"]:
            continue
        for r in table["righe"]:
            out.append(
                {
                    "protocollo": r.get("Prot."),
                    "numero": r.get("Numero"),
                    "data": parse_date(r.get("Data")),
                    "fornitore": r.get("Fornitore"),
                    "totale": parse_money(r.get("Totale")),
                    "ritenute": parse_money(r.get("Ritenute")),
                    "da_pagare": parse_money(r.get("Da Pagare")),
                    "pagato": parse_money(r.get("Pagato")),
                }
            )
    return out


def page_text(markup: str, limit: int = 20_000) -> str:
    """Testo leggibile di una scheda (fallback per le pagine senza parser dedicato)."""
    s = soup(markup)
    for t in s(["script", "style"]):
        t.decompose()
    for br in s.find_all("br"):
        br.replace_with("\n")
    for tag in s.find_all(["tr", "p", "div", "option", "h1", "h2", "h3", "h4", "h5", "h6"]):
        tag.insert_after("\n")
    for tag in s.find_all(["td", "th"]):
        tag.insert_after(" | ")
    txt = html_lib.unescape(s.get_text(" "))
    txt = re.sub(r"[ \t\xa0]+", " ", txt)
    txt = re.sub(r"\n\s*\n+", "\n", txt).strip()
    return txt[:limit]


def today() -> str:
    return datetime.now().date().isoformat()
