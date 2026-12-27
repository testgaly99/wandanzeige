"""WLAN verbinden und nach jedem Abbruch wieder. Name und Passwort stehen nie im Protokoll."""
import asyncio
import logging
import os

from geraet import netz, speicher

log = logging.getLogger(__name__)
FRIST_S = 20  # so lange darf ein Verbindungsversuch dauern
OHNE_NETZ_MS = 600000  # danach startet das Gerät neu: auf manchen Boards hängt das WLAN an einem zweiten Chip
STUNDE_MS = 3600000


class Wlan:
    def __init__(self, ordner, leitung=None, neustart=None):
        """Zugangsdaten aus `ordner`/wlan.json: {"name", "passwort"}. `leitung` ersetzt im Emulator das WLAN (gleiche
        Methoden)."""
        self._daten, self._leitung, self._neustart = speicher.lies(ordner + "/wlan.json") or {}, leitung, neustart
        # Die Marke heißt: der letzte Neustart war wegen des WLANs. Ohne Netz gibt es keine Uhrzeit, darum zählt dann
        # die Laufzeit: höchstens ein solcher Neustart je Stunde, auch wenn der Router lange aus ist.
        self._marke = ordner + "/wlan_neustart.json"
        self._markiert = speicher.lies(self._marke) is not None
        self._lief = self._ohne = 0

    def steht(self):
        try:
            return self._leitung is not None and self._leitung.isconnected()
        except (OSError, RuntimeError):
            return False

    def adresse(self):
        """IP-Adresse im Heimnetz; OSError ohne Verbindung."""
        if not self.steht():
            raise OSError("kein Netz")
        return self._leitung.ifconfig()[0]

    async def halte(self):
        name, passwort = self._daten.get("name"), self._daten.get("passwort")
        if not name:
            log.error("WLAN: keine Zugangsdaten gespeichert")
            await asyncio.Event().wait()
        meldung, vorher = None, netz._ms()
        while True:
            fehler = None
            if not self.steht():
                fehler = await self._verbinde(name, passwort)
            neu = "verbunden" if self.steht() else "keine Verbindung, versuche es weiter" + (" (%s)" % fehler if fehler else "")
            if neu != meldung:
                meldung = neu
                log.warning("WLAN: %s", neu)
            dauer, vorher = netz._seit(vorher), netz._ms()
            self._zaehle(dauer)
            await asyncio.sleep(2)

    async def _verbinde(self, name, passwort):
        """Ein Versuch; liefert den Typ des Fehlers, wenn der Funkchip streikt."""
        try:
            if self._leitung is None:  # erst hier: auch das kann scheitern
                import network
                network.hostname("wandanzeige")  # im Heimnetz dann auch als wandanzeige.local zu finden
                self._leitung = network.WLAN(network.STA_IF)
            l = self._leitung
            l.active(True)
            try:
                l.disconnect()  # ein halber Versuch von vorhin ließe connect scheitern
            except (OSError, RuntimeError):
                pass
            l.connect(name, passwort)
        except (OSError, RuntimeError) as x:
            await asyncio.sleep(10)
            return type(x).__name__
        for _ in range(FRIST_S * 2):
            if self.steht():
                break
            await asyncio.sleep(0.5)

    def _zaehle(self, dauer):
        self._lief += dauer
        self._ohne = 0 if self.steht() else self._ohne + dauer
        if self._ohne >= OHNE_NETZ_MS and (not self._markiert or self._lief >= STUNDE_MS):
            log.error("WLAN: seit 10 Minuten nichts, Neustart")
            speicher.schreibe(self._marke, {"wlan": True})  # scheitert das, gibt es keinen Neustart
            if self._neustart is None:
                import machine
                machine.reset()
            else:
                self._neustart()
        elif self._markiert and self._lief >= STUNDE_MS:
            os.remove(self._marke)
            self._markiert = False
