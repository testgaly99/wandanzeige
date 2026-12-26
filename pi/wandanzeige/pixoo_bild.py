"""Malt das Anzeige-JSON (V3) als 64×64-RGB-Bild für die Pixoo-64 (PX1). Rein: kein Netz, keine Uhr, kein Pillow.

Raster: 3×5-Schrift, 4 px je Zeichen (16 je Zeile), Zeilen Z0–Z9 ab y=2 alle 6 px, Z9 ist die Hinweiszeile.
"""
import base64
import re
import struct
import unicodedata
import zlib

import qrcode

BREITE = HOEHE = 64
ZEILEN_ABFAHRTEN = 6

WEISS = (255, 255, 255)
GRAU = (110, 110, 110)
GELB = (255, 200, 0)
ROT = (230, 30, 30)
GRUEN = (40, 200, 80)
BLAU = (80, 160, 255)
ORANGE = (255, 120, 0)
SCHWARZ = (0, 0, 0)

# D-115, höchstens 15 Zeichen (Warnrahmen)
GRUND_TEXTE = {"ausfall": "FAELLT AUS", "anschluss": "ANSCHLUSS WEG", "weg": "KEINE VERBIND."}

GLYPHEN = {zeichen: tuple(muster.split()) for zeichen, muster in {
    "0": "### #.# #.# #.# ###", "1": ".#. ##. .#. .#. ###", "2": "### ..# ### #.. ###",
    "3": "### ..# .## ..# ###", "4": "#.# #.# ### ..# ..#", "5": "### #.. ### ..# ###",
    "6": "### #.. ### #.# ###", "7": "### ..# ..# .#. .#.", "8": "### #.# ### #.# ###",
    "9": "### #.# ### ..# ###",
    "A": ".#. #.# ### #.# #.#", "B": "##. #.# ##. #.# ##.", "C": ".## #.. #.. #.. .##",
    "D": "##. #.# #.# #.# ##.", "E": "### #.. ##. #.. ###", "F": "### #.. ##. #.. #..",
    "G": ".## #.. #.# #.# .##", "H": "#.# #.# ### #.# #.#", "I": "### .#. .#. .#. ###",
    "J": "..# ..# ..# #.# .#.", "K": "#.# #.# ##. #.# #.#", "L": "#.. #.. #.. #.. ###",
    "M": "### ### #.# #.# #.#", "N": "##. #.# #.# #.# #.#", "O": ".#. #.# #.# #.# .#.",
    "P": "##. #.# ##. #.. #..", "Q": ".#. #.# #.# ##. .##", "R": "##. #.# ##. #.# #.#",
    "S": ".## #.. .#. ..# ##.", "T": "### .#. .#. .#. .#.", "U": "#.# #.# #.# #.# ###",
    "V": "#.# #.# #.# #.# .#.", "W": "#.# #.# ### ### #.#", "X": "#.# #.# .#. #.# #.#",
    "Y": "#.# #.# .#. .#. .#.", "Z": "### ..# .#. #.. ###",
    " ": "... ... ... ... ...", ":": "... .#. ... .#. ...", "+": "... .#. ### .#. ...",
    "-": "... ... ### ... ...", ".": "... ... ... ... .#.", ",": "... ... ... .#. #..", "/": "..# ..# .#. #.. #..",
    "!": ".#. .#. .#. ... .#.", "?": "##. ..# .#. ... .#.", "°": ".#. #.# .#. ... ...",
}.items()}

_UMLAUTE = str.maketrans({"Ä": "AE", "Ö": "OE", "Ü": "UE", "ẞ": "SS"})


def normalisiere(text: str) -> str:
    """Großschreibung, Umlaute ausgeschrieben, alles ohne Glyphe wird „?“."""
    gross = unicodedata.normalize("NFC", text).upper().translate(_UMLAUTE)
    return "".join(z if z in GLYPHEN else "?" for z in gross)


def kuerzel(name: str, tabelle: dict[str, str]) -> str:
    """Genau 3 Zeichen: aus der Tabelle, sonst der Anfang des Namens."""
    return normalisiere(tabelle.get(name) or name)[:3].ljust(3)


