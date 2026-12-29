"""geraet/kalender.py gegen die Fälle und die Ergebnisse der Pi-Fassung (recurring-ical-events)."""
import asyncio
import random
import re
import tracemalloc
from datetime import date, datetime, timedelta
from pathlib import Path

import aiohttp
import pytest

import kalender_mp
from geraet import kalender
from geraet.kalender import Termin, hole_ics, termine
from wandanzeige.modelle import BERLIN, UTC
from wandanzeige.quellen import QuelleFehler
from wandanzeige.quellen import kalender as pi

FIXTURES = Path(__file__).resolve().parents[2] / "pi" / "tests" / "fixtures" / "kalender"
URL = "https://kalender.example.invalid/geheim-abc123/basic.ics"


def lade(name):
    return (FIXTURES / name).read_bytes()


def lokal(t):
    return t.astimezone(BERLIN).strftime("%Y-%m-%d %H:%M")


def ics(*events, kopf=()):
    zeilen = ["BEGIN:VCALENDAR", "VERSION:2.0", *kopf]
    for e in events:
        zeilen += ["BEGIN:VEVENT", *e, "END:VEVENT"]
    return ("\r\n".join(zeilen + ["END:VCALENDAR"]) + "\r\n").encode()


def holen(teile, **kw):
    a = kalender_mp.Antwort(teile)
    for k, v in kw.items():
        setattr(a, k, v)
    return asyncio.run(hole_ics(a, URL))


# --- die Fälle aus code/pi/tests/test_kalender.py ---------------------------------------------------

def test_woechentlich_mit_exdate_und_verschobenem_einzeltermin():
    ts = termine([("Kalender 1", lade("syn_woechentlich.ics"))], date(2027, 3, 1), 36)
    assert [(t.titel, lokal(t.beginn)) for t in ts] == [
        ("Wochenrunde", "2027-03-01 08:00"), ("Wochenrunde", "2027-03-08 08:00"),
        ("Wochenrunde (verschoben)", "2027-03-23 09:30"), ("Wochenrunde", "2027-03-29 08:00"),
        ("Wochenrunde", "2027-04-05 08:00")]
    assert all(t.kalender == "Kalender 1" and not t.ganztags for t in ts)
    assert ts[3].beginn.astimezone(UTC).hour == 6 and ts[1].beginn.astimezone(UTC).hour == 7


def test_ganztaegig():
    ein, mehr = sorted(termine([("K", lade("syn_ganztags.ics"))], date(2027, 10, 29), 4), key=lambda t: t.titel)
    assert ein.titel == "Ganztagstermin" and ein.ganztags
    assert ein.beginn == datetime(2027, 10, 31, tzinfo=BERLIN) and ein.ende == datetime(2027, 11, 1, tzinfo=BERLIN)
    assert mehr.ganztags and mehr.beginn == datetime(2027, 10, 29, tzinfo=BERLIN)
    assert mehr.ende == datetime(2027, 11, 1, tzinfo=BERLIN)
    assert termine([("K", lade("syn_ganztags.ics"))], date(2027, 11, 2), 3) == []


@pytest.mark.parametrize("von,tage,titel,beginn,ende,stunden", [
    (date(2027, 10, 30), 3, "Nachtschicht Herbst", "2027-10-30 23:00", "2027-10-31 03:00", 5),
    (date(2027, 3, 27), 2, "Nachtschicht Fruehling", "2027-03-27 23:00", "2027-03-28 04:00", 4)])
def test_ueber_mitternacht_und_zeitumstellung(von, tage, titel, beginn, ende, stunden):
    n = next(t for t in termine([("K", lade("syn_nacht.ics"))], von, tage) if t.titel == titel)
    assert lokal(n.beginn) == beginn and lokal(n.ende) == ende
    assert n.ende.astimezone(UTC) - n.beginn.astimezone(UTC) == timedelta(hours=stunden)


def test_utc_termin_wird_nach_berlin_gewandelt_und_sortiert():
    ts = termine([("K", lade("syn_nacht.ics"))], date(2027, 10, 30), 3)
    u = next(t for t in ts if t.titel == "Utc-Termin")
    assert lokal(u.beginn) == "2027-10-31 02:00" and u.beginn.tzinfo is BERLIN
    keys = [t.beginn.astimezone(UTC) for t in ts]
    assert keys == sorted(keys)


def test_mehrere_kalender_kaputt_und_leer():
    ts = termine([("A", lade("syn_ganztags.ics")), ("B", lade("syn_woechentlich.ics"))], date(2027, 3, 1), 2)
    assert {t.kalender for t in ts} == {"B"} and isinstance(ts[0], Termin)
    for kaputt in (b"<html>Fehler</html>", b"", lade("syn_ganztags.ics")[:120]):
        with pytest.raises(QuelleFehler):
            termine([("K", kaputt)], date(2027, 3, 1), 7)
    assert termine([], date(2027, 3, 1), 7) == []


def test_hole_ics_ok_und_in_teilen():
    assert holen([lade("syn_ganztags.ics")]).startswith(b"BEGIN:VCALENDAR")
    assert holen([b"BEGIN:VCALEN", b"DAR\nEND:VCALENDAR\n"]) == b"BEGIN:VCALENDAR\nEND:VCALENDAR\n"


