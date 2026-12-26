"""Browser-Tests der Anzeige-Oberfläche (A1.14): Playwright, Marker `browser`, 1920 × 1200.

Eine kleine Test-Seite (aiohttp auf Port 0, eigener Thread) liefert `web/anzeige.*`, `web/schriften/`
und unter `/api/zustand` das gerade eingestellte Vertragsbeispiel (V3). Screenshots nur bei Fehlschlag.
Aufruf: .venv/Scripts/python -m pytest tests/test_anzeige_browser.py -m browser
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

pytestmark = pytest.mark.browser

WEB = Path(__file__).resolve().parent.parent / "web"
VERTRAG = Path(__file__).resolve().parent / "fixtures" / "vertrag"
ALLE_ANSICHTEN = sorted(p.stem.removeprefix("anzeige_") for p in VERTRAG.glob("anzeige_*.json"))
ERLAUBTE_PFADE = {"/anzeige", "/anzeige.css", "/anzeige.js", "/schriften/Inter.ttf", "/api/zustand"}


def vertrag(name: str) -> dict:
    return json.loads((VERTRAG / f"anzeige_{name}.json").read_text(encoding="utf-8"))


class Probeseite:
    """Liefert die Oberfläche und einen einstellbaren Zustand; `fehler` = HTTP-Status statt Antwort."""

    def __init__(self):
        self.zustand, self.fehler, self.anzeige_abrufe, self.basis = {}, None, 0, ""

    async def _anzeige(self, _):
        self.anzeige_abrufe += 1
        return web.FileResponse(WEB / "anzeige.html")

    async def _datei(self, request):
        name = request.match_info["name"]
        ordner = WEB / "schriften" if request.path.startswith("/schriften/") else WEB
        pfad = ordner / name
        if not re.fullmatch(r"[\w.-]+", name) or not pfad.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(pfad)

    async def _zustand(self, _):
        if self.fehler:
            return web.Response(status=self.fehler)
        return web.json_response(self.zustand)

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/anzeige", self._anzeige)
        app.router.add_get(r"/{name:anzeige\.(?:css|js)}", self._datei)
        app.router.add_get("/schriften/{name}", self._datei)
        app.router.add_get("/api/zustand", self._zustand)
        return app


@pytest.fixture(scope="module")
def testseite():
    # Die Schleife läuft ganz im eigenen Thread: Playwright (sync) belegt die des Haupt-Threads.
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


@pytest.fixture
def seite(chromium, testseite, request, tmp_path):
    testseite.zustand, testseite.fehler, testseite.anzeige_abrufe = vertrag("dashboard"), None, 0
    kontext = chromium.new_context(viewport={"width": 1920, "height": 1200})
    page = kontext.new_page()
    page.js_fehler = []
    page.on("pageerror", lambda e: page.js_fehler.append(str(e)))
    page.on("console", lambda m: m.type == "error" and page.js_fehler.append(m.text))
    vorher = request.session.testsfailed
    yield page
    if request.session.testsfailed > vorher:  # nur bei Fehlschlag ein Bild
        bild = tmp_path / "fehlschlag.png"
        page.screenshot(path=str(bild))
        print(f"Screenshot: {bild}")
    kontext.close()


def zeige(page, testseite, daten: dict):
    testseite.zustand = daten
    page.goto(testseite.basis + "/anzeige")
    page.wait_for_selector(f'body[data-ansicht="{daten["ansicht"]}"]', state="attached")


# --- Farben aus dem berechneten Stil -------------------------------------------------
_FARBEN_JS = """sel => [...document.querySelectorAll(sel)].flatMap(z => [z, ...z.querySelectorAll('*')])
  .filter(e => e.getClientRects().length).flatMap(e => {
    const s = getComputedStyle(e), f = [['color', s.color]];
    if (parseFloat(s.borderTopWidth) > 0) f.push(['border', s.borderTopColor]);
    f.push(['hintergrund', s.backgroundColor]);
    return f.map(([art, wert]) => [e.className || e.tagName, art, wert]);
  })"""


def _rgba(wert: str):
    zahlen = [float(z) for z in re.findall(r"[\d.]+", wert)]
    return zahlen[:3], (zahlen[3] if len(zahlen) > 3 else 1.0)


def _gruen(wert: str) -> bool:
    (r, g, b), a = _rgba(wert)
    return a > 0 and g > r + 40 and g > b + 25


def _grau(wert: str) -> bool:
    (r, g, b), a = _rgba(wert)
    return a == 0 or max(r, g, b) - min(r, g, b) <= 40


def farben(page, selektor):
    werte = page.evaluate(_FARBEN_JS, selektor)
    assert werte, f"keine sichtbaren Elemente für {selektor}"
    return werte


# --- Tests aus der Aufgabe ----------------------------------------------------------
def test_keine_prognose_ist_nicht_gruen(seite, testseite):
    zeige(seite, testseite, vertrag("abfahrten"))
    zeile = seite.locator(".abfahrt.s-keine-prognose")
    assert zeile.count() == 1
    assert "keine Prognose" in zeile.inner_text()
    gruen = [w for w in farben(seite, ".abfahrt.s-keine-prognose") if _gruen(w[2])]
    assert not gruen, f"grün trotz fehlender Prognose: {gruen}"
    # Gegenprobe: die pünktliche Zeile ist grün, die Prüfung erkennt Grün also
    assert any(_gruen(w[2]) for w in farben(seite, ".abfahrt.s-puenktlich .status"))


def test_ausfall_ist_durchgestrichen(seite, testseite):
    zeige(seite, testseite, vertrag("abfahrten"))
    zeile = seite.locator(".abfahrt.s-ausfall")
    assert "fällt aus" in zeile.inner_text()
    deko = zeile.locator(".zeit").evaluate("e => getComputedStyle(e).textDecorationLine")
    assert "line-through" in deko


def test_ausfall_im_plan_ist_durchgestrichen(seite, testseite):
    daten = vertrag("route")
    daten["route"]["plan_a"]["abschnitte"][0].update(status="AUSFALL", status_text="fällt aus")
    zeige(seite, testseite, daten)
    ab = seite.locator(".plan-a .abschnitt.s-ausfall .ab")
    assert "line-through" in ab.evaluate("e => getComputedStyle(e).textDecorationLine")


def test_statusklassen_und_text_daneben(seite, testseite):
    zeige(seite, testseite, vertrag("abfahrten"))
    erwartet = {"s-puenktlich": "pünktlich", "s-verspaetet": "+5",
                "s-ausfall": "fällt aus", "s-keine-prognose": "keine Prognose"}
    for klasse, text in erwartet.items():
        status = seite.locator(f".abfahrt.{klasse} .status")
        assert status.is_visible() and status.inner_text().strip() == text, klasse


def test_dashboard_zeigt_keine_abfahrten(seite, testseite):
    zeige(seite, testseite, vertrag("dashboard"))
    assert seite.locator(".abfahrt").count() == 0
    # auch wenn das Programm (Vertragsfehler) Abfahrten mitschickt: nie auf dem Dashboard (V-05)
    daten = vertrag("dashboard")
    daten["abfahrten"] = vertrag("abfahrten")["abfahrten"]
    zeige(seite, testseite, daten)
    assert seite.locator(".widget").count() == 3
    assert seite.locator(".abfahrt").count() == 0


def test_veraltet_zeigt_hinweis_und_alle_zeilen_grau(seite, testseite):
    zeige(seite, testseite, vertrag("veraltet"))
    assert seite.get_by_text("Daten veraltet").is_visible()
    assert seite.locator(".abfahrt").count() == 4
    bunt = [w for w in farben(seite, ".abfahrt") if not _grau(w[2])]
    assert not bunt, f"nicht grau trotz veralteter Daten: {bunt}"
    assert seite.locator(".abfahrt.s-puenktlich").count() == 1  # die pünktliche Zeile ist dabei
    assert not seite.locator(".live").is_visible()


def test_frische_daten_zeigen_live(seite, testseite):
    zeige(seite, testseite, vertrag("abfahrten"))
    assert seite.locator(".live").is_visible()
    assert not seite.get_by_text("Daten veraltet").count()


def test_warnung_zeigt_los_in(seite, testseite):
    zeige(seite, testseite, vertrag("warnung"))
    countdown = seite.locator(".countdown")
    assert "Los in 15 Min" in countdown.inner_text()
    assert "12:09" in countdown.inner_text()
    assert seite.locator(".abschnitt").count() == 2
    assert "Plan B" not in seite.locator("main").inner_text()


def test_warnung_zeigt_plan_b(seite, testseite):
    zeige(seite, testseite, vertrag("warnung_plan_b"))
    haupt = seite.locator("main").inner_text()
    assert "Los in" in haupt and "Plan B" in haupt
    assert "fällt aus" in seite.locator(".band").inner_text()
    assert "Plan B" in seite.locator(".countdown").inner_text()
    assert seite.locator(".abschnitt").count() == 1


def test_warnung_keine_verbindung_ohne_countdown(seite, testseite):  # A4.4-R25, R28
    zeige(seite, testseite, vertrag("warnung_keine_verbindung"))
    gross = seite.locator(".countdown .gross")
    assert gross.is_visible() and gross.inner_text() == "Fällt aus"  # Fixture: grund "ausfall" (D-115)
    assert seite.locator(".countdown .tuer").inner_text() == "Alternative selbst prüfen"
    haupt = seite.locator("main").inner_text()
    assert "aus der Tür" not in haupt and "Los in" not in haupt and "Jetzt los" not in haupt
    assert "bad" in seite.locator(".band").get_attribute("class").split()


@pytest.mark.parametrize("grund, text", [("anschluss", "Anschluss weg"), ("weg", "Keine Verbindung"),
                                         (None, "Keine Verbindung")])
def test_warnung_text_je_grund(seite, testseite, grund, text):  # D-115
    daten = vertrag("warnung_keine_verbindung")
    daten["warnung"]["grund"] = grund
    zeige(seite, testseite, daten)
    assert seite.locator(".countdown .gross").inner_text() == text
    assert seite.locator(".countdown .tuer").inner_text() == "Alternative selbst prüfen"


def test_kalender_legende(seite, testseite):  # D-110
    daten = vertrag("dashboard")
    zeige(seite, testseite, daten)
    eintraege = seite.locator(".w-kalender .legende li")
    assert eintraege.count() == 2 and eintraege.first.is_visible() and eintraege.last.is_visible()
    assert eintraege.all_inner_texts() == ["Kalender 1", "Kalender 2"]
    farben_ = seite.locator(".legende .punkt").evaluate_all("l => l.map(e => getComputedStyle(e).backgroundColor)")
    assert farben_ == ["rgb(74, 144, 217)", "rgb(217, 138, 74)"]
    daten["widgets"][1]["daten"]["legende"] = []
    zeige(seite, testseite, daten)
    assert seite.locator(".legende").count() == 0


def test_zweite_warnung_als_danach_zeile(seite, testseite):
    zeige(seite, testseite, vertrag("zwei_warnungen"))
    danach = seite.locator(".danach li")
    assert danach.count() == 1 and danach.is_visible()
    assert danach.inner_text().startswith("danach: ")
    zeige(seite, testseite, vertrag("warnung"))
    assert seite.locator(".danach li").count() == 0


def test_auswahl_hoechstens_drei_nummerierte_orte(seite, testseite):
    zeige(seite, testseite, vertrag("auswahl"))
    assert seite.locator(".option").count() == 2
    daten = vertrag("auswahl")
    daten["auswahl"]["optionen"] = [f"{i}  Ort {i}, Musterhausen" for i in range(1, 6)]
    zeige(seite, testseite, daten)
    optionen = seite.locator(".option")
    assert optionen.count() == 3
    for i in range(3):
        assert optionen.nth(i).locator(".nr").inner_text() == str(i + 1)
        assert optionen.nth(i).locator(".ort").inner_text() == f"Ort {i + 1}, Musterhausen"
    assert seite.locator(".frage").inner_text() == "Welches Ziel?"


def _widget(art, groesse, daten=None):
    return {"art": art, "groesse": groesse, "daten": daten if daten is not None else {}}


def test_widgets_aus_reihenfolge_und_groesse(seite, testseite):
    basis = vertrag("dashboard")
    kal, todos = basis["widgets"][1]["daten"], basis["widgets"][2]["daten"]
    daten = copy.deepcopy(basis)
    daten["widgets"] = [_widget("todos", "mittel", todos), _widget("uhr", "gross")]  # Kalender aus
    zeige(seite, testseite, daten)
    arten = seite.locator(".widget").evaluate_all("l => l.map(e => e.dataset.art)")
    assert arten == ["todos", "uhr"]
    daten["widgets"] = [_widget("kalender", "gross", kal), _widget("todos", "mittel", todos)]
    zeige(seite, testseite, daten)
    gross, mittel = (seite.locator(f".widget[data-art={a}]").bounding_box() for a in ("kalender", "todos"))
    assert gross["width"] * gross["height"] > mittel["width"] * mittel["height"]
    schrift = seite.locator(".widget").evaluate_all(
        "l => l.map(e => parseFloat(getComputedStyle(e.querySelector('.liste')).fontSize))")
    assert schrift[0] > schrift[1]
    uhr_groesse = {}
    for groesse in ("gross", "mittel", "klein"):
        daten["widgets"] = [_widget("uhr", groesse)]
        zeige(seite, testseite, daten)
        uhr_groesse[groesse] = seite.locator(".uhr-zeit").evaluate("e => parseFloat(getComputedStyle(e).fontSize)")
    assert uhr_groesse["gross"] > uhr_groesse["mittel"] > uhr_groesse["klein"]


@pytest.mark.parametrize("name", ["route", "warnung", "warnung_plan_b"])
def test_transitous_link_sichtbar(seite, testseite, name):
    zeige(seite, testseite, vertrag(name))
    quelle = seite.locator(".quelle")
    assert quelle.is_visible()
    assert "transitous.org/sources" in quelle.inner_text()
    link = quelle.locator("a")  # D-108: antippbar; nur das Ziel prüfen, kein Abruf
    assert link.inner_text() == quelle.inner_text()
    assert link.get_attribute("href") == "https://transitous.org/sources/"
    assert link.get_attribute("target") == "_blank" and link.get_attribute("rel") == "noopener noreferrer"


_UEBERLAUF_JS = """sel => {
  const fehler = [];
  for (const w of document.querySelectorAll(sel)) {
    const r = w.getBoundingClientRect(), name = w.dataset.art || w.className;
    if (r.top < -1 || r.left < -1 || r.bottom > innerHeight + 1 || r.right > innerWidth + 1) fehler.push(name + ': außerhalb des Bildschirms');
    if (w.scrollHeight > w.clientHeight + 1 || w.scrollWidth > w.clientWidth + 1) fehler.push(name + ': läuft über');
    for (const e of w.querySelectorAll('*')) {
      if (!e.getClientRects().length) continue;
      const b = e.getBoundingClientRect(), liste = e.parentElement.closest('.liste');
      const k = liste ? liste.getBoundingClientRect() : r;  // Zeilen müssen ganz in ihrer Liste stehen
      if (b.top < k.top - 1 || b.bottom > k.bottom + 1 || b.left < k.left - 1 || b.right > k.right + 1)
        fehler.push(name + ': ' + e.className + ' ragt heraus: ' + e.textContent.slice(0, 40));
      if (e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).textOverflow !== 'ellipsis')
        fehler.push(name + ': ' + e.className + ' abgeschnitten ohne …');
    }
  }
  return fehler;
}"""

_LANG = "Sehr langer Titel einer Aufgabe, der niemals in eine Zeile passt, " * 3


@pytest.mark.parametrize("groessen", [("gross", "mittel", "mittel"), ("klein", "klein", "klein"),
                                      ("mittel", "gross", "gross"), ("klein", "mittel", "gross")])
def test_kein_text_laeuft_aus_einem_widget(seite, testseite, groessen):
    aufgaben = [{"titel": f"{i}. {_LANG}" if i % 2 else f"Aufgabe {i}", "faellig": ["heute", "überfällig", None, "Fr 5.3."][i % 4]}
                for i in range(40)]
    aufgaben[3]["titel"] = "Ohne-Leerzeichen-" * 20
    termine = [{"farbe": "#4a90d9", "titel": f"Termin {i} {_LANG}", "tag": ["heute", "morgen", "Mi 3.3."][i // 14],
                "zeit": None if i % 5 == 0 else "08:00"} for i in range(40)]
    daten = vertrag("dashboard")
    daten["widgets"] = [_widget("uhr", groessen[0]), _widget("kalender", groessen[1], {"termine": termine}),
                        _widget("todos", groessen[2], {"aufgaben": aufgaben})]
    zeige(seite, testseite, daten)
    assert seite.locator(".widget").count() == 3
    fehler = seite.evaluate(_UEBERLAUF_JS, ".widget")
    assert not fehler, "\n".join(fehler)
    for art in ("kalender", "todos"):
        mehr = seite.locator(f".widget[data-art={art}] .mehr")
        assert re.fullmatch(r"\+ \d+ weitere", mehr.inner_text().strip()), art


@pytest.mark.parametrize("anzahl", [9, 16, 30])
@pytest.mark.parametrize("veraltet", [False, True])  # mit Fußzeile ist weniger Platz
def test_viele_abfahrten_laufen_nicht_ueber(seite, testseite, anzahl, veraltet):
    daten = vertrag("veraltet" if veraltet else "abfahrten")
    vorlage = daten["abfahrten"]["zeilen"]
    daten["abfahrten"]["zeilen"] = [dict(vorlage[i % 4], ziel=f"Musterhausen {_LANG}" if i % 3 == 0 else "Testdorf")
                                    for i in range(anzahl)]
    zeige(seite, testseite, daten)
    fehler = seite.evaluate(_UEBERLAUF_JS, "main")
    assert not fehler, "\n".join(fehler)
    if anzahl >= 16:
        assert seite.locator(".zuege .mehr").count() == 1 and seite.locator(".busse .mehr").count() == 1
        assert seite.locator(".busse .abfahrt:visible").count() >= 3  # Busse werden nicht ganz verdrängt


def test_leere_listen_zeigen_einen_hinweis(seite, testseite):
    daten = vertrag("dashboard")
    daten["widgets"][1]["daten"]["termine"] = []
    daten["widgets"][2]["daten"]["aufgaben"] = []
    zeige(seite, testseite, daten)
    assert seite.locator(".widget .leer").count() == 2
    daten = vertrag("abfahrten")
    daten["abfahrten"]["zeilen"] = []
    zeige(seite, testseite, daten)
    assert seite.locator("main .leer").is_visible()


def test_kein_netzabruf_ausser_api_und_eigenen_dateien(seite, testseite):
    urls = []
    seite.on("request", lambda r: urls.append(r.url))
    for name in ALLE_ANSICHTEN:
        zeige(seite, testseite, vertrag(name))
    seite.wait_for_timeout(1500)  # mindestens eine Abfrage aus der Schleife
    fremd = []
    for url in urls:
        teile = urlsplit(url)
        if teile.scheme == "data":
            continue
        if f"{teile.scheme}://{teile.netloc}" != testseite.basis or teile.path not in ERLAUBTE_PFADE:
            fremd.append(url)
    assert not fremd, fremd
    pfade = {urlsplit(u).path for u in urls}
    assert {"/api/zustand", "/schriften/Inter.ttf"} <= pfade


def test_schrift_lokal_mit_gleich_breiten_ziffern(seite, testseite):
    zeige(seite, testseite, vertrag("abfahrten"))
    assert seite.evaluate("document.fonts.check('16px Inter')")
    assert seite.evaluate("getComputedStyle(document.body).fontFamily").startswith("Inter")
    for gruppe in (".zuege", ".busse"):  # „07:12“ und „07:20“: mit gleich breiten Ziffern gleich breit
        breiten = seite.locator(f"{gruppe} .zeit").evaluate_all("l => l.map(e => e.getBoundingClientRect().width)")
        assert len(breiten) == 2 and max(breiten) - min(breiten) < 0.5, (gruppe, breiten)
    assert (WEB / "schriften" / "OFL.txt").read_text(encoding="utf-8").count("SIL Open Font License") >= 1


def test_schlaf_ist_schwarz(seite, testseite):
    zeige(seite, testseite, vertrag("schlaf"))
    assert seite.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(0, 0, 0)"
    assert seite.locator(".bildschirm").is_hidden()


def test_uhr_wird_gestellt(seite, testseite):
    zeige(seite, testseite, vertrag("uhr_wird_gestellt"))
    assert seite.get_by_text("Uhrzeit wird gestellt").is_visible()
    assert seite.locator(".widget, .abfahrt").count() == 0


def test_qr_und_code(seite, testseite):
    zeige(seite, testseite, vertrag("einstellungen_qr"))
    bild = seite.locator("img.qr")
    assert bild.is_visible() and bild.get_attribute("src").startswith("data:image/svg+xml")
    assert seite.get_by_text("http://wandanzeige.local:8080/einstellungen").is_visible()
    zeige(seite, testseite, vertrag("passwort_code"))
    assert seite.locator(".code").inner_text() == "482913"


def test_hinweis_wird_angezeigt(seite, testseite):
    daten = vertrag("dashboard")
    daten["hinweis"] = "Pause bis Montag"
    zeige(seite, testseite, daten)
    assert seite.locator(".hinweis").inner_text() == "Pause bis Montag"


@pytest.mark.parametrize("name", ALLE_ANSICHTEN)
def test_jede_ansicht_ohne_fehler_und_ohne_ueberlauf(seite, testseite, name):
    zeige(seite, testseite, vertrag(name))
    seite.wait_for_timeout(300)
    assert not seite.js_fehler, seite.js_fehler
    fehler = seite.evaluate(_UEBERLAUF_JS, ".bildschirm")
    assert not fehler, "\n".join(fehler)


# --- Verhalten über die Zeit --------------------------------------------------------
def test_programm_antwortet_nicht_nach_10_s(seite, testseite):
    from playwright.sync_api import expect
    seite.clock.install()
    zeige(seite, testseite, vertrag("abfahrten"))
    meldung = seite.get_by_text("Anzeige-Programm antwortet nicht")
    testseite.fehler = 503
    seite.clock.run_for(8_000)
    seite.wait_for_timeout(300)
    assert not meldung.count()
    seite.clock.run_for(3_000)
    expect(meldung).to_be_visible()
    assert seite.locator(".abfahrt").count() == 4  # alter Stand bleibt zunächst stehen (grau)
    # R1/I1: schweigt das Programm, sieht nichts nach live aus
    expect(seite.locator(".live")).to_have_count(0)
    expect(seite.locator(".stand .alt")).to_have_text("● veraltet")
    bunt = [w for w in farben(seite, ".abfahrt") if not _grau(w[2])]
    assert not bunt, f"nicht grau, obwohl das Programm nicht antwortet: {bunt}"
    testseite.fehler = None
    for _ in range(20):  # die nächste Abfrage gelingt, die Meldung verschwindet
        seite.clock.run_for(1_000)
        seite.wait_for_timeout(100)
        if not meldung.count():
            break
    assert not meldung.count()
    expect(seite.locator(".live")).to_be_visible()


def test_kaputte_antwort_zaehlt_wie_keine_antwort(seite, testseite):
    from playwright.sync_api import expect
    seite.clock.install()
    zeige(seite, testseite, vertrag("abfahrten"))
    testseite.zustand = {"ansicht": "ABFAHRTEN", "uhr": {"zeit": "07:06", "datum": ""}, "frische": None}  # Unsinn
    for _ in range(12):  # sekundenweise, damit die kaputte Antwort wirklich abgeholt wird
        seite.clock.run_for(1_000)
        seite.wait_for_timeout(100)
    expect(seite.get_by_text("Anzeige-Programm antwortet nicht")).to_be_visible()
    assert seite.locator(".abfahrt").count() == 4  # alter Stand bleibt, kein Absturz
    assert not seite.js_fehler, seite.js_fehler


@pytest.mark.parametrize("ansicht", ["SCHLAF", "DASHBOARD"])
def test_antwort_ohne_frische_ersetzt_nichts(seite, testseite, ansicht):
    # R1/M1: geprüft wird vor dem Ersetzen von main; der alte Stand bleibt, die Abfrage läuft weiter
    from playwright.sync_api import expect
    seite.clock.install()
    zeige(seite, testseite, vertrag("abfahrten"))
    meldung = seite.get_by_text("Anzeige-Programm antwortet nicht")
    kaputt = vertrag("dashboard")
    kaputt.update(ansicht=ansicht, frische=None)
    testseite.zustand = kaputt
    for _ in range(3):
        seite.clock.run_for(1_000)
        seite.wait_for_timeout(150)
    assert seite.locator(".abfahrt").count() == 4
    assert seite.evaluate("document.body.dataset.ansicht") == "ABFAHRTEN"
    for _ in range(9):
        seite.clock.run_for(1_000)
        seite.wait_for_timeout(100)
    expect(meldung).to_be_visible()
    assert seite.locator(".abfahrt").count() == 4
    testseite.zustand = vertrag("dashboard")  # das Programm liefert wieder Gültiges
    for _ in range(10):
        seite.clock.run_for(1_000)
        seite.wait_for_timeout(100)
        if seite.locator(".widget").count() == 3:
            break
    expect(seite.locator(".widget")).to_have_count(3)
    expect(meldung).to_have_count(0)
    assert not seite.js_fehler, seite.js_fehler


@pytest.mark.parametrize("name, selektor", [
    ("abfahrten", ".abfahrt"), ("route", ".abschnitt"), ("warnung", ".countdown"),
    ("auswahl", ".option"), ("einstellungen_qr", "img.qr"), ("passwort_code", ".code")])
def test_ohne_programm_verschwindet_altes_nach_10_min(seite, testseite, name, selektor):
    # R1/M2: auch Einmal-Code, QR-Code und Auswahl bleiben nicht dauerhaft auf der Wand
    from playwright.sync_api import expect
    seite.clock.install()
    zeige(seite, testseite, vertrag(name))
    testseite.fehler = 503
    seite.clock.run_for(9 * 60_000)
    assert seite.locator(selektor).count() > 0
    seite.clock.run_for(2 * 60_000)
    expect(seite.locator(selektor)).to_have_count(0)
    assert seite.locator(".widget").count() == 3
    expect(seite.get_by_text("Anzeige-Programm antwortet nicht")).to_be_visible()


def test_neu_laden_einmal_um_drei(seite, testseite):
    daten = vertrag("schlaf")
    daten["uhr"]["zeit"] = "03:00"
    zeige(seite, testseite, daten)
    seite.wait_for_timeout(3_000)
    assert testseite.anzeige_abrufe == 2  # genau ein Neuladen, keine Schleife


def test_kein_neu_laden_sonst(seite, testseite):
    zeige(seite, testseite, vertrag("dashboard"))
    seite.wait_for_timeout(2_000)
    assert testseite.anzeige_abrufe == 1


# --- A4.4 (A4.3 Minor 1-3): Stand, Störmeldung, Mindestschrift -----------------------------
def test_stand_zeigt_datenstand_nicht_wanduhr(seite, testseite):
    daten = vertrag("abfahrten")
    daten["frische"]["stand"], daten["uhr"]["zeit"] = "07:03", "07:06"
    zeige(seite, testseite, daten)
    assert seite.locator(".stand").inner_text().replace("\xa0", " ").strip() == "Stand 07:03 · ● live"
    daten["frische"]["stand"] = None  # Rückfall: Wanduhr
    zeige(seite, testseite, daten)
    assert seite.locator(".stand").inner_text().strip() == "Stand 07:06 · ● live"


def test_stoermeldung_schrumpft_nicht(seite, testseite):
    zeige(seite, testseite, vertrag("veraltet"))
    assert seite.locator(".meldung").evaluate("e => getComputedStyle(e).flexShrink") == "0"


@pytest.mark.parametrize("name,selektor", [("abfahrten", ".in, .gleis, .t"), ("dashboard", ".faellig, .tag, .t")])
def test_status_und_faelligkeitstexte_mindestens_2rem(seite, testseite, name, selektor):
    zeige(seite, testseite, vertrag(name))
    klein = seite.evaluate("""sel => { const r = parseFloat(getComputedStyle(document.documentElement).fontSize);
      return [...document.querySelectorAll(sel)].filter(e => e.getClientRects().length)
        .map(e => [e.className, parseFloat(getComputedStyle(e).fontSize) / r]).filter(x => x[1] < 1.99) }""", selektor)
    assert klein == []


def test_wetter_quellenangabe_nur_mit_wetter(seite, testseite):
    satz = "Wetter: Deutscher Wetterdienst über Bright Sky, vereinfacht dargestellt"
    zeige(seite, testseite, vertrag("abfahrten"))
    assert seite.get_by_text(satz).is_visible()
    zeige(seite, testseite, {**vertrag("abfahrten"), "wetter": None})
    assert seite.locator(".abfahrt").count() == 4 and seite.get_by_text(satz).count() == 0
