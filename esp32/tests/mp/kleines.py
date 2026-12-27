"""Gezielte Fallen: Gleichstand, Umlaut, Speichern nur bei Änderung, Einmal-Code, Ersatzbibliotheken."""
import json
from datetime import timedelta

import secrets

from drehbuch import START, Lauf
from gemeinsam import ein, fingerabdruck, norm, warte
from wandanzeige import kern, pixoo_bild
from wandanzeige.einstellungen_api import EinmalCode
from wandanzeige.modelle import Abfahrt, Ort, Verbindung, status_aus
from wandanzeige.pixoo_abfahrten import _dritte_zeile
from wandanzeige.quellen.kalender import Termin
from wandanzeige.warnungen import UeberwachteFahrt

if not getattr(secrets, "urandom", True):  # die Testumgebung hat kein os.urandom, der ESP32 schon
    import random
    secrets.urandom = lambda n: bytes(random.getrandbits(8) for _ in range(n))


def gleichstand():
    """Sechs Fahrten mit gleicher Losgehzeit: angezeigt wird die zuerst angelegte, der Rest folgt in Reihenfolge."""
    k = Lauf().kern
    ab = START + timedelta(minutes=10)
    for n in range(6):
        a = k._abschnitt_aus(Abfahrt("S%d" % n, "Musterhausen Hbf", "zug", ab, ab, status_aus(ab, ab, True, False),
                                     None, "syn-%d" % n))
        k.fahrten.append(UeberwachteFahrt("befehl:%d" % n, "befehl", Verbindung((a,)),
                                          Ort("Musterhausen Hbf", None, None, ""), ab, False, {"WARNUNG_START"}))
    w = k._warnung(START)
    return [w["plan"]["abschnitte"][0]["linie"], [t.split()[1] for t in w["danach"]]]


def umlaut():
    daten = {"ansicht": "DASHBOARD", "uhr": {"zeit": "07:00", "datum": "Montag, 1. März"},
             "frische": {"veraltet": False}, "hinweis": None, "widgets": [
                 {"art": "todos", "an": True, "daten": {"aufgaben": [{"titel": "Müll", "faellig": None}]}}]}
    anders = json.loads(json.dumps(daten))
    anders["widgets"][0]["daten"]["aufgaben"][0]["titel"] = "MUELL"
    return [pixoo_bild.normalisiere("Müll"), pixoo_bild.normalisiere("Mu\u0308ll"),
            fingerabdruck([pixoo_bild.rendere(daten, {})]) == fingerabdruck([pixoo_bild.rendere(anders, {})])]


def speichern():
    """Wie oft schreibt der Kern, wenn sich beim zweiten und dritten Takt nichts ändert?"""
    lauf = Lauf()
    zaehler = []
    ein.speichere_zustand = lambda pfad, daten: zaehler.append(1)
    r = []
    for _ in range(3):
        lauf.takt(0)
        r.append(len(zaehler))
    return r


def einmalcode():
    c, t = EinmalCode(), START
    code = c.neu(t)
    falsch = "%06d" % ((int(code) + 1) % 1000000)
    spaet = EinmalCode()
    code2 = spaet.neu(t)
    return [len(code), code.isdigit(), c.einloesen(falsch, t), c.einloesen(code, t + timedelta(minutes=9)),
            c.einloesen(code, t), spaet.einloesen(code2, t + timedelta(minutes=10)),
            len({EinmalCode().neu(t) for _ in range(8)}) > 1]


def pruefungen(liste):
    """(Name, Wert): nimmt die Einstellungsprüfung den Wert an?"""
    r = []
    for name, wert in liste:
        try:
            ein.pruefe({name: wert})
            r.append(True)
        except ValueError:
            r.append(False)
    return r


def filter_formen(liste):
    return [[kern._filter_norm(f), kern._filter_art(f), _dritte_zeile({"abfahrten": {"filter_text": f}})]
            for f in liste]


# --- nur MicroPython (die Ersatzbibliotheken) ------------------------------------------------
def texte(liste):
    import _h
    return [[_h.upper(s), _h.lower(s), _h.casefold(s)] for s in liste]


def dumps_sortiert():
    import _h
    a = {"b": {"z": 1, "a": [2, {"y": 1, "x": None}]}, "a": "ä"}
    b = {"a": "ä", "b": {"a": [2, {"x": None, "y": 1}], "z": 1}}
    return [_h.dumps(a, sort_keys=True), _h.dumps(b, sort_keys=True)]


