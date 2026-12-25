# Wiederherstellung nach Defekt der SD-Karte

Die tägliche Sicherung (Timer `wandanzeige-sicherung.timer`, 03:15) legt **Einstellungen und Zustand** in einem Git-Repo auf GitHub ab (Datei `sicherung.json`). **Geheimnisse werden nie gesichert.** Sie müssen nach einer Wiederherstellung neu eingetragen werden.

> **Das Sicherungs-Repo muss privat sein.** Warum: Die Einstellungen enthalten Heimatort, Favoriten und feste Fahrten. Ein öffentliches Repo würde das für alle sichtbar machen. Beim Anlegen auf GitHub also „Private“ wählen und das nicht nachträglich ändern.

Jeder Schritt hat drei Teile: **Was** du tust, **Warum**, und **Woran du erkennst, dass es geklappt hat**.

## Ablauf

1. **Neue SD-Karte** mit Raspberry Pi OS beschreiben, den Pi starten und ins Netz bringen. **Mit Pixoo:** Schritte 1 und 2 aus dem Abschnitt „Pi OS Lite“ unten nehmen.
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

## Pi OS Lite (64-bit), ANZEIGE=pixoo

Gilt für den Pi ohne eigenen Bildschirm, der die Pixoo-64-Anzeige übers Heimnetz beschickt. Seine Schritte 1 und 2 ersetzen die Schritte 1 und 2 im Ablauf oben, ab Schritt 3 geht es dort weiter. Schritt 3 hier (Pixoo eintragen) kommt bei einer Wiederherstellung erst **nach Schritt 6 oben**.

1. **SD-Karte mit dem Raspberry Pi Imager beschreiben** und als System **Raspberry Pi OS Lite (64-bit)** wählen, nicht die Desktop-Fassung. In den Einstellungen des Imagers Benutzer, Netzwerk und **SSH** eintragen.
   - *Warum:* Ohne Bildschirm braucht es keine Desktop-Oberfläche und keinen Browser, das spart Arbeitsspeicher. SSH (Anmeldung übers Netz) ist dann der einzige Weg auf den Pi.
   - *Erkennbar:* Nach dem Start kannst du dich vom PC aus per `ssh <benutzer>@<IP-Adresse>` anmelden.
2. **Programm holen und einrichten:** erst `sudo apt-get update && sudo apt-get install -y git`, dann wie oben in Schritt 2 klonen und im Ordner `wandanzeige` `ANZEIGE=pixoo bash code/einrichtung/einrichten.sh` ausführen. `pixoo` ist der Startwert, ohne die Variable passiert dasselbe.
   - *Warum:* `git` braucht es schon zum Klonen, also bevor das Skript laufen kann. Bei `pixoo` installiert das Skript weder Chromium noch Kiosk-Autostart und Backlight-Regel.
   - *Erkennbar:* Die Schritte 4, 5 und 8 melden „uebersprungen (ANZEIGE=pixoo)“, am Ende steht „Fertig.“.
3. **Pixoo auf der Einstellungsseite eintragen:** Am PC oder Handy `http://<IP-Adresse>:8080/einstellungen` öffnen (die IP-Adresse des Pi zeigt `hostname -I`). Ist noch kein Passwort gesetzt, „Zum ersten Mal hier?“ wählen und eines festlegen. Der QR-Code kann auf der Pixoo erst erscheinen, nachdem ihre IP eingetragen ist. Bei einer Wiederherstellung erst nach Schritt 6 oben, weil das Zurückschreiben `einstellungen.json` ganz überschreibt; dann fehlt meist nur der Token. Einzutragen sind auf der Seite „Pixoo-Anzeige“ die Felder „IP-Adresse des Pixoo“, „Port“ und „Pfad“, dazu „Token des Pixoo“ (intern `pixoo_token`), falls das Gerät einen verlangt; dort steht auch die Auswahl der Bildschirm-Methode („Pixoo-64“).
   - *Warum:* IP, Port und Pfad liegen in `einstellungen.json` und kommen mit der Sicherung zurück. Der Token liegt in `geheimnisse.json`, wird nicht gesichert und muss nach einer Wiederherstellung neu eingetragen werden.
   - *Erkennbar:* Die Pixoo zeigt die Uhrzeit.

Für den alten Weg mit Display direkt am Pi: die Desktop-Fassung von Raspberry Pi OS wählen und `ANZEIGE=kiosk bash code/einrichtung/einrichten.sh` ausführen, danach die Methode auf der Seite „Pixoo-Anzeige“ unter „Bildschirm-Methode“ wählen (das Auswahlfeld heißt „Welche Anzeige hängt an der Wandanzeige?“, dort „Display per wlr-randr“). Sie greift im nächsten Takt: kein Neustart, keine Datei ändern.

## Geheimnisse

