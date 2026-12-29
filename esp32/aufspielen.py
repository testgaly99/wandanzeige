"""Baut Firmware und Programm zu einem Abbild für den ganzen Flash und spielt es auf den ESP32:

    python aufspielen.py --firmware ESP32_GENERIC_S3-….bin --wlan wlan.json --port COM5
    python aufspielen.py --firmware ESP32_GENERIC_S3-….bin --wlan wlan.json --abbild abbild.bin   (nur bauen)

wlan.json: {"name": "…", "passwort": "…"}. Ist das Programm schon auf dem Board, bleiben Einstellungen, Geheimnisse,
Zustand und WLAN-Daten (/daten) erhalten; --wlan ist dann nur für ein neues WLAN nötig.
"""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import uebersetze

# ESP32-S3 mit 16 MB Flash und 8 MB PSRAM. Firmware von https://micropython.org/resources/firmware/
FIRMWARE = "ESP32_GENERIC_S3-SPIRAM_OCT-20260824-v1.29.0.bin"
SHA256 = "ab24eadfe3ef0e6ee38834d730e648def7cd82f3fa51ee0bbc59c29a6e1bd176"
CHIP, FLASH = "esp32s3", 16 * 1024 * 1024
WEB = uebersetze.QUELLE.parent / "web"
ANFANG, BLOCK = 0x200000, 4096  # hier beginnt das Dateisystem von MicroPython, es reicht bis zum Ende des Flash
# .frozen enthält asyncio und ssl der Firmware, unsere Ersatzbibliotheken gehen vor
MAIN = b"import sys; sys.path[:] = ['/app', '.frozen']; from geraet import main; main.los()\n"


def _littlefs(bloecke, **k):
    try:
        from littlefs import LittleFS
    except ImportError:
        sys.exit("Es fehlen Pakete: python -m pip install -r requirements-aufspielen.txt")
    return LittleFS(block_size=BLOCK, block_count=bloecke, read_size=32, prog_size=32, lookahead_size=32, **k)


