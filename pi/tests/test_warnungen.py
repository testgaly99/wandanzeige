import copy
import json
from datetime import date, datetime, timedelta, timezone

from wandanzeige.einstellungen import STANDARD
from wandanzeige.kontingente import standard_kontingente
from wandanzeige.modelle import BERLIN, Abschnitt, Ort, Verbindung
from wandanzeige.warnungen import (Ereignis, UeberwachteFahrt, bewerte, feste_fahrten_heute,
                                   kanaele, naechste_abfrage, umstieg_platzt, warnzeit)

UTC = timezone.utc
ZIEL = Ort("Testdorf", 1.0, 2.0, "x:1")


def T(h, m, tag=(2027, 6, 1)):
    return datetime(*tag, h, m, tzinfo=BERLIN)


def U(t, minuten):
    """Zeit plus Minuten, über UTC gerechnet (wie im Produktivcode)."""
    return (t.astimezone(UTC) + timedelta(minutes=minuten)).astimezone(BERLIN)


def A(art, linie, von, nach, ab, an, ist=None, an_ist=None, echtzeit=True, ausfall=False, fid=None):
    return Abschnitt(art, linie, von, nach, ab, None if ist is None else U(ab, ist), an,
                     None if an_ist is None else U(an, an_ist), echtzeit and ist is not None, ausfall,
                     fid or (f"{linie}-{ab:%H%M}" if art != "fuss" else None))


def E(**kw):
    e = copy.deepcopy(STANDARD)
    e["fussweg_min"] = 8
    e.update(kw)
    return e


def S9(ab=T(12, 17), ist=None, ausfall=False):
    return A("zug", "S9", "Musterhausen", "Beispielstadt", ab, U(ab, 24), ist=ist, an_ist=ist, ausfall=ausfall)


def BUS(ab=T(12, 50), linie="999", ausfall=False):
    return A("bus", linie, "Beispielstadt", "Testdorf", ab, U(ab, 15), ist=0, ausfall=ausfall)


def fahrt(v, art="route", zeit=T(12, 17), ankunft=False):
    return UeberwachteFahrt("f1", art, v, ZIEL, zeit, ankunft, set())


def kont():
    return standard_kontingente()


# --- warnzeit ---------------------------------------------------------------
def test_live_plus_5_verschiebt_warnzeit():
    e = E()
    assert warnzeit(fahrt(Verbindung((S9(),))), e) == T(11, 57)
    assert warnzeit(fahrt(Verbindung((S9(ist=5),))), e) == T(12, 2)


def test_warnzeit_in_herbstnacht_ueber_utc():
    # 02:10 CET (zweite 02:xx-Stunde, fold=1) minus 20 Min. = 02:50 CEST; Wandzeit-Rechnung ergäbe 01:50
    d = datetime(2027, 10, 31, 1, 10, tzinfo=UTC).astimezone(BERLIN)
    v = Verbindung((A("zug", "S9", "a", "b", d, U(d, 20), ist=0),))
    w = warnzeit(fahrt(v, zeit=d), E())
    assert w.astimezone(UTC) == d.astimezone(UTC) - timedelta(minutes=20)
    assert w.strftime("%H:%M") == "02:50"


def test_ohne_prognose_gilt_soll_und_text_sagt_es():
    v = Verbindung((S9(),))  # ist=None, echtzeit False
    f, e = fahrt(v), E()
    assert warnzeit(f, e) == T(11, 57)
    ev = bewerte(f, [v], T(11, 57), e)
    assert [x.art for x in ev] == ["WARNUNG_START"]
    assert "ohne Prognose" in ev[0].text and "12:09" in ev[0].text and "12:17" in ev[0].text


def test_vor_der_warnzeit_kein_ereignis():
    v = Verbindung((S9(ist=0),))
    assert bewerte(fahrt(v), [v], T(11, 56), E()) == []


# --- Plan B -----------------------------------------------------------------
def test_ausfall_ergibt_plan_b_mit_text():
    a = Verbindung((S9(ist=0, ausfall=True),))
    b = Verbindung((A("bus", "999", "Musterhausen", "Testdorf", T(12, 29), T(13, 5), ist=0),))
    f, e = fahrt(a), E()
    # noch keine Warnung: die Fahrt folgt sofort Plan B, gemeldet wird zu dessen Warnzeit (12:09)
    assert bewerte(f, [a, b], T(12, 6), e) == [] and f.verbindung is b
    ev = bewerte(f, [a, b], T(12, 9), e)
    assert [x.art for x in ev] == ["PLAN_B"]
    assert ev[0].text == ("Die S9 um 12:17 fällt aus. Plan B: Geh um 12:21 los, "
                          "der Bus 999 fährt um 12:29 nach Testdorf.")
    assert f.verbindung is b  # Plan B wird ab jetzt verfolgt


def test_ausfall_ohne_ersatz_ergibt_keine_verbindung_nur_einmal():
    a = Verbindung((S9(ist=0, ausfall=True),))
    f, e = fahrt(a), E()
    assert [x.art for x in bewerte(f, [a], T(12, 0), e)] == ["KEINE_VERBINDUNG"]
    assert bewerte(f, [a], T(12, 2), e) == []


def _ice(verspaetung):
    ice = A("zug", "ICE 1", "Musterhausen", "Beispielstadt", T(10, 0), T(11, 0), ist=verspaetung,
            an_ist=verspaetung)
    bus = A("bus", "999", "Beispielstadt", "Testdorf", T(11, 5), T(11, 40), ist=0)
    return Verbindung((ice, bus))


def test_ice_plus_13_bei_5_min_umstieg_ergibt_plan_b():
    assert not umstieg_platzt(_ice(0)) and not umstieg_platzt(_ice(5))
    assert umstieg_platzt(_ice(13))
    spaeter = Verbindung((A("bus", "999", "Musterhausen", "Testdorf", T(10, 30), T(11, 50), ist=0),))
    f, e = fahrt(_ice(13), zeit=T(10, 0)), E()
    ev = bewerte(f, [_ice(13), spaeter], T(10, 10), e)  # Warnzeit des Plans B (Bus 10:30)
    assert [x.art for x in ev] == ["PLAN_B"]
    assert "Anschluss" in ev[0].text and "Bus 999" in ev[0].text


