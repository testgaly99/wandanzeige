"""Die Einstellungsseite in der Übersetzung: ein Gespräch über vorgetäuschte Leitungen, in CPython und MicroPython gleich."""
import json
import os
from datetime import datetime

import secrets

from geraet import netz, passwort, sicherung, webserver
from wandanzeige import ausgaenge, demo, einstellungen as ein, einstellungen_api, server
from wandanzeige.kern import Kern
from wandanzeige.modelle import BERLIN
from wandanzeige.pixoo import PixooAttrappe

START = datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN)
PW = "Müll-\U0001F600-passwort"


class Leitung:
    """Leser und Schreiber zugleich, liefert die Anfrage in Stücken."""

    def __init__(self, roh, ip):
        self.rest, self.ip, self.aus, self.zu, self.s = roh, ip, b"", 0, self

    async def read(self, n):
        d, self.rest = self.rest[:min(n, 700)], self.rest[min(n, 700):]
        return d

    def write(self, d):
        self.aus += d

    async def drain(self):
        pass

    def close(self):
        self.zu += 1

    def get_extra_info(self, was):
        return (self.ip, 1)


class Gespraech:
    def __init__(self, ordner, web_ordner):
        ein.speichere(ordner + "/einstellungen.json", demo.demo_einstellungen(START))
        ein.speichere_geheimnisse(ordner + "/geheimnisse.json", {"ntfy_thema": "test-thema"})
        k = self.kern = Kern.laden(ordner, demo.DemoQuellen(lambda: START), ausgaenge.Attrappe(), True, sitzung=object(),
                                   pixoo=PixooAttrappe(), einstellungen_url=lambda: "http://192.168.1.2/einstellungen")
        uhr = lambda: START
        self.app = server.erstelle_app(
            k, web_ordner, uhr, einstellungen_api.routen(k, {"geheimnisse": k.geheimnisse_pfad, "web": web_ordner}, uhr,
                                                         sicherung.Geraet(k, uhr, ["Zeile Ü"])),
            sitzung_ok=einstellungen_api.sitzungspruefer(k.geheimnisse_pfad, uhr))
        self.sitzung = ""

    async def __call__(self, methode, pfad, daten=None, ip="192.168.1.5", origin="http://wandanzeige.local", host="wandanzeige.local"):
        roh = b"" if daten is None else daten if isinstance(daten, bytes) else json.dumps(daten).encode()
        kopf = "%s %s HTTP/1.1\r\nHost: %s\r\nOrigin: %s\r\nCookie: sitzung=%s\r\nContent-Length: %d\r\n\r\n" % (
            methode, pfad, host, origin, self.sitzung, len(roh))
        l = Leitung(kopf.encode() + roh, ip)
        await self.app.bediene(l, l)
        assert l.zu >= 1 and self.app._offen == 0
        i = l.aus.find(b"\r\n\r\n")
        zeilen, inhalt = l.aus[:i].decode().split("\r\n"), l.aus[i + 4:]
        for z in zeilen:
            if z.startswith("Set-Cookie: sitzung="):
                self.sitzung = z[20:].split(";")[0]
        kopf = sorted([z for z in zeilen[1:] if not z.startswith(("Set-Cookie", "Content-Length"))])
        try:
            inhalt = json.loads(inhalt)
        except ValueError:
            inhalt = inhalt.decode()
        return [zeilen[0], kopf, len(self.sitzung.split(".")), inhalt]


