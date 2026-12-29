import asyncio
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

from wandanzeige import einstellungen as ein
from wandanzeige.modelle import BERLIN
from wandanzeige.sicherung import (DATEI, sichere, sichere_aus_datenordner,
                                   sicherungsdaten, stelle_wieder_her)

EINRICHTUNG = Path(__file__).resolve().parents[2] / "einrichtung"
GEHEIM = "test-token-123"


@pytest.fixture(autouse=True)
def _windows_sperrt_kurz(monkeypatch):
    """Unter Windows hält zeitweise ein anderes Programm (Virenscanner) Gits neue Dateien fest: nur diesen Fehler wiederholen."""
    echt = subprocess.run

    def run(*a, **k):
        for versuch in range(10):
            try:
                r = echt(*a, **k)
            except subprocess.CalledProcessError as x:
                if versuch == 9 or "Permission denied" not in str(x.stderr):
                    raise
            else:
                if versuch == 9 or "Permission denied" not in str(r.stderr):
                    return r
            time.sleep(0.1)
    if sys.platform == "win32":
        monkeypatch.setattr(subprocess, "run", run)


def jetzt(h=3, m=15):
    return datetime(2027, 3, 28, h, m, tzinfo=BERLIN)


def git(cwd, *args):
    r = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "user.name=t",
                        "-c", "user.email=t@example.invalid", *args],
                       cwd=cwd, capture_output=True, text=True, check=True)
    return r.stdout.strip()


def repos(tmp_path):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    klon = tmp_path / "klon"
    subprocess.run(["git", "clone", "-q", str(origin), str(klon)], check=True, capture_output=True)
    return origin, klon


def datenordner(tmp_path, **extra):
    d = tmp_path / "daten"
    d.mkdir(exist_ok=True)
    ein.speichere(d / "einstellungen.json", dict(ein.STANDARD, fussweg_min=8, **extra))
    ein.speichere_zustand(d / "zustand.json", {"urlaub_bis": "2027-04-01", "geweckt_am": "2027-03-27"})
    ein.speichere_geheimnisse(d / "geheimnisse.json", {"todoist_token": GEHEIM, "ntfy_thema": "test-thema-456"})
    return d


def anzahl(repo):
    return int(git(repo, "rev-list", "--count", "HEAD"))


def test_sicherung_enthaelt_keine_geheimnisse():
    e = dict(ein.STANDARD, todoist_token=GEHEIM, verschachtelt={"ntfy_thema": GEHEIM, "ok": 1})
    z = {"pi_schluessel": GEHEIM, "urlaub_bis": "2027-04-01", "liste": [{"passwort_hash": GEHEIM, "x": 2}]}
    d = sicherungsdaten(e, z)
    text = json.dumps(d)
    assert GEHEIM not in text
    assert d["zustand"]["urlaub_bis"] == "2027-04-01" and d["zustand"]["liste"] == [{"x": 2}]
    assert d["einstellungen"]["fussweg_min"] == 5


def test_keine_aenderung_kein_commit(tmp_path):
    origin, klon = repos(tmp_path)
    daten = sicherungsdaten(dict(ein.STANDARD), {})
    assert asyncio.run(sichere(klon, daten, jetzt())) is True
    assert anzahl(klon) == 1
    assert asyncio.run(sichere(klon, daten, jetzt(4))) is True
    assert anzahl(klon) == 1 and anzahl(origin) == 1
    daten2 = sicherungsdaten(dict(ein.STANDARD, fussweg_min=9), {})
    assert asyncio.run(sichere(klon, daten2, jetzt(5))) is True
    assert anzahl(klon) == 2 and anzahl(origin) == 2


def test_push_fehler_gibt_false_ohne_ausnahme(tmp_path):
    _, klon = repos(tmp_path)
    git(klon, "remote", "set-url", "origin", str(tmp_path / "gibt-es-nicht.git"))
    daten = sicherungsdaten(dict(ein.STANDARD), {})
    assert asyncio.run(sichere(klon, daten, jetzt())) is False
    assert anzahl(klon) == 1  # lokal gesichert, Push beim nächsten Lauf


def test_nachgeholter_push(tmp_path):
    origin, klon = repos(tmp_path)
    echt = git(klon, "remote", "get-url", "origin")
    git(klon, "remote", "set-url", "origin", str(tmp_path / "weg.git"))
    daten = sicherungsdaten(dict(ein.STANDARD), {})
    assert asyncio.run(sichere(klon, daten, jetzt())) is False
    git(klon, "remote", "set-url", "origin", echt)
    assert asyncio.run(sichere(klon, daten, jetzt(4))) is True  # keine Änderung, aber Push wird nachgeholt
    assert anzahl(origin) == 1


