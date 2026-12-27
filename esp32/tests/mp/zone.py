"""Zeitzone: stündlich 3 Tage um jede Umstellungsnacht und alle 9 Tage, 2026 bis 2040."""
from datetime import datetime, timedelta, timezone

from wandanzeige.modelle import BERLIN

U = timezone.utc


def zeilen():
    r = []
    for j in range(2026, 2041):
        for m in (3, 10):
            letzter = datetime(j, m, 31).weekday()
            for h in range(-24, 60):
                t = datetime(j, m, 31, tzinfo=U) - timedelta(days=(letzter + 1) % 7) + timedelta(hours=h, minutes=30)
                l = t.astimezone(BERLIN)
                z = l.astimezone(U)
                r.append("%d%02d%02d%02d %d %d %d" % (l.year, l.month, l.day, l.hour, l.fold, z == t,
                                                      l.utcoffset().total_seconds()))
        for d in range(0, 365, 9):
            l = datetime(j, 1, 1, 12, tzinfo=BERLIN) + timedelta(days=d)
            z = l.astimezone(U)
            r.append("%d%02d%02d%02d" % (z.year, z.month, z.day, z.hour))
    return r
