"""Tests für das Einstellungs-Backend (A1.10, Vertrag V5). Server nur auf Port 0, ohne Netz."""
import asyncio
import hashlib
import json
from datetime import datetime, timedelta

import pytest
from aiohttp import DummyCookieJar, web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from conftest import FakeKern, FakeUhr
from wandanzeige import ausgaenge, einstellungen
from wandanzeige.einstellungen_api import EinmalCode, ist_heimnetz, passwort_hash, qr_svg, routen, sitzungspruefer
from wandanzeige.kern import Kern, echte_quellen
from wandanzeige.modelle import BERLIN, Ort
from wandanzeige.quellen import QuelleFehler

PW = "test-passwort-123"
HEIM = "192.168.1.5"
GESCHUETZT = [("GET", "/api/einstellungen"), ("POST", "/api/einstellungen"),
              ("POST", "/api/geheimnis/ics_1"), ("GET", "/api/ortssuche?q=Muster"),
              ("GET", "/api/status")]


@web.middleware
async def _test_ip(request, handler):
    # Test fälscht die Absender-IP (request.remote), wie sie aiohttp liefert
    return await handler(request.clone(remote=request.headers.get("X-Test-Remote", HEIM)))


class Umgebung:
    def __init__(self, tmp_path, kern=None, start=None):
        self.kern = kern or FakeKern()
        self.kern.einmal_code = EinmalCode()
        self.uhr = FakeUhr(start or datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN))
        web_ordner = tmp_path / "web"
        web_ordner.mkdir()
        for name, inhalt in [("einstellungen.html", "<!doctype html><title>syn</title>"),
                             ("einstellungen.css", "body{}"), ("einstellungen.js", "1;"),
                             ("einstellungen.webmanifest", "{}")]:
            (web_ordner / name).write_text(inhalt, encoding="utf-8")
        (tmp_path / "geheim.json").write_text("{}", encoding="utf-8")  # darf nicht ausgeliefert werden
        self.pfade = {"geheimnisse": tmp_path / "geheimnisse.json", "web": web_ordner}

    def geheim(self):
        return einstellungen.lade_geheimnisse(self.pfade["geheimnisse"])

    def lauf(self, test):
        async def haupt():
            app = web.Application(middlewares=[_test_ip])
            app.add_routes(routen(self.kern, self.pfade, self.uhr.jetzt))
            async with TestClient(TestServer(app), cookie_jar=DummyCookieJar()) as c:
                await test(Client(c))
        asyncio.run(haupt())


class Client:
    """Schickt Anfragen mit passendem Origin; Sitzung und IP pro Aufruf wählbar."""

    def __init__(self, c):
        self.c = c
        self.origin = f"http://{c.host}:{c.port}"

    async def anfrage(self, methode, pfad, daten=None, sitzung=None, origin=None, ip=HEIM, roh=None, host=None):
        kopf = {"X-Test-Remote": ip}
        if host:  # wie ein Browser: Origin passt zum Host
            kopf["Host"] = host
        if methode == "POST" and origin is not False:
            kopf["Origin"] = origin or (f"http://{host}" if host else self.origin)
        if sitzung:
            kopf["Cookie"] = f"sitzung={sitzung}"
        body = {"data": roh} if roh is not None else {"json": daten} if daten is not None else {}
        async with self.c.request(methode, pfad, headers=kopf, **body) as r:
            text = await r.text()
            try:
                inhalt = json.loads(text) if text else None
            except ValueError:
                inhalt = text
            return r.status, inhalt, r

    async def post(self, pfad, daten=None, **k):
        return await self.anfrage("POST", pfad, daten, **k)

    async def get(self, pfad, **k):
        return await self.anfrage("GET", pfad, **k)

    async def anmelden(self, pw=PW):
        status, _, r = await self.post("/api/anmelden", {"passwort": pw})
        assert status == 204, status
        return r.cookies["sitzung"].value

    async def mit_passwort(self):
        status, _, r = await self.post("/api/passwort-setzen", {"passwort": PW})
        assert status == 204, status
        return r.cookies["sitzung"].value


@pytest.fixture
def u(tmp_path):
    return Umgebung(tmp_path)


# --- reine Funktionen ------------------------------------------------------

@pytest.mark.parametrize("ip", ["192.168.1.5", "10.0.0.2", "172.16.0.1", "::1", "fd12::1",
                                "127.0.0.1", "::ffff:192.168.1.5", "fe80::1"])
def test_ist_heimnetz_erlaubt(ip):
    assert ist_heimnetz(ip)


@pytest.mark.parametrize("ip", ["172.32.0.1", "8.8.8.8", "::ffff:8.8.8.8", "2001:db8::1",
                                "100.64.0.1", "", None, "kein-ip", "192.168.1.5, 8.8.8.8"])
def test_ist_heimnetz_abgelehnt(ip):
    assert not ist_heimnetz(ip)


