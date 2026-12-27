"""QR-Code für die Adresse der Einstellungsseite: Byte-Modus, Fehlerkorrektur L, Versionen 1 bis 5 (bis 106 Bytes).

Ergibt dieselbe Matrix wie das Paket qrcode, auch bei der Wahl der Maske, solange das Paket nicht ab 20 Zeichen aus Ziffern,
Großbuchstaben und „.:/“ am Stück auf eine dichtere Schreibweise wechselt (die Adresse hier hat höchstens 19).
Läuft in CPython und MicroPython.
"""
_DATEN, _KORREKTUR = (19, 34, 55, 80, 108), (7, 10, 15, 20, 26)  # Bytes je Version
_MASKEN = (lambda i, j: (i + j) % 2 == 0, lambda i, j: i % 2 == 0, lambda i, j: j % 3 == 0, lambda i, j: (i + j) % 3 == 0,
           lambda i, j: (i // 2 + j // 3) % 2 == 0, lambda i, j: i * j % 6 == 0, lambda i, j: (i * j % 2 + i * j % 3) % 2 == 0,
           lambda i, j: (i * j % 3 + (i + j) % 2) % 2 == 0)
_zuletzt = (None, None)  # ohne Passwort fragt der Kern alle 5 s nach demselben Code


def _korrektur(daten, n):
    """Reed-Solomon über GF(256)."""
    hoch, log, x = [], {}, 1
    for i in range(255):
        hoch.append(x)
        log[x] = i
        x = x << 1 ^ (0x11D if x & 128 else 0)
    g = [1]
    for i in range(n):
        g = [a ^ (hoch[(log[b] + i) % 255] if b else 0) for a, b in zip(g + [0], [0] + g)]
    rest = daten + [0] * n
    for i in range(len(daten)):
        if rest[i]:
            f = log[rest[i]]
            for j in range(1, n + 1):
                rest[i + j] ^= hoch[(log[g[j]] + f) % 255]
    return rest[len(daten):]


def _codewoerter(roh, version):
    """Kennung „Bytes“, Länge, Daten, Ende und Füllbytes, dahinter die Fehlerkorrektur."""
    n = _DATEN[version - 1]
    d = [4, len(roh) >> 4, len(roh) & 15]  # halbe Bytes
    for b in roh:
        d += [b >> 4, b & 15]
    d.append(0)
    d = [d[i] << 4 | d[i + 1] for i in range(0, len(d), 2)]
    d += [(0xEC, 0x11)[i % 2] for i in range(n - len(d))]
    return d + _korrektur(d, _KORREKTUR[version - 1])


def _grundriss(n):
    """Feste Punkte 0 oder 1; None, wo Daten hinkommen."""
    m = [[None] * n for _ in range(n)]
    for i in range(8, n - 8):
        m[i][6] = m[6][i] = 1 - i % 2
    for oben, links in ((0, 0), (0, n - 7), (n - 7, 0)):
        for r in range(-1, 8):
            for c in range(-1, 8):
                if 0 <= oben + r < n and 0 <= links + c < n:
                    abstand = max(abs(r - 3), abs(c - 3))
                    m[oben + r][links + c] = 1 if abstand in (0, 1, 3) else 0
    if n > 21:
        for r in range(-2, 3):
            for c in range(-2, 3):
                m[n - 7 + r][n - 7 + c] = 1 if max(abs(r), abs(c)) != 1 else 0
    _kennung(m, 0, 0)
    return m


def _kennung(m, bits, dunkel):
    """Fehlerkorrektur und Maske, zweimal, und der Punkt daneben."""
    n = len(m)
    for i in range(15):
        b = bits >> i & 1
        m[i if i < 6 else i + 1 if i < 8 else n - 15 + i][8] = b
        m[8][n - 1 - i if i < 8 else 7 if i == 8 else 14 - i] = b
    m[n - 8][8] = dunkel


def _strafe(zeilen, spalten, n):
    """Je kleiner, desto besser lesbar (ISO 18004), gerechnet auf ganzen Streifen statt Punkt für Punkt."""
    p, alle = 0, (1 << n) - 1
    for x in zeilen + spalten:
        for y in (x, alle ^ x):
            f = y & y >> 1 & y >> 2 & y >> 3 & y >> 4  # wo fünf gleiche Punkte beginnen
            if f:  # je Reihe von mindestens fünf: ihre Länge minus 2
                p += bin(f).count("1") + 2 * bin(f & ~(f << 1)).count("1")
        t = bin(x | 1 << n)[3:]
        if "1011101" in t:
            for muster in ("10111010000", "00001011101"):
                i = t.find(muster)
                while i >= 0:
                    p += 40
                    i = t.find(muster, i + 1)
    for a, b in zip(zeilen, zeilen[1:]):
        for x in (a & b, alle & ~(a | b)):
            p += 3 * bin(x & x >> 1).count("1")
    dunkel = sum(bin(x).count("1") for x in zeilen)
    return p + abs(20 * dunkel - 10 * n * n) // (n * n) * 10


def _streifen(breite, dunkel):
    """Eine Zeile oder Spalte, die sich nach `breite` Punkten wiederholt, als Zahl; Punkt 0 im niedrigsten Bit."""
    x = sum([1 << i for i in range(breite) if dunkel(i)])
    return sum([x << i for i in range(0, 37, breite)])


def matrix(text):
    """list[list[bool]] ohne Rand; ValueError, wenn der Text zu lang ist."""
    global _zuletzt
    if text == _zuletzt[0]:
        return _zuletzt[1]
    roh = text.encode()
    version = next((v for v in range(1, 6) if len(roh) + 2 <= _DATEN[v - 1]), None)
    if version is None:
        raise ValueError("Text zu lang für den QR-Code")
    n = 17 + 4 * version
    m, bits = _grundriss(n), "".join(bin(b | 256)[3:] for b in _codewoerter(roh, version))
    felder, hinauf = [], True  # im Zickzack von rechts unten
    for c in range(n - 1, 0, -2):
        c -= c <= 6
        for r in range(n - 1, -1, -1) if hinauf else range(n):
            felder += [(r, x) for x in (c, c - 1) if m[r][x] is None]
        hinauf = not hinauf
    # Inhalt und freie Punkte je Zeile (z) und Spalte (s) als Zahl: so maskiert ein einziges XOR den ganzen Streifen
    inhalt_z, inhalt_s, frei_z, frei_s, bestes = [0] * n, [0] * n, [0] * n, [0] * n, None
    for r, c in felder:
        frei_z[r] |= 1 << c
        frei_s[c] |= 1 << r
    for (r, c), b in zip(felder, bits):  # am Ende bleiben ein paar Punkte übrig
        m[r][c] = b == "1"
    for r, reihe in enumerate(m):
        for c, dunkel in enumerate(reihe):
            if dunkel:
                inhalt_z[r] |= 1 << c
                inhalt_s[c] |= 1 << r
    for nummer, maske in enumerate(_MASKEN):  # jede wiederholt sich nach 12 Zeilen und 6 Spalten
        muster_z = [_streifen(6, lambda c: maske(r, c)) for r in range(12)]
        muster_s = [_streifen(12, lambda r: maske(r, c)) for c in range(6)]
        zeilen = [inhalt_z[r] ^ muster_z[r % 12] & frei_z[r] for r in range(n)]
        spalten = [inhalt_s[c] ^ muster_s[c % 6] & frei_s[c] for c in range(n)]
        p = _strafe(zeilen, spalten, n)
        if bestes is None or p < bestes[0]:
            bestes = p, nummer, zeilen
    _, nummer, zeilen = bestes
    m = [[x >> c & 1 for c in range(n)] for x in zeilen]
    rest = kennung = 8 | nummer
    for _ in range(10):
        rest = rest << 1 ^ (0x537 if rest & 512 else 0)
    _kennung(m, (kennung << 10 | rest) ^ 0x5412, 1)
    m = [[bool(x) for x in reihe] for reihe in m]
    _zuletzt = text, m
    return m


def svg(text):
    """Schwarz auf Weiß mit Rand: auf der dunklen Anzeige sonst nicht lesbar."""
    m, striche = matrix(text), []
    for y, reihe in enumerate(m):
        x = 0
        while x < len(m):
            n = 0
            while x + n < len(m) and reihe[x + n]:
                n += 1
            if n:
                striche.append("M%d %dh%dv1h-%dz" % (x + 4, y + 4, n, n))
            x += n + 1
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d"><rect width="100%%" height="100%%" fill="white"/>'
            '<path fill="#000" d="%s"/></svg>' % (len(m) + 8, len(m) + 8, "".join(striche)))
