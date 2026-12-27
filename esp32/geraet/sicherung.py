"""Was die Einstellungsseite nur am ESP32 hat: Sicherung als Datei laden und einspielen, dazu die letzten Protokollzeilen.

Geheimnisse sind nie dabei. Eingespielt wird erst, wenn die ganze Datei geprüft ist.
"""
import asyncio
import copy

from datetime import date

from geraet import webserver as web
from wandanzeige import einstellungen as ein
from wandanzeige.einstellungen_api import _json, _nein
from wandanzeige.modelle import zu_berlin

ART = "wandanzeige-sicherung-1"
FREMD = "Das ist keine Sicherung der Wandanzeige."
KAPUTT = "Die Sicherung ist beschädigt."
WORKER = ("Die Datei nennt eine andere Adresse für die Alexa-Verbindung. Sie wurde zur Sicherheit nicht übernommen. "
          "Eintragen kannst du sie auf der Seite „Verbindungen“ im Feld „Adresse der Alexa-Verbindung (Worker)“.")
ZEILEN = 50


# --- Wie der Zustand aussehen muss (Prüfer wie in einstellungen.py: ValueError bei falschem Wert) ----------------------
def _zeit(pfad, w):
    ein._text(pfad, w)
    if not "2000" <= w[:4] < "2100":  # am Rand des Kalenders scheitert das Rechnen
        ein._fehler(pfad, "Jahr ab 2000 erwartet")
    zu_berlin(w)


def _tag(pfad, w):
    ein._text(pfad, w)
    date.fromisoformat(w)


def _oder_leer(f):
    return lambda p, w: w is None or f(p, w)


def _alle_werte(f):
    """dict mit beliebigen Schlüsseln, deren Werte f prüft."""
    def tu(pfad, w):
        if not isinstance(w, dict):
            ein._fehler(pfad, "Sammlung erwartet")
        for k in w:
            f(pfad, w[k])
    return tu


def _verbindung(pfad, w):
    ein._liste(pfad, w, lambda p, x: ein._dict_mit(p, x, {
        "art": ein._auswahl("zug", "bus", "tram", "ubahn", "fuss", "sonst"), "linie": _oder_leer(ein._text), "von": ein._text,
        "nach": ein._text, "ab_soll": _zeit, "ab_ist": _oder_leer(_zeit), "an_soll": _zeit, "an_ist": _oder_leer(_zeit),
        "echtzeit": ein._bool, "ausfall": ein._bool, "fahrt_id": _oder_leer(ein._text)}))
    if not w:
        ein._fehler(pfad, "leer")


_ZUSTAND = {
    "fahrten": lambda p, w: ein._liste(p, w, lambda q, x: ein._dict_mit(q, x, {
        "id": ein._text, "art": ein._auswahl("route", "befehl", "fest", "favorit"), "verbindung": _oder_leer(_verbindung),
        "ziel": ein._ort, "zeit": _zeit, "ankunft": ein._bool, "gemeldet": lambda r, y: ein._liste(r, y, ein._text)})),
    "starts": _alle_werte(ein._ort),
    "warntexte": _alle_werte(ein._text),
    "pausen": _alle_werte(_tag),
    "kontingente": _alle_werte(lambda p, w: ein._dict_mit(p, w, {
        "name": ein._text, "grenze": ein._zahl, "stopp_bei": ein._zahl, "zeitraum": ein._auswahl("tag", "monat"),
        "periode": ein._text, "anzahl": ein._zahl})),
    "gemeldet": lambda p, w: ein._liste(p, w, ein._text),
    "geweckt_am": _oder_leer(_zeit), "route_seit": _oder_leer(_zeit), "schlaf_am": _oder_leer(_tag), "feste_am": _oder_leer(_tag),
    "route": _oder_leer(lambda p, w: ein._dict_mit(p, w, {
        "ziel": ein._ort, "zeit": _oder_leer(_zeit), "ankunft": ein._bool, "heim": ein._bool, "plan_a": _verbindung,
        "plan_b": _oder_leer(_verbindung), "erfolg": _zeit})),
}


class Geraet:
    def __init__(self, kern, uhr, protokoll):
        self._kern, self._uhr, self._protokoll = kern, uhr, protokoll  # Protokollzeilen, älteste zuerst

    def status(self):
        return {"sicherung_als_datei": True, "protokoll": list(self._protokoll)[-ZEILEN:]}

    async def gespeichert(self):
        await self._kern.bild_jetzt(self._uhr())  # die Änderung ist gleich zu sehen, nicht erst beim nächsten Takt

    def routen(self, schutz):
        return [web.get("/api/sicherung", schutz(self._lade)), web.post("/api/sicherung", schutz(self._spiele_ein))]

    async def _lade(self, request):
        k = self._kern
        return web.json_response({"art": ART, "einstellungen": k.einstellungen, "zustand": k._zustand_dict()}, headers={
            "Cache-Control": "no-store", "Content-Disposition": 'attachment; filename="wandanzeige-sicherung.json"'})

    async def _spiele_ein(self, request):
        """Erst alles prüfen, dann schreiben. In den Pausen (sleep) kommen Alexa und der Takt dran."""
        k, d, fehler = self._kern, await _json(request), None
        await asyncio.sleep(0)
        try:
            einst, zustand = self._pruefe_einstellungen(d), None
            await asyncio.sleep(0)
            zustand = self._pruefe_zustand(d["zustand"])
        except ValueError as x:
            fehler = str(x)
        if fehler:
            raise _nein(web.HTTPBadRequest, fehler)
        await asyncio.sleep(0)
        # sonst ließe sich mit einer gestohlenen Sitzung der Schlüssel an einen fremden Rechner schicken
        worker = k.einstellungen["worker_url"]
        hinweise = [WORKER] if d["einstellungen"].get("worker_url", worker) != worker else []
        einst["worker_url"] = worker
        await k.speichere_einstellungen(einst)
        await asyncio.sleep(0)
        # die Zähler der Gratis-Dienste gehen nie zurück, sonst ließen sich die Grenzen überziehen
        zaehler = [(z, zustand["kontingente"][n]) for n, z in k.kontingente.items()]
        zustand["kontingente"] = k.kontingente
        for name, wert in zustand.items():
            setattr(k, name, wert)
        for alt, neu in zaehler:
            neu.zeitraum = alt.zeitraum
            if neu.stand(self._uhr()) > alt.stand(self._uhr()):  # nur der laufende Zeitraum zählt
                alt._periode, alt._anzahl = neu._periode, neu._anzahl
        k._speichere()
        await asyncio.sleep(0)
        await self.gespeichert()
        return web.json_response({"hinweise": hinweise})

    def _pruefe_einstellungen(self, d):
        if set(d) != {"art", "einstellungen", "zustand"} or d["art"] != ART:
            raise ValueError(FREMD)
        einst = copy.deepcopy(ein.STANDARD)  # was eine ältere Datei noch nicht kennt
        einst.update(ein.pruefe(d["einstellungen"]))
        return einst

    def _pruefe_zustand(self, z):
        """Attribute für den Kern; ein falscher Teil macht die ganze Datei ungültig. Was fehlt, bekommt den Anfangswert."""
        try:
            for name in z:
                _ZUSTAND[name]("zustand." + name, z[name])
            return self._kern._aus_zustand(z, lambda f: f())
        except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
            pass
        raise ValueError(KAPUTT)
