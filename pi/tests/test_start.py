"""Programmstart und Demo (A3.1): `python -m wandanzeige`. Kein Netz, keine echten Dienste, Server nur auf Port 0
(oder dem absichtlich belegten Port). Zeit nur über FakeUhr bzw. eine gefälschte Messuhr."""
import asyncio
import contextlib
import inspect
import ipaddress
import socket
import subprocess
from datetime import datetime, timedelta
from types import SimpleNamespace

import aiohttp
import pytest

import wandanzeige.__main__ as haupt
from conftest import FakeSitzung, FakeUhr
from wandanzeige import ausgaenge, demo, einstellungen as ein, pixoo
from wandanzeige.modelle import BERLIN, UTC, Abfahrt, Ansicht, Status
from wandanzeige.kontingente import standard_kontingente
from wandanzeige.quellen import kalender, openboards, todoist, transitous

START = datetime(2027, 3, 1, 12, 0, tzinfo=BERLIN)


def r(c):
    return asyncio.run(c)


async def warte(bedingung, sekunden=5.0):
    ende = asyncio.get_running_loop().time() + sekunden
    while not bedingung():
        assert asyncio.get_running_loop().time() < ende, "Bedingung nicht rechtzeitig erfüllt"
        await asyncio.sleep(0.01)


@contextlib.asynccontextmanager
async def laufend(ordner, **kw):
    """Startet das Programm wie `main`, aber mit Attrappen auf 127.0.0.1:0 und schnellem Takt."""
    uhr = FakeUhr(START).jetzt
    args = {"quellen": demo.DemoQuellen(uhr), "ausgaenge": ausgaenge.Attrappe(), "uhr": uhr,  # nie ein echtes Netz
            "uhr_gestellt": True, "host": "127.0.0.1", "port": 0, "ip_funktion": lambda: "192.0.2.7",
            "takt_s": 0.01, **kw}
    lauf = await haupt.starte(ordner, **args)
    try:
        yield lauf
    finally:
        await lauf.beende()


async def hole_json(port, pfad="/api/zustand"):
    async with aiohttp.ClientSession() as s:
        async with s.get(f"http://127.0.0.1:{port}{pfad}") as a:
            return a.status, await a.json() if a.content_type == "application/json" else await a.read()


# --- Start, Zustand, Ende -------------------------------------------------------------------------------------
def test_start_mit_leerem_datenordner_antwortet_und_endet_sauber(tmp_path, anzeige_vertrag):
    ordner = tmp_path / "neu" / "daten"  # existiert nicht: wird angelegt

    async def ablauf():
        async with laufend(ordner) as lauf:
            await warte(lambda: lauf.takte >= 2)
            status, daten = await hole_json(lauf.port)
            status_anzeige, _ = await hole_json(lauf.port, "/anzeige")
            port = lauf.port
        # nach dem Beenden ist alles zu: keine Aufgabe, kein offener Port
        uebrig = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        return port, status, daten, status_anzeige, uebrig

    port, status, daten, status_anzeige, uebrig = r(ablauf())
    assert ordner.is_dir()
    assert (status, status_anzeige) == (200, 200)
    assert daten["ansicht"] == "EINSTELLUNGEN_QR" and daten["qr"]["url"].endswith("/einstellungen")  # frischer Pi ohne Passwort zeigt den Weg zur Einstellungsseite (A4.4 kern K2 c)
    anzeige_vertrag(daten)
    assert uebrig == []
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=2)


def test_server_lauscht_standardmaessig_nur_auf_ipv4_alle_schnittstellen():
    # Handys mit globaler IPv6-Adresse bekämen sonst daheim 403 (A1.10 I2)
    assert haupt.HOST == "0.0.0.0"
    assert inspect.signature(haupt.starte).parameters["host"].default == "0.0.0.0"
    assert inspect.signature(haupt.betrieb).parameters["host"].default == "0.0.0.0"


def test_einstellungs_url_hat_ipv4_und_den_echten_port(tmp_path):
    async def ablauf():
        async with laufend(tmp_path / "d") as lauf:
            lauf.kern.zeige_einstellungen_qr(START)
            return lauf.port, lauf.kern.einstellungen_url(), lauf.kern.qr

    port, url, qr = r(ablauf())
    assert port != 0
    assert url == f"http://192.0.2.7:{port}/einstellungen"
    assert qr["url"] == url and "<svg" in qr["svg"]


