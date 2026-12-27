"""Tests für pixoo.py (Sender und Attrappe). Kein Netz, kein Gerät, nur FakeSitzung."""
import asyncio
import base64
import logging
import sys
from datetime import datetime, timedelta

import aiohttp
import pytest

from wandanzeige import pixoo
from wandanzeige.einstellungen import STANDARD
from wandanzeige.modelle import BERLIN

JETZT = datetime(2027, 3, 1, 7, 5, tzinfo=BERLIN)
ADR = "http://192.168.1.50:80/post"
TOKEN = "123456"
BILD = bytes(range(256)) * 48
r = asyncio.run


def _ok(sitzung):
    sitzung.antworte(ADR, json={"error_code": 0})


def _zeige(p, sitzung, bild=BILD, jetzt=JETZT, token=TOKEN):
    return r(p.zeige(sitzung, ADR, token, [bild], jetzt))


def _befehle(sitzung):
    return [a["body"]["Command"] for a in sitzung.aufrufe]


def _bilder(sitzung):
    return [a["body"] for a in sitzung.aufrufe if a["body"]["Command"] == "Draw/SendHttpGif"]


def test_zeige_sendet_bild_base64_mit_token(fake_sitzung):
    _ok(fake_sitzung)
    assert _zeige(pixoo.Pixoo(), fake_sitzung) is True
    a = fake_sitzung.aufrufe[-1]
    k = a["body"]
    assert a["methode"] == "POST" and a["url"] == ADR and k["Command"] == "Draw/SendHttpGif"
    assert k["DeviceToken"] == 123456 and k["PicWidth"] == 64 and k["PicNum"] == 1 and k["PicID"] == 1
    assert k["PicOffset"] == 0 and k["PicSpeed"] == 150
    assert base64.b64decode(k["PicData"]) == BILD


def test_erster_aufruf_setzt_zaehler_zurueck(fake_sitzung):
    _ok(fake_sitzung)
    _zeige(pixoo.Pixoo(), fake_sitzung)
    assert _befehle(fake_sitzung) == ["Draw/ResetHttpGifId", "Draw/SendHttpGif"]


def test_ohne_token_kein_feld(fake_sitzung):
    _ok(fake_sitzung)
    for token in (None, ""):
        _zeige(pixoo.Pixoo(), fake_sitzung, token=token)
    assert all("DeviceToken" not in a["body"] for a in fake_sitzung.aufrufe)


def test_token_ohne_ziffern_bleibt_text(fake_sitzung):
    _ok(fake_sitzung)
    _zeige(pixoo.Pixoo(), fake_sitzung, token="test-token-123")
    assert fake_sitzung.aufrufe[-1]["body"]["DeviceToken"] == "test-token-123"


def test_unveraendert_nicht_erneut_aber_nach_herzschlag(fake_sitzung):
    _ok(fake_sitzung)
    p = pixoo.Pixoo()
    assert _zeige(p, fake_sitzung) is True
    assert _zeige(p, fake_sitzung, jetzt=JETZT + timedelta(minutes=4, seconds=59)) is True
    assert len(_bilder(fake_sitzung)) == 1
    assert _zeige(p, fake_sitzung, jetzt=JETZT + timedelta(minutes=5)) is True
    assert len(_bilder(fake_sitzung)) == 2


@pytest.mark.parametrize("erst, dann, erwartet", [
    # Sommerzeit beginnt: 3 echte Minuten, in Wandzeit 63 -> nicht erneut
    (datetime(2027, 3, 28, 1, 58, tzinfo=BERLIN), datetime(2027, 3, 28, 3, 1, tzinfo=BERLIN), 1),
    # Sommerzeit endet: 6 echte Minuten, in Wandzeit -54 -> erneut
    (datetime(2027, 10, 31, 2, 58, tzinfo=BERLIN), datetime(2027, 10, 31, 2, 4, fold=1, tzinfo=BERLIN), 2),
    # Uhr wurde zurückgestellt -> lieber erneut senden
    (JETZT, JETZT - timedelta(hours=1), 2),
])
def test_herzschlag_rechnet_in_echter_zeit(fake_sitzung, erst, dann, erwartet):
    _ok(fake_sitzung)
    p = pixoo.Pixoo()
    _zeige(p, fake_sitzung, jetzt=erst)
    _zeige(p, fake_sitzung, jetzt=dann)
    assert len(_bilder(fake_sitzung)) == erwartet


