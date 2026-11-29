"""Scadenze delle manutenzioni periodiche (es. "ogni mese controllare il filtro dell'acqua")."""
import calendar
from datetime import date, timedelta

UNITA = ("giorni", "settimane", "mesi", "anni")


def aggiungi(d: date, ogni: int, unita: str) -> date:
    """d + ogni*unità. Con mesi e anni il giorno si adatta alla fine del mese (31 gen + 1 mese = 28/29 feb)."""
    if ogni < 1:
        raise ValueError("l'intervallo deve essere almeno 1")
    if unita == "giorni":
        return d + timedelta(days=ogni)
    if unita == "settimane":
        return d + timedelta(weeks=ogni)
    if unita == "mesi":
        mesi = d.month - 1 + ogni
        y, m = d.year + mesi // 12, mesi % 12 + 1
    elif unita == "anni":
        y, m = d.year + ogni, d.month
    else:
        raise ValueError(f"unità sconosciuta: {unita}")
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def prossima_dopo(scadenza: date, oggi: date, ogni: int, unita: str, giorno_base: date | None = None) -> date:
    """Prima scadenza successiva a oggi, partendo da `scadenza`.

    Le scadenze saltate (servizio spento a lungo) non generano una segnalazione ciascuna: se ne crea una
    sola e si riparte dalla prossima data futura. Il conto parte da `giorno_base` (la prima scadenza),
    così il 31 del mese resta il 31 anche dopo febbraio."""
    base = giorno_base or scadenza
    k, d = 0, base
    while d <= oggi or d <= scadenza:
        k += 1
        d = aggiungi(base, ogni * k, unita)
    return d


def descrivi(ogni: int, unita: str) -> str:
    if ogni == 1:
        return {"giorni": "ogni giorno", "settimane": "ogni settimana", "mesi": "ogni mese",
                "anni": "ogni anno"}[unita]
    return f"ogni {ogni} {unita}"