def test_ohne_origin_nur_lokal(tmp_path):
    klon = tmp_path / "k"
    klon.mkdir()
    git(klon, "init", "-q")
    assert asyncio.run(sichere(klon, sicherungsdaten(dict(ein.STANDARD), {}), jetzt())) is True
    assert anzahl(klon) == 1


def test_geheimnisdatei_landet_nie_in_der_sicherung(tmp_path):
    origin, klon = repos(tmp_path)
    d = datenordner(tmp_path)
    # Schlimmster Fall: die Geheimnis-Datei liegt sogar im Klon.
    (klon / "geheimnisse.json").write_bytes((d / "geheimnisse.json").read_bytes())
    assert asyncio.run(sichere_aus_datenordner(d, klon, jetzt())) is True
    frisch = tmp_path / "frisch"
    subprocess.run(["git", "clone", "-q", str(origin), str(frisch)], check=True, capture_output=True)
    assert git(frisch, "ls-files").split() == [DATEI]
    alle = git(frisch, "log", "-p", "--all")
    assert GEHEIM not in alle and "test-thema-456" not in alle
    assert not (frisch / "geheimnisse.json").exists()


def test_statusdatei_ok_und_fehler(tmp_path):
    origin, klon = repos(tmp_path)
    d = datenordner(tmp_path)
    st = d / "sicherung_status.json"
    assert asyncio.run(sichere_aus_datenordner(d, klon, jetzt())) is True
    # 03:15 Berlin am 2027-03-28 (Sommerzeit ab 02:00) = 01:15 UTC
    assert json.loads(st.read_text(encoding="utf-8")) == {"letzte": "2027-03-28T01:15:00+00:00", "ok": True}
    git(klon, "remote", "set-url", "origin", str(tmp_path / "weg.git"))
    ein.speichere(d / "einstellungen.json", dict(ein.STANDARD, fussweg_min=9))
    assert asyncio.run(sichere_aus_datenordner(d, klon, jetzt(4))) is False
    assert json.loads(st.read_text(encoding="utf-8")) == {"letzte": "2027-03-28T02:15:00+00:00", "ok": False}
    assert not list(d.glob("*.tmp"))
    # Statusdatei liegt im Datenordner, nie im Sicherungs-Repo
    assert git(klon, "ls-files").split() == [DATEI]
    assert "sicherung_status" not in git(klon, "log", "-p", "--all")


def test_wiederherstellung_am_pc(tmp_path):
    origin, klon = repos(tmp_path)
    d = datenordner(tmp_path)
    assert asyncio.run(sichere_aus_datenordner(d, klon, jetzt())) is True
    frisch = tmp_path / "frisch"
    subprocess.run(["git", "clone", "-q", str(origin), str(frisch)], check=True, capture_output=True)
    neu = tmp_path / "neuer-pi"
    stelle_wieder_her(frisch, neu)
    assert ein.lade(neu / "einstellungen.json") == ein.lade(d / "einstellungen.json")
    assert ein.lade_zustand(neu / "zustand.json") == ein.lade_zustand(d / "zustand.json")
    assert not (neu / "geheimnisse.json").exists()


def test_systemd_dateien():
    t = (EINRICHTUNG / "wandanzeige-sicherung.timer").read_bytes()
    s = (EINRICHTUNG / "wandanzeige-sicherung.service").read_bytes()
    assert b"\r" not in t and b"\r" not in s
    assert b"OnCalendar=*-*-* 03:15:00" in t and b"Persistent=true" in t
    assert b"WantedBy=timers.target" in t
    assert b"-m wandanzeige.sicherung" in s and b"Type=oneshot" in s


def test_wiederherstellen_md_nennt_alle_geheimnisse():
    md = (EINRICHTUNG / "WIEDERHERSTELLEN.md").read_text(encoding="utf-8")
    assert "einrichten.sh" in md
    assert "privat" in md.split("## Ablauf")[0]
    assert md.index("ssh-keygen") < md.index("git clone")
    for tipp in ("Deploy keys", "Add deploy key", "Allow write access"):
        assert tipp in md
    assert "Ersteinrichtung" not in md
    for name in ein.GEHEIMNISSE:
        assert name in md, name
