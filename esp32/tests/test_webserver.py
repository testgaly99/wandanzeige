"""Was fremde Rechner an den Webserver schicken können: kaputt, zu groß, zu langsam, zu viele. Direkt über Sockets."""
import asyncio
import json
import logging
import time

import pytest

import uebersetzt
from uebersetzt import webserver

SCHUTZ = b"X-Frame-Options: DENY"


async def echo(a):
    return webserver.json_response({"pfad": a.path, "q": a.query, "host": a.host, "remote": a.remote, "cookies": a.cookies,
                                    "name": a.match_info.get("name"), "laenge": len(a._inhalt)})


async def kopf_kaputt(a):
    antwort = webserver.Response(200, "x")
    antwort.headers["X-Probe"] = a.query["wert"]
    return antwort


async def wirft(a):
    raise RuntimeError("GEHEIM")


class Umgebung:
    def __init__(self):
        self.tor = asyncio.Event()
        self.app = webserver.Application()

        async def schutz(anfrage, antwort):
            antwort.headers["X-Frame-Options"] = "DENY"
        self.app.on_response_prepare.append(schutz)

        async def wartet(a):
            await self.tor.wait()
            return webserver.Response(200, "fertig")
        w = webserver
        self.app.add_routes([w.get("/a", echo), w.post("/a", echo), w.post("/api/sicherung", echo), w.post("/g/{name}", echo),
                             w.get("/kopf", kopf_kaputt), w.get("/wirft", wirft), w.get("/wartet", wartet)])

    async def verbinde(self):
        return await asyncio.open_connection("127.0.0.1", self.port)

    async def schicke(self, *stuecke, pause=0.0):
        r, w = await self.verbinde()
        for s in stuecke:
            w.write(s)
            await w.drain()
            await asyncio.sleep(pause)
        aus = await asyncio.wait_for(r.read(), 10)
        w.close()
        return aus

    async def geht(self):
        antwort = await self.schicke(b"GET /a HTTP/1.1\r\nHost: x\r\n\r\n")
        assert antwort.startswith(b"HTTP/1.1 200 "), antwort


@pytest.fixture
def lauf(monkeypatch):
    monkeypatch.setattr(webserver, "NACHLESEN_MS", 200)

    def tu(test):
        async def haupt():
            u = Umgebung()
            server = await asyncio.start_server(u.app.bediene, "127.0.0.1", 0)
            u.port = server.sockets[0].getsockname()[1]
            await test(u)
            await u.geht()  # danach antwortet er noch, und kein Platz ist verloren
            for _ in range(200):
                if not u.app._offen:
                    break
                await asyncio.sleep(0.01)
            assert u.app._offen == 0
            server.close()
        with uebersetzt.an_stelle_von_pi():
            asyncio.run(haupt())
    return tu


def inhalt(antwort):
    return json.loads(antwort.split(b"\r\n\r\n", 1)[1])


GUT = b"POST /a?q=M%C3%BCll+%26&x HTTP/1.1\r\nhOsT: wandanzeige.local:80\r\nCookie: a=1; sitzung=x.y.z\r\nContent-LENGTH: 5\r\n\r\nhallo"


def test_zerstueckelte_anfrage(lauf):
    async def t(u):
        ganz = await u.schicke(GUT)
        assert inhalt(ganz) == {"pfad": "/a", "q": {"q": "Müll &", "x": ""}, "host": "wandanzeige.local:80", "remote": "127.0.0.1",
                                "cookies": {"a": "1", "sitzung": "x.y.z"}, "name": None, "laenge": 5}
        assert b"\r\nConnection: close\r\n" in ganz and SCHUTZ in ganz
        assert await u.schicke(*[GUT[i:i + 1] for i in range(len(GUT))]) == ganz
        assert await u.schicke(GUT[:len(GUT) - 5], b"hal", b"lo", pause=0.05) == ganz
    lauf(t)


