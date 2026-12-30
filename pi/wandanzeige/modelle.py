"""Datenmodelle (Vertrag V1). Die Echtzeit-Regel steht nur in status_aus.

Zeitregel: Rechnen und Vergleichen nur über UTC (`.astimezone(UTC)`), Berlin nur für
Anzeige und Wanduhr-Regeln (z. B. Schlaf ab 01:00). Zeiten mit gleichem tzinfo
rechnet Python in der Wandzeit und ignoriert `fold`, das ist in der Nacht der
Zeitumstellung falsch. Werte bleiben Berlin-Zeiten (`zu_berlin`), nur die Rechnung geht über UTC.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Literal, Optional
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
UTC = timezone.utc


class KontingentErschoepft(Exception):
    """Das Gratis-Kontingent eines Dienstes ist aufgebraucht."""


def zu_berlin(iso: str) -> datetime:
    """ISO-Zeit mit Versatz (auch 'Z') nach Europe/Berlin. Ohne Versatz: ValueError."""
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))  # „Z“ liest MicroPython nicht
    if t.tzinfo is None:
        raise ValueError(f"Zeit ohne Versatz: {iso!r}")
    return t.astimezone(BERLIN)


class Status(Enum):
    PUENKTLICH = "PUENKTLICH"
    VERSPAETET = "VERSPAETET"
    AUSFALL = "AUSFALL"
    KEINE_PROGNOSE = "KEINE_PROGNOSE"


class Ansicht(Enum):
    DASHBOARD = "DASHBOARD"
    ABFAHRTEN = "ABFAHRTEN"
    ROUTE = "ROUTE"
    WARNUNG = "WARNUNG"
    AUSWAHL = "AUSWAHL"
    EINSTELLUNGEN_QR = "EINSTELLUNGEN_QR"
    PASSWORT_CODE = "PASSWORT_CODE"
    SCHLAF = "SCHLAF"
    UHR_WIRD_GESTELLT = "UHR_WIRD_GESTELLT"


def status_aus(soll: datetime, ist: Optional[datetime], echtzeit: bool, ausfall: bool) -> Status:
    """Einzige Stelle der Echtzeit-Regel: ohne Prognose nie PUENKTLICH (D-06)."""
    if ausfall:
        return Status.AUSFALL
    if not echtzeit or ist is None:
        return Status.KEINE_PROGNOSE
    if ist.astimezone(UTC) - soll.astimezone(UTC) >= timedelta(seconds=60):
        return Status.VERSPAETET
    return Status.PUENKTLICH


def verspaetung_min(soll: datetime, ist: datetime) -> int:
    return int((ist.astimezone(UTC) - soll.astimezone(UTC)).total_seconds() // 60)


def minuten_bis(t: datetime, jetzt: datetime) -> int:
    """Volle Minuten ab der laufenden Minute, nie negativ: Anzeige und Alexa nennen so dieselbe Zahl."""
    return max(0, int((t.astimezone(UTC) - jetzt.replace(second=0, microsecond=0).astimezone(UTC)).total_seconds() // 60))


def status_text(status: Status, soll: datetime, ist: Optional[datetime]) -> str:
    if status is Status.AUSFALL:
        return "fällt aus"
    if status is Status.KEINE_PROGNOSE:
        return "keine Prognose"
    if status is Status.VERSPAETET:
        return f"+{verspaetung_min(soll, ist)}"
    return "pünktlich"


@dataclass(frozen=True)
class Abfahrt:
    linie: str
    ziel: str
    art: Literal["zug", "bus"]
    soll: datetime
    ist: Optional[datetime]
    status: Status
    gleis: Optional[str]
    fahrt_id: str


@dataclass(frozen=True)
class Abschnitt:
    art: Literal["zug", "bus", "tram", "ubahn", "fuss", "sonst"]
    linie: Optional[str]
    von: str
    nach: str
    ab_soll: datetime
    ab_ist: Optional[datetime]
    an_soll: datetime
    an_ist: Optional[datetime]
    echtzeit: bool
    ausfall: bool
    fahrt_id: Optional[str]


@dataclass(frozen=True)
class Verbindung:
    abschnitte: tuple[Abschnitt, ...]


@dataclass(frozen=True)
class Ort:
    name: str
    lat: Optional[float]
    lon: Optional[float]
    stop_id: str


def losgehzeit(v: Verbindung, fussweg_min: int) -> datetime:
    """Abfahrt der ersten Fahrt (Ist, sonst Soll) minus Fußweg."""
    for a in v.abschnitte:
        if a.art != "fuss":
            los = (a.ab_ist or a.ab_soll).astimezone(UTC) - timedelta(minutes=fussweg_min)
            return los.astimezone(BERLIN)
    raise ValueError("Verbindung ohne Fahrt")
