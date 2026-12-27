"""Einstellungen, Geheimnisse und Zustand (Vertrag V2). Standardwerte sind neutral."""
import copy
import errno
import ipaddress
import json
import logging
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

# Nie verändern: wer Standardwerte braucht, nimmt copy.deepcopy(STANDARD) (so macht es lade()).
STANDARD = {
    "heimat": None,
    "linien": [],
    "ziele_ausblenden": [],  # D-138: nur auf dem Pixoo nicht zeigen
    "wetter": True,
    "openboards_station": "",
    "abfahrten_quellen": {"zug": "openboards", "bus": "transitous"},
    "fussweg_min": 5,
    "warnvorlauf_min": 20,
    "ansicht_abfahrten_min": 25,  # D-107: Abfahrten auf Zuruf bleiben so lange
    "ansicht_route_min": 120,  # D-132: offene Route ohne neuen Befehl (D-107 hatte 10)
    "route_nach_abfahrt_min": 5,  # D-102: Route verschwindet so lange nach der Abfahrt von Plan A
    "schlaf_ab": "01:00",
    "spaetestens_wach": "10:00",
    "kanaele": {"bildschirm": True, "handy": True, "lampen": True, "ansage": True},
    "feiertage_bayern": True,
    "mariae_himmelfahrt": False,
    "feste_fahrten": [],
    "favoriten": {},
    "kalender": [{"name": "Kalender 1", "farbe": "#4a90d9"},
                 {"name": "Kalender 2", "farbe": "#d98a4a"}],
    "todoist_projekt": "",
    "widgets": [{"art": "uhr", "an": True, "groesse": "gross"},
                {"art": "kalender", "an": True, "groesse": "mittel"},
                {"art": "todos", "an": True, "groesse": "mittel"}],
    "datenfrische_min": 3,
    "bildschirm_methode": "pixoo",
    "pixoo": {"ip": "", "port": 80, "pfad": "/post", "helligkeit_tag": 90, "helligkeit_nacht": 10,
              "summer": True, "kuerzel": {}},
    "voice_monkey_geraete": {"lampen": "", "ansage": ""},
    "worker_url": "",
    "repo_url": "",
    "port": 8080,
}

GEHEIMNISSE = ("ics_1", "ics_2", "todoist_token", "ntfy_thema", "voice_monkey_token",
               "db_client_id", "db_api_key", "pi_schluessel", "passwort_hash", "passwort_salz",
               "pixoo_token")

_ZEIT = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
# ausgeschrieben statt {6} und {1,3}: MicroPythons re kennt keine Wiederholungszahlen
_FARBE = re.compile(r"#[0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F]")
_KUERZEL = re.compile(r"[A-Z0-9][A-Z0-9]?[A-Z0-9]?")


def _passt(muster, text):
    m = muster.match(text)  # MicroPython kennt kein fullmatch
    return m is not None and m.group(0) == text


def _fehler(pfad, text):
    raise ValueError(f"{pfad}: {text}")


def _zahl(pfad, w, minimum=0):
    if type(w) is not int or w < minimum:
        _fehler(pfad, f"ganze Zahl ab {minimum} erwartet")


def _text(pfad, w):
    if not isinstance(w, str):
        _fehler(pfad, "Text erwartet")


def _zeit(pfad, w):
    if not isinstance(w, str) or not _passt(_ZEIT, w):
        _fehler(pfad, "Uhrzeit HH:MM erwartet")


def _bool(pfad, w):
    if not isinstance(w, bool):
        _fehler(pfad, "ja/nein erwartet")


def _ort(pfad, w):
    if not isinstance(w, dict) or set(w) != {"name", "lat", "lon", "stop_id"}:
        _fehler(pfad, "Ort mit name, lat, lon, stop_id erwartet")
    _text(pfad + ".name", w["name"])
    _text(pfad + ".stop_id", w["stop_id"])
    for k, grenze in (("lat", 90), ("lon", 180)):  # auch inf und NaN fallen durch den Vergleich
        if w[k] is not None and (isinstance(w[k], bool) or not isinstance(w[k], (int, float))
                                 or not -grenze <= w[k] <= grenze):
            _fehler(f"{pfad}.{k}", f"Zahl von -{grenze} bis {grenze} oder leer erwartet")


