"""Sicherung als Datei: nie ein Geheimnis darin, Kaputtes ändert nichts, hin und zurück gleich. Echter Kern, echte Dateien."""
import copy
import json
import random
from datetime import datetime

import pytest

import uebersetzt
from test_webserver_pi import MODULE, chip  # noqa: F401 (Fixture)

T = MODULE[0]
Geraet = uebersetzt._eigene["geraet.sicherung"].Geraet
ein = uebersetzt._eigene["wandanzeige.einstellungen"]
GEHEIM = {n: f"geheim-{i}-wert" for i, n in enumerate(ein.GEHEIMNISSE) if not n.startswith("passwort_")}


@pytest.fixture
def u(tmp_path, monkeypatch):
    from wandanzeige import ausgaenge, demo
    from wandanzeige.kern import Kern
    from wandanzeige.modelle import BERLIN
    start = datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN)
    daten = tmp_path / "daten"
    daten.mkdir()
    ein.speichere(daten / "einstellungen.json", {**demo.demo_einstellungen(start), "worker_url": "wss://worker.test/pi", "linien": ["S9"]})
    ein.speichere_geheimnisse(daten / "geheimnisse.json", GEHEIM)
    kern = Kern.laden(daten, demo.DemoQuellen(lambda: start), ausgaenge.Attrappe(), True, sitzung=object())
    u = T.Umgebung(tmp_path, kern, start)
    u.pfade["geheimnisse"], u.daten = kern.geheimnisse_pfad, daten
    zeilen = [f"Zeile {n}" for n in range(200)]
    echt = T.routen
    monkeypatch.setattr(T, "routen", lambda k, p, uhr: echt(k, p, uhr, Geraet(k, uhr, zeilen)))
    return u


def dateien(u):
    return {p.name: p.read_bytes() for p in u.daten.iterdir() if p.name != "geheimnisse.json"}


async def belebe(u):
    """Ein paar Takte: Route, Zähler, Marken und Fahrten entstehen."""
    k = u.kern
    await k.takt(u.uhr.jetzt())
    await k.frage_route(uebersetzt._eigene["wandanzeige.modelle"].Ort("Musterhausen Hbf", 50.1, 10.1, "syn_stop_b"), None, False, True, u.uhr.jetzt())
    k.pausen["keine_fahrt_am"] = "2027-03-09"
    k.kontingente["voice_monkey"].zaehle(u.uhr.jetzt())
    await k.takt(u.uhr.vor(minuten=1))


def test_ohne_geheimnisse_und_ohne_deren_namen(u):
    async def t(c):
        sitzung = await c.mit_passwort()
        await belebe(u)
        status, d, r = await c.get("/api/sicherung", sitzung=sitzung)
        assert status == 200 and set(d) == {"art", "einstellungen", "zustand"} and d["einstellungen"]["linien"]
        assert "attachment" in r.headers["Content-Disposition"] and r.headers["Cache-Control"] == "no-store"
        alles, geheim = json.dumps(d, ensure_ascii=False), u.geheim()
        assert set(geheim) == set(ein.GEHEIMNISSE)
        for name, wert in geheim.items():
            assert wert not in alles and name not in alles, name
    u.lauf(t)


def test_hin_und_zurueck_gleich(u):
    async def t(c):
        sitzung = await c.mit_passwort()
        await belebe(u)
        k = u.kern
        _, d, _ = await c.get("/api/sicherung", sitzung=sitzung)
        assert d["zustand"]["fahrten"] and d["zustand"]["route"] and d["zustand"]["kontingente"]["voice_monkey"]["anzahl"] == 1
        vorher = copy.deepcopy(d)
        status, _, _ = await c.post("/api/einstellungen", {"fussweg_min": 17, "linien": ["999"]}, sitzung=sitzung)
        assert status == 200
        k.fahrten, k.route, k.pausen, k.gemeldet = [], None, {}, set()
        assert (await c.get("/api/sicherung", sitzung=sitzung))[1] != vorher
        geheim = u.geheim()
        assert (await c.post("/api/sicherung", d, sitzung=sitzung))[:2] == (200, {"hinweise": []})
        assert (await c.get("/api/sicherung", sitzung=sitzung))[1] == vorher
        assert k.einstellungen == vorher["einstellungen"] == json.loads(dateien(u)["einstellungen.json"])
        assert json.loads(dateien(u)["zustand.json"]) == vorher["zustand"] and u.geheim() == geheim
    u.lauf(t)


def aendere(d, *pfad, wert):
    d = copy.deepcopy(d)
    x = d
    for p in pfad[:-1]:
        x = x[p]
    x[pfad[-1]] = wert
    return d


