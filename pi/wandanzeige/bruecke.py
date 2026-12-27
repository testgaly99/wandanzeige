"""Brücke zum Worker: hält die WebSocket-Verbindung zum Postfach und beantwortet Befehle (Vertrag V4).

Der Pi öffnet nur eine ausgehende Verbindung, also keinen Port ins Internet. Der Schlüssel geht nur
in der Kopfzeile Authorization mit und steht nie in einer Logzeile."""
import asyncio
import json
import logging
import time
from urllib.parse import urlsplit

import aiohttp

from . import befehle

log = logging.getLogger(__name__)

FEHLER_TEXT = "Das hat gerade nicht geklappt. Versuch es bitte noch einmal."
_LOKAL = {"127.0.0.1", "::1", "localhost"}
_NEU = object()  # „noch nie geprüft“


def wartezeit(versuch: int, hoechstens: float = 60.0) -> float:
    """Sekunden vor dem nächsten Verbindungsversuch: 1, 2, 4 … höchstens `hoechstens`."""
    return min(float(hoechstens), 2.0 ** min(max(versuch, 0), 30))


def pruefe_url(url: str) -> None:
    """Nur wss:// (TLS), damit der Schlüssel nie im Klartext läuft; ws:// nur zu diesem Rechner (Tests)."""
    teile = urlsplit(url)
    if (teile.scheme == "wss" and teile.hostname) or (teile.scheme == "ws" and teile.hostname in _LOKAL):
        return
    raise ValueError("Die Brücke verbindet nur über wss:// (ws:// nur zu diesem Rechner)")


async def verbinde(url, schluessel, verarbeite, ping_s=30.0, pong_frist_s=10.0, max_warte_s=60.0,
                   bei_wechsel=None) -> None:
    """Hält die Verbindung, bis die Aufgabe abgebrochen wird. `verarbeite(befehl) -> dict` liefert die
    V4-Antwort. Nach jedem Abbruch neu verbinden nach wartezeit(versuch); hielt die Verbindung mindestens
    einen Ping-Abstand, beginnt es wieder bei 1 s (so treiben sich zwei Pis nicht im Sekundentakt raus).
    `bei_wechsel(verbunden: bool)` meldet jeden Zustandswechsel einmal (True nach dem Aufbau, False vor dem
    Warten); der erste Fehlversuch meldet False. Ausnahmen darin stoppen die Brücke nicht."""
    pruefe_url(url)
    if not schluessel:
        raise ValueError("Die Brücke braucht einen Schlüssel")
    kopf = {"Authorization": f"Bearer {schluessel}"}
    versuch = 0
    zustand = None  # noch unbekannt

    def melde(verbunden):
        nonlocal zustand
        if bei_wechsel is not None and verbunden != zustand:
            try:
                bei_wechsel(verbunden)
            except Exception:
                log.exception("Brücke: Rückruf bei_wechsel fehlgeschlagen")
        zustand = verbunden

    async with aiohttp.ClientSession() as sitzung:
        while True:
            start = time.monotonic()  # nur Abstandsmessung, keine Fachzeit
            try:
                async with sitzung.ws_connect(url, headers=kopf) as ws:
                    log.info("Brücke verbunden")
                    melde(True)
                    await _halte(ws, verarbeite, ping_s, pong_frist_s)
                log.warning("Brücke getrennt")
            except aiohttp.WSServerHandshakeError as e:
                log.warning("Brücke abgelehnt (HTTP %s)", e.status)
            except Exception as e:  # jeder andere Fehler: neu verbinden statt die Brücke sterben zu lassen
                # nur Typ und Text: repr() trüge die Anfrage-Kopfzeilen mit dem Schlüssel
                log.warning("Brücke getrennt (%s: %s)", type(e).__name__, e)
            melde(False)
            if time.monotonic() - start >= ping_s:
                versuch = 0
            await asyncio.sleep(wartezeit(versuch, max_warte_s))
            versuch += 1