def test_ohne_heimnetz_adresse_kein_absturz_sondern_hinweis(tmp_path):
    def keine_adresse():
        raise OSError("kein Netz")

    async def ablauf():
        async with laufend(tmp_path / "d", ip_funktion=keine_adresse) as lauf:
            lauf.kern.zeige_einstellungen_qr(START)
            return lauf.kern.anzeige_daten(START)

    d = r(ablauf())
    assert d["qr"] is None and "Adresse" in d["hinweis"]


def test_heim_ip_sendet_kein_paket_und_nutzt_eine_private_adresse(monkeypatch):
    gesehen = SimpleNamespace(verbunden=None, gesendet=False)

    class FalscherSocket:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def connect(self, adresse):
            gesehen.verbunden = adresse

        def getsockname(self):
            return ("192.168.1.5", 54321)

        def send(self, *a, **k):
            gesehen.gesendet = True

        sendto = send

    monkeypatch.setattr(haupt.socket, "socket", FalscherSocket)
    assert haupt.heim_ip() == "192.168.1.5"
    assert ipaddress.ip_address(gesehen.verbunden[0]).is_private
    assert gesehen.gesendet is False


@pytest.mark.parametrize("adresse", ["127.0.0.1", "0.0.0.0"])
def test_heim_ip_lehnt_loopback_und_leere_adresse_ab(monkeypatch, adresse):
    class S:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def connect(self, adr):
            pass

        def getsockname(self):
            return (adresse, 1)

    monkeypatch.setattr(haupt.socket, "socket", S)
    with pytest.raises(OSError):
        haupt.heim_ip()


# --- Uhr gestellt ----------------------------------------------------------------------------------------------
def _lauf_mit(stdout="", fehler=None, rc=0):
    aufrufe = []

    def f(befehl, **kw):
        aufrufe.append(befehl)
        if fehler:
            raise fehler
        return subprocess.CompletedProcess(befehl, rc, stdout=stdout, stderr="")
    f.aufrufe = aufrufe
    return f


def test_uhr_gestellt_echt_liest_ntp_zustand_von_timedatectl():
    ja = _lauf_mit("yes\n")
    assert haupt.uhr_gestellt_echt(lauf=ja) is True
    assert ja.aufrufe == [["timedatectl", "show", "-p", "NTPSynchronized", "--value"]]
    assert haupt.uhr_gestellt_echt(lauf=_lauf_mit("no\n")) is False
    assert haupt.uhr_gestellt_echt(lauf=_lauf_mit("", rc=1)) is False
    assert haupt.uhr_gestellt_echt(lauf=_lauf_mit(fehler=subprocess.TimeoutExpired("timedatectl", 5))) is False


def test_uhr_gestellt_echt_ohne_timedatectl_ist_wahr():
    assert haupt.uhr_gestellt_echt(lauf=_lauf_mit(fehler=FileNotFoundError())) is True


def test_takt_stellt_die_uhr_sobald_die_systemuhr_gestellt_ist(tmp_path):
    aufrufe = []

    def fn():
        aufrufe.append(1)
        return len(aufrufe) >= 3

    async def ablauf():
        async with laufend(tmp_path / "d", uhr_gestellt=False, uhr_gestellt_fn=fn) as lauf:
            assert lauf.kern.uhr_gestellt is False
            await warte(lambda: lauf.kern.uhr_gestellt)
            n = len(aufrufe)
            await warte(lambda: lauf.takte >= 5)  # danach wird nicht mehr gefragt
            return n, len(aufrufe)

    n, spaeter = r(ablauf())
    assert n == 3 == spaeter


# --- Brücke ----------------------------------------------------------------------------------------------------
class Verbinde:
    """Ersatz für bruecke.verbinde: merkt sich die Aufrufe und wartet, bis er abgebrochen wird."""

    def __init__(self):
        self.aufrufe, self.abgebrochen = [], 0

    async def __call__(self, url, schluessel, verarbeite, *a, bei_wechsel=None, **k):
        self.aufrufe.append((url, schluessel, verarbeite, bei_wechsel))
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.abgebrochen += 1
            raise