@pytest.mark.parametrize("inhalt", [b"<html>Anmelden</html>", b"", b"BEGIN:VCALENDAR\nBEGIN:VEVENT\n"])
def test_hole_ics_keine_ics_ergibt_quellenfehler_ohne_url(inhalt):
    with pytest.raises(QuelleFehler) as e:
        holen([inhalt])
    assert "geheim-abc123" not in str(e.value)


@pytest.mark.parametrize("status,fehler", [(429, None), (500, None), (404, None), (200, asyncio.TimeoutError()),
                                           (200, aiohttp.ClientError(URL)), (200, OSError(URL)), (200, ValueError(URL))])
def test_hole_ics_fehler_ohne_url_im_text(status, fehler):
    def pruefe():
        if fehler:
            raise fehler
        if status >= 400:
            raise aiohttp.ClientError("HTTP %d %s" % (status, URL))

    with pytest.raises(QuelleFehler) as e:
        holen([], status=status, raise_for_status=pruefe)
    assert "geheim-abc123" not in str(e.value)
    assert e.value.__context__ is None  # auch ein Traceback zeigt die Adresse nicht


def test_hole_ics_bricht_bei_zu_viel_ab(monkeypatch):
    monkeypatch.setattr(kalender, "MAX_BYTES", 100)
    gelesen = []

    def teile():
        for t in [b"BEGIN:VCALENDAR\n" + b"x" * 60] + [b"y" * 60] * 50:
            gelesen.append(t)
            yield t

    with pytest.raises(QuelleFehler):
        holen(teile())
    assert len(gelesen) == 2
    gelesen.clear()
    with pytest.raises(QuelleFehler):
        holen(teile(), headers={"Content-Length": "101"})
    assert gelesen == []


# --- Ausdünnen --------------------------------------------------------------------------------------

def test_hole_ics_duennt_aus_und_aendert_das_ergebnis_nicht(monkeypatch):
    monkeypatch.setattr(kalender, "_heute", lambda: date(2027, 3, 10))
    roh = ics(["UID:alt", "DTSTART:20270301T100000Z", "DTEND:20270301T110000Z", "SUMMARY:Alt"],
              ["UID:knapp", "DTSTART;VALUE=DATE:20270308", "SUMMARY:Knapp", "DESCRIPTION:lang",
               "BEGIN:VALARM", "DURATION:PT5M", "SUMMARY:Wecker", "END:VALARM"],
              ["UID:serie", "DTSTART:20200101T100000Z", "RRULE:FREQ=YEARLY", "SUMMARY:Serie"],
              ["UID:aus", "RECURRENCE-ID:20200101T100000Z", "DTSTART:20200102T100000Z", "SUMMARY:Ausnahme"],
              ["UID:kaputt", "DTSTART:2020xx", "SUMMARY:Kaputt"])
    roh = roh.replace(b"BEGIN:VEVENT", b"BEGIN:VTIMEZONE\r\nDTSTART:19700101T000000\r\nEND:VTIMEZONE\r\nBEGIN:VEVENT", 1)
    duenn = holen([roh[i:i + 7] for i in range(0, len(roh), 7)])
    for weg in (b"Alt", b"VTIMEZONE"):
        assert weg not in duenn
    for da in (b"Knapp", b"Serie", b"Ausnahme", b"Kaputt"):
        assert da in duenn
    for von in (date(2027, 1, 1), date(2027, 3, 8)):
        assert termine([("K", duenn)], von, 3) == termine([("K", roh)], von, 3)


GOOGLE = ["DTSTAMP:20270301T100000Z", "CREATED:20200101T100000Z", "DESCRIPTION:Text\\, der umbricht", " und weitergeht", "SEQUENCE:0",
          "STATUS:CONFIRMED", "TRANSP:OPAQUE", "BEGIN:VALARM", "ACTION:DISPLAY", "TRIGGER:-P0DT0H30M0S", "END:VALARM"]


def test_vergangenes_faellt_weg_ohne_zeilenweise_gelesen_zu_werden(monkeypatch):
    """Am Chip kostet jede gelesene Zeile Zeit: Mit 1.000 alten Terminen riss das Laden die Frist von 25 s (P100)."""
    monkeypatch.setattr(kalender, "_heute", lambda: date(2027, 3, 10))
    alt = [["DTSTART:2020%02d01T100000Z" % (1 + n % 12), "DTEND:2020%02d01T110000Z" % (1 + n % 12), "UID:a%d" % n, *GOOGLE] for n in range(300)]
    roh = ics(*alt[:150], ["UID:neu", "DTSTART:20270310T100000Z", "SUMMARY:Neu", *GOOGLE], *alt[150:], kopf=["X-WR-TIMEZONE:Europe/Berlin"])
    zeile, gelesen = kalender._Leser._zeile, []
    monkeypatch.setattr(kalender._Leser, "_zeile", lambda self, z, ab: gelesen.append(z) or zeile(self, z, ab))
    for n in (4096, 11):
        gelesen.clear()
        duenn = holen([roh[i:i + n] for i in range(0, len(roh), n)])
        assert len(gelesen) < 10 and len(duenn) < 1000
        assert [t.titel for t in termine([("K", duenn)], date(2027, 3, 10), 1)] == ["Neu"]


