"""Überwachung der Datenquellen (A2.1): fällt eine benötigte Quelle länger als 30 Min. aus, geht
einmal am Tag eine Meldung ans Handy. Rechnen über UTC, der Tag zählt in Berlin."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from .modelle import BERLIN, UTC

GRENZE_MIN = 30


@dataclass(frozen=True)
class Meldung:
    quelle: str
    text: str


def pruefe(quellen_status: list[dict], jetzt: datetime, gemeldet: Optional[set] = None) -> list[Meldung]:
    """quellen_status: [{"name", "ok", "seit" (Beginn des Ausfalls, aware), "benoetigt" (Standard True),
    "titel" (Standard name)}]. `gemeldet` ist das dauerhafte Set aus zustand.json (Marke je Quelle und Tag);
    ohne `gemeldet` kommt die Meldung bei jedem Aufruf."""
    tag = jetzt.astimezone(BERLIN).date().isoformat()
    aus = []
    for q in quellen_status:
        seit = q.get("seit")
        if q["ok"] or not q.get("benoetigt", True) or seit is None:
            continue
        if jetzt.astimezone(UTC) - seit.astimezone(UTC) <= timedelta(minutes=GRENZE_MIN):
            continue
        marke = f"AUSFALL:{q['name']}:{tag}"
        if gemeldet is not None:
            if marke in gemeldet:
                continue
            gemeldet.add(marke)
        titel, zeit = q.get("titel", q["name"]), f"{seit.astimezone(BERLIN):%H:%M} Uhr"
        aus.append(Meldung(q["name"], f"{titel} ist seit {zeit} nicht erreichbar." if q["name"] == "pixoo"  # ein Gerät
                           else f"{titel} liefert seit {zeit} keine Daten."))
    return aus
