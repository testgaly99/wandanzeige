"""Kern (A2.1, V6): Takt, Zustand, Neustart, Abrufe, Warnungen. Echte Quellmodule mit FakeSitzung und
synthetischen Daten, Ausgänge als Attrappe. Kein Netz, Server nur auf Port 0."""
import asyncio
import copy
import dataclasses
import json
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from conftest import FakeSitzung
from wandanzeige import ausgaenge, befehle, einstellungen as ein
from wandanzeige.einstellungen import STANDARD
from wandanzeige.einstellungen_api import routen
from wandanzeige.kern import Kern, brauche_abruf, echte_quellen, veraltet
from wandanzeige.modelle import BERLIN, UTC, Abfahrt, Ansicht, Ort, status_aus
from wandanzeige.pixoo import Pixoo, PixooAttrappe
from wandanzeige.quellen import QuelleFehler
from wandanzeige.quellen.transitous import parse_plan
from wandanzeige.quellen.wetter import Wetter
from wandanzeige.warnungen import HINWEIS_VOICE_MONKEY

OB = "https://apis.deutschebahn.com/db-api-marketplace/apis/open-boards/v1/departures"
TR = "https://api.transitous.org/api"
PLAN, STOPTIMES, GEOCODE = f"{TR}/v6/plan", f"{TR}/v6/stoptimes", f"{TR}/v1/geocode"
PROJEKTE, AUFGABEN = "https://api.todoist.com/api/v1/projects", "https://api.todoist.com/api/v1/tasks"
K1, K2 = "https://example.invalid/k1.ics", "https://example.invalid/k2.ics"
HEIM = {"name": "Musterhausen", "lat": 50.0, "lon": 10.0, "stop_id": "syn_stop_a"}
ZIEL = Ort("Musterhausen Nord", 50.1, 10.1, "syn_stop_n")
EINST = {"heimat": HEIM, "openboards_station": "8000000", "fussweg_min": 8,
         "repo_url": "https://example.invalid/repo", "spaetestens_wach": "06:00",
         "abfahrten_quellen": {"zug": "openboards", "bus": "openboards"},
         "voice_monkey_geraete": {"lampen": "g-lampen", "ansage": "g-ansage"}}
GEHEIM = {"db_client_id": "test-id", "db_api_key": "test-key", "ntfy_thema": "test-thema",
          "voice_monkey_token": "test-token-123"}


def r(c):
    return asyncio.run(c)


def hm(h, m, s=0, tag=1):
    return datetime(2027, 3, tag, h, m, s, tzinfo=BERLIN)


async def gesendet(k):
    """Wartet, bis die Sende-Aufgabe des Pixoo fertig ist (der Takt wartet nie darauf)."""
    if k._pixoo_aufgabe is not None:
        await k._pixoo_aufgabe


async def takt(k, jetzt):
    await k.takt(jetzt)
    await gesendet(k)


async def speichere(k, teil):
    await k.speichere_einstellungen(teil)
    await gesendet(k)


def unter(tmp_path, name):
    (tmp_path / name).mkdir()
    return tmp_path / name


def itin(ab, delay=0, ausfall=False, trip="t1", echt=True, fuss=True):
    """Verbindung: 8 Min. Fußweg (nur mit fuss=True), dann S9 (24 Min.). ab = 'HH:MM' Soll-Abfahrt am 1.3.2027."""
    h, m = map(int, ab.split(":"))
    soll = hm(h, m)
    ist = soll + timedelta(minutes=delay)
    an, an_ist = soll + timedelta(minutes=24), ist + timedelta(minutes=24)
    grund = "PREDICTED" if echt else "NO_RT_DATA"
    iso = lambda t: t.isoformat()  # noqa: E731
    gehen = [{"mode": "WALK", "startTime": iso(soll - timedelta(minutes=8)), "endTime": iso(soll),
              "scheduledStartTime": iso(soll - timedelta(minutes=8)), "scheduledEndTime": iso(soll),
              "realTime": False, "from": {"name": "Musterhausen Start", "lat": 50.0, "lon": 10.0},
              "to": {"name": "Musterhausen Mitte", "lat": 50.01, "lon": 10.01, "stopId": "syn_stop_a"}}]
    return {"legs": (gehen if fuss else []) + [
        {"mode": "SUBURBAN", "startTime": iso(ist), "endTime": iso(an_ist),
         "scheduledStartTime": iso(soll), "scheduledEndTime": iso(an), "realTime": echt,
         "tripId": trip, "routeShortName": "S9", "displayName": "S9", "cancelled": ausfall,
         "from": {"name": "Musterhausen Mitte", "stopId": "syn_stop_a", "departure": iso(ist),
                  "scheduledDeparture": iso(soll), "departureTimestampReason": grund, "cancelled": ausfall},
         "to": {"name": "Musterhausen Nord", "stopId": "syn_stop_n", "arrival": iso(an_ist),
                "scheduledArrival": iso(an), "arrivalTimestampReason": grund, "cancelled": ausfall}}]}


def itin_umstieg(ab):
    """Wie itin, aber mit Umstieg: S9 bis Umsteigehausen, dort 4 Min. später Bus 999 (Abfahrt ab + 28 Min.)."""
    d = itin(ab)
    soll = hm(*map(int, ab.split(":"))) + timedelta(minutes=28)
    bis = soll + timedelta(minutes=20)
    iso = lambda t: t.isoformat()  # noqa: E731
    d["legs"][1]["to"] = {**d["legs"][1]["to"], "name": "Umsteigehausen", "stopId": "syn_stop_u"}
    d["legs"].append({
        "mode": "BUS", "startTime": iso(soll), "endTime": iso(bis), "scheduledStartTime": iso(soll),
        "scheduledEndTime": iso(bis), "realTime": True, "tripId": "tb9", "routeShortName": "999",
        "displayName": "999", "cancelled": False,
        "from": {"name": "Umsteigehausen", "stopId": "syn_stop_u", "departure": iso(soll),
                 "scheduledDeparture": iso(soll), "departureTimestampReason": "PREDICTED"},
        "to": {"name": "Musterhausen Nord", "stopId": "syn_stop_n", "arrival": iso(bis),
               "scheduledArrival": iso(bis), "arrivalTimestampReason": "PREDICTED"}})
    return d


def taktet(a, von, bis, schritt_s=30):
    """Ruft `takt` von `von` bis `bis` (einschließlich) im Abstand `schritt_s` auf."""
    async def lauf():
        t = von
        while t <= bis:
            await takt(a.kern, t)
            t += timedelta(seconds=schritt_s)
    r(lauf())


def plan_antwort(*itins):
    return {"itineraries": list(itins), "direct": []}


class _Inhalt:
    def __init__(self, b):
        self.b = b

    async def iter_chunked(self, n):
        yield self.b


class Sitzung(FakeSitzung):
    """FakeSitzung, dessen GET-Antworten auch `content.iter_chunked` haben (für ICS)."""

    def get(self, url, headers=None, params=None, **k):
        ctx = super().get(url, headers=headers, params=params, **k)
        ctx._antwort.content = _Inhalt(ctx._antwort._daten or b"")
        return ctx

    def urls(self, anfang):
        return [a for a in self.aufrufe if a["url"].startswith(anfang)]


class WetterFake:
    """Test-Quelle: `wert` ist die Antwort, eine Ausnahme wird geworfen. `aufrufe` = (lat, lon, ua)."""

    def __init__(self):
        self.wert, self.aufrufe = Wetter("sonne", 12, hm(11, 30)), []

    async def hole_wetter(self, sitzung, lat, lon, ua):
        self.aufrufe.append((lat, lon, ua))
        if isinstance(self.wert, BaseException):
            raise self.wert
        return self.wert


class Aufbau:
    def __init__(self, tmp_path, einst=None, geheim=None, uhr_gestellt=True, **kw):
        self.pfad = tmp_path / "zustand.json"
        self.einst = {**copy.deepcopy(STANDARD), **copy.deepcopy(EINST), **(einst or {})}
        self.geheim = {**GEHEIM, **(geheim or {})}
        self.sitz, self.aus, self.kw = Sitzung(), ausgaenge.Attrappe(), kw
        self.wetter = WetterFake()
        self.kern = self._kern(uhr_gestellt)

    def _kern(self, uhr_gestellt):
        q = echte_quellen()
        q.wetter = self.wetter
        return Kern(copy.deepcopy(self.einst), dict(self.geheim), self.pfad, q, self.aus,
                    uhr_gestellt, sitzung=self.sitz, **self.kw)

    def neustart(self, uhr_gestellt=True):
        self.kern = self._kern(uhr_gestellt)
        return self.kern

    def handys(self):
        return [p for p in self.aus.protokoll if p[0] == "handy"]

    def monkeys(self):
        return [p for p in self.aus.protokoll if p[0] == "voice_monkey"]


def mit_plan(tmp_path, *itins, **kw):
    a = Aufbau(tmp_path, **kw)
    a.sitz.antworte(PLAN, json=plan_antwort(*itins))
    return a


def route_gestartet(tmp_path, **kw):
    a = mit_plan(tmp_path, itin("12:17"), itin("12:37", trip="t2"), **kw)
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    assert a.kern.starte_route(hm(11, 30)) is True
    return a


# --- brauche_abruf, veraltet -------------------------------------------------
E = copy.deepcopy(STANDARD)
J = hm(11, 30)


def vor(sekunden):
    return J - timedelta(seconds=sekunden)


def test_abfahrten_nur_sichtbar_oder_bei_warnung_alle_60_s():
    assert not brauche_abruf("abfahrten", Ansicht.DASHBOARD, None, J, E)  # V-05
    assert not brauche_abruf("abfahrten", Ansicht.ROUTE, None, J, E)
    assert brauche_abruf("abfahrten", Ansicht.ABFAHRTEN, None, J, E)
    assert brauche_abruf("abfahrten", Ansicht.WARNUNG, vor(60), J, E)
    assert not brauche_abruf("abfahrten", Ansicht.ABFAHRTEN, vor(59), J, E)


def test_kalender_15_min_todos_5_min():
    assert brauche_abruf("kalender", Ansicht.DASHBOARD, None, J, E)
    assert not brauche_abruf("kalender", Ansicht.DASHBOARD, vor(14 * 60 + 59), J, E)
    assert brauche_abruf("kalender", Ansicht.DASHBOARD, vor(15 * 60), J, E)
    assert not brauche_abruf("todos", Ansicht.DASHBOARD, vor(299), J, E)
    assert brauche_abruf("todos", Ansicht.DASHBOARD, vor(300), J, E)


def test_offene_route_alle_5_min():
    assert brauche_abruf("route", Ansicht.ROUTE, vor(300), J, E)
    assert not brauche_abruf("route", Ansicht.ROUTE, vor(299), J, E)


@pytest.mark.parametrize("quelle", ["abfahrten", "kalender", "todos", "route"])
def test_nachts_nichts_und_ohne_uhr_nichts(quelle):
    assert not brauche_abruf(quelle, Ansicht.SCHLAF, None, J, E)
    assert not brauche_abruf(quelle, Ansicht.UHR_WIRD_GESTELLT, None, J, E)


def test_nachts_mit_warnung_wird_abgerufen():
    assert brauche_abruf("abfahrten", Ansicht.WARNUNG, None, hm(3, 0), E)


def test_veraltet_grenze_3_min():
    assert veraltet(J - timedelta(minutes=3), J, 3) is False
    assert veraltet(J - timedelta(minutes=3, seconds=1), J, 3) is True
    assert veraltet(None, J, 3) is True


def test_veraltet_rechnet_ueber_utc_in_der_umstellungsnacht():
    erster = datetime(2027, 10, 31, 2, 30, tzinfo=BERLIN, fold=0)  # 00:30 UTC
    zweiter = datetime(2027, 10, 31, 2, 20, tzinfo=BERLIN, fold=1)  # 01:20 UTC: 50 Min. später
    assert veraltet(erster, zweiter, 3) is True and veraltet(erster, zweiter, 60) is False
    fruehling = (datetime(2027, 3, 28, 1, 59, tzinfo=BERLIN), datetime(2027, 3, 28, 3, 1, tzinfo=BERLIN))
    assert veraltet(*fruehling, 3) is False  # nur 2 Min. echte Zeit


# --- Takt, Dashboard, Abfahrten ------------------------------------------------
def test_dashboard_ruft_keine_abfahrten_ab(tmp_path, anzeige_vertrag):
    a = Aufbau(tmp_path)
    for s in range(0, 60, 5):
        r(a.kern.takt(hm(11, 30, s)))
    assert a.sitz.aufrufe == []
    d = a.kern.anzeige_daten(hm(11, 30, 55))
    assert d["ansicht"] == "DASHBOARD" and d["abfahrten"] is None
    anzeige_vertrag(d)


def test_zeige_abfahrten_zug_und_vertrag(tmp_path, lade_fixture, anzeige_vertrag):
    a = Aufbau(tmp_path)
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    liste = r(a.kern.zeige_abfahrten("zug", hm(7, 0)))
    assert [x.fahrt_id for x in liste] == ["syn-1", "syn-2"]
    d = a.kern.anzeige_daten(hm(7, 0))
    assert d["ansicht"] == "ABFAHRTEN" and d["abfahrten"]["filter_text"] == "nur Züge"
    z = d["abfahrten"]["zeilen"]
    assert (z[0]["zeit"], z[0]["in_min"], z[0]["status"]) == ("07:10", 10, "PUENKTLICH")
    assert (z[1]["zeit"], z[1]["status"], z[1]["status_text"]) == ("07:35", "VERSPAETET", "+5")
    anzeige_vertrag(d)
    kopf = a.sitz.urls(OB)[0]["kopfzeilen"]
    assert kopf["DB-Client-ID"] == "test-id" and kopf["DB-Api-Key"] == "test-key"
    a.kern.ausblenden(hm(7, 0))
    d = a.kern.anzeige_daten(hm(7, 0))
    assert d["ansicht"] == "DASHBOARD" and d["abfahrten"] is None


@pytest.mark.parametrize("filter, ids, chip", [
    (None, ["syn-3"], "nur Busse"),  # None: der Vertragswert aus befehl_abfahrten.json („nur Busse“)
    ("nur Bus 999", ["syn-3"], "nur Bus 999"), ("NUR bus 999", ["syn-3"], "nur Bus 999"), ("nur 999", ["syn-3"], "nur Bus 999"),
    ("nur Linie S9", ["syn-1", "syn-2"], "nur Zug S9"), ("nur Zug S9", ["syn-1", "syn-2"], "nur Zug S9"), ("nur 998", [], "nur 998"),
    ("nur S9", ["syn-1", "syn-2"], "nur Zug S9"), ("nur Züge", ["syn-1", "syn-2"], "nur Züge"),
    ("nur S-Bahn", ["syn-1", "syn-2"], "nur S-Bahn"), ("s. bahn", ["syn-1", "syn-2"], "nur S-Bahn"),  # D-52
    ("S-Bahnen", ["syn-1", "syn-2"], "nur S-Bahn"), ("nur die Busse", ["syn-3"], "nur Busse"), ("Bus", ["syn-3"], "nur Busse"),
    ("nur S 9", ["syn-1", "syn-2"], "nur Zug S9"), ("s. 9", ["syn-1", "syn-2"], "nur Zug S9"),
    ("die s9", ["syn-1", "syn-2"], "nur Zug S9"), ("nur Linie S 9", ["syn-1", "syn-2"], "nur Zug S9"),
    ("die S-Bahn S9", ["syn-1", "syn-2"], "nur Zug S9"), ("S-Bahn 9", ["syn-1", "syn-2"], "nur Zug S9"),
    ("Buslinie 999", ["syn-3"], "nur Bus 999"), ("Bahn", ["syn-1", "syn-2"], "nur Züge")])
def test_sprachfilter_in_kanonform_findet_die_passenden(tmp_path, lade_fixture, filter, ids, chip):  # A4.4 I2
    if filter is None:
        filter = lade_fixture("vertrag/befehl_abfahrten.json")["slots"]["filter"]
    a = Aufbau(tmp_path)
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    assert [x.fahrt_id for x in r(a.kern.zeige_abfahrten(filter, hm(7, 0)))] == ids
    assert a.kern.anzeige_daten(hm(7, 0))["abfahrten"]["filter_text"] == chip


# Alexa schickt bei Unbekanntem das gesprochene Wort. Nie „fährt nichts“, nur weil ein Wort fremd ist; „die Züge“ ist der Hauptbefehl.
@pytest.mark.parametrize("wort", ["die Züge", "alle Züge", "die Abfahrten", "Regionalzug", "Zug nach Testdorf", "Bus 999 nach Testdorf"])
def test_unbekannter_filter_zeigt_alle_linien(tmp_path, lade_fixture, wort):
    a = Aufbau(tmp_path)
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    assert len(r(a.kern.zeige_abfahrten(wort, hm(7, 0)))) == 3
    assert a.kern.anzeige_daten(hm(7, 0))["abfahrten"]["filter_text"] is None


def stoptimes_bus():
    def eintrag(modus, trip, soll, ist_utc):
        return {"place": {"name": "Musterhausen Mitte", "stopId": "syn_stop_a", "departure": ist_utc,
                          "scheduledDeparture": soll, "departureTimestampReason": "PREDICTED"},
                "mode": modus, "realTime": True, "headsign": "Musterhausen Nord", "tripId": trip,
                "routeShortName": "999", "displayName": "999"}
    return {"stopTimes": [eintrag("BUS", "tb1", "2027-03-01T07:22:00+01:00", "2027-03-01T06:22:00Z"),
                          eintrag("SUBURBAN", "tz1", "2027-03-01T07:05:00+01:00", "2027-03-01T06:05:00Z")]}


def test_quellen_zug_openboards_bus_transitous_mischt_beide(tmp_path, lade_fixture):
    a = Aufbau(tmp_path, einst={"abfahrten_quellen": {"zug": "openboards", "bus": "transitous"}})
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    a.sitz.antworte(STOPTIMES, json=stoptimes_bus())
    liste = r(a.kern.zeige_abfahrten(None, hm(7, 0)))
    assert [x.fahrt_id for x in liste] == ["syn-1", "tb1", "syn-2"]  # Zeit-Reihenfolge, Bus von OpenBoards fehlt
    assert len(a.sitz.urls(OB)) == 1 and len(a.sitz.urls(STOPTIMES)) == 1


def test_zweite_frage_waehrend_des_abrufs_bekommt_dessen_ergebnis(tmp_path, lade_fixture):
    """Der ESP32 braucht Sekunden je Abruf: Wer gleich noch einmal fragt, hörte „keine aktuelle Verbindung“."""
    a = Aufbau(tmp_path, einst={"abfahrten_quellen": {"zug": "openboards", "bus": "transitous"}})
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    a.sitz.antworte(STOPTIMES, json=stoptimes_bus())
    echt = a.kern._abfahrten_von

    async def beide():
        unterwegs, weiter = asyncio.Event(), asyncio.Event()

        async def langsam(q, jetzt):
            unterwegs.set()
            await weiter.wait()
            return await echt(q, jetzt)
        a.kern._abfahrten_von = langsam

        def frage(jetzt):
            return asyncio.create_task(befehle.verarbeite(
                {"id": "1", "intent": "ZuegeZeigen", "slots": {}, "schritt": None, "sitzung": {}}, a.kern, jetzt))
        eins = frage(hm(7, 0))
        await unterwegs.wait()
        zwei = frage(hm(7, 0, 7))
        for _ in range(5):
            await asyncio.sleep(0)
        weiter.set()
        return (await eins)["sprache"], (await zwei)["sprache"]
    eins, zwei = r(beide())
    assert eins == zwei and eins.startswith("Die nächsten Abfahrten")
    assert len(a.sitz.urls(OB)) == 1 and len(a.sitz.urls(STOPTIMES)) == 1  # weiter höchstens eine Anfrage je Minute


