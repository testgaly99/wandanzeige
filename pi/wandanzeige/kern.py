"""Kern des Pi-Programms (A2.1, Vertrag V6): Abfrage-Takt, Zustand, Neustart, Überwachung.

`takt(jetzt)` läuft alle 5 s und ruft nie selbst die Uhr ab. Quellen und Ausgänge werden hineingegeben
(echte Module oder Attrappen). Fehler einer Quelle erreichen nie die Anzeige: alter Stand bleibt, die
Frische-Anzeige wird „veraltet“. Rechnen und Vergleichen nur über UTC, Berlin nur für Anzeige und Wanduhr.
Im Log steht nur der Typ einer Ausnahme (Texte von aiohttp enthalten URLs mit Geheimnissen).
"""
import asyncio
import copy
import dataclasses
import json
import logging
import re
import time as time_
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

import aiohttp

from . import ansicht as ans
from . import einstellungen as ein
from . import himmel
from .einstellungen_api import EinmalCode, qr_svg
from .kontingente import Kontingent, standard_kontingente
from .pixoo import HERZSCHLAG, PixooAttrappe, adresse_aus
from .pixoo_abfahrten import sichtbare_zeilen
from .pixoo_bild import rendere_schritte
from .modelle import (BERLIN, UTC, Abfahrt, Abschnitt, Ansicht, KontingentErschoepft, Ort, Status,
                      Verbindung, losgehzeit, status_aus, status_text, zu_berlin)
from .quellen import QuelleFehler
from .quellen.openboards import linie_norm
from .quellen.transitous import VERSION, user_agent
from .ueberwachung import pruefe
from .warnungen import (HINWEIS_VOICE_MONKEY, UeberwachteFahrt, _finde, _kaputt, _schluessel, bewerte,
                        feste_fahrten_heute, kanaele, naechste_abfrage)

log = logging.getLogger(__name__)

INTERVALL_S = {"abfahrten": 60, "kalender": 15 * 60, "todos": 5 * 60, "route": 5 * 60}
KALENDER_GRENZE_MIN, TODOS_GRENZE_MIN, WARNUNG_GRENZE_MIN = 30, 10, 6  # Startwerte (2x Takt, 5-Min.-Raster + Puffer)
KALENDER_TAGE = 7
KALENDER_NACH_FEHLER = timedelta(minutes=5)  # sonst bliebe er nach einem Aussetzer eine Viertelstunde leer
ANZAHL = {"klein": 3, "mittel": 5, "gross": 8}
WETTER_ABSTAND, WETTER_NACH_FEHLER = timedelta(minutes=30), timedelta(minutes=10)  # ab dem letzten Versuch
WETTER_GILT = timedelta(hours=2)  # danach lieber kein Wetter als altes
QUELLE_TEXT = "Verbindungsdaten: Transitous – transitous.org/sources · Karten- und Ortsdaten © OpenStreetMap-Mitwirkende"  # Transitous-Auflage: auch OSM nennen
HINWEIS_GEHEIMNISSE = "Die Datei mit Passwort und Zugangsdaten ist beschädigt. Bitte neu einrichten."
HINWEIS_TRANSITOUS = ("Transitous: Tageslimit fast erreicht, keine neuen Verbindungsabfragen bis Mitternacht. "
                      "Bildschirm und Handy laufen weiter.")
QUELLEN_NAMEN = ("openboards", "transitous", "verbindungen", "kalender", "todos", "pixoo")
TITEL = {"openboards": "Abfahrten (OpenBoards)", "transitous": "Abfahrten (Transitous)",
         "verbindungen": "Verbindungen", "kalender": "Kalender", "todos": "Aufgaben", "pixoo": "Pixoo-Anzeige"}
WOCHENTAGE = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
MONATE = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September",
          "Oktober", "November", "Dezember")
EPOCHE = datetime(2000, 1, 1, tzinfo=UTC)
GEWARNT = {"WARNUNG_START", "KEINE_VERBINDUNG", "KV_GEMELDET"}  # schon gemeldet (R15, R18 b: auch ohne WARNUNG_START)


def _u(t: datetime) -> datetime:
    return t.astimezone(UTC)


def _hm(t: datetime) -> str:
    return t.astimezone(BERLIN).strftime("%H:%M")


def _min(t: datetime) -> datetime:
    return t.replace(second=0, microsecond=0)


def _fahrten(v: Verbindung) -> list[Abschnitt]:
    return [a for a in v.abschnitte if a.art != "fuss"]


def veraltet(letzter_erfolg: Optional[datetime], jetzt: datetime, grenze_min: int) -> bool:
    """Ohne Erfolg oder älter als `grenze_min` (genau die Grenze gilt noch als frisch)."""
    return letzter_erfolg is None or _u(jetzt) - _u(letzter_erfolg) > timedelta(minutes=grenze_min)


def brauche_abruf(quelle: str, ansicht: Ansicht, letzter: Optional[datetime], jetzt: datetime, e: dict) -> bool:
    """Takte: Abfahrten 60 s (nur sichtbar oder bei Warnung), Kalender 15 Min., To-dos 5 Min.,
    offene Route 5 Min. Nachts und ohne gestellte Uhr nichts.
    `letzter` ist der letzte Versuch (nicht der letzte Erfolg), sonst hämmert eine tote Quelle alle 5 s."""
    if ansicht in (Ansicht.SCHLAF, Ansicht.UHR_WIRD_GESTELLT):
        return False
    if quelle == "abfahrten" and ansicht not in (Ansicht.ABFAHRTEN, Ansicht.WARNUNG):
        return False
    if quelle in ("kalender", "todos") and not any(w["art"] == quelle and w["an"] for w in e["widgets"]):
        return False
    return letzter is None or _u(jetzt) - _u(letzter) >= timedelta(seconds=INTERVALL_S[quelle])


def echte_quellen():
    from .quellen import kalender, openboards, todoist, transitous, wetter
    return SimpleNamespace(openboards=openboards, transitous=transitous, kalender=kalender, todoist=todoist,
                           wetter=wetter)


def _ort_dict(o: Ort) -> dict:
    return dataclasses.asdict(o)


_LEER = Ort("", None, None, "")


def _v_dict(v: Optional[Verbindung]):
    return None if v is None else UeberwachteFahrt("", "route", v, _LEER, EPOCHE, False).als_dict()["verbindung"]


def _v_aus(liste) -> Optional[Verbindung]:
    if liste is None:
        return None
    return UeberwachteFahrt.aus_dict({"id": "", "art": "route", "verbindung": liste, "ziel": _ort_dict(_LEER),
                                      "zeit": EPOCHE.isoformat(), "ankunft": False, "gemeldet": []}).verbindung


@dataclass
class Route:
    ziel: Ort
    zeit: Optional[datetime]
    ankunft: bool
    heim: bool  # True: von der Heimatstation zu `ziel`, False: von `ziel` nach Hause
    plan_a: Verbindung
    plan_b: Optional[Verbindung]
    erfolg: datetime

    def als_dict(self) -> dict:
        return {"ziel": _ort_dict(self.ziel), "zeit": self.zeit.isoformat() if self.zeit else None,
                "ankunft": self.ankunft, "heim": self.heim, "plan_a": _v_dict(self.plan_a),
                "plan_b": _v_dict(self.plan_b), "erfolg": self.erfolg.isoformat()}

    @classmethod
    def aus_dict(cls, d: dict) -> "Route":
        return cls(Ort(**d["ziel"]), zu_berlin(d["zeit"]) if d["zeit"] else None, d["ankunft"], d["heim"],
                   _v_aus(d["plan_a"]), _v_aus(d["plan_b"]), zu_berlin(d["erfolg"]))


_FILTERWORT = {"BUS": "bus", "BUSSE": "bus", "ZUG": "zug", "ZÜGE": "zug", "ZUEGE": "zug", "BAHN": "zug", "SBAHN": "sbahn",
               "SBAHNEN": "sbahn"}


def _filter_norm(f) -> Optional[str]:
    """Sprachfilter (Kanonwerte von FILTER_TEXT) in die Form von `filtere`: „nur Busse“ → "bus", „nur Bus 999“ → "999".
    Fremde Wörter filtern nicht, sonst hieße es „Gerade fährt nichts“, obwohl etwas fährt."""
    s = (f or "").strip()
    if s.lower() == "die züge":  # der Hauptbefehl „zeig die Züge“: alle Linien, nicht nur Züge
        return None
    for wort in ("nur ", "die ", "den "):
        if s.lower().startswith(wort):
            s = s[len(wort):].strip()
    s = linie_norm(s)
    if s in _FILTERWORT:
        return _FILTERWORT[s]
    m = re.match(r"(SBAHN|BUSLINIE|LINIE|BUS|ZUG)?([A-Z]*\d+[A-Z]?)$", s)  # MicroPythons re kennt keine Flags
    if not m:
        return None
    return "S" + m.group(2) if m.group(1) == "SBAHN" and m.group(2)[0] != "S" else m.group(2)


def _filter_art(f) -> Optional[str]:
    """Im Befehl genanntes Verkehrsmittel vor einer Liniennummer („nur Bus 999“ → "bus"), sonst None."""
    m = re.match(r"\s*(?:nur\s+)?(bus|zug)\s+\S*\d", (f or "").lower())
    return m.group(1) if m else None