def test_passwort_hash_scrypt_parameter():
    salz = bytes(16)
    h = passwort_hash(PW, salz)
    assert h == hashlib.scrypt(PW.encode(), salt=salz, n=2 ** 14, r=8, p=1)
    assert len(h) == 64
    assert passwort_hash(PW, b"\x01" * 16) != h


def test_passwort_hash_gleich_fuer_beide_umlaut_schreibweisen():
    # Handy und Laptop kodieren „ä“ verschieden (NFC/NFD); beides muss passen
    assert passwort_hash("B\u00e4r-passwort", bytes(16)) == passwort_hash("Ba\u0308r-passwort", bytes(16))


def test_qr_svg_ist_svg_mit_weissem_grund():
    svg = qr_svg("http://wandanzeige.local:8080/einstellungen")
    assert svg.startswith("<svg") and svg.rstrip().endswith("</svg>")
    assert "<path" in svg and 'fill="white"' in svg
    assert qr_svg("http://wandanzeige.local:8080/einstellungen") == svg


def test_einmal_code_gilt_10_min_und_nur_einmal():
    uhr = FakeUhr(datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN))
    c = EinmalCode()
    assert not c.einloesen("000000", uhr.jetzt())  # ohne Code nie gültig
    code = c.neu(uhr.jetzt())
    assert len(code) == 6 and code.isdigit()
    assert not c.einloesen("x" + code[1:], uhr.jetzt())  # falsch verbraucht den Code nicht
    assert not c.einloesen(None, uhr.jetzt())
    uhr.vor(minuten=9, sekunden=59)
    assert c.einloesen(code, uhr.jetzt())
    assert not c.einloesen(code, uhr.jetzt())  # nur einmal
    code = c.neu(uhr.jetzt())
    uhr.vor(minuten=10)
    assert not c.einloesen(code, uhr.jetzt())  # nach 10 Min. abgelaufen


def test_einmal_code_neuer_ersetzt_alten():
    jetzt = datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN)
    c = EinmalCode()
    alt = c.neu(jetzt)
    neu = c.neu(jetzt)
    assert alt == neu or not c.einloesen(alt, jetzt)
    assert c.einloesen(neu, jetzt)


@pytest.mark.parametrize("start, gueltig_nach, ungueltig_nach", [
    (datetime(2027, 3, 28, 1, 55, tzinfo=BERLIN), 9, 11),   # 02:00 -> 03:00 (Sommerzeit)
    (datetime(2027, 10, 31, 2, 55, tzinfo=BERLIN), 9, 11),  # 03:00 -> 02:00 (Winterzeit)
])
def test_einmal_code_rechnet_ueber_zeitumstellung(start, gueltig_nach, ungueltig_nach):
    uhr = FakeUhr(start)
    c = EinmalCode()
    code = c.neu(uhr.jetzt())
    uhr.vor(minuten=gueltig_nach)
    assert c.einloesen(code, uhr.jetzt())
    uhr2 = FakeUhr(start)
    code = c.neu(uhr2.jetzt())
    uhr2.vor(minuten=ungueltig_nach)
    assert not c.einloesen(code, uhr2.jetzt())


# --- Heimnetz, Origin, Sitzung ----------------------------------------------

def test_fremde_ip_bekommt_403_ueberall(u):
    async def t(c):
        sitzung = await c.mit_passwort()
        for methode, pfad in [("GET", "/einstellungen"), ("GET", "/einstellungen.js"),
                              ("POST", "/api/anmelden"), ("POST", "/api/passwort-setzen"),
                              ("POST", "/api/passwort-neu"), *GESCHUETZT]:
            status, inhalt, _ = await c.anfrage(methode, pfad, {"passwort": PW}, sitzung=sitzung, ip="8.8.8.8")
            assert status == 403, (methode, pfad, status)
            assert inhalt == {"fehler": "Nur im Heimnetz erreichbar."}
        assert u.kern.aufrufe == []
    u.lauf(t)


def test_seite_und_dateien_aus_dem_heimnetz(u):
    async def t(c):
        for pfad, art in [("/einstellungen", "text/html"), ("/einstellungen.css", "text/css"),
                          ("/einstellungen.js", "javascript"),
                          ("/einstellungen.webmanifest", "application/manifest+json")]:
            status, _, r = await c.get(pfad, ip="fd12::1")
            assert status == 200, pfad
            assert art in r.headers["Content-Type"], (pfad, r.headers["Content-Type"])
        for pfad in ["/geheim.json", "/einstellungen.html", "/web/einstellungen.js", "/einstellungen/../geheim.json"]:
            status, _, _ = await c.get(pfad)
            assert status == 404, pfad
    u.lauf(t)


def test_ohne_anmeldung_403(u):
    async def t(c):
        await c.mit_passwort()
        for sitzung in [None, "falsch", "a.b.c", "0" * 64 + ".99999999999.abc", "\u00e4.1.x"]:
            for methode, pfad in GESCHUETZT:
                status, inhalt, _ = await c.anfrage(methode, pfad, {"wert": "x"}, sitzung=sitzung)
                assert status == 403, (methode, pfad, sitzung)
                assert inhalt == {"fehler": "Bitte anmelden."}
        assert u.kern.aufrufe == []
    u.lauf(t)