FEHLER = [dict(status=429), dict(status=500), dict(fehler=asyncio.TimeoutError()),
          dict(daten=b"{kaputt"), dict(json={}), dict(json={"departures": "x"})]


@pytest.mark.parametrize("fehler", FEHLER)
def test_quelle_faellt_aus_alter_stand_veraltet_ohne_absturz(tmp_path, lade_fixture, anzeige_vertrag, fehler):
    a = Aufbau(tmp_path)
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    r(a.kern.zeige_abfahrten(None, hm(7, 0)))
    a.sitz.antworte(OB, **fehler)
    for minute in (1, 2, 3, 4):
        r(a.kern.takt(hm(7, minute)))
    assert len(a.sitz.urls(OB)) >= 3
    d = a.kern.anzeige_daten(hm(7, 4))
    assert d["frische"]["veraltet"] is True
    assert d["frische"]["text"] == "Keine Verbindung seit 7:00, Daten veraltet"
    assert len(d["abfahrten"]["zeilen"]) == 3  # alter Stand bleibt
    anzeige_vertrag(d)
    assert r(a.kern.zeige_abfahrten(None, hm(7, 4)))  # auch der Befehl stürzt nicht ab
    q = {x["name"]: x for x in a.kern.status(hm(7, 4))["quellen"]}
    assert q["openboards"]["ok"] is False


def test_ohne_zugangsdaten_kein_abruf_und_kein_absturz(tmp_path):
    a = Aufbau(tmp_path, geheim={"db_api_key": ""})
    assert r(a.kern.zeige_abfahrten(None, hm(7, 0))) == []
    assert a.sitz.aufrufe == []


# --- Warnungen, Neustart, Uhr -----------------------------------------------------
def test_warnung_ablauf_und_vertrag(tmp_path, anzeige_vertrag):
    a = route_gestartet(tmp_path)
    r(a.kern.takt(hm(11, 30)))
    assert a.handys() == []
    r(a.kern.takt(hm(11, 57)))
    assert [h[2] for h in a.handys()] == ["Geh um 12:09 los, die S9 fährt um 12:17."]
    assert a.monkeys() == [("voice_monkey", "g-lampen"),
                           ("voice_monkey", "g-ansage", "Geh um 12:09 los, die S9 fährt um 12:17.")]  # D-136
    d = a.kern.anzeige_daten(hm(11, 57, 10))
    assert d["ansicht"] == "WARNUNG"
    w = d["warnung"]
    assert w["losgehen"] == w["plan"]["losgehen"] == "12:09" and w["los_in_min"] == 12
    assert w["text"] == "Geh um 12:09 los, die S9 fährt um 12:17." and w["plan_b_aktiv"] is False
    anzeige_vertrag(d)
    r(a.kern.takt(hm(12, 17)))  # Abfahrt erreicht: ENDE, die Warnung verschwindet
    r(a.kern.takt(hm(12, 17, 5)))
    assert a.kern.anzeige_daten(hm(12, 17, 10))["ansicht"] == "DASHBOARD"  # die Route endete mit dem Start (A4.4-R1)
    assert len(a.handys()) == 1


def test_zwei_ueberwachte_fahrten_reihenfolge_und_danach(tmp_path, anzeige_vertrag):  # A4.4 M7
    a = mit_plan(tmp_path, itin("12:17"), itin("12:27", trip="t2"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    assert a.kern.starte_route(hm(11, 30)) is True  # S9 12:17, los 12:09, Warnung 11:57
    r(a.kern.frage_route(Ort("Musterhausen Ost", 50.2, 10.2, "syn_stop_o"), hm(12, 55), True, True, hm(11, 31)))
    assert a.kern.starte_route(hm(11, 31)) is True and len(a.kern.fahrten) == 2  # Ankunft bis 12:55: S9 12:27
    taktet(a, hm(11, 57), hm(11, 57))
    assert a.kern.anzeige_daten(hm(11, 57, 5))["warnung"]["danach"] == ["danach: S9 um 12:27, los in 22 Min."]
    taktet(a, hm(11, 57, 30), hm(12, 7))  # ab 12:07 warnen beide: zuerst die mit der früheren Losgehzeit
    d = a.kern.anzeige_daten(hm(12, 7, 5))
    w = d["warnung"]
    assert (w["losgehen"], w["los_in_min"], w["danach"]) == ("12:09", 2, ["danach: S9 um 12:27, los in 12 Min."])
    anzeige_vertrag(d)
    taktet(a, hm(12, 7, 30), hm(12, 17))  # die erste fährt um 12:17 ab: jetzt nur noch die zweite
    w = a.kern.anzeige_daten(hm(12, 17, 5))["warnung"]
    assert (w["losgehen"], w["los_in_min"], w["danach"]) == ("12:19", 2, [])
    assert [h[2] for h in a.handys()] == ["Geh um 12:09 los, die S9 fährt um 12:17.",
                                          "Geh um 12:19 los, die S9 fährt um 12:27."]


def test_neustart_meldet_warnung_nicht_doppelt(tmp_path):
    a = route_gestartet(tmp_path)
    r(a.kern.takt(hm(11, 57)))
    assert len(a.handys()) == 1
    k2 = a.neustart()
    r(k2.takt(hm(11, 58)))
    r(k2.takt(hm(12, 0)))
    assert len(a.handys()) == 1 and len(a.monkeys()) == 2
    assert k2.anzeige_daten(hm(12, 0, 5))["ansicht"] == "WARNUNG"


def test_ohne_gestellte_uhr_keine_warnung_dann_mit_uhr(tmp_path, anzeige_vertrag):
    a = route_gestartet(tmp_path)
    r(a.kern.takt(hm(11, 30)))
    n = len(a.sitz.aufrufe)
    k2 = a.neustart(uhr_gestellt=False)
    r(k2.takt(hm(11, 57)))
    assert a.handys() == [] and len(a.sitz.aufrufe) == n
    d = k2.anzeige_daten(hm(11, 57))
    assert d["ansicht"] == "UHR_WIRD_GESTELLT" and d["uhr"]["zeit"] == "--:--"
    assert d["frische"]["text"] == "Uhrzeit wird gestellt" and d["warnung"] is None
    anzeige_vertrag(d)
    k2.uhr_gestellt = True
    r(k2.takt(hm(11, 58)))
    assert len(a.handys()) == 1  # die Fahrt lief weiter


def test_plan_b_bei_ausfall_und_vertrag(tmp_path, anzeige_vertrag):
    a = route_gestartet(tmp_path)
    r(a.kern.takt(hm(11, 57)))
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True), itin("12:37", trip="t2")))
    r(a.kern.takt(hm(12, 0)))
    assert len(a.handys()) == 2 and len(a.monkeys()) == 4
    w = a.kern.anzeige_daten(hm(12, 0, 5))["warnung"]
    assert w["plan_b_aktiv"] is True and w["losgehen"] == w["plan"]["losgehen"] == "12:29"
    assert w["text"].startswith("Die S9 um 12:17 fällt aus.") and "Plan B" in w["text"]
    anzeige_vertrag(a.kern.anzeige_daten(hm(12, 0, 5)))


def test_abfrage_beginnt_bei_soll_der_ersten_offenen_fahrt(tmp_path):
    a = mit_plan(tmp_path, itin("12:17", delay=5, fuss=False), itin("12:37", trip="t2", fuss=False))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    a.kern.starte_route(hm(11, 30))
    for t in (hm(11, 57), hm(11, 59), hm(12, 1)):
        r(a.kern.takt(t))
    zeiten = [x["params"]["time"] for x in a.sitz.urls(PLAN)][1:]
    assert zeiten and set(zeiten) == {"2027-03-01T11:17:00Z"}  # 12:17 Soll, nie früher


def test_start_ohne_stop_id_fragt_ab_beginn_des_fusswegs(tmp_path):  # I2, Ruling A2.1-R3
    a = route_gestartet(tmp_path, einst={"heimat": {**HEIM, "stop_id": ""}})
    r(a.kern.takt(hm(11, 57)))
    p = a.sitz.urls(PLAN)[-1]["params"]
    assert p["fromPlace"] == "50.0,10.0"  # Koordinaten statt Haltestelle
    assert p["time"] == "2027-03-01T11:09:00Z"  # 12:09 = Beginn des Fußwegs, nicht 12:17 (der Zug wäre sonst nicht erreichbar)


def umstieg_aufbau(tmp_path, geocode):
    a = mit_plan(tmp_path, itin_umstieg("12:17"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    a.kern.starte_route(hm(11, 30))
    r(a.kern.takt(hm(11, 57)))  # Warnung
    r(a.kern.takt(hm(12, 17)))  # erste Abfahrt: ab jetzt unterwegs
    a.sitz.antworte(GEOCODE, **geocode)
    return a


STOP_U = [{"type": "STOP", "name": "Umsteigehausen", "id": "syn_stop_u", "lat": 50.2, "lon": 10.2, "areas": []}]


def test_unterwegs_fragt_ab_der_haltestelle_des_umstiegsorts(tmp_path):  # I2
    a = umstieg_aufbau(tmp_path, dict(json=STOP_U))
    assert len(a.handys()) == 1
    r(a.kern.takt(hm(12, 21)))
    p = a.sitz.urls(PLAN)[-1]["params"]
    assert (p["fromPlace"], p["toPlace"], p["time"]) == ("syn_stop_u", "syn_stop_n", "2027-03-01T11:45:00Z")
    r(a.kern.takt(hm(12, 25)))
    assert len(a.sitz.urls(GEOCODE)) == 1  # der Treffer ist gemerkt
    assert a.sitz.urls(PLAN)[-1]["params"]["fromPlace"] == "syn_stop_u"


def itin_bus(ab, trip="tb9", linie="999", ausfall=False):
    """Antwort ab dem Umstiegsort: nur ein Bus Umsteigehausen -> Musterhausen Nord (20 Min.)."""
    soll = hm(*map(int, ab.split(":")))
    bis = soll + timedelta(minutes=20)
    iso = lambda t: t.isoformat()  # noqa: E731
    return {"legs": [{
        "mode": "BUS", "startTime": iso(soll), "endTime": iso(bis), "scheduledStartTime": iso(soll),
        "scheduledEndTime": iso(bis), "realTime": True, "tripId": trip, "routeShortName": linie,
        "displayName": linie, "cancelled": ausfall,
        "from": {"name": "Umsteigehausen", "stopId": "syn_stop_u", "departure": iso(soll),
                 "scheduledDeparture": iso(soll), "departureTimestampReason": "PREDICTED", "cancelled": ausfall},
        "to": {"name": "Musterhausen Nord", "stopId": "syn_stop_n", "arrival": iso(bis),
               "scheduledArrival": iso(bis), "arrivalTimestampReason": "PREDICTED", "cancelled": ausfall}}]}


def test_nach_der_ersten_abfahrt_keine_warnansicht_plan_b_unterwegs_aufs_handy(tmp_path):  # A4.4 I6
    a = umstieg_aufbau(tmp_path, dict(json=STOP_U))
    assert "UNTERWEGS" in a.kern.fahrten[0].gemeldet
    assert a.kern.anzeige_daten(hm(12, 17, 10))["ansicht"] == "DASHBOARD"  # Design §6: endet mit der Abfahrt
    handys, monkeys = len(a.handys()), len(a.monkeys())
    a.sitz.antworte(PLAN, json=plan_antwort(itin_bus("12:45", ausfall=True), itin_bus("12:50", "tb8", "998")))
    r(a.kern.takt(hm(12, 21)))
    assert [h[1] for h in a.handys()[handys:]] == ["Plan B"] and "Bus 998" in a.handys()[-1][2]
    assert len(a.monkeys()) == monkeys  # A4.4 F3: unterwegs keine Lampen und keine Ansage zu Hause
    assert a.kern.anzeige_daten(hm(12, 21, 5))["ansicht"] == "DASHBOARD"


@pytest.mark.parametrize("geocode", [dict(status=500), dict(json=[{"type": "ADDRESS", "name": "Umsteigehausen",
                                                                   "id": "syn_addr_9", "lat": 50.2, "lon": 10.2,
                                                                   "areas": []}])])
def test_unterwegs_ohne_haltestellen_treffer_keine_abfrage_und_kein_ereignis(tmp_path, geocode):  # I2
    a = umstieg_aufbau(tmp_path, geocode)
    plaene, handys, monkeys = len(a.sitz.urls(PLAN)), len(a.handys()), len(a.monkeys())
    r(a.kern.takt(hm(12, 21)))
    assert len(a.sitz.urls(GEOCODE)) == 1
    assert (len(a.sitz.urls(PLAN)), len(a.handys()), len(a.monkeys())) == (plaene, handys, monkeys)
    assert "KEINE_VERBINDUNG" not in a.kern.fahrten[0].gemeldet  # kein Rückfall auf den Startort
    a.sitz.antworte(GEOCODE, json=STOP_U)  # der Fehlversuch wurde nicht gemerkt
    r(a.kern.takt(hm(12, 25)))
    assert len(a.sitz.urls(GEOCODE)) == 2 and a.sitz.urls(PLAN)[-1]["params"]["fromPlace"] == "syn_stop_u"


def test_abfrage_der_ersten_fahrt_startet_an_der_heimatstation(tmp_path):
    a = route_gestartet(tmp_path)
    r(a.kern.takt(hm(11, 57)))
    p = a.sitz.urls(PLAN)[-1]["params"]
    assert (p["fromPlace"], p["toPlace"], p["arriveBy"]) == ("syn_stop_a", "syn_stop_n", "false")


def test_route_heim_false_faehrt_von_ziel_nach_hause(tmp_path):
    a = mit_plan(tmp_path, itin("12:17"))
    r(a.kern.frage_route(ZIEL, None, False, False, hm(11, 30)))
    p = a.sitz.urls(PLAN)[-1]["params"]
    assert (p["fromPlace"], p["toPlace"]) == ("syn_stop_n", "syn_stop_a")
    assert a.kern.starte_route(hm(11, 30))
    r(a.kern.takt(hm(11, 57)))
    p = a.sitz.urls(PLAN)[-1]["params"]
    assert (p["fromPlace"], p["toPlace"]) == ("syn_stop_n", "syn_stop_a")


def test_voice_monkey_pause_hinweis_aufs_handy_einmal(tmp_path):
    a = route_gestartet(tmp_path)
    for _ in range(180):
        a.kern.kontingente["voice_monkey"].zaehle(hm(11, 30))
    r(a.kern.takt(hm(11, 57)))
    assert a.monkeys() == []
    assert [h[2] for h in a.handys()] == ["Geh um 12:09 los, die S9 fährt um 12:17.", HINWEIS_VOICE_MONKEY]
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True), itin("12:37", trip="t2")))
    r(a.kern.takt(hm(12, 0)))
    assert len(a.handys()) == 3  # Plan B, aber kein zweiter Hinweis
    vm = next(k for k in a.kern.status(hm(12, 0))["kontingente"] if k["name"] == "voice_monkey")
    assert vm["stand"] >= vm["stopp_bei"]  # die Einstellungsseite zeigt das über die Kontingentzeile (V5)


def test_lampen_und_ansage_sind_zwei_aufrufe_mit_je_eigenem_darf(tmp_path):
    a = route_gestartet(tmp_path)
    for _ in range(179):
        a.kern.kontingente["voice_monkey"].zaehle(hm(11, 30))
    gerufen, geklappt = [], []

    async def wie_echt(sitzung, token, geraet, kontingent, jetzt, text=None):
        gerufen.append(geraet)
        if not kontingent.darf(jetzt):
            return False
        kontingent.zaehle(jetzt)
        geklappt.append(geraet)
        return True
    a.aus.voice_monkey = wie_echt
    r(a.kern.takt(hm(11, 57)))
    assert gerufen == ["g-lampen", "g-ansage"] and geklappt == ["g-lampen"]


def test_feste_fahrt_wird_geholt_und_pause_entfernt_sie(tmp_path):
    fest = {"name": "Arbeit", "wochentage": [0], "zeit": "12:17", "ankunft": False,
            "ziel": dataclasses.asdict(ZIEL)}
    a = mit_plan(tmp_path, itin("12:17"), einst={"feste_fahrten": [fest]})
    r(a.kern.takt(hm(11, 30)))
    assert [f.id for f in a.kern.fahrten] == ["fest:2027-03-01:Arbeit"]
    assert a.kern.fahrten[0].verbindung is not None  # erste Abfrage lief
    a.kern.pausiere(date(2027, 3, 1), None)
    assert a.kern.fahrten == []
    r(a.kern.takt(hm(11, 31)))
    assert a.kern.fahrten == []  # und kommt am selben Tag nicht wieder
    assert ein.lade_zustand(a.pfad)["pausen"] == {"urlaub_bis": "2027-03-01"}


FEST = {"name": "Arbeit", "wochentage": [0], "zeit": "12:17", "ankunft": False, "ziel": dataclasses.asdict(ZIEL)}


def fest_aufbau(tmp_path, **fest):
    a = mit_plan(tmp_path, itin("12:17"), itin("12:37", trip="t2"), einst={"feste_fahrten": [{**FEST, **fest}]})
    r(a.kern.takt(hm(11, 30)))
    return a


def test_route_beenden_beendet_auch_die_warnung_fester_fahrten_und_sprachbefehle(tmp_path, lade_fixture):  # A4.4 I10
    a = fest_aufbau(tmp_path)
    r(a.kern.takt(hm(11, 57)))
    assert a.kern.anzeige_daten(hm(11, 57, 5))["ansicht"] == "WARNUNG" and len(a.handys()) == 1
    assert a.kern.beende_route(hm(11, 58)) is True
    assert a.kern.fahrten == [] and a.kern.anzeige_daten(hm(11, 58, 5))["ansicht"] == "DASHBOARD"
    r(a.kern.speichere_einstellungen({"feste_fahrten": [FEST]}))  # lädt feste Fahrten sofort neu (M2) ...
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True), itin("12:37", trip="t2")))
    taktet(a, hm(11, 58, 30), hm(12, 20))
    assert a.kern.fahrten == [] and len(a.handys()) == 1 and len(a.monkeys()) == 2  # ... die beendete nicht
    b = Aufbau(unter(tmp_path, "b"))
    b.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    assert r(b.kern.warne_fuer("S9", time(7, 10), hm(6, 45))) is True
    r(b.kern.takt(hm(6, 50)))
    assert b.kern.anzeige_daten(hm(6, 50, 5))["ansicht"] == "WARNUNG" and len(b.handys()) == 1
    assert b.kern.beende_route(hm(6, 51)) is True and b.kern.fahrten == []
    taktet(b, hm(6, 51, 30), hm(7, 15))
    assert len(b.handys()) == 1 and b.kern.anzeige_daten(hm(7, 0))["ansicht"] == "DASHBOARD"


def test_geaenderte_uhrzeit_einer_festen_fahrt_wirkt_sofort_genau_eine_warnung(tmp_path):  # A4.4 M2
    a = fest_aufbau(tmp_path)
    assert a.kern.fahrten[0].verbindung is not None
    r(a.kern.speichere_einstellungen({"feste_fahrten": [{**FEST, "zeit": "12:37"}]}))
    taktet(a, hm(11, 40), hm(12, 20))
    assert [h[2] for h in a.handys()] == ["Geh um 12:29 los, die S9 fährt um 12:37."]
    r(a.kern.speichere_einstellungen({"feste_fahrten": [{**FEST, "zeit": "12:37"}]}))  # nach der Warnung: bleibt
    taktet(a, hm(12, 20, 30), hm(12, 30))
    assert len(a.handys()) == 1 and [f.id for f in a.kern.fahrten] == ["fest:2027-03-01:Arbeit"]


