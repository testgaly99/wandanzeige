"""geraet/netz.py in CPython gegen lokale Server; dieselbe Datei läuft unverändert in MicroPython (tests/emulator)."""
import asyncio
import base64
import contextlib
import gc
import hashlib
import json
import re
import socket
import ssl
import struct
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest

import zertifikate
from geraet import netz

PIXOO_JSON = b'{\n\t"Command":\t"Draw/ResetHttpGifId",\n\t"DeviceId":\t1,\n\t"ReturnCode":\t0\n}'
PIXOO = (b'HTTP/1.1 200 OK\r\nServer: Libuhttpd/3.8.0\r\nContent-Type: application/json; charset=UTF-8\r\n'
         b'Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n'
         b'%X\r\n%s\r\n0\r\n\r\n' % (len(PIXOO_JSON), PIXOO_JSON))


def antwort(koerper=b"{}", status="200 OK", kopf=""):
    return ("HTTP/1.1 %s\r\n%sContent-Length: %d\r\n\r\n" % (status, kopf, len(koerper))).encode() + koerper


class Server:
    """Antwortet der Reihe nach mit `antworten`: bytes senden, None = Verbindung ohne Antwort schließen,
    ("dann zu", bytes) = senden und schließen, "schweigen" = nichts tun. Danach immer antwort()."""

    def __init__(self, *antworten, tls=None):
        self.antworten, self.tls = list(antworten), tls
        self.anfragen, self.verbindungen, self.offen, self.hoechstens, self.getrennt = [], 0, 0, 0, asyncio.Event()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._bediene, "127.0.0.1", 0, ssl=self.tls)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = "http://127.0.0.1:%d" % self.port
        return self

    async def __aexit__(self, *_):
        self.server.close()

    async def _bediene(self, r, w):
        self.verbindungen += 1
        self.offen += 1
        self.hoechstens = max(self.hoechstens, self.offen)
        try:
            while True:
                kopf = (await r.readuntil(b"\r\n\r\n")).decode()
                laenge = re.search(r"(?i)content-length: (\d+)", kopf)
                self.anfragen.append((kopf, await r.readexactly(int(laenge[1])) if laenge else b""))
                a = self.antworten.pop(0) if self.antworten else antwort()
                if a == "schweigen":
                    await r.read()
                    return
                if a is None:
                    return
                w.write(a[1] if isinstance(a, tuple) else a)
                await w.drain()
                if isinstance(a, tuple):
                    return
        except (asyncio.IncompleteReadError, OSError):
            pass
        finally:
            self.offen -= 1
            self.getrennt.set()
            w.close()


async def hole(sitzung, url, **k):
    async with sitzung.get(url, **k) as r:
        return r.status, await r.json(content_type=None)


def laufe(ablauf):
    async def haupt():
        async with netz.ClientSession() as sitzung:
            return await asyncio.wait_for(ablauf(sitzung), 20)
    return asyncio.run(haupt())


@pytest.fixture(autouse=True)
def frisch(monkeypatch):
    """Namen mit .test zeigen auf diesen Rechner; jeder Test beginnt mit leerem Namensspeicher."""
    echt = socket.getaddrinfo
    gefragt = []

    def getaddrinfo(name, port, *a, **k):
        if str(name).endswith(".test"):
            gefragt.append(name)
            name = "127.0.0.1"
        elif name != "127.0.0.1":
            raise AssertionError("Test fragt nach fremdem Namen")
        return echt(name, port, *a, **k)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(netz, "_namen", {})
    return gefragt


@pytest.fixture(scope="session")
def zerts(tmp_path_factory):
    if not zertifikate.openssl():
        pytest.skip("openssl fehlt: keine Test-Zertifikate möglich")
    return zertifikate.erzeuge(tmp_path_factory.mktemp("zerts"))


@pytest.fixture
def tls(zerts, monkeypatch):
    """tls("gut") -> Server-Kontext; netz vertraut nur der Test-CA."""
    monkeypatch.setattr(netz, "WURZELN", str(zerts / "ca.pem"))
    monkeypatch.setattr(netz, "_kontext", None)

    def kontext(fall):
        k = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        k.load_cert_chain(zerts / (fall + ".pem"))
        return k
    return kontext


# --- Verschlüsselung ---------------------------------------------------------------------------------
def test_gueltiges_zertifikat(tls):
    async def ablauf(s):
        async with Server(antwort(b'{"a": 1}'), tls=tls("gut")) as srv:
            return await hole(s, "https://gut.test:%d/x" % srv.port, headers={"Authorization": "geheim"}), srv.anfragen
    ergebnis, anfragen = laufe(ablauf)
    assert ergebnis == (200, {"a": 1})
    assert "Authorization: geheim\r\n" in anfragen[0][0] and anfragen[0][0].startswith("GET /x HTTP/1.1\r\n")


