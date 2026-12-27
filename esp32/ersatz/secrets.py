import os

urandom = getattr(os, "urandom", None)  # auf dem ESP32 der Hardware-Zufall


def randbelow(n):
    """Gleichverteilt in 0 bis n-1; ohne echten Zufall bricht es ab (kein schwacher Rückfall)."""
    if urandom is None:
        raise NotImplementedError("os.urandom fehlt")
    grenze = (1 << 32) - (1 << 32) % n
    while True:
        r = int.from_bytes(urandom(4), "big")
        if r < grenze:
            return r % n


def token_bytes(n):
    if urandom is None:
        raise NotImplementedError("os.urandom fehlt")
    return urandom(n)


def token_hex(n):
    return token_bytes(n).hex()
