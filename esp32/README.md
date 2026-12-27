# Wandanzeige auf dem ESP32 (MicroPython)

`uebersetze.py` macht aus `../pi/wandanzeige` MicroPython-taugliches Python. Der Pi-Code bleibt die einzige Quelle;
`build/` wird nie eingecheckt und nie von Hand geändert.

Noch nicht dabei: Netz (`ersatz/aiohttp.py` ist eine Attrappe), Speichern, Einstellungsseite, QR-Code, Kalender.

## Übersetzen

    python uebersetze.py --ziel build

Ergebnis: `build/wandanzeige/` und daneben die Ersatzbibliotheken aus `ersatz/`.

## Testen

Einmalig, braucht Node: `cd tests` und `npm install --ignore-scripts`. Danach aus diesem Ordner:

    python -m pytest

Die Tests rechnen die Sollwerte mit CPython (Pakete aus `../pi/requirements-dev.txt`) und vergleichen sie mit
MicroPython (WebAssembly, ohne dessen eingebaute Python-Bibliotheken). Ohne Node oder das Paket werden die
Vergleiche übersprungen, mit Grund.

Was diese Umgebung nicht zeigt: Der ESP32 rechnet Kommazahlen nur 32 Bit genau, sie hier 64 Bit. Manches
eingebaute Modul kann sich auf der Firmware anders verhalten.

## Auf dem Gerät

`ssl` und `asyncio` liegen in der Firmware unter `.frozen`: `sys.path` muss `.frozen` enthalten, aber **hinter** unserem
Ordner.

## Regeln für den Code in `../pi/wandanzeige`

- Was MicroPython anders ausführt, ersetzt der Übersetzer oder er bricht mit Datei und Zeile ab.
- **Nicht erkennbar:** `dict` ist in MicroPython ungeordnet. Wo die Reihenfolge zählt, eine Liste oder
  `OrderedDict` verwenden.
- Große Zahlen ganzzahlig rechnen, bevor eine Kommazahl entsteht (siehe `himmel.py`).