def test_bruecke_startet_mit_worker_url_und_schluessel(tmp_path):
    ordner, v = tmp_path / "d", Verbinde()
    ordner.mkdir()
    ein.speichere(ordner / "einstellungen.json", {"worker_url": "wss://worker.example.invalid/pi"})
    ein.speichere_geheimnisse(ordner / "geheimnisse.json", {"pi_schluessel": "test-key-123"})

    async def ablauf():
        async with laufend(ordner, verbinde=v) as lauf:
            await warte(lambda: v.aufrufe)
            url, schluessel, verarbeite, bei_wechsel = v.aufrufe[0]
            antwort = await verarbeite({"typ": "befehl", "id": "b1", "anfrage_typ": "IntentRequest",
                                        "intent": "AMAZON.HelpIntent", "slots": {}})
            await warte(lambda: lauf.takte >= 3)
            return url, schluessel, bei_wechsel == lauf.kern.bruecke_gewechselt, antwort, len(v.aufrufe)

    url, schluessel, wechsel_ok, antwort, n = r(ablauf())
    assert (url, schluessel) == ("wss://worker.example.invalid/pi", "test-key-123")
    assert wechsel_ok  # A2.1-R1: der Kern erfährt jeden Verbindungswechsel
    assert antwort["typ"] == "antwort" and antwort["id"] == "b1" and antwort["sprache"].startswith("Du kannst")
    assert n == 1 and v.abgebrochen == 1  # nur einmal gestartet, beim Beenden abgebrochen


def test_ohne_worker_url_keine_bruecke_und_kein_fehler(tmp_path):
    v = Verbinde()

    async def ablauf():
        async with laufend(tmp_path / "d", verbinde=v) as lauf:
            await warte(lambda: lauf.takte >= 3)

    r(ablauf())
    assert v.aufrufe == []


def test_worker_url_ohne_schluessel_startet_keine_bruecke(tmp_path):
    ordner, v = tmp_path / "d", Verbinde()
    ordner.mkdir()
    ein.speichere(ordner / "einstellungen.json", {"worker_url": "wss://worker.example.invalid/pi"})

    async def ablauf():
        async with laufend(ordner, verbinde=v) as lauf:
            await warte(lambda: lauf.takte >= 3)

    r(ablauf())
    assert v.aufrufe == []


def test_bruecke_folgt_spaeteren_aenderungen_der_einstellungen(tmp_path):
    # Erst-Einrichtung über die Einstellungsseite: Adresse und Schlüssel kommen nach dem Start
    v = Verbinde()

    async def ablauf():
        async with laufend(tmp_path / "d", verbinde=v) as lauf:
            await warte(lambda: lauf.takte >= 2)
            assert v.aufrufe == []
            await lauf.kern.speichere_einstellungen({"worker_url": "wss://worker.example.invalid/eins"})
            await lauf.kern.setze_geheimnis("pi_schluessel", "test-key-123")
            await warte(lambda: len(v.aufrufe) == 1)
            await lauf.kern.speichere_einstellungen({"worker_url": "wss://worker.example.invalid/zwei"})
            await warte(lambda: len(v.aufrufe) == 2)
            await warte(lambda: v.abgebrochen == 1)  # die alte Verbindung wird beendet
            return [a[0] for a in v.aufrufe]

    assert r(ablauf()) == ["wss://worker.example.invalid/eins", "wss://worker.example.invalid/zwei"]


def test_fehler_der_bruecke_stoppen_das_programm_nicht(tmp_path):
    async def kaputt(*a, **k):
        raise ValueError("Adresse ungültig")

    ordner = tmp_path / "d"
    ordner.mkdir()
    ein.speichere(ordner / "einstellungen.json", {"worker_url": "ws://fremd.example.invalid/pi"})
    ein.speichere_geheimnisse(ordner / "geheimnisse.json", {"pi_schluessel": "test-key-123"})

    async def ablauf():
        async with laufend(ordner, verbinde=kaputt) as lauf:
            await warte(lambda: lauf.takte >= 5)
            return (await hole_json(lauf.port))[0]

    assert r(ablauf()) == 200


class Bruecke:
    """Einstellungen mit Adresse und Schlüssel, damit der Lauf die Brücke starten will."""

    @staticmethod
    def vorbereiten(ordner):
        ordner.mkdir()
        ein.speichere(ordner / "einstellungen.json", {"worker_url": "wss://worker.example.invalid/pi"})
        ein.speichere_geheimnisse(ordner / "geheimnisse.json", {"pi_schluessel": "test-key-123"})


def test_bruecke_startet_auch_wenn_der_takt_immer_wirft(tmp_path):  # M1
    class WirftImmer(demo.DemoKern):
        async def takt(self, jetzt):
            raise OSError("Karte voll")

    ordner, v = tmp_path / "d", Verbinde()
    Bruecke.vorbereiten(ordner)

    async def ablauf():
        async with laufend(ordner, verbinde=v, kern_klasse=WirftImmer) as lauf:
            await warte(lambda: v.aufrufe and lauf.takte >= 2)

    r(ablauf())
    assert len(v.aufrufe) == 1


