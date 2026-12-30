"""Warnungen (A1.7): Warnzeit, Abfragetakt, Plan-B-Erkennung, Kanäle, feste Fahrten.

Zeitregel: Rechnen und Vergleichen nur über UTC (_u), Berlin nur für Anzeige und Wanduhr-Regeln.
"""
import json
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from typing import Literal, Optional

from .feiertage import ist_feiertag_bayern
from .modelle import (BERLIN, UTC, Abschnitt, Ort, Status, Verbindung, losgehzeit, status_aus,
                      zu_berlin)
from .sprache import verspaetung_text

HINWEIS_VOICE_MONKEY = ("Voice Monkey ist fast aufgebraucht: Lampen und Ansage pausieren "
                        "bis zum Monatsanfang, Bildschirm und Handy laufen weiter.")
MELDESCHWELLE_MIN = 2  # VERSPAETUNG erst, wenn sich die Losgehzeit um so viele Minuten ändert


def _u(t: datetime) -> datetime:
    return t.astimezone(UTC)


def _hm(t: datetime) -> str:
    return t.astimezone(BERLIN).strftime("%H:%M")


def _fahrten(v: Verbindung) -> list[Abschnitt]:
    fa = [a for a in v.abschnitte if a.art != "fuss"]
    if not fa:
        raise ValueError("Verbindung ohne Fahrt")
    return fa


def _ab(a: Abschnitt) -> datetime:
    return a.ab_ist or a.ab_soll


def _an(a: Abschnitt) -> datetime:
    return a.an_ist or a.an_soll


def _schluessel(a: Abschnitt) -> str:
    return a.fahrt_id or f"{a.linie}|{_u(a.ab_soll).isoformat()}"


def _keys(v: Verbindung) -> set[str]:
    return {_schluessel(a) for a in _fahrten(v)}


def _ankunft(v: Verbindung) -> datetime:
    return _u(_an(v.abschnitte[-1]))


def _nach_ankunft(cs: list[Verbindung], wunsch: datetime) -> Optional[Verbindung]:
    """Späteste Verbindung mit Ankunft <= Wunschzeit (UTC), ohne eine solche die früheste."""
    ok = [c for c in cs if _ankunft(c) <= wunsch]
    return max(ok, key=_ankunft) if ok else min(cs, key=_ankunft, default=None)


@dataclass
class UeberwachteFahrt:
    id: str
    art: Literal["route", "befehl", "fest", "favorit"]
    verbindung: Optional[Verbindung]  # None nur bei fester Fahrt vor der ersten Abfrage
    ziel: Ort
    zeit: datetime
    ankunft: bool
    gemeldet: set = field(default_factory=set)

    def als_dict(self) -> dict:
        def abs_(a: Abschnitt) -> dict:
            iso = lambda t: t.isoformat() if t else None  # noqa: E731
            return {"art": a.art, "linie": a.linie, "von": a.von, "nach": a.nach,
                    "ab_soll": iso(a.ab_soll), "ab_ist": iso(a.ab_ist),
                    "an_soll": iso(a.an_soll), "an_ist": iso(a.an_ist),
                    "echtzeit": a.echtzeit, "ausfall": a.ausfall, "fahrt_id": a.fahrt_id}
        return {"id": self.id, "art": self.art,
                "verbindung": None if self.verbindung is None
                else [abs_(a) for a in self.verbindung.abschnitte],
                "ziel": {"name": self.ziel.name, "lat": self.ziel.lat, "lon": self.ziel.lon,
                         "stop_id": self.ziel.stop_id},
                "zeit": self.zeit.isoformat(), "ankunft": self.ankunft,
                "gemeldet": sorted(self.gemeldet)}

    @classmethod
    def aus_dict(cls, d: dict) -> "UeberwachteFahrt":
        def abs_(x: dict) -> Abschnitt:
            t = lambda k: zu_berlin(x[k]) if x[k] else None  # noqa: E731
            return Abschnitt(x["art"], x["linie"], x["von"], x["nach"], t("ab_soll"), t("ab_ist"),
                             t("an_soll"), t("an_ist"), x["echtzeit"], x["ausfall"], x["fahrt_id"])
        v = None if d["verbindung"] is None else Verbindung(tuple(abs_(x) for x in d["verbindung"]))
        return cls(d["id"], d["art"], v, Ort(**d["ziel"]), zu_berlin(d["zeit"]), d["ankunft"],
                   set(d["gemeldet"]))


