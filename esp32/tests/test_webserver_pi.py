"""Die Tests der Einstellungsseite und des Servers vom Pi, gegen die übersetzte Fassung mit geraet/webserver.py."""
import asyncio
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import BaseTestServer

import uebersetzt
from uebersetzt import webserver

# Der Chip nimmt nur IPv4 an (gebunden an 0.0.0.0); Tests, die solche Gegenstellen vortäuschen, bekommen das Gegenstück
IPV4 = {"::1": "127.0.0.1", "::ffff:127.0.0.1": "127.0.0.1", "::ffff:192.168.1.5": "192.168.1.5", "fd12::1": "10.0.0.7"}
# Nicht übernommen, mit Grund
AUSNAHMEN = {
    "test_passwort_hash_scrypt_parameter": "PBKDF2 statt scrypt: test_passwort.py",
    "test_ist_heimnetz_erlaubt": "enthält IPv6, das der Chip ablehnt: test_heimnetz",
    "test_passwort_setzen_ueber_heimnetz_ip_oder_local": "enthält IPv6: test_passwort_setzen_host",
    "test_nur_lokal": "enthält IPv6: test_heimnetz",
    "test_programmstart_prueft_die_echte_sitzung": "startet __main__ vom Pi; für geraet/main.py steht er in test_start.py",
}


class Server(BaseTestServer):
    """Statt aiohttp antwortet der Webserver des ESP32, auf einem echten Anschluss."""

    def __init__(self, app):
        super().__init__(scheme="http")
        self.app, self.skip_url_asserts = app, True

    async def _make_runner(self, **k):
        raise NotImplementedError

    async def start_server(self, **k):
        self.server = await asyncio.start_server(self.app.bediene, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        from yarl import URL
        self._root = URL(f"http://{self.host}:{self.port}")

    async def close(self):
        self.server.close()


class Anwendung(webserver.Application):
    def __init__(self, middlewares=()):
        super().__init__()
        self.middlewares = list(middlewares)  # die Tests hängen hier nur die vorgetäuschte Gegenstelle ein


def _anpassen(modul, standard_ip):
    modul.web = SimpleNamespace(**{n: getattr(webserver, n) for n in dir(webserver)})
    modul.web.Application = Anwendung
    modul.TestServer = Server
    modul.make_mocked_request = lambda methode, pfad, headers: webserver.Request(
        methode, pfad, webserver.netz._Kopfzeilen({n.lower(): w for n, w in headers.items()}))
    modul._standard_ip = standard_ip


def _lade(name, standard_ip):
    modul = uebersetzt.lade_test(name)
    _anpassen(modul, standard_ip)
    return modul


MODULE = [_lade("test_einstellungen_api", "192.168.1.5"), _lade("test_server", "127.0.0.1")]
for _modul in MODULE:
    for _name, _wert in list(vars(_modul).items()):
        if _name.startswith("test_") and _name not in AUSNAHMEN:
            assert _name not in globals()
            globals()[_name] = _wert
u, _ohne_rueckfall_hinweis = MODULE[0].u, MODULE[0]._ohne_rueckfall_hinweis


@pytest.fixture
def lade_fixture():
    return uebersetzt.lade_test("conftest").lade_fixture


@pytest.fixture(autouse=True)
def chip(monkeypatch, request):
    """Übersetzung statt Pi, und die Gegenstelle wie in den Tests vom Pi aus einer eigenen Kopfzeile."""
    standard = request.function.__globals__.get("_standard_ip", "127.0.0.1")

    def remote(self):
        ip = self.headers.get("X-Test-Remote", standard)
        return IPV4.get(ip, ip)
    monkeypatch.setattr(webserver.Request, "remote", property(remote, lambda self, wert: None), raising=False)
    monkeypatch.setattr(webserver, "Application", Anwendung)
    monkeypatch.setattr(uebersetzt._eigene["geraet.passwort"], "RUNDEN", 20)
    with uebersetzt.an_stelle_von_pi():
        yield


def test_wirklich_alle_uebernommen_und_uebersetzt():
    alle = {n for m in MODULE for n in vars(m) if n.startswith("test_")}
    assert len(alle) > 65 and set(AUSNAHMEN) <= alle and alle - set(AUSNAHMEN) <= set(globals())
    from wandanzeige import einstellungen_api, server
    assert einstellungen_api.web is server.web is webserver and "_h" in vars(einstellungen_api)
    assert einstellungen_api.hmac.new.__module__ == "hmac" and not hasattr(einstellungen_api.hmac, "digest")


def test_leere_oder_gekuerzte_signatur_gilt_nicht(u):  # noqa: F811
    """Der eigene Vergleich (ersatz/hmac.py) darf nicht nur so weit prüfen, wie die kürzere Seite reicht."""
    async def t(c):
        zufall, ablauf, sig = (await c.mit_passwort()).split(".")
        assert (await c.get("/api/einstellungen", sitzung=f"{zufall}.{ablauf}.{sig}"))[0] == 200
        for falsch in ("x.99999999999.", f"{zufall}.{ablauf}.", f"{zufall}.{ablauf}.{sig[:1]}", f"{zufall}.{ablauf}.{sig[:-1]}",
                       f"{zufall}.{ablauf}.{sig}0"):
            assert (await c.get("/api/einstellungen", sitzung=falsch))[:2] == (403, {"fehler": "Bitte anmelden."}), falsch
    u.lauf(t)


def test_salz_und_sitzung_sind_zufaellig(u):  # noqa: F811
    async def t(c):
        sitzungen, salze = [await c.mit_passwort()], [u.geheim()["passwort_salz"]]
        for _ in range(3):  # gleiches Passwort, gleiche Uhrzeit
            sitzungen.append(await c.anmelden())
            code = u.kern.einmal_code.neu(u.uhr.jetzt())
            assert (await c.post("/api/passwort-neu", {"code": code, "passwort": MODULE[0].PW}))[0] == 204
            salze.append(u.geheim()["passwort_salz"])
        zufall = [s.split(".")[0] for s in sitzungen]
        assert len(set(zufall)) == len(set(salze)) == 4 and {len(x) for x in zufall} == {64} and {len(x) for x in salze} == {32}
    u.lauf(t)


def test_heimnetz():
    from wandanzeige.einstellungen_api import ist_heimnetz
    from wandanzeige.server import nur_lokal
    for ip in ("192.168.1.5", "10.0.0.2", "172.16.0.1", "172.31.255.255", "127.0.0.1", "169.254.1.1"):
        assert ist_heimnetz(ip) and nur_lokal(ip) == (ip == "127.0.0.1"), ip
    for ip in ("::1", "fd12::1", "fe80::1", "::ffff:192.168.1.5", "172.15.0.1", "172.32.0.1", "192.169.0.1", "11.0.0.1", "", None):
        assert not ist_heimnetz(ip) and not nur_lokal(ip), ip


@pytest.mark.parametrize("host, status", [("192.168.1.20:80", 204), ("10.0.0.2", 204), ("wandanzeige.local", 204),
                                          ("WandAnzeige.LOCAL", 204), ("[fd12::5]", 403)])
def test_passwort_setzen_host(u, host, status):  # noqa: F811
    async def t(c):
        assert (await c.post("/api/passwort-setzen", {"passwort": MODULE[0].PW}, host=host))[0] == status
        assert bool(u.geheim()) == (status == 204)
    u.lauf(t)
