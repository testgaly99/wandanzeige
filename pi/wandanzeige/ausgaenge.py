"""Ausgänge: Handy (ntfy), Alexa-Gerät (Voice Monkey), Bildschirm an/aus.

Regeln: Jede Sende-Funktion prüft zuerst `kontingent.darf(jetzt)` und wirft nie eine Ausnahme nach
außen (Rückgabe True/False). Thema und Token stehen nie in einer Logzeile, auch nicht in Fehlertexten
von aiohttp (die enthalten die URL), darum wird nur der Ausnahme-Typ geloggt.
"""
import asyncio
import glob
import logging

import aiohttp

log = logging.getLogger(__name__)

NTFY_SERVER = "https://ntfy.sh"
VOICE_MONKEY_URL = "https://api-v3.voicemonkey.io/trigger"
VOICE_MONKEY_ANSAGE_URL = "https://api-v3.voicemonkey.io/announce"  # D-136: echter Warntext auf einem Speaker-Gerät
_FRIST = aiohttp.ClientTimeout(total=10)
_NETZFEHLER = (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError)  # ValueError: Umbruch in Kopfzeile


def _kopf(text: str) -> str:
    """Steuerzeichen (Umbruch, Tab …) werden zu Leerzeichen, sonst lehnt aiohttp die Kopfzeile ab."""
    return "".join(" " if ord(c) < 32 or ord(c) == 127 else c for c in text)


async def _sende(sitzung, name, kontingent, jetzt, **post_args) -> bool:
    if not kontingent.darf(jetzt):
        log.warning("%s: Kontingent erreicht, kein Aufruf", name)
        return False
    kontingent.zaehle(jetzt)  # ein Versuch kostet Kontingent, auch wenn er scheitert
    try:
        async with sitzung.post(timeout=_FRIST, **post_args) as antwort:
            if antwort.status >= 400:
                log.warning("%s: HTTP %s", name, antwort.status)
                return False
    except _NETZFEHLER as e:
        log.warning("%s: Fehler %s", name, type(e).__name__)  # nie str(e): enthält die URL
        return False
    return True


async def sende_handy(sitzung, thema, titel, text, wichtig, kontingent, jetzt) -> bool:
    """ntfy: POST an https://ntfy.sh/<thema>, Priorität 5 (max) bei wichtig, sonst 3 (default)."""
    return await _sende(
        sitzung, "ntfy", kontingent, jetzt,
        url=f"{NTFY_SERVER}/{thema}",
        headers={"Title": _kopf(titel), "Priority": "5" if wichtig else "3"},
        data=text.encode("utf-8"))


async def voice_monkey(sitzung, token, geraet, kontingent, jetzt, text: str | None = None) -> bool:
    """Ohne `text`: löst ein Routine-Trigger-Gerät aus (Lampen). Mit `text`: spricht ihn auf einem Speaker-Gerät
    (`/announce`, Feld `speech`, D-136). Token im Authorization-Kopf, nie in der URL."""
    return await _sende(
        sitzung, "voice_monkey", kontingent, jetzt,
        url=VOICE_MONKEY_URL if text is None else VOICE_MONKEY_ANSAGE_URL,
        headers={"Authorization": f"Bearer {token}"},
        json={"device": geraet} if text is None else {"device": geraet, "speech": text, "language": "de-DE"})


_ausgang: str | None = None  # einmal je Prozesslauf gemerkt


def ausgang_aus(text: str) -> str | None:
    """Erstes Wort der ersten DSI--Zeile (der Name hängt am Pi 5 vom Anschluss ab), sonst der ersten nicht eingerückten Zeile (z. B. Virtual-1 in der VM); sonst None."""
    zeilen = [z for z in text.splitlines() if z.strip() and not z[0].isspace()]
    for zeile in zeilen:
        if zeile.startswith("DSI-"):
            return zeile.split()[0]
    return zeilen[0].split()[0] if zeilen else None


async def _wlr_ausgabe() -> str:
    try:
        proz = await asyncio.create_subprocess_exec(
            "wlr-randr", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        aus, _ = await asyncio.wait_for(proz.communicate(), timeout=10)
    except (OSError, asyncio.TimeoutError):
        return ""
    return aus.decode("utf-8", "replace")


async def ausgang_name() -> str:
    global _ausgang
    if _ausgang is None:
        _ausgang = ausgang_aus(await _wlr_ausgabe())  # nur ein gefundener Name wird gemerkt
    return _ausgang or "DSI-1"


def bildschirm_befehl(an: bool, methode: str, ausgang: str = "DSI-1") -> list[str] | None:
    if methode == "wlr-randr":
        return ["wlr-randr", "--output", ausgang, "--on" if an else "--off"]
    if methode == "bl_power":
        # das Muster wird in schalte_bildschirm ohne Shell aufgelöst, der Wert kommt über stdin
        return ["tee", "/sys/class/backlight/*/bl_power"]
    return None  # "schwarz": die Seite zeigt Schwarz


async def schalte_bildschirm(an: bool, methode: str) -> bool:
    if methode not in ("wlr-randr", "bl_power", "schwarz"):
        log.warning("Bildschirm: unbekannte Methode %s", methode)
        return False
    befehl = bildschirm_befehl(an, methode, await ausgang_name() if methode == "wlr-randr" else "DSI-1")
    if befehl is None:
        return True
    stdin = None
    if methode == "bl_power":
        dateien = glob.glob(befehl[1])
        if not dateien:
            log.warning("Bildschirm: kein bl_power gefunden")
            return False
        befehl, stdin = [befehl[0], *dateien], b"0\n" if an else b"1\n"
    try:
        proz = await asyncio.create_subprocess_exec(
            *befehl, stdin=asyncio.subprocess.PIPE if stdin else None,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(proz.communicate(stdin), timeout=10)
    except (OSError, asyncio.TimeoutError) as e:
        log.warning("Bildschirm: %s fehlgeschlagen (%s)", methode, type(e).__name__)
        return False
    if proz.returncode != 0:
        log.warning("Bildschirm: %s endete mit %s", methode, proz.returncode)
        return False
    return True


class Attrappe:
    """Gleiche Funktionen, schreibt nur in `protokoll` (ohne Thema und Token). Für Demo und Tests."""

    def __init__(self):
        self.protokoll: list[tuple] = []

    async def sende_handy(self, sitzung, thema, titel, text, wichtig, kontingent, jetzt) -> bool:
        self.protokoll.append(("handy", titel, text, wichtig))
        return True

    async def voice_monkey(self, sitzung, token, geraet, kontingent, jetzt, text=None) -> bool:
        self.protokoll.append(("voice_monkey", geraet) if text is None else ("voice_monkey", geraet, text))
        return True

    async def schalte_bildschirm(self, an: bool, methode: str) -> bool:
        self.protokoll.append(("bildschirm", an, methode))
        return True
