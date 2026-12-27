"""Bright Sky (Daten des Deutschen Wetterdienstes): aktuelles Wetter. Schnittstelle: /current_weather.

Ohne Wert gibt es None, nie ein geratenes Wetter. Das Alter (`stand`) prüft der Aufrufer.
Der Standort ist privat: Er geht nur auf etwa 10 km gerundet raus und steht in keinem Fehlertext.
"""
import asyncio
import math
from dataclasses import dataclass
from datetime import datetime

import aiohttp

from ..modelle import zu_berlin
from . import QuelleFehler

URL = "https://api.brightsky.dev/current_weather"
TIMEOUT_S = 10
_LAGE = {"clear-day": "sonne", "clear-night": "sonne",
         "partly-cloudy-day": "heiter", "partly-cloudy-night": "heiter",
         "cloudy": "wolken", "fog": "nebel", "rain": "regen", "sleet": "schnee", "snow": "schnee",
         "hail": "hagel", "thunderstorm": "gewitter"}


@dataclass(frozen=True)
class Wetter:
    lage: str | None  # sonne, heiter, wolken, regen, gewitter, schnee, hagel, nebel
    temp: int | None
    stand: datetime


def _zahl(wert):
    if wert is None:
        return None
    if isinstance(wert, bool) or not isinstance(wert, (int, float)) or not math.isfinite(wert):
        raise ValueError("keine Zahl")
    return wert


def parse(antwort: dict) -> Wetter:
    try:
        roh = antwort["weather"]
        temp, bedeckt = _zahl(roh.get("temperature")), _zahl(roh.get("cloud_cover"))
        icon = roh.get("icon")
        if icon == "wind":  # Wind ist keine Wetterangabe (D-149): die Bewölkung entscheidet
            lage = None if bedeckt is None else "sonne" if bedeckt < 25 else "heiter" if bedeckt < 75 else "wolken"
        else:
            lage = _LAGE.get(icon) if isinstance(icon, str) else None
        return Wetter(lage, None if temp is None else math.floor(temp + 0.5), zu_berlin(roh["timestamp"]))
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as e:
        raise QuelleFehler(f"Bright Sky: unbrauchbare Antwort ({type(e).__name__})") from None


async def hole_wetter(sitzung, lat: float, lon: float, ua: str) -> Wetter:
    params = {"lat": round(lat, 1), "lon": round(lon, 1)}
    async def abruf():
        async with sitzung.get(URL, headers={"User-Agent": ua}, params=params) as r:
            if r.status != 200:
                raise QuelleFehler(f"Bright Sky: HTTP {r.status}")
            return await r.json(content_type=None)

    try:
        antwort = await asyncio.wait_for(abruf(), TIMEOUT_S)  # MicroPython hat kein asyncio.timeout
    except (asyncio.TimeoutError, aiohttp.ClientError, ValueError) as e:  # ValueError: kaputtes JSON
        # from None: die Ursache von aiohttp nennt die URL samt Standort
        raise QuelleFehler(f"Bright Sky: {type(e).__name__}") from None
    return parse(antwort)
