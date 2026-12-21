from datetime import datetime, timedelta

from wandanzeige.ansicht import (
    OVERLAY_DAUER, Zustand, bildschirm_an, ist_schlafenszeit, schlafbeginn, waehle_ansicht,
)
from wandanzeige.modelle import BERLIN, UTC, Ansicht

E = {"schlaf_ab": "01:00", "spaetestens_wach": "10:00"}


def t(monat, tag, std, minute=0, fold=0):
    return datetime(2027, monat, tag, std, minute, tzinfo=BERLIN, fold=fold)


def z(**kw):
    return Zustand(**{"uhr_gestellt": True, **kw})


def test_vorrang_warnung_route_abfahrten_dashboard():
    jetzt = t(3, 1, 12)
    assert waehle_ansicht(z(), jetzt, E) is Ansicht.DASHBOARD
    assert waehle_ansicht(z(abfahrten_offen=True), jetzt, E) is Ansicht.ABFAHRTEN
    assert waehle_ansicht(z(abfahrten_offen=True, route="R"), jetzt, E) is Ansicht.ROUTE
    assert waehle_ansicht(z(abfahrten_offen=True, route="R", warnungen=("W",)), jetzt, E) is Ansicht.WARNUNG


def test_um_eins_schlaf_und_route_zu():
    offen = z(route="R", abfahrten_offen=True, filter="nur Busse")
    zu = schlafbeginn(offen)
    assert zu.route is None and zu.abfahrten_offen is False and zu.filter is None
    assert waehle_ansicht(zu, t(3, 2, 1), E) is Ansicht.SCHLAF
    assert not bildschirm_an(Ansicht.SCHLAF)
    assert bildschirm_an(Ansicht.DASHBOARD)


def test_schlafgrenzen_und_wecker():
    assert waehle_ansicht(z(), t(3, 2, 0, 59), E) is Ansicht.DASHBOARD
    assert waehle_ansicht(z(), t(3, 2, 1), E) is Ansicht.SCHLAF
    assert waehle_ansicht(z(), t(3, 2, 9, 59), E) is Ansicht.SCHLAF
    assert waehle_ansicht(z(), t(3, 2, 10), E) is Ansicht.DASHBOARD
    wecker = z(geweckt_am=t(3, 2, 6, 30))
    assert waehle_ansicht(wecker, t(3, 2, 6, 30), E) is Ansicht.DASHBOARD
    # der Wecker von heute gilt nicht für die nächste Nacht
    assert waehle_ansicht(wecker, t(3, 3, 2), E) is Ansicht.SCHLAF
    # Wecker vor 01:00 (gestern Abend) weckt nicht für die Nacht
    assert waehle_ansicht(z(geweckt_am=t(3, 1, 23)), t(3, 2, 3), E) is Ansicht.SCHLAF


def test_warnung_nachts_dann_wieder_schlaf():
    assert waehle_ansicht(z(warnungen=("W",)), t(3, 2, 3), E) is Ansicht.WARNUNG
    assert waehle_ansicht(z(), t(3, 2, 3, 20), E) is Ansicht.SCHLAF


def test_zeig_die_zuege_nachts_dann_wegsagen():
    assert waehle_ansicht(z(abfahrten_offen=True), t(3, 2, 2), E) is Ansicht.ABFAHRTEN
    assert waehle_ansicht(z(abfahrten_offen=False), t(3, 2, 2, 5), E) is Ansicht.SCHLAF


def test_ohne_gestellte_uhr_immer_uhr_wird_gestellt():
    a = z(uhr_gestellt=False, warnungen=("W",), route="R", abfahrten_offen=True,
          overlay=(Ansicht.AUSWAHL, t(3, 1, 12)))
    for jetzt in (t(3, 1, 12), t(3, 2, 3)):
        assert waehle_ansicht(a, jetzt, E) is Ansicht.UHR_WIRD_GESTELLT
    assert bildschirm_an(Ansicht.UHR_WIRD_GESTELLT)


def test_verdraengte_route_kehrt_zurueck():
    mit = z(route="R", warnungen=("W",), verdraengt=Ansicht.ROUTE)
    assert waehle_ansicht(mit, t(3, 1, 12), E) is Ansicht.WARNUNG
    ohne = z(route="R", verdraengt=Ansicht.ROUTE)
    assert waehle_ansicht(ohne, t(3, 1, 12, 30), E) is Ansicht.ROUTE


def test_zeitumstellung_herbst_2027_10_31():
    assert waehle_ansicht(z(), t(10, 31, 1, 30), E) is Ansicht.SCHLAF
    # doppelte Wandstunde 02:xx: beide Male Schlaf
    assert waehle_ansicht(z(), t(10, 31, 2, 30, fold=0), E) is Ansicht.SCHLAF
    assert waehle_ansicht(z(), t(10, 31, 2, 30, fold=1), E) is Ansicht.SCHLAF
    # Wecker in der ersten 02:30 (fold=0) gilt auch in der zweiten
    w = z(geweckt_am=t(10, 31, 2, 30, fold=0))
    assert waehle_ansicht(w, t(10, 31, 2, 30, fold=1), E) is Ansicht.DASHBOARD
    # 10:00 Wandzeit weckt, auch nach der längeren Nacht
    assert waehle_ansicht(z(), t(10, 31, 10), E) is Ansicht.DASHBOARD
    assert waehle_ansicht(z(), t(10, 31, 9, 59), E) is Ansicht.SCHLAF


def test_zeitumstellung_fruehling_2027_03_28():
    assert waehle_ansicht(z(), t(3, 28, 1, 30), E) is Ansicht.SCHLAF
    assert waehle_ansicht(z(), t(3, 28, 3, 30), E) is Ansicht.SCHLAF
    assert waehle_ansicht(z(), t(3, 28, 10), E) is Ansicht.DASHBOARD
    assert ist_schlafenszeit(t(3, 28, 0, 59), E, None) is False


def test_overlay_endet_nach_zwei_minuten():
    start = t(3, 1, 12)
    o = z(overlay=(Ansicht.AUSWAHL, start))
    assert OVERLAY_DAUER == timedelta(minutes=2)
    assert waehle_ansicht(o, start + timedelta(minutes=1, seconds=59), E) is Ansicht.AUSWAHL
    assert waehle_ansicht(o, start + timedelta(minutes=2), E) is Ansicht.DASHBOARD
    # Warnung geht vor Overlay
    assert waehle_ansicht(z(overlay=(Ansicht.EINSTELLUNGEN_QR, start), warnungen=("W",)), start, E) is Ansicht.WARNUNG


def test_overlay_rechnet_ueber_utc_bei_zeitumstellung():
    start = t(10, 31, 2, 59, fold=0)  # 00:59 UTC
    ende = start.astimezone(UTC) + timedelta(minutes=2)
    o = z(overlay=(Ansicht.PASSWORT_CODE, start))
    # Wandzeit-Differenz wäre 61 Min. (02:59 fold0 -> 02:00 fold1 sind 1 Min. nach UTC)
    assert waehle_ansicht(o, (ende - timedelta(seconds=1)).astimezone(BERLIN), E) is Ansicht.PASSWORT_CODE
    assert waehle_ansicht(o, ende.astimezone(BERLIN), E) is not Ansicht.PASSWORT_CODE
