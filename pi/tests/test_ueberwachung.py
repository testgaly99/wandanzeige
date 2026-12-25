"""Überwachung (A2.1): Meldung ans Handy, wenn eine benötigte Quelle über 30 Min. ausfällt, einmal am Tag."""
from datetime import datetime, timedelta

from wandanzeige.modelle import BERLIN
from wandanzeige.ueberwachung import GRENZE_MIN, Meldung, pruefe

JETZT = datetime(2027, 3, 1, 11, 30, tzinfo=BERLIN)


def _q(minuten, ok=False, benoetigt=True, name="kalender"):
    return {"name": name, "titel": "Kalender", "ok": ok, "benoetigt": benoetigt,
            "seit": JETZT - timedelta(minutes=minuten)}


def test_grenze_ist_30_minuten():
    assert GRENZE_MIN == 30


def test_ausfall_ueber_30_min_meldet():
    m = pruefe([_q(31)], JETZT)
    assert len(m) == 1 and isinstance(m[0], Meldung) and m[0].quelle == "kalender"
    assert "Kalender" in m[0].text and "10:59" in m[0].text


def test_ausfall_bis_30_min_meldet_nicht():
    assert pruefe([_q(30)], JETZT) == []
    assert pruefe([_q(5)], JETZT) == []


def test_quelle_ok_oder_nicht_benoetigt_meldet_nicht():
    assert pruefe([_q(120, ok=True)], JETZT) == []
    assert pruefe([_q(120, benoetigt=False)], JETZT) == []
    assert pruefe([{"name": "x", "ok": False, "seit": None}], JETZT) == []


def test_einmal_am_tag():
    gemeldet = set()
    assert len(pruefe([_q(40)], JETZT, gemeldet)) == 1
    assert pruefe([_q(50)], JETZT + timedelta(minutes=10), gemeldet) == []
    assert len(pruefe([_q(40)], JETZT + timedelta(days=1), gemeldet)) == 1


def test_je_quelle_getrennt():
    m = pruefe([_q(40, name="kalender"), _q(40, name="todos")], JETZT, set())
    assert {x.quelle for x in m} == {"kalender", "todos"}


def test_pixoo_ist_nicht_erreichbar_statt_ohne_daten():
    m = pruefe([{**_q(31, name="pixoo"), "titel": "Pixoo-Anzeige"}, _q(31)], JETZT)
    assert [x.text for x in m] == ["Pixoo-Anzeige ist seit 10:59 Uhr nicht erreichbar.",
                                   "Kalender liefert seit 10:59 Uhr keine Daten."]


def test_tageswechsel_ist_berlin_mitternacht():
    spaet = datetime(2027, 3, 1, 23, 50, tzinfo=BERLIN)
    gemeldet = set()
    assert len(pruefe([{"name": "k", "ok": False, "seit": spaet - timedelta(hours=1)}], spaet, gemeldet)) == 1
    nach = spaet + timedelta(minutes=20)  # 00:10 am Folgetag
    assert len(pruefe([{"name": "k", "ok": False, "seit": spaet - timedelta(hours=1)}], nach, gemeldet)) == 1