def test_ohne_gesetztes_passwort_gibt_es_keine_sitzung(u):
    async def t(c):
        status, inhalt, _ = await c.get("/api/einstellungen", sitzung="x.1.y")
        assert status == 403
        status, inhalt, _ = await c.post("/api/anmelden", {"passwort": PW})
        assert status == 403 and inhalt == {"fehler": "Es ist noch kein Passwort gesetzt."}
    u.lauf(t)


def test_fremder_origin_403(u):
    async def t(c):
        fremd = ["http://boese.example", "null", "https://" + c.origin.split("://")[1], False]
        for origin in fremd:  # Ersteinrichtung zuerst: ohne Passwort ist sie die wichtigste Route
            status, inhalt, _ = await c.post("/api/passwort-setzen", {"passwort": PW}, origin=origin)
            assert status == 403, (origin, status)
            assert inhalt == {"fehler": "Anfrage von fremder Seite abgelehnt."}
        assert not u.pfade["geheimnisse"].exists()
        await c.mit_passwort()
        sitzung = await c.anmelden()
        for origin in fremd:
            for pfad in ["/api/passwort-setzen", "/api/anmelden", "/api/einstellungen", "/api/geheimnis/ics_1",
                         "/api/passwort-neu"]:
                status, inhalt, _ = await c.post(pfad, {"passwort": PW, "wert": "x"}, sitzung=sitzung,
                                                 origin=origin)
                assert status == 403, (origin, pfad, status)
                assert inhalt == {"fehler": "Anfrage von fremder Seite abgelehnt."}
        assert u.kern.aufrufe == []
    u.lauf(t)


def test_anmelden_setzt_sicheres_cookie(u):
    async def t(c):
        await c.mit_passwort()
        status, _, r = await c.post("/api/anmelden", {"passwort": PW})
        assert status == 204
        roh = r.headers["Set-Cookie"]
        k = r.cookies["sitzung"]
        assert k["httponly"] is True and k["samesite"] == "Strict"
        assert k["max-age"] == str(30 * 24 * 3600) and k["path"] == "/"
        assert "secure" not in roh.lower()  # bewusst: Heimnetz über http
        zufall = k.value.split(".")[0]
        assert len(bytes.fromhex(zufall)) == 32
        assert PW not in roh and u.geheim()["passwort_hash"] not in roh
        status, _, _ = await c.get("/api/einstellungen", sitzung=k.value)
        assert status == 200
    u.lauf(t)


def test_schutz_kopfzeilen_gegen_einbetten(u):
    async def t(c):
        sitzung = await c.mit_passwort()
        antworten = [await c.get("/einstellungen"), await c.get("/api/einstellungen", sitzung=sitzung),
                     await c.post("/api/anmelden", {"passwort": PW}), await c.get("/api/einstellungen"),
                     await c.get("/einstellungen", ip="8.8.8.8")]
        assert [a[0] for a in antworten] == [200, 200, 204, 403, 403]  # Seite, API, und auch Fehler
        for _, _, r in antworten:
            assert r.headers.get("X-Frame-Options") == "DENY", r.url
            assert r.headers.get("Content-Security-Policy") == "frame-ancestors 'none'", r.url
            assert r.headers.get("X-Content-Type-Options") == "nosniff", r.url
    u.lauf(t)


def test_sechster_falscher_versuch_in_einer_minute_429(u):
    async def t(c):
        await c.mit_passwort()
        for i in range(5):
            status, inhalt, _ = await c.post("/api/anmelden", {"passwort": f"falsch-{i}-xyz"})
            assert status == 403 and inhalt == {"fehler": "Falsches Passwort."}
        status, inhalt, _ = await c.post("/api/anmelden", {"passwort": "falsch-6-xyz"})
        assert status == 429 and "Minute" in inhalt["fehler"]
        status, _, _ = await c.post("/api/anmelden", {"passwort": PW})
        assert status == 429  # auch das richtige Passwort wartet die Sperre ab
        u.uhr.vor(sekunden=59)
        status, _, _ = await c.post("/api/anmelden", {"passwort": PW})
        assert status == 429
        u.uhr.vor(sekunden=2)
        await c.anmelden()
    u.lauf(t)


def test_unsinnige_anmeldedaten(u):
    async def t(c):
        await c.mit_passwort()
        for daten in [{"passwort": 123}, {"passwort": None}, {}, {"passwort": "x" * 5000}]:
            status, _, _ = await c.post("/api/anmelden", daten)
            assert status == 403, daten
        for roh in ["kein json", "[1,2]", "\"text\""]:
            status, inhalt, _ = await c.post("/api/anmelden", roh=roh)
            assert status == 400 and inhalt == {"fehler": "Die Anfrage ist kein gültiges JSON-Objekt."}
    u.lauf(t)


