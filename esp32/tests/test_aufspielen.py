"""Das Abbild für den ESP32: bauen, wieder lesen, /daten übernehmen. esptool ist ersetzt, nichts geht an ein Gerät."""
import hashlib
import json
import sys

import pytest

import aufspielen
import emu

sys.path.append(str(emu.ORDNER / "pylib"))
pytest.importorskip("littlefs", reason="littlefs-python fehlt: pip install -r requirements-aufspielen.txt")
S3 = aufspielen.BOARDS["s3"]
FIRMWARE = b"\xe9FIRMWARE"
GEHEIM = "test-pass-äöü"


@pytest.fixture
def ordner(tmp_path, monkeypatch):
    monkeypatch.setattr(aufspielen, "BOARDS", {n: b._replace(firmware="fw.bin", sha256=hashlib.sha256(FIRMWARE).hexdigest())
                                               for n, b in aufspielen.BOARDS.items()})
    (tmp_path / "fw.bin").write_bytes(FIRMWARE)
    (tmp_path / "wlan.json").write_text(json.dumps({"name": "test-netz", "passwort": GEHEIM}), encoding="utf-8")
    return tmp_path


@pytest.fixture
def board(monkeypatch):
    """Ersetzt esptool: `flash` ist der Inhalt des Boards."""
    class Board:
        flash, rufe, kaputt = b"\xff" * S3.groesse, [], False

        def __call__(self, chip, port, *args):
            assert chip == "esp32s3"
            self.rufe.append((port, args[0]))
            if self.kaputt and args[0] == "write-flash":
                raise SystemExit("esptool ist gescheitert")
            if args[0] == "read-flash":
                von, n = int(args[1], 0), int(args[2], 0)
                with open(args[3], "wb") as f:
                    f.write(self.flash[von:von + n])
            else:
                assert args[:2] == ("write-flash", "0x0")
                with open(args[2], "rb") as f:
                    self.flash = f.read()
    b = Board()
    b.rufe = []
    monkeypatch.setattr(aufspielen, "_esptool", b)
    return b


def lauf(ordner, *args, board="s3"):
    aufspielen.main(["--board", board, "--firmware", str(ordner / "fw.bin"), *args])


def dateien(flash):
    fs = aufspielen.oeffne(flash[aufspielen.ANFANG:])
    return aufspielen.lies_ordner(fs, "")


def test_abbild_startet_das_programm(ordner, capsys):
    lauf(ordner, "--wlan", str(ordner / "wlan.json"), "--abbild", str(ordner / "a.bin"))
    a = (ordner / "a.bin").read_bytes()
    assert len(a) == 16 * 1024 * 1024 and a.startswith(FIRMWARE + b"\xff" * 100)
    d = dateien(a)
    assert d["main.py"] == aufspielen.MAIN and d["app/geraet/main.py"].startswith(b'"""Startprogramm')
    assert {"app/wandanzeige/kern.py", "app/geraet/wurzeln.pem", "app/datetime.py", "app/urllib/parse.py"} <= set(d)
    web = {p.relative_to(aufspielen.WEB).as_posix(): p.read_bytes() for p in aufspielen.WEB.rglob("*") if p.is_file()}
    html = web["einstellungen.html"] = web["einstellungen.html"].replace(b'<html lang="de">', b'<html lang="de" data-geraet="esp32">')
    assert b"esp32" in html  # daran erkennt die Seite schon vor der Anmeldung, welche Hilfe passt
    assert {n[8:]: w for n, w in d.items() if n.startswith("app/web/")} == web and "schriften/OFL.txt" in web
    assert json.loads(d["daten/wlan.json"]) == {"name": "test-netz", "passwort": GEHEIM}
    assert not any("__pycache__" in n for n in d)
    aus = capsys.readouterr()
    assert GEHEIM not in aus.out + aus.err and "test-netz" not in aus.out + aus.err


def test_neues_programm_behaelt_die_daten(ordner, board, capsys):
    lauf(ordner, "--wlan", str(ordner / "wlan.json"), "--port", "COM9")
    d = dateien(board.flash)
    d.update({"daten/einstellungen.json": b'{"fussweg_min": 9}', "daten/zustand.json.kaputt": b"x", "app/alt.py": b"weg"})
    board.flash = aufspielen.baue_abbild(FIRMWARE, d, S3)
    lauf(ordner, "--port", "COM9")  # ohne --wlan: die gespeicherten Zugangsdaten bleiben
    neu = dateien(board.flash)
    assert neu["daten/einstellungen.json"] == b'{"fussweg_min": 9}' and neu["daten/zustand.json.kaputt"] == b"x"
    assert json.loads(neu["daten/wlan.json"])["passwort"] == GEHEIM and "app/alt.py" not in neu
    assert [r[1] for r in board.rufe] == ["read-flash", "write-flash"] * 2
    assert GEHEIM not in capsys.readouterr().out


