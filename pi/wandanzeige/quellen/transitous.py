"""Transitous (MOTIS 2): Routen, Ortssuche und Haltestellen-Abfahrten.

Schnittstelle nach openapi.yaml von MOTIS: /api/v6/plan, /api/v1/geocode, /api/v6/stoptimes.
Echtzeit zuerst: Eine Ist-Zeit gibt es nur, wenn der Zeitstempel-Grund (TimestampReason) echt ist
(OBSERVED, PROPAGATED, PREDICTED). Sonst bleibt ab_ist/an_ist/ist None und der Status wird nie
"pünktlich" (die Regel selbst steht nur in modelle.status_aus). Rechnen und Vergleichen nur über UTC.
Nutzungsbedingungen: eindeutiger User-Agent mit repo_url, nur /plan zählt (Kontingent), kein refresh-itinerary.
"""
import asyncio
from datetime import datetime

import aiohttp

from ..modelle import (UTC, Abfahrt, Abschnitt, KontingentErschoepft, Ort, Verbindung,
                       status_aus, zu_berlin)
from . import QuelleFehler

try:
    from .. import __version__ as VERSION
except ImportError:  # ÄNDERUNGSWUNSCH: __init__.py hat noch keine __version__
    VERSION = "0.1.0"

BASIS = "https://api.transitous.org/api"
TIMEOUT_S = 10
_ECHT = {"OBSERVED", "PROPAGATED", "PREDICTED"}  # TimestampReason mit echter Prognose
_ZUG = {"RAIL", "HIGHSPEED_RAIL", "LONG_DISTANCE", "NIGHT_RAIL", "REGIONAL_FAST_RAIL",
        "REGIONAL_RAIL", "SUBURBAN"}


def user_agent(version: str, repo_url: str) -> str:
    if not repo_url or not repo_url.strip():
        raise ValueError("repo_url fehlt: Transitous verlangt eine Kontaktangabe im User-Agent")
    return f"wandanzeige/{version} (+{repo_url.strip()})"


def _art(mode: str) -> str:
    if mode == "WALK":
        return "fuss"
    if mode in ("BUS", "COACH"):
        return "bus"
    if mode == "TRAM":
        return "tram"
    if mode in ("SUBWAY", "METRO"):
        return "ubahn"
    return "zug" if mode in _ZUG else "sonst"


def _ist(zeit, grund, echtzeit_flag):
    """Live-Zeit nur bei echter Prognose. Ohne Grund im Datensatz gilt das Echtzeit-Flag."""
    if not zeit:
        return None
    echt = (grund in _ECHT) if grund is not None else bool(echtzeit_flag)
    return zu_berlin(zeit) if echt else None


def _leg(leg: dict) -> Abschnitt:
    von, nach = leg["from"], leg["to"]
    rt = bool(leg.get("realTime"))
    ab_ist = _ist(leg.get("startTime"), von.get("departureTimestampReason"), rt)
    an_ist = _ist(leg.get("endTime"), nach.get("arrivalTimestampReason"), rt)
    art = _art(leg["mode"])
    return Abschnitt(
        art=art,
        linie=None if art == "fuss" else (leg.get("displayName") or leg.get("routeShortName")),
        von=von["name"], nach=nach["name"],
        ab_soll=zu_berlin(leg["scheduledStartTime"]), ab_ist=ab_ist,
        an_soll=zu_berlin(leg["scheduledEndTime"]), an_ist=an_ist,
        echtzeit=rt and (ab_ist is not None or an_ist is not None),
        ausfall=bool(leg.get("cancelled") or von.get("cancelled") or nach.get("cancelled")),
        fahrt_id=leg.get("tripId"),
    )


def parse_plan(antwort) -> list[Verbindung]:
    """Nur `itineraries`; `direct` (reine Fußwege) wird nicht übernommen."""
    try:
        ergebnis = []
        for it in antwort["itineraries"]:
            legs = it["legs"]
            if not legs:
                raise ValueError("Verbindung ohne Abschnitte")
            ergebnis.append(Verbindung(tuple(_leg(leg) for leg in legs)))
        return ergebnis
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise QuelleFehler(f"Transitous /plan: unbrauchbare Antwort ({e!r})") from e


def _utc_iso(zeit: datetime) -> str:
    if zeit.tzinfo is None:
        raise ValueError("Zeit ohne Zeitzone")
    return zeit.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _place(ort: Ort) -> str:
    if ort.stop_id:
        return ort.stop_id
    if ort.lat is None or ort.lon is None:
        raise ValueError(f"Ort ohne stop_id und Koordinaten: {ort.name!r}")
    return f"{ort.lat},{ort.lon}"


