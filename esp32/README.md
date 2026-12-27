# Wandanzeige auf dem ESP32 (MicroPython)

`uebersetze.py` macht aus `../pi/wandanzeige` MicroPython-taugliches Python. Der Pi-Code bleibt die einzige Quelle;
`build/` wird nie eingecheckt und nie von Hand geändert.

## Aufspielen

    python -m pip install -r requirements-aufspielen.txt
    python aufspielen.py --board s3 --firmware <heruntergeladene Datei> --wlan wlan.json --port COM5

`wlan.json`: `{"name": "…", "passwort": "…"}`, bleibt auf diesem Rechner und steht in `.gitignore`. Welche Firmware gebraucht
wird und wo es sie gibt, steht in `BOARDS` in `aufspielen.py`; die Prüfsumme wird verglichen. Es entsteht ein Abbild für den
ganzen Flash: Firmware, Programm unter `/app` (dabei `../pi/web`), eigene Daten unter `/daten`. Beim nächsten Mal wird das Board zuerst gelesen
und `/daten` übernommen, `--wlan` ist dann nicht mehr nötig. Lässt sich das vorhandene Dateisystem nicht lesen, wird nichts
geschrieben. Eine kaputte Datei mit Passwort und Zugangsdaten legt es als `geheimnisse.json.kaputt` beiseite. `--abbild datei` baut nur (enthält dann die WLAN-Daten).
Wird das Fenster mittendrin geschlossen, bleibt im Temp-Ordner ein Ordner `wandanzeige-…` mit Zugangsdaten liegen: löschen.

## Start (`geraet/main.py`)

- `/main.py` ruft nach dem Einschalten `los()` auf: Wächter stellen, WLAN verbinden, Kern starten, Uhr per NTP stellen
  (danach alle 6 Stunden), dann Abrufe und Alexa-Brücke. Bis die Uhr stimmt, zeigt die Tafel „Uhr wird gestellt“.
- Der Hardware-Wächter startet das Gerät neu, wenn 120 s lang kein Takt fertig wird oder keine 64 KB Speicher am Stück frei
  sind. Hängen viele Dienste, beginnt ein Takt nach 30 s nichts Neues mehr (`kern._spaet`) und bleibt so unter dieser Grenze.
- Nach einem Neustart ohne Stromausfall geht die Uhr weiter; antwortet 60 s lang kein Zeitserver, gilt sie.
- Jede Hintergrundaufgabe hat eine Hülle (`immer`): Ein Fehler steht mit seinem Typ im Protokoll, die Aufgabe beginnt nach
  1, 2, 4 … 60 s neu.
- Das Protokoll liegt nur im Speicher (200 Zeilen) und geht über die serielle Leitung raus, nie auf den Flash.
- 10 Minuten ohne WLAN: Neustart, falls der Funkchip hängt; höchstens einmal je Stunde Laufzeit.
- `speicher.schreibe` legt erst eine zweite Datei an und benennt sie dann um: nach einem Stromausfall gilt der alte oder der
  neue Stand.

## Einstellungsseite (`geraet/webserver.py`)

- Adresse: `http://wandanzeige.local/einstellungen` oder die IP-Adresse (Geräteliste des Routers), Port 80. Solange kein Passwort
  gesetzt ist und der Pixoo schon eingetragen ist, zeigt er sie als QR-Code.
- `einstellungen_api.py` und `server.py` werden übersetzt wie der übrige Code: Alle Schutzregeln stehen nur dort. Der Webserver
  bildet den Ausschnitt von `aiohttp.web` nach, den sie benutzen, und lehnt jede nicht eindeutige Anfrage ab.
- Grenzen: Kopf 8 KB und 50 Zeilen, Inhalt 64 KB (Sicherung 300 KB), 15 s bis die Anfrage da ist, 60 s insgesamt, vier
  Verbindungen zugleich (die fünfte bekommt 503). Die Firmware hat zehn Sockets, das übrige Programm braucht bis zu sechs.
  Reserviert sind sie nicht: Wer im Heimnetz pausenlos Verbindungen öffnet, kann Abrufe scheitern lassen, solange er das tut.
- Nur IPv4.
- `aufspielen.py` kennzeichnet `einstellungen.html` mit `data-geraet="esp32"`: danach richten sich die Hilfetexte.
- Passwort: PBKDF2 (`geraet/passwort.py`) statt scrypt. **`RUNDEN` am echten Board auf 1 bis 2 s einstellen, bevor jemand ein
  Passwort setzt**; eine spätere Änderung macht das Passwort ungültig.
- Sicherung (`geraet/sicherung.py`): herunterladen und einspielen auf der Seite „Sicherung“, nie mit Geheimnissen. Eine andere
  Worker-Adresse in der Datei wird nicht übernommen (ändern: Seite „Verbindungen“, mit Passwort), die Zähler der
  Gratis-Dienste gehen im laufenden Zeitraum nie zurück.
- Die Seite „Status“ zeigt die letzten 50 Zeilen des Protokolls.

## Übersetzen

    python uebersetze.py --ziel build

Ergebnis: `build/wandanzeige/`, `build/geraet/` und daneben die Ersatzbibliotheken aus `ersatz/`.

## Testen

Einmalig, braucht Node: `cd tests` und `npm install --ignore-scripts`. Danach aus diesem Ordner:

    python -m pytest

Die Tests rechnen die Sollwerte mit CPython (Pakete aus `../pi/requirements-dev.txt`) und vergleichen sie mit
MicroPython (WebAssembly, ohne dessen eingebaute Python-Bibliotheken). Ohne Node oder das Paket werden die
Vergleiche übersprungen, mit Grund.

`tests/uebersetzt.py` lädt die Übersetzung in CPython: Damit laufen die Tests der Einstellungsseite vom Pi unverändert gegen den
Webserver des ESP32 (`test_webserver_pi.py`). Mit Chromium: `python -m pytest -m browser`.

Was diese Umgebung nicht zeigt: Der ESP32 rechnet Kommazahlen nur 32 Bit genau, sie hier 64 Bit. Manches
eingebaute Modul kann sich auf der Firmware anders verhalten.

### Mit echter Firmware im Emulator

    python -m pytest -m emulator -s

Läuft nicht im Standardlauf (rund 15 Minuten) und wird übersprungen, wenn der Emulator fehlt. `ESP32_EMU` zeigt auf
einen Ordner mit `qemu/qemu/bin/` (Espressif-QEMU für Xtensa), `flash.bin` (MicroPython 1.29 `ESP32_GENERIC_S3-SPIRAM_OCT`,
16 MB) und `pylib/` (Paket `littlefs-python`). Alle Server laufen auf dem eigenen Rechner (Ports ab 5700); immer nur ein
Lauf zugleich. `-s` zeigt Zeiten und Speicher.

- `test_dauerlauf.py`: das fertige Abbild startet von selbst und spricht mit nachgebauten Diensten; die Leitung fällt dreimal
  aus, Dienste liefern Fehler. `ESP32_DAUER_MIN=30` für den langen Lauf (Standard 4), `ESP32_PROTOKOLL=datei` schreibt alles mit.
- `test_seite_chip.py`: Passwort, Anmelden, Einstellungen, Sicherung und Neustart wie von einem Handy aus, dabei alle 5 s ein
  Alexa-Befehl.
- `test_stromausfall.py`: 20-mal Strom weg mitten im Speichern.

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
