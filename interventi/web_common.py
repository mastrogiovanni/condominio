"""Strumenti comuni alle due interfacce: JSON, validazione dei campi, file statici."""
import json
import os
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from aiohttp import web

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STATIC_TYPES = {".css": "text/css", ".js": "text/javascript", ".html": "text/html", ".svg": "image/svg+xml"}
_STATIC_RE = re.compile(r"^[a-z0-9_-]+\.(css|js|svg)$")


def _default(o):
    if isinstance(o, datetime):
        return o.isoformat(timespec="minutes")
    if isinstance(o, date):
        return o.isoformat()
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, (bytes, memoryview)):
        return None
    raise TypeError(type(o).__name__)


def dumps(o) -> str:
    return json.dumps(o, default=_default, ensure_ascii=False)


def ok(data=None, status: int = 200) -> web.Response:
    return web.json_response(data if data is not None else {"ok": True}, status=status, dumps=dumps)


def errore(msg: str, status: int = 400) -> web.Response:
    return web.json_response({"errore": msg}, status=status, dumps=dumps)


def rows(records) -> list[dict]:
    return [dict(r) for r in records]


class Invalido(ValueError):
    pass


async def body(request: web.Request) -> dict:
    try:
        data = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        raise Invalido("richiesta non valida")
    if not isinstance(data, dict):
        raise Invalido("richiesta non valida")
    return data


def testo(v, nome: str, *, obbligatorio=False, max_len=500) -> str:
    if v is None:
        v = ""
    if not isinstance(v, (str, int, float)):
        raise Invalido(f"{nome}: valore non valido")
    v = str(v).strip()
    if obbligatorio and not v:
        raise Invalido(f"{nome}: campo obbligatorio")
    if len(v) > max_len:
        raise Invalido(f"{nome}: massimo {max_len} caratteri")
    return v


def intero(v, nome: str, *, obbligatorio=False, minimo=None, massimo=None) -> int | None:
    if v in (None, ""):
        if obbligatorio:
            raise Invalido(f"{nome}: campo obbligatorio")
        return None
    if isinstance(v, bool):
        raise Invalido(f"{nome}: numero non valido")
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise Invalido(f"{nome}: numero non valido")
    if (minimo is not None and n < minimo) or (massimo is not None and n > massimo) or abs(n) > 2 ** 62:
        raise Invalido(f"{nome}: valore fuori dai limiti")
    return n


def data(v, nome: str, *, obbligatorio=False) -> date | None:
    if v in (None, ""):
        if obbligatorio:
            raise Invalido(f"{nome}: campo obbligatorio")
        return None
    try:
        d = date.fromisoformat(str(v)[:10])
    except ValueError:
        raise Invalido(f"{nome}: data non valida (AAAA-MM-GG)")
    if not 2000 <= d.year <= 2100:
        raise Invalido(f"{nome}: data fuori dai limiti")
    return d


def data_ora(v, nome: str) -> datetime | None:
    """"2026-12-01T09:30" del campo datetime-local: ora locale (Europe/Rome), senza fuso."""
    if v in (None, ""):
        return None
    try:
        d = datetime.fromisoformat(str(v)[:16])
    except ValueError:
        raise Invalido(f"{nome}: data e ora non valide")
    if not 2000 <= d.year <= 2100:
        raise Invalido(f"{nome}: data fuori dai limiti")
    return d.replace(tzinfo=None, second=0, microsecond=0)


def importo(v, nome: str) -> Decimal | None:
    if v in (None, ""):
        return None
    s = str(v).strip().replace("€", "").replace(" ", "")
    if "," in s:  # 1.234,56 all'italiana
        s = s.replace(".", "").replace(",", ".")
    try:
        d = Decimal(s).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise Invalido(f"{nome}: importo non valido")
    if not Decimal("-1e9") < d < Decimal("1e9"):
        raise Invalido(f"{nome}: importo fuori dai limiti")
    return d


def scelta(v, nome: str, valori, *, predefinito=None) -> str:
    if v in (None, "") and predefinito is not None:
        return predefinito
    if v not in valori:
        raise Invalido(f"{nome}: valore non ammesso")
    return v


def booleano(v) -> bool:
    return v is True or v in ("true", "1", 1, "on")


def page(name: str):
    path = os.path.join(STATIC_DIR, name)

    async def handler(request):
        return web.FileResponse(path, headers={"Content-Type": "text/html; charset=utf-8",
                                               "Cache-Control": "no-cache"})
    return handler


async def static(request: web.Request):
    name = request.match_info["name"]
    if not _STATIC_RE.match(name):
        raise web.HTTPNotFound()
    path = os.path.join(STATIC_DIR, name)
    if not os.path.isfile(path):
        raise web.HTTPNotFound()
    ext = os.path.splitext(name)[1]
    return web.FileResponse(path, headers={"Content-Type": STATIC_TYPES[ext] + "; charset=utf-8",
                                           "Cache-Control": "no-cache"})


@web.middleware
async def invalid_middleware(request, handler):
    try:
        return await handler(request)
    except Invalido as e:
        return errore(str(e))
