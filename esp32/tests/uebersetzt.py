"""Die Übersetzung von wandanzeige in CPython, damit die Tests vom Pi gegen sie laufen.

Aus ersatz/ kommt nur, worauf es bei der Einstellungsseite ankommt (Webserver, HMAC, Adressen …); Zeit und Dateien sind die
von CPython, das Paar Übersetzung und MicroPython prüfen test_vergleich.py und der Emulator.
"""
import contextlib
import importlib
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import uebersetze
import wandanzeige.__main__  # noqa: F401 (lädt vorher alles, was CPython selbst braucht, aus der echten Bibliothek)

PI = Path(__file__).resolve().parents[2] / "pi" / "tests"
ERSATZ = ("_h", "aiohttp", "yarl", "qrcode", "hmac", "unicodedata", "ipaddress", "secrets", "dataclasses", "enum")
_eigene = {}  # Name -> übersetztes Modul


def _gehoert_uns(name):
    return name.split(".")[0] in ("wandanzeige", "geraet")


@contextlib.contextmanager
def an_stelle_von_pi():
    """Solange gilt `wandanzeige` (auch für Importe in Funktionen) als die Übersetzung."""
    vorher = {n: m for n, m in sys.modules.items() if _gehoert_uns(n)}
    for n in vorher:
        del sys.modules[n]
    sys.modules.update(_eigene)
    try:
        yield
    finally:
        for n in [n for n in sys.modules if _gehoert_uns(n)]:
            _eigene[n] = sys.modules.pop(n)
        sys.modules.update(vorher)


def _lade():
    with tempfile.TemporaryDirectory() as ordner, an_stelle_von_pi():
        uebersetze.uebersetze(Path(ordner) / "build")
        nur = Path(ordner) / "nur"
        nur.mkdir()
        for name in ("wandanzeige", "geraet"):
            shutil.move(Path(ordner) / "build" / name, nur / name)
        for name in ERSATZ:
            shutil.move(Path(ordner) / "build" / (name + ".py"), nur)
        echt = {n: sys.modules.pop(n) for n in list(sys.modules) if n.split(".")[0] in ERSATZ}
        sys.path.insert(0, str(nur))
        importlib.invalidate_caches()
        try:
            for p in sorted((nur / "wandanzeige").rglob("*.py")) + sorted((nur / "geraet").glob("*.py")):
                name = p.relative_to(nur).with_suffix("").as_posix().replace("/", ".").removesuffix(".__init__")
                importlib.import_module(name)
        finally:
            sys.path.remove(str(nur))
            for n in [n for n in sys.modules if n.split(".")[0] in ERSATZ]:
                del sys.modules[n]
            sys.modules.update(echt)


_lade()
webserver = _eigene["geraet.webserver"]
_eigene["wandanzeige.__main__"] = SimpleNamespace(starte=None)  # gibt es am Chip nicht, test_server.py importiert es


def _lade_datei(name):
    spec = importlib.util.spec_from_file_location("chip_" + name, PI / (name + ".py"))
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def lade_test(name):
    """Eine Testdatei vom Pi, deren `wandanzeige` die Übersetzung ist; alles Übrige (auch der HTTP-Client) bleibt echt."""
    with an_stelle_von_pi():
        unseres = sys.modules.get("conftest")
        sys.modules["conftest"] = _lade_datei("conftest")
        try:
            return _lade_datei(name)
        finally:
            sys.modules["conftest"] = unseres
