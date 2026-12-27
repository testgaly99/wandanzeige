# Wandanzeige auf dem ESP32 (MicroPython)

`uebersetze.py` macht aus `../pi/wandanzeige` MicroPython-taugliches Python. Der Pi-Code bleibt die einzige Quelle;
`build/` wird nie eingecheckt und nie von Hand geändert.

Noch nicht dabei: Speichern, Einstellungsseite, QR-Code, Kalender.

## Übersetzen

    python uebersetze.py --ziel build

Ergebnis: `build/wandanzeige/`, `build/geraet/` und daneben die Ersatzbibliotheken aus `ersatz/`.

## Testen

Einmalig, braucht Node: `cd tests` und `npm install --ignore-scripts`. Danach aus diesem Ordner:

    python -m pytest

Die Tests rechnen die Sollwerte mit CPython (Pakete aus `../pi/requirements-dev.txt`) und vergleichen sie mit
MicroPython (WebAssembly, ohne dessen eingebaute Python-Bibliotheken). Ohne Node oder das Paket werden die
Vergleiche übersprungen, mit Grund.

Was diese Umgebung nicht zeigt: Der ESP32 rechnet Kommazahlen nur 32 Bit genau, sie hier 64 Bit. Manches
eingebaute Modul kann sich auf der Firmware anders verhalten.

### Mit echter Firmware im Emulator

    python -m pytest -m emulator -s

Läuft nicht im Standardlauf (rund 2 bis 10 Minuten) und wird übersprungen, wenn der Emulator fehlt. `ESP32_EMU` zeigt auf
einen Ordner mit `qemu/qemu/bin/` (Espressif-QEMU für Xtensa), `flash.bin` (MicroPython 1.29 `ESP32_GENERIC_S3-SPIRAM_OCT`,
16 MB) und `pylib/` (Paket `littlefs-python`). Alle Server laufen auf dem eigenen Rechner (Ports ab 5700); immer nur ein
Lauf zugleich. `-s` zeigt Zeiten und Speicher.

## Netz (`geraet/netz.py`)

Bildet den Ausschnitt von `aiohttp` nach, den `wandanzeige` benutzt, und läuft unverändert auch in CPython.

- `https` und `wss` immer mit geprüftem Zertifikat und Rechnernamen, `http` und `ws` nur zu privaten Adressen.
- Verbindungen bleiben offen: je Ziel eine, je Sitzung höchstens drei verschlüsselte. Ein GET auf einer inzwischen toten Verbindung wird
  einmal wiederholt, ein POST nie.
- Weiterleitungen nur bei GET ohne eigene Kopfzeilen (außer `User-Agent`, `Accept`) und nur auf `https`.
- Der Start setzt `netz.netz_steht` (Funktion: steht das WLAN?) und wartet `netz.stelle_uhr()` ab: ohne richtige Uhrzeit
  gilt kein Zertifikat. `stelle_uhr` lädt auch die Stammzertifikate schon.
- `wurzeln.pem`: Stammzertifikate aus dem Mozilla-Bestand. `test_wurzeln` schlägt zwei Jahre vor dem ersten Ablauf fehl.

## Auf dem Gerät

`ssl` und `asyncio` liegen in der Firmware unter `.frozen`: `sys.path` muss `.frozen` enthalten, aber **hinter** unserem
Ordner.

## Regeln für den Code in `../pi/wandanzeige`

- Was MicroPython anders ausführt, ersetzt der Übersetzer oder er bricht mit Datei und Zeile ab.
- **Nicht erkennbar:** `dict` ist in MicroPython ungeordnet. Wo die Reihenfolge zählt, eine Liste oder
  `OrderedDict` verwenden.
- Große Zahlen ganzzahlig rechnen, bevor eine Kommazahl entsteht (siehe `himmel.py`).