def test_pause_aufheben_laedt_feste_fahrten_sofort_neu(tmp_path):  # A4.4 M2, M14
    a = fest_aufbau(tmp_path)
    a.kern.pausiere(None, date(2027, 3, 1))
    r(a.kern.takt(hm(11, 31)))
    assert a.kern.fahrten == []
    a.kern.pausiere(None, None)  # „Pause beenden“ (Gruppe befehle)
    assert a.kern.pausen == {}
    r(a.kern.takt(hm(11, 32)))
    assert [f.id for f in a.kern.fahrten] == ["fest:2027-03-01:Arbeit"]
    r(a.kern.takt(hm(11, 57)))
    assert [h[2] for h in a.handys()] == ["Geh um 12:09 los, die S9 fährt um 12:17."]


def test_beendete_feste_fahrt_kommt_nach_neuladen_nicht_wieder(tmp_path):  # A4.4 M2 (b): Ankunft nach der letzten Abfahrt
    a = fest_aufbau(tmp_path, zeit="13:00", ankunft=True)  # S9 12:17, an 12:41
    taktet(a, hm(11, 57), hm(12, 18))  # Warnung, ENDE um 12:17, danach aufgeräumt
    assert a.kern.fahrten == [] and len(a.handys()) == 1
    plaene = len(a.sitz.urls(PLAN))
    a.kern.pausiere(None, None)
    taktet(a, hm(12, 18, 30), hm(12, 30))
    assert a.kern.fahrten == [] and len(a.sitz.urls(PLAN)) == plaene and len(a.handys()) == 1
    k2 = a.neustart()  # die Tagesmarke steht in zustand.json
    k2.pausiere(None, None)
    r(k2.takt(hm(12, 31)))
    assert k2.fahrten == []


def warnmeldungen(a):
    """Handy-Texte ohne die Hinweise der Überwachung (Titel „Wandanzeige“)."""
    return [h[2] for h in a.handys() if h[1] != "Wandanzeige"]


def test_feste_ankunftsfahrt_quelle_tot_meldet_spaet_und_warnt_nach_erholung(tmp_path):  # A4.4 R15 (Review I1)
    fest = {**FEST, "zeit": "07:27", "ankunft": True}  # S9 06:48 kommt 07:12 an, echte Warnzeit 06:28
    keine = "Keine Verbindungsdaten, bitte selbst prüfen."
    a = Aufbau(tmp_path, einst={"feste_fahrten": [fest]})
    a.sitz.antworte(PLAN, status=500)
    taktet(a, hm(2, 0), hm(6, 21), 60)
    assert warnmeldungen(a) == [] and a.monkeys() == []  # nicht um 04:07 (Abfrage-Anker −3 h)
    taktet(a, hm(6, 22), hm(6, 23), 60)
    assert warnmeldungen(a) == [keine] and len(a.monkeys()) == 2  # späte Meldezeit 07:27 − 45 − 20
    r(a.kern.speichere_einstellungen({"feste_fahrten": [fest]}))  # die gemeldete feste Fahrt bleibt stehen
    r(a.kern.takt(hm(6, 23, 30)))
    assert warnmeldungen(a) == [keine]
    a.sitz.antworte(PLAN, json=plan_antwort(itin("06:48")))  # die Quelle ist wieder da
    taktet(a, hm(6, 24), hm(6, 27), 60)
    assert warnmeldungen(a) == [keine] and a.kern.fahrten[0].verbindung is not None
    taktet(a, hm(6, 28), hm(6, 40), 60)
    assert warnmeldungen(a) == [keine, "Geh um 06:40 los, die S9 fährt um 06:48."] and len(a.monkeys()) == 4
    assert a.kern.anzeige_daten(hm(6, 40))["ansicht"] == "WARNUNG"
    b = Aufbau(unter(tmp_path, "b"), einst={"feste_fahrten": [fest]})
    b.sitz.antworte(PLAN, status=500)
    taktet(b, hm(6, 20), hm(6, 22), 60)
    assert warnmeldungen(b) == [keine]
    assert b.kern.beende_route(hm(6, 23)) is True and b.kern.fahrten == []  # „Route beenden“ beendet auch diese Meldung
    r(b.kern.speichere_einstellungen({"feste_fahrten": [fest]}))  # und sie kommt heute nicht wieder
    b.sitz.antworte(PLAN, json=plan_antwort(itin("06:48")))
    taktet(b, hm(6, 23, 30), hm(6, 40), 60)
    assert warnmeldungen(b) == [keine] and b.kern.fahrten == []


def test_openboards_hoechstens_eine_anfrage_pro_minute_auch_bei_warnung_und_ausfall(tmp_path, lade_fixture):  # A4.1 M2
    a = Aufbau(tmp_path)
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    zeiten = []

    async def lauf():
        t = hm(6, 45)
        assert await a.kern.warne_fuer("S9", time(7, 10), t)
        zeiten.append(t)
        while t < hm(7, 9):
            t += timedelta(seconds=5)
            if t == hm(7, 0):
                a.sitz.antworte(OB, status=500)  # auch eine kranke Quelle bekommt nicht mehr
            n = len(a.sitz.urls(OB))
            await a.kern.takt(t)
            if t.second == 10:
                await a.kern.zeige_abfahrten(None, t)  # „zeig die Züge“ zwischendurch
            zeiten.extend([t] * (len(a.sitz.urls(OB)) - n))
    r(lauf())
    assert a.kern.anzeige_daten(hm(6, 55))["ansicht"] == "WARNUNG"  # Warnansicht plus Raster der Sprachbefehl-Fahrt
    luecken = [b - x for x, b in zip(zeiten, zeiten[1:])]
    assert len(zeiten) >= 20 and min(luecken) >= timedelta(seconds=60), luecken


def test_warne_fuer_findet_abfahrt_ueber_die_tafel(tmp_path, lade_fixture):
    a = Aufbau(tmp_path)
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    assert r(a.kern.warne_fuer("S9", time(7, 10), hm(7, 0))) is True
    assert [f.id for f in a.kern.fahrten] == ["befehl:syn-1"]
    assert r(a.kern.warne_fuer("S9", time(7, 11), hm(7, 0))) is False
    for linie in ("S9", "s 9", "S. 9", "S-Bahn"):  # Alexa schreibt Liniennamen unterschiedlich
        assert r(a.kern.warne_fuer(linie, time(7, 10), hm(7, 0))) is True and len(a.kern.fahrten) == 1
    for linie in ("Bus 999", "Regionalzug"):  # nie vor irgendeiner Fahrt zur selben Zeit warnen
        assert r(a.kern.warne_fuer(linie, time(7, 10), hm(7, 0))) is False


# --- Zustand, Kontingente, Schlaf ---------------------------------------------------
def test_zaehler_werden_sofort_gespeichert_und_beim_start_geladen(tmp_path):
    a = mit_plan(tmp_path, itin("12:17"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    assert ein.lade_zustand(a.pfad)["kontingente"]["transitous"]["anzahl"] == 1
    k1 = a.kern
    k2 = a.neustart()
    assert k2.kontingente["transitous"].stand(hm(11, 31)) == 1
    assert k2.kontingente["voice_monkey"] is not k1.kontingente["voice_monkey"]


def test_route_ueberlebt_neustart_vor_01_00_und_wird_um_01_00_geschlossen(tmp_path):
    a = mit_plan(tmp_path, itin("12:17"), einst={"ansicht_route_min": 90})  # D-107: hier zaehlt nur 01:00
    r(a.kern.frage_route(ZIEL, None, False, True, hm(0, 30)))
    r(a.kern.takt(hm(0, 59, 55)))
    assert a.kern.anzeige_daten(hm(0, 59, 56))["ansicht"] == "ROUTE"
    k2 = a.neustart()
    r(k2.takt(hm(0, 59, 58)))
    assert k2.anzeige_daten(hm(0, 59, 58))["ansicht"] == "ROUTE"
    r(k2.takt(hm(1, 0)))
    assert k2.anzeige_daten(hm(1, 0, 1))["ansicht"] == "SCHLAF"
    k3 = a.neustart()
    assert k3.anzeige_daten(hm(1, 0, 2))["ansicht"] == "SCHLAF"


def test_neustart_nach_01_00_mit_alter_route_schliesst_sie(tmp_path):
    a = mit_plan(tmp_path, itin("12:17"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(0, 30)))
    k2 = a.neustart()
    r(k2.takt(hm(7, 0)))
    d = k2.anzeige_daten(hm(7, 0, 1))
    assert d["ansicht"] == "DASHBOARD" and d["route"] is None


def test_bildschirm_aus_nachts_und_an_nach_bildschirm_an(tmp_path):
    a = Aufbau(tmp_path, einst={"bildschirm_methode": "wlr-randr"})
    r(a.kern.takt(hm(2, 0)))
    assert a.aus.protokoll[-1] == ("bildschirm", False, "wlr-randr")
    a.kern.bildschirm_an(hm(2, 1))
    r(a.kern.takt(hm(2, 1, 5)))
    assert a.aus.protokoll[-1] == ("bildschirm", True, "wlr-randr")
    assert a.kern.anzeige_daten(hm(2, 1, 5))["ansicht"] == "DASHBOARD"


def test_nachts_keine_abrufe_fuer_kalender_und_todos(tmp_path):
    a = Aufbau(tmp_path, geheim={"ics_1": K1, "todoist_token": "test-token-todo"},
               einst={"todoist_projekt": "Haushalt"})
    r(a.kern.takt(hm(2, 0)))
    assert a.sitz.aufrufe == []


# --- Kalender, To-dos ---------------------------------------------------------------
def kalender_aufbau(tmp_path, lade_fixture):
    a = Aufbau(tmp_path, geheim={"ics_1": K1, "ics_2": K2})
    a.sitz.antworte(K1, daten=lade_fixture("kalender/syn_woechentlich.ics"))
    return a


def test_kalender_je_kalender_einzeln_kaputter_laesst_den_anderen_stehen(tmp_path, lade_fixture, anzeige_vertrag):
    a = kalender_aufbau(tmp_path, lade_fixture)
    a.sitz.antworte(K2, status=500)
    r(a.kern.takt(hm(7, 0)))
    d = a.kern.anzeige_daten(hm(7, 0, 1))
    k = next(w for w in d["widgets"] if w["art"] == "kalender")
    assert k["daten"]["termine"][0] == {"farbe": "#4a90d9", "titel": "Wochenrunde", "tag": "heute", "zeit": "08:00"}
    assert d["hinweis"] and "Kalender 2" in d["hinweis"] and "k2" not in d["hinweis"]
    anzeige_vertrag(d)
    a.sitz.antworte(K2, daten=lade_fixture("kalender/syn_ganztags.ics"))
    r(a.kern.takt(hm(7, 15, 1)))
    assert a.kern.anzeige_daten(hm(7, 15, 2))["hinweis"] is None


def test_kalender_kaputt_alter_stand_bleibt(tmp_path, lade_fixture):
    a = kalender_aufbau(tmp_path, lade_fixture)
    a.sitz.antworte(K2, daten=lade_fixture("kalender/syn_ganztags.ics"))
    r(a.kern.takt(hm(7, 0)))
    a.sitz.antworte(K1, status=429)
    r(a.kern.takt(hm(7, 16)))
    k = next(w for w in a.kern.anzeige_daten(hm(7, 16, 1))["widgets"] if w["art"] == "kalender")
    assert "Wochenrunde" in [t["titel"] for t in k["daten"]["termine"]]


def test_kalender_nach_fehlschlag_in_5_statt_15_min_wieder(tmp_path, lade_fixture):
    """Sonst bliebe der Kalender nach einem Aussetzer beim Start eine Viertelstunde leer."""
    a = kalender_aufbau(tmp_path, lade_fixture)
    a.sitz.antworte(K2, status=500)
    r(a.kern.takt(hm(7, 0)))
    r(a.kern.takt(hm(7, 4, 59)))
    assert len(a.sitz.urls(K2)) == 1
    a.sitz.antworte(K2, daten=lade_fixture("kalender/syn_ganztags.ics"))
    r(a.kern.takt(hm(7, 5)))
    assert len(a.sitz.urls(K2)) == 2 and a.kern.anzeige_daten(hm(7, 5, 1))["hinweis"] is None
    r(a.kern.takt(hm(7, 19, 59)))  # nach dem Erfolg gilt wieder der normale Abstand
    assert len(a.sitz.urls(K2)) == 2
    r(a.kern.takt(hm(7, 20)))
    assert len(a.sitz.urls(K2)) == 3


def test_kalender_nach_fehlschlag_auch_in_der_umstellungsnacht_5_min(tmp_path, lade_fixture):
    a = kalender_aufbau(tmp_path, lade_fixture)
    a.sitz.antworte(K2, status=500)
    t = datetime(2027, 10, 31, 2, 5, fold=1, tzinfo=BERLIN).astimezone(UTC)
    r(a.kern._hole_kalender(t.astimezone(BERLIN)))
    for minuten, faellig in ((4, False), (5, True)):
        jetzt = (t + timedelta(minutes=minuten)).astimezone(BERLIN)
        assert brauche_abruf("kalender", Ansicht.DASHBOARD, a.kern._letzter["kalender"], jetzt, STANDARD) is faellig


def test_ausgelassene_termine_stehen_im_hinweis_und_rechnen_gibt_ab(tmp_path, lade_fixture, anzeige_vertrag):
    """Die Fassung für den ESP32 lässt aus, was sie nicht sicher lesen kann, und rechnet in Schritten (`termine_async`)."""
    a = kalender_aufbau(tmp_path, lade_fixture)
    a.sitz.antworte(K2, daten=lade_fixture("kalender/syn_ganztags.ics"))
    q, zahl = a.kern.q.kalender, {}

    async def termine_async(ics, von, tage):
        q2.ausgelassen[ics[0][0]] = zahl.get(ics[0][0], 0)
        return q.termine(ics, von, tage)
    q2 = SimpleNamespace(hole_ics=q.hole_ics, termine=None, termine_async=termine_async, ausgelassen={})
    a.kern.q.kalender = q2
    zahl.update({"Kalender 1": 1, "Kalender 2": 3})
    r(a.kern.takt(hm(7, 0)))
    d = a.kern.anzeige_daten(hm(7, 0, 1))
    assert d["hinweis"] == "Kalender „Kalender 1“: ein Termin ist nicht lesbar. · Kalender „Kalender 2“: 3 Termine sind nicht lesbar."
    anzeige_vertrag(d)
    a.sitz.antworte(K1, status=500)  # eine alte Zahl gilt nicht neben „nicht lesbar“
    zahl.clear()
    r(a.kern.takt(hm(7, 15, 1)))
    assert a.kern.anzeige_daten(hm(7, 15, 2))["hinweis"] == "Kalender „Kalender 1“ nicht lesbar."


def test_kalender_anzeige_rechnet_nur_die_naechsten_termine(tmp_path):
    """Jeder Takt und jeder Alexa-Befehl baut die Anzeige: 400 Termine umzurechnen hielt den ESP32 40 s an."""
    gelesen = []

    class T:
        ganztags, kalender = False, "Kalender 1"

        def __init__(self, n):
            self.titel, self.beginn = f"T{n}", hm(6, 0) + timedelta(minutes=10 * n)

        @property
        def ende(self):
            gelesen.append(self.titel)
            return self.beginn + timedelta(minutes=5)
    k = Aufbau(tmp_path).kern
    k.kal = {"Kalender 1": ([T(n) for n in range(400)], hm(7, 0))}
    w = next(w for w in k.anzeige_daten(hm(7, 0))["widgets"] if w["art"] == "kalender")
    titel = [t["titel"] for t in w["daten"]["termine"]]
    assert titel[:2] == ["T6", "T7"] and len(titel) > 2
    assert len(gelesen) <= 6 + len(titel)


def test_todos_sortiert_und_formatiert(tmp_path, anzeige_vertrag):
    a = Aufbau(tmp_path, geheim={"todoist_token": "test-token-todo"}, einst={"todoist_projekt": "Haushalt"})
    a.sitz.antworte(PROJEKTE, json={"results": [{"id": "p1", "name": "Haushalt"}]})
    a.sitz.antworte(AUFGABEN, json={"results": [
        {"content": "Ohne", "due": None}, {"content": "Paket", "due": {"date": "2027-03-01"}},
        {"content": "Alt", "due": {"date": "2027-02-27"}}, {"content": "Später", "due": {"date": "2027-03-05"}}]})
    r(a.kern.takt(hm(7, 0)))
    d = a.kern.anzeige_daten(hm(7, 0, 1))
    t = next(w for w in d["widgets"] if w["art"] == "todos")["daten"]["aufgaben"]
    assert [(x["titel"], x["faellig"]) for x in t] == [
        ("Alt", "überfällig"), ("Paket", "heute"), ("Später", "Fr 5.3."), ("Ohne", None)]
    anzeige_vertrag(d)


def test_widgets_nur_eingeschaltete_in_reihenfolge(tmp_path):
    w = [{"art": "todos", "an": True, "groesse": "klein"}, {"art": "uhr", "an": False, "groesse": "gross"},
         {"art": "kalender", "an": True, "groesse": "mittel"}]
    a = Aufbau(tmp_path, einst={"widgets": w})
    assert [x["art"] for x in a.kern.anzeige_daten(hm(11, 30))["widgets"]] == ["todos", "kalender"]


# --- Geheimnisse ----------------------------------------------------------------------
def test_setze_geheimnis_behaelt_spaeter_gesetzten_passwort_hash(tmp_path):
    g = tmp_path / "geheimnisse.json"
    ein.speichere_geheimnisse(g, {"db_api_key": "alt"})
    a = Aufbau(tmp_path)
    ein.speichere_geheimnisse(g, {"db_api_key": "alt", "passwort_hash": "abcd", "passwort_salz": "ef01"})  # nach dem Start
    r(a.kern.setze_geheimnis("ntfy_thema", "  neues-thema \n"))
    assert ein.lade_geheimnisse(g) == {"db_api_key": "alt", "passwort_hash": "abcd", "passwort_salz": "ef01",
                                       "ntfy_thema": "neues-thema"}
    assert a.kern.geheimnisse["ntfy_thema"] == "neues-thema" and a.kern.geheimnisse["passwort_hash"] == "abcd"
    with pytest.raises(ValueError):
        r(a.kern.setze_geheimnis("gibt_es_nicht", "x"))


def test_laden_bereinigt_werte_und_faengt_kaputte_geheimnisdatei(tmp_path, anzeige_vertrag):
    ein.speichere_geheimnisse(tmp_path / "geheimnisse.json", {"db_api_key": " k \n"})
    k = Kern.laden(tmp_path, echte_quellen(), ausgaenge.Attrappe(), True, sitzung=Sitzung())
    assert k.geheimnisse == {"db_api_key": "k"} and k.einstellungen["port"] == 8080
    (tmp_path / "geheimnisse.json").write_text("{kaputt", encoding="utf-8")
    k = Kern.laden(tmp_path, echte_quellen(), ausgaenge.Attrappe(), True, sitzung=Sitzung())
    assert k.geheimnisse == {}
    d = k.anzeige_daten(hm(11, 30))
    assert d["ansicht"] == "DASHBOARD" and "beschädigt" in d["hinweis"]
    anzeige_vertrag(d)
    assert (tmp_path / "geheimnisse.json").read_text(encoding="utf-8") == "{kaputt"  # Original bleibt
    with pytest.raises(ValueError):
        r(k.setze_geheimnis("ntfy_thema", "x"))  # nie auf Verdacht überschreiben


# --- Brücke, Sicherung, QR, Code, Auswahl, Favoriten -------------------------------------
def test_status_bruecke_und_sicherung(tmp_path):
    a = Aufbau(tmp_path)
    s = a.kern.status(hm(11, 30))
    assert s["bruecke"] == {"verbunden": False, "seit": None} and s["sicherung"] == {"letzte": None, "ok": False}
    assert set(s) == {"quellen", "kontingente", "bruecke", "sicherung"}  # genau V5, kein zusätzlicher Schlüssel
    assert [k["name"] for k in s["kontingente"]] == ["transitous", "voice_monkey", "ntfy"]
    assert s["kontingente"][0] == {"name": "transitous", "stand": 0, "grenze": 720, "stopp_bei": 650}
    assert {q["name"] for q in s["quellen"]} >= {"openboards", "transitous", "kalender", "todos"}
    r(a.kern.takt(hm(11, 30, 5)))
    a.kern.bruecke_gewechselt(True)
    assert a.kern.status(hm(11, 31))["bruecke"] == {"verbunden": True, "seit": hm(11, 30, 5).astimezone(UTC).isoformat()}
    (tmp_path / "sicherung_status.json").write_text(json.dumps({"letzte": "2027-03-01T03:00:00+00:00", "ok": True}))
    assert a.kern.status(hm(11, 31))["sicherung"] == {"letzte": "2027-03-01T03:00:00+00:00", "ok": True}


def test_qr_mit_und_ohne_adresse(tmp_path, anzeige_vertrag):
    a = Aufbau(tmp_path)
    a.kern.zeige_einstellungen_qr(hm(11, 30))
    d = a.kern.anzeige_daten(hm(11, 30, 1))
    assert d["ansicht"] == "DASHBOARD" and d["qr"] is None and d["hinweis"]
    b = Aufbau(unter(tmp_path, "b"), einstellungen_url=lambda: "http://192.168.1.50:8080/einstellungen")
    b.kern.zeige_einstellungen_qr(hm(11, 30))
    d = b.kern.anzeige_daten(hm(11, 30, 1))
    assert d["ansicht"] == "EINSTELLUNGEN_QR" and d["qr"]["url"] == "http://192.168.1.50:8080/einstellungen"
    assert "<svg" in d["qr"]["svg"]
    anzeige_vertrag(d)
    assert b.kern.anzeige_daten(hm(11, 33))["ansicht"] == "DASHBOARD"  # nach 2 Min. weg


def test_einmal_code_auf_dem_bildschirm(tmp_path, anzeige_vertrag):
    a = Aufbau(tmp_path)
    code = a.kern.neuer_einmal_code(hm(11, 30))
    assert len(code) == 6 and code.isdigit()
    d = a.kern.anzeige_daten(hm(11, 30, 1))
    assert d["ansicht"] == "PASSWORT_CODE" and d["code"] == code
    anzeige_vertrag(d)
    assert a.kern.einmal_code.einloesen(code, hm(11, 31)) is True
    d = a.kern.anzeige_daten(hm(11, 33))
    assert d["ansicht"] == "DASHBOARD" and d["code"] is None


def test_auswahl_und_ausblenden(tmp_path, anzeige_vertrag):
    a = Aufbau(tmp_path)
    orte = [Ort("Beispielplatz, Musterhausen", 1.0, 2.0, ""), Ort("Beispielstraße, Testdorf", 1.0, 2.0, "s2")]
    a.kern.zeige_auswahl(orte, hm(11, 30))
    d = a.kern.anzeige_daten(hm(11, 30, 1))
    assert d["ansicht"] == "AUSWAHL"
    assert d["auswahl"] == {"frage": "Welches Ziel?", "optionen": ["1  Beispielplatz, Musterhausen", "2  Beispielstraße, Testdorf"]}
    anzeige_vertrag(d)
    a.kern.ausblenden(hm(11, 30, 2))
    d = a.kern.anzeige_daten(hm(11, 30, 3))
    assert d["ansicht"] == "DASHBOARD" and d["auswahl"] is None


def test_route_anzeige_vertrag_beenden_und_favorit(tmp_path, anzeige_vertrag):
    a = mit_plan(tmp_path, itin("12:17"), itin("12:00", trip="t2"))
    assert a.kern.speichere_favorit("Arbeit", hm(11, 30)) is False  # keine offene Route
    r(a.kern.frage_route(ZIEL, hm(13, 0), True, True, hm(11, 30)))
    d = a.kern.anzeige_daten(hm(11, 30, 1))
    assert d["ansicht"] == "ROUTE" and d["route"]["ziel"] == "Musterhausen Nord"
    assert d["route"]["ankunft_bis"] == "13:00" and d["route"]["plan_a"]["losgehen"] == "12:09"
    assert d["route"]["plan_b"]["losgehen"] == "11:52"
    assert "transitous.org/sources" in d["route"]["quelle"]
    anzeige_vertrag(d)
    assert a.kern.speichere_favorit("Arbeit", hm(11, 30, 2)) is True
    assert a.kern.einstellungen["favoriten"]["Arbeit"]["stop_id"] == "syn_stop_n"
    assert a.kern.beende_route(hm(11, 31)) is True  # die offene Anzeige zählt
    assert a.kern.anzeige_daten(hm(11, 31, 1))["ansicht"] == "DASHBOARD"
    assert a.kern.beende_route(hm(11, 31, 2)) is False
    assert r(a.kern.starte_favorit("arbeit", hm(11, 32))) is True
    assert r(a.kern.starte_favorit("gibtsnicht", hm(11, 32))) is False
    assert len(a.kern.fahrten) == 1
    assert a.kern.beende_route(hm(11, 33)) is True and a.kern.fahrten == []


def test_unerreichbarer_zug_ist_nicht_plan_a_auch_beim_favoriten(tmp_path):  # A4.4 I4
    a = mit_plan(tmp_path, itin("12:14"), itin("12:37", trip="t2"), itin("12:57", trip="t3"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(12, 12)))  # Zug in 2 Min., 8 Min. Fußweg
    rt = a.kern.anzeige_daten(hm(12, 12, 1))["route"]
    assert (rt["plan_a"]["losgehen"], rt["plan_b"]["losgehen"]) == ("12:29", "12:49")
    a.kern.einstellungen["favoriten"] = {"Arbeit": dataclasses.asdict(ZIEL)}
    assert r(a.kern.starte_favorit("Arbeit", hm(12, 12, 2))) is True
    assert [x.ab_soll for x in a.kern.fahrten[0].verbindung.abschnitte if x.art != "fuss"] == [hm(12, 37)]
    r(a.kern.takt(hm(12, 12, 5)))
    assert a.handys() == [] and a.monkeys() == []  # kein Fehlalarm für einen unerreichbaren Zug
    b = mit_plan(unter(tmp_path, "b"), itin("12:14"))
    assert r(b.kern.frage_route(ZIEL, None, False, True, hm(12, 12))) == (None, None)  # nur Unerreichbares


def test_ortssuche(tmp_path, lade_fixture):
    a = Aufbau(tmp_path)
    a.sitz.antworte(GEOCODE, json=lade_fixture("transitous/syn_geocode.json"))
    orte = r(a.kern.ortssuche("Muster"))
    assert [o.stop_id for o in orte] == ["syn_stop_a", "", ""]
    b = Aufbau(unter(tmp_path, "x"), einst={"repo_url": ""})
    with pytest.raises(QuelleFehler):
        r(b.kern.ortssuche("Muster"))


def test_frage_route_ohne_quelle_stuerzt_nicht_ab(tmp_path):
    a = Aufbau(tmp_path)
    a.sitz.antworte(PLAN, status=500)
    assert r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30))) == (None, None)
    assert a.kern.anzeige_daten(hm(11, 30, 1))["ansicht"] == "DASHBOARD"
    b = Aufbau(unter(tmp_path, "y"), einst={"heimat": None})
    assert r(b.kern.frage_route(ZIEL, None, False, True, hm(11, 30))) == (None, None)