def oeffne(roh):
    """Das Dateisystem aus dem gelesenen Flash; None, wenn dort keines ist."""
    if not any(b"littlefs" in roh[n * BLOCK:n * BLOCK + 32] for n in (0, 1)):
        return None
    fs = _littlefs(len(roh) // BLOCK, mount=False)
    fs.context.buffer[:] = roh
    try:
        fs.mount()
    except Exception as x:
        sys.exit(f"Das Dateisystem auf dem Board ist nicht lesbar ({type(x).__name__}), darum wird nichts geschrieben. "
                 "Soll alles darauf gelöscht werden: python -m esptool --port … erase-flash")
    return fs


def lies_ordner(fs, ordner):
    """{Pfad: Inhalt} aller Dateien unter `ordner`."""
    aus = {}
    for wurzel, _, namen in fs.walk("/" + ordner):
        for name in namen:
            pfad = (wurzel + "/" + name).strip("/").replace("//", "/")
            with fs.open(pfad, "rb") as f:
                aus[pfad] = f.read()
    return aus


def baue_abbild(firmware, dateien):
    """Firmware und Dateisystem mit `dateien` ({Pfad: Inhalt}), ab Adresse 0."""
    if len(firmware) > ANFANG:
        raise ValueError("Firmware zu groß")
    fs = _littlefs((FLASH - ANFANG) // BLOCK, disk_version=0x00020000)  # das Board selbst hebt sie beim Schreiben an
    for pfad, inhalt in dateien.items():
        if "/" in pfad:
            fs.makedirs(pfad.rsplit("/", 1)[0], exist_ok=True)
        with fs.open(pfad, "wb") as f:
            f.write(inhalt)
    return firmware.ljust(ANFANG, b"\xff") + bytes(fs.context.buffer)


def programm():
    """{Pfad im ESP32: Inhalt}: frisch übersetzt, die Webseite und die Zeile, die MicroPython nach dem Einschalten ausführt."""
    with tempfile.TemporaryDirectory() as bau:
        uebersetze.uebersetze(bau)
        aus = {"app/" + p.relative_to(bau).as_posix(): p.read_bytes() for p in Path(bau).rglob("*") if p.is_file()}
    aus.update({"app/web/" + p.relative_to(WEB).as_posix(): p.read_bytes() for p in WEB.rglob("*") if p.is_file()})
    html, marke = aus["app/web/einstellungen.html"], b'<html lang="de"'
    if marke + b">" not in html:
        raise ValueError("einstellungen.html: Anfang der Seite nicht gefunden")
    aus["app/web/einstellungen.html"] = html.replace(marke + b">", marke + b' data-geraet="esp32">')  # für die Hilfetexte
    return {**aus, "main.py": MAIN}


def lege_kaputte_beiseite(daten):
    """Eine kaputte Datei mit Passwort und Zugangsdaten sperrt auf dem Board jede Anmeldung: unter anderem Namen behalten."""
    name = "daten/geheimnisse.json"
    try:
        gut = name not in daten or isinstance(json.loads(daten[name]), dict)
    except ValueError:
        gut = False
    if not gut:
        daten[name + ".kaputt"] = daten.pop(name)
        print("Die Datei mit Passwort und Zugangsdaten war beschädigt. Bitte auf der Einstellungsseite ein neues Passwort festlegen "
              "und die Schlüssel neu eintragen.")


def lies_wlan(pfad):
    """Prüft die Datei; Fehlertexte nennen nie den Inhalt."""
    try:
        d = json.loads(Path(pfad).read_text(encoding="utf-8-sig"))
        gut = isinstance(d, dict) and set(d) == {"name", "passwort"} and all(isinstance(w, str) for w in d.values()) and d["name"]
    except (OSError, ValueError):
        gut = False
    if not gut:
        raise SystemExit('Die WLAN-Datei ist nicht lesbar. Sie muss so aussehen: {"name": "…", "passwort": "…"}') from None
    return json.dumps(d, ensure_ascii=False).encode()


def _esptool(port, *args):
    ergebnis = subprocess.run([sys.executable, "-m", "esptool", "--chip", CHIP, "--port", port, "--baud", "921600", *args])
    if ergebnis.returncode:
        sys.exit("esptool ist gescheitert. Ist das Board angesteckt, der Anschluss richtig und kein anderes Programm damit "
                 "verbunden? Sonst die Taste BOOT gedrückt halten und kurz RESET drücken.")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--firmware", required=True, help="heruntergeladene Firmware (Prüfsumme wird verglichen)")
    p.add_argument("--wlan", help="JSON-Datei mit name und passwort")
    ziel = p.add_mutually_exclusive_group(required=True)
    ziel.add_argument("--port", help="Anschluss des Boards, z. B. COM5")
    ziel.add_argument("--abbild", help="nur bauen und hier ablegen")
    a = p.parse_args(argv)
    firmware = Path(a.firmware).read_bytes()
    if hashlib.sha256(firmware).hexdigest() != SHA256:
        sys.exit(f"Die Prüfsumme der Firmware stimmt nicht. Erwartet wird die Datei {FIRMWARE}, vollständig geladen.")
    daten = {"daten/wlan.json": lies_wlan(a.wlan)} if a.wlan else {}
    if a.abbild:
        Path(a.abbild).write_bytes(baue_abbild(firmware, {**programm(), **daten}))
        print("Fertig. Achtung: Das Abbild enthält die WLAN-Daten." if daten else "Fertig, ohne WLAN-Daten.")
        return
    ordner = Path(tempfile.mkdtemp(prefix="wandanzeige-"))
    abbild = ordner / "abbild.bin"
    try:
        print("Lese das Board (dauert einige Minuten) …")
        _esptool(a.port, "read-flash", hex(ANFANG), hex(FLASH - ANFANG), str(ordner / "alt.bin"))
        fs = oeffne((ordner / "alt.bin").read_bytes())
        alt = lies_ordner(fs, "daten") if fs and "daten" in fs.listdir("/") else {}
        lege_kaputte_beiseite(alt)
        print(f"Übernommen: {len(alt)} Dateien mit Einstellungen und Daten.")
        dateien = {**programm(), **alt, **daten}
        if "daten/wlan.json" not in dateien:
            sys.exit("Auf dem Board sind noch keine WLAN-Daten: bitte --wlan angeben.")
        abbild.write_bytes(baue_abbild(firmware, dateien))
    except BaseException:
        shutil.rmtree(ordner)
        raise
    try:
        print("Schreibe das Board …")
        _esptool(a.port, "write-flash", "0x0", str(abbild))
    except BaseException:  # vielleicht ist das alte Dateisystem schon gelöscht: die Daten gibt es dann nur noch hier
        (ordner / "alt.bin").unlink()
        print(f"Nicht fertig geschrieben. Das Abbild mit deinen Daten und WLAN-Daten liegt noch hier:\n{abbild}\n"
              f"Noch einmal versuchen: python -m esptool --chip {CHIP} --port {a.port} write-flash 0x0 \"{abbild}\"\nDanach den Ordner löschen.")
        raise
    shutil.rmtree(ordner)
    print("Fertig. Das Board startet jetzt von selbst. Einstellungen im Browser: http://wandanzeige.local/einstellungen\n"
          "(oder statt des Namens die IP-Adresse, sie steht in der Geräteliste des Routers).")


if __name__ == "__main__":
    main()
