"""Startprogramm: `los()` nach dem Einschalten, `starte()` ohne Hardware (auch für Tests am PC)."""
import asyncio
import gc
import logging
import os
from collections import deque

from geraet import netz, sicherung, speicher, uhr as uhrwerk, webserver, wlan
from wandanzeige import ausgaenge as echte_ausgaenge
from wandanzeige import bruecke, einstellungen_api, server
from wandanzeige.kern import Kern, echte_quellen
from wandanzeige.pixoo import Pixoo

log = logging.getLogger(__name__)
DATEN = "/daten"
WEB = "/app/web"
TAKT_S = 5
WAECHTER_MS = 120000
MELDEN_S = 3600


class Protokoll(logging.Handler):
    """Die letzten 200 Zeilen im Speicher und auf der seriellen Leitung, nie auf dem Flash (der hielte das nicht aus)."""

    def __init__(self):
        super().__init__()
        self.zeilen = deque((), 200)
        self.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))

    def emit(self, record):
        zeile = uhrwerk.jetzt().isoformat()[:19] + " " + self.format(record)[:300]
        self.zeilen.append(zeile)
        print(zeile)


protokoll = Protokoll()


async def immer(name, tu):
    """Hülle jeder Hintergrundaufgabe: Endet sie, steht der Grund im Protokoll (nur der Typ, Texte können Geheimnisse
    enthalten) und sie beginnt neu, nach 1, 2, 4 … 60 s."""
    versuch = 0
    while True:
        beginn = netz._ms()
        try:
            await tu()
            log.warning("%s: unerwartet beendet", name)
        except Exception as x:
            log.warning("%s: %s", name, type(x).__name__)
        if netz._seit(beginn) > 60000:
            versuch = 0
        await asyncio.sleep(bruecke.wartezeit(versuch))
        versuch += 1


class Lauf:
    """Das laufende Programm: Kern, Takt, Brücke und weitere Aufgaben, jede in ihrer Hülle."""

    def __init__(self, kern, uhr, takt_s, fuettere, verbinde):
        self.kern, self.uhr, self.takte, self._takt_s, self._fuettere = kern, uhr, 0, takt_s, fuettere
        self._bruecke = bruecke.Halter(kern, uhr, lambda *a, **k: immer("Brücke", lambda: verbinde(*a, **k)))
        self.aufgaben = []
        self.neben("Takt", self._takt)

    def neben(self, name, tu):
        self.aufgaben.append(asyncio.create_task(immer(name, tu)))

    async def _takt(self):
        while True:
            if self.kern.uhr_gestellt:  # vorher gilt kein Zertifikat
                self._bruecke.pruefe()
            await self.kern.takt(self.uhr())
            bytearray(65536)  # geht das nicht mehr, fehlt Speicher: nicht füttern, der Neustart hilft (der Kern fängt MemoryError ab)
            self.takte += 1
            self._fuettere()  # nur hier: hängt der Takt, startet der Wächter das Gerät neu
            await asyncio.sleep(self._takt_s)

    async def beende(self):
        aufgaben = self.aufgaben + ([self._bruecke.aufgabe] if self._bruecke.aufgabe else [])
        for a in aufgaben:
            a.cancel()
        await asyncio.gather(*aufgaben, return_exceptions=True)
        await self.kern.schliesse()


def starte(ordner, sitzung, uhr, *, quellen=None, ausgaenge=echte_ausgaenge, pixoo=None, takt_s=TAKT_S,
           fuettere=lambda: None, verbinde=bruecke.verbinde, einstellungen_url=None):
    """Lädt den Kern aus `ordner` und startet Takt und Brücke. Die Uhr gilt als nicht gestellt, bis `uhr.halte` es sagt."""
    kern = Kern.laden(ordner, quellen or echte_quellen(), ausgaenge, False, sitzung=sitzung, pixoo=pixoo or Pixoo(),
                      einstellungen_url=einstellungen_url)
    kern.kalender_nebenher = True
    return Lauf(kern, uhr, takt_s, fuettere, verbinde)


def webseite(kern, uhr, web=WEB):
    """Einstellungsseite und Anzeige im Browser, mit denselben Schutzregeln wie am Pi."""
    routen = einstellungen_api.routen(kern, {"geheimnisse": kern.geheimnisse_pfad, "web": web}, uhr,
                                      sicherung.Geraet(kern, uhr, protokoll.zeilen))
    return server.erstelle_app(kern, web, uhr, routen, sitzung_ok=einstellungen_api.sitzungspruefer(kern.geheimnisse_pfad, uhr))


async def melde_speicher():
    import esp32
    while True:
        gc.collect()
        intern = [x for x in esp32.idf_heap_info(esp32.HEAP_DATA) if x[0] < 1000000]  # der Rest ist das große PSRAM
        log.info("Speicher: %d frei, intern %d (Stück %d), %d-mal gespeichert", gc.mem_free(), sum(x[1] for x in intern),
                 max(x[2] for x in intern), speicher.geschrieben)
        await asyncio.sleep(MELDEN_S)


async def betrieb(leitung, fuettere):
    funk = wlan.Wlan(DATEN, leitung)
    netz.netz_steht = funk.steht
    lauf = starte(DATEN, netz.ClientSession(), uhrwerk.jetzt, fuettere=fuettere,
                  einstellungen_url=lambda: "http://%s/einstellungen" % funk.adresse())
    seite = webseite(lauf.kern, uhrwerk.jetzt)
    lauf.neben("WLAN", funk.halte)
    lauf.neben("Uhr", lambda: uhrwerk.halte(lauf.kern))
    lauf.neben("Webserver", lambda: webserver.halte(seite, "0.0.0.0", 80))  # ohne Angabe im Browser: Port 80
    lauf.neben("Speicher", melde_speicher)
    await asyncio.gather(*lauf.aufgaben)


def los(leitung=None):
    import machine
    waechter = machine.WDT(timeout=WAECHTER_MS)  # zuerst: auch ein Absturz beim Start endet im Neustart
    wurzel = logging.getLogger()
    wurzel.handlers = [protokoll]
    wurzel.setLevel(logging.INFO)
    if DATEN[1:] not in os.listdir("/"):
        os.mkdir(DATEN)
    s = os.statvfs("/")
    log.info("Start (Grund %d), %d KB frei auf dem Flash", machine.reset_cause(), s[0] * s[3] // 1024)
    asyncio.run(betrieb(leitung, waechter.feed))
