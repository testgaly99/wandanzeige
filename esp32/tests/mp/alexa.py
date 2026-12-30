"""Alle Sprachbefehle, wie sie über die Brücke hereinkommen."""
import json

import secrets

from drehbuch import Lauf
from gemeinsam import norm, warte
from wandanzeige import befehle, bruecke
from wandanzeige.modelle import Abschnitt, Ort, Verbindung

if not getattr(secrets, "urandom", True):  # die Testumgebung hat kein os.urandom, der ESP32 schon
    secrets.urandom = lambda n: bytes(range(n))

A = "AMAZON."
# (Name, Intent, Slots, Schritt der simulierten Uhr zu je 30 s)
FAELLE = [
    ("Start", None, {}, 0), ("Hilfe", A + "HelpIntent", {}, 0), ("Zuege", "ZuegeZeigen", {}, 1),
    ("nur Bus", "ZuegeZeigen", {"filter": "nur Busse"}, 2), ("nur S9", "ZuegeZeigen", {"filter": "nur S9"}, 3),
    ("nur Bus 999", "ZuegeZeigen", {"filter": "Bus 999"}, 3), ("unbekannte Linie", "ZuegeZeigen", {"filter": "U7"}, 3),
    ("nur S-Bahn", "ZuegeZeigen", {"filter": "nur S-Bahn"}, 3), ("S 9", "ZuegeZeigen", {"filter": "s. 9"}, 3),
    ("die Züge", "ZuegeZeigen", {"filter": "die Züge"}, 3), ("fremdes Wort", "ZuegeZeigen", {"filter": "Regionalzug"}, 3),
    ("ausblenden", "Ausblenden", {}, 4), ("Ziel fehlt", "RouteFrage", {}, 5),
    ("Route", "RouteFrage", {"ziel": "Musterhausen"}, 5), ("Ja", A + "YesIntent", {}, 6),
    ("beenden", "RouteBeenden", {}, 7), ("nochmal beenden", "RouteBeenden", {}, 7),
    ("Ankunft 13 Uhr", "RouteFrage", {"ziel": "Musterhausen", "zeit": "13:00", "zeitbezug": "an"}, 8),
    ("starten", "RouteStarten", {}, 9), ("Route beenden", "RouteBeenden", {}, 9),
    ("morgen heim", "RouteFrage",
     {"ziel": "Musterhausen", "zeit": "08:00", "datum": "2027-03-02", "richtung": "nach zuhause"}, 10),
    ("Nein", A + "NoIntent", {}, 10), ("Zeit vorbei", "RouteFrage", {"ziel": "Musterhausen", "zeit": "06:00"}, 11),
    ("Datum unlesbar", "RouteFrage", {"ziel": "Musterhausen", "datum": "2027-W10"}, 11),
    ("Zeit unlesbar", "RouteFrage", {"ziel": "Musterhausen", "zeit": "MO"}, 11),
    ("Tag ohne Zeit", "RouteFrage", {"ziel": "Musterhausen", "datum": "2027-03-07"}, 11),
    ("Suche", "RouteFrageSuche", {"suche": "musterhausen bahnhof"}, 12),
    ("mehrere Orte", "RouteFrage", {"ziel": "viele"}, 13), ("Nummer 7", "Auswahl", {"nummer": "7"}, 13),
    ("Nummer 2", "Auswahl", {"nummer": "2"}, 14), ("ohne Auswahl", "Auswahl", {"nummer": "1"}, 14),
    ("nichts gefunden", "RouteFrage", {"ziel": "nirgends"}, 15),
    ("Route fuer Favorit", "RouteFrage", {"ziel": "Musterhausen"}, 16),
    ("Favorit speichern", "FavoritSpeichern", {"name": "Büro"}, 16),
    ("Favorit starten", "FavoritStarten", {"name": "büro"}, 17),
    ("Favorit unbekannt", "FavoritStarten", {"name": "Oma"}, 17), ("Favorit ohne Name", "FavoritSpeichern", {}, 17),
    ("Warnung", "Warnung", {"linie": "S9", "zeit": "07:47"}, 18),
    ("Warnung falsch", "Warnung", {"linie": "S9", "zeit": "07:01"}, 18),
    ("Warnung S 9", "Warnung", {"linie": "S 9", "zeit": "07:47"}, 18),
    ("Warnung ohne Zeit", "Warnung", {"linie": "S9"}, 18), ("Urlaub bis", "Pause", {"bis": "2027-03-10"}, 19),
    ("Pause am", "Pause", {"nur_am": "2027-03-02"}, 19), ("Pause leer", "Pause", {}, 19),
    ("Pause beenden", "PauseBeenden", {}, 20), ("ohne Prognose", "RouteFrage", {"ziel": "ohne"}, 20),
    ("Ja zur Warnung", A + "YesIntent", {}, 20), ("laeuft", "RouteBeenden", {}, 20),
    ("Bildschirm an", "BildschirmAn", {}, 21), ("Einstellungen", "EinstellungenZeigen", {}, 22),
    ("Passwort", "PasswortZuruecksetzen", {}, 24), ("Unklar", A + "FallbackIntent", {}, 25),
    ("Abbrechen", A + "CancelIntent", {}, 25), ("Stop", A + "StopIntent", {}, 25), ("Fremd", "GibtEsNicht", {}, 25)]


