"""PX1: Renderer für die Pixoo-64 (rein, ohne Netz). Goldene Bilder: PIXOO_GOLDEN=1 erzeugt sie neu."""
import random
import re
import copy
import os
import struct
from pathlib import Path

import pytest

from wandanzeige import pixoo_abfahrten
from wandanzeige import pixoo_bild as pb


def _farben_im_band(bild, zeile):
    """RGB-Tupel aller Pixel der Textzeile (2 px oben, 6 px je Zeile), ganze Breite."""
    y0 = 2 + 6 * zeile
    return {tuple(bild[i:i + 3]) for i in range(y0 * 64 * 3, (y0 + 6) * 64 * 3, 3)}


def test_glyphen_vollstaendig_und_3x5():
    for z, reihen in pb.GLYPHEN.items():
        assert len(reihen) == 5 and all(len(r) == 3 and set(r) <= {"#", "."} for r in reihen), z
    assert set("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ :+?-./!°,") <= set(pb.GLYPHEN)
    assert pb.normalisiere("a, b") == "A, B"


def test_ziffern_sind_verschieden():
    assert len({pb.GLYPHEN[z] for z in "0123456789"}) == 10


def test_normalisiere_umlaute_klein_unbekannt():
    assert pb.normalisiere("Müßiggang-Straße ✓") == "MUESSIGGANG-STRASSE ?"


def test_kuerzel_tabelle_vor_automatik():
    assert pb.kuerzel("Beispielstadt", {"Beispielstadt": "BSP"}) == "BSP"
    assert pb.kuerzel("Testdorf", {}) == "TES" and pb.kuerzel("Ö", {}) == "OE "


def test_text_am_rand_schneidet_ab_ohne_fehler():
    b = pb.Bild()
    b.text(60, 0, "ABCDEFGHIJ", pb.WEISS)
    b.text(-5, 70, "X", pb.ROT)
    assert len(b.bytes()) == 12288 and b.bytes()[:3] == b"\0\0\0"


ANSICHTEN = ["abfahrten", "warnung", "warnung_keine_verbindung", "warnung_plan_b", "zwei_warnungen", "route",
             "auswahl", "einstellungen_qr", "passwort_code", "uhr_wird_gestellt", "dashboard", "veraltet"]
GOLDEN = [a for a in ANSICHTEN if a not in ("abfahrten", "veraltet")]  # die beiden zeichnet pixoo_abfahrten


@pytest.mark.parametrize("name", GOLDEN)
def test_goldenes_bild(name, lade_fixture):
    bild = pb.rendere(lade_fixture(f"vertrag/anzeige_{name}.json"), {"Beispielstadt": "BSP", "Testdorf": "TES"})
    assert len(bild) == 12288
    gold = Path(__file__).parent / "fixtures" / "pixoo" / f"{name}.rgb"
    if os.environ.get("PIXOO_GOLDEN"):  # einmalig vom Umsetzer, danach vom Prüfer angesehen
        gold.parent.mkdir(exist_ok=True)
        gold.write_bytes(bild)
        gold.with_suffix(".png").write_bytes(pb.als_png(bild))
    assert bild == gold.read_bytes()


def test_schlaf_ergibt_kein_bild(lade_fixture):
    assert pb.rendere(lade_fixture("vertrag/anzeige_schlaf.json"), {}) is None


def test_dashboard_zeigt_termine_in_kalenderfarbe_und_todos(lade_fixture):  # D-97
    bild = pb.rendere(lade_fixture("vertrag/anzeige_dashboard.json"), {})
    assert (0x4A, 0x90, 0xD9) in _farben_im_band(bild, zeile=1)   # „Zahnarzt“ heute, Kalender 1
    assert (0xD9, 0x8A, 0x4A) in _farben_im_band(bild, zeile=2)   # „Müll rausstellen“ morgen, Kalender 2
    assert pb.GELB in _farben_im_band(bild, zeile=6)               # „Paket abholen“ heute fällig
    assert pb.WEISS in _farben_im_band(bild, zeile=7)              # „Blumen gießen“ ohne Datum


