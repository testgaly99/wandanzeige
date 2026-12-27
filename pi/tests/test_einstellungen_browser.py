"""Browser-Tests der Einstellungs-Oberfläche (A1.15): Playwright, Marker `browser`, Handy 390 × 844.

Ein kleiner Nachbau von V5 (aiohttp auf Port 0, eigener Thread) liefert `web/einstellungen.*` und verhält sich
wie `einstellungen_api.py` (Origin-Prüfung, Cookie `sitzung`, Fehlertexte, `pruefe` aus `einstellungen.py`).
Er liefert wie das echte Backend nur die vier Dateien `einstellungen.{html,css,js,webmanifest}`.
Screenshots nur bei Fehlschlag.
Aufruf: .venv/Scripts/python -m pytest tests/test_einstellungen_browser.py -m browser
"""
import asyncio
import copy
import json
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from aiohttp import web

from wandanzeige import einstellungen as einst

pytestmark = pytest.mark.browser

WEB = Path(__file__).resolve().parent.parent / "web"
VERTRAG = Path(__file__).resolve().parent / "fixtures" / "vertrag"
PASSWORT = "test-passwort-123"
COOKIE = "test-sitzung-abc"
ERLAUBTE_DATEIEN = {"/einstellungen", "/einstellungen.css", "/einstellungen.js", "/einstellungen.webmanifest"}
SEITEN = ["anzeige", "pixoo", "linien", "wege", "warnungen", "fahrten", "favoriten", "schlaf", "kalender", "todos",
          "verbindungen", "status", "sicherung", "hilfe"]
WERT_MAX = 4096  # wie einstellungen_api.WERT_MAX
STATUS = {"quellen": [{"name": "Abfahrten", "ok": True, "letzter_erfolg": "2027-01-04T07:05:00+01:00"},
                      {"name": "Kalender", "ok": False, "letzter_erfolg": None}],
          "kontingente": [{"name": "voice_monkey", "stand": 12, "grenze": 200, "stopp_bei": 180}],
          "bruecke": {"verbunden": True, "seit": "2027-01-04T06:00:00+01:00"},
          "sicherung": {"letzte": "2027-01-04T03:00:00+01:00", "ok": True}}
ORTE = [{"name": "Beispielstadt Mitte", "lat": 48.1, "lon": 11.5, "stop_id": "syn:1"},
        {"name": "Beispielstadt Nord", "lat": 48.2, "lon": 11.6, "stop_id": "syn:2"}]


def _antwort(status, daten=None, cookie=False):
    r = web.json_response(daten, status=status) if daten is not None else web.Response(status=status)
    if cookie:
        r.set_cookie("sitzung", COOKIE, path="/", httponly=True, samesite="Strict")
    return r


class Probeseite:
    """V5-Nachbau. `aufrufe` = (Methode, Pfad, Body) aller API-Aufrufe."""

    def __init__(self):
        self.basis = ""
        self.reset()

    def reset(self):
        d = json.loads((VERTRAG / "einstellungen_get.json").read_text(encoding="utf-8"))
        self.einstellungen, self.geheimnisse = d["einstellungen"], d["geheimnisse"]
        self.ziele_gesehen = d["ziele_gesehen"]
        self.aufrufe, self.setzen_verboten, self.code = [], False, "482913"
        self.ortssuche_fehler = False
        self.status_extra = {}
        self.lesen_fehler = None  # z. B. 503: beschädigte Datei mit Passwort und Zugangsdaten

    @web.middleware
    async def _schutz(self, request, handler):
        if request.path.startswith("/api/"):
            body = await request.json() if request.can_read_body else None
            self.aufrufe.append((request.method, request.path, body))
        if request.method == "POST" and request.headers.get("Origin", "") != self.basis:
            return _antwort(403, {"fehler": "Anfrage von fremder Seite abgelehnt."})
        offen = request.path in ("/api/anmelden", "/api/passwort-setzen", "/api/passwort-neu") \
            or not request.path.startswith("/api/")
        if not offen and request.cookies.get("sitzung") != COOKIE:
            return _antwort(403, {"fehler": "Bitte anmelden."})
        return await handler(request)

    async def _datei(self, request):
        name = request.match_info["name"]
        pfad = WEB / name
        if not re.fullmatch(r"[\w.-]+", name) or not pfad.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(pfad)

    async def _seite(self, _):
        return web.FileResponse(WEB / "einstellungen.html")

    async def _anmelden(self, request):
        if (await request.json()).get("passwort") != PASSWORT:
            return _antwort(403, {"fehler": "Falsches Passwort."})
        return _antwort(204, cookie=True)

    async def _setzen(self, request):
        if self.setzen_verboten:
            return _antwort(403, {"fehler": "Zum Einrichten bitte die Adresse wandanzeige.local oder die IP-Adresse der Wandanzeige verwenden (sie steht in der Geräteliste deines Routers)."})
        pw = (await request.json()).get("passwort")
        if not isinstance(pw, str) or not 8 <= len(pw) <= 200:
            return _antwort(400, {"fehler": "Das Passwort braucht 8 bis 200 Zeichen."})
        return _antwort(204, cookie=True)

    async def _neu(self, request):
        if (await request.json()).get("code") != self.code:
            return _antwort(403, {"fehler": "Der Code stimmt nicht oder ist abgelaufen."})
        return _antwort(204, cookie=True)

    async def _lesen(self, _):
        if self.lesen_fehler:
            return _antwort(self.lesen_fehler, {"fehler": "Die Datei mit Passwort und Zugangsdaten ist beschädigt. "
                                                         "Bitte neu einrichten, Anleitung in der Hilfe."})
        return web.json_response({"einstellungen": self.einstellungen, "geheimnisse": self.geheimnisse,
                                  "ziele_gesehen": self.ziele_gesehen})

    async def _speichern(self, request):
        teil = await request.json()
        pw = teil.pop("passwort", None)
        if "worker_url" in teil:  # wie einstellungen_api: erst die Adresse, dann das Passwort
            if teil["worker_url"] and not teil["worker_url"].startswith("wss://"):
                return _antwort(400, {"fehler": "worker_url: Die Adresse muss mit wss:// beginnen, zum Beispiel wss://x"})
            if pw != PASSWORT:
                return _antwort(403, {"fehler": "Falsches Passwort."})
        try:
            einst.pruefe(teil)
        except ValueError as x:
            return _antwort(400, {"fehler": str(x)})
        self.einstellungen.update(copy.deepcopy(teil))
        return web.json_response(self.einstellungen)

    async def _geheimnis(self, request):
        # wie einstellungen_api.geheimnis: 400 bei fremdem Namen, zu langem oder nicht druckbarem Wert
        name = request.match_info["name"]
        if name not in einst.GEHEIMNISSE or name in ("passwort_hash", "passwort_salz"):
            return _antwort(400, {"fehler": "Dieses Geheimnis gibt es nicht."})
        wert = (await request.json()).get("wert")
        wert = wert.strip() if isinstance(wert, str) else None
        if wert is None or len(wert) > WERT_MAX or not wert.isprintable():
            return _antwort(400, {"fehler": f"Bitte einen Text mit höchstens {WERT_MAX} Zeichen eingeben."})
        self.geheimnisse[name] = "gesetzt"
        return _antwort(204)

    async def _orte(self, request):
        if self.ortssuche_fehler:
            return _antwort(503, {"fehler": "Die Ortssuche geht gerade nicht. Bitte später noch einmal versuchen."})
        q = request.query.get("q", "").lower()
        return web.json_response([o for o in ORTE if q in o["name"].lower()])

    async def _status(self, _):
        return web.json_response({**STATUS, **self.status_extra})

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._schutz])
        app.router.add_get("/einstellungen", self._seite)
        app.router.add_get(r"/{name:einstellungen\.(?:css|js|webmanifest)}", self._datei)
        app.router.add_post("/api/anmelden", self._anmelden)
        app.router.add_post("/api/passwort-setzen", self._setzen)
        app.router.add_post("/api/passwort-neu", self._neu)
        app.router.add_get("/api/einstellungen", self._lesen)
        app.router.add_post("/api/einstellungen", self._speichern)
        app.router.add_post("/api/geheimnis/{name}", self._geheimnis)
        app.router.add_get("/api/ortssuche", self._orte)
        app.router.add_get("/api/status", self._status)
        return app


