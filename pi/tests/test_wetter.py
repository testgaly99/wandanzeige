import asyncio
from datetime import datetime

import aiohttp
import pytest

from wandanzeige.modelle import BERLIN
from wandanzeige.quellen import QuelleFehler
from wandanzeige.quellen import wetter as w

URL = "https://api.brightsky.dev/current_weather"
UA = "wandanzeige/0.1.0 (+https://example.org/repo)"


def lauf(coro):
    return asyncio.run(coro)


@pytest.fixture
def antwort(lade_fixture):
    return lade_fixture("wetter/current.json")


def mit(antwort, **felder):
    antwort["weather"].update(felder)
    return antwort


def test_parse_fixture(antwort):
    e = w.parse(antwort)
    assert (e.lage, e.temp) == ("heiter", -2)
    assert e.stand == datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN)
    assert e.stand.tzinfo is BERLIN


@pytest.mark.parametrize("icon,lage", [
    ("clear-day", "sonne"), ("clear-night", "sonne"),
    ("partly-cloudy-day", "heiter"), ("partly-cloudy-night", "heiter"),
    ("cloudy", "wolken"), ("fog", "nebel"), ("rain", "regen"), ("sleet", "schnee"),
    ("snow", "schnee"), ("hail", "hagel"), ("thunderstorm", "gewitter"),
    (None, None), ("unbekannt", None), (["rain"], None),
])
def test_icon_zuordnung(antwort, icon, lage):
    assert w.parse(mit(antwort, icon=icon)).lage == lage


@pytest.mark.parametrize("bedeckt,lage", [
    (0, "sonne"), (24.9, "sonne"), (25, "heiter"), (74.9, "heiter"), (75, "wolken"),
    (100, "wolken"), (None, None),
])
def test_wind_nach_bewoelkung(antwort, bedeckt, lage):
    assert w.parse(mit(antwort, icon="wind", cloud_cover=bedeckt)).lage == lage


@pytest.mark.parametrize("roh,temp", [(-1.6, -2), (-0.4, 0), (2.5, 3), (3.5, 4), (-2.5, -2), (10, 10), (None, None)])
def test_temperatur(antwort, roh, temp):
    e = w.parse(mit(antwort, temperature=roh))
    assert e.temp == temp and type(e.temp) is type(temp)


def test_fehlende_werte_sind_none(antwort):
    for feld in ("icon", "temperature", "cloud_cover"):
        del antwort["weather"][feld]
    e = w.parse(antwort)
    assert (e.lage, e.temp) == (None, None)


@pytest.mark.parametrize("kaputt", [None, [], "x", {}, {"weather": None}, {"weather": []}])
def test_unsinn_ist_quellefehler(kaputt):
    with pytest.raises(QuelleFehler):
        w.parse(kaputt)


@pytest.mark.parametrize("felder", [
    dict(timestamp=None), dict(timestamp="gestern"), dict(timestamp=5),
    dict(timestamp="2027-03-01T06:00:00"),
    dict(temperature="3"), dict(temperature=True), dict(temperature=float("nan")),
    dict(temperature=float("inf")),
    dict(cloud_cover="50"), dict(cloud_cover=True), dict(cloud_cover=float("nan")),
])
def test_kaputte_felder_sind_quellefehler(antwort, felder):
    with pytest.raises(QuelleFehler):
        w.parse(mit(antwort, **felder))


def test_fehlender_zeitstempel_ist_quellefehler(antwort):
    del antwort["weather"]["timestamp"]
    with pytest.raises(QuelleFehler):
        w.parse(antwort)


def test_anfrage_gerundet_nur_user_agent(fake_sitzung, antwort):
    fake_sitzung.antworte(URL, json=antwort)
    assert lauf(w.hole_wetter(fake_sitzung, 52.5234, 13.4061, UA)).temp == -2
    a = fake_sitzung.aufrufe[0]
    assert a["methode"] == "GET"
    assert a["url"] == URL + "?lat=52.5&lon=13.4"
    assert a["kopfzeilen"] == {"User-Agent": UA}
    assert "@" not in str(a["kopfzeilen"])


FEHLER = pytest.mark.parametrize("fall", [
    dict(status=404, json={"detail": "nichts"}),
    dict(status=500, daten=b""),
    dict(fehler=asyncio.TimeoutError()),
    dict(fehler=aiohttp.ClientConnectionError(URL + "?lat=52.5&lon=13.4")),
    dict(status=200, daten=b"{kaputt"),
    dict(status=200, json={}),
    dict(status=200, json=[]),
])


def _fehler(fake_sitzung, fall):
    fake_sitzung.antworte(URL, **fall)
    with pytest.raises(QuelleFehler) as fehler:
        lauf(w.hole_wetter(fake_sitzung, 52.5234, 13.4061, UA))
    return fehler


@FEHLER
def test_fehler_ohne_standort_und_url(fake_sitzung, fall):
    text = str(_fehler(fake_sitzung, fall).value)
    assert not any(teil in text for teil in ("52.5", "13.4", "http", "brightsky.dev"))


@FEHLER
def test_fehler_ohne_ursache_im_protokoll(fake_sitzung, fall):  # ein geloggter Traceback darf die URL nicht mitschleppen
    fehler = _fehler(fake_sitzung, fall)
    assert fehler.value.__cause__ is None
    assert fehler.value.__context__ is None or fehler.value.__suppress_context__


def test_zeitgrenze(monkeypatch):
    class Haenger:
        def get(self, *a, **k):
            class K:
                async def __aenter__(self_):
                    await asyncio.sleep(30)

                async def __aexit__(self_, *e):
                    return False
            return K()

    assert w.TIMEOUT_S == 10
    monkeypatch.setattr(w, "TIMEOUT_S", 0.05)
    with pytest.raises(QuelleFehler):
        lauf(w.hole_wetter(Haenger(), 52.5, 13.4, UA))