def test_reset_nach_100_bildern_und_picid_von_vorn(fake_sitzung):
    _ok(fake_sitzung)
    p = pixoo.Pixoo()
    for i in range(101):
        assert _zeige(p, fake_sitzung, bild=bytes([i]) * 12288) is True
    befehle = _befehle(fake_sitzung)
    assert befehle.count("Draw/ResetHttpGifId") == 2
    assert befehle[0] == "Draw/ResetHttpGifId" and befehle[-2:] == ["Draw/ResetHttpGifId", "Draw/SendHttpGif"]
    ids = [k["PicID"] for k in _bilder(fake_sitzung)]
    assert ids == [*range(1, 101), 1]


def test_reset_fehlschlag_sendet_kein_bild_und_wird_wiederholt(fake_sitzung):
    p = pixoo.Pixoo()
    fake_sitzung.antworte(ADR, json={"error_code": 1})
    assert _zeige(p, fake_sitzung) is False
    assert _befehle(fake_sitzung) == ["Draw/ResetHttpGifId"]
    _ok(fake_sitzung)
    assert _zeige(p, fake_sitzung) is True
    assert _befehle(fake_sitzung)[1:] == ["Draw/ResetHttpGifId", "Draw/SendHttpGif"]


def test_error_code_ist_fehlschlag_und_naechstes_bild_geht_raus(fake_sitzung):
    p = pixoo.Pixoo()
    _ok(fake_sitzung)
    _zeige(p, fake_sitzung)
    fake_sitzung.antworte(ADR, json={"error_code": 1})
    anderes = bytes(12288)
    assert _zeige(p, fake_sitzung, bild=anderes) is False
    _ok(fake_sitzung)
    # das alte Bild gilt nicht mehr als angezeigt
    assert _zeige(p, fake_sitzung) is True
    assert [k["PicID"] for k in _bilder(fake_sitzung)] == [1, 2, 1]  # nach dem Fehlschlag mit Reset (EB5)
    assert _befehle(fake_sitzung).count("Draw/ResetHttpGifId") == 2


@pytest.mark.parametrize("code, erwartet", [(0, True), (1, False)])
def test_returncode_hardware_96_zaehlt_wie_error_code(fake_sitzung, code, erwartet):  # P68 am Gerät 2026-12-26
    fake_sitzung.antworte(ADR, json={"ReturnCode": code, "ReturnMessage": ""})
    antwort = r(pixoo.Pixoo().befehl(fake_sitzung, ADR, None, {"Command": "Channel/GetAllConf"}))
    assert (antwort is not None) is erwartet


@pytest.mark.parametrize("antwort", [
    {"status": 500, "json": {"error_code": 0}},
    {"daten": b"kein json"},
    {"json": [1, 2]},
    {"json": {}},
    {"fehler": asyncio.TimeoutError()},
    {"fehler": OSError()},
])
def test_befehl_unbrauchbare_antwort_gibt_none(fake_sitzung, antwort):
    fake_sitzung.antworte(ADR, **antwort)
    assert r(pixoo.Pixoo().befehl(fake_sitzung, ADR, TOKEN, {"Command": "Channel/GetAllConf"})) is None


def test_netzfehler_wirft_nie_und_loggt_weder_adresse_noch_token(fake_sitzung, caplog):
    fake_sitzung.antworte(ADR, fehler=aiohttp.ClientConnectionError(f"{ADR} {TOKEN}"))
    with caplog.at_level(logging.DEBUG):
        assert _zeige(pixoo.Pixoo(), fake_sitzung) is False
    assert "192.168" not in caplog.text and TOKEN not in caplog.text
    assert "ClientConnectionError" in caplog.text


def test_token_fehler_steht_einmal_im_log(fake_sitzung, caplog):
    fake_sitzung.antworte(ADR, json={"error_code": "DeviceToken is err"})  # Wortlaut des Herstellers
    assert _zeige(pixoo.Pixoo(), fake_sitzung) is False
    assert [x.getMessage() for x in caplog.records] == ["Pixoo Draw/ResetHttpGifId: Token fehlt oder falsch"]