@pytest.fixture(scope="module")
def testseite():
    seite = Probeseite()
    loop = asyncio.new_event_loop()
    faden = threading.Thread(target=loop.run_forever, daemon=True)
    faden.start()
    runner = web.AppRunner(seite.app())

    async def start():
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        return runner.addresses[0][1]

    seite.basis = f"http://127.0.0.1:{asyncio.run_coroutine_threadsafe(start(), loop).result(10)}"
    yield seite
    asyncio.run_coroutine_threadsafe(runner.cleanup(), loop).result(10)
    loop.call_soon_threadsafe(loop.stop)
    faden.join(5)
    loop.close()


@pytest.fixture(scope="module")
def chromium():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        yield browser
        browser.close()


def _neue_seite(chromium, testseite, request, tmp_path, angemeldet):
    testseite.reset()
    kontext = chromium.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    if angemeldet:
        kontext.add_cookies([{"name": "sitzung", "value": COOKIE, "url": testseite.basis}])
    page = kontext.new_page()
    page.js_fehler, page.urls = [], []
    page.on("pageerror", lambda e: page.js_fehler.append(str(e)))
    # 403 beim ersten Abruf vor der Anmeldung ist erwartet und kein Fehler der Seite
    page.on("console", lambda m: m.type == "error" and "403" not in m.text and page.js_fehler.append(m.text))
    page.on("request", lambda r: page.urls.append(r.url))
    vorher = request.session.testsfailed
    yield page
    if request.session.testsfailed > vorher:
        bild = tmp_path / "fehlschlag.png"
        page.screenshot(path=str(bild))
        print(f"Screenshot: {bild}")
    kontext.close()


@pytest.fixture
def seite(chromium, testseite, request, tmp_path):
    """Angemeldet."""
    yield from _neue_seite(chromium, testseite, request, tmp_path, True)


@pytest.fixture
def abgemeldet(chromium, testseite, request, tmp_path):
    yield from _neue_seite(chromium, testseite, request, tmp_path, False)


def oeffne(page, testseite, name=None):
    page.goto(testseite.basis + "/einstellungen" + (f"#/{name}" if name else ""))
    page.wait_for_selector(f'section[data-seite="{name}"]' if name else "nav.menue")


def posts(testseite, pfad):
    return [b for m, p, b in testseite.aufrufe if m == "POST" and p == pfad]


def gespeichert(page):
    page.wait_for_selector("[role=status]:has-text('Gespeichert')")


# --- Anmeldung -----------------------------------------------------------------------
def test_anmelden_falsch_und_richtig(abgemeldet, testseite):
    page = abgemeldet
    page.goto(testseite.basis + "/einstellungen")
    page.get_by_label("Passwort", exact=True).fill("falsch-falsch")
    page.get_by_role("button", name="Anmelden").click()
    page.wait_for_function("document.querySelector('#login-fehler').textContent.trim() !== ''")
    assert page.locator("#login-fehler").inner_text() == "Falsches Passwort."
    page.get_by_label("Passwort", exact=True).fill(PASSWORT)
    page.get_by_role("button", name="Anmelden").click()
    page.wait_for_selector("nav.menue")
    assert page.locator("nav.menue a").count() == len(SEITEN) + 1  # dazu „Anzeige öffnen“


def test_ersteinrichtung_zeigt_servertext(abgemeldet, testseite):
    page = abgemeldet
    page.goto(testseite.basis + "/einstellungen")
    page.get_by_text("Zum ersten Mal hier?").click()
    testseite.setzen_verboten = True
    page.get_by_label("Neues Passwort", exact=True).fill(PASSWORT)
    page.get_by_role("button", name="Passwort festlegen").click()
    page.wait_for_selector("#login-fehler:has-text('wandanzeige.local')")
    testseite.setzen_verboten = False
    page.get_by_label("Neues Passwort", exact=True).fill("kurz")
    page.get_by_role("button", name="Passwort festlegen").click()
    page.wait_for_selector("#login-fehler:has-text('8 bis 200 Zeichen')")
    page.get_by_label("Neues Passwort", exact=True).fill(PASSWORT)
    page.get_by_role("button", name="Passwort festlegen").click()
    page.wait_for_selector("nav.menue")


def test_einmal_code_setzt_neues_passwort(abgemeldet, testseite):
    page = abgemeldet
    page.goto(testseite.basis + "/einstellungen")
    page.get_by_text("Passwort vergessen?").click()
    page.get_by_label("Code vom Bildschirm").fill("000000")
    page.get_by_label("Neues Passwort nach Code").fill(PASSWORT)
    page.get_by_role("button", name="Neues Passwort speichern").click()
    page.wait_for_selector("#login-fehler:has-text('Code')")
    page.get_by_label("Code vom Bildschirm").fill("482913")
    page.get_by_role("button", name="Neues Passwort speichern").click()
    page.wait_for_selector("nav.menue")
    assert posts(testseite, "/api/passwort-neu")[-1] == {"code": "482913", "passwort": PASSWORT}


def test_kein_zugriff_ausserhalb_heimnetz_zeigt_text(abgemeldet, testseite):
    page = abgemeldet
    page.route("**/api/einstellungen", lambda r: r.fulfill(
        status=403, content_type="application/json", body=json.dumps({"fehler": "Nur im Heimnetz erreichbar."})))
    page.goto(testseite.basis + "/einstellungen")
    page.wait_for_selector("#login-fehler:has-text('Nur im Heimnetz erreichbar.')")