def fehlende_str_methoden(namen):
    return [n for n in namen if not hasattr("", n)]


def herkunft(module):
    """Jedes Modul laden und seinen Ort melden."""
    import sys
    r = {}
    for name in module:
        __import__(name)
        r[name] = getattr(sys.modules[name], "__file__", None)
    return r


def zeitstempel():
    """Ganze Sekunden müssen ganze Zahlen bleiben: als 32-Bit-Kommazahl wäre der Zeitstempel 128 s ungenau."""
    from datetime import datetime, timezone
    a = datetime(2027, 3, 1, 7, 0, 1, tzinfo=timezone.utc)
    s, d = a.timestamp(), (a - START).total_seconds()
    return [s, type(s) is int, d, type(d) is int, (a.replace(microsecond=500000) - a).total_seconds()]


# --- Nachbesserung: Einstellungen speichern, Reihenfolge, fehlende Werte -----------------------
def einstellungen_speichern():
    lauf = Lauf()
    lauf.takt(0)
    r = []
    for teil in ({"fussweg_min": 9}, {"feiertage_bayern": False}, {"mariae_himmelfahrt": True}, {"feste_fahrten": []}):
        neu = warte(lauf.kern.speichere_einstellungen(teil))
        r.append([norm(neu), norm(lauf.kern.anzeige_daten(lauf.jetzt))])
    return r


def reihenfolge():
    """Gleiche Termine aus sieben Kalendern und sieben Hinweise: die Reihenfolge ist die des Anlegens."""
    lauf = Lauf()
    lauf.takt(0)
    k, namen = lauf.kern, ["Zora", "Anna", "Müll", "b", "Kurs", "Xaver", "Dora"]
    b = lauf.jetzt + timedelta(hours=1)
    k.einstellungen["kalender"] = [{"name": n, "farbe": "#00000%d" % i} for i, n in enumerate(namen)]
    k.einstellungen["widgets"] = [{"art": "kalender", "an": True, "groesse": "gross"}]
    k.kal = {n: ([Termin(n, "Termin", b, b + timedelta(hours=1), False)], lauf.jetzt) for n in namen}
    for n in namen:
        k._temp(n, "Hinweis " + n, lauf.jetzt)
    d = k.anzeige_daten(lauf.jetzt)
    w = [w for w in d["widgets"] if w["art"] == "kalender"][0]
    return [[t["farbe"] for t in w["daten"]["termine"]], k._hinweise(lauf.jetzt)]


def ohne_prognose():
    """Vergleiche mit und ohne Echtzeit-Wert."""
    a = START
    mit = Abfahrt("S9", "Musterhausen", "zug", a, a, status_aus(a, a, True, False), None, "syn")
    ohne = Abfahrt("S9", "Musterhausen", "zug", a, None, status_aus(a, None, False, False), None, "syn")
    # nur `ist` verschieden, damit der Vergleich bis dorthin kommt
    leer = Abfahrt("S9", "Musterhausen", "zug", a, None, mit.status, None, "syn")
    s, z = timedelta(minutes=1), a.timetz()
    return [mit == ohne, mit == leer, leer == mit, leer == leer, mit != leer, a == None, None == a, a != None,
            s == None, None == s, z == None, None == z, s == s, a == a]


def favorit_gross_klein():
    lauf = Lauf()
    lauf.takt(0)
    k = lauf.kern
    for name, ziel in (("Büro", "A"), ("Sport", "B"), ("büro", "C")):
        k.route = kern.Route(Ort(ziel, None, None, "syn_" + ziel), None, False, False, None, None, START)
        assert k.speichere_favorit(name, START)
    return {n: v["name"] for n, v in k.einstellungen["favoriten"].items()}


def datum_mit_zeit():
    from datetime import date
    r = []
    for s in ("2027-03-01", "2027-03-01T07:00", "2027-03-01 07:00", "2027-03-01x"):
        try:
            r.append(date.fromisoformat(s).isoformat())
        except ValueError:
            r.append(None)
    return r


def pfad_als_schluessel():
    from pathlib import Path
    return len({Path("/x/a"), Path("/x/a"), Path("/x/b")})


