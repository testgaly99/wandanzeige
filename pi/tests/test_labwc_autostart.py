"""Test des Drehungs-Blocks in labwc-autostart. Nur der Block zwischen den Markern läuft (nie die Kiosk-Schleife), mit Stub-wlr-randr."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

DATEI = Path(__file__).resolve().parents[2] / "einrichtung" / "labwc-autostart"
STUB = '#!/bin/sh\nif [ "$#" -eq 0 ]; then printf \'%s\\n\' "$STUB_LISTE"; else echo "$@" >> "$STUB_LOG"; fi\n'
LISTE_DSI2 = 'HDMI-A-1 "X"\n  Enabled: yes\n  Modes:\n    1920x1080 px\nDSI-2 "Touch"\n  Enabled: yes\n'
LISTE_VM = 'Virtual-1 "QEMU"\n  Enabled: yes\n  Modes:\n    1024x768 px\n'


def _shell():
    for pfad in (shutil.which("sh"), r"C:\Program Files\Git\usr\bin\sh.exe", shutil.which("bash")):
        if pfad and Path(pfad).exists():
            return pfad
    pytest.skip("keine POSIX-Shell gefunden (läuft auf dem Pi und im arm64-Lauf)")


def _block():
    zeilen = DATEI.read_text(encoding="utf-8").splitlines()
    assert "# DREHUNG-ANFANG" in zeilen and "# DREHUNG-ENDE" in zeilen, "Marker fehlen"
    return "\n".join(zeilen[zeilen.index("# DREHUNG-ANFANG"):zeilen.index("# DREHUNG-ENDE")])


def _lauf(tmp_path, liste=None, stub=True, **env):
    if stub:
        (tmp_path / "wlr-randr").write_bytes(STUB.encode())
        (tmp_path / "wlr-randr").chmod(0o755)
    log = tmp_path / "aufrufe.txt"
    shell = _shell()
    umgebung = {**os.environ, "STUB_LISTE": liste or "", "STUB_LOG": str(log), **env}
    # Ordner der Shell vor den PATH: sonst nimmt das Skript aus PowerShell heraus Windows' timeout.exe statt GNU timeout.
    pfad = [str(tmp_path)] if stub else []
    umgebung["PATH"] = os.pathsep.join(pfad + [str(Path(shell).parent), os.environ["PATH"]])
    erg = subprocess.run([shell, "-c", _block()], env=umgebung, capture_output=True, timeout=60)
    aufrufe = log.read_text().splitlines() if log.exists() else []
    return erg, aufrufe


@pytest.mark.parametrize("liste, erwartet", [
    (LISTE_DSI2, "--output DSI-2 --transform 90"),
    ("", "--output DSI-1 --transform 90"),
    (LISTE_VM, "--output Virtual-1 --transform 90"),
])
def test_ausgang_nach_r9(tmp_path, liste, erwartet):
    erg, aufrufe = _lauf(tmp_path, liste)
    assert erg.returncode == 0 and aufrufe[-1].strip() == erwartet


def test_drehung_ueberschreibbar(tmp_path):
    _, aufrufe = _lauf(tmp_path, LISTE_DSI2, DREHUNG="270")
    assert aufrufe[-1].strip() == "--output DSI-2 --transform 270"


def test_ohne_wlr_randr_exit_0(tmp_path):
    erg, aufrufe = _lauf(tmp_path, stub=False)
    assert erg.returncode == 0 and aufrufe == []  # A1.16-R3: Chromium-Start nie verhindern


def test_struktur_der_datei():
    text = DATEI.read_text(encoding="utf-8")
    zeilen = text.splitlines()
    assert zeilen.index("# DREHUNG-ENDE") < next(i for i, z in enumerate(zeilen) if z.startswith("("))
    assert "set -e" not in text
    assert subprocess.run([_shell(), "-n", str(DATEI)], capture_output=True).returncode == 0