# --- Umleitung zur Anzeige (PX4) -------------------------------------------------------
def _anzeige_dazu(page, testseite):
    """Echte Anzeige-Dateien neben der Probeseite; `/api/zustand` wie `server.py` erst nach dem Anmelden."""
    def datei(route):
        name = urlsplit(route.request.url).path[1:]
        route.fulfill(path=str(WEB / ("anzeige.html" if name == "anzeige" else name)))

    def zustand(route):
        if any(methode == "POST" for methode, _, _ in testseite.aufrufe):
            route.fulfill(path=str(VERTRAG / "anzeige_dashboard.json"))
        else:
            route.fulfill(status=403, body="Bitte anmelden.")
    page.route(re.compile(r"/(anzeige(\.css|\.js)?|schriften/Inter\.ttf)$"), datei)
    page.route("**/api/zustand", zustand)


def test_anzeige_ohne_sitzung_fuehrt_ueber_die_anmeldung_zurueck(abgemeldet, testseite):
    page = abgemeldet
    _anzeige_dazu(page, testseite)
    page.goto(testseite.basis + "/anzeige")  # Seite noch offen, Sitzung abgelaufen: 403 -> Anmeldung
    page.wait_for_url(testseite.basis + "/einstellungen?weiter=anzeige")
    page.get_by_label("Passwort", exact=True).fill(PASSWORT)
    page.get_by_role("button", name="Anmelden").click()
    page.wait_for_selector('body[data-ansicht="DASHBOARD"]', state="attached")
    assert page.url == testseite.basis + "/anzeige"
    assert page.js_fehler == []


def test_passwort_festlegen_fuehrt_zur_anzeige(abgemeldet, testseite):
    page = abgemeldet
    _anzeige_dazu(page, testseite)
    page.goto(testseite.basis + "/einstellungen?weiter=anzeige")
    page.get_by_text("Zum ersten Mal hier?").click()
    page.get_by_label("Neues Passwort", exact=True).fill(PASSWORT)
    page.get_by_role("button", name="Passwort festlegen").click()
    page.wait_for_url(testseite.basis + "/anzeige")


@pytest.mark.parametrize("weiter", ["https://fremd.example.invalid/", "//fremd.example.invalid", "/anzeige", "Anzeige",
                                    "javascript:alert(1)", "x&weiter=anzeige"])
def test_weiter_kennt_nur_anzeige(abgemeldet, testseite, weiter):
    page = abgemeldet
    page.goto(f"{testseite.basis}/einstellungen?weiter={weiter}")
    page.get_by_label("Passwort", exact=True).fill(PASSWORT)
    page.get_by_role("button", name="Anmelden").click()
    page.wait_for_selector("nav.menue")
    assert urlsplit(page.url).path == "/einstellungen"
    assert all(u.startswith(testseite.basis) for u in page.urls)


# --- Handy: Layout, Bedienbarkeit ----------------------------------------------------
JS_ZU_KLEIN = """() => [...document.querySelectorAll('button, input, select, textarea, a.menuepunkt, summary')]
  .filter(e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden')
  .map(e => [e.tagName + (e.id ? '#' + e.id : '') + ' ' + (e.textContent || e.name || e.type).trim().slice(0, 20),
             Math.round(e.getBoundingClientRect().height)])
  .filter(([, h]) => h < 44)"""


def test_menue_gross_genug(seite, testseite):
    oeffne(seite, testseite)
    assert seite.evaluate(JS_ZU_KLEIN) == []


@pytest.mark.parametrize("name", SEITEN)
def test_handy_kein_waagrechtes_scrollen_und_grosse_ziele(seite, testseite, name):
    oeffne(seite, testseite, name)
    seite.wait_for_timeout(200)
    breite = seite.evaluate("() => [document.scrollingElement.scrollWidth, innerWidth]")
    assert breite[0] <= breite[1], breite
    assert seite.evaluate(JS_ZU_KLEIN) == []
    assert seite.js_fehler == []


def test_nur_die_vier_dateien_und_keine_fremden_adressen(seite, testseite):
    oeffne(seite, testseite)
    for n in SEITEN:
        seite.goto(testseite.basis + f"/einstellungen#/{n}")
        seite.wait_for_selector(f'section[data-seite="{n}"]')
    seite.wait_for_timeout(200)
    for u in seite.urls:
        t = urlsplit(u)
        assert u.startswith(testseite.basis), u
        assert t.path in ERLAUBTE_DATEIEN or t.path.startswith("/api/"), u
    assert seite.js_fehler == []


def test_alle_felder_haben_beschriftung(seite, testseite):
    js = """() => [...document.querySelectorAll('input, select')].filter(e => e.type !== 'hidden')
      .filter(e => !(e.labels && e.labels.length) && !e.getAttribute('aria-label')).map(e => e.outerHTML.slice(0, 80))"""
    for n in SEITEN:
        oeffne(seite, testseite, n)
        seite.wait_for_timeout(150)
        assert seite.evaluate(js) == [], n


def test_manifest_verlinkt_und_gueltig(seite, testseite):
    oeffne(seite, testseite)
    href = seite.locator('link[rel="manifest"]').get_attribute("href")
    m = json.loads(seite.request.get(testseite.basis + "/" + href.lstrip("/")).text())
    assert m["start_url"] == "/einstellungen" and m["display"] == "standalone" and m["name"]
    assert seite.locator('meta[name="viewport"]').count() == 1


# --- Speichern -----------------------------------------------------------------------
def test_speichern_schickt_nur_das_geaenderte(seite, testseite):
    oeffne(seite, testseite, "wege")
    seite.get_by_label("Minuten zu Fuß bis zum Bahnsteig").fill("8")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{"fussweg_min": 8}]
    assert testseite.einstellungen["fussweg_min"] == 8
    assert seite.get_by_label("Minuten zu Fuß bis zum Bahnsteig").input_value() == "8"


@pytest.mark.parametrize("schluessel, beschriftung, start", [
    ("ansicht_abfahrten_min", "Abfahrten auf Zuruf sichtbar (Minuten)", 25),
    ("ansicht_route_min", "Route ohne neuen Befehl sichtbar (Minuten)", 120),
    ("route_nach_abfahrt_min", "Route nach der Abfahrt noch sichtbar (Minuten)", 5)])
def test_dauer_der_ansichten(seite, testseite, schluessel, beschriftung, start):  # D-102, D-107
    oeffne(seite, testseite, "wege")
    feld = seite.get_by_label(beschriftung)
    assert feld.input_value() == str(start)
    feld.fill(str(start + 2))
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{schluessel: start + 2}]


