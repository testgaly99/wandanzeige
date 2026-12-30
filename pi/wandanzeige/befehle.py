"""Sprachbefehle vom Worker (A1.8). Spricht mit dem Kern nur über die V6-Methoden.

shortcut: Auswahl und Warnfrage liegen im Modulspeicher (ein Nutzer, ein Pi); ein Neustart
vergisst sie, das ist gewollt (Frage verfällt). Bei mehreren Nutzern bräuchte es eine Sitzungs-ID.
"""
from datetime import date, datetime, time, timedelta

from .modelle import BERLIN, UTC, KontingentErschoepft
from .quellen import QuelleFehler
from .sprache import abfahrten_satz, erste_fahrt, hat_prognose, routen_satz

_VERFALL = timedelta(minutes=10)
LIMIT_SATZ = "Tageslimit erreicht, Verbindungen erst ab Mitternacht."
# Kanonwerte der Slot-Typen RICHTUNG und ZEITBEZUG im Modell (ein Test gleicht sie ab)
ANKUNFT = "an"
NACH_HAUSE = "nach zuhause"
_offen: dict = {}


def _frisch(schluessel, jetzt):
    """Offener Zustand oder None; nach 10 Minuten (UTC-Differenz) verfällt er."""
    eintrag = _offen.get(schluessel)
    if eintrag is None:
        return None
    if jetzt.astimezone(UTC) - eintrag[-1].astimezone(UTC) > _VERFALL:
        del _offen[schluessel]
        return None
    return eintrag[:-1]


def vergessen() -> None:
    _offen.clear()


def _antwort(befehl, text, ende=False):
    return {"typ": "antwort", "id": befehl["id"], "sprache": text, "ende": ende}


def _datum(wert):
    try:
        return date.fromisoformat(wert)
    except (TypeError, ValueError):
        return None


def _uhr(wert):
    try:
        return time.fromisoformat(wert)
    except (TypeError, ValueError):
        return None


def _zeitpunkt(slots, jetzt):
    """(zeit | None, rueckfrage | None). Ein gesetzter, aber unlesbarer Slot ergibt eine Rückfrage."""
    t, d = _uhr(slots.get("zeit")), _datum(slots.get("datum"))
    if slots.get("zeit") and t is None:
        return None, "Für welche Uhrzeit?"
    if slots.get("datum") and d is None:
        return None, "Für welchen Tag?"
    if t is None:
        return None, "Für welche Uhrzeit?" if d is not None else None
    if d is not None:
        return datetime.combine(d, t, BERLIN), None
    z = datetime.combine(jetzt.astimezone(BERLIN).date(), t, BERLIN)
    if z.astimezone(UTC) < jetzt.astimezone(UTC):  # ohne Datum und schon vorbei: morgen
        z = datetime.combine(z.date() + timedelta(days=1), t, BERLIN)
    return z, None


def _quelle_gestoert(kern, jetzt):
    """Satz, wenn „keine Verbindung“ in Wahrheit ein Ausfall oder das Tageslimit ist (nie als Fahrplanaussage)."""
    s = kern.status(jetzt)
    if any(k["name"] == "transitous" and k["stand"] >= k["stopp_bei"] for k in s.get("kontingente", [])):
        return LIMIT_SATZ
    if any(q["name"] == "verbindungen" and not q["ok"] for q in s.get("quellen", [])):
        return "Die Verbindungsabfrage geht gerade nicht."
    return None


async def _route(b, kern, jetzt, ort, anfrage):
    a, p = await kern.frage_route(ort, anfrage["zeit"], anfrage["ankunft"], anfrage["heim"], jetzt)
    _offen.pop("warnen", None)
    if a is None and (grund := _quelle_gestoert(kern, jetzt)):
        return _antwort(b, grund)
    if a is not None and not hat_prognose(a) and not erste_fahrt(a).ausfall:
        _offen["warnen"] = (jetzt,)  # nur der Merker für das „Ja“; die Route selbst steht im Kern
    return _antwort(b, routen_satz(a, p, kern.einstellungen["fussweg_min"], ort.name, jetzt))


def _abfahrten_stand(kern, jetzt):
    """(veraltet, letzter Erfolg als Berlin-Zeit | None) der Abfahrtsquellen. Nicht aus anzeige_daten: die Frische
    dort gilt für die gezeigte Ansicht (A4.4-R11). Veraltet, wenn keine konfigurierte Quelle ok und frisch ist."""
    namen = set(kern.einstellungen["abfahrten_quellen"].values())
    grenze = timedelta(minutes=kern.einstellungen["datenfrische_min"])
    stand, frisch = [], False
    for q in kern.status(jetzt).get("quellen", []):
        if q["name"] not in namen or not q.get("letzter_erfolg"):
            continue
        t = datetime.fromisoformat(q["letzter_erfolg"]).astimezone(UTC)
        stand.append(t)
        frisch = frisch or (q["ok"] and jetzt.astimezone(UTC) - t <= grenze)
    return not frisch, max(stand).astimezone(BERLIN) if stand else None


