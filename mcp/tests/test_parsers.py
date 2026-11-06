"""Test dei parser su frammenti HTML sintetici che riproducono il markup del portale.

I nomi e gli importi sono inventati: non salvare mai pagine reali del portale nel repository
(contengono dati personali dei condomini).
"""

import base64

from cedhouse_mcp import parsers as P

RATE_HTML = """
<select id="otherUser"><option value='AAAAAAAA-0000-0000-0000-000000000001' SELECTED>Rossi Mario</option>
<option value='AAAAAAAA-0000-0000-0000-000000000002'>Bianchi Anna</option></select>
<select id='unita'><option value='U1,U2'>Tutte</option><option value='U1'>7</option></select>
<div class="row no-gutters"><div class="col-auto py-2">
  <span class='h6 rounded bg-gradient-primary shadow text-light px-2'>Ordinaria 2026</span>
  <span class='text-xs text-primary'>Dal 01/01/2026 al 31/12/2026</span>
  <br><span class='text-xs text-info'><b>C/C BANCA - IT 00 X 00000 00000 000000000000</b></span>
</div></div>
<div class="row no-gutters" style="border: 1px solid #eff;">
  <div class="col-1"><span class='text-xs'></span></div><div class="col-2"><span class='text-xs'>Scadenza</span></div>
  <div class="col-3"><span class='text-xs'>Rata</span></div><div class="col-2"><span class='text-xs'>Importo</span></div>
  <div class="col-2"><span class='text-xs'>Versato</span></div><div class="col-2"><span class='text-xs'>Residuo</span></div>
</div>
<div class="row no-gutters" style="background-color:#fff;">
  <div class="col-1 px-1"><span class='text-xs'>7</span></div>
  <div class="col-2 px-1"><span class='text-xs'>15/01/26</span></div>
  <div class="col-3 px-1"><span class='text-xs'>1a rata ordinaria</span><span class='bg-danger text-light text-xs rounded px-2 my-2'>Saldata</span></div>
  <div class="col-2 px-1"><span class='text-xs'>&euro; 1.200,00</span></div>
  <div class="col-2 px-1"><i class='fas fa-info-circle' title="Versamento del 10/01/26 per &euro; 1.000,00 da Rossi MarioVersamento del 20/01/26 per &euro; 200,00 da Rossi Mario"></i> <span class='text-xs'>&euro; 1.200,00</span></div>
  <div class="col-2 px-1"><span class='text-xs'>-</span></div>
</div>
<div class="row no-gutters" style="background-color:#eee;">
  <div class="col-1 px-1"><span class='text-xs'>7</span></div>
  <div class="col-2 px-1"><span class='text-xs'>15/04/26</span></div>
  <div class="col-3 px-1"><span class='text-xs'>2a rata ordinaria</span><span class='bg-danger text-light text-xs rounded px-2 my-2'>Scaduta</span></div>
  <div class="col-2 px-1"><span class='text-xs'>&euro; 500,00</span></div>
  <div class="col-2 px-1"><i class='fas fa-info-circle' title="Versamento del 20/01/26 per &euro; 100,00 da Rossi Mario"></i> <span class='text-xs'>&euro; 100,00</span></div>
  <div class="col-2 px-1"><span class='text-xs'>&euro; 400,00</span></div>
</div>
<div class="row no-gutters" style="background-color:#fff;">
  <div class="col-1 px-1"><span class='text-xs'>7</span></div>
  <div class="col-2 px-1"><span class='text-xs'>15/12/99</span></div>
  <div class="col-3 px-1"><span class='text-xs'>3a rata ordinaria</span><span class='bg-warning text-light text-xs rounded px-2 my-2'>In scadenza</span></div>
  <div class="col-2 px-1"><span class='text-xs'>&euro; 500,00</span></div>
  <div class="col-2 px-1"> <span class='text-xs'>-</span></div>
  <div class="col-2 px-1"><span class='text-xs'>&euro; 500,00</span></div>
</div>
<div class="row no-gutters" style="border: 1px solid #ddd;">
  <div class="col-6 px-1"><span class="text-xs text-primary"><b>Ordinaria 2026</b></span></div>
  <div class="col-2 px-1"><span class='text-xs text-primary'><b>&euro; 2.200,00</b></span></div>
  <div class="col-2 px-1"><span class='text-xs text-primary'><b>&euro; 1.300,00</b></span></div>
  <div class="col-2 px-1"><span class='text-xs text-primary'><b>&euro; 900,00</b></span></div>
</div>
<div class="row no-gutters" style="border: 1px solid #ddd;">
  <div class="col-6 px-1"><span class="text-xs text-primary"><b>Totale Complessivo</b></span></div>
  <div class="col-2 px-1"><span class='text-xs'><b>&euro; 2.200,00</b></span></div>
  <div class="col-2 px-1"><span class='text-xs'><b>&euro; 1.300,00</b></span></div>
  <div class="col-2 px-1"><span class='text-xs'><b>&euro; 900,00</b></span></div>
</div>
"""


