"""Tests für ausgaenge.py (ntfy, Voice Monkey, Bildschirm, Attrappe). Kein Netz, nur FakeSitzung."""
import asyncio
import logging
from datetime import datetime

import aiohttp
import pytest

from wandanzeige import ausgaenge
from wandanzeige.kontingente import Kontingent, standard_kontingente
from wandanzeige.modelle import BERLIN

JETZT = datetime(2027, 3, 1, 7, 5, tzinfo=BERLIN)
THEMA = "test-thema-123"
TOKEN = "test-token-123"
NTFY = "https://ntfy.sh/"
VM = "https://api-v3.voicemonkey.io/trigger"


def _handy(sitzung, kont, wichtig=False, titel="Zug fällt aus", text="Plan B gilt"):
    return asyncio.run(ausgaenge.sende_handy(sitzung, THEMA, titel, text, wichtig, kont, JETZT))


def _vm(sitzung, kont, geraet="lampen-1"):
    return asyncio.run(ausgaenge.voice_monkey(sitzung, TOKEN, geraet, kont, JETZT))


def _alle_log(caplog):
    return "\n".join(r.getMessage() for r in caplog.records)


# --- ntfy ---
def test_handy_url_titel_prioritaet_und_text(fake_sitzung):
    fake_sitzung.antworte(NTFY)
    kont = standard_kontingente()["ntfy"]
    assert _handy(fake_sitzung, kont, wichtig=True) is True
    a = fake_sitzung.aufrufe[0]
    assert a["methode"] == "POST" and a["url"] == NTFY + THEMA
    assert a["kopfzeilen"]["Title"] == "Zug fällt aus"
    assert a["kopfzeilen"]["Priority"] == "5"
    assert a["body"] == "Plan B gilt".encode("utf-8")


def test_handy_normale_prioritaet(fake_sitzung):
    fake_sitzung.antworte(NTFY)
    _handy(fake_sitzung, standard_kontingente()["ntfy"])
    assert fake_sitzung.aufrufe[0]["kopfzeilen"]["Priority"] == "3"


def test_handy_zaehler_steigt_und_grenze_stoppt(fake_sitzung):
    fake_sitzung.antworte(NTFY)
    kont = Kontingent("ntfy", 250, 2, "tag")
    assert _handy(fake_sitzung, kont) and _handy(fake_sitzung, kont)
    assert kont.stand(JETZT) == 2
    assert _handy(fake_sitzung, kont) is False  # kein Aufruf, keine Ausnahme
    assert len(fake_sitzung.aufrufe) == 2 and kont.stand(JETZT) == 2


def test_handy_fehler_wirft_nicht(fake_sitzung):
    kont = standard_kontingente()["ntfy"]
    fake_sitzung.antworte(NTFY, status=500)
    assert _handy(fake_sitzung, kont) is False
    fake_sitzung.antworte(NTFY, fehler=asyncio.TimeoutError())
    assert _handy(fake_sitzung, kont) is False


# --- Voice Monkey ---
def test_voice_monkey_url_geraet_und_token_im_kopf(fake_sitzung):
    fake_sitzung.antworte(VM, json={"success": True, "data": "OK"})
    kont = standard_kontingente()["voice_monkey"]
    assert _vm(fake_sitzung, kont) is True
    a = fake_sitzung.aufrufe[0]
    assert a["methode"] == "POST" and a["url"] == VM  # Token nie in der URL
    assert TOKEN not in a["url"]
    assert a["kopfzeilen"]["Authorization"] == f"Bearer {TOKEN}"
    assert a["body"] == {"device": "lampen-1"}
    assert kont.stand(JETZT) == 1


def test_voice_monkey_ansage_spricht_text_ueber_announce(fake_sitzung):  # D-136
    url = "https://api-v3.voicemonkey.io/announce"
    fake_sitzung.antworte(url, json={"success": True})
    kont = standard_kontingente()["voice_monkey"]
    text = "Geh um 12:09 los, die S9 fährt um 12:17."
    assert asyncio.run(ausgaenge.voice_monkey(fake_sitzung, TOKEN, "speaker-1", kont, JETZT, text=text)) is True
    a = fake_sitzung.aufrufe[0]
    assert a["url"] == url and TOKEN not in a["url"]
    assert a["kopfzeilen"]["Authorization"] == f"Bearer {TOKEN}"
    assert a["body"] == {"device": "speaker-1", "speech": text, "language": "de-DE"}
    assert kont.stand(JETZT) == 1


def test_voice_monkey_grenze_stoppt(fake_sitzung):
    fake_sitzung.antworte(VM, json={"success": True})
    kont = Kontingent("voice_monkey", 200, 180, "monat")
    kont._periode, kont._anzahl = "2027-03", 180
    assert _vm(fake_sitzung, kont) is False
    assert fake_sitzung.aufrufe == [] and kont.stand(JETZT) == 180


