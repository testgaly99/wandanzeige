"""Passwort-Hash des ESP32: PBKDF2-HMAC-SHA256 (scrypt vom Pi braucht 16 MB). Läuft in CPython und MicroPython."""
import asyncio
import hashlib
import unicodedata

# Startwert. Der Härtetest am Board stellt ihn auf 1 bis 2 s je Prüfung ein, bevor jemand ein Passwort setzt: eine spätere
# Änderung macht jedes gesetzte Passwort ungültig.
RUNDEN = 5000


def auftakt(schluessel):
    """Die beiden Anfänge (innen, außen) von HMAC-SHA-256 für diesen Schlüssel."""
    if len(schluessel) > 64:
        schluessel = hashlib.sha256(schluessel).digest()
    schluessel = schluessel + bytes(64 - len(schluessel))
    return bytes(b ^ 0x36 for b in schluessel), bytes(b ^ 0x5C for b in schluessel)


def _schritte(pw, salz):
    """Liefert None nach je 100 Runden, zuletzt den Hash (32 Bytes, also ein Block)."""
    innen, aussen = auftakt(unicodedata.normalize("NFC", pw).encode())  # Handy und Laptop schreiben „ä“ sonst verschieden
    sha = hashlib.sha256
    u, summe = salz + b"\0\0\0\1", 0
    for n in range(1, RUNDEN + 1):
        u = sha(aussen + sha(innen + u).digest()).digest()
        summe ^= int.from_bytes(u, "big")
        if n % 100 == 0:
            yield None
    yield summe.to_bytes(32, "big")


def rechne(pw, salz):
    for h in _schritte(pw, salz):
        pass
    return h


async def rechne_geteilt(pw, salz):
    """Dasselbe in Schritten: dazwischen laufen Takt und Alexa weiter."""
    for h in _schritte(pw, salz):
        await asyncio.sleep(0)
    return h
