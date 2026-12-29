import asyncio
from datetime import date, datetime, timedelta

import pytest

from wandanzeige.modelle import BERLIN, UTC
from wandanzeige.quellen import QuelleFehler
from wandanzeige.quellen.kalender import Termin, hole_ics, termine

URL = "https://kalender.example.invalid/geheim-abc123/basic.ics"


def lokal(t):
    return t.astimezone(BERLIN).strftime("%Y-%m-%d %H:%M")


def test_woechentlich_mit_exdate_und_verschobenem_einzeltermin(lade_fixture):
    ts = termine([("Kalender 1", lade_fixture("kalender/syn_woechentlich.ics"))], date(2027, 3, 1), 36)
    assert [(t.titel, lokal(t.beginn)) for t in ts] == [
        ("Wochenrunde", "2027-03-01 08:00"),
        ("Wochenrunde", "2027-03-08 08:00"),  # 15.3. ist per EXDATE entfallen
        ("Wochenrunde (verschoben)", "2027-03-23 09:30"),  # RECURRENCE-ID vom 22.3.
        ("Wochenrunde", "2027-03-29 08:00"),  # nach der Umstellung vom 28.3.: weiter 08:00 Wandzeit
        ("Wochenrunde", "2027-04-05 08:00"),
    ]
    assert all(t.kalender == "Kalender 1" and not t.ganztags for t in ts)
    # 29.3. 08:00 CEST = 06:00 UTC, 8.3. 08:00 CET = 07:00 UTC
    assert ts[3].beginn.astimezone(UTC).hour == 6 and ts[1].beginn.astimezone(UTC).hour == 7


def test_ganztaegig(lade_fixture):
    ts = termine([("K", lade_fixture("kalender/syn_ganztags.ics"))], date(2027, 10, 29), 4)
    ein, mehr = sorted(ts, key=lambda t: t.titel)
    assert ein.titel == "Ganztagstermin" and ein.ganztags
    assert ein.beginn == datetime(2027, 10, 31, tzinfo=BERLIN)
    assert ein.ende == datetime(2027, 11, 1, tzinfo=BERLIN)
    assert mehr.ganztags and mehr.beginn == datetime(2027, 10, 29, tzinfo=BERLIN)
    assert mehr.ende == datetime(2027, 11, 1, tzinfo=BERLIN)  # DTEND ist exklusiv


def test_ganztaegig_ausserhalb_des_fensters_fehlt(lade_fixture):
    assert termine([("K", lade_fixture("kalender/syn_ganztags.ics"))], date(2027, 11, 2), 3) == []


def test_termin_ueber_mitternacht_und_zeitumstellung_herbst(lade_fixture):
    ts = termine([("K", lade_fixture("kalender/syn_nacht.ics"))], date(2027, 10, 30), 3)
    n = next(t for t in ts if t.titel == "Nachtschicht Herbst")
    assert lokal(n.beginn) == "2027-10-30 23:00" and lokal(n.ende) == "2027-10-31 03:00"
    # 23:00 CEST -> 03:00 CET sind wegen der zusätzlichen Stunde 5 Stunden (nur über UTC richtig)
    assert n.ende.astimezone(UTC) - n.beginn.astimezone(UTC) == timedelta(hours=5)


def test_termin_ueber_mitternacht_und_zeitumstellung_fruehling(lade_fixture):
    ts = termine([("K", lade_fixture("kalender/syn_nacht.ics"))], date(2027, 3, 27), 2)
    n = next(t for t in ts if t.titel == "Nachtschicht Fruehling")
    assert lokal(n.beginn) == "2027-03-27 23:00" and lokal(n.ende) == "2027-03-28 04:00"
    assert n.ende.astimezone(UTC) - n.beginn.astimezone(UTC) == timedelta(hours=4)  # eine Stunde fehlt


def test_utc_termin_wird_nach_berlin_gewandelt_und_sortiert(lade_fixture):
    ts = termine([("K", lade_fixture("kalender/syn_nacht.ics"))], date(2027, 10, 30), 3)
    u = next(t for t in ts if t.titel == "Utc-Termin")
    assert lokal(u.beginn) == "2027-10-31 02:00" and u.beginn.tzinfo is BERLIN
    keys = [t.beginn.astimezone(UTC) for t in ts]
    assert keys == sorted(keys)


def test_mehrere_kalender_behalten_ihren_namen(lade_fixture):
    ts = termine([("A", lade_fixture("kalender/syn_ganztags.ics")),
                  ("B", lade_fixture("kalender/syn_woechentlich.ics"))], date(2027, 3, 1), 2)
    assert {t.kalender for t in ts} == {"B"}
    assert isinstance(ts[0], Termin)


def test_kaputte_ics_ergibt_quellenfehler():
    with pytest.raises(QuelleFehler):
        termine([("K", b"<html>Fehler</html>")], date(2027, 3, 1), 7)


def test_leere_ics_liste_ergibt_leere_liste():
    assert termine([], date(2027, 3, 1), 7) == []


def run(c):
    return asyncio.run(c)


