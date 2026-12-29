"""Start, Speichern, Wächter und Hüllen in CPython; dieselben Dateien laufen im Emulator auf der echten Firmware."""
import asyncio
import contextlib
import json
import logging
import sys
import types
from datetime import datetime, timedelta

import pytest
from aiohttp import WSMsgType, web

import gemeinsam
import speichern
from geraet import main, netz, speicher, uhr, wlan
from test_netz import frisch, tls, zerts  # noqa: F401 (Fixtures)
from wandanzeige import ausgaenge, bruecke, demo, einstellungen as ein
from wandanzeige.modelle import BERLIN, UTC
from wandanzeige.pixoo import PixooAttrappe

START = datetime(2027, 3, 1, 12, 0, tzinfo=BERLIN)


@pytest.fixture(autouse=True)
def nichts_ersetzt(monkeypatch):
    """Die Vergleichstests ersetzen im selben Prozess Speichern und Ereignisschleife."""
    for modul, name, wert in gemeinsam.ECHT:
        monkeypatch.setattr(modul, name, wert)


# --- Speichern -----------------------------------------------------------------------------------------
class Abbruch(BaseException):
    """Der Strom ist weg: nichts danach läuft noch, auch kein Aufräumen."""


@pytest.mark.parametrize("schritt", range(6))
def test_abbruch_nach_jedem_schreibschritt(tmp_path, monkeypatch, schritt):
    """Schritte: zweite Datei anlegen, halb schreiben, ganz schreiben, schließen, umbenennen, fertig."""
    pfad = tmp_path / "zustand.json"
    speicher.schreibe(pfad, {"stand": "alt"})
    echt_open, echt_ersetze, gezaehlt = open, speicher._ersetze, []

    def weiter():
        gezaehlt.append(1)
        if len(gezaehlt) > schritt:
            raise Abbruch

    class Datei:
        def __init__(self, *a):
            self.f = echt_open(*a)

        def __enter__(self):
            weiter()
            return self

        def write(self, daten):
            self.f.write(daten[:len(daten) // 2])
            self.f.flush()
            weiter()
            self.f.write(daten[len(daten) // 2:])
            self.f.flush()
            weiter()

        def __exit__(self, *_):
            self.f.close()
            if not _[0]:
                weiter()

    def ersetze(a, b):
        echt_ersetze(a, b)
        weiter()
    monkeypatch.setattr(speicher, "open", lambda p, art: Datei(p, art) if "w" in art else echt_open(p, art), raising=False)
    monkeypatch.setattr(speicher, "_ersetze", ersetze)
    try:
        speicher.schreibe(pfad, {"stand": "neu"})
        fertig = True
    except Abbruch:
        fertig = False
    assert speicher.lies(pfad) == {"stand": "neu" if schritt >= 4 else "alt"} and fertig == (schritt == 5)
    monkeypatch.undo()
    speicher.schreibe(pfad, {"stand": "danach"})  # die liegen gebliebene zweite Datei stört nicht
    assert speicher.lies(pfad) == {"stand": "danach"} and [p.name for p in tmp_path.iterdir()] == ["zustand.json"]


def test_lies_ohne_oder_mit_kaputter_datei(tmp_path):
    assert speicher.lies(tmp_path / "fehlt.json") is None
    (tmp_path / "k.json").write_bytes(b'{"a": ')
    assert speicher.lies(tmp_path / "k.json") is None


def test_speichern_und_rueckfall_wie_am_pi(mpy, tmp_path):
    erwartet = json.loads(json.dumps(speichern.ablauf(tmp_path.as_posix())))
    namen = set(erwartet[1])
    assert {"einstellungen.json.kaputt", "einstellungen.json.kaputt4", "geheimnisse.json.kaputt", "zustand.json",
            "zustand.json.kaputt2"} <= namen and "geheimnisse.json.kaputt2" not in namen
    assert mpy("speichern", "im_chip") == erwartet


# --- Hüllen, Takt, Wächter -----------------------------------------------------------------------------
async def warte(bedingung, sekunden=10):
    for _ in range(sekunden * 100):
        if bedingung():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("Bedingung nicht rechtzeitig erfüllt")


@contextlib.asynccontextmanager
async def laufend(ordner, **kw):
    kw = {"quellen": demo.DemoQuellen(lambda: START), "ausgaenge": ausgaenge.Attrappe(), "pixoo": PixooAttrappe(),
          "takt_s": 0.01, **kw}
    lauf = main.starte(ordner, kw.pop("sitzung", None), kw.pop("uhr", lambda: START), **kw)
    try:
        yield lauf
    finally:
        await lauf.beende()


def test_huelle_startet_neu_und_nennt_nur_den_typ(monkeypatch, caplog):
    pausen, n = [], []

    async def schlafe(s):
        pausen.append(s)
        if len(pausen) == 9:
            raise asyncio.CancelledError

    async def tu():
        n.append(1)
        if len(n) != 2:
            raise ValueError("geheim")
    monkeypatch.setattr(main, "asyncio", types.SimpleNamespace(sleep=schlafe))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.immer("Probe", tu))
    assert pausen == [1, 2, 4, 8, 16, 32, 60, 60, 60]
    assert "Probe: ValueError" in caplog.text and "Probe: unerwartet beendet" in caplog.text and "geheim" not in caplog.text


def test_huelle_beginnt_nach_langem_lauf_wieder_bei_einer_sekunde(monkeypatch):
    pausen, laenge = [], iter([0, 0, 0, 61000, 0])

    async def schlafe(s):
        pausen.append(s)
        if len(pausen) == 5:
            raise asyncio.CancelledError

    async def tu():
        raise OSError
    monkeypatch.setattr(main, "asyncio", types.SimpleNamespace(sleep=schlafe))
    monkeypatch.setattr(netz, "_seit", lambda ms: next(laenge))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.immer("Probe", tu))
    assert pausen == [1, 2, 4, 1, 2]


def test_langer_kalender_haelt_takt_und_waechter_nicht_auf(tmp_path):
    """Laden und Rechnen dauerten im Emulator bis 110 s am Stück; bei 120 s startet der Wächter neu, und alles begänne von vorn."""
    ein.speichere(tmp_path / "einstellungen.json", demo.demo_einstellungen(START))
    ein.speichere_geheimnisse(tmp_path / "geheimnisse.json", demo.DEMO_GEHEIMNISSE)
    gefuettert, begonnen, beendet = [], [], []

    async def ablauf():
        tor, quellen, jetzt = asyncio.Event(), demo.DemoQuellen(lambda: START), [START]
        hole = quellen.kalender.hole_ics

        async def hole_ics(sitzung, url):
            begonnen.append(url)
            try:
                await tor.wait()
            finally:
                beendet.append(url)
            return await hole(sitzung, url)
        quellen.kalender = types.SimpleNamespace(hole_ics=hole_ics, termine=quellen.kalender.termine)
        async with laufend(tmp_path, quellen=quellen, uhr=lambda: jetzt[0], fuettere=lambda: gefuettert.append(1)) as lauf:
            lauf.kern.uhr_gestellt = True
            await warte(lambda: begonnen)
            n = len(gefuettert)
            jetzt[0] += timedelta(minutes=16)  # wieder fällig, aber der erste läuft noch
            await warte(lambda: len(gefuettert) > n + 5)
            assert len(begonnen) == 1 and not lauf.kern.kal
            tor.set()
            await warte(lambda: lauf.kern.kal)
            tor.clear()
            jetzt[0] += timedelta(minutes=16)
            n = len(begonnen)
            await warte(lambda: len(begonnen) > n)
        assert len(beendet) == len(begonnen)  # beim Beenden abgebrochen, nichts läuft weiter
    asyncio.run(ablauf())


def test_waechter_wird_nur_nach_einem_fertigen_takt_gefuettert(tmp_path, monkeypatch, caplog):
    gefuettert, tor = [], asyncio.Event()

    async def ablauf():
        async with laufend(tmp_path, fuettere=lambda: gefuettert.append(lauf.takte)) as lauf:
            await warte(lambda: lauf.takte >= 3)
            assert gefuettert == list(range(1, lauf.takte + 1))
            echt = lauf.kern.takt

            async def haengt(jetzt):
                await tor.wait()
            lauf.kern.takt = haengt
            await asyncio.sleep(0.1)
            n = len(gefuettert)
            await asyncio.sleep(0.3)
            assert len(gefuettert) == n  # hängt: nicht gefüttert
            lauf.kern.takt = echt
            tor.set()
            await warte(lambda: len(gefuettert) > n + 1)

            async def wirft(jetzt):
                raise MemoryError("geheim")
            lauf.kern.takt = wirft
            await asyncio.sleep(0.1)
            n = len(gefuettert)
            await asyncio.sleep(1.3)  # ein neuer Versuch der Hülle war dabei
            assert len(gefuettert) == n and caplog.text.count("Takt: MemoryError") >= 2 and "geheim" not in caplog.text
    asyncio.run(ablauf())


def test_waechter_wird_bei_speichermangel_nicht_gefuettert(tmp_path, monkeypatch, caplog):
    """Der Kern fängt Fehler je Schritt ab, auch MemoryError: ohne eigene Probe liefe ein Gerät ohne Speicher ewig weiter."""
    gefuettert = []

    def voll(n):
        raise MemoryError

    async def ablauf():
        async with laufend(tmp_path, fuettere=lambda: gefuettert.append(1)) as lauf:
            await warte(lambda: len(gefuettert) >= 2)
            monkeypatch.setattr(main, "bytearray", voll, raising=False)
            await asyncio.sleep(0.05)
            n = len(gefuettert)
            await asyncio.sleep(0.3)
            assert len(gefuettert) == n and "Takt: MemoryError" in caplog.text
            monkeypatch.delattr(main, "bytearray")
            await warte(lambda: len(gefuettert) > n)
    asyncio.run(ablauf())


def test_bruecke_wartet_auf_die_uhr_und_hat_eine_huelle(tmp_path, caplog):
    ein.speichere(tmp_path / "einstellungen.json", {"worker_url": "wss://gut.test/pi"})
    ein.speichere_geheimnisse(tmp_path / "geheimnisse.json", {"pi_schluessel": "test-key-123"})
    aufrufe = []

    async def verbinde(url, schluessel, verarbeite, bei_wechsel):
        aufrufe.append((url, schluessel))
        raise ValueError("test-key-123")

    async def ablauf():
        async with laufend(tmp_path, verbinde=verbinde) as lauf:
            await warte(lambda: lauf.takte >= 5)
            assert aufrufe == [] and lauf.kern.uhr_gestellt is False
            lauf.kern.uhr_gestellt = True
            await warte(lambda: len(aufrufe) >= 2)
        n = len(aufrufe)
        await asyncio.sleep(0.1)
        assert len(aufrufe) == n and [t for t in asyncio.all_tasks() if t is not asyncio.current_task()] == []
    asyncio.run(ablauf())
    assert aufrufe[0] == ("wss://gut.test/pi", "test-key-123")
    assert "Brücke: ValueError" in caplog.text and "test-key-123" not in caplog.text


def test_uhr_wird_gestellt_und_alle_sechs_stunden_nachgestellt(monkeypatch):
    kern, pausen, gestellt = types.SimpleNamespace(uhr_gestellt=False), [], []

    async def stelle():
        assert kern.uhr_gestellt == bool(gestellt)
        gestellt.append(1)

    async def schlafe(s):
        assert kern.uhr_gestellt
        pausen.append(s)
        if len(pausen) == 3:
            raise asyncio.CancelledError
    monkeypatch.setattr(netz, "stelle_uhr", stelle)
    monkeypatch.setattr(uhr, "asyncio", types.SimpleNamespace(sleep=schlafe, wait_for=asyncio.wait_for, TimeoutError=TimeoutError))
    monkeypatch.setattr(uhr, "jetzt", lambda: datetime(2000, 1, 1, tzinfo=BERLIN))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(uhr.halte(kern))
    assert pausen == [21600] * 3 and len(gestellt) == 3


@pytest.mark.parametrize("jahr, gilt", [(2000, False), (2027, True)])
def test_uhr_die_den_neustart_ueberlebt_gilt_nach_vorrang_fuer_den_zeitserver(monkeypatch, jahr, gilt):
    """Ohne Stromausfall geht die Uhr weiter: Antwortet kein Zeitserver, gibt es trotzdem Warnungen. Nicht sofort, sonst
    scheitern die ersten Abrufe vor dem WLAN und kommen erst Minuten später wieder."""
    kern, versuche = types.SimpleNamespace(uhr_gestellt=False), []

    async def stelle():
        versuche.append(kern.uhr_gestellt)
        await asyncio.sleep(60)
    monkeypatch.setattr(netz, "stelle_uhr", stelle)
    monkeypatch.setattr(uhr, "VORRANG_S", 0.05)
    monkeypatch.setattr(uhr, "jetzt", lambda: datetime(jahr, 1, 1, tzinfo=BERLIN))

    async def ablauf():
        a = asyncio.create_task(uhr.halte(kern))
        await asyncio.sleep(0.3)
        assert kern.uhr_gestellt is gilt and versuche == ([False, True] if gilt else [False])
        a.cancel()
    asyncio.run(ablauf())


def test_protokoll_behaelt_die_letzten_200_zeilen(capsys):
    p, log = main.Protokoll(), logging.Logger("probe")
    log.addHandler(p)
    for n in range(250):
        log.info("Zeile %d", n)
    assert len(p.zeilen) == 200 and p.zeilen[-1].endswith(" INFO probe: Zeile 249")
    assert "Zeile 0" in capsys.readouterr().out


# --- WLAN ----------------------------------------------------------------------------------------------
class Leitung:
    """Wie network.WLAN; `da` sagt, ob der Router erreichbar ist."""

    def __init__(self):
        self.da, self.verbunden, self.rufe = True, False, []

    def active(self, an):
        self.rufe.append(("active", an))

    def isconnected(self):
        return self.verbunden and self.da

    def ifconfig(self):
        return "192.168.1.77", "255.255.255.0", "192.168.1.1", "192.168.1.1"

    def disconnect(self):
        self.rufe.append("disconnect")
        raise OSError("Wifi Not Started")

    def connect(self, name, passwort):
        self.rufe.append(("connect", name, passwort))
        self.verbunden = self.da


def zugang(ordner):
    speicher.schreibe(ordner / "wlan.json", {"name": "test-netz", "passwort": "test-pass"})
    return str(ordner)


def test_wlan_verbindet_nach_jedem_abbruch_neu(tmp_path, monkeypatch, caplog):
    l = Leitung()
    w = wlan.Wlan(zugang(tmp_path), l)
    echt = asyncio.sleep
    monkeypatch.setattr(wlan, "asyncio", types.SimpleNamespace(sleep=lambda s: echt(s / 1000), Event=asyncio.Event))

    async def ablauf():
        a = asyncio.create_task(w.halte())
        await warte(w.steht)
        l.da = l.verbunden = False  # Router aus
        assert not w.steht()
        await warte(lambda: l.rufe.count(("connect", "test-netz", "test-pass")) >= 4)
        l.da = True
        await warte(w.steht)
        await echt(0.05)
        a.cancel()
    asyncio.run(ablauf())
    assert l.rufe[0] == ("active", True) and caplog.text.count("WLAN: verbunden") == 2
    assert caplog.text.count("keine Verbindung") == 1 and "test-" not in caplog.text


def test_wlan_ohne_zugangsdaten_ruft_nichts_auf(tmp_path, caplog):
    l = Leitung()

    async def ablauf():
        a = asyncio.create_task(wlan.Wlan(str(tmp_path), l).halte())
        await asyncio.sleep(0.05)
        assert not a.done()
        a.cancel()
    asyncio.run(ablauf())
    assert l.rufe == [] and "keine Zugangsdaten" in caplog.text


class Neustart(BaseException):
    pass


def minuten_bis_neustart(ordner, l, monkeypatch, hoechstens, je_minute=lambda n: None):
    """Lässt das Gerät mit gestellter Zeit laufen; liefert die Minute des Neustarts oder None."""
    zeit = [0]

    async def schlafe(s):
        zeit[0] += int(s * 1000)
        je_minute(zeit[0] / 60000)
        if zeit[0] > hoechstens * 60000:
            raise asyncio.CancelledError

    def neustart():
        raise Neustart
    monkeypatch.setattr(wlan, "asyncio", types.SimpleNamespace(sleep=schlafe, Event=asyncio.Event))
    monkeypatch.setattr(netz, "_ms", lambda: zeit[0])
    monkeypatch.setattr(netz, "_seit", lambda ms: zeit[0] - ms)
    try:
        asyncio.run(wlan.Wlan(ordner, l, neustart).halte())
    except Neustart:
        return zeit[0] / 60000
    except asyncio.CancelledError:
        return None


@pytest.mark.parametrize("wo", ["active", "connect", "isconnected"])
@pytest.mark.parametrize("fehler", [RuntimeError, OSError])
def test_streikender_funkchip_zaehlt_als_kein_netz(tmp_path, monkeypatch, caplog, wo, fehler):
    l, streik = Leitung(), [True]
    echt = getattr(l, wo)

    def tu(*a):
        if streik[0]:
            raise fehler("test-pass")
        return echt(*a)
    setattr(l, wo, tu)

    def je_minute(n):
        streik[0] = n < 5  # erholt sich von selbst
    assert minuten_bis_neustart(zugang(tmp_path), l, monkeypatch, 30, je_minute) is None
    assert "WLAN: verbunden" in caplog.text and "test-pass" not in caplog.text
    assert wo == "isconnected" or "keine Verbindung, versuche es weiter (%s)" % fehler.__name__ in caplog.text


def test_schon_das_anlegen_des_wlans_darf_scheitern(tmp_path, monkeypatch, caplog):
    l, streik, namen = Leitung(), [True], []

    def funk(art):
        assert namen[-1] == "wandanzeige"  # vor dem Einschalten, sonst gilt er nicht
        if streik[0]:
            raise RuntimeError("test-pass")
        return l
    monkeypatch.setitem(sys.modules, "network", types.SimpleNamespace(WLAN=funk, STA_IF=0, hostname=namen.append))

    def je_minute(n):
        streik[0] = n < 5
    assert minuten_bis_neustart(zugang(tmp_path), None, monkeypatch, 30, je_minute) is None
    assert "(RuntimeError)" in caplog.text and "WLAN: verbunden" in caplog.text and "test-pass" not in caplog.text


def test_nach_zehn_minuten_ohne_wlan_ein_neustart_hoechstens_je_stunde(tmp_path, monkeypatch):
    ordner, l = zugang(tmp_path), Leitung()
    l.da = False  # Router aus: das Gerät startet nicht in Schleife neu
    zeiten = [minuten_bis_neustart(ordner, l, monkeypatch, 200) for _ in range(4)]
    assert 10 <= zeiten[0] < 11 and all(60 <= z < 61 for z in zeiten[1:])


def test_kurz_verbunden_hebt_die_sperre_nicht_auf_eine_stunde_laufzeit_schon(tmp_path, monkeypatch):
    ordner, l = zugang(tmp_path), Leitung()
    l.da = False
    assert minuten_bis_neustart(ordner, l, monkeypatch, 200)

    def je_minute(n):
        l.da = 2 < n < 4  # nur kurz da
    assert 60 <= minuten_bis_neustart(ordner, l, monkeypatch, 200, je_minute) < 61
    l.da = True
    assert minuten_bis_neustart(ordner, l, monkeypatch, 61, lambda n: None) is None
    assert not (tmp_path / "wlan_neustart.json").exists()
    l.da = False
    assert minuten_bis_neustart(ordner, l, monkeypatch, 200) < 11


def test_ohne_marke_kein_neustart(tmp_path, monkeypatch):
    """Lässt sich die Marke nicht speichern, wäre jeder Neustart der erste: dann lieber keiner."""
    l = Leitung()
    l.da = False

    def voll(pfad, daten):
        raise OSError(28)
    ordner = zugang(tmp_path)
    monkeypatch.setattr(speicher, "schreibe", voll)
    with pytest.raises(OSError):  # die Hülle startet die Aufgabe neu
        minuten_bis_neustart(ordner, l, monkeypatch, 30)


def test_wlan_zehn_minuten_weg_und_alles_kommt_ohne_neustart_zurueck(tmp_path, tls, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bruecke, "aiohttp", netz)
    ein.speichere_geheimnisse(tmp_path / "geheimnisse.json", {"pi_schluessel": "test-key-123", "db_client_id": "x", "db_api_key": "y"})
    zustand = types.SimpleNamespace(da=True, minuten=0, abrufe=0)
    monkeypatch.setattr(netz, "netz_steht", lambda: zustand.da)

    async def postfach(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for n in ws:
            if n.type == WSMsgType.TEXT and zustand.da:  # ohne WLAN schweigt die Leitung einfach
                await ws.send_str("pong")
        return ws

    async def tafel(request):
        zustand.abrufe += 1
        if not zustand.da:
            await asyncio.sleep(9)
        return web.json_response({})

    def jetzt():
        return (START.astimezone(UTC) + timedelta(minutes=zustand.minuten)).astimezone(BERLIN)

    class Quellen(demo.DemoQuellen):
        async def _openboards(self, sitzung, zugang, station, jetzt):
            async with sitzung.get(self.url, timeout=0.3) as r:
                await r.json()
            return demo._tafel(jetzt)
        _stoptimes = _openboards

    async def ablauf():
        app = web.Application()
        app.router.add_get("/pi", postfach)
        app.router.add_get("/tafel", tafel)
        runner = web.AppRunner(app, shutdown_timeout=0.1)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0, ssl_context=tls("gut")).start()
        port = runner.addresses[0][1]
        einst = demo.demo_einstellungen(START)
        einst.update(worker_url="wss://gut.test:%d/pi" % port, abfahrten_quellen={"zug": "openboards", "bus": "openboards"},
                     feste_fahrten=[])
        ein.speichere(tmp_path / "einstellungen.json", einst)
        q = Quellen(jetzt)
        q.url = "https://gut.test:%d/tafel" % port

        async def verbinde(*a, **k):
            await bruecke.verbinde(*a, ping_s=0.1, pong_frist_s=0.2, max_warte_s=0.2, **k)
        sitzung = netz.ClientSession()
        async with laufend(tmp_path, sitzung=sitzung, uhr=jetzt, quellen=q, verbinde=verbinde) as lauf:
            k = lauf.kern
            k.uhr_gestellt = True
            await warte(lambda: lauf.takte > 1)
            k.abfahrten_offen = True
            await warte(lambda: k.bruecke_verbunden and zustand.abrufe and not k.anzeige_daten(jetzt())["frische"]["veraltet"])
            zustand.da = False
            for m in range(1, 11):
                zustand.minuten, n = m, lauf.takte
                await warte(lambda: lauf.takte > n + 2)
            frische = k.anzeige_daten(jetzt())["frische"]
            assert frische["veraltet"] and frische["stand"] == "12:00" and not k.bruecke_verbunden
            zustand.da = True
            zustand.minuten = 11
            await warte(lambda: k.bruecke_verbunden and not k.anzeige_daten(jetzt())["frische"]["veraltet"])
            assert lauf.kern is k and not any(a.done() for a in lauf.aufgaben)
        await runner.cleanup()
    asyncio.run(ablauf())


# --- Webserver -----------------------------------------------------------------------------------------
def test_adresse_nur_mit_verbindung(tmp_path):
    l = Leitung()
    w = wlan.Wlan(zugang(tmp_path), l)
    with pytest.raises(OSError):
        w.adresse()
    l.verbunden = True
    assert w.adresse() == "192.168.1.77"


def test_programmstart_mit_echter_seite_und_sitzung(tmp_path, monkeypatch):
    """Wie los() es zusammensetzt, mit den echten Seiten: Passwort setzen, Sitzung gilt für beide Teile, Name der Aufgabe."""
    import socket

    from aiohttp import ClientSession, CookieJar

    import aufspielen
    import uebersetzt
    chip = uebersetzt._eigene
    monkeypatch.setattr(chip["wandanzeige.server"], "nur_lokal", lambda remote: False)  # der Test kommt von 127.0.0.1
    monkeypatch.setattr(chip["geraet.passwort"], "RUNDEN", 50)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    async def ablauf():
        m, d = chip["geraet.main"], chip["wandanzeige.demo"]
        lauf = m.starte(tmp_path, None, lambda: START, quellen=d.DemoQuellen(lambda: START), takt_s=0.01,
                        ausgaenge=chip["wandanzeige.ausgaenge"].Attrappe(), pixoo=chip["wandanzeige.pixoo"].PixooAttrappe(),
                        einstellungen_url=lambda: "http://192.168.1.77/einstellungen")
        lauf.kern.uhr_gestellt = True
        seite = m.webseite(lauf.kern, lambda: START, aufspielen.WEB)
        lauf.neben("Webserver", lambda: m.webserver.halte(seite, "127.0.0.1", port))
        basis = f"http://127.0.0.1:{port}"
        try:
            await warte(lambda: lauf.kern.qr)  # frisches Gerät: die Tafel zeigt den Weg zur Seite
            assert lauf.kern.qr["url"] == "http://192.168.1.77/einstellungen" and lauf.kern.qr["svg"].startswith("<svg")
            async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as c:
                async def hole(pfad):
                    async with c.get(basis + pfad, allow_redirects=False) as r:
                        return r.status, await r.read()
                assert (await hole("/anzeige"))[0] == 302 and (await hole("/api/zustand"))[0] == 403
                for name in ("einstellungen.js", "einstellungen.css", "einstellungen.webmanifest"):
                    assert await hole("/" + name) == (200, (aufspielen.WEB / name).read_bytes())
                async with c.post(basis + "/api/passwort-setzen", json={"passwort": "test-passwort-123"}, headers={"Origin": basis}) as r:
                    assert r.status == 204
                assert (await hole("/anzeige"))[0] == 200 == (await hole("/api/zustand"))[0]
                assert (await hole("/schriften/Inter.ttf"))[1] == (aufspielen.WEB / "schriften" / "Inter.ttf").read_bytes()
                n = lauf.takte
                await warte(lambda: lauf.takte > n + 1)
                assert lauf.kern.overlay is None  # das Passwort steht: der QR-Code verschwindet
        finally:
            await lauf.beende()
    with uebersetzt.an_stelle_von_pi():
        asyncio.run(ablauf())


def test_ruhebild_und_ansicht_sind_unterscheidbar():
    """Darauf stützen sich die Zeitmessungen im Emulator."""
    from test_dauerlauf import ist_ruhebild
    from wandanzeige import pixoo_bild
    k = demo.DrehbuchKern({**ein.STANDARD, **demo.demo_einstellungen(START)}, dict(demo.DEMO_GEHEIMNISSE), "gibt-es-nicht/zustand.json",
                          demo.DemoQuellen(lambda: START), ausgaenge.Attrappe(), True, sitzung=object(), pixoo=PixooAttrappe())
    arten = {}
    for offen in (False, True):
        k.abfahrten_offen = offen
        daten = k.pixoo_daten(START)
        arten[daten["ansicht"]] = {ist_ruhebild(pixoo_bild.als_base64(b)) for b in pixoo_bild.rendere_folge(daten, {})}
    assert arten == {"DASHBOARD": {True}, "ABFAHRTEN": {False}} and not ist_ruhebild("")