def test_voice_monkey_ein_aufruf_vor_dem_stopp_lampen_ja_ansage_nein(fake_sitzung):
    """Ruling A1.5-R1: zwei getrennte Aufrufe, jeder prüft für sich, nichts dringt nach außen."""
    fake_sitzung.antworte(VM, json={"success": True})
    kont = Kontingent("voice_monkey", 200, 180, "monat")
    kont._periode, kont._anzahl = "2027-03", 179
    assert _vm(fake_sitzung, kont, "lampen-1") is True
    assert _vm(fake_sitzung, kont, "ansage-1") is False  # kein KontingentErschoepft
    assert [a["body"]["device"] for a in fake_sitzung.aufrufe] == ["lampen-1"]
    assert kont.stand(JETZT) == 180


def test_voice_monkey_fehler_wirft_nicht(fake_sitzung):
    kont = standard_kontingente()["voice_monkey"]
    fake_sitzung.antworte(VM, status=429, json={"error": "THROTTLED"})
    assert _vm(fake_sitzung, kont) is False
    fake_sitzung.antworte(VM, fehler=aiohttp.ClientConnectionError("boom " + TOKEN))
    assert _vm(fake_sitzung, kont) is False


# --- Logs ---
def test_thema_und_token_nie_im_log(fake_sitzung, caplog):
    caplog.set_level(logging.DEBUG)
    k = standard_kontingente()
    fake_sitzung.antworte(NTFY)
    _handy(fake_sitzung, k["ntfy"])
    fake_sitzung.antworte(NTFY, status=500)
    _handy(fake_sitzung, k["ntfy"])
    fake_sitzung.antworte(NTFY, fehler=aiohttp.ClientConnectionError(NTFY + THEMA))
    _handy(fake_sitzung, k["ntfy"])
    fake_sitzung.antworte(VM, json={"success": True})
    _vm(fake_sitzung, k["voice_monkey"])
    fake_sitzung.antworte(VM, status=401, json={"error": "INVALID_TOKEN"})
    _vm(fake_sitzung, k["voice_monkey"])
    fake_sitzung.antworte(VM, fehler=aiohttp.ClientConnectionError(f"{VM}?token={TOKEN}"))
    _vm(fake_sitzung, k["voice_monkey"])
    stopp = Kontingent("ntfy", 250, 0, "tag")
    _handy(fake_sitzung, stopp)
    log = _alle_log(caplog)
    assert log  # es wird überhaupt geloggt
    assert THEMA not in log and TOKEN not in log


# --- Bildschirm ---
def test_bildschirm_befehl_alle_methoden():
    assert ausgaenge.bildschirm_befehl(True, "wlr-randr") == ["wlr-randr", "--output", "DSI-1", "--on"]
    assert ausgaenge.bildschirm_befehl(False, "wlr-randr") == ["wlr-randr", "--output", "DSI-1", "--off"]
    assert ausgaenge.bildschirm_befehl(True, "bl_power") == ["tee", "/sys/class/backlight/*/bl_power"]
    assert ausgaenge.bildschirm_befehl(False, "bl_power") == ["tee", "/sys/class/backlight/*/bl_power"]
    assert ausgaenge.bildschirm_befehl(True, "schwarz") is None
    assert ausgaenge.bildschirm_befehl(False, "schwarz") is None


def test_bildschirm_schwarz_und_fehlender_befehl_werfen_nicht():
    assert asyncio.run(ausgaenge.schalte_bildschirm(False, "schwarz")) is True
    # unbekannte Methode und fehlendes Programm (am PC gibt es kein wlr-randr) dürfen nicht abstürzen
    assert asyncio.run(ausgaenge.schalte_bildschirm(True, "gibtsnicht")) is False
    assert asyncio.run(ausgaenge.schalte_bildschirm(True, "wlr-randr")) in (True, False)


# --- Attrappe ---
def test_attrappe_protokolliert_ohne_geheimnisse(fake_sitzung):
    a = ausgaenge.Attrappe()
    kont = standard_kontingente()
    assert asyncio.run(a.sende_handy(fake_sitzung, THEMA, "Titel", "Text", True, kont["ntfy"], JETZT)) is True
    assert asyncio.run(a.voice_monkey(fake_sitzung, TOKEN, "lampen-1", kont["voice_monkey"], JETZT)) is True
    assert asyncio.run(a.schalte_bildschirm(False, "wlr-randr")) is True
    assert len(a.protokoll) == 3
    assert THEMA not in repr(a.protokoll) and TOKEN not in repr(a.protokoll)
    assert fake_sitzung.aufrufe == []
    assert kont["ntfy"].stand(JETZT) == 0


