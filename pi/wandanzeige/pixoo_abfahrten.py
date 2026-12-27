"""Die Abfahrten-Ansicht der Pixoo-64 als acht Einzelbilder (EB4). Rein: kein Netz, keine Uhr, kein Pillow.

Oben drei Abfahrten und das Gleis, unten Himmel, Berge, Uhr, Wetterbild und Losgehzeit. Wirft nie wegen Inhalten:
Fehlendes wird leer, Zeichen ohne Glyphe werden „?“.
"""
from math import cos, pi

from .himmel import palette
from .pixoo_bild import (BREITE, GELB, GRAU, GRUEN, ROT, WEISS, Bild, _d, _kurz, _l, _linie, _mitte, _s,
                         _veraltet, normalisiere)

BILDER = 8

# 4×7-Schrift, 5 px Vorschub, nur die gebrauchten Zeichen
SCHRIFT = {**{zeichen: tuple(muster.split()) for zeichen, muster in {
    "0": ".##. #..# #..# #..# #..# #..# .##.", "1": "..#. .##. ..#. ..#. ..#. ..#. .###",
    "2": ".##. #..# ...# ..#. .#.. #... ####", "3": "###. ...# ...# .##. ...# ...# ###.",
    "4": "#..# #..# #..# #### ...# ...# ...#", "5": "#### #... ###. ...# ...# #..# .##.",
    "6": ".##. #... #... ###. #..# #..# .##.", "7": "#### ...# ...# ..#. ..#. .#.. .#..",
    "8": ".##. #..# #..# .##. #..# #..# .##.", "9": ".##. #..# #..# .### ...# ...# .##.",
    "A": ".##. #..# #..# #### #..# #..# #..#", "E": "#### #... #... ###. #... #... ####",
    "I": "###. .#.. .#.. .#.. .#.. .#.. ###.", "J": "..## ...# ...# ...# #..# #..# .##.",
    "L": "#... #... #... #... #... #... ####", "M": "#..# #### #### #..# #..# #..# #..#",
    "N": "#..# ##.# ##.# #.## #.## #..# #..#", "O": ".##. #..# #..# #..# #..# #..# .##.",
    "R": "###. #..# #..# ###. #.#. #..# #..#", "S": ".### #... #... .##. ...# ...# ###.",
    "T": ".### ..#. ..#. ..#. ..#. ..#. ..#.", "U": "#..# #..# #..# #..# #..# #..# .##.",
    "V": "#..# #..# #..# #..# #.#. #.#. .#..", "Z": "#### ...# ..#. ..#. .#.. #... ####",
    ":": ".... .##. .##. .... .##. .##. ....", "+": ".... .... .#.. ###. .#.. .... ....",
    "-": ".... .... .... ###. .... .... ....", "?": ".##. #..# ...# ..#. ..#. .... ..#.",
    "°": ".#.. #.#. .#.. .... .... .... ....",
}.items()}, " ": ("..",) * 7}  # schmales Leerzeichen, damit „12 MIN LOS“ passt

PLAKETTE_ZUG, PLAKETTE_BUS, PLAKETTE_OHNE = (0, 140, 80), (0, 90, 200), (70, 70, 70)
LOS_ROT, LOS_GRUEN, LOS_OHNE = (255, 80, 70), (125, 255, 95), (190, 190, 190)

# Gleis, Zug und Bahnhof: ein Buchstabe je Pixel, „.“ ist durchsichtig
HALTE = (2, 13, 24, 35, 46)
ZUG = tuple("#####.####. #w#w#.#w#ww #####h##### #####.##### .k.k...k.k.".split())  # zwei Wagen, fährt nach rechts
BUS = tuple(".#########. #ww#ww#ww#w ########### ########### ..k.....k..".split())
BAHNHOF = tuple("..r.. .rrr. rrrrr .www. .wkw. .wkw. .wkw.".split())

