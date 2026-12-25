"""Probelauf (TROCKEN=1) von einrichten.sh: Schalter ANZEIGE=pixoo|kiosk. Es wird nichts verändert."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SKRIPT = Path(__file__).resolve().parents[2] / "einrichtung" / "einrichten.sh"
POLICY = (
    " 500 http://archive.raspberrypi.com/debian trixie/main arm64 Packages\n"
    "     release o=Raspberry Pi Foundation,a=trixie,n=trixie,l=Raspberry Pi Foundation,c=main,b=arm64\n"
)


def _shell():
    # bash neben sh zuerst: aus PowerShell findet which("bash") sonst die WSL-bash in System32.
    sh = shutil.which("sh")
    for pfad in (sh and shutil.which("bash", path=str(Path(sh).parent)),
                 r"C:\Program Files\Git\usr\bin\bash.exe", shutil.which("bash")):
        if pfad and Path(pfad).exists():
            return pfad
    pytest.skip("keine bash gefunden (läuft auf dem Pi und im arm64-Lauf)")


def _lauf(tmp_path, **env):
    shell = _shell()
    policy = tmp_path / "policy.txt"
    policy.write_bytes(POLICY.encode())
    umgebung = {**os.environ, "TROCKEN": "1", "HOME": str(tmp_path), "APT_CACHE_POLICY_DATEI": str(policy)}
    umgebung.pop("ANZEIGE", None)
    umgebung.update(env)
    # Ordner der Shell vor den PATH, damit aus PowerShell heraus die Unix-Werkzeuge gefunden werden.
    umgebung["PATH"] = os.pathsep.join([str(Path(shell).parent), os.environ["PATH"]])
    return subprocess.run([shell, str(SKRIPT)], env=umgebung, capture_output=True, timeout=60)


def test_pixoo_installiert_keinen_kiosk(tmp_path):
    erg = _lauf(tmp_path, ANZEIGE="pixoo")
    aus = erg.stdout.decode()
    assert erg.returncode == 0 and "python3-aiohttp" in aus and "unattended-upgrades" in aus
    for verboten in ("chromium", "wlr-randr", "labwc", "do_blanking", "backlight", "usermod"):
        assert verboten not in aus, verboten
    assert aus.count("uebersprungen (ANZEIGE=pixoo)") == 3
    assert " git " in next(z for z in aus.splitlines() if "apt-get install" in z)


def test_standard_ist_pixoo(tmp_path):
    assert "uebersprungen (ANZEIGE=pixoo)" in _lauf(tmp_path).stdout.decode()


def test_kiosk_wie_bisher(tmp_path):
    erg = _lauf(tmp_path, ANZEIGE="kiosk")
    aus = erg.stdout.decode()
    assert erg.returncode == 0 and "uebersprungen" not in aus
    assert "chromium" in aus and "labwc/autostart" in aus and "99-wandanzeige-backlight.rules" in aus


def test_unbekannte_anzeige_bricht_vor_aenderung_ab(tmp_path):
    erg = _lauf(tmp_path, ANZEIGE="tv")
    assert erg.returncode == 1 and b"FEHLER" in erg.stdout and b"apt-get" not in erg.stdout
    assert b"ANZEIGE muss pixoo oder kiosk sein" in erg.stdout
