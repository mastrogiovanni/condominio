"""HTML/JSON di Gestendo -> dati strutturati. Funzioni pure, testate in tests/test_gestendo.py."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from bs4 import BeautifulSoup, Tag

# Situazioni degli interventi (id -> nome), come nei pulsanti "Seleziona la situazione" della
# lista. Il server le rilegge dalla pagina quando può; questa tabella è solo il ripiego.
SITUAZIONI_DEFAULT: dict[str, str] = {
    "1": "APERTO/IN LAVORAZ.",
    "6": "APPUNT./SOPRALL.",
    "7": "DA RITORNARE",
    "9": "R.T. IN LAVORAZIONE",
    "10": "R.T. INVIATA",
    "13": "PRV. IN LAVORAZIONE",
    "14": "PRV. INVIATO",
    "17": "PRV. ACCETTATO",
    "21": "INT. PROGRAM.",
    "22": "CHIUSO DA FATTURARE.",
    "24": "CHIUSO FATTURATO",
    "26": "ANNULLATO/NULLO",
    "27": "INT. INSOLUTO",
    "28": "INT. PAGATO",
}
# Situazioni in cui il lavoro è concluso (o annullato): tutte le altre sono "aperte".
SITUAZIONI_CHIUSE = {"22", "24", "26", "27", "28"}

# Campi liberi dell'intervento: etichetta nel portale -> nome usato dal server.
CAMPI_LIBERI = {
    "libero1": "categoria",
    "libero2": "criticita",
    "libero3": "amministratore",
    "libero4": "referente",
    "libero5": "data_apertura",
    "libero8": "fattura",
}
_ETICHETTE_LIBERI = {
    "CATEGORIA": "categoria",
    "CRITICITA'": "criticita",
    "AMMINISTRATORE": "amministratore",
    "REFERENTE": "referente",
    "DATA APERTURA": "data_apertura",
    "FATTURA N. IN DATA": "fattura",
}


def decode(content: bytes) -> str:
    """Le pagine principali sono UTF-8, alcuni popup sono in Windows-1252."""
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


def normalize_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^\w/]+", " ", s.lower())
    return " ".join(s.split())


def _txt(el: Tag | None) -> str:
    return " ".join(el.get_text(" ", strip=True).split()) if el else ""


def is_login_page(markup: str) -> bool:
    return 'id="nomeutente"' in markup and 'id="password"' in markup


def _iso_date(s: str) -> str | None:
    s = s.strip()
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y"):
        try:
            d = datetime.strptime(s, fmt)
        except ValueError:
            continue
        return d.date().isoformat() if fmt == "%d/%m/%Y" else d.strftime("%Y-%m-%dT%H:%M")
    return s or None


def _euro(s: str) -> float | None:
    m = re.search(r"-?[\d.]+,\d+|-?\d+", s.replace("\xa0", " "))
    if not m:
        return None
    return float(m.group(0).replace(".", "").replace(",", "."))


def _data_ora(data: str, ora: str) -> str | None:
    """'05/11/2026' + '10:30' -> '2026-11-05T10:30'; ora 00:00 = solo giorno."""
    d = _iso_date(data)
    if not d:
        return None
    ora = ora.strip()
    if ora and ora != "00:00" and re.fullmatch(r"\d{2}:\d{2}", ora):
        return f"{d}T{ora}"
    return d


# ---------------------------------------------------------------------------
# Lista interventi (prestazioni/index.jsp)
# ---------------------------------------------------------------------------

def parse_situazioni(markup: str) -> dict[str, str]:
    """Pulsanti 'seleziona_situazione('N')' della lista, oppure <select id=situazione> della mappa."""
    out: dict[str, str] = {}
    for m in re.finditer(r"seleziona_situazione\('(\d+)'\)\"\s*>([^<]+)<", markup):
        out[m.group(1)] = " ".join(m.group(2).split())
    return out


def _parse_row(box: Tag) -> dict:
    a = box.find("a", href=re.compile(r"prestazione\.jsp\?id=\d+"), recursive=False)
    rid = int(re.search(r"id=(\d+)", a["href"]).group(1))
    numero_tag = a.find("div", class_="tag")
    numero = _txt(numero_tag)
    descr_div = [d for d in a.find_all("div", recursive=False) if d is not numero_tag]
    row: dict = {"id": rid, "numero": numero, "descrizione": _txt(descr_div[0]) if descr_div else ""}

    cols = box.find_all("div", class_="width20", recursive=False)
    # 1) cliente e indirizzo
    if cols:
        tds = cols[0].find_all("td")
        if len(tds) >= 3:
            row["condominio"] = _txt(tds[2])
        span = cols[0].find("span")
        if span:
            row["indirizzo"] = _txt(span)
    # 2) date: blu = inserimento; arancioni = coppie (data, ora) di inizio e fine
    tags = box.find_all("div", class_="tag")
    blu = [t for t in tags if "color_blue" in t.get("class", [])]
    if blu:
        row["inserito"] = _iso_date(_txt(blu[0]))
    arancio = [_txt(t) for t in tags if "orange" in t.get("class", [])]
    coppie = [arancio[i:i + 2] for i in range(0, len(arancio) - 1, 2)]
    if coppie:
        row["inizio"] = _data_ora(*coppie[0])
    if len(coppie) > 1:
        row["fine"] = _data_ora(*coppie[1])
    viola = [t for t in tags if "violet" in t.get("class", [])]
    if viola:
        row["importo"] = _euro(_txt(viola[0]))
    # 3) tecnici assegnati
    for col in cols:
        img = col.find("img", src=re.compile(r"dipendenti\.png"))
        if img:
            nomi = col.find("div", class_="float-left")
            if nomi:
                row["tecnici"] = [" ".join(t.split()) for t in nomi.stripped_strings]
    # 4) situazione
    sit = [t for t in tags if "float-right" in t.get("class", [])]
    if sit:
        row["situazione"] = _txt(sit[-1])
    # 5) campi liberi (CATEGORIA, CRITICITA', ...)
    for div in box.find_all("div", class_="text-align-left"):
        h6 = div.find("h6")
        if not h6:
            continue
        chiave = _ETICHETTE_LIBERI.get(" ".join(_txt(h6).split()))
        if not chiave:
            continue
        valore = " ".join(t for t in div.stripped_strings if t != h6.get_text(strip=True))
        valore = " ".join(valore.split())
        if valore:
            row[chiave] = _iso_date(valore) if chiave == "data_apertura" else valore
    return row


def parse_list(markup: str) -> dict:
    """Righe della lista + paginazione. Ogni riga è un <div class="box"> con il link al dettaglio."""
    soup = BeautifulSoup(markup, "html.parser")
    root = soup.find(id="div_interventi_inner") or soup
    righe = []
    for box in root.find_all("div", class_="box"):
        if box.find("a", href=re.compile(r"prestazione\.jsp\?id=\d+"), recursive=False):
            righe.append(_parse_row(box))
    pagine, pagina = 1, 0
    sel = soup.find("select", id="pagina")
    if sel:
        opts = sel.find_all("option")
        pagine = max(len(opts), 1)
        for i, o in enumerate(opts):
            if o.has_attr("selected"):
                pagina = i
    return {"righe": righe, "pagina": pagina, "pagine": pagine}


# ---------------------------------------------------------------------------
# Dettaglio (prestazioni/prestazione.jsp?id=N)
# ---------------------------------------------------------------------------

def _valore_dopo_label(soup: BeautifulSoup, label: str) -> Tag | None:
    for lab in soup.find_all("div", class_="label"):
        if _txt(lab) == label:
            return lab.find_next_sibling("div", class_="valore")
    return None


def _testo_multilinea(el: Tag | None) -> str:
    if not el:
        return ""
    for br in el.find_all("br"):
        br.replace_with("\n")
    lines = [" ".join(l.split()) for l in el.get_text().splitlines()]
    return "\n".join(l for l in lines if l).strip()


def parse_detail(markup: str) -> dict:
    soup = BeautifulSoup(markup, "html.parser")

    def val(id_: str) -> str:
        el = soup.find("input", id=id_)
        return (el.get("value") or "").strip() if el else ""

    numero, anno, lettera = val("numero"), val("anno"), val("lettera")
    out: dict = {"numero": f"{numero}{lettera}/{anno}" if numero else ""}

    cliente = soup.find("input", id="cliente")
    if cliente and cliente.get("value"):
        out["id_condominio"] = int(cliente["value"])
    scheda = soup.find("a", href=re.compile(r"soggetti/soggetto\.jsp\?id="))
    if scheda:
        # Il nome del cliente è il testo che precede "Scheda Cliente" nello stesso blocco
        blocco = scheda.find_parent("div", class_="valore")
        prev = blocco.find_previous_sibling("div", class_="valore") if blocco else None
        nome = _txt(prev) if prev else ""
        if nome:
            out["condominio"] = nome
    ind = soup.find("input", id="indirizzo_selezionato")
    if ind and ind.get("value"):
        out["indirizzo"] = " ".join(ind["value"].split())

    # situazione corrente: il pulsante colorato (con style background-color)
    for b in soup.find_all("button", onclick=re.compile(r"modifica_situazione_intervento\('(\d+)'")):
        if "background-color" in (b.get("style") or ""):
            out["situazione"] = _txt(b)
            out["id_situazione"] = re.search(r"'(\d+)'", b["onclick"]).group(1)
            break

    ins = val("datainserimento")
    if ins:
        out["inserito"] = ins[:16]
    for chiave, pref in (("inizio", "dal"), ("fine", "al")):
        d, o = val(f"{pref}_data"), val(f"{pref}_orario")
        if d:
            out[chiave] = f"{d}T{o}" if o and o != "00:00" else d

    out["descrizione"] = _testo_multilinea(_valore_dopo_label(soup, "Descrizione"))
    note = _testo_multilinea(_valore_dopo_label(soup, "Note"))
    if note:
        out["note"] = note
    for campo, chiave in CAMPI_LIBERI.items():
        v = val(campo)
        if v:
            out[chiave] = _iso_date(v) if chiave == "data_apertura" else v

    box = soup.find("div", class_="assegnazione-box")
    tecnici = [" ".join(t.split()) for t in box.stripped_strings] if box else []
    if tecnici:
        out["tecnici"] = tecnici

    # Relazione/lavorazioni: descrizioni estese dei prodotti/servizi associati
    relazioni = []
    for a in soup.find_all("a", href=re.compile(r"prodotti/prodotti\.jsp\?id=")):
        t = _testo_multilinea(a)
        if len(t) > 20:
            relazioni.append(t)
    if relazioni:
        out["relazione"] = "\n\n".join(relazioni)

    allegati = []
    for a in soup.find_all("a", href=re.compile(r"/allegati/")):
        nome = a["href"].rsplit("/", 1)[-1]
        if nome not in allegati:
            allegati.append(nome)
    if allegati:
        out["allegati"] = allegati

    # Totali economici (blocco "Situazione Economica")
    m = re.search(r"Totale Ivato.*?&euro;\s*([\d.,]+).*?&euro;\s*([\d.,]+).*?&euro;\s*([\d.,]+)", markup, re.S)
    if m:
        tot = _euro(m.group(3))
        if tot:
            out["totale_ivato"] = tot
    return out


# ---------------------------------------------------------------------------
# Popup "Nuovo intervento" (prestazioni/_popupnuovaprestazione.jsp)
# ---------------------------------------------------------------------------

def parse_form(markup: str, form_id: str = "formnuovaprestazione") -> list[tuple[str, str]]:
    """Campi del form come li serializza jQuery: input/select/textarea con name, nell'ordine."""
    soup = BeautifulSoup(markup, "html.parser")
    form = soup.find("form", id=form_id)
    if form is None:
        return []
    fields: list[tuple[str, str]] = []
    for el in form.find_all(["input", "select", "textarea"]):
        name = el.get("name")
        if not name or el.has_attr("disabled"):
            continue
        if el.name == "input":
            if (el.get("type") or "text").lower() in ("checkbox", "radio") and not el.has_attr("checked"):
                continue
            if (el.get("type") or "").lower() in ("button", "submit", "file"):
                continue
            fields.append((name, el.get("value") or ""))
        elif el.name == "textarea":
            fields.append((name, el.get_text()))
        else:
            opts = el.find_all("option")
            chosen = next((o for o in opts if o.has_attr("selected")), opts[0] if opts else None)
            fields.append((name, (chosen.get("value") if chosen and chosen.has_attr("value") else _txt(chosen)) if chosen else ""))
    return fields