def test_post_hat_zeitgrenze_und_folgt_keiner_umleitung(fake_sitzung):
    gesehen = {}
    original = fake_sitzung.post

    def post(url, **kw):
        gesehen.update(kw)
        return original(url, **kw)

    fake_sitzung.post = post
    _ok(fake_sitzung)
    r(pixoo.Pixoo().erreichbar(fake_sitzung, ADR, TOKEN))
    assert gesehen["timeout"].total == 3 and gesehen["allow_redirects"] is False


def test_schalte_und_helligkeit_nur_bei_aenderung(fake_sitzung):
    _ok(fake_sitzung)
    p = pixoo.Pixoo()
    assert r(p.schalte(fake_sitzung, ADR, None, False)) is True
    assert fake_sitzung.aufrufe[-1]["body"] == {"Command": "Channel/OnOffScreen", "OnOff": 0}
    assert r(p.helligkeit(fake_sitzung, ADR, None, 90)) is True
    assert fake_sitzung.aufrufe[-1]["body"] == {"Command": "Channel/SetBrightness", "Brightness": 90}
    assert r(p.helligkeit(fake_sitzung, ADR, None, 90)) is True
    assert len(fake_sitzung.aufrufe) == 2
    assert r(p.helligkeit(fake_sitzung, ADR, None, 10)) is True
    assert len(fake_sitzung.aufrufe) == 3


def test_helligkeit_fehlschlag_wird_nicht_gemerkt(fake_sitzung):
    p = pixoo.Pixoo()
    fake_sitzung.antworte(ADR, json={"error_code": 1})
    assert r(p.helligkeit(fake_sitzung, ADR, None, 90)) is False
    _ok(fake_sitzung)
    assert r(p.helligkeit(fake_sitzung, ADR, None, 90)) is True
    assert len(fake_sitzung.aufrufe) == 2
    fake_sitzung.antworte(ADR, json={"error_code": 1})
    assert r(p.helligkeit(fake_sitzung, ADR, None, 10)) is False
    _ok(fake_sitzung)
    assert r(p.helligkeit(fake_sitzung, ADR, None, 90)) is True
    assert len(fake_sitzung.aufrufe) == 4  # nach dem Fehlschlag gilt auch die alte 90 nicht mehr als sicher


@pytest.mark.parametrize("an, code, vergessen", [(True, 0, True), (False, 0, False), (True, 1, True), (False, 1, True)])
def test_schalte_vergisst_helligkeit(fake_sitzung, an, code, vergessen):  # R-PX-17 a, b
    _ok(fake_sitzung)
    p = pixoo.Pixoo()
    r(p.helligkeit(fake_sitzung, ADR, None, 90))
    fake_sitzung.antworte(ADR, json={"error_code": code})
    assert r(p.schalte(fake_sitzung, ADR, None, an)) is (code == 0)
    _ok(fake_sitzung)
    r(p.helligkeit(fake_sitzung, ADR, None, 90))
    assert _befehle(fake_sitzung).count("Channel/SetBrightness") == (2 if vergessen else 1)


def test_helligkeit_alle_5_min_auch_bei_staendig_neuem_bild(fake_sitzung):  # R-PX-17 c
    _ok(fake_sitzung)
    p, gesendet = pixoo.Pixoo(), []
    for m in range(13):  # die Uhrzeit ändert das Bild jede Minute
        _zeige(p, fake_sitzung, bild=bytes([m]) * 12288, jetzt=JETZT + timedelta(minutes=m))
        r(p.helligkeit(fake_sitzung, ADR, None, 90))
        if _befehle(fake_sitzung)[-1] == "Channel/SetBrightness":
            gesendet.append(m)
    assert gesendet == [0, 5, 10]


def test_schalte_an_erzwingt_naechstes_bild(fake_sitzung):
    _ok(fake_sitzung)
    p = pixoo.Pixoo()
    _zeige(p, fake_sitzung)
    r(p.schalte(fake_sitzung, ADR, None, False))
    r(p.schalte(fake_sitzung, ADR, None, True))
    _zeige(p, fake_sitzung)
    assert len(_bilder(fake_sitzung)) == 2


