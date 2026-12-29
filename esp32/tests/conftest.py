"""Gemeinsames: einmal übersetzen und dieselben Hilfsmodule (tests/mp) in CPython und MicroPython laufen lassen."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
NODE_PAKET = TESTS / "node_modules" / "@micropython" / "micropython-webassembly-pyscript"
OHNE_FENSTER = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


@pytest.fixture(scope="session")
def gebaut(tmp_path_factory):
    import uebersetze
    ziel = tmp_path_factory.mktemp("build")
    uebersetze.uebersetze(ziel)
    return ziel


@pytest.fixture
def mpy(gebaut, tmp_path):
    """mpy("modul", "funktion", *args): ruft tests/mp/modul.py in MicroPython auf, Ergebnis über JSON."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node fehlt: MicroPython-Vergleich nicht möglich")
    if not NODE_PAKET.is_dir():
        pytest.skip("MicroPython-Paket fehlt: in code/esp32/tests `npm install --ignore-scripts` ausführen")

    def lauf(modul, funktion, *args, frist=170):  # ohne Last unter 60 s; Reserve für einen ausgelasteten Rechner
        ein, aus = tmp_path / "ein.json", tmp_path / "aus.json"
        ein.write_text(json.dumps([modul, funktion, args]), encoding="utf-8", newline="\n")
        aus.unlink(missing_ok=True)
        p = subprocess.run([node, str(TESTS / "lauf.mjs"), str(gebaut), str(TESTS / "mp"), str(ein), str(aus)],
                           capture_output=True, encoding="utf-8", errors="replace", timeout=frist,
                           creationflags=OHNE_FENSTER)
        assert p.returncode == 0 and aus.exists(), f"MicroPython:\n{p.stdout[-3000:]}\n{p.stderr[-3000:]}"
        return json.loads(aus.read_text(encoding="utf-8"))

    return lauf