def test_fussweg_zwischen_fahrten_zaehlt_mit():
    z1 = A("zug", "S9", "a", "b", T(10, 0), T(10, 20), ist=0, an_ist=0)
    fuss = A("fuss", None, "b", "c", T(10, 20), T(10, 28))
    z2 = A("bus", "999", "c", "d", T(10, 30), T(10, 50), ist=0)
    assert not umstieg_platzt(Verbindung((z1, fuss, z2)))  # 8 Min. Weg, 10 Min. Zeit
    z1_spaet = A("zug", "S9", "a", "b", T(10, 0), T(10, 20), ist=3, an_ist=3)
    assert umstieg_platzt(Verbindung((z1_spaet, fuss, z2)))  # 3 + 8 > 10


def test_umstieg_platzt_ueber_zeitumstellung_utc():
    # Nacht 2027-10-31 (01:00 UTC: 03:00 CEST -> 02:00 CET). Ankunft soll 00:45 UTC (02:45 CEST),
    # live 01:15 UTC (02:15 CET); Anschluss 00:55 UTC (02:55 CEST). UTC: platzt; Wandzeit: 02:15 < 02:55.
    an_soll = datetime(2027, 10, 31, 0, 45, tzinfo=UTC).astimezone(BERLIN)
    z1 = A("zug", "S9", "a", "b", U(an_soll, -20), an_soll, ist=0, an_ist=30)
    ab2 = datetime(2027, 10, 31, 0, 55, tzinfo=UTC).astimezone(BERLIN)
    z2 = A("bus", "999", "b", "c", ab2, U(ab2, 20), ist=0)
    assert (f"{z1.an_ist:%H:%M}", f"{ab2:%H:%M}") == ("02:15", "02:55")
    assert umstieg_platzt(Verbindung((z1, z2)))


def test_verspaetung_ueber_zeitumstellung_wird_richtig_gerechnet():
    # Nacht 2027-10-31: Soll 00:55 UTC (02:55 CEST), live 01:05 UTC (02:05 CET) = +10.
    # Um 00:53 UTC (02:53 CEST) ist der Zug noch nicht weg; in Wandzeit läge 02:53 schon nach 02:05.
    soll = datetime(2027, 10, 31, 0, 55, tzinfo=UTC).astimezone(BERLIN)
    f, e = fahrt(Verbindung((A("zug", "S9", "a", "b", soll, U(soll, 20), ist=0),)), zeit=soll), E()
    assert [x.art for x in bewerte(f, [f.verbindung], U(soll, -20), e)] == ["WARNUNG_START"]
    spaet = Verbindung((A("zug", "S9", "a", "b", soll, U(soll, 20), ist=10),))
    ev = bewerte(f, [spaet], U(soll, -2), e)
    assert [x.art for x in ev] == ["VERSPAETUNG"]
    assert "Geh um 02:57 los" in ev[0].text and "02:05 (statt 02:55, 10 Minuten Verspätung)" in ev[0].text


# --- Verspätung, Meldungen, Dopplung ---------------------------------------
def test_verspaetung_nur_einmal_je_wert():
    f, e = fahrt(Verbindung((S9(ist=0),))), E()
    assert [x.art for x in bewerte(f, [f.verbindung], T(11, 57), e)] == ["WARNUNG_START"]
    assert bewerte(f, [f.verbindung], T(11, 59), e) == []
    spaet = Verbindung((S9(ist=5),))
    ev = bewerte(f, [spaet], T(12, 1), e)
    assert [x.art for x in ev] == ["VERSPAETUNG"] and "5 Minuten Verspätung" in ev[0].text
    assert bewerte(f, [spaet], T(12, 3), e) == []
    assert bewerte(f, [Verbindung((S9(ist=6),))], T(12, 5), e) == []  # Losgehzeit nur 1 Min. anders
    assert bewerte(f, [Verbindung((S9(ist=7),))], T(12, 7), e)[0].art == "VERSPAETUNG"


def test_verspaetung_erst_ab_2_min_aenderung_der_losgehzeit():
    e = E()
    f = fahrt(Verbindung((S9(ist=1),)))
    assert [x.art for x in bewerte(f, [f.verbindung], T(11, 58), e)] == ["WARNUNG_START"]
    assert bewerte(f, [Verbindung((S9(ist=2),))], T(12, 0), e) == []  # +1 -> +2: 1 Min.
    g = fahrt(Verbindung((S9(ist=2),)))
    assert [x.art for x in bewerte(g, [g.verbindung], T(11, 59), e)] == ["WARNUNG_START"]
    assert bewerte(g, [Verbindung((S9(ist=3),))], T(12, 1), e) == []
    ev = bewerte(g, [Verbindung((S9(ist=4),))], T(12, 3), e)  # +2 -> +4: 2 Min. ggü. der Meldung
    assert [x.art for x in ev] == ["VERSPAETUNG"] and "4 Minuten Verspätung" in ev[0].text


def test_verspaetung_sinkt_wieder_wird_gemeldet():
    f, e = fahrt(Verbindung((S9(ist=5),))), E()
    assert [x.art for x in bewerte(f, [f.verbindung], T(12, 2), e)] == ["WARNUNG_START"]
    ev = bewerte(f, [Verbindung((S9(ist=0),))], T(12, 4), e)
    assert [x.art for x in ev] == ["VERSPAETUNG"]
    assert "Geh um 12:09 los" in ev[0].text and "12:17" in ev[0].text and "+5" not in ev[0].text


def test_prognose_faellt_weg_wird_gemeldet():
    e = E()
    f = fahrt(Verbindung((S9(ist=5),)))
    bewerte(f, [f.verbindung], T(12, 2), e)
    ev = bewerte(f, [Verbindung((S9(),))], T(12, 4), e)  # +5 -> ohne Prognose
    assert [x.art for x in ev] == ["VERSPAETUNG"]
    assert "ohne Prognose" in ev[0].text and "Fahrplanzeit" in ev[0].text and "12:09" in ev[0].text
    assert "pünktlich" not in ev[0].text
    g = fahrt(Verbindung((S9(ist=0),)))  # pünktlich -> ohne Prognose, gleiche Zeit: Wegfall allein zählt
    bewerte(g, [g.verbindung], T(11, 57), e)
    ev = bewerte(g, [Verbindung((S9(),))], T(11, 59), e)
    assert [x.art for x in ev] == ["VERSPAETUNG"] and "ohne Prognose" in ev[0].text
    assert bewerte(g, [Verbindung((S9(),))], T(12, 1), e) == []


def test_verspaetung_spaeterer_fahrt_ohne_folgen_wird_nicht_gemeldet():
    f, e = fahrt(Verbindung((S9(ist=0), BUS()))), E()
    bewerte(f, [f.verbindung], T(11, 57), e)
    bus_spaet = A("bus", "999", "Beispielstadt", "Testdorf", T(12, 50), T(13, 5), ist=5)
    assert bewerte(f, [Verbindung((S9(ist=0), bus_spaet))], T(12, 0), e) == []


