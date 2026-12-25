#!/bin/bash
# Richtet den Pi ein. Wiederholbar: ein zweiter Lauf aendert nichts, was schon stimmt.
# Aufruf: bash einrichten.sh [pfad/zu/einstellungen-start.json]      Probelauf: TROCKEN=1 bash einrichten.sh
# ANZEIGE=pixoo (Startwert, Pi ohne Bildschirm) oder ANZEIGE=kiosk (Display am Pi mit Chromium)
# Probelauf (TROCKEN nicht leer): nur Ausgabe. Nur dort wirkt APT_CACHE_POLICY_DATEI (erfundene apt-cache-Ausgabe).
set -euo pipefail

USER="${USER:-$(id -un)}"
HIER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
START_JSON="${1:-}"
CODE="$HOME/wandanzeige/code"
DATEN="$HOME/.local/share/wandanzeige"
VORHER="$HOME/.wandanzeige-vorher"   # Sicherungen fremder Dateien, nie in .d-Ordnern
MARKE="wandanzeige-eigen"            # steht im Kopfkommentar jeder eigenen Datei
PAKETE=(python3 python3-aiohttp python3-icalendar python3-recurring-ical-events python3-qrcode git unattended-upgrades)
ANZEIGE="${ANZEIGE:-pixoo}"

# run: fuehrt aus, im Probelauf nur anzeigen
run() { if [ -n "${TROCKEN:-}" ]; then echo "+ $*"; else "$@"; fi; }
# kopiere QUELLE ZIEL [sudo]: gleiche Datei bleibt; eigene (Marke) wird ersetzt; fremde wird erst nach $VORHER gesichert
kopiere() {
  local q="$1" z="$2" s="${3:-}"
  if [ -f "$z" ]; then
    if cmp -s "$q" "$z"; then echo "ok: $z"; return; fi
    if ! grep -q "$MARKE" "$z"; then run mkdir -p "$VORHER"; run cp "$z" "$VORHER/$(echo "$z" | tr '/' '_')"; fi
  fi
  run $s install -D -m 644 "$q" "$z"
}
fehler() { echo "FEHLER: $*"; exit 1; }

[ "$(id -u)" != 0 ] || fehler "Nicht als root starten (User-Dienst fuer $USER)."
case "$ANZEIGE" in
  pixoo) ;;
  kiosk) PAKETE+=(wlr-randr chromium) ;;
  *) fehler "ANZEIGE muss pixoo oder kiosk sein" ;;
esac

# Vorab pruefen, bevor etwas veraendert wird
SICHERUNG=(wandanzeige-sicherung.service wandanzeige-sicherung.timer)
for t in "${SICHERUNG[@]}"; do
  if [ ! -f "$HIER/$t" ]; then
    if [ -n "${TROCKEN:-}" ]; then echo "HINWEIS (Probelauf): $HIER/$t fehlt noch (A1.11); im echten Lauf ist das ein FEHLER."
    else fehler "$HIER/$t fehlt, automatische Sicherung (D-73) nicht moeglich."; fi
  fi
done
if [ ! -d "$CODE/pi/wandanzeige" ]; then
  if [ -n "${TROCKEN:-}" ]; then echo "HINWEIS (Probelauf): $CODE/pi/wandanzeige fehlt; im echten Lauf ist das ein FEHLER (Repo nach $CODE klonen)."
  else fehler "$CODE/pi/wandanzeige fehlt. Erst das Repo nach $CODE klonen."; fi
fi

# apt-get update zuerst: auf frischem Image sind die Listen leer, und das Pi-Repo fehlte in apt-cache policy.
run sudo apt-get update
# Herkunft des Pi-Repos: "apt-cache policy" ohne Paketnamen, Zeile "release o=..." direkt nach der Quelle archive.raspberrypi
# (Format bis G1 nicht am Pi geprueft)
if [ -n "${TROCKEN:-}" ] && [ -n "${APT_CACHE_POLICY_DATEI:-}" ]; then POLICY="$(cat "$APT_CACHE_POLICY_DATEI")"
else POLICY="$(apt-cache policy 2>/dev/null || true)"; fi
PI_ORIGIN="$(printf '%s\n' "$POLICY" | grep -A1 'archive\.raspberrypi' | grep -o 'o=[^,]*' | sed 's/^o=//' | tr -d '|&\\"' | head -n1 || true)"
[ -n "$PI_ORIGIN" ] || fehler "Herkunft des Pi-Repos (archive.raspberrypi) nicht in 'apt-cache policy' gefunden (erst 'sudo apt update' versuchen); ohne sie bekaeme das Pi-Repo keine Updates."

