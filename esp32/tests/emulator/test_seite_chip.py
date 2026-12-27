"""Die Einstellungsseite im fertigen Abbild, wie sie ein Handy im Heimnetz sieht, während alle 5 s ein Alexa-Befehl kommt:

    python -m pytest -m emulator tests/emulator/test_seite_chip.py -s
"""
import asyncio
import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

import aufspielen
import emu
from test_dauerlauf import Handy, Leser, Welt, abbild
from test_emulator import PORT, emu_zerts  # noqa: F401 (Fixture)
from wandanzeige import demo

pytestmark = pytest.mark.emulator
PW = "Müll-\U0001F600-passwort"


def test_seite_im_chip(emu_zerts, tmp_path):  # noqa: F811
    welt, flash = Welt(emu_zerts), tmp_path / "flash.bin"
    abbild(flash, emu_zerts)
    texte = []

    def starte():
        e = emu.Emu(flash, PORT, PORT + 1)
        leser = Leser(e)
        welt.warte(welt.bruecke.start())
        for was in ("Uhr gestellt", "Brücke verbunden"):
            leser.warte(was, 180)
        return e, leser

    def beende(e, leser):
        e.strom_weg()
        leser.ende = True
        leser.faden.join(5)
        e.ende()
        welt.schleife.call_soon_threadsafe(welt.bruecke.ende)
        texte.extend(z for _, z in leser.zeilen)

    e, leser = starte()
    try:
        handy, geheim = Handy(welt), dict(demo.DEMO_GEHEIMNISSE)
        schluss = [time.time() + 600]
        alexa = asyncio.run_coroutine_threadsafe(welt.alexa(schluss[0], lambda: time.time() > schluss[0], 5), welt.schleife)
        for datei in ("einstellungen.js", "einstellungen.css", "einstellungen.webmanifest"):
            assert handy("GET", "/" + datei) == (200, (aufspielen.WEB / datei).read_bytes()), datei
        assert b' data-geraet="esp32"' in handy("GET", "/einstellungen")[1]
        assert handy("GET", "/api/einstellungen") == (403, {"fehler": "Bitte anmelden."})
        assert handy("GET", "/anzeige")[0] == 302 and handy("GET", "/api/zustand")[0] == 403
        assert handy("POST", "/api/passwort-setzen", {"passwort": PW})[0] == 204
        assert handy("POST", "/api/passwort-setzen", {"passwort": PW})[0] == 403
        assert handy("POST", "/api/anmelden", {"passwort": PW.replace("\U0001F600", "\U0001F601")})[0] == 403
        assert handy("POST", "/api/anmelden", {"passwort": PW})[0] == 204
        assert handy("POST", "/api/einstellungen", {"fussweg_min": 7, "linien": ["S9", "999"]})[1]["fussweg_min"] == 7
        status, sicherung = handy("GET", "/api/sicherung")
        assert status == 200 and sicherung["einstellungen"]["linien"] == ["S9", "999"]
        assert not any(w in json.dumps(sicherung) for w in geheim.values())
        print("\nSicherung:", len(json.dumps(sicherung)), "Bytes")
        assert handy("POST", "/api/einstellungen", {"fussweg_min": 33})[0] == 200
        assert handy("POST", "/api/sicherung", {**sicherung, "art": "fremd"})[0] == 400
        assert handy("POST", "/api/sicherung", {**sicherung, "einstellungen": {**sicherung["einstellungen"], "worker_url": ""}}) \
            [1]["hinweise"] != []
        assert handy("GET", "/api/einstellungen")[1]["einstellungen"]["fussweg_min"] == 7
        with ThreadPoolExecutor(8) as viele:  # mehr als Plätze: keiner hängt, danach geht alles weiter
            zugleich = list(viele.map(lambda n: versuche(handy), range(8)))
        print("acht zugleich:", zugleich)
        assert zugleich.count(200) >= 4 and set(zugleich) <= {200, 503, "weg"}
        for _ in range(3):
            assert handy("POST", "/api/anmelden", {"passwort": PW})[0] == 204
            assert handy("GET", "/anzeige")[0] == handy("GET", "/api/zustand")[0] == handy("GET", "/api/ortssuche?q=Muster")[0] == 200
        status, s = handy("GET", "/api/status")
        assert status == 200 and any("Brücke verbunden" in z for z in s["protokoll"]) and s["bruecke"]["verbunden"]
        time.sleep(65)  # noch eine Speichermessung
        schluss[0] = 0
        while welt.liste and time.time() - welt.liste[-1][0] < 30:
            time.sleep(1)
        alexa.cancel()
    finally:
        beende(e, leser)
    befehle = [b for b in welt.liste]
    e, leser = starte()
    try:
        welt.warte(welt.bruecke.horche(PORT + 40, 80))
        alt, handy.sitzung = handy.sitzung, "x"
        assert handy("GET", "/api/einstellungen")[0] == 403
        handy.sitzung = alt  # die Anmeldung überlebt den Neustart
        d = handy("GET", "/api/einstellungen")[1]
        assert d["einstellungen"]["fussweg_min"] == 7 and d["einstellungen"]["linien"] == ["S9", "999"]
        assert d["einstellungen"]["worker_url"] == "wss://worker.test/pi" and d["geheimnisse"]["pi_schluessel"] == "gesetzt"
        assert handy("POST", "/api/anmelden", {"passwort": PW})[0] == 204
    finally:
        beende(e, leser)
        welt.ende()
    werte = [json.loads(z[2:]) for z in texte if z.startswith("@@")]
    dauern = [b[2] for b in befehle if b[2] is not None]
    print(handy.zeiten())
    print("Alexa: %d gesendet, %d beantwortet, Median %.2f s, längste %.2f s" % (
        len(befehle), len(dauern), statistics.median(dauern), max(dauern)))
    for k in ("gc_frei", "intern", "block"):
        print(k, [w[k] for w in werte])
    for w in werte:
        print("ohne Abgabe:", {n: max(r) for n, r in w["strecken"].items()}, "Rechentempo", w["rechnen"])
    assert len(befehle) >= 10 and len(dauern) == len(befehle)
    assert not any("Traceback" in z or "Guru" in z or "Anfrage:" in z or "Verbindung:" in z for z in texte)
    assert not any(g in z for z in texte for g in (PW, handy.sitzung, alt, *geheim.values()))


def versuche(handy):
    try:
        return handy("GET", "/einstellungen.js")[0]
    except OSError:  # der Chip hat keine Sockets mehr und nimmt gar nicht erst an
        return "weg"
