from datetime import datetime, timedelta, timezone

import pytest

from wandanzeige.modelle import (
    BERLIN, Abschnitt, Ansicht, Status, Verbindung, losgehzeit, status_aus,
    status_text, zu_berlin, KontingentErschoepft,
)

SOLL = datetime(2027, 3, 1, 12, 17, tzinfo=BERLIN)


def test_ohne_echtzeit_nie_puenktlich():
    assert status_aus(SOLL, SOLL, False, False) is Status.KEINE_PROGNOSE
    assert status_aus(SOLL, None, True, False) is Status.KEINE_PROGNOSE
    assert status_aus(SOLL, None, False, False) is Status.KEINE_PROGNOSE


def test_ausfall_geht_vor():
    assert status_aus(SOLL, None, False, True) is Status.AUSFALL
    assert status_aus(SOLL, SOLL + timedelta(minutes=9), True, True) is Status.AUSFALL


def test_verspaetet_ab_60_s():
    assert status_aus(SOLL, SOLL + timedelta(seconds=59), True, False) is Status.PUENKTLICH
    assert status_aus(SOLL, SOLL + timedelta(seconds=60), True, False) is Status.VERSPAETET
    assert status_aus(SOLL, SOLL - timedelta(minutes=2), True, False) is Status.PUENKTLICH


def test_status_text():
    assert status_text(Status.PUENKTLICH, SOLL, SOLL) == "pünktlich"
    assert status_text(Status.VERSPAETET, SOLL, SOLL + timedelta(minutes=5)) == "+5"
    assert status_text(Status.VERSPAETET, SOLL, SOLL + timedelta(seconds=60)) == "+1"
    assert status_text(Status.AUSFALL, SOLL, None) == "fällt aus"
    assert status_text(Status.KEINE_PROGNOSE, SOLL, None) == "keine Prognose"


def test_zeiten_mit_versatz_werden_berlin():
    # Nacht der Umstellung auf Sommerzeit: 01:30 UTC ist schon 03:30 MESZ
    a = zu_berlin("2027-03-28T01:30:00Z")
    assert (a.hour, a.minute, a.utcoffset()) == (3, 30, timedelta(hours=2))
    # Ende der Sommerzeit: 00:30 UTC ist 02:30 MESZ, eine Stunde später 02:30 MEZ
    b = zu_berlin("2027-10-31T00:30:00Z")
    assert (b.hour, b.minute, b.utcoffset()) == (2, 30, timedelta(hours=2))
    c = zu_berlin("2027-10-31T01:30:00+00:00")
    assert (c.hour, c.minute, c.utcoffset()) == (2, 30, timedelta(hours=1))
    d = zu_berlin("2027-03-01T12:17:00+01:00")
    assert d.tzinfo is BERLIN and d.hour == 12
    with pytest.raises(ValueError):
        zu_berlin("2027-03-01T12:17:00")  # ohne Versatz mehrdeutig


def _abschnitt(art, ab_soll, ab_ist=None):
    return Abschnitt(art, "S9", "A", "B", ab_soll, ab_ist, ab_soll, None, True, False, "f1")


def test_losgehzeit_erste_fahrt_minus_fussweg():
    fuss = _abschnitt("fuss", datetime(2027, 3, 1, 12, 5, tzinfo=BERLIN))
    zug = _abschnitt("zug", SOLL)
    assert losgehzeit(Verbindung((fuss, zug)), 5) == datetime(2027, 3, 1, 12, 12, tzinfo=BERLIN)
    # Ist-Abfahrt geht vor Soll
    spaet = _abschnitt("zug", SOLL, SOLL + timedelta(minutes=3))
    assert losgehzeit(Verbindung((spaet,)), 5) == datetime(2027, 3, 1, 12, 15, tzinfo=BERLIN)


def test_losgehzeit_ohne_fahrt_fehler():
    with pytest.raises(ValueError):
        losgehzeit(Verbindung((_abschnitt("fuss", SOLL),)), 5)


def test_enums_und_ausnahme():
    assert [a.name for a in Ansicht] == [
        "DASHBOARD", "ABFAHRTEN", "ROUTE", "WARNUNG", "AUSWAHL",
        "EINSTELLUNGEN_QR", "PASSWORT_CODE", "SCHLAF", "UHR_WIRD_GESTELLT"]
    assert issubclass(KontingentErschoepft, Exception)
    from wandanzeige.quellen import QuelleFehler
    assert issubclass(QuelleFehler, Exception)


def test_umstellung_herbst_rechnet_ueber_utc():
    # Soll 02:50 MESZ (00:50Z), Ist 02:05 MEZ (01:05Z): echt 15 Minuten später
    soll = zu_berlin("2027-10-31T00:50:00Z")
    ist = zu_berlin("2027-10-31T01:05:00Z")
    assert (soll.hour, soll.minute, ist.hour, ist.minute) == (2, 50, 2, 5)
    assert status_aus(soll, ist, True, False) is Status.VERSPAETET
    assert status_text(Status.VERSPAETET, soll, ist) == "+15"


def test_umstellung_fruehling_rechnet_ueber_utc():
    # Soll 01:58 MEZ (00:58Z), Ist 03:01 MESZ (01:01Z): echt +3
    soll = zu_berlin("2027-03-28T00:58:00Z")
    ist = zu_berlin("2027-03-28T01:01:00Z")
    assert (soll.hour, ist.hour) == (1, 3)
    assert status_text(Status.VERSPAETET, soll, ist) == "+3"


def test_losgehzeit_ueber_umstellung():
    # Zug 03:02 MESZ (01:02Z), 5 Min. Fußweg: Losgehen 00:57Z = 01:57 MEZ (nicht 02:57+01:00)
    zug = _abschnitt("zug", zu_berlin("2027-03-28T01:02:00Z"))
    los = losgehzeit(Verbindung((zug,)), 5)
    assert los == zu_berlin("2027-03-28T00:57:00Z") and (los.hour, los.minute) == (1, 57)
    assert los.utcoffset() == timedelta(hours=1)
    # Herbst: Zug 02:02 MEZ (01:02Z), Fußweg 5 Min -> 02:57 MESZ (00:57Z)
    z2 = _abschnitt("zug", zu_berlin("2027-10-31T01:02:00Z"))
    l2 = losgehzeit(Verbindung((z2,)), 5)
    assert l2 == zu_berlin("2027-10-31T00:57:00Z") and l2.utcoffset() == timedelta(hours=2)


def test_utc_konstante():
    from wandanzeige.modelle import UTC
    assert UTC == timezone.utc
