"""Demo-Modus und Fake-Quellen (A3.1): das ganze Programm ohne Netz, ohne Konten und ohne Hardware.

`DemoQuellen` hat dieselben Namen und Signaturen wie die vier Quellmodule (`kern.echte_quellen()`); nur die Funktionen mit
Netzzugriff sind ersetzt, die reinen Rechenfunktionen (`filtere`, `plan_a_b`, `sortiere`, `termine`) sind die echten.
Die Daten sind erfunden (Musterhausen, S9, Bus 999) und hängen an der Uhr, damit immer Abfahrten bevorstehen.
Neben `__main__` ist dies die einzige Datei, die eine echte Uhr liest (`beschleunigte_uhr`, über `time.monotonic`).
"""
import logging
import time
from collections import Counter
from datetime import datetime, time as uhrzeit, timedelta
from types import SimpleNamespace

from . import einstellungen as ein
from .kern import Kern
from .modelle import BERLIN, UTC, Abfahrt, Abschnitt, KontingentErschoepft, Ort, Verbindung, status_aus
from .quellen import kalender, openboards, todoist, transitous
from .quellen.wetter import Wetter

log = logging.getLogger(__name__)
HINWEIS = "Demo: erfundene Daten, keine echten Abfahrten"
RASTER_MIN = 7  # Züge fahren zu den Minuten :07, :27 und :47 (alle 20 Min.)
FAHRZEIT = timedelta(minutes=25)


def parse_start(text: str) -> datetime:
    """ISO-Zeit; ohne Versatz gilt Berlin. ValueError, wenn es keine ISO-Zeit ist."""
    t = datetime.fromisoformat(text)
    return t.replace(tzinfo=BERLIN) if t.tzinfo is None else t.astimezone(BERLIN)


def beschleunigte_uhr(start: datetime, tempo: float, monotonic=time.monotonic):
    """uhr() ohne Argumente: `start` plus verstrichene echte Zeit mal `tempo`, gerechnet über UTC."""
    t0 = monotonic()
    start_utc = start.astimezone(UTC)
    return lambda: (start_utc + timedelta(seconds=(monotonic() - t0) * tempo)).astimezone(BERLIN)


def _erster_zug_ab(zeit: datetime) -> datetime:
    """Erster Rasterzug ab `zeit` (einschließlich), in UTC."""
    z = zeit.astimezone(UTC)
    t = z.replace(second=0, microsecond=0)
    if t < z:
        t += timedelta(minutes=1)
    return t + timedelta(minutes=(RASTER_MIN - t.minute) % 20)


def _verbindung(ab: datetime, von: Ort, nach: Ort) -> Verbindung:
    ab = ab.astimezone(UTC)
    ab, an = ab.astimezone(BERLIN), (ab + FAHRZEIT).astimezone(BERLIN)
    return Verbindung((Abschnitt("zug", "S9", von.name, nach.name, ab, ab, an, an, True, False,
                                 f"syn-s9-{ab.astimezone(UTC).isoformat()}"),))


def demo_orte() -> tuple[Ort, Ort]:
    return Ort("Musterhausen Mitte", 50.0, 10.0, "syn_stop_a"), Ort("Musterhausen Hbf", 50.1, 10.1, "syn_stop_b")


def _tafel(jetzt: datetime) -> list[Abfahrt]:
    """S9 alle 20 Min. und Bus 999 alle 30 Min. in den nächsten zwei Stunden. Jeder Status kommt vor: pünktlich, +3,
    ohne Prognose (nie grün) und Ausfall; das Muster hängt an der Zugnummer, nicht an der Uhrzeit."""
    ab = jetzt.astimezone(UTC) - timedelta(minutes=5)
    aus = []
    for art, linie, ziel, takt, versatz, muster in (
            ("zug", "S9", "Musterhausen Hbf", 20, RASTER_MIN, (0, 3, 0, None, 0, "aus")),
            ("bus", "999", "Musterhausen Süd", 30, 0, (0, 6, 0, None))):
        t = ab.replace(second=0, microsecond=0)
        t += timedelta(minutes=(versatz - t.minute) % takt)
        while t < ab + timedelta(hours=2):
            n = int(t.timestamp() // 60 // takt)
            m = muster[n % len(muster)]
            soll = t.astimezone(BERLIN)
            ist = None if m in (None, "aus") else (t + timedelta(minutes=m)).astimezone(BERLIN)  # t ist UTC (Regel 17)
            aus.append(Abfahrt(linie, ziel, art, soll, ist, status_aus(soll, ist, ist is not None, m == "aus"),
                               "1" if art == "zug" else None, f"syn-{linie}-{t.isoformat()}"))
            t += timedelta(minutes=takt)
    return aus


def _ics(jetzt: datetime) -> bytes:
    heute = jetzt.astimezone(BERLIN).date()

    def z(tag, h, m):
        return datetime.combine(tag, uhrzeit(h, m), BERLIN).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")

    def termin(i, titel, beginn, ende):
        return ["BEGIN:VEVENT", f"UID:syn-{i}@demo.invalid", "DTSTAMP:20270101T000000Z", f"SUMMARY:{titel}",
                f"DTSTART:{beginn}", f"DTEND:{ende}", "END:VEVENT"]
    zeilen = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//wandanzeige//demo//DE",
              *termin(1, "Demo-Termin heute", z(heute, 18, 0), z(heute, 19, 0)),
              *termin(2, "Demo-Termin morgen", z(heute + timedelta(days=1), 9, 0), z(heute + timedelta(days=1), 10, 0)),
              "END:VCALENDAR"]
    return ("\r\n".join(zeilen) + "\r\n").encode()