FAHRT = ("zustand", "fahrten", 0)
KAPUTT = {
    "fremde Datei": lambda d: {"name": "x", "version": 3},
    "andere Art": lambda d: aendere(d, "art", wert="wandanzeige-sicherung-2"),
    "ohne Zustand": lambda d: {k: d[k] for k in ("art", "einstellungen")},
    "etwas zu viel": lambda d: {**d, "geheimnisse": {"ics_1": "x"}},
    "Einstellungen keine Sammlung": lambda d: {**d, "einstellungen": []},
    "Geheimnis in den Einstellungen": lambda d: aendere(d, "einstellungen", "pi_schluessel", wert="x"),
    "falsche Einstellung": lambda d: aendere(d, "einstellungen", "fussweg_min", wert="fünf"),
    "Pixoo im Internet": lambda d: aendere(d, "einstellungen", "pixoo", "ip", wert="8.8.8.8"),
    "Zustand leer": lambda d: {**d, "zustand": None},
    "Zustand Liste": lambda d: {**d, "zustand": []},
    "Fahrten None": lambda d: aendere(d, "zustand", "fahrten", wert=None),
    "Fahrt unvollständig": lambda d: aendere(d, *FAHRT, wert={"id": "x"}),
    "Fahrt mit falscher Zeit": lambda d: aendere(d, *FAHRT, "zeit", wert="gestern"),
    "Route falsch": lambda d: aendere(d, "zustand", "route", "plan_a", wert=[{}]),
    "Starts falsch": lambda d: aendere(d, "zustand", "starts", wert=[1]),
    "Zähler unvollständig": lambda d: aendere(d, "zustand", "kontingente", "ntfy", wert={}),
    "Zähler kein Text": lambda d: aendere(d, "zustand", "kontingente", "ntfy", "anzahl", wert="9"),
    "Zähler negativ": lambda d: aendere(d, "zustand", "kontingente", "ntfy", "anzahl", wert=-9),
    "Zähler falscher Zeitraum": lambda d: aendere(d, "zustand", "kontingente", "ntfy", "zeitraum", wert="jahr"),
    "Kennung der Fahrt ist eine Liste": lambda d: aendere(d, *FAHRT, "id", wert=["x"]),
    "Meldung ist eine Zahl": lambda d: aendere(d, *FAHRT, "gemeldet", wert=["x", 1]),
    "fahrt_id ist eine Zahl": lambda d: aendere(d, *FAHRT, "verbindung", 0, "fahrt_id", wert=5),
    "Verbindung ohne Abschnitt": lambda d: aendere(d, *FAHRT, "verbindung", wert=[]),
    "unbekannte Art der Fahrt": lambda d: aendere(d, *FAHRT, "art", wert="quatsch"),
    "Jahr 9999": lambda d: aendere(d, *FAHRT, "zeit", wert="9999-12-31T23:59:59-10:00"),
    "Jahr 9999, gerade noch darstellbar": lambda d: aendere(d, *FAHRT, "zeit", wert="9999-12-31T20:00:00+00:00"),
    "Start mit unbekannten Feldern": lambda d: aendere(d, "zustand", "starts", wert={"x": {"ort": "Musterhausen"}}),
    "Pause ohne Datum": lambda d: aendere(d, "zustand", "pausen", wert={"urlaub_bis": "immer"}),
    "unbekannter Teil des Zustands": lambda d: aendere(d, "zustand", "neu", wert=1),
    "Schlaf falsch": lambda d: aendere(d, "zustand", "schlaf_am", wert=7),
}


