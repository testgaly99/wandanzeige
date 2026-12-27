"""Speichern und Rückfall von einstellungen.py auf einem echten Dateisystem, in beiden Fassungen gleich."""
import json
import os

from wandanzeige import einstellungen as ein


def _dateien(ordner):
    """{Name: Inhalt}; JSON gelesen, Kaputtes als Text."""
    aus = {}
    for name in os.listdir(ordner):
        with open(ordner + "/" + name, "rb") as f:
            roh = f.read()
        try:
            aus[name] = json.loads(roh)
        except ValueError:
            aus[name] = roh.decode()
    return aus


def _schreibe_roh(pfad, text):
    with open(pfad, "wb") as f:
        f.write(text.encode())


def ablauf(ordner):
    e, g, z = [ordner + "/" + n for n in ("einstellungen.json", "geheimnisse.json", "zustand.json")]
    r = []
    ein.speichere(e, {"fussweg_min": 7, "openboards_station": "Müll"})
    ein.speichere(e, {"fussweg_min": 9, "openboards_station": "Müll"})  # überschreibt
    r.append([ein.lade(e)["fussweg_min"], ein.lade(e)["openboards_station"], ein.lade(e)["warnvorlauf_min"], ein.rueckfall_hinweis])
    for kaputt in ('{"fussweg_min": 9, "openb', "", '{"fussweg_min": -1}', "[1]"):  # halb, leer, ungültig, falsche Art
        _schreibe_roh(e, kaputt)
        r.append([ein.lade(e) == ein.STANDARD, bool(ein.rueckfall_hinweis)])
    ein.speichere_zustand(z, {"schlaf_am": "2027-03-01", "liste": [1, {"a": None}]})
    r.append(ein.lade_zustand(z))
    _schreibe_roh(z, "{")
    r.append(ein.lade_zustand(z))
    ein.speichere_geheimnisse(g, {"ntfy_thema": "test-thema"})
    r.append(ein.lade_geheimnisse(g))
    _schreibe_roh(g, "{kaputt")
    for _ in range(2):  # zweimal: eine Neustart-Schleife legt keine weitere Kopie an
        try:
            r.append(ein.lade_geheimnisse(g))
        except ValueError:
            r.append("ValueError")
    ein._vorlaeufig_pfade.add(ein.Path(z))  # war beim Laden gerade nicht lesbar: der alte Inhalt wird gesichert
    _schreibe_roh(z, '{"alt": 1}')
    ein.speichere_zustand(z, {"neu": 1})
    return [r, _dateien(ordner)]


def _art(pfad):
    try:
        return os.stat(pfad)[0]
    except OSError:
        return 0


def im_chip():
    import pathlib
    pathlib._mode_if_exists = _art  # die Testumgebung meldet „fehlt“ mit einer anderen Nummer als ihr eigenes errno
    os.mkdir("/daten")
    return ablauf("/daten")