def parse_tecnici(markup: str) -> dict:
    """<select id=dipendente> del popup: elenco tecnici e quello proposto di default."""
    soup = BeautifulSoup(markup, "html.parser")
    sel = soup.find("select", id="dipendente")
    out: dict = {"tecnici": [], "predefinito": None}
    if not sel:
        return out
    for o in sel.find_all("option"):
        v = (o.get("value") or "").strip()
        if not v:
            continue
        t = {"id": int(v), "nome": _txt(o)}
        out["tecnici"].append(t)
        if o.has_attr("selected"):
            out["predefinito"] = t
    return out


def parse_new_id(text: str) -> tuple[int | None, str | None]:
    """Risposta di __nuovaprestazione.jsp: '<id>' oppure '<messaggio>_errore_<id>'."""
    text = text.strip()
    errore = None
    if "_errore_" in text:
        errore, text = text.split("_errore_", 1)
        errore = errore.strip() or None
    m = re.fullmatch(r"\s*(\d+)\s*", text)
    return (int(m.group(1)) if m else None), errore


# ---------------------------------------------------------------------------
# Clienti (soggetti/__soggetti_json.jsp)
# ---------------------------------------------------------------------------

def compact_cliente(s: dict) -> dict:
    ind = " ".join(f"{s.get('indirizzo') or ''} {s.get('numerocivico') or ''}".split())
    comune = " ".join(str(s.get("comune") or "").split())
    out = {
        "id": s.get("id"),
        "nome": " ".join(str(s.get("denominazione") or "").split()),
        "indirizzo": f"{ind}, {comune}".strip(", "),
    }
    for k in ("referente", "telefono"):
        v = " ".join(str(s.get(k) or "").split())
        if v:
            out[k] = v
    return out
