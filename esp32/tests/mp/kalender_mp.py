"""Kalender-Aufrufe, die in CPython und MicroPython dasselbe ergeben müssen."""
from datetime import date

from geraet import kalender


def als_text(ts):
    return [[t.kalender, t.titel, t.beginn.isoformat(), t.ende.isoformat(), t.ganztags] for t in ts]


def viele(faelle):
    """faelle: [(ics_text, von_iso, tage)] -> je Fall (Termine, Zahl der ausgelassenen)."""
    r = []
    for text, von, tage in faelle:
        ts = kalender.termine([("K", text.encode())], date.fromisoformat(von), tage)
        r.append((als_text(ts), kalender.ausgelassen["K"]))
    return r


def teile_gross(anzahl):
    """Eine ICS von gut 5 MB in Stücken, ohne sie je ganz zu halten: fast alles alt, lange DESCRIPTION."""
    yield b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
    for n in range(anzahl):
        yield (b"BEGIN:VEVENT\r\nUID:alt%d\r\nDTSTART:20200101T100000Z\r\nDTEND:20200101T110000Z\r\n"
               b"SUMMARY:Alt\r\nDESCRIPTION:" % n) + b"x" * 1800 + b"\r\n " + b"y" * 1800 + b"\r\nEND:VEVENT\r\n"
    yield (b"BEGIN:VEVENT\r\nUID:neu\r\nDTSTART:20990101T100000Z\r\nSUMMARY:Neu\r\nEND:VEVENT\r\n"
           b"END:VCALENDAR\r\n")


class Antwort:
    """Attrappe wie aiohttp bzw. netz.py, ohne yield in async def (kennt MicroPython nicht)."""

    def __init__(self, teile):
        self.status, self.headers, self.content = 200, {}, self
        self.teile = iter(teile)

    def get(self, url, **_):
        return self

    def raise_for_status(self):
        pass

    def iter_chunked(self, n):
        return self

    def __aiter__(self):
        return self

    async def __anext__(self):
        for t in self.teile:
            return t
        raise StopAsyncIteration

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


async def gross(anzahl):
    """5 MB durch hole_ics und termine."""
    aus = await kalender.hole_ics(Antwort(teile_gross(anzahl)), "https://x.invalid/a.ics")
    return len(aus), als_text(kalender.termine([("K", aus)], date(2099, 1, 1), 1))


def viel_ics():
    """300 Serien und 500 künftige Einzeltermine."""
    r = ["BEGIN:VCALENDAR", "VERSION:2.0"]
    for n in range(300):
        regel = ("FREQ=WEEKLY", "FREQ=DAILY;INTERVAL=3", "FREQ=MONTHLY;BYDAY=2MO", "FREQ=YEARLY")[n % 4]
        r += ["BEGIN:VEVENT", "UID:s%d" % n, "DTSTART;TZID=Europe/Berlin:2023%02d%02dT%02d0000" % (n % 12 + 1, n % 28 + 1, n % 24),
              "DURATION:PT1H", "RRULE:" + regel, "SUMMARY:Serie %d" % n, "END:VEVENT"]
    for n in range(500):
        r += ["BEGIN:VEVENT", "UID:e%d" % n, "DTSTART:2027%02d%02dT100000Z" % (n % 10 + 3, n % 28 + 1),
              "DTEND:2027%02d%02dT110000Z" % (n % 10 + 3, n % 28 + 1), "SUMMARY:Termin %d" % n, "END:VEVENT"]
    return ("\r\n".join(r + ["END:VCALENDAR"]) + "\r\n").encode()


def count_weit_zurueck():
    """Der teuerste Fall beim Zählen: COUNT mit Filter, fast 100 Jahre vor dem Fenster."""
    r = ["BEGIN:VCALENDAR"]
    for n, regel in enumerate(("FREQ=DAILY;BYDAY=MO;COUNT=1000000", "FREQ=YEARLY;BYDAY=20MO;COUNT=1000")):
        r += ["BEGIN:VEVENT", "UID:c%d" % n, "DTSTART:19300106T100000Z", "RRULE:" + regel, "END:VEVENT"]
    return ("\r\n".join(r + ["END:VCALENDAR"]) + "\r\n").encode()


async def schritte(laeufe, count=False):
    """Nur MicroPython: längste Zeit in ms, in der termine_async niemanden sonst dranlässt (bester Lauf)."""
    import asyncio
    import time
    daten = count_weit_zurueck() if count else viel_ics()
    beste, gesamt, ergebnis = None, None, None
    for _ in range(laeufe):
        stand = [False, 0]

        async def waechter():
            vorher = time.ticks_ms()
            while not stand[0]:
                await asyncio.sleep(0)
                jetzt = time.ticks_ms()
                stand[1] = max(stand[1], time.ticks_diff(jetzt, vorher))
                vorher = jetzt

        w = asyncio.create_task(waechter())
        await asyncio.sleep(0)
        start = time.ticks_ms()
        try:
            ts = await kalender.termine_async([("K", daten)], date(2027, 3, 1), 7)
        finally:
            stand[0] = True
        dauer = time.ticks_diff(time.ticks_ms(), start)
        await w
        ergebnis = als_text(ts)
        if beste is None or stand[1] < beste:
            beste = stand[1]
        gesamt = dauer if gesamt is None else min(gesamt, dauer)
    return beste, gesamt, ergebnis == als_text(kalender.termine([("K", daten)], date(2027, 3, 1), 7)), len(ergebnis)
