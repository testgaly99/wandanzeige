"""Strom weg mitten im Speichern: 20-mal wird der Emulator zu einem zufälligen Zeitpunkt hart beendet, während der Chip
ohne Pause speichert, und auf demselben Flash neu gestartet."""
import json
import random
import time

import pytest

import aufspielen
import emu
from test_dauerlauf import Leser
from test_emulator import HIER, PORT, emu_zerts  # noqa: F401 (Fixture)

pytestmark = pytest.mark.emulator
AUSFAELLE = 20


def test_nach_jedem_stromausfall_gilt_der_alte_oder_der_neue_stand(emu_zerts, tmp_path):  # noqa: F811
    dateien = {"app/geraet/speicher.py": (HIER.parents[1] / "geraet" / "speicher.py").read_bytes(),
               "app/chip_strom.py": (HIER / "chip_strom.py").read_bytes(),
               "main.py": aufspielen.MAIN.replace(b"from geraet import main; main.los()", b"import chip_strom"),
               "daten/einstellungen.json": b'{"fussweg_min": 9}', "app/ballast.bin": bytes(range(256)) * 200}
    flash = tmp_path / "flash.bin"
    emu.baue_flash(flash, {**dateien, "daten/zustand.json": b'{"n": 0, "text": "", "ende": 0}'})
    zufall, letzter, spur, mitten = random.Random(20270301), 0, [], 0
    for lauf in range(AUSFAELLE + 1):
        e = emu.Emu(flash, PORT, PORT + 1)
        leser = Leser(e)
        try:
            gelesen = json.loads(leser.warte("@@", 60)[1][2:])
            # gemeldet war `letzter`; das nächste kann schon auf dem Flash stehen
            assert gelesen["ganz"] and gelesen["n"] in (letzter, letzter + 1), (lauf, letzter, gelesen)
            leser.warte("gespeichert", 30)
            time.sleep(zufall.uniform(0, 2))
        finally:
            e.p.kill()  # kein Herunterfahren: der Strom ist weg
            leser.ende = True
            leser.faden.join(5)
            e.ende()
        letzter = max(int(z.split()[1]) for _, z in leser.zeilen if z.startswith("gespeichert "))
        fs = aufspielen.oeffne(flash.read_bytes()[aufspielen.ANFANG:])
        inhalt = aufspielen.lies_ordner(fs, "")
        assert {n: inhalt[n] for n in dateien} == dateien  # der Rest ist unversehrt
        mitten += "daten/zustand.json.neu" in inhalt
        spur.append(letzter)
    print("\nStromausfälle nach Speichervorgang", spur, "- davon", mitten, "mit angefangener zweiter Datei")