def test_sitzung_ueberlebt_neustart_und_gilt_30_tage(tmp_path):
    u = Umgebung(tmp_path)
    merk = {}

    async def erst(c):
        merk["s"] = await c.mit_passwort()
    u.lauf(erst)

    async def nach_neustart(c):  # neue App, gleiche Datei: wie nach dem Neustart um 03:30
        assert (await c.get("/api/einstellungen", sitzung=merk["s"]))[0] == 200
        u.uhr.vor(minuten=30 * 24 * 60 - 1)
        assert (await c.get("/api/einstellungen", sitzung=merk["s"]))[0] == 200
        u.uhr.vor(minuten=1)
        assert (await c.get("/api/einstellungen", sitzung=merk["s"]))[0] == 403
    u.lauf(nach_neustart)


# --- Passwort setzen und zurücksetzen -----------------------------------------

def test_passwort_setzen_nur_ohne_passwort(u):
    async def t(c):
        status, _, r = await c.post("/api/passwort-setzen", {"passwort": PW})
        assert status == 204 and "sitzung" in r.cookies
        g = u.geheim()
        assert set(g) == {"passwort_hash", "passwort_salz"}
        assert bytes.fromhex(g["passwort_hash"]) == passwort_hash(PW, bytes.fromhex(g["passwort_salz"]))
        status, inhalt, r = await c.post("/api/passwort-setzen", {"passwort": "anderes-passwort"})
        assert status == 403 and inhalt == {"fehler": "Das Passwort ist schon gesetzt."}
        assert "sitzung" not in r.cookies
        assert u.geheim() == g
    u.lauf(t)


@pytest.mark.parametrize("host", ["boese.example:8080", "8.8.8.8:8080", "[2001:db8::1]:8080",
                                  "192.168.1.5.boese.example", "wandanzeige.local.boese.example",
                                  "boese.example:abc"])
def test_passwort_setzen_nur_ueber_heimnetz_ip_oder_local(u, host):
    # DNS-Rebinding: fremder Name zeigt auf den Pi, Origin passt zum Host, Absender ist im Heimnetz
    async def t(c):
        status, inhalt, r = await c.post("/api/passwort-setzen", {"passwort": PW}, host=host)
        assert status == 403, (host, status)
        assert inhalt == {"fehler": "Zum Einrichten bitte die Adresse wandanzeige.local oder die IP-Adresse der Wandanzeige verwenden (sie steht in der Geräteliste deines Routers)."}
        assert "sitzung" not in r.cookies
        assert not u.pfade["geheimnisse"].exists()
    u.lauf(t)


@pytest.mark.parametrize("host", ["192.168.1.20:8080", "10.0.0.2", "[fd12::5]:8080", "[fe80::1]",
                                  "wandanzeige.local:8080", "WandAnzeige.LOCAL"])
def test_passwort_setzen_ueber_heimnetz_ip_oder_local(u, host):
    async def t(c):
        status, _, r = await c.post("/api/passwort-setzen", {"passwort": PW}, host=host)
        assert status == 204 and "sitzung" in r.cookies, (host, status)
        assert set(u.geheim()) == {"passwort_hash", "passwort_salz"}
    u.lauf(t)


def test_host_pruefung_nur_bei_der_ersteinrichtung(u):
    async def t(c):
        await c.mit_passwort()
        status, _, _ = await c.post("/api/anmelden", {"passwort": PW}, host="wandanzeige.router.example:8080")
        assert status == 204  # Router-Namen bleiben im Alltag erlaubt
    u.lauf(t)


def test_passwort_setzen_behaelt_andere_geheimnisse(u):
    einstellungen.speichere_geheimnisse(u.pfade["geheimnisse"], {"ics_1": "test-token-123"})

    async def t(c):
        await c.mit_passwort()
        assert u.geheim()["ics_1"] == "test-token-123"
    u.lauf(t)


@pytest.mark.parametrize("pw", ["kurz", "", None, 12345678, "x" * 201])
def test_passwort_setzen_ungueltig_400(u, pw):
    async def t(c):
        status, inhalt, _ = await c.post("/api/passwort-setzen", {"passwort": pw})
        assert status == 400 and inhalt == {"fehler": "Das Passwort braucht 8 bis 200 Zeichen."}
        assert u.geheim() == {}
    u.lauf(t)


def test_kaputte_geheimnisse_erlauben_kein_neues_passwort(u):
    u.pfade["geheimnisse"].write_text("{kaputt", encoding="utf-8")

    async def t(c):
        status, inhalt, _ = await c.post("/api/passwort-setzen", {"passwort": PW})
        # Geheimnisse werden nie gesichert, also kein Verweis auf eine Sicherung
        assert status == 503 and inhalt == {"fehler": "Die Datei mit Passwort und Zugangsdaten ist beschädigt. "
                                                      "Bitte neu einrichten, Anleitung in der Hilfe."}
        status, _, _ = await c.post("/api/anmelden", {"passwort": PW})
        assert status == 503
        status, _, _ = await c.get("/api/einstellungen", sitzung="x.1.y")
        assert status == 503
    u.lauf(t)
    assert u.pfade["geheimnisse"].read_text(encoding="utf-8") == "{kaputt"