def test_wird_die_bruecke_abgebrochen_meldet_der_lauf_nicht_verbunden(tmp_path):  # M2
    ordner, v = tmp_path / "d", Verbinde()
    Bruecke.vorbereiten(ordner)

    async def ablauf():
        async with laufend(ordner, verbinde=v) as lauf:
            await warte(lambda: v.aufrufe)
            v.aufrufe[0][3](True)  # die Brücke meldet „verbunden“
            assert lauf.kern.bruecke_verbunden is True
            await lauf.kern.speichere_einstellungen({"worker_url": ""})
            await warte(lambda: v.abgebrochen == 1)
            await warte(lambda: lauf.kern.bruecke_verbunden is False)

    r(ablauf())


# --- Port, Aufruf ----------------------------------------------------------------------------------------------
@pytest.fixture
def ohne_echte_ausgaenge(monkeypatch):
    """Entscheidung 10: Der echte `betrieb`-Pfad schaltet nie einen Bildschirm, liest nie die Systemuhr, ruft nie
    `timedatectl` auf und fragt keinen echten Dienst."""
    uhr = FakeUhr(START).jetzt
    monkeypatch.setattr(haupt, "echte_ausgaenge", ausgaenge.Attrappe())
    monkeypatch.setattr(haupt, "echte_uhr", uhr)
    monkeypatch.setattr(haupt, "uhr_gestellt_echt", lambda: True)
    monkeypatch.setattr(haupt, "echte_quellen", lambda: demo.DemoQuellen(uhr))


def test_port_belegt_meldet_klar_und_beendet_mit_exit_ungleich_0(tmp_path, capsys, ohne_echte_ausgaenge):
    block = socket.socket()
    block.bind(("127.0.0.1", 0))
    block.listen()
    port = block.getsockname()[1]
    ein.speichere(tmp_path / "einstellungen.json", {"port": port})
    try:
        code = haupt.main(["--datenordner", str(tmp_path)], host="127.0.0.1")
    finally:
        block.close()
    fehler = capsys.readouterr().err
    assert code != 0
    assert f"Port {port}" in fehler and "belegt" in fehler
    assert "Traceback" not in fehler


def test_betrieb_mit_datenordner_endet_bei_stopp(tmp_path, ohne_echte_ausgaenge):
    args = haupt.baue_parser().parse_args(["--datenordner", str(tmp_path / "daten")])
    gesehen = {}

    async def bereit(lauf, stop):
        gesehen["status"], gesehen["daten"] = await hole_json(lauf.port)
        stop.set()

    r(haupt.betrieb(args, host="127.0.0.1", port=0, bei_bereit=bereit))
    assert gesehen["status"] == 200
    assert (tmp_path / "daten").is_dir()


@pytest.mark.parametrize("argv", [["--demo", "--datenordner", "x"], ["--start", "2027-03-01T07:00"], ["--tempo", "2"],
                                  ["--demo", "--tempo", "0"], ["--demo", "--start", "gestern"]])
def test_ungueltige_aufrufe_werden_mit_exit_2_abgelehnt(argv, capsys):
    with pytest.raises(SystemExit) as x:
        haupt.main(argv)
    assert x.value.code == 2
    assert "Traceback" not in capsys.readouterr().err


# --- Demo ------------------------------------------------------------------------------------------------------
def test_demo_startet_ohne_netz_zeigt_hinweis_und_raeumt_auf():
    args = haupt.baue_parser().parse_args(["--demo", "--start", "2027-03-01T07:00:00+01:00", "--tempo", "1"])
    gesehen = {}

    async def bereit(lauf, stop):
        await warte(lambda: lauf.takte >= 1)
        status, daten = await hole_json(lauf.port)
        gesehen.update(status=status, daten=daten, ordner=lauf.kern.zustand_pfad.parent,
                       fahrten=len(lauf.kern.fahrten), kern=type(lauf.kern))
        stop.set()

    r(haupt.betrieb(args, host="127.0.0.1", port=0, bei_bereit=bereit))
    assert gesehen["kern"] is demo.DrehbuchKern  # nur der Aufruf --demo bekommt das Drehbuch (I2)
    d = gesehen["daten"]
    assert gesehen["status"] == 200 and d["ansicht"] == "DASHBOARD"
    assert d["hinweis"].startswith("Demo")
    assert d["uhr"]["zeit"].startswith("07:0")
    assert gesehen["fahrten"] == 1  # die Demo-Fahrt, damit die Warnung zu sehen ist
    assert not gesehen["ordner"].exists()  # der eigene Demo-Ordner ist weg, echte Daten blieben unberührt