def _neu(d):
    """Erstes Einzelbild der Ansicht (Abfahrten: die neue, D-166)."""
    return pb.rendere_folge(d, {})[0]


def _farben_reihen(bild, y0, y1, x0=0):
    return {tuple(bild[(y * 64 + x) * 3:(y * 64 + x) * 3 + 3]) for y in range(y0, y1 + 1) for x in range(x0, 64)}


def test_keine_prognose_zeile_grau_nie_gruen(lade_fixture):
    bild = _neu(lade_fixture("vertrag/anzeige_abfahrten.json"))
    farben = _farben_reihen(bild, 26, 32)          # 3. Abfahrt der Fixture: KEINE_PROGNOSE
    assert not farben & {pb.GRUEN, pb.WEISS, (0, 140, 80)} and pb.GRAU in _farben_reihen(bild, 26, 32, x0=55)
    assert pb.GRUEN in _farben_reihen(bild, 1, 7)  # 1. Abfahrt: PUENKTLICH


def test_veraltet_abfahrten_nur_grau(lade_fixture):  # R-PX-13
    bild = _neu(lade_fixture("vertrag/anzeige_veraltet.json"))
    zeilen = _farben_reihen(bild, 1, 7) | _farben_reihen(bild, 18, 24) | _farben_reihen(bild, 26, 32)  # ohne Gleis
    assert not zeilen & {pb.GRUEN, pb.GELB, pb.ROT, pb.WEISS, pb.BLAU, (0, 140, 80), (0, 90, 200)}
    assert bild != _neu(lade_fixture("vertrag/anzeige_abfahrten.json"))


@pytest.mark.parametrize("frische", [None, "x", 3, [], "fehlt", {}, {"veraltet": None}, {"veraltet": 0}])
def test_frische_ohne_objekt_gilt_als_veraltet(frische, lade_fixture):
    d = lade_fixture("vertrag/anzeige_route.json")
    if frische == "fehlt":
        del d["frische"]
    else:
        d["frische"] = frische
    assert pb._veraltet(d) and _z9_zeigt(pb.rendere(d, {}), "DATEN VERALTET")


def _z9_zeigt(bild, text, x=1):
    """Zeile Z9 (ohne Warnrahmen) zeigt genau `text` in Grau."""
    soll = pb.Bild()
    soll.text(x, 56, text, pb.GRAU)
    return all(bild[(y * 64 + sp) * 3:(y * 64 + sp) * 3 + 3] == soll.bytes()[(y * 64 + sp) * 3:(y * 64 + sp) * 3 + 3]
               for y in range(56, 61) for sp in range(1, 63))


@pytest.mark.parametrize("ansicht,frische,hinweis,erwartet", [
    ("route", "Pause bis morgen", None, "PAUSE BIS MORGEN"),
    ("route", "Keine Verbindung seit 7:05, Daten veraltet", None, "KEINE VERBINDUNG"),
    ("route", None, None, "DATEN VERALTET"),
    ("route", None, "Kurz", "DATEN VERALTET"),                          # Datenfrische vor Hinweis
    ("warnung", "Keine Verbindung seit 7:05, Daten veraltet", None, "DATEN VERALTET"),  # nur 15 Zeichen Platz
])
def test_z9_veraltet(ansicht, frische, hinweis, erwartet, lade_fixture):
    d = lade_fixture(f"vertrag/anzeige_{ansicht}.json")
    d["frische"] = {"veraltet": True, "text": frische}
    d["hinweis"] = hinweis
    assert _z9_zeigt(pb.rendere(d, {}), erwartet, x=2 if ansicht == "warnung" else 1)


@pytest.mark.parametrize("hinweis,erwartet", [
    ("Sechzehn Zeichen", "SECHZEHN ZEICHEN"),
    ("Kalender „Familie“ nicht lesbar.", "HINWEIS IM WEB"),
    ("Überfällige Müll", "HINWEIS IM WEB"),  # erst ausgeschrieben zu lang
])
def test_z9_hinweis(hinweis, erwartet, lade_fixture):
    d = lade_fixture("vertrag/anzeige_route.json")
    d["hinweis"] = hinweis
    assert _z9_zeigt(pb.rendere(d, {}), erwartet)