class WS:
    async def send_json(self, antwort):
        self.antwort = antwort


def _ohne_prognose(v):
    return Verbindung(tuple(
        Abschnitt(a.art, a.linie, a.von, a.nach, a.ab_soll, None, a.an_soll, None, False, a.ausfall, a.fahrt_id)
        for a in v.abschnitte))


def _baue():
    lauf = Lauf()
    befehle.vergessen()
    quellen = lauf.kern.q.transitous
    echt, plane = quellen.suche_ort, quellen.plane

    async def suche(sitzung, text, repo_url):
        if text == "nirgends":
            return []
        if text == "ohne":
            return [Ort("Ohne Prognose", 50.5, 10.5, "syn_ohne")]
        if text == "viele":
            return [Ort("Musterhausen " + n, 50.0 + i, 10.0, "syn_" + n)
                    for i, n in enumerate(("Nord", "Süd", "Ost", "West"))]
        return await echt(sitzung, text, repo_url)

    async def plane_(sitzung, von, nach, zeit, ankunft, kontingent, repo_url, jetzt):
        v = await plane(sitzung, von, nach, zeit, ankunft, kontingent, repo_url, jetzt)
        return [_ohne_prognose(x) for x in v] if nach.name == "Ohne Prognose" else v

    async def nichts(name, jetzt):
        pass

    quellen.suche_ort, quellen.plane = suche, plane_
    lauf.kern._station = nichts  # das Demo-Drehbuch schaltet hier nicht dazwischen
    return lauf


def intents():
    return list(befehle.ZWEIGE)


def faelle():
    """Je Fall: [Name, Antwortsatz, ende, Anzeige-Stand, Handy/Lampen/Ansage]."""
    lauf, r = _baue(), []
    for n, (name, intent, slots, i) in enumerate(FAELLE):
        lauf.takt(i)
        jetzt, kern = lauf.jetzt, lauf.kern
        text = json.dumps({"typ": "befehl", "id": "syn-%d" % n, "intent": intent, "slots": slots,
                           "anfrage_typ": "IntentRequest" if intent else "LaunchRequest"})
        ws = WS()
        warte(bruecke._beantworte(ws, text, lambda b: befehle.verarbeite(b, kern, jetzt)))
        warte(kern.takt(jetzt))
        r.append([name, ws.antwort["sprache"], ws.antwort["ende"], lauf.stand(), norm(lauf.aus.protokoll)])
    return r