async def _halte(ws, verarbeite, ping_s, pong_frist_s):
    """Liest Nachrichten, bis die Verbindung endet. Daneben: "ping" alle ping_s, ohne "pong" binnen
    pong_frist_s wird geschlossen. Befehle laufen als eigene Aufgaben, damit ein langsamer Befehl
    das Lesen der Pongs nicht aufhält."""
    pong = asyncio.Event()
    laufend = set()

    async def pinge():
        while True:
            await asyncio.sleep(ping_s)
            pong.clear()
            await ws.send_str("ping")
            try:
                await asyncio.wait_for(pong.wait(), pong_frist_s)
            except asyncio.TimeoutError:
                log.warning("Brücke: kein pong binnen %s s, verbinde neu", pong_frist_s)
                await ws.close()
                return

    async def beantworte(text):
        try:
            await _beantworte(ws, text, verarbeite)
        finally:
            laufend.discard(asyncio.current_task())  # MicroPython hat kein add_done_callback

    pinger = asyncio.create_task(pinge())
    try:
        async for nachricht in ws:
            if nachricht.type != aiohttp.WSMsgType.TEXT:
                continue
            if nachricht.data == "pong":
                pong.set()
                continue
            laufend.add(asyncio.create_task(beantworte(nachricht.data)))
    finally:
        pinger.cancel()
        await asyncio.gather(pinger, return_exceptions=True)


async def _beantworte(ws, text, verarbeite):
    try:
        befehl = json.loads(text)
    except ValueError:
        befehl = None
    if not (isinstance(befehl, dict) and befehl.get("typ") == "befehl" and isinstance(befehl.get("id"), str)):
        log.warning("Brücke: unlesbare Nachricht ignoriert")
        return
    try:
        antwort = {**await verarbeite(befehl), "typ": "antwort", "id": befehl["id"]}  # id immer die des Befehls
        if not isinstance(antwort.get("sprache"), str) or not isinstance(antwort.get("ende"), bool):
            raise TypeError("Antwort ohne Text 'sprache' oder Wahrheitswert 'ende'")
    except Exception:
        log.exception("Brücke: Befehl %s fehlgeschlagen", befehl.get("intent"))
        antwort = {"typ": "antwort", "id": befehl["id"], "sprache": FEHLER_TEXT, "ende": True}
    try:
        await ws.send_json(antwort)
    except Exception as e:  # Verbindung weg: der Worker meldet nach seiner Wartezeit "zeit"
        log.warning("Brücke: Antwort nicht gesendet (%s)", type(e).__name__)


class Halter:
    """Hält die Brücke passend zu den Einstellungen des Kerns am Laufen; `aufgabe` ist die laufende oder None."""

    def __init__(self, kern, uhr, verbinde):
        self.kern, self.uhr, self._verbinde = kern, uhr, verbinde
        self._ziel, self.aufgabe = _NEU, None

    def pruefe(self):
        """Startet die Brücke, sobald Adresse und Schlüssel da sind, und startet sie neu, wenn sich beides ändert
        (Ersteinrichtung über die Einstellungsseite, ohne dass das Gerät neu starten muss)."""
        url = self.kern.einstellungen["worker_url"].strip()
        schluessel = self.kern.geheimnisse.get("pi_schluessel", "")
        ziel = (url, schluessel) if url and schluessel else None
        if ziel == self._ziel:
            return
        if url and not schluessel:
            log.warning("Brücke: Adresse eingetragen, aber kein Schlüssel")
        if self.aufgabe is not None:
            self.aufgabe.cancel()
            if ziel is None:  # beim Abbruch meldet die Brücke nichts: sonst bliebe „verbunden“ stehen
                self.kern.bruecke_gewechselt(False)
        self._ziel = ziel
        self.aufgabe = asyncio.create_task(self._lauf(*ziel)) if ziel else None

    async def _lauf(self, url, schluessel):
        try:
            await self._verbinde(url, schluessel, self._befehl, bei_wechsel=self.kern.bruecke_gewechselt)
        except Exception as x:  # z. B. unzulässige Adresse: das Programm läuft ohne Brücke weiter
            log.warning("Brücke beendet (%s)", type(x).__name__)

    async def _befehl(self, befehl):
        antwort = await befehle.verarbeite(befehl, self.kern, self.uhr())
        await self.kern.bild_jetzt(self.uhr())
        return antwort
