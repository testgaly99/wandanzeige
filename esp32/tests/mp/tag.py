"""Der ganze Kern über Nächte und Tage mit Störungen: Schlaf, Wecken, Zeitumstellung, Feiertag, Pause, Plan B, geplatzter
Anschluss, Erholung, Warnung ohne Daten, Ausfall der Quellen, Kontingente, Neustart. Läuft gleich in CPython und MicroPython."""
import json
from datetime import date, datetime, timedelta

from gemeinsam import ein, fingerabdruck, neuer_kern, norm, warte
from wandanzeige import ausgaenge, demo
from wandanzeige.modelle import BERLIN, UTC, Abschnitt, Ort, Verbindung
from wandanzeige.pixoo import PixooAttrappe
from wandanzeige.quellen import QuelleFehler
from wandanzeige.quellen.wetter import Wetter

HEIM, MITTE = "Musterhausen Mitte", "Musterhausen Umstieg"
LAGEN = ("gewitter", "hagel", "schnee", "nebel", "wolken", None, "regen", "heiter", "sonne")


def ort(name):
    return {"name": name, "lat": 50.1, "lon": 10.1, "stop_id": "syn_" + name}


def feste(name, tage, zeit, ankunft=False):
    return {"name": name, "wochentage": tage, "zeit": zeit, "ankunft": ankunft, "ziel": ort(name)}


FESTE = [feste("Nachtziel", [6], "02:27"), feste("Umsteigeziel", [6], "07:27"), feste("Ausfallziel", [6], "09:27"),
         feste("Datenlos", [6], "12:30", True), feste("Werktagsziel", [0, 1, 2], "07:27")]
# (Beginn in Berlin, Minuten). 28.3.2027: Zeitumstellung und Ostersonntag, 29.3. Ostermontag, 31.10. die doppelte Stunde
BLOECKE = [((2027, 3, 28, 0, 45), 600), ((2027, 3, 29, 6, 55), 15), ((2027, 3, 30, 6, 50), 42), ((2027, 3, 31, 6, 50), 42),
           ((2027, 10, 31, 1, 40), 120)]


def zeiten():
    r = []
    for beginn, minuten in BLOECKE:
        a = datetime(*beginn, tzinfo=BERLIN).astimezone(UTC)
        r += [(a + timedelta(minutes=i)).astimezone(BERLIN) for i in range(minuten)]
    return r