def test_transitous_kontingent_erschoepft_hinweis_einmal_aufs_handy(tmp_path):
    a = route_gestartet(tmp_path)
    k = a.kern.kontingente["transitous"]
    while k.darf(hm(11, 30)):
        k.zaehle(hm(11, 30))
    r(a.kern.takt(hm(11, 57)))
    r(a.kern.takt(hm(11, 59)))
    assert [h[1] for h in a.handys()] == ["Wandanzeige", "Zeit zum Losgehen"]  # A4.4 I1: Warnung und Hinweis
    assert "Transitous" in a.handys()[0][2] and a.handys()[1][2] == "Ohne aktuelle Daten: Geh um 12:09 los (letzter Stand)."
    assert len(a.monkeys()) == 2
    d = a.kern.anzeige_daten(hm(11, 59))
    assert d["ansicht"] == "WARNUNG" and d["frische"]["veraltet"] is True and "Transitous" in d["hinweis"]
    assert len(a.sitz.urls(PLAN)) == 1  # nur die Abfrage von frage_route


def test_verspaetung_dann_quelle_tot_zur_warnzeit_eine_losgehzeit_auf_wand_und_handy(tmp_path, anzeige_vertrag):  # A4.4 R15 (Review I2)
    a = mit_plan(tmp_path, itin("12:17", delay=5), itin("12:37", trip="t2"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    assert a.kern.starte_route(hm(11, 30)) is True
    a.sitz.antworte(PLAN, status=500)  # zuletzt bekannt: +5, also 12:14 los; zur Warnzeit (12:02) keine Antwort
    taktet(a, hm(11, 31), hm(12, 3), 60)
    text = "Ohne aktuelle Daten: Geh um 12:14 los (letzter Stand)."
    assert warnmeldungen(a) == [text]
    d = a.kern.anzeige_daten(hm(12, 3))
    anzeige_vertrag(d)
    w = d["warnung"]
    assert (w["text"], w["losgehen"], w["plan"]["losgehen"], w["los_in_min"]) == (text, "12:14", "12:14", 11)
    s9 = [(x["ab"], x["status"]) for x in w["plan"]["abschnitte"] if x["art"] != "fuss"]
    assert s9 == [("12:22", "KEINE_PROGNOSE")] and d["frische"]["veraltet"] is True  # grau, nie wie live


def test_quelle_tot_zur_warnzeit_warnt_nach_fahrplan(tmp_path):  # A4.4 I1
    a = route_gestartet(tmp_path)
    a.sitz.antworte(PLAN, status=500)
    r(a.kern.takt(hm(11, 57)))
    assert [h[2] for h in a.handys()] == ["Ohne aktuelle Daten: Geh um 12:09 los (letzter Stand)."] and len(a.monkeys()) == 2
    d = a.kern.anzeige_daten(hm(11, 57, 5))
    assert d["ansicht"] == "WARNUNG" and d["frische"]["veraltet"] is True  # grau, nie wie live


def test_ueberwachung_meldet_ausgefallene_quelle_einmal_am_tag(tmp_path, lade_fixture):
    a = kalender_aufbau(tmp_path, lade_fixture)
    a.sitz.antworte(K2, daten=lade_fixture("kalender/syn_ganztags.ics"))
    r(a.kern.takt(hm(7, 0)))
    a.sitz.antworte(K1, status=500)
    for minuten in (15, 30, 45, 60, 75):  # Abrufe alle 15 Min.
        r(a.kern.takt(hm(7, 0) + timedelta(minutes=minuten)))
    texte = [h[2] for h in a.handys()]
    assert len(texte) == 1 and "Kalender" in texte[0]


# --- Zusammenspiel mit der Einstellungs-API (echter Kern) ----------------------------------
def test_einstellungs_api_mit_echtem_kern(tmp_path):
    a = Aufbau(tmp_path)
    (tmp_path / "web").mkdir()
    ein.speichere_geheimnisse(tmp_path / "geheimnisse.json", {"db_api_key": "alt-key"})
    pfade = {"geheimnisse": tmp_path / "geheimnisse.json", "web": tmp_path / "web"}

    async def lauf():
        app = web.Application()
        app.add_routes(routen(a.kern, pfade, lambda: hm(11, 30)))
        async with TestClient(TestServer(app)) as c:
            kopf = {"Origin": f"http://{c.host}:{c.port}"}
            async with c.post("/api/passwort-setzen", json={"passwort": "test-passwort-123"}, headers=kopf) as p:
                assert p.status == 204
                cookie = p.cookies["sitzung"].value
            kopf = {**kopf, "Cookie": f"sitzung={cookie}"}
            async with c.get("/api/einstellungen", headers=kopf) as g:
                v5 = await g.json()
            assert set(v5) == {"einstellungen", "geheimnisse", "ziele_gesehen"} and v5["einstellungen"]["fussweg_min"] == 8
            assert v5["geheimnisse"]["db_api_key"] == "gesetzt" and "passwort_hash" not in v5["geheimnisse"]
            async with c.post("/api/einstellungen", json={"fussweg_min": 9}, headers=kopf) as p:
                assert p.status == 200 and (await p.json())["fussweg_min"] == 9
            async with c.post("/api/einstellungen", json={"fussweg_min": "x"}, headers=kopf) as p:
                assert p.status == 400
            async with c.post("/api/geheimnis/db_api_key", json={"wert": " neuer-key \n"}, headers=kopf) as p:
                assert p.status == 204
            async with c.get("/api/status", headers=kopf) as s:
                st = await s.json()
            assert set(st) >= {"quellen", "kontingente", "bruecke", "sicherung"}
    asyncio.run(lauf())
    assert a.kern.einstellungen["fussweg_min"] == 9 and ein.lade(tmp_path / "einstellungen.json")["fussweg_min"] == 9
    g = ein.lade_geheimnisse(tmp_path / "geheimnisse.json")
    assert g["db_api_key"] == "neuer-key" and g["passwort_hash"]  # der Hash blieb stehen


def test_kaputte_geheimnisdatei_sperrt_passwort_setzen(tmp_path):
    (tmp_path / "geheimnisse.json").write_text("{kaputt", encoding="utf-8")
    (tmp_path / "web").mkdir()
    k = Kern.laden(tmp_path, echte_quellen(), ausgaenge.Attrappe(), True, sitzung=Sitzung())

    async def lauf():
        app = web.Application()
        app.add_routes(routen(k, {"geheimnisse": tmp_path / "geheimnisse.json", "web": tmp_path / "web"},
                              lambda: hm(11, 30)))
        async with TestClient(TestServer(app)) as c:
            async with c.post("/api/passwort-setzen", json={"passwort": "test-passwort-123"},
                              headers={"Origin": f"http://{c.host}:{c.port}"}) as p:
                assert p.status == 503
    asyncio.run(lauf())
    assert (tmp_path / "geheimnisse.json").read_text(encoding="utf-8") == "{kaputt"


def kern_fuer(ansicht, tmp_path, lade_fixture):
    """Stellt den Zustand her, in dem genau diese Ansicht erscheint. Liefert (Kern, jetzt)."""
    if ansicht is Ansicht.UHR_WIRD_GESTELLT:
        return Aufbau(tmp_path, uhr_gestellt=False).kern, hm(11, 30)
    if ansicht is Ansicht.SCHLAF:
        return Aufbau(tmp_path).kern, hm(3, 0)
    if ansicht is Ansicht.ABFAHRTEN:
        a = Aufbau(tmp_path)
        a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
        r(a.kern.zeige_abfahrten(None, hm(7, 0)))
        return a.kern, hm(7, 0, 1)
    if ansicht is Ansicht.ROUTE:
        a = mit_plan(tmp_path, itin("12:17"))
        r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
        return a.kern, hm(11, 30, 1)
    if ansicht is Ansicht.WARNUNG:
        a = route_gestartet(tmp_path)
        r(a.kern.takt(hm(11, 57)))
        return a.kern, hm(11, 57, 10)
    a = Aufbau(tmp_path, einstellungen_url=lambda: "http://192.168.1.50:8080/einstellungen")
    if ansicht is Ansicht.AUSWAHL:
        a.kern.zeige_auswahl([ZIEL], hm(11, 30))
    elif ansicht is Ansicht.EINSTELLUNGEN_QR:
        a.kern.zeige_einstellungen_qr(hm(11, 30))
    elif ansicht is Ansicht.PASSWORT_CODE:
        a.kern.neuer_einmal_code(hm(11, 30))
    return a.kern, hm(11, 30, 1)


@pytest.mark.parametrize("ansicht", list(Ansicht), ids=lambda x: x.name)
def test_alle_ansichten_erfuellen_den_vertrag(tmp_path, lade_fixture, anzeige_vertrag, ansicht):
    kern, jetzt = kern_fuer(ansicht, tmp_path, lade_fixture)
    d = kern.anzeige_daten(jetzt)
    assert d["ansicht"] == ansicht.value  # wirklich diese Ansicht, nicht eine andere
    anzeige_vertrag(d)


# --- Korrekturrunde 1 --------------------------------------------------------------------
def test_frage_route_merkt_den_abruf_zweiter_erst_nach_5_min(tmp_path):  # I1
    a = mit_plan(tmp_path, itin("12:17"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    taktet(a, hm(11, 30, 5), hm(11, 34, 55), 5)
    assert len(a.sitz.urls(PLAN)) == 1
    taktet(a, hm(11, 35), hm(11, 35), 5)
    assert len(a.sitz.urls(PLAN)) == 2
    assert a.kern.kontingente["transitous"].stand(hm(11, 35)) == 2


def frische_je_schritt(a, von, bis, schritt_s=30):
    """Wie `taktet`, liefert aber je Schritt (Zeit, Ansicht, frische) nach dem Takt."""
    aus, t = [], von
    while t <= bis:
        r(a.kern.takt(t))
        d = a.kern.anzeige_daten(t)
        aus.append((t, d["ansicht"], d["frische"]))
        t += timedelta(seconds=schritt_s)
    return aus


LANG = {"ansicht_route_min": 90}  # D-107 aus dem Weg: hier zählt nur die Abfahrt


def test_route_bleibt_bis_5_min_nach_der_abfahrt_und_wird_abgerufen(tmp_path):  # D-102
    a = mit_plan(tmp_path, itin("12:17"), einst=LANG)
    r(a.kern.frage_route(ZIEL, None, False, True, hm(12, 5)))  # Losgehzeit 12:09
    schritte = frische_je_schritt(a, hm(12, 5, 30), hm(12, 21))
    assert {x for _, x, _ in schritte} == {"ROUTE"} and [t for t, _, f in schritte if f["veraltet"]] == []
    assert len(a.sitz.urls(PLAN)) == 4  # 12:05, 12:10, 12:15, 12:20
    taktet(a, hm(12, 21, 30), hm(12, 23))
    assert a.kern.route is None and a.kern.anzeige_daten(hm(12, 23))["ansicht"] == "DASHBOARD"
    taktet(a, hm(12, 23), hm(12, 40))
    assert len(a.sitz.urls(PLAN)) == 4


def test_verspaetung_nach_der_losgehzeit_verschiebt_das_ende(tmp_path):  # D-102
    a = mit_plan(tmp_path, itin("12:17"), einst=LANG)
    r(a.kern.frage_route(ZIEL, None, False, True, hm(12, 5)))
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:27", trip="t2"), itin("12:17", delay=6)))
    taktet(a, hm(12, 5, 30), hm(12, 27, 30))
    d = a.kern.anzeige_daten(hm(12, 27, 30))
    assert d["ansicht"] == "ROUTE" and d["route"]["plan_a"]["abschnitte"][1]["ab"] == "12:23"  # derselbe Zug
    taktet(a, hm(12, 28), hm(12, 29))
    assert a.kern.route is None


@pytest.mark.parametrize("plan_b, status", [([itin("12:37", trip="t2", ausfall=True)], "AUSFALL"), ([], None)])
def test_plan_b_wird_nach_der_losgehzeit_aufgefrischt(tmp_path, plan_b, status):  # Review I1
    a = mit_plan(tmp_path, itin("12:17"), itin("12:37", trip="t2"), einst=LANG)
    r(a.kern.frage_route(ZIEL, None, False, True, hm(12, 5)))
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17"), *plan_b))
    taktet(a, hm(12, 5, 30), hm(12, 17))
    b = a.kern.anzeige_daten(hm(12, 17))["route"]["plan_b"]
    assert (b and b["abschnitte"][1]["status"]) == status
    assert len(a.sitz.urls(PLAN)) == 3  # keine zusätzliche Anfrage für Plan B


def test_verspaetung_die_den_umstieg_bricht_verschiebt_trotzdem_das_ende(tmp_path):  # Review I4
    a = mit_plan(tmp_path, itin_umstieg("12:17"), einst=LANG)
    r(a.kern.frage_route(ZIEL, None, False, True, hm(12, 5)))
    neu = itin_umstieg("12:17")
    s9 = itin("12:17", delay=10)["legs"][1]
    neu["legs"][1] = {**s9, "to": {**neu["legs"][1]["to"], "arrival": s9["to"]["arrival"]}, "endTime": s9["endTime"]}
    neu["legs"][2] = itin_bus("13:00", trip="tb8")["legs"][0]
    a.sitz.antworte(PLAN, json=plan_antwort(neu))
    schritte = frische_je_schritt(a, hm(12, 5, 30), hm(12, 27))
    assert [t for t, _, f in schritte if f["veraltet"]] == []
    d = a.kern.anzeige_daten(hm(12, 27))
    assert d["ansicht"] == "ROUTE" and d["route"]["plan_a"]["abschnitte"][1]["ab"] == "12:27"


def test_route_starten_geht_bis_zur_abfahrt_danach_nicht_mehr(tmp_path):  # I4, D-102
    a = mit_plan(tmp_path, itin("12:17"), einst=LANG)
    r(a.kern.frage_route(ZIEL, None, False, True, hm(12, 5)))
    assert a.kern.starte_route(hm(12, 18)) is False and a.kern.fahrten == []
    assert a.kern.starte_route(hm(12, 12)) is True


# --- D-107 Ablaufzeiten -------------------------------------------------------
def test_abfahrten_laufen_nach_25_min_ab_neuer_befehl_setzt_die_uhr_neu(tmp_path, lade_fixture):
    a = Aufbau(tmp_path)
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    r(a.kern.zeige_abfahrten(None, hm(7, 0)))
    r(a.kern.takt(hm(7, 24)))
    assert a.kern.abfahrten_offen is True
    r(a.kern.zeige_abfahrten("bus", hm(7, 24)))
    r(a.kern.takt(hm(7, 48)))
    assert a.kern.abfahrten_offen is True
    r(a.kern.takt(hm(7, 50)))
    assert a.kern.abfahrten_offen is False and a.kern.anzeige_daten(hm(7, 50))["ansicht"] == "DASHBOARD"


def test_offene_route_laeuft_nach_10_min_ab_auch_nach_neustart(tmp_path):
    a = mit_plan(tmp_path, itin("12:17"), einst={"ansicht_route_min": 10})  # D-132: Startwert ist 120, hier 10
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    r(a.kern.takt(hm(11, 39)))
    assert a.kern.route is not None
    a.neustart()  # der Stempel kommt aus zustand.json
    r(a.kern.takt(hm(11, 39, 30)))
    assert a.kern.route is not None
    r(a.kern.takt(hm(11, 41)))
    assert a.kern.route is None
    assert json.loads(a.pfad.read_text(encoding="utf-8"))["route_seit"] is None


def test_alte_zustandsdatei_ohne_stempel_zaehlt_ab_dem_start(tmp_path):
    a = mit_plan(tmp_path, itin("12:17"), einst={"route_nach_abfahrt_min": 60, "ansicht_route_min": 10})  # D-132
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    z = json.loads(a.pfad.read_text(encoding="utf-8"))
    del z["route_seit"]
    a.pfad.write_text(json.dumps(z), encoding="utf-8")
    a.neustart()
    r(a.kern.takt(hm(11, 50)))
    assert a.kern.route is not None
    r(a.kern.takt(hm(12, 1)))
    assert a.kern.route is None


def test_warnansicht_ohne_stoerung_nie_veraltet_bei_echter_stoerung_schon(tmp_path):  # A4.4 I5 (a), N3
    a = route_gestartet(tmp_path)
    r(a.kern.takt(hm(11, 57)))
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True), itin("12:57", trip="t3")))
    schritte = frische_je_schritt(a, hm(12, 0), hm(12, 40))  # Plan B 12:57: Raster 12:07, 12:17, 12:27, 12:32 …
    assert {x for _, x, _ in schritte} == {"WARNUNG"}
    assert [t for t, _, f in schritte if f["veraltet"]] == []
    a.sitz.antworte(PLAN, status=500)  # ab 12:42 echte Störung: geplant war 12:42, Frist 2 Min.
    assert [f["veraltet"] for _, _, f in frische_je_schritt(a, hm(12, 40, 30), hm(12, 45))] == [False] * 8 + [True] * 2


def test_route_starten_beendet_die_route_ansicht_nur_das_raster_fragt(tmp_path):  # A4.4 I7, Ruling A4.4-R1
    a = mit_plan(tmp_path, itin("12:17"), itin("12:37", trip="t2"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(9, 0)))
    assert a.kern.starte_route(hm(9, 0)) is True
    assert a.kern.route is None and a.kern.anzeige_daten(hm(9, 0, 1))["ansicht"] == "DASHBOARD"
    assert a.kern.zuletzt_gestartet.ziel == ZIEL  # nur für die Sprachantwort, keine Ansicht
    assert a.kern.speichere_favorit("Arbeit", hm(9, 0, 1)) is False  # nach dem Start gibt es keine Route mehr
    assert a.kern.starte_route(hm(9, 0, 2)) is False and len(a.kern.fahrten) == 1
    taktet(a, hm(9, 0, 30), hm(10, 46, 30))
    assert len(a.sitz.urls(PLAN)) == 1  # kein Route-Abruf; das Raster beginnt bei D-90 (10:47)
    taktet(a, hm(10, 47), hm(11, 30))
    assert len(a.sitz.urls(PLAN)) == 1 + 5  # 10:47, 10:57, 11:07, 11:17, 11:27
    taktet(a, hm(11, 30, 30), hm(11, 57))
    assert a.kern.anzeige_daten(hm(11, 57, 5))["ansicht"] == "WARNUNG"


def test_nach_rasterbeginn_kein_route_abruf_mehr_auch_bei_verspaetung(tmp_path):  # N1, Ruling A4.4-R1
    a = mit_plan(tmp_path, itin("12:17"), itin("12:37", trip="t2"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(9, 0)))
    assert a.kern.starte_route(hm(9, 0)) is True
    taktet(a, hm(9, 0, 30), hm(10, 46, 30))
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", delay=10), itin("12:37", trip="t2")))
    vorher = len(a.sitz.urls(PLAN))
    taktet(a, hm(10, 47), hm(11, 30))  # Raster 10:47 meldet +10 (neues D-90 = 10:57): danach 10:57, 11:07, 11:17, 11:27
    assert len(a.sitz.urls(PLAN)) - vorher == 5  # keine Route-Abrufe zwischendurch


def test_nach_rasterbeginn_kein_route_abruf_mehr_bei_plan_b(tmp_path):  # N1
    a = mit_plan(tmp_path, itin("12:17"), itin("12:37", trip="t2"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(9, 0)))
    assert a.kern.starte_route(hm(9, 0)) is True
    taktet(a, hm(9, 0, 30), hm(10, 46, 30))
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True), itin("12:57", trip="t3")))
    vorher = len(a.sitz.urls(PLAN))
    taktet(a, hm(10, 47), hm(11, 30))  # Raster 10:47 meldet Plan B 12:57 (D-90 = 11:27): nur 10:47 und 11:27
    assert len(a.sitz.urls(PLAN)) - vorher == 2


