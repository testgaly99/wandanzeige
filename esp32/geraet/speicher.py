"""Dateien dauerhaft speichern. Läuft unverändert in CPython und MicroPython."""
import json
import os

_ersetze = getattr(os, "replace", None) or os.rename  # in LittleFS ersetzt rename das Ziel, unteilbar
geschrieben = 0  # Schreibvorgänge seit dem Start: der Flash hält nur begrenzt viele aus


def schreibe(pfad, daten):
    """Erst eine zweite Datei, dann umbenennen: Nach einem Stromausfall gilt der alte oder der neue Stand, nie ein halber."""
    global geschrieben
    pfad = str(pfad)
    with open(pfad + ".neu", "wb") as f:
        f.write(json.dumps(daten).encode())
    _ersetze(pfad + ".neu", pfad)
    geschrieben += 1


def lies(pfad):
    """Der gespeicherte Inhalt oder None, wenn die Datei fehlt oder kaputt ist."""
    try:
        with open(str(pfad), "rb") as f:
            return json.loads(f.read())
    except (OSError, ValueError):
        return None