def test_keine_verbindung_bei_wechselnder_verspaetung_nur_einmal():
    e = E()
    f = fahrt(Verbindung((S9(ist=0), BUS(T(12, 45)))))  # S9 an 12:41, Bus 12:45
    arten = []
    for plus, j in [(6, T(12, 4)), (6, T(12, 6)), (7, T(12, 8)), (8, T(12, 10))]:
        arten += [x.art for x in bewerte(f, [Verbindung((S9(ist=plus), BUS(T(12, 45))))], j, e)]
    assert arten == ["KEINE_VERBINDUNG"]
    # Anschluss klappt wieder (+2): die Erholung kommt bestätigt, mit der zweiten heilen Antwort
    assert bewerte(f, [Verbindung((S9(ist=2), BUS(T(12, 45))))], T(12, 12), e) == []
    assert bewerte(f, [Verbindung((S9(ist=2), BUS(T(12, 45))))], T(12, 13), e) == [Ereignis(
        "ERHOLUNG", "Die Verbindung klappt wieder: Geh um 12:11 los, die S9 fährt um 12:19 (statt 12:17, 2 Minuten Verspätung).")]
    # platzt erneut: wird wieder gemeldet
    ev = bewerte(f, [Verbindung((S9(ist=6), BUS(T(12, 45))))], T(12, 14), e)
    assert [x.art for x in ev] == ["KEINE_VERBINDUNG"]


def test_nach_keine_verbindung_erholung_und_erneutes_platzen_werden_gemeldet():
    e = E()

    def plan(plus, bus_aus=False):
        return Verbindung((S9(ist=plus), BUS(T(12, 45), ausfall=bus_aus)))
    f = fahrt(plan(0))
    schritte = [(0, T(11, 57)), (6, T(12, 1)), (1, T(12, 3)), (1, T(12, 5)), (6, T(12, 7)), (1, T(12, 9)),
                (1, T(12, 11))]
    arten = [[x.art for x in bewerte(f, [plan(p)], j, e)] for p, j in schritte]
    assert arten == [["WARNUNG_START"], ["KEINE_VERBINDUNG"], [], ["ERHOLUNG"], ["KEINE_VERBINDUNG"], [],
                     ["ERHOLUNG"]]
    # Bus-Ausfall zurückgenommen, Losgehzeit gleich: die Erholung kommt trotzdem (bestätigt)
    g = fahrt(plan(0))
    bewerte(g, [plan(0)], T(11, 57), e)
    assert [x.art for x in bewerte(g, [plan(0, bus_aus=True)], T(12, 1), e)] == ["KEINE_VERBINDUNG"]
    assert bewerte(g, [plan(0)], T(12, 3), e) == []
    assert bewerte(g, [plan(0)], T(12, 5), e) == [Ereignis(
        "ERHOLUNG", "Die Verbindung klappt wieder: Geh um 12:09 los, die S9 fährt um 12:17.")]


def test_flattern_ergibt_eine_keine_verbindung_und_keine_erholung():
    # S9 abwechselnd +4 (an 12:45, Bus 12:45: klappt) und +5 (platzt), über die ganze Fahrt im Raster
    e = E()
    f = fahrt(Verbindung((S9(ist=0), BUS(T(12, 45)))))
    j, n, arten = T(11, 50), 0, []
    while (j := naechste_abfrage(f, j)) is not None:
        plus, n = 4 + n % 2, n + 1
        arten += [x.art for x in bewerte(f, [Verbindung((S9(ist=plus), BUS(T(12, 45))))], j, e)]
        assert n < 80
    assert arten.count("KEINE_VERBINDUNG") == 1 and "ERHOLUNG" not in arten, arten
    assert arten[-1] == "ENDE"


def test_erholung_erst_nach_zwei_heilen_antworten_in_folge():
    e = E()

    def plan(plus):
        return Verbindung((S9(ist=plus), BUS(T(12, 45))))
    f = fahrt(plan(0))
    bewerte(f, [plan(0)], T(11, 57), e)
    assert [x.art for x in bewerte(f, [plan(6)], T(12, 1), e)] == ["KEINE_VERBINDUNG"]
    assert bewerte(f, [plan(1)], T(12, 3), e) == []  # heil 1
    assert bewerte(f, [plan(6)], T(12, 5), e) == []  # platzt: still, Zählung von vorn
    assert bewerte(f, [plan(1)], T(12, 7), e) == []  # heil 1
    assert bewerte(f, [], T(12, 8), e) == []  # leere Antwort zählt nicht
    f = UeberwachteFahrt.aus_dict(json.loads(json.dumps(f.als_dict())))  # Neustart
    ev = bewerte(f, [plan(1)], T(12, 9), e)  # heil 2: genau jetzt die Erholung
    assert [x.art for x in ev] == ["ERHOLUNG"] and ev[0].text.startswith("Die Verbindung klappt wieder:")
    assert bewerte(f, [plan(1)], T(12, 11), e) == []


def test_unterwegs_antwort_ab_umstiegsort_keine_verbindung_nicht_doppelt():
    e = E()
    f = fahrt(Verbindung((S9(ist=0), BUS())))  # Bus 12:50
    bewerte(f, [f.verbindung], T(11, 57), e)
    bus_aus, bus_ok = Verbindung((BUS(ausfall=True),)), Verbindung((BUS(),))  # Antwort ab dem Umstiegsort
    assert [x.art for x in bewerte(f, [bus_aus], T(12, 30), e)] == ["KEINE_VERBINDUNG"]
    assert bewerte(f, [bus_aus], T(12, 35), e) == []
    # Raster unterwegs: alle 5 Min. bis zur letzten Abfahrt, kein 2-Min.-Takt vor dem Bus
    assert [naechste_abfrage(f, j) for j in (T(12, 35), T(12, 37), T(12, 50))] == [T(12, 40), T(12, 40), None]
    assert bewerte(f, [bus_ok], T(12, 40), e) == []  # erste heile Antwort: noch nicht bestätigt
    assert bewerte(f, [bus_ok], T(12, 45), e) == [Ereignis(
        "ERHOLUNG", "Die Verbindung klappt wieder: In Beispielstadt nimm den Bus 999 um 12:50 nach Testdorf.")]
    assert [x.art for x in bewerte(f, [bus_aus], T(12, 47), e)] == ["KEINE_VERBINDUNG"]


