"""Ansichts-Logik: welche Ansicht zeigt der Bildschirm (Design §6, §11). Rein, ohne Ein-/Ausgabe.

Rechnen und Vergleichen läuft über UTC, Berlin nur für die Wanduhr-Regel (Schlaf ab/bis).
"""
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from typing import Any, Optional

from .modelle import BERLIN, UTC, Ansicht

OVERLAY_DAUER = timedelta(minutes=2)  # Startwert


@dataclass(frozen=True)
class Zustand:
    """Ansichts-Zustand (nicht zu verwechseln mit zustand.json)."""
    uhr_gestellt: bool = True
    warnungen: tuple = ()  # nicht leer = Warnung aktiv
    route: Any = None
    abfahrten_offen: bool = False
    filter: Optional[str] = None
    overlay: Optional[tuple[Ansicht, datetime]] = None  # (AUSWAHL | EINSTELLUNGEN_QR | PASSWORT_CODE, Start)
    geweckt_am: Optional[datetime] = None
    verdraengt: Optional[Ansicht] = None  # Merkhilfe für den Kern; Route/Abfahrten bleiben im Zustand erhalten


def _hhmm(text: str) -> time:
    h, m = text.split(":")
    return time(int(h), int(m))


def ist_schlafenszeit(jetzt: datetime, e: dict, geweckt_am: Optional[datetime]) -> bool:
    """Wanduhr-Fenster [schlaf_ab, spaetestens_wach) in Berlin; ein Wecker im selben Fenster beendet den Schlaf."""
    ab, bis = _hhmm(e["schlaf_ab"]), _hhmm(e["spaetestens_wach"])
    lokal = jetzt.astimezone(BERLIN)
    t = lokal.time().replace(second=0, microsecond=0, tzinfo=None)
    im_fenster = (ab <= t < bis) if ab < bis else (t >= ab or t < bis)
    if not im_fenster:
        return False
    if geweckt_am is None:
        return True
    tag = lokal.date() if t >= ab else lokal.date() - timedelta(days=1)
    beginn = datetime.combine(tag, ab, tzinfo=BERLIN)
    return geweckt_am.astimezone(UTC) < beginn.astimezone(UTC)


def waehle_ansicht(z: Zustand, jetzt: datetime, e: dict) -> Ansicht:
    if not z.uhr_gestellt:
        return Ansicht.UHR_WIRD_GESTELLT
    if z.warnungen:
        return Ansicht.WARNUNG
    if z.overlay is not None:
        art, start = z.overlay
        if jetzt.astimezone(UTC) - start.astimezone(UTC) < OVERLAY_DAUER:
            return art
    if z.route is not None:
        return Ansicht.ROUTE
    if z.abfahrten_offen:
        return Ansicht.ABFAHRTEN
    return Ansicht.SCHLAF if ist_schlafenszeit(jetzt, e, z.geweckt_am) else Ansicht.DASHBOARD


def schlafbeginn(z: Zustand) -> Zustand:
    """Um 01:00 aufrufen: Route und Abfahrten sind von gestern und werden geschlossen."""
    return replace(z, route=None, abfahrten_offen=False, filter=None, verdraengt=None)


def bildschirm_an(ansicht: Ansicht) -> bool:
    return ansicht is not Ansicht.SCHLAF
