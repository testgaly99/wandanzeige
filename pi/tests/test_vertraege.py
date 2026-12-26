import json
from pathlib import Path

import pytest

from wandanzeige import einstellungen as e
from wandanzeige.modelle import Ansicht

VERTRAG = Path(__file__).parent / "fixtures" / "vertrag"
ANZEIGE = sorted(VERTRAG.glob("anzeige_*.json"))


def test_alle_ansichten_haben_ein_beispiel():
    namen = {p.stem[len("anzeige_"):] for p in ANZEIGE}
    assert {a.name.lower() for a in Ansicht} | {"veraltet", "zwei_warnungen", "warnung_plan_b",
                                                "warnung_keine_verbindung"} <= namen


@pytest.mark.parametrize("pfad", ANZEIGE, ids=lambda p: p.stem)
def test_vertragsbeispiele_passen(pfad, anzeige_vertrag, lade_fixture):
    daten = lade_fixture("vertrag/" + pfad.name)
    anzeige_vertrag(daten)
    name = pfad.stem[len("anzeige_"):]
    if name not in ("veraltet", "zwei_warnungen", "warnung_plan_b", "warnung_keine_verbindung"):
        assert daten["ansicht"].lower() == name
    if name == "veraltet":
        assert daten["frische"]["veraltet"] is True and daten["frische"]["text"]
        assert daten["ansicht"] == "ABFAHRTEN"
        # sonst wäre „alle Zeilen grau“ leer wahr; eine PUENKTLICH-Zeile muss grau werden können
        assert "PUENKTLICH" in {z["status"] for z in daten["abfahrten"]["zeilen"]}
    if name == "warnung_plan_b":
        w = daten["warnung"]
        assert daten["ansicht"] == "WARNUNG" and w["plan_b_aktiv"] is True
        assert "AUSFALL" not in {a["status"] for a in w["plan"]["abschnitte"]} and "Plan B" in w["text"]
    if name == "warnung_keine_verbindung":  # Plan A bekannt geplatzt, kein Plan B (Rulings A4.4-R25, R28)
        w = daten["warnung"]
        assert daten["ansicht"] == "WARNUNG" and w["keine_verbindung"] is True and w["plan_b_aktiv"] is False
        assert "keine Ersatzverbindung" in w["text"]
    if name == "abfahrten":
        assert daten["abfahrten"]["filter_text"] is None  # Beispiel listet Züge und Busse
    if name == "zwei_warnungen":
        assert daten["ansicht"] == "WARNUNG" and len(daten["warnung"]["danach"]) >= 1


def test_vertragspruefung_lehnt_fehler_ab(anzeige_vertrag, lade_fixture):
    gut = lade_fixture("vertrag/anzeige_abfahrten.json")
    for aendere, text in [
        (lambda d: d.pop("frische"), "frische"),
        (lambda d: d.update(ansicht="GIBTS_NICHT"), "ansicht"),
        (lambda d: d["abfahrten"]["zeilen"][0].update(status="PÜNKTLICH"), "status"),
        (lambda d: d["abfahrten"]["zeilen"][0].pop("gleis"), "gleis"),
        (lambda d: d["widgets"][0].update(groesse="riesig"), "groesse"),
        (lambda d: d.update(extra=1), "extra"),
        (lambda d: d["himmel"].update(hoehe=91), "hoehe"),
        (lambda d: d["himmel"].update(mond=1.5), "mond"),
        (lambda d: d["himmel"].update(vormittag=1), "vormittag"),
        (lambda d: d["himmel"].pop("finsternis"), "finsternis"),
        (lambda d: d["wetter"].update(lage="wind"), "lage"),
        (lambda d: d["wetter"].update(temp="12"), "temp"),
        (lambda d: d["abfahrten"]["los"].update(prognose=None), "los"),
        (lambda d: d["abfahrten"]["zeilen"][0].update(position=5), "position"),
    ]:
        d = json.loads(json.dumps(gut))
        aendere(d)
        with pytest.raises(AssertionError, match=text):
            anzeige_vertrag(d)


def test_vertragspruefung_warnung_countdown_fehlt_nur_ohne_verbindung(anzeige_vertrag, lade_fixture):  # R25, R28
    for name, aendere in [
        ("warnung", lambda w: w.pop("keine_verbindung")),
        ("warnung", lambda w: w.update(keine_verbindung="nein")),
        ("warnung", lambda w: w.update(los_in_min=None, losgehen=None)),  # ohne Countdown, aber mit Verbindung
        ("warnung_keine_verbindung", lambda w: w.update(los_in_min=15, losgehen="12:09")),  # Countdown ohne Verbindung
        ("warnung_plan_b", lambda w: w.update(keine_verbindung=True, los_in_min=None, losgehen=None)),  # und Plan B
    ]:
        d = lade_fixture(f"vertrag/anzeige_{name}.json")
        aendere(d["warnung"])
        with pytest.raises(AssertionError, match="warnung"):
            anzeige_vertrag(d)