def test_passwort_neu_mit_einmal_code(u):
    async def t(c):
        alt = await c.mit_passwort()
        code = u.kern.einmal_code.neu(u.uhr.jetzt())
        u.uhr.vor(minuten=5)
        status, _, r = await c.post("/api/passwort-neu", {"code": code, "passwort": "neues-passwort-1"})
        assert status == 204
        neu = r.cookies["sitzung"].value
        assert (await c.get("/api/einstellungen", sitzung=alt))[0] == 403  # alte Sitzungen enden
        assert (await c.get("/api/einstellungen", sitzung=neu))[0] == 200
        assert (await c.post("/api/anmelden", {"passwort": PW}))[0] == 403
        await c.anmelden("neues-passwort-1")
        status, inhalt, _ = await c.post("/api/passwort-neu", {"code": code, "passwort": "drittes-passwort"})
        assert status == 403 and inhalt == {"fehler": "Der Code stimmt nicht oder ist abgelaufen."}
    u.lauf(t)


def test_passwort_neu_zu_kurz_verbraucht_den_code_nicht(u):
    async def t(c):
        await c.mit_passwort()
        code = u.kern.einmal_code.neu(u.uhr.jetzt())
        status, _, _ = await c.post("/api/passwort-neu", {"code": code, "passwort": "kurz"})
        assert status == 400
        status, _, _ = await c.post("/api/passwort-neu", {"code": code, "passwort": "lang-genug-1"})
        assert status == 204
    u.lauf(t)


def test_passwort_neu_falscher_code_zaehlt_als_fehlversuch(u):
    async def t(c):
        await c.mit_passwort()
        code = u.kern.einmal_code.neu(u.uhr.jetzt())
        falsch = f"{(int(code) + 1) % 10 ** 6:06d}"
        for _ in range(5):
            status, _, _ = await c.post("/api/passwort-neu", {"code": falsch, "passwort": "neues-passwort-1"})
            assert status == 403
        status, _, _ = await c.post("/api/passwort-neu", {"code": code, "passwort": "neues-passwort-1"})
        assert status == 429
        u.uhr.vor(sekunden=61)
        status, _, _ = await c.post("/api/passwort-neu", {"code": code, "passwort": "neues-passwort-1"})
        assert status == 204
    u.lauf(t)


# --- Einstellungen, Geheimnisse, Ortssuche, Status ----------------------------

def test_geheimnisse_nie_im_get(u):
    werte = {"ics_1": "https://example.invalid/test-token-123.ics", "ntfy_thema": "test-thema-456",
             "pi_schluessel": "test-schluessel-789", "todoist_token": ""}
    einstellungen.speichere_geheimnisse(u.pfade["geheimnisse"], werte)

    async def t(c):
        sitzung = await c.mit_passwort()
        status, inhalt, r = await c.get("/api/einstellungen", sitzung=sitzung)
        assert status == 200
        assert inhalt["einstellungen"] == u.kern.einstellungen
        erwartet = {n: "leer" for n in einstellungen.GEHEIMNISSE if not n.startswith("passwort_")}
        erwartet.update(ics_1="gesetzt", ntfy_thema="gesetzt", pi_schluessel="gesetzt")
        assert inhalt["geheimnisse"] == erwartet
        text = json.dumps(inhalt)
        for w in [*werte.values(), *u.geheim().values()]:
            assert not w or w not in text
        assert "passwort" not in text
    u.lauf(t)


def test_einstellungen_get_hat_vertragsform(u, lade_fixture):
    beispiel = lade_fixture("vertrag/einstellungen_get.json")
    u.kern.einstellungen = beispiel["einstellungen"]

    async def t(c):
        _, inhalt, _ = await c.get("/api/einstellungen", sitzung=await c.mit_passwort())
        assert set(inhalt) == set(beispiel)
        assert set(inhalt["geheimnisse"]) == set(beispiel["geheimnisse"])
        assert inhalt["einstellungen"] == beispiel["einstellungen"]
    u.lauf(t)


def test_einstellungen_get_liefert_gesehene_ziele(tmp_path):
    u = Umgebung(tmp_path, FakeKern(rueckgaben={"ziele_gesehen": ["Testdorf"]}))

    async def t(c):
        _, inhalt, _ = await c.get("/api/einstellungen", sitzung=await c.mit_passwort())
        assert inhalt["ziele_gesehen"] == ["Testdorf"]
    u.lauf(t)


@pytest.mark.parametrize("teil, teiltext", [
    ({"fussweg_min": "fünf"}, "fussweg_min: ganze Zahl ab 0 erwartet"),
    ({"gibtsnicht": 1}, "unbekannter Schlüssel: gibtsnicht"),
    ({"kanaele": {"handy": True}}, "kanaele: genau die Schlüssel"),
])
def test_ungueltiges_einstellungs_teil_400(u, teil, teiltext):
    async def t(c):
        status, inhalt, _ = await c.post("/api/einstellungen", teil, sitzung=await c.mit_passwort())
        assert status == 400
        assert teiltext in inhalt["fehler"]
        assert u.kern.aufrufe == []
    u.lauf(t)