def test_plan_c_mit_derselben_ersten_fahrt_wird_gemeldet():
    e = E()
    f = fahrt(Verbindung((S9(ist=0), BUS())))
    bewerte(f, [f.verbindung], T(11, 57), e)
    b = Verbindung((S9(ist=0), BUS(T(12, 52), "998")))
    ev = bewerte(f, [Verbindung((S9(ist=0), BUS(ausfall=True))), b], T(12, 0), e)
    assert [x.art for x in ev] == ["PLAN_B"] and f.verbindung is b
    c = Verbindung((S9(ist=0), BUS(T(12, 55), "997")))
    ev = bewerte(f, [Verbindung((S9(ist=0), BUS(T(12, 52), "998", ausfall=True))), c], T(12, 2), e)
    assert [x.art for x in ev] == ["PLAN_B"] and "Bus 997" in ev[0].text and f.verbindung is c
    assert bewerte(f, [c], T(12, 4), e) == []


def test_ausfall_frueh_bekannt_frueherer_plan_b_bei_ankunftsziel():
    # Ankunft bis 13:00. Die S9 12:17 fällt aus, bekannt seit 11:00.
    a = Verbindung((S9(ist=0, ausfall=True),))
    frueh = Verbindung((S9(ab=T(11, 37), ist=0),))  # an 12:01
    b = Verbindung((S9(ab=T(11, 57), ist=0),))      # an 12:21: späteste rechtzeitige
    spaet = Verbindung((S9(ab=T(12, 37), ist=0),))  # an 13:01: zu spät
    neu, e = [a, frueh, b, spaet], E()
    f = fahrt(a, zeit=T(13, 0), ankunft=True)
    assert bewerte(f, neu, T(11, 0), e) == [] and f.verbindung is b
    assert naechste_abfrage(f, T(11, 36)) == T(11, 37) == warnzeit(f, e)  # Raster folgt Plan B
    assert bewerte(f, neu, T(11, 36), e) == []
    assert bewerte(f, neu, T(11, 37), e) == [Ereignis(
        "PLAN_B", "Die S9 um 12:17 fällt aus. Plan B: Geh um 11:49 los, die S9 fährt um 11:57 nach Beispielstadt.")]
    assert bewerte(f, neu, T(11, 39), e) == []  # kein zusätzliches WARNUNG_START


def test_plan_b_text_nennt_den_ersatzbus():
    e = E()
    v = Verbindung((S9(ist=0), BUS(T(12, 45))))
    f = fahrt(v)
    bewerte(f, [v], T(11, 57), e)
    neu = [Verbindung((S9(ist=0), BUS(T(12, 45), ausfall=True))),
           Verbindung((S9(ist=0), BUS(T(12, 50), "998")))]
    assert bewerte(f, neu, T(12, 0), e) == [Ereignis(
        "PLAN_B", "Der Bus 999 um 12:45 fällt aus. Plan B: Geh um 12:09 los, die S9 fährt um 12:17. "
                  "In Beispielstadt nimm den Bus 998 um 12:50 nach Testdorf.")]
    # unterwegs (S9 schon abgefahren, Antwort ab dem Umstiegsort): kein „Geh um … los“
    g = fahrt(v)
    bewerte(g, [v], T(11, 57), e)
    ab_umstieg = [Verbindung((BUS(T(12, 45), ausfall=True),)), Verbindung((BUS(T(12, 50), "998"),))]
    assert bewerte(g, ab_umstieg, T(12, 20), e) == [Ereignis(
        "PLAN_B", "Der Bus 999 um 12:45 fällt aus. "
                  "Plan B: In Beispielstadt nimm den Bus 998 um 12:50 nach Testdorf.")]


def test_plan_b_text_zeigt_fehlende_prognose_der_ersten_fahrt():
    e = E()
    f = fahrt(Verbindung((S9(), BUS(T(12, 45)))))  # S9 ohne Prognose
    neu = [Verbindung((S9(), BUS(T(12, 45), ausfall=True))), Verbindung((S9(), BUS(T(12, 50), "998")))]
    assert bewerte(f, neu, T(11, 0), e) == []  # Ausfall früh bekannt: Meldung zur Warnzeit
    assert bewerte(f, neu, T(11, 57), e) == [Ereignis(
        "PLAN_B", "Der Bus 999 um 12:45 fällt aus. Plan B: Geh um 12:09 los, die S9 fährt um 12:17 "
                  "(ohne Prognose, es gilt die Fahrplanzeit). In Beispielstadt nimm den Bus 998 um 12:50 "
                  "nach Testdorf.")]


def test_start_nicht_doppelt_und_leere_antwort_still():
    v = Verbindung((S9(ist=0),))
    f, e = fahrt(v), E()
    assert len(bewerte(f, [v], T(11, 58), e)) == 1
    assert bewerte(f, [v], T(11, 59), e) == []
    assert bewerte(f, [], T(12, 0), e) == []


def test_leere_antwort_zur_warnzeit_ergibt_warnung_ohne_aktuelle_daten():  # A4.4 I1
    e, v = E(), Verbindung((S9(ist=0),))
    f = fahrt(v)
    assert bewerte(f, [], T(11, 56), e) == []  # vor der Warnzeit nichts
    assert bewerte(f, [], T(11, 57), e) == [Ereignis("WARNUNG_START", "Ohne aktuelle Daten: Geh um 12:09 los (letzter Stand).")]
    assert bewerte(f, [], T(11, 59), e) == []  # nicht doppelt
    assert bewerte(f, [v], T(12, 1), e) == []  # Daten wieder da, gleiche Losgehzeit: nichts Neues
    ev = bewerte(f, [Verbindung((S9(ist=5),))], T(12, 3), e)
    assert [x.art for x in ev] == ["VERSPAETUNG"] and "Geh um 12:14 los" in ev[0].text
    g = fahrt(Verbindung((S9(ist=5),)))  # zuletzt bekannt: +5, die Ist-Zeiten bleiben (D-112)
    assert bewerte(g, [], T(12, 2), e)[0].text == "Ohne aktuelle Daten: Geh um 12:14 los (letzter Stand)."
    a = g.verbindung.abschnitte[0]  # eine Zeit für alles (R15), aber ohne Prognose (D-06)
    assert (a.ab_soll, a.ab_ist, a.an_ist, a.echtzeit) == (T(12, 17), T(12, 22), T(12, 46), False)
    assert bewerte(g, [], T(12, 18), e) == []  # Soll vorbei, Ist noch nicht: kein ENDE
    assert bewerte(g, [Verbindung((S9(ist=5),))], T(12, 19), e) == []  # gleiche Losgehzeit: nichts Neues
    assert [x.art for x in bewerte(g, [], T(12, 22), e)] == ["ENDE"]
    h = fahrt(Verbindung((S9(ist=0), BUS())))
    assert bewerte(h, [], T(12, 20), e) == []  # nach der ersten Abfahrt keine Warnung für Vergangenes


