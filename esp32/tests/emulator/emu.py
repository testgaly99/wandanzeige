"""ESP32-S3 im Emulator (Espressif-QEMU) mit echter MicroPython-Firmware, gesteuert über die serielle Leitung.

Der Ordner ESP32_EMU enthält: qemu/qemu/bin/, flash.bin (Firmware, 16 MB) und pylib/ mit dem Paket littlefs-python.
"""
import binascii
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ORDNER = Path(os.environ.get("ESP32_EMU") or Path(os.environ.get("LOCALAPPDATA", ".")) / "wandanzeige-vm" / "esp32")
QEMU = ORDNER / "qemu" / "qemu" / "bin" / "qemu-system-xtensa.exe"


def fehlt():
    return [str(p) for p in (QEMU, ORDNER / "flash.bin", ORDNER / "pylib" / "littlefs") if not p.exists()]


def baue_flash(ziel, dateien):
    """Firmware plus Dateisystem mit `dateien` (Pfad im Chip -> bytes)."""
    sys.path.append(str(ORDNER / "pylib"))
    from littlefs import LittleFS
    fs = LittleFS(block_size=4096, block_count=3584, read_size=32, prog_size=32, lookahead_size=32, disk_version=0x00020000)
    for pfad, daten in dateien.items():
        if "/" in pfad:
            fs.makedirs(pfad.rsplit("/", 1)[0], exist_ok=True)
        with fs.open(pfad, "wb") as f:
            f.write(daten)
    flash = bytearray((ORDNER / "flash.bin").read_bytes())
    flash[0x200000:0x200000 + len(fs.context.buffer)] = fs.context.buffer
    ziel.write_bytes(flash)


class Emu:
    def __init__(self, flash, port, netz_port):
        self.protokoll = open(flash.with_suffix(".log"), "w")
        self.p = subprocess.Popen(
            [str(QEMU), "-display", "none", "-monitor", "none", "-machine", "esp32s3", "-m", "8M",
             "-drive", f"file={flash},if=mtd,format=raw", "-global", "driver=ssi_psram,property=is_octal,value=true",
             "-global", "driver=timer.esp32s3.timg,property=wdt_disable,value=true",
             "-serial", f"tcp:127.0.0.1:{port},server=on,wait=on", "-serial", f"tcp:127.0.0.1:{netz_port},server=on,wait=off"],
            stdout=self.protokoll, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.puffer = b""
        for _ in range(50):
            try:
                self.s = socket.create_connection(("127.0.0.1", port), 1)
                break
            except OSError:
                time.sleep(0.2)
        else:
            self.p.kill()
            raise RuntimeError("Emulator startet nicht (Port belegt?), siehe " + self.protokoll.name)
        self.s.settimeout(0.5)

    def _mehr(self):
        try:
            self.puffer += self.s.recv(65536)
        except socket.timeout:
            pass

    def bis(self, was, t=30):
        ende = time.time() + t
        while was not in self.puffer:
            if time.time() > ende:
                raise TimeoutError(f"{was!r} fehlt; Ende: {self.puffer[-900:]!r}")
            self._mehr()
        i = self.puffer.index(was) + len(was)
        r, self.puffer = self.puffer[:i], self.puffer[i:]
        return r

    def bereit(self):
        """Wartet auf den Start und wechselt in den Raw-REPL (Eingabe ohne Echo)."""
        self.bis(b">>>", 60)
        self.s.sendall(b"\r\x03\x03")
        self.bis(b">>>")
        self.s.sendall(b"\r\x01")
        self.bis(b"raw REPL; CTRL-B to exit\r\n>")

    def lauf(self, code, t=60):
        """Führt Code im Chip aus und liefert seine Ausgabe; ein Fehler im Chip wird zu AssertionError."""
        # in kleinen Stücken: die serielle Leitung hat nur einen kleinen Puffer
        self.s.sendall(b"d=b''\x04")
        self.bis(b"\x04>")
        roh = binascii.b2a_base64(code.encode())[:-1]
        for i in range(0, len(roh), 180):
            self.s.sendall(b"d+=b'" + roh[i:i + 180] + b"'\x04")
            self.bis(b"\x04>")
        self.s.sendall(b"import binascii;exec(binascii.a2b_base64(d))\x04")
        self.bis(b"OK", t)
        ausgabe = self.bis(b"\x04", t)[:-1].decode("utf-8", "replace")
        fehler = self.bis(b"\x04>", t)[:-2].decode("utf-8", "replace")
        assert not fehler, ausgabe + "\n" + fehler
        return ausgabe

    def ende(self):
        self.p.terminate()
        self.p.wait(10)
        self.s.close()
        self.protokoll.close()