def test_beschleunigte_uhr_rechnet_ueber_utc_auch_in_der_umstellungsnacht():
    start = datetime(2027, 3, 28, 1, 30, tzinfo=BERLIN)  # 30 Min. vor der Umstellung 02:00 -> 03:00
    messuhr = iter([0.0, 0.0, 60.0])  # Messung beim Anlegen, dann 0 s und 60 s echt
    uhr = demo.beschleunigte_uhr(start, 60, monotonic=lambda: next(messuhr))
    assert uhr() == start
    t = uhr()  # 60 s echt x Tempo 60 = 1 Stunde simuliert
    assert t.astimezone(UTC) == start.astimezone(UTC) + timedelta(hours=1)
    assert t.strftime("%H:%M") == "03:30" and t.tzinfo is not None


def test_parse_start_ohne_zone_gilt_als_berlin():
    assert demo.parse_start("2027-03-01T07:00") == datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN)
    assert demo.parse_start("2027-03-01T07:00:00+00:00").astimezone(BERLIN).hour == 8
    with pytest.raises(ValueError):
        demo.parse_start("gestern")


def test_demo_quellen_haben_alle_namen_und_signaturen_des_kerns():
    q = demo.DemoQuellen(FakeUhr(START).jetzt)
    paare = [(q.openboards, openboards, ("hole_abfahrten", "filtere")),
             (q.transitous, transitous, ("hole_abfahrten", "plane", "plan_a_b", "suche_ort")),
             (q.todoist, todoist, ("hole_aufgaben", "sortiere")),
             (q.kalender, kalender, ("hole_ics", "termine"))]
    for ersatz, echt, namen in paare:
        for name in namen:
            assert list(inspect.signature(getattr(ersatz, name)).parameters) == \
                list(inspect.signature(getattr(echt, name)).parameters), f"{echt.__name__}.{name}"


def test_demo_abfahrten_stehen_zu_jeder_tageszeit_bevor_und_zeigen_alle_status():
    uhr = FakeUhr(START)
    q = demo.DemoQuellen(uhr.jetzt)
    for _ in range(48):  # alle halbe Stunde, auch über die Nacht
        jetzt = uhr.jetzt()
        liste = r(q.openboards.hole_abfahrten(None, {}, "demo", jetzt))
        kommende = [a for a in liste if (a.ist or a.soll) >= jetzt]
        assert len(kommende) >= 3
        assert all(a.status is not Status.PUENKTLICH for a in liste if a.ist is None)  # keine Prognose: nie pünktlich
        uhr.vor(minuten=30)
    liste = r(q.transitous.hole_abfahrten(None, None, START, "https://example.invalid/repo"))
    zug = {a.status for a in liste if a.art == "zug"}
    assert {Status.PUENKTLICH, Status.VERSPAETET, Status.KEINE_PROGNOSE, Status.AUSFALL} <= zug
    assert {a.art for a in liste} == {"zug", "bus"}


def test_demo_plane_zaehlt_das_kontingent_und_liefert_a_und_b():
    q = demo.DemoQuellen(FakeUhr(START).jetzt)
    kont = standard_kontingente()["transitous"]
    von, nach = demo.demo_orte()
    wunsch = datetime(2027, 3, 1, 7, 27, tzinfo=BERLIN)
    vs = r(q.transitous.plane(None, von, nach, wunsch, False, kont, "https://example.invalid/repo", wunsch))
    a, b = q.transitous.plan_a_b(vs, wunsch, False)
    assert a.abschnitte[0].ab_soll == wunsch and b.abschnitte[0].ab_soll == wunsch + timedelta(minutes=20)
    assert kont.stand(wunsch) == 1 and q.aufrufe["transitous_plan"] == 1
    vs = r(q.transitous.plane(None, von, nach, wunsch, True, kont, "https://example.invalid/repo", wunsch))
    a, b = q.transitous.plan_a_b(vs, wunsch, True)
    assert a.abschnitte[-1].an_soll <= wunsch and b.abschnitte[-1].an_soll < a.abschnitte[-1].an_soll