def _fahrt(tag, linie, von, nach, ab, dauer, spaet=0, aus=False):
    """Eine Fahrt; spaet=None heißt ohne Prognose. `ab` ist die Wandzeit in Minuten nach Mitternacht."""
    a = datetime(tag.year, tag.month, tag.day, ab // 60, ab % 60, tzinfo=BERLIN)
    a = a.astimezone(UTC).astimezone(BERLIN)  # die Stunde, die es im März nicht gibt
    b = (a.astimezone(UTC) + timedelta(minutes=dauer)).astimezone(BERLIN)
    ist = None if spaet is None or aus else timedelta(minutes=spaet)
    plus = lambda t: None if ist is None else (t.astimezone(UTC) + ist).astimezone(BERLIN)
    return Abschnitt("bus" if linie == "999" else "zug", linie, von, nach, a, plus(a), b, plus(b), ist is not None, aus,
                     "syn-%s-%s-%d" % (linie, tag.isoformat(), ab))


class Quellen(demo.DemoQuellen):
    def __init__(self, lauf):
        super().__init__(lambda: lauf.jetzt)
        self.lauf = lauf

    def _in(self, tag, von, bis):
        j = self.lauf.jetzt
        return j.date() == date(*tag) and von <= j.hour * 60 + j.minute < bis

    def _stoerung(self, tag, von, bis):
        if self._in(tag, von, bis):
            raise QuelleFehler("Quelle fällt aus")

    async def _openboards(self, *a):
        self._stoerung((2027, 3, 28), 8 * 60 + 25, 8 * 60 + 33)
        return await super()._openboards(*a)

    async def _stoptimes(self, *a):
        self._stoerung((2027, 3, 28), 8 * 60 + 25, 8 * 60 + 33)
        return await super()._stoptimes(*a)

    async def _aufgaben(self, *a):
        self._stoerung((2027, 3, 28), 10 * 60 + 20, 11 * 60 + 5)
        return await super()._aufgaben(*a)

    async def _hole_ics(self, *a):
        self._stoerung((2027, 3, 28), 10 * 60 + 20, 11 * 60 + 5)
        return await super()._hole_ics(*a)

    async def _wetter(self, *a):
        self._stoerung((2027, 3, 28), 9 * 60, 9 * 60 + 40)
        m = self.lauf.jetzt.minute // 5 + self.lauf.jetzt.hour
        return Wetter(LAGEN[m % len(LAGEN)], m % 30 - 9, self.lauf.jetzt)

    async def _suche_ort(self, sitzung, text, repo_url):
        return [Ort(**ort(text))]

    async def _plane(self, sitzung, von, nach, zeit, ankunft, kontingent, repo_url, jetzt):
        name = nach.name
        if name not in ("Nachtziel", "Umsteigeziel", "Ausfallziel", "Datenlos"):
            return await super()._plane(sitzung, von, nach, zeit, ankunft, kontingent, repo_url, jetzt)
        kontingent.zaehle(jetzt)
        tag, m = zeit.astimezone(BERLIN).date(), jetzt.hour * 60 + jetzt.minute
        s9 = lambda ab, spaet=0, aus=False, ziel=name: _fahrt(tag, "S9", HEIM, ziel, ab, 18, spaet, aus)
        if name == "Datenlos":
            raise QuelleFehler("Quelle fällt aus")
        if name == "Nachtziel":
            if tag.month == 10:
                return [Verbindung((s9(147, None),)), Verbindung((s9(177),))]
            self._stoerung((2027, 3, 28), 3 * 60 + 1, 3 * 60 + 12)  # Warnung um 03:07 ohne aktuelle Daten
            return [Verbindung((s9(147, 0 if m < 180 else 6),)), Verbindung((s9(240),))]
        if name == "Ausfallziel":  # Plan A fällt lange vor der Warnung aus, später auch Plan B
            return [Verbindung((s9(567, 0, m >= 542),)), Verbindung((s9(587, 0, m >= 573),)), Verbindung((s9(607, 3),))]
        bus = lambda ab, spaet=0, aus=False: _fahrt(tag, "999", MITTE, name, ab, 18, spaet, aus)
        fuss = Abschnitt("fuss", "", MITTE, MITTE, s9(465).ab_soll, None, s9(468).ab_soll, None, False, False, "")
        if von.name == MITTE:  # unterwegs, am Umstieg: der erste Bus fällt aus
            return [Verbindung((bus(472, 0, m >= 455),)), Verbindung((bus(492),))]
        spaet = 12 if 432 <= m < 438 else 4 if m >= 442 else 0
        weg = 432 <= m < 438
        return [Verbindung((s9(447, spaet, ziel=MITTE), fuss, bus(472, 4 if spaet == 4 else 0))),
                Verbindung((s9(467, 0, weg, ziel=MITTE), bus(492)))]


class Tag:
    def __init__(self):
        self.zeiten, self.platte, self.vorher, self.i_aus, self.i_pixoo = zeiten(), {}, {}, 0, 0
        self.jetzt = self.zeiten[0]
        self.aus, self.pixoo, self.quellen = ausgaenge.Attrappe(), PixooAttrappe(), Quellen(self)
        self.kern = self._kern()
        self.erledigt = set()

    def _kern(self):
        alt = ein.lade_zustand
        ein.lade_zustand = lambda pfad: json.loads(json.dumps(self.platte))
        try:
            return neuer_kern(demo.DemoKern, self.zeiten[0], self.quellen, self.aus, self.pixoo, schlaf_ab="01:00",
                              spaetestens_wach="10:00", feiertage_bayern=True, feste_fahrten=FESTE)
        finally:
            ein.lade_zustand = alt

    def _speichere(self, pfad, daten):
        self.platte = json.loads(json.dumps(daten))

    def _fuelle(self, name, n):
        k = self.kern.kontingente[name]
        while k.stand(self.jetzt) < n:
            k.zaehle(self.jetzt)

    def _neustart(self):
        self.kern = self._kern()
        self.kern.uhr_gestellt = False  # erst nach zwei Minuten antwortet der Zeitserver

    def _handlungen(self):
        k, j = self.kern, self.jetzt
        return (("28 00:50", lambda: warte(k.zeige_abfahrten(None, j))),
                ("28 00:52", lambda: warte(k.frage_route(Ort(**ort("Musterhausen West")), None, False, True, j))),
                ("28 06:30", lambda: k.geweckt(j)),
                ("28 08:20", lambda: warte(k.zeige_abfahrten("nur Busse", j))),
                ("28 08:35", lambda: setattr(self.pixoo, "antwortet", False)),
                ("28 09:12", lambda: setattr(self.pixoo, "antwortet", True)),
                ("28 09:20", lambda: self._fuelle("voice_monkey", 180)),
                ("28 09:55", lambda: warte(k.zeige_abfahrten("nur S9", j))),
                ("28 11:10", lambda: warte(k.zeige_abfahrten(None, j))),
                ("30 06:52", lambda: k.pausiere(None, date(2027, 3, 30))),
                ("30 06:56", lambda: k.pausiere(None, None)),
                ("31 07:15", self._neustart),
                ("31 07:17", lambda: setattr(k, "uhr_gestellt", True)),
                ("31 07:19", lambda: self._fuelle("transitous", 650)))

    def _stand(self):
        """Alles, was außen ankommt; Zahlen des Himmels gibt es am Chip nur mit einfacher Genauigkeit."""
        a, p = norm(self.kern.anzeige_daten(self.jetzt)), norm(self.kern.pixoo_daten(self.jetzt))
        z = json.loads(json.dumps(self.platte))
        for f in z.get("fahrten", []):  # interne Marke mit JSON darin: Umlaute stehen dort verschieden, gelesen ist es gleich
            f["gemeldet"] = [json.loads(m[13:]) if m.startswith("PLAN_B_OFFEN:") else m for m in f["gemeldet"]]
        aus, pix = norm(self.aus.protokoll[self.i_aus:]), norm(self.pixoo.protokoll[self.i_pixoo:])
        self.i_aus, self.i_pixoo = len(self.aus.protokoll), len(self.pixoo.protokoll)
        return {"anzeige": a, "pixoo": p, "zustand": z, "ausgaenge": aus, "tafel": pix,
                "status": norm(self.kern.status(self.jetzt)), "bild": fingerabdruck(self.kern._pixoo_bilder[1])}

    def schritt(self, i):
        """Ein Takt; liefert Zeit, Ansicht und nur, was sich seit dem letzten Schritt geändert hat."""
        self.jetzt = self.zeiten[i]
        marke = "%02d %02d:%02d" % (self.jetzt.day, self.jetzt.hour, self.jetzt.minute)
        alt = ein.speichere_zustand
        ein.speichere_zustand = self._speichere
        try:
            for n, (wann, tu) in enumerate(self._handlungen()):
                if wann == marke and n not in self.erledigt:
                    self.erledigt.add(n)
                    tu()
            warte(self.kern.takt(self.jetzt))
        finally:
            ein.speichere_zustand = alt
        s = self._stand()
        neu = {k: v for k, v in s.items() if v != self.vorher.get(k)}
        self.vorher = s
        return [self.jetzt.isoformat(), s["anzeige"]["ansicht"], neu]


_laufend = []


def spur(von, bis):
    """Schritte von bis (ausschließlich); setzt einen begonnenen Lauf fort."""
    if von == 0:
        _laufend[:] = [Tag()]
    return [_laufend[0].schritt(i) for i in range(von, bis)]
