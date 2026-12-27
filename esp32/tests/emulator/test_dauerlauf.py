"""Das fertige Abbild auf der echten Firmware: startet von selbst, spricht mit nachgebauten Diensten auf diesem Rechner.

ESP32_DAUER_MIN=30 python -m pytest -m emulator tests/emulator/test_dauerlauf.py -s     (Standard: 4 Minuten)
"""
import asyncio
import base64
import concurrent.futures
import http.client
import json
import os
import re
import ssl
import statistics
import threading
import time
from datetime import datetime, timedelta

import pytest
from aiohttp import web

import aufspielen
import emu
import zertifikate
from test_emulator import HIER, PORT, SCHLUESSEL, Gegenstelle, emu_zerts  # noqa: F401 (Fixture)
from test_netz import PIXOO
from test_vergleich import beispiele
from wandanzeige import demo, einstellungen as ein
from wandanzeige.kern import KALENDER_TAGE
from wandanzeige.modelle import BERLIN, UTC
from wandanzeige.pixoo_bild import GRAU
from wandanzeige.quellen import kalender

pytestmark = pytest.mark.emulator
DAUER_S = float(os.environ.get("ESP32_DAUER_MIN", 4)) * 60
START = datetime(2027, 3, 1, 11, 35, tzinfo=BERLIN)  # im Chip: 34 Min. vor der Losgehzeit der Beispielverbindung
ALLE_S = 20
BEFEHLE = [("ZuegeZeigen", {}), ("AMAZON.HelpIntent", {}), ("ZuegeZeigen", {"filter": "nur Busse"}), ("BildschirmAn", {}),
           ("Ausblenden", {}), ("RouteFrage", {"ziel": "Musterhausen"}), ("AMAZON.NoIntent", {}), ("RouteFrage", {"ziel": "Musterhausen"}),
           ("RouteStarten", {}), ("ZuegeZeigen", {"filter": "nur S9"}), ("RouteBeenden", {}), ("ZuegeZeigen", {})]


