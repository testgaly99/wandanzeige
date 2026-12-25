"""Programmstart der Wandanzeige (A3.1): `python -m wandanzeige [--datenordner P] [--demo [--start ISO] [--tempo N] [--port N]]`.

Verbindet die Teile: Kern (Takt alle 5 s), Server für Anzeige und Einstellungsseite, Brücke zum Worker.
Neben `demo.py` die einzige Datei, die die echte Uhr liest (PF4); alle anderen bekommen `jetzt` übergeben.
Der Server lauscht nur auf IPv4 `0.0.0.0` (Handys mit globaler IPv6-Adresse bekämen daheim sonst 403, A1.10 I2);
die Anzeige ist auf dem Pi selbst ohne Anmeldung erreichbar, aus dem Heimnetz nur mit der Passwort-Sitzung
der Einstellungsseite (`server.py`, `einstellungen_api.ist_heimnetz`).
"""
import argparse
import asyncio
import ipaddress
import logging
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from aiohttp import web

from . import ausgaenge as echte_ausgaenge
from . import befehle, bruecke, demo, einstellungen_api, server
from . import pixoo as pixoo_modul
from .kern import Kern, echte_quellen
from .modelle import BERLIN

log = logging.getLogger(__name__)

HOST = "0.0.0.0"
TAKT_S = 5.0
DEMO_TEMPO = 60.0  # Startwert: eine Sekunde echt = eine Minute simuliert
WEB_ORDNER = Path(__file__).resolve().parent.parent / "web"
STANDARD_DATENORDNER = Path.home() / ".local" / "share" / "wandanzeige"
_NEU = object()  # „Brücke noch nie geprüft“


class PortBelegt(Exception):
    """Der Port ist nicht frei (oder nicht nutzbar). Der Text ist für Menschen."""


def echte_uhr() -> datetime:
    return datetime.now(BERLIN)


def uhr_gestellt_echt(lauf=subprocess.run) -> bool:
    """True, wenn `timedatectl` die Uhr als per NTP gestellt meldet. Ohne `timedatectl` (PC) gilt sie als gestellt."""
    try:
        r = lauf(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True, text=True, timeout=5)
    except FileNotFoundError:
        return True
    except (subprocess.TimeoutExpired, OSError):
        return False
    return r.stdout.strip() == "yes"