H = b"Host: x\r\n"
FEHLERHAFT = {
    "langer Kopf": b"GET /a HTTP/1.1\r\n" + H + b"X: " + b"a" * 9000 + b"\r\n\r\n",
    "Kopf ohne Ende": b"GET /a HTTP/1.1\r\n" + H + b"X: " + b"a" * 20000,
    "51 Zeilen": b"GET /a HTTP/1.1\r\n" + H + b"X: 1\r\n" * 49 + b"\r\n",
    "falsche Länge": b"POST /a HTTP/1.1\r\n" + H + b"Content-Length: 5x\r\n\r\nhallo",
    "negative Länge": b"POST /a HTTP/1.1\r\n" + H + b"Content-Length: -5\r\n\r\nhallo",
    "Länge mit Plus": b"POST /a HTTP/1.1\r\n" + H + b"Content-Length: +5\r\n\r\nhallo",
    "leere Länge": b"POST /a HTTP/1.1\r\n" + H + b"Content-Length:\r\n\r\nhallo",
    "arabische Ziffern": b"POST /a HTTP/1.1\r\n" + H + "Content-Length: ٥\r\n\r\nhallo".encode(),
    "doppelte Länge": b"POST /a HTTP/1.1\r\n" + H + b"Content-Length: 5\r\nContent-Length: 5\r\n\r\nhallo",
    "Länge mit Komma": b"POST /a HTTP/1.1\r\n" + H + b"Content-Length: 5, 5\r\n\r\nhallo",
    "chunked": b"POST /a HTTP/1.1\r\n" + H + b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
    "chunked und Länge": b"POST /a HTTP/1.1\r\n" + H + b"Content-Length: 5\r\ntransfer-encoding: identity\r\n\r\nhallo",
    "doppelter Host": b"GET /a HTTP/1.1\r\n" + H + b"host: y\r\n\r\n",
    "kein Host": b"GET /a HTTP/1.1\r\nX: 1\r\n\r\n",
    "leerer Host": b"GET /a HTTP/1.1\r\nHost:\r\n\r\n",
    "Host mit Benutzer": b"GET /a HTTP/1.1\r\nHost: a@192.168.1.5\r\n\r\n",
    "Leerzeichen vor dem Doppelpunkt": b"GET /a HTTP/1.1\r\n" + H + b"Content-Length : 5\r\n\r\n",
    "Fortsetzungszeile": b"GET /a HTTP/1.1\r\n" + H + b"X: 1\r\n Origin: http://x\r\n\r\n",
    "nacktes LF": b"GET /a HTTP/1.1\r\n" + H + b"X: 1\nOrigin: http://x\r\n\r\n",
    "nacktes CR": b"GET /a HTTP/1.1\r\n" + H + b"X: 1\rOrigin: http://x\r\n\r\n",
    "Nullbyte": b"GET /a HTTP/1.1\r\n" + H + b"X: 1\0\r\n\r\n",
    "kein UTF-8": b"GET /a HTTP/1.1\r\n" + H + b"X: \xff\xfe\r\n\r\n",
    "volle Adresse": b"GET http://x/a HTTP/1.1\r\n" + H + b"\r\n",
    "falsche Fassung": b"GET /a HTTP/2.0\r\n" + H + b"\r\n",
    "keine Fassung": b"GET /a\r\n" + H + b"\r\n",
    "TLS": b"\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03\r\n\r\n",
    "falsches Prozent": b"GET /a?q=%zz HTTP/1.1\r\n" + H + b"\r\n",
    "halbes Prozent": b"GET /a?q=%4 HTTP/1.1\r\n" + H + b"\r\n",
    "Prozent kein UTF-8": b"GET /a?q=%ff HTTP/1.1\r\n" + H + b"\r\n",
}


@pytest.mark.parametrize("fall", FEHLERHAFT)
def test_fehlerhafte_anfrage_400(lauf, fall):
    async def t(u):
        antwort = await u.schicke(FEHLERHAFT[fall])
        assert antwort.startswith(b"HTTP/1.1 400 ") and SCHUTZ in antwort and b"pfad" not in antwort, antwort
        assert antwort.endswith("\r\n\r\nDie Anfrage ist fehlerhaft.".encode())
    lauf(t)


