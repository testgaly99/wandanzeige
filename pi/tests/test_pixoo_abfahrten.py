"""EB4: Zeichner der Abfahrten-Ansicht. Goldene Bilder: PIXOO_GOLDEN=1 erzeugt sie neu."""
import os
import zlib
from pathlib import Path

import pytest

from wandanzeige import pixoo_abfahrten as pa
from wandanzeige import pixoo_bild as pb

HAUT = bytes((255, 205, 150))  # nur der Hürdenläufer hat diese Farbe


@pytest.fixture
def daten(lade_fixture):
    def bauen(**aenderungen):
        d = lade_fixture("vertrag/anzeige_abfahrten.json")
        d.update(aenderungen)
        return d
    return bauen


@pytest.fixture
def texte(monkeypatch):
    """Zeichnet jeden Text als (Kasten, Text) auf: 4×7 über `_schrift`, 3×5 über `Bild.text`."""
    liste = []
    schrift, klein = pa._schrift, pb.Bild.text

    def neu_schrift(b, x, y, s, farbe, rechts=False):
        breite = pa._breite(s)
        links = x - breite + 1 if rechts else x
        liste.append(((links, y, links + breite - 1, y + 6), s))
        schrift(b, x, y, s, farbe, rechts)

    def neu_klein(self, x, y, s, farbe, skala=1):
        if s:
            liste.append(((x, y, x + (4 * len(s) - 1) * skala - 1, y + 5 * skala - 1), s))
        klein(self, x, y, s, farbe, skala)

    monkeypatch.setattr(pa, "_schrift", neu_schrift)
    monkeypatch.setattr(pb.Bild, "text", neu_klein)
    return liste


def _pixel(bild, x, y):
    return tuple(bild[(y * 64 + x) * 3:(y * 64 + x) * 3 + 3])


def _farben(bild, y0, y1, x0=0, x1=63):
    return {_pixel(bild, x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)}


def _pruefe_kaesten(texte):
    for n, (a, s) in enumerate(texte):
        assert a[0] >= 0 and a[1] >= 0 and a[2] < 64 and a[3] < 64, f"„{s}“ läuft über den Rand: {a}"
        for b, t in texte[n + 1:]:
            frei = a[0] > b[2] + 1 or a[2] < b[0] - 1 or a[1] > b[3] + 1 or a[3] < b[1] - 1
            assert frei, f"„{s}“ und „{t}“ sind dichter als 1 px"


def _gold_daten(daten, name):
    d = daten()
    zeilen = d["abfahrten"]["zeilen"]
    if name in ("tag", "bus"):
        for z in zeilen:
            z["position"] = 2
    if name == "bus":
        d["abfahrten"]["zeilen"] = zeilen[2:] + zeilen[:2]
    if name == "morgen":
        d["himmel"].update(hoehe=0, vormittag=True)
    if name == "abend":
        d["himmel"].update(hoehe=0, vormittag=False)
    if name == "nacht":
        d["himmel"].update(hoehe=-20, vormittag=False)
    if name in ("regen", "schnee"):
        d["wetter"] = {"lage": name, "temp": -2 if name == "schnee" else 8}
    if name == "veraltet":
        d["frische"] = {"stand": "06:40", "veraltet": True, "text": "Stand 06:40"}
    return d


@pytest.mark.parametrize("name", ["tag", "morgen", "abend", "nacht", "regen", "schnee", "bus", "veraltet"])
def test_goldenes_bild(name, daten):
    bild = pa.zeichne(_gold_daten(daten, name))[0]
    assert len(bild) == 12288
    gold = Path(__file__).parent / "fixtures" / "pixoo" / f"abfahrten_{name}.rgb"
    if os.environ.get("PIXOO_GOLDEN"):
        gold.write_bytes(bild)
        gold.with_suffix(".png").write_bytes(pb.als_png(bild))
    assert bild == gold.read_bytes()


@pytest.mark.parametrize("minuten, soll", [(7, "7 MIN LOS"), (0, "JETZT LOS"), (-1, "JETZT LOS"), (-2, "RUN"),
                                           (-4, "RUN"), (None, None)])
def test_los_texte(minuten, soll, daten, texte):
    d = daten()
    d["abfahrten"]["los"] = {"min": minuten, "prognose": True}
    pa.zeichne(d)
    unten = [s for (kasten, s) in texte if kasten[0] == 1 and kasten[1] == 50]
    assert unten == ([soll] if soll else [])


@pytest.mark.parametrize("minuten, farbe", [(10, (125, 255, 95)), (9, pb.GELB), (5, pb.GELB), (4, (255, 80, 70)),
                                            (-2, (255, 80, 70))])