@pytest.mark.parametrize("zeilen", [
    ["DTSTART:20200101T100000Z", "DTEND:20200101T110000Z", "RRULE:FREQ=WEEKLY"],
    ["DTSTART:20200101T100000Z", "DTEND:20200101T110000Z", "rrule:FREQ=WEEKLY"],
    ["DTSTART:20200101T100000Z", "DTEND:20200101T110000Z", "RR", " ULE:FREQ=WEEKLY"],
    ["DTSTART:20200101T100000Z", "DTEND:20200101T110000Z", "RDATE:20270310T100000Z"],
    ["DTSTART:20200101T100000Z", "DTEND:20200101T110000Z", "RECURRENCE-ID:20270310T100000Z"],
    ["DTSTART:20200101T100000Z", "DURATION:P9999D"],
    ["DTSTART:20200101T100000Z", "DTEND:20200101T110000Z", "DTEND:20270311T110000Z"],
    ["DTSTART:20200101T100000Z", "DTEND:2020xx"],
    ["DTSTART:20200101T100000Z", "DTEND:20270311T110000Z"],
    ["SUMMARY:ohne Zeit"],
    ["DTSTART;VALUE=DATE:20270308"],
])
def test_im_zweifel_bleibt_ein_termin_beim_laden_stehen(monkeypatch, zeilen):
    monkeypatch.setattr(kalender, "_heute", lambda: date(2027, 3, 10))
    assert b"UID:x" in holen([ics(["UID:x", *zeilen])])


def test_langer_termin_wird_beim_laden_ausgeduennt(monkeypatch):
    monkeypatch.setattr(kalender, "_heute", lambda: date(2027, 3, 10))
    roh = ics(["UID:a", "DTSTART:20270310T100000Z", "DESCRIPTION:" + "x" * 5000, "SUMMARY:A"],
              ["UID:b", "DTSTART:20270310T110000Z", "DESCRIPTION:" + "x" * 90_000, "SUMMARY:B"],
              ["UID:c", "DTSTART:20270310T120000Z", "SUMMARY:C"])
    for n in (4096, 13):
        duenn = holen([roh[i:i + n] for i in range(0, len(roh), n)])
        assert len(duenn) < 500 and [t.titel for t in termine([("K", duenn)], date(2027, 3, 10), 1)] == ["A", "B", "C"]
        assert duenn.find(b"UID:a") < duenn.find(b"UID:b") < duenn.find(b"UID:c")  # bei gleicher UID gilt der erste


def test_ueberlange_zeilen():
    roh = ics(["UID:a", "DTSTART:20270301T100000Z", "SUMMARY:ok", "DESCRIPTION:" + "x" * 100_000],
              ["UID:b", "DTSTART:20270301T100000Z", "RRULE:FREQ=DAILY",
               "EXDATE:" + ",".join(["20270302T100000Z"] * 5000), "SUMMARY:zu lang"])
    for daten in (roh, holen([roh[i:i + 4096] for i in range(0, len(roh), 4096)])):
        assert [t.titel for t in termine([("K", daten)], date(2027, 3, 1), 3)] == ["ok"]
        assert kalender.ausgelassen["K"] == 1


def test_speicher_bei_5_mb():
    teile = lambda: kalender_mp.teile_gross(1330)
    assert 4_800_000 < sum(map(len, teile())) <= kalender.MAX_BYTES
    tracemalloc.start()
    start = tracemalloc.get_traced_memory()[0]
    aus = holen(teile())
    hoch = tracemalloc.get_traced_memory()[1] - start
    tracemalloc.stop()
    assert hoch < 300_000, hoch
    assert b"SUMMARY:Neu" in aus and b"Alt" not in aus


# --- Nichts raten -----------------------------------------------------------------------------------

GUT = ["UID:gut", "DTSTART:20270302T100000Z", "SUMMARY:gut"]


@pytest.mark.parametrize("zeilen", [
    ["DTSTART:20270302T100000Z", "RRULE:FREQ=HOURLY"],
    ["DTSTART:20270302T100000Z", "RRULE:FREQ=WEEKLY;BYDAY=MO;BYSETPOS=1"],
    ["DTSTART:20270302T100000Z", "RRULE:FREQ=WEEKLY;BYDAY=2MO"],
    ["DTSTART:20270302T100000Z", "RRULE:FREQ=MONTHLY;BYDAY=MO,2TU"],
    ["DTSTART:20270302T100000Z", "RRULE:FREQ=DAILY;COUNT=-1"],
    ["DTSTART:20270302T100000Z", "RRULE:FREQ=DAILY", "RRULE:FREQ=WEEKLY"],
    ["DTSTART:20270302T100000Z", "RDATE:20270303T100000Z"],
    ["DTSTART;TZID=America/New_York:20270302T100000"],
    ["DTSTART:20270230T100000Z"],
    ["DTSTART:20270302T250000Z"],
    ["SUMMARY:ohne Beginn"],
    ["DTSTART:20270302T100000Z", "DTEND:20270302T090000Z"],
    ["DTSTART:20270302T100000Z", "DTEND;VALUE=DATE:20270303"],
    ["DTSTART;VALUE=DATE:20270302", "DURATION:PT2H"],
    ["DTSTART:20270302T100000Z", "DURATION:quatsch"],
    ["DTSTART:20270302T100000Z", "RECURRENCE-ID;RANGE=THISANDFUTURE:20270302T100000Z"],
])
def test_nicht_lesbares_wird_ausgelassen_und_gezaehlt(zeilen):
    ts = termine([("K", ics(GUT, ["UID:x", *zeilen]))], date(2027, 3, 1), 7)
    assert [t.titel for t in ts] == ["gut"] and kalender.ausgelassen["K"] == 1


