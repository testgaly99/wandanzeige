# Wandanzeige

Private Wandanzeige für Abfahrten im öffentlichen Nahverkehr, mit Echtzeitdaten (Verspätungen und Ausfälle). Läuft auf einem Raspberry Pi ohne eigenen Bildschirm, zeichnet auf eine 64×64-LED-Tafel (Divoom Pixoo-64) im Heimnetz und wird per Alexa gesteuert. Die vollständige Ansicht gibt es zusätzlich im Browser (`/anzeige`, im Heimnetz mit Passwort). Der frühere Weg mit Display direkt am Pi (Kiosk-Browser) ruht, bleibt aber wählbar.

Nur für den Eigenbedarf, nicht kommerziell. **Status:** im Aufbau, bisher nur am PC erprobt.

## Aufbau des Repos

| Ordner | Inhalt |
|---|---|
| `pi/` | Programm am Pi: `wandanzeige/` (Python-Paket), `web/` (Anzeige und Einstellungsseite), `tests/` |
| `worker/` | Cloudflare-Worker als Gegenstelle für Alexa (Node, Tests mit `node --test`) |
| `skill/` | Interaktionsmodell des Alexa-Skills (`interaktionsmodell.de-DE.json`) |
| `einrichtung/` | Skripte und Dienste für den Pi (`einrichten.sh`) und `WIEDERHERSTELLEN.md` |
| `tools/` | Hilfsskripte, z. B. `sperrscan.py` (sucht verbotene Begriffe vor einem Commit) |
| `proben/` | Eingaben für Probeläufe (`verbrauch-simulation.json`) |

## Demo am PC

Die Demo braucht kein Netz, keine Konten und keine Hardware. Sie nutzt erfundene Daten und einen eigenen, temporären Datenordner.

```
cd pi
python -m wandanzeige --demo
```

Optionen (nur mit `--demo`): `--start 2027-03-01T07:00` setzt die simulierte Startzeit (ohne Zone gilt Berlin, Standard: jetzt), `--tempo 60` die Beschleunigung (Standard 60: eine echte Sekunde ist eine simulierte Minute, erlaubt sind Werte über 0 bis 10000). Beenden mit Strg+C.

- Anzeige: `http://localhost:8081/anzeige` (nur von demselben Rechner erreichbar)
- Einstellungsseite: `http://127.0.0.1:8081/einstellungen` (als Zahlen-Adresse, nicht `localhost`, sonst lehnt das Passwort-Setzen ab; nur aus dem Heimnetz, mit Passwort; beim ersten Mal „Zum ersten Mal hier?“ wählen)

Der Port 8081 steht in den Demo-Einstellungen. Ohne `--demo` startet das Programm mit dem Datenordner `~/.local/share/wandanzeige` (änderbar mit `--datenordner`) und den Port aus den Einstellungen.

Benötigt Python 3.12 oder neuer (geprüft mit 3.12 am PC, der Pi bringt 3.13 mit) und die Pakete aus `pi/requirements-dev.txt`.

## Tests

Aus `pi/`:

```
python -m pytest                # Standardlauf, ohne Netz
python -m pytest -m browser     # braucht Playwright und Chromium
python -m pytest -m e2e         # braucht Node und wrangler, nur lokal
```

Der Marker `netz` (ruft echte Dienste ab) gehört nie in den Standardlauf. Die Tests des Workers laufen in `worker/` mit `npm test`.

## Einrichtung am Pi

`einrichtung/einrichten.sh` richtet den Pi ein: Pakete, Dienst für das Programm, Autostart der Anzeige, tägliche Sicherung. Das Skript ist wiederholbar, ein zweiter Lauf ändert nichts, was schon stimmt, und `TROCKEN=1 bash einrichten.sh` zeigt vorab nur, was geschehen würde. Es läuft nicht als root. Nach einem Defekt der SD-Karte hilft `einrichtung/WIEDERHERSTELLEN.md`.

## Datenquellen

- OpenBoards: Abfahrtstafeln mit Echtzeit.
- Transitous (MOTIS): Routen, Ortssuche und Abfahrten; eine Ist-Zeit gibt es nur bei echter Prognose. Verbindungsdaten: Transitous, Quellen unter https://transitous.org/sources/ (die Anzeige nennt das ebenfalls). Transitous nutzt OpenStreetMap-Daten: Karten- und Ortsdaten © OpenStreetMap-Mitwirkende, https://www.openstreetmap.org/copyright
- Todoist: Aufgaben eines Projekts, nur lesen.
- ICS-Kalender: Termine aus einer geheimen Kalenderadresse, nur lesen.
- Wetter: Deutscher Wetterdienst über Bright Sky, vereinfacht dargestellt. Der Standort geht nur auf etwa 10 km gerundet hinaus; in den Einstellungen abschaltbar.

Zugangsdaten stehen nie im Repo, sondern in `geheimnisse.json` im Datenordner des Pi.

## Lizenz

MIT, siehe `LICENSE`.