HUEGEL = (3, 3, 4, 4, 5, 5, 5, 4, 4, 3, 3, 2, 2, 2, 3, 3)
SCHNEE = (235, 240, 250)
STERNE = ((43, 36), (45, 45), (62, 37))

# Hürdenläufer mit rotem Kopfband (D-172): zwei Laufschritte und der Sprung
LAEUFER = {name: tuple(muster.split()) for name, muster in {
    "schritt": "....hhh. ..rrrrr. ....kkk. ..kww... .k.wwk.. ...ssk.. ..kk.k.. .k...k..",
    "mitte": "....hhh. .r.rrrr. ....kkk. ...ww... ...wwk.. ...ss... ...kk... ...k.k..",
    "sprung": "....hhh. .rrrrrr. ....kkk. ..kwwkk. ..sww... kkk.kkkk",
}.items()}
LAEUFER_FARBEN = {"h": (110, 60, 25), "r": (255, 60, 50), "k": (255, 205, 150), "w": WEISS, "s": (255, 200, 0)}


def _muster(b, x, y, reihen, farben):
    for dy, reihe in enumerate(reihen):
        for dx, p in enumerate(reihe):
            if p != ".":
                b.punkt(x + dx, y + dy, farben[p])


def _breite(s: str) -> int:
    return sum(len(SCHRIFT[z][0]) + 1 for z in s) - 1 if s else 0


def _sicher(text: str) -> str:
    return "".join(z if z in SCHRIFT else "?" for z in text.upper())


def _schrift(b, x, y, s, farbe, rechts=False):
    """4×7-Text ab x, mit `rechts` endet er an x."""
    if rechts:
        x -= _breite(s) - 1
    for z in s:
        _muster(b, x, y, SCHRIFT[z], {"#": farbe})
        x += len(SCHRIFT[z][0]) + 1


def _zahl(quelle, schluessel):
    """Nur vernünftige Zahlen: NaN, unendlich und Riesenwerte fallen durch den Bereich und werden None."""
    wert = (quelle or {}).get(schluessel)
    return wert if isinstance(wert, (int, float)) and not isinstance(wert, bool) and -1e6 < wert < 1e6 else None


# --- Obere Hälfte ----------------------------------------------------------------------------

def _status(zeile, alt) -> tuple[str, tuple | None]:
    """D-06: Grün nur bei PUENKTLICH. Farbe None: ohne Prognose oder veraltet, die ganze Zeile ist grau."""
    status = None if alt else zeile.get("status")
    if status == "PUENKTLICH":
        return "+0", GRUEN
    if status == "VERSPAETET":
        text = _s(zeile, "status_text") or "+?"
        return ("+999" if len(text) > 4 else _sicher(text)), GELB
    if status == "AUSFALL":
        return "AUS", ROT
    return "?", None


def _abfahrt(b, y, zeile, alt):
    text, farbe = _status(zeile, alt)
    ohne = farbe is None
    linie = _linie(zeile)[0].rstrip()
    grund = PLAKETTE_OHNE if ohne else PLAKETTE_BUS if zeile.get("art") == "bus" else PLAKETTE_ZUG
    for dy in range(7):
        b.linie_h(y + dy, grund, 1, 4 * len(linie) + 1)
    b.text(2, y + 1, linie, (170, 170, 170) if ohne else WEISS)
    _schrift(b, 19, y, _sicher(_s(zeile, "zeit")[:5]), GRAU if ohne else WEISS)
    _schrift(b, 62, y, text, farbe or GRAU, rechts=True)
    if farbe == ROT:
        b.linie_h(y + 3, ROT, 0, 44)  # D-146: auch über das Linienkästchen