class Kern:
    def __init__(self, einstellungen, geheimnisse, zustand_pfad, quellen, ausgaenge, uhr_gestellt, *,
                 sitzung=None, einstellungen_url=None, geheimnisse_defekt=False, pixoo=None):
        self.einstellungen = einstellungen
        self.geheimnisse = self._bereinige(geheimnisse)
        self.geheimnisse_defekt = geheimnisse_defekt
        self.zustand_pfad = Path(zustand_pfad)
        self.einstellungen_pfad = self.zustand_pfad.parent / "einstellungen.json"
        self.geheimnisse_pfad = self.zustand_pfad.parent / "geheimnisse.json"
        self.einstellungen_url = einstellungen_url
        self.q, self.aus, self.uhr_gestellt, self._sitzung = quellen, ausgaenge, uhr_gestellt, sitzung
        self.pixoo = pixoo or PixooAttrappe()
        self.einmal_code = EinmalCode()
        # dauerhaft (zustand.json)
        self.fahrten: list[UeberwachteFahrt] = []
        self.starts: dict[str, dict] = {}
        self.warntexte: dict[str, str] = {}
        self.pausen: dict[str, str] = {}
        self.kontingente = standard_kontingente()
        self.gemeldet: set[str] = set()  # fahrtübergreifende Marken (Hinweise einmal je Tag/Monat)
        self.geweckt_am: Optional[datetime] = None
        self.route: Optional[Route] = None
        self.route_seit: Optional[datetime] = None  # letzter Befehl, der die Route gezeigt hat (D-107)
        self._schlaf_am: Optional[str] = None
        self._feste_am: Optional[str] = None
        # nur im Speicher
        self.abfahrten_offen, self.filter, self.overlay = False, None, None
        self.filter_art: Optional[str] = None
        self.abfahrten_seit: Optional[datetime] = None  # wie `abfahrten_offen` nur im Speicher
        self.auswahl: list[Ort] = []
        self.zuletzt_gestartet: Optional[Route] = None  # für die Antwort auf „Favorit starten“ (befehle, M4)
        self.qr = self.code = None
        self.ab_cache: dict[str, tuple[list[Abfahrt], datetime]] = {}
        self.kal: dict[str, tuple[list, datetime]] = {}
        self.kal_fehler: set[str] = set()
        self.kal_ausgelassen = {}  # Name -> Zahl der nicht lesbaren Termine (nur die Fassung für den ESP32 zählt sie)
        self.todos = None
        self._wetter, self._wetter_ort, self._wetter_ab = None, None, None  # Wert, Koordinaten, nächster Versuch
        self._pixoo_bilder = (None, None)  # (Daten und Kürzel, Einzelbilder): gleiche Daten nicht neu malen
        self._himmel_je_minute = (None, None)  # ((Minute, Ort), Wert): die Rechnung dauert auf dem ESP32
        self._pixoo_aufgabe = None  # sendet neben dem Takt: eine bewegte Ansicht dauert am Gerät 12 s
        self.kalender_nebenher = False  # True am ESP32: Laden und Rechnen dauern dort Minuten, der Takt darf nicht warten
        self._kalender_aufgabe = None
        self._pixoo_vor = []  # einmalige Aufrufe, vor dem nächsten Bild (Summer, alte Tafel aus)
        self._pixoo_soll = None  # neuester Auftrag (jetzt, Adresse, Token, (Daten, Kürzel)); ältere zählen nicht mehr
        self._letzter, self._erfolg, self._ausfall_seit = {}, {}, {}
        self._quellensperre = {}  # Quelle -> Lock
        self._fahrt_letzte, self._fahrt_erfolg, self._orte = {}, {}, {}
        self._temp_h = OrderedDict()  # Reihenfolge der Hinweise; dicts sind in MicroPython ungeordnet
        self._bildschirm, self._bildschirm_versuch, self._bildschirm_am = None, None, None
        self._bildschirm_wahl = 0  # zählt jeden Wechsel von Methode oder Adresse
        self.bruecke_verbunden, self.bruecke_seit, self._jetzt = False, None, None
        self._geschrieben, self._takt_beginn = None, 0
        self._lade_zustand()

    @classmethod
    def laden(cls, datenordner, quellen, ausgaenge, uhr_gestellt, **kw) -> "Kern":
        """Lädt Einstellungen und Geheimnisse aus dem Datenordner. Eine kaputte Geheimnisdatei bleibt liegen:
        Die Anzeige läuft mit Hinweis, und `passwort-setzen` ist gesperrt (sonst sähe der Pi wie neu aus)."""
        d = Path(datenordner)
        try:
            g, defekt = ein.lade_geheimnisse(d / "geheimnisse.json"), False
        except ValueError:
            g, defekt = {}, True
        return cls(ein.lade(d / "einstellungen.json"), g, d / "zustand.json", quellen, ausgaenge, uhr_gestellt,
                   geheimnisse_defekt=defekt, **kw)

    @staticmethod
    def _bereinige(g: dict) -> dict:
        return {k: v.strip() if isinstance(v, str) else v for k, v in g.items()}  # eingefügte Werte: Umbruch am Ende

    # --- Zustand -----------------------------------------------------------------
    def _lade_zustand(self):
        def versuche(f):
            try:
                f()
            except (KeyError, TypeError, ValueError, AttributeError):
                log.warning("Zustand: ein Teil ist unlesbar und wird ignoriert")
        for name, wert in self._aus_zustand(ein.lade_zustand(self.zustand_pfad), versuche).items():
            setattr(self, name, wert)
        self._geschrieben = json.dumps(self._zustand_dict(), sort_keys=True)

    @staticmethod
    def _aus_zustand(z: dict, versuche) -> dict:
        """Attributname -> Wert aus dem gespeicherten Zustand; was fehlt, bekommt den Anfangswert. `versuche(f)` ruft f auf
        und entscheidet, was bei einem unlesbaren Teil geschieht."""
        a = {"fahrten": [], "starts": {}, "warntexte": {}, "pausen": {}, "kontingente": standard_kontingente(),
             "gemeldet": set(), "geweckt_am": None, "route": None, "route_seit": None,
             "_schlaf_am": z.get("schlaf_am"), "_feste_am": z.get("feste_am")}

        def fahrten():
            for d in z.get("fahrten", []):
                versuche(lambda d=d: a["fahrten"].append(UeberwachteFahrt.aus_dict(d)))

        def kontingente():
            for n, d in z.get("kontingente", {}).items():
                if n in a["kontingente"]:
                    a["kontingente"][n] = Kontingent.aus_dict(d)

        versuche(fahrten)
        versuche(kontingente)
        versuche(lambda: a["starts"].update({k: dict(v) for k, v in z.get("starts", {}).items()}))
        versuche(lambda: a["warntexte"].update({k: str(v) for k, v in z.get("warntexte", {}).items()}))
        versuche(lambda: a["pausen"].update({k: str(v) for k, v in z.get("pausen", {}).items()}))
        versuche(lambda: a["gemeldet"].update(str(x) for x in z.get("gemeldet", [])))
        versuche(lambda: a.update(geweckt_am=zu_berlin(z["geweckt_am"]) if z.get("geweckt_am") else None))
        versuche(lambda: a.update(route=Route.aus_dict(z["route"]) if z.get("route") else None))
        versuche(lambda: a.update(route_seit=zu_berlin(z["route_seit"]) if z.get("route_seit") else None))
        return a

    def _zustand_dict(self) -> dict:
        ids = {f.id for f in self.fahrten}
        return {"fahrten": [f.als_dict() for f in self.fahrten],
                "starts": {k: v for k, v in self.starts.items() if k in ids},
                "warntexte": {k: v for k, v in self.warntexte.items() if k in ids},
                "pausen": self.pausen, "kontingente": {n: k.als_dict() for n, k in self.kontingente.items()},
                "gemeldet": sorted(self.gemeldet),
                "geweckt_am": self.geweckt_am.isoformat() if self.geweckt_am else None,
                "schlaf_am": self._schlaf_am, "feste_am": self._feste_am,
                "route": self.route.als_dict() if self.route else None,
                "route_seit": self.route_seit.isoformat() if self.route and self.route_seit else None}

    def _speichere(self):
        """Atomar, aber nur bei Änderung (schont die SD-Karte). Ein Schreibfehler stoppt nichts."""
        d = self._zustand_dict()
        s = json.dumps(d, sort_keys=True)
        if s == self._geschrieben:
            return
        try:
            ein.speichere_zustand(self.zustand_pfad, d)
            self._geschrieben = s
        except OSError as x:
            log.warning("Zustand nicht gespeichert: %s", type(x).__name__)

    # --- Hilfen --------------------------------------------------------------------
    def _sitz(self):
        if self._sitzung is None:
            self._sitzung = aiohttp.ClientSession()
        return self._sitzung

    async def schliesse(self):
        for a in (self._pixoo_aufgabe, self._kalender_aufgabe):
            if a is not None and not a.done():
                a.cancel()
                await asyncio.gather(a, return_exceptions=True)
        if self._sitzung is not None and hasattr(self._sitzung, "close"):
            await self._sitzung.close()

    def _heim(self) -> Ort:
        h = self.einstellungen["heimat"]
        if not h:
            raise QuelleFehler("Heimatstation fehlt")
        return Ort(**h)

    def _ok(self, name, jetzt):
        self._erfolg[name] = jetzt
        self._ausfall_seit.pop(name, None)

    def _fehl(self, name, jetzt, x):
        self._ausfall_seit.setdefault(name, jetzt)
        log.warning("%s: %s", name, type(x).__name__)

    def _temp(self, key, text, jetzt, minuten=10):
        self._temp_h[key] = (text, _u(jetzt) + timedelta(minutes=minuten))

    def _az(self, jetzt) -> ans.Zustand:
        return ans.Zustand(self.uhr_gestellt, tuple(f.id for f in self._aktive(jetzt)), self.route,
                           self.abfahrten_offen, self.filter, self.overlay, self.geweckt_am)

    def _ansicht(self, jetzt) -> Ansicht:
        return ans.waehle_ansicht(self._az(jetzt), jetzt, self.einstellungen)

    @staticmethod
    def _bevor(f, jetzt) -> bool:
        """Noch nicht losgefahren. Nur solche Fahrten zeigt die Warnansicht (Design §6: sie endet mit der Abfahrt);
        Überwachung und Handy laufen über `self.fahrten` weiter (I6)."""
        fa = _fahrten(f.verbindung) if f.verbindung is not None else []
        return bool(fa) and "UNTERWEGS" not in f.gemeldet and _u(jetzt) < _u(fa[0].ab_ist or fa[0].ab_soll)

    def _aktive(self, jetzt) -> list[UeberwachteFahrt]:
        return [f for f in self.fahrten if "WARNUNG_START" in f.gemeldet and "ENDE" not in f.gemeldet
                and self._bevor(f, jetzt)]

    def _entferne(self, fid):
        if any(f.id == fid and f.art == "fest" and f.gemeldet & (GEWARNT | {"ENDE"}) for f in self.fahrten):
            self.gemeldet.add("FEST:" + fid)  # Tagesmarke: heute nicht neu anlegen, sonst käme die Warnung doppelt (M2)
        self.fahrten = [f for f in self.fahrten if f.id != fid]
        self.starts.pop(fid, None)
        self.warntexte.pop(fid, None)
        self._fahrt_letzte.pop(fid, None)
        self._fahrt_erfolg.pop(fid, None)

    # --- Takt ----------------------------------------------------------------------
    async def takt(self, jetzt: datetime) -> None:
        self._jetzt = jetzt
        self._takt_beginn = time_.monotonic()  # nur Abstandsmessung, keine Fachzeit
        # Die Tafel zuerst: nur so liegt zwischen zwei Anfragen wirklich eine Minute (Zusage an die DB). Dann die Fahrten:
        # eine Warnung wartet nicht auf Kalender oder Aufgaben
        schritte = (self._schlaf_pruefen, self._ablaufen, self._feste_laden, self._tafel, self._fahrten_abfragen,
                    self._abrufe, self._ueberwachen, self._qr_ohne_passwort) if self.uhr_gestellt else ()
        # das Wetter zuletzt: ein langsamer Dienst verzögert weder Warnung noch Bild
        for schritt in (*schritte, self._bildschirm_pflegen, self._pixoo_zeichnen, self._hole_wetter):
            try:
                await schritt(jetzt)
            except Exception as x:  # der Takt darf nie sterben
                log.warning("Takt: %s in %s", type(x).__name__, schritt.__name__)
            await asyncio.sleep(0)  # der ESP32 rechnet lange: dazwischen darf ein Alexa-Befehl antworten
        self._speichere()

    def _spaet(self) -> bool:
        """Hängen viele Dienste zugleich, beginnt dieser Takt nichts Neues mehr; es bleibt fällig und kommt im nächsten.
        Sonst dauerte er Minuten, und der ESP32 startet nach 120 s ohne fertigen Takt neu."""
        return time_.monotonic() - self._takt_beginn > 30

    async def _schlaf_pruefen(self, jetzt):
        """Wanduhr: Um schlaf_ab (01:00) endet der „Tag“; Route und Abfahrten von gestern werden geschlossen,
        auch nach einem Neustart danach (zustand.json merkt sich die Nacht)."""
        lokal = jetzt.astimezone(BERLIN)
        tag = lokal.date() if lokal.time().replace(tzinfo=None) >= ans._hhmm(self.einstellungen["schlaf_ab"]) \
            else lokal.date() - timedelta(days=1)
        if self._schlaf_am != tag.isoformat():
            z = ans.schlafbeginn(self._az(jetzt))
            self.route, self.abfahrten_offen, self.filter = z.route, z.abfahrten_offen, z.filter
            self._schlaf_am = tag.isoformat()
            self._speichere()

    async def _ablaufen(self, jetzt):
        """D-107: Abfahrten und offene Route enden ohne neuen Befehl; D-102: die Route auch nach der Abfahrt von
        Plan A. Fehlt der Stempel (alte zustand.json, Befehl vor gestellter Uhr), zählt er ab jetzt."""
        e = self.einstellungen

        def um(seit, minuten):
            return _u(jetzt) - _u(seit) >= timedelta(minutes=minuten)
        if self.abfahrten_offen:
            self.abfahrten_seit = self.abfahrten_seit or jetzt
            if um(self.abfahrten_seit, e["ansicht_abfahrten_min"]):
                self.abfahrten_offen, self.filter = False, None
        if self.route is not None:
            self.route_seit = self.route_seit or jetzt
            fa = _fahrten(self.route.plan_a)
            if not fa or um(self.route_seit, e["ansicht_route_min"]) \
                    or um(fa[0].ab_ist or fa[0].ab_soll, e["route_nach_abfahrt_min"]):
                self.route = None

    async def _feste_laden(self, jetzt):
        heute = jetzt.astimezone(BERLIN).date()
        if self._feste_am == heute.isoformat():
            return
        self._feste_am = heute.isoformat()
        self.gemeldet -= {m for m in self.gemeldet if m.startswith("FEST:") and f":{heute.isoformat()}:" not in m}
        for f in feste_fahrten_heute(self.einstellungen, heute, self.pausen):
            if _u(f.zeit) >= _u(jetzt) and "FEST:" + f.id not in self.gemeldet \
                    and all(x.id != f.id for x in self.fahrten):  # Vergangenes nicht mehr
                self.fahrten.append(f)
        self._speichere()

    def _feste_neu(self):
        """Feste Fahrten im nächsten Takt neu laden (wirkt noch heute, M2). Schon gewarnte bleiben stehen."""
        for f in [f for f in self.fahrten if f.art == "fest" and not f.gemeldet & GEWARNT]:
            self._entferne(f.id)
        self._feste_am = None

    async def _tafel(self, jetzt):
        if brauche_abruf("abfahrten", self._ansicht(jetzt), self._letzter.get("abfahrten"), jetzt, self.einstellungen):
            await self._hole_abfahrten_alle(jetzt)

    async def _abrufe(self, jetzt):
        a = self._ansicht(jetzt)
        e = self.einstellungen
        plan = (("kalender", self._hole_kalender, bool(self._kalender_urls())),
                ("todos", self._hole_todos, bool(self.geheimnisse.get("todoist_token") and e["todoist_projekt"])),
                ("route", self._hole_route, self.route is not None))
        for q, hole, konfiguriert in plan:
            if konfiguriert and not self._spaet() and brauche_abruf(q, a, self._letzter.get(q), jetzt, e):
                if q == "kalender" and self.kalender_nebenher:
                    if self._kalender_aufgabe is None or self._kalender_aufgabe.done():
                        self._letzter[q] = jetzt
                        self._kalender_aufgabe = asyncio.create_task(hole(jetzt))
                    continue
                self._letzter[q] = jetzt
                await hole(jetzt)

    # --- Wetter --------------------------------------------------------------------
    def _koordinaten(self) -> Optional[tuple]:
        h = self.einstellungen["heimat"] or {}
        ort = (h.get("lat"), h.get("lon"))
        return None if None in ort else ort

    async def _hole_wetter(self, jetzt):
        """Ein Ausfall ist keine Störung (nicht in `_ausfall_seit`, Frische unberührt); geloggt wird nur der Typ."""
        ort = self._koordinaten()
        if not self.einstellungen["wetter"] or ort is None \
                or self._ansicht(jetzt) in (Ansicht.SCHLAF, Ansicht.UHR_WIRD_GESTELLT):
            return
        if self._spaet():
            return
        if ort != self._wetter_ort:  # neue Heimat: das alte Wetter gilt nicht mehr
            self._wetter, self._wetter_ort = None, ort
        elif _u(jetzt) < self._wetter_ab:
            return
        self._wetter_ab = _u(jetzt) + WETTER_ABSTAND
        try:
            ua = user_agent(VERSION, self.einstellungen["repo_url"])
            self._wetter = await self.q.wetter.hole_wetter(self._sitz(), *ort, ua)
        except Exception as x:
            self._wetter_ab = _u(jetzt) + WETTER_NACH_FEHLER
            log.warning("Wetter: %s", type(x).__name__)

    # --- Abfahrten -----------------------------------------------------------------
    async def _abfahrten_von(self, q, jetzt) -> list[Abfahrt]:
        e, g = self.einstellungen, self.geheimnisse
        if q == "openboards":
            if not (g.get("db_client_id") and g.get("db_api_key") and e["openboards_station"]):
                raise QuelleFehler("OpenBoards nicht eingerichtet")
            zugang = {"db_client_id": g["db_client_id"], "db_api_key": g["db_api_key"]}
            return await self.q.openboards.hole_abfahrten(self._sitz(), zugang, e["openboards_station"], jetzt)
        if q == "transitous":
            return await self.q.transitous.hole_abfahrten(self._sitz(), self._heim(), jetzt, e["repo_url"])
        raise QuelleFehler(f"unbekannte Quelle {q}")

    async def _hole_quelle(self, q, jetzt) -> Optional[list[Abfahrt]]:
        """Höchstens eine Anfrage je Quelle und Minute (Zusage an die DB, A4.1 M2), egal welcher Weg fragt: Innerhalb
        der Minute kommt der Cache, nach einem Fehlschlag None (alte Daten nie als frisch ausgeben)."""
        async with self._quellensperre.setdefault(q, asyncio.Lock()):  # läuft schon ein Abruf, zählt dessen Ergebnis
            v = self._letzter.get(q)
            if v is not None and _u(jetzt) - _u(v) < timedelta(seconds=INTERVALL_S["abfahrten"]):
                c = self.ab_cache.get(q)
                return c[0] if c and c[1] == v else None
            self._letzter[q] = jetzt
            try:
                items = await self._abfahrten_von(q, jetzt)
            except Exception as x:
                self._fehl(q, jetzt, x)
                return None
            self.ab_cache[q] = (items, jetzt)
            self._ok(q, jetzt)
            return items

    async def _hole_abfahrten_alle(self, jetzt):
        self._letzter["abfahrten"] = jetzt
        for q in sorted(set(self.einstellungen["abfahrten_quellen"].values())):
            await self._hole_quelle(q, jetzt)

    def _abfahrten_liste(self, jetzt, filter=None) -> list[Abfahrt]:
        e = self.einstellungen
        roh = [a for art in ("zug", "bus") for a in self.ab_cache.get(e["abfahrten_quellen"][art], ([], None))[0]
               if a.art == art and _u(a.ist or a.soll) >= _u(jetzt)]
        return sorted(self.q.openboards.filtere(roh, e["linien"], filter), key=lambda a: _u(a.ist or a.soll))

    def ziele_gesehen(self) -> list[str]:
        """Für die Einstellungsseite: Ziele aus dem Cache der gewählten Quellen und Linien, egal wie alt."""
        e = self.einstellungen
        roh = [a for art in ("zug", "bus") for a in self.ab_cache.get(e["abfahrten_quellen"][art], ([], None))[0]
               if a.art == art]
        return sorted({a.ziel for a in self.q.openboards.filtere(roh, e["linien"], None) if a.ziel})

    async def zeige_abfahrten(self, filter, jetzt) -> list[Abfahrt]:
        if self.uhr_gestellt:  # mit falscher Uhr keine Nachtmarke
            await self._schlaf_pruefen(jetzt)
        self.abfahrten_offen, self.filter, self.overlay = True, _filter_norm(filter), None
        self.filter_art, self.abfahrten_seit = _filter_art(filter), jetzt if self.uhr_gestellt else None
        await self._hole_abfahrten_alle(jetzt)
        return self._abfahrten_liste(jetzt, self.filter)

    # --- Kalender, To-dos ------------------------------------------------------------
    def _kalender_urls(self) -> list[tuple[str, str]]:
        return [(k["name"], self.geheimnisse[f"ics_{i + 1}"]) for i, k in enumerate(self.einstellungen["kalender"][:2])
                if self.geheimnisse.get(f"ics_{i + 1}")]

    async def _hole_kalender(self, jetzt):
        heute = jetzt.astimezone(BERLIN).date()
        gut = schlecht = 0
        for name, url in self._kalender_urls():  # je Kalender einzeln: ein kaputter lässt die anderen stehen
            try:
                roh = await self.q.kalender.hole_ics(self._sitz(), url)
                q, daten = self.q.kalender, ([(name, roh)], heute, KALENDER_TAGE)
                rechne = getattr(q, "termine_async", None)  # auf dem ESP32 in Schritten, sonst stünde solange alles still
                self.kal[name] = (await rechne(*daten) if rechne else q.termine(*daten), jetzt)
                self.kal_ausgelassen[name] = getattr(q, "ausgelassen", {}).get(name, 0)
                self.kal_fehler.discard(name)
                gut += 1
            except Exception as x:
                self.kal_fehler.add(name)
                self._fehl("kalender", jetzt, x)
                schlecht += 1
        if gut:
            self._erfolg["kalender"] = jetzt
        if not schlecht:
            self._ausfall_seit.pop("kalender", None)
        else:
            self._letzter["kalender"] = _u(jetzt) - timedelta(seconds=INTERVALL_S["kalender"]) + KALENDER_NACH_FEHLER

    async def _hole_todos(self, jetzt):
        try:
            aufgaben = await self.q.todoist.hole_aufgaben(self._sitz(), self.geheimnisse["todoist_token"],
                                                          self.einstellungen["todoist_projekt"])
            self.todos = (self.q.todoist.sortiere(aufgaben, jetzt.astimezone(BERLIN).date()), jetzt)
        except Exception as x:
            self._fehl("todos", jetzt, x)
        else:
            self._ok("todos", jetzt)

    # --- Route -----------------------------------------------------------------------
    def _erreichbar(self, v: Verbindung, jetzt) -> bool:
        """Losgehzeit noch nicht vorbei (auf die Minute). Sonst ist die Verbindung kein neuer Plan A mehr (I4)."""
        return bool(_fahrten(v)) and _u(losgehzeit(v, self.einstellungen["fussweg_min"])) >= _u(_min(jetzt))

    async def _plane(self, von, nach, zeit, ankunft, jetzt) -> list[Verbindung]:
        return await self.q.transitous.plane(self._sitz(), von, nach, zeit, ankunft, self.kontingente["transitous"],
                                             self.einstellungen["repo_url"], jetzt)

    async def _suche(self, ziel, zeit, ankunft, heim, jetzt, bisher: Optional[Route] = None):
        """(Plan A, Plan B) oder (None, None); Fehler stehen als Hinweis, nie als Ausnahme. Mit `bisher` wird nicht
        neu gewählt, sondern dieselben Verbindungen mit frischen Zeiten gesucht. Bricht eine Verspätung den Umstieg,
        zählt für Plan A die Verbindung mit derselben ersten Fahrt; ein fehlender Plan B entfällt."""
        try:
            h = self._heim()
            if bisher is not None:
                zeit, ankunft = bisher.plan_a.abschnitte[0].ab_soll, False
            wunsch = zeit or jetzt
            vs = await self._plane(*((h, ziel) if heim else (ziel, h)), wunsch, ankunft, jetzt)
            if bisher is None:
                a, b = self.q.transitous.plan_a_b([v for v in vs if self._erreichbar(v, jetzt)], wunsch, ankunft)
            else:
                erste = _schluessel(_fahrten(bisher.plan_a)[0])
                a = _finde(bisher.plan_a, vs, EPOCHE) or min(  # EPOCHE: alle Fahrten, auch schon abgefahrene
                    (v for v in vs if _fahrten(v) and _schluessel(_fahrten(v)[0]) == erste), default=None,
                    key=lambda v: (_kaputt(v), _u(v.abschnitte[-1].an_ist or v.abschnitte[-1].an_soll)))
                b = _finde(bisher.plan_b, vs, EPOCHE) if bisher.plan_b else None
                if b is not None and b == a:  # Verspätung schob Plan A auf Plan B: nicht zweimal dieselbe Verbindung (Re-Review M3)
                    b = None
            self._ok("verbindungen", jetzt)
            return a, b
        except KontingentErschoepft:
            self._temp("route", HINWEIS_TRANSITOUS, jetzt)
        except Exception as x:
            self._fehl("verbindungen", jetzt, x)
            self._temp("route", "Die Verbindungsabfrage geht gerade nicht.", jetzt)
        return None, None

    async def frage_route(self, ziel, zeit, ankunft, heim, jetzt):
        if self.uhr_gestellt:
            await self._schlaf_pruefen(jetzt)
        a, b = await self._suche(ziel, zeit, ankunft, heim, jetzt)
        self._letzter["route"] = jetzt  # der nächste Abruf der offenen Route kommt erst in 5 Min.
        if a is not None:
            self.route = Route(ziel, zeit, ankunft, heim, a, b, jetzt)
            self.route_seit = jetzt if self.uhr_gestellt else None
            self.overlay = None
        self._speichere()  # auch der Zähler eines Fehlversuchs
        return a, b

    async def _hole_route(self, jetzt):
        rt = self.route
        # nach der Losgehzeit (D-102) bleibt Plan A derselbe Zug, damit eine Verspätung das Ende verschiebt
        bisher = None if self._erreichbar(rt.plan_a, jetzt) else rt
        a, b = await self._suche(rt.ziel, rt.zeit, rt.ankunft, rt.heim, jetzt, bisher)
        if a is not None and self.route is rt:
            rt.plan_a, rt.plan_b, rt.erfolg = a, b, jetzt

    def _starte(self, jetzt, art) -> bool:
        """Aus der offenen Route wird eine überwachte Fahrt; die Route-Ansicht endet (Design §6, D-62, A4.4-R1)."""
        rt = self.route
        fa = _fahrten(rt.plan_a) if rt is not None else []
        if not fa or _u(fa[0].ab_ist or fa[0].ab_soll) < _u(_min(jetzt)):  # nach der Abfahrt nichts mehr starten (I4)
            return False
        erste = _fahrten(rt.plan_a)[0]
        fid = f"{art}:{_u(erste.ab_soll).isoformat()}:{rt.ziel.name}:{'hin' if rt.heim else 'heim'}"
        if all(f.id != fid for f in self.fahrten):
            h = self._heim()
            self.fahrten.append(UeberwachteFahrt(fid, art, rt.plan_a, rt.ziel if rt.heim else h,
                                                 rt.zeit or jetzt, rt.ankunft))
            self.starts[fid] = _ort_dict(h if rt.heim else rt.ziel)
        self.route, self.zuletzt_gestartet = None, rt
        self._speichere()
        return True

    def starte_route(self, jetzt) -> bool:
        try:
            return self._starte(jetzt, "route")
        except QuelleFehler:  # ohne Heimatstation gibt es keine Route
            return False

    def beende_route(self, jetzt) -> bool:
        """Schließt die offene Route und beendet jede Warnung, auch die fester Fahrten und Sprachbefehle (Design §6)."""
        hatte = self.route is not None
        weg = [f.id for f in self.fahrten if f.art in ("route", "favorit") or f.gemeldet & GEWARNT]
        for fid in weg:
            self._entferne(fid)
        self.route = None
        self._speichere()
        return hatte or bool(weg)

    def speichere_favorit(self, name, jetzt) -> bool:
        if self.route is None:
            return False
        try:
            andere = {k: v for k, v in self.einstellungen["favoriten"].items() if k.casefold() != name.casefold()}
            self._speichere_einst({"favoriten": {**andere, name: _ort_dict(self.route.ziel)}})
        except (ValueError, OSError):
            return False
        return True

    async def starte_favorit(self, name, jetzt) -> bool:
        d = next((v for k, v in self.einstellungen["favoriten"].items() if k.casefold() == name.strip().casefold()), None)
        if d is None:
            return False
        a, _ = await self.frage_route(Ort(**d), None, False, True, jetzt)
        return a is not None and self._starte(jetzt, "favorit")

    async def ortssuche(self, text) -> list[Ort]:
        try:
            return await self.q.transitous.suche_ort(self._sitz(), text, self.einstellungen["repo_url"])
        except ValueError:  # repo_url fehlt
            raise QuelleFehler("Ortssuche nicht eingerichtet") from None

    # --- Überwachte Fahrten --------------------------------------------------------------
    def _start(self, f) -> Ort:
        return Ort(**self.starts[f.id]) if f.id in self.starts else self._heim()

    async def _haltestelle(self, name) -> Ort:
        """Haltestelle zum Namen eines Umstiegsorts. Kein Treffer mit stop_id oder ein Fehler der Ortssuche
        wirft (die Abfrage fällt dann aus, `_neu` zählt das als „keine Antwort“); nur Treffer werden gemerkt."""
        if name not in self._orte:
            orte = await self.q.transitous.suche_ort(self._sitz(), name, self.einstellungen["repo_url"])
            treffer = next((o for o in orte if o.stop_id), None)
            if treffer is None:
                raise QuelleFehler("keine Haltestelle zum Umstiegsort")
            self._orte[name] = treffer
        return self._orte[name]

    async def _neu_plan(self, f, jetzt) -> list[Verbindung]:
        start = self._start(f)
        if f.verbindung is None:
            return await self._plane(start, f.ziel, f.zeit, f.ankunft, jetzt)
        fa = _fahrten(f.verbindung)
        offen = [a for a in fa if _u(a.ab_ist or a.ab_soll) >= _u(jetzt)]
        if not offen:
            return []
        a = offen[0]  # nie früher als die erste offene Fahrt (A1.7 N5)
        if a is fa[0] and "UNTERWEGS" not in f.gemeldet:  # Start samt Fußweg, sonst fehlt der Zug bei Start per Koordinaten
            return await self._plane(start, f.ziel, f.verbindung.abschnitte[0].ab_soll, False, jetzt)
        return await self._plane(await self._haltestelle(a.von), f.ziel, a.ab_soll, False, jetzt)

    def _abschnitt_aus(self, a: Abfahrt) -> Abschnitt:
        h = self.einstellungen["heimat"] or {}
        return Abschnitt(a.art, a.linie, h.get("name", ""), a.ziel, a.soll, a.ist, a.soll, a.ist,
                         a.ist is not None, a.status is Status.AUSFALL, a.fahrt_id)

    async def _neu_befehl(self, f, jetzt) -> Optional[list[Verbindung]]:
        """Fahrt aus einem Sprachbefehl: folgt der Abfahrtstafel (gleiche Linie), nicht /plan."""
        erste = _fahrten(f.verbindung)[0]
        art = erste.art if erste.art in ("zug", "bus") else "zug"
        items = await self._hole_quelle(self.einstellungen["abfahrten_quellen"][art], jetzt)
        if items is None:
            return None
        return [Verbindung((self._abschnitt_aus(a),)) for a in items if a.art == art and a.linie == erste.linie]

    async def _neu(self, f, jetzt) -> list[Verbindung]:
        try:
            neu = await (self._neu_befehl(f, jetzt) if f.art == "befehl" else self._neu_plan(f, jetzt))
            if neu is None:  # Tafel nicht erreichbar (Fehler steht schon bei der Quelle)
                return []
        except KontingentErschoepft:
            await self._einmal_handy(f"HINWEIS_TRANSITOUS:{jetzt.astimezone(BERLIN).date()}", HINWEIS_TRANSITOUS, jetzt)
            return []
        except Exception as x:
            self._fehl("verbindungen", jetzt, x)
            return []
        self._ok("verbindungen", jetzt)
        self._fahrt_erfolg[f.id] = jetzt
        return neu

    def _faellig(self, f, jetzt) -> bool:
        if "ENDE" in f.gemeldet:
            return False
        try:
            p = naechste_abfrage(f, self._fahrt_letzte.get(f.id, EPOCHE), self.einstellungen["warnvorlauf_min"])
        except ValueError:  # Verbindung ohne Fahrt
            return False
        return p is not None and _u(p) <= _u(jetzt)

    def _aufraeumen(self, jetzt):
        for f in list(self.fahrten):
            if "ENDE" in f.gemeldet:
                weg = True
            elif f.verbindung is None:
                weg = _u(jetzt) > _u(f.zeit) + timedelta(hours=1)
            else:
                fa = _fahrten(f.verbindung)
                weg = not fa or _u(jetzt) > _u(fa[-1].ab_ist or fa[-1].ab_soll) + timedelta(hours=2)
            if weg:
                self._entferne(f.id)

    async def _fahrten_abfragen(self, jetzt):
        self._aufraeumen(jetzt)
        nie = datetime(2000, 1, 1, tzinfo=UTC)
        # die am längsten nicht abgefragte zuerst: sonst käme bei hängenden Diensten die letzte nie dran
        for f in sorted(self.fahrten, key=lambda f: _u(self._fahrt_letzte.get(f.id, nie))):
            if self._spaet():
                return
            await asyncio.sleep(0)  # je Fahrt rechnet der ESP32 über 0,1 s
            if not any(x is f for x in self.fahrten) or not self._faellig(f, jetzt):  # inzwischen beendet
                continue
            self._fahrt_letzte[f.id] = jetzt
            neu = await self._neu(f, jetzt)
            if not any(x is f for x in self.fahrten):  # während der Abfrage beendet oder pausiert
                continue
            for ev in bewerte(f, neu, jetzt, self.einstellungen):
                await self._melde(f, ev, jetzt)
            self._speichere()

    # --- Ausgänge ------------------------------------------------------------------------
    async def _handy(self, titel, text, wichtig, jetzt) -> bool:
        thema = self.geheimnisse.get("ntfy_thema")
        if not thema:
            return False
        try:
            return await self.aus.sende_handy(self._sitz(), thema, titel, text, wichtig, self.kontingente["ntfy"], jetzt)
        finally:
            self._speichere()  # der Zähler zählt auch bei Fehlschlag

    async def _einmal_handy(self, marke, text, jetzt):
        if marke not in self.gemeldet:
            self.gemeldet.add(marke)
            self._speichere()
            await self._handy("Wandanzeige", text, False, jetzt)

    async def _monkey(self, kanal, jetzt, text=None):
        token, geraet = self.geheimnisse.get("voice_monkey_token"), self.einstellungen["voice_monkey_geraete"].get(kanal)
        if not token or not geraet:
            return
        try:  # je Aufruf ein eigenes `darf` (im Ausgang), Lampen und Ansage zählen einzeln
            await self.aus.voice_monkey(self._sitz(), token, geraet, self.kontingente["voice_monkey"], jetzt, text=text)
        finally:
            self._speichere()

    async def _melde(self, f, ev, jetzt):
        if ev.art == "ENDE":
            self.warntexte.pop(f.id, None)
        else:
            self.warntexte[f.id] = ev.text
        kan = kanaele(ev, self.einstellungen, self.kontingente, jetzt, gemeldet=self.gemeldet,
                      unterwegs="UNTERWEGS" in f.gemeldet)
        self._speichere()
        e = self.einstellungen
        if ev.art == "WARNUNG_START" and "bildschirm" in kan and e["bildschirm_methode"] == "pixoo" and e["pixoo"]["summer"]:
            adresse, token = self._pixoo_ziel()
            if adresse:
                self._pixoo_vor.append(lambda: self.pixoo.summer(self._sitz(), adresse, token))
                self._pixoo_los()
        await self.bild_jetzt(jetzt)  # vor den Meldungen: hängt deren Dienst, zeigt die Tafel die Warnung trotzdem
        titel = {"WARNUNG_START": "Zeit zum Losgehen", "PLAN_B": "Plan B", "KEINE_VERBINDUNG": "Keine Verbindung",
                 "VERSPAETUNG": "Änderung", "ERHOLUNG": "Verbindung klappt wieder"}.get(ev.art, "Wandanzeige")
        if "handy" in kan:
            await self._handy(titel, ev.text, ev.art in ("WARNUNG_START", "PLAN_B", "KEINE_VERBINDUNG", "ERHOLUNG"), jetzt)
        if "hinweis_voice_monkey" in kan:
            await self._handy("Hinweis", HINWEIS_VOICE_MONKEY, False, jetzt)
        for k in ("lampen", "ansage"):
            if k in kan:
                await self._monkey(k, jetzt, text=ev.text if k == "ansage" else None)  # D-136: Alexa spricht den Warntext

    def _pixoo_ziel(self) -> tuple[Optional[str], Optional[str]]:
        return adresse_aus(self.einstellungen), self.geheimnisse.get("pixoo_token") or None

    async def _bildschirm_pflegen(self, jetzt):
        methode = self.einstellungen["bildschirm_methode"]
        if methode != "pixoo":  # den Pixoo schaltet die Sende-Aufgabe, damit nach „aus“ kein altes Bild mehr kommt
            an = ans.bildschirm_an(self._ansicht(jetzt))
            await self._schalte(an, jetzt, methode, lambda: self.aus.schalte_bildschirm(an, methode))

    async def _schalte(self, an, jetzt, methode, tu):
        if self._bildschirm_versuch and _u(jetzt) - _u(self._bildschirm_versuch) < timedelta(seconds=60):
            return
        # ein stromlos gewesener Pixoo wacht eingeschaltet auf: „aus“ regelmäßig wiederholen
        if an == self._bildschirm and (an or methode != "pixoo"
                                       or timedelta(0) <= _u(jetzt) - _u(self._bildschirm_am) < HERZSCHLAG):
            return
        wahl = self._bildschirm_wahl
        ok = await tu()
        if wahl != self._bildschirm_wahl:
            return  # inzwischen gilt ein anderer Bildschirm: sein Zustand ist noch unbekannt
        if ok:
            self._bildschirm, self._bildschirm_versuch, self._bildschirm_am = an, None, jetzt
        else:
            self._bildschirm_versuch = jetzt  # nach einem Fehlschlag höchstens einmal je Minute
        if ok and not an and methode == "pixoo":  # nachts wird nicht gezeichnet: nur so endet ein Ausfall vor dem Morgen
            self._ok("pixoo", jetzt)

    async def _pixoo_zeichnen(self, jetzt):
        """Gibt nur den Auftrag ab; schalten, zeichnen und senden übernimmt `_pixoo_senden`."""
        e = self.einstellungen
        adresse, token = self._pixoo_ziel()
        if e["bildschirm_methode"] != "pixoo" or adresse is None:
            self._ausfall_seit.pop("pixoo", None)  # sonst meldete ein späteres Einschalten einen alten Ausfall
            self._pixoo_soll = None
            return
        # im Schlaf ohne Rechnen: das Ausschalten darf an nichts anderem scheitern
        daten = {"ansicht": Ansicht.SCHLAF.value, "abfahrten": None} if self._ansicht(jetzt) is Ansicht.SCHLAF \
            else self.pixoo_daten(jetzt)
        self._pixoo_soll = (jetzt, adresse, token, (daten, e["pixoo"]["kuerzel"]))
        self._pixoo_los()

    async def bild_jetzt(self, jetzt):
        """Nach einem Befehl oder einer Warnung: Das neue Bild wartet nicht auf das Ende des Takts mit seinen Abrufen."""
        try:
            await self._pixoo_zeichnen(jetzt)
        except Exception as x:
            log.warning("Pixoo: %s", type(x).__name__)

    def _pixoo_los(self):
        if self._pixoo_aufgabe is None or self._pixoo_aufgabe.done():
            self._pixoo_aufgabe = asyncio.create_task(self._pixoo_senden())

    async def _pixoo_senden(self):
        """Einzige Stelle, die mit dem Pixoo spricht, eins nach dem anderen; endet, wenn nichts mehr ansteht."""
        while self._pixoo_vor or self._pixoo_soll:
            try:
                if self._pixoo_vor:
                    await self._pixoo_vor.pop(0)()
                else:
                    auftrag, self._pixoo_soll = self._pixoo_soll, None
                    await self._pixoo_auftrag(*auftrag)
            except Exception as x:
                log.warning("Pixoo: %s", type(x).__name__)

    async def _pixoo_auftrag(self, jetzt, adresse, token, quelle):
        def art(adresse, daten):  # ein bloßer Minutenwechsel gehört nicht dazu
            return adresse, daten["ansicht"], (daten["abfahrten"] or {}).get("filter_text")

        def ueberholt():
            neu = self._pixoo_soll
            return bool(self._pixoo_vor) or neu is not None and art(neu[1], neu[3][0]) != art(adresse, quelle[0])
        an = quelle[0]["ansicht"] != Ansicht.SCHLAF.value
        await self._schalte(an, jetzt, "pixoo", lambda: self.pixoo.schalte(self._sitz(), adresse, token, an))
        if ueberholt():
            return
        if quelle != self._pixoo_bilder[0]:
            for bilder in rendere_schritte(*quelle):
                await asyncio.sleep(0)
            self._pixoo_bilder = (quelle, bilder)
        bilder = self._pixoo_bilder[1]
        if bilder is None:  # Schlaf: das Gerät ist aus
            return
        gezeigt = await self.pixoo.zeige(self._sitz(), adresse, token, bilder, jetzt, ueberholt)
        if gezeigt is None:
            return
        if not gezeigt:
            if self.uhr_gestellt:  # mit falscher Uhr sähe der Ausfall später stundenlang aus
                self._ausfall_seit.setdefault("pixoo", jetzt)  # den Grund loggt `Pixoo` selbst
            return
        self._ok("pixoo", jetzt)
        e = self.einstellungen
        nacht = ans.ist_schlafenszeit(jetzt, e, None)
        # nach `zeige` (R-PX-11): dort vergisst `Pixoo` alle 5 Min. und bei Fehlschlag die gemerkte Helligkeit
        await self.pixoo.helligkeit(self._sitz(), adresse, token,
                                    e["pixoo"]["helligkeit_nacht" if nacht else "helligkeit_tag"])

    def _benoetigt(self, jetzt) -> dict[str, bool]:
        a = self._ansicht(jetzt)
        quellen = set(self.einstellungen["abfahrten_quellen"].values())
        zeigt = a in (Ansicht.ABFAHRTEN, Ansicht.WARNUNG)
        return {"openboards": zeigt and "openboards" in quellen, "transitous": zeigt and "transitous" in quellen,
                "verbindungen": bool(self.fahrten), "kalender": bool(self._kalender_urls()),
                "todos": bool(self.geheimnisse.get("todoist_token") and self.einstellungen["todoist_projekt"]),
                "pixoo": self.einstellungen["bildschirm_methode"] == "pixoo" and self._pixoo_ziel()[0] is not None}

    async def _ueberwachen(self, jetzt):
        if self._spaet():
            return
        benoetigt = self._benoetigt(jetzt)
        status = [{"name": n, "titel": TITEL[n], "ok": n not in self._ausfall_seit, "seit": self._ausfall_seit.get(n),
                   "benoetigt": benoetigt[n]} for n in QUELLEN_NAMEN]
        for m in pruefe(status, jetzt, self.gemeldet):
            await self._handy("Wandanzeige", m.text, False, jetzt)
        heute = jetzt.astimezone(BERLIN).date().isoformat()
        self.gemeldet -= {m for m in self.gemeldet if m.startswith(("AUSFALL:", "HINWEIS_TRANSITOUS:")) and not m.endswith(heute)}

    # --- Befehle (V6) --------------------------------------------------------------------
    def ausblenden(self, jetzt):
        self.abfahrten_offen, self.filter, self.route, self.overlay = False, None, None, None
        self.auswahl, self.qr, self.code = [], None, None
        self._speichere()

    def zeige_auswahl(self, orte, jetzt):
        self.auswahl = list(orte[:3])
        self.overlay = (Ansicht.AUSWAHL, jetzt)

    async def warne_fuer(self, linie, zeit: time, jetzt) -> bool:
        await self._hole_abfahrten_alle(jetzt)
        wunsch = zeit.replace(second=0, microsecond=0)
        a = next((x for x in self.q.openboards.filtere(self._abfahrten_liste(jetzt), (), _filter_norm(linie) or linie)
                  if x.soll.astimezone(BERLIN).time().replace(second=0, microsecond=0, tzinfo=None) == wunsch), None)
        if a is None:
            return False
        fid = f"befehl:{a.fahrt_id}"
        if all(f.id != fid for f in self.fahrten):
            self.fahrten.append(UeberwachteFahrt(fid, "befehl", Verbindung((self._abschnitt_aus(a),)),
                                                 Ort(a.ziel, None, None, ""), a.soll, False))
            self._speichere()
        return True

    def pausiere(self, bis: Optional[date], nur_am: Optional[date]):
        if bis is None and nur_am is None:
            self.pausen = {}
        if bis:
            self.pausen["urlaub_bis"] = bis.isoformat()
        if nur_am:
            self.pausen["keine_fahrt_am"] = nur_am.isoformat()
        for f in [f for f in self.fahrten if f.art == "fest"]:
            tag = f.zeit.astimezone(BERLIN).date().isoformat()
            if tag <= self.pausen.get("urlaub_bis", "") or tag == self.pausen.get("keine_fahrt_am"):
                self._entferne(f.id)
        self._feste_neu()  # z. B. nach „Pause beenden“ (pausiere(None, None)) gelten die festen Fahrten sofort wieder
        self._speichere()

    def geweckt(self, jetzt):
        self.geweckt_am = jetzt
        self._speichere()

    bildschirm_an = geweckt

    def zeige_einstellungen_qr(self, jetzt):
        try:
            url = self.einstellungen_url()
            self.qr, self.overlay = {"url": url, "svg": qr_svg(url)}, (Ansicht.EINSTELLUNGEN_QR, jetzt)
            self._temp_h.pop("qr", None)  # ein alter Hinweis „Adresse nicht bekannt“ gehört nicht neben den QR-Code
        except Exception:  # keine Adresse (kein Netz): Hinweis statt QR-Code
            self._temp("qr", "Die Adresse der Einstellungsseite ist noch nicht bekannt (kein Heimnetz?).", jetzt)

    async def _qr_ohne_passwort(self, jetzt):
        """Frischer Pi (R19 c): Ohne Passwort führt kein anderer Weg zur Einstellungsseite (die Brücke braucht
        pi_schluessel, und den trägt man erst dort ein). Darum zeigt die Wand den QR-Code, bis das Passwort steht;
        jeder Takt erneuert ihn, bevor er nach OVERLAY_DAUER verfällt. „Keine Geheimnisse“ statt „kein passwort_hash“:
        Alle anderen setzt erst die Seite nach der Anmeldung, die Sicherung enthält keine, und so bleibt die Demo
        (mit Geheimnissen, ohne Passwort) unverändert. Ohne Adressfunktion (kein Server) nichts."""
        if self.geheimnisse or self.geheimnisse_defekt or self.einstellungen_url is None:
            return
        try:
            g = self._bereinige(ein.lade_geheimnisse(self.geheimnisse_pfad))  # die Seite schreibt das Passwort direkt
        except ValueError:  # kaputt oder gerade nicht lesbar: kein QR-Code, die Seite sperrt das Setzen ohnehin
            return
        if not g:
            self.zeige_einstellungen_qr(jetzt)
            return
        self.geheimnisse = g
        if self.overlay and self.overlay[0] is Ansicht.EINSTELLUNGEN_QR:
            self.overlay = None  # sofort weg, nicht erst nach Ablauf

    def neuer_einmal_code(self, jetzt) -> str:
        self.code = self.einmal_code.neu(jetzt)
        self.overlay = (Ansicht.PASSWORT_CODE, jetzt)
        return self.code

    def bruecke_gewechselt(self, verbunden: bool):
        self.bruecke_verbunden, self.bruecke_seit = verbunden, self._jetzt

    # --- Einstellungen, Geheimnisse ---------------------------------------------------------
    def _speichere_einst(self, teil: dict) -> dict:
        neu = {**self.einstellungen, **teil}
        ein.speichere(self.einstellungen_pfad, neu)  # prüft vor dem Schreiben (ValueError)
        self.einstellungen = neu
        return neu

    async def speichere_einstellungen(self, teil: dict) -> dict:
        methode, (adresse, token) = self.einstellungen["bildschirm_methode"], self._pixoo_ziel()
        neu = self._speichere_einst(teil)
        if set(teil) & {"feste_fahrten", "feiertage_bayern", "mariae_himmelfahrt"}:
            self._feste_neu()
            self._speichere()
        if (methode, adresse) != (neu["bildschirm_methode"], adresse_aus(neu)):  # R-PX-18
            self._pixoo_soll = None
            if methode == "pixoo" and adresse:  # sonst leuchtet die alte Tafel mit dem letzten Bild weiter
                self._pixoo_vor.append(lambda: self.pixoo.schalte(self._sitz(), adresse, token, False))
                self._pixoo_los()
            self._bildschirm = self._bildschirm_versuch = None  # der nächste Takt schaltet das neue Ziel
            self._bildschirm_wahl += 1
        return copy.deepcopy(neu)

    async def setze_geheimnis(self, name, wert):
        """Lädt frisch, ändert nur einen Schlüssel, speichert: kein `await` dazwischen (sonst ginge ein
        inzwischen gesetzter passwort_hash verloren). Ist die Datei kaputt, wirft das ValueError."""
        if name not in ein.GEHEIMNISSE:
            raise ValueError(f"unbekanntes Geheimnis: {name}")
        g = self._bereinige(ein.lade_geheimnisse(self.geheimnisse_pfad))
        g[name] = wert.strip()
        ein.speichere_geheimnisse(self.geheimnisse_pfad, g)
        self.geheimnisse = {**self.geheimnisse, **g}

    # --- Anzeige ------------------------------------------------------------------------------
    def _hinweise(self, jetzt) -> list[str]:
        h = [HINWEIS_GEHEIMNISSE] if self.geheimnisse_defekt else []
        namen = {k["name"] for k in self.einstellungen["kalender"]}
        h += [f"Kalender „{n}“ nicht lesbar." for n in sorted(self.kal_fehler & namen)]
        for n in sorted(namen - self.kal_fehler):
            z = self.kal_ausgelassen.get(n, 0)
            if z:
                h.append(f"Kalender „{n}“: " + ("ein Termin ist nicht lesbar." if z == 1 else f"{z} Termine sind nicht lesbar."))
        h += [t for t, bis in self._temp_h.values() if _u(jetzt) < bis]
        if not self.kontingente["transitous"].darf(jetzt) and HINWEIS_TRANSITOUS not in h:
            h.append(HINWEIS_TRANSITOUS)
        return h

    def _frist_min(self, f) -> float:
        """Eine überwachte Fahrt ist veraltet, wenn die nächste geplante Abfrage nach dem letzten Erfolg um mehr als
        2 Min. überschritten ist (I5 a): das Raster fragt früh nur alle 10 Min., das ist keine Störung."""
        erfolg = self._fahrt_erfolg.get(f.id)
        p = naechste_abfrage(f, erfolg, self.einstellungen["warnvorlauf_min"]) if erfolg else None
        return 2 if p is None else (_u(p) - _u(erfolg)).total_seconds() / 60 + 2

    def _frische(self, a, jetzt) -> dict:
        e = self.einstellungen
        if a is Ansicht.UHR_WIRD_GESTELLT:
            return {"stand": None, "veraltet": True, "text": "Uhrzeit wird gestellt"}
        g = e["datenfrische_min"]
        if a is Ansicht.ABFAHRTEN:
            paare = [(self._erfolg.get(q), g) for q in set(e["abfahrten_quellen"].values())]
        elif a is Ansicht.ROUTE:
            paare = [(self.route.erfolg, max(g, WARNUNG_GRENZE_MIN))]
        elif a is Ansicht.WARNUNG:
            paare = [(self._fahrt_erfolg.get(f.id), self._frist_min(f)) for f in self._aktive(jetzt)]
        elif a is Ansicht.DASHBOARD:
            an = {w["art"] for w in e["widgets"] if w["an"]}
            paare = ([(self._erfolg.get("kalender"), KALENDER_GRENZE_MIN)] if "kalender" in an and self._kalender_urls() else []) \
                + ([(self._erfolg.get("todos"), TODOS_GRENZE_MIN)] if "todos" in an and self.geheimnisse.get("todoist_token")
                   and e["todoist_projekt"] else [])
        else:
            paare = []
        zeiten = [z for z, _ in paare if z is not None]
        stand = min(zeiten, key=_u) if zeiten else None
        if any(veraltet(z, jetzt, grenze) for z, grenze in paare):
            wann = f"{stand.astimezone(BERLIN).hour}:{stand.astimezone(BERLIN).minute:02d}" if stand else None
            return {"stand": _hm(stand) if stand else None, "veraltet": True,
                    "text": f"Keine Verbindung seit {wann}, Daten veraltet" if wann else "Keine Verbindung, Daten veraltet"}
        return {"stand": _hm(stand or jetzt), "veraltet": False, "text": None}

    def _plan(self, v: Verbindung) -> dict:
        def abschnitt(a: Abschnitt) -> dict:
            s = status_aus(a.ab_soll, a.ab_ist, a.echtzeit, a.ausfall)
            return {"art": a.art, "linie": a.linie, "von": a.von, "nach": a.nach, "ab": _hm(a.ab_ist or a.ab_soll),
                    "an": _hm(a.an_ist or a.an_soll), "status": s.name, "status_text": status_text(s, a.ab_soll, a.ab_ist)}
        return {"losgehen": _hm(losgehzeit(v, self.einstellungen["fussweg_min"])),
                "abschnitte": [abschnitt(a) for a in v.abschnitte]}

    def _widgets(self, jetzt) -> list[dict]:
        e, heute = self.einstellungen, jetzt.astimezone(BERLIN).date()

        def tag(d: date) -> str:
            return "heute" if d <= heute else "morgen" if d == heute + timedelta(days=1) \
                else f"{WOCHENTAGE[d.weekday()][:2]} {d.day}.{d.month}."
        farben = {k["name"]: k["farbe"] for k in e["kalender"]}
        aus = []
        for w in (w for w in e["widgets"] if w["an"]):
            n = ANZAHL[w["groesse"]]
            if w["art"] == "kalender":
                namen = [k["name"] for k in e["kalender"]]  # Reihenfolge der Einstellungen (dicts: in MicroPython ungeordnet)
                # je Kalender schon nach Beginn sortiert: nur die nächsten n umrechnen, der ESP32 braucht je Termin 0,1 s
                ts, u = [], _u(jetzt)
                for i, name in enumerate(namen):
                    offen = 0 if name in namen[:i] else n
                    for t in self.kal.get(name, ([], None))[0]:
                        if not offen:
                            break
                        if _u(t.ende) > u:
                            ts.append(t)
                            offen -= 1
                ts = sorted(ts, key=lambda t: (_u(t.beginn), t.titel))
                daten = {"termine": [{"farbe": farben.get(t.kalender, "#888888"), "titel": t.titel,
                                      "tag": tag(t.beginn.astimezone(BERLIN).date()),
                                      "zeit": None if t.ganztags else _hm(t.beginn)} for t in ts[:n]],
                         "legende": [{"name": k["name"], "farbe": k["farbe"]} for k in e["kalender"]]}  # D-110
            elif w["art"] == "todos":
                daten = {"aufgaben": [{"titel": t.titel, "faellig": None if t.faellig is None else "überfällig"
                                       if t.faellig < heute else tag(t.faellig)}
                                      for t in (self.todos[0] if self.todos else [])[:n]]}
            else:
                daten = {}
            aus.append({"art": w["art"], "groesse": w["groesse"], "daten": daten})
        return aus

    def _warnung(self, jetzt) -> dict:
        fs = sorted(self._aktive(jetzt), key=lambda f: _u(losgehzeit(f.verbindung, self.einstellungen["fussweg_min"])))
        f, fuss = fs[0], self.einstellungen["fussweg_min"]
        los = losgehzeit(f.verbindung, fuss)

        def in_min(t):
            return max(0, int((_u(t) - _u(_min(jetzt))).total_seconds() // 60))
        danach = [f"danach: {_fahrten(x.verbindung)[0].linie or 'Fahrt'} um {_hm(_fahrten(x.verbindung)[0].ab_ist or _fahrten(x.verbindung)[0].ab_soll)}, "
                  + ("keine Verbindung." if "KEINE_VERBINDUNG" in x.gemeldet  # auch hier nie „los in“ (R18, R30)
                     else f"los in {in_min(losgehzeit(x.verbindung, fuss))} Min.")
                  for x in sorted((x for x in self.fahrten if x is not f and "ENDE" not in x.gemeldet
                                   and self._bevor(x, jetzt)),
                                  key=lambda x: _u(losgehzeit(x.verbindung, fuss)))[:3]]
        # Plan A bekannt geplatzt, kein Plan B: kein Countdown, nie „geh los“ (R18, R28). Die Marke reicht: Ohne Verbindung
        # (feste Ankunftsfahrt) gibt es keine Warnansicht, und im HEIL1-Fenster (erste heile Antwort nach der Panne) steht
        # sie gewollt noch bis zu einer Abfrage lang, obwohl die Fahrt wieder fährt (R3, warnungen.bewerte).
        keine_verbindung = "KEINE_VERBINDUNG" in f.gemeldet
        plan_b = any(k.startswith("PLAN_B:") for k in f.gemeldet) and not keine_verbindung
        grund = None  # D-115: aus der Marke; ohne Marke (alte zustand.json) aus der Verbindung
        if keine_verbindung:
            grund = next((k[len("KV_GRUND:"):] for k in f.gemeldet if k.startswith("KV_GRUND:")),
                         "ausfall" if any(a.ausfall for a in _fahrten(f.verbindung)) else "weg")
        plan = f.verbindung
        # R9: was die Quelle nicht mehr liefert (auch nach anderem erstem Grund), hat keine Prognose (D-06)
        if grund == "weg" or keine_verbindung and any(k.startswith("FEHLT:") for k in f.gemeldet):
            plan = Verbindung(tuple(dataclasses.replace(a, echtzeit=False) for a in plan.abschnitte))
        return {"los_in_min": None if keine_verbindung else in_min(los),
                "losgehen": None if keine_verbindung else _hm(los), "plan": self._plan(plan),
                "plan_b_aktiv": plan_b, "keine_verbindung": keine_verbindung, "grund": grund,
                "text": self.warntexte.get(f.id) or ("Keine Verbindung, bitte selbst prüfen." if keine_verbindung
                                                     else f"Geh um {_hm(los)} los."),
                "danach": danach, "quelle": QUELLE_TEXT}

    def _route_block(self) -> dict:
        rt = self.route
        return {"ziel": rt.ziel.name if rt.heim else (self.einstellungen["heimat"] or {}).get("name") or "Zuhause",
                "ankunft_bis": _hm(rt.zeit) if rt.ankunft and rt.zeit else None,
                "plan_a": self._plan(rt.plan_a), "plan_b": self._plan(rt.plan_b) if rt.plan_b else None,
                "quelle": QUELLE_TEXT}

    def _abfahrten_block(self, jetzt) -> dict:
        def zeile(a: Abfahrt) -> dict:
            live = a.ist or a.soll
            return {"linie": a.linie, "ziel": a.ziel, "art": a.art, "zeit": _hm(live),
                    "in_min": max(0, int((_u(live) - _u(_min(jetzt))).total_seconds() // 60)), "status": a.status.name,
                    "status_text": status_text(a.status, a.soll, a.ist), "gleis": a.gleis,
                    "position": None}  # Fahrzeug auf der Strecke: noch keine Quelle (Aufgabe 7)
        liste = self._abfahrten_liste(jetzt, self.filter)
        text = {"bus": "nur Busse", "zug": "nur Züge", "sbahn": "nur S-Bahn"}.get(self.filter, f"nur {self.filter}") if self.filter else None
        if self.filter and any(c.isdigit() for c in self.filter):  # D-106: Liniennummer mit Verkehrsmittel
            art = self.filter_art or (liste[0].art if liste else None)
            if art:
                text = f"nur {'Bus' if art == 'bus' else 'Zug'} {self.filter}"
        zeilen = [zeile(a) for a in liste]
        return {"filter_text": text, "los": self._los(zeilen[:3]), "zeilen": zeilen}

    def _los(self, zeilen) -> Optional[dict]:
        """Minuten bis zum Losgehen für die erste gezeigte Abfahrt ohne Ausfall, die noch mindestens 1 Min. entfernt
        ist (D-169); negativ, wenn sie zu Fuß nicht mehr zu schaffen ist (D-167)."""
        z = next((z for z in zeilen if z["status"] != "AUSFALL" and z["in_min"] >= 1), None)
        return z and {"min": z["in_min"] - self.einstellungen["fussweg_min"],
                      "prognose": z["status"] != "KEINE_PROGNOSE"}

    def _himmel(self, jetzt) -> dict:
        jetzt, ort = _min(jetzt), self._koordinaten()  # je Minute: sonst malt der Pixoo in der Dämmerung dauernd neu
        if self._himmel_je_minute[0] == (jetzt, ort):
            return self._himmel_je_minute[1]
        if ort:
            hoehe, vormittag = himmel.sonnenstand(jetzt, *ort)
        else:  # ohne Standort: Tag von 8 bis 18 Uhr
            stunde = jetzt.astimezone(BERLIN).hour
            hoehe, vormittag = (20 if 8 <= stunde < 18 else -20), stunde < 12
        lauf = himmel.finsternis(jetzt)
        self._himmel_je_minute = ((jetzt, ort), {
            "hoehe": round(hoehe, 1), "vormittag": vormittag, "mond": round(himmel.mondphase(jetzt), 2),
            "finsternis": None if lauf is None else round(lauf, 2)})
        return self._himmel_je_minute[1]

    def _wetter_block(self, jetzt) -> Optional[dict]:
        w = self._wetter
        if w is None or not self.einstellungen["wetter"] or self._koordinaten() != self._wetter_ort \
                or _u(jetzt) - _u(w.stand) > WETTER_GILT:
            return None
        return {"lage": w.lage, "temp": w.temp}

    def pixoo_daten(self, jetzt: datetime) -> dict:
        """`anzeige_daten` ohne die ausgeblendeten Ziele (D-138): Browser und Alexa bleiben vollständig.
        Die Losgehzeit gehört nur zu Zeilen, die auf dem Pixoo zu sehen sind."""
        d = self.anzeige_daten(jetzt)
        d["hinweis"] = self._pixoo_hinweis(d, jetzt)
        if d["abfahrten"]:
            aus = self.einstellungen["ziele_ausblenden"]
            zeilen = [z for z in d["abfahrten"]["zeilen"] if z["ziel"] not in aus]
            d["abfahrten"] = {**d["abfahrten"], "zeilen": zeilen}
            d["abfahrten"]["los"] = self._los(zeilen[:sichtbare_zeilen(d)])
        return d

    def _pixoo_hinweis(self, d, jetzt) -> Optional[str]:
        return d["hinweis"]

    def anzeige_daten(self, jetzt: datetime) -> dict:
        a = self._ansicht(jetzt)
        lokal = jetzt.astimezone(BERLIN)
        ohne_uhr = a is Ansicht.UHR_WIRD_GESTELLT
        return {
            "ansicht": a.value,
            "uhr": {"zeit": "--:--", "datum": ""} if ohne_uhr else
            {"zeit": lokal.strftime("%H:%M"), "datum": f"{WOCHENTAGE[lokal.weekday()]}, {lokal.day}. {MONATE[lokal.month - 1]}"},
            "frische": self._frische(a, jetzt),
            "hinweis": " · ".join(self._hinweise(jetzt)) or None,
            "himmel": None if ohne_uhr else self._himmel(jetzt),
            "wetter": None if ohne_uhr else self._wetter_block(jetzt),
            "widgets": [] if a in (Ansicht.SCHLAF, Ansicht.UHR_WIRD_GESTELLT) else self._widgets(jetzt),
            "abfahrten": self._abfahrten_block(jetzt) if a is Ansicht.ABFAHRTEN else None,
            "route": self._route_block() if a is Ansicht.ROUTE else None,
            "warnung": self._warnung(jetzt) if a is Ansicht.WARNUNG else None,
            "auswahl": {"frage": "Welches Ziel?", "optionen": [f"{i}  {o.name}" for i, o in enumerate(self.auswahl, 1)]}
            if a is Ansicht.AUSWAHL else None,
            "qr": self.qr if a is Ansicht.EINSTELLUNGEN_QR else None,
            "code": self.code if a is Ansicht.PASSWORT_CODE else None}

    def status(self, jetzt: datetime) -> dict:
        try:
            s = json.loads((self.zustand_pfad.parent / "sicherung_status.json").read_text(encoding="utf-8"))
            sicherung = {"letzte": s.get("letzte"), "ok": bool(s.get("ok"))}
        except (OSError, ValueError, AttributeError):
            sicherung = {"letzte": None, "ok": False}
        benoetigt = self._benoetigt(jetzt)
        return {"quellen": [{"name": n, "titel": TITEL[n], "benoetigt": benoetigt[n], "ok": n not in self._ausfall_seit,
                             "letzter_erfolg": _u(self._erfolg[n]).isoformat() if n in self._erfolg else None}
                            for n in QUELLEN_NAMEN],
                "kontingente": [{"name": k.name, "stand": k.stand(jetzt), "grenze": k.grenze, "stopp_bei": k.stopp_bei}
                                for k in self.kontingente.values()],
                "bruecke": {"verbunden": self.bruecke_verbunden,
                            "seit": _u(self.bruecke_seit).isoformat() if self.bruecke_seit else None},
                "sicherung": sicherung}