async def _zuege_zeigen(b, kern, jetzt):
    f = b["slots"].get("filter") or None
    liste = await kern.zeige_abfahrten(f, jetzt)
    veraltet, stand = _abfahrten_stand(kern, jetzt)
    if veraltet:  # alter Stand oder nie ein Erfolg: nie mit Status sprechen, nie „fährt nichts“
        if stand is None:
            return _antwort(b, "Gerade keine aktuelle Verbindung zu den Abfahrtsdaten.")
        return _antwort(b, f"Die Abfahrtsdaten sind von {stand:%H:%M}, gerade keine aktuelle Verbindung.")
    return _antwort(b, abfahrten_satz(liste, f if getattr(kern, "filter", f) else None, jetzt))  # FakeKern hat kein `filter`


async def _ausblenden(b, kern, jetzt):
    kern.ausblenden(jetzt)
    return _antwort(b, "Okay, ausgeblendet.")


async def _route_frage(b, kern, jetzt):
    s = b["slots"]
    ziel = s.get("ziel") or s.get("suche")  # eigener Name in RouteFrageSuche: Alexa erlaubt je Slotnamen nur einen Typ
    if not ziel:
        return _antwort(b, "Wohin willst du?")
    zeit, frage = _zeitpunkt(s, jetzt)
    if frage:
        return _antwort(b, frage)
    anfrage = {"zeit": zeit, "ankunft": s.get("zeitbezug") == ANKUNFT, "heim": s.get("richtung") != NACH_HAUSE}
    try:
        orte = await kern.ortssuche(ziel)
    except KontingentErschoepft:
        return _antwort(b, LIMIT_SATZ)
    except QuelleFehler:
        return _antwort(b, "Die Ortssuche geht gerade nicht.")
    _offen.pop("auswahl", None)
    if not orte:
        return _antwort(b, f"Ich habe {ziel} nicht gefunden.")
    if len(orte) == 1:
        return await _route(b, kern, jetzt, orte[0], anfrage)
    orte = orte[:3]
    kern.zeige_auswahl(orte, jetzt)  # nur anzeigen, gestartet wird erst nach der Nummer
    _offen["auswahl"] = (orte, anfrage, jetzt)
    liste = ", ".join(f"{i}: {o.name}" for i, o in enumerate(orte, 1))
    return _antwort(b, f"Ich habe mehrere Orte gefunden. {liste}. Welche Nummer?")


async def _auswahl(b, kern, jetzt):
    offen = _frisch("auswahl", jetzt)
    if offen is None:
        return _antwort(b, "Es gibt gerade keine Auswahl.")
    orte, anfrage = offen
    try:
        i = int(b["slots"].get("nummer"))
    except (TypeError, ValueError):
        i = 0
    if not 1 <= i <= len(orte):
        return _antwort(b, f"Bitte sag eine Nummer von 1 bis {len(orte)}.")
    del _offen["auswahl"]
    return await _route(b, kern, jetzt, orte[i - 1], anfrage)


async def _route_starten(b, kern, jetzt):
    if kern.starte_route(jetzt):
        return _antwort(b, "Okay, ich warne dich vor der Abfahrt.")
    return _antwort(b, "Es gibt keine Route zum Starten. Frag zuerst nach einer Verbindung.")


async def _route_beenden(b, kern, jetzt):
    return _antwort(b, "Route beendet." if kern.beende_route(jetzt) else "Es läuft keine Route.")


async def _warnung(b, kern, jetzt):
    linie, t = b["slots"].get("linie"), _uhr(b["slots"].get("zeit"))
    if not linie or t is None:
        return _antwort(b, "Für welche Linie und um wie viel Uhr?")
    if await kern.warne_fuer(linie, t, jetzt):
        return _antwort(b, f"Okay, ich warne dich vor der {linie} um {t.strftime('%H:%M')}.")
    return _antwort(b, f"Die {linie} um {t.strftime('%H:%M')} habe ich nicht gefunden.")


async def _favorit_speichern(b, kern, jetzt):
    name = b["slots"].get("name")
    if not name:
        return _antwort(b, "Wie soll der Favorit heißen?")
    if kern.speichere_favorit(name, jetzt):
        return _antwort(b, f"Favorit {name} gespeichert.")
    return _antwort(b, "Das geht nur bei einer offenen Route.")