def verschoben(text, basis, jetzt):
    """Alle Zeiten einer Beispielantwort so weit verschieben, dass `basis` auf die laufenden zehn Minuten fällt."""
    d = timedelta(minutes=(jetzt - basis) // timedelta(minutes=10) * 10)

    def neu(m):
        return (datetime.fromisoformat(m[0].replace("Z", "+00:00")) + d).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(Z|[+-]\d\d:\d\d)", neu, text)


def ist_ruhebild(pic_data):
    """Nur das Ruhebild hat in Zeile 34 quer durch einen grauen Strich."""
    return base64.b64decode(pic_data)[34 * 64 * 3 + 3:35 * 64 * 3] == bytes(GRAU) * 63


def grosser_kalender():
    """300 laufende Serien und 500 künftige Einzeltermine: viel mehr als ein echter Kalender."""
    z = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//test//DE"]
    for n in range(800):
        z += ["BEGIN:VEVENT", "UID:syn%d" % n, "SUMMARY:Termin %d" % n]
        if n < 300:
            z += ["DTSTART;TZID=Europe/Berlin:202%d010%dT%02d0000" % (n % 7, 1 + n % 9, n % 24), "DURATION:PT1H",
                  "RRULE:FREQ=WEEKLY;BYDAY=" + ("MO", "TU,TH", "FR")[n % 3]]
        else:
            z += ["DTSTART:2027%02d%02dT100000Z" % (3 + n % 9, 1 + n % 28), "DTEND:2027%02d%02dT110000Z" % (3 + n % 9, 1 + n % 28)]
        z.append("END:VEVENT")
    return "\r\n".join(z + ["END:VCALENDAR", ""])


class Welt(Gegenstelle):
    """Alle Dienste, der Pixoo und das Worker-Postfach. `stoerung`: None, 500 oder "kaputt" für die Fahrplandienste."""

    def __init__(self, zerts):
        self.dateien, self.stoerung, self.pixoo_log, self.liste = beispiele(), None, [], []
        super().__init__(zerts, {n: PORT + 30 for n in zertifikate.DIENSTE})
        self.bruecke.versatz = START.timestamp() - time.time()

    def jetzt(self):
        return datetime.fromtimestamp(time.time() + self.bruecke.versatz, UTC)

    async def _server(self, zerts):
        app = web.Application()
        app.router.add_get("/pi", self._postfach)
        app.router.add_route("*", "/{rest:.*}", self._dienst)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=0.1)
        await self.runner.setup()
        k = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        k.load_cert_chain(zerts / "gut.pem")
        await web.TCPSite(self.runner, "127.0.0.1", PORT + 30, ssl_context=k).start()

        async def pixoo(r, w):
            try:
                kopf = await r.readuntil(b"\r\n\r\n")
                d = json.loads(await r.readexactly(int(kopf.lower().split(b"content-length: ")[1].split(b"\r")[0])))
                bild = d.get("PicData", "")
                self.pixoo_log.append((time.time(), d["Command"], d.get("PicOffset"), d.get("PicNum"), len(bild),
                                       "Ruhebild" if ist_ruhebild(bild) else "Ansicht" if bild else ""))
                w.write(PIXOO)
                await w.drain()
            except (asyncio.IncompleteReadError, OSError):  # vom Chip abgebrochen
                pass
            w.close()
        self.pixoo = await asyncio.start_server(pixoo, "127.0.0.1", PORT + 20)

    def bilder_seit(self, t, art):
        """Die Einzelbilder dieser Art ("Ruhebild" oder "Ansicht"), die seit t auf der Tafel ankamen."""
        return [p for p in list(self.pixoo_log) if p[0] > t and p[1] == "Draw/SendHttpGif" and p[5] == art]

    async def _dienst(self, request):
        host, pfad = request.host.split(":")[0], request.path
        self.anfragen.append((time.time(), host, pfad))
        if self.stoerung and host in ("apis.deutschebahn.com", "api.transitous.org"):
            return web.Response(status=500) if self.stoerung == 500 else web.Response(text='{"departures": [{"kap')
        d, s = self.dateien, 1 if "cursor" not in request.query else 2
        if host == "apis.deutschebahn.com":
            text = verschoben(d["openboards/syn_normal.json"], datetime(2027, 3, 1, 7, 5, tzinfo=BERLIN), self.jetzt())
        elif pfad.endswith("/stoptimes"):
            text = verschoben(d["transitous/syn_stoptimes.json"], datetime(2027, 3, 1, 12, 5, tzinfo=BERLIN), self.jetzt())
        elif pfad.endswith("/geocode"):
            text = json.dumps(json.loads(d["transitous/syn_geocode.json"])[:1])
        elif pfad.endswith("/plan"):
            text = d["transitous/syn_plan.json"]
        elif host == "api.todoist.com":
            text = d["todoist/syn_%s_s%d.json" % ("projekte" if pfad.endswith("projects") else "aufgaben", s)]
        elif host == "api.brightsky.dev":
            text = verschoben(d["wetter/current.json"], datetime(2027, 3, 1, 7, 10, tzinfo=BERLIN), self.jetzt())
        elif host == "kalender.test":
            text = grosser_kalender()
        else:  # Handy und Alexa-Gerät
            await request.read()
            text = "{}"
        return web.Response(text=text, content_type="application/json")

    async def alexa(self, bis, tot, alle_s=ALLE_S):
        """Alle 20 s ein Befehl; liefert je Befehl [Zeit, Intent, Dauer oder None, in toter Zeit, Antwort]."""
        liste = self.liste
        n, naechster = 0, time.time() + 5
        while naechster < bis:
            await asyncio.sleep(max(0, naechster - time.time()))
            naechster += alle_s
            if tot() or self.ws is None or self.ws.closed:
                continue
            intent, slots = BEFEHLE[n % len(BEFEHLE)]
            eintrag = [time.time(), intent, None, False, ""]
            liste.append(eintrag)
            asyncio.create_task(self._warte_antwort(n, eintrag, tot))
            await self.ws.send_str(json.dumps({"typ": "befehl", "id": "syn%d" % n, "intent": intent, "slots": slots,
                                               "anfrage_typ": "IntentRequest"}))
            n += 1
        await asyncio.sleep(30)
        return liste

    async def _warte_antwort(self, n, eintrag, tot):
        ws = self.ws
        while time.time() < eintrag[0] + 60:
            antwort = next((a for a in self.antworten if a["id"] == "syn%d" % n), None)
            if antwort:
                eintrag[2], eintrag[4] = time.time() - eintrag[0], antwort["sprache"]
                return
            eintrag[3] = eintrag[3] or tot() or self.ws is not ws  # die Leitung starb unterwegs
            await asyncio.sleep(0.01)


