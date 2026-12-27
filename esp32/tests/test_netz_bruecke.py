"""Alle Tests der Brücke vom Pi noch einmal, diesmal über geraet/netz.py statt aiohttp (der Test-Server bleibt)."""
import importlib.util
from pathlib import Path

import pytest

from geraet import netz
from wandanzeige import bruecke

PI = Path(__file__).resolve().parents[2] / "pi" / "tests"


def _lade(name):
    spec = importlib.util.spec_from_file_location("pi_" + name, PI / (name + ".py"))
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


globals().update({n: w for n, w in vars(_lade("test_bruecke")).items() if n.startswith("test_") or n == "wartezeiten"})


@pytest.fixture
def lade_fixture():
    return _lade("conftest").lade_fixture


@pytest.fixture(autouse=True)
def ueber_netz(monkeypatch):
    monkeypatch.setattr(bruecke, "aiohttp", netz)


def test_wirklich_alle_uebernommen():
    assert len([n for n in globals() if n.startswith("test_")]) > 12