@pytest.mark.parametrize("fall", ["falsche_ca", "abgelaufen", "falscher_name"])
@pytest.mark.parametrize("art", ["get", "post", "ws_connect"])
def test_falsches_zertifikat_wird_abgelehnt(tls, fall, art):
    async def ablauf(s):
        async with Server(tls=tls(fall)) as srv:
            url = "%s://gut.test:%d/geheim" % ("wss" if art == "ws_connect" else "https", srv.port)
            with pytest.raises(netz.ClientError) as f:
                async with getattr(s, art)(url, headers={"Authorization": "geheim"}):
                    pass
            await asyncio.sleep(0.05)
            return str(f.value), srv.anfragen
    text, anfragen = laufe(ablauf)
    assert anfragen == []
    assert "gut" not in text and "geheim" not in text


def test_kontext_wird_nur_einmal_gebaut(tls):
    async def ablauf(s):
        async with Server(tls=tls("gut")) as srv:
            await hole(s, "https://gut.test:%d/" % srv.port)
            k = netz._kontext
            await hole(s, "https://zwei.test:%d/" % srv.port)
            assert k is netz._kontext and k.verify_mode == ssl.CERT_REQUIRED and k.check_hostname
    laufe(ablauf)


# --- Anfrage -----------------------------------------------------------------------------------------
def test_params_werden_kodiert():
    async def ablauf(s):
        async with Server() as srv:
            await hole(s, srv.url + "/p?a=1", params={"text": "Müll & Co=+%", "lat": 48.1, "n": 20})
            await hole(s, srv.url + "/kälte tag#rest")
            await hole(s, srv.url)
            return [k.split("\r\n")[0] for k, _ in srv.anfragen]
    assert laufe(ablauf) == ["GET /p?a=1&text=M%C3%BCll%20%26%20Co%3D%2B%25&lat=48.1&n=20 HTTP/1.1",
                             "GET /k%C3%A4lte%20tag HTTP/1.1", "GET / HTTP/1.1"]


def test_post_json_und_daten():
    async def ablauf(s):
        async with Server() as srv:
            for k in ({"json": {"a": "ä"}}, {"data": "für".encode()}, {"data": "für"}, {}):
                async with s.post(srv.url + "/", headers={"Title": "Zug für S9"}, **k) as r:
                    assert r.status == 200
            return srv.anfragen
    (k1, b1), (k2, b2), (k3, b3), (k4, b4) = laufe(ablauf)
    assert "Content-Type: application/json\r\n" in k1 and json.loads(b1) == {"a": "ä"}
    assert "Title: Zug für S9\r\n" in k1 and "User-Agent: wandanzeige\r\n" in k1
    assert "Content-Type: application/octet-stream\r\n" in k2 and b2 == b3 == "für".encode()
    assert "Content-Type: text/plain; charset=utf-8\r\n" in k3
    assert "Content-Length: 0\r\n" in k4 and b4 == b""


def test_eigene_kopfzeile_ersetzt_die_vorgabe():
    async def ablauf(s):
        async with Server() as srv:
            async with s.post(srv.url, headers={"user-agent": "x", "content-type": "a/b"}, json=1):
                pass
            return srv.anfragen[0][0].lower()
    kopf = laufe(ablauf)
    assert kopf.count("user-agent:") == 1 and kopf.count("content-type: a/b") == 1 == kopf.count("content-type:")


@pytest.mark.parametrize("kopf", [{"Title": "a\r\nX: 1"}, {"X\n": "1"}, {"A": "\x00"}])
def test_umbruch_in_kopfzeile_geht_nicht_raus(kopf):
    async def ablauf(s):
        async with Server() as srv:
            with pytest.raises((netz.ClientError, ValueError)):
                async with s.get(srv.url, headers=kopf):
                    pass
            return srv.verbindungen
    assert laufe(ablauf) == 0


@pytest.mark.parametrize("url", ["http://93.184.215.14/", "http://gut.test/", "ftp://127.0.0.1/", "gut.test/x", "https:///x",
                                 "https://a b/", "https://nutzer:wort@gut.test/", "https://gut.test:abc/", "ws://gut.test/",
                                 "http://10.0.0.1.example.com/", "http://134744072/", "http://0x08080808/", "http://0x7f.1/",
                                 "http://010.0.0.1/", "http://10.0.0.1./", "http://[::1]/", "https://[::1]/", "http://[::ffff:8.8.8.8]/",
                                 "http://93.184.215.14\\@10.0.0.1/", "http://10.0.0.1\\@93.184.215.14/", "http://10.0.0.1@93.184.215.14/",
                                 "HTTP://93.184.215.14/", "HTTP://GUT.TEST/"])
def test_unzulaessige_adresse(url, frisch):
    async def ablauf(s):
        with pytest.raises(netz.ClientError) as f:
            async with s.get(url):
                pass
        assert "gut" not in str(f.value) and "93" not in str(f.value)
    laufe(ablauf)
    assert frisch == []