def test_demo_einstellungen_und_geheimnisse_sind_gueltig(tmp_path):
    start = datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN)
    e = demo.demo_einstellungen(start)
    ein.pruefe(e)
    assert e["port"] != ein.STANDARD["port"]  # läuft neben dem echten Dienst
    fahrt = e["feste_fahrten"][0]
    assert fahrt["zeit"] == "07:47" and fahrt["wochentage"] == list(range(7))
    demo.bereite_datenordner(tmp_path, start)
    assert ein.lade(tmp_path / "einstellungen.json")["feste_fahrten"] == e["feste_fahrten"]
    assert ein.lade_geheimnisse(tmp_path / "geheimnisse.json")


def test_demo_kern_stellt_den_hinweis_demo_voran(tmp_path):
    demo.bereite_datenordner(tmp_path, START)
    kern = demo.DemoKern.laden(tmp_path, demo.DemoQuellen(FakeUhr(START).jetzt), ausgaenge.Attrappe(), True)
    assert kern.anzeige_daten(START)["hinweis"] == demo.HINWEIS


# --- Regel 17: Demo-Quellen rechnen über UTC (I1) ----------------------------------------------------------------
def _min(delta):
    return delta.total_seconds() / 60


@pytest.mark.parametrize("utc", [datetime(2027, 10, 31, 0, 30, tzinfo=UTC), datetime(2027, 10, 31, 1, 30, tzinfo=UTC),
                                 datetime(2027, 3, 28, 0, 30, tzinfo=UTC), datetime(2027, 3, 28, 1, 30, tzinfo=UTC)])
def test_tafel_verspaetungen_stimmen_in_den_umstellungsnaechten(utc):
    liste = demo._tafel(utc.astimezone(BERLIN))
    diffs = {_min(a.ist.astimezone(UTC) - a.soll.astimezone(UTC)) for a in liste if a.ist is not None}
    assert diffs <= {0, 3, 6} and diffs & {3, 6}  # nie −60 oder −57: kein Zug fährt vor seiner Soll-Zeit ab
    assert all(a.status is not Status.PUENKTLICH for a in liste if a.ist is None)


FRISTEN = [datetime(2027, 3, 28, 3, 10, tzinfo=BERLIN),  # 03:10 MESZ, kurz nach der Umstellung
           datetime(2027, 10, 31, 2, 10, tzinfo=BERLIN, fold=1)]  # 02:10 MEZ, zweite Stunde


@pytest.mark.parametrize("frist", FRISTEN)
def test_plane_ankunft_und_abfahrt_stimmen_in_den_umstellungsnaechten(frist):
    q = demo.DemoQuellen(FakeUhr(START).jetzt)
    kont = standard_kontingente()["transitous"]
    von, nach = demo.demo_orte()
    f = frist.astimezone(UTC)
    vs = r(q.transitous.plane(None, von, nach, frist, True, kont, "https://example.invalid/repo", frist))
    spaet = vs[-1].abschnitte[-1].an_soll.astimezone(UTC)
    assert spaet <= f < spaet + timedelta(minutes=20)  # der nächste Rasterzug käme nach der Frist
    vs = r(q.transitous.plane(None, von, nach, frist, False, kont, "https://example.invalid/repo", frist))
    erst = vs[0].abschnitte[0].ab_soll.astimezone(UTC)
    assert f <= erst < f + timedelta(minutes=20)  # nicht vor `zeit`, und der Zug davor wäre zu früh
    a, b = q.transitous.plan_a_b(vs, frist, False)
    assert a is not None and b is not None


def test_demo_einstellungen_rechnen_den_start_ueber_utc():
    start = datetime(2027, 3, 28, 1, 40, tzinfo=BERLIN)  # +30 Min. = 03:10 MESZ (02:10 gibt es nicht)
    zeit = demo.demo_einstellungen(start)["feste_fahrten"][0]["zeit"]
    assert zeit == "03:27"  # erster Rasterzug ab 03:10 MESZ
    herbst = datetime(2027, 10, 31, 2, 40, tzinfo=BERLIN)  # erste 02:40 (MESZ) + 30 Min. = 02:10 MEZ
    assert demo.demo_einstellungen(herbst)["feste_fahrten"][0]["zeit"] == "02:27"


def test_demo_orte_und_ziele_heissen_musterhausen():  # M6, Regel 8
    assert all(o.name.startswith("Musterhausen") for o in demo.demo_orte())
    assert all(a.ziel.startswith("Musterhausen") for a in demo._tafel(START))