class Handy:
    """Ruft die Einstellungsseite im Chip auf, wie ein Browser im Heimnetz."""

    def __init__(self, welt):
        self.sitzung, self.dauern = "", {}  # Adresse -> Sekunden je Abruf
        welt.warte(welt.bruecke.horche(PORT + 40, 80))

    def __call__(self, methode, pfad, daten=None, t=60):
        """(Status, Inhalt); JSON gelesen."""
        c, beginn = http.client.HTTPConnection("127.0.0.1", PORT + 40, timeout=t), time.time()
        kopf = {"Host": "10.64.64.2", "Origin": "http://10.64.64.2", "Cookie": "sitzung=" + self.sitzung}
        c.request(methode, pfad, None if daten is None else json.dumps(daten), kopf)
        r = c.getresponse()
        inhalt, keks = r.read(), r.getheader("Set-Cookie")
        c.close()
        self.dauern.setdefault(methode + " " + pfad, []).append(time.time() - beginn)
        if keks:
            self.sitzung = keks.split("=", 1)[1].split(";")[0]
        return r.status, json.loads(inhalt) if "json" in (r.getheader("Content-Type") or "") and "manifest" not in pfad else inhalt

    def zeiten(self):
        return "\n".join("%-28s %3d-mal, Median %.2f s, längste %.2f s" % (p, len(d), statistics.median(d), max(d))
                         for p, d in self.dauern.items())


class Leser:
    """Liest die serielle Leitung mit, sonst bliebe der Chip beim Schreiben stehen."""

    def __init__(self, e):
        self.e, self.zeilen, self.ende = e, [], False
        self.faden = threading.Thread(target=self._lauf, daemon=True)
        self.faden.start()

    def _lauf(self):
        while not self.ende:
            self.e._mehr()
            *fertig, self.e.puffer = self.e.puffer.split(b"\n")
            self.zeilen += [(time.time(), z.decode("utf-8", "replace").rstrip()) for z in fertig]

    def warte(self, was, t):
        bis = time.time() + t
        while time.time() < bis:
            treffer = [z for z in self.zeilen if was in z[1]]
            if treffer:
                return treffer[0]
            time.sleep(0.05)
        raise AssertionError(f"{was!r} fehlt:\n" + "\n".join(z for _, z in self.zeilen[-40:]))


def einstellungen():
    e = demo.demo_einstellungen(START)
    e.update(feste_fahrten=[], worker_url="wss://worker.test/pi", todoist_projekt="Wand-Aufgaben", openboards_station="8000000",
             pixoo={**ein.STANDARD["pixoo"], "ip": "10.64.64.64", "port": PORT + 20})
    return e


@pytest.fixture(scope="module")
def welt(emu_zerts):  # noqa: F811
    w = Welt(emu_zerts)
    w.zerts = emu_zerts
    yield w
    w.ende()


def abbild(flash, zerts, pi_schluessel=SCHLUESSEL):
    """Das fertige Abbild mit Testdaten, PPP statt WLAN und den Test-Zertifikaten."""
    dateien = aufspielen.programm()
    dateien["app/geraet/wurzeln.pem"] += (zerts / "ca.pem").read_bytes()
    dateien["main.py"] = aufspielen.MAIN.replace(b"from geraet import main; main.los()", b"import chip_start")
    assert b"chip_start" in dateien["main.py"]
    for name in ("chip_netz.py", "chip_start.py"):
        dateien["app/" + name] = (HIER / name).read_bytes()
    geheim = {**demo.DEMO_GEHEIMNISSE, "pi_schluessel": pi_schluessel, "ics_1": "https://kalender.test/syn.ics"}
    for name, d in (("einstellungen", einstellungen()), ("geheimnisse", geheim), ("wlan", {"name": "test-netz", "passwort": "test-pass"})):
        dateien[f"daten/{name}.json"] = json.dumps(d).encode()
    emu.baue_flash(flash, dateien)


