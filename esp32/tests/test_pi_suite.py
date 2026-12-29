"""Alle Tests der Fachlogik vom Pi, auch die Tagessimulation, gegen die Übersetzung für den ESP32 (Plugin chip_fassung.py)."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import uebersetzt
from conftest import OHNE_FENSTER

# Nicht hier, mit Grund. Jede neue Testdatei vom Pi läuft von selbst mit.
ANDERSWO = {
    "test_server": "test_webserver_pi.py", "test_einstellungen_api": "test_webserver_pi.py",
    "test_start": "__main__ gibt es am Chip nicht: test_start.py", "test_sicherung": "Sicherung per Knopf: test_sicherung.py",
    "test_einrichten": "Betriebssystem des Pi", "test_labwc_autostart": "Betriebssystem des Pi",
    "test_e2e_lokal": "Programmstart vom Pi: emulator/test_kette.py",
    "test_anzeige_browser": "braucht Chromium: test_seite_browser.py", "test_einstellungen_browser": "braucht Chromium: test_seite_browser.py",
}
DATEIEN = sorted(p.stem for p in uebersetzt.PI.glob("test_*.py"))
AUSNAHMEN_ZAHL = 12


def test_jede_testdatei_vom_pi_ist_zugeordnet():
    assert set(ANDERSWO) <= set(DATEIEN) and len(DATEIEN) - len(ANDERSWO) >= 21


@pytest.mark.parametrize("nur_tag", [False, True], ids=["fachlogik", "tagessimulation"])
def test_pi_suite(nur_tag):
    dateien = [n for n in DATEIEN if n not in ANDERSWO and (n == "test_tagessimulation") == nur_tag]
    hier = Path(__file__).resolve().parent
    pfade = os.pathsep.join(map(str, (hier.parents[1] / "pi", hier.parent, hier, hier / "mp")))
    p = subprocess.run([sys.executable, "-m", "pytest", "-p", "chip_fassung", "-p", "no:cacheprovider", "-q",
                        *(f"tests/{n}.py" for n in dateien)], cwd=hier.parents[1] / "pi", capture_output=True, encoding="utf-8",
                       errors="replace", timeout=1500, env={**os.environ, "PYTHONPATH": pfade, "PYTHONIOENCODING": "utf-8"},
                       creationflags=OHNE_FENSTER)
    ende = p.stdout.strip().split("\n")[-1]
    assert p.returncode == 0, p.stdout[-6000:] + p.stderr[-2000:]
    bestanden, ausgelassen = (int((re.search(rf"(\d+) {w}", ende) or [0, 0])[1]) for w in ("passed", "skipped"))
    assert (bestanden >= 30, ausgelassen) == (True, 0) if nur_tag else (bestanden > 950, ausgelassen) == (True, AUSNAHMEN_ZAHL), ende
    print(ende)
