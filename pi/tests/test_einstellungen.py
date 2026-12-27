import copy
import errno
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
    assert s["bildschirm_methode"] == "pixoo"
    assert [w["art"] for w in s["widgets"]] == ["uhr", "kalender", "todos"]
    assert len(s["kalender"]) == 2 and s["datenfrische_min"] == 3
    assert e.pruefe(copy.deepcopy(s)) == s
    # keine Geheimnisse in den Einstellungen
    assert not set(e.GEHEIMNISSE) & set(s)
    assert s["voice_monkey_geraete"] == {"lampen": "", "ansage": ""}


def test_standard_pixoo():
    s = copy.deepcopy(e.STANDARD)
    assert s["bildschirm_methode"] == "pixoo"
    assert s["pixoo"] == {"ip": "", "port": 80, "pfad": "/post", "helligkeit_tag": 90,
                          "helligkeit_nacht": 10, "summer": True, "kuerzel": {}}
    assert "pixoo_token" in e.GEHEIMNISSE and len(e.GEHEIMNISSE) == 11


@pytest.mark.parametrize("teil", [{"ip": "999.1.1.1"}, {"port": 0}, {"port": 70000}, {"pfad": "post"},
                                  {"helligkeit_tag": 101}, {"helligkeit_nacht": -1}, {"summer": "ja"},
                                  {"kuerzel": {"Beispielstadt": "BEISP"}}, {"kuerzel": {"x": "a-b"}}])
def test_pixoo_pruefregeln_lehnen_ab(teil):
    with pytest.raises(ValueError, match=r"^pixoo\."):
        e.pruefe({"pixoo": {**e.STANDARD["pixoo"], **teil}})


def test_pixoo_pruefregel_nimmt_an():
    e.pruefe({"pixoo": {**e.STANDARD["pixoo"], "ip": "192.168.1.50", "kuerzel": {"Beispielstadt": "bsp"}}})
    e.pruefe({"bildschirm_methode": "pixoo"})


@pytest.mark.parametrize("ip", ["129.168.1.50", "8.8.8.8", "::ffff:8.8.8.8", "100.64.0.1"])
def test_pixoo_ip_nur_aus_dem_heimnetz(ip):  # R-PX-19: sonst gingen Termine und Token ins Internet
    with pytest.raises(ValueError) as x:
        e.pruefe({"pixoo": {**e.STANDARD["pixoo"], "ip": ip}})
    assert str(x.value) == "pixoo.ip: Adresse aus dem Heimnetz erwartet (z. B. 192.168.…, 10.…, 172.16–31.…)"


@pytest.mark.parametrize("ip", ["", "192.168.1.50", "10.0.0.5", "172.16.0.5", "127.0.0.1", "169.254.1.5", "fd00::1", "fe80::1"])
def test_pixoo_ip_heimnetz_und_leer_erlaubt(ip):
    e.pruefe({"pixoo": {**e.STANDARD["pixoo"], "ip": ip}})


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
    assert "ics_1" in e.GEHEIMNISSE and len(e.GEHEIMNISSE) == 11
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


# --- A4.4 (A0.4 M5): Rückfall auf STANDARD ist sichtbar, kurze Lesefehler gelten nicht als kaputt ----------

def test_vorlaeufiger_lesefehler_laesst_datei_liegen_und_meldet(tmp_path, monkeypatch, caplog):
    import errno
    p = tmp_path / "einstellungen.json"
    p.write_text(json.dumps({"fussweg_min": 8}), encoding="utf-8")
    echt = type(p).read_text

    def gesperrt(self, *a, **k):
        raise OSError(errno.EBUSY, "busy")
    monkeypatch.setattr(type(p), "read_text", gesperrt)
    monkeypatch.setattr(e.time, "sleep", lambda s: None)
    with caplog.at_level("WARNING"):
        assert e.lade(p) == e.STANDARD
    monkeypatch.setattr(type(p), "read_text", echt)
    assert p.exists() and not list(tmp_path.glob("*.kaputt*"))
    assert e.rueckfall_hinweis and "Standard" in e.rueckfall_hinweis
    assert any("einstellungen" in r.getMessage().lower() for r in caplog.records)
    assert e.lade(p)["fussweg_min"] == 8 and e.rueckfall_hinweis == ""  # beim nächsten Erfolg wieder leer