class DemoQuellen:
    """Ersatz für `kern.echte_quellen()`. `aufrufe` zählt je Dienst, `plan_je_ziel` die /plan-Abfragen je Zielname."""

    def __init__(self, uhr):
        self.uhr = uhr
        self.aufrufe, self.plan_je_ziel = Counter(), Counter()
        self.openboards = SimpleNamespace(hole_abfahrten=self._openboards, filtere=openboards.filtere)
        self.transitous = SimpleNamespace(hole_abfahrten=self._stoptimes, plane=self._plane,
                                          plan_a_b=transitous.plan_a_b, suche_ort=self._suche_ort)
        self.todoist = SimpleNamespace(hole_aufgaben=self._aufgaben, sortiere=todoist.sortiere)
        self.kalender = SimpleNamespace(hole_ics=self._hole_ics, termine=kalender.termine)
        self.wetter = SimpleNamespace(hole_wetter=self._wetter)

    async def _openboards(self, sitzung, zugang, station, jetzt):
        self.aufrufe["openboards"] += 1
        return _tafel(jetzt)

    async def _stoptimes(self, sitzung, ort, jetzt, repo_url):
        self.aufrufe["transitous_stoptimes"] += 1
        return _tafel(jetzt)

    async def _wetter(self, sitzung, lat, lon, ua):
        self.aufrufe["wetter"] += 1
        return Wetter("heiter", 12, self.uhr())

    async def _plane(self, sitzung, von, nach, zeit, ankunft, kontingent, repo_url, jetzt):
        """Wie das echte `plane`: Kontingent prüfen, jede Anfrage zählen. Abfahrt: die zwei ersten Züge ab `zeit`;
        Ankunft: die zwei letzten Züge, die bis `zeit` ankommen."""
        if not kontingent.darf(jetzt):
            raise KontingentErschoepft(kontingent.name)
        kontingent.zaehle(jetzt)
        self.aufrufe["transitous_plan"] += 1
        self.plan_je_ziel[nach.name] += 1
        if ankunft:
            spaet = _erster_zug_ab(zeit.astimezone(UTC) - FAHRZEIT - timedelta(minutes=19, seconds=59))  # letzter Zug mit an <= zeit
            zuege = [spaet - timedelta(minutes=20), spaet]
        else:
            erst = _erster_zug_ab(zeit)
            zuege = [erst, erst + timedelta(minutes=20)]
        return [_verbindung(t, von, nach) for t in zuege]

    async def _suche_ort(self, sitzung, text, repo_url):
        self.aufrufe["transitous_geocode"] += 1
        return [demo_orte()[1]] if text.strip() else []

    async def _aufgaben(self, sitzung, token, projekt):
        self.aufrufe["todoist"] += 1
        heute = self.uhr().astimezone(BERLIN).date()
        return [todoist.Aufgabe("Demo: Müll rausbringen", heute), todoist.Aufgabe("Demo: Paket abholen", heute + timedelta(days=2)),
                todoist.Aufgabe("Demo: irgendwann", None)]

    async def _hole_ics(self, sitzung, url):
        self.aufrufe["kalender"] += 1
        return _ics(self.uhr())