def test_einstellungen_post_kein_json_400(u):
    async def t(c):
        status, inhalt, _ = await c.post("/api/einstellungen", roh="{", sitzung=await c.mit_passwort())
        assert status == 400 and inhalt == {"fehler": "Die Anfrage ist kein gültiges JSON-Objekt."}
    u.lauf(t)


def test_einstellungen_post_speichert_ueber_kern(tmp_path):
    ganz = {**einstellungen.STANDARD, "fussweg_min": 8}
    u = Umgebung(tmp_path, FakeKern(rueckgaben={"speichere_einstellungen": ganz}))

    async def t(c):
        status, inhalt, _ = await c.post("/api/einstellungen", {"fussweg_min": 8}, sitzung=await c.mit_passwort())
        assert status == 200 and inhalt == ganz
        assert u.kern.aufrufe == [("speichere_einstellungen", {"teil": {"fussweg_min": 8}})]
    u.lauf(t)


def test_einstellungen_post_kern_lehnt_ab_400(tmp_path):
    u = Umgebung(tmp_path, FakeKern(rueckgaben={"speichere_einstellungen": ValueError("port: belegt")}))

    async def t(c):
        status, inhalt, _ = await c.post("/api/einstellungen", {"port": 8081}, sitzung=await c.mit_passwort())
        assert status == 400 and inhalt == {"fehler": "port: belegt"}
    u.lauf(t)


def test_geheimnis_setzen(u):
    async def t(c):
        sitzung = await c.mit_passwort()
        status, inhalt, _ = await c.post("/api/geheimnis/ics_1", {"wert": "  https://example.invalid/test-token-123.ics\n"},
                                         sitzung=sitzung)
        assert status == 204 and inhalt is None
        assert u.kern.aufrufe == [("setze_geheimnis",
                                   {"name": "ics_1", "wert": "https://example.invalid/test-token-123.ics"})]
    u.lauf(t)


@pytest.mark.parametrize("name, daten, fehler", [
    ("passwort_hash", {"wert": "00"}, "Dieses Geheimnis gibt es nicht."),
    ("passwort_salz", {"wert": "00"}, "Dieses Geheimnis gibt es nicht."),
    ("gibtsnicht", {"wert": "x"}, "Dieses Geheimnis gibt es nicht."),
    ("ics_1", {"wert": 5}, "Bitte einen Text mit höchstens 4096 Zeichen eingeben."),
    ("ics_1", {}, "Bitte einen Text mit höchstens 4096 Zeichen eingeben."),
    ("ics_1", {"wert": "x" * 4097}, "Bitte einen Text mit höchstens 4096 Zeichen eingeben."),
    ("ntfy_thema", {"wert": "a\r\nX-Kopf: b"}, "Bitte einen Text mit höchstens 4096 Zeichen eingeben."),
])
def test_geheimnis_ungueltig_400(u, name, daten, fehler):
    async def t(c):
        sitzung = await c.mit_passwort()
        vorher = u.geheim()
        status, inhalt, _ = await c.post(f"/api/geheimnis/{name}", daten, sitzung=sitzung)
        assert status == 400 and inhalt == {"fehler": fehler}
        assert u.kern.aufrufe == [] and u.geheim() == vorher
    u.lauf(t)


def test_ortssuche(tmp_path):
    orte = [Ort("Musterhausen Bf", 48.1, 11.2, "syn_1"), Ort("Musterhausen Nord", None, None, "syn_2")]
    u = Umgebung(tmp_path, FakeKern(rueckgaben={"ortssuche": orte}))

    async def t(c):
        sitzung = await c.mit_passwort()
        status, inhalt, _ = await c.get("/api/ortssuche?q=%20Muster%20", sitzung=sitzung)
        assert status == 200
        assert inhalt == [{"name": "Musterhausen Bf", "lat": 48.1, "lon": 11.2, "stop_id": "syn_1"},
                          {"name": "Musterhausen Nord", "lat": None, "lon": None, "stop_id": "syn_2"}]
        assert u.kern.aufrufe == [("ortssuche", {"text": "Muster"})]
        for q in ["", "?q=M", "?q=" + "x" * 101]:
            status, inhalt, _ = await c.get("/api/ortssuche" + q, sitzung=sitzung)
            assert status == 200 and inhalt == []
        assert len(u.kern.aufrufe) == 1
    u.lauf(t)


def test_ortssuche_quelle_faellt_aus_503(tmp_path):
    u = Umgebung(tmp_path, FakeKern(rueckgaben={"ortssuche": QuelleFehler("syn")}))

    async def t(c):
        status, inhalt, _ = await c.get("/api/ortssuche?q=Muster", sitzung=await c.mit_passwort())
        assert status == 503
        assert inhalt == {"fehler": "Die Ortssuche geht gerade nicht. Bitte später noch einmal versuchen."}
    u.lauf(t)