def test_befehle_und_antwort(lade_fixture):
    for name in ("befehl_abfahrten", "befehl_route"):
        b = lade_fixture(f"vertrag/{name}.json")
        assert b["typ"] == "befehl" and set(b) == {"typ", "id", "anfrage_typ", "intent", "slots"}
        assert isinstance(b["slots"], dict)
    a = lade_fixture("vertrag/antwort.json")
    assert a["typ"] == "antwort" and set(a) == {"typ", "id", "sprache", "ende"} and isinstance(a["ende"], bool)


def test_einstellungs_api_beispiel(lade_fixture):
    g = lade_fixture("vertrag/einstellungen_get.json")
    assert set(g) == {"einstellungen", "geheimnisse", "ziele_gesehen"}
    assert g["ziele_gesehen"] == sorted(set(g["ziele_gesehen"]))
    assert e.pruefe(g["einstellungen"]) == g["einstellungen"]
    erlaubt = set(e.GEHEIMNISSE) - {"passwort_hash", "passwort_salz"}
    assert set(g["geheimnisse"]) <= erlaubt
    assert set(g["geheimnisse"].values()) <= {"gesetzt", "leer"}


def test_fixtures_helfer_und_fakes(lade_fixture):
    import asyncio
    from datetime import datetime
    from wandanzeige.modelle import BERLIN
    from conftest import FakeSitzung, FakeUhr, FakeKern
    uhr = FakeUhr(datetime(2027, 3, 1, 12, 0, tzinfo=BERLIN))
    assert uhr.vor(minuten=1, sekunden=30) == datetime(2027, 3, 1, 12, 1, 30, tzinfo=BERLIN)
    assert uhr.jetzt().minute == 1
    s = FakeSitzung()
    s.antworte("https://x.test/a", status=200, json={"ok": 1})
    s.antworte("https://x.test/b", fehler=asyncio.TimeoutError())

    async def lauf():
        async with s.get("https://x.test/a?q=1", headers={"h": "v"}) as r:
            assert r.status == 200 and await r.json() == {"ok": 1}
        with pytest.raises(asyncio.TimeoutError):
            async with s.post("https://x.test/b", json={"k": 1}):
                pass
    asyncio.run(lauf())
    assert [a["methode"] for a in s.aufrufe] == ["GET", "POST"]
    assert s.aufrufe[1]["body"] == {"k": 1} and s.aufrufe[0]["kopfzeilen"] == {"h": "v"}
    k = FakeKern(rueckgaben={"starte_route": True})
    assert k.starte_route(uhr.jetzt()) is True
    assert asyncio.run(k.ortssuche("Muster")) == []
    assert [a[0] for a in k.aufrufe] == ["starte_route", "ortssuche"]


def test_befehle_nutzen_intents_aus_a1_8(lade_fixture):
    assert lade_fixture("vertrag/befehl_abfahrten.json")["intent"] == "ZuegeZeigen"
    assert set(lade_fixture("vertrag/befehl_abfahrten.json")["slots"]) == {"filter"}
    r = lade_fixture("vertrag/befehl_route.json")
    assert r["intent"] == "RouteFrage"
    assert set(r["slots"]) == {"ziel", "zeit", "datum", "richtung", "zeitbezug"}
    assert r["slots"]["zeitbezug"] in ("ab", "an")


def test_fakeuhr_ueber_umstellung_rechnet_in_utc():
    from datetime import datetime, timedelta, timezone
    from wandanzeige.modelle import BERLIN
    from conftest import FakeUhr
    utc = timezone.utc
    start = datetime(2027, 10, 31, 1, 30, tzinfo=BERLIN)  # 01:30 MESZ
    u = FakeUhr(start)
    u.vor(minuten=60)
    u.vor(minuten=60)
    assert u.jetzt().astimezone(utc) - start.astimezone(utc) == timedelta(hours=2)
    # Frühling: 01:30 MEZ + 2x60 Min. = 04:30 MESZ, nie die nicht existierende 02:30
    f = FakeUhr(datetime(2027, 3, 28, 1, 30, tzinfo=BERLIN))
    f.vor(minuten=60)
    assert (f.jetzt().hour, f.jetzt().minute) == (3, 30)
    f.vor(minuten=60)
    assert f.jetzt().hour == 4 and f.jetzt().astimezone(utc).hour == 2