def test_grossschreibung_in_der_adresse(tls):
    async def ablauf(s):
        async with Server(tls=tls("gut")) as srv:
            await hole(s, "HTTPS://GUT.Test:%d/Pfad" % srv.port)
            await hole(s, "https://gut.test:%d/Pfad" % srv.port)
            return srv.verbindungen, srv.anfragen[0][0].split("\r\n")[:2], srv.port
    verbindungen, kopf, port = laufe(ablauf)
    assert (verbindungen, kopf) == (1, ["GET /Pfad HTTP/1.1", "Host: gut.test:%d" % port])


# --- Antwort -----------------------------------------------------------------------------------------
def test_antwort_wie_vom_pixoo():
    async def ablauf(s):
        async with Server(PIXOO, PIXOO) as srv:
            for _ in range(2):
                async with s.post(srv.url + "/divoom_api", json={"Command": "Draw/ResetHttpGifId"},
                                  allow_redirects=False, timeout=netz.ClientTimeout(total=3)) as r:
                    assert r.headers.get("content-TYPE") == "application/json; charset=UTF-8"
                    assert await r.json(content_type=None) == {"Command": "Draw/ResetHttpGifId", "DeviceId": 1, "ReturnCode": 0}
            return srv.verbindungen
    assert laufe(ablauf) == 2  # Connection: close


def test_zerstueckelt_mit_zusatz_und_wiederverwendung():
    async def ablauf(s):
        kopf = b"HTTP/1.1 200 OK\r\ntransfer-encoding: Chunked\r\n\r\n"
        async with Server(b"HTTP/1.1 100 Continue\r\n\r\n" + kopf + b"3;x=y\r\n[1,\r\nA\r\n        2]\r\n0\r\n\r\n") as srv:
            assert await hole(s, srv.url) == (200, [1, 2])
            assert await hole(s, srv.url) == (200, {})
            return srv.verbindungen
    assert laufe(ablauf) == 1


@pytest.mark.parametrize("roh, erwartet", [
    (b"HTTP/1.0 200 OK\r\n\r\n[1]", [1]),
    (b"HTTP/1.1 200 OK\r\nX: \xff\r\n\r\n[1]", [1])])
def test_ende_durch_schliessen(roh, erwartet):
    async def ablauf(s):
        async with Server(("zu", roh)) as srv:
            return await hole(s, srv.url)
    assert laufe(ablauf) == (200, erwartet)


@pytest.mark.parametrize("status", ["204 No Content", "304 Not Modified"])
def test_ohne_koerper(status):
    async def ablauf(s):
        async with Server(("HTTP/1.1 %s\r\nContent-Length: 5\r\n\r\n" % status).encode()) as srv:
            async with s.get(srv.url) as r:
                assert [t async for t in r.content.iter_chunked(10)] == []
            await hole(s, srv.url)
            return srv.verbindungen
    assert laufe(ablauf) == 1


@pytest.mark.parametrize("roh", [
    b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n[1]",
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\n[1]",
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\n[1]\r\n",
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n-3\r\n[1]\r\n0\r\n\r\n",
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n[1]\r\n0\r\n\r\n",
    b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nContent-Length: 4\r\n\r\n[1]",
    b"HTTP/1.1 200 OK\r\nContent-Length: -1\r\n\r\n[1]",
    b"HTTP/1.1 200 O", b"Unsinn\r\n\r\n", b"HTTP/1.1 abc\r\n\r\n", b"HTTP/1.1 101 X\r\n\r\n", b""])
def test_abgebrochene_oder_kaputte_antwort(roh):
    async def ablauf(s):
        async with Server(("zu", roh)) as srv:
            with pytest.raises(netz.ClientError):
                await hole(s, srv.url)
            assert await hole(s, srv.url) == (200, {})  # danach geht es ohne Neustart weiter
    laufe(ablauf)


def test_kaputtes_json_ist_valueerror():
    async def ablauf(s):
        async with Server(antwort(b"{kaputt"), antwort(b"")) as srv:
            for _ in range(2):
                with pytest.raises(ValueError):
                    await hole(s, srv.url)
            return srv.verbindungen
    assert laufe(ablauf) == 1


def test_groessen_grenzen():
    gross = b"[" + b"1," * (1024 * 1024) + b"1]"
    ohne_laenge = b"HTTP/1.1 200 OK\r\n\r\n" + gross

    async def ablauf(s):
        async with Server(antwort(gross), ("zu", ohne_laenge), antwort(gross),
                          b"HTTP/1.1 200 OK\r\nX: " + b"a" * 17000 + b"\r\nContent-Length: 0\r\n\r\n",
                          b"HTTP/1.1 200 OK\r\nX: " + b"a" * 15000 + b"\r\nContent-Length: 2\r\n\r\n[]") as srv:
            for _ in range(2):
                with pytest.raises(netz.ClientError):
                    await hole(s, srv.url)
            async with s.get(srv.url) as r:
                teile = [t async for t in r.content.iter_chunked(65536)]
            with pytest.raises(netz.ClientError):
                await hole(s, srv.url)
            assert await hole(s, srv.url) == (200, [])
            return teile
    teile = laufe(ablauf)
    assert b"".join(teile) == gross and max(map(len, teile)) <= 65536