def test_status_kommt_vom_kern_mit_jetzt(tmp_path):
    st = {"quellen": [], "kontingente": [], "bruecke": {"verbunden": False, "seit": None},
          "sicherung": {"letzte": None, "ok": False}}
    u = Umgebung(tmp_path, FakeKern(rueckgaben={"status": st}))

    async def t(c):
        status, inhalt, _ = await c.get("/api/status", sitzung=await c.mit_passwort())
        assert status == 200 and inhalt == {**st, "pausen": {}, "hinweise": []}
        assert u.kern.aufrufe == [("status", {"jetzt": u.uhr.jetzt()})]
    u.lauf(t)


# --- A4.4-R3: worker_url nur mit aktuellem Passwort im selben Request ----------

def test_worker_url_ohne_passwort_403_nichts_gespeichert(u):
    async def t(c):
        status, inhalt, _ = await c.post("/api/einstellungen", {"worker_url": "wss://fremd.example/ws"},
                                         sitzung=await c.mit_passwort())
        assert status == 403 and "Passwort" in inhalt["fehler"]
        assert u.kern.aufrufe == []
    u.lauf(t)


def test_worker_url_mit_falschem_passwort_403_und_zaehlt_fehlversuch(u):
    async def t(c):
        sitzung = await c.mit_passwort()
        for _ in range(5):
            status, _, _ = await c.post("/api/einstellungen", {"worker_url": "wss://fremd.example/ws", "passwort": "falsch-falsch"},
                                        sitzung=sitzung)
            assert status == 403
        assert u.kern.aufrufe == []
        status, inhalt, _ = await c.post("/api/einstellungen", {"worker_url": "wss://fremd.example/ws", "passwort": PW},
                                         sitzung=sitzung)  # gesperrt wie beim Anmelden
        assert status == 429 and u.kern.aufrufe == []
    u.lauf(t)


def test_worker_url_mit_richtigem_passwort_wird_gespeichert_ohne_passwortfeld(u):
    async def t(c):
        status, _, _ = await c.post("/api/einstellungen", {"worker_url": "wss://worker.example/ws", "passwort": PW},
                                    sitzung=await c.mit_passwort())
        assert status == 200
        assert u.kern.aufrufe == [("speichere_einstellungen", {"teil": {"worker_url": "wss://worker.example/ws"}})]
    u.lauf(t)


@pytest.mark.parametrize("url", ["ws://fremd.example/ws", "https://worker.example/pi", "worker.example/pi", "wss://", "wss:///pi",
                                 "wss://worker.example:abc/pi", "wss://a b/pi", "wss://n:w@worker.example/pi", "wss://worker.example/a\nb"])
def test_unbrauchbare_worker_url_400_ohne_fehlversuch(u, url):
    async def t(c):
        sitzung = await c.mit_passwort()
        for _ in range(6):  # ein Tippfehler in der Adresse sperrt niemanden aus
            status, inhalt, _ = await c.post("/api/einstellungen", {"worker_url": url, "passwort": "falsch-falsch"}, sitzung=sitzung)
            assert status == 400 and inhalt == {"fehler": "worker_url: Die Adresse muss mit wss:// beginnen, zum Beispiel wss://name.beispiel.workers.dev/pi"}
        assert u.kern.aufrufe == []
    u.lauf(t)


@pytest.mark.parametrize("url", ["", "wss://worker.example/pi", "wss://worker.example:8443/pi", "ws://127.0.0.1:8787/pi"])
def test_brauchbare_worker_url(u, url):
    async def t(c):
        status, _, _ = await c.post("/api/einstellungen", {"worker_url": url, "passwort": PW}, sitzung=await c.mit_passwort())
        assert status == 200 and u.kern.aufrufe == [("speichere_einstellungen", {"teil": {"worker_url": url}})]
    u.lauf(t)


def test_andere_einstellungen_brauchen_kein_passwort(u):
    async def t(c):
        status, _, _ = await c.post("/api/einstellungen", {"fussweg_min": 8}, sitzung=await c.mit_passwort())
        assert status == 200
    u.lauf(t)


# --- A4.4-R4: laufende Pause und Hinweise im Status ---------------------------

def test_status_enthaelt_pausen_und_hinweise(tmp_path):
    u = Umgebung(tmp_path, FakeKern(rueckgaben={"status": {"quellen": []}}))
    u.kern.pausen = {"urlaub_bis": "2027-03-10"}

    async def t(c):
        status, inhalt, _ = await c.get("/api/status", sitzung=await c.mit_passwort())
        assert status == 200
        assert inhalt["pausen"] == {"urlaub_bis": "2027-03-10"} and inhalt["quellen"] == []
        assert inhalt["hinweise"] == []
    u.lauf(t)


