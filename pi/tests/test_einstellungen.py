import copy
import json
import os
import stat
import sys

import pytest

from wandanzeige import einstellungen as e


def test_standard_ohne_private_werte():
    s = e.STANDARD
    assert s["heimat"] is None and s["linien"] == [] and s["openboards_station"] == ""
    # OpenBoards liefert nur Schienenverkehr, Busse kommen deshalb aus Transitous.
    assert s["abfahrten_quellen"] == {"zug": "openboards", "bus": "transitous"}
    assert s["feste_fahrten"] == [] and s["favoriten"] == {}
    assert s["repo_url"] == "" and s["worker_url"] == "" and s["mariae_himmelfahrt"] is False
    assert s["fussweg_min"] == 5 and s["warnvorlauf_min"] == 20 and s["port"] == 8080
    assert s["schlaf_ab"] == "01:00" and s["spaetestens_wach"] == "10:00"
    assert s["bildschirm_methode"] == "wlr-randr"
    assert [w["art"] for w in s["widgets"]] == ["uhr", "kalender", "todos"]
    assert len(s["kalender"]) == 2 and s["datenfrische_min"] == 3
    assert e.pruefe(copy.deepcopy(s)) == s
    # keine Geheimnisse in den Einstellungen
    assert not set(e.GEHEIMNISSE) & set(s)
    assert s["voice_monkey_geraete"] == {"lampen": "", "ansage": ""}


def test_pruefe_lehnt_unbekannte_schluessel_ab():
    d = copy.deepcopy(e.STANDARD)
    d["gibt_es_nicht"] = 1
    with pytest.raises(ValueError, match="gibt_es_nicht"):
        e.pruefe(d)
    d = copy.deepcopy(e.STANDARD)
    d["fussweg_min"] = "fünf"
    with pytest.raises(ValueError, match="fussweg_min"):
        e.pruefe(d)
    d = copy.deepcopy(e.STANDARD)
    d["fussweg_min"] = True  # bool ist kein int
    with pytest.raises(ValueError):
        e.pruefe(d)
    d = copy.deepcopy(e.STANDARD)
    d["kanaele"]["unbekannt"] = True
    with pytest.raises(ValueError):
        e.pruefe(d)


def test_pruefe_nimmt_teilwerte_und_orte():
    ort = {"name": "Musterhausen", "lat": None, "lon": None, "stop_id": ""}
    d = {"heimat": ort, "linien": ["S9", "999"],
         "feste_fahrten": [{"name": "Arbeit", "wochentage": [0, 1], "zeit": "07:27", "ankunft": False, "ziel": ort}]}
    assert e.pruefe(d) == d
    with pytest.raises(ValueError):
        e.pruefe({"feste_fahrten": [{"name": "x", "wochentage": [7], "zeit": "07:27", "ankunft": False, "ziel": ort}]})
    with pytest.raises(ValueError):
        e.pruefe({"schlaf_ab": "25:00"})


def test_lade_ergaenzt_fehlende_schluessel(tmp_path):
    p = tmp_path / "einstellungen.json"
    p.write_text(json.dumps({"fussweg_min": 8}), encoding="utf-8")
    d = e.lade(p)
    assert d["fussweg_min"] == 8 and d["warnvorlauf_min"] == 20
    assert e.lade(tmp_path / "fehlt.json") == e.STANDARD


def test_kaputte_datei_wird_gesichert_und_standard_geladen(tmp_path):
    p = tmp_path / "einstellungen.json"
    p.write_text("{kaputt", encoding="utf-8")
    assert e.lade(p) == e.STANDARD
    assert not p.exists()
    assert (tmp_path / "einstellungen.json.kaputt").read_text(encoding="utf-8") == "{kaputt"
    # auch gültiges JSON mit falschem Inhalt gilt als kaputt
    p.write_text(json.dumps({"fussweg_min": "x"}), encoding="utf-8")
    assert e.lade(p) == e.STANDARD
    assert len(list(tmp_path.glob("*.kaputt*"))) == 2


def test_speichern_hinterlaesst_keine_tmp(tmp_path):
    p = tmp_path / "einstellungen.json"
    d = copy.deepcopy(e.STANDARD)
    d["fussweg_min"] = 7
    e.speichere(p, d)
    e.speichere(p, d)
    assert [f.name for f in tmp_path.iterdir()] == ["einstellungen.json"]
    assert e.lade(p)["fussweg_min"] == 7
    with pytest.raises(ValueError):
        e.speichere(p, {"unbekannt": 1})
    assert [f.name for f in tmp_path.iterdir()] == ["einstellungen.json"]


def test_geheimnisse_und_zustand(tmp_path):
    assert "ics_1" in e.GEHEIMNISSE and len(e.GEHEIMNISSE) == 10
    g = tmp_path / "geheimnisse.json"
    assert e.lade_geheimnisse(g) == {}
    e.speichere_geheimnisse(g, {"todoist_token": "abc"})
    assert e.lade_geheimnisse(g) == {"todoist_token": "abc"}
    with pytest.raises(ValueError):
        e.speichere_geheimnisse(g, {"unbekannt": "x"})
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(g).st_mode) == 0o600
    z = tmp_path / "zustand.json"
    assert e.lade_zustand(z) == {}
    e.speichere_zustand(z, {"geweckt_am": "2027-03-01"})
    assert e.lade_zustand(z) == {"geweckt_am": "2027-03-01"}
    assert sorted(f.name for f in tmp_path.iterdir()) == ["geheimnisse.json", "zustand.json"]
    z.write_text("{kaputt", encoding="utf-8")
    assert e.lade_zustand(z) == {}


def test_kaputte_geheimnisse_werfen_und_bleiben_liegen(tmp_path):
    g = tmp_path / "geheimnisse.json"
    g.write_text("{kaputt", encoding="utf-8")
    for _ in range(2):  # beim nächsten Start derselbe Fehler, nie {}
        with pytest.raises(ValueError):
            e.lade_geheimnisse(g)
    assert g.read_text(encoding="utf-8") == "{kaputt"  # Original bleibt
    assert (tmp_path / "geheimnisse.json.kaputt").read_text(encoding="utf-8") == "{kaputt"
    g.write_text("[1]", encoding="utf-8")  # gültiges JSON, aber kein Objekt
    with pytest.raises(ValueError):
        e.lade_geheimnisse(g)
    assert e.lade_geheimnisse(tmp_path / "fehlt.json") == {}


def test_kaputte_geheimnisse_nur_eine_kopie_je_inhalt(tmp_path):
    g = tmp_path / "geheimnisse.json"
    g.write_text("{kaputt", encoding="utf-8")
    for _ in range(5):
        with pytest.raises(ValueError):
            e.lade_geheimnisse(g)
    assert len(list(tmp_path.glob("geheimnisse.json.kaputt*"))) == 1
    g.write_text("{anders", encoding="utf-8")
    with pytest.raises(ValueError):
        e.lade_geheimnisse(g)
    assert len(list(tmp_path.glob("geheimnisse.json.kaputt*"))) == 2


def test_kaputter_zustand_wird_gesichert(tmp_path):
    z = tmp_path / "zustand.json"
    z.write_text("{kaputt", encoding="utf-8")
    assert e.lade_zustand(z) == {}
    assert not z.exists()
    assert (tmp_path / "zustand.json.kaputt").read_text(encoding="utf-8") == "{kaputt"
