"""Die ganze Einstellungsseite in MicroPython: dasselbe Gespräch wie in CPython."""
import asyncio
import json

import uebersetzt


def test_gespraech_im_chip_gleich(mpy, tmp_path):
    (tmp_path / "daten").mkdir()
    (tmp_path / "web").mkdir()
    for name in ("einstellungen.html", "einstellungen.js", "einstellungen.webmanifest", "anzeige.html"):
        (tmp_path / "web" / name).write_text(name + " ä" * 3000, encoding="utf-8")
    with uebersetzt.an_stelle_von_pi():
        import seite
        erwartet = asyncio.run(seite.gespraech((tmp_path / "daten").as_posix(), (tmp_path / "web").as_posix()))
    erwartet = json.loads(json.dumps(erwartet))
    antworten = erwartet[0]
    status = [int(a[0].split(" ")[1]) for a in antworten]
    assert status == [200, 200, 200, 302, 403, 403, 403, 403, 403, 400, 204, 403, 200, 403, 403, 400, 204, 200, 400, 403, 200, 204,
                      400, 400, 400, 400, 400, 200, 200, 200, 200, 200, 200, 200, 400, 200, 204, 403, 403, 403, 403, 403, 429, 429,
                      404, 405]
    assert antworten[29][3]["qr"]["svg"].startswith("<svg") and antworten[0][3].endswith("ä")
    ist = mpy("seite", "im_chip")
    for i, (a, b) in enumerate(zip(ist[0], antworten)):
        assert a == b, i
    assert ist == erwartet and erwartet[1:] == [["ntfy_thema", "passwort_hash", "passwort_salz"], "neu-thema"]