def heim_ip() -> str:
    """IPv4-Adresse des Pi im Heimnetz, ohne Netzverkehr: Bei UDP wählt `connect` nur die Route, es geht kein Paket
    raus. Die Zieladresse ist privat und wird nie erreicht. Ohne Netz: OSError (der Kern zeigt dann einen Hinweis)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.254.254.254", 1))
        ip = s.getsockname()[0]
    if ipaddress.ip_address(ip).is_loopback or ip == "0.0.0.0":
        raise OSError("keine Heimnetz-Adresse")
    return ip


class Lauf:
    """Das laufende Programm: Kern, Server, Takt-Aufgabe und (wenn eingerichtet) die Brücke."""

    def __init__(self, kern, runner, port, uhr, uhr_gestellt_fn, takt_s, verbinde):
        self.kern, self.runner, self.port, self.uhr = kern, runner, port, uhr
        self.takte, self._uhr_fn, self._takt_s, self._verbinde = 0, uhr_gestellt_fn, takt_s, verbinde
        self._bruecke_ziel, self._bruecke = _NEU, None
        self._takt = asyncio.create_task(self._schleife())

    async def _schleife(self):
        while True:
            try:
                if not self.kern.uhr_gestellt and self._uhr_fn is not None and await asyncio.to_thread(self._uhr_fn):
                    self.kern.uhr_gestellt = True
                self._pruefe_bruecke()  # vor dem Takt: wirft der Takt immer, soll Alexa trotzdem antworten
                await self.kern.takt(self.uhr())
            except Exception as x:  # der Takt darf nie sterben; nur der Typ, Texte können Geheimnisse enthalten
                log.warning("Takt: %s", type(x).__name__)
            self.takte += 1
            await asyncio.sleep(self._takt_s)

    def _pruefe_bruecke(self):
        """Startet die Brücke, sobald Adresse und Schlüssel da sind, und startet sie neu, wenn sich beides ändert
        (Ersteinrichtung über die Einstellungsseite, ohne dass der Pi neu starten muss)."""
        url = self.kern.einstellungen["worker_url"].strip()
        schluessel = self.kern.geheimnisse.get("pi_schluessel", "")
        ziel = (url, schluessel) if url and schluessel else None
        if ziel == self._bruecke_ziel:
            return
        if url and not schluessel:
            log.warning("Brücke: Adresse eingetragen, aber kein Schlüssel")
        if self._bruecke is not None:
            self._bruecke.cancel()
            if ziel is None:  # beim Abbruch meldet die Brücke nichts: sonst bliebe „verbunden“ stehen
                self.kern.bruecke_gewechselt(False)
        self._bruecke_ziel = ziel
        self._bruecke = asyncio.create_task(self._bruecke_lauf(*ziel)) if ziel else None

    async def _bruecke_lauf(self, url, schluessel):
        try:
            await self._verbinde(url, schluessel, self._befehl, bei_wechsel=self.kern.bruecke_gewechselt)
        except Exception as x:  # z. B. unzulässige Adresse: das Programm läuft ohne Brücke weiter
            log.warning("Brücke beendet (%s)", type(x).__name__)

    async def _befehl(self, befehl: dict) -> dict:
        return await befehle.verarbeite(befehl, self.kern, self.uhr())

    async def beende(self):
        aufgaben = [t for t in (self._takt, self._bruecke) if t is not None]
        for t in aufgaben:
            t.cancel()
        await asyncio.gather(*aufgaben, return_exceptions=True)
        await self.runner.cleanup()
        await self.kern.schliesse()


async def starte(datenordner, *, quellen, ausgaenge, uhr, uhr_gestellt, uhr_gestellt_fn=None, kern_klasse=Kern,
                 host=HOST, port=None, ip_funktion=heim_ip, takt_s=TAKT_S, verbinde=bruecke.verbinde,
                 web_ordner=WEB_ORDNER, pixoo=None) -> Lauf:
    """Legt den Datenordner an, lädt den Kern, öffnet den Server (Port 0 = vom System) und startet den Takt.
    `port=None` nimmt den Port aus den Einstellungen. Ist er belegt: PortBelegt, vorher wird alles wieder geschlossen."""
    ordner = Path(datenordner)
    ordner.mkdir(parents=True, exist_ok=True)
    echter_port = []  # erst nach dem Öffnen des Servers bekannt

    def einstellungen_url() -> str:
        return f"http://{ip_funktion()}:{echter_port[0]}/einstellungen"

    kern = kern_klasse.laden(ordner, quellen, ausgaenge, uhr_gestellt, einstellungen_url=einstellungen_url, pixoo=pixoo)
    routen = einstellungen_api.routen(kern, {"geheimnisse": kern.geheimnisse_pfad, "web": web_ordner}, uhr)
    sitzung_ok = einstellungen_api.sitzungspruefer(kern.geheimnisse_pfad, uhr)
    runner = web.AppRunner(server.erstelle_app(kern, web_ordner, uhr, routen, sitzung_ok=sitzung_ok), shutdown_timeout=3)
    await runner.setup()
    gewaehlt = kern.einstellungen["port"] if port is None else port
    try:
        await web.TCPSite(runner, host, gewaehlt).start()
    except OSError:
        await runner.cleanup()
        await kern.schliesse()
        raise PortBelegt(f"Port {gewaehlt} ist schon belegt oder nicht nutzbar (läuft die Wandanzeige schon?). "
                         "Beende das andere Programm oder trage in den Einstellungen einen anderen Port ein.") from None
    echter_port.append(runner.addresses[0][1])
    return Lauf(kern, runner, echter_port[0], uhr, uhr_gestellt_fn, takt_s, verbinde)


def _iso(text):
    try:
        return demo.parse_start(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"keine ISO-Zeit: {text!r} (Beispiel: 2027-03-01T07:00)") from None


def _tempo(text):
    try:
        wert = float(text)
    except ValueError:
        wert = 0.0
    if not 0 < wert <= 10_000:
        raise argparse.ArgumentTypeError(f"keine Zahl zwischen 0 und 10000: {text!r}")
    return wert


def baue_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m wandanzeige", description="Wandanzeige für Abfahrten")
    p.add_argument("--datenordner", type=Path, help="Ordner mit Einstellungen und Zustand (Standard: ~/.local/share/wandanzeige)")
    p.add_argument("--demo", action="store_true", help="Demo mit erfundenen Daten in einem eigenen, temporären Ordner")
    p.add_argument("--start", type=_iso, help="nur mit --demo: simulierte Startzeit (ISO, ohne Zone = Berlin; Standard: jetzt)")
    p.add_argument("--tempo", type=_tempo, help=f"nur mit --demo: Beschleunigung (Standard: {DEMO_TEMPO:g})")
    p.add_argument("--port", type=int, help="nur mit --demo: Port der Demo (Standard: 8081)")
    return p


def _signale(stop: asyncio.Event):
    schleife = asyncio.get_running_loop()
    for s in (signal.SIGINT, signal.SIGTERM):  # systemd beendet mit SIGTERM
        try:
            schleife.add_signal_handler(s, stop.set)
        except (NotImplementedError, RuntimeError, ValueError):  # Windows kennt das nicht (dort: Strg+C)
            pass


async def betrieb(args, *, host=HOST, port=None, bei_bereit=None, ip_funktion=heim_ip) -> None:
    """Läuft, bis SIGTERM/Strg+C kommt (oder `bei_bereit(lauf, stop)` den `stop` setzt, nur für Tests)."""
    stop = asyncio.Event()
    _signale(stop)
    aufraeumen = None
    if args.demo:
        start, tempo = args.start or echte_uhr(), args.tempo or DEMO_TEMPO
        uhr = demo.beschleunigte_uhr(start, tempo)
        ordner = aufraeumen = Path(tempfile.mkdtemp(prefix="wandanzeige-demo-"))  # nie der echte Datenordner
        demo.bereite_datenordner(ordner, start, port=8081 if args.port is None else args.port)
        vorschau = ordner / "pixoo.png"
        log.info("Pixoo-Vorschau: %s", vorschau)
        optionen = dict(quellen=demo.DemoQuellen(uhr), ausgaenge=echte_ausgaenge.Attrappe(), uhr_gestellt=True,
                        kern_klasse=demo.DrehbuchKern, takt_s=TAKT_S / tempo,
                        pixoo=pixoo_modul.PixooAttrappe(vorschau_pfad=vorschau))
    else:
        ordner, uhr = args.datenordner or STANDARD_DATENORDNER, echte_uhr
        optionen = dict(quellen=echte_quellen(), ausgaenge=echte_ausgaenge, uhr_gestellt_fn=uhr_gestellt_echt,
                        uhr_gestellt=await asyncio.to_thread(uhr_gestellt_echt),
                        pixoo=pixoo_modul.Pixoo())
    try:
        lauf = await starte(ordner, uhr=uhr, host=host, port=port, ip_funktion=ip_funktion, **optionen)
        try:
            log.info("Wandanzeige läuft auf Port %s%s", lauf.port, " (Demo)" if args.demo else "")
            if bei_bereit is not None:
                await bei_bereit(lauf, stop)
            await stop.wait()
        finally:
            await lauf.beende()
    finally:
        if aufraeumen is not None:
            shutil.rmtree(aufraeumen, ignore_errors=True)


def main(argv=None, **kw) -> int:
    """Rückgabe = Exit-Code. `kw` (host, port, bei_bereit, ip_funktion) gehen nur Tests etwas an."""
    parser = baue_parser()
    args = parser.parse_args(argv)
    if args.demo and args.datenordner:
        parser.error("--demo nutzt immer einen eigenen Ordner und lässt den echten Datenordner in Ruhe")
    if args.port is not None and not args.demo:
        parser.error("--port gibt es nur mit --demo; das Programm nimmt seinen Port aus den Einstellungen")
    if not args.demo and (args.start or args.tempo):
        parser.error("--start und --tempo gehören zu --demo")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(betrieb(args, **kw))
    except PortBelegt as x:
        print(f"Fehler: {x}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
