"""Der QR-Code des ESP32 ist Punkt für Punkt derselbe wie der des Pakets qrcode, das der Pi benutzt."""
import random
import re

import pytest
import qrcode

from geraet import qr


def adressen():
    z = random.Random(5)
    ips = [f"192.168.{z.randrange(256)}.{z.randrange(1, 255)}" for _ in range(25)]
    ips += [f"10.{z.randrange(256)}.{z.randrange(256)}.{z.randrange(1, 255)}" for _ in range(25)]
    return [f"http://{ip}/einstellungen" for ip in ips] + ["http://wandanzeige.local/einstellungen"]


def soll(text, **k):
    q = qrcode.QRCode(border=0, error_correction=qrcode.constants.ERROR_CORRECT_L)
    q.add_data(text, **k)
    return q.get_matrix()


def test_gleiche_matrix_wie_das_paket():
    for url in adressen():
        assert qr.matrix(url) == soll(url), url


def test_auch_die_laengste_adresse_und_mit_port():
    lang, port = "http://192.168.178.123/einstellungen", "http://192.168.178.123:8080/einstellungen"
    assert qr.matrix(lang) == soll(lang)
    assert qr.matrix(port) == soll(port, optimize=0) != soll(port)  # gültig, nur anders verpackt als vom Paket


def test_alle_versionen_und_masken():
    masken = set()
    for n in range(1, 107):
        text = ("http://10.0.0.%d/" % n + "straße-" * 20).encode()[:n].decode("utf-8", "ignore")
        m = qr.matrix(text)
        assert m == soll(text), text
        masken.add(tuple(m[8][2:5]))
    assert len(masken) == 8


def test_zu_lang_wird_abgelehnt():
    with pytest.raises(ValueError):
        qr.matrix("x" * 107)


def test_svg_zeichnet_genau_die_matrix():
    url = "http://192.168.1.2/einstellungen"
    m, svg = qr.matrix(url), qr.svg(url)
    seite = len(m) + 8  # vier Punkte weißer Rand, sonst findet ihn die Kamera nicht
    assert f'viewBox="0 0 {seite} {seite}"' in svg and '<rect width="100%" height="100%" fill="white"/>' in svg
    gemalt = set()
    for x, y, n in re.findall(r"M(\d+) (\d+)h(\d+)v1h-\3z", svg):
        gemalt |= {(int(y) - 4, int(x) - 4 + i) for i in range(int(n))}
    assert gemalt == {(r, c) for r, reihe in enumerate(m) for c, dunkel in enumerate(reihe) if dunkel}


def test_im_chip_gleich(mpy):
    import kleines
    urls = adressen()[::10] + ["x" * n for n in (17, 78, 106)]
    assert mpy("kleines", "qr_codes", urls) == kleines.qr_codes(urls)
