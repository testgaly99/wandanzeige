"""Kern (A2.1, V6): Takt, Zustand, Neustart, Abrufe, Warnungen. Echte Quellmodule mit FakeSitzung und
synthetischen Daten, Ausgänge als Attrappe. Kein Netz, Server nur auf Port 0."""
import asyncio
import copy
import dataclasses
import json
from datetime import date, datetime, time, timedelta

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from conftest import FakeSitzung
from wandanzeige import ausgaenge, einstellungen as ein
from wandanzeige.einstellungen import STANDARD
from wandanzeige.einstellungen_api import routen
from wandanzeige.kern import Kern, brauche_abruf, echte_quellen, veraltet
from wandanzeige.modelle import BERLIN, UTC, Ansicht, Ort
from wandanzeige.quellen import QuelleFehler
from wandanzeige.quellen.transitous import parse_plan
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
            await a.kern.takt(t)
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


class Aufbau:
    def __init__(self, tmp_path, einst=None, geheim=None, uhr_gestellt=True, **kw):
        self.pfad = tmp_path / "zustand.json"
        self.einst = {**copy.deepcopy(STANDARD), **copy.deepcopy(EINST), **(einst or {})}
        self.geheim = {**GEHEIM, **(geheim or {})}
        self.sitz, self.aus, self.kw = Sitzung(), ausgaenge.Attrappe(), kw
        self.kern = self._kern(uhr_gestellt)

    def _kern(self, uhr_gestellt):
        return Kern(copy.deepcopy(self.einst), dict(self.geheim), self.pfad, echte_quellen(), self.aus,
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


def test_offene_route_nur_solange_abfahrt_bevorsteht_alle_5_min():
    assert brauche_abruf("route", Ansicht.ROUTE, vor(300), J, E, route_bevorsteht=True)
    assert not brauche_abruf("route", Ansicht.ROUTE, vor(299), J, E, route_bevorsteht=True)
    assert not brauche_abruf("route", Ansicht.ROUTE, None, J, E, route_bevorsteht=False)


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
    assert a.monkeys() == [("voice_monkey", "g-lampen"), ("voice_monkey", "g-ansage")]
    d = a.kern.anzeige_daten(hm(11, 57, 10))
    assert d["ansicht"] == "WARNUNG"
    w = d["warnung"]
    assert w["losgehen"] == w["plan"]["losgehen"] == "12:09" and w["los_in_min"] == 12
    assert w["text"] == "Geh um 12:09 los, die S9 fährt um 12:17." and w["plan_b_aktiv"] is False
    anzeige_vertrag(d)
    r(a.kern.takt(hm(12, 17)))  # Abfahrt erreicht: ENDE, die Warnung verschwindet
    r(a.kern.takt(hm(12, 17, 5)))
    assert a.kern.anzeige_daten(hm(12, 17, 10))["ansicht"] == "ROUTE"  # die Route bleibt offen, nur die Warnung endet
    assert len(a.handys()) == 1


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

    async def wie_echt(sitzung, token, geraet, kontingent, jetzt):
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


def test_warne_fuer_findet_abfahrt_ueber_die_tafel(tmp_path, lade_fixture):
    a = Aufbau(tmp_path)
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    assert r(a.kern.warne_fuer("S9", time(7, 10), hm(7, 0))) is True
    assert [f.id for f in a.kern.fahrten] == ["befehl:syn-1"]
    assert r(a.kern.warne_fuer("S9", time(7, 11), hm(7, 0))) is False
    assert r(a.kern.warne_fuer("S9", time(7, 10), hm(7, 0))) is True and len(a.kern.fahrten) == 1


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
    a = mit_plan(tmp_path, itin("12:17"))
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
    a = Aufbau(tmp_path)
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
    assert len(a.handys()) == 1 and "Transitous" in a.handys()[0][2]
    assert "Transitous" in a.kern.anzeige_daten(hm(11, 59))["hinweis"]
    assert len(a.sitz.urls(PLAN)) == 1  # nur die Abfrage von frage_route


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
            assert set(v5) == {"einstellungen", "geheimnisse"} and v5["einstellungen"]["fussweg_min"] == 8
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


def test_route_nach_der_abfahrt_wird_nicht_mehr_abgerufen(tmp_path):  # I1
    a = mit_plan(tmp_path, itin("12:17"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(12, 14)))  # 5 Min. später ist der Zug schon weg
    taktet(a, hm(12, 14, 5), hm(12, 40), 5)
    assert len(a.sitz.urls(PLAN)) == 1


def test_gestartete_route_bleibt_frisch_alle_5_min_bis_zum_raster(tmp_path):  # I3, Ruling A2.1-R4
    a = mit_plan(tmp_path, itin("12:17"), itin("12:37", trip="t2"))
    r(a.kern.frage_route(ZIEL, None, False, True, hm(9, 0)))
    assert a.kern.starte_route(hm(9, 0)) is True
    d = a.kern.anzeige_daten(hm(9, 0, 1))
    assert d["ansicht"] == "ROUTE" and d["frische"] == {"stand": "09:00", "veraltet": False, "text": None}
    taktet(a, hm(9, 0, 30), hm(10, 46, 30))
    assert len(a.sitz.urls(PLAN)) == 1 + 20  # 9:05 bis 10:40, genau einer je 5 Min.; 10:45 entfällt (N2)
    d = a.kern.anzeige_daten(hm(10, 46, 30))
    assert d["frische"] == {"stand": "10:40", "veraltet": False, "text": None}
    taktet(a, hm(10, 47), hm(11, 30))  # ab D-90 (10:47) fragt nur noch das Raster: 10:47, 10:57, 11:07, 11:17, 11:27
    assert len(a.sitz.urls(PLAN)) == 21 + 5
    assert a.kern.route.erfolg == hm(10, 40)  # der Route-Abruf ist verstummt
    d = a.kern.anzeige_daten(hm(11, 30))
    assert d["frische"]["veraltet"] is False and d["frische"]["stand"] == "11:27"


def test_nach_rasterbeginn_kein_route_abruf_mehr_auch_bei_verspaetung(tmp_path):  # N1, Ruling A2.1-R4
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


def test_route_abruf_endet_vor_fruehestem_rasterpunkt_bei_langem_warnvorlauf(tmp_path):  # N2, warnvorlauf > 90
    a = mit_plan(tmp_path, itin("12:17"), itin("12:37", trip="t2"), einst={"warnvorlauf_min": 120})
    r(a.kern.frage_route(ZIEL, None, False, True, hm(9, 0)))
    assert a.kern.starte_route(hm(9, 0)) is True
    taktet(a, hm(9, 0, 30), hm(10, 16, 30))  # erster Rasterpunkt D-120 = 10:17, Route endet 10:12
    assert len(a.sitz.urls(PLAN)) == 1 + 14  # Route 9:05 bis 10:10 (10:15 liegt nach 10:12)
    taktet(a, hm(10, 17), hm(10, 22))
    assert len(a.sitz.urls(PLAN)) == 16  # im Fenster 10:15 bis 10:20 genau ein Abruf: das Raster 10:17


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