def demo_einstellungen(start: datetime, port: int = 8081) -> dict:
    """Einstellungen der Demo: eine tägliche Fahrt, die der Warnung 30 Min. nach dem Start entgegenläuft. Der Schlaf
    ist auf eine Minute geschrumpft, damit die Demo nie schwarz ist. Port 8081 (oder `port`), damit sie neben dem echten Dienst läuft."""
    heim, ziel = demo_orte()
    fahrt = _erster_zug_ab(start.astimezone(UTC) + timedelta(minutes=30)).astimezone(BERLIN)
    return {"heimat": {"name": heim.name, "lat": heim.lat, "lon": heim.lon, "stop_id": heim.stop_id},
            "openboards_station": "demo", "repo_url": "https://example.invalid/demo", "fussweg_min": 5,
            "schlaf_ab": "00:00", "spaetestens_wach": "00:01", "feiertage_bayern": False,
            "todoist_projekt": "Demo", "port": port, "bildschirm_methode": "pixoo",
            "pixoo": {**ein.STANDARD["pixoo"], "ip": "127.0.0.1"},  # die Attrappe ruft nichts auf
            "voice_monkey_geraete": {"lampen": "demo-lampen", "ansage": "demo-ansage"},
            "feste_fahrten": [{"name": "Demo", "wochentage": list(range(7)), "zeit": fahrt.strftime("%H:%M"),
                               "ankunft": False, "ziel": {"name": ziel.name, "lat": ziel.lat, "lon": ziel.lon,
                                                          "stop_id": ziel.stop_id}}]}


DEMO_GEHEIMNISSE = {"db_client_id": "demo-id", "db_api_key": "demo-key", "ntfy_thema": "demo-thema",
                    "voice_monkey_token": "demo-token", "todoist_token": "demo-todoist",
                    "ics_1": "https://example.invalid/demo.ics"}


def bereite_datenordner(ordner, start: datetime, port: int = 8081) -> None:
    ein.speichere(ordner / "einstellungen.json", demo_einstellungen(start, port))
    ein.speichere_geheimnisse(ordner / "geheimnisse.json", dict(DEMO_GEHEIMNISSE))


class DemoKern(Kern):
    """Der echte Kern, dessen Anzeige den Hinweis „Demo“ vor jeden anderen Hinweis stellt."""

    def anzeige_daten(self, jetzt: datetime) -> dict:
        d = super().anzeige_daten(jetzt)
        d["hinweis"] = " · ".join(x for x in (HINWEIS, d["hinweis"]) if x)
        return d

    def _pixoo_hinweis(self, d, jetzt) -> str | None:
        return " · ".join(self._hinweise(jetzt)) or None  # der Demo-Zusatz verdrängte die dritte Abfahrt



class DrehbuchKern(DemoKern):
    """Nur für `--demo`: schaltet nach einem festen Drehbuch durch die Ansichten, damit man alle sieht, ohne Alexa.
    Die Warnung der täglichen Demo-Fahrt kommt von selbst und hat Vorrang. Eine Route wird nie gestartet."""

    STATION = timedelta(minutes=20)  # Startwert (D-67): Zeit je Station, simuliert
    ABLAUF = ("dashboard", "abfahrten", "dashboard", "route", "auswahl", "qr", "dashboard")

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._db_start = self._db_letzt = None

    async def takt(self, jetzt: datetime) -> None:
        await super().takt(jetzt)
        t = jetzt.astimezone(UTC)  # Regel 17
        self._db_start = self._db_start or t
        n = (t - self._db_start) // self.STATION  # fortlaufende Nummer; nach einem Sprung der Uhr zählt nur die Station
        minute = (t - self._db_start) // timedelta(minutes=1)
        schritt = (n, minute if self.ABLAUF[n % len(self.ABLAUF)] in ("auswahl", "qr") else 0)  # Overlays laufen nach 2 Min. ab
        if schritt == self._db_letzt:
            return
        self._db_letzt = schritt
        try:
            await self._station(self.ABLAUF[n % len(self.ABLAUF)], jetzt)
        except Exception as x:  # das Drehbuch darf den Takt nie stören
            log.warning("Drehbuch: %s", type(x).__name__)

    async def _station(self, name: str, jetzt: datetime) -> None:
        ziel = demo_orte()[1]
        if name == "abfahrten":
            await self.zeige_abfahrten(None, jetzt)
            return
        self.ausblenden(jetzt)
        if name == "route":
            await self.frage_route(ziel, None, False, True, jetzt)
        elif name == "auswahl":
            self.zeige_auswahl([ziel, Ort("Musterhausen Nord", 50.2, 10.2, "syn_stop_c"),
                                Ort("Musterhausen Ost", 50.3, 10.3, "syn_stop_d")], jetzt)
        elif name == "qr":
            self.zeige_einstellungen_qr(jetzt)