def test_status_zeigt_rueckfall_der_einstellungen(tmp_path, monkeypatch):
    u = Umgebung(tmp_path, FakeKern(rueckgaben={"status": {}}))
    monkeypatch.setattr(einstellungen, "rueckfall_hinweis", "syn-Hinweis")

    async def t(c):
        _, inhalt, _ = await c.get("/api/status", sitzung=await c.mit_passwort())
        assert inhalt["hinweise"] == ["syn-Hinweis"] and inhalt["pausen"] == {}
    u.lauf(t)


# --- A4.4 Korrekturrunde 1: abgelaufene Pausen fallen heraus (Minor 1), Hinweis-Global wird zurückgesetzt (Minor 4) ---

@pytest.fixture(autouse=True)
def _ohne_rueckfall_hinweis(monkeypatch):
    monkeypatch.setattr(einstellungen, "rueckfall_hinweis", "")


def test_status_blendet_abgelaufene_pausen_aus(tmp_path):
    u = Umgebung(tmp_path, FakeKern(rueckgaben={"status": {}}))  # Uhr: 2027-03-01
    u.kern.pausen = {"urlaub_bis": "2027-02-28", "keine_fahrt_am": "2027-03-01"}

    async def t(c):
        _, inhalt, _ = await c.get("/api/status", sitzung=await c.mit_passwort())
        assert inhalt["pausen"] == {"keine_fahrt_am": "2027-03-01"}  # heute zählt noch
    u.lauf(t)


# --- sitzungspruefer für die Anzeige (PX4) ---------------------------------------------------------------------

def _anfrage(sitzung=None):
    return make_mocked_request("GET", "/anzeige", headers={"Cookie": f"sitzung={sitzung}"} if sitzung else {})


def test_sitzungspruefer_nimmt_nur_das_echte_cookie(u, caplog):
    caplog.set_level("DEBUG")
    ok, cookies = sitzungspruefer(u.pfade["geheimnisse"], u.uhr.jetzt), []

    async def t(c):
        gesetzt, angemeldet = await c.mit_passwort(), await c.anmelden()
        cookies.extend([gesetzt, angemeldet])
        assert ok(_anfrage(gesetzt)) is True and ok(_anfrage(angemeldet)) is True
        verfaelscht = angemeldet[:-1] + ("1" if angemeldet[-1] == "0" else "0")
        zufall, ablauf, sig = angemeldet.split(".")
        for falsch in (None, "falsch", "a.b.c", verfaelscht, f"{zufall}.{int(ablauf) + 1}.{sig}"):
            assert ok(_anfrage(falsch)) is False, falsch
        u.uhr.vor(minuten=30 * 24 * 60)
        assert ok(_anfrage(angemeldet)) is False  # nach 30 Tagen abgelaufen
    u.lauf(t)
    assert len(cookies) == 2 and not any(wert in m for wert in cookies for m in caplog.messages)


def test_sitzungspruefer_folgt_einem_neuen_passwort(u):
    ok = sitzungspruefer(u.pfade["geheimnisse"], u.uhr.jetzt)

    async def t(c):
        alt = await c.mit_passwort()
        code = u.kern.einmal_code.neu(u.uhr.jetzt())
        status, _, r = await c.post("/api/passwort-neu", {"code": code, "passwort": "neues-passwort-456"})
        assert status == 204
        assert ok(_anfrage(alt)) is False and ok(_anfrage(r.cookies["sitzung"].value)) is True
    u.lauf(t)


def test_sitzungspruefer_ohne_brauchbare_datei_ist_immer_falsch(u):
    ok, pfad = sitzungspruefer(u.pfade["geheimnisse"], u.uhr.jetzt), u.pfade["geheimnisse"]

    async def t(c):
        sitzung = await c.mit_passwort()
        assert ok(_anfrage(sitzung)) is True
        for inhalt in ("{", "[]", "{}", '{"passwort_hash": ""}', '{"passwort_hash": "kein-hex"}', '{"passwort_hash": 5}'):
            pfad.write_text(inhalt, encoding="utf-8")
            assert ok(_anfrage(sitzung)) is False, inhalt
        pfad.unlink()
        assert ok(_anfrage(sitzung)) is False
    u.lauf(t)


# --- PX3: Pixoo-Anzeige auf der Status-Seite ---
@pytest.mark.parametrize("methode, ip, benoetigt", [("pixoo", "192.168.1.50", True), ("pixoo", "", False),
                                                    ("schwarz", "192.168.1.50", False)])
def test_status_zeigt_pixoo_anzeige(tmp_path, methode, ip, benoetigt):
    einstellungen.speichere(tmp_path / "einstellungen.json",
                            {"bildschirm_methode": methode, "pixoo": {**einstellungen.STANDARD["pixoo"], "ip": ip}})
    u = Umgebung(tmp_path, Kern.laden(tmp_path, echte_quellen(), ausgaenge.Attrappe(), True))

    async def t(c):
        status, inhalt, _ = await c.get("/api/status", sitzung=await c.mit_passwort())
        q = {x["name"]: x for x in inhalt["quellen"]}["pixoo"]
        assert status == 200 and (q["titel"], q["benoetigt"]) == ("Pixoo-Anzeige", benoetigt)
    u.lauf(t)