def test_money_and_dates():
    assert P.parse_money("€ 1.816,23") == 1816.23
    assert P.parse_money("&euro; -0,51") == -0.51
    assert P.parse_money("-") is None
    assert P.parse_date("15/09/24") == "2024-09-15"
    assert P.parse_date("05/11/2026") == "2026-11-05"
    assert P.parse_date("Saldo") is None


def test_parse_rate_structure():
    r = P.parse_rate(RATE_HTML)
    assert r["soggetto"] == "Rossi Mario"
    assert len(r["gestioni"]) == 1
    g = r["gestioni"][0]
    assert g["gestione"] == "Ordinaria 2026"
    assert g["periodo"] == "Dal 01/01/2026 al 31/12/2026"
    assert g["conto"].startswith("C/C BANCA")
    assert [x["stato"] for x in g["rate"]] == ["Saldata", "Scaduta", "In scadenza"]
    assert g["rate"][0]["descrizione"] == "1a rata ordinaria"
    assert g["rate"][1]["residuo"] == 400.0
    assert g["totale"] == {"importo": 2200.0, "versato": 1300.0, "residuo": 900.0}
    assert r["totale_complessivo"]["residuo"] == 900.0  # non confuso con il totale di gestione


def test_summary_and_payments():
    r = P.parse_rate(RATE_HTML)
    s = P.summarize_rate(r, oggi="2026-11-06")
    assert s["totale_da_pagare"] == 900.0
    assert [x["descrizione"] for x in s["rate_scadute_non_pagate"]] == ["2a rata ordinaria"]
    assert [x["descrizione"] for x in s["prossime_rate"]] == ["3a rata ordinaria"]

    v = P.collect_payments(r)
    assert [x["data"] for x in v] == ["2026-01-20", "2026-01-10"]
    # il bonifico del 20/01 è ripartito su due rate
    assert v[0]["importo"] == 300.0
    assert len(v[0]["imputazioni"]) == 2


def test_doc_tree_and_list():
    tree_html = """<textarea id='txt_folderjsondata'>[{"id":"F1","text":"Detrazione (2)","parent_id":null,
      "level":"0","path":"\\/Detrazione\\/","numdocs":2,"numdocsPermessi":2}]</textarea>"""
    tree = P.parse_doc_tree(tree_html)
    assert tree == [{"id": "F1", "nome": "Detrazione", "percorso": "/Detrazione/", "padre": None, "numero_documenti": 2}]

    list_html = """
    <div class="card border-bottom border-left-primary my-auto"><div class='card-header my-auto'>
      <span class='my-auto rounded bg-primary'><b>16/03/2025</b></span>
      <span class='my-auto rounded bg-warning'><b>Personale</b></span>
      <span class='my-auto rounded bg-warning'><b>Rossi Mario</b></span>
      <span class='my-auto text-xs'>&nbsp;Certificazione Detrazione</span><br>
      <span class='my-auto rounded bg-white'><a onClick="loadMeAllegatoIntervento('A1','Cert.pdf','.pdf','')">Cert.pdf</a></span>
    </div><div class='card-body my-auto'><p>Invio comunicazione.</p></div></div>
    <div class="card border-bottom border-left-primary my-auto"><div class='card-header my-auto'>
      <span class='my-auto rounded bg-primary'><b>01/04/2025</b></span>
      <span class='my-auto rounded bg-warning'><b>Condominio</b></span>
      <span class='my-auto text-xs'>&nbsp;CU2024</span><br>
    </div></div>"""
    docs = P.parse_doc_list(list_html, "Detrazione")
    assert docs[0]["destinatario"] == "Rossi Mario"
    assert docs[0]["titolo"] == "Certificazione Detrazione"
    assert docs[0]["allegati"] == [{"id": "A1", "nome": "Cert.pdf", "estensione": ".pdf"}]
    assert docs[1]["tipo"] == "Condominio" and docs[1]["destinatario"] is None and docs[1]["titolo"] == "CU2024"