def test_z9_uhr_wird_gestellt_nie_veraltet(lade_fixture):  # R-PX-2
    bild = pb.rendere(lade_fixture("vertrag/anzeige_uhr_wird_gestellt.json"), {})
    assert not _farben_im_band(bild, zeile=9) - {pb.SCHWARZ}


@pytest.mark.parametrize("name", [a for a in ANSICHTEN if a not in ("uhr_wird_gestellt", "einstellungen_qr")])
def test_uhrzeit_in_jeder_ansicht(name, lade_fixture):
    d = lade_fixture(f"vertrag/anzeige_{name}.json")
    d2 = copy.deepcopy(d)
    d2["uhr"]["zeit"] = "23:58"
    assert pb.rendere_folge(d, {}) != pb.rendere_folge(d2, {})


def test_robust_gegen_leere_und_lange_werte(lade_fixture):
    d = lade_fixture("vertrag/anzeige_abfahrten.json")
    d["abfahrten"]["zeilen"] = [{**d["abfahrten"]["zeilen"][0], "linie": None, "ziel": "x" * 80, "gleis": None}] * 12
    d["hinweis"] = "y" * 200
    assert len(_neu(d)) == 12288


def _nur_none(wert):
    if isinstance(wert, dict):
        return {k: (v if k in ("ansicht", "art") else _nur_none(v)) for k, v in wert.items()}
    if isinstance(wert, list):
        return [_nur_none(v) for v in wert]
    return None


@pytest.mark.parametrize("name", ANSICHTEN)
def test_wirft_nie_bei_none_und_leer(name, lade_fixture):
    d = lade_fixture(f"vertrag/anzeige_{name}.json")
    assert len(_neu(_nur_none(d))) == 12288
    assert len(_neu({"ansicht": d["ansicht"]})) == 12288


def test_unbekannte_ansicht_gibt_bild():
    assert _z9_zeigt(pb.rendere({"ansicht": "NEU", "frische": {"veraltet": False}}, {}), "UNBEKANNTE SEITE")


@pytest.mark.parametrize("minuten,farbe", [(15, pb.WEISS), (5, pb.GELB), (0, pb.ROT)])
def test_warnung_minutenfarbe(minuten, farbe, lade_fixture):
    d = lade_fixture("vertrag/anzeige_warnung.json")
    d["warnung"]["los_in_min"] = minuten
    bild = pb.rendere(d, {})
    assert tuple(bild[(20 * 64 + x) * 3:(20 * 64 + x) * 3 + 3] for x in range(8, 56)).count(bytes(farbe)) > 0


def test_qr_code_hat_weissen_grund(lade_fixture):
    bild = pb.rendere(lade_fixture("vertrag/anzeige_einstellungen_qr.json"), {})
    assert bild[:3] == bytes(pb.WEISS)


def test_qr_zu_lang_zeigt_text(lade_fixture):
    d = lade_fixture("vertrag/anzeige_einstellungen_qr.json")
    d["qr"]["url"] = "http://" + "a" * 3000
    bild = pb.rendere(d, {})
    assert bild[:3] == bytes(pb.SCHWARZ) and pb.WEISS in _farben_im_band(bild, zeile=0)


def test_als_png_kopf_und_crc():
    png = pb.als_png(bytes(12288))
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and png[12:16] == b"IHDR" and png[-8:-4] == b"IEND"
    assert struct.unpack(">II", png[16:24]) == (64, 64)


def test_als_base64():
    import base64
    assert base64.b64decode(pb.als_base64(b"abc")) == b"abc"


def test_warnung_ausfall_klebt_nicht_an_der_uhrzeit(lade_fixture):
    bild = pb.rendere(lade_fixture("vertrag/anzeige_warnung_keine_verbindung.json"), {})
    spalten_rot = [x for x in range(2, 62) if bytes(pb.ROT) in
                   [bild[(y * 64 + x) * 3:(y * 64 + x) * 3 + 3] for y in range(44, 49)]]
    spalten_weiss = [x for x in range(2, 62) if bytes(pb.WEISS) in
                     [bild[(y * 64 + x) * 3:(y * 64 + x) * 3 + 3] for y in range(44, 49)]]
    assert min(spalten_rot) - max(x for x in spalten_weiss if x < min(spalten_rot)) >= 4