def test_nicht_lesbares_weit_weg_zaehlt_nicht():
    roh = ics(GUT, ["UID:x", "DTSTART;TZID=America/New_York:20260302T100000"],
              ["UID:y", "DTSTART:20200302T100000Z", "RRULE:FREQ=HOURLY;UNTIL=20200401T000000Z"])
    assert len(termine([("K", roh)], date(2027, 3, 1), 7)) == 1 and kalender.ausgelassen["K"] == 0


def test_abgesagte_termine_verschwinden_wie_am_pi():  # D-180
    roh = ics(["UID:a", "DTSTART:20270302T100000Z", "STATUS:CANCELLED", "SUMMARY:abgesagt"],
              ["UID:s", "DTSTART:20270302T120000Z", "RRULE:FREQ=DAILY;COUNT=2", "SUMMARY:Serie"],
              ["UID:s", "RECURRENCE-ID:20270303T120000Z", "DTSTART:20270303T120000Z", "STATUS:CANCELLED",
               "SUMMARY:Serie abgesagt"],
              ["UID:t", "DTSTART:20270302T130000Z", "RRULE:FREQ=DAILY;COUNT=3", "STATUS:cancelled", "SUMMARY:ganz abgesagt"],
              ["UID:t", "RECURRENCE-ID:20270304T130000Z", "DTSTART:20270304T140000Z", "STATUS:CONFIRMED", "SUMMARY:doch"])
    fenster = (date(2027, 3, 1), 7)
    assert vergleichbar(termine([("K", roh)], *fenster)) == vergleichbar(pi.termine([("K", roh)], *fenster))
    assert [t.titel for t in termine([("K", roh)], *fenster)] == ["Serie", "doch"]
    duenn = holen([roh])  # beim Laden darf STATUS nicht wegfallen
    assert vergleichbar(termine([("K", duenn)], *fenster)) == vergleichbar(termine([("K", roh)], *fenster))


def test_titel_und_zeitzonen_schreibweisen():
    roh = ics(['UID:a', 'DTSTART;TZID="(UTC+01:00) Amsterdam, Berlin, Bern":20270302T100000',
               r"SUMMARY:a\, b\; c\nd \\n", ],
              ["UID:b", "DTSTART;TZID=W. Europe Standard Time:20270302T110000", "SUMMARY:Ö"])
    roh = roh.replace("Ö".encode(), "Ö".encode()[:1] + b"\r\n " + "Ö".encode()[1:])
    ts = termine([("K", roh)], date(2027, 3, 1), 7)
    assert [(t.titel, lokal(t.beginn)[11:]) for t in ts] == [("a, b; c d \\n", "10:00"), ("Ö", "11:00")]


def test_alte_taegliche_serie_ist_schnell():
    import time
    for regel in ("FREQ=DAILY", "FREQ=DAILY;COUNT=100000"):
        roh = ics(["UID:a", "DTSTART:20100101T100000Z", "RRULE:" + regel, "SUMMARY:x"])
        start = time.perf_counter()
        assert len(termine([("K", roh)], date(2027, 3, 1), 2)) == 2
        assert time.perf_counter() - start < 0.1


# --- 500 erzeugte Kalender gegen die Pi-Fassung -----------------------------------------------------

TAGE = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
FENSTER = [date(2027, 3, 25), date(2027, 3, 28), date(2027, 10, 29), date(2027, 10, 31), date(2027, 1, 1),
           date(2027, 6, 14), date(2027, 2, 26), date(2027, 12, 28)]


def vergleichbar(ts):
    return sorted((t.titel, t.beginn.isoformat(), t.ende.isoformat(), t.ganztags) for t in ts)


def stempel(art, t):
    """(Parameter, Wert) für eine Zeit der Art B(erlin), W(indows-Name), U(TC), F(ließend), D(atum)."""
    if art == "D":
        return ";VALUE=DATE", t.strftime("%Y%m%d")
    par = {"B": ";TZID=Europe/Berlin", "W": ";TZID=W. Europe Standard Time"}.get(art, "")
    return par, t.strftime("%Y%m%dT%H%M%S") + ("Z" if art == "U" else "")


def zeile(name, art, t):
    par, wert = stempel(art, t)
    return name + par + ":" + wert


def regel(z, art, beginn):
    f = z.choice(["DAILY", "WEEKLY", "MONTHLY", "YEARLY"])
    teile = ["FREQ=" + f]
    if z.random() < 0.4:
        teile.append("INTERVAL=%d" % z.randint(2, 4))
    ende = z.random()
    if ende < 0.25:
        teile.append("COUNT=%d" % z.choice([1, 3, 10, 60, 500]))
    elif ende < 0.45:
        bis = beginn + timedelta(days=z.randint(0, 900), hours=z.choice([0, 0, 1, -1]))
        if art == "D":
            teile.append("UNTIL=" + bis.strftime("%Y%m%d"))
        else:
            teile.append("UNTIL=" + bis.strftime("%Y%m%dT%H%M%S") + ("" if art == "F" else "Z"))
    if f == "WEEKLY":
        if z.random() < 0.7:
            teile.append("BYDAY=" + ",".join(z.sample(TAGE, z.randint(1, 4))))
        if z.random() < 0.3:
            teile.append("WKST=" + z.choice(TAGE))
    elif f == "DAILY":
        if z.random() < 0.25:
            teile.append("BYDAY=" + ",".join(z.sample(TAGE, z.randint(1, 5))))
        if z.random() < 0.15:
            teile.append("BYMONTH=" + ",".join(map(str, z.sample(range(1, 13), 4))))
    else:
        monate = z.random() < (0.4 if f == "YEARLY" else 0.15)
        w = z.random()
        if w < 0.3:
            n = z.choice([1, 2, 3, 4, 5, -1, -2] + ([20, -10] if f == "YEARLY" and not monate else []))
            teile.append("BYDAY=%d%s" % (n, z.choice(TAGE)))
        elif w < 0.5:
            teile.append("BYMONTHDAY=" + ",".join(map(str, z.sample([1, 2, 15, 28, 29, 30, 31, -1, -2, -31], 2))))
        elif w < 0.6:
            teile.append("BYDAY=" + ",".join(z.sample(TAGE, 2)))
        if monate:
            teile.append("BYMONTH=" + ",".join(map(str, z.sample([1, 2, 3, 6, 10, 12], z.randint(1, 3)))))
    return "RRULE:" + ";".join(teile)