def test_feste_fahrt_ohne_je_erhaltene_verbindung_zur_warnzeit():  # A4.4 I1
    e = E()
    f = feste_fahrten_heute(_fest(), date(2027, 6, 1), {})[0]  # Abfahrt 07:27
    assert bewerte(f, [], T(7, 7), e) == [Ereignis("WARNUNG_START", "Ohne aktuelle Daten: Geh um 07:19 los (Fahrplan).")]
    assert bewerte(f, [Verbindung((S9(ab=T(7, 27), ist=0),))], T(7, 9), e) == [] and f.verbindung is not None


def test_feste_ankunftsfahrt_ohne_daten_meldet_spaet_und_warnt_nach_erholung_normal():  # A4.4 R15 (Review I1)
    e, v = E(), Verbindung((S9(ab=T(6, 48), ist=0),))  # an 07:12, echte Warnzeit 06:28
    f = fahrt(None, art="fest", zeit=T(7, 27), ankunft=True)  # Ankunftszeit: keine Losgehzeit ohne Daten
    assert bewerte(f, [], T(4, 7), e) == []  # Abfrage-Anker −3 h ist keine Meldezeit: nachts kein Alarm
    assert bewerte(f, [v], T(5, 0), e) == [] and f.verbindung is v
    assert bewerte(f, [], T(6, 22), e) == []  # Verbindung bekannt: kein „keine Verbindungsdaten“
    assert [x.art for x in bewerte(f, [v], T(6, 28), e)] == ["WARNUNG_START"]
    g = fahrt(None, art="fest", zeit=T(7, 27), ankunft=True)
    assert bewerte(g, [], T(4, 7), e) == bewerte(g, [], T(6, 21), e) == []
    assert bewerte(g, [], T(6, 22), e) == [Ereignis("KEINE_VERBINDUNG", "Keine Verbindungsdaten, bitte selbst prüfen.")]
    assert bewerte(g, [], T(6, 24), e) == [] and "WARNUNG_START" not in g.gemeldet  # nicht doppelt
    assert bewerte(g, [v], T(6, 26), e) == []  # Verbindung gefunden, vor ihrer Warnzeit
    assert bewerte(g, [v], T(6, 28), e) == [Ereignis("WARNUNG_START", "Geh um 06:40 los, die S9 fährt um 06:48.")]
    assert bewerte(g, [v], T(6, 30), e) == bewerte(g, [v], T(6, 32), e) == []  # kein „klappt wieder“ hinterher
    # das Raster fragt bis zur geschätzten Abfahrt (07:27 − 45 Min.) weiter, die späte Meldezeit ist ein Rasterpunkt
    h = fahrt(None, art="fest", zeit=T(7, 27), ankunft=True)
    assert naechste_abfrage(h, T(4, 27)) == T(4, 32) and naechste_abfrage(h, T(6, 42)) is None
    assert naechste_abfrage(h, T(6, 22), 18) == T(6, 24)  # auch abseits des 5-Min.-Takts


AUSFALL_OHNE_DATEN = "Die S9 um 12:17 fällt aus. Gerade keine aktuellen Daten für eine Alternative, bitte selbst prüfen."


def test_bekannter_ausfall_ohne_daten_zur_warnzeit_meldet_ausfall_nie_geh_los():  # A4.4 R18 a
    e, a = E(), Verbindung((S9(ist=0, ausfall=True),))
    b = Verbindung((A("bus", "999", "Musterhausen", "Testdorf", T(12, 29), T(13, 5), ist=0),))
    f = fahrt(Verbindung((S9(ist=0),)))
    assert bewerte(f, [a], T(11, 30), e) == [] and f.verbindung is a  # bekannt, ohne Plan B, vor der Warnzeit
    assert bewerte(f, [], T(11, 56), e) == []
    ev = bewerte(f, [], T(11, 57), e)
    assert ev == [Ereignis("KEINE_VERBINDUNG", AUSFALL_OHNE_DATEN)]
    assert kanaele(ev[0], e, kont(), T(11, 57)) == {"bildschirm", "handy", "lampen", "ansage"}
    assert f.verbindung is a and {"WARNUNG_START", "KEINE_VERBINDUNG"} <= f.gemeldet  # Wand bleibt bei AUSFALL
    assert bewerte(f, [], T(11, 59), e) == bewerte(f, [a], T(12, 0), e) == []  # nicht doppelt, auch nach Erholung
    assert bewerte(f, [a, b], T(12, 1), e) == [Ereignis(  # Erholung mit Plan B: normale Bewertung
        "PLAN_B", "Die S9 um 12:17 fällt aus. Plan B: Geh um 12:21 los, der Bus 999 fährt um 12:29 nach Testdorf.")]


def test_plan_b_offen_ohne_daten_zur_warnzeit_meldet_plan_b_mit_zusatz():  # A4.4 R18 a
    e, a = E(), Verbindung((S9(ist=0, ausfall=True),))
    b = Verbindung((A("bus", "999", "Musterhausen", "Testdorf", T(12, 29), T(13, 5), ist=0),))
    f = fahrt(Verbindung((S9(ist=0),)))
    assert bewerte(f, [a, b], T(11, 30), e) == [] and f.verbindung is b  # Plan B steht fest, Warnzeit 12:09
    assert bewerte(f, [], T(12, 8), e) == []
    assert bewerte(f, [], T(12, 9), e) == [Ereignis(
        "PLAN_B", "Die S9 um 12:17 fällt aus. Plan B: Geh um 12:21 los, der Bus 999 fährt um 12:29 nach Testdorf. "
                  "Gerade keine aktuellen Daten, bitte selbst prüfen.")]
    assert f.verbindung is b and any(k.startswith("PLAN_B:") for k in f.gemeldet)  # die Wand zeigt Plan B
    assert not any(k.startswith("PLAN_B_OFFEN:") for k in f.gemeldet)
    assert bewerte(f, [], T(12, 11), e) == []
    assert bewerte(f, [a, b], T(12, 13), e) == bewerte(f, [a, b], T(12, 15), e) == []  # nicht noch einmal als neu