class Bild:
    def __init__(self):
        self.px = bytearray(BREITE * HOEHE * 3)

    def punkt(self, x, y, farbe):
        if 0 <= x < BREITE and 0 <= y < HOEHE:
            i = (y * BREITE + x) * 3
            self.px[i:i + 3] = bytes(farbe)

    def text(self, x, y, s, farbe, skala=1):
        for n, zeichen in enumerate(normalisiere(s)):
            links = x + n * 4 * skala
            if links >= BREITE:
                break
            for dy, reihe in enumerate(GLYPHEN[zeichen]):
                for dx, p in enumerate(reihe):
                    if p != "#":
                        continue
                    for i in range(skala):
                        for j in range(skala):
                            self.punkt(links + dx * skala + i, y + dy * skala + j, farbe)

    def rahmen(self, farbe, dicke=1):
        for y in range(HOEHE):
            for x in range(BREITE):
                if min(x, y, BREITE - 1 - x, HOEHE - 1 - y) < dicke:
                    self.punkt(x, y, farbe)

    def linie_h(self, y, farbe, x0=1, x1=63):
        for x in range(x0, x1 + 1):
            self.punkt(x, y, farbe)

    def fuelle(self, farbe):
        self.px[:] = bytes(farbe) * (BREITE * HOEHE)

    def bytes(self) -> bytes:
        return bytes(self.px)


# --- Lesen aus dem Anzeige-JSON: fehlend, None oder falscher Typ wird leer ---------------------------------

def _d(quelle, schluessel) -> dict:
    wert = quelle.get(schluessel) if isinstance(quelle, dict) else None
    return wert if isinstance(wert, dict) else {}


def _l(quelle, schluessel) -> list:
    wert = quelle.get(schluessel) if isinstance(quelle, dict) else None
    return wert if isinstance(wert, list) else []


def _s(quelle, schluessel) -> str:
    wert = (quelle or {}).get(schluessel)
    return "" if wert is None else str(wert)


def _hm(zeit: str) -> str:
    return zeit.replace(":", "")[:4]


def _status(eintrag, alt) -> tuple[str, tuple]:
    """D-06: Grün nur bei PUENKTLICH; alles Unbekannte gilt als „keine Prognose“.
    Veraltet (`alt`, R-PX-13) färbt grau, und GRAU macht die ganze Zeile grau (`_ton`)."""
    text, farbe = _status_live(eintrag)
    return text, GRAU if alt else farbe


def _status_live(eintrag) -> tuple[str, tuple]:
    status = eintrag.get("status")
    if status == "PUENKTLICH":
        return " +0", GRUEN
    if status == "VERSPAETET":
        text = _s(eintrag, "status_text") or "+?"
        return ("+99" if len(text) > 3 else text.rjust(3)), GELB
    if status == "AUSFALL":
        return "AUS", ROT
    return "  ?", GRAU


# --- Bausteine -------------------------------------------------------------------------------

def _y(zeile: int) -> int:
    return 2 + 6 * zeile


def _zeile(b, zeile, text, farbe=WEISS, x=1, breite=16):
    b.text(x, _y(zeile), normalisiere(text)[:breite], farbe)