def erzeuge_event(z, uid, von, kopf):
    """Ein Ereignis (mit Ausnahmen) als Liste von Zeilenlisten."""
    art = z.choice("BBBBWUUFDD")
    serie = z.random() < 0.65
    weit = z.choice([10, 60, 400, 1500]) if serie else 4
    beginn = datetime.combine(von, datetime.min.time()) - timedelta(days=z.randint(-4, weit))
    if art != "D":
        beginn = beginn.replace(hour=z.choice([0, 1, 2, 3, 8, 12, 23]), minute=z.choice([0, 30]))
    ev = ["UID:" + uid, zeile("DTSTART", art, beginn),
          "SUMMARY:" + z.choice(["Treffen", r"A\, B\; C", "Müll – Ölig äöü €" * 3, r"zwei\nZeilen", "x" * 90])]
    w = z.random()
    dauer = timedelta(days=z.randint(1, 3)) if art == "D" else timedelta(minutes=z.choice([0, 30, 60, 300, 1500]))
    if w < 0.5:
        ev.append(zeile("DTEND", art, beginn + dauer))
    elif w < 0.75:
        ev.append("DURATION:P%dD" % dauer.days if art == "D" else "DURATION:PT%dM" % (dauer.total_seconds() // 60))
    if z.random() < 0.08:
        ev.append("STATUS:CANCELLED")
    events = [ev]
    if not serie:
        return events
    if art == "U":
        kopf = ()
    ev.append(regel(z, art, beginn))
    # Ausnahmen an echten Terminen der Serie
    daten = pi.icalendar.Calendar.from_ical(ics(ev, kopf=kopf))
    von_dt = datetime.combine(von, datetime.min.time(), BERLIN)
    daten = pi.recurring_ical_events.x_wr_timezone.to_standard(daten)
    vorkommen = sorted(pi.recurring_ical_events.of(daten).between(von_dt - timedelta(days=3), von_dt + timedelta(days=40)),
                       key=lambda e: str(e.start))[:12]
    z.shuffle(vorkommen)

    def wand(t):  # zurück in die Schreibweise des Beginns
        if art == "D":
            return datetime.combine(t, datetime.min.time())
        return t.replace(tzinfo=None) if art != "U" else t.astimezone(UTC).replace(tzinfo=None)

    if vorkommen and z.random() < 0.4:
        aus = [wand(e.start) for e in vorkommen[:z.randint(1, 3)]]
        if art != "D" and z.random() < 0.2:
            ev.append("EXDATE;VALUE=DATE:" + ",".join(t.strftime("%Y%m%d") for t in aus))
        else:
            par = stempel(art, aus[0])[0]
            ev.append("EXDATE" + par + ":" + ",".join(stempel(art, t)[1] for t in aus))
    for e in vorkommen[3:3 + z.choice([0, 0, 0, 1, 2])]:
        alt = wand(e.start)
        neu = alt + (timedelta(days=z.randint(-3, 3)) if art == "D" else
                     timedelta(days=z.choice([0, 0, 1, -20]), hours=z.randint(-3, 3)))
        events.append(["UID:" + uid, zeile("RECURRENCE-ID", art, alt), zeile("DTSTART", art, neu),
                       zeile("DTEND", art, neu + (timedelta(days=1) if art == "D" else timedelta(hours=1))),
                       "SUMMARY:verschoben"])
    return events


def falte(z, roh):
    aus = []
    for zeile_ in roh.split(b"\r\n"):
        while len(zeile_) > 20 and z.random() < 0.7:
            i = z.randint(1, len(zeile_) - 1)
            aus.append(zeile_[:i])
            zeile_ = b" " + zeile_[i:]
        aus.append(zeile_)
    return b"\r\n".join(aus)


def erzeuge(nr):
    z = random.Random(20270000 + nr)
    von = z.choice(FENSTER)
    kopf = ("X-WR-TIMEZONE:Europe/Berlin",) if z.random() < 0.2 else ()
    events = [e for i in range(z.randint(1, 4)) for e in erzeuge_event(z, "u%d" % i, von, kopf)]
    z.shuffle(events)
    return falte(z, ics(*events, kopf=kopf)), von, z.choice([1, 2, 7, 36])


@pytest.fixture(scope="module")
def erzeugte():
    return [erzeuge(n) for n in range(500)]


def fuer_pi(roh):
    voll = roh.replace(b"\r\n ", b"")
    # Abweichung: Pi macht mit diesem Kopf aus UTC-Serien Berlin-Serien (nach der Umstellung eine Stunde falsch).
    if any(b"RRULE:" in e and re.search(rb"DTSTART:\d{8}T\d{6}Z", e) for e in voll.split(b"BEGIN:VEVENT")):
        voll = voll.replace(b"X-WR-TIMEZONE:Europe/Berlin\r\n", b"")
    return voll


def test_500_kalender_wie_pi(erzeugte):
    falsch, anzahl = [], 0
    for nr, (roh, von, tage) in enumerate(erzeugte):
        # icalendar entfaltet erst nach dem Dekodieren und zerstört dabei mitten im Zeichen gefaltete Titel
        soll = vergleichbar(pi.termine([("K", fuer_pi(roh))], von, tage))
        ist = termine([("K", roh)], von, tage)
        anzahl += len(soll)
        if vergleichbar(ist) != soll or kalender.ausgelassen["K"]:
            falsch.append(nr)
        keys = [(t.beginn.astimezone(UTC), t.titel) for t in ist]
        assert keys == sorted(keys), nr
    assert not falsch, (len(falsch), falsch[:20])
    assert anzahl > 1200


def test_500_ausgeduennt_wie_voll(erzeugte, monkeypatch):
    for nr, (roh, von, tage) in enumerate(erzeugte):
        monkeypatch.setattr(kalender, "_heute", lambda: von)
        n = (4096, 512, 37)[nr % 3]
        duenn = holen([roh[i:i + n] for i in range(0, len(roh), n)])
        voll = termine([("K", roh)], von, tage), kalender.ausgelassen["K"]
        assert (termine([("K", duenn)], von, tage), kalender.ausgelassen["K"]) == voll, nr


# --- Nachbesserung nach der Prüfung -----------------------------------------------------------------

def wie_pi(roh, von=date(2027, 3, 1), tage=7):
    ts = termine([("K", roh)], von, tage)
    assert vergleichbar(ts) == vergleichbar(pi.termine([("K", roh)], von, tage))
    assert kalender.ausgelassen["K"] == 0
    return ts


def test_termine_async_liefert_dasselbe_und_gibt_ab(erzeugte):
    async def lauf(daten, von, tage):
        abgegeben = [0]
        fertig = False

        async def waechter():
            while not fertig:
                abgegeben[0] += 1
                await asyncio.sleep(0)

        w = asyncio.create_task(waechter())
        ts = await kalender.termine_async(daten, von, tage)
        fertig = True
        await w
        return ts, abgegeben[0]

    for roh, von, tage in erzeugte[:60]:
        assert asyncio.run(lauf([("K", roh)], von, tage))[0] == termine([("K", roh)], von, tage)
    ts, abgegeben = asyncio.run(lauf([("K", kalender_mp.viel_ics())], date(2027, 3, 1), 7))
    assert len(ts) > 200 and abgegeben > 200
    with pytest.raises(QuelleFehler):
        asyncio.run(kalender.termine_async([("K", b"<html>")], date(2027, 3, 1), 7))


def test_zeitgrenze_120_s():
    gesehen = []
    a = kalender_mp.Antwort([b"BEGIN:VCALENDAR\nEND:VCALENDAR\n"])
    a.get = lambda url, **kw: gesehen.append(kw["timeout"].total) or a
    asyncio.run(hole_ics(a, URL))
    assert gesehen == [120]


@pytest.mark.parametrize("beginn,regel_", [
    ("20150101T100000Z", "FREQ=DAILY;COUNT=9999"), ("20150101T100000Z", "FREQ=DAILY;INTERVAL=3;COUNT=1482"),
    ("20150107T100000Z", "FREQ=WEEKLY;BYDAY=MO,TH,SU;COUNT=1905"), ("20150107T100000Z", "FREQ=WEEKLY;COUNT=634"),
    ("20150107T100000Z", "FREQ=WEEKLY;INTERVAL=2;WKST=SU;BYDAY=SU,WE;COUNT=600")])
def test_count_springen_wie_pi(beginn, regel_):
    roh = ics(["UID:a", "DTSTART:" + beginn, "RRULE:" + regel_, "SUMMARY:x"])
    anzahl = int(regel_.rsplit("=", 1)[1])
    for n in range(anzahl - 8, anzahl + 9):  # um das Ende der Serie herum
        wie_pi(roh.replace(b"COUNT=%d" % anzahl, b"COUNT=%d" % n), date(2027, 3, 1), 36)


def test_count_von_weit_her():
    import time
    for regel_, anzahl in (("FREQ=DAILY;COUNT=1000000000", 7), ("FREQ=WEEKLY;BYDAY=MO;COUNT=1000000000", 1),
                           ("FREQ=DAILY;BYDAY=MO;COUNT=1000000000", None), ("FREQ=YEARLY;BYDAY=20MO;COUNT=1000000000", None),
                           ("FREQ=MONTHLY;COUNT=1000000000", None)):
        roh = ics(["UID:a", "DTSTART:00010101T100000Z", "RRULE:" + regel_, "SUMMARY:x"])
        start = time.perf_counter()
        ts = termine([("K", roh)], date(2027, 3, 1), 7)
        assert time.perf_counter() - start < 0.1, regel_
        assert (len(ts), kalender.ausgelassen["K"]) == ((anzahl, 0) if anzahl else (0, 1)), regel_


ZONEN = ["Europe/" + s for s in ("Berlin Paris Vienna Zurich Rome Madrid Amsterdam Brussels Prague Warsaw Budapest "
                                 "Copenhagen Stockholm Oslo Luxembourg Ljubljana Zagreb Belgrade Bratislava").split()]
ZONEN += ["W. Europe Standard Time", "Romance Standard Time", "Central Europe Standard Time",
          "Central European Standard Time"]


@pytest.mark.parametrize("zone", ZONEN)
def test_zonen_mit_berliner_uhrzeit(zone):
    roh = ics(["UID:a", "DTSTART;TZID=%s:20270322T090000" % zone, "DTEND;TZID=%s:20270322T100000" % zone,
               "RRULE:FREQ=DAILY;COUNT=10", "SUMMARY:x"])
    assert len(wie_pi(roh, date(2027, 3, 25), 7)) == 7


def test_bysetpos_wie_pi():
    z = random.Random(5)
    for _ in range(1500):
        f = z.choice(["MONTHLY", "YEARLY"])
        tage_regel = z.random() < 0.7
        # nur Stellen, die es gibt: eine nie zutreffende Regel rechnet dateutil bis zum Jahr 9999
        stellen = [1, 2, -1, -2] + ([3, 5, 23, -5] if f == "YEARLY" and tage_regel else [])
        teile = ["FREQ=" + f, "BYSETPOS=" + ",".join(map(str, z.sample(stellen, z.randint(1, 3))))]
        if tage_regel:
            teile.append("BYDAY=" + ",".join(z.sample(TAGE, z.randint(1, 5))))
        else:
            teile.append("BYMONTHDAY=" + ",".join(map(str, z.sample([1, 2, 15, 31, -1, -2], 3))))
        monate = z.random() < (0.5 if f == "YEARLY" else 0.2)
        if monate:
            teile.append("BYMONTH=" + ",".join(map(str, z.sample(range(1, 13), 3))))
        if z.random() < 0.3 and not (monate and f == "MONTHLY"):
            teile.append("INTERVAL=%d" % z.randint(2, 4))
        if z.random() < 0.3:
            teile.append("COUNT=%d" % z.randint(1, 80))
        beginn = date(2024, 1, 1) + timedelta(days=z.randint(0, 1100))
        roh = ics(["UID:a", "DTSTART:%sT100000" % beginn.strftime("%Y%m%d"), "RRULE:" + ";".join(teile), "SUMMARY:x"])
        wie_pi(roh, date(2027, z.randint(1, 12), 1), z.choice([31, 36, 370]))
    for regel_ in ("FREQ=DAILY;BYSETPOS=1", "FREQ=MONTHLY;BYDAY=MO;BYSETPOS=0"):
        assert termine([("K", ics(["UID:a", "DTSTART:20270301T100000Z", "RRULE:" + regel_]))], date(2027, 3, 1), 7) == []
        assert kalender.ausgelassen["K"] == 1


def test_utc_serie_mit_kopf_bleibt_utc():
    events = (["UID:a", "DTSTART:20270315T080000Z", "RRULE:FREQ=DAILY", "EXDATE:20270330T080000Z", "SUMMARY:x"],
              ["UID:a", "RECURRENCE-ID:20270331T080000Z", "DTSTART:20270331T120000Z", "SUMMARY:verschoben"])
    ts = termine([("K", ics(*events, kopf=("X-WR-TIMEZONE:Europe/Berlin",)))], date(2027, 3, 29), 3)
    assert [(lokal(t.beginn)[5:], t.titel) for t in ts] == [("03-29 10:00", "x"), ("03-31 14:00", "verschoben")]


def test_utc_mitternacht_loescht_ganzen_tag():
    roh = ics(["UID:a", "DTSTART;VALUE=DATE:20270301", "RRULE:FREQ=DAILY;COUNT=4",
               "EXDATE:20270302T000000Z", "SUMMARY:x"])
    assert len(wie_pi(roh)) == 3


def test_berliner_mitternacht_in_utc_loescht_nur_diesen_tag():
    roh = ics(["UID:a", "DTSTART;VALUE=DATE:20270301", "RRULE:FREQ=DAILY;COUNT=4",
               "EXDATE:20270301T230000Z", "SUMMARY:x"])
    ts = termine([("K", roh)], date(2027, 3, 1), 7)
    assert [lokal(t.beginn)[5:10] for t in ts] == ["03-01", "03-03", "03-04"]


def test_datum_als_recurrence_id_bei_serie_mit_uhrzeit():
    roh = ics(["UID:a", "DTSTART:20270301T100000Z", "RRULE:FREQ=DAILY;COUNT=3", "SUMMARY:x"],
              ["UID:a", "RECURRENCE-ID;VALUE=DATE:20270302", "DTSTART:20270302T150000Z", "SUMMARY:verschoben"])
    assert [t.titel for t in termine([("K", roh)], date(2027, 3, 1), 7)] == ["x", "verschoben", "x"]


def test_leerzeichen_am_ende_der_zeit():
    ts = termine([("K", ics(["UID:a", "DTSTART:20270302T100000Z ", "SUMMARY:x"]))], date(2027, 3, 1), 7)
    assert len(ts) == 1 and kalender.ausgelassen["K"] == 0


def vtimezone(name):
    teile = ["BEGIN:VTIMEZONE", "TZID:" + name]
    for art, monat, von, nach in (("DAYLIGHT", 3, "+0100", "+0200"), ("STANDARD", 10, "+0200", "+0100")):
        teile += ["BEGIN:" + art, "DTSTART:1970%02d29T020000" % monat, "RRULE:FREQ=YEARLY;BYMONTH=%d;BYDAY=-1SU" % monat,
                  "TZOFFSETFROM:" + von, "TZOFFSETTO:" + nach, "END:" + art]
    return teile + ["END:VTIMEZONE"]


ALARM = ["BEGIN:VALARM", "ACTION:DISPLAY", "TRIGGER:-PT15M", "DESCRIPTION:Erinnerung", "END:VALARM"]


def datei(kopf, zone, *events):
    zeilen = ["BEGIN:VCALENDAR", *kopf, *vtimezone(zone)]
    for e in events:
        zeilen += ["BEGIN:VEVENT", "DTSTAMP:20270101T000000Z", *e, *ALARM, "END:VEVENT"]
    return ("\r\n".join(zeilen + ["END:VCALENDAR"]) + "\r\n").encode()


def typisch(art):
    """Erfundene Dateien in der Schreibweise von Google, Outlook und Apple."""
    kopf = {"google": ["PRODID:-//Google Inc//Google Calendar 70.9054//EN", "VERSION:2.0", "CALSCALE:GREGORIAN",
                       "METHOD:PUBLISH", "X-WR-CALNAME:Musterhausen", "X-WR-TIMEZONE:Europe/Berlin"],
            "outlook": ["METHOD:PUBLISH", "PRODID:Microsoft Exchange Server 2010", "VERSION:2.0"],
            "apple": ["VERSION:2.0", "PRODID:-//Apple Inc.//macOS 15.0//EN", "CALSCALE:GREGORIAN"]}[art]
    zone = {"google": "Europe/Berlin", "outlook": "W. Europe Standard Time", "apple": "Europe/Vienna"}[art]
    z = ";TZID=" + zone
    monatlich = "FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=1" if art == "outlook" else "FREQ=MONTHLY;BYDAY=1MO"
    return datei(kopf, zone,
                 ["UID:w", "DTSTART%s:20260105T180000" % z, "DTEND%s:20260105T193000" % z, "SEQUENCE:0",
                  "RRULE:FREQ=WEEKLY;BYDAY=MO", "EXDATE%s:20270308T180000" % z, "SUMMARY:Probe", "STATUS:CONFIRMED"],
                 ["UID:w", "RECURRENCE-ID%s:20270315T180000" % z, "DTSTART%s:20270316T190000" % z,
                  "DTEND%s:20270316T200000" % z, "SEQUENCE:2", "SUMMARY:Probe verlegt"],
                 ["UID:m", "DTSTART%s:20260202T080000" % z, "DURATION:PT1H", "RRULE:" + monatlich, "SUMMARY:Monatlich"],
                 ["UID:g", "DTSTART;VALUE=DATE:20270310", "DTEND;VALUE=DATE:20270312", "SUMMARY:Reise\\, Musterhausen",
                  "DESCRIPTION:lang\\n" + "x" * 60, " " + "y" * 60],
                 ["UID:e", "DTSTART:20270303T130000Z", "DTEND:20270303T140000Z", "SUMMARY:Zahnarzt", "SEQUENCE:1"])


@pytest.mark.parametrize("art", ["google", "outlook", "apple"])
def test_typische_datei(art, monkeypatch):
    monkeypatch.setattr(kalender, "_heute", lambda: date(2027, 3, 1))
    roh = typisch(art)
    voll = wie_pi(roh, date(2027, 3, 1), 36)
    assert [t.titel for t in voll].count("Probe") == 4 and len(voll) == 9
    assert termine([("K", holen([roh[i:i + 100] for i in range(0, len(roh), 100)]))], date(2027, 3, 1), 36) == voll


# --- MicroPython ------------------------------------------------------------------------------------

def test_in_micropython(mpy, erzeugte):
    faelle = [(roh.decode("utf-8", "surrogateescape"), von.isoformat(), tage) for roh, von, tage in erzeugte]

    def heil(t):  # mitten im Zeichen gefaltete Kalender lassen sich nicht als Text übergeben
        try:
            t.encode()
            return True
        except UnicodeError:
            return False

    wahl = [f for f in faelle if heil(f[0])][:70]
    assert len(wahl) >= 60
    wahl.append((ics(GUT, ["UID:x", "DTSTART:20270302T100000Z", "RRULE:FREQ=HOURLY"]).decode(), "2027-03-01", 7))
    erwartet = [[list(map(list, a)), b] for a, b in kalender_mp.viele(wahl)]
    assert mpy("kalender_mp", "viele", wahl) == erwartet
    assert sum(len(a) for a, _ in erwartet) > 200 and erwartet[-1][1] == 1


def test_5_mb_in_micropython(mpy):
    """Nur der Durchlauf: Den Speicher kann die WASM-Fassung nicht messen, sie räumt während eines Laufs nicht auf."""
    laenge, ts = mpy("kalender_mp", "gross", 1330)
    assert laenge < 1000 and [t[1] for t in ts] == ["Neu"]


@pytest.mark.parametrize("count", [False, True])
def test_laengster_schritt_in_micropython(mpy, count):
    """Ziel unter 50 ms; die Grenze lässt Luft für einen belasteten Rechner, der beste von drei Läufen zählt."""
    schritt, gesamt, gleich, anzahl = mpy("kalender_mp", "schritte", 3, count)
    print("längster Schritt %d ms, gesamt %d ms" % (schritt, gesamt))
    assert gleich and (anzahl > 200 or count)
    assert schritt < 100, (schritt, gesamt)
