"""Netz-Wege der vier Quellen mit falscher Sitzung: Erfolg, HTTP 500, kaputtes JSON, Zeitüberschreitung, ClientError."""
import asyncio
import json

import aiohttp

from gemeinsam import norm
from wandanzeige.modelle import Ort
from wandanzeige.quellen import openboards, todoist, transitous, wetter

FAELLE = ("erfolg", "http500", "kaputt", "zeit", "client")


class _Antwort:
    def __init__(self, fall, text):
        self.fall, self.text, self.status = fall, text, 500 if fall == "http500" else 200

    async def __aenter__(self):
        if self.fall == "zeit":
            await asyncio.sleep(0.2)
            raise asyncio.TimeoutError()
        if self.fall == "client":
            raise aiohttp.ClientError()
        return self

    async def __aexit__(self, *a):
        return False

    def raise_for_status(self):
        if self.status >= 400:
            raise aiohttp.ClientError()

    async def json(self, content_type=None):
        return json.loads("{kaputt" if self.fall == "kaputt" else self.text)


class _Kontingent:
    def darf(self, *a):
        return True

    def zaehle(self, *a):
        pass


class _Sitzung:
    def __init__(self, fall, texte):
        self.fall, self.texte = fall, list(texte)

    def get(self, url, **k):
        return _Antwort(self.fall, self.texte.pop(0) if self.texte else "{}")

    post = get


async def abrufe(dateien):
    from datetime import datetime, timezone
    jetzt = datetime(2027, 3, 1, 6, 0, tzinfo=timezone.utc)
    transitous.TIMEOUT_S = wetter.TIMEOUT_S = 0.05
    ort = Ort("Musterhausen", 1.0, 2.0, "syn")
    todo = [dateien["todoist/syn_%s.json" % n] for n in ("projekte_s1", "projekte_s2", "aufgaben_s1", "aufgaben_s2")]
    projekt = json.loads(todo[0])["results"][0]["name"]
    wege = (
        ("openboards", [dateien[min(n for n in dateien if n.startswith("openboards"))]],
         lambda s: openboards.hole_abfahrten(s, {"db_client_id": "x", "db_api_key": "y"}, "999", jetzt)),
        ("todoist", todo, lambda s: todoist.hole_aufgaben(s, "syn", projekt)),
        ("transitous", [dateien["transitous/syn_plan.json"]], lambda s: transitous.plane(s, ort, ort, jetzt, False, _Kontingent(), "ua", jetzt)),
        ("wetter", [dateien["wetter/current.json"]], lambda s: wetter.hole_wetter(s, 1.0, 2.0, "ua")),
    )
    aus = {}
    for name, texte, weg in wege:
        for fall in FAELLE:
            try:
                aus[name + " " + fall] = norm(await weg(_Sitzung(fall, texte)))
            except Exception as e:
                aus[name + " " + fall] = [type(e).__name__, str(e)]
    return aus