def test_bekannter_zustand_ohne_daten_rechnet_in_utc():  # A4.4 R18 a, Regel 17: Herbstnacht
    # 02:10 MEZ ist die zweite 02:xx-Stunde (01:10 UTC); Warnzeit 00:50 UTC = 02:50 MESZ, nach Wanduhr läge sie danach
    e, d = E(), datetime(2027, 10, 31, 1, 10, tzinfo=UTC).astimezone(BERLIN)
    zug = lambda ausfall=False: A("zug", "S9", "Musterhausen", "Beispielstadt", d, U(d, 24), ist=0, ausfall=ausfall)  # noqa: E731
    a = Verbindung((zug(True),))
    f = fahrt(Verbindung((zug(),)), zeit=d)
    assert bewerte(f, [a], U(d, -60), e) == [] and bewerte(f, [], U(d, -21), e) == []
    assert bewerte(f, [], U(d, -20), e) == [Ereignis(
        "KEINE_VERBINDUNG", "Die S9 um 02:10 fällt aus. Gerade keine aktuellen Daten für eine Alternative, bitte selbst prüfen.")]
    bus = Verbindung((A("bus", "999", "Musterhausen", "Testdorf", U(d, 20), U(d, 50), ist=0),))  # 02:30 MEZ
    g = fahrt(Verbindung((zug(),)), zeit=d)
    assert bewerte(g, [a, bus], U(d, -60), e) == [] and g.verbindung is bus
    assert bewerte(g, [], U(d, -1), e) == []  # Warnzeit von Plan B: 02:30 − 20 = 02:10 MEZ (01:10 UTC)
    assert bewerte(g, [], U(d, 0), e) == [Ereignis(
        "PLAN_B", "Die S9 um 02:10 fällt aus. Plan B: Geh um 02:22 los, der Bus 999 fährt um 02:30 nach Testdorf. "
                  "Gerade keine aktuellen Daten, bitte selbst prüfen.")]


def test_start_nach_abfahrt_wird_still_uebersprungen():
    v = Verbindung((S9(ist=0),))
    f = fahrt(v)  # z. B. Neustart nach Stromausfall nach der Abfahrt
    assert bewerte(f, [v], T(12, 18), E()) == [Ereignis("ENDE", "Die Verbindung ist vorbei.")]
    f2 = fahrt(Verbindung((S9(ist=0), BUS())))
    assert bewerte(f2, [f2.verbindung], T(12, 20), E()) == []
    assert "WARNUNG_START" in f2.gemeldet


def test_nach_der_letzten_abfahrt_kommt_ende_einmal():
    v = Verbindung((S9(ist=0), BUS()))
    f, e = fahrt(v), E()
    bewerte(f, [v], T(11, 57), e)
    assert bewerte(f, [v], T(12, 49), e) == []
    ev = bewerte(f, [v], T(12, 50), e)
    assert [x.art for x in ev] == ["ENDE"]
    assert bewerte(f, [v], T(12, 55), e) == []


def test_ausfall_nach_erster_abfahrt_wird_verfolgt():
    v = Verbindung((S9(ist=0), BUS()))
    f, e = fahrt(v), E()
    bewerte(f, [v], T(11, 57), e)
    kaputt = Verbindung((S9(ist=0), A("bus", "999", "Beispielstadt", "Testdorf", T(12, 50), T(13, 5),
                                      ausfall=True)))
    ev = bewerte(f, [kaputt], T(12, 30), e)  # S9 ist weg, Bus fällt aus, nichts anderes da
    assert [x.art for x in ev] == ["KEINE_VERBINDUNG"]


def test_fehlende_fahrt_gilt_erst_nach_zwei_antworten_in_folge_als_geplatzt():
    e = E()
    v = Verbindung((S9(ist=0),))
    andere = Verbindung((A("bus", "999", "Musterhausen", "Testdorf", T(12, 29), T(13, 5), ist=0),))
    f = fahrt(v)
    bewerte(f, [v], T(11, 57), e)
    assert bewerte(f, [andere], T(11, 59), e) == []    # einmal gefehlt: nichts
    assert bewerte(f, [v, andere], T(12, 1), e) == []  # wieder da
    assert bewerte(f, [andere], T(12, 3), e) == []     # fehlen - da - fehlen: nichts
    assert bewerte(f, [andere], T(12, 5), e) == [Ereignis(  # zweimal in Folge
        "PLAN_B", "Die S9 um 12:17 wird nicht mehr angeboten. Plan B: Geh um 12:21 los, "
                  "der Bus 999 fährt um 12:29 nach Testdorf.")]


# --- Kanäle -----------------------------------------------------------------
def test_verspaetung_nicht_auf_lampen_und_ansage():
    e, k, j = E(), kont(), T(12, 0)
    assert kanaele(Ereignis("VERSPAETUNG", "x"), e, k, j) == {"bildschirm", "handy"}
    assert kanaele(Ereignis("WARNUNG_START", "x"), e, k, j) == {"bildschirm", "handy", "lampen", "ansage"}
    assert kanaele(Ereignis("PLAN_B", "x"), e, k, j) == {"bildschirm", "handy", "lampen", "ansage"}
    assert kanaele(Ereignis("ENDE", "x"), e, k, j) == {"bildschirm"}


def test_unterwegs_nur_bildschirm_und_handy():  # A4.4 F3: zu Hause hört niemand zu, Voice Monkey sparen
    e, k, j = E(), kont(), T(12, 30)
    for art in ("PLAN_B", "KEINE_VERBINDUNG"):
        assert kanaele(Ereignis(art, "x"), e, k, j, unterwegs=True) == {"bildschirm", "handy"}
    assert kanaele(Ereignis("ENDE", "x"), e, k, j, unterwegs=True) == {"bildschirm"}
    for _ in range(180):
        k["voice_monkey"].zaehle(j)
    assert kanaele(Ereignis("PLAN_B", "x"), e, k, j, set(), unterwegs=True) == {"bildschirm", "handy"}  # kein Hinweis


def test_kanaele_schalter_aus():
    e = E(kanaele={"bildschirm": True, "handy": False, "lampen": False, "ansage": True})
    assert kanaele(Ereignis("WARNUNG_START", "x"), e, kont(), T(12, 0)) == {"bildschirm", "ansage"}


def test_voice_monkey_bei_180_kein_lampen_ansage_hinweis_einmal():
    k, j, e = kont(), T(12, 0), E()
    for _ in range(180):
        k["voice_monkey"].zaehle(j)
    schon = set()
    ev = Ereignis("WARNUNG_START", "x")
    erst = kanaele(ev, e, k, j, schon)
    assert erst == {"bildschirm", "handy", "hinweis_voice_monkey"}
    assert kanaele(ev, e, k, j, schon) == {"bildschirm", "handy"}
    # Verspätung wollte nie Lampen: kein Hinweis
    assert "hinweis_voice_monkey" not in kanaele(Ereignis("VERSPAETUNG", "x"), e, k, j, set())
    # neuer Monat: wieder erlaubt
    assert "lampen" in kanaele(ev, e, k, T(12, 0, (2027, 7, 1)), schon)