async def gespraech(ordner, web_ordner):
    passwort.RUNDEN = 150
    g, r = Gespraech(ordner, web_ordner), []

    async def frage(*a, **k):
        r.append(await g(*a, **k))
        return r[-1][3]
    await frage("GET", "/einstellungen")
    await frage("GET", "/einstellungen.js")
    await frage("GET", "/einstellungen.webmanifest")
    await frage("GET", "/anzeige")  # Umleitung
    await frage("GET", "/api/einstellungen")
    await frage("POST", "/api/passwort-setzen", {"passwort": PW}, host="boese.example", origin="http://boese.example")
    await frage("POST", "/api/passwort-setzen", {"passwort": PW}, host="wandanzeige.local:x", origin="http://wandanzeige.local:x")
    await frage("POST", "/api/passwort-setzen", {"passwort": PW}, ip="8.8.8.8")
    await frage("POST", "/api/passwort-setzen", {"passwort": PW}, origin="http://fremd")
    await frage("POST", "/api/passwort-setzen", {"passwort": "kurz"})
    await frage("POST", "/api/passwort-setzen", {"passwort": PW})
    await frage("POST", "/api/passwort-setzen", {"passwort": PW})
    await frage("GET", "/api/einstellungen")
    g.sitzung, gut = g.sitzung[:-1] + ("0" if g.sitzung[-1] != "0" else "1"), g.sitzung
    await frage("GET", "/api/einstellungen")
    await frage("POST", "/api/anmelden", {"passwort": PW.replace("\U0001F600", "\U0001F601")})
    await frage("POST", "/api/anmelden", b'{"passwort": ')
    g.sitzung = ""
    await frage("POST", "/api/anmelden", {"passwort": PW})
    await frage("POST", "/api/einstellungen", {"fussweg_min": 13, "linien": ["S9", "Müll 999"]})
    await frage("POST", "/api/einstellungen", {"fussweg_min": "x"})
    await frage("POST", "/api/einstellungen", {"worker_url": "wss://worker.test/pi"})
    await frage("POST", "/api/einstellungen", {"worker_url": "wss://worker.test/pi", "passwort": PW})
    await frage("POST", "/api/geheimnis/ntfy_thema", {"wert": " neu-thema\n"})
    for wert in ("a\r\nb", "a\u2028b", "a\x7fb", "x" * 4097):
        await frage("POST", "/api/geheimnis/ntfy_thema", {"wert": wert})
    await frage("POST", "/api/geheimnis/passwort_hash", {"wert": "00"})
    await frage("GET", "/api/ortssuche?q=Muster%20M%C3%BCll")
    await frage("GET", "/anzeige")
    await g.kern.takt(START)
    g.kern.zeige_einstellungen_qr(START)
    await frage("GET", "/api/zustand")
    await frage("GET", "/api/status")
    s = await frage("GET", "/api/sicherung")
    await frage("POST", "/api/einstellungen", {"fussweg_min": 1})
    await frage("POST", "/api/sicherung", s)
    await frage("POST", "/api/sicherung", {"art": "x"})
    assert await frage("GET", "/api/sicherung") == s
    code = g.kern.einmal_code.neu(START)
    await frage("POST", "/api/passwort-neu", {"code": code, "passwort": "neues-passwort"})
    g.sitzung, neu = gut, g.sitzung
    await frage("GET", "/api/status")
    g.sitzung = neu
    for _ in range(6):
        await frage("POST", "/api/anmelden", {"passwort": PW})
    await frage("GET", "/gibt-es-nicht")
    await frage("GET", "/api/anmelden")
    geheim = ein.lade_geheimnisse(ordner + "/geheimnisse.json")
    return [r, sorted(geheim), geheim["ntfy_thema"]]


async def im_chip():
    import pathlib
    import random
    import speichern
    pathlib._mode_if_exists = speichern._art
    if secrets.urandom is None:  # die Testumgebung hat kein os.urandom, der ESP32 schon
        secrets.urandom = lambda n: bytes(random.getrandbits(8) for _ in range(n))
    os.mkdir("/daten")
    os.mkdir("/web")
    for name in ("einstellungen.html", "einstellungen.js", "einstellungen.webmanifest", "anzeige.html"):
        with open("/web/" + name, "w") as f:
            f.write(name + " ä" * 3000)
    return await gespraech("/daten", "/web")