def test_kaputte_datei_setzt_hinweis_und_protokoll(tmp_path, caplog):
    p = tmp_path / "einstellungen.json"
    p.write_text("{kaputt", encoding="utf-8")
    with caplog.at_level("WARNING"):
        e.lade(p)
    assert "kaputt" in e.rueckfall_hinweis and (tmp_path / "einstellungen.json.kaputt").exists()
    assert caplog.records
    e.lade(tmp_path / "fehlt.json")  # Erststart: kein Rückfall, kein Hinweis
    assert e.rueckfall_hinweis == ""


# --- A4.4 Korrekturrunde 1 (Important 4, Minor 3, Minor 5) ---------------------------------------------------

def _gesperrt(monkeypatch, p):
    """Lesen schlägt mit EACCES fehl (Umbenennen und Schreiben gehen weiter); gibt die echte Funktion zurück."""
    echt = type(p).read_text

    def nein(self, *a, **k):
        raise OSError(errno.EACCES, "denied")
    monkeypatch.setattr(type(p), "read_text", nein)
    monkeypatch.setattr(e.time, "sleep", lambda s: None)
    return echt


def test_speichern_nach_vorlaeufigem_lesefehler_verliert_nichts(tmp_path, monkeypatch, caplog):
    p = tmp_path / "einstellungen.json"
    p.write_text(json.dumps({"fussweg_min": 8}), encoding="utf-8")
    echt = _gesperrt(monkeypatch, p)
    d = e.lade(p)
    monkeypatch.setattr(type(p), "read_text", echt)
    with caplog.at_level("WARNING"):
        e.speichere(p, {**d, "fussweg_min": 6})
    kopien = list(tmp_path.glob("einstellungen.json.kaputt*"))
    assert len(kopien) == 1 and json.loads(kopien[0].read_text(encoding="utf-8"))["fussweg_min"] == 8
    assert any(kopien[0].name in r.getMessage() for r in caplog.records)
    assert json.loads(p.read_text(encoding="utf-8"))["fussweg_min"] == 6
    e.speichere(p, {**d, "fussweg_min": 7})  # Pfad ist vergessen: keine zweite Kopie
    assert len(list(tmp_path.glob("einstellungen.json.kaputt*"))) == 1


def test_speichern_des_zustands_nach_vorlaeufigem_lesefehler_verliert_nichts(tmp_path, monkeypatch, caplog):
    p = tmp_path / "zustand.json"
    p.write_text(json.dumps({"pausen": {"urlaub_bis": "2027-01-02"}}), encoding="utf-8")
    echt = _gesperrt(monkeypatch, p)
    with caplog.at_level("WARNING"):
        assert e.lade_zustand(p) == {}
    assert caplog.records
    monkeypatch.setattr(type(p), "read_text", echt)
    e.speichere_zustand(p, {"neu": 1})
    kopien = list(tmp_path.glob("zustand.json.kaputt*"))
    assert len(kopien) == 1 and json.loads(kopien[0].read_text(encoding="utf-8"))["pausen"]
    assert json.loads(p.read_text(encoding="utf-8")) == {"neu": 1}


