"""Tests für server.py (A1.9): Anzeige-Server nur für localhost, Schutz-Kopfzeilen überall."""
import asyncio
import json

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from conftest import FakeKern, FakeUhr
from datetime import datetime

from wandanzeige import einstellungen_api
from wandanzeige.modelle import BERLIN
from wandanzeige.server import erstelle_app, nur_lokal

DATEIEN = {"anzeige.html": "<!doctype html><title>syn</title>", "anzeige.css": "body{}",
           "anzeige.js": "1;", "einstellungen.html": "<!doctype html>x",
           "schriften/Inter.ttf": "FONT", "geheim.txt": "NICHT AUSLIEFERN"}
KOPF = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
        "Content-Security-Policy": "frame-ancestors 'none'"}


@web.middleware
async def _test_ip(request, handler):
    return await handler(request.clone(remote=request.headers.get("X-Test-Remote", "127.0.0.1")))


def lauf(tmp_path, test, kern=None, routen=None):
    kern = kern or FakeKern(rueckgaben={"anzeige_daten": {"ansicht": "DASHBOARD", "x": 1}})
    ordner = tmp_path / "web"
    for name, inhalt in DATEIEN.items():
        p = ordner / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(inhalt, encoding="utf-8")
    (tmp_path / "geheim.json").write_text("{}", encoding="utf-8")
    uhr = FakeUhr(datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN))

    async def haupt():
        app = erstelle_app(kern, ordner, uhr.jetzt, routen)
        app.middlewares.insert(0, _test_ip)
        async with TestClient(TestServer(app)) as c:
            await test(c, kern, uhr)
    asyncio.run(haupt())


def test_nur_lokal():
    assert nur_lokal("127.0.0.1") and nur_lokal("::1") and nur_lokal("::ffff:127.0.0.1")
    assert not nur_lokal("192.168.1.5") and not nur_lokal("::ffff:192.168.1.5")
    assert not nur_lokal(None) and not nur_lokal("") and not nur_lokal("müll")


def test_zustand_liefert_kern_daten_mit_uhr(tmp_path):
    async def t(c, kern, uhr):
        r = await c.get("/api/zustand")
        assert r.status == 200
        assert r.content_type == "application/json"
        assert await r.json() == {"ansicht": "DASHBOARD", "x": 1}
        assert r.headers["Cache-Control"] == "no-store"
        assert kern.aufrufe == [("anzeige_daten", {"jetzt": uhr.jetzt()})]
    lauf(tmp_path, t)


def test_anzeige_und_statische_dateien(tmp_path):
    async def t(c, kern, uhr):
        for pfad, inhalt in [("/anzeige", "<!doctype html><title>syn</title>"), ("/anzeige.css", "body{}"),
                             ("/anzeige.js", "1;"), ("/schriften/Inter.ttf", "FONT")]:
            r = await c.get(pfad)
            assert r.status == 200, pfad
            assert await r.text() == inhalt
    lauf(tmp_path, t)


def test_nur_genannte_dateien_kein_durchlauf(tmp_path):
    async def t(c, kern, uhr):
        for pfad in ["/geheim.txt", "/einstellungen.html", "/schriften/", "/schriften/geheim.txt",
                     "/schriften/../geheim.txt", "/schriften/%2e%2e/geheim.txt", "/..%2fgeheim.json",
                     "/../geheim.json", "/anzeige.html", "/"]:
            r = await c.get(pfad)
            assert r.status in (400, 404), (pfad, r.status)
            assert "NICHT AUSLIEFERN" not in await r.text()
    lauf(tmp_path, t)


def test_fremde_ip_bekommt_403(tmp_path):
    async def t(c, kern, uhr):
        for pfad in ["/anzeige", "/api/zustand", "/anzeige.css", "/anzeige.js", "/schriften/Inter.ttf"]:
            r = await c.get(pfad, headers={"X-Test-Remote": "192.168.1.5"})
            assert r.status == 403, pfad
        assert kern.aufrufe == []
    lauf(tmp_path, t)


def test_ipv4_gemappt_ist_lokal(tmp_path):
    async def t(c, kern, uhr):
        assert (await c.get("/api/zustand", headers={"X-Test-Remote": "::ffff:127.0.0.1"})).status == 200
        assert (await c.get("/api/zustand", headers={"X-Test-Remote": "::1"})).status == 200
    lauf(tmp_path, t)


