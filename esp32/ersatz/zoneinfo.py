"""Nur Europe/Berlin nach der EU-Regel: Sommerzeit vom letzten Sonntag im März bis zum letzten im Oktober, 01:00 UTC."""
from datetime import datetime, timedelta, tzinfo


def _letzter_sonntag(jahr, monat):
    d = datetime(jahr, monat, 31)
    return d - timedelta(days=(d.weekday() + 1) % 7)


class ZoneInfo(tzinfo):
    def __init__(self, key):
        if key != "Europe/Berlin":
            raise ValueError("nur Europe/Berlin: " + key)
        self.key = key

    def utcoffset(self, dt):
        if dt is None:
            return None
        maerz, okt = _letzter_sonntag(dt.year, 3), _letzter_sonntag(dt.year, 10)
        n = dt.replace(tzinfo=None)
        if okt + timedelta(hours=2) <= n < okt + timedelta(hours=3):  # die Stunde gibt es zweimal
            return timedelta(hours=1 if dt.fold else 2)
        beginn = maerz + timedelta(hours=2 if dt.fold else 3)  # die Stunde 2 bis 3 gibt es nicht
        return timedelta(hours=2 if beginn <= n < okt + timedelta(hours=3) else 1)

    def dst(self, dt):
        return self.utcoffset(dt) - timedelta(hours=1)

    def tzname(self, dt):
        return "CEST" if self.dst(dt) else "CET"

    def fromutc(self, dt):
        n = dt.replace(tzinfo=None)
        beginn = _letzter_sonntag(dt.year, 3) + timedelta(hours=1)
        ende = _letzter_sonntag(dt.year, 10) + timedelta(hours=1)
        sommer = beginn <= n < ende
        return (n + timedelta(hours=2 if sommer else 1)).replace(
            tzinfo=self, fold=1 if ende <= n < ende + timedelta(hours=1) else 0)
