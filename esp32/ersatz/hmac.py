"""compare_digest und new() für SHA-256, mehr wird nicht gebraucht."""
import binascii

from geraet.passwort import auftakt


def compare_digest(a, b):
    """Vergleicht ohne früh abzubrechen, damit die Antwortzeit nichts verrät."""
    d = len(a) ^ len(b)
    for x, y in zip(a, b):
        d |= x ^ y
    return d == 0


class new:
    def __init__(self, schluessel, daten, art):
        innen, aussen = auftakt(schluessel)
        self._wert = art(aussen + art(innen + daten).digest()).digest()

    def hexdigest(self):
        return binascii.hexlify(self._wert).decode()
