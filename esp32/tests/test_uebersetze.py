"""Der Übersetzer bricht bei allem ab, was in MicroPython anders liefe, mit Datei und Zeile."""
import ast

import pytest

import uebersetze

ABBRUCH = [
    "import re\nre.match('a{2}', 'aa')",
    "import re\nre.sub(r'(?i)a', '', 'A')",
    "import re\nre.match('a(?=b)', 'ab')",
    "import re\nre.search(r'\\bbus', 'bus')",
    "import re\nre.search(r'\\w+', 'x')",
    "import re\nre.search(r'[^\\d]', 'a')",
    "import re\nre.match('a', 'A', flags=re.I)",
    "import re\nre.match('a', 'A', re.I)",
    "import re\nre.compile('a').fullmatch('a')",
    "import re\nre.fullmatch('a', 'a')",
    "import re\nm = re.match('(a)', 'a')\nm[1]",
    "def f(muster):\n    import re\n    re.match(muster, 'a')",
    "x = [2, 1]\nx.sort()",
    "x = sorted\n",
    "set().union([1], [2])",
    "set().union(*[[1]])",
    "match 1:\n    case 1:\n        pass",
    "import subprocess",
    "from functools import reduce",
    "'a'.title()",
    "'a'.isalnum()",
    "import json\njson.dumps(1, indent=2)",
    "import asyncio\nasyncio.to_thread(print)",
    "import asyncio\nasyncio.timeout(1)",
    "import asyncio\nasyncio.get_running_loop()",
    "from asyncio import Queue",
    "from datetime import UTC",  # das Ersatzmodul kennt den Namen nicht
    "import hashlib\nhashlib.scrypt(b'')",
    "import time as t\nt.perf_counter()",
    "import math\nmath.dist((1,), (2,))",
    "'a'.isprintable()",
    "(1).bit_length()",
    "(1).to_bytes(2)",
    "a = {}\nb = a | {1: 2}",
    "print(vars())",
    "isinstance(1, int | float)",
    "f = 1.5\nprint(f'{f:.{2}f}')",
    "from enum import Enum\nclass E(Enum):\n    A = 1\nE(1)",
    "from dataclasses import dataclass\n@dataclass(order=True)\nclass A:\n    x: int",
    "class A(metaclass=type):\n    pass",
    "def dekoriert(f):\n    return f\n@dekoriert\ndef g():\n    pass",
    "a = {}\nb = a.keys() & {1}",
    "a = {}\nb = {1} | a.items()",
    "a = {}\nb = a.keys() - {1}",
    "a = {}\nb = {1}\nb ^= a.keys()",
    "a = {}\nb = a.keys() == {1}",
    "from re import match\nmatch('a{2}', 'aa')",
    "import re as r\nr.match('a{2}', 'aa')",
    "import re\nf = re.match",
    "import re\nx = re",
    "import re\nre.search('[äö]', 'ü')",
    "import re\nre.search('\\\\xe4', 'x')",
    "from dataclasses import dataclass\nclass B:\n    pass\n@dataclass\nclass A(B):\n    x: int",
    "import re\nm = re.match('(a)', 'a')\nm.groups()",
    "import re\nm = re.match('a', 'a')\nm.start()",
    "import re\nre.match('(a)', 'a')[1]",
    "import re\nif (m := re.match('(a)', 'a')):\n    m[1]",
    "import re\n(m := re.match('(a)', 'a'))[1]",
    "import re\nP = re.compile('(a)')\nP.match('a')[1]",
    "import re\nP = re.compile('(a)')\nm = P.search('a')\nm[1]",
    "'a'.isalpha()",
    "' '.isspace()",
]


@pytest.mark.parametrize("quelle", ABBRUCH)
def test_bricht_ab(quelle):
    with pytest.raises(uebersetze.Fehler) as fehler:
        uebersetze.uebersetze_text(quelle, "beispiel.py")
    assert str(fehler.value).startswith("beispiel.py:"), fehler.value


def test_ausnahmen_gelten_nur_fuer_ihre_datei():
    quelle = "import asyncio\nasyncio.subprocess"
    uebersetze.uebersetze_text(quelle, "ausgaenge.py")
    with pytest.raises(uebersetze.Fehler):
        uebersetze.uebersetze_text(quelle, "bruecke.py")


def test_monotonic_auch_unter_anderem_namen():
    aus = uebersetze.uebersetze_text("import time as t\nx = t.monotonic()\n", "beispiel.py")
    assert "_h.monotonic()" in aus and "t.monotonic" not in aus


def test_nennt_die_zeile():
    with pytest.raises(uebersetze.Fehler, match="^beispiel.py:3: "):
        uebersetze.uebersetze_text("a = 1\nb = [a]\nb.sort()\n", "beispiel.py")


def test_uebersetzt_alles_und_schreibt_nur_ins_ziel(tmp_path):
    uebersetze.uebersetze(tmp_path)
    uebersetze.uebersetze(tmp_path)  # zweiter Lauf über das eigene Ergebnis geht
    assert (tmp_path / "wandanzeige" / "kern.py").is_file()
    assert (tmp_path / "geraet" / "netz.py").is_file() and (tmp_path / "geraet" / "wurzeln.pem").is_file()
    assert (tmp_path / "_h.py").is_file() and (tmp_path / "zoneinfo.py").is_file()
    assert not (tmp_path / "wandanzeige" / "server.py").exists()


def test_ueberschreibt_keine_fremden_dateien(tmp_path):
    (tmp_path / "wandanzeige").mkdir()
    fremd = tmp_path / "wandanzeige" / "kern.py"
    fremd.write_text("# von Hand\n", encoding="utf-8", newline="\n")
    with pytest.raises(uebersetze.Fehler):
        uebersetze.uebersetze(tmp_path)
    assert fremd.read_text(encoding="utf-8") == "# von Hand\n"


def test_ersatz_braucht_nur_die_firmware():
    """Auch die Ersatzbibliotheken dürfen nichts importieren, was auf dem ESP32 fehlt."""
    fehlt = []
    for p in uebersetze.ERSATZ.rglob("*.py"):
        for k in ast.walk(ast.parse(p.read_text("utf-8"))):
            namen = [a.name for a in k.names] if isinstance(k, ast.Import) else \
                [k.module] if isinstance(k, ast.ImportFrom) else []
            fehlt += [(p.name, n) for n in namen if n.split(".")[0] not in uebersetze._module()]
    assert fehlt == []
