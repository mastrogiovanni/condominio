"""Test di parser e costruzione delle query Gestendo, su HTML sintetico (nomi inventati)."""

import pytest

from gestendo_mcp import parsers as P
from gestendo_mcp.client import GestendoClient, GestendoError, Where, split_riferimenti

ROW = """
<div id="div_interventi_inner">
<select onchange="seleziona_pagina()" id="pagina"><option value="0" selected="true">1</option><option value="1">2</option></select>
<div class="box">
  <a href="https://app.gestendo.it/prestazioni/prestazione.jsp?id=101&back=" class="width100">
    <div class="tag color_pulsante float-left">12/2026</div>
    <div style="font-weight: bold"> PERDITA ACQUA - SCALA A
</div>
  </a>
  <div class="clear"></div>
  <div class="width20 float-left"><table>
    <tr><td><input type="checkbox" value="101"></td><td><div class="icona"><img src="x/clienti.png"></div></td><td>Condominio Via Inventata 1</td></tr>
    <tr><td></td><td></td><td><span onclick="x"> Via Inventata  1 Roma
      (RM) </span></td></tr>
  </table></div>
  <div class="width20 float-left"><div class="float-left">
    <div class="tag float-left color_blue">06/11/2026 08:01:47</div>
    <div class="tag float-left orange">09/11/2026</div><div class="tag float-left orange">10:30</div>
    <div class="tag float-left orange">09/11/2026</div><div class="tag float-left orange">12:00</div>
  </div></div>
  <div class="width20 float-left"><div class="tag float-left violet">&euro; 1.234,50</div></div>
  <div class="width20 float-left"><div class="icona"><img src="x/dipendenti.png"></div>
    <div class="float-left">ROSSI  MARIO<br>BIANCHI ANNA<br></div></div>
  <div class="width20 float-left"><div class="tag float-right" style="background-color:#8e1297">PRV. ACCETTATO</div></div>
  <div class="width20 float-left text-align-left"><h6>CATEGORIA</h6> IDRAULICO </div>
  <div class="width20 float-left text-align-left"><h6>CRITICITA' </h6> ALTA </div>
  <div class="width20 float-left text-align-left"><h6>REFERENTE</h6></div>
  <div class="width20 float-left text-align-left"><h6>DATA APERTURA </h6> 04/11/2026 </div>
</div>
</div>
<button class="pulsante situazione color_eee" type="button" id="situazione_1" value="" onclick="seleziona_situazione('1')">APERTO/IN LAVORAZ.</button>
<button class="pulsante situazione color_eee" type="button" id="situazione_26" value="" onclick="seleziona_situazione('26')">ANNULLATO/NULLO</button>
"""


def test_parse_list():
    res = P.parse_list(ROW)
    assert res["pagine"] == 2 and res["pagina"] == 0
    (r,) = res["righe"]
    assert r == {
        "id": 101, "numero": "12/2026", "descrizione": "PERDITA ACQUA - SCALA A",
        "condominio": "Condominio Via Inventata 1", "indirizzo": "Via Inventata 1 Roma (RM)",
        "inserito": "2026-11-06T08:01", "inizio": "2026-11-09T10:30", "fine": "2026-11-09T12:00",
        "importo": 1234.5, "tecnici": ["ROSSI MARIO", "BIANCHI ANNA"], "situazione": "PRV. ACCETTATO",
        "categoria": "IDRAULICO", "criticita": "ALTA", "data_apertura": "2026-11-04",
    }


def test_parse_situazioni():
    assert P.parse_situazioni(ROW) == {"1": "APERTO/IN LAVORAZ.", "26": "ANNULLATO/NULLO"}


FORM = """
<form id="formnuovaprestazione">
  <input type="hidden" name="stato" value="1">
  <input type="date" name="dal_data" value="">
  <input type="hidden" id="cliente" name="cliente" value="7">
  <input type="text" placeholder="Ricerca cliente...">
  <select name="id_indirizzo_intervento"><option value="">Via Inventata 1</option></select>
  <textarea name="descrizione"></textarea>
  <input type="checkbox" name="non_spuntato" value="x">
  <select id="dipendente" name="dipendente"><option value="">Seleziona</option>
    <option value="3">ROSSI MARIO</option><option value="9" selected="true">BIANCHI  ANNA</option></select>
</form>
"""


def test_parse_form_and_tecnici():
    assert P.parse_form(FORM) == [
        ("stato", "1"), ("dal_data", ""), ("cliente", "7"), ("id_indirizzo_intervento", ""),
        ("descrizione", ""), ("dipendente", "9"),
    ]
    t = P.parse_tecnici(FORM)
    assert t["predefinito"] == {"id": 9, "nome": "BIANCHI ANNA"}
    assert [x["id"] for x in t["tecnici"]] == [3, 9]