@dataclass(frozen=True)
class Ereignis:
    art: Literal["WARNUNG_START", "VERSPAETUNG", "ERHOLUNG", "PLAN_B", "KEINE_VERBINDUNG", "ENDE"]
    text: str


def _anker(f: UeberwachteFahrt) -> tuple[datetime, datetime]:
    """(erste, letzte Abfahrt) in UTC. Ohne Verbindung: Näherung aus der Wunschzeit."""
    if f.verbindung is None:
        z = _u(f.zeit)
        if not f.ankunft:
            return z, z
        # Startwert: bei Ankunftszeit bis zu 3 h Fahrt, bis die erste Abfrage da ist (danach gilt die echte Abfahrt).
        # Die erste Abfrage kommt so 4,5 h vorher und reicht für Fahrten bis gut 4 h (A1.7 M7). Ohne Antwort
        # wird bis zur geschätzten Abfahrt 45 Min. vor der Ankunft weiter gefragt, dort hängt die späte Meldung (R15).
        return z - timedelta(hours=3), z - timedelta(minutes=45)
    fa = _fahrten(f.verbindung)
    return _u(_ab(fa[0])), _u(_ab(fa[-1]))


def warnzeit(f: UeberwachteFahrt, e: dict) -> datetime:
    d, _ = _anker(f)
    return (d - timedelta(minutes=e["warnvorlauf_min"])).astimezone(BERLIN)