def test_decode_attachment():
    payload = base64.b64encode(b"%PDF-1.4 test").decode()
    data, mime = P.decode_attachment(f"\r\n\r\ndata:application/pdf;base64,{payload}")
    assert data == b"%PDF-1.4 test" and mime == "application/pdf"
    assert P.decode_attachment("<html>errore</html>") is None


def test_situazione_contabile_and_welcome():
    html = """<table><thead><tr><th>Vedi</th><th>Soggetto</th><th>Sit. Saldo Rate</th><th>Tot. Rate</th>
      <th>Tot. Rate Scad.</th><th>Vers. Rate</th><th>Tot. Vers.</th><th>Ultimo Vers.</th></tr></thead><tbody>
      <tr><td><a onclick="detRateUser('BBBBBBBB-0000-0000-0000-000000000009');"></a></td><td>Rossi Mario</td>
      <td>&euro; 400,00</td><td>&euro; 2.200,00</td><td>&euro; 1.700,00</td><td>&euro; 1.300,00</td>
      <td>&euro; 1.300,00</td><td>20/01/2026</td></tr></tbody></table>"""
    rows = P.parse_situazione_contabile(html)
    assert rows[0]["id_soggetto"] == "BBBBBBBB-0000-0000-0000-000000000009"
    assert rows[0]["saldo_rate"] == 400.0 and rows[0]["ultimo_versamento"] == "2026-01-20"

    w = P.parse_welcome(
        """<select id="thiscond"><option value='C1' SELECTED>Via Roma 1</option><option value='C2'>Via Milano 2</option></select>
        <a id="userDropdown"><span>UTENTE</span></a> C.F. 80000000000 IT 53 L 03069 03388 100000000001"""
    )
    assert [c["nome"] for c in w["condomini"]] == ["Via Roma 1", "Via Milano 2"]
    assert w["condominio_selezionato"]["id"] == "C1"
    assert w["iban"] == ["IT 53 L 03069 03388 100000000001"]


def test_normalize_name():
    assert P.normalize_name("  Isipse' ") == "isipse"
    assert P.normalize_name("Morosità") == "morosita"


def test_email_soggetto():
    righe = [
        {"Nome": "ROSSI MARIO\nRSSMRA70A01H501U", "Indirizzo": "Via Gramsci 7",
         "Contatti": "Cell. 333 1234567\nmario.rossi@pec.it\nMario.Rossi@Gmail.com", "_id": "x"},
        {"Nome": "ROSSI MARIA\nRSSMRA75A41H501U", "Contatti": "maria@example.it"},
        {"Nome": "BIANCHI ANNA", "Contatti": "Tel. 06 1234567"},
        {"Nome": "VERDI LUCA", "Contatti": "luca@a.it"},
        {"Nome": "VERDI LUCA E PAOLA", "Contatti": "lp@a.it"},
    ]
    assert P.email_soggetto(righe, "Rossi Mario") == "mario.rossi@gmail.com"  # non PEC preferita
    assert P.email_soggetto(righe, "ROSSI MARIA") == "maria@example.it"
    assert P.email_soggetto(righe, "Bianchi Anna") is None  # senza email
    assert P.email_soggetto(righe, "Neri Carlo") is None    # assente
    assert P.email_soggetto(righe, "Verdi Luca") is None    # ambiguo
    assert P.email_soggetto(righe, "") is None
