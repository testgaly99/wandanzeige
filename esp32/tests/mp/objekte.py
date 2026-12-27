"""Gespeicherte Beispielantworten der vier Quellen durch die echten Lese-Funktionen."""
import json

from gemeinsam import norm, warte
from wandanzeige.quellen import openboards, todoist, transitous, wetter


class _Antwort:
    status = 200

    def __init__(self, text):
        self.text = text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    async def json(self, content_type=None):
        return json.loads(self.text)


class _Sitzung:
    def __init__(self, texte):
        self.texte = list(texte)

    def get(self, url, **k):
        return _Antwort(self.texte.pop(0))


def lies(dateien):
    """dateien: {"ordner/name": Inhalt}. Ergebnis je Datei."""
    aus = {}
    for name, text in dateien.items():
        if name.startswith("openboards"):
            aus[name] = norm(openboards.parse_abfahrten(json.loads(text)))
        elif name == "transitous/syn_plan.json":
            aus[name] = norm(transitous.parse_plan(json.loads(text)))
        elif name == "transitous/syn_geocode.json":
            aus[name] = norm([transitous._ort(m) for m in json.loads(text)])
        elif name == "transitous/syn_stoptimes.json":
            aus[name] = norm([transitous._abfahrt(s) for s in json.loads(text)["stopTimes"]])
        elif name == "wetter/current.json":
            aus[name] = norm(wetter.parse(json.loads(text)))
    s = _Sitzung([dateien["todoist/syn_%s.json" % n]
                  for n in ("projekte_s1", "projekte_s2", "aufgaben_s1", "aufgaben_s2")])
    projekt = json.loads(dateien["todoist/syn_projekte_s1.json"])["results"][0]["name"]
    aufgaben = warte(todoist.hole_aufgaben(s, "syn", projekt))
    aus["todoist"] = norm(todoist.sortiere(aufgaben, todoist.date(2027, 3, 1)))
    return aus