def naechste_abfrage(f: UeberwachteFahrt, jetzt: datetime, vorlauf_min: int = 20) -> Optional[datetime]:
    """Nächster Abfragezeitpunkt nach `jetzt` auf dem Raster der ersten Abfahrt D, sonst None.

    D-90 bis D-30 alle 10 Min., D-25 bis D-1 alle 2 Min., ab D alle 5 Min. bis zum ersten
    Rasterpunkt an oder nach der letzten Abfahrt (dort kommt ENDE). Die Warnzeit D-vorlauf_min ist
    immer ein Rasterpunkt; der Kern übergibt e["warnvorlauf_min"]. Zustandslos: das Raster hängt
    an der Live-Zeit, verschiebt sich also mit der Verspätung. Unterwegs (Marke UNTERWEGS) gilt
    der 5-Min.-Takt rückwärts ab der letzten Abfahrt, auch wenn `f.verbindung` erst am Umstiegsort beginnt.
    Ohne Verbindung zu einer Ankunftszeit gelten die Näherungen aus `_anker`, dazu die späte Meldezeit als Punkt.
    """
    d, l = _anker(f)
    j = _u(jetzt)
    if "UNTERWEGS" in f.gemeldet:
        if l <= j:
            return None
        schritt = timedelta(minutes=5)  # kleinster Punkt l - k*5 Min. nach j, ohne Schleife (R8)
        return (l - ((l - j - timedelta(microseconds=1)) // schritt) * schritt).astimezone(BERLIN)
    punkte, t = [d - timedelta(minutes=vorlauf_min)], d - timedelta(minutes=90)
    if f.verbindung is None:
        punkte.append(l - timedelta(minutes=vorlauf_min))  # späte Meldezeit ohne Verbindung (R15)
    while t < d - timedelta(minutes=25):
        punkte.append(t)
        t += timedelta(minutes=10)
    t = d - timedelta(minutes=25)
    while t < d:
        punkte.append(t)
        t += timedelta(minutes=2)
    t = d
    while True:
        punkte.append(t)
        if t >= l:
            break
        t += timedelta(minutes=5)
    return next((p.astimezone(BERLIN) for p in sorted(punkte) if p > j), None)


def umstieg_platzt(v: Verbindung) -> bool:
    """True, wenn Ankunft (live) plus Fußwege zwischen zwei Fahrten nach der Abfahrt (live) der nächsten liegt."""
    return _verpasst(v) is not None


def _verpasst(v: Verbindung) -> Optional[Abschnitt]:
    """Die erste Fahrt, die man wegen des Umstiegs nicht mehr erreicht."""
    t = None  # Zeitpunkt, ab dem man am Umstiegsort bereit ist
    for a in v.abschnitte:
        if a.art == "fuss":
            if t is not None:
                t = max(t, _u(a.ab_soll)) + (_u(a.an_soll) - _u(a.ab_soll))
            continue
        if t is not None and t > _u(_ab(a)):
            return a
        t = _u(_an(a))
    return None


def _kaputt(v: Verbindung) -> bool:
    return any(a.ausfall for a in _fahrten(v)) or umstieg_platzt(v)


def _gross(s: str) -> str:
    return s[:1].upper() + s[1:]


def _name(a: Abschnitt) -> str:
    if not a.linie:
        return "die Verbindung"
    return {"bus": f"der Bus {a.linie}", "tram": f"die Tram {a.linie}"}.get(a.art, f"die {a.linie}")


def _akk(a: Abschnitt) -> str:
    n = _name(a)
    return "den" + n[3:] if n.startswith("der ") else n


def _status(a: Abschnitt) -> Status:
    return status_aus(a.ab_soll, a.ab_ist, a.echtzeit, a.ausfall)


def _zeit(a: Abschnitt) -> str:
    s = _status(a)
    if s is Status.VERSPAETET:
        return f"{_hm(_ab(a))} (statt {_hm(a.ab_soll)}, {verspaetung_text(a.ab_soll, a.ab_ist)})"
    if s is Status.KEINE_PROGNOSE:
        return f"{_hm(_ab(a))} (ohne Prognose, es gilt die Fahrplanzeit)"
    return _hm(_ab(a))


def _los(v: Verbindung, e: dict) -> str:
    return _hm(losgehzeit(v, e["fussweg_min"]))


def _plan_text(v: Verbindung, e: dict, mit_ziel: bool = False) -> str:
    a = _fahrten(v)[0]
    ziel = f" nach {a.nach}" if mit_ziel else ""
    return f"Geh um {_los(v, e)} los, {_name(a)} fährt um {_zeit(a)}{ziel}."


def _nimm(a: Abschnitt) -> str:
    return f"In {a.von} nimm {_akk(a)} um {_zeit(a)} nach {a.nach}."


def _plan_b_text(b: Verbindung, alte: set[str], unterwegs: bool, e: dict) -> str:
    """Nennt die erste Fahrt von b, die nicht zu Plan A gehörte. Unterwegs ohne „Geh um … los“."""
    fa = _fahrten(b)
    a = next((x for x in fa if _schluessel(x) not in alte), fa[0])
    if unterwegs:
        return f"Plan B: {_nimm(a)}"
    if a is fa[0]:
        return f"Plan B: {_plan_text(b, e, mit_ziel=True)}"
    return f"Plan B: {_plan_text(b, e)} {_nimm(a)}"  # mit Status der ersten Fahrt (Echtzeit-Regel)


def _weiter_text(v: Verbindung, j: datetime, unterwegs: bool, e: dict) -> str:
    """Was jetzt zu tun ist: vor der Abfahrt die Losgehzeit, unterwegs die nächste Fahrt."""
    if not unterwegs:
        return _plan_text(v, e)
    return _nimm(next(a for a in _fahrten(v) if _u(_ab(a)) >= j))


# Zustand einer Fahrt in `gemeldet` (alles Text, passt in zustand.json):
# WARNUNG_START, ENDE, UNTERWEGS, LOS:<UTC>[|ohne] (zuletzt gemeldete Losgehzeit), FEHLT:<fahrt>,
# PLAN_B_OFFEN:<json [grund, fahrten von Plan A]>, PLAN_B:<fahrten>,
# KEINE_VERBINDUNG (Zustand: zuletzt gemeldet war „keine Verbindung“; weg bei Erholung oder PLAN_B),
# HEIL1 (nach KEINE_VERBINDUNG einmal heil; weg bei jeder nicht heilen Antwort),
# KV_GEMELDET („Keine Verbindungsdaten“ ohne je erhaltene Verbindung gemeldet; bleibt, A4.4-R18 b),
# KV_GRUND:<ausfall|anschluss|weg> (Grund der letzten KEINE_VERBINDUNG-Meldung, D-115; liest der Kern)
def _marken(f: UeberwachteFahrt, praefix: str) -> set[str]:
    return {k for k in f.gemeldet if k.startswith(praefix)}


def _setze_kv(f: UeberwachteFahrt, art: Optional[str]) -> None:
    f.gemeldet -= _marken(f, "KV_GRUND:")
    if art:
        f.gemeldet.add("KV_GRUND:" + art)


def _kv(satz: str, v: Verbindung) -> tuple[str, str]:
    """(Art, Satz) für KEINE_VERBINDUNG aus dem Grund-Satz von `_grund` (auch aus PLAN_B_OFFEN)."""
    if satz.endswith("fällt aus."):
        return "ausfall", satz
    if satz.endswith("wird nicht mehr angeboten."):
        return "weg", "Die Verbindung wird nicht mehr angeboten."
    a = _verpasst(v)
    return "anschluss", f"Der Anschluss in {a.von} ist weg." if a else "Der Anschluss ist weg."


def _setze_los(f: UeberwachteFahrt, v: Verbindung, e: dict) -> None:
    ohne = "|ohne" if _status(_fahrten(v)[0]) is Status.KEINE_PROGNOSE else ""
    f.gemeldet -= _marken(f, "LOS:")
    f.gemeldet.add(f"LOS:{_u(losgehzeit(v, e['fussweg_min'])).isoformat()}{ohne}")


def _los_geaendert(f: UeberwachteFahrt, v: Verbindung, e: dict) -> bool:
    """Losgehzeit um >= MELDESCHWELLE_MIN anders als zuletzt gemeldet, oder Prognose neu weggefallen."""
    alt = next(iter(_marken(f, "LOS:")), None)
    if alt is None:
        return True  # noch keine Losgehzeit gemeldet
    iso, _, ohne_alt = alt[4:].partition("|")
    diff = abs(_u(losgehzeit(v, e["fussweg_min"])) - datetime.fromisoformat(iso))
    ohne = _status(_fahrten(v)[0]) is Status.KEINE_PROGNOSE
    return diff >= timedelta(minutes=MELDESCHWELLE_MIN) or (ohne and not ohne_alt)


def _fehlt_zweimal(f: UeberwachteFahrt, alt: Verbindung, neu: list[Verbindung],
                   treffer: Optional[Verbindung], j: datetime) -> set[str]:
    """Pflegt die Marken FEHLT:<fahrt>; liefert die Fahrten, die in zwei Antworten in Folge fehlen."""
    req = {_schluessel(a) for a in _fahrten(alt) if _u(_ab(a)) >= j}
    # alle einzeln da, aber nie zusammen: zählt wie Fehlen aller
    fehlt = (req - {k for v in neu for k in _keys(v)}) or (req if treffer is None else set())
    vorher = {k[len("FEHLT:"):] for k in _marken(f, "FEHLT:")}
    f.gemeldet -= _marken(f, "FEHLT:")
    f.gemeldet |= {"FEHLT:" + k for k in fehlt}
    return fehlt & vorher


def _offen(f: UeberwachteFahrt) -> Optional[tuple[str, set[str]]]:
    """(Grund, Fahrten von Plan A) eines Plans B, der vor der Warnung feststand, sonst None."""
    k = next(iter(_marken(f, "PLAN_B_OFFEN:")), None)
    if k is None:
        return None
    grund, alte = json.loads(k[len("PLAN_B_OFFEN:"):])
    return grund, set(alte)


def _finde(alt: Verbindung, neu: list[Verbindung], jetzt: datetime) -> Optional[Verbindung]:
    """Neue Fassung von `alt`: enthält alle noch nicht abgefahrenen Fahrten von `alt`."""
    j = _u(jetzt)
    req = {_schluessel(a) for a in _fahrten(alt) if _u(_ab(a)) >= j}
    if not req:
        return None
    return min((c for c in neu if req <= _keys(c)), key=lambda c: len(_keys(c)), default=None)


def _plan_b(neu: list[Verbindung], f: UeberwachteFahrt, schlecht: set[str], jetzt: datetime,
            e: dict, unterwegs: bool) -> Optional[Verbindung]:
    j = _u(jetzt)
    fuss = timedelta() if unterwegs else timedelta(minutes=e["fussweg_min"])
    ok = [c for c in neu
          if not _kaputt(c) and not (_keys(c) & schlecht)
          and _u(_ab(_fahrten(c)[0])) - fuss >= j]
    if f.ankunft:
        return _nach_ankunft(ok, _u(f.zeit))
    return min(ok, key=_ankunft, default=None)


def bewerte(f: UeberwachteFahrt, neu: list[Verbindung], jetzt: datetime, e: dict) -> list[Ereignis]:
    """Wertet frische Verbindungen aus. Ändert `f.gemeldet` und `f.verbindung` (live bzw. Plan B).

    `neu` muss die restlichen Fahrten abdecken: vor der ersten Abfahrt die ganze Verbindung,
    danach ab dem Umstiegsort. Eine noch nicht abgefahrene Fahrt, die in `neu` fehlt, gilt erst als
    geplatzt, wenn sie in zwei Antworten in Folge fehlt. Leeres `neu` (Quelle ohne Antwort) zählt
    nicht als Antwort; es ergibt nur ENDE oder, zur Warnzeit ohne bisherige Warnung, die Warnung nach letztem
    Stand (ohne Ist-Zeit: nach Fahrplan)
    (bei bekanntem Ausfall oder Plan B diesen, siehe `_ohne_daten`).
    Vor der Warnzeit gibt es nie ein Ereignis. Ist Plan A schon vorher geplatzt, folgt die Fahrt
    sofort Plan B (auch das Abfrageraster), und zu dessen Warnzeit kommt PLAN_B statt WARNUNG_START.
    VERSPAETUNG betrifft nur die Losgehzeit vor der ersten Abfahrt (Änderung ab MELDESCHWELLE_MIN
    in beide Richtungen oder Wegfall der Prognose). Eine bereits gemeldete Sache kommt nicht noch einmal.
    """
    if "ENDE" in f.gemeldet:
        return []
    j = _u(jetzt)
    if f.verbindung is None:
        if not neu:
            return _ohne_daten(f, j, e)
        wunsch = _u(f.zeit)
        f.verbindung = (_nach_ankunft(neu, wunsch) if f.ankunft
                        else min(neu, key=lambda c: abs(_u(_ab(_fahrten(c)[0])) - wunsch)))
        f.gemeldet.discard("KEINE_VERBINDUNG")  # „keine Verbindungsdaten“ ist erledigt, es folgt die normale Warnung
        _setze_kv(f, None)
    alt = f.verbindung
    treffer = _finde(alt, neu, jetzt)
    if treffer is not None:
        f.verbindung = treffer
    v = f.verbindung
    if j >= _u(_ab(_fahrten(v)[-1])):
        f.gemeldet.add("ENDE")
        return [Ereignis("ENDE", "Die Verbindung ist vorbei.")]
    if not neu:
        return _ohne_daten(f, j, e)
    erste = _u(_ab(_fahrten(alt)[0]))
    if j >= erste and not _fahrten(alt)[0].ausfall:
        f.gemeldet.add("UNTERWEGS")  # bleibt, auch wenn später Plan B ab dem Umstiegsort gilt
    unterwegs = "UNTERWEGS" in f.gemeldet
    weg = _fehlt_zweimal(f, alt, neu, treffer, j)
    if treffer is None or _kaputt(treffer):
        f.gemeldet.discard("HEIL1")  # Erholung braucht zwei heile Antworten in Folge
    if treffer is None and not weg:
        return []  # erst einmal gefehlt: die nächste Antwort entscheidet
    if "WARNUNG_START" not in f.gemeldet and j >= erste:
        f.gemeldet.add("WARNUNG_START")  # z. B. Neustart nach der Abfahrt: keine Warnung für Vergangenes
        return []
    req_leer = not any(_u(_ab(a)) >= j for a in _fahrten(alt))
    if treffer is None and req_leer:
        return []  # alles schon abgefahren, nichts mehr zu beurteilen
    if treffer is None or _kaputt(treffer):
        return _ersatz(f, alt, treffer, neu, jetzt, e, unterwegs, weg)
    if "WARNUNG_START" not in f.gemeldet:
        if j < _u(warnzeit(f, e)):
            return []
        f.gemeldet.add("WARNUNG_START")
        offen = _offen(f)
        if offen is not None:  # Plan B stand schon vor der Warnzeit fest
            return _melde_plan_b(f, v, *offen, unterwegs, e)
        _setze_los(f, v, e)
        return [Ereignis("WARNUNG_START", _plan_text(v, e))]
    if "KEINE_VERBINDUNG" in f.gemeldet:  # zuletzt hieß es „keine Verbindung“, jetzt ist sie heil
        # schlechte Nachricht sofort, gute erst bestätigt (Schutz gegen Flattern, R3)
        if "HEIL1" not in f.gemeldet:
            f.gemeldet.add("HEIL1")
            return []
        f.gemeldet -= {"KEINE_VERBINDUNG", "HEIL1"}
        _setze_kv(f, None)
        if not unterwegs:
            _setze_los(f, v, e)
        return [Ereignis("ERHOLUNG", f"Die Verbindung klappt wieder: {_weiter_text(v, j, unterwegs, e)}")]
    if unterwegs or not _los_geaendert(f, v, e):
        return []
    _setze_los(f, v, e)
    return [Ereignis("VERSPAETUNG", f"Änderung: {_plan_text(v, e)}")]


def _ohne_daten(f: UeberwachteFahrt, j: datetime, e: dict) -> list[Ereignis]:
    """Keine Antwort der Quelle (Ausfall, Kontingent leer): zur Warnzeit trotzdem warnen (I1, Design §10).
    Gerechnet wird mit den zuletzt bekannten Zeiten (D-112); liefert die Quelle später andere, kommt die Änderung.
    Ein bekannter Zustand geht dem Fahrplan vor (R18 a): ein geplatzter Plan A ohne Plan B kommt als Ausfall,
    ein schon feststehender Plan B (PLAN_B_OFFEN) wird gemeldet wie mit Daten."""
    erste, letzte = _anker(f)
    if f.verbindung is None and f.ankunft:  # ohne Verbindung keine Losgehzeit zu einer Ankunftszeit
        # eigene späte Meldezeit, geschätzte Abfahrt − Vorlauf (R15). Ohne WARNUNG_START: eine später
        # gefundene Verbindung warnt zu ihrer echten Warnzeit; die Marke sperrt die Wiederholung.
        if "KEINE_VERBINDUNG" in f.gemeldet or not letzte - timedelta(minutes=e["warnvorlauf_min"]) <= j < letzte:
            return []
        f.gemeldet |= {"KEINE_VERBINDUNG", "KV_GEMELDET"}
        _setze_kv(f, "weg")
        return [Ereignis("KEINE_VERBINDUNG", "Keine Verbindungsdaten, bitte selbst prüfen.")]
    if "WARNUNG_START" in f.gemeldet or not _u(warnzeit(f, e)) <= j < erste:
        return []
    v, offen = f.verbindung, _offen(f)
    if v is not None and _kaputt(v):  # bekannter Ausfall ohne Plan B: nie „geh los“, die Wand bleibt bei AUSFALL (R18 a)
        f.gemeldet -= _marken(f, "PLAN_B_OFFEN:")
        f.gemeldet |= {"KEINE_VERBINDUNG", "WARNUNG_START"}  # wie in _ersatz: nach der Erholung kommt ein Plan B
        art, satz = _kv(offen[0] if offen else _grund(v, v, set()), v)
        _setze_kv(f, art)
        return [Ereignis("KEINE_VERBINDUNG",
                         f"{satz} Gerade keine aktuellen Daten für eine Alternative, bitte selbst prüfen.")]
    if offen is not None:  # Plan B stand vor der Störung fest: melden wie sonst, mit Hinweis (R18 a)
        return [replace(x, text=f"{x.text} Gerade keine aktuellen Daten, bitte selbst prüfen.")
                for x in _melde_plan_b(f, v, *offen, "UNTERWEGS" in f.gemeldet, e)]
    f.gemeldet.add("WARNUNG_START")
    if f.verbindung is not None:  # D-112: letzte Ist-Zeiten behalten, aber „keine Prognose“ (D-06)
        f.verbindung = Verbindung(tuple(replace(a, echtzeit=False) for a in f.verbindung.abschnitte))
    ab = f.zeit if f.verbindung is None else _ab(_fahrten(f.verbindung)[0])
    los = _u(ab) - timedelta(minutes=e["fussweg_min"])
    f.gemeldet -= _marken(f, "LOS:")
    f.gemeldet.add(f"LOS:{los.isoformat()}|ohne")
    ist = f.verbindung is not None and _fahrten(f.verbindung)[0].ab_ist  # R11
    return [Ereignis("WARNUNG_START", f"Ohne aktuelle Daten: Geh um {_hm(los)} los ({'letzter Stand' if ist else 'Fahrplan'}).")]


def _melde_plan_b(f, b, grund, alte, unterwegs, e) -> list[Ereignis]:
    key = "PLAN_B:" + "|".join(sorted(_keys(b)))  # alle Fahrten: ein Plan C mit gleicher erster Fahrt ist neu
    if key in f.gemeldet:
        return []
    f.gemeldet -= _marken(f, "PLAN_B_OFFEN:") | {"KEINE_VERBINDUNG"}
    _setze_kv(f, None)
    f.gemeldet |= {key, "WARNUNG_START"}
    if not unterwegs:
        _setze_los(f, b, e)
    return [Ereignis("PLAN_B", f"{grund} {_plan_b_text(b, alte, unterwegs, e)}")]


def _grund(alt: Verbindung, treffer: Optional[Verbindung], weg: set[str]) -> str:
    """Warum Plan A geplatzt ist, als Satz für die Meldung."""
    ausfall = next((a for a in _fahrten(treffer or alt) if a.ausfall), None)
    if ausfall is not None:
        return f"{_gross(_name(ausfall))} um {_hm(ausfall.ab_soll)} fällt aus."
    if treffer is None:
        a = next((x for x in _fahrten(alt) if _schluessel(x) in weg), _fahrten(alt)[0])
        return f"{_gross(_name(a))} um {_hm(a.ab_soll)} wird nicht mehr angeboten."
    return "Ein Anschluss klappt nicht mehr."


def _ersatz(f, alt, treffer, neu, jetzt, e, unterwegs, weg) -> list[Ereignis]:
    """Plan A geplatzt (Ausfall, Anschluss weg oder zweimal aus den Daten verschwunden): Plan B suchen.

    Vor der ersten Warnung wird erst zur Warnzeit gemeldet: ohne Plan B zu der von Plan A, mit
    Plan B zu dessen Warnzeit (die Fahrt folgt B sofort, damit das Abfrageraster passt).
    """
    j = _u(jetzt)
    basis = treffer or alt
    grund = _grund(alt, treffer, weg)
    schlecht = {_schluessel(a) for a in _fahrten(basis) if a.ausfall} | (_keys(alt) if treffer is None else set())
    b = _plan_b(neu, f, schlecht, jetzt, e, unterwegs)
    gewarnt = "WARNUNG_START" in f.gemeldet
    # Grund und Plan A der ersten Panne behalten, solange noch nichts gemeldet ist
    offen = (None if gewarnt else _offen(f)) or (grund, _keys(alt))
    if b is None:
        if not gewarnt and j < _u(warnzeit(f, e)):
            return []
        # Zustand ohne Zeit- und Fahrtbezug: übersteht Verspätungen und `neu` ab dem Umstiegsort
        if "KEINE_VERBINDUNG" in f.gemeldet:
            return []
        f.gemeldet -= _marken(f, "PLAN_B_OFFEN:")
        f.gemeldet |= {"KEINE_VERBINDUNG", "WARNUNG_START"}
        art, satz = _kv(offen[0], basis)
        _setze_kv(f, art)
        rest = "Es gibt gerade keine Ersatzverbindung." if art == "ausfall" else "Alternative selbst prüfen."
        return [Ereignis("KEINE_VERBINDUNG", f"{satz} {rest}")]
    f.verbindung = b  # ab jetzt wird Plan B verfolgt, auch vom Abfrageraster
    if not gewarnt and j < _u(warnzeit(f, e)):
        f.gemeldet -= _marken(f, "PLAN_B_OFFEN:")
        f.gemeldet.add("PLAN_B_OFFEN:" + json.dumps([offen[0], sorted(offen[1])]))
        return []
    return _melde_plan_b(f, b, *offen, unterwegs, e)


def kanaele(ereignis: Ereignis, e: dict, kontingente: dict, jetzt: datetime,
            gemeldet: Optional[set] = None, unterwegs: bool = False) -> set[str]:
    """Kanäle für ein Ereignis. Zählt nicht: wer sendet, ruft `zaehle` auf.

    `unterwegs` (Marke UNTERWEGS der Fahrt): nur Bildschirm und Handy, zu Hause hört niemand zu (F3).
    Ist Voice Monkey am Stopp und wären Lampen/Ansage dran gewesen, steht zusätzlich
    "hinweis_voice_monkey" im Ergebnis (Text: HINWEIS_VOICE_MONKEY, geht aufs Handy), aber nur,
    wenn "handy" im Ergebnis ist. `gemeldet` ist das dauerhafte, fahrtübergreifende Set aus
    zustand.json, nicht das Set einer Fahrt: so kommt der Hinweis einmal je Monat. Ohne
    `gemeldet` kommt er jedes Mal.
    """
    if ereignis.art == "ENDE":
        wunsch = {"bildschirm"}
    elif ereignis.art == "VERSPAETUNG" or unterwegs:
        wunsch = {"bildschirm", "handy"}
    else:
        wunsch = {"bildschirm", "handy", "lampen", "ansage"}
    wunsch = {k for k in wunsch if e["kanaele"].get(k)}
    if "handy" in wunsch and not kontingente["ntfy"].darf(jetzt):
        wunsch.discard("handy")
    if wunsch & {"lampen", "ansage"} and not kontingente["voice_monkey"].darf(jetzt):
        wunsch -= {"lampen", "ansage"}
        marke = f"HINWEIS_VOICE_MONKEY:{jetzt.astimezone(BERLIN):%Y-%m}"
        if "handy" in wunsch and (gemeldet is None or marke not in gemeldet):
            if gemeldet is not None:
                gemeldet.add(marke)
            wunsch.add("hinweis_voice_monkey")
    return wunsch


def feste_fahrten_heute(e: dict, heute: date, pausen: dict) -> list[UeberwachteFahrt]:
    """Feste Fahrten von `heute` ohne Verbindung (die holt der Kern). Entfällt bei Feiertag, Urlaub, Keine-Fahrt-Tag.

    Zeiten in der Umstellungsnacht: nicht existierende oder doppelte Wandzeit nimmt zoneinfo mit fold=0.
    """
    if e["feiertage_bayern"] and ist_feiertag_bayern(heute, e["mariae_himmelfahrt"]):
        return []
    urlaub = pausen.get("urlaub_bis")
    if urlaub and heute <= date.fromisoformat(urlaub):
        return []
    if pausen.get("keine_fahrt_am") == heute.isoformat():
        return []
    ergebnis = []
    for ff in e["feste_fahrten"]:
        if heute.weekday() not in ff["wochentage"]:
            continue
        h, m = map(int, ff["zeit"].split(":"))
        ergebnis.append(UeberwachteFahrt(
            f"fest:{heute.isoformat()}:{ff['name']}", "fest", None,
            Ort(**ff["ziel"]), datetime.combine(heute, time(h, m), tzinfo=BERLIN), ff["ankunft"]))
    return ergebnis