def _dict_mit(pfad, w, pruefer):
    """dict mit genau den Schlüsseln aus pruefer (Name -> Prüffunktion)."""
    if not isinstance(w, dict) or set(w) != set(pruefer):
        _fehler(pfad, f"genau die Schlüssel {sorted(pruefer)} erwartet")
    for k, f in pruefer.items():
        f(f"{pfad}.{k}", w[k])


def _liste(pfad, w, f):
    if not isinstance(w, list):
        _fehler(pfad, "Liste erwartet")
    for i, x in enumerate(w):
        f(f"{pfad}[{i}]", x)


def _auswahl(*erlaubt):
    def f(pfad, w):
        if w not in erlaubt:
            _fehler(pfad, f"eines von {erlaubt} erwartet")
    return f


def _fahrt(pfad, w):
    _dict_mit(pfad, w, {
        "name": _text,
        "wochentage": lambda p, x: _liste(p, x, lambda q, d: (_zahl(q, d), d <= 6 or _fehler(q, "0–6 erwartet"))),
        "zeit": _zeit, "ankunft": _bool, "ziel": _ort})


def _widget(pfad, w):
    _dict_mit(pfad, w, {"art": _auswahl("uhr", "kalender", "todos"), "an": _bool,
                        "groesse": _auswahl("klein", "mittel", "gross")})


def _kalender(pfad, w):
    _dict_mit(pfad, w, {"name": _text,
                        "farbe": lambda p, x: _passt(_FARBE, x) or _fehler(p, "Farbe #rrggbb erwartet")
                        if isinstance(x, str) else _fehler(p, "Farbe #rrggbb erwartet")})


def _favoriten(pfad, w):
    if not isinstance(w, dict):
        _fehler(pfad, "Name -> Ort erwartet")
    for k, o in w.items():
        _ort(f"{pfad}.{k}", o)


def _ip(pfad, w):
    _text(pfad, w)
    if w:
        try:
            a = ipaddress.ip_address(w)
        except ValueError:
            _fehler(pfad, "IP-Adresse oder leer erwartet")
        if not (a.is_private or a.is_loopback or a.is_link_local):  # sonst gingen Termine und Token ins Internet
            _fehler(pfad, "Adresse aus dem Heimnetz erwartet (z. B. 192.168.…, 10.…, 172.16–31.…)")


def _prozent(pfad, w):
    _zahl(pfad, w)
    if w > 100:
        _fehler(pfad, "0–100 erwartet")


def _kuerzel(pfad, w):
    """Ort -> Kürzel für die 16 Zeichen des Pixoo; Kürzel wird groß geschrieben, 1–3 Zeichen A–Z/0–9."""
    if not isinstance(w, dict):
        _fehler(pfad, "Ort -> Kürzel erwartet")
    for k, v in w.items():
        if not isinstance(v, str) or not _passt(_KUERZEL, v.upper()):
            _fehler(f"{pfad}.{k}", "1–3 Zeichen aus A–Z und 0–9 erwartet")


def _pixoo(pfad, w):
    _dict_mit(pfad, w, {
        "ip": _ip,
        "port": lambda p, x: (_zahl(p, x, 1), x <= 65535 or _fehler(p, "Port bis 65535")),
        "pfad": lambda p, x: (_text(p, x), x.startswith("/") or _fehler(p, "Pfad beginnt mit /")),
        "helligkeit_tag": _prozent, "helligkeit_nacht": _prozent,
        "summer": _bool, "kuerzel": _kuerzel})


_PRUEFER = {
    "heimat": lambda p, w: w is None or _ort(p, w),
    "linien": lambda p, w: _liste(p, w, _text),
    "ziele_ausblenden": lambda p, w: _liste(p, w, _text),
    "wetter": _bool,
    "openboards_station": _text,
    "abfahrten_quellen": lambda p, w: _dict_mit(p, w, {"zug": _text, "bus": _text}),
    "fussweg_min": _zahl,
    "warnvorlauf_min": _zahl,
    "ansicht_abfahrten_min": _zahl,
    "ansicht_route_min": _zahl,
    "route_nach_abfahrt_min": _zahl,
    "schlaf_ab": _zeit,
    "spaetestens_wach": _zeit,
    "kanaele": lambda p, w: _dict_mit(p, w, {k: _bool for k in ("bildschirm", "handy", "lampen", "ansage")}),
    "feiertage_bayern": _bool,
    "mariae_himmelfahrt": _bool,
    "feste_fahrten": lambda p, w: _liste(p, w, _fahrt),
    "favoriten": _favoriten,
    "kalender": lambda p, w: _liste(p, w, _kalender),
    "todoist_projekt": _text,
    "widgets": lambda p, w: _liste(p, w, _widget),
    "datenfrische_min": _zahl,
    "bildschirm_methode": _auswahl("pixoo", "wlr-randr", "bl_power", "schwarz"),
    "pixoo": _pixoo,
    "voice_monkey_geraete": lambda p, w: _dict_mit(p, w, {"lampen": _text, "ansage": _text}),
    "worker_url": _text,
    "repo_url": _text,
    "port": lambda p, w: (_zahl(p, w, 1), w <= 65535 or _fehler(p, "Port bis 65535")),
}