def test_route_abruf_endet_vor_fruehestem_rasterpunkt_bei_langem_warnvorlauf(tmp_path):  # N2, Ruling A4.4-R1
    a = mit_plan(tmp_path, itin("12:17"), itin("12:37", trip="t2"), einst={"warnvorlauf_min": 120})
    r(a.kern.frage_route(ZIEL, None, False, True, hm(9, 0)))
    assert a.kern.starte_route(hm(9, 0)) is True
    taktet(a, hm(9, 0, 30), hm(10, 16, 30))  # erster Rasterpunkt D-120 = 10:17; die Route endete mit dem Start
    assert len(a.sitz.urls(PLAN)) == 1
    taktet(a, hm(10, 17), hm(10, 22))
    assert len(a.sitz.urls(PLAN)) == 2  # genau das Raster 10:17


def test_status_hat_genau_die_v5_schluessel_auch_mit_hinweisen(tmp_path):  # I4
    (tmp_path / "geheimnisse.json").write_text("{kaputt", encoding="utf-8")
    k = Kern.laden(tmp_path, echte_quellen(), ausgaenge.Attrappe(), True, sitzung=Sitzung())
    assert "beschädigt" in k.anzeige_daten(hm(11, 30))["hinweis"]  # der Hinweis bleibt in der Anzeige
    assert set(k.status(hm(11, 30))) == {"quellen", "kontingente", "bruecke", "sicherung"}


def test_beendete_fahrt_wird_nach_laufender_abfrage_nicht_mehr_ausgewertet(tmp_path):  # M1
    a = route_gestartet(tmp_path)
    antwort = parse_plan(plan_antwort(itin("12:17")))

    async def beendet_waehrenddessen(von, nach, zeit, ankunft, jetzt):
        a.kern.beende_route(jetzt)
        return antwort
    a.kern._plane = beendet_waehrenddessen
    r(a.kern.takt(hm(11, 57)))  # Warnzeit: sonst ginge jetzt eine Warnung hinaus
    assert a.kern.fahrten == [] and a.handys() == [] and a.monkeys() == []


def test_schlafpruefung_nur_mit_gestellter_uhr(tmp_path, lade_fixture):  # M3
    a = mit_plan(tmp_path, itin("12:17"), uhr_gestellt=False)
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    r(a.kern.zeige_abfahrten(None, hm(0, 30)))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(0, 30)))
    assert ein.lade_zustand(a.pfad).get("schlaf_am") is None  # keine Nachtmarke mit ungestellter Uhr
    b = mit_plan(unter(tmp_path, "b"), itin("12:17"))
    r(b.kern.frage_route(ZIEL, None, False, True, hm(0, 30)))
    assert ein.lade_zustand(b.pfad)["schlaf_am"] == "2027-02-28"  # Kontrolle: mit Uhr wird sie gesetzt


# --- Korrekturrunde 2 (Rulings A4.4-R18, R19) -------------------------------------------------
def test_bekannter_ausfall_quelle_tot_zur_warnzeit_meldet_ausfall_auf_allen_kanaelen(tmp_path, anzeige_vertrag):  # R18 a
    a = route_gestartet(tmp_path)
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True)))  # bekannt vor der Warnzeit, kein Plan B
    taktet(a, hm(11, 30, 30), hm(11, 50), 60)
    assert warnmeldungen(a) == []
    a.sitz.antworte(PLAN, status=500)
    taktet(a, hm(11, 51), hm(11, 58), 60)
    text = "Die S9 um 12:17 fällt aus. Gerade keine aktuellen Daten für eine Alternative, bitte selbst prüfen."
    assert warnmeldungen(a) == [text] and len(a.monkeys()) == 2  # nie „Geh … los“
    d = a.kern.anzeige_daten(hm(11, 58))
    anzeige_vertrag(d)
    s9 = [x["status"] for x in d["warnung"]["plan"]["abschnitte"] if x["art"] != "fuss"]
    assert d["ansicht"] == "WARNUNG" and d["warnung"]["text"] == text and s9 == ["AUSFALL"]


def test_plan_b_offen_quelle_tot_zur_warnzeit_wand_zeigt_plan_b(tmp_path, anzeige_vertrag):  # R18 a
    a = route_gestartet(tmp_path)
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True), itin("12:37", trip="t2")))
    taktet(a, hm(11, 30, 30), hm(11, 50), 60)  # Plan B steht fest, seine Warnzeit ist 12:17
    a.sitz.antworte(PLAN, status=500)
    taktet(a, hm(11, 51), hm(12, 18), 60)
    text = ("Die S9 um 12:17 fällt aus. Plan B: Geh um 12:29 los, die S9 fährt um 12:37 nach Musterhausen Nord. "
            "Gerade keine aktuellen Daten, bitte selbst prüfen.")
    assert warnmeldungen(a) == [text] and len(a.monkeys()) == 2
    d = a.kern.anzeige_daten(hm(12, 18))
    anzeige_vertrag(d)
    w = d["warnung"]
    assert (d["ansicht"], w["text"], w["plan_b_aktiv"], w["losgehen"]) == ("WARNUNG", text, True, "12:29")
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True), itin("12:37", trip="t2")))
    taktet(a, hm(12, 19), hm(12, 30), 60)
    assert warnmeldungen(a) == [text]  # nach der Erholung nicht noch einmal


@pytest.mark.parametrize("quelle_tot", [False, True], ids=["live", "quelle_tot"])
def test_bekannter_ausfall_ohne_plan_b_kein_countdown_gegenprobe_mit_plan_b(tmp_path, anzeige_vertrag,
                                                                            quelle_tot):  # A4.4-R25, R28
    a = route_gestartet(tmp_path)
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True)))  # bekannt vor der Warnzeit, kein Plan B
    taktet(a, hm(11, 30, 30), hm(11, 50), 60)
    if quelle_tot:  # Pfad (a) der Korrekturrunde 2, sonst der Live-Pfad über `_ersatz`
        a.sitz.antworte(PLAN, status=500)
    taktet(a, hm(11, 51), hm(11, 58), 60)
    text = "Die S9 um 12:17 fällt aus. " + ("Gerade keine aktuellen Daten für eine Alternative, bitte selbst prüfen."
                                           if quelle_tot else "Es gibt gerade keine Ersatzverbindung.")
    d = a.kern.anzeige_daten(hm(11, 58))
    anzeige_vertrag(d)
    w = d["warnung"]
    assert (d["ansicht"], w["text"], w["plan_b_aktiv"]) == ("WARNUNG", text, False)
    assert (w["los_in_min"], w["losgehen"], w["keine_verbindung"]) == (None, None, True)  # kein „Los in … Min“
    # Gegenprobe: derselbe Ausfall, jetzt mit Plan B, zeigt wieder einen Countdown
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True), itin("12:37", trip="t2")))
    taktet(a, hm(11, 59), hm(12, 5), 60)
    g = a.kern.fahrten[0].gemeldet
    assert "KEINE_VERBINDUNG" not in g and any(k.startswith("PLAN_B:") for k in g)
    d = a.kern.anzeige_daten(hm(12, 5))
    anzeige_vertrag(d)
    w = d["warnung"]
    assert (w["plan_b_aktiv"], w["keine_verbindung"], w["losgehen"], w["los_in_min"]) == (True, False, "12:29", 24)


def _bus_faellt_aus():
    d = itin_umstieg("12:17")
    d["legs"][2]["cancelled"] = True  # nur der Bus 999 um 12:45 fällt aus, die S9 fährt
    return d


@pytest.mark.parametrize("antwort,grund", [
    (lambda: plan_antwort(_bus_faellt_aus()), "Der Bus 999 um 12:45 fällt aus. Es gibt gerade keine Ersatzverbindung."),
    (lambda: plan_antwort(itin("12:37", trip="t2", ausfall=True)), "Die Verbindung wird nicht mehr angeboten. Alternative selbst prüfen."),
], ids=["spaetere_fahrt_faellt_aus", "nicht_mehr_angeboten"])
def test_plan_a_geplatzt_erste_fahrt_faehrt_trotzdem_kein_countdown(tmp_path, anzeige_vertrag, antwort, grund):  # R28
    a = mit_plan(tmp_path, itin_umstieg("12:17"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    assert a.kern.starte_route(hm(11, 30)) is True
    a.sitz.antworte(PLAN, json=antwort())  # kein Plan B
    taktet(a, hm(11, 30, 30), hm(11, 58), 60)
    d = a.kern.anzeige_daten(hm(11, 58))
    anzeige_vertrag(d)
    w = d["warnung"]
    assert w["text"] == grund  # Band-Text aus `warntexte`
    assert w["grund"] == ("ausfall" if "fällt aus" in grund else "weg")
    assert (w["keine_verbindung"], w["los_in_min"], w["losgehen"], w["plan_b_aktiv"]) == (True, None, None, False)
    assert w["plan"]["abschnitte"][1]["status"] == ("PUENKTLICH" if w["grund"] == "ausfall" else "KEINE_PROGNOSE")  # R9


def test_danach_zeile_ohne_verbindung_nennt_keine_minuten(tmp_path, anzeige_vertrag):  # R30 I1
    a = mit_plan(tmp_path, itin("12:17"), itin("12:27", trip="t2"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    assert a.kern.starte_route(hm(11, 30)) is True  # S9 12:17, los 12:09
    r(a.kern.frage_route(Ort("Musterhausen Ost", 50.2, 10.2, "syn_stop_o"), hm(12, 55), True, True, hm(11, 31)))
    assert a.kern.starte_route(hm(11, 31)) is True  # S9 12:27, los 12:19
    taktet(a, hm(11, 57), hm(11, 57))
    assert a.kern.anzeige_daten(hm(11, 57, 5))["warnung"]["danach"] == ["danach: S9 um 12:27, los in 22 Min."]
    zweite = next(x for x in a.kern.fahrten if "WARNUNG_START" not in x.gemeldet)
    zweite.gemeldet |= {"KEINE_VERBINDUNG", "WARNUNG_START"}  # ihr Plan A ist geplatzt, kein Plan B
    d = a.kern.anzeige_daten(hm(11, 57, 5))
    anzeige_vertrag(d)
    w = d["warnung"]
    assert (w["danach"], w["los_in_min"], w["keine_verbindung"]) == (["danach: S9 um 12:27, keine Verbindung."], 12,
                                                                    False)


def test_keine_verbindung_ohne_lesbaren_warntext_nie_geh_los(tmp_path):  # R30 M2
    a = route_gestartet(tmp_path)
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True)))  # kein Plan B
    taktet(a, hm(11, 30, 30), hm(11, 58), 60)
    z = json.loads(a.pfad.read_text(encoding="utf-8"))
    z["warntexte"] = ["kaputt"]  # dieser Teil der zustand.json ist unlesbar und wird beim Laden übersprungen
    a.pfad.write_text(json.dumps(z), encoding="utf-8")
    w = a.neustart().anzeige_daten(hm(11, 58))["warnung"]
    assert (w["keine_verbindung"], w["text"]) == (True, "Keine Verbindung, bitte selbst prüfen.")


def test_erholung_von_plan_a_countdown_erst_nach_zweiter_heiler_antwort(tmp_path, anzeige_vertrag):  # R30 M3
    a = route_gestartet(tmp_path)
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True)))  # kein Plan B
    taktet(a, hm(11, 30, 30), hm(11, 58), 60)
    assert a.kern.anzeige_daten(hm(11, 58))["warnung"]["keine_verbindung"] is True
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17")))  # die S9 fährt doch

    def bis_zur_abfrage(t):
        n = len(a.sitz.urls(PLAN))
        while len(a.sitz.urls(PLAN)) == n:
            t += timedelta(seconds=30)
            assert t < hm(12, 9)
            r(a.kern.takt(t))
        return t
    t = bis_zur_abfrage(hm(11, 58))  # erste heile Antwort: HEIL1-Fenster, die Marke steht noch
    w = a.kern.anzeige_daten(t)["warnung"]
    assert "HEIL1" in a.kern.fahrten[0].gemeldet and (w["keine_verbindung"], w["los_in_min"]) == (True, None)
    t = bis_zur_abfrage(t)  # zweite heile Antwort: Erholung bestätigt, der Countdown ist zurück
    d = a.kern.anzeige_daten(t)
    anzeige_vertrag(d)
    w = d["warnung"]
    assert (w["keine_verbindung"], w["losgehen"], w["los_in_min"]) == (False, "12:09", 12 * 60 + 9 - t.hour * 60 - t.minute)
    assert w["text"].startswith("Die Verbindung klappt wieder:")