def _gleis(b, verlassen, bus):
    """Fünf Halte, rechts der Heimatbahnhof; `verlassen` = zuletzt verlassener Halt (0–4), None = kein Fahrzeug."""
    y = 14
    b.linie_h(y, (110, 110, 120) if bus else (120, 90, 60), 0, 63)
    for n, x in enumerate(HALTE):
        for dy in (0, 1):
            b.linie_h(y + dy, WEISS if verlassen is not None and n > verlassen else (90, 90, 90), x, x + 2)
    _muster(b, 59, y - 5, BAHNHOF, {"r": ROT, "w": (230, 210, 170), "k": (70, 30, 0)})
    if verlassen is not None:
        _muster(b, HALTE[verlassen] + 1, y - 5, BUS if bus else ZUG,
                {"#": (40, 130, 255) if bus else ROT, "w": (255, 240, 170), "k": (130, 130, 130), "h": (170, 180, 195)})


def _ohne_verkehrswort(text: str) -> str:
    """Wie re.sub(r"(?i)\b(bus|zug) ", "", text): MicroPythons re kennt weder (?i) noch \b."""
    r, i = "", 0
    while i < len(text):
        davor = text[i - 1] if i else " "
        wort = davor.lower() != davor.upper() or davor.isdigit() or davor == "_"
        if not wort and text[i:i + 4].lower() in ("bus ", "zug "):
            i += 4
        else:
            r += text[i]
            i += 1
    return r


def _dritte_zeile(daten) -> str:
    """Hinweis vor Filter (D-106), sonst leer."""
    if _s(daten, "hinweis").strip():
        return _kurz(_s(daten, "hinweis"))  # „veraltet“ steht unten
    text = _s(_d(daten, "abfahrten"), "filter_text").strip()
    if len(normalisiere(text)) > 16:  # D-106: ohne Verkehrswort
        text = _ohne_verkehrswort(text)
    return normalisiere(text)[:16]


def sichtbare_zeilen(daten) -> int:
    """So viele Abfahrten sind zu sehen: Hinweis oder Filter belegt den Platz der dritten."""
    return 2 if _dritte_zeile(daten) else 3


def _oben(b, daten, alt):
    dritte = _dritte_zeile(daten)
    zeilen = [z if isinstance(z, dict) else {} for z in _l(_d(daten, "abfahrten"), "zeilen")[:sichtbare_zeilen(daten)]]
    for y, zeile in zip((1, 18, 26), zeilen):
        _abfahrt(b, y, zeile, alt)
    if zeilen:
        position = zeilen[0].get("position")
        gueltig = not alt and type(position) is int and 0 <= position < len(HALTE)
        _gleis(b, position if gueltig else None, zeilen[0].get("art") == "bus")
    else:
        _mitte(b, 12, "KEINE DATEN" if alt else "KEINE ABFAHRTEN", GRAU)
    if dritte:
        b.text(1, 27, dritte, GRAU)


# --- Untere Hälfte ---------------------------------------------------------------------------