@pytest.mark.parametrize("kaputt", [b'{"passwort_hash": "ab', b"", b"[1]", b"\xff\xfe"])
def test_kaputte_zugangsdatei_wird_beiseitegelegt(ordner, board, capsys, kaputt):
    """Sonst sperrte sie nach dem Aufspielen weiter jede Anmeldung; die übrigen Daten bleiben."""
    lauf(ordner, "--wlan", str(ordner / "wlan.json"), "--port", "COM9")
    d = dateien(board.flash)
    d.update({"daten/geheimnisse.json": kaputt, "daten/einstellungen.json": b'{"fussweg_min": 9}'})
    board.flash = aufspielen.baue_abbild(FIRMWARE, d, S3)
    lauf(ordner, "--port", "COM9")
    neu = dateien(board.flash)
    assert "daten/geheimnisse.json" not in neu and neu["daten/geheimnisse.json.kaputt"] == kaputt
    assert neu["daten/einstellungen.json"] == b'{"fussweg_min": 9}' and "daten/wlan.json" in neu
    assert "Passwort" in capsys.readouterr().out
    neu["daten/geheimnisse.json"] = b'{"ics_1": "test-token-123"}'
    board.flash = aufspielen.baue_abbild(FIRMWARE, neu, S3)
    lauf(ordner, "--port", "COM9")
    assert dateien(board.flash)["daten/geheimnisse.json"] == b'{"ics_1": "test-token-123"}'  # heile bleiben
    aus = capsys.readouterr().out
    assert "beschädigt" not in aus and "test-token-123" not in aus


def test_fremder_inhalt_gilt_als_leer_ein_kaputtes_dateisystem_nicht(ordner, board):
    board.flash = b"\x12\x34" * (S3.groesse // 2)  # Werksprogramm des Herstellers
    lauf(ordner, "--wlan", str(ordner / "wlan.json"), "--port", "COM9")
    kaputt = bytearray(board.flash)
    for block in (0, 1):  # Kennung noch da, Rest zerstört: darin können Daten des Nutzers stecken
        i = aufspielen.ANFANG + block * 4096
        kaputt[i + 16:i + 4096] = bytes(4080)
    board.flash = vorher = bytes(kaputt)
    with pytest.raises(SystemExit, match="nicht lesbar"):
        lauf(ordner, "--wlan", str(ordner / "wlan.json"), "--port", "COM9")
    assert board.flash == vorher


def test_ohne_zugangsdaten_wird_nichts_geschrieben(ordner, board):
    with pytest.raises(SystemExit, match="--wlan"):
        lauf(ordner, "--port", "COM9")
    assert board.rufe == [("COM9", "read-flash")]


def test_scheitert_das_schreiben_bleibt_das_abbild_mit_den_daten(ordner, board, monkeypatch, capsys):
    monkeypatch.setattr(aufspielen.tempfile, "tempdir", str(ordner))
    board.kaputt = True
    with pytest.raises(SystemExit, match="esptool"):
        lauf(ordner, "--wlan", str(ordner / "wlan.json"), "--port", "COM9")
    rest = list(ordner.glob("wandanzeige-*/abbild.bin"))
    assert len(rest) == 1 and "daten/wlan.json" in dateien(rest[0].read_bytes()) and str(rest[0]) in capsys.readouterr().out
    board.kaputt = False
    lauf(ordner, "--wlan", str(ordner / "wlan.json"), "--port", "COM9")
    assert list(ordner.glob("wandanzeige-*/abbild.bin")) == rest  # gelungen: kein weiteres bleibt liegen


@pytest.mark.parametrize("inhalt", ['{"name": "test-netz", "passwort": "%s"' % GEHEIM, '["%s"]' % GEHEIM, '{"passwort": "%s"}' % GEHEIM,
                                    '{"name": "", "passwort": "%s"}' % GEHEIM, '{"name": "n", "passwort": 5}'])
def test_kaputte_wlan_datei_verraet_nichts(ordner, inhalt):
    (ordner / "wlan.json").write_text(inhalt, encoding="utf-8")
    with pytest.raises(SystemExit) as x:
        lauf(ordner, "--wlan", str(ordner / "wlan.json"), "--abbild", str(ordner / "a.bin"))
    assert "name" in str(x.value) and GEHEIM not in str(x.value) and x.value.__cause__ is None and x.value.__suppress_context__
    assert not (ordner / "a.bin").exists()


def test_falsche_firmware_wird_abgelehnt(ordner):
    (ordner / "fw.bin").write_bytes(FIRMWARE + b"x")
    with pytest.raises(SystemExit, match="Prüfsumme"):
        lauf(ordner, "--abbild", str(ordner / "a.bin"))


def test_p4_hat_andere_adressen(ordner):
    lauf(ordner, "--wlan", str(ordner / "wlan.json"), "--abbild", str(ordner / "a.bin"), board="p4")
    a = (ordner / "a.bin").read_bytes()
    assert len(a) == 32 * 1024 * 1024 and a.index(FIRMWARE) == 0x2000
    assert dateien(a)["main.py"] == aufspielen.MAIN


def test_ohne_geprüfte_firmware_klare_meldung(tmp_path):
    (tmp_path / "fw.bin").write_bytes(FIRMWARE)
    with pytest.raises(SystemExit, match="Board p4 ist noch keine geprüfte Firmware"):
        aufspielen.main(["--firmware", str(tmp_path / "fw.bin"), "--abbild", str(tmp_path / "a.bin")])
    assert not (tmp_path / "a.bin").exists()


@pytest.mark.parametrize("board", aufspielen.BOARDS.values(), ids=list(aufspielen.BOARDS))
def test_zu_grosse_firmware_ueberschreibt_kein_dateisystem(board):
    with pytest.raises(ValueError):
        aufspielen.baue_abbild(b"x" * (aufspielen.ANFANG + 1 - board.adresse), {}, board)


def test_vom_board_beschriebenes_dateisystem_ist_lesbar():
    """MicroPython hebt die Fassung des Dateisystems beim ersten Schreiben von 2.0 auf 2.1 (gemessen im Emulator)."""
    fs = aufspielen._littlefs(3584)
    with fs.open("x", "wb") as f:
        f.write(b"da")
    assert fs.fs_stat().disk_version == 0x00020001
    assert aufspielen.lies_ordner(aufspielen.oeffne(bytes(fs.context.buffer)), "") == {"x": b"da"}
