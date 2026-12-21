"""Gesetzliche Feiertage in Bayern (Art. 1 FTG), ohne Gemeinde-Sonderfälle."""
from datetime import date, timedelta


def ostersonntag(jahr: int) -> date:
    """Gaußsche Osterformel (gregorianisch)."""
    a, b, c = jahr % 19, jahr // 100, jahr % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    monat = (h + l - 7 * m + 114) // 31
    tag = (h + l - 7 * m + 114) % 31 + 1
    return date(jahr, monat, tag)


def ist_feiertag_bayern(tag: date, mariae_himmelfahrt: bool) -> bool:
    if (tag.month, tag.day) in {(1, 1), (1, 6), (5, 1), (10, 3), (11, 1), (12, 25), (12, 26)}:
        return True
    if (tag.month, tag.day) == (8, 15):
        return mariae_himmelfahrt
    ostern = ostersonntag(tag.year)
    # Karfreitag, Ostermontag, Himmelfahrt, Pfingstmontag, Fronleichnam
    return tag in {ostern + timedelta(days=n) for n in (-2, 1, 39, 50, 60)}
