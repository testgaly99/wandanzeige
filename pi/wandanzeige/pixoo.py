"""Sender für den Pixoo-64 über die lokale HTTP-Schnittstelle des Herstellers.

Regeln wie in ausgaenge.py: nie werfen; geloggt werden nur Befehlsname und Ausnahme-Typ bzw.
HTTP-Status/error_code, nie Adresse oder Token (aiohttp-Fehlertexte enthalten die URL).
"""
import asyncio
import base64
import logging
from datetime import datetime, timedelta
from pathlib import Path

import aiohttp

from wandanzeige.modelle import UTC

log = logging.getLogger(__name__)

ZEITGRENZE_S = 3                      # Startwert
RESET_NACH = 100                      # Einzelbilder bis Draw/ResetHttpGifId
PIC_SPEED_MS = 150                    # Anzeigedauer je Einzelbild einer Bewegung
HERZSCHLAG = timedelta(minutes=5)     # erneut senden, auch ohne Änderung


def adresse_aus(e: dict) -> str | None:
    p = e["pixoo"]
    ip = p["ip"]
    if not ip:
        return None
    if ":" in ip:  # IPv6 braucht in einer URL Klammern
        ip = f"[{ip}]"
    return f"http://{ip}:{p['port']}{p['pfad']}"


def _frisch(am: datetime | None, jetzt: datetime) -> bool:
    # eine zurückgestellte Uhr (negatives Alter) sendet erneut
    return am is not None and timedelta(0) <= jetzt.astimezone(UTC) - am.astimezone(UTC) < HERZSCHLAG


class Pixoo:
    def __init__(self) -> None:
        self._letztes: list[bytes] | None = None
        self._gesendet_am: datetime | None = None
        self._pic_id = 0
        self._seit_reset = 0
        self._helligkeit: int | None = None
        self._helligkeit_am: datetime | None = None  # zuletzt nach Zeit vergessen

    async def befehl(self, sitzung, adresse: str, token: str | None, daten: dict) -> dict | None:
        name = daten.get("Command")
        try:
            if token:
                daten = {**daten, "DeviceToken": int(token) if token.isdecimal() else token}
            async with sitzung.post(adresse, json=daten, allow_redirects=False,  # Token nie weiterreichen
                                    timeout=aiohttp.ClientTimeout(total=ZEITGRENZE_S)) as antwort:
                if antwort.status != 200:
                    log.warning("Pixoo %s: HTTP %s", name, antwort.status)
                    return None
                inhalt = await antwort.json(content_type=None)  # das Gerät muss den Typ nicht richtig setzen
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as e:
            log.warning("Pixoo %s: Fehler %s", name, type(e).__name__)
            return None
        # Hardware 90/92 antwortet mit error_code, Hardware 96 mit ReturnCode (P68 am Gerät 2026-12-26)
        code = inhalt.get("error_code", inhalt.get("ReturnCode")) if isinstance(inhalt, dict) else None
        if code != 0:
            if "DeviceToken is err" in str(inhalt):  # Wortlaut des Herstellers; die Antwort selbst nie loggen
                log.warning("Pixoo %s: Token fehlt oder falsch", name)
            else:
                log.warning("Pixoo %s: error_code %s", name, code if isinstance(code, int) else "unbekannt")
            return None
        return inhalt

    async def _ok(self, sitzung, adresse, token, daten) -> bool:
        if await self.befehl(sitzung, adresse, token, daten) is not None:
            return True
        self._helligkeit = None  # vielleicht war das Gerät stromlos: Helligkeit neu senden
        return False

    async def zeige(self, sitzung, adresse: str, token: str | None, bilder: list[bytes], jetzt: datetime,
                    ueberholt=lambda: False) -> bool | None:
        """Ein Bild aus Einzelbildern (eines steht still, mehrere bewegen sich). Fehlt eines, gilt nichts als gezeigt.
        `ueberholt()` wird vor jedem Einzelbild gefragt: True bricht ab, Rückgabe None (weder gezeigt noch gestört)."""
        if not _frisch(self._helligkeit_am, jetzt):  # auch wenn sich das Bild jede Minute ändert (R-PX-17)
            self._helligkeit, self._helligkeit_am = None, jetzt
        if bilder == self._letztes and _frisch(self._gesendet_am, jetzt):
            return True
        self._letztes = None  # bis zum Erfolg ist unklar, was das Gerät zeigt
        if self._pic_id == 0 or self._seit_reset + len(bilder) > RESET_NACH:
            if not await self._ok(sitzung, adresse, token, {"Command": "Draw/ResetHttpGifId"}):
                return False
            self._pic_id = self._seit_reset = 0
        self._pic_id += 1
        for n, bild in enumerate(bilder):
            if ueberholt():
                self._pic_id = 0
                return None
            if not await self._ok(sitzung, adresse, token, {
                    "Command": "Draw/SendHttpGif", "PicNum": len(bilder), "PicWidth": 64, "PicOffset": n,
                    "PicID": self._pic_id, "PicSpeed": PIC_SPEED_MS,
                    "PicData": base64.b64encode(bild).decode("ascii")}):
                self._pic_id = 0  # Reset vor dem nächsten Bild: sonst läuft ein halbes auf dem Gerät weiter
                return False
            self._seit_reset += 1
        self._letztes, self._gesendet_am = list(bilder), jetzt
        return True

    async def schalte(self, sitzung, adresse: str, token: str | None, an: bool) -> bool:
        if not await self._ok(sitzung, adresse, token, {"Command": "Channel/OnOffScreen", "OnOff": int(an)}):
            return False
        if an:
            self._letztes = self._helligkeit = None  # Bild und Helligkeit gehen danach sicher raus
        return True

    async def helligkeit(self, sitzung, adresse: str, token: str | None, wert: int) -> bool:
        if wert == self._helligkeit:
            return True
        if not await self._ok(sitzung, adresse, token, {"Command": "Channel/SetBrightness", "Brightness": wert}):
            return False
        self._helligkeit = wert
        return True

    async def summer(self, sitzung, adresse: str, token: str | None) -> bool:
        return await self._ok(sitzung, adresse, token, {
            "Command": "Device/PlayBuzzer", "ActiveTimeInCycle": 500, "OffTimeInCycle": 500, "PlayTotalTime": 1500})

    async def erreichbar(self, sitzung, adresse: str, token: str | None) -> dict | None:
        return await self.befehl(sitzung, adresse, token, {"Command": "Channel/GetAllConf"})


