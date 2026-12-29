"""Kalender aus geheimen ICS-Adressen (z. B. Google). Nur lesen, Serientermine über recurring-ical-events.

Zeitregel: alle Werte sind Berlin-Zeiten, sortiert wird über UTC. Ganztägige Termine haben
`beginn` = 0:00 des ersten Tages und `ende` = 0:00 nach dem letzten Tag (wie in ICS, Ende exklusiv).
Die geheime Adresse steht nie in einer Fehlermeldung oder einem Log.
"""
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import aiohttp
import icalendar
import recurring_ical_events

from wandanzeige.modelle import BERLIN, UTC
from wandanzeige.quellen import QuelleFehler

try:
    from .. import __version__ as VERSION
except ImportError:
    VERSION = "0.1.0"

log = logging.getLogger(__name__)
MAX_BYTES = 5_000_000  # eine private ICS ist klein; schützt den Pi-Speicher


@dataclass(frozen=True)
class Termin:
    kalender: str
    titel: str
    beginn: datetime
    ende: datetime
    ganztags: bool


def _berlin(t, tag_beginn: bool = True) -> tuple[datetime, bool]:
    """date -> (0:00 Berlin, True); datetime -> (Berlin, False). Ohne Zeitzone gilt Berlin."""
    if isinstance(t, datetime):
        return (t.replace(tzinfo=BERLIN) if t.tzinfo is None else t.astimezone(BERLIN)), False
    return datetime.combine(t, time(0), BERLIN), True


def _termine_einer_ics(name: str, roh: bytes, fenster: tuple[datetime, datetime]) -> list[Termin]:
    try:
        kal = icalendar.Calendar.from_ical(roh)
        if kal.name != "VCALENDAR":
            raise ValueError("kein VCALENDAR")
        aus = []
        for e in recurring_ical_events.of(kal).between(*fenster):
            if str(e.get("STATUS", "")).strip().upper() == "CANCELLED":  # D-180: nur, was stattfindet
                continue
            beginn, ganztags = _berlin(e.start)
            ende, _ = _berlin(e.end)
            aus.append(Termin(name, str(e.get("SUMMARY", "")).replace("\r", " ").replace("\n", " "),
                              beginn, ende, ganztags))
        return aus
    except Exception as ex:  # icalendar wirft je nach Schaden verschiedene Typen
        raise QuelleFehler(f"Kalender '{name}': ICS nicht lesbar ({type(ex).__name__})") from ex


def termine(ics: list[tuple[str, bytes]], von: date, tage: int) -> list[Termin]:
    """Termine ab `von` (0:00 Berlin) für `tage` Tage, nach Beginn (UTC) sortiert."""
    fenster = (datetime.combine(von, time(0), BERLIN), datetime.combine(von + timedelta(days=tage), time(0), BERLIN))
    alle = [t for name, roh in ics for t in _termine_einer_ics(name, roh, fenster)]
    return sorted(alle, key=lambda t: (t.beginn.astimezone(UTC), t.titel))


async def hole_ics(sitzung, url: str) -> bytes:
    try:
        async with sitzung.get(url, headers={"User-Agent": f"wandanzeige/{VERSION}"},
                               timeout=aiohttp.ClientTimeout(total=15)) as r:
            r.raise_for_status()
            if r.status != 200:
                raise QuelleFehler(f"Kalender: HTTP {r.status}")
            if int(r.headers.get("Content-Length") or 0) > MAX_BYTES:
                raise QuelleFehler("Kalender: Antwort zu groß")
            teile, summe = [], 0
            async for teil in r.content.iter_chunked(65536):  # nie mehr als MAX_BYTES + 1 Teil im Speicher
                summe += len(teil)
                if summe > MAX_BYTES:
                    raise QuelleFehler("Kalender: Antwort zu groß")
                teile.append(teil)
            daten = b"".join(teile)
    except (aiohttp.ClientError, TimeoutError) as ex:  # ohne str(ex): die Meldung enthält die geheime URL
        raise QuelleFehler(f"Kalender: {type(ex).__name__}") from None
    except ValueError:  # kaputte Content-Length
        raise QuelleFehler("Kalender: Antwort unbrauchbar") from None
    if not daten.lstrip().startswith(b"BEGIN:VCALENDAR"):
        raise QuelleFehler("Kalender: Antwort ist keine ICS-Datei")
    return daten
