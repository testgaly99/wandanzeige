"""Helfer, die der Übersetzer in den Code setzt, wo MicroPython sich anders verhält als CPython."""
import asyncio
import json
import os
import time

TimeoutError = asyncio.TimeoutError  # den eingebauten Namen gibt es dort nicht
FEHLT = object()  # „Argument nicht angegeben“ in den erzeugten __init__
# shortcut: ganze Sekunden, springt mit der Uhr; reicht der Brücke (hielt die Verbindung 30 s?) und der Demo
monotonic = time.time


class Counter(dict):
    def __getitem__(self, k):
        return self.get(k, 0)


def sortiert(x, key=None, reverse=False):
    """sorted() ist dort nicht stabil: die Stellung in der Liste entscheidet bei Gleichstand."""
    x = list(x)
    k = x if key is None else [key(y) for y in x]
    s = -1 if reverse else 1
    return [x[i] for i in sorted(range(len(x)), key=lambda i: (k[i], s * i), reverse=reverse)]


def dicts(*teile):
    r = {}
    for d in teile:
        r.update(d)
    return r


def liste(*teile):
    r = []
    for t in teile:
        r.extend(t)
    return r


def tupel(*teile):
    return tuple(liste(*teile))


def menge(*teile):
    return set(liste(*teile))


def dumps(x, sort_keys=False):
    """json.dumps kennt dort kein sort_keys; der Kern vergleicht damit, ob er speichern muss."""
    if not sort_keys:
        return json.dumps(x)
    if isinstance(x, dict):
        return "{" + ", ".join(json.dumps(str(k)) + ": " + dumps(x[k], True) for k in sorted(x)) + "}"
    if isinstance(x, (list, tuple)):
        return "[" + ", ".join(dumps(v, True) for v in x) + "]"
    return json.dumps(x)


def enum(klasse, namen):
    for n in namen:
        glied = object.__new__(klasse)
        glied.name, glied.value = n, getattr(klasse, n)
        setattr(klasse, n, glied)


def ersetze(von, nach):
    os.rename(str(von), str(nach))  # ersetzt auch ein vorhandenes Ziel; Path kennt rename dort nicht


def strftime(d, f):
    for zeichen, feld, breite in (("%Y", "year", 4), ("%m", "month", 2), ("%d", "day", 2), ("%H", "hour", 2),
                                  ("%M", "minute", 2), ("%S", "second", 2)):
        if zeichen in f:
            f = f.replace(zeichen, rjust(str(getattr(d, feld)), breite, "0"))
    if "%" in f:
        raise ValueError("strftime: unbekanntes Zeichen in " + f)
    return f


# upper()/lower() ändern dort nur ASCII. shortcut: nur Latin-1 (à bis þ), reicht für deutsche und westliche Namen
def upper(s):
    return "".join(chr(ord(z) - 32) if "\xe0" <= z <= "\xfe" and z != "\xf7" else "SS" if z == "ß" else z.upper()
                   for z in s)


def lower(s):
    return "".join(chr(ord(z) + 32) if "\xc0" <= z <= "\xde" and z != "\xd7" else "ß" if z == "ẞ" else z.lower()
                   for z in s)


def casefold(s):
    return lower(s).replace("ß", "ss")


def translate(s, tabelle):
    """Gegenstück zu str.maketrans(dict): die Tabelle bleibt das dict mit Zeichen als Schlüssel."""
    return "".join(tabelle.get(z, z) for z in s)


def ljust(s, n, z=" "):
    return s + z * (n - len(s))


def rjust(s, n, z=" "):
    return z * (n - len(s)) + s


def zfill(s, n):
    return s[:1] + rjust(s[1:], n - 1, "0") if s[:1] in ("+", "-") else rjust(s, n, "0")


def isdecimal(s):
    return bool(s) and all(z in "0123456789" for z in s)  # isdecimal() fehlt dort


def isprintable(s):
    """Hält Steuerzeichen, Zeilenumbrüche und unsichtbare Zeichen fern. shortcut: nicht die ganze Unicode-Tabelle; gebraucht
    wird es für Zugangsdaten, die in Kopfzeilen landen."""
    return not any(z < " " or "\x7f" <= z <= "\xa0" or z == "\xad" or "\u2000" <= z <= "\u200f" or "\u2028" <= z <= "\u202f"
                   or "\u205f" <= z <= "\u206f" or "\ud800" <= z <= "\uf8ff" or z in "\u1680\u3000\ufeff" for z in s)


def removeprefix(s, p):
    return s[len(p):] if s.startswith(p) else s


def removesuffix(s, p):
    return s[:-len(p)] if p and s.endswith(p) else s