def test_raise_for_status():
    async def ablauf(s):
        async with Server(antwort(status="404 Weg")) as srv:
            async with s.get(srv.url) as r:
                with pytest.raises(netz.ClientError, match="^HTTP 404$"):
                    r.raise_for_status()
            async with s.get(srv.url) as r:
                r.raise_for_status()
    laufe(ablauf)


# --- Zeitgrenze und Abbruch --------------------------------------------------------------------------
@pytest.mark.parametrize("erste", ["schweigen", b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n[1"])
@pytest.mark.parametrize("von_aussen", [False, True])
def test_zeitueberschreitung_schliesst_den_socket(erste, von_aussen):
    async def ablauf(s):
        async with Server(erste) as srv:
            with pytest.raises(asyncio.TimeoutError):
                if von_aussen:
                    await asyncio.wait_for(hole(s, srv.url), 0.2)
                else:
                    await hole(s, srv.url, timeout=netz.ClientTimeout(total=0.2))
            await asyncio.wait_for(srv.getrennt.wait(), 2)
            assert await hole(s, srv.url) == (200, {})
            assert srv.offen == 1
    laufe(ablauf)


def test_zeitgrenze_gilt_fuer_den_ganzen_abruf():
    async def ablauf(s):
        async def tropfen(r, w):
            w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
            with contextlib.suppress(OSError):
                while True:
                    w.write(b"1")
                    await w.drain()
                    await asyncio.sleep(0.05)
        async with await asyncio.start_server(tropfen, "127.0.0.1", 0) as srv:
            url = "http://127.0.0.1:%d" % srv.sockets[0].getsockname()[1]
            with pytest.raises(asyncio.TimeoutError):
                async with s.get(url, timeout=0.3) as r:
                    async for _ in r.content.iter_chunked(10):
                        pass
    laufe(ablauf)


def test_niemand_da():
    async def ablauf(s):
        async with Server() as srv:
            pass
        with pytest.raises(netz.ClientError) as f:
            await hole(s, srv.url)
        assert "127" not in str(f.value) and str(srv.port) not in str(f.value)
        assert f.value.__cause__ is None and f.value.__context__ is None  # dort stünde die Adresse
    laufe(ablauf)


# --- Wiederverwendung --------------------------------------------------------------------------------
def test_eine_verbindung_je_ziel():
    async def ablauf(s):
        async with Server() as srv:
            await asyncio.gather(*[hole(s, srv.url + "/%d" % i) for i in range(6)])
            return srv.verbindungen, len(srv.anfragen)
    assert laufe(ablauf) == (1, 6)


def test_hoechstens_drei_die_aelteste_fliegt(tls):
    async def ablauf(s):
        async with Server(tls=tls("gut")) as srv:
            url = "https://%%s.test:%d/" % srv.port
            for name in ("gut", "zwei", "drei", "gut", "vier"):  # „zwei“ ist am längsten ungenutzt
                await hole(s, url % name)
            assert srv.verbindungen == 4 and srv.hoechstens <= 4
            await asyncio.sleep(0.05)
            assert srv.offen == 3
            await hole(s, url % "gut")
            await hole(s, url % "drei")
            assert srv.verbindungen == 4
            await hole(s, url % "zwei")
            assert srv.verbindungen == 5
            await asyncio.gather(*[hole(s, url % n) for n in ("gut", "zwei", "drei", "vier") * 3])
            await asyncio.sleep(0.05)
            assert srv.offen == 3 == len(s._leitungen)
    laufe(ablauf)


def test_http_zaehlt_nicht_zu_den_dreien(tls):
    """Der Pixoo (http) wartet nie auf laufende Abrufe und kostet keinen davon die offene Verbindung."""
    async def ablauf(s):
        async with Server("schweigen", "schweigen", "schweigen", tls=tls("gut")) as srv, Server() as pixoo:
            haenger = [asyncio.create_task(hole(s, "https://%s.test:%d/" % (n, srv.port))) for n in ("gut", "zwei", "drei")]
            while len(srv.anfragen) < 3:
                await asyncio.sleep(0.01)
            await asyncio.gather(*[hole(s, pixoo.url, timeout=2) for _ in range(5)])
            assert (pixoo.verbindungen, srv.offen) == (1, 3)
            with pytest.raises(asyncio.TimeoutError):  # ein viertes https-Ziel wartet weiter
                await hole(s, "https://vier.test:%d/" % srv.port, timeout=0.2)
            for h in haenger:
                h.cancel()
            await asyncio.gather(*haenger, return_exceptions=True)
            for n in ("gut", "zwei", "drei"):
                await hole(s, "https://%s.test:%d/" % (n, srv.port))
            await hole(s, pixoo.url)
            await asyncio.sleep(0.05)
            assert srv.offen == 3 and pixoo.verbindungen == 1
    laufe(ablauf)


@pytest.mark.parametrize("methode", ["get", "post"])
def test_vom_server_geschlossene_ruhende_verbindung(methode):
    async def ablauf(s):
        async with Server(("zu", antwort())) as srv:
            for _ in range(2):
                async with getattr(s, methode)(srv.url) as r:
                    await r.json()
                await asyncio.sleep(0.05)
            return srv.verbindungen, len(srv.anfragen)
    assert laufe(ablauf) == (2, 2)


def test_get_wird_genau_einmal_wiederholt():
    async def ablauf(s):
        async with Server(antwort(), None, antwort(b"[7]"), None, None) as srv:
            await hole(s, srv.url)
            assert await hole(s, srv.url) == (200, [7])
            assert len(srv.anfragen) == 3
            with pytest.raises(netz.ClientError):
                await hole(s, srv.url)
            return len(srv.anfragen)
    assert laufe(ablauf) == 5


def test_neue_verbindung_wird_nicht_wiederholt():
    async def ablauf(s):
        async with Server(None) as srv:
            with pytest.raises(netz.ClientError):
                await hole(s, srv.url)
            return len(srv.anfragen)
    assert laufe(ablauf) == 1


def test_post_geht_nie_doppelt_raus():
    async def ablauf(s):
        async with Server(antwort(), None) as srv:
            async with s.post(srv.url, data=b"1") as r:
                await r.json()
            with pytest.raises(netz.ClientError):
                async with s.post(srv.url, data=b"2"):
                    pass
            return [b for _, b in srv.anfragen]
    assert laufe(ablauf) == [b"1", b"2"]


def test_lange_ruhende_verbindung_wird_nicht_mehr_benutzt(monkeypatch):
    async def ablauf(s):
        async with Server() as srv:
            await hole(s, srv.url)
            monkeypatch.setattr(netz, "RUHE_MS", 0)
            await asyncio.sleep(0.02)
            await hole(s, srv.url)
            return srv.verbindungen
    assert laufe(ablauf) == 2


def test_schliessen_der_sitzung():
    async def ablauf(s):
        async with Server() as srv:
            await hole(s, srv.url)
            await s.close()
            await asyncio.wait_for(srv.getrennt.wait(), 2)
    laufe(ablauf)


def test_schliessen_waehrend_eines_abrufs():
    """Der laufende GET darf das Schließen nicht für einen Abriss halten und neu verbinden."""
    async def ablauf(s):
        async with Server(antwort(), "schweigen") as srv:
            await hole(s, srv.url)
            a = asyncio.create_task(hole(s, srv.url))
            while len(srv.anfragen) < 2:
                await asyncio.sleep(0.01)
            await s.close()
            with pytest.raises(netz.ClientError):
                await a
            await asyncio.sleep(0.05)
            return srv.verbindungen, srv.offen
    assert laufe(ablauf) == (1, 0)


# --- Weiterleitung -----------------------------------------------------------------------------------
def test_weiterleitung_ohne_schluessel(tls):
    async def ablauf(s):
        async with Server(antwort(status="302 Dort", kopf="Location: /neu\r\n"),
                          antwort(status="301 Dort", kopf="Location: https://zwei.test:%d/ganz\r\n"), antwort(b"[3]"),
                          tls=tls("gut")) as srv:
            srv.antworten[1] = srv.antworten[1].replace(b"%d", b"%d" % srv.port)
            r = await hole(s, "https://gut.test:%d/alt" % srv.port, params={"a": 1}, headers={"User-Agent": "x"})
            return r, [k.split(" ")[1] for k, _ in srv.anfragen]
    assert laufe(ablauf) == ((200, [3]), ["/alt?a=1", "/neu", "/ganz"])


@pytest.mark.parametrize("methode, k", [("get", {"headers": {"Authorization": "geheim"}}), ("get", {"headers": {"db-api-key": "geheim"}}),
                                        ("post", {}), ("post", {"data": b"x"})])
def test_keine_weiterleitung_mit_schluessel_oder_post(tls, methode, k):
    async def ablauf(s):
        async with Server(antwort(status="307 Dort", kopf="Location: /neu\r\n"), tls=tls("gut")) as srv:
            with pytest.raises(netz.ClientError):
                async with getattr(s, methode)("https://gut.test:%d/" % srv.port, **k):
                    pass
            return len(srv.anfragen)
    assert laufe(ablauf) == 1


@pytest.mark.parametrize("ziel", ["http://127.0.0.1/x", "https://"])
def test_weiterleitung_nur_verschluesselt_und_begrenzt(tls, ziel):
    async def ablauf(s):
        endlos = antwort(status="302 Dort", kopf="Location: %s\r\n" % (ziel if ziel != "https://" else "/x"))
        async with Server(*[endlos] * 20, tls=tls("gut")) as srv:
            with pytest.raises(netz.ClientError):
                await hole(s, "https://gut.test:%d/" % srv.port)
            return len(srv.anfragen)
    assert laufe(ablauf) == (1 if ziel != "https://" else 6)


def test_weiterleitung_abgeschaltet():
    async def ablauf(s):
        async with Server(antwort(status="302 Dort", kopf="Location: /neu\r\n")) as srv:
            async with s.post(srv.url, allow_redirects=False) as r:
                return r.status
    assert laufe(ablauf) == 302


# --- Namen und Uhr -----------------------------------------------------------------------------------
def test_name_wird_zehn_minuten_gemerkt(tls, frisch, monkeypatch):
    async def ablauf(s):
        async with Server(tls=tls("gut")) as srv:
            url = "https://gut.test:%d/" % srv.port
            for _ in range(2):
                await hole(s, url)
                await s.close()
            assert frisch == ["gut.test"]
            monkeypatch.setattr(netz, "NAMEN_MS", 0)
            await asyncio.sleep(0.02)
            await hole(s, url)
            assert frisch == ["gut.test"] * 2
    laufe(ablauf)


def test_ohne_namensdienst_gilt_die_alte_adresse_weiter(tls, monkeypatch):
    """Eine Abfrage bei toter Leitung hält den ESP32 über 10 s an: je Name höchstens einmal in 10 Minuten."""
    fragen = []

    def tot(name, port, *a, **k):
        fragen.append(name)
        raise OSError(-2, "gut.test unbekannt")

    async def ablauf(s):
        async with Server(tls=tls("gut")) as srv:
            url = "https://%%s.test:%d/" % srv.port
            await hole(s, url % "gut")
            _, seit = netz._namen["gut.test"]
            netz._namen["gut.test"] = "127.0.0.1", seit - netz.NAMEN_MS  # abgelaufen
            monkeypatch.setattr(socket, "getaddrinfo", tot)
            for _ in range(2):
                await s.close()
                assert await hole(s, url % "gut") == (200, {})
            assert fragen == ["gut.test"]
            for _ in range(2):  # auch ein Fehlschlag wird kurz gemerkt
                with pytest.raises(netz.ClientError) as f:
                    await hole(s, url % "zwei")
                assert "test" not in str(f.value)
            assert fragen == ["gut.test", "zwei.test"]
            monkeypatch.setattr(netz, "FEHLSCHLAG_MS", 0)
            await asyncio.sleep(0.02)
            with pytest.raises(netz.ClientError):
                await hole(s, url % "zwei")
            assert fragen == ["gut.test", "zwei.test", "zwei.test"]
    laufe(ablauf)


def test_ohne_netz_wird_nichts_gefragt(tls, frisch, monkeypatch):
    monkeypatch.setattr(netz, "netz_steht", lambda: False)
    tls("gut")

    async def ablauf(s):
        for art, url in (("get", "https://gut.test/"), ("ws_connect", "wss://gut.test/")):
            with pytest.raises(netz.ClientError):
                async with getattr(s, art)(url):
                    pass
    laufe(ablauf)
    assert frisch == []


def test_uhr_wird_gestellt_bis_es_klappt(monkeypatch):
    aufrufe, pausen, steht = [], [], [False, True, True, True]

    def settime():
        aufrufe.append(1)
        if len(aufrufe) < 3:
            raise OSError(116)

    async def sleep(s):
        pausen.append(s)
    zeit = types.SimpleNamespace(settime=settime, timeout=1)
    monkeypatch.setitem(sys.modules, "ntptime", zeit)
    monkeypatch.setattr(netz, "netz_steht", lambda: steht.pop(0))
    monkeypatch.setattr(netz.asyncio, "sleep", sleep)
    monkeypatch.setattr(netz, "_kontext", None)
    asyncio.run(netz.stelle_uhr())
    assert (len(aufrufe), pausen, zeit.timeout) == (3, [1, 2, 4], 2)
    assert netz._kontext is not None  # schon geladen: der erste Alexa-Befehl wartet nicht darauf


# --- WebSocket ---------------------------------------------------------------------------------------
def rahmen(opcode, daten=b"", fin=True, maske=False):
    n = len(daten)
    laenge = bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n) if n < 65536 else b"\x7f" + struct.pack(">Q", n)
    return bytes([opcode | 0x80 * fin, laenge[0] | 0x80 * maske]) + laenge[1:] + daten


class WsServer:
    """Handschlag von Hand; `gegen(r, w)` spielt danach den Server. lies(r) liest einen (maskierten) Rahmen."""

    def __init__(self, gegen, kopf=None):
        self.gegen, self.kopf, self.anfrage, self.masken = gegen, kopf, "", []

    async def __aenter__(self):
        self.fertig = asyncio.get_running_loop().create_future()

        async def bediene(r, w):
            self.anfrage = (await r.readuntil(b"\r\n\r\n")).decode()
            k = re.search("Sec-WebSocket-Key: (.*)\r\n", self.anfrage)[1]
            assert len(base64.b64decode(k)) == 16
            a = base64.b64encode(hashlib.sha1(k.encode() + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()).decode()
            w.write((self.kopf or "HTTP/1.1 101 Los\r\nupgrade: WebSocket\r\nconnection: Upgrade\r\nsec-websocket-accept: %s\r\n\r\n"
                     ).replace("%s", a).encode())
            try:
                self.fertig.set_result(await self.gegen(self, r, w))
            except Exception as e:
                self.fertig.set_exception(e)
            w.close()
        self.server = await asyncio.start_server(bediene, "127.0.0.1", 0)
        self.url = "ws://127.0.0.1:%d/pi" % self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_):
        self.server.close()

    async def lies(self, r):
        a, b = await r.readexactly(2)
        assert a & 0x80 and b & 0x80  # der Client maskiert immer
        n = b & 127
        if n > 125:
            n = int.from_bytes(await r.readexactly(2 if n == 126 else 8), "big")
        m = await r.readexactly(4)
        self.masken.append(m)
        return a & 15, bytes(x ^ m[i % 4] for i, x in enumerate(await r.readexactly(n)))


def ws_lauf(gegen, client, kopf=None):
    async def ablauf(s):
        async with WsServer(gegen, kopf) as srv:
            async with s.ws_connect(srv.url, headers={"Authorization": "Bearer x"}) as ws:
                ergebnis = await client(ws)
            return ergebnis, await srv.fertig, srv
    return laufe(ablauf)


async def alle(ws):
    return [(n.type, n.data) async for n in ws]


def test_ws_nachrichten_zerteilt_mit_ping_dazwischen():
    async def gegen(srv, r, w):
        w.write(rahmen(1, "ä".encode()[:1], fin=False) + rahmen(9, b"da?") + rahmen(0, "ä".encode()[1:], fin=False) + rahmen(0, b"!"))
        w.write(rahmen(2, b"\0\1") + rahmen(10, b"x") + rahmen(1, b"y" * 200) + rahmen(1, b"z" * 65536) + rahmen(8, b"\x03\xe9"))
        return [await srv.lies(r), await srv.lies(r), await r.read()]
    nachrichten, gesendet, srv = ws_lauf(gegen, alle)
    assert nachrichten == [(netz.WSMsgType.TEXT, "ä!"), (netz.WSMsgType.BINARY, b"\0\1"), (1, "y" * 200), (1, "z" * 65536)]
    assert gesendet == [(10, b"da?"), (8, b"\x03\xe9"), b""]
    assert "Authorization: Bearer x\r\n" in srv.anfrage and "Sec-WebSocket-Version: 13\r\n" in srv.anfrage


def test_ws_senden_maskiert_mit_zufall():
    async def gegen(srv, r, w):
        return [await srv.lies(r) for _ in range(5)]

    async def client(ws):
        await asyncio.gather(ws.send_str("ping"), ws.send_json({"a": "ä"}), ws.send_str("x" * 300), ws.send_str("y" * 70000))
    _, gesendet, srv = ws_lauf(gegen, client)
    assert gesendet[0] == (1, b"ping") and json.loads(gesendet[1][1]) == {"a": "ä"}
    assert gesendet[2:] == [(1, b"x" * 300), (1, b"y" * 70000), (8, b"\x03\xe8")]
    assert len(set(srv.masken)) == 5


@pytest.mark.parametrize("roh", [
    rahmen(1, b"x" * 65537), rahmen(1, b"x" * 40000, fin=False) + rahmen(0, b"x" * 40000), b"\x81\x7f" + b"\xff" * 8,
    rahmen(0, b"x"), rahmen(1, b"x", fin=False) + rahmen(1, b"y"), rahmen(3), rahmen(9, b"x" * 126), rahmen(9, fin=False),
    b"\xc1\x00", rahmen(1, b"abcd", maske=True), rahmen(1, b"\xff"), b"\x81\x05ab"])
def test_ws_unzulaessiges_beendet_die_verbindung(roh):
    async def gegen(srv, r, w):
        w.write(roh)
        w.write_eof()
        with contextlib.suppress(OSError):
            await asyncio.wait_for(r.read(), 5)  # der Client trennt

    async def client(ws):
        with pytest.raises(netz.ClientError):
            await alle(ws)
        with pytest.raises(netz.ClientError):
            await ws.send_str("zu spät")
    ws_lauf(gegen, client)


def test_ws_zweiter_sender_nach_abriss():
    async def gegen(srv, r, w):
        return await r.read()

    async def client(ws):
        async def haengt(daten):
            await asyncio.sleep(0.05)
            raise OSError(104)
        ws._v.w.drain = lambda: haengt(None)
        return await asyncio.gather(ws.send_str("a"), ws.send_str("b"), return_exceptions=True)
    assert [type(e) for e in ws_lauf(gegen, client)[0]] == [netz.ClientError] * 2


def test_ws_zeitueberschreitung_beim_pong_ist_clienterror(monkeypatch):
    class Zeit(Exception):  # wie in MicroPython: TimeoutError ist kein OSError
        pass

    async def gegen(srv, r, w):
        w.write(rahmen(9, b"x"))
        return await r.read()

    async def client(ws):
        async def rahmen_(art, daten):
            raise Zeit
        monkeypatch.setattr(netz.asyncio, "TimeoutError", Zeit)
        monkeypatch.setattr(ws, "_rahmen", rahmen_)
        with pytest.raises(netz.ClientError):
            await alle(ws)
    ws_lauf(gegen, client)


def test_ws_close_beendet_den_wartenden_leser():
    async def gegen(srv, r, w):
        return [await srv.lies(r), await r.read()]

    async def client(ws):
        leser = asyncio.create_task(alle(ws))
        await asyncio.sleep(0.05)
        await ws.close()
        return await asyncio.wait_for(leser, 2)
    assert ws_lauf(gegen, client)[:2] == ([], [(8, b"\x03\xe8"), b""])


@pytest.mark.parametrize("kopf, status", [
    ("HTTP/1.1 401 Nein\r\nContent-Length: 0\r\n\r\n", 401), ("HTTP/1.1 302 Dort\r\nLocation: /x\r\n\r\n", 302),
    ("HTTP/1.1 200 OK\r\n\r\n", 200)])
def test_ws_abgelehnt(kopf, status):
    async def ablauf(s):
        async with WsServer(lambda *_: asyncio.sleep(0), kopf) as srv:
            with pytest.raises(netz.WSServerHandshakeError) as f:
                async with s.ws_connect(srv.url):
                    pass
            return f.value.status, str(f.value)
    assert laufe(ablauf) == (status, "HTTP %d" % status)


@pytest.mark.parametrize("kopf", [
    "HTTP/1.1 101 Los\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: falsch\r\n\r\n",
    "HTTP/1.1 101 Los\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n",
    "HTTP/1.1 101 Los\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n"])
def test_ws_falscher_handschlag(kopf):
    async def ablauf(s):
        async with WsServer(lambda *_: asyncio.sleep(0), kopf) as srv:
            with pytest.raises(netz.ClientError):
                async with s.ws_connect(srv.url):
                    pass
    laufe(ablauf)


def test_nichts_bleibt_offen(recwarn):
    """Kein Test hier darf einen Socket ungeschlossen zurücklassen."""
    async def ablauf(s):
        async with Server("schweigen") as srv:
            with pytest.raises(asyncio.TimeoutError):
                await hole(s, srv.url, timeout=0.1)
        gc.collect()
        await asyncio.sleep(0.05)
    laufe(ablauf)
    gc.collect()
    assert [str(w.message) for w in recwarn if w.category is ResourceWarning] == []


# --- Stammzertifikate --------------------------------------------------------------------------------
AUSSTELLER = {  # verbreitete Aussteller; fehlt einer, scheitern Abrufe erst am Gerät
    "ISRG Root X1", "ISRG Root X2", "GTS Root R1", "GTS Root R2", "GTS Root R3", "GTS Root R4", "GlobalSign Root CA - R6",
    "DigiCert Global Root CA", "DigiCert Global Root G2", "DigiCert Global Root G3", "Amazon Root CA 1",
    "Starfield Services Root Certificate Authority - G2", "USERTrust RSA Certification Authority",
    "USERTrust ECC Certification Authority", "Sectigo Public Server Authentication Root R46",
    "Sectigo Public Server Authentication Root E46", "T-TeleSec GlobalRoot Class 2",
    "Telekom Security TLS RSA Root 2023", "SSL.com TLS ECC Root CA 2022", "SSL.com TLS RSA Root CA 2022"}


def test_wurzeln():
    with open(netz.WURZELN, encoding="ascii", newline="") as f:
        text = f.read()
    k = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    k.load_verify_locations(cadata=text)
    zerts = []
    for z in k.get_ca_certs():
        felder = dict(x[0] for x in z["subject"])
        bis = datetime.fromtimestamp(ssl.cert_time_to_seconds(z["notAfter"]), timezone.utc)
        name = felder.get("commonName", "GlobalSign")  # GlobalSign nennt die Fassung nur im anderen Feld
        zerts.append((felder["organizationalUnitName"] if name == "GlobalSign" else name, bis))
    assert len(zerts) == text.count("BEGIN CERTIFICATE") == 27 and "\r" not in text
    assert AUSSTELLER - {n for n, _ in zerts} == set()
    kommentare = re.findall(r"^# (.*), gueltig bis (\d{4}-\d\d-\d\d)\n-----BEGIN", text, re.M)
    assert sorted(kommentare) == sorted((n, b.date().isoformat()) for n, b in zerts)
    bald = [(n, b.date().isoformat()) for n, b in zerts if b < datetime.now(timezone.utc) + timedelta(days=730)]
    assert bald == [], "läuft in weniger als 2 Jahren ab: wurzeln.pem erneuern"
