"""Das Demo-Drehbuch in Schritten zu 30 simulierten Sekunden."""
from datetime import datetime, timedelta

from gemeinsam import fingerabdruck, neuer_kern, norm, warte
from wandanzeige import ausgaenge, demo
from wandanzeige.modelle import BERLIN, UTC
from wandanzeige.pixoo import PixooAttrappe
from wandanzeige.quellen import kalender

START = datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN)


class Quellen(demo.DemoQuellen):
    """Ohne Kalender-Dateien: icalendar gibt es in der Übersetzung noch nicht."""

    def __init__(self, uhr):
        super().__init__(uhr)
        self.kalender.termine = lambda *a: []

    async def _hole_ics(self, sitzung, url):
        return b""


class Lauf:
    def __init__(self):
        kalender.termine = lambda *a: []
        self.jetzt, self.aus = START, ausgaenge.Attrappe()
        self.kern = neuer_kern(demo.DrehbuchKern, START, Quellen(lambda: self.jetzt), self.aus, PixooAttrappe())

    def takt(self, i):
        self.jetzt = (START.astimezone(UTC) + timedelta(seconds=30 * i)).astimezone(BERLIN)
        warte(self.kern.takt(self.jetzt))

    def stand(self):
        """(Ansicht, Anzeige-Daten, Pixoo-Daten, Bild); der QR-Code ist in der Übersetzung eine Attrappe."""
        a = self.kern.anzeige_daten(self.jetzt)
        p = self.kern.pixoo_daten(self.jetzt)
        bild = fingerabdruck(self.kern._pixoo_bilder[1])
        gezeichnet = self.kern._pixoo_bilder[0][0]["ansicht"]  # das Drehbuch schaltet erst nach dem Zeichnen um
        if gezeichnet in ("EINSTELLUNGEN_QR", "PASSWORT_CODE"):  # QR-Attrappe bzw. Zufallscode
            bild = None
        for d in (a, p):
            if d["qr"]:
                d["qr"] = d["qr"]["url"]
            if d["code"]:
                d["code"] = len(d["code"])
        return [a["ansicht"], norm(a), norm(p), bild]


def spur(schritte):
    lauf, r = Lauf(), []
    for i in range(schritte):
        lauf.takt(i)
        r.append(lauf.stand())
    return r