def pruefe(daten: dict) -> dict:
    """Prüft (auch Teil-)Einstellungen; ValueError bei unbekannten Schlüsseln oder falschen Typen.

    Regel: Auf oberster Ebene reicht ein Teil-dict (nur die geänderten Schlüssel). Ein
    verschachteltes dict (z. B. `kanaele`, `abfahrten_quellen`, `voice_monkey_geraete`, ein Ort,
    ein Widget) muss dagegen vollständig sein, sonst ValueError."""
    if not isinstance(daten, dict):
        raise ValueError("Einstellungen müssen ein dict sein")
    for k in daten:
        if k not in _PRUEFER:
            raise ValueError(f"unbekannter Schlüssel: {k}")
    for k, w in daten.items():
        _PRUEFER[k](k, w)
    return daten


def _atomar_schreiben(pfad, daten, rechte=None):
    pfad = Path(pfad)
    pfad.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=pfad.parent, prefix=pfad.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            json.dump(daten, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())  # Stromausfall zwischen Schreiben und Umbenennen
        if rechte is not None:
            os.chmod(tmp, rechte)
        os.replace(tmp, pfad)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


class _Vorlaeufig(ValueError):
    """Lesen klappt gerade nicht (Datei kurz gesperrt): die Datei ist nicht kaputt und bleibt liegen."""


# nicht jede Plattform kennt alle Namen (MicroPython hat z. B. kein EBUSY)
_VORLAEUFIG = tuple(getattr(errno, n) for n in ("EBUSY", "EACCES", "EAGAIN", "EINTR") if hasattr(errno, n))
rueckfall_hinweis = ""  # Text für die Statusseite, solange `lade` auf STANDARD zurückgefallen ist
_log = logging.getLogger(__name__)


def _lies(pfad):
    """dict aus Datei; None, wenn sie fehlt; ValueError, wenn kaputt; _Vorlaeufig bei Lesefehler wie EBUSY.
    Kein Schlaf hier: `geheim()` liest je Anfrage, das dürfte die Ereignisschleife nicht anhalten."""
    pfad = Path(pfad)
    if not pfad.exists():
        return None
    try:
        d = json.loads(pfad.read_text(encoding="utf-8"))
    except OSError as x:
        raise (_Vorlaeufig if x.errno in _VORLAEUFIG else ValueError)(str(x))
    if not isinstance(d, dict):
        raise ValueError("kein JSON-Objekt")
    return d


# Pfade, die beim Laden nur vorläufig unlesbar waren: das nächste Speichern sichert sie zuerst als Kopie
_vorlaeufig_pfade = set()


def _lies_mit_wiederholung(pfad):
    """Wie `_lies`, aber 3 Versuche bei vorläufigem Lesefehler (nur für Start und Neuladen)."""
    for versuch in range(3):
        try:
            d = _lies(pfad)
        except _Vorlaeufig:
            if versuch == 2:
                _vorlaeufig_pfade.add(Path(pfad))
                raise
            time.sleep(0.2)
        else:
            _vorlaeufig_pfade.discard(Path(pfad))  # gelesen: eine alte Marke würde beim Speichern eine falsche Kopie anlegen
            return d


def _sichere_vor_schreiben(pfad):
    """War die Datei beim Laden nur vorläufig unlesbar, ist ihr Inhalt unbekannt: erst umbenennen, dann schreiben."""
    pfad = Path(pfad)
    if pfad in _vorlaeufig_pfade:
        if pfad.exists():
            ziel = _kaputt_ziel(pfad)
            os.replace(pfad, ziel)  # Umbenennen braucht kein Leserecht
            _log.warning("%s war beim Laden nicht lesbar, die alte Datei liegt jetzt als %s", pfad.name, ziel.name)
        _vorlaeufig_pfade.discard(pfad)  # erst nach dem Umbenennen: scheitert es, bleibt die Marke für den nächsten Versuch