def test_kaputte_dateien_aendern_nichts(u):
    async def t(c):
        sitzung = await c.mit_passwort()
        await belebe(u)
        _, d, _ = await c.get("/api/sicherung", sitzung=sitzung)
        d = aendere(d, "einstellungen", "linien", wert=["S9", "999", "neu"])  # auch der gute Teil darf nicht ankommen
        vorher, dabei = (await c.get("/api/sicherung", sitzung=sitzung))[1], dateien(u)
        for name, mach in KAPUTT.items():
            status, inhalt, _ = await c.post("/api/sicherung", mach(d), sitzung=sitzung)
            assert status == 400 and inhalt["fehler"], name
        text = json.dumps(d)
        for roh in ("", text[:len(text) // 2], text + "x", "[1]", "null"):
            assert (await c.post("/api/sicherung", roh=roh, sitzung=sitzung))[0] == 400
        assert (await c.get("/api/sicherung", sitzung=sitzung))[1] == vorher and dateien(u) == dabei
        assert (await c.post("/api/sicherung", d, sitzung=sitzung))[0] == 200  # unverändert geht sie
        assert u.kern.einstellungen["linien"] == ["S9", "999", "neu"]
    u.lauf(t)


def _stellen(x, pfad=()):
    """Jede Stelle der Datei als Pfad, auch die Sammlungen selbst."""
    if pfad:
        yield pfad
    for k, w in x.items() if isinstance(x, dict) else enumerate(x) if isinstance(x, list) else ():
        yield from _stellen(w, (*pfad, k))


FREMDES = (None, True, 0, -1, 5, 1e30, 10 ** 20, "", "x", "9999-12-31T23:59:59-10:00", "9999-12-31T20:00:00+00:00", "0001-01-01T00:00:00+14:00", "2027-03-01",
           [], {}, ["x"], [None], [1], {"x": 1}, [{}], [[]])


def test_zufaellig_veraenderte_dateien(u, caplog):
    """Nie 500, eine abgelehnte Datei ändert nichts, eine angenommene lässt den Takt laufen."""
    z, angenommen = random.Random(20270301), 0

    async def t(c):
        nonlocal angenommen
        sitzung = await c.mit_passwort()
        await belebe(u)
        _, gut, _ = await c.get("/api/sicherung", sitzung=sitzung)
        stellen = [p for p in _stellen(gut) if p[0] == "zustand"] * 3 + [p for p in _stellen(gut) if p[0] != "zustand"]
        for n in range(400):
            d = copy.deepcopy(gut)
            for pfad in z.sample(stellen, z.choice((1, 1, 1, 2))):
                x = d
                try:
                    for p in pfad[:-1]:
                        x = x[p]
                    if isinstance(x, dict) and z.random() < 0.2:
                        del x[pfad[-1]]
                    else:
                        gleiche_art = [w for w in FREMDES if type(w) is type(x[pfad[-1]])] if z.random() < 0.5 else None
                        x[pfad[-1]] = copy.deepcopy(z.choice(gleiche_art or FREMDES))
                except (KeyError, IndexError, TypeError):  # die erste Änderung hat diese Stelle entfernt
                    pass
            vorher, dabei = (await c.get("/api/sicherung", sitzung=sitzung))[1], dateien(u)
            caplog.clear()
            status, inhalt, _ = await c.post("/api/sicherung", d, sitzung=sitzung)
            assert status in (200, 400), (n, inhalt)
            if status == 400:
                assert (await c.get("/api/sicherung", sitzung=sitzung))[1] == vorher and dateien(u) == dabei, n
                continue
            angenommen += 1
            u.kern._fahrt_letzte.clear()  # die Fahrten sind gleich fällig
            u.kern.einstellungen = {**u.kern.einstellungen, **{k: gut["einstellungen"][k] for k in ("abfahrten_quellen", "heimat")}}
            await u.kern.takt(u.uhr.vor(sekunden=5))
            assert [r.getMessage() for r in caplog.records] == [], (n, d["zustand"])
            assert (await c.post("/api/sicherung", gut, sitzung=sitzung))[0] == 200, n
    u.lauf(t)
    assert angenommen > 40


def test_schreibfehler_laesst_den_alten_stand(u, monkeypatch):
    async def t(c):
        sitzung = await c.mit_passwort()
        await belebe(u)
        _, d, _ = await c.get("/api/sicherung", sitzung=sitzung)
        neu, dabei = aendere(aendere(d, "einstellungen", "fussweg_min", wert=33), "zustand", "pausen", wert={}), dateien(u)

        def voll(*a):
            raise OSError(28)
        with monkeypatch.context() as m:
            m.setattr(uebersetzt._eigene["geraet.speicher"], "_ersetze", voll)
            assert (await c.post("/api/sicherung", neu, sitzung=sitzung))[0] == 500
        assert (await c.get("/api/sicherung", sitzung=sitzung))[1] == d
        assert {n: w for n, w in dateien(u).items() if not n.endswith(".neu")} == dabei
    u.lauf(t)


@pytest.mark.parametrize("adresse", ["wss://fremd.example/pi", ""])
def test_andere_worker_adresse_wird_nicht_uebernommen(u, adresse):
    async def t(c):
        sitzung = await c.mit_passwort()
        _, d, _ = await c.get("/api/sicherung", sitzung=sitzung)
        fremd = aendere(aendere(d, "einstellungen", "worker_url", wert=adresse), "einstellungen", "fussweg_min", wert=9)
        status, inhalt, _ = await c.post("/api/sicherung", fremd, sitzung=sitzung)
        assert status == 200 and len(inhalt["hinweise"]) == 1 and "nicht übernommen" in inhalt["hinweise"][0]
        assert "Seite „Verbindungen“" in inhalt["hinweise"][0] and "Adresse der Alexa-Verbindung (Worker)" in inhalt["hinweise"][0]
        e = json.loads(dateien(u)["einstellungen.json"])
        assert u.kern.einstellungen["worker_url"] == e["worker_url"] == "wss://worker.test/pi" and e["fussweg_min"] == 9
    u.lauf(t)


def test_alte_sicherung_ohne_neuere_schluessel(u):
    async def t(c):
        sitzung = await c.mit_passwort()
        _, d, _ = await c.get("/api/sicherung", sitzung=sitzung)
        await c.post("/api/einstellungen", {"wetter": False}, sitzung=sitzung)
        for name in ("wetter", "worker_url"):
            del d["einstellungen"][name]
        assert (await c.post("/api/sicherung", {**d, "zustand": {}}, sitzung=sitzung))[:2] == (200, {"hinweise": []})
        assert u.kern.einstellungen["wetter"] is True and u.kern.einstellungen["worker_url"] == "wss://worker.test/pi"
    u.lauf(t)


def test_zaehler_der_gratis_dienste_gehen_nie_zurueck(u):
    async def t(c):
        sitzung = await c.mit_passwort()
        k = u.kern.kontingente["transitous"]
        k.zaehle(u.uhr.jetzt())
        _, d, _ = await c.get("/api/sicherung", sitzung=sitzung)
        for _ in range(3):
            k.zaehle(u.uhr.jetzt())
        z = ("zustand", "kontingente", "transitous")
        fremd = aendere(aendere(d, *z, "stopp_bei", wert=99999), *z, "grenze", wert=99999)
        assert (await c.post("/api/sicherung", fremd, sitzung=sitzung))[0] == 200
        assert (k.stand(u.uhr.jetzt()), k.stopp_bei, k.grenze) == (4, 650, 720) and u.kern.kontingente["transitous"] is k
        assert (await c.post("/api/sicherung", aendere(d, *z, "anzahl", wert=9), sitzung=sitzung))[0] == 200
        assert k.stand(u.uhr.jetzt()) == 9
        for periode, zeitraum in (("9999", "tag"), ("2027-03", "monat"), ("2026-01-01", "tag")):  # anderer Zeitraum: zählt nicht
            falsch = aendere(aendere(aendere(d, *z, "periode", wert=periode), *z, "zeitraum", wert=zeitraum), *z, "anzahl", wert=99)
            assert (await c.post("/api/sicherung", falsch, sitzung=sitzung))[0] == 200
            assert k.stand(u.uhr.jetzt()) == 9, periode
    u.lauf(t)


def test_nur_mit_sitzung_und_eigener_seite(u):
    async def t(c):
        sitzung = await c.mit_passwort()
        _, d, _ = await c.get("/api/sicherung", sitzung=sitzung)
        d["einstellungen"]["fussweg_min"], dabei = 55, dateien(u)
        assert (await c.get("/api/sicherung"))[:2] == (403, {"fehler": "Bitte anmelden."})
        assert (await c.get("/api/sicherung", sitzung=sitzung, ip="8.8.8.8"))[0] == 403
        assert (await c.post("/api/sicherung", d))[:2] == (403, {"fehler": "Bitte anmelden."})
        for origin in ("http://boese.example", "null", False):
            assert (await c.post("/api/sicherung", d, sitzung=sitzung, origin=origin))[:2] == (
                403, {"fehler": "Anfrage von fremder Seite abgelehnt."})
        assert dateien(u) == dabei
    u.lauf(t)


def test_status_meldet_die_datei_und_die_letzten_zeilen(u):
    async def t(c):
        _, d, _ = await c.get("/api/status", sitzung=await c.mit_passwort())
        assert d["sicherung_als_datei"] is True and d["protokoll"] == [f"Zeile {n}" for n in range(150, 200)]
        assert d["quellen"] and "hinweise" in d
    u.lauf(t)


def test_neues_bild_gleich_nach_dem_speichern(u, monkeypatch):
    async def t(c):
        sitzung, gerufen = await c.mit_passwort(), []

        async def bild(jetzt):
            gerufen.append((jetzt, u.kern.einstellungen["fussweg_min"]))
        monkeypatch.setattr(u.kern, "bild_jetzt", bild)
        await c.post("/api/einstellungen", {"fussweg_min": 12}, sitzung=sitzung)
        assert gerufen == [(u.uhr.jetzt(), 12)]
        await c.post("/api/einstellungen", {"fussweg_min": "x"}, sitzung=sitzung)
        assert len(gerufen) == 1
    u.lauf(t)