def test_nichts_geaendert_schickt_nichts(seite, testseite):
    oeffne(seite, testseite, "wege")
    seite.get_by_role("button", name="Speichern").click()
    seite.wait_for_selector("[role=status]:has-text('Nichts geändert')")
    assert posts(testseite, "/api/einstellungen") == []


def test_fehler_400_steht_am_feld(seite, testseite):
    oeffne(seite, testseite, "wege")
    feld = seite.get_by_label("Minuten zu Fuß bis zum Bahnsteig")
    feld.fill("-1")
    seite.get_by_role("button", name="Speichern").click()
    seite.wait_for_selector('[data-feld="fussweg_min"] .fehler:has-text("ganze Zahl")')
    assert feld.get_attribute("aria-invalid") == "true"
    assert seite.locator('[data-feld="fussweg_min"] .fehler').get_attribute("role") == "alert"
    assert testseite.einstellungen["fussweg_min"] == 5
    feld.fill("6")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert seite.locator('[data-feld="fussweg_min"] .fehler').inner_text() == ""


def test_geheimnis_gesetzt_leer_und_nach_speichern_leer(seite, testseite):
    oeffne(seite, testseite, "kalender")
    assert seite.locator('[data-geheimnis-status="ics_1"]').inner_text() == "gesetzt"
    assert seite.locator('input[data-geheimnis="ics_1"]').input_value() == ""
    assert not seite.locator('input[data-geheimnis="ics_1"]').is_visible()
    assert seite.locator('[data-geheimnis-status="ics_2"]').inner_text() == "leer"
    eingabe = seite.locator('input[data-geheimnis="ics_2"]')
    assert eingabe.get_attribute("type") == "password"
    eingabe.fill("https://beispiel.invalid/test-token-123.ics")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/geheimnis/ics_2") == [{"wert": "https://beispiel.invalid/test-token-123.ics"}]
    assert posts(testseite, "/api/einstellungen") == []
    assert seite.locator('input[data-geheimnis="ics_2"]').input_value() == ""
    assert seite.locator('[data-geheimnis-status="ics_2"]').inner_text() == "gesetzt"
    assert "test-token-123" not in seite.content()
    seite.locator('[data-ersetzen="ics_1"]').click()
    assert seite.locator('input[data-geheimnis="ics_1"]').is_visible()


def test_geheimnis_400_steht_am_feld_mit_aria(seite, testseite):
    oeffne(seite, testseite, "kalender")
    eingabe = seite.locator('input[data-geheimnis="ics_2"]')
    fehler_id = eingabe.get_attribute("aria-describedby")
    assert fehler_id and seite.locator(f'[data-feld="ics_2"] .fehler#{fehler_id}').count() == 1
    eingabe.fill("x" * (WERT_MAX + 1))
    seite.get_by_role("button", name="Speichern").click()
    seite.wait_for_selector(f'[data-feld="ics_2"] .fehler:has-text("höchstens {WERT_MAX}")')
    assert eingabe.get_attribute("aria-invalid") == "true"
    assert seite.locator(".seitenfehler").inner_text() == ""
    assert testseite.geheimnisse["ics_2"] == "leer"


def test_fehler_bei_umlaut_und_punkt_im_favoritennamen_steht_am_feld(seite, testseite):
    schlecht = {"name": "Beispielstadt", "lat": "x", "lon": None, "stop_id": ""}
    testseite.einstellungen["favoriten"]["Café"] = schlecht
    testseite.einstellungen["favoriten"]["Dr. Müller"] = dict(schlecht)
    oeffne(seite, testseite, "favoriten")
    seite.get_by_role("button", name="Arbeit entfernen").click()
    seite.get_by_role("button", name="Speichern").click()
    seite.wait_for_selector('[data-feld="favoriten"] .fehler:has-text("Zahl von -90 bis 90 oder leer erwartet")')
    assert seite.locator(".seitenfehler").inner_text() == ""


# --- Verbindungen --------------------------------------------------------------------------
@pytest.mark.parametrize("name,vorher", [("db_client_id", "leer"), ("db_api_key", "leer"), ("pi_schluessel", "gesetzt")])
def test_verbindungen_geheimnisfelder(seite, testseite, name, vorher):
    oeffne(seite, testseite, "verbindungen")
    assert seite.locator(f'[data-geheimnis-status="{name}"]').inner_text() == vorher
    assert seite.locator(f'[data-feld="{name}"] .hinweis').inner_text().strip() != ""
    eingabe = seite.locator(f'input[data-geheimnis="{name}"]')
    assert eingabe.get_attribute("type") == "password" and eingabe.input_value() == ""
    if vorher == "gesetzt":
        assert not eingabe.is_visible()
        seite.locator(f'[data-ersetzen="{name}"]').click()
    eingabe.fill(f"test-token-123-{name}")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, f"/api/geheimnis/{name}") == [{"wert": f"test-token-123-{name}"}]
    assert posts(testseite, "/api/einstellungen") == []
    assert seite.locator(f'[data-geheimnis-status="{name}"]').inner_text() == "gesetzt"
    assert seite.locator(f'input[data-geheimnis="{name}"]').input_value() == ""
    assert "test-token-123" not in seite.content()


def test_verbindungen_quellen_schickt_nur_das_geaenderte(seite, testseite):
    oeffne(seite, testseite, "verbindungen")
    assert seite.get_by_label("Quelle für Zug-Abfahrten").input_value() == "openboards"
    assert seite.get_by_label("Quelle für Bus-Abfahrten").input_value() == "transitous"
    seite.get_by_label("Quelle für Bus-Abfahrten").select_option("openboards")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{"abfahrten_quellen": {"zug": "openboards", "bus": "openboards"}}]


def test_verbindungen_station_und_heimat(seite, testseite):
    oeffne(seite, testseite, "verbindungen")
    seite.get_by_label("Name der Station bei OpenBoards").fill("Beispielhausen Bahnhof")
    seite.get_by_label("Heimatstation suchen").fill("Nord")
    seite.get_by_role("button", name="Suchen").click()
    seite.get_by_role("button", name="Beispielstadt Nord").click()
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{"openboards_station": "Beispielhausen Bahnhof", "heimat": ORTE[1]}]


def test_widgets_reihenfolge_pfeil_und_schalter(seite, testseite):
    oeffne(seite, testseite, "anzeige")
    seite.get_by_role("button", name="Kalender nach oben").click()
    seite.get_by_role("switch", name="To-dos anzeigen").click()
    seite.get_by_label("Größe von Uhr").select_option("mittel")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{"widgets": [
        {"art": "kalender", "an": True, "groesse": "mittel"},
        {"art": "uhr", "an": True, "groesse": "mittel"},
        {"art": "todos", "an": False, "groesse": "mittel"}]}]


