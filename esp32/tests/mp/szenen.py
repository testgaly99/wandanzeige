"""Die 13 Szenen der Abfahrten-Ansicht: erfundene Zeit, Fahrplan und Wetter."""
import binascii
from datetime import datetime, timedelta

from gemeinsam import neuer_kern, norm, warte
from wandanzeige import ausgaenge, demo
from wandanzeige.modelle import BERLIN, Abfahrt, status_aus
from wandanzeige.pixoo import PixooAttrappe
from wandanzeige.pixoo_bild import rendere_folge
from wandanzeige.quellen import QuelleFehler
from wandanzeige.quellen.wetter import Wetter

# (Linie, Minuten bis zur Soll-Abfahrt, Verspätung | None = ohne Prognose | "aus"); 999 ist der Bus
NORMAL = (("S9", 12, 0), ("999", 19, "aus"), ("S9", 32, 3))
OHNE = (("S9", 12, None), ("999", 19, None), ("S9", 32, 0))
RUN = (("S9", 3, 0), ("999", 19, 0), ("S9", 23, 3))
# Name: (Startzeit, Lage, Temperatur, Fahrplan, Sonderfall)
SZENEN = {
    "morgen": ("2027-03-01T07:10", "sonne", 4, NORMAL, None),
    "tag": ("2027-03-01T12:00", "sonne", 12, NORMAL, None),
    "abend": ("2027-03-01T17:50", "heiter", 9, NORMAL, None),
    "nacht": ("2027-03-01T22:00", "sonne", 1, NORMAL, None),
    "regen": ("2027-03-01T12:00", "regen", 8, NORMAL, None),
    "regen-abend": ("2027-03-01T17:58", "regen", 7, NORMAL, None),
    "regen-nacht": ("2027-03-01T22:00", "regen", 6, NORMAL, None),
    "schnee-nacht": ("2027-03-01T22:00", "schnee", -3, NORMAL, None),
    "bus": ("2027-03-01T12:00", "wolken", 10, (("999", 9, 0), ("S9", 12, 3), ("S9", 32, None)), None),
    "ohne-prognose": ("2027-03-01T12:00", "sonne", 12, OHNE, None),
    "run": ("2027-03-01T12:00", "sonne", 12, RUN, None),
    "run-nebel": ("2027-03-01T12:00", "nebel", 4, RUN, None),
    "veraltet": ("2027-03-01T12:00", "sonne", 12, NORMAL, "veraltet"),
}


class Quellen(demo.DemoQuellen):
    def __init__(self, start, lage, temp, fahrplan):
        super().__init__(lambda: start)
        self.start, self.werte, self.fahrplan, self.tot = start, (lage, temp), fahrplan, False

    async def _openboards(self, sitzung, zugang, station, jetzt):
        return self._liste()

    async def _stoptimes(self, sitzung, ort, jetzt, repo_url):
        return self._liste()

    def _liste(self):
        if self.tot:
            raise QuelleFehler("Quelle fällt aus")
        aus = []
        for linie, minuten, wert in self.fahrplan:
            soll = self.start + timedelta(minutes=minuten)
            ist = None if wert in (None, "aus") else soll + timedelta(minutes=wert)
            aus.append(Abfahrt(linie, "Musterhausen Hbf", "bus" if linie == "999" else "zug", soll, ist,
                               status_aus(soll, ist, ist is not None, wert == "aus"), None,
                               "syn-%s-%d" % (linie, minuten)))
        return aus

    async def _wetter(self, sitzung, lat, lon, ua):
        return Wetter(self.werte[0], self.werte[1], self.start)


def szene(name):
    zeit, lage, temp, fahrplan, sonderfall = SZENEN[name]
    start = datetime.fromisoformat(zeit).replace(tzinfo=BERLIN)
    quellen = Quellen(start, lage, temp, fahrplan)
    quellen.kalender.termine = lambda *a: []  # Kalender gibt es in der Übersetzung noch nicht
    kern = neuer_kern(demo.DemoKern, start, quellen, ausgaenge.Attrappe(), PixooAttrappe(), feste_fahrten=[])
    warte(kern._hole_wetter(start))
    warte(kern.zeige_abfahrten(None, start))
    if sonderfall == "veraltet":
        quellen.tot, start = True, start + timedelta(minutes=6)
    warte(kern.takt(start))
    daten = kern.pixoo_daten(start)
    bilder = rendere_folge(daten, {})
    return [norm(daten), [binascii.hexlify(b).decode() for b in bilder]]


def viele(namen):
    return {name: szene(name) for name in namen}