def test_los_farben(minuten, farbe, daten):
    d = daten()
    d["abfahrten"]["los"] = {"min": minuten, "prognose": True}
    assert farbe in _farben(pa.zeichne(d)[0], 50, 56, 1, 15)
    d["abfahrten"]["los"]["prognose"] = False
    bild = pa.zeichne(d)[0]
    assert (190, 190, 190) in _farben(bild, 50, 56, 1, 15) and farbe not in _farben(bild, 50, 56, 1, 15)


def test_laeufer_nur_beim_rennen(daten, texte):
    def laeuft(d):
        return any(HAUT in bild[34 * 192:] for bild in pa.zeichne(d))

    d = daten(wetter={"lage": "sonne", "temp": -12})
    d["abfahrten"]["los"] = {"min": -1, "prognose": True}
    assert not laeuft(d)
    d["abfahrten"]["los"] = {"min": -2, "prognose": False}
    texte.clear()
    assert laeuft(d)
    _pruefe_kaesten(texte)
    temp = next(k for k, s in texte if s == "-12°")
    for bild in pa.zeichne(d):  # 1 px vor der Temperatur ist frei von der Hürde
        assert not {pb.ROT, pb.WEISS} & _farben(bild, 54, 56, temp[0] - 1, temp[0] - 1)
    d["frische"] = {"stand": "06:40", "veraltet": True, "text": "alt"}
    assert not laeuft(d)


def test_acht_bilder_und_bewegung(daten):
    bilder = pa.zeichne(daten())
    assert len(bilder) == 8 and all(len(b) == 12288 for b in bilder) and len(set(bilder)) > 1
    assert len(pa.zeichne(daten(wetter=None))) == 1  # nichts bewegt sich: ein Bild


def test_ohne_prognose_nie_gruen(daten):
    d = daten()
    gruen = {pb.GRUEN, (0, 140, 80)}
    assert gruen <= _farben(pa.zeichne(d)[0], 1, 7)
    d["abfahrten"]["zeilen"][0].update(status="KEINE_PROGNOSE", status_text="keine Prognose")
    assert not gruen & _farben(pa.zeichne(d)[0], 1, 7)


def test_ohne_wetter_bleibt_der_rest(daten):
    mit, ohne = pa.zeichne(daten())[0], pa.zeichne(daten(wetter=None))[0]
    assert mit[:34 * 192] == ohne[:34 * 192]
    for y in [*range(36, 47), *range(50, 57)]:
        assert _farben(ohne, y, y, 49, 63) == {_pixel(ohne, 0, y)}
    assert pa.zeichne(daten(wetter={"lage": None, "temp": None}))[0] == ohne


@pytest.mark.parametrize("zahl", [0, 1, 2])
def test_wenige_abfahrten(zahl, daten, texte):
    d = daten()
    d["abfahrten"]["zeilen"] = d["abfahrten"]["zeilen"][:zahl]
    bilder = pa.zeichne(d)
    assert len(bilder[0]) == 12288
    assert any(s == "KEINE ABFAHRTEN" for _, s in texte) == (zahl == 0)
    if not zahl:
        assert (120, 90, 60) not in _farben(bilder[0], 14, 14)  # kein Gleis
        texte.clear()
        d["frische"] = {"stand": "06:40", "veraltet": True, "text": "alt"}
        pa.zeichne(d)
        assert any(s == "KEINE DATEN" for _, s in texte)


@pytest.mark.parametrize("los, temp", [(12, -12), (300, -12), (-2, -12), (0, 112)])
def test_lange_werte_ueberlappen_nicht(los, temp, daten, texte):
    d = daten(wetter={"lage": "schnee", "temp": temp}, hinweis="Ein sehr langer Hinweistext")
    d["abfahrten"]["los"] = {"min": los, "prognose": True}
    for z in d["abfahrten"]["zeilen"]:
        z.update(linie="X999", status="VERSPAETET", status_text="+120")
    pa.zeichne(d)
    _pruefe_kaesten(texte)
    worte = [s for _, s in texte]
    assert "+120" in worte and "X999" in worte and "HINWEIS IM WEB" in worte
    if (los, temp) == (12, -12):
        assert "-12" in worte and "-12°" not in worte  # das Gradzeichen entfällt zuerst
    if los == 300:
        assert not any(s.startswith("-12") for s in worte)