def test_kanaele_schalter_und_geraete(seite, testseite):
    oeffne(seite, testseite, "warnungen")
    seite.get_by_role("switch", name="Lampen", exact=True).click()
    seite.get_by_label("Geräte-ID des Lautsprechers (Speaker bei Voice Monkey)").fill("Küche")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{
        "kanaele": {"bildschirm": True, "handy": True, "lampen": False, "ansage": True},
        "voice_monkey_geraete": {"lampen": "", "ansage": "Küche"}}]


def test_linien_komma_liste(seite, testseite):
    oeffne(seite, testseite, "linien")
    assert seite.get_by_label("Linien").input_value() == "S9, 999"
    seite.get_by_label("Linien").fill("S9, 999,  X1 ")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{"linien": ["S9", "999", "X1"]}]


def test_schlaf_zeiten_und_feiertage(seite, testseite):
    oeffne(seite, testseite, "schlaf")
    seite.get_by_label("Schlafen ab").fill("00:30")
    seite.get_by_role("switch", name="Mariä Himmelfahrt (15. August) als Feiertag").click()
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{"schlaf_ab": "00:30", "mariae_himmelfahrt": True}]


def test_kalender_name_und_farbe(seite, testseite):
    oeffne(seite, testseite, "kalender")
    seite.get_by_label("Name von Kalender 2").fill("Familie")
    seite.get_by_label("Farbe von Kalender 1").fill("#112233")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{"kalender": [
        {"name": "Kalender 1", "farbe": "#112233"}, {"name": "Familie", "farbe": "#d98a4a"}]}]


def test_todos_projekt_und_token(seite, testseite):
    oeffne(seite, testseite, "todos")
    seite.get_by_label("Name der Aufgabenliste").fill("Wand")
    seite.locator('input[data-geheimnis="todoist_token"]').fill("test-token-123")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{"todoist_projekt": "Wand"}]
    assert posts(testseite, "/api/geheimnis/todoist_token") == [{"wert": "test-token-123"}]


# --- Ortssuche: feste Fahrten, Favoriten -----------------------------------------------
def test_feste_fahrt_mit_ortssuche(seite, testseite):
    oeffne(seite, testseite, "fahrten")
    seite.get_by_role("button", name="Fahrt hinzufügen").click()
    seite.get_by_label("Name der Fahrt").nth(1).fill("Sport")
    seite.get_by_label("Ziel suchen").nth(1).fill("Nord")
    seite.get_by_role("button", name="Suchen").nth(1).click()
    seite.get_by_role("button", name="Beispielstadt Nord").click()
    seite.get_by_role("button", name="Sa").nth(1).click()
    seite.get_by_label("Uhrzeit der Fahrt").nth(1).fill("18:15")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    neu = posts(testseite, "/api/einstellungen")[0]["feste_fahrten"]
    assert len(neu) == 2 and neu[0]["name"] == "Arbeit"
    assert neu[1] == {"name": "Sport", "wochentage": [0, 1, 2, 3, 4, 5], "zeit": "18:15", "ankunft": False,
                      "ziel": ORTE[1]}


def test_feste_fahrt_ohne_ziel_wird_nicht_gesendet(seite, testseite):
    oeffne(seite, testseite, "fahrten")
    seite.get_by_role("button", name="Fahrt hinzufügen").click()
    seite.get_by_role("button", name="Speichern").click()
    seite.wait_for_selector('[data-feld="feste_fahrten"] .fehler:has-text("Ziel")')
    assert posts(testseite, "/api/einstellungen") == []


def test_ortssuche_keine_treffer_und_fehlertext(seite, testseite):
    oeffne(seite, testseite, "fahrten")
    seite.get_by_label("Ziel suchen").first.fill("Nirgendwo")
    seite.get_by_role("button", name="Suchen").first.click()
    seite.wait_for_selector("text=Nichts gefunden")
    testseite.ortssuche_fehler = True
    seite.get_by_role("button", name="Suchen").first.click()
    seite.wait_for_selector("text=Die Ortssuche geht gerade nicht")


def test_favorit_hinzufuegen_und_entfernen(seite, testseite):
    oeffne(seite, testseite, "favoriten")
    seite.get_by_label("Ziel suchen").fill("Mitte")
    seite.get_by_role("button", name="Suchen").click()
    seite.get_by_role("button", name="Beispielstadt Mitte").click()
    seite.wait_for_selector('[data-feld="favoriten"] .fehler:has-text("Name")')  # erst Name nötig
    seite.get_by_label("Name des Favoriten").fill("Oma")
    seite.get_by_role("button", name="Beispielstadt Mitte").click()
    seite.get_by_role("button", name="Arbeit entfernen").click()
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{"favoriten": {"Oma": ORTE[0]}}]


# --- Status, Sicherung -----------------------------------------------------------------
def test_status_zeigt_quellen_kontingente_bruecke(seite, testseite):
    oeffne(seite, testseite, "status")
    seite.wait_for_selector("text=Abfahrten")
    text = seite.locator('section[data-seite="status"]').inner_text()
    assert "Kalender" in text and "12 von 200" in text and "verbunden" in text.lower()
    assert seite.locator('[data-ok="false"]').count() >= 1  # gestörte Quelle, nicht nur Farbe


def test_sicherung_zeigt_letzte(seite, testseite):
    oeffne(seite, testseite, "sicherung")
    seite.wait_for_selector("[data-sicherung]")
    assert "2027" in seite.locator("[data-sicherung]").inner_text()


# --- A4.4: Rückmeldung im Bild, Kontrast, Bedienhilfen, Erklärungen, Hilfe, Pause --------------------------
def _hell(rgb):
    k = [int(x) / 255 for x in re.findall(r"\d+", rgb)[:3]]
    k = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in k]
    return 0.2126 * k[0] + 0.7152 * k[1] + 0.0722 * k[2]