async def _favorit_starten(b, kern, jetzt):
    name = b["slots"].get("name")
    if not name:
        return _antwort(b, "Welchen Favoriten meinst du?")
    if await kern.starte_favorit(name, jetzt):
        rt = getattr(kern, "zuletzt_gestartet", None)  # außerhalb von V6 (A4.4-R10); FakeKern hat es nicht
        if rt is None:
            return _antwort(b, f"Okay, {name}.")
        satz = routen_satz(rt.plan_a, rt.plan_b, kern.einstellungen["fussweg_min"], rt.ziel.name, jetzt)
        return _antwort(b, f"Okay, {name}. " + satz.removesuffix(" Soll ich dich warnen?"))  # schon gestartet
    return _antwort(b, f"Den Favoriten {name} kenne ich nicht.")


async def _pause(b, kern, jetzt):
    bis, nur_am = _datum(b["slots"].get("bis")), _datum(b["slots"].get("nur_am"))
    if bis is None and nur_am is None:
        return _antwort(b, "Bis wann?")
    kern.pausiere(bis, nur_am)
    d = bis or nur_am
    return _antwort(b, f"Okay, Pause {'bis' if bis else 'am'} {d.day}.{d.month}.")


async def _pause_beenden(b, kern, jetzt):
    kern.pausiere(None, None)
    return _antwort(b, "Die Pause ist aufgehoben.")


async def _bildschirm_an(b, kern, jetzt):
    kern.bildschirm_an(jetzt)
    return _antwort(b, "Der Bildschirm ist an.")


async def _einstellungen(b, kern, jetzt):
    kern.zeige_einstellungen_qr(jetzt)
    return _antwort(b, "Scanne den Code auf dem Bildschirm.")


async def _passwort(b, kern, jetzt):
    kern.neuer_einmal_code(jetzt)  # der Code steht nur auf dem Bildschirm, nie in der Sprache
    return _antwort(b, "Der Code steht auf dem Bildschirm.")


async def _ja(b, kern, jetzt):
    w = _frisch("warnen", jetzt)
    _offen.pop("warnen", None)
    if w is None:
        return _antwort(b, "Dazu habe ich gerade keine Frage.")
    return await _route_starten(b, kern, jetzt)


async def _nein(b, kern, jetzt):
    _offen.pop("warnen", None)  # „Nein“ beantwortet die Warnfrage; ein späteres „Ja“ startet nichts
    return _antwort(b, "Okay.")


async def _hilfe(b, kern, jetzt):
    return _antwort(b, "Du kannst nach Abfahrten fragen, zum Beispiel: zeig die Züge. "
                       "Oder nach einer Verbindung, zum Beispiel: wie komme ich zum Bahnhof.")


async def _stop(b, kern, jetzt):
    return _antwort(b, "Tschüss.", ende=True)


async def _unklar(b, kern, jetzt):
    return _antwort(b, "Das habe ich nicht verstanden. Sag Hilfe, wenn du Beispiele möchtest.")


ZWEIGE = {
    "ZuegeZeigen": _zuege_zeigen, "Ausblenden": _ausblenden,
    "RouteFrage": _route_frage, "RouteFrageSuche": _route_frage,
    "RouteStarten": _route_starten, "RouteBeenden": _route_beenden,
    "Warnung": _warnung, "FavoritSpeichern": _favorit_speichern, "FavoritStarten": _favorit_starten,
    "Pause": _pause, "PauseBeenden": _pause_beenden, "BildschirmAn": _bildschirm_an, "EinstellungenZeigen": _einstellungen,
    "PasswortZuruecksetzen": _passwort, "Auswahl": _auswahl,
    "AMAZON.YesIntent": _ja, "AMAZON.NoIntent": _nein, "AMAZON.HelpIntent": _hilfe,
    "AMAZON.StopIntent": _stop, "AMAZON.CancelIntent": _stop, "AMAZON.FallbackIntent": _unklar,
}


async def verarbeite(befehl: dict, kern, jetzt) -> dict:
    """Antwort nach V4 auf einen Befehl. Annahme (Vertrag: fixtures/vertrag/befehl_route.json): Der
    Worker liefert bei eigenen Slot-Typen (RICHTUNG, ZEITBEZUG) den aufgelösten Kanonwert aus dem
    Modell (z. B. "an"), bei allen anderen Slots das gesprochene Wort bzw. den Alexa-Wert
    (AMAZON.TIME "13:00", AMAZON.DATE "2027-03-07"). Das setzt A2.2 um."""
    typ = befehl.get("anfrage_typ")
    if typ == "LaunchRequest":
        kern.geweckt(jetzt)
        return _antwort(befehl, "", ende=True)  # Bildschirm wacht auf, das Mikrofon bleibt zu
    if typ == "SessionEndedRequest":
        return _antwort(befehl, "", ende=True)
    b = {**befehl, "slots": befehl.get("slots") or {}}
    if b.get("intent") not in ("AMAZON.YesIntent", "AMAZON.NoIntent"):
        _offen.pop("warnen", None)  # die Warnfrage gilt nur für die nächste Antwort
    return await ZWEIGE.get(b.get("intent"), _unklar)(b, kern, jetzt)