def test_voice_monkey_hinweis_nur_wenn_handy_dabei():
    k, j, schon = kont(), T(12, 0), set()
    for _ in range(180):
        k["voice_monkey"].zaehle(j)
    e = E(kanaele={"bildschirm": True, "handy": False, "lampen": True, "ansage": True})
    assert kanaele(Ereignis("WARNUNG_START", "x"), e, k, j, schon) == {"bildschirm"}
    assert schon == set()  # Hinweis noch offen, er kommt, sobald das Handy dabei ist


def test_ntfy_am_stopp_kein_handy():
    k, j = kont(), T(12, 0)
    for _ in range(200):
        k["ntfy"].zaehle(j)
    assert "handy" not in kanaele(Ereignis("VERSPAETUNG", "x"), E(), k, j)


# --- feste Fahrten ----------------------------------------------------------
def _fest(**kw):
    return E(feste_fahrten=[{"name": "Arbeit", "wochentage": [0, 1, 2, 3, 4], "zeit": "07:27",
                             "ankunft": False, "ziel": {"name": "Testdorf", "lat": 1.0, "lon": 2.0,
                                                        "stop_id": "x:1"}}], **kw)


def test_feste_fahrt_normaler_tag_und_wochenende():
    fs = feste_fahrten_heute(_fest(), date(2027, 6, 1), {"urlaub_bis": None, "keine_fahrt_am": None})
    assert [(f.id, f.art, f.zeit) for f in fs] == [("fest:2027-06-01:Arbeit", "fest", T(7, 27))]
    assert feste_fahrten_heute(_fest(), date(2027, 6, 5), {}) == []  # Samstag


def test_keine_feste_fahrt_an_fronleichnam_2027_im_urlaub_oder_keine_fahrt_tag():
    p = {"urlaub_bis": None, "keine_fahrt_am": None}
    assert date(2027, 5, 27).weekday() == 3  # Donnerstag
    assert feste_fahrten_heute(_fest(), date(2027, 5, 27), p) == []
    assert len(feste_fahrten_heute(_fest(), date(2027, 5, 20), p)) == 1
    assert len(feste_fahrten_heute(_fest(feiertage_bayern=False), date(2027, 5, 27), p)) == 1
    urlaub = {"urlaub_bis": "2027-06-06", "keine_fahrt_am": None}
    assert feste_fahrten_heute(_fest(), date(2027, 6, 4), urlaub) == []
    assert feste_fahrten_heute(_fest(), date(2027, 6, 6), urlaub) == []  # "bis" gilt einschließlich
    assert len(feste_fahrten_heute(_fest(), date(2027, 6, 7), urlaub)) == 1
    k = {"urlaub_bis": None, "keine_fahrt_am": "2027-06-02"}
    assert feste_fahrten_heute(_fest(), date(2027, 6, 2), k) == []
    assert len(feste_fahrten_heute(_fest(), date(2027, 6, 3), k)) == 1


def test_feste_fahrt_ohne_verbindung_bekommt_verbindung_bei_erster_abfrage():
    f = feste_fahrten_heute(_fest(), date(2027, 6, 1), {})[0]
    assert warnzeit(f, E()) == T(7, 7)
    v = Verbindung((S9(ab=T(7, 27), ist=0),))
    assert [x.art for x in bewerte(f, [v], T(7, 8), E())] == ["WARNUNG_START"]
    assert f.verbindung is v


def test_feste_fahrt_mit_ankunft_nimmt_spaeteste_rechtzeitige():
    e = E()
    v12, v32 = Verbindung((S9(ab=T(6, 48)),)), Verbindung((S9(ab=T(7, 8)),))  # an 07:12 / 07:32
    f = fahrt(None, art="fest", zeit=T(7, 27), ankunft=True)
    bewerte(f, [v12, v32], T(6, 0), e)
    assert f.verbindung is v12
    v52 = Verbindung((S9(ab=T(7, 28)),))  # an 07:52
    g = fahrt(None, art="fest", zeit=T(7, 27), ankunft=True)
    bewerte(g, [v52, v32], T(6, 0), e)
    assert g.verbindung is v32  # keine rechtzeitige: die früheste


def test_feste_ankunftsfahrt_erste_abfrage_reicht_fuer_lange_fahrten():  # A4.4 Z. 13 (A1.7 M7)
    g = fahrt(None, art="fest", zeit=T(13, 0), ankunft=True)
    erste = naechste_abfrage(g, datetime(2000, 1, 1, tzinfo=UTC))
    assert erste == T(8, 30)  # vorläufiger Anker 3 h vor der Ankunft, Raster ab D-90
    lang = Verbindung((A("zug", "ICE 1", "a", "b", T(9, 0), T(12, 55), ist=0),))  # fast 4 h Fahrt
    assert erste <= warnzeit(fahrt(lang, zeit=T(9, 0)), E()) == T(8, 40)  # die erste Abfrage kommt vor der Warnzeit


# --- Abfragetakt ------------------------------------------------------------
def _simuliere(f, start):
    j, n, punkte = start, 0, []
    while (p := naechste_abfrage(f, j)) is not None:
        punkte.append(p)
        j, n = p, n + 1
        assert n < 200
    return punkte


def test_abfragetakt_stufen():
    f = fahrt(Verbindung((S9(ist=0), BUS())))
    d = T(12, 17)
    assert naechste_abfrage(f, U(d, -200)) == U(d, -90)
    assert naechste_abfrage(f, U(d, -90)) == U(d, -80)
    assert naechste_abfrage(f, U(d, -31)) == U(d, -30)
    assert naechste_abfrage(f, U(d, -30)) == U(d, -25)
    assert naechste_abfrage(f, U(d, -25)) == U(d, -23)
    assert naechste_abfrage(f, U(d, -1)) == d
    assert naechste_abfrage(f, d) == U(d, 5)
    assert naechste_abfrage(f, U(d, 36)) is None  # letzter Punkt (D+35) >= letzte Abfahrt (D+33)


def test_simulierter_fahrtverlauf_hoechstens_40_abfragen():
    for tag in [(2027, 6, 1), (2027, 3, 28), (2027, 10, 31)]:
        ab = datetime(*tag, 2, 40, tzinfo=BERLIN) if tag != (2027, 6, 1) else T(12, 17)
        v = Verbindung((A("zug", "S9", "a", "b", ab, U(ab, 24), ist=0),
                        A("bus", "999", "b", "c", U(ab, 33), U(ab, 50), ist=0)))
        f = fahrt(v, zeit=ab)
        punkte = _simuliere(f, U(ab, -300))
        assert 25 <= len(punkte) <= 40, (tag, len(punkte))
        # streng aufsteigend in UTC, kein Punkt doppelt (Herbstnacht: gleiche Wandzeit, andere UTC-Zeit)
        utc = [p.astimezone(UTC) for p in punkte]
        assert utc == sorted(set(utc))