def test_parse_new_id():
    assert P.parse_new_id(" 7181\n") == (7181, None)
    assert P.parse_new_id("Data non valida_errore_7182") == (7182, "Data non valida")
    assert P.parse_new_id("<html>login</html>") == (None, None)


DETAIL = """
<input type="number" value="12" id="numero"><input type="text" value="" id="lettera"><input type="number" value="2026" id="anno">
<input type="datetime-local" id="datainserimento" value="2026-11-06T08:01:47.0">
<input type="date" id="dal_data" value="2026-11-09"><input type="time" id="dal_orario" value="10:30">
<input type="hidden" id="cliente" value="7">
<div class="valore">Condominio Via Inventata 1</div>
<div class="valore"><a href="https://app.gestendo.it/soggetti/soggetto.jsp?id=7">Scheda Cliente</a></div>
<input type="hidden" id="indirizzo_selezionato" value="Via Inventata  1 Roma ">
<button onclick="modifica_situazione_intervento('1','false','false')">APERTO/IN LAVORAZ.</button>
<button onclick="modifica_situazione_intervento('17','false','false')" style="color:white;background-color:#8e1297">PRV. ACCETTATO</button>
<div class="label">Descrizione</div><div class="valore"><div> PERDITA ACQUA<br>SCALA A</div></div>
<div class="label">Note</div><div class="valore"><div></div></div>
<input type="text" id="libero1" name="libero1" value="IDRAULICO">
<input type="text" id="libero5" name="libero5" value="04/11/2026">
<a href="https://app.gestendo.it/allegati/1/foto.jpg">x</a>
"""


def test_parse_detail():
    d = P.parse_detail(DETAIL)
    assert d["numero"] == "12/2026"
    assert d["id_condominio"] == 7
    assert d["condominio"] == "Condominio Via Inventata 1"
    assert d["situazione"] == "PRV. ACCETTATO"
    assert d["inizio"] == "2026-11-09T10:30"
    assert d["descrizione"] == "PERDITA ACQUA\nSCALA A"
    assert "note" not in d
    assert d["categoria"] == "IDRAULICO" and d["data_apertura"] == "2026-11-04"
    assert d["allegati"] == ["foto.jpg"]


def test_where_escapes_and_validates():
    w = Where().like(["prestazioni.descrizione"], "l'ascensore \\ rotto").eq_int("prestazioni.cliente", "7")
    q = w.build()
    assert "LIKE '%l''ascensore \\\\ rotto%'" in q
    assert "prestazioni.cliente='7'" in q
    assert q.strip().endswith("prestazioni.stato='1'")
    with pytest.raises(ValueError):
        Where().eq_int("prestazioni.cliente", "7' OR 1=1 --")
    with pytest.raises(ValueError):
        Where().ids("prestazioni.id", ["1", "2) OR (1=1"])


def test_riferimenti():
    assert split_riferimenti(["887/2026", "7171", " 5 / 2025 "]) == ([7171], [(887, 2026), (5, 2025)])
    with pytest.raises(GestendoError):
        split_riferimenti(["abc"])
    q = Where().riferimenti([7171], [(887, 2026)]).build()
    assert "(prestazioni.id IN (7171) OR (prestazioni.numero='887' AND prestazioni.anno='2026'))" in q


def test_resolve_situazioni():
    c = GestendoClient("u", "p")
    assert c.resolve_situazioni(["chiusi"]) == ["22", "24", "26", "27", "28"]
    assert c.resolve_situazioni(["aperti"]) == ["1", "6", "7", "9", "10", "13", "14", "17", "21"]
    assert c.resolve_situazioni(["preventivo", "1"]) == ["1", "13", "14", "17"]
    assert c.resolve_situazioni(["sopralluogo"]) == ["6"]
    assert c.resolve_situazioni(["prv"]) == ["13", "14", "17"]
    with pytest.raises(GestendoError):
        c.resolve_situazioni(["inesistente"])


def test_sessione_scaduta():
    import httpx

    def resp(url, text="<html>ok</html>"):
        return httpx.Response(200, text=text, request=httpx.Request("GET", url))

    scaduta = GestendoClient._sessione_scaduta
    assert scaduta(resp("https://app.gestendo.it/errore.jsp?errore=Sessione%20Scaduta"), "")
    login = '<input type="text" id="nomeutente"><input type="password" id="password">'
    assert scaduta(resp("https://app.gestendo.it/index.jsp", login), login)
    assert not scaduta(resp("https://app.gestendo.it/prestazioni/index.jsp"), "<html>ok</html>")