def test_summer_koerper(fake_sitzung):
    _ok(fake_sitzung)
    assert r(pixoo.Pixoo().summer(fake_sitzung, ADR, None)) is True
    assert fake_sitzung.aufrufe[-1]["body"] == {
        "Command": "Device/PlayBuzzer", "ActiveTimeInCycle": 500, "OffTimeInCycle": 500, "PlayTotalTime": 1500}


def test_erreichbar_liefert_antwort(fake_sitzung):
    fake_sitzung.antworte(ADR, json={"error_code": 0, "Brightness": 90})
    assert r(pixoo.Pixoo().erreichbar(fake_sitzung, ADR, None)) == {"error_code": 0, "Brightness": 90}
    assert fake_sitzung.aufrufe[-1]["body"] == {"Command": "Channel/GetAllConf"}


def test_adresse_aus():
    assert pixoo.adresse_aus({"pixoo": {**STANDARD["pixoo"]}}) is None
    assert pixoo.adresse_aus({"pixoo": {**STANDARD["pixoo"], "ip": "192.168.1.50"}}) == ADR


def test_adresse_aus_ipv6_in_klammern():
    e = {"pixoo": {**STANDARD["pixoo"], "ip": "fd00::5"}}
    assert pixoo.adresse_aus(e) == "http://[fd00::5]:80/post"


def test_attrappe_protokoll_und_fehlschlag():
    a = pixoo.PixooAttrappe()
    assert r(a.zeige(None, ADR, None, [bytes(12288)], JETZT)) is True and a.protokoll == [("bild", 12288)]
    assert r(a.schalte(None, ADR, None, True)) is True
    assert r(a.helligkeit(None, ADR, None, 90)) is True
    assert r(a.summer(None, ADR, None)) is True
    assert r(a.erreichbar(None, ADR, None)) == {"error_code": 0}
    assert a.protokoll[1:] == [("an", True), ("helligkeit", 90), ("summer",), ("erreichbar",)]
    stumm = pixoo.PixooAttrappe(antwortet=False)
    assert r(stumm.zeige(None, ADR, None, [bytes(12288)], JETZT)) is False
    assert r(stumm.schalte(None, ADR, None, True)) is False
    assert r(stumm.erreichbar(None, ADR, None)) is None
    assert stumm.protokoll == []


