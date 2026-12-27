"""Chromium gegen den Webserver des ESP32 (in CPython): python -m pytest -m browser tests/test_seite_browser.py

Ein Browser öffnet mehrere Verbindungen zugleich, auch auf Vorrat: die vier Plätze müssen dafür reichen.
"""
import asyncio
import json
import threading

import pytest

import aufspielen
import uebersetzt
from test_start import START

pytestmark = pytest.mark.browser
PW = "test-passwort-123"


@pytest.fixture
def adresse(tmp_path, monkeypatch):
    chip, schleife, bereit = uebersetzt._eigene, asyncio.new_event_loop(), threading.Event()
    monkeypatch.setattr(chip["wandanzeige.server"], "nur_lokal", lambda remote: False)
    monkeypatch.setattr(chip["geraet.passwort"], "RUNDEN", 50)
    merk = {}

    async def start():
        m, d = chip["geraet.main"], chip["wandanzeige.demo"]
        lauf = m.starte(tmp_path, None, lambda: START, quellen=d.DemoQuellen(lambda: START), takt_s=0.1,
                        ausgaenge=chip["wandanzeige.ausgaenge"].Attrappe(), pixoo=chip["wandanzeige.pixoo"].PixooAttrappe())
        lauf.kern.uhr_gestellt = True
        server = await asyncio.start_server(m.webseite(lauf.kern, lambda: START, aufspielen.WEB).bediene, "127.0.0.1", 0)
        merk.update(lauf=lauf, server=server)
        bereit.set()

    def faden():
        with uebersetzt.an_stelle_von_pi():
            asyncio.set_event_loop(schleife)
            schleife.create_task(start())
            schleife.run_forever()
    f = threading.Thread(target=faden, daemon=True)
    f.start()
    assert bereit.wait(10)
    yield "http://127.0.0.1:%d" % merk["server"].sockets[0].getsockname()[1]
    asyncio.run_coroutine_threadsafe(merk["lauf"].beende(), schleife).result(10)
    schleife.call_soon_threadsafe(schleife.stop)
    f.join(5)


def test_einrichten_sichern_einspielen_und_anzeige(adresse, tmp_path):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        seite, antworten = browser.new_page(), []
        seite.on("response", lambda r: antworten.append((r.status, r.url[len(adresse):])))
        seite.on("requestfailed", lambda r: antworten.append((r.failure, r.url[len(adresse):])))
        seite.on("dialog", lambda d: d.accept())
        for _ in range(5):
            seite.goto(adresse + "/einstellungen")
            seite.wait_for_selector("#neu-pw", state="attached")
        seite.get_by_text("Zum ersten Mal hier?").click()
        seite.get_by_label("Neues Passwort", exact=True).fill(PW)
        seite.get_by_role("button", name="Passwort festlegen").click()
        seite.wait_for_selector("nav.menue")
        seite.goto(adresse + "/einstellungen#/wege")
        seite.get_by_label("Minuten zu Fuß bis zum Bahnsteig").fill("13")
        seite.get_by_role("button", name="Speichern").click()
        seite.wait_for_selector("[role=status]:has-text('Gespeichert')")
        seite.goto(adresse + "/einstellungen#/sicherung")
        with seite.expect_download() as laden:
            seite.get_by_role("link", name="Sicherung herunterladen").click()
        laden.value.save_as(tmp_path / "s.json")
        d = json.loads((tmp_path / "s.json").read_text("utf-8"))
        assert d["einstellungen"]["fussweg_min"] == 13
        d["einstellungen"].update(fussweg_min=21, worker_url="wss://fremd.example/pi")
        (tmp_path / "s.json").write_text(json.dumps(d), encoding="utf-8")
        seite.get_by_label("Sicherungsdatei").set_input_files(tmp_path / "s.json")
        seite.get_by_role("button", name="Einspielen").click()
        seite.wait_for_selector("[role=status]:has-text('nicht übernommen')")
        seite.goto(adresse + "/einstellungen#/wege")
        assert seite.get_by_label("Minuten zu Fuß bis zum Bahnsteig").input_value() == "21"
        seite.goto(adresse + "/einstellungen#/status")
        seite.get_by_role("heading", name="Protokoll").wait_for()
        for _ in range(5):
            seite.goto(adresse + "/anzeige")
            seite.wait_for_selector('body[data-ansicht="DASHBOARD"]', state="attached")
            seite.wait_for_load_state("networkidle")
        browser.close()
    print(antworten)
    schlecht = {a for a in antworten if a[0] not in (200, 204) and a[1] not in ("/favicon.ico", "/api/einstellungen", "/api/sicherung")}
    assert schlecht == set() and not any(a[0] == 503 for a in antworten)
