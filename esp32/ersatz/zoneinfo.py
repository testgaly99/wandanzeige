"""Nur Europe/Berlin nach der EU-Regel: Sommerzeit vom letzten Sonntag im März bis zum letzten im Oktober, 01:00 UTC.

Der Kern rechnet je Takt hunderte Zeiten um. Darum stehen die Umstellungstage des zuletzt benutzten Jahres fest,
und verglichen wird mit Tagesnummern (`_d`) statt mit neuen datetime-Objekten.
"""
from datetime import datetime, timedelta, tzinfo

_WINTER, _SOMMER = timedelta(hours=1), timedelta(hours=2)
_STUNDE = 3_600_000_000


def _letzter_sonntag(jahr, monat):
    d = datetime(jahr, monat, 31)
    return d.toordinal() - d.isoweekday() % 7


class ZoneInfo(tzinfo):
    def __init__(self, key):
        if key != "Europe/Berlin":
            raise ValueError("nur Europe/Berlin: " + key)
        self.key = key
        self._von = self._bis = self._maerz = self._okt = 0

    def _jahr(self, dt):
        j = dt.year
        self._von, self._bis = datetime(j, 1, 1).toordinal(), datetime(j, 12, 31).toordinal()
        self._maerz, self._okt = _letzter_sonntag(j, 3), _letzter_sonntag(j, 10)

    def utcoffset(self, dt):
        if dt is None:
            return None
        d = dt._d
        if not self._von <= d <= self._bis:
            self._jahr(dt)
        if d == self._maerz:  # die Stunde 2 bis 3 gibt es nicht
            return _SOMMER if dt._t._us >= (2 if dt._fd else 3) * _STUNDE else _WINTER
        if d == self._okt:  # die Stunde 2 bis 3 gibt es zweimal
            return _SOMMER if dt._t._us < (2 if dt._fd else 3) * _STUNDE else _WINTER
        return _SOMMER if self._maerz < d < self._okt else _WINTER

    def dst(self, dt):
        return self.utcoffset(dt) - _WINTER

    def tzname(self, dt):
        return "CEST" if self.dst(dt) else "CET"

    def fromutc(self, dt):
        d, us, fold = dt._d, dt._t._us, 0
        if not self._von <= d <= self._bis:
            self._jahr(dt)
        if d == self._maerz:
            sommer = us >= _STUNDE
        elif d == self._okt:
            sommer = us < _STUNDE
            fold = 1 if _STUNDE <= us < 2 * _STUNDE else 0
        else:
            sommer = self._maerz < d < self._okt
        return datetime._neu(d, us + (2 if sommer else 1) * _STUNDE, self, fold)