# --- Drehbuch: die Demo zeigt alle Ansichten ohne Alexa (I2, Ruling A3.1-R3) --------------------------------------
class Spion(demo.DrehbuchKern):
    """Zählt Aufrufe der V6-Methoden, die das Drehbuch nutzen darf."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.aufrufe = []

    async def zeige_abfahrten(self, filter, jetzt):
        self.aufrufe.append("zeige_abfahrten")
        return await super().zeige_abfahrten(filter, jetzt)

    def starte_route(self, jetzt):
        self.aufrufe.append("starte_route")
        return super().starte_route(jetzt)


def _drehbuch_kern(tmp_path, klasse=Spion):
    e = demo.demo_einstellungen(START)
    e["feste_fahrten"] = []  # keine Warnung, die die Ansichten verdeckt
    ein.speichere(tmp_path / "einstellungen.json", e)
    ein.speichere_geheimnisse(tmp_path / "geheimnisse.json", dict(demo.DEMO_GEHEIMNISSE))
    uhr = FakeUhr(START)
    kern = klasse.laden(tmp_path, demo.DemoQuellen(uhr.jetzt), ausgaenge.Attrappe(), True, sitzung=FakeSitzung(),
                        einstellungen_url=lambda: "http://192.0.2.7:8081/einstellungen")
    return kern, uhr


def test_drehbuch_zeigt_in_einem_umlauf_jede_ansicht_ohne_route_zu_starten(tmp_path):
    kern, uhr = _drehbuch_kern(tmp_path)
    gesehen, routen = set(), []

    async def ablauf():
        for _ in range(7 * 40):  # 7 Stationen zu je 20 Min., alle 30 s ein Takt
            jetzt = uhr.jetzt()
            await kern.takt(jetzt)
            a = kern._ansicht(jetzt)
            gesehen.add(a)
            if a is Ansicht.ROUTE:
                routen.append(kern.anzeige_daten(jetzt)["route"])
            uhr.vor(sekunden=30)

    r(ablauf())
    assert {Ansicht.DASHBOARD, Ansicht.ABFAHRTEN, Ansicht.ROUTE, Ansicht.AUSWAHL, Ansicht.EINSTELLUNGEN_QR} <= gesehen
    assert routen and all(x["plan_a"] and x["plan_b"] for x in routen)  # Plan A und B
    assert "starte_route" not in kern.aufrufe and kern.fahrten == []
    assert kern.aufrufe.count("zeige_abfahrten") == 1  # einmal je Station, nicht je Takt


def test_drehbuch_laeuft_beim_selben_zeitpunkt_und_nach_uhrspruengen_nicht_doppelt(tmp_path):
    kern, uhr = _drehbuch_kern(tmp_path)

    async def ablauf():
        await kern.takt(uhr.jetzt())  # Station 1 (DASHBOARD), Start der Zählung
        uhr.vor(minuten=20)
        await kern.takt(uhr.jetzt())  # Station 2: ABFAHRTEN
        await kern.takt(uhr.jetzt())  # selber Zeitpunkt: nichts Neues
        uhr.vor(sekunden=30)
        await kern.takt(uhr.jetzt())  # selbe Station
        n = kern.aufrufe.count("zeige_abfahrten")
        uhr.vor(minuten=-5)  # Uhr springt zurück, in die Station davor: kein Rückfall in ABFAHRTEN
        await kern.takt(uhr.jetzt())
        uhr.vor(minuten=5)  # und wieder vor: ABFAHRTEN wird neu gezeigt, einmal
        await kern.takt(uhr.jetzt())
        return n

    n = r(ablauf())
    assert n == 1
    assert kern.aufrufe.count("zeige_abfahrten") == 2


def test_drehbuch_rechnet_ueber_utc_in_der_umstellungsnacht(tmp_path):
    kern, uhr = _drehbuch_kern(tmp_path)
    uhr = FakeUhr(datetime(2027, 3, 28, 1, 50, tzinfo=BERLIN))

    async def ablauf():
        await kern.takt(uhr.jetzt())  # Station 1 um 01:50
        uhr.vor(minuten=20)  # 20 Min. später = 03:10 MESZ (nicht 02:10)
        await kern.takt(uhr.jetzt())
        return kern.aufrufe.count("zeige_abfahrten")

    assert r(ablauf()) == 1  # genau eine Station weiter


def test_demo_kern_ohne_drehbuch_bleibt_unveraendert(tmp_path):
    demo.bereite_datenordner(tmp_path, START)
    kern = demo.DemoKern.laden(tmp_path, demo.DemoQuellen(FakeUhr(START).jetzt), ausgaenge.Attrappe(), True,
                               sitzung=FakeSitzung())
    assert not isinstance(kern, demo.DrehbuchKern)


@pytest.mark.parametrize("argv, erwartet", [(["--demo", "--port", "8099"], 8099), (["--demo"], 8081)])
def test_demo_port_steht_in_den_demo_einstellungen(monkeypatch, argv, erwartet):
    echt, gesehen = haupt.starte, []

    async def spion(*a, **kw):  # öffnet in Wahrheit Port 0, damit der Test nie einen festen Port belegt
        return await echt(*a, **{**kw, "port": 0})

    async def bereit(lauf, stop):
        gesehen.append(lauf.kern.einstellungen["port"])
        stop.set()

    monkeypatch.setattr(haupt, "starte", spion)
    r(haupt.betrieb(haupt.baue_parser().parse_args(argv), host="127.0.0.1", bei_bereit=bereit))
    assert gesehen == [erwartet]


def test_port_ohne_demo_wird_mit_exit_2_abgelehnt(capsys):
    with pytest.raises(SystemExit) as x:
        haupt.main(["--port", "8099"])
    assert x.value.code == 2
    assert "--port gibt es nur mit --demo" in capsys.readouterr().err


# --- PX3: Pixoo --------------------------------------------------------------------------------------------------
def test_demo_schreibt_pixoo_vorschau_in_den_tempordner(caplog):
    args = haupt.baue_parser().parse_args(["--demo", "--start", "2027-03-01T07:00:00+01:00", "--tempo", "1"])
    gesehen = {}

    async def bereit(lauf, stop):
        ziel = lauf.kern.zustand_pfad.parent / "pixoo.png"
        await warte(ziel.exists)
        gesehen.update(kopf=ziel.read_bytes()[:4], pfad=str(ziel), art=type(lauf.kern.pixoo))
        stop.set()

    with caplog.at_level("INFO"):
        r(haupt.betrieb(args, host="127.0.0.1", port=0, bei_bereit=bereit))
    assert gesehen["art"] is pixoo.PixooAttrappe and gesehen["kopf"] == b"\x89PNG"
    assert f"Pixoo-Vorschau: {gesehen['pfad']}" in caplog.text


def test_echter_betrieb_uebergibt_den_echten_pixoo(tmp_path, ohne_echte_ausgaenge):
    args = haupt.baue_parser().parse_args(["--datenordner", str(tmp_path / "daten")])
    gesehen = {}

    async def bereit(lauf, stop):
        gesehen["art"] = type(lauf.kern.pixoo)
        stop.set()

    r(haupt.betrieb(args, host="127.0.0.1", port=0, bei_bereit=bereit))
    assert gesehen["art"] is pixoo.Pixoo


def test_eb5_demo_wetter_ohne_netz_und_pixoo_ohne_demo_zusatz(tmp_path):
    demo.bereite_datenordner(tmp_path, START)
    q = demo.DemoQuellen(FakeUhr(START).jetzt)
    kern = demo.DemoKern.laden(tmp_path, q, ausgaenge.Attrappe(), True, sitzung=FakeSitzung())
    r(kern.takt(START))
    d = kern.anzeige_daten(START)
    assert q.aufrufe["wetter"] == 1 and d["wetter"]["temp"] is not None and d["hinweis"].startswith("Demo")
    assert kern.pixoo_daten(START)["hinweis"] is None
    kern.geheimnisse_defekt = True  # ein echter Hinweis bleibt auch auf dem Pixoo
    assert "beschädigt" in kern.pixoo_daten(START)["hinweis"] and "Demo" not in kern.pixoo_daten(START)["hinweis"]


def test_eb5_demo_zusatz_zaehlt_nicht_als_belegte_dritte_zeile(tmp_path):
    demo.bereite_datenordner(tmp_path, START)
    kern = demo.DemoKern.laden(tmp_path, demo.DemoQuellen(FakeUhr(START).jetzt), ausgaenge.Attrappe(), True,
                               sitzung=FakeSitzung())

    def abfahrt(minuten, status):
        t = START + timedelta(minutes=minuten)
        return Abfahrt("S9", "Testdorf", "zug", t, t, status, "1", f"syn-{minuten}")
    kern.ab_cache["openboards"] = ([abfahrt(1, Status.AUSFALL), abfahrt(2, Status.AUSFALL),
                                    abfahrt(25, Status.PUENKTLICH)], START)
    kern.abfahrten_offen = True
    assert kern.pixoo_daten(START)["abfahrten"]["los"] == {"min": 20, "prognose": True}