@pytest.mark.parametrize("linie,status", [("999", "PUENKTLICH"), ("999", "AUSFALL"), ("RE10", "AUSFALL")])
def test_warnzeile_spalten_getrennt_und_im_rahmen(linie, status, lade_fixture):
    d = lade_fixture("vertrag/anzeige_warnung_plan_b.json")
    d["warnung"]["plan"]["abschnitte"][0].update(linie=linie, status=status)
    bild = pb.rendere(d, {})
    belegt = [any(bild[(y * 64 + x) * 3:(y * 64 + x) * 3 + 3] != bytes(3) for y in range(44, 49))
              for x in range(1, 63)]
    text = "".join("#" if b else "." for b in belegt)
    assert text[0] == "." and text[-1] == "."  # 1 px Luft zum roten Rahmen
    assert len([luecke for luecke in text.strip(".").split("#") if len(luecke) >= 3]) >= (2 if linie == "RE10" else 3)


def test_ueberfaelliges_todo_ist_gelb(lade_fixture):  # R-PX-7
    d = copy.deepcopy(lade_fixture("vertrag/anzeige_dashboard.json"))
    next(w for w in d["widgets"] if w["art"] == "todos")["daten"]["aufgaben"][0]["faellig"] = "\u00fcberf\u00e4llig"
    assert pb.GELB in _farben_im_band(pb.rendere(d, {}), zeile=6)


@pytest.mark.parametrize("name", ["route", "warnung", "warnung_plan_b", "warnung_keine_verbindung"])
def test_veraltet_nie_gruen_oder_gelb(name, lade_fixture):  # R-PX-13
    d = copy.deepcopy(lade_fixture(f"vertrag/anzeige_{name}.json"))
    d["frische"]["veraltet"] = True
    bild = pb.rendere(d, {})
    farben = {tuple(bild[(y * 64 + x) * 3:(y * 64 + x) * 3 + 3])  # Zeilen 1-8 ohne den Warnrahmen
              for y in range(8, 56) for x in range(1, 63)}
    assert not farben & {pb.GRUEN, pb.GELB, pb.BLAU}
    assert pb.ROT not in farben or name == "warnung_keine_verbindung"  # dort bleibt „SELBST PRUEFEN“ rot


@pytest.mark.parametrize("tag,erwartet", [("Mi 13.3.", "MI13"), ("Mi 3.3.", "MI 3")])
def test_termin_ab_uebermorgen_zeigt_richtigen_tag(tag, erwartet, lade_fixture):
    d = copy.deepcopy(lade_fixture("vertrag/anzeige_dashboard.json"))
    termin = next(w for w in d["widgets"] if w["art"] == "kalender")["daten"]["termine"][0]
    termin["tag"] = tag
    soll = pb.Bild()
    soll.text(1, 8, erwartet, pb.WEISS)
    bild = pb.rendere(d, {})
    for y in range(8, 14):
        for x in range(1, 17):
            i = (y * 64 + x) * 3
            assert (bild[i:i + 3] != bytes(3)) == (soll.bytes()[i:i + 3] != bytes(3)), (x, y)


def test_auswahl_gleicher_anfang_bleibt_unterscheidbar(lade_fixture):  # R-PX-14
    d = copy.deepcopy(lade_fixture("vertrag/anzeige_auswahl.json"))
    d["auswahl"]["optionen"] = ["1  Beispielstra\u00dfe, Musterhausen", "2  Beispielstra\u00dfe, Testdorf"]
    bild = pb.rendere(d, {})

    def band(zeile):
        return bild[(2 + 6 * zeile) * 192:(8 + 6 * zeile) * 192]
    assert band(4) != band(6) and band(4).strip(b"\0") and band(6).strip(b"\0")
    assert not any(bild[(y * 64 + x) * 3] for y in range(26, 31) for x in range(13))  # unter dem Namen