# --- Korrekturrunde 1 (R2): Kopfzeilen bereinigen, ValueError abfangen ---
def test_titel_mit_umbruch_wird_gesendet_ohne_umbruch_im_kopf(fake_sitzung):
    fake_sitzung.antworte(NTFY)
    assert _handy(fake_sitzung, standard_kontingente()["ntfy"], titel="Zug\r\nfällt\taus") is True
    titel = fake_sitzung.aufrufe[0]["kopfzeilen"]["Title"]
    assert titel == "Zug  fällt aus" and not any(ord(c) < 32 for c in titel)


def test_token_mit_umbruch_gibt_false_ohne_ausnahme_und_ohne_geheimnis_im_log(fake_sitzung, caplog):
    caplog.set_level(logging.DEBUG)
    fake_sitzung.antworte(VM, fehler=ValueError("Newline in header: Bearer " + TOKEN))
    assert asyncio.run(ausgaenge.voice_monkey(fake_sitzung, TOKEN + "\n", "x", standard_kontingente()["voice_monkey"], JETZT)) is False
    assert TOKEN not in _alle_log(caplog)


# --- B2 (P55): Ausgangsname aus wlr-randr statt fest DSI-1 ---
WLR_AUSGABE_DSI2 = (
    "HDMI-A-1 \"Irgendein Monitor\"\n  Enabled: yes\n"
    "DSI-2 \"Raspberry Pi Touch Display 2\"\n  Enabled: yes\n")


@pytest.fixture(autouse=True)
def _ausgang_zuruecksetzen(monkeypatch):
    monkeypatch.setattr(ausgaenge, "_ausgang", None)  # Modul-Global: kein Test erbt einen Namen


def test_ausgang_aus_ausgabe():
    assert ausgaenge.ausgang_aus(WLR_AUSGABE_DSI2) == "DSI-2"
    assert ausgaenge.ausgang_aus('Virtual-1 "QEMU"\n  Enabled: yes\n  Modes:\n    1024x768 px\n') == "Virtual-1"
    assert ausgaenge.ausgang_aus('DSI-10 "x"\n') == "DSI-10"
    assert ausgaenge.ausgang_aus("  Enabled: yes\n    Modes:\n") is None  # nur eingerückt: kein Treffer
    assert ausgaenge.ausgang_aus("") is None
    assert ausgaenge.ausgang_aus("DSI-2\r\n") == "DSI-2"
    assert ausgaenge.bildschirm_befehl(False, "wlr-randr", "DSI-2") == ["wlr-randr", "--output", "DSI-2", "--off"]


def test_ausgang_name_wird_einmal_ermittelt(monkeypatch):
    aufrufe = []

    async def falsche_ausgabe():
        aufrufe.append(1)
        return WLR_AUSGABE_DSI2
    monkeypatch.setattr(ausgaenge, "_wlr_ausgabe", falsche_ausgabe)
    assert asyncio.run(ausgaenge.ausgang_name()) == "DSI-2"
    assert asyncio.run(ausgaenge.ausgang_name()) == "DSI-2"
    assert len(aufrufe) == 1


def test_ausgang_name_befehl_fehlt_gibt_rueckfall(monkeypatch):
    async def fehlt():
        return ""  # _wlr_ausgabe gibt bei fehlendem Befehl/Fehler leeren Text zurück
    monkeypatch.setattr(ausgaenge, "_wlr_ausgabe", fehlt)
    assert asyncio.run(ausgaenge.ausgang_name()) == "DSI-1"
    assert ausgaenge._ausgang is None  # Rückfall wird nicht gemerkt


def test_leere_liste_wird_nicht_gemerkt_spaeterer_name_greift(monkeypatch):
    """Important 1: Compositor beim Dienststart noch nicht da -> DSI-1 darf nicht für immer haften."""
    listen = ["", 'DSI-2 "Touch"\n  Enabled: yes\n']
    argvs = []

    class Proz:
        returncode = 0

        def __init__(self, ausgabe):
            self._aus = ausgabe

        async def communicate(self, stdin=None):
            return self._aus.encode(), b""

    async def falsch(*argv, **kw):
        argvs.append(list(argv))
        return Proz("" if "--output" in argv else listen.pop(0))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", falsch)
    assert asyncio.run(ausgaenge.schalte_bildschirm(False, "wlr-randr")) is True
    assert asyncio.run(ausgaenge.schalte_bildschirm(False, "wlr-randr")) is True
    befehle = [a for a in argvs if "--output" in a]
    assert befehle == [["wlr-randr", "--output", "DSI-1", "--off"], ["wlr-randr", "--output", "DSI-2", "--off"]]


def test_wlr_ausgabe_ohne_befehl_ist_leer(monkeypatch):
    async def kein_befehl(*a, **k):
        raise FileNotFoundError
    monkeypatch.setattr(asyncio, "create_subprocess_exec", kein_befehl)
    assert asyncio.run(ausgaenge._wlr_ausgabe()) == ""
