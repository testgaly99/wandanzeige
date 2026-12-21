# Wiederherstellung nach Defekt der SD-Karte

Die tägliche Sicherung (Timer `wandanzeige-sicherung.timer`, 03:15) legt **Einstellungen und Zustand** in einem Git-Repo auf GitHub ab (Datei `sicherung.json`). **Geheimnisse werden nie gesichert.** Sie müssen nach einer Wiederherstellung neu eingetragen werden.

> **Das Sicherungs-Repo muss privat sein.** Warum: Die Einstellungen enthalten Heimatort, Favoriten und feste Fahrten. Ein öffentliches Repo würde das für alle sichtbar machen. Beim Anlegen auf GitHub also „Private“ wählen und das nicht nachträglich ändern.

Jeder Schritt hat drei Teile: **Was** du tust, **Warum**, und **Woran du erkennst, dass es geklappt hat**.

## Ablauf

1. **Neue SD-Karte** mit Raspberry Pi OS beschreiben, den Pi starten und ins Netz bringen.
   - *Warum:* Die alte Karte ist defekt, alles Weitere läuft auf der neuen.
   - *Erkennbar:* Du kannst dich am Pi anmelden und ein Terminal öffnen.
2. **Programm holen und einrichten:** Programm-Ordner `wandanzeige` im Home-Verzeichnis ablegen (aus dem öffentlichen Programm-Repo klonen) und dort `bash code/einrichtung/einrichten.sh` ausführen.
   - *Warum:* Das installiert Pakete, Dienste und Timer. Ohne Startwerte-Datei beginnt der Pi mit neutralen Standardwerten.
   - *Erkennbar:* Das Skript endet ohne Fehlermeldung, `systemctl --user status wandanzeige` zeigt „active“.
3. **Neuen Schlüssel auf dem Pi erzeugen:** `ssh-keygen -t ed25519 -f ~/.ssh/wandanzeige_sicherung -N ""`, danach `cat ~/.ssh/wandanzeige_sicherung.pub`.
   - *Warum:* GitHub lässt ein privates Repo nur mit einem Schlüssel klonen. Der alte Schlüssel war auf der defekten Karte. Der Schlüssel gehört nur zu diesem einen Repo.
   - *Erkennbar:* Es erscheint eine Zeile, die mit `ssh-ed25519` beginnt. Das ist der öffentliche Teil und darf kopiert werden. Die Datei ohne `.pub` bleibt auf dem Pi.
4. **Schlüssel auf GitHub eintragen:** Im privaten Sicherungs-Repo **Settings → Deploy keys → Add deploy key**. Titel frei, die Zeile aus Schritt 3 einfügen, Haken bei **Allow write access** setzen, speichern. Den alten Schlüssel der defekten Karte dort löschen.
   - *Warum:* Ohne Schreibrecht kann der Timer nicht hochladen. Der alte Schlüssel soll nicht weiter gültig bleiben.
   - *Erkennbar:* Der neue Schlüssel steht in der Liste mit „Read/write“.
5. **Sicherung zurückholen:** Auf GitHub im Repo **Code → SSH** die Adresse kopieren (beginnt mit `git@github.com:`). Dann:
   `GIT_SSH_COMMAND="ssh -i ~/.ssh/wandanzeige_sicherung" git clone <kopierte-Adresse> ~/.local/share/wandanzeige/sicherung`
   - *Warum:* Das holt `sicherung.json`. Der Befehl sagt `git`, welchen Schlüssel es nehmen soll.
   - *Erkennbar:* Der Ordner `~/.local/share/wandanzeige/sicherung` enthält die Datei `sicherung.json`.
6. **Einstellungen zurückschreiben:** Im Ordner `code/pi`:
   `python3 -c "from wandanzeige.sicherung import stelle_wieder_her as s; import os; h=os.path.expanduser('~/.local/share/wandanzeige'); s(h+'/sicherung', h)"`, dann `systemctl --user restart wandanzeige`.
   - *Warum:* Erst jetzt stehen Einstellungen und Zustand wieder in den Dateien, die das Programm liest.
   - *Erkennbar:* Im Datenordner liegen `einstellungen.json` und `zustand.json`, die Anzeige startet mit deinen Werten.
7. **Schlüssel für künftige Sicherungen festlegen:** `git -C ~/.local/share/wandanzeige/sicherung config core.sshCommand "ssh -i ~/.ssh/wandanzeige_sicherung"`.
   - *Warum:* Der Timer pusht jede Nacht. Ohne diese Einstellung weiß `git` dann nicht, welchen Schlüssel es nehmen soll.
   - *Erkennbar:* Der Befehl gibt nichts aus. Am nächsten Morgen zeigt die Einstellungsseite bei „Sicherung“ die neue Zeit mit „ok“.
8. **Geheimnisse auf der Einstellungsseite neu eintragen** (Tabelle unten).
   - *Warum:* Sie wurden nie gesichert. Erst danach laufen Kalender, Aufgaben, Handy-Meldungen, Lampen und Alexa wieder.
   - *Erkennbar:* Auf der Einstellungsseite zeigen die Quellen „ok“.

## Geheimnisse

| Name | Was es ist | Woher |
|---|---|---|
| `ics_1`, `ics_2` | geheime Kalender-Adressen (iCal) | in den Kalender-Einstellungen beim Anbieter, dort die „geheime Adresse im iCal-Format“ |
| `todoist_token` | Zugangsschlüssel zu Todoist | in Todoist unter den Einstellungen für Integrationen / Entwickler |
| `ntfy_thema` | geheimer Themenname für Handy-Meldungen | frei erfundener langer Zufallsname; in der ntfy-App am Handy dasselbe Thema abonnieren |
| `voice_monkey_token` | Schlüssel für Lampen und Ansage | im Voice-Monkey-Konto |
| `db_client_id`, `db_api_key` | Zugang zur DB-Schnittstelle (nur falls genutzt) | im Entwicklerportal der Deutschen Bahn, soweit eine Anwendung dort angelegt ist |
| `pi_schluessel` | Schlüssel für die Verbindung Pi ↔ Worker | neuen Zufallswert erzeugen und **zugleich** im Worker als Secret hinterlegen, sonst verbindet sich der Pi nicht |
| `passwort_hash`, `passwort_salz` | Passwort der Einstellungsseite | nicht von Hand eintragen: auf dem Bildschirm den Einmal-Code anfordern und ein neues Passwort setzen |

## Was die Sicherung enthält

Alle Werte aus `einstellungen.json` und `zustand.json` (Pausen, Kontingent-Zähler, überwachte Fahrten), jeweils ohne die oben genannten Namen. Schlägt der Push fehl, bleibt der Stand lokal, der nächste Lauf holt ihn nach. Jeder Lauf hinterlässt im Datenordner `sicherung_status.json` (Zeit und „ok“ oder nicht); diese Datei liegt nie im Sicherungs-Repo.
