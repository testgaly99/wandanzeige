"""Aufgaben eines Todoist-Projekts (API v1, nur lesen).

Doku: GET /api/v1/projects und GET /api/v1/tasks?project_id=…, beide mit `limit` (höchstens 200)
und `cursor`-Seiten. Der Token geht nur in die Kopfzeile Authorization und nie in Text oder Log.
"""
import logging
from dataclasses import dataclass
from datetime import date, datetime

import aiohttp

from wandanzeige.modelle import BERLIN
from wandanzeige.quellen import QuelleFehler

try:
    from .. import __version__ as VERSION
except ImportError:
    VERSION = "0.1.0"

log = logging.getLogger(__name__)
BASIS = "https://api.todoist.com/api/v1"
MAX_SEITEN = 20  # Schutz vor endlosen Cursorn; 20 x 200 Aufgaben reichen weit


@dataclass(frozen=True)
class Aufgabe:
    titel: str
    faellig: date | None


async def _seiten(sitzung, kopf: dict, pfad: str, params: dict) -> list[dict]:
    """Alle Einträge aller Seiten ('results' und 'next_cursor')."""
    aus, cursor = [], None
    for _ in range(MAX_SEITEN):
        p = {**params, "limit": 200, **({"cursor": cursor} if cursor else {})}
        try:
            async with sitzung.get(f"{BASIS}/{pfad}", headers=kopf, params=p,
                                   timeout=aiohttp.ClientTimeout(total=10)) as r:
                r.raise_for_status()
                if r.status != 200:
                    raise QuelleFehler(f"Todoist: HTTP {r.status}")
                antwort = await r.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as ex:
            raise QuelleFehler(f"Todoist: {type(ex).__name__}") from None
        except ValueError:  # JSONDecodeError und UnicodeDecodeError; die Namen fehlen in MicroPython
            raise QuelleFehler("Todoist: kaputtes JSON") from None
        if not isinstance(antwort, dict) or not isinstance(antwort.get("results"), list):
            raise QuelleFehler("Todoist: Antwort ohne 'results'")
        aus += antwort["results"]
        cursor = antwort.get("next_cursor")
        if not cursor:
            return aus
    raise QuelleFehler("Todoist: zu viele Seiten")


def _tag(roh: str) -> date:
    """Drei Formen: "2027-03-01", "2027-03-01T23:30:00" (schwebend, gilt als Berlin) und mit Z/Versatz (nach Berlin)."""
    if len(roh) == 10:
        return date.fromisoformat(roh)
    t = datetime.fromisoformat(roh.replace("Z", "+00:00"))
    return t.date() if t.tzinfo is None else t.astimezone(BERLIN).date()


def _aufgabe(e) -> Aufgabe | None:
    try:
        if e.get("checked") or e.get("is_deleted"):
            return None
        titel, due = e["content"], e.get("due")
        if not isinstance(titel, str):
            raise TypeError("content")
        return Aufgabe(titel.replace("\r", " ").replace("\n", " "),
                       None if due is None else _tag(due["date"]))
    except (KeyError, TypeError, ValueError, AttributeError) as ex:
        raise QuelleFehler(f"Todoist: unbrauchbare Aufgabe ({type(ex).__name__})") from None


async def hole_aufgaben(sitzung, token: str, projekt: str) -> list[Aufgabe]:
    if not token or "\r" in token or "\n" in token:  # kein Aufruf mit Müll in der Kopfzeile
        raise QuelleFehler("Todoist: Token fehlt oder ist unbrauchbar")
    kopf = {"Authorization": f"Bearer {token}", "Accept": "application/json",
            "User-Agent": f"wandanzeige/{VERSION}"}
    gesucht = projekt.strip().casefold()
    ids = [p.get("id") for p in await _seiten(sitzung, kopf, "projects", {})
           if isinstance(p, dict) and isinstance(p.get("name"), str) and p["name"].strip().casefold() == gesucht]
    if not ids or not isinstance(ids[0], str):
        raise QuelleFehler("Todoist: Projekt nicht gefunden")
    roh = await _seiten(sitzung, kopf, "tasks", {"project_id": ids[0]})
    return [a for a in map(_aufgabe, roh) if a is not None]


def sortiere(aufgaben, heute: date) -> list[Aufgabe]:
    """Überfällig, heute, später (nach Datum), ohne Datum; sonst API-Reihenfolge. `heute` ist
    nur für den Aufrufer wichtig: überfällig/heute/später ergeben sich aus dem Datum selbst."""
    return sorted(aufgaben, key=lambda a: (a.faellig is None, a.faellig or heute))