| Name | Was es ist | Woher |
|---|---|---|
| `ics_1`, `ics_2` | geheime Kalender-Adressen (iCal) | in den Kalender-Einstellungen beim Anbieter, dort die „geheime Adresse im iCal-Format“ |
| `todoist_token` | Zugangsschlüssel zu Todoist | in Todoist unter den Einstellungen für Integrationen / Entwickler |
| `ntfy_thema` | geheimer Themenname für Handy-Meldungen | frei erfundener langer Zufallsname; in der ntfy-App am Handy dasselbe Thema abonnieren |
| `voice_monkey_token` | Schlüssel für Lampen und Ansage | im Voice-Monkey-Konto |
| `pixoo_token` | Token für die lokale Schnittstelle der Pixoo-64-Anzeige; bleibt leer, solange das Gerät keinen verlangt | aus der Divoom-App beim Gerät; auf der Einstellungsseite „Pixoo-Anzeige“ neu eintragen |
| `db_client_id`, `db_api_key` | Zugang zur DB-Schnittstelle (nur falls genutzt) | im Entwicklerportal der Deutschen Bahn, soweit eine Anwendung dort angelegt ist |
| `pi_schluessel` | Schlüssel für die Verbindung Pi ↔ Worker | neuen Zufallswert erzeugen und **zugleich** im Worker als Secret hinterlegen, sonst verbindet sich der Pi nicht |
| `passwort_hash`, `passwort_salz` | Passwort der Einstellungsseite | nicht von Hand eintragen. Nach einer Wiederherstellung gibt es die Datei noch nicht, also Erststart: Die IP-Adresse des Pi nachsehen (`hostname -I` am Pi oder Geräteliste im Router), im Browser `http://<IP-Adresse>:<Port>/einstellungen` öffnen (der Port steht in `einstellungen.json` unter `port`, Standard 8080), dort „Zum ersten Mal hier?“ wählen und ein neues Passwort festlegen. Zusatzweg: Ist die Pixoo eingerichtet und braucht sie keinen Token, zeigt sie einen QR-Code zur selben Seite. Alexa hilft hier nicht: Ohne `pi_schluessel` gibt es keine Verbindung zum Worker. Nur bei vorhandener Datei (Passwort vergessen) gibt es den Einmal-Code auf dem Bildschirm. |

## Beschädigte Datei mit Passwort und Zugangsdaten

Meldet die Einstellungsseite, dass die Datei mit Passwort und Zugangsdaten beschädigt ist, geht keine Anmeldung mehr. Lässt sich die Datei noch lesen, legt die Wandanzeige daneben eine Kopie `geheimnisse.json.kaputt` ab (bei weiteren Vorfällen durchnummeriert) und lässt die Datei selbst unverändert liegen; `einstellungen.json` und `zustand.json` sind nicht betroffen. Das Aufräumen geht nur am Pi selbst (SSH oder Tastatur), die Hilfe der Einstellungsseite verweist hierher.

1. **Beschädigte Datei beiseiteräumen:** `mv ~/.local/share/wandanzeige/geheimnisse.json ~/.local/share/wandanzeige/geheimnisse.json.alt`
   - *Warum:* Solange die Datei da ist, sperrt das Programm die Anmeldung. Umbenennen statt Löschen: War die Datei nur unlesbar statt kaputt, gibt es keine Kopie, und so geht nichts verloren.
   - *Erkennbar:* `ls ~/.local/share/wandanzeige` zeigt `geheimnisse.json` nicht mehr, dafür `geheimnisse.json.alt`.
2. **Wandanzeige neu starten:** `systemctl --user restart wandanzeige`
   - *Warum:* Der Hinweis auf der Anzeige verschwindet erst mit dem Neustart, und erst danach lässt sich ein neues Passwort festlegen.
   - *Erkennbar:* `systemctl --user status wandanzeige` zeigt „active“.
3. **Erststart wie in der Tabelle oben** (`passwort_hash`): zuerst `hostname -I` am Pi (oder die Geräteliste im Router), dann im Browser `http://<IP-Adresse>:8080/einstellungen` öffnen, „Zum ersten Mal hier? Passwort festlegen“, neues Passwort. Zusatzweg: Ist die Pixoo eingerichtet und braucht sie keinen Token, kannst du stattdessen ihren QR-Code scannen.
   - *Warum:* Ohne Passwort gibt es keine Anmeldung, und der Erststart legt es neu an. Er geht nur, solange noch kein Passwort gesetzt ist, deshalb erst nach den Schritten 1 und 2.
   - *Erkennbar:* Die Anmeldung mit dem neuen Passwort klappt.
4. **Geheimnisse aus der Tabelle neu eintragen,** zuerst `pi_schluessel` (neuer Zufallswert, derselbe Wert zugleich im Worker), dann die Zugangsdaten für Abfahrten, Warnungen, Kalender und To-dos und, falls das Gerät einen verlangt, den Token der Pixoo (`pixoo_token`, Seite „Pixoo-Anzeige“).
   - *Warum:* Mit der beiseitegeräumten Datei sind alle Schlüssel weg. `pi_schluessel` zuerst, weil ohne ihn die Verbindung zum Worker und damit zu Alexa nicht startet; der Worker braucht denselben Wert.
   - *Erkennbar:* Auf der Einstellungsseite zeigen die Quellen „ok“, Alexa antwortet wieder.

## Was die Sicherung enthält

Alle Werte aus `einstellungen.json` und `zustand.json` (Pausen, Kontingent-Zähler, überwachte Fahrten), jeweils ohne die oben genannten Namen. Schlägt der Push fehl, bleibt der Stand lokal, der nächste Lauf holt ihn nach. Jeder Lauf hinterlässt im Datenordner `sicherung_status.json` (Zeit und „ok“ oder nicht); diese Datei liegt nie im Sicherungs-Repo.