def _mitte(b, y, text, farbe, skala=1):
    s = normalisiere(text)[:16]
    b.text((BREITE - (len(s) * 4 - 1) * skala) // 2, y, s, farbe, skala)


def _rechts(b, y, text, farbe, rand=63):
    b.text(rand - len(normalisiere(text)) * 4 + 1, y, text, farbe)


def _kopf(b, daten):
    """Z0: Uhrzeit links, rechts „MO 1.“ aus „Montag, 1. März“."""
    uhr = _d(daten, "uhr")
    _zeile(b, 0, _s(uhr, "zeit"))
    wochentag, _, rest = _s(uhr, "datum").partition(", ")
    if rest:
        _rechts(b, _y(0), f"{wochentag[:2]} {rest.split()[0]}", GRAU, rand=63)


def _veraltet(daten) -> bool:
    return bool(_d(daten, "frische").get("veraltet"))


def _hinweis(b, daten, x=1, breite=16):
    """Z9: Datenfrische vor Hinweis (Anforderung 1). Ohne gestellte Uhr ist „veraltet“ keine Störung (R-PX-2)."""
    if _veraltet(daten) and daten.get("ansicht") != "UHR_WIRD_GESTELLT":
        text = normalisiere(_s(_d(daten, "frische"), "text"))[:16].rstrip(" ,")
        if not text or len(text) > breite:  # neben dem Warnrahmen nur 15 Zeichen: nie mitten im Wort kappen
            text = "DATEN VERALTET"
    else:
        text = normalisiere(_s(daten, "hinweis"))
        if len(text) > breite:
            text = "HINWEIS IM WEB"  # die volle Meldung steht im Browser unter /anzeige
    _zeile(b, 9, text, GRAU, x, breite)


def _ton(farbe, statusfarbe) -> tuple:
    """Ohne Prognose oder veraltet ist die ganze Zeile grau."""
    return GRAU if statusfarbe == GRAU else farbe


def _fahrt(b, zeile, teile, statusfarbe):
    """Zeile aus (Text, Farbe)-Stücken nebeneinander."""
    x = 1
    for text, farbe in teile:
        s = normalisiere(text)
        b.text(x, _y(zeile), s, _ton(farbe, statusfarbe))
        x += 4 * len(s)


def _linie(eintrag) -> tuple[str, tuple]:
    name = _s(eintrag, "linie") or _s(eintrag, "art")
    return f"{normalisiere(name)[:4]:<4}", BLAU if eintrag.get("art") == "bus" else WEISS


# --- Ansichten -------------------------------------------------------------------------------

def _abfahrten(b, daten, tabelle):
    _kopf(b, daten)
    abfahrten = _d(daten, "abfahrten")
    zeilen = _l(abfahrten, "zeilen")[:ZEILEN_ABFAHRTEN]
    for n, z in enumerate(zeilen, 1):
        status, farbe = _status(z, _veraltet(daten))
        _fahrt(b, n, [_linie(z), (f"{kuerzel(_s(z, 'ziel'), tabelle)} {_hm(_s(z, 'zeit')):4} ", WEISS),
                      (status, farbe)], farbe)
    if zeilen:
        b.linie_h(_y(len(zeilen) + 1) + 2, GRAU)
    else:
        _zeile(b, 2, "KEINE DATEN" if _veraltet(daten) else "KEINE ABFAHRTEN", GRAU)
    filter_text = _s(abfahrten, "filter_text")
    if len(normalisiere(filter_text)) > 16:  # D-106: ohne Verkehrswort
        filter_text = re.sub(r"(?i)\b(bus|zug) ", "", filter_text)
    _zeile(b, len(zeilen) + (2 if zeilen else 3), filter_text, GRAU)
    _hinweis(b, daten)


def _warnung(b, daten, tabelle):
    """Rahmen rot, Zeilen 15 Zeichen ab x=2; die Minuten sind 20 px hoch und liegen neben dem Zeilenraster."""
    warnung = _d(daten, "warnung")
    keine = bool(warnung.get("keine_verbindung"))
    alt = _veraltet(daten)
    ton = GRAU if alt else WEISS
    b.rahmen(ROT)
    _zeile(b, 0, _s(_d(daten, "uhr"), "zeit"), x=2, breite=15)
    if warnung.get("plan_b_aktiv"):
        _rechts(b, _y(0), "PLAN B", ORANGE, rand=60)
    if keine:
        _mitte(b, _y(1), "!", ROT, skala=4)
        grund = GRUND_TEXTE.get(_s(warnung, "grund"), GRUND_TEXTE["weg"])
        _mitte(b, _y(5), grund, GRAU if alt else ROT)
        _mitte(b, _y(6), "SELBST PRUEFEN", ROT)
    else:
        minuten = min(max(warnung.get("los_in_min") or 0, 0), 99)
        farbe = GRAU if alt else ROT if minuten == 0 else GELB if minuten <= 5 else WEISS
        _mitte(b, _y(1), "LOS IN", ton)
        _mitte(b, 14, str(minuten), farbe, skala=4)
        _mitte(b, 36, "MIN", ton)
    abschnitte = _l(_d(warnung, "plan"), "abschnitte")
    erste = next((a for a in abschnitte if a.get("art") != "fuss"), abschnitte[0] if abschnitte else None)
    if erste:
        status, farbe = _status(erste, alt)
        # Eigene Pixelspalten statt Leerzeichen: so klebt auch „999“ oder „AUS“ in 15 Zeichen nirgends an.
        name, linienfarbe = _linie(erste)
        zeit_x = 18 if len(name.rstrip()) == 4 else 16
        for x, text, textfarbe in ((2, name, linienfarbe), (zeit_x, _hm(_s(erste, "ab")), WEISS),
                                   (zeit_x + 18, status, farbe), (50, kuerzel(_s(erste, "nach"), tabelle), WEISS)):
            b.text(x, _y(7), text, _ton(textfarbe, farbe))
    danach = str(next(iter(_l(warnung, "danach")), ""))  # D-127: nur die erste Folgefahrt
    uhrzeit = re.search(r"\d\d:\d\d", danach)
    if uhrzeit:
        farbe = ROT if "keine Verbindung" in danach and not alt else ton
        _zeile(b, 8, f"DANACH {uhrzeit[0]}", farbe, x=2, breite=15)
    elif not keine:
        _zeile(b, 8, f"GEH UM {_s(warnung, 'losgehen') or '--:--'}", ton, x=2, breite=15)
    _hinweis(b, daten, x=2, breite=15)


def _route(b, daten, tabelle):
    _kopf(b, daten)
    route = _d(daten, "route")
    _zeile(b, 1, f"NACH {kuerzel(_s(route, 'ziel'), tabelle)}")
    if _s(route, "ankunft_bis"):
        _rechts(b, _y(1), _s(route, "ankunft_bis"), WEISS)
    zeile = 2
    for name, schluessel, anzahl in (("A", "plan_a", 3), ("B", "plan_b", 2)):
        plan = _d(route, schluessel)
        if not plan:
            continue
        _zeile(b, zeile, f"{name}  LOS {_s(plan, 'losgehen')}", GRAU if _veraltet(daten) else WEISS)
        zeile += 1
        for a in _l(plan, "abschnitte")[:anzahl]:
            status, farbe = _status(a, _veraltet(daten))
            _fahrt(b, zeile, [_linie(a), (f"{_hm(_s(a, 'ab')):4} {kuerzel(_s(a, 'nach'), tabelle)} ", WEISS),
                              (status, farbe)], farbe)
            zeile += 1
    _hinweis(b, daten)


def _farbe(hexwert: str) -> tuple:
    try:
        rgb = bytes.fromhex(hexwert.removeprefix("#"))
    except ValueError:
        return WEISS
    return tuple(rgb) if len(rgb) == 3 else WEISS


def _widget(daten, art) -> dict:
    return next((_d(w, "daten") for w in _l(daten, "widgets") if w.get("art") == art and w.get("an", True)), {})


def _tag(tag: str) -> str:
    """4 Zeichen: „HEUT“, „MORG“ oder aus „Mi 13.3.“ → „MI13“."""
    if tag in ("heute", "morgen"):
        return "HEUT" if tag == "heute" else "MORG"
    wochentag, _, rest = tag.partition(" ")
    return f"{wochentag[:2]}{rest.partition('.')[0]:>2}"


def _dashboard(b, daten, tabelle):
    """Ruhebild (D-97): bis zu 4 Termine in Kalenderfarbe, Trennlinie, bis zu 3 To-dos. Nie Abfahrten."""
    _kopf(b, daten)
    for n, t in enumerate(_l(_widget(daten, "kalender"), "termine")[:4], 1):
        tag = _s(t, "tag")
        wann = (_hm(_s(t, "zeit")) if tag == "heute" else "") or _tag(tag)
        _zeile(b, n, f"{normalisiere(wann)[:4]:<4} {_s(t, 'titel')}", _farbe(_s(t, "farbe")))
    b.linie_h(_y(5) + 2, GRAU)
    for n, a in enumerate(_l(_widget(daten, "todos"), "aufgaben")[:3], 6):
        dringend = a.get("faellig") in ("heute", "\u00fcberf\u00e4llig")  # R-PX-7
        _zeile(b, n, f"{'!' if dringend else ' '} {_s(a, 'titel')}", GELB if dringend else WEISS)
    _hinweis(b, daten)


def _auswahl(b, daten, tabelle):
    auswahl = _d(daten, "auswahl")
    _kopf(b, daten)
    _zeile(b, 1, _s(auswahl, "frage"))
    for n, option in enumerate(_l(auswahl, "optionen")[:3]):
        text = normalisiere("" if option is None else str(option))
        _zeile(b, 3 + 2 * n, text)
        _zeile(b, 4 + 2 * n, text[16:].lstrip(", "), x=13, breite=13)  # Rest unter dem Namen
    _hinweis(b, daten)


def _einstellungen_qr(b, daten, tabelle):
    url = _s(_d(daten, "qr"), "url")
    if url and len(url) <= 300:  # länger passt ohnehin nie auf 64 px
        qr = qrcode.QRCode(border=0, error_correction=qrcode.constants.ERROR_CORRECT_L)
        qr.add_data(url)
        matrix = qr.get_matrix()
        skala = BREITE // len(matrix)
        if skala >= 2:
            rand = (BREITE - skala * len(matrix)) // 2
            b.fuelle(WEISS)
            for my, reihe in enumerate(matrix):
                for mx, dunkel in enumerate(reihe):
                    if dunkel:
                        for i in range(skala):
                            for j in range(skala):
                                b.punkt(rand + mx * skala + i, rand + my * skala + j, SCHWARZ)
            return
    _zeile(b, 0, "EINSTELLUNGEN")
    adresse = normalisiere(url.removeprefix("http://"))
    for n in range(8):
        _zeile(b, 2 + n, adresse[16 * n:16 * n + 16], GRAU)


def _passwort_code(b, daten, tabelle):
    _zeile(b, 0, "CODE")
    _rechts(b, _y(0), _s(_d(daten, "uhr"), "zeit"), WEISS)
    _mitte(b, 22, _s(daten, "code"), WEISS, skala=2)
    _mitte(b, _y(6), "10 MIN GUELTIG", WEISS)
    _hinweis(b, daten)


def _uhr_wird_gestellt(b, daten, tabelle):
    # Keine Uhrzeit: die Uhr ist noch nicht gestellt, der Wert wäre falsch.
    _mitte(b, _y(3), "UHR WIRD", GRAU)
    _mitte(b, _y(4), "GESTELLT", GRAU)
    _hinweis(b, daten)


_ANSICHTEN = {
    "DASHBOARD": _dashboard, "ABFAHRTEN": _abfahrten, "WARNUNG": _warnung, "ROUTE": _route, "AUSWAHL": _auswahl,
    "EINSTELLUNGEN_QR": _einstellungen_qr, "PASSWORT_CODE": _passwort_code,
    "UHR_WIRD_GESTELLT": _uhr_wird_gestellt,
}


def rendere(daten: dict, kuerzel_tabelle: dict[str, str]) -> bytes | None:
    """Ein Bild zur Ansicht in `daten`; None bei SCHLAF (das Gerät ist dann aus)."""
    ansicht = daten.get("ansicht")
    if ansicht == "SCHLAF":
        return None
    if ansicht not in _ANSICHTEN:
        daten = {**daten, "hinweis": "UNBEKANNTE SEITE"}
    b = Bild()
    _ANSICHTEN.get(ansicht, _dashboard)(b, daten, kuerzel_tabelle or {})
    return b.bytes()


def rendere_folge(daten: dict, kuerzel_tabelle: dict[str, str]) -> list[bytes] | None:
    """Alle Einzelbilder zur Ansicht: ABFAHRTEN bewegt (EB4), sonst eines; None bei SCHLAF."""
    if daten.get("ansicht") == "ABFAHRTEN":
        from .pixoo_abfahrten import zeichne  # erst hier: pixoo_abfahrten baut auf diesem Modul auf
        return zeichne(daten)
    bild = rendere(daten, kuerzel_tabelle)
    return None if bild is None else [bild]


def als_png(bild: bytes) -> bytes:
    def block(art, inhalt):
        return struct.pack(">I", len(inhalt)) + art + inhalt + struct.pack(">I", zlib.crc32(art + inhalt))

    zeilen = b"".join(b"\0" + bild[y * BREITE * 3:(y + 1) * BREITE * 3] for y in range(HOEHE))  # Filter 0
    return (b"\x89PNG\r\n\x1a\n" + block(b"IHDR", struct.pack(">IIBBBBB", BREITE, HOEHE, 8, 2, 0, 0, 0))
            + block(b"IDAT", zlib.compress(zeilen, 9)) + block(b"IEND", b""))


def als_base64(bild: bytes) -> str:
    return base64.b64encode(bild).decode("ascii")