def _kaputt_ziel(pfad):
    ziel = pfad.with_name(pfad.name + ".kaputt")
    n = 1
    while ziel.exists():
        n += 1
        ziel = pfad.with_name(f"{pfad.name}.kaputt{n}")
    return ziel


def _sichere_kaputt(pfad):
    pfad = Path(pfad)
    os.replace(pfad, _kaputt_ziel(pfad))


def _kopiere_kaputt(pfad):
    """Kopie `*.kaputt`, Original bleibt. Kopieren kann bei unlesbarer Datei scheitern: dann nur Hinweis."""
    pfad = Path(pfad)
    try:
        inhalt = pfad.read_bytes()
        # schon eine Kopie mit gleichem Inhalt: keine weitere (Neustart-Schleife füllt sonst die SD-Karte)
        if any(k.read_bytes() == inhalt for k in pfad.parent.glob(pfad.name + ".kaputt*") if k.is_file()):
            return
        shutil.copy2(pfad, _kaputt_ziel(pfad))
    except OSError:
        pass


def lade(pfad) -> dict:
    """Einstellungen laden, fehlende Schlüssel aus STANDARD. Kaputt -> *.kaputt, dann STANDARD.
    Jeder Rückfall steht im Protokoll und in `rueckfall_hinweis` (die Statusseite zeigt ihn)."""
    global rueckfall_hinweis
    rueckfall_hinweis = ""
    try:
        d = _lies_mit_wiederholung(pfad)
        if d is not None:
            pruefe(d)
    except _Vorlaeufig as x:  # Datei bleibt unangetastet, der nächste Start liest sie wieder
        _log.warning("Einstellungen nicht lesbar (%s), Standardwerte gelten bis zum Neustart", x)
        rueckfall_hinweis = ("Die Einstellungen waren nicht lesbar, es gelten Standardwerte. "
                             "Bitte Wandanzeige neu starten, bevor du etwas änderst.")
        d = None
    except ValueError as x:
        _log.warning("Einstellungen kaputt (%s), Datei gesichert, Standardwerte gelten", x)
        _sichere_kaputt(pfad)
        rueckfall_hinweis = ("Die Einstellungen waren kaputt, es gelten Standardwerte. "
                             "Eine Kopie der alten Datei liegt auf dem Gerät.")
        d = None
    return {**copy.deepcopy(STANDARD), **(d or {})}


def speichere(pfad, daten: dict) -> None:
    pruefe(daten)
    _sichere_vor_schreiben(pfad)
    _atomar_schreiben(pfad, daten)


def lade_geheimnisse(pfad) -> dict:
    """Fehlende Datei -> {} (Erststart). Vorhandene, aber kaputte oder unlesbare Datei ->
    Kopie `*.kaputt`, das Original bleibt liegen, dann ValueError (nie {}: sonst sähe es nach
    Erststart aus und das Passwort könnte neu gesetzt werden). Beim nächsten Start kommt derselbe Fehler."""
    try:
        d = _lies(pfad) or {}
    except ValueError:
        _kopiere_kaputt(pfad)
        raise ValueError(f"Geheimnisse-Datei kaputt oder unlesbar: {pfad}")
    return {k: v for k, v in d.items() if k in GEHEIMNISSE}


def speichere_geheimnisse(pfad, daten: dict) -> None:
    for k, v in daten.items():
        if k not in GEHEIMNISSE or not isinstance(v, str):
            raise ValueError(f"unbekanntes Geheimnis: {k}")
    _atomar_schreiben(pfad, daten, rechte=0o600)


def lade_zustand(pfad) -> dict:
    """Fehlende Datei -> {}. Kaputte Datei -> nach `*.kaputt` gesichert (wie `lade`), dann {}."""
    try:
        return _lies_mit_wiederholung(pfad) or {}
    except _Vorlaeufig as x:
        _log.warning("Zustand nicht lesbar (%s), die Datei wird vor dem nächsten Speichern gesichert", x)
        return {}
    except ValueError:
        _sichere_kaputt(pfad)
        return {}


def speichere_zustand(pfad, daten: dict) -> None:
    _sichere_vor_schreiben(pfad)
    _atomar_schreiben(pfad, daten)