def _zeile_ist(bild, zeile, text, farbe, x):
    """Zeile `zeile` (innerhalb des Warnrahmens) zeigt genau `text` ab Spalte x in `farbe`."""
    soll = pb.Bild()
    soll.text(x, 2 + 6 * zeile, text, farbe)
    y0 = 2 + 6 * zeile
    return all(bild[(y * 64 + sp) * 3:(y * 64 + sp) * 3 + 3] == soll.bytes()[(y * 64 + sp) * 3:(y * 64 + sp) * 3 + 3]
               for y in range(y0, y0 + 5) for sp in range(1, 63))


def test_warnung_ohne_danach_zeigt_geh_um(lade_fixture):
    bild = pb.rendere(lade_fixture("vertrag/anzeige_warnung.json"), {})
    assert _zeile_ist(bild, 8, "GEH UM 12:09", pb.WEISS, 2)


def test_warnung_mit_danach_zeigt_danach(lade_fixture):  # D-127
    d = lade_fixture("vertrag/anzeige_zwei_warnungen.json")
    d["warnung"]["danach"].append("danach: S9 um 14:17, los in 135 Min.")  # nur der erste zählt
    assert _zeile_ist(pb.rendere(d, {}), 8, "DANACH 13:17", pb.WEISS, 2)


@pytest.mark.parametrize("alt,farbe", [(False, pb.ROT), (True, pb.GRAU)])
def test_danach_ohne_verbindung_rot(alt, farbe, lade_fixture):
    d = lade_fixture("vertrag/anzeige_zwei_warnungen.json")
    d["warnung"]["danach"] = ["danach: S9 um 12:27, keine Verbindung."]
    d["frische"]["veraltet"] = alt
    assert _zeile_ist(pb.rendere(d, {}), 8, "DANACH 12:27", farbe, 2)


@pytest.mark.parametrize("grund,text,x", [
    ("ausfall", "FAELLT AUS", 12), ("anschluss", "ANSCHLUSS WEG", 6), ("weg", "KEINE VERBIND.", 4),
    (None, "KEINE VERBIND.", 4),
])
def test_keine_verbindung_text_je_grund(grund, text, x, lade_fixture):  # D-115
    d = lade_fixture("vertrag/anzeige_warnung_keine_verbindung.json")
    d["warnung"]["grund"] = grund
    bild = pb.rendere(d, {})
    assert _zeile_ist(bild, 5, text, pb.ROT, x)
    assert _zeile_ist(bild, 6, "SELBST PRUEFEN", pb.ROT, 4)


@pytest.mark.parametrize("filter_text,erwartet", [
    ("nur Bus 999", "NUR BUS 999"), ("nur Zug S9", "NUR ZUG S9"),
    ("nur Bus 999999999", "NUR 999999999"),  # zu lang: Verkehrswort fällt weg
])
def test_filter_chip(filter_text, erwartet, lade_fixture):  # D-106
    d = lade_fixture("vertrag/anzeige_abfahrten.json")
    d["abfahrten"]["filter_text"] = filter_text
    assert pixoo_abfahrten._dritte_zeile(d) == erwartet


@pytest.mark.parametrize("hinweis,erwartet", [("Akku leer", "AKKU LEER"), ("y" * 30, "HINWEIS IM WEB")])
def test_dritte_zeile_hinweis_auch_ohne_frische(hinweis, erwartet):
    assert pixoo_abfahrten._dritte_zeile({"hinweis": hinweis}) == erwartet


def test_ohne_verkehrswort_wie_der_fruehere_regulaere_ausdruck():
    zufall = random.Random(1)
    teile = ["bus", "Bus", "ZUG", "zug", " ", " ", "x", "-", "/", "_", "9", "ü", "ß", "."]
    for _ in range(20000):
        text = "".join(zufall.choice(teile) for _ in range(zufall.randrange(8)))
        assert pixoo_abfahrten._ohne_verkehrswort(text) == re.sub(r"(?i)\b(bus|zug) ", "", text), repr(text)