def test_attrappe_schreibt_vorschau_png(tmp_path):
    pytest.importorskip("wandanzeige.pixoo_bild")
    a = pixoo.PixooAttrappe(vorschau_pfad=tmp_path / "p.png")
    assert r(a.zeige(None, ADR, None, [bytes(12288)], JETZT)) is True
    assert (tmp_path / "p.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_attrappe_ohne_renderer_warnt_einmal_und_wirft_nie(tmp_path, monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "wandanzeige.pixoo_bild", None)  # Import schlägt fehl
    a = pixoo.PixooAttrappe(vorschau_pfad=tmp_path / "p.png")
    assert r(a.zeige(None, ADR, None, [bytes(12288)], JETZT)) is True
    assert r(a.zeige(None, ADR, None, [bytes([1]) * 12288], JETZT)) is True
    assert not (tmp_path / "p.png").exists()
    assert len([x for x in caplog.records if x.levelno == logging.WARNING]) == 1


def test_herzschlag_und_fehlschlag_vergessen_helligkeit(fake_sitzung):
    _ok(fake_sitzung)
    p = pixoo.Pixoo()

    def helligkeit_gesendet():
        vorher = len(fake_sitzung.aufrufe)
        r(p.helligkeit(fake_sitzung, ADR, None, 90))
        return len(fake_sitzung.aufrufe) > vorher

    _zeige(p, fake_sitzung)  # wie im Kern: erst das Bild, dann die Helligkeit (R-PX-11)
    assert helligkeit_gesendet()
    _zeige(p, fake_sitzung)
    assert not helligkeit_gesendet()
    _zeige(p, fake_sitzung, jetzt=JETZT + timedelta(minutes=5))  # Herzschlag
    assert helligkeit_gesendet()
    fake_sitzung.antworte(ADR, json={"error_code": 1})
    assert _zeige(p, fake_sitzung, bild=bytes(12288)) is False
    _ok(fake_sitzung)
    assert helligkeit_gesendet()


# --- EB5: Liste von Einzelbildern ----------------------------------------------------

ACHT = [bytes([i]) * 12288 for i in range(8)]


def test_acht_einzelbilder_offset_0_bis_7_gleiche_picid(fake_sitzung):
    _ok(fake_sitzung)
    assert r(pixoo.Pixoo().zeige(fake_sitzung, ADR, None, ACHT, JETZT)) is True
    k = _bilder(fake_sitzung)
    assert [x["PicOffset"] for x in k] == list(range(8))
    assert {(x["PicNum"], x["PicID"], x["PicSpeed"], x["PicWidth"]) for x in k} == {(8, 1, 150, 64)}
    assert [base64.b64decode(x["PicData"]) for x in k] == ACHT


def test_dritter_fehlschlag_bricht_ab_und_naechstes_bild_beginnt_mit_reset(fake_sitzung):
    _ok(fake_sitzung)
    p, post = pixoo.Pixoo(), fake_sitzung.post

    def wackelt(url, **kw):
        fake_sitzung.antworte(ADR, json={"error_code": int(kw["json"].get("PicOffset") == 2)})
        return post(url, **kw)

    fake_sitzung.post = wackelt
    assert r(p.zeige(fake_sitzung, ADR, None, ACHT, JETZT)) is False
    assert [x["PicOffset"] for x in _bilder(fake_sitzung)] == [0, 1, 2]
    fake_sitzung.post = post
    _ok(fake_sitzung)
    fake_sitzung.aufrufe.clear()
    assert r(p.zeige(fake_sitzung, ADR, None, ACHT, JETZT)) is True  # nicht als „schon gezeigt“ gemerkt
    assert _befehle(fake_sitzung) == ["Draw/ResetHttpGifId"] + ["Draw/SendHttpGif"] * 8


def test_reset_zaehlt_einzelbilder_und_kommt_vor_dem_bild(fake_sitzung):
    _ok(fake_sitzung)
    p = pixoo.Pixoo()
    for i in range(13):  # 12 * 8 = 96; das 13. Bild überschritte 100
        assert r(p.zeige(fake_sitzung, ADR, None, [bytes([i, n]) * 6144 for n in range(8)], JETZT)) is True
    befehle = _befehle(fake_sitzung)
    assert befehle.count("Draw/ResetHttpGifId") == 2
    assert befehle[-9] == "Draw/ResetHttpGifId" and _bilder(fake_sitzung)[-1]["PicID"] == 1


def test_unveraenderte_folge_wird_nicht_erneut_gesendet(fake_sitzung):
    _ok(fake_sitzung)
    p = pixoo.Pixoo()
    r(p.zeige(fake_sitzung, ADR, None, ACHT, JETZT))
    r(p.zeige(fake_sitzung, ADR, None, list(ACHT), JETZT))
    assert len(_bilder(fake_sitzung)) == 8


def test_attrappe_je_einzelbild_ein_eintrag_vorschau_aus_dem_ersten(tmp_path):
    from wandanzeige.pixoo_bild import als_png
    a = pixoo.PixooAttrappe(vorschau_pfad=tmp_path / "p.png")
    assert r(a.zeige(None, ADR, None, ACHT, JETZT)) is True
    assert a.protokoll == [("bild", 12288)] * 8
    assert (tmp_path / "p.png").read_bytes() == als_png(ACHT[0])


def test_ueberholt_bricht_nach_dem_laufenden_einzelbild_ab(fake_sitzung):
    _ok(fake_sitzung)
    p, bilder = pixoo.Pixoo(), [bytes([n]) * 12288 for n in range(4)]
    assert r(p.zeige(fake_sitzung, ADR, TOKEN, bilder, JETZT, lambda: len(_bilder(fake_sitzung)) == 2)) is None
    assert [b["PicOffset"] for b in _bilder(fake_sitzung)] == [0, 1]
    fake_sitzung.aufrufe.clear()
    assert r(p.zeige(fake_sitzung, ADR, TOKEN, bilder, JETZT)) is True  # nicht als gezeigt gemerkt, Zähler zurück
    assert _befehle(fake_sitzung) == ["Draw/ResetHttpGifId"] + ["Draw/SendHttpGif"] * 4
