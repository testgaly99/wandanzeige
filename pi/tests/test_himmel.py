"""Tests für himmel.py (EB2): Sonnenstand, Mondphase, Mondfinsternis, Himmelsfarben. Ohne Netz, ohne Uhr."""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from wandanzeige.himmel import finsternis, mondphase, palette, sonnenstand

BERLIN = ZoneInfo("Europe/Berlin")


def test_sonnenstand_bekannte_werte():  # Berlin, Sonnenwende, wahrer Mittag etwa 13:08 MESZ
    h, _ = sonnenstand(datetime(2027, 6, 21, 13, 8, tzinfo=BERLIN), 52.5, 13.4)
    assert abs(h - 60.9) < 0.5
    assert sonnenstand(datetime(2027, 6, 21, 1, 0, tzinfo=BERLIN), 52.5, 13.4)[0] < -10
    assert sonnenstand(datetime(2027, 6, 21, 8, 0, tzinfo=BERLIN), 52.5, 13.4)[1] is True
    assert sonnenstand(datetime(2027, 6, 21, 18, 0, tzinfo=BERLIN), 52.5, 13.4)[1] is False


def test_mondphase_voll_und_neu():
    assert abs(mondphase(datetime(2026, 12, 24, 1, 28, tzinfo=UTC)) - 0.5) < 0.03
    p = mondphase(datetime(2024, 4, 8, 18, 21, tzinfo=UTC))
    assert min(p, 1 - p) < 0.03


def test_finsternis_nur_waehrend_der_finsternis():
    assert abs(finsternis(datetime(2029, 12, 20, 22, 42, tzinfo=UTC)) - 0.5) < 0.02
    assert finsternis(datetime(2029, 12, 21, 12, 0, tzinfo=UTC)) is None


def test_finsternis_raender():  # 20.12.2029: Mitte 22:43:12, Teilphase 03h33m
    mitte = datetime(2029, 12, 20, 22, 43, 12, tzinfo=UTC)
    halb, minute = timedelta(hours=3, minutes=33) / 2, timedelta(minutes=1)
    assert finsternis(mitte - halb - minute) is None
    assert finsternis(mitte - halb) == 0
    assert finsternis(mitte + halb) == 1
    assert finsternis(mitte + halb + minute) is None


def test_palette_stuetzpunkte():
    assert palette(20, True, None)[:3] == ((0, 50, 120), (15, 130, 165), (25, 135, 45))
    assert palette(-20, True, None)[:3] == ((10, 20, 80), (35, 65, 140), (20, 110, 45))
    assert palette(0, True, None) != palette(0, False, None)
    assert palette(0, True, None) == ((45, 50, 120), (240, 130, 100), (25, 135, 45), 2.5)
    assert palette(0, False, None) == ((65, 35, 110), (250, 115, 40), (25, 130, 45), 2.5)
    assert palette(20, True, None)[3] == palette(-20, True, None)[3] == 1.0


@pytest.mark.parametrize("lage", [None, "regen"])
@pytest.mark.parametrize("vormittag", [True, False])
@pytest.mark.parametrize("grenze", [-8, 0, 8])
def test_palette_stetig(grenze, vormittag, lage):
    a, b = (palette(grenze + d, vormittag, lage) for d in (-1e-6, 1e-6))
    for x, y in zip(a[:3], b[:3]):
        assert all(abs(i - j) <= 1 for i, j in zip(x, y))
    assert abs(a[3] - b[3]) < 1e-3


def test_palette_wetter():
    # Tag: 0,7 · Regen (45,60,90 / 95,118,140 / 25,125,50) + 0,3 · Tag
    assert palette(20, True, "regen") == ((32, 57, 99), (71, 122, 148), (25, 128, 49), 1.0)
    # Nacht: 0,7 · 0,45 · Regen + 0,3 · Nacht
    assert palette(-20, True, "regen") == ((17, 25, 52), (40, 57, 86), (14, 72, 29), 1.0)
    # Sonnenaufgang: 0,7 · 0,8 · Regen + 0,3 · Morgen; Kurve 0,7 + 0,3 · 2,5
    oben, unten, berge, kurve = palette(0, True, "regen")
    assert (oben, unten, berge) == ((39, 49, 86), (125, 105, 108), (22, 111, 42))
    assert kurve == pytest.approx(1.45)


def test_palette_gutes_wetter_aendert_nichts():
    for lage in ("sonne", "heiter"):
        assert palette(3, False, lage) == palette(3, False, None)
    for lage in ("wolken", "regen", "gewitter", "schnee", "hagel", "nebel"):
        assert palette(20, True, lage) != palette(20, True, None)