def test_x_forwarded_for_wird_ignoriert(tmp_path):
    async def t(c, kern, uhr):
        r = await c.get("/api/zustand", headers={"X-Test-Remote": "192.168.1.5", "X-Forwarded-For": "127.0.0.1",
                                                 "X-Real-IP": "127.0.0.1", "Forwarded": "for=127.0.0.1"})
        assert r.status == 403
    lauf(tmp_path, t)


def test_schutz_kopfzeilen_ueberall(tmp_path):
    async def t(c, kern, uhr):
        r = await c.get("/gibt-es-nicht")
        assert r.status == 404
        for k, v in KOPF.items():
            assert r.headers[k] == v
        r = await c.post("/api/zustand")  # 405 von aiohttp selbst
        assert r.status == 405
        for k, v in KOPF.items():
            assert r.headers[k] == v
        for pfad, hdr in [("/anzeige", {}), ("/api/zustand", {}), ("/anzeige.css", {}),
                          ("/api/zustand", {"X-Test-Remote": "192.168.1.5"})]:
            r = await c.get(pfad, headers=hdr)
            for k, v in KOPF.items():
                assert r.headers[k] == v, (pfad, k)
    lauf(tmp_path, t)


def test_fehler_im_kern_ergibt_500_mit_kopfzeilen(tmp_path):
    async def t(c, kern, uhr):
        r = await c.get("/api/zustand")
        assert r.status == 500
        assert "boom" not in await r.text()
        r2 = await c.get("/kaputt")  # Test-Route wirft; dazu eine Route mit eigenen Kopfzeilen (wie A1.10)
        assert r2.status == 500
        for k, v in KOPF.items():
            assert r2.headers[k] == v
        r3 = await c.get("/eigen-kopf")
        assert r3.headers.getall("X-Frame-Options") == ["DENY"]  # nicht doppelt
        assert r3.headers.getall("Content-Security-Policy") == ["frame-ancestors 'none'"]
        for k, v in KOPF.items():
            assert r.headers[k] == v
    async def kaputt(request):
        raise RuntimeError("boom")

    async def eigen(request):
        return web.Response(text="x", headers=KOPF)
    lauf(tmp_path, t, kern=FakeKern(rueckgaben={"anzeige_daten": RuntimeError("boom")}),
         routen=[web.get("/kaputt", kaputt), web.get("/eigen-kopf", eigen)])


def test_einstellungs_routen_werden_ohne_localhost_schutz_angehaengt(tmp_path):
    async def eigene(request):
        return web.Response(text="ok")
    routen = [web.get("/eigene", eigene)]

    async def t(c, kern, uhr):
        r = await c.get("/eigene", headers={"X-Test-Remote": "192.168.1.5"})
        assert r.status == 200 and await r.text() == "ok"
    lauf(tmp_path, t, routen=routen)


def test_setzt_sich_mit_echten_routen_aus_a110_zusammen(tmp_path):
    kern = FakeKern(rueckgaben={"anzeige_daten": {"ansicht": "DASHBOARD"}})
    pfade = {"geheimnisse": tmp_path / "geheimnisse.json", "web": tmp_path / "web"}
    routen = einstellungen_api.routen(kern, pfade, lambda: datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN))

    async def t(c, kern, uhr):
        r = await c.get("/einstellungen")  # von A1.10 ausgeliefert (Heimnetz-Prüfung dort)
        assert r.status == 200
        assert (await c.get("/api/zustand")).status == 200
        assert (await c.get("/anzeige")).status == 200
        r = await c.get("/einstellungen", headers={"X-Test-Remote": "8.8.8.8"})
        assert r.status == 403
        assert (await c.get("/api/zustand", headers={"X-Test-Remote": "192.168.1.5"})).status == 403
    lauf(tmp_path, t, kern=kern, routen=routen)  # lauf legt die Dateien an; add_routes wirft bei doppelten Routen


def test_ohne_einstellungsrouten_gibt_es_keine_einstellungsseite(tmp_path):
    async def t(c, kern, uhr):
        assert (await c.get("/einstellungen")).status == 404
    lauf(tmp_path, t)