def test_groesse_des_inhalts(lauf):
    async def t(u):
        def post(pfad, n, echt=None):
            return b"POST %s HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % (pfad, n) + b"a" * (n if echt is None else echt)
        for pfad, grenze in ((b"/a", 64 * 1024), (b"/api/sicherung", 300 * 1024)):
            assert inhalt(await u.schicke(post(pfad, grenze)))["laenge"] == grenze
            t0 = time.time()
            antwort = await u.schicke(post(pfad, grenze + 1, 0))  # abgelehnt, bevor etwas davon kommt
            assert antwort.startswith(b"HTTP/1.1 413 ") and SCHUTZ in antwort and time.time() - t0 < 3
        assert (await u.schicke(post(b"/a", 999999999, 200000))).startswith(b"HTTP/1.1 413 ")
        assert (await u.schicke(post(b"/a", 9999999999, 0))).startswith(b"HTTP/1.1 400 ")
    lauf(t)


@pytest.mark.parametrize("pfad", ["/a/../kopf", "/%2e%2e/a", "/%61", "/..%2fa", "//a", "/a/", "/A", "/", "/g/", "/g/x/y", "/g/../a",
                                  "/einstellungen.js/..", "/a%00"])
def test_nur_genau_die_genannten_pfade(lauf, pfad):
    async def t(u):
        for methode in ("GET", "POST"):
            antwort = await u.schicke(f"{methode} {pfad} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            assert antwort.startswith(b"HTTP/1.1 404 ") and SCHUTZ in antwort, antwort
    lauf(t)


def test_name_im_pfad_und_falsche_methode(lauf):
    async def t(u):
        assert inhalt(await u.schicke(b"POST /g/ics_1 HTTP/1.1\r\nHost: x\r\n\r\n"))["name"] == "ics_1"
        for zeile in (b"GET /g/ics_1", b"DELETE /a", b"HEAD /a", b"OPTIONS /a", b"get /a"):
            assert (await u.schicke(zeile + b" HTTP/1.1\r\nHost: x\r\n\r\n")).startswith(b"HTTP/1.1 405 "), zeile
    lauf(t)


def test_gegenstelle_ist_nie_eine_angabe_aus_dem_kopf(lauf):
    async def t(u):
        antwort = await u.schicke(b"GET /a HTTP/1.1\r\nHost: x\r\nX-Forwarded-For: 8.8.8.8\r\nX-Real-IP: 8.8.8.8\r\n"
                                  b"Forwarded: for=8.8.8.8\r\nRemote: 8.8.8.8\r\n\r\n")
        assert inhalt(antwort)["remote"] == "127.0.0.1"
    lauf(t)


def test_tief_verschachteltes_json_ist_nur_ungueltig():
    """Ohne Anmeldung möglich: Es darf keine Zeile im Protokoll hinterlassen (dort ist nur Platz für 200)."""
    a = webserver.Request("POST", "/", webserver.netz._Kopfzeilen(), "", b"[" * 60000 + b"]" * 60000)
    with pytest.raises(ValueError):
        asyncio.run(a.json())


def test_fehler_im_handler_500_ohne_text(lauf, caplog):
    async def t(u):
        antwort = await u.schicke(b"GET /wirft HTTP/1.1\r\nHost: x\r\n\r\n")
        assert antwort.startswith(b"HTTP/1.1 500 ") and SCHUTZ in antwort and b"GEHEIM" not in antwort
    caplog.set_level(logging.DEBUG)
    lauf(t)
    assert "Anfrage: RuntimeError" in caplog.text and "GEHEIM" not in caplog.text


@pytest.mark.parametrize("wert", ["a%0d%0aSet-Cookie:%20b=1", "a%0ab", "a%0db", "a%00b"])
def test_zeilenumbruch_im_antwortkopf_500(lauf, wert):
    async def t(u):
        antwort = await u.schicke(f"GET /kopf?wert={wert} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        assert antwort.startswith(b"HTTP/1.1 500 ") and b"Set-Cookie" not in antwort and b"X-Probe" not in antwort
        assert b"X-Probe: ab" in await u.schicke(b"GET /kopf?wert=ab HTTP/1.1\r\nHost: x\r\n\r\n")
    lauf(t)


def test_verbindung_ohne_oder_mit_halber_anfrage_endet_nach_der_frist(lauf, monkeypatch):
    monkeypatch.setattr(webserver, "FRIST_S", 0.3)

    async def t(u):
        for anfang in (b"", b"GET /a HT", GUT[:len(GUT) - 1]):
            t0 = time.time()
            assert await u.schicke(anfang) == b"" and 0.2 < time.time() - t0 < 2, anfang
    lauf(t)


def test_abgebrochene_anfrage_und_wer_die_antwort_nicht_liest(lauf, monkeypatch, tmp_path):
    monkeypatch.setattr(webserver, "GESAMT_S", 0.5)
    (tmp_path / "gross.ttf").write_bytes(bytes(30_000_000))

    async def t(u):
        async def datei(a):
            return webserver.FileResponse(tmp_path / "gross.ttf")
        u.app.add_routes([webserver.get("/gross", datei)])
        for _ in range(8):  # mehr als Plätze: keiner geht verloren
            r, w = await u.verbinde()
            w.write(GUT[:40])
            w.transport.abort()
        await asyncio.sleep(0.1)
        r, w = await u.verbinde()
        w.write(b"GET /gross HTTP/1.1\r\nHost: x\r\n\r\n")
        await asyncio.sleep(0.2)
        assert u.app._offen == 1
        await asyncio.sleep(0.6)
        assert u.app._offen == 0
        w.transport.abort()
    lauf(t)


def test_zwanzig_verbindungen_zugleich(lauf):
    async def t(u):
        eins = [asyncio.create_task(u.schicke(b"GET /wartet HTTP/1.1\r\nHost: x\r\n\r\n")) for _ in range(20)]
        fertig, warten = await asyncio.wait(eins, timeout=2)
        assert len(fertig) == 16 and len(warten) == 4 and u.app._offen == 4
        for x in fertig:
            assert x.result().startswith(b"HTTP/1.1 503 ") and SCHUTZ in x.result()
        u.tor.set()
        for x in warten:
            assert (await x).endswith(b"fertig")
    lauf(t)


def test_datei_kommt_in_stuecken(lauf, monkeypatch, tmp_path):
    roh = bytes(range(256)) * 40 + b"ende"
    (tmp_path / "x.ttf").write_bytes(roh)
    (tmp_path / "leer.css").write_bytes(b"")
    stuecke = []
    echt = webserver.netz._Leitung.sende

    async def sende(self, d):
        stuecke.append(len(d))
        await echt(self, d)
    monkeypatch.setattr(webserver.netz._Leitung, "sende", sende)

    async def t(u):
        for name in ("x.ttf", "leer.css"):
            async def datei(a, name=name):
                return webserver.FileResponse(tmp_path / name, headers={"Cache-Control": "no-store"})
            u.app.add_routes([webserver.get("/" + name, datei)])
        kopf, _, daten = (await u.schicke(b"GET /x.ttf HTTP/1.1\r\nHost: x\r\n\r\n")).partition(b"\r\n\r\n")
        assert daten == roh and b"Content-Length: 10244" in kopf and b"font/ttf" in kopf and b"no-store" in kopf
        assert max(stuecke) <= 4096 and len(stuecke) == 4
        kopf, _, daten = (await u.schicke(b"GET /leer.css HTTP/1.1\r\nHost: x\r\n\r\n")).partition(b"\r\n\r\n")
        assert daten == b"" and b"Content-Length: 0" in kopf and b"text/css" in kopf
    lauf(t)


def test_halte_oeffnet_und_schliesst_den_anschluss():
    async def ablauf():
        u = Umgebung()
        frei = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        u.port = frei.sockets[0].getsockname()[1]
        frei.close()
        await frei.wait_closed()
        for _ in range(2):  # nach dem Ende ist der Anschluss wieder frei
            a = asyncio.create_task(webserver.halte(u.app, "127.0.0.1", u.port))
            await asyncio.sleep(0.05)
            await u.geht()
            assert not a.done()
            a.cancel()
            await asyncio.gather(a, return_exceptions=True)
            with pytest.raises(OSError):
                await u.verbinde()
    asyncio.run(ablauf())