async def _hole(sitzung, pfad: str, params: dict, ua: str):
    async def abruf():
        async with sitzung.get(f"{BASIS}/{pfad}", headers={"User-Agent": ua}, params=params) as r:
            if r.status != 200:
                raise QuelleFehler(f"Transitous {pfad}: HTTP {r.status}")
            return await r.json(content_type=None)

    try:
        return await asyncio.wait_for(abruf(), TIMEOUT_S)  # MicroPython hat kein asyncio.timeout
    except QuelleFehler:
        raise
    except (asyncio.TimeoutError, aiohttp.ClientError, ValueError) as e:  # ValueError: kaputtes JSON
        raise QuelleFehler(f"Transitous {pfad}: {type(e).__name__}") from e


async def plane(sitzung, von: Ort, nach: Ort, zeit: datetime, ankunft: bool, kontingent,
                repo_url: str, jetzt: datetime) -> list[Verbindung]:
    ua = user_agent(VERSION, repo_url)
    params = {"fromPlace": _place(von), "toPlace": _place(nach), "time": _utc_iso(zeit),
              "arriveBy": "true" if ankunft else "false"}
    if not kontingent.darf(jetzt):
        raise KontingentErschoepft(kontingent.name)
    kontingent.zaehle(jetzt)  # zählt auch bei Fehlschlag: die Anfrage geht raus
    return parse_plan(await _hole(sitzung, "v6/plan", params, ua))


def _ort(m: dict) -> Ort:
    name = m["name"]
    gebiet = next((a["name"] for a in m.get("areas") or [] if a.get("default")), None)
    if gebiet and gebiet != name:
        name = f"{name}, {gebiet}"  # unterscheidet gleichnamige Orte für die Auswahl
    return Ort(name, float(m["lat"]), float(m["lon"]), m["id"] if m["type"] == "STOP" else "")


async def suche_ort(sitzung, text: str, repo_url: str) -> list[Ort]:
    ua = user_agent(VERSION, repo_url)
    if not text.strip():
        return []
    antwort = await _hole(sitzung, "v1/geocode", {"text": text.strip(), "language": "de"}, ua)
    try:
        if not isinstance(antwort, list):
            raise TypeError("keine Liste")
        return [_ort(m) for m in antwort]
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise QuelleFehler(f"Transitous /geocode: unbrauchbare Antwort ({e!r})") from e


def _abfahrt(st: dict) -> Abfahrt:
    p = st["place"]
    soll = zu_berlin(p["scheduledDeparture"])
    ist = _ist(p.get("departure"), p.get("departureTimestampReason"), st.get("realTime"))
    weg = bool(st.get("cancelled") or st.get("tripCancelled") or p.get("cancelled"))
    return Abfahrt(
        linie=st.get("displayName") or st.get("routeShortName") or "",
        ziel=st.get("headsign") or (st.get("tripTo") or {}).get("name") or "",
        art="bus" if st["mode"] in ("BUS", "COACH", "TRAM") else "zug",
        soll=soll, ist=ist, status=status_aus(soll, ist, ist is not None, weg),
        gleis=p.get("track") or p.get("scheduledTrack"), fahrt_id=st.get("tripId") or "",
    )


async def hole_abfahrten(sitzung, ort: Ort, jetzt: datetime, repo_url: str) -> list[Abfahrt]:
    """Ausweichweg für Abfahrten. Zählt nicht beim /plan-Kontingent."""
    ua = user_agent(VERSION, repo_url)
    if not ort.stop_id:
        raise ValueError(f"Ort ohne stop_id: {ort.name!r}")
    antwort = await _hole(sitzung, "v6/stoptimes",
                          {"stopId": ort.stop_id, "time": _utc_iso(jetzt), "n": "20"}, ua)
    try:
        return [_abfahrt(st) for st in antwort["stopTimes"]]
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise QuelleFehler(f"Transitous /stoptimes: unbrauchbare Antwort ({e!r})") from e


def _erste_fahrt_ab(v: Verbindung):
    a = next((x for x in v.abschnitte if x.art != "fuss"), v.abschnitte[0])
    return (a.ab_ist or a.ab_soll).astimezone(UTC)


def _an(v: Verbindung):
    a = v.abschnitte[-1]
    return (a.an_ist or a.an_soll).astimezone(UTC)


def plan_a_b(verbindungen, zeit: datetime, ankunft: bool):
    """Ankunft: A = späteste, die bis `zeit` ankommt, B = die davor. Sonst die erste und zweite Abfahrt."""
    if ankunft:
        grenze = zeit.astimezone(UTC)
        reihe = sorted((v for v in verbindungen if _an(v) <= grenze), key=_an, reverse=True)
    else:
        reihe = sorted(verbindungen, key=_erste_fahrt_ab)
    return (reihe[0] if reihe else None, reihe[1] if len(reihe) > 1 else None)