def test_fakesitzung_ersetzt_regel_params_kopfzeilen_und_fehler():
    import asyncio
    import aiohttp
    from conftest import FakeSitzung
    s = FakeSitzung()
    s.antworte("https://x.test/a", status=200, json={"ok": 1})
    s.antworte("https://x.test/a", status=429, kopfzeilen={"Retry-After": "30"})  # zweite Regel gilt

    async def lauf():
        async with s.get("https://x.test/a", params={"time": "07:00", "arriveBy": "true"}) as r:
            assert r.status == 429 and r.headers["Retry-After"] == "30" and not r.ok
            assert await r.read() == b""
            with pytest.raises(aiohttp.ClientResponseError) as x:
                r.raise_for_status()
            assert x.value.status == 429
    asyncio.run(lauf())
    assert s.aufrufe[0]["url"] == "https://x.test/a?time=07:00&arriveBy=true"
    assert s.aufrufe[0]["params"] == {"time": "07:00", "arriveBy": "true"}
    assert len(s._regeln) == 1


def test_fakesitzung_kopfzeilen_ohne_gross_klein():
    import asyncio
    from conftest import FakeSitzung
    s = FakeSitzung()
    s.antworte("https://x.test/a", status=429, kopfzeilen={"Retry-After": "30"})

    async def lauf():
        async with s.get("https://x.test/a") as r:
            assert r.headers.get("retry-after") == "30"
    asyncio.run(lauf())


def test_fakesitzung_params_erweitern_vorhandene_query():
    import asyncio
    from conftest import FakeSitzung
    s = FakeSitzung()
    s.antworte("https://x.test/a", json={})

    async def lauf():
        async with s.get("https://x.test/a?fromPlace=1", params={"time": "07:00"}):
            pass
    asyncio.run(lauf())
    assert s.aufrufe[0]["url"] == "https://x.test/a?fromPlace=1&time=07:00"


def test_fakekern_methoden_sind_async_wie_im_vertrag():
    import inspect
    from conftest import FakeKern
    k = FakeKern()
    assert inspect.iscoroutinefunction(k.zeige_abfahrten) is True
    assert inspect.iscoroutinefunction(k.ausblenden) is False


def test_fakekern_async_prueft_argumente_vor_await():
    from conftest import FakeKern
    with pytest.raises(TypeError):
        FakeKern().zeige_abfahrten("nur Busse")  # ohne await


def test_fakeuhr_lehnt_naive_zeit_ab():
    from datetime import datetime
    from conftest import FakeUhr
    with pytest.raises(ValueError):
        FakeUhr(datetime(2027, 3, 1, 7, 0))


def _alle_plaene(d):
    if d["route"]:
        yield None, d["route"]["plan_a"]
        if d["route"]["plan_b"]:
            yield None, d["route"]["plan_b"]
    if d["warnung"]:
        yield d["warnung"], d["warnung"]["plan"]


def _min(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


@pytest.mark.parametrize("pfad", ANZEIGE, ids=lambda p: p.stem)
def test_losgehen_ist_erste_abfahrt_minus_fussweg(pfad, lade_fixture):
    """Ruling A0.4-R5: losgehen = losgehzeit(..., 8); warnung.plan ist der gültige Plan."""
    d = lade_fixture("vertrag/" + pfad.name)
    for w, plan in _alle_plaene(d):
        erste = next(a for a in plan["abschnitte"] if a["art"] != "fuss")
        assert _min(plan["losgehen"]) == _min(erste["ab"]) - 8, pfad.name
        if w and w["keine_verbindung"]:  # Plan A geplatzt, kein Plan B: kein Countdown (Rulings A4.4-R25, R28)
            assert (w["losgehen"], w["los_in_min"], w["plan_b_aktiv"]) == (None, None, False), pfad.name
        elif w:
            assert w["losgehen"] == plan["losgehen"]
            assert w["los_in_min"] == _min(w["losgehen"]) - _min(d["uhr"]["zeit"]), pfad.name
            if w["plan_b_aktiv"]:
                assert "AUSFALL" not in {a["status"] for a in plan["abschnitte"]}


def test_fakekern_erzwingt_v6_signaturen():
    import asyncio
    from datetime import datetime
    from wandanzeige.modelle import BERLIN
    from conftest import FakeKern
    from wandanzeige.einstellungen import STANDARD
    jetzt = datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN)
    k = FakeKern()
    assert k.einstellungen == STANDARD and k.einstellungen is not STANDARD
    with pytest.raises(TypeError):
        k.zeige_abfahrten("nur Busse")  # jetzt fehlt
    with pytest.raises(TypeError):
        k.starte_route(jetzt, 1)
    asyncio.run(k.zeige_abfahrten("nur Busse", jetzt))
    asyncio.run(k.zeige_abfahrten(filter="nur Busse", jetzt=jetzt))
    assert k.aufrufe[0] == k.aufrufe[1] == ("zeige_abfahrten", {"filter": "nur Busse", "jetzt": jetzt})
    with pytest.raises(AttributeError):
        k.gibt_es_nicht
    # Rückgabewerte werden nicht zwischen Instanzen geteilt
    FakeKern().rueckgaben["ortssuche"].append("x")
    assert FakeKern().rueckgaben["ortssuche"] == []


def test_unbekannter_marker_wird_abgelehnt(pytestconfig):
    assert "--strict-markers" in pytestconfig.getini("addopts")