def test_warnung_kommt_genau_zur_warnzeit_im_abfrageraster():
    for vorlauf in (20, 39):
        e = E(warnvorlauf_min=vorlauf)
        f = fahrt(Verbindung((S9(ist=0),)))
        j, start = T(9, 0), None
        while start is None and (j := naechste_abfrage(f, j, vorlauf)) is not None:
            if [x.art for x in bewerte(f, [f.verbindung], j, e)] == ["WARNUNG_START"]:
                start = j
        assert start == warnzeit(f, e) == U(T(12, 17), -vorlauf), vorlauf


def test_abfragetakt_folgt_der_verspaetung():
    f = fahrt(Verbindung((S9(ist=5),)))
    assert naechste_abfrage(f, T(10, 0)) == U(T(12, 22), -90)


# --- Speichern --------------------------------------------------------------
def test_als_dict_aus_dict_rund_ueber_json():
    f = fahrt(Verbindung((S9(ist=5), BUS())), art="favorit", ankunft=True)
    f.gemeldet |= {"WARNUNG_START", "VERSPAETUNG:x:+5"}
    g = UeberwachteFahrt.aus_dict(json.loads(json.dumps(f.als_dict())))
    assert g == f
    leer = feste_fahrten_heute(_fest(), date(2027, 6, 1), {})[0]
    assert UeberwachteFahrt.aus_dict(json.loads(json.dumps(leer.als_dict()))) == leer


# --- Unterwegs-Zweig ohne Schleife (Ruling A2.1-R8) -------------------------------------
def _unterwegs_alt(l, jetzt):
    """Die frühere Schleife, nur zum Vergleich."""
    j, p = jetzt.astimezone(UTC), l.astimezone(UTC)
    while p - timedelta(minutes=5) > j:
        p -= timedelta(minutes=5)
    return p.astimezone(BERLIN) if p > j else None


def test_unterwegs_gleiches_ergebnis_wie_die_alte_schleife():
    f = fahrt(Verbindung((S9(ist=0), BUS())))
    f.gemeldet.add("UNTERWEGS")
    l = T(12, 50)
    mikro = timedelta(microseconds=1)
    rasterpunkt = l - timedelta(minutes=20)
    for j in (rasterpunkt, rasterpunkt - mikro, rasterpunkt + mikro, l, l - mikro, l + mikro,
              l + timedelta(minutes=7), l - timedelta(hours=3), l - timedelta(minutes=5),
              l - timedelta(minutes=5, microseconds=1), l - timedelta(minutes=5) + mikro,
              l - timedelta(minutes=12, seconds=30)):
        assert naechste_abfrage(f, j) == _unterwegs_alt(l, j), j


def test_unterwegs_nach_neustart_mit_epoche_ist_schnell():
    import time
    f = fahrt(Verbindung((S9(ist=0), BUS())))
    f.gemeldet.add("UNTERWEGS")
    start = time.perf_counter()
    p = naechste_abfrage(f, datetime(2000, 1, 1, tzinfo=UTC))
    assert time.perf_counter() - start < 0.5
    l = T(12, 50)
    assert p is not None and p <= datetime(2000, 1, 1, 0, 5, tzinfo=UTC) and (l - p) % timedelta(minutes=5) == timedelta(0)


# --- D-114 Erholung, D-115 Gründe -------------------------------------------------------------
def test_erholung_auf_lampen_und_ansage_unterwegs_nur_bildschirm_und_handy():
    e, k, j = E(), kont(), T(12, 0)
    ev = Ereignis("ERHOLUNG", "x")
    assert kanaele(ev, e, k, j) == {"bildschirm", "handy", "lampen", "ansage"}
    assert kanaele(ev, e, k, j, unterwegs=True) == {"bildschirm", "handy"}


def kv_grund(f):
    return [k for k in f.gemeldet if k.startswith("KV_GRUND:")]


def test_grund_ausfall_anschluss_weg_mit_marke_und_text():
    e = E()
    a = Verbindung((S9(ist=0, ausfall=True),))
    f = fahrt(a)
    assert bewerte(f, [a], T(12, 0), e) == [Ereignis(
        "KEINE_VERBINDUNG", "Die S9 um 12:17 fällt aus. Es gibt gerade keine Ersatzverbindung.")]
    assert kv_grund(f) == ["KV_GRUND:ausfall"]

    knapp = Verbindung((S9(ist=6), BUS(T(12, 45))))
    f = fahrt(Verbindung((S9(ist=0), BUS(T(12, 45)))))
    assert bewerte(f, [knapp], T(12, 4), e) == [Ereignis(
        "KEINE_VERBINDUNG", "Der Anschluss in Beispielstadt ist weg. Alternative selbst prüfen.")]
    assert kv_grund(f) == ["KV_GRUND:anschluss"]
    heil = Verbindung((S9(ist=0), BUS(T(12, 45))))
    bewerte(f, [heil], T(12, 6), e)
    assert [x.art for x in bewerte(f, [heil], T(12, 8), e)] == ["ERHOLUNG"] and kv_grund(f) == []

    andere = Verbindung((A("bus", "998", "Musterhausen", "Testdorf", T(11, 0), T(11, 30), ist=0),))
    f = fahrt(Verbindung((S9(ist=0),)))
    bewerte(f, [andere], T(12, 0), e)
    assert bewerte(f, [andere], T(12, 2), e) == [Ereignis(
        "KEINE_VERBINDUNG", "Die Verbindung wird nicht mehr angeboten. Alternative selbst prüfen.")]
    assert kv_grund(f) == ["KV_GRUND:weg"]


def test_grund_anschluss_ohne_daten_zur_warnzeit():
    e = E()
    knapp = Verbindung((S9(ist=6), BUS(T(12, 45))))
    f = fahrt(Verbindung((S9(ist=0), BUS(T(12, 45)))))
    assert bewerte(f, [knapp], T(11, 30), e) == []
    assert bewerte(f, [], T(12, 3), e) == [Ereignis(
        "KEINE_VERBINDUNG", "Der Anschluss in Beispielstadt ist weg. "
                            "Gerade keine aktuellen Daten für eine Alternative, bitte selbst prüfen.")]
    assert kv_grund(f) == ["KV_GRUND:anschluss"]