@pytest.mark.parametrize("text, soll", [("+120", "+120"), ("+1234", "+999"), ("", "+?"), ("ü", "?")])
def test_verspaetungstext(text, soll, daten, texte):
    d = daten()
    d["abfahrten"]["zeilen"][0].update(status="VERSPAETET", status_text=text)
    pa.zeichne(d)
    assert next(s for k, s in texte if k[1] == 1 and k[2] == 62) == soll


def test_ausfall_durchgestrichen_veraltet_nicht(daten):
    d = daten()
    d["abfahrten"]["zeilen"][0].update(status="AUSFALL")
    assert all(_pixel(pa.zeichne(d)[0], x, 4) == pb.ROT for x in (0, 18, 44))
    d["frische"] = {"stand": "06:40", "veraltet": True, "text": "alt"}
    assert not {pb.ROT, pb.GRUEN, pb.GELB, pb.WEISS} & _farben(pa.zeichne(d)[0], 1, 7)


def test_mond_statt_sonne_in_der_nacht(daten):
    def feld(**himmel):
        d = daten()
        d["himmel"].update(himmel)
        return _farben(pa.zeichne(d)[0], 36, 46, 49, 59)

    assert (255, 190, 0) in feld(hoehe=1) and (255, 190, 0) not in feld(hoehe=-1)
    assert (245, 235, 170) in feld(hoehe=-1)


def test_finsternis_aendert_das_bild(daten):
    d = daten()
    d["himmel"].update(hoehe=-20)
    ohne = pa.zeichne(d)[0]
    d["himmel"]["finsternis"] = 0.5
    assert pa.zeichne(d)[0] != ohne


@pytest.mark.parametrize("himmel", [None, {}])
def test_himmel_fehlt_wie_tag(himmel, daten):
    tag = daten()
    tag["himmel"].update(hoehe=20)
    assert pa.zeichne(daten(himmel=himmel))[0] == pa.zeichne(tag)[0]


def test_hinweis_vor_filter_und_zwei_zeilen(daten, texte):
    d = daten(hinweis="Akku leer")
    d["abfahrten"]["filter_text"] = "nur Bus 999"
    pa.zeichne(d)
    worte = [s for _, s in texte]
    assert "AKKU LEER" in worte and "NUR BUS 999" not in worte
    assert len([k for k, s in texte if k[0] == 19]) == 2  # nur zwei Abfahrtszeiten
    texte.clear()
    d["hinweis"] = None
    d["abfahrten"]["filter_text"] = "nur Bus 999 Testdorf"  # D-106: zu lang, ohne Verkehrswort
    pa.zeichne(d)
    assert "NUR 999 TESTDORF" in [s for _, s in texte]


def test_veraltet_ohne_fahrzeug_trotz_position(daten):
    d = _gold_daten(daten, "tag")
    zug = (255, 240, 170)  # Fenster des Fahrzeugs
    assert zug in _farben(pa.zeichne(d)[0], 9, 13)
    for position in (None, 5, True):
        d["abfahrten"]["zeilen"][0]["position"] = position
        assert zug not in _farben(pa.zeichne(d)[0], 9, 13)
    d["abfahrten"]["zeilen"][0]["position"] = 2
    d["frische"] = {"stand": "06:40", "veraltet": True, "text": "alt"}
    assert zug not in _farben(pa.zeichne(d)[0], 9, 13)


def test_unbekannte_zeichen_und_leere_felder_werfen_nicht(daten, texte):
    d = daten()
    d["abfahrten"]["zeilen"][0].update(linie="✓9", zeit="ab 7", status_text=None)
    pa.zeichne(d)
    assert "?9" in [s for _, s in texte]
    d["abfahrten"] = {"zeilen": [{}, {"linie": None, "zeit": None}]}
    for leer in (d, {}, {"abfahrten": None, "himmel": {"hoehe": None}, "wetter": {}, "uhr": None, "frische": None}):
        assert len(pa.zeichne(leer)[0]) == 12288


def test_rendere_folge(daten, lade_fixture):
    assert pb.rendere_folge(daten(), {}) == pa.zeichne(daten())
    d = lade_fixture("vertrag/anzeige_dashboard.json")
    assert pb.rendere_folge(d, {}) == [pb.rendere(d, {})]
    assert pb.rendere_folge(lade_fixture("vertrag/anzeige_schlaf.json"), {}) is None


NAN, UNENDLICH = float("nan"), float("inf")


