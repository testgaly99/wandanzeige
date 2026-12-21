"""Tägliche Sicherung von Einstellungen und Zustand in ein Git-Repo (ohne Geheimnisse).

Aufruf vom Timer: python3 -m wandanzeige.sicherung --datenordner ... --klon ...
"""
import argparse
import asyncio
import json
import logging
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from . import einstellungen as ein
from .modelle import UTC

DATEI = "sicherung.json"
_GIT = ["git", "-c", "core.autocrlf=false", "-c", "user.name=Wandanzeige",
        "-c", "user.email=wandanzeige@example.invalid"]
log = logging.getLogger("wandanzeige.sicherung")


def _ohne_geheimnisse(x):
    if isinstance(x, dict):
        return {k: _ohne_geheimnisse(v) for k, v in x.items() if k not in ein.GEHEIMNISSE}
    if isinstance(x, list):
        return [_ohne_geheimnisse(v) for v in x]
    return x


def sicherungsdaten(einstellungen: dict, zustand: dict) -> dict:
    return {"einstellungen": _ohne_geheimnisse(einstellungen), "zustand": _ohne_geheimnisse(zustand)}


def _git(klon, *args, pruefen=True):
    return subprocess.run(_GIT + list(args), cwd=klon, capture_output=True, text=True, timeout=60,
                          check=pruefen, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})


def _sichere(klon: Path, daten: dict, jetzt: datetime) -> bool:
    text = json.dumps(daten, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    with open(klon / DATEI, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    _git(klon, "add", "--", DATEI)
    if _git(klon, "diff", "--cached", "--quiet", "--", DATEI, pruefen=False).returncode == 1:
        _git(klon, "commit", "-q", "-m", f"Sicherung {jetzt.isoformat(timespec='minutes')}", "--", DATEI)
    if not _git(klon, "remote").stdout.split():
        return True
    push = _git(klon, "push", "-q", "origin", "HEAD", pruefen=False)
    if push.returncode != 0:
        log.warning("Sicherung: Push fehlgeschlagen (Code %s)", push.returncode)  # stderr bewusst nicht geloggt
        return False
    return True


def _schreibe_status(pfad: Path, ok: bool, jetzt: datetime) -> None:
    tmp = pfad.with_name(pfad.name + ".tmp")
    text = json.dumps({"letzte": jetzt.astimezone(UTC).isoformat(), "ok": ok})
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(tmp, pfad)


async def sichere(ordner_klon, daten: dict, jetzt: datetime, status_datei=None) -> bool:
    """Schreibt DATEI, committet nur bei Änderung, pusht an origin. Nie eine Ausnahme.

    Mit `status_datei` (liegt im Datenordner, nie im Repo) wird jeder Lauf festgehalten: {"letzte": UTC, "ok"}.
    """
    try:
        ok = await asyncio.to_thread(_sichere, Path(ordner_klon), daten, jetzt)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("Sicherung fehlgeschlagen: %s", type(e).__name__)
        ok = False
    if status_datei is not None:
        try:
            _schreibe_status(Path(status_datei), ok, jetzt)
        except OSError as e:
            log.warning("Sicherungsstatus nicht geschrieben: %s", type(e).__name__)
    return ok


async def sichere_aus_datenordner(datenordner, ordner_klon, jetzt: datetime) -> bool:
    d = Path(datenordner)
    daten = sicherungsdaten(ein.lade(d / "einstellungen.json"), ein.lade_zustand(d / "zustand.json"))
    return await sichere(ordner_klon, daten, jetzt, d / "sicherung_status.json")


def stelle_wieder_her(ordner_klon, datenordner) -> None:
    """Schreibt einstellungen.json und zustand.json aus der Sicherung. Geheimnisse bleiben leer."""
    daten = json.loads((Path(ordner_klon) / DATEI).read_text(encoding="utf-8"))
    d = Path(datenordner)
    d.mkdir(parents=True, exist_ok=True)
    ein.speichere(d / "einstellungen.json", daten["einstellungen"])
    ein.speichere_zustand(d / "zustand.json", daten["zustand"])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--datenordner", required=True)
    p.add_argument("--klon", required=True)
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO)
    from .modelle import BERLIN
    ok = asyncio.run(sichere_aus_datenordner(a.datenordner, a.klon, datetime.now(BERLIN)))
    sys.exit(0 if ok else 1)