def _landschaft(b, daten, lage) -> float:
    """Himmel und Berge; liefert die Sonnenhöhe."""
    himmel = _d(daten, "himmel")
    hoehe = _zahl(himmel, "hoehe")
    hoehe = 20 if hoehe is None else hoehe  # ohne Himmel: Tag
    oben, unten, berge, kurve = palette(hoehe, himmel.get("vormittag") is not False, lage)
    for y in range(34, 64):
        t = ((y - 34) / 29) ** kurve
        b.linie_h(y, tuple(round(o + (u - o) * t) for o, u in zip(oben, unten)), 0)
    for x in range(BREITE):
        gipfel = 64 - HUEGEL[x // 2 % 16]
        for y in range(gipfel, 64):
            b.punkt(x, y, SCHNEE if lage == "schnee" and y < gipfel + 2 else berge)
    return hoehe


def _los(daten, alt) -> tuple[str, tuple]:
    if alt:
        return "VERALTET", GELB
    los = _d(_d(daten, "abfahrten"), "los")
    minuten = _zahl(los, "min")
    if minuten is None:
        return "", WEISS
    minuten = int(minuten)
    text = f"{minuten} MIN LOS" if minuten >= 1 else "JETZT LOS" if minuten >= -1 else "RUN"
    if los.get("prognose") is not True:
        return text, LOS_OHNE
    return text, LOS_GRUEN if minuten >= 10 else GELB if minuten >= 5 else LOS_ROT


def _unten_text(b, daten, alt) -> int | None:
    """Losgehzeit und Temperatur; liefert die letzte Spalte der Hürdenstrecke, ohne Läufer None."""
    los, farbe = _los(daten, alt)
    los = _sicher(los)
    if los:
        _schrift(b, 1, 50, los, farbe)
    ende = 47
    temp = _zahl(_d(daten, "wetter"), "temp")
    if temp is not None:
        frei_ab = _breite(los) + 2 if los else 1  # 1 px frei neben der Losgehzeit
        for text in (f"{round(temp)}°", f"{round(temp)}"):
            links = 62 - _breite(text) + 1
            if links >= frei_ab:
                _schrift(b, links, 50, text, WEISS)
                ende = min(ende, links - 2)
                break
    return ende if los == "RUN" else None


def _huerdenlauf(b, t, x1):
    """Der Läufer bleibt stehen, die Hürde läuft auf ihn zu; nach acht Einzelbildern beginnt es nahtlos von vorn."""
    huerde = 46 - 4 * t
    for dx, dy, farbe in ((0, 0, ROT), (1, 0, WEISS), (2, 0, ROT), (0, 1, WEISS), (2, 1, WEISS), (0, 2, WEISS),
                          (2, 2, WEISS)):
        if 17 <= huerde + dx <= x1:
            b.punkt(huerde + dx, 54 + dy, farbe)
    art = ("schritt", "mitte", "schritt", "sprung", "sprung", "sprung", "mitte", "schritt")[t]
    _muster(b, 26, (48, 47, 48)[t - 3] if art == "sprung" else 49, LAEUFER[art], LAEUFER_FARBEN)


# --- Wetterbilder 11×11: Stil 1, Schnee und Hagel Stil 9 (D-149) --------------------------------

SONNE, STRAHL, HELL, SCHATTEN = (255, 190, 0), (255, 110, 0), (235, 240, 245), (150, 165, 185)
DUNKEL, DUNKEL2, TROPFEN, BLITZ = (120, 130, 155), (75, 85, 110), (70, 150, 255), (255, 235, 60)
MOND, AUGE, EIS = (245, 235, 170), (60, 30, 0), (170, 225, 255)

GROSS = ("...###.....", "..#####.##.", ".#########.", "###########", ".hhhhhhhhh.")
KLEIN = ("..###...", ".######.", "########", ".hhhhhh.")
BLITZFORM = ("..##", ".##.", "####", ".##.", "##..", "#...")
SCHNEEMANN = ("....sss....", "...sssss...", "....www....", "...wkwkw...", "....woo....", "...rrrrr...",
              "..wwwwwww..", "..wwwkwww..", "..wwwwwww..", "...wwwww...")
HAUS = ("....rrr....", "..rrrrrrr..", "rrrrrrrrrrr", ".wwwwwwwww.", ".wggwwwkkw.", ".wggwwwkkw.")
FARBTAFEL = {"w": (235, 235, 240), "s": (90, 80, 90), "r": (225, 40, 50), "k": (30, 25, 40),
             "o": (255, 130, 0), "g": (255, 210, 70)}


class _Kachel(dict):
    """{(x, y): Farbe} im 11×11-Feld."""

    def punkt(self, x, y, farbe):
        if 0 <= x < 11 and 0 <= y < 11:
            self[x, y] = farbe

    def linie(self, x0, x1, y, farbe):
        for x in range(x0, x1 + 1):
            self.punkt(x, y, farbe)

    def scheibe(self, cx, cy, r, farbe):
        for x in range(cx - r, cx + r + 1):
            for y in range(cy - r, cy + r + 1):
                if (x - cx) ** 2 + (y - cy) ** 2 <= r * r + r * 0.7:
                    self.punkt(x, y, farbe)


def _wolke(k, x, y, form=GROSS, hell=HELL, schatten=SCHATTEN):
    _muster(k, x, y, form, {"#": hell, "h": schatten})


def _strahlen(k, cx, cy, r, t):
    """Gerade und schräge Strahlen leuchten abwechselnd auf: die Sonne scheint."""
    gerade = t % 4 < 2
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        k.punkt(cx + dx * (r + 1), cy + dy * (r + 1), STRAHL)
        if gerade:
            k.punkt(cx + dx * (r + 2), cy + dy * (r + 2), STRAHL)
    for dx, dy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
        k.punkt(cx + dx * r, cy + dy * r, STRAHL)
        if not gerade:
            k.punkt(cx + dx * (r + 1), cy + dy * (r + 1), STRAHL)


def _gesicht(k, x, y, t, froh=False, farbe=AUGE):
    """Augen bei x und x+4, Mund darunter; einmal je Durchlauf blinzelt es."""
    if t != 6:
        k.punkt(x, y, farbe)
        k.punkt(x + 4, y, farbe)
    if froh:
        k.linie(x + 1, x + 3, y + 3, farbe)
        k.punkt(x, y + 2, farbe)
        k.punkt(x + 4, y + 2, farbe)
    else:
        k.punkt(x + 2, y + 1, farbe)


def _tropfen(k, t, spalten=((1, 0), (3, 4), (5, 1), (7, 6), (9, 3), (3, 0), (7, 2), (1, 5))):
    for x, versatz in spalten:
        p = (t + versatz) % 8
        for n in range(2):
            if p >= n:
                k.punkt(x, 5 + p - n, TROPFEN)


def _symbol(lage, t) -> dict:
    """Bewegtes Wetterbild zum Einzelbild t (0–7); unbekannte Lage bleibt leer."""
    k = _Kachel()
    pendel = (0, 0, 1, 1, 1, 1, 0, 0)[t]
    if lage == "sonne":
        _strahlen(k, 5, 5, 3, t)
        k.scheibe(5, 5, 3, SONNE)
        _gesicht(k, 3, 4, t, froh=True)
    elif lage == "heiter":
        _strahlen(k, 7, 3, 2, t)
        k.scheibe(7, 3, 2, SONNE)
        _wolke(k, pendel, 6, KLEIN)
        _gesicht(k, 1 + pendel, 7, t)
    elif lage == "wolken":
        _wolke(k, 4 - 2 * pendel, 1, ("..##...", ".####.#", "#######", ".hhhhh."), DUNKEL, DUNKEL2)
        _wolke(k, 0, 4)
        _gesicht(k, 3, 6, t)
    elif lage == "nebel":
        _wolke(k, 0, 0)
        _gesicht(k, 3, 2, t)
        weg = (0, 1, 2, 3, 3, 2, 1, 0)[t]  # Streifen wandern gegenläufig hin und her
        for n, y in enumerate((6, 8, 10)):
            x = weg if n % 2 else 3 - weg
            k.linie(x, x + 7, y, HELL if n % 2 else SCHATTEN)
    elif lage in ("regen", "gewitter"):
        dunkel = lage == "gewitter"
        if dunkel:
            _tropfen(k, t, ((1, 0), (9, 4), (2, 5), (8, 1)))
            if t in (0, 1, 3, 4):
                _muster(k, 4, 5, BLITZFORM, {"#": WEISS if t == 0 else BLITZ})
        else:
            _tropfen(k, t)
        _wolke(k, 0, 0, hell=DUNKEL if dunkel else HELL, schatten=DUNKEL2 if dunkel else SCHATTEN)
        _gesicht(k, 3, 2, t, farbe=(20, 10, 10))
    elif lage == "schnee":
        schwung = (0, 1, 0, -1)[t // 2]
        for x, versatz, seite in ((0, 0, -schwung), (10, 2, -schwung)):
            for y in range(11):
                if (y - t // 2 - versatz) % 4 == 0:
                    k.punkt(x + seite, y, EIS)
        _muster(k, 0, 1, SCHNEEMANN, FARBTAFEL)
    elif lage == "hagel":
        _muster(k, 0, 5, HAUS, FARBTAFEL)
        for x, versatz, dach in ((1, 0, 5), (5, 3, 3), (9, 6, 5)):
            p = (t + versatz) % 8
            y = (0, dach // 2, dach, dach - 1, dach - 2, dach - 1)[p] if p < 6 else -1
            k.punkt(x + (p > 3) * (1 if x > 4 else -1), y, EIS)
    return k


def _mond(phase) -> dict:
    """Mond in seiner Phase: zunehmend ist rechts hell, abnehmend links; der Rest bleibt schwach sichtbar."""
    px = {}
    for y, halb in zip(range(-4, 5), (1, 3, 3, 4, 4, 4, 3, 3, 1)):  # halbe Breite der Scheibe je Reihe
        grenze = cos(2 * pi * phase) * (halb + 0.5)
        for x in range(-halb, halb + 1):
            hell = x > grenze if phase < 0.5 else x < -grenze
            px[5 + x, 5 + y] = MOND if hell else (48, 54, 92)
    return px


def _finsternis(lauf) -> dict:
    """0 = Vollmond vor dem Schatten, 0.5 = total (kupferrot), 1 = vorbei; der Erdschatten zieht nach rechts."""
    px = _mond(0.5)
    mitte = -16 + 32 * lauf  # Schattenmitte relativ zur Mondmitte
    total = abs(mitte) <= 7
    for x, y in px:
        dx, dy = x - 5, y - 5
        if (dx - mitte) ** 2 + dy * dy <= 11.5 ** 2:
            px[x, y] = (235 - 14 * (dx + 4), 95 - 9 * (dx + 4), 45 - 3 * (dx + 4)) if total else (95, 30, 30)
    return px


# --- Zusammensetzen --------------------------------------------------------------------------

def zeichne(daten: dict) -> list[bytes]:
    """Acht Bilder zu 12.288 Byte; bewegt sich nichts, nur eines."""
    for bilder in zeichne_schritte(daten):
        pass
    return bilder


def zeichne_schritte(daten: dict):
    """Wie `zeichne`, in kurzen Schritten; das Ergebnis ist der letzte gelieferte Wert."""
    alt = _veraltet(daten)
    lage = _d(daten, "wetter").get("lage")
    lage = lage if isinstance(lage, str) else None

    fest = Bild()  # alles, was stillsteht, nur einmal
    _oben(fest, daten, alt)
    yield []
    hoehe = _landschaft(fest, daten, lage)
    yield []
    fest.text(1, 37, _s(_d(daten, "uhr"), "zeit"), WEISS, 2)
    huerde_bis = _unten_text(fest, daten, alt)

    klar = lage in ("sonne", "heiter")
    mond = None
    if klar and hoehe < 0:
        himmel = _d(daten, "himmel")
        lauf, phase = _zahl(himmel, "finsternis"), _zahl(himmel, "mond")
        mond = _finsternis(lauf) if lauf is not None else _mond(phase) if phase is not None else {}

    bilder = []
    for t in range(BILDER):
        b = Bild()
        b.px[:] = fest.px
        if klar and hoehe <= -8:
            for n, (x, y) in enumerate(STERNE):
                b.punkt(x, y, (190, 200, 230) if (t + n * 3) % 8 < 5 else (90, 105, 165))
        for (x, y), farbe in (mond if mond is not None else _symbol(lage, t)).items():
            b.punkt(49 + x, 36 + y, farbe)
        if huerde_bis is not None:
            _huerdenlauf(b, t, huerde_bis)
        bilder.append(b.bytes())
        yield bilder
    yield bilder[:1] if len(set(bilder)) == 1 else bilder
