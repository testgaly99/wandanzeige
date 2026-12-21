from datetime import datetime, timezone

import pytest

from wandanzeige.kontingente import Kontingent, standard_kontingente
from wandanzeige.modelle import BERLIN, KontingentErschoepft


def b(*a):
    return datetime(*a, tzinfo=BERLIN)


def test_standardwerte():
    s = standard_kontingente()
    assert (s["transitous"].grenze, s["transitous"].stopp_bei, s["transitous"].zeitraum) == (720, 650, "tag")
    assert (s["voice_monkey"].grenze, s["voice_monkey"].stopp_bei, s["voice_monkey"].zeitraum) == (200, 180, "monat")
    assert (s["ntfy"].grenze, s["ntfy"].stopp_bei) == (250, 200)


def test_stopp_bei():
    k = Kontingent("x", 5, 3, "tag")
    t = b(2027, 6, 1, 8)
    for _ in range(3):
        assert k.darf(t)
        k.zaehle(t)
    assert k.stand(t) == 3 and not k.darf(t)
    with pytest.raises(KontingentErschoepft):
        k.zaehle(t)
    assert k.stand(t) == 3


@pytest.mark.parametrize("vor,nach", [
    (b(2027, 3, 27, 23, 59), b(2027, 3, 28, 0, 0)),    # Frühling
    (b(2027, 10, 30, 23, 59), b(2027, 10, 31, 0, 0)),  # Herbst
    (b(2027, 6, 1, 23, 59, 59), b(2027, 6, 2, 0, 0)),
])
def test_tag_rueckstellung_mitternacht(vor, nach):
    k = Kontingent("x", 5, 1, "tag")
    k.zaehle(vor)
    assert not k.darf(vor) and k.stand(nach) == 0 and k.darf(nach)


def test_umstellungstag_ein_zeitraum():
    # 2027-10-31 hat 25 Stunden; 02:30 beide Male (fold) gehört zum selben Tag
    k = Kontingent("x", 5, 5, "tag")
    k.zaehle(datetime(2027, 10, 31, 0, 30, tzinfo=BERLIN))
    k.zaehle(datetime(2027, 10, 31, 2, 30, fold=0, tzinfo=BERLIN))
    k.zaehle(datetime(2027, 10, 31, 2, 30, fold=1, tzinfo=BERLIN))
    assert k.stand(b(2027, 10, 31, 23, 59)) == 3


def test_monat():
    k = Kontingent("x", 200, 1, "monat")
    k.zaehle(b(2027, 3, 31, 23, 59))
    assert not k.darf(b(2027, 3, 31, 23, 59)) and k.darf(b(2027, 4, 1, 0, 0))
    k.zaehle(b(2027, 10, 15, 12))
    assert k.darf(b(2027, 11, 1, 0, 0))


def test_dict_runde():
    import json
    k = Kontingent("x", 5, 3, "monat")
    k.zaehle(b(2027, 3, 28, 12))
    d = json.loads(json.dumps(k.als_dict()))
    assert d["periode"] == "2027-03"
    k2 = Kontingent.aus_dict(d)
    assert k2.stand(b(2027, 3, 1)) == 1 and k2.stand(b(2027, 4, 1)) == 0


def test_zaehle_nach_tageswechsel():
    k = Kontingent("x", 5, 3, "tag")
    for _ in range(3):
        k.zaehle(b(2027, 6, 1, 8))
    assert not k.darf(b(2027, 6, 1, 9))
    assert k.zaehle(b(2027, 6, 2, 8)) == 1
    assert k.stand(b(2027, 6, 2, 9)) == 1 and k.stand(b(2027, 6, 1, 9)) == 0


def test_zaehle_nach_monatswechsel():
    k = Kontingent("x", 5, 3, "monat")
    for _ in range(3):
        k.zaehle(b(2027, 6, 1, 8))
    assert not k.darf(b(2027, 6, 30, 9))
    assert k.zaehle(b(2027, 7, 1, 0, 0)) == 1
    assert k.stand(b(2027, 7, 15)) == 1


def test_utc_eingabe_wechselt_nach_berlin_datum():
    k = Kontingent("x", 5, 1, "tag")
    k.zaehle(datetime(2027, 3, 27, 22, 30, tzinfo=timezone.utc))  # 23:30 Berlin am 27.
    assert not k.darf(datetime(2027, 3, 27, 22, 59, tzinfo=timezone.utc))
    assert k.darf(datetime(2027, 3, 27, 23, 30, tzinfo=timezone.utc))  # 00:30 Berlin am 28.
    k2 = Kontingent("y", 5, 1, "tag")
    k2.zaehle(datetime(2027, 10, 30, 22, 30, tzinfo=timezone.utc))  # 00:30 Berlin am 31. (MESZ)
    assert k2.darf(datetime(2027, 10, 30, 21, 59, tzinfo=timezone.utc)) is True  # 23:59 am 30.
    assert not k2.darf(datetime(2027, 10, 31, 22, 59, tzinfo=timezone.utc))  # 23:59 MEZ am 31.


@pytest.mark.parametrize("methode", ["stand", "darf", "zaehle"])
def test_naive_zeit_abgelehnt(methode):
    k = Kontingent("x", 5, 3, "tag")
    with pytest.raises(ValueError):
        getattr(k, methode)(datetime(2027, 6, 1, 8))


def test_standard_kontingente_unabhaengig():
    a, c = standard_kontingente(), standard_kontingente()
    a["ntfy"].zaehle(b(2027, 6, 1, 8))
    assert a["ntfy"].stand(b(2027, 6, 1, 8)) == 1 and c["ntfy"].stand(b(2027, 6, 1, 8)) == 0