def test_marke_bleibt_wenn_das_umbenennen_scheitert(tmp_path, monkeypatch):
    p = tmp_path / "einstellungen.json"
    p.write_text(json.dumps({"fussweg_min": 8}), encoding="utf-8")
    echt = _gesperrt(monkeypatch, p)
    d = e.lade(p)
    monkeypatch.setattr(type(p), "read_text", echt)
    replace = e.os.replace

    def nein(*a, **k):
        raise PermissionError("noch gesperrt")
    monkeypatch.setattr(e.os, "replace", nein)
    with pytest.raises(PermissionError):
        e.speichere(p, {**d, "fussweg_min": 6})
    monkeypatch.setattr(e.os, "replace", replace)
    e.speichere(p, {**d, "fussweg_min": 6})  # zweiter Versuch: erst die Kopie, dann schreiben
    kopien = list(tmp_path.glob("einstellungen.json.kaputt*"))
    assert len(kopien) == 1 and json.loads(kopien[0].read_text(encoding="utf-8"))["fussweg_min"] == 8
    assert json.loads(p.read_text(encoding="utf-8"))["fussweg_min"] == 6


def test_erfolgreiches_laden_vergisst_die_marke(tmp_path, monkeypatch):
    p = tmp_path / "einstellungen.json"
    p.write_text(json.dumps({"fussweg_min": 8}), encoding="utf-8")
    echt = _gesperrt(monkeypatch, p)
    e.lade(p)
    monkeypatch.setattr(type(p), "read_text", echt)
    d = e.lade(p)  # jetzt lesbar: die Datei ist bekannt, keine Kopie nötig
    e.speichere(p, {**d, "fussweg_min": 6})
    assert not list(tmp_path.glob("einstellungen.json.kaputt*"))


def test_lies_schlaeft_nicht_und_geheimnisse_warten_nicht(tmp_path, monkeypatch):
    p = tmp_path / "geheimnisse.json"
    p.write_text("{}", encoding="utf-8")
    _gesperrt(monkeypatch, p)
    schlaf = []
    monkeypatch.setattr(e.time, "sleep", lambda s: schlaf.append(s))
    with pytest.raises(ValueError):
        e.lade_geheimnisse(p)
    assert schlaf == []
    e.lade(p)  # lade darf wiederholen
    assert schlaf


def test_hinweis_nennt_keine_fachbegriffe(tmp_path):
    p = tmp_path / "einstellungen.json"
    p.write_text("{kaputt", encoding="utf-8")
    e.lade(p)
    assert "Kopie der alten Datei liegt auf dem Gerät" in e.rueckfall_hinweis
    assert ".kaputt" not in e.rueckfall_hinweis and "Datenordner" not in e.rueckfall_hinweis


def test_eb5_neue_schluessel_alte_datei_laedt_mit_standardwerten(tmp_path):
    (tmp_path / "e.json").write_text('{"fussweg_min": 7}', encoding="utf-8")
    d = e.lade(tmp_path / "e.json")
    assert (d["wetter"], d["ziele_ausblenden"], d["fussweg_min"]) == (True, [], 7)


@pytest.mark.parametrize("teil", [{"wetter": 1}, {"ziele_ausblenden": "Testdorf"}, {"ziele_ausblenden": [None]}])
def test_eb5_neue_schluessel_werden_geprueft(teil):
    with pytest.raises(ValueError):
        e.pruefe(teil)


@pytest.mark.parametrize("lat, lon, feld", [
    (float("inf"), 10.0, "lat"), (float("nan"), 10.0, "lat"), (90.1, 10.0, "lat"), (-91, 10.0, "lat"),
    (50.0, float("-inf"), "lon"), (50.0, 180.5, "lon"), (50.0, -181, "lon"), (10 ** 400, 10.0, "lat"),
])
def test_eb5_koordinaten_ausserhalb_werden_abgelehnt(lat, lon, feld):
    with pytest.raises(ValueError, match=f"heimat.{feld}: Zahl von -"):
        e.pruefe({"heimat": {"name": "Testdorf", "lat": lat, "lon": lon, "stop_id": ""}})


@pytest.mark.parametrize("lat, lon", [(90, 180), (-90, -180), (0.0, 0.0), (None, None)])
def test_eb5_koordinaten_an_den_grenzen_gelten(lat, lon):
    e.pruefe({"heimat": {"name": "Testdorf", "lat": lat, "lon": lon, "stop_id": ""}})
