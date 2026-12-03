"""Stati di una segnalazione e passaggi ammessi.

Ispirati alle "situazioni" di Gestendo (mcp/docs/API_GESTENDO.md): APERTO, APPUNT./SOPRALL.,
PRV. INVIATO/ACCETTATO, INT. PROGRAM., DA RITORNARE, CHIUSO DA FATTURARE, CHIUSO FATTURATO,
INT. PAGATO, ANNULLATO. Ridotti a quello che serve a chi ha pochi interventi e pochi operai.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Stato:
    id: str
    nome: str
    descrizione: str
    colore: str  # nome del colore nella palette dell'interfaccia
    chiuso: bool = False


STATI: dict[str, Stato] = {s.id: s for s in [
    Stato("aperta", "Aperta", "Segnalazione registrata, nessun operaio ancora assegnato", "coral"),
    Stato("assegnata", "Assegnata", "Operaio (o squadra) incaricato", "violet"),
    Stato("sopralluogo", "Sopralluogo", "Appuntamento per il sopralluogo fissato", "amber"),
    Stato("preventivo", "Preventivo", "In attesa del preventivo o della sua accettazione", "amber"),
    Stato("programmata", "Intervento programmato", "Data della riparazione fissata", "violet"),
    Stato("in_lavorazione", "In lavorazione", "Riparazione in corso", "amber"),
    Stato("da_ritornare", "Da ritornare", "Serve un nuovo passaggio dell'operaio", "coral"),
    Stato("completata", "Chiusa da fatturare", "Lavoro eseguito, esito registrato, manca la fattura", "teal"),
    Stato("fatturata", "Chiusa fatturata", "Fattura ricevuta, da pagare", "teal", True),
    Stato("pagata", "Pagata", "Fattura pagata: intervento concluso", "ink", True),
    Stato("annullata", "Annullata", "Segnalazione annullata o non necessaria", "muted", True),
]}

# Stato iniziale di ogni segnalazione
INIZIALE = "aperta"

# Passaggi ammessi: il workflow guida ma non obbliga a passare da tutti gli stati
# (un guasto banale può andare da "assegnata" direttamente a "completata").
PASSAGGI: dict[str, tuple[str, ...]] = {
    "aperta": ("assegnata", "annullata"),
    "assegnata": ("sopralluogo", "programmata", "in_lavorazione", "completata", "aperta", "annullata"),
    "sopralluogo": ("preventivo", "programmata", "in_lavorazione", "completata", "da_ritornare", "annullata"),
    "preventivo": ("programmata", "sopralluogo", "annullata"),
    "programmata": ("in_lavorazione", "completata", "da_ritornare", "annullata"),
    "in_lavorazione": ("completata", "da_ritornare"),
    "da_ritornare": ("programmata", "in_lavorazione", "completata", "annullata"),
    "completata": ("fatturata", "da_ritornare"),
    "fatturata": ("pagata", "completata"),
    "pagata": (),
    "annullata": ("aperta",),
}

# Cosa chiede ogni passaggio, controllato dal server
RICHIEDE_OPERAIO = frozenset({"assegnata", "sopralluogo", "programmata", "in_lavorazione", "da_ritornare"})
RICHIEDE_DATA = frozenset({"sopralluogo", "programmata", "da_ritornare"})  # data e ora dell'appuntamento
RICHIEDE_ESITO = frozenset({"completata"})

PRIORITA = ("bassa", "normale", "alta", "urgente")

CATEGORIE = ("Idraulica", "Elettrico", "Edile", "Ascensore", "Riscaldamento", "Pulizie", "Giardinaggio",
             "Serramenti", "Antincendio", "Fognature", "Altro")

MESTIERI = ("Idraulico", "Elettricista", "Muratore", "Ascensorista", "Termotecnico", "Fabbro", "Imbianchino",
            "Giardiniere", "Impresa di pulizie", "Vetraio", "Antincendio", "Spurghi", "Altro")


class PassaggioNonValido(ValueError):
    pass


def passaggi(stato: str) -> tuple[str, ...]:
    return PASSAGGI.get(stato, ())


def controlla_passaggio(da: str, a: str, *, operaio: bool, data: bool, esito: bool) -> None:
    """Solleva PassaggioNonValido se il passaggio non è ammesso o manca un dato richiesto.

    operaio/data/esito: se la segnalazione (dopo il passaggio) ha un operaio, un appuntamento, un esito."""
    if a not in STATI:
        raise PassaggioNonValido(f"stato sconosciuto: {a}")
    if a not in passaggi(da):
        raise PassaggioNonValido(f"da «{STATI[da].nome}» non si può passare a «{STATI[a].nome}»")
    if a in RICHIEDE_OPERAIO and not operaio:
        raise PassaggioNonValido(f"per «{STATI[a].nome}» serve un operaio assegnato")
    if a in RICHIEDE_DATA and not data:
        raise PassaggioNonValido(f"per «{STATI[a].nome}» serve la data dell'appuntamento")
    if a in RICHIEDE_ESITO and not esito:
        raise PassaggioNonValido(f"per «{STATI[a].nome}» serve l'esito del lavoro")


def descrivi() -> dict:
    """Stati e passaggi per l'interfaccia."""
    return {
        "stati": [{"id": s.id, "nome": s.nome, "descrizione": s.descrizione, "colore": s.colore,
                   "chiuso": s.chiuso, "passaggi": list(passaggi(s.id))} for s in STATI.values()],
        "richiede": {"operaio": sorted(RICHIEDE_OPERAIO), "data": sorted(RICHIEDE_DATA),
                     "esito": sorted(RICHIEDE_ESITO)},
        "priorita": list(PRIORITA),
        "categorie": list(CATEGORIE),
        "mestieri": list(MESTIERI),
    }
