"""Abfahrten über DB OpenBoards 1.0.3 (POST /departures), Schema aus der OpenAPI-Datei.

Den Takt (höchstens 1 Anfrage pro Sekunde) macht der Kern.
Ohne `transportTypes` liefert OpenBoards nur Schienenverkehr (Spezifikation); Busse sind dort
nicht anfragbar, ein `BUS`-Eintrag wird trotzdem als "bus" gelesen.
"""
import logging
import re
from datetime import timedelta

import aiohttp

from wandanzeige.modelle import UTC, Abfahrt, status_aus, zu_berlin
from wandanzeige.quellen import QuelleFehler

try:
    from .. import __version__ as VERSION
except ImportError:  # wie transitous.py
    VERSION = "0.1.0"

log = logging.getLogger(__name__)
URL = "https://apis.deutschebahn.com/db-api-marketplace/apis/open-boards/v1/departures"
ZEITRAUM_H = 2  # Spezifikation: timeEnd höchstens timeStart + 8 h
MAX_EINTRAEGE = 50  # maxEntriesPerTransportType, Maximum laut Spezifikation


def _eintrag(e: dict) -> Abfahrt:
    try:
        t = e["transport"]
        soll = zu_berlin(e["timeSchedule"])
        echtzeit = e["timeType"] in ("PREVIEW", "REAL")  # SCHEDULE = nur Soll, keine Prognose
        ist = zu_berlin(e["time"]) if echtzeit else None
        ziele = t.get("direction", {}).get("texts") or ["?"]
        gleis = (e.get("platform") or {}).get("name")
        return Abfahrt(
            linie=str((t.get("line") or {}).get("name") or t["journeyDescription"]), ziel=str(ziele[0]), art="bus" if t["type"] == "BUS" else "zug",
            soll=soll, ist=ist, status=status_aus(soll, ist, echtzeit, bool(e.get("cancelled", False))),
            gleis=None if gleis is None else str(gleis), fahrt_id=str(e["journeyId"]))
    except (KeyError, TypeError, ValueError, AttributeError) as ex:
        raise QuelleFehler(f"OpenBoards: unbrauchbarer Eintrag ({ex!r})") from ex


def parse_abfahrten(antwort: dict) -> list[Abfahrt]:
    if not isinstance(antwort, dict) or not isinstance(antwort.get("departures"), list):
        raise QuelleFehler("OpenBoards: Antwort ohne 'departures'")
    roh, aus = antwort["departures"], []
    for e in roh:
        try:
            aus.append(_eintrag(e))
        except QuelleFehler as ex:  # ein kaputter Eintrag verwirft nicht die ganze Tafel
            log.warning("%s", ex)
    if roh and not aus:
        raise QuelleFehler("OpenBoards: kein Eintrag lesbar")
    return aus


def anfrage(zugang: dict, station: str, jetzt) -> tuple[dict, dict]:
    """Kopfzeilen und Body der Abfrage; auch das Probe-Skript nutzt sie."""
    kopf = {"DB-Client-ID": zugang["db_client_id"], "DB-Api-Key": zugang["db_api_key"],
            "Accept": "application/vnd.de.db.ris+json",
            "User-Agent": f"wandanzeige/{VERSION}"}
    start = jetzt.astimezone(UTC)
    body = {"stopPlaceOrStation": {"evaNumbers": [station]},
            "timeWindow": {"timeStart": start.isoformat(),
                           "timeEnd": (start + timedelta(hours=ZEITRAUM_H)).isoformat()},
            "maxEntriesPerTransportType": MAX_EINTRAEGE}
    return kopf, body


async def hole_abfahrten(sitzung, zugang: dict, station: str, jetzt) -> list[Abfahrt]:
    kopf, body = anfrage(zugang, station, jetzt)
    try:
        async with sitzung.post(URL, headers=kopf, json=body, timeout=aiohttp.ClientTimeout(total=10)) as r:
            r.raise_for_status()
            if r.status != 200:
                raise QuelleFehler(f"OpenBoards: HTTP {r.status}")
            antwort = await r.json(content_type=None)  # Antwort-Typ ist application/vnd.de.db.ris+json
    except (aiohttp.ClientError, TimeoutError) as ex:  # asyncio.TimeoutError ist TimeoutError
        raise QuelleFehler(f"OpenBoards: {type(ex).__name__}") from ex
    except ValueError as ex:  # JSONDecodeError und UnicodeDecodeError; die Namen fehlen in MicroPython
        raise QuelleFehler("OpenBoards: kaputtes JSON") from ex
    return parse_abfahrten(antwort)


def linie_norm(s: str) -> str:
    """„s 9“, „S. 9“, „S-9“ → "S9": Alexa schreibt Liniennamen nicht immer wie die Quelle."""
    return "".join(c for c in s if c not in " .-").upper()


def filtere(abfahrten, linien, filter):
    """filter: None (nur die gewählten Linien, leer = alle), "zug", "bus", "sbahn" oder eine Linie."""
    if filter in (None, "zug", "bus", "sbahn"):
        aus = [a for a in abfahrten if not linien or a.linie in linien]
        if filter:
            aus = [a for a in aus if a.art == ("bus" if filter == "bus" else "zug")]
        if filter == "sbahn":
            aus = [a for a in aus if re.match(r"S\d", linie_norm(a.linie))]
    else:
        aus = [a for a in abfahrten if linie_norm(a.linie) == linie_norm(filter)]
    return sorted(aus, key=lambda a: a.soll.astimezone(UTC))