def test_abgesagte_termine_verschwinden():  # D-180
    """Einzeln, als ganze Serie und als einzelner Termin einer Serie; ein bestätigter Termin einer abgesagten Serie bleibt."""
    def ev(*zeilen):
        return "\r\n".join(("BEGIN:VEVENT", "DTSTAMP:20270101T000000Z", *zeilen, "END:VEVENT", ""))
    serie = "RRULE:FREQ=DAILY;COUNT=3"
    roh = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//DE\r\n"
           + ev("UID:a", "DTSTART:20270302T100000Z", "STATUS:CANCELLED", "SUMMARY:abgesagt")
           + ev("UID:b", "DTSTART:20270302T110000Z", "STATUS:confirmed", "SUMMARY:findet statt")
           + ev("UID:s", "DTSTART:20270302T120000Z", serie, "SUMMARY:Serie")
           + ev("UID:s", "RECURRENCE-ID:20270303T120000Z", "DTSTART:20270303T120000Z", "STATUS:cancelled", "SUMMARY:Serie")
           + ev("UID:t", "DTSTART:20270302T130000Z", serie, "STATUS:CANCELLED", "SUMMARY:abgesagte Serie")
           + ev("UID:t", "RECURRENCE-ID:20270304T130000Z", "DTSTART:20270304T140000Z", "STATUS:CONFIRMED", "SUMMARY:doch")
           + "END:VCALENDAR\r\n").encode()
    assert [(t.titel, lokal(t.beginn)) for t in termine([("K", roh)], date(2027, 3, 1), 7)] == [
        ("findet statt", "2027-03-02 12:00"), ("Serie", "2027-03-02 13:00"), ("Serie", "2027-03-04 13:00"),
        ("doch", "2027-03-04 15:00")]


def test_hole_ics_ok(lade_fixture):
    a = _Attrappe([lade_fixture("kalender/syn_ganztags.ics")])
    assert run(hole_ics(_AttrappenSitzung(a), URL)).startswith(b"BEGIN:VCALENDAR")


@pytest.mark.parametrize("inhalt", [b"<html>Anmelden</html>", b""])
def test_hole_ics_keine_ics_ergibt_quellenfehler_ohne_url(inhalt):
    with pytest.raises(QuelleFehler) as e:
        run(hole_ics(_AttrappenSitzung(_Attrappe([inhalt])), URL))
    assert "geheim-abc123" not in str(e.value)


@pytest.mark.parametrize("fehler", [dict(status=429), dict(status=500), dict(status=404),
                                    dict(fehler=asyncio.TimeoutError())])
def test_hole_ics_fehler_ergeben_quellenfehler_ohne_url_im_text(fake_sitzung, fehler):
    fake_sitzung.antworte(URL, **fehler)
    with pytest.raises(QuelleFehler) as e:
        run(hole_ics(fake_sitzung, URL))
    assert "geheim-abc123" not in str(e.value)


class _Inhalt:
    def __init__(self, teile):
        self.teile, self.gelesen = teile, 0

    async def iter_chunked(self, n):
        for t in self.teile:
            self.gelesen += 1
            yield t


class _Attrappe:
    """Antwort mit content.iter_chunked; read() darf nie benutzt werden."""

    def __init__(self, teile, laenge=None):
        self.status, self.content = 200, _Inhalt(teile)
        self.headers = {} if laenge is None else {"Content-Length": str(laenge)}

    def raise_for_status(self):
        pass

    async def read(self):
        raise AssertionError("read() lädt alles in den Speicher")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


class _AttrappenSitzung:
    def __init__(self, antwort):
        self.antwort = antwort

    def get(self, url, **_):
        return self.antwort


def test_hole_ics_bricht_bei_zu_viel_Inhalt_ab_ohne_den_Rest_zu_laden(monkeypatch):
    from wandanzeige.quellen import kalender
    monkeypatch.setattr(kalender, "MAX_BYTES", 100)
    a = _Attrappe([b"BEGIN:VCALENDAR\n" + b"x" * 60] + [b"y" * 60] * 50)
    with pytest.raises(QuelleFehler):
        run(hole_ics(_AttrappenSitzung(a), URL))
    assert a.content.gelesen == 2  # nach dem zweiten Teil (136 > 100) Schluss


def test_hole_ics_bricht_bei_grosser_content_length_sofort_ab(monkeypatch):
    from wandanzeige.quellen import kalender
    monkeypatch.setattr(kalender, "MAX_BYTES", 100)
    a = _Attrappe([b"BEGIN:VCALENDAR\n"], laenge=101)
    with pytest.raises(QuelleFehler):
        run(hole_ics(_AttrappenSitzung(a), URL))
    assert a.content.gelesen == 0


def test_hole_ics_liest_in_teilen_ok():
    a = _Attrappe([b"BEGIN:VCALEN", b"DAR\nEND:VCALENDAR\n"])
    assert run(hole_ics(_AttrappenSitzung(a), URL)) == b"BEGIN:VCALENDAR\nEND:VCALENDAR\n"
