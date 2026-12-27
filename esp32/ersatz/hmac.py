"""Nur compare_digest; die Fassung aus micropython-lib hat es nicht, und mehr wird nicht gebraucht."""


def compare_digest(a, b):
    """Vergleicht ohne früh abzubrechen, damit die Antwortzeit nichts verrät."""
    d = len(a) ^ len(b)
    for x, y in zip(a, b):
        d |= x ^ y
    return d == 0
