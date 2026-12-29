"""pytest-Plugin: die Tests vom Pi laufen gegen die Übersetzung statt gegen code/pi/wandanzeige (in CPython).

Aus code/pi: python -m pytest -p chip_fassung …, Aufruf siehe test_pi_suite.py. Zeit, Zeitzonen und Dateien sind hier die von
CPython; ob MicroPython damit gleich rechnet, prüfen test_vergleich.py, test_tag.py und der Emulator.
"""
import dataclasses
import sys
import time
from pathlib import Path

import aiohttp
import pytest

import uebersetze

_uebersetze = uebersetze.uebersetze


def _mit_aufzaehlung(ziel):
    """Nur die Tests zählen Status und Ansicht auf; das Programm tut es nie, darum kann es der Ersatz nicht."""
    _uebersetze(ziel)
    (Path(ziel) / "enum.py").write_text(
        "class M(type):\n    def __iter__(k):\n        return iter([v for v in vars(k).values() if isinstance(v, k)])\n"
        "    @property\n    def __members__(k):\n        return {v.name: v for v in k}\n\n\nclass Enum(metaclass=M):\n    pass\n",
        encoding="utf-8")


uebersetze.uebersetze = _mit_aufzaehlung
import uebersetzt  # noqa: E402
import test_webserver_pi as seite  # noqa: E402 (deren Webserver-Attrappe brauchen auch drei Tests des Kerns)

KEIN_IPV6 = "enthält IPv6, das der Chip ablehnt: test_webserver_pi.test_heimnetz"
KEINE_KETTE = "MicroPython kennt keine verketteten Fehler, es gibt keinen Vorgänger mit der Adresse"
AUSNAHMEN = {  # Test -> Grund, warum er für den Chip nicht gilt; test_pi_suite.py verlangt, dass es jeden davon gibt
    "test_pixoo_ip_nur_aus_dem_heimnetz[::ffff:8.8.8.8]": KEIN_IPV6,
    "test_pixoo_ip_heimnetz_und_leer_erlaubt[fd00::1]": KEIN_IPV6,
    "test_pixoo_ip_heimnetz_und_leer_erlaubt[fe80::1]": KEIN_IPV6,
    "test_marke_bleibt_wenn_das_umbenennen_scheitert": "schreibt anders: test_start.test_abbruch_nach_jedem_schreibschritt",
    "test_hole_ics_bricht_bei_zu_viel_Inhalt_ab_ohne_den_Rest_zu_laden": "Grenze steht in geraet/kalender.py: test_kalender.py",
    "test_hole_ics_bricht_bei_grosser_content_length_sofort_ab": "Grenze steht in geraet/kalender.py: test_kalender.py",
    "test_haengende_dienste_halten_den_takt_nie_lange_auf[im_takt]": "am Chip läuft der Kalender nebenher (main.starte): Fall [nebenher]",
    **{f"test_fehler_ohne_ursache_im_protokoll[fall{n}]": KEINE_KETTE for n in range(2, 7)},
}

for _n in [n for n in sys.modules if uebersetzt._gehoert_uns(n)]:
    del sys.modules[_n]
sys.modules.update({n: m for n, m in uebersetzt._eigene.items() if n != "wandanzeige.__main__"})
_kern = sys.modules["wandanzeige.kern"]
assert "_h" in vars(_kern)  # wirklich die Übersetzung
uebersetzt._eigene["geraet.passwort"].RUNDEN = 20

# Die Attrappen der Tests werfen Fehler von aiohttp; am Chip kommen sie aus geraet/netz.py (test_netz.py)
_aus = sys.modules["wandanzeige.ausgaenge"]
_aus._NETZFEHLER = tuple(aiohttp.ClientError if f is _kern.aiohttp.ClientError else f for f in _aus._NETZFEHLER)
_kern.aiohttp.ClientError = aiohttp.ClientError


class _Frist(float):  # am Chip eine Zahl; die Attrappen lesen .total
    def __new__(cls, total):
        return super().__new__(cls, total)

    total = property(float)


_kern.aiohttp.ClientTimeout = _Frist
for _name in ("asdict", "replace"):
    def _weiche(o, *a, _echt=getattr(dataclasses, _name), _chip=getattr(_kern.dataclasses, _name), **k):
        return (_chip if hasattr(o, "_felder") else _echt)(o, *a, **k)
    setattr(dataclasses, _name, _weiche)


def _monotonic():
    """Der Übersetzer lenkt time.monotonic auf _h um; die Tests tauschen die Uhr im rufenden Modul aus."""
    g = sys._getframe(1).f_globals
    uhr = g.get("time_") or g.get("time")
    return uhr.monotonic() if hasattr(uhr, "monotonic") else time.monotonic()


_kern._h.monotonic = _monotonic


def pytest_itemcollected(item):
    if item.module.__name__ == "test_kern" and item.module.TestServer is not seite.Server:
        seite._anpassen(item.module, "127.0.0.1")
    if item.name in AUSNAHMEN:
        item.add_marker(pytest.mark.skip(reason="gilt nicht: " + AUSNAHMEN[item.name]))