def emoji(texte):
    """JSON-Texte, gelesen wie eine Antwort aus dem Netz; je Zeichen seine Nummer, damit kein Weg sie verfälscht."""
    from geraet import netz
    return [[[ord(z) for z in w] for w in (d["titel"], d["liste"][0])] + [pixoo_bild.normalisiere(d["titel"])]
            for d in (netz._lies_json(t.encode()) for t in texte)]


def passwort():
    import unicodedata
    return [ord(z) for z in unicodedata.normalize("NFC", "a\ude00b")]


def protokoll():
    """log.exception nennt den Fehlertyp, nie den Fehlertext."""
    import logging
    from wandanzeige import bruecke
    zeilen = []

    class Sammler(logging.Handler):
        def emit(self, record):
            zeilen.append(record.message)

    class Ws:
        async def send_json(self, x):
            pass

    async def verarbeite(befehl):
        raise KeyError("GEHEIM")

    logging.getLogger().addHandler(Sammler())
    warte(bruecke._beantworte(Ws(), '{"typ": "befehl", "id": "1", "intent": "Syn"}', verarbeite))
    return zeilen


def zeit_ab(anfang):
    """Die Firmware zählt ab 2000, die Testumgebung ab 1970: Zeitstempel bleiben Unix-Zeit."""
    import datetime as d
    echt = d._t
    versatz = d._versatz(anfang)

    class Uhr:
        time = staticmethod(lambda: echt.time() - versatz)
        gmtime = staticmethod(lambda t=None: echt.gmtime() if t is None else echt.gmtime(t + versatz))
        localtime = gmtime

    d._t, d._VERSATZ = Uhr, versatz
    a = d.datetime(2027, 3, 1, 7, 0, 1, tzinfo=d.timezone.utc)
    return [versatz, a.timestamp(), d.datetime.fromtimestamp(1803884401, d.timezone.utc).isoformat(),
            d.date.fromtimestamp(1803884401).isoformat(), abs(d.datetime.now(d.timezone.utc).timestamp() - echt.time()) < 5]


def adressen(liste):
    from urllib.parse import urlsplit
    aus = []
    for url in liste:
        t = urlsplit(url)
        try:
            aus.append([t.scheme, t.netloc, t.hostname, t.port, t.path, t.query, t.fragment])
        except ValueError:
            aus.append("Fehler")
    return aus


def netz_hilfen(liste):
    """Zerlegte Adressen und Kopfzeilen aus geraet/netz.py, ohne Verbindung."""
    from geraet import netz
    aus = []
    for url, params in liste:
        try:
            ziel, pfad = netz._zerlege(url, "http", params)
            aus.append([list(ziel), pfad, netz._kopf("GET", ziel, pfad, [("Accept", "*/*")], {"Title": "Zug für S9"}).decode()])
        except netz.ClientError as e:
            aus.append(str(e))
    k = netz._Kopfzeilen()
    k["content-length"] = "5"
    return aus + [k.get("Content-Length"), k.get("X"), k.get("X", "y")]


def zeit_grenzen():
    from datetime import datetime
    aus = []
    for zeit, schritt in ((datetime(9999, 12, 31, 23, 59, 58), 1), (datetime(9999, 12, 31, 23, 59, 59), 1),
                          (datetime(1, 1, 1, 0, 0, 1), -1), (datetime(1, 1, 1), -1)):
        try:
            aus.append((zeit + timedelta(seconds=schritt)).isoformat())
        except (ValueError, ArithmeticError):  # CPython: OverflowError
            aus.append("Fehler")
    return aus


def qr_codes(liste):
    from geraet import qr
    return [["".join("#" if x else "." for x in reihe) for reihe in qr.matrix(t)] + [qr.svg(t)] for t in liste]


def passwort_hashes(liste, runden):
    from geraet import netz, passwort as p
    p.RUNDEN = runden
    return [p.rechne(netz._lies_json(t.encode()), bytes(range(16))).hex() for t in liste]  # wie eine Anfrage der Seite


def druckbar_und_heimnetz(texte, ips):
    import _h
    from geraet import netz
    from wandanzeige.einstellungen_api import ist_heimnetz
    return [[_h.isprintable(netz._ein_zeichen(t)) for t in texte], [ist_heimnetz(ip) for ip in ips]]