def _luecke(tmp_path, fest):
    """Feste Ankunftsfahrt: „Keine Verbindungsdaten“ um 06:22, Erholung um 06:27, echte Warnzeit erst 06:28."""
    a = Aufbau(tmp_path, einst={"feste_fahrten": [fest]})
    a.sitz.antworte(PLAN, status=500)
    taktet(a, hm(6, 20), hm(6, 22), 60)
    a.sitz.antworte(PLAN, json=plan_antwort(itin("06:48")))
    taktet(a, hm(6, 23), hm(6, 27), 60)
    assert warnmeldungen(a) == ["Keine Verbindungsdaten, bitte selbst prüfen."]
    assert a.kern.fahrten[0].verbindung is not None
    return a


LUECKE_FEST = {**FEST, "zeit": "07:27", "ankunft": True}


def test_route_beenden_zwischen_erholung_und_warnzeit(tmp_path):  # R18 b (Re-Review Neuer Fehler 1)
    a = _luecke(tmp_path, LUECKE_FEST)
    assert a.kern.beende_route(hm(6, 27, 30)) is True and a.kern.fahrten == []
    r(a.kern.speichere_einstellungen({"feste_fahrten": [LUECKE_FEST]}))  # Tagesmarke: kommt heute nicht wieder
    taktet(a, hm(6, 28), hm(6, 40), 60)
    assert warnmeldungen(a) == ["Keine Verbindungsdaten, bitte selbst prüfen."] and len(a.monkeys()) == 2
    assert a.kern.fahrten == []


def test_einstellungen_speichern_in_der_luecke_meldet_nicht_doppelt(tmp_path):  # R18 b
    a = _luecke(tmp_path, LUECKE_FEST)
    a.sitz.antworte(PLAN, status=500)  # die Quelle ist wieder tot
    r(a.kern.speichere_einstellungen({"feste_fahrten": [LUECKE_FEST]}))  # die gemeldete Fahrt bleibt stehen
    taktet(a, hm(6, 27, 30), hm(6, 40), 60)
    assert warnmeldungen(a) == ["Keine Verbindungsdaten, bitte selbst prüfen.",
                                "Ohne aktuelle Daten: Geh um 06:40 los (letzter Stand)."]


@pytest.mark.parametrize("start, danach", [(hm(11, 30), "DASHBOARD"), (hm(0, 55), "SCHLAF")], ids=["tags", "nachts"])  # nachts: D-105
def test_frischer_pi_zeigt_den_qr_code_bis_das_passwort_gesetzt_ist(tmp_path, anzeige_vertrag, start, danach):  # R19 c
    url = "http://192.168.1.50:8080/einstellungen"
    (tmp_path / "web").mkdir()
    k = Kern.laden(tmp_path, echte_quellen(), ausgaenge.Attrappe(), True, sitzung=Sitzung(), einstellungen_url=lambda: url)
    t, ansichten = start, set()
    while t < start + timedelta(minutes=10):  # länger als ein Overlay gilt (2 Min.), Takt alle 5 s
        r(k.takt(t))
        for s in (0, 4):
            d = k.anzeige_daten(t + timedelta(seconds=s))
            ansichten.add(d["ansicht"])
        t += timedelta(seconds=5)
    assert ansichten == {"EINSTELLUNGEN_QR"} and d["qr"]["url"] == url
    anzeige_vertrag(d)

    async def passwort_setzen():  # derselbe Weg wie auf dem Handy: die Einstellungs-API schreibt die Datei
        app = web.Application()
        app.add_routes(routen(k, {"geheimnisse": k.geheimnisse_pfad, "web": tmp_path / "web"}, lambda: t))
        async with TestClient(TestServer(app)) as c:
            async with c.post("/api/passwort-setzen", json={"passwort": "test-passwort-123"},
                              headers={"Origin": f"http://{c.host}:{c.port}"}) as p:
                assert p.status == 204
    r(passwort_setzen())
    r(k.takt(t))  # beim nächsten Takt ist der QR-Code weg, nicht erst nach Ablauf
    assert k.anzeige_daten(t)["ansicht"] == danach
    taktet(SimpleNamespace(kern=k), t, t + timedelta(minutes=5), 5)
    assert k.anzeige_daten(t + timedelta(minutes=5))["ansicht"] == danach
    # kaputte Datei mit Passwort und Zugangsdaten: kein QR-Code (Passwort-setzen ist gesperrt)
    c = unter(tmp_path, "c")
    (c / "geheimnisse.json").write_text("{kaputt", encoding="utf-8")
    kc = Kern.laden(c, echte_quellen(), ausgaenge.Attrappe(), True, sitzung=Sitzung(), einstellungen_url=lambda: url)
    taktet(SimpleNamespace(kern=kc), hm(11, 30), hm(11, 35), 5)
    assert kc.anzeige_daten(hm(11, 35))["ansicht"] == "DASHBOARD"


def test_frischer_pi_ohne_heimnetz_zeigt_dauerhaft_den_hinweis(tmp_path):  # R19 c
    adresse = []

    def url():
        if not adresse:
            raise OSError("kein Netz")
        return adresse[0]
    k = Kern.laden(tmp_path, echte_quellen(), ausgaenge.Attrappe(), True, sitzung=Sitzung(), einstellungen_url=url)
    taktet(SimpleNamespace(kern=k), hm(11, 30), hm(11, 45), 5)  # länger als der Hinweis allein gilt (10 Min.)
    d = k.anzeige_daten(hm(11, 45, 4))
    assert d["ansicht"] == "DASHBOARD" and d["qr"] is None and "noch nicht bekannt" in d["hinweis"]
    adresse.append("http://192.168.1.50:8080/einstellungen")  # das WLAN ist da (z. B. kurz nach dem Start)
    r(k.takt(hm(11, 45, 5)))
    d = k.anzeige_daten(hm(11, 45, 6))
    assert d["ansicht"] == "EINSTELLUNGEN_QR" and d["hinweis"] is None  # kein alter Hinweis neben dem QR-Code


# --- Pixoo (PX3) --------------------------------------------------------------------------
PIX = {**EINST, "bildschirm_methode": "pixoo", "pixoo": {**STANDARD["pixoo"], "ip": "192.168.1.50"}}


def kern_mit(tmp_path, einst, **kw):
    a = Aufbau(tmp_path, einst=einst, uhr_gestellt=kw.pop("uhr_gestellt", True), pixoo=kw.pop("pixoo", None))
    if "ausgaenge" in kw:
        a.kern.aus = kw.pop("ausgaenge")
    assert not kw
    return a.kern


def test_pixoo_bekommt_bild_nur_bei_methode_pixoo(tmp_path):
    a = PixooAttrappe()
    k = kern_mit(tmp_path, PIX, pixoo=a)
    r(takt(k, hm(7, 5)))
    assert a.protokoll == [("an", True), ("bild", 12288), ("helligkeit", 90)]  # Reihenfolge: R-PX-11
    a2 = PixooAttrappe()
    k2 = kern_mit(unter(tmp_path, "b"), {**PIX, "bildschirm_methode": "schwarz"}, pixoo=a2)
    r(takt(k2, hm(7, 5)))
    assert not a2.protokoll


def test_pixoo_schlaf_aus_und_nachts_dunkel(tmp_path):
    a = PixooAttrappe()
    k = kern_mit(tmp_path, {**PIX, "schlaf_ab": "01:00", "spaetestens_wach": "06:00"}, pixoo=a)
    r(takt(k, hm(3, 0)))                                   # Schlaf: aus, kein Bild
    assert ("an", False) in a.protokoll and ("bild", 12288) not in a.protokoll
    k.geweckt_am = hm(3, 1)
    r(takt(k, hm(3, 1)))                                   # geweckt (D-18): an, Nachthelligkeit, Bild
    assert ("an", True) in a.protokoll and ("helligkeit", 10) in a.protokoll and ("bild", 12288) in a.protokoll


def test_pixoo_schlaf_wiederholt_aus_alle_5_min(tmp_path):
    a = PixooAttrappe()
    k = kern_mit(tmp_path, PIX, pixoo=a)
    r(takt(k, hm(3, 0)))
    r(takt(k, hm(3, 4, 59)))
    assert a.protokoll == [("an", False)]
    r(takt(k, hm(3, 5)))
    assert a.protokoll == [("an", False), ("an", False)]


def test_pixoo_summer_bei_warnung_start(tmp_path):
    a = PixooAttrappe()
    auf = route_gestartet(tmp_path, einst=PIX, pixoo=a)
    r(takt(auf.kern, hm(11, 30)))
    assert ("summer",) not in a.protokoll
    r(takt(auf.kern, hm(11, 57)))
    assert a.protokoll.count(("summer",)) == 1
    k2 = auf.neustart()
    r(takt(k2, hm(11, 58)))
    assert a.protokoll.count(("summer",)) == 1  # nach Neustart nicht noch einmal (R15)
    for name, einst in (("ohne_summer", {**PIX, "pixoo": {**PIX["pixoo"], "summer": False}}),
                        ("ohne_bildschirm", {**PIX, "kanaele": {**STANDARD["kanaele"], "bildschirm": False}})):
        b = PixooAttrappe()
        auf = route_gestartet(unter(tmp_path, name), einst=einst, pixoo=b)
        r(takt(auf.kern, hm(11, 57)))
        assert len(auf.handys()) == 1 and ("summer",) not in b.protokoll, name


def test_pixoo_ausfall_meldet_nach_30_min_aufs_handy(tmp_path):
    a = PixooAttrappe(antwortet=False)
    aus = ausgaenge.Attrappe()
    k = kern_mit(tmp_path, PIX, pixoo=a, ausgaenge=aus)
    for m in range(0, 37, 5):  # die Überwachung meldet erst nach mehr als 30 Min.
        r(takt(k, hm(7, m)))
    assert any(e[0] == "handy" and "Pixoo" in e[2] for e in aus.protokoll)


def _pixoo_meldungen(a):
    return [h[2] for h in a.handys() if "Pixoo" in h[2]]


def _pixoo_ok(k, t):
    return next(q["ok"] for q in k.status(t)["quellen"] if q["name"] == "pixoo")


def test_pixoo_fehlschlag_ohne_gestellte_uhr_ist_kein_ausfall(tmp_path):
    a = Aufbau(tmp_path, einst=PIX, uhr_gestellt=False, pixoo=PixooAttrappe(antwortet=False))
    taktet(a, hm(22, 10), hm(22, 11))  # nach dem Stromausfall: falsche Uhrzeit, WLAN fehlt noch
    a.kern.uhr_gestellt = True
    taktet(a, hm(12, 0, tag=2), hm(12, 30, tag=2), 60)
    assert _pixoo_meldungen(a) == []
    taktet(a, hm(12, 31, tag=2), hm(13, 0, tag=2), 60)  # jetzt ist es ein echter Ausfall
    assert _pixoo_meldungen(a) == ["Pixoo-Anzeige ist seit 12:00 Uhr nicht erreichbar."]


def test_pixoo_ausfall_endet_mit_dem_ausschalten(tmp_path):
    p = PixooAttrappe(antwortet=False)
    a = Aufbau(tmp_path, einst=PIX, pixoo=p)
    r(takt(a.kern, hm(0, 58)))
    assert _pixoo_ok(a.kern, hm(0, 58)) is False
    p.antwortet = True
    r(takt(a.kern, hm(1, 0)))  # Schlaf: gezeichnet wird bis zum Morgen nicht mehr
    assert p.protokoll == [("an", False)] and _pixoo_ok(a.kern, hm(1, 0)) is True


@pytest.mark.parametrize("teil", [{"bildschirm_methode": "schwarz"}, {"pixoo": {**STANDARD["pixoo"]}}],
                         ids=["andere_methode", "ohne_adresse"])
def test_pixoo_ausfall_endet_wenn_er_nicht_mehr_benutzt_wird(tmp_path, teil):
    a = Aufbau(tmp_path, einst=PIX, pixoo=PixooAttrappe(antwortet=False))
    r(takt(a.kern, hm(7, 5)))
    assert _pixoo_ok(a.kern, hm(7, 5)) is False
    r(speichere(a.kern, teil))
    r(takt(a.kern, hm(7, 6)))
    assert _pixoo_ok(a.kern, hm(7, 6)) is True
    r(speichere(a.kern, {k: PIX[k] for k in teil}))
    r(takt(a.kern, hm(8, 0)))  # wieder eingeschaltet: der Ausfall von 07:05 zählt nicht mit
    assert _pixoo_meldungen(a) == []


def test_pixoo_nachts_stromlos_bekommt_morgens_die_helligkeit(tmp_path):  # R-PX-17
    p = PixooAttrappe()
    a = Aufbau(tmp_path, einst={**PIX, "spaetestens_wach": "10:00"}, pixoo=p)
    taktet(a, hm(0, 50), hm(1, 59), 60)
    assert ("helligkeit", 90) in p.protokoll
    p.antwortet = False
    taktet(a, hm(2, 0), hm(3, 59), 60)
    p.antwortet = True
    p.protokoll.clear()
    taktet(a, hm(4, 0), hm(9, 59), 60)
    assert set(p.protokoll) == {("an", False)}
    p.protokoll.clear()
    taktet(a, hm(10, 0), hm(10, 5))
    assert p.protokoll[:3] == [("an", True), ("bild", 12288), ("helligkeit", 90)]


def test_wechsel_von_pixoo_schaltet_die_tafel_aus(tmp_path):  # R-PX-18
    p = PixooAttrappe()
    a = Aufbau(tmp_path, einst=PIX, pixoo=p)
    r(takt(a.kern, hm(7, 5)))
    p.protokoll.clear()
    r(speichere(a.kern, {"fussweg_min": 9, "pixoo": PIX["pixoo"], "bildschirm_methode": "pixoo"}))
    assert p.protokoll == []  # nichts davon hat sich geändert
    r(speichere(a.kern, {"bildschirm_methode": "schwarz"}))
    taktet(a, hm(7, 6), hm(7, 20), 60)
    assert p.protokoll == [("an", False)]
    assert ("bildschirm", True, "schwarz") in a.aus.protokoll


def test_wechsel_zu_pixoo_schaltet_die_tafel_ein(tmp_path):  # R-PX-18
    p = PixooAttrappe()
    a = Aufbau(tmp_path, einst={**PIX, "bildschirm_methode": "schwarz"}, pixoo=p)
    r(takt(a.kern, hm(7, 5)))
    r(speichere(a.kern, {"bildschirm_methode": "pixoo"}))
    assert p.protokoll == []
    r(takt(a.kern, hm(7, 6)))
    assert p.protokoll == [("an", True), ("bild", 12288), ("helligkeit", 90)]


@pytest.mark.parametrize("alt_antwortet", [True, False])
def test_neue_pixoo_adresse_alte_aus_neue_sofort_an(tmp_path, alt_antwortet):  # R-PX-18
    a = Aufbau(tmp_path, einst=PIX, pixoo=Pixoo())
    alt, neu = "http://192.168.1.50:80/post", "http://192.168.1.51:80/post"
    a.sitz.antworte(alt, json={"error_code": 0}, fehler=None if alt_antwortet else OSError())
    a.sitz.antworte(neu, json={"error_code": 0})
    r(takt(a.kern, hm(7, 5)))
    a.sitz.aufrufe.clear()
    r(speichere(a.kern, {"pixoo": {**PIX["pixoo"], "ip": "192.168.1.51"}}))
    r(takt(a.kern, hm(7, 5, 5)))  # auch nach einem Fehlschlag an der alten Adresse ohne Wartezeit
    an_aus = [(x["url"], x["body"]["OnOff"]) for x in a.sitz.aufrufe
              if x["url"] in (alt, neu) and x["body"]["Command"] == "Channel/OnOffScreen"]
    assert an_aus == [(alt, 0), (neu, 1)] and _pixoo_ok(a.kern, hm(7, 5, 5)) is True
    assert "Draw/SendHttpGif" in [x["body"]["Command"] for x in a.sitz.aufrufe if x["url"] == neu]


def test_pixoo_ohne_adresse_weder_aufruf_noch_ausfall(tmp_path):
    a = PixooAttrappe()
    k = kern_mit(tmp_path, {**PIX, "pixoo": {**STANDARD["pixoo"]}}, pixoo=a)
    for m in range(0, 37, 5):
        r(takt(k, hm(7, m)))
    assert not a.protokoll and "pixoo" not in k._ausfall_seit
    assert {q["name"]: q["benoetigt"] for q in k.status(hm(7, 35))["quellen"]}["pixoo"] is False


def test_uhr_wird_gestellt_erreicht_den_pixoo(tmp_path):
    a = PixooAttrappe()
    k = kern_mit(tmp_path, PIX, pixoo=a, uhr_gestellt=False)
    r(takt(k, hm(7, 5)))
    assert ("bild", 12288) in a.protokoll


def test_status_zeigt_pixoo_quelle(tmp_path):
    k = kern_mit(tmp_path, PIX, pixoo=PixooAttrappe())
    r(takt(k, hm(7, 5)))
    assert any(q["name"] == "pixoo" and q["titel"] == "Pixoo-Anzeige" and q["ok"] for q in k.status(hm(7, 5))["quellen"])


def test_pixoo_fehler_im_zeichnen_stoppt_den_takt_nicht(tmp_path, caplog):
    class Kaputt(PixooAttrappe):
        async def zeige(self, *a):
            raise RuntimeError("192.168.1.50 geheim")
    k = kern_mit(tmp_path, PIX, pixoo=Kaputt())
    r(takt(k, hm(7, 5)))
    assert "RuntimeError" in caplog.text and "geheim" not in caplog.text


def test_pixoo_token_geht_ans_geraet_aber_nicht_in_zustand_json(tmp_path):
    a = Aufbau(tmp_path, einst=PIX, geheim={"pixoo_token": "test-pixoo-token"}, pixoo=Pixoo())
    a.sitz.antworte("http://192.168.1.50:80/post", json={"error_code": 0})
    r(takt(a.kern, hm(7, 5)))
    assert {x["body"].get("DeviceToken") for x in a.sitz.urls("http://192.168.1.50")} == {"test-pixoo-token"}
    text = a.pfad.read_text(encoding="utf-8")
    assert "fahrten" in text and "token" not in text


def test_grund_anschluss_in_der_anzeige(tmp_path, anzeige_vertrag):  # D-115
    a = mit_plan(tmp_path, itin_umstieg("12:17"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    assert a.kern.starte_route(hm(11, 30)) is True
    d = itin_umstieg("12:17")
    d["legs"][1]["to"]["arrival"] = d["legs"][1]["endTime"] = hm(12, 50).isoformat()  # Bus 999 um 12:45 ist weg
    a.sitz.antworte(PLAN, json=plan_antwort(d))
    taktet(a, hm(11, 30, 30), hm(11, 58), 60)
    d = a.kern.anzeige_daten(hm(11, 58))
    anzeige_vertrag(d)
    w = d["warnung"]
    assert (w["keine_verbindung"], w["grund"]) == (True, "anschluss")
    assert w["text"] == "Der Anschluss in Umsteigehausen ist weg. Alternative selbst prüfen."


def test_erholung_titel_ansage_und_prioritaet(tmp_path):  # D-114
    a = route_gestartet(tmp_path)
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True)))
    taktet(a, hm(11, 30, 30), hm(11, 58), 60)
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17")))
    vorher = len(a.monkeys())
    taktet(a, hm(11, 59), hm(12, 8))
    assert [h[1] for h in a.handys()][-1] == "Verbindung klappt wieder" and a.handys()[-1][3] is True
    assert len(a.monkeys()) == vorher + 2


