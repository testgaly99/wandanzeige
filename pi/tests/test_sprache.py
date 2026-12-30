"""Sätze für Alexa (A1.8). Synthetische Daten, Orte „Musterhausen“, Linie S9."""
from datetime import datetime

from wandanzeige.modelle import BERLIN, Abfahrt, Abschnitt, Status, Verbindung
from wandanzeige.sprache import abfahrten_satz, routen_satz, uhrzeit


def _t(h, m, tag=1, monat=3):
    return datetime(2027, monat, tag, h, m, tzinfo=BERLIN)


def _verb(ab, echtzeit=True, linie="S9"):
    fuss = Abschnitt("fuss", None, "Start", "Gleis", _t(ab.hour, 0), None, ab, None, False, False, None)
    zug = Abschnitt("zug", linie, "Gleis", "Musterhausen Mitte", ab, ab if echtzeit else None,
                    ab.replace(minute=(ab.minute + 20) % 60), None, echtzeit, False, "syn_f1")
    return Verbindung((fuss, zug))


def _abf(linie, ziel, art, h, m, status=Status.PUENKTLICH, ist=None):
    return Abfahrt(linie, ziel, art, _t(h, m), ist, status, None, f"syn_{linie}_{h}{m}")


def test_uhrzeit():
    assert uhrzeit(_t(12, 9)) == "12:09"
    assert uhrzeit(_t(7, 5)) == "07:05"


def test_routen_satz_live_mit_plan_b():
    s = routen_satz(_verb(_t(12, 17)), _verb(_t(12, 37)), 8, "Musterhausen Mitte")
    assert s == "Nach Musterhausen Mitte: Geh um 12:09 los, die S9 fährt um 12:17. Plan B: Geh um 12:29 los."


def test_routen_satz_ohne_plan_b():
    s = routen_satz(_verb(_t(12, 17)), None, 8, "Musterhausen Mitte")
    assert s == "Nach Musterhausen Mitte: Geh um 12:09 los, die S9 fährt um 12:17."


def test_routen_satz_ohne_prognose_endet_mit_frage():
    s = routen_satz(_verb(_t(12, 17), echtzeit=False), None, 8, "Musterhausen Mitte")
    assert s.endswith("Noch keine Prognose. Soll ich dich warnen?")
    assert "Geh um 12:09 los" in s


def test_routen_satz_keine_verbindung():
    assert routen_satz(None, None, 8, "Musterhausen Mitte") == "Ich habe keine Verbindung nach Musterhausen Mitte gefunden."


def test_routen_satz_zeitumstellung_2027_03_28():
    # 03:05 CEST = 01:05 UTC, minus 8 Min = 00:57 UTC = 01:57 CET (Wandzeit-Rechnung ergäbe 02:57)
    s = routen_satz(_verb(_t(3, 5, 28)), None, 8, "Musterhausen Mitte")
    assert "Geh um 01:57 los" in s


def test_abfahrten_satz():
    a = [_abf("S9", "Musterhausen", "zug", 12, 17), _abf("999", "Testdorf", "bus", 12, 20, Status.VERSPAETET, _t(12, 24)),
         _abf("S9", "Musterhausen", "zug", 12, 37, Status.KEINE_PROGNOSE),
         _abf("S9", "Musterhausen", "zug", 12, 57, Status.AUSFALL)]
    s = abfahrten_satz(a, None)
    assert s.startswith("Die nächsten Abfahrten: ")
    assert s == ("Die nächsten Abfahrten: S9 nach Musterhausen fährt pünktlich um 12:17. "
                 "999 nach Testdorf hat 4 Minuten Verspätung und fährt um 12:24. "
                 "S9 nach Musterhausen fährt laut Fahrplan um 12:37, noch keine Prognose.")  # höchstens 3


def test_abfahrten_satz_ausfall_und_filter_und_leer():
    assert abfahrten_satz([_abf("S9", "X", "zug", 12, 17, Status.AUSFALL)], None).endswith(": S9 nach X um 12:17 fällt aus.")
    assert abfahrten_satz([_abf("999", "Testdorf", "bus", 12, 20)], "nur Bus 999").startswith("Nur Bus 999: ")
    assert abfahrten_satz([], "nur Busse") == "Nur Busse: Gerade fährt nichts."
    assert abfahrten_satz([], None) == "Gerade fährt nichts."


def test_abfahrten_satz_eine_minute_in_der_einzahl():
    s = abfahrten_satz([_abf("S9", "X", "zug", 12, 17, Status.VERSPAETET, _t(12, 18))], None)
    assert s.endswith(": S9 nach X hat eine Minute Verspätung und fährt um 12:18.")


def test_routen_satz_ausfall_wird_nicht_als_fahrt_genannt():
    v = _verb(_t(12, 17))
    z = v.abschnitte[1]
    v = Verbindung((v.abschnitte[0], Abschnitt(**{**z.__dict__, "ausfall": True})))
    s = routen_satz(v, _verb(_t(12, 37)), 8, "Musterhausen Mitte")
    assert "fällt aus" in s and "fährt um 12:17" not in s and s.endswith("Plan B: Geh um 12:29 los.")


def test_plan_b_ohne_prognose_traegt_eigenen_hinweis():
    s = routen_satz(_verb(_t(12, 17)), _verb(_t(12, 37), echtzeit=False), 8, "Musterhausen Mitte")
    assert s == ("Nach Musterhausen Mitte: Geh um 12:09 los, die S9 fährt um 12:17. "
                 "Plan B: Geh um 12:29 los, ohne Prognose.")


def test_plan_b_mit_prognose_hat_keinen_hinweis_und_beide_ohne():
    assert "ohne Prognose" not in routen_satz(_verb(_t(12, 17)), _verb(_t(12, 37)), 8, "X")
    s = routen_satz(_verb(_t(12, 17), echtzeit=False), _verb(_t(12, 37), echtzeit=False), 8, "X")
    assert "Plan B: Geh um 12:29 los, ohne Prognose." in s and s.endswith("Soll ich dich warnen?")