def _kontrast(a, b):
    x, y = sorted((_hell(a), _hell(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


def test_gespeichert_liegt_nach_dem_tippen_im_fenster(seite, testseite):
    oeffne(seite, testseite, "verbindungen")
    assert seite.evaluate("document.scrollingElement.scrollHeight") > 844  # lange Seite
    seite.get_by_label("Name der Station bei OpenBoards").fill("Musterhausen")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    seite.wait_for_timeout(300)
    box = seite.locator("[role=status]:has-text('Gespeichert')").bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= 844, box


def test_nach_fehler_wird_das_feld_fokussiert(seite, testseite):
    oeffne(seite, testseite, "wege")
    seite.get_by_label("Minuten zu Fuß bis zum Bahnsteig").fill("-5")
    seite.get_by_role("button", name="Speichern").click()
    seite.wait_for_selector('[data-feld="fussweg_min"] .fehler:not(:empty)')
    assert seite.evaluate("document.activeElement.dataset.key") == "fussweg_min"


def test_eingabefelder_haben_kontrast_rand_und_ruhige_bedienung(seite, testseite):
    oeffne(seite, testseite, "linien")
    f = seite.evaluate("""() => { const e = document.querySelector('input[type=text]'), s = getComputedStyle(e);
      return [s.borderTopColor, s.backgroundColor, getComputedStyle(document.body).backgroundColor,
              getComputedStyle(document.querySelector('button, a.knopf')).touchAction,
              getComputedStyle(document.documentElement).fontSize] }""")
    assert _kontrast(f[0], f[1]) >= 3 and _kontrast(f[0], f[2]) >= 3, f
    assert f[3] == "manipulation"
    assert "112.5%" in (WEB / "einstellungen.css").read_text(encoding="utf-8")  # folgt der Handy-Schriftgröße


def test_schalter_ohne_bewegung_bei_reduzierter_animation(seite, testseite):
    seite.emulate_media(reduced_motion="reduce")
    oeffne(seite, testseite, "schlaf")
    d = seite.evaluate("getComputedStyle(document.querySelector('input.schalter'), '::after').transitionDuration")
    assert d in ("0s", "0.001s", "1e-05s"), d


def test_felder_haben_name_und_hinweis_verknuepft(seite, testseite):
    oeffne(seite, testseite, "linien")
    r = seite.evaluate("""() => { const e = document.querySelector('[data-key=linien]');
      return [e.name, e.getAttribute('aria-describedby').split(' ').map(i => document.getElementById(i)?.className)] }""")
    assert r[0] == "linien" and "hinweis" in r[1], r


def test_verbindungen_erklaert_fachbegriffe(seite, testseite):
    oeffne(seite, testseite, "verbindungen")
    t = seite.locator('section[data-seite="verbindungen"]').inner_text()
    for erklaerung in ["wie ein Benutzername", "wie ein Passwort", "Anmeldeseite der Bahn für Entwickler",
                       "kostenloser Vermittler im Internet", "Geheimwort"]:
        assert erklaerung in t, erklaerung


def test_hilfe_erklaert_beschaedigte_datei(seite, testseite):
    oeffne(seite, testseite, "hilfe")
    t = seite.locator('section[data-seite="hilfe"]').inner_text()
    assert "Datei mit Passwort und Zugangsdaten beschädigt" in t
    # nur das echte Verhalten: kein Einmal-Code, keine Sicherung der Geheimnisse, keine Dateinamen (Design §12)
    assert "Zum ersten Mal hier?" in t and "QR-Code" in t and "WIEDERHERSTELLEN" in t and "SSH" in t and "Laptop" not in t
    # ohne Pi-Schlüssel gibt es keine Brücke, also keinen Weg über Alexa; der QR-Code kommt von der Wand selbst (kern K2 c)
    assert "Alexa" not in t.split("Trage danach")[0]
    assert "Alexa-Verbindung" in t and "Verbindungen" in t
    for verboten in ["Sicherung", "Einmal-Code", "geheimnisse.json", "Karte"]:
        assert verboten not in t, verboten
    assert "Finde zuerst die IP-Adresse" in t and "Geräteliste deines Routers" in t and "unter dem QR-Code" not in t
    # die Adressen passen zu dem Anschluss, über den die Seite gerade offen ist (Pi 8080, ESP32 keiner)
    port = urlsplit(testseite.basis).port
    assert f"http://<IP-Adresse>:{port}/einstellungen" in t and "8080" not in t and "hostname" not in t


def _als_esp32(page):
    """Das Abbild für den ESP32 kennzeichnet die Seite (aufspielen.py); hier geschieht das unterwegs."""
    def seite(route):
        html = (WEB / "einstellungen.html").read_text(encoding="utf-8")
        assert '<html lang="de">' in html
        route.fulfill(body=html.replace('<html lang="de">', '<html lang="de" data-geraet="esp32">'), content_type="text/html")
    page.route(re.compile(r"^http://[^/]+/einstellungen(#.*)?$"), seite)


def test_texte_am_esp32(abgemeldet, testseite):
    page = abgemeldet
    _als_esp32(page)
    page.goto(testseite.basis + "/einstellungen")  # noch nicht angemeldet
    page.get_by_text("Zum ersten Mal hier?").click()
    t = page.locator("main").inner_text()
    assert f"http://wandanzeige.local:{urlsplit(testseite.basis).port}/einstellungen" in t and "Geräteliste deines Routers" in t
    testseite.lesen_fehler = 503
    page.goto("about:blank")
    page.goto(testseite.basis + "/einstellungen#/hilfe")
    hilfe = page.locator('section[data-seite="hilfe"]').inner_text()
    assert "Schließe das Gerät an den Laptop an und lass Claude es neu aufspielen. Deine Einstellungen bleiben erhalten." in hilfe
    assert "Zum ersten Mal hier?" in hilfe and "Ohne den Schlüssel für die Alexa-Verbindung bleibt Alexa stumm." in hilfe
    for wort in ("SSH", "hostname", "8080", " Pi ", "Tastatur"):
        assert wort not in t + hilfe, wort


def test_menue_link_zur_anzeige(seite, testseite):
    oeffne(seite, testseite)
    assert seite.get_by_role("link", name="Anzeige öffnen").get_attribute("href").endswith("/anzeige")


def test_pixoo_und_linien_hilfetexte(seite, testseite):
    oeffne(seite, testseite, "pixoo")
    t = seite.locator('section[data-seite="pixoo"]').inner_text()
    for text in ["höchstens 90 empfohlen; bei 100 sind Abstürze gemeldet", "Nur falls das Gerät einen Token verlangt",
                 "Groß-/Kleinschreibung zählt"]:
        assert text in t, text


def test_hilfe_ist_auch_bei_beschaedigter_datei_erreichbar(seite, testseite):
    testseite.lesen_fehler = 503
    seite.goto(testseite.basis + "/einstellungen")
    seite.get_by_role("alert").wait_for()
    seite.get_by_role("link", name="Hilfe öffnen").click()
    seite.wait_for_selector('section[data-seite="hilfe"]')
    assert "Datei mit Passwort und Zugangsdaten beschädigt" in seite.locator('section[data-seite="hilfe"]').inner_text()
    seite.get_by_role("link", name="Zurück").click()  # zurück zum Fehlersatz, kein leeres Bild
    seite.get_by_role("link", name="Hilfe öffnen").wait_for()
    seite.goto("about:blank")  # sonst wechselt nur das Fragment und die Seite lädt nicht neu
    seite.goto(testseite.basis + "/einstellungen#/hilfe")  # auch direkt über die Adresse
    seite.wait_for_selector('section[data-seite="hilfe"]')


def test_status_zeigt_laufende_pause_und_hinweis(seite, testseite):
    testseite.status_extra = {"pausen": {"urlaub_bis": "2027-03-10"}, "hinweise": ["Die Einstellungen waren kaputt."]}
    oeffne(seite, testseite, "status")
    seite.wait_for_selector("text=Abfahrten")
    t = seite.locator('section[data-seite="status"]').inner_text()
    assert "Pause: Urlaub bis 10.03.2027" in t and "Die Einstellungen waren kaputt." in t
    testseite.status_extra = {"pausen": {"keine_fahrt_am": "2027-03-11"}}
    oeffne(seite, testseite, "sicherung")
    oeffne(seite, testseite, "status")
    seite.wait_for_selector("text=Pause: keine Fahrt am 11.03.2027")
    testseite.status_extra = {"pausen": {}}
    oeffne(seite, testseite, "sicherung")
    oeffne(seite, testseite, "status")
    seite.wait_for_selector("text=Abfahrten")
    assert "Pause:" not in seite.locator('section[data-seite="status"]').inner_text()


def test_status_zeigt_nie_null_text(seite, testseite):
    for extra in [{"pausen": {}}, {}, {"pausen": {"urlaub_bis": "2027-03-10"}}, {"pausen": {"keine_fahrt_am": "2027-03-11"}}]:
        testseite.status_extra = extra
        oeffne(seite, testseite, "sicherung")
        oeffne(seite, testseite, "status")
        seite.wait_for_selector("text=Abfahrten")
        assert "null" not in seite.locator('section[data-seite="status"]').inner_text(), extra


# --- PX3: Pixoo-Anzeige --------------------------------------------------------------------------
def test_pixoo_seite_speichert_ip_und_zeigt_fehler_am_feld(seite, testseite):
    oeffne(seite, testseite, "pixoo")
    seite.get_by_label("IP-Adresse des Pixoo").fill("192.168.1.50")
    seite.get_by_role("button", name="Zeile hinzufügen").click()
    seite.get_by_label("Ziel 1", exact=True).fill("Musterhausen")
    seite.get_by_label("Kürzel 1", exact=True).fill("MUS")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    geholt = seite.evaluate("async () => (await (await fetch('/api/einstellungen')).json()).einstellungen.pixoo")
    assert geholt["ip"] == "192.168.1.50" and geholt["kuerzel"] == {"Musterhausen": "MUS"}
    assert seite.get_by_label("Kürzel 1", exact=True).input_value() == "MUS"

    seite.get_by_label("IP-Adresse des Pixoo").fill("999.1.1.1")
    seite.get_by_role("button", name="Speichern").click()
    seite.wait_for_selector('[data-feld="pixoo.ip"] .fehler:has-text("IP-Adresse")')
    assert testseite.einstellungen["pixoo"]["ip"] == "192.168.1.50"
    assert seite.js_fehler == [] or all("400" in f for f in seite.js_fehler)


def test_pixoo_token_ist_ein_geheimnisfeld(seite, testseite):
    oeffne(seite, testseite, "pixoo")
    seite.locator('input[data-geheimnis="pixoo_token"]').fill("12345")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/geheimnis/pixoo_token") == [{"wert": "12345"}]
    assert posts(testseite, "/api/einstellungen") == []
    assert seite.locator('[data-geheimnis-status="pixoo_token"]').inner_text() == "gesetzt"


@pytest.mark.parametrize("ok, marke", [(True, "Gerade nicht benötigt"), (False, "Gestört")])
def test_status_nicht_benoetigte_quelle(seite, testseite, ok, marke):
    testseite.status_extra = {"quellen": [{"name": "pixoo", "titel": "Pixoo-Anzeige", "ok": ok,
                                           "benoetigt": False, "letzter_erfolg": None}]}
    oeffne(seite, testseite, "status")
    zeile = seite.locator('section[data-seite="status"] li:has-text("Pixoo-Anzeige")')
    zeile.wait_for()
    assert zeile.locator(".ok-aus").inner_text() == marke


# --- EB5: Wetter und ausgeblendete Ziele -----------------------------------------------------
def test_wetter_und_ziele_ankreuzen_speichern_neu_laden(seite, testseite):
    oeffne(seite, testseite, "verbindungen")
    wetter = seite.get_by_label("Wetter anzeigen")
    assert wetter.is_checked() and seite.get_by_text("auf etwa 10 km gerundet").is_visible()
    ziel = seite.get_by_label("Testdorf", exact=True)
    assert not ziel.is_checked() and not seite.get_by_label("Beispielstadt", exact=True).is_checked()
    wetter.uncheck()
    ziel.check()
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{"wetter": False, "ziele_ausblenden": ["Testdorf"]}]
    testseite.ziele_gesehen = ["Beispielstadt"]  # das ausgeblendete Ziel wurde gerade nicht gesehen
    seite.reload()
    seite.wait_for_selector('section[data-seite="verbindungen"]')
    assert not seite.get_by_label("Wetter anzeigen").is_checked()
    assert seite.get_by_label("Testdorf", exact=True).is_checked()
    seite.get_by_role("button", name="Speichern").click()
    seite.wait_for_selector("[role=status]:has-text('Nichts geändert')")


def test_ziele_leer_und_nur_als_text(seite, testseite):
    testseite.ziele_gesehen = []
    oeffne(seite, testseite, "verbindungen")
    assert seite.get_by_text("Hier stehen Ziele, sobald einmal Abfahrten angezeigt wurden.").is_visible()
    testseite.ziele_gesehen = ["<img src=x onerror=alert(1)>"]
    seite.reload()
    seite.wait_for_selector('section[data-seite="verbindungen"]')
    assert seite.get_by_label("<img src=x onerror=alert(1)>", exact=True).count() == 1
    assert seite.locator("section img").count() == 0 and not seite.js_fehler


# --- Nur wenn /api/status es meldet (ESP32): Sicherung als Datei, Protokoll --------------------------------------
def test_ohne_meldung_keine_knoepfe_und_kein_protokoll(seite, testseite):
    oeffne(seite, testseite, "sicherung")
    seite.wait_for_selector("[data-sicherung]")
    assert seite.locator("input[type=file]").count() == 0 and seite.get_by_role("link", name="Sicherung herunterladen").count() == 0
    oeffne(seite, testseite, "status")
    seite.wait_for_selector("text=Abfahrten")
    assert seite.get_by_role("heading", name="Protokoll").count() == 0


def test_sicherung_als_datei_laden_und_einspielen(seite, testseite):
    testseite.status_extra = {"sicherung_als_datei": True}
    antworten, fragen = [], []

    def sicherung(route):
        if route.request.method == "GET":
            route.fulfill(status=200, body='{"art": "syn"}', headers={
                "Content-Type": "application/json", "Content-Disposition": 'attachment; filename="wandanzeige-sicherung.json"'})
            return
        antworten.append(route.request.post_data_json)
        status, inhalt = (200, {"hinweise": ["Worker bleibt."]}) if antworten[-1].get("art") == "syn" else (400, {"fehler": "Fremde Datei."})
        testseite.einstellungen["fussweg_min"] = 41
        route.fulfill(status=status, content_type="application/json", body=json.dumps(inhalt))
    seite.route("**/api/sicherung", sicherung)
    seite.on("dialog", lambda d: (fragen.append(d.message), d.accept() if len(fragen) > 1 else d.dismiss()))
    oeffne(seite, testseite, "sicherung")
    with seite.expect_download() as laden:
        seite.get_by_role("link", name="Sicherung herunterladen").click()
    assert laden.value.suggested_filename == "wandanzeige-sicherung.json"
    t = seite.locator('section[data-seite="sicherung"]').inner_text()
    assert "Letzte Sicherung" not in t and "Gestört" not in t and "nie gesichert" in t  # hier sichert nichts von selbst

    def einspielen(text):
        seite.get_by_label("Sicherungsdatei").set_input_files({"name": "s.json", "mimeType": "application/json", "buffer": text.encode()})
        seite.get_by_role("button", name="Einspielen").click()
    seite.get_by_role("button", name="Einspielen").click()
    seite.wait_for_selector("[role=alert]:has-text('Bitte wähle zuerst eine Datei aus.')")
    einspielen("{kaputt")
    seite.wait_for_selector("[role=alert]:has-text('Das ist keine Sicherung der Wandanzeige.')")
    with seite.expect_event("dialog"):
        einspielen('{"art": "syn"}')  # Rückfrage verneint
    assert len(fragen) == 1 and "ersetz" in fragen[0] and antworten == []
    einspielen('{"art": "fremd"}')
    seite.wait_for_selector("[role=alert]:has-text('Fremde Datei.')")
    einspielen('{"art": "syn", "x": "Müll"}')
    seite.wait_for_selector("[role=status]:has-text('Eingespielt. Worker bleibt.')")
    assert seite.get_by_role("alert").inner_text() == "" and antworten[-1] == {"art": "syn", "x": "Müll"}
    seite.get_by_role("link", name="Zurück").click()
    seite.get_by_role("link", name="Wege", exact=True).click()
    assert seite.get_by_label("Minuten zu Fuß bis zum Bahnsteig").input_value() == "41"  # neue Werte, nicht die alten
    assert seite.js_fehler == [m for m in seite.js_fehler if "400" in m]


def test_status_zeigt_das_protokoll_nur_als_text(seite, testseite):
    testseite.status_extra = {"sicherung_als_datei": True, "protokoll": ["2027-01-04 Zeile 1", "<img src=x onerror=alert(1)>"]}
    oeffne(seite, testseite, "status")
    seite.get_by_role("heading", name="Protokoll").wait_for()
    assert seite.locator("pre").inner_text() == "2027-01-04 Zeile 1\n<img src=x onerror=alert(1)>"
    assert seite.locator("section img").count() == 0 and not seite.js_fehler


def test_reihenfolge_der_schluessel_ist_keine_aenderung(seite, testseite):
    e = testseite.einstellungen
    e["pixoo"] = dict(reversed(list(e["pixoo"].items())))
    e["pixoo"]["kuerzel"] = {"Testdorf": "TD", "Musterhausen": "MH"}
    e["kanaele"] = dict(reversed(list(e["kanaele"].items())))
    for name in ("pixoo", "warnungen"):
        oeffne(seite, testseite, name)
        seite.get_by_role("button", name="Speichern").click()
        seite.wait_for_selector("[role=status]:has-text('Nichts geändert')")
    seite.get_by_label("Handy", exact=True).click()
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert len(posts(testseite, "/api/einstellungen")) == 1


# --- Adresse der Alexa-Verbindung: nur mit Passwort zu ändern -------------------------------------------------
WORKER = "Adresse der Alexa-Verbindung (Worker)"
WORKER_PW = "Dein Passwort für diese Seite"


def test_gespeicherte_worker_adresse_mit_leerzeichen_sperrt_die_seite_nicht(seite, testseite):
    testseite.einstellungen["worker_url"] = "wss://alt.example/pi "  # läuft: die Brücke schneidet den Rand ab
    oeffne(seite, testseite, "verbindungen")
    seite.get_by_label("Name der Station bei OpenBoards").fill("Musterhausen")
    seite.get_by_role("button", name="Speichern").click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{"openboards_station": "Musterhausen"}]


def test_worker_adresse_verlangt_das_passwort_nur_bei_aenderung(seite, testseite):
    testseite.einstellungen["worker_url"] = "wss://alt.example/pi"
    oeffne(seite, testseite, "verbindungen")
    feld, pw = seite.get_by_label(WORKER, exact=True), seite.get_by_label(WORKER_PW, exact=True)
    assert feld.input_value() == "wss://alt.example/pi" and not pw.is_visible() and pw.input_value() == ""
    namen = seite.locator('section[data-seite="verbindungen"] [data-feld]').evaluate_all("fs => fs.map(f => f.dataset.feld)")
    assert namen[-3:] == ["worker_url", "worker_passwort", "pi_schluessel"]
    speichern = seite.get_by_role("button", name="Speichern")
    seite.get_by_label("Name der Station bei OpenBoards").fill("Musterhausen")
    speichern.click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen") == [{"openboards_station": "Musterhausen"}]  # ohne Änderung kein Passwort

    feld.fill("wss://neu.example/pi")
    assert pw.is_visible() and pw.get_attribute("type") == "password" and pw.get_attribute("autocomplete") == "new-password"
    feld.fill("wss://alt.example/pi ")
    assert not pw.is_visible()  # wieder die alte
    feld.fill(" wss://neu.example/pi ")
    speichern.click()
    seite.wait_for_selector('[data-feld="worker_passwort"] .fehler:has-text("Passwort")')
    assert len(posts(testseite, "/api/einstellungen")) == 1  # nichts geschickt
    pw.fill("falsch-falsch")
    speichern.click()
    seite.wait_for_selector('[data-feld="worker_passwort"] .fehler:has-text("Falsches Passwort.")')
    pw.fill(PASSWORT)
    speichern.click()
    gespeichert(seite)
    assert posts(testseite, "/api/einstellungen")[-1] == {"worker_url": "wss://neu.example/pi", "passwort": PASSWORT}
    assert testseite.einstellungen["worker_url"] == feld.input_value() == "wss://neu.example/pi"
    assert not pw.is_visible() and pw.input_value() == ""
    assert PASSWORT not in seite.evaluate("JSON.stringify([zustand, {...localStorage}, {...sessionStorage}])")


def test_worker_adresse_unbrauchbar_zeigt_fehler_am_feld(seite, testseite):
    oeffne(seite, testseite, "verbindungen")
    seite.get_by_label(WORKER, exact=True).fill("https://neu.example/pi")
    seite.get_by_label(WORKER_PW, exact=True).fill(PASSWORT)
    seite.get_by_role("button", name="Speichern").click()
    seite.wait_for_selector('[data-feld="worker_url"] .fehler:has-text("muss mit wss:// beginnen")')
    assert "worker_url" not in seite.locator('section[data-seite="verbindungen"]').inner_text()