def test_nicht_mehr_angeboten_zeigt_nie_puenktlich_oder_verspaetet(tmp_path, anzeige_vertrag):  # HA-K-R9, D-06
    a = route_gestartet(tmp_path)  # S9 12:17, zuletzt mit Prognose
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:37", trip="t2", ausfall=True)))  # t1 fehlt, kein Plan B
    taktet(a, hm(11, 30, 30), hm(11, 58), 60)
    d = a.kern.anzeige_daten(hm(11, 58))
    anzeige_vertrag(d)
    w = d["warnung"]
    assert w["grund"] == "weg"
    assert {x["status"] for x in w["plan"]["abschnitte"]} == {"KEINE_PROGNOSE"}


def test_verschwundener_plan_b_nach_ausfall_zeigt_nie_puenktlich(tmp_path, anzeige_vertrag):  # Review I2 a
    a = route_gestartet(tmp_path)  # S9 12:17, Plan B 12:37
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True), itin("12:37", trip="t2")))
    taktet(a, hm(11, 30, 30), hm(11, 40), 60)  # Plan B gilt schon vor der Warnzeit
    a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17", ausfall=True)))
    taktet(a, hm(11, 41), hm(12, 18), 60)
    d = a.kern.anzeige_daten(hm(12, 18))
    anzeige_vertrag(d)
    assert d["warnung"]["grund"] == "ausfall"
    assert {x["status"] for x in d["warnung"]["plan"]["abschnitte"]} == {"KEINE_PROGNOSE"}


