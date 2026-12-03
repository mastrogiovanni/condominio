"""Riga di comando per Gestendo: le stesse funzioni del server MCP, per l'uso a mano.

Esempi:
  gestendo condomini pirandello
  gestendo crea "Pirandello 9" "Perdita acqua scala B piano 2" --categoria idraulico --criticita alta
  gestendo stato 887/2026 873/2026
  gestendo cerca --condominio "Casal Bianco" --situazione aperti
  gestendo dettaglio 887/2026 --relazione
  gestendo novita
Aggiungere --json per l'output grezzo.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

from mcp.server.mcpserver.exceptions import ToolError

from . import server as S


def _riga(r: dict) -> str:
    quando = r.get("inizio", "")
    if r.get("fine") and r.get("fine") != r.get("inizio"):
        quando += f" → {r['fine']}"
    cond = f"{r['condominio']} | " if r.get("condominio") else ""
    return f"{r.get('numero', ''):>9}  {r.get('situazione', '') or '':<20} {cond}{r.get('descrizione', '')}" + (
        f"  [{quando}]" if quando else "")


def _stampa(cmd: str, res: dict) -> None:
    if cmd == "condomini":
        for c in res["condomini"]:
            print(f"{c['id']:>6}  {c['nome']:<40} {c['indirizzo']}")
    elif cmd == "tecnici":
        pred = (res.get("predefinito") or {}).get("id")
        for t in res["tecnici"]:
            print(f"{t['id']:>6}  {t['nome']}{'  (predefinito)' if t['id'] == pred else ''}")
    elif cmd == "cerca":
        if res.get("condominio"):
            print(f"Condominio {res['condominio']}")
        for r in res["interventi"]:
            print(_riga(r))
        print(f"-- pagina {res['pagina'] + 1} di {res['pagine']}")
    elif cmd == "stato":
        for r in res["interventi"]:
            print(_riga(r) + ("  (chiuso)" if r.get("chiuso") else ""))
        for n in res.get("non_trovati", []):
            print(f"{n:>9}  non trovato")
    elif cmd == "novita":
        if res.get("primo_controllo"):
            print(res["nota"], f"({res['interventi_memorizzati']} interventi)")
            return
        if not res["nuovi"] and not res["cambiati"]:
            print(f"Nessuna novità ({res['controllati']} interventi controllati).")
        for r in res["nuovi"]:
            print("NUOVO   " + _riga(r))
        for r in res["cambiati"]:
            print("CAMBIATO" + _riga(r))
            for k, v in r["modifiche"].items():
                print(f"{'':>12}{k}: {v['prima']} → {v['ora']}")
    elif cmd == "crea":
        if res.get("possibile_duplicato"):
            print("Non creato: esiste già un intervento aperto simile (usare --forza per crearlo comunque):")
            for r in res["possibile_duplicato"]:
                print(_riga(r))
        elif res.get("creato"):
            print(f"Creato l'intervento {res.get('numero', '')} (id {res['id']}) - {res.get('situazione', '')}")
            if res.get("avviso_gestendo"):
                print("Avviso di Gestendo:", res["avviso_gestendo"])
        else:
            for k, v in res["anteprima"].items():
                print(f"{k:>15}: {v}")
    else:
        for k, v in res.items():
            if isinstance(v, list):
                v = ", ".join(map(str, v))
            if isinstance(v, str) and "\n" in v:
                print(f"{k}:\n{v}\n")
            else:
                print(f"{k:>15}: {v}")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gestendo", description="Interventi su Gestendo (app.gestendo.it).")
    p.add_argument("--json", action="store_true", help="output JSON")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("condomini", help="elenco dei condomini")
    s.add_argument("cerca", nargs="?")
    sub.add_parser("tecnici", help="elenco dei tecnici")

    s = sub.add_parser("cerca", help="cerca interventi")
    s.add_argument("--condominio")
    s.add_argument("--situazione", action="append", help="aperti, chiusi, nome o id (ripetibile)")
    s.add_argument("--testo")
    s.add_argument("--tecnico")
    s.add_argument("--dal", help="inseriti dal AAAA-MM-GG")
    s.add_argument("--al", help="inseriti al AAAA-MM-GG")
    s.add_argument("--ordine", default="numero", choices=["numero", "modifica", "inserimento", "inizio"])
    s.add_argument("--pagina", type=int, default=1)

    s = sub.add_parser("stato", help="stato di uno o più interventi (numero 887/2026 o id)")
    s.add_argument("interventi", nargs="+")

    s = sub.add_parser("dettaglio", help="tutti i dati di un intervento")
    s.add_argument("intervento")
    s.add_argument("--relazione", action="store_true", help="includi la relazione tecnica")
    s.add_argument("--allegati", action="store_true", help="includi i nomi degli allegati")

    s = sub.add_parser("novita", help="interventi nuovi o cambiati dall'ultimo controllo")
    s.add_argument("--pagine", type=int, default=1)

    s = sub.add_parser("crea", help="segnala un guasto creando un intervento")
    s.add_argument("condominio")
    s.add_argument("descrizione")
    s.add_argument("--categoria", help="IDRAULICO, ELETTRICO, FABBRILE, EDILE...")
    s.add_argument("--criticita", help="BASSA, MEDIA, ALTA")
    s.add_argument("--referente", help="persona e telefono sul posto")
    s.add_argument("--amministratore")
    s.add_argument("--tecnico")
    s.add_argument("--inizio", help="AAAA-MM-GG[THH:MM]")
    s.add_argument("--fine", help="AAAA-MM-GG[THH:MM]")
    s.add_argument("--forza", action="store_true", help="crea anche se esiste un intervento simile")
    s.add_argument("--anteprima", action="store_true", help="mostra cosa verrebbe creato, senza crearlo")
    s.add_argument("-y", "--yes", action="store_true", help="non chiedere conferma")
    return p


async def _run(a: argparse.Namespace) -> dict:
    if a.cmd == "condomini":
        return await S.elenco_condomini(a.cerca)
    if a.cmd == "tecnici":
        return await S.elenco_tecnici()
    if a.cmd == "cerca":
        return await S.cerca_interventi(
            condominio=a.condominio, situazione=a.situazione, testo=a.testo, tecnico=a.tecnico,
            inseriti_dal=a.dal, inseriti_al=a.al, ordinamento=a.ordine, pagina=max(a.pagina - 1, 0))
    if a.cmd == "stato":
        return await S.stato_interventi(a.interventi)
    if a.cmd == "dettaglio":
        return await S.dettaglio_intervento(a.intervento, a.relazione, a.allegati)
    if a.cmd == "novita":
        return await S.aggiornamenti_interventi(a.pagine)
    if a.cmd == "crea":
        if S.SOLA_LETTURA:
            raise ToolError("GESTENDO_SOLA_LETTURA è attivo: creazione disabilitata.")
        kw = dict(condominio=a.condominio, descrizione=a.descrizione, categoria=a.categoria,
                  criticita=a.criticita, referente=a.referente, amministratore=a.amministratore,
                  tecnico=a.tecnico, inizio=a.inizio, fine=a.fine, forza=a.forza)
        prova = await S.crea_intervento(**kw, anteprima=True)
        if a.anteprima or prova.get("possibile_duplicato"):
            return prova
        if not a.yes:
            _stampa("crea", prova)
            if input("Creare l'intervento? [s/N] ").strip().lower() not in ("s", "si", "sì", "y", "yes"):
                return {"creato": False, "anteprima": {"esito": "annullato"}}
        # il controllo duplicati è già stato fatto nell'anteprima
        return await S.crea_intervento(**{**kw, "forza": True})
    raise SystemExit(f"comando sconosciuto: {a.cmd}")


async def _run_and_close(a: argparse.Namespace) -> dict:
    try:
        return await _run(a)
    finally:
        if S._client is not None:
            await S._client.aclose()


def main() -> None:
    logging.basicConfig(level=logging.WARNING, force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    argv = sys.argv[1:]
    as_json = "--json" in argv  # accettato prima o dopo il sottocomando
    a = _parser().parse_args([x for x in argv if x != "--json"])
    a.json = as_json
    try:
        res = asyncio.run(_run_and_close(a))
    except ToolError as e:
        print(f"Errore: {e}", file=sys.stderr)
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        sys.exit(130)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        _stampa(a.cmd, res)


if __name__ == "__main__":
    main()