class PixooAttrappe(Pixoo):
    """Wie Pixoo, ohne Netz. `protokoll` enthält, was beim Gerät angekommen wäre (antwortet=False:
    nichts, alles schlägt fehl). vorschau_pfad schreibt bei jedem gesendeten Bild ein PNG (Demo)."""

    def __init__(self, antwortet: bool = True, vorschau_pfad: Path | None = None) -> None:
        super().__init__()
        self.antwortet, self.vorschau_pfad = antwortet, vorschau_pfad
        self.protokoll: list[tuple] = []
        self._ohne_renderer = False

    async def befehl(self, sitzung, adresse: str, token: str | None, daten: dict) -> dict | None:
        if not self.antwortet:
            return None
        name = daten["Command"]
        if name == "Draw/SendHttpGif":
            bild = base64.b64decode(daten["PicData"])
            self.protokoll.append(("bild", len(bild)))
            if daten["PicOffset"] == 0:
                self._schreibe_vorschau(bild)
        elif name == "Channel/OnOffScreen":
            self.protokoll.append(("an", bool(daten["OnOff"])))
        elif name == "Channel/SetBrightness":
            self.protokoll.append(("helligkeit", daten["Brightness"]))
        elif name == "Device/PlayBuzzer":
            self.protokoll.append(("summer",))
        elif name == "Channel/GetAllConf":
            self.protokoll.append(("erreichbar",))
        return {"error_code": 0}

    def _schreibe_vorschau(self, bild: bytes) -> None:
        if self.vorschau_pfad is None or self._ohne_renderer:
            return
        try:
            from wandanzeige.pixoo_bild import als_png
            self.vorschau_pfad.write_bytes(als_png(bild))
        except ImportError:
            self._ohne_renderer = True
            log.warning("Pixoo-Vorschau: Renderer fehlt, kein PNG")
        except (OSError, ValueError) as e:
            log.warning("Pixoo-Vorschau: Fehler %s", type(e).__name__)