def test_verschwundene_fahrt_nach_anschluss_weg_zeigt_nie_puenktlich(tmp_path, anzeige_vertrag):  # Review I2 b
    a = mit_plan(tmp_path, itin_umstieg("12:17"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    assert a.kern.starte_route(hm(11, 30)) is True
    knapp = itin_umstieg("12:17")
    s9 = itin("12:17", delay=10)["legs"][1]
    knapp["legs"][1] = {**s9, "to": {**knapp["legs"][1]["to"], "arrival": s9["to"]["arrival"]}, "endTime": s9["endTime"]}
    a.sitz.antworte(PLAN, json=plan_antwort(knapp))
    taktet(a, hm(11, 30, 30), hm(12, 10), 60)
    assert a.kern.anzeige_daten(hm(12, 10))["warnung"]["grund"] == "anschluss"
    a.sitz.antworte(PLAN, json=plan_antwort(itin("13:30", trip="t9", ausfall=True)))
    taktet(a, hm(12, 11), hm(12, 18), 60)
    d = a.kern.anzeige_daten(hm(12, 18))
    anzeige_vertrag(d)
    assert d["warnung"]["grund"] == "anschluss"
    assert {x["status"] for x in d["warnung"]["plan"]["abschnitte"]} == {"KEINE_PROGNOSE"}


# --- EB5: Losgehzeit, ausgeblendete Ziele ---------------------------------------------------
def abf(soll, ist="soll", ziel="Beispielstadt", ausfall=False, linie="S9"):
    ist = soll if ist == "soll" else ist
    return Abfahrt(linie, ziel, "zug", soll, ist, status_aus(soll, ist, ist is not None, ausfall), "1",
                   f"syn-{soll.isoformat()}-{ziel}")


def tafel(tmp_path, jetzt, *abfahrten, **einst):
    """Abfahrten-Ansicht offen, Tafel direkt im Cache."""
    a = Aufbau(tmp_path, einst={"fussweg_min": 5, **einst})
    a.kern.ab_cache["openboards"] = (list(abfahrten), jetzt)
    a.kern.abfahrten_offen = True
    return a.kern


def ziele(d):
    return [z["ziel"] for z in d["abfahrten"]["zeilen"]]


def test_ausgeblendetes_ziel_fehlt_nur_auf_dem_pixoo(tmp_path, anzeige_vertrag):
    k = tafel(tmp_path, hm(11, 30), abf(hm(11, 40), ziel="Testdorf"), abf(hm(11, 50)),
              ziele_ausblenden=["Testdorf"])
    pixoo, browser = k.pixoo_daten(hm(11, 30)), k.anzeige_daten(hm(11, 30))
    anzeige_vertrag(pixoo)
    anzeige_vertrag(browser)
    assert ziele(browser) == ["Testdorf", "Beispielstadt"] and ziele(pixoo) == ["Beispielstadt"]
    assert browser["abfahrten"]["los"]["min"] == 5 and pixoo["abfahrten"]["los"]["min"] == 15  # je eigene Liste


def test_unbekanntes_ziel_bleibt_auf_dem_pixoo(tmp_path):
    k = tafel(tmp_path, hm(11, 30), abf(hm(11, 40), ziel="Musterhausen Ost"), ziele_ausblenden=["Testdorf"])
    assert ziele(k.pixoo_daten(hm(11, 30))) == ["Musterhausen Ost"]


@pytest.mark.parametrize("jetzt, ab, soll", [
    (datetime(2027, 3, 1, 23, 58, tzinfo=BERLIN), datetime(2027, 3, 2, 0, 10, tzinfo=BERLIN), 7),
    # Sommerzeit beginnt (2:00 -> 3:00) und endet (3:00 -> 2:00): echte Minuten, nicht Wandzeit
    (datetime(2027, 3, 28, 1, 58, tzinfo=BERLIN), datetime(2027, 3, 28, 3, 10, tzinfo=BERLIN), 7),
    (datetime(2027, 10, 31, 2, 58, tzinfo=BERLIN), datetime(2027, 10, 31, 2, 10, fold=1, tzinfo=BERLIN), 7),
])
def test_los_minuten_ueber_mitternacht_und_zeitumstellung(tmp_path, jetzt, ab, soll):
    k = tafel(tmp_path, jetzt, abf(ab))
    assert k.anzeige_daten(jetzt)["abfahrten"]["los"] == {"min": soll, "prognose": True}


def los(tmp_path, *abfahrten):
    return tafel(tmp_path, hm(11, 30), *abfahrten).anzeige_daten(hm(11, 30))["abfahrten"]["los"]


def test_los_ueberspringt_den_ausfall(tmp_path):
    assert los(tmp_path, abf(hm(11, 40), ausfall=True), abf(hm(11, 50))) == {"min": 15, "prognose": True}


def test_los_wird_negativ_wenn_zu_fuss_nicht_mehr_zu_schaffen(tmp_path):
    assert los(tmp_path, abf(hm(11, 33)))["min"] == -2


def test_abfahrt_in_0_minuten_bleibt_und_los_gehoert_zur_naechsten(tmp_path):
    k = tafel(tmp_path, hm(11, 30), abf(hm(11, 30)), abf(hm(11, 45), ziel="Testdorf"))
    d = k.anzeige_daten(hm(11, 30))["abfahrten"]
    assert [z["in_min"] for z in d["zeilen"]] == [0, 15] and d["los"]["min"] == 10


def test_los_ohne_prognose_ist_als_solches_markiert(tmp_path):
    assert los(tmp_path, abf(hm(11, 40), ist=None)) == {"min": 5, "prognose": False}


def test_los_nur_aus_den_ersten_drei_zeilen(tmp_path):
    weg = [abf(hm(11, 31 + n), ausfall=True) for n in range(3)]
    assert los(tmp_path, *weg, abf(hm(11, 50))) is None


# --- EB5: Himmel und Wetter -------------------------------------------------------------------
@pytest.mark.parametrize("heimat", [None, {**HEIM, "lat": None, "lon": None}])
@pytest.mark.parametrize("stunde, hoehe, vormittag", [(7, -20, True), (8, 20, True), (17, 20, False), (18, -20, False)])
def test_himmel_ohne_koordinaten_nach_uhrzeit(tmp_path, heimat, stunde, hoehe, vormittag):
    a = Aufbau(tmp_path, einst={"heimat": heimat})
    h = a.kern.anzeige_daten(hm(stunde, 0))["himmel"]
    assert (h["hoehe"], h["vormittag"], h["finsternis"]) == (hoehe, vormittag, None) and 0 <= h["mond"] <= 1
    r(a.kern.takt(hm(12, 0)))
    assert a.wetter.aufrufe == []  # ohne Koordinaten kein Abruf


def test_himmel_mit_koordinaten_und_ohne_uhr_null(tmp_path):
    a = Aufbau(tmp_path)
    h = a.kern.anzeige_daten(hm(12, 0))["himmel"]
    assert 30 < h["hoehe"] < 33 and h["hoehe"] == round(h["hoehe"], 1) and h["mond"] == round(h["mond"], 2)
    a.neustart(uhr_gestellt=False)
    assert a.kern.anzeige_daten(hm(12, 0))["himmel"] is None


def test_koordinate_null_ist_gueltig(tmp_path):
    a = Aufbau(tmp_path, einst={"heimat": {**HEIM, "lat": 0.0, "lon": 0.0}})
    r(a.kern.takt(hm(11, 30)))
    assert [x[:2] for x in a.wetter.aufrufe] == [(0.0, 0.0)]


def test_wetter_hoechstens_einmal_je_30_minuten(tmp_path, anzeige_vertrag):
    a = Aufbau(tmp_path)
    taktet(a, hm(11, 30), hm(11, 59, 30))
    assert len(a.wetter.aufrufe) == 1 and a.wetter.aufrufe[0][2].startswith("wandanzeige/")
    taktet(a, hm(12, 0), hm(12, 0))
    assert len(a.wetter.aufrufe) == 2
    d = a.kern.anzeige_daten(hm(12, 0))
    anzeige_vertrag(d)
    assert d["wetter"] == {"lage": "sonne", "temp": 12}


def test_wetter_nie_im_schlaf_und_nicht_ohne_uhr_oder_einstellung(tmp_path):
    a = Aufbau(tmp_path)
    taktet(a, hm(1, 30), hm(5, 59), 600)
    assert a.wetter.aufrufe == []
    a.neustart(uhr_gestellt=False)
    r(a.kern.takt(hm(11, 30)))
    assert a.wetter.aufrufe == []
    b = Aufbau(unter(tmp_path, "b"), einst={"wetter": False})
    r(b.kern.takt(hm(11, 30)))
    assert b.wetter.aufrufe == [] and b.kern.anzeige_daten(hm(11, 30))["wetter"] is None


def test_wetterausfall_neuer_versuch_nach_10_min_und_keine_stoerung(tmp_path, lade_fixture):
    def frische(a):
        a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
        r(a.kern.takt(hm(11, 29)))  # erst danach öffnen: der erste Takt schließt die Ansicht
        r(a.kern.zeige_abfahrten(None, hm(11, 30)))
        r(a.kern.takt(hm(11, 30)))
        d = a.kern.anzeige_daten(hm(11, 30))
        assert d["ansicht"] == "ABFAHRTEN" and d["frische"]["veraltet"] is False
        return d["frische"]

    gut = frische(Aufbau(unter(tmp_path, "b")))
    a = Aufbau(tmp_path)
    a.wetter.wert = QuelleFehler("Bright Sky: HTTP 500")
    assert frische(a) == gut and a.kern.anzeige_daten(hm(11, 30))["wetter"] is None
    taktet(a, hm(11, 31), hm(11, 38, 30))
    assert len(a.wetter.aufrufe) == 1
    taktet(a, hm(11, 39), hm(11, 39))
    assert len(a.wetter.aufrufe) == 2
    d = a.kern.anzeige_daten(hm(11, 39))  # direkt nach dem Fehlschlag: die Tafel ist weiter frisch
    assert d["ansicht"] == "ABFAHRTEN" and d["frische"] == {"stand": "11:39", "veraltet": False, "text": None}
    assert "wetter" not in a.kern._ausfall_seit
    assert "wetter" not in [q["name"] for q in a.kern.status(hm(11, 39))["quellen"]]


def test_wetterfehler_im_protokoll_ohne_koordinaten_und_adresse(tmp_path, caplog):
    a = Aufbau(tmp_path, einst={"heimat": {**HEIM, "lat": 50.1234, "lon": 10.5678}})
    a.wetter.wert = OSError("https://api.brightsky.dev/current_weather?lat=50.1&lon=10.6 (50.1234, 10.5678)")
    r(a.kern.takt(hm(11, 30)))
    assert "Wetter: OSError" in caplog.text
    for geheim in ("50.1", "10.5", "10.6", "brightsky", "http"):
        assert geheim not in caplog.text, geheim


def test_wetter_ausgeschaltet_holt_und_zeigt_nichts_mehr(tmp_path):
    a = Aufbau(tmp_path)
    r(a.kern.takt(hm(11, 30)))
    assert a.kern.anzeige_daten(hm(11, 30))["wetter"] is not None
    r(a.kern.speichere_einstellungen({"wetter": False}))
    assert a.kern.anzeige_daten(hm(11, 30))["wetter"] is None
    r(a.kern.takt(hm(12, 30)))
    assert len(a.wetter.aufrufe) == 1


def test_ohne_repo_url_kein_wetterabruf(tmp_path, caplog):
    a = Aufbau(tmp_path, einst={"repo_url": ""})
    r(a.kern.takt(hm(11, 30)))
    assert a.wetter.aufrufe == [] and "Wetter: ValueError" in caplog.text


def test_wetter_bleibt_beim_ausfall_2_stunden(tmp_path):
    a = Aufbau(tmp_path)
    r(a.kern.takt(hm(11, 30)))
    a.wetter.wert = QuelleFehler("aus")
    r(a.kern.takt(hm(12, 0)))
    assert a.kern.anzeige_daten(hm(13, 30))["wetter"] == {"lage": "sonne", "temp": 12}
    assert a.kern.anzeige_daten(hm(13, 30, 1))["wetter"] is None


def test_neue_heimat_verwirft_das_alte_wetter_und_holt_neu(tmp_path):
    a = Aufbau(tmp_path)
    r(a.kern.takt(hm(11, 30)))
    r(a.kern.speichere_einstellungen({"heimat": {**HEIM, "lat": 51.0}}))
    assert a.kern.anzeige_daten(hm(11, 30))["wetter"] is None
    r(a.kern.takt(hm(11, 31)))
    assert [x[0] for x in a.wetter.aufrufe] == [50.0, 51.0]


def test_echte_quellen_kennen_wetter():
    from wandanzeige.quellen import wetter
    assert echte_quellen().wetter is wetter


def test_pixoo_bilder_werden_nur_bei_neuen_daten_gemalt(tmp_path, monkeypatch):
    from wandanzeige import kern as kernmodul
    gemalt, echt = [], kernmodul.rendere_schritte
    monkeypatch.setattr(kernmodul, "rendere_schritte", lambda *x: gemalt.append(1) or echt(*x))
    k = kern_mit(tmp_path, {**PIX, "wetter": False}, pixoo=PixooAttrappe())
    for t_ in (hm(11, 30), hm(11, 30), hm(11, 31)):
        r(takt(k, t_))
    assert len(gemalt) == 2


def test_ziele_gesehen_aus_den_gewaehlten_quellen_und_linien(tmp_path):
    a = Aufbau(tmp_path, einst={"linien": ["S9"]})
    a.kern.ab_cache["openboards"] = ([abf(hm(9, 0), ziel="Testdorf"), abf(hm(11, 40)), abf(hm(11, 50)),
                                      abf(hm(11, 45), ziel="Musterhausen Ost", linie="999")], hm(9, 0))
    a.kern.ab_cache["transitous"] = ([abf(hm(11, 40), ziel="Anderswo")], hm(9, 0))  # Quelle nicht gewählt
    assert a.kern.ziele_gesehen() == ["Beispielstadt", "Testdorf"]  # auch längst Abgefahrenes, ohne Doppelte


def test_wetter_wird_nach_warnungen_und_bild_geholt(tmp_path, monkeypatch):
    a = Aufbau(tmp_path)
    folge = []
    for name in ("_fahrten_abfragen", "_pixoo_zeichnen"):
        async def merken(jetzt, name=name, echt=getattr(a.kern, name)):
            folge.append(name)
            await echt(jetzt)
        monkeypatch.setattr(a.kern, name, merken)

    async def wetter(*_):
        folge.append("wetter")
        return a.wetter.wert
    a.kern.q.wetter = SimpleNamespace(hole_wetter=wetter)
    r(a.kern.takt(hm(11, 30)))
    assert folge == ["_fahrten_abfragen", "_pixoo_zeichnen", "wetter"]


# --- Nachbesserung 1: was wirklich an den Pixoo geht -------------------------------------------
class Mitschnitt(PixooAttrappe):
    def __init__(self):
        super().__init__()
        self.folgen = []

    async def zeige(self, sitzung, adresse, token, bilder, *rest):
        self.folgen.append(list(bilder))
        return await super().zeige(sitzung, adresse, token, bilder, *rest)


def pixoo_kern(tmp_path, *abfahrten, **einst):
    """Offene Abfahrten mit Pixoo, Tafel im Cache (gilt bis eine Minute nach 11:30 ohne neuen Abruf)."""
    p = Mitschnitt()
    k = kern_mit(tmp_path, {**PIX, "wetter": False, "fussweg_min": 5, **einst}, pixoo=p)
    r(takt(k, hm(11, 29)))
    k.ab_cache["openboards"] = (list(abfahrten), hm(11, 30))
    k._letzter.update(openboards=hm(11, 30), abfahrten=hm(11, 30))
    k._erfolg["openboards"] = hm(11, 30)
    k.abfahrten_offen = True
    r(takt(k, hm(11, 30)))
    return k, p


def test_gesendetes_bild_ohne_ausgeblendetes_ziel(tmp_path):
    bleibt, weg = abf(hm(11, 50)), abf(hm(11, 40), ziel="Testdorf")
    _, mit = pixoo_kern(unter(tmp_path, "a"), weg, bleibt, ziele_ausblenden=["Testdorf"])
    _, nur = pixoo_kern(unter(tmp_path, "b"), bleibt)
    assert mit.folgen[-1] == nur.folgen[-1]


def test_aenderung_in_derselben_minute_malt_neu(tmp_path):
    k, p = pixoo_kern(tmp_path, abf(hm(11, 40)))
    k.ab_cache["openboards"] = ([abf(hm(11, 40), ausfall=True)], hm(11, 30))
    r(takt(k, hm(11, 30, 5)))
    assert p.folgen[-1] != p.folgen[-2]


def test_neue_kuerzel_malen_neu(tmp_path):
    p = Mitschnitt()
    a = mit_plan(tmp_path, itin("12:17"), einst={**PIX, "wetter": False}, pixoo=p)
    r(takt(a.kern, hm(11, 29)))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    r(takt(a.kern, hm(11, 30)))
    r(speichere(a.kern, {"pixoo": {**a.kern.einstellungen["pixoo"], "kuerzel": {ZIEL.name: "XYZ"}}}))
    r(takt(a.kern, hm(11, 30, 5)))
    assert p.folgen[-1] != p.folgen[-2]


# --- Nachbesserung 2: Losgehzeit nur zu sichtbaren Zeilen --------------------------------------
def drei(*zuerst):
    return [abf(hm(11, 31), ausfall=True), abf(hm(11, 32), ausfall=True), abf(hm(11, 55))]


@pytest.mark.parametrize("belegt", ["hinweis", "filter"])
def test_los_nie_fuer_die_auf_dem_pixoo_unsichtbare_dritte_zeile(tmp_path, belegt):
    k = tafel(tmp_path, hm(11, 30), *drei())
    if belegt == "hinweis":
        k.geheimnisse_defekt = True
    else:
        k.filter = "zug"
    assert k.pixoo_daten(hm(11, 30))["abfahrten"]["los"] is None
    assert k.anzeige_daten(hm(11, 30))["abfahrten"]["los"] == {"min": 20, "prognose": True}


def test_los_fuer_die_dritte_zeile_wenn_sie_sichtbar_ist(tmp_path):
    k = tafel(tmp_path, hm(11, 30), *drei())
    assert k.pixoo_daten(hm(11, 30))["abfahrten"]["los"] == {"min": 20, "prognose": True}


# --- Nachbesserung 3: Himmel je Minute ----------------------------------------------------------
@pytest.mark.parametrize("minute", [
    datetime(2027, 3, 1, 6, 45, tzinfo=BERLIN),       # Sonnenaufgang
    datetime(2028, 12, 31, 17, 30, tzinfo=BERLIN),    # Mondfinsternis
])
def test_pixoo_daten_stehen_innerhalb_einer_minute_still(tmp_path, minute):
    k = Aufbau(tmp_path).kern
    erst = k.pixoo_daten(minute)
    assert all(k.pixoo_daten(minute + timedelta(seconds=s)) == erst for s in range(5, 60, 5))
    f = erst["himmel"]["finsternis"]
    assert f is None if minute.year == 2027 else f == round(f, 2)


def test_favorit_speichern_ersetzt_namen_ohne_gross_und_klein(tmp_path):
    a = mit_plan(tmp_path, itin("12:17"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(11, 30)))
    for name in ("Büro", "Sport", "büro"):
        assert a.kern.speichere_favorit(name, hm(11, 30)) is True
    assert list(a.kern.einstellungen["favoriten"]) == ["Sport", "büro"]


# --- Senden an den Pixoo als eigene Aufgabe: eine bewegte Ansicht dauert am Gerät 12 s -----------
class Langsam(PixooAttrappe):
    """Jeder Aufruf wartet auf `weiter()`; `folge` nennt, was angekommen ist, mit Adresse und Bildnummer."""

    def __init__(self):
        super().__init__()
        self.folge, self.frei = [], asyncio.Semaphore(0)

    async def befehl(self, sitzung, adresse, token, daten):
        await self.frei.acquire()
        art = daten["Command"].split("/")[1]
        self.folge.append((adresse.split(".")[-1][:2], art, daten.get("PicOffset", daten.get("OnOff"))))
        return await super().befehl(sitzung, adresse, token, daten)

    async def weiter(self, n):
        for _ in range(n):
            self.frei.release()
        for _ in range(3 * n + 60):  # Zeichnen und Annehmen
            await asyncio.sleep(0)

    def bilder(self):
        return [n for _, art, n in self.folge if art == "SendHttpGif"]


async def im_schub(tmp_path, bis=4, jetzt=hm(11, 30), **einst):
    """Kern mit offenen Abfahrten; vom Schub aus acht Einzelbildern sind `bis` angekommen, das nächste hängt."""
    p = Langsam()
    a = Aufbau(tmp_path, einst={**PIX, "wetter": False, **einst}, pixoo=p)
    k = a.kern
    await asyncio.wait_for(k.takt(jetzt - timedelta(minutes=2)), 5)
    k._wetter, k._wetter_ort = Wetter("regen", 8, jetzt), (HEIM["lat"], HEIM["lon"])
    k.einstellungen["wetter"], k._wetter_ab = True, _utc(jetzt) + timedelta(hours=9)
    await p.weiter(4)  # an, Zähler, Bild, Helligkeit
    p.folge.clear()
    k.ab_cache["openboards"] = ([abf(jetzt + timedelta(minutes=n)) for n in (10, 20, 30)], jetzt)
    k._letzter.update(openboards=jetzt, abfahrten=jetzt)
    k._erfolg["openboards"] = jetzt
    k.abfahrten_offen = True
    await asyncio.wait_for(k.takt(jetzt), 5)  # der Takt ist fertig, obwohl kein Bild ankommt
    assert p.folge == []
    await p.weiter(bis)
    assert p.bilder() == list(range(bis))
    return a, p


def _utc(t):
    return t.astimezone(UTC)


def test_takt_wartet_nie_auf_den_pixoo_und_nur_das_neueste_bild_zaehlt(tmp_path):
    async def ablauf():
        a, p = await im_schub(tmp_path)
        gezeigt, echt = [], a.kern.pixoo.zeige

        async def zeige(sitzung, adresse, token, bilder, jetzt, *rest):
            gezeigt.append(jetzt)
            return await echt(sitzung, adresse, token, bilder, jetzt, *rest)
        p.zeige = zeige
        for m in (31, 32):  # bloßer Minutenwechsel: der laufende Schub wird fertig
            a.kern._letzter.update(openboards=hm(11, m), abfahrten=hm(11, m))
            await asyncio.wait_for(a.kern.takt(hm(11, m)), 5)
        await p.weiter(100)
        await gesendet(a.kern)
        assert p.bilder() == list(range(8)) * 2 and gezeigt == [hm(11, 32)]
        assert ("50", "ResetHttpGifId", None) not in p.folge
    r(ablauf())


def test_wechsel_der_ansicht_bricht_den_schub_ab(tmp_path):
    async def ablauf():
        a, p = await im_schub(tmp_path)
        a.kern.ausblenden(hm(11, 30))
        await a.kern.takt(hm(11, 30, 5))
        await p.weiter(100)
        await gesendet(a.kern)
        assert [x[1:] for x in p.folge[5:]] == [("ResetHttpGifId", None), ("SendHttpGif", 0)]  # nach dem laufenden Einzelbild
        assert p.bilder() == [0, 1, 2, 3, 4, 0] and _pixoo_ok(a.kern, hm(11, 30, 5))
    r(ablauf())


def test_neuer_filter_bricht_den_schub_ab(tmp_path):
    async def ablauf():
        a, p = await im_schub(tmp_path)
        a.kern.filter = "bus"
        await a.kern.takt(hm(11, 30, 5))
        await p.weiter(100)
        await gesendet(a.kern)
        assert p.bilder()[:6] == [0, 1, 2, 3, 4, 0]
    r(ablauf())


def test_nach_aus_kommt_kein_altes_bild_mehr(tmp_path):
    async def ablauf():
        a, p = await im_schub(tmp_path, jetzt=hm(0, 59))
        await a.kern.takt(hm(1, 0))  # Schlaf
        await p.weiter(100)
        await gesendet(a.kern)
        assert p.bilder() == [0, 1, 2, 3, 4] and p.folge[-1] == ("50", "OnOffScreen", 0)
        await a.kern.takt(hm(1, 0, 5))
        await gesendet(a.kern)
        assert p.folge[-1] == ("50", "OnOffScreen", 0) and a.kern._bildschirm is False
    r(ablauf())


def test_ausschalten_haengt_nicht_an_den_anzeigedaten(tmp_path, monkeypatch):
    p = PixooAttrappe()
    a = Aufbau(tmp_path, einst=PIX, pixoo=p)
    r(takt(a.kern, hm(0, 59)))
    p.protokoll.clear()

    def wirft(jetzt):
        raise ValueError
    monkeypatch.setattr(a.kern, "anzeige_daten", wirft)
    r(takt(a.kern, hm(1, 0)))
    assert p.protokoll == [("an", False)]


def test_scheitert_das_ausschalten_wird_es_wiederholt_und_nichts_gezeichnet(tmp_path):
    p = PixooAttrappe()
    a = Aufbau(tmp_path, einst=PIX, pixoo=p)
    r(takt(a.kern, hm(0, 59)))
    p.antwortet = False
    r(takt(a.kern, hm(1, 0)))
    p.antwortet = True
    p.protokoll.clear()
    taktet(a, hm(1, 0, 5), hm(1, 1, 5), 5)
    assert p.protokoll == [("an", False)]


def test_summer_kommt_sofort_nach_dem_laufenden_einzelbild(tmp_path):
    async def ablauf():
        a, p = await im_schub(tmp_path)
        a.sitz.antworte(PLAN, json=plan_antwort(itin("12:17"), itin("12:37", trip="t2")))
        a.kern._letzter.update(openboards=hm(11, 57), abfahrten=hm(11, 57))
        await a.kern.frage_route(ZIEL, None, False, True, hm(11, 30))
        assert a.kern.starte_route(hm(11, 30))
        await asyncio.wait_for(a.kern.takt(hm(11, 57)), 5)
        assert len(a.handys()) == 1  # die Warnung ist raus, obwohl der Pixoo noch hängt
        await p.weiter(100)
        await gesendet(a.kern)
        assert [x[1] for x in p.folge[5:]] == ["PlayBuzzer", "ResetHttpGifId", "SendHttpGif", "SetBrightness"]
        assert p.bilder() == [0, 1, 2, 3, 4, 0]
    r(ablauf())


def test_neue_adresse_mitten_im_schub(tmp_path):
    """Die alte Tafel geht als Letztes aus, auf der neuen beginnt alles von vorn."""
    async def ablauf():
        a, p = await im_schub(tmp_path)
        await asyncio.wait_for(a.kern.speichere_einstellungen({"pixoo": {**PIX["pixoo"], "ip": "192.168.1.51"}}), 5)
        await p.weiter(100)
        await gesendet(a.kern)
        assert p.folge[-1] == ("50", "OnOffScreen", 0) and p.bilder() == [0, 1, 2, 3, 4]
        await a.kern.takt(hm(11, 30, 5))
        await gesendet(a.kern)
        neu = p.folge[6:]
        assert {x[0] for x in neu} == {"51"} and neu[0][1:] == ("OnOffScreen", 1) and p.bilder()[5:] == list(range(8))
    r(ablauf())


def test_adresswechsel_waehrend_des_einschaltens(tmp_path):
    async def ablauf():
        p = Langsam()
        a = Aufbau(tmp_path, einst=PIX, pixoo=p)
        await asyncio.wait_for(a.kern.takt(hm(7, 5)), 5)
        await p.weiter(0)  # das Einschalten der alten Tafel hängt
        await a.kern.speichere_einstellungen({"pixoo": {**PIX["pixoo"], "ip": "192.168.1.51"}})
        await p.weiter(100)
        await a.kern.takt(hm(7, 5, 5))
        await gesendet(a.kern)
        assert [(x[0], x[2]) for x in p.folge if x[1] == "OnOffScreen"] == [("50", 1), ("50", 0), ("51", 1)]
        assert all(x[0] == "51" for x in p.folge[2:])
    r(ablauf())


def test_adresse_hin_und_zurueck_waehrend_des_einschaltens(tmp_path):
    async def ablauf():
        p = Langsam()
        a = Aufbau(tmp_path, einst=PIX, pixoo=p)
        await asyncio.wait_for(a.kern.takt(hm(7, 5)), 5)
        await p.weiter(0)
        for ip in ("192.168.1.51", "192.168.1.50"):
            await a.kern.speichere_einstellungen({"pixoo": {**PIX["pixoo"], "ip": ip}})
        await p.weiter(100)
        await a.kern.takt(hm(7, 5, 5))
        await gesendet(a.kern)
        assert [x for x in p.folge if x[1] == "OnOffScreen"][-1] == ("50", "OnOffScreen", 1)  # am Ende leuchtet sie
    r(ablauf())


def test_schliesse_beendet_das_senden_vor_der_sitzung(tmp_path):
    async def ablauf():
        a, p = await im_schub(tmp_path)
        zu = []

        async def close():
            zu.append(a.kern._pixoo_aufgabe.done())
        a.sitz.close = close
        await asyncio.wait_for(a.kern.schliesse(), 5)
        assert zu == [True] and a.kern._pixoo_aufgabe.cancelled()
        await p.weiter(20)
        assert p.bilder() == [0, 1, 2, 3]
    r(ablauf())


def test_zeichnen_und_takt_geben_zwischendurch_ab(tmp_path):
    """Ein Alexa-Befehl passt zwischen zwei Einzelbilder und zwischen die Schritte des Takts."""
    async def ablauf():
        a, p = await im_schub(tmp_path, bis=0)
        k, dran = a.kern, [0]

        async def nebenher():
            while True:
                dran[0] += 1
                await asyncio.sleep(0)
        n = asyncio.create_task(nebenher())
        k.pixoo, k._pixoo_bilder = PixooAttrappe(), (None, None)
        await k.schliesse()
        dran[0] = 0
        await k.takt(hm(11, 30, 5))
        assert dran[0] >= 10
        dran[0] = 0
        await gesendet(k)
        assert dran[0] >= 8 and k.pixoo.protokoll.count(("bild", 12288)) == 8
        n.cancel()
    r(ablauf())


# --- Hängende Dienste: Dringendes wartet nicht -------------------------------------------------
class HaengendeSitzung:
    """Jeder Abruf läuft in seine Zeitgrenze; die Zeit vergeht nur in `uhr`. Abrufe aus `nebenher` warten, ohne sie zu stellen."""

    def __init__(self, uhr, nebenher=()):
        self.uhr, self.urls, self.nebenher = uhr, [], nebenher

    def get(self, url, timeout=None, **_):
        return _Haengt(self, url, timeout)
    post = get


class _Haengt:
    def __init__(self, s, url, timeout):
        self.s, self.url, self.t = s, url, getattr(timeout, "total", None) or 10

    async def __aenter__(self):
        self.s.urls.append((self.url, self.s.uhr[0]))
        bis = self.s.uhr[0] + self.t
        while self.url in self.s.nebenher and self.s.uhr[0] < bis:
            await asyncio.sleep(0)
        self.s.uhr[0] = max(self.s.uhr[0], bis)
        raise TimeoutError

    async def __aexit__(self, *_):
        pass


@pytest.mark.parametrize("nebenher", [False, True], ids=["im_takt", "nebenher"])
def test_haengende_dienste_halten_den_takt_nie_lange_auf(tmp_path, monkeypatch, nebenher):
    """Der ESP32 startet neu, wenn ein Takt 120 s dauert. Alle Dienste hängen, drei Fahrten: trotzdem kurze Takte, jede
    Warnung wird rechtzeitig versucht, und auch Kalender und Aufgaben kommen dran. Am ESP32 läuft der Kalender nebenher."""
    from wandanzeige import kern as modul
    a = route_gestartet(tmp_path, geheim={"ics_1": K1, "ics_2": K2, "todoist_token": "test-token"},
                        einst={"todoist_projekt": "Wand"})
    k, uhr = a.kern, [0.0]
    erste = k.fahrten[0]
    for n in range(2):
        f = copy.deepcopy(erste)
        f.id = f"fahrt{n}"
        k.fahrten.append(f)
        k.starts[f.id] = dict(k.starts[erste.id])
    k.kalender_nebenher = nebenher
    k._sitzung, versucht = HaengendeSitzung(uhr, (K1, K2) if nebenher else ()), []

    class Ausgaenge(ausgaenge.Attrappe):
        async def sende_handy(self, sitzung, thema, titel, *rest):
            uhr[0] += 10
            versucht.append((titel, uhr[0]))
            return False

        async def voice_monkey(self, *a, **kw):
            uhr[0] += 10
            return False
    k.aus = Ausgaenge()
    monkeypatch.setattr(modul, "time_", SimpleNamespace(monotonic=lambda: uhr[0]), raising=False)
    beginn, dauern = hm(11, 45), []

    async def lauf():
        while uhr[0] < 30 * 60:
            t = uhr[0]
            await k.takt(beginn + timedelta(seconds=t))
            dauern.append(uhr[0] - t)
            uhr[0] += 5
            await asyncio.sleep(0)
    r(lauf())
    assert max(dauern) <= 90, max(dauern)
    warnungen = [t for titel, t in versucht if titel == "Zeit zum Losgehen"]
    assert len(warnungen) == 3 and max(warnungen) <= 12 * 60 + 240, warnungen  # fällig um 11:57
    urls = {u for u, _ in k._sitzung.urls}
    assert {K1, K2} <= urls and any(u.startswith(PROJEKTE) for u in urls)


def test_zwischen_zwei_tafel_anfragen_liegt_wirklich_eine_minute(tmp_path, monkeypatch):
    """Die Minute zählt ab Beginn des Takts. Läuft vorher ein langsamer Abruf, käme die nächste Anfrage zu früh."""
    from wandanzeige import kern as modul
    a = route_gestartet(tmp_path)
    k, uhr = a.kern, [0.0]
    k._sitzung = HaengendeSitzung(uhr)
    monkeypatch.setattr(modul, "time_", SimpleNamespace(monotonic=lambda: uhr[0]))
    k.route, k.abfahrten_offen, k.abfahrten_seit = None, True, hm(11, 30)
    k._fahrt_letzte.clear()
    r(k.takt(hm(11, 30)))  # Fahrt und Tafel sind beide fällig
    uhr[0] = 60
    k._fahrt_letzte[k.fahrten[0].id] = hm(11, 31)  # jetzt nur die Tafel
    r(k.takt(hm(11, 31)))
    urls = k._sitzung.urls
    tafel = [t for u, t in urls if u == OB]
    assert any(u == PLAN for u, _ in urls) and len(tafel) == 2 and tafel[1] - tafel[0] >= 60, urls


def test_neues_bild_nach_befehl_wartet_nicht_auf_den_takt(tmp_path):
    from wandanzeige.bruecke import Halter

    async def ablauf():
        k, p = kern_mit(tmp_path, {**PIX, "wetter": False}, pixoo=Mitschnitt()), None
        p, tor, drin = k.pixoo, asyncio.Event(), asyncio.Event()
        k.abfahrten_offen = True

        async def haengt(jetzt):
            drin.set()
            await tor.wait()
        await takt(k, hm(11, 30))
        vorher, k._hole_todos = len(p.folgen), haengt
        k.geheimnisse["todoist_token"], k.einstellungen["todoist_projekt"] = "test-token", "Wand"
        laufend = asyncio.create_task(k.takt(hm(11, 30, 5)))
        await asyncio.wait_for(drin.wait(), 5)
        antwort = await Halter(k, lambda: hm(11, 30, 6), None)._befehl(
            {"id": "syn", "intent": "Ausblenden", "anfrage_typ": "IntentRequest"})
        await gesendet(k)
        assert antwort["sprache"] and not laufend.done() and len(p.folgen) == vorher + 1
        k.pixoo_daten = None  # ein Fehler beim Bild verdirbt die Antwort nicht
        assert (await Halter(k, lambda: hm(11, 30, 7), None)._befehl(
            {"id": "syn", "intent": "Ausblenden", "anfrage_typ": "IntentRequest"}))["sprache"]
        tor.set()
        await laufend
    r(ablauf())


def test_warnbild_und_summer_kommen_vor_den_meldungen(tmp_path):
    async def ablauf():
        einst = {**PIX, "wetter": False, "pixoo": {**PIX["pixoo"], "summer": True}}
        a = mit_plan(tmp_path, itin("12:17"), einst=einst, pixoo=Mitschnitt())
        k = a.kern
        await k.frage_route(ZIEL, None, False, True, hm(11, 30))
        k.starte_route(hm(11, 30))
        k.ausblenden(hm(11, 30))
        await takt(k, hm(11, 56, 30))
        stand = {}

        async def sende_handy(*_):
            await gesendet(k)
            stand.setdefault("ansicht", k._pixoo_bilder[0][0]["ansicht"])
            stand.setdefault("summer", ("summer",) in k.pixoo.protokoll)
            return True
        k.aus.sende_handy = sende_handy
        await takt(k, hm(11, 57))
        assert stand == {"ansicht": "WARNUNG", "summer": True}
    r(ablauf())
