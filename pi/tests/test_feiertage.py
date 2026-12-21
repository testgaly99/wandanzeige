from datetime import date

from wandanzeige.feiertage import ist_feiertag_bayern as f, ostersonntag


def test_ostern():
    assert ostersonntag(2027) == date(2027, 3, 28)
    assert ostersonntag(2028) == date(2028, 4, 16)


def test_feiertage_2027():
    assert f(date(2027, 5, 27), False)  # Fronleichnam
    assert f(date(2027, 1, 6), False) and f(date(2027, 10, 3), False)
    assert f(date(2027, 3, 26), False) and f(date(2027, 3, 29), False)  # Karfreitag, Ostermontag
    assert f(date(2027, 5, 6), False) and f(date(2027, 5, 17), False)  # Himmelfahrt, Pfingstmontag


def test_mariae_himmelfahrt_nur_mit_schalter():
    assert not f(date(2027, 8, 15), False)
    assert f(date(2027, 8, 15), True)


def test_kein_feiertag():
    assert not f(date(2027, 11, 17), False)  # Buß- und Bettag
    assert not f(date(2027, 3, 30), False)