@pytest.mark.parametrize("pfad, wert", [
    *[(pfad, wert) for pfad in ("wetter.temp", "abfahrten.los.min", "himmel.mond", "himmel.finsternis",
                                "himmel.hoehe")
      for wert in (NAN, UNENDLICH, -UNENDLICH, 1e200, 10 ** 400)],
    *[(pfad, wert) for pfad in ("uhr", "frische", "himmel", "wetter", "abfahrten", "abfahrten.los",
                                "abfahrten.zeilen.0")
      for wert in ("x", 3, True, ["x"])],
    *[("abfahrten.zeilen", wert) for wert in (3, True, {"a": 1}, "xyz", ["x"])],
], ids=lambda w: str(w)[:20])
def test_kaputte_werte_werfen_nie(pfad, wert, daten):
    d = daten()
    d["himmel"]["hoehe"] = -20  # Nacht und klar: Mond, Finsternis und Sterne werden gezeichnet
    *weg, letzter = pfad.split(".")
    ziel = d
    for teil in weg:
        ziel = ziel[int(teil) if teil.isdigit() else teil]
    ziel[int(letzter) if letzter.isdigit() else letzter] = wert
    assert len(pa.zeichne(d)[0]) == 12288


@pytest.mark.parametrize("schluessel", ["hinweis", "filter_text"])
def test_nur_leerzeichen_kostet_keine_abfahrt(schluessel, daten):
    d = daten()
    (d if schluessel == "hinweis" else d["abfahrten"])[schluessel] = "  \t "
    assert pa.zeichne(d) == pa.zeichne(daten())


@pytest.mark.parametrize("status", ["XYZ", None])
def test_unbekannter_status_nie_gruen(status, daten):
    d = daten()
    d["abfahrten"]["zeilen"][0]["status"] = status
    assert not {pb.GRUEN, (0, 140, 80), pb.WEISS, pb.GELB, pb.ROT} & _farben(pa.zeichne(d)[0], 1, 7)


def _summe(bilder, x0, x1, y0, y1):
    """Prüfsumme eines Ausschnitts über alle Einzelbilder; ändert sich mit jeder Form und jeder Bewegung."""
    assert len(bilder) == 8
    return zlib.crc32(b"".join(bild[(y * 64 + x0) * 3:(y * 64 + x1 + 1) * 3] for bild in bilder
                               for y in range(y0, y1 + 1)))


@pytest.mark.parametrize("lage, soll", [("sonne", 0x6d9c78cf), ("heiter", 0xf6cc379f), ("wolken", 0x1e5fa75d), ("regen", 0x84552b63), ("gewitter", 0x4da35646),
                                        ("schnee", 0x05d96aee), ("hagel", 0xe532f325), ("nebel", 0x88c3a31d)])
def test_wetterbild_bewegt_sich(lage, soll, daten):
    bilder = pa.zeichne(daten(wetter={"lage": lage, "temp": 12}))
    assert len({bild[36 * 192:47 * 192] for bild in bilder}) > 1
    assert _summe(bilder, 49, 59, 36, 46) == soll


def test_laeufer_laeuft_und_springt(daten):
    d = daten()
    d["abfahrten"]["los"] = {"min": -2, "prognose": True}
    bilder = pa.zeichne(d)
    kopf = [min(y for y in range(40, 60) if HAUT in bild[y * 192:(y + 1) * 192]) for bild in bilder]
    assert kopf[3] < kopf[0] and kopf[4] < kopf[3]  # Sprung über die Hürde
    assert _summe(bilder, 17, 47, 47, 58) == 0x5b4fa703


@pytest.mark.parametrize("hoehe, lage, mond, sterne", [
    (0, "sonne", False, False), (-0.1, "sonne", True, False), (-7.9, "heiter", None, False),
    (-8, "heiter", None, True), (-20, "wolken", False, False),
])
def test_grenzen_mond_und_sterne(hoehe, lage, mond, sterne, daten):
    d = daten(wetter={"lage": lage, "temp": 12})
    d["himmel"]["hoehe"] = hoehe
    bild = pa.zeichne(d)[0]
    if mond is not None:  # bei „heiter“ liegt die Wolke über dem Feld
        assert ((245, 235, 170) in _farben(bild, 36, 46, 49, 59)) == mond
    assert (_pixel(bild, 43, 36) in {(190, 200, 230), (90, 105, 165)}) == sterne


def test_totale_finsternis_ist_kupferrot(daten):
    d = daten()
    d["himmel"].update(hoehe=-20, finsternis=0.5)
    assert _pixel(pa.zeichne(d)[0], 54, 41) == (179, 59, 33)


def test_keine_daten_ist_grau(daten):
    d = daten(frische={"stand": "06:40", "veraltet": True, "text": "alt"})
    d["abfahrten"]["zeilen"] = []
    assert _farben(pa.zeichne(d)[0], 0, 33) == {pb.SCHWARZ, pb.GRAU}
