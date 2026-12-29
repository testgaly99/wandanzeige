"""Läuft unverändert in CPython (gegen code/pi) und in MicroPython (gegen die Übersetzung)."""
import binascii
import hashlib
from datetime import date, datetime

from wandanzeige import einstellungen as ein
from wandanzeige import kern

# was hier ersetzt wird; test_start.py braucht in CPython wieder das Echte
ECHT = [(m, n, getattr(m, n)) for m, n in ((ein, "lade_zustand"), (ein, "speichere_zustand"), (ein, "speichere"), (kern, "asyncio"))]
# kein Plattenzugriff: beide Fassungen starten ohne Zustand und schreiben nichts
ein.lade_zustand = lambda pfad: {}
ein.speichere_zustand = lambda pfad, daten: None
ein.speichere = lambda pfad, daten: ein.pruefe(daten)


def warte(c):
    """Treibt eine Koroutine ohne Ereignisschleife: in den Vergleichen wartet nichts wirklich."""
    try:
        while True:
            c.send(None)
    except StopIteration as e:
        return e.value


class _Sofort:
    """asyncio für den Kern: ohne Ereignisschleife läuft die Sende-Aufgabe des Pixoo sofort zu Ende."""
    Lock = kern.asyncio.Lock  # frei braucht sie keine Ereignisschleife

    @staticmethod
    def create_task(c):
        warte(c)

    @staticmethod
    async def sleep(s):
        pass


kern.asyncio = _Sofort


def norm(x):
    """Objekte beider Fassungen in vergleichbare JSON-Werte."""
    if x is None or isinstance(x, (bool, int, float, str)):
        return x
    if isinstance(x, dict):
        return {k: norm(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [norm(v) for v in x]
    if isinstance(x, (date, datetime)):
        return x.isoformat()
    felder = getattr(x, "_felder", None) or getattr(x, "__dataclass_fields__", None)
    if felder:
        return {f: norm(getattr(x, f)) for f in felder}
    return x.name  # Aufzählung


def fingerabdruck(bilder):
    h = hashlib.sha256()
    for b in bilder or []:
        h.update(b)
    return binascii.hexlify(h.digest()).decode()


def neuer_kern(klasse, start, quellen, ausgaenge, pixoo, **aenderungen):
    from wandanzeige import demo
    e = {}
    e.update(ein.STANDARD)
    e.update(demo.demo_einstellungen(start))
    e.update(aenderungen)
    ein.pruefe(e)
    url = lambda: "http://192.168.1.2/einstellungen"
    return klasse(e, dict(demo.DEMO_GEHEIMNISSE), "/x/zustand.json", quellen, ausgaenge, True,
                  sitzung=object(), pixoo=pixoo, einstellungen_url=url)