echo "== 1. Pakete"
run sudo apt-get install -y "${PAKETE[@]}"

echo "== 2. Datenordner und private Startwerte"
run mkdir -p "$DATEN"
if [ -n "$START_JSON" ]; then
  if [ -f "$DATEN/einstellungen.json" ]; then echo "Startwerte nicht uebernommen: $DATEN/einstellungen.json existiert schon."
  else run install -m 600 "$START_JSON" "$DATEN/einstellungen.json"; fi
fi

echo "== 3. systemd-User-Dienst und Linger"
kopiere "$HIER/wandanzeige.service" "$HOME/.config/systemd/user/wandanzeige.service"
for t in "${SICHERUNG[@]}"; do
  [ -f "$HIER/$t" ] && kopiere "$HIER/$t" "$HOME/.config/systemd/user/$t"
done
run sudo loginctl enable-linger "$USER"
run systemctl --user daemon-reload
run systemctl --user enable --now wandanzeige.service
run systemctl --user enable --now wandanzeige-sicherung.timer

if [ "$ANZEIGE" = kiosk ]; then
  echo "== 4. Kiosk-Autostart (labwc)"
  kopiere "$HIER/labwc-autostart" "$HOME/.config/labwc/autostart"
  run chmod +x "$HOME/.config/labwc/autostart"

  echo "== 5. Bildschirmschoner aus"
  run sudo raspi-config nonint do_blanking 1
else
  echo "== 4. Kiosk-Autostart uebersprungen (ANZEIGE=pixoo)"
  echo "== 5. Bildschirmschoner aus uebersprungen (ANZEIGE=pixoo)"
fi

echo "== 6. journald nur im RAM"
kopiere "$HIER/journald-wandanzeige.conf" /etc/systemd/journald.conf.d/wandanzeige.conf sudo
run sudo systemctl restart systemd-journald

echo "== 7. Automatische Updates (03:00, Neustart 03:30)"
echo "Pi-Herkunft: $PI_ORIGIN"
TMP="$(mktemp)"; trap 'rm -f "$TMP"' EXIT
sed "s|@PI_ORIGIN@|$PI_ORIGIN|" "$HIER/52wandanzeige-upgrades" > "$TMP"
kopiere "$TMP" /etc/apt/apt.conf.d/52wandanzeige-upgrades sudo
kopiere "$HIER/apt-daily-upgrade-wandanzeige.conf" /etc/systemd/system/apt-daily-upgrade.timer.d/wandanzeige.conf sudo
run sudo systemctl daemon-reload

if [ "$ANZEIGE" = kiosk ]; then
  echo "== 8. Bildschirm-Methode bl_power: udev-Regel und Gruppe video"
  # Die Methode ist spaeter in den Einstellungen umschaltbar.
  kopiere "$HIER/99-wandanzeige-backlight.rules" /etc/udev/rules.d/99-wandanzeige-backlight.rules sudo
  run sudo udevadm control --reload
  run sudo udevadm trigger --subsystem-match=backlight --action=add
  if id -nG "$USER" 2>/dev/null | grep -qw video; then echo "ok: $USER ist in der Gruppe video"
  else run sudo usermod -aG video "$USER"; fi
  # Reste einer frueheren Fassung (Sudo-Helfer) entfernen
  run sudo rm -f /usr/local/bin/wandanzeige-bl-power /etc/sudoers.d/wandanzeige-bl-power
else
  echo "== 8. Bildschirm-Methode bl_power uebersprungen (ANZEIGE=pixoo)"
fi

echo "Fertig. Neustart empfohlen: sudo reboot"