def test_abbild_startet_von_selbst_und_haelt_durch(welt, tmp_path):
    flash = tmp_path / "flash.bin"
    abbild(flash, welt.zerts)
    beginn = time.time()
    e = emu.Emu(flash, PORT, PORT + 1)
    leser = Leser(e)
    try:
        welt.warte(welt.bruecke.start())
        for was in ("Start (Grund", "WLAN: verbunden", "Uhr gestellt", "Brücke verbunden"):
            print("%6.1f s %s" % (leser.warte(was, 120)[0] - beginn, was))
        los = time.time()
        ausfall = min(60, DAUER_S / 6)
        plan = [(los + DAUER_S * a, ausfall) for a in (0.2, 0.45, 0.7)]
        gesperrt, zurueck, begonnen = [False], [], []

        def tot():
            """Von der toten Leitung an, bis das Postfach wieder vom Chip hört."""
            return gesperrt[0]

        def gehoert():
            return welt.ws_zahl + welt.pings + len(welt.antworten)

        async def stoeren():
            for wann, dauer in plan:
                await asyncio.sleep(wann - time.time())
                gesperrt[0] = welt.bruecke.sperre = True
                begonnen.append(time.time())
                await asyncio.sleep(dauer)
                welt.bruecke.sperre = False
                t, n = time.time(), gehoert()
                while gehoert() == n:
                    await asyncio.sleep(0.1)
                gesperrt[0] = False
                zurueck.append(time.time() - t)

        async def dienste():
            for wann, wert in ((0.3, 500), (0.38, None), (0.55, "kaputt"), (0.63, None)):
                await asyncio.sleep(los + DAUER_S * wann - time.time())
                welt.stoerung = wert

        def seite():
            """Alle 20 s ein Seitenabruf mit Anmeldung; liefert je Runde, ob alles stimmte, und ob die Leitung tot war."""
            handy, runden, js = Handy(welt), [], (aufspielen.WEB / "einstellungen.js").read_bytes()
            assert handy("POST", "/api/passwort-setzen", {"passwort": "test-passwort-123"})[0] == 204
            naechster = time.time()
            while naechster < los + DAUER_S:
                time.sleep(max(0, naechster - time.time()))
                naechster += ALLE_S
                war_tot, bisher = tot(), len(begonnen)
                try:
                    gut = [handy("GET", "/einstellungen.js"), handy("POST", "/api/anmelden", {"passwort": "test-passwort-123"}),
                           handy("GET", "/api/status")]
                    gut = [a[0] for a in gut] == [200, 204, 200] and gut[0][1] == js and gut[2][1]["sicherung_als_datei"]
                except (OSError, http.client.HTTPException) as x:
                    gut = type(x).__name__
                runden.append((gut, war_tot or len(begonnen) > bisher or tot() or welt.ws is None or welt.ws.closed))
            return handy, runden
        faden = concurrent.futures.ThreadPoolExecutor(1).submit(seite)
        neben = [asyncio.run_coroutine_threadsafe(c, welt.schleife) for c in (stoeren(), dienste())]
        liste = welt.warte(welt.alexa(los + DAUER_S, tot), DAUER_S + 120)
        for n in neben:
            n.result(1)
        handy, runden = faden.result(120)
    finally:
        leser.ende = True
        leser.faden.join(5)
        e.ende()
        welt.schleife.call_soon_threadsafe(welt.bruecke.ende)
        text = [z for _, z in leser.zeilen]
        ablage = os.environ.get("ESP32_PROTOKOLL")
        if ablage:
            with open(ablage, "w", encoding="utf-8", newline="\n") as f:
                f.write("\n".join("%7.1f %s" % (t - beginn, z) for t, z in leser.zeilen) + "\n\nPixoo\n")
                f.write("\n".join("%7.1f %s" % (p[0] - beginn, p[1:]) for p in welt.pixoo_log) + "\n\nAnfragen\n")
                f.write("\n".join("%7.1f %s %s" % (a[0] - beginn, a[1], a[2]) for a in welt.anfragen) + "\n\nBefehle\n")
                f.write("\n".join("%7.1f %s %s" % (b[0] - beginn, b[1:4], b[4]) for b in welt.liste))
    werte = [json.loads(z[2:]) for z in text if z.startswith("@@")]
    lebend = [x for x in liste if not x[3]]
    dauern = [x[2] for x in lebend if x[2] is not None]
    print("\nBefehle: %d, davon in toter Zeit %d; Antwort Median %.2f s, längste %.2f s" % (
        len(liste), len(liste) - len(lebend), statistics.median(dauern), max(dauern)))
    print("für Alexa zu spät (über 6 s, so lange wartet der Worker):", sum(d > 6 for d in dauern))  # bindend ist das Board
    print([(x[1], x[2] and round(x[2], 1), x[3]) for x in liste])
    print("Einstellungsseite:", runden, handy.zeiten(), sep="\n")
    print("nach dem Ausfall zurück nach", [round(z, 1) for z in zurueck], "s")
    for k in ("gc_frei", "intern", "block"):
        r = [w[k] for w in werte]
        print(f"{k}: Anfang {r[0]}, Minimum {min(r)}, Ende {r[-1]}")
    print("Rechentempo des Emulators (10000 leere Durchläufe):", [w["rechnen"] for w in werte], "ms")
    alle = {}  # Aufgabe -> alle Strecken über 200 ms ohne Abgabe
    for w in werte:
        for name, r in w["strecken"].items():
            alle.setdefault(name, []).extend(r)
    for name, r in sorted(alle.items(), key=lambda x: -max(x[1])):
        print("ohne Abgabe: %-14s %4d-mal über 200 ms, Median %5d, längste %5d ms" % (name, len(r), statistics.median(r), max(r)))
    kal = [json.loads(z[2:]) for z in text if z.startswith("@K")]
    print("Kalender:", kal)
    print("gespeichert:", werte[-1]["gespeichert"], "Pixoo-Aufrufe:", len(welt.pixoo_log), "Abrufe:", len(welt.anfragen))
    assert sum("Start (Grund" in z for z in text) == 1 and not any("Traceback" in z or "Guru" in z for z in text)
    assert [x for x in lebend if x[2] is None] == [] and len(dauern) >= DAUER_S / ALLE_S / 3
    assert len(zurueck) == 3 and max(zurueck) < 120
    assert [r for r in runden if r[0] is not True and not r[1]] == [] and sum(r[0] is True for r in runden) >= DAUER_S / ALLE_S / 3
    soll = kalender.termine([("K", grosser_kalender().encode())], START.date(), KALENDER_TAGE)
    assert kal and {k["termine"] for k in kal} == {len(soll)} and not any(sum(k["ausgelassen"].values()) for k in kal)
    bilder = [p for p in welt.pixoo_log if p[1] == "Draw/SendHttpGif"]
    assert {p[4] for p in bilder} == {16384} and any(p[2] == 7 for p in bilder)  # auch ganze Bildfolgen
    assert {p[5] for p in bilder} == {"Ruhebild", "Ansicht"} and not any(p[3] > 1 for p in bilder if p[5] == "Ruhebild")
    assert not any(g in z for z in text for g in (SCHLUESSEL, "test-pass", handy.sitzung, "demo-token", "demo-thema"))
    if len(werte) >= 20:  # kein Abwärtstrend: die letzten Minuten gegen die ersten nach dem Aufwärmen
        for k, spiel in (("gc_frei", 50000), ("intern", 10000)):
            r = [w[k] for w in werte]
            assert statistics.median(r[-5:]) > statistics.median(r[3:8]) - spiel, k
