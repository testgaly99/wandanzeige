"""Sonnenstand, Mondphase, Mondfinsternis und Himmelsfarben für die Pixoo-Ansicht (EB2). Rein: kein Netz, keine Uhr.

Alle Zeitpunkte kommen mit Zeitzone herein.
"""
from datetime import datetime, timedelta, timezone
from math import asin, atan2, cos, degrees, radians, sin

Farbe = tuple[int, int, int]


def sonnenstand(jetzt: datetime, lat: float, lon: float) -> tuple[float, bool]:
    """Höhe der Sonne in Grad (ohne Brechung) und True vor dem Meridiandurchgang. `lon` Ost positiv."""
    # Große Zahlen ganzzahlig (Winkel in Milliardstel Grad) auf einen Umlauf kürzen: der ESP32 rechnet Kommazahlen
    # nur 32 Bit genau, rund 7 Stellen.
    tage, rest = divmod((jetzt - datetime(2000, 1, 1, 12, tzinfo=timezone.utc)) // timedelta(seconds=1), 86400)
    bruch = rest / 86400

    def umlauf(milliardstel_je_tag):
        return tage * milliardstel_je_tag % 360_000_000_000 / 1e9

    g = radians(357.528 + umlauf(985_600_300) + 0.9856003 * bruch)
    laenge = radians(280.460 + umlauf(985_647_400) + 0.9856474 * bruch + 1.915 * sin(g) + 0.020 * sin(2 * g))
    schiefe = radians(23.439 - 0.0000004 * (tage + bruch))
    aufsteigung = degrees(atan2(cos(schiefe) * sin(laenge), cos(laenge)))
    dekl = asin(sin(schiefe) * sin(laenge))
    sternzeit = 280.46061837 + umlauf(985_647_366) + 360.98564736629 * bruch  # 360° je ganzem Tag fallen weg
    winkel = (sternzeit + lon - aufsteigung + 180) % 360 - 180  # Stundenwinkel
    breite = radians(lat)
    hoehe = asin(sin(breite) * sin(dekl) + cos(breite) * cos(dekl) * cos(radians(winkel)))
    return degrees(hoehe), winkel < 0


def mondphase(jetzt: datetime) -> float:
    """0 = Neumond, 0.25 = zunehmender Halbmond, 0.5 = Vollmond, 0.75 = abnehmender Halbmond.

    Mittlerer Mondumlauf ab dem Neumond vom 6.1.2000; auf etwa einen Tag genau.
    """
    sekunden = (jetzt - datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc)) // timedelta(seconds=1)
    umlauf_ms = 2_551_442_877  # 29,530588853 Tage
    return sekunden * 1000 % umlauf_ms / umlauf_ms


# Teilweise und totale Mondfinsternisse mit „Europe“ in der Sichtbarkeit, 2027 bis 2040.
# (Mitte, Dauer der Teilphase in Stunden und Minuten). Die Zeiten sind TD, etwa 70 s vor UTC: vernachlässigt.
# Quelle: „Eclipse Predictions by Fred Espenak, NASA's GSFC“, eclipse.gsfc.nasa.gov/LEdecade/LEdecade2021.html und 2031.
_FINSTERNISSE = (
    ("2028-01-12 04:14:13", 0, 56),
    ("2028-07-06 18:20:57", 2, 21),
    ("2028-12-31 16:53:15", 3, 29),
    ("2029-06-26 03:23:22", 3, 40),
    ("2029-12-20 22:43:12", 3, 33),
    ("2030-06-15 18:34:34", 2, 24),
    ("2032-10-18 19:03:40", 3, 16),
    ("2033-04-14 19:13:51", 3, 35),
    ("2034-09-28 02:47:37", 0, 27),
    ("2035-08-19 01:12:15", 1, 17),
    ("2036-02-11 22:13:06", 3, 22),
    ("2036-08-07 02:52:32", 3, 51),
    ("2037-01-31 14:01:38", 3, 17),
    ("2037-07-27 04:09:53", 3, 12),
    ("2039-06-06 18:54:25", 2, 59),
    ("2039-11-30 16:56:28", 3, 26),
    ("2040-11-18 19:04:41", 3, 40),
)


def finsternis(jetzt: datetime) -> float | None:
    """Verlauf der Teilphase von 0 bis 1, sonst None."""
    for zeit, stunden, minuten in _FINSTERNISSE:
        dauer = timedelta(hours=stunden, minutes=minuten)
        mitte = datetime.fromisoformat(zeit).replace(tzinfo=timezone.utc)
        lauf = (jetzt - (mitte - dauer // 2)) / dauer
        if 0 <= lauf <= 1:
            return lauf
    return None


# (oben, unten, Berge, Kurve)
_MORGEN = ((45, 50, 120), (240, 130, 100), (25, 135, 45), 2.5)
_TAG = ((0, 50, 120), (15, 130, 165), (25, 135, 45), 1.0)
_ABEND = ((65, 35, 110), (250, 115, 40), (25, 130, 45), 2.5)
_NACHT = ((10, 20, 80), (35, 65, 140), (20, 110, 45), 1.0)
_WETTER = {
    "wolken": ((35, 62, 100), (75, 120, 148), (25, 130, 48), 1.0),
    "regen": ((45, 60, 90), (95, 118, 140), (25, 125, 50), 1.0),
    "gewitter": ((38, 36, 72), (80, 82, 115), (22, 112, 48), 1.0),
    "schnee": ((55, 75, 112), (105, 130, 158), (25, 125, 50), 1.0),
    "hagel": ((42, 54, 82), (92, 108, 130), (25, 120, 50), 1.0),
    "nebel": ((70, 82, 98), (125, 138, 148), (45, 125, 65), 1.0),
}


def _misch(a, b, anteil: float):
    """Linear von a (0) nach b (1); a und b sind (oben, unten, Berge, Kurve)."""
    farben = [tuple(x + (y - x) * anteil for x, y in zip(f, g)) for f, g in zip(a[:3], b[:3])]
    return *farben, a[3] + (b[3] - a[3]) * anteil


def palette(hoehe: float, vormittag: bool, lage: str | None) -> tuple[Farbe, Farbe, Farbe, float]:
    """Himmel oben, unten, Berge und Kurve des Verlaufs. `lage` ohne Eintrag in _WETTER ändert nichts."""
    h = max(-8.0, min(8.0, hoehe))
    daemmer = _MORGEN if vormittag else _ABEND
    farben = _misch(_NACHT, daemmer, (h + 8) / 8) if h < 0 else _misch(daemmer, _TAG, h / 8)
    if lage in _WETTER:
        hell = 0.8 + h / 8 * (0.35 if h < 0 else 0.2)  # 0,45 nachts, 0,8 bei 0°, 1 am Tag
        *wetter, kurve = _WETTER[lage]
        wetter = [tuple(x * hell for x in f) for f in wetter]
        farben = _misch(farben, (*wetter, kurve), 0.7)
    # Halbe Werte immer aufrunden; das Epsilon fängt Gleitkomma-Reste wie 31,499999 ab.
    oben, unten, berge = (tuple(int(x + 0.5 + 1e-9) for x in f) for f in farben[:3])
    return oben, unten, berge, farben[3]
