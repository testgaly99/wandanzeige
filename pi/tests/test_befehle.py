"""Sprachbefehle (A1.8) mit FakeKern. Orte „Musterhausen …“, Linie S9, Bus 999."""
import asyncio
import json
from datetime import date, datetime, time
from pathlib import Path

import pytest

from wandanzeige import befehle
from wandanzeige.modelle import BERLIN, UTC, Abfahrt, Abschnitt, Ort, Status, Verbindung

JETZT = datetime(2027, 3, 1, 12, 0, tzinfo=BERLIN)
MODELL = Path(__file__).parents[2] / "skill" / "interaktionsmodell.de-DE.json"
MITTE = Ort("Musterhausen Mitte", 1.0, 2.0, "syn_mitte")
SUED = Ort("Musterhausen Süd", 1.1, 2.1, "syn_sued")
NORD = Ort("Musterhausen Nord", 1.2, 2.2, "syn_nord")
OST = Ort("Musterhausen Ost", 1.3, 2.3, "syn_ost")


@pytest.fixture(autouse=True)
def _frisch():
    befehle.vergessen()


def _t(h, m):
    return datetime(2027, 3, 1, h, m, tzinfo=BERLIN)


def _verb(ab, echtzeit=True):
    fuss = Abschnitt("fuss", None, "Start", "Gleis", _t(12, 0), None, ab, None, False, False, None)
    zug = Abschnitt("zug", "S9", "Gleis", "Musterhausen Mitte", ab, ab if echtzeit else None,
                    _t(13, 0), None, echtzeit, False, "syn_f1")
    return Verbindung((fuss, zug))


def _kern(**rueck):
    from conftest import FakeKern
    k = FakeKern(rueck)
    k.einstellungen["fussweg_min"] = 8
    return k


def _lauf(intent, kern, slots=None, typ="IntentRequest"):
    b = {"typ": "befehl", "id": "syn_1", "anfrage_typ": typ, "intent": intent, "slots": slots or {}}
    return asyncio.run(befehle.verarbeite(b, kern, JETZT))


def _letzte_route(kern):
    return [a for n, a in kern.aufrufe if n == "frage_route"][-1]


def _namen(kern):
    return [n for n, _ in kern.aufrufe]


def test_antwort_hat_v4_form():
    a = _lauf("AMAZON.HelpIntent", _kern())
    assert set(a) == {"typ", "id", "sprache", "ende"} and a["typ"] == "antwort" and a["id"] == "syn_1"
    assert isinstance(a["ende"], bool) and a["sprache"]


def test_route_ein_treffer_nennt_satz_und_ort():
    k = _kern(ortssuche=[MITTE], frage_route=(_verb(_t(12, 17)), _verb(_t(12, 37))))
    a = _lauf("RouteFrage", k, {"ziel": "Musterhausen"})
    assert a["sprache"] == "Nach Musterhausen Mitte: Geh um 12:09 los, die S9 fährt in 17 Minuten, um 12:17. Plan B: Geh um 12:29 los."
    assert a["ende"] is False
    n, arg = k.aufrufe[-1]
    assert n == "frage_route" and arg["ziel"] == MITTE and arg["zeit"] is None
    assert arg["ankunft"] is False and arg["heim"] is True and arg["jetzt"] == JETZT


def test_route_zeit_datum_richtung_zeitbezug():
    k = _kern(ortssuche=[MITTE], frage_route=(_verb(_t(12, 17)), None))
    _lauf("RouteFrage", k, {"ziel": "Musterhausen", "zeit": "13:00", "datum": "2027-03-07",
                            "richtung": "nach zuhause", "zeitbezug": "an"})
    arg = k.aufrufe[-1][1]
    assert arg["zeit"] == datetime(2027, 3, 7, 13, 0, tzinfo=BERLIN)
    assert arg["ankunft"] is True and arg["heim"] is False


def test_route_zeit_ohne_datum_ist_heute_oder_morgen():
    k = _kern(ortssuche=[MITTE], frage_route=(None, None))
    _lauf("RouteFrage", k, {"ziel": "x", "zeit": "13:00"})
    assert _letzte_route(k)["zeit"] == datetime(2027, 3, 1, 13, 0, tzinfo=BERLIN)
    _lauf("RouteFrage", k, {"ziel": "x", "zeit": "09:00"})  # schon vorbei: morgen
    assert _letzte_route(k)["zeit"] == datetime(2027, 3, 2, 9, 0, tzinfo=BERLIN)


def test_route_ohne_prognose_fragt_und_ja_warnt():
    k = _kern(ortssuche=[MITTE], frage_route=(_verb(_t(12, 17), echtzeit=False), None), starte_route=True)
    a = _lauf("RouteFrage", k, {"ziel": "Musterhausen"})
    assert a["sprache"].endswith("Noch keine Prognose. Soll ich dich warnen?")
    a = _lauf("AMAZON.YesIntent", k)
    assert k.aufrufe[-1] == ("starte_route", {"jetzt": JETZT}) and "warne_fuer" not in _namen(k)
    assert "warne" in a["sprache"].lower()


def test_ja_ohne_frage_und_nein():
    k = _kern()
    assert _lauf("AMAZON.YesIntent", k)["sprache"]
    assert "warne_fuer" not in _namen(k)
    assert _lauf("AMAZON.NoIntent", k)["sprache"]


def test_null_treffer():
    k = _kern(ortssuche=[])
    a = _lauf("RouteFrage", k, {"ziel": "Nirgendwo"})
    assert a["sprache"] == "Ich habe Nirgendwo nicht gefunden."
    assert "frage_route" not in _namen(k) and "zeige_auswahl" not in _namen(k)


def test_mehrere_treffer_auswahl_und_nichts_gestartet():
    k = _kern(ortssuche=[MITTE, SUED, NORD, OST])
    a = _lauf("RouteFrage", k, {"ziel": "Musterhausen"})
    n, arg = [x for x in k.aufrufe if x[0] == "zeige_auswahl"][0]
    assert arg["orte"] == [MITTE, SUED, NORD]  # höchstens 3
    assert "Nummer" in a["sprache"] and "Musterhausen Mitte" in a["sprache"] and a["ende"] is False
    assert "frage_route" not in _namen(k) and "starte_route" not in _namen(k)


def test_auswahl_mit_nummer_fragt_route():
    k = _kern(ortssuche=[MITTE, SUED], frage_route=(_verb(_t(12, 17)), None))
    _lauf("RouteFrage", k, {"ziel": "Musterhausen", "zeit": "13:00", "zeitbezug": "an", "richtung": "nach zuhause"})
    a = _lauf("Auswahl", k, {"nummer": "2"})
    n, arg = k.aufrufe[-1]
    assert n == "frage_route" and arg["ziel"] == SUED and arg["ankunft"] is True and arg["heim"] is False
    assert a["sprache"].startswith("Nach Musterhausen Süd:")
    assert _lauf("Auswahl", k, {"nummer": "1"})["sprache"].startswith("Es gibt")  # Auswahl ist verbraucht


def test_auswahl_ungueltig_startet_nichts():
    k = _kern(ortssuche=[MITTE, SUED])
    _lauf("RouteFrage", k, {"ziel": "Musterhausen"})
    for nr in ("7", "0", "abc", None):
        a = _lauf("Auswahl", k, {"nummer": nr} if nr else {})
        assert "Nummer" in a["sprache"]
    assert "frage_route" not in _namen(k)


def test_auswahl_ohne_offene_frage():
    k = _kern()
    assert _lauf("Auswahl", k, {"nummer": "1"})["sprache"].startswith("Es gibt")
    assert "frage_route" not in _namen(k)


def test_route_ohne_ziel():
    k = _kern()
    assert "Wohin" in _lauf("RouteFrage", k, {})["sprache"]
    assert "ortssuche" not in _namen(k)


def test_route_starten_ohne_route_gibt_hinweis():
    k = _kern(starte_route=False)
    a = _lauf("RouteStarten", k)
    assert "Route" in a["sprache"] and "Verbindung" in a["sprache"]
    k = _kern(starte_route=True)
    assert "warne" in _lauf("RouteStarten", k)["sprache"].lower()


def test_route_beenden():
    assert "beendet" in _lauf("RouteBeenden", _kern(beende_route=True))["sprache"]
    assert "keine Route" in _lauf("RouteBeenden", _kern(beende_route=False))["sprache"]


def test_zuege_zeigen_filter_nur_diesmal():
    abf = Abfahrt("999", "Testdorf", "bus", _t(12, 20), _t(12, 20), Status.PUENKTLICH, None, "syn_b")
    k = _kern(zeige_abfahrten=[abf], status=_status(("openboards", True, JETZT.astimezone(UTC).isoformat())))
    a = _lauf("ZuegeZeigen", k, {"filter": "nur Bus 999"})
    assert k.aufrufe[0] == ("zeige_abfahrten", {"filter": "nur Bus 999", "jetzt": JETZT})
    assert a["sprache"].startswith("Nur Bus 999: ") and "999 nach Testdorf fährt pünktlich in 20 Minuten, um 12:20" in a["sprache"]
    assert "speichere_einstellungen" not in _namen(k)
    _lauf("ZuegeZeigen", k)  # ohne Filter: kein Rest vom letzten Mal
    assert [x for x in k.aufrufe if x[0] == "zeige_abfahrten"][-1][1]["filter"] is None


def test_ausblenden():
    k = _kern()
    a = _lauf("Ausblenden", k)
    assert k.aufrufe == [("ausblenden", {"jetzt": JETZT})] and a["sprache"]


def test_pause_urlaub_bis_sonntag():
    k = _kern()
    _lauf("Pause", k, {"bis": "2027-03-07"})
    assert k.aufrufe[-1] == ("pausiere", {"bis": date(2027, 3, 7), "nur_am": None})
    _lauf("Pause", k, {"nur_am": "2027-03-09"})
    assert k.aufrufe[-1] == ("pausiere", {"bis": None, "nur_am": date(2027, 3, 9)})
    n = len(k.aufrufe)
    assert "Bis wann" in _lauf("Pause", k, {"bis": "unsinn"})["sprache"]
    assert len(k.aufrufe) == n


def test_warnung_favoriten_bildschirm_einstellungen_passwort():
    k = _kern(warne_fuer=True, speichere_favorit=True, starte_favorit=True, neuer_einmal_code="482913")
    _lauf("Warnung", k, {"linie": "S9", "zeit": "07:27"})
    assert k.aufrufe[-1] == ("warne_fuer", {"linie": "S9", "zeit": time(7, 27), "jetzt": JETZT})
    _lauf("FavoritSpeichern", k, {"name": "Arbeit"})
    assert k.aufrufe[-1] == ("speichere_favorit", {"name": "Arbeit", "jetzt": JETZT})
    _lauf("FavoritStarten", k, {"name": "Arbeit"})
    assert k.aufrufe[-1] == ("starte_favorit", {"name": "Arbeit", "jetzt": JETZT})
    _lauf("BildschirmAn", k)
    assert k.aufrufe[-1][0] == "bildschirm_an"
    _lauf("EinstellungenZeigen", k)
    assert k.aufrufe[-1][0] == "zeige_einstellungen_qr"
    a = _lauf("PasswortZuruecksetzen", k)
    assert k.aufrufe[-1][0] == "neuer_einmal_code" and "482913" not in a["sprache"]  # Code nur auf dem Bildschirm


def test_warnung_und_favorit_fehlschlag():
    k = _kern()
    assert "nicht gefunden" in _lauf("Warnung", k, {"linie": "S9", "zeit": "07:27"})["sprache"]
    assert "Route" in _lauf("FavoritSpeichern", k, {"name": "Arbeit"})["sprache"]
    assert "kenne ich nicht" in _lauf("FavoritStarten", k, {"name": "Arbeit"})["sprache"]


def test_launch_ruft_geweckt_ohne_sprache():
    k = _kern()
    a = _lauf(None, k, typ="LaunchRequest")
    assert k.aufrufe == [("geweckt", {"jetzt": JETZT})]
    assert a["sprache"] == ""


def test_session_ende_und_stop_und_fallback():
    k = _kern()
    assert _lauf(None, k, typ="SessionEndedRequest")["sprache"] == ""
    assert _lauf("AMAZON.StopIntent", k)["ende"] is True
    assert _lauf("AMAZON.CancelIntent", k)["ende"] is True
    assert _lauf("AMAZON.FallbackIntent", k)["ende"] is False
    assert _lauf("GibtEsNicht", k)["sprache"]


def test_modell_ist_json_und_jeder_intent_hat_zweig():
    m = json.loads(MODELL.read_text(encoding="utf-8"))["interactionModel"]["languageModel"]
    assert m["invocationName"] == "zug anzeige"
    namen = {i["name"] for i in m["intents"]}
    erwartet = {"ZuegeZeigen", "Ausblenden", "RouteFrage", "RouteStarten", "RouteBeenden", "Warnung",
                "FavoritSpeichern", "FavoritStarten", "Pause", "BildschirmAn", "EinstellungenZeigen",
                "PasswortZuruecksetzen", "Auswahl", "AMAZON.YesIntent", "AMAZON.NoIntent", "AMAZON.HelpIntent",
                "AMAZON.StopIntent", "AMAZON.CancelIntent", "AMAZON.FallbackIntent", "PauseBeenden"}
    assert erwartet <= namen
    assert namen - set(befehle.ZWEIGE) == set(), "Intent ohne Zweig in befehle.py"
    typen = {t["name"] for t in m["types"]}
    paare = {(s["name"], s["type"]) for i in m["intents"] for s in i.get("slots", [])}
    slots = dict(paare)
    assert len(slots) == len(paare), "Alexa erlaubt je Slotnamen im ganzen Modell nur einen Typ"
    assert {"filter", "ziel", "suche", "zeit", "datum", "richtung", "zeitbezug", "linie", "bis", "nur_am", "nummer"} <= set(slots)
    for t in slots.values():
        assert t.startswith("AMAZON.") or t in typen, t
    # zwei Fassungen des Ziels (N3): eigener Typ und SearchQuery
    ziele = {slots["ziel"], slots["suche"]}
    assert ziele == {"ZIEL_ORT", "AMAZON.SearchQuery"}
    # Beispielwerte nur synthetisch
    zv = [v["name"]["value"] for t in m["types"] if t["name"] in ziele for v in t["values"]]
    assert zv and all(v.startswith("Musterhausen") or v.startswith("Testdorf") for v in zv)


def _modell():
    return json.loads(MODELL.read_text(encoding="utf-8"))["interactionModel"]["languageModel"]


def test_kanonwerte_im_modell_sind_die_werte_aus_befehle():
    typen = {t["name"]: {v["name"]["value"]: v["name"].get("synonyms", []) for v in t["values"]}
             for t in _modell()["types"]}
    assert set(typen["ZEITBEZUG"]) == {"ab", befehle.ANKUNFT}
    assert {"von zuhause", befehle.NACH_HAUSE} == set(typen["RICHTUNG"])
    assert "um" not in typen["ZEITBEZUG"]["ab"] and "um" not in typen["ZEITBEZUG"]["an"]
    assert {"sein", "da sein", "ankommen"} <= set(typen["ZEITBEZUG"]["an"])


def test_beispielsaetze_sind_gueltige_muster():
    import re
    m = _modell()
    for i in m["intents"]:
        slots = {s["name"]: s["type"] for s in i.get("slots", [])}
        for satz in i["samples"]:
            namen = re.findall(r"\{(\w+)\}", satz)
            assert len(namen) == len(set(namen)), satz  # jeder Slot höchstens einmal
            assert set(namen) <= set(slots), satz
            if "AMAZON.SearchQuery" in slots.values():
                assert namen == ["suche"], satz  # SearchQuery allein im Satz
    sein = [s for i in m["intents"] if i["name"] == "RouteFrage" for s in i["samples"] if "in {ziel} {zeitbezug}" in s]
    assert sein and all("um {zeit}" in s for s in sein)


def test_route_nach_mustersaetze_d129():
    saetze = {i["name"]: i["samples"] for i in _modell()["intents"]}
    # deckt u. a. "Route nach Beispielstadt Hauptbahnhof Ankunft bis 14 Uhr" (ob Alexa trifft: N4)
    assert {"Route nach {ziel}", "Route nach {ziel} {zeitbezug} {zeit}",
            "Route nach {ziel} Ankunft {zeitbezug} {zeit}",
            "Route {richtung} nach {ziel} {zeitbezug} {zeit}"} <= set(saetze["RouteFrage"])
    alle = [s.lower() for liste in saetze.values() for s in liste]
    assert len(alle) == len(set(alle)), "Mustersatz doppelt"
    assert not any(c.isdigit() for s in alle for c in s), "Alexa verlangt Zahlen im Mustersatz als Wort"


def test_ziel_aus_der_freien_suche():
    k = _kern(ortssuche=[MITTE], frage_route=(None, None))
    _lauf("RouteFrageSuche", k, {"suche": "musterhausen mitte"})
    assert [(n, arg["ziel"]) for n, arg in k.aufrufe if n == "frage_route"] == [("frage_route", MITTE)]


def test_unlesbare_zeit_oder_datum_fragt_nach():
    k = _kern(ortssuche=[MITTE], frage_route=(None, None))
    for slots, frage in [({"zeit": "MO"}, "Uhrzeit"), ({"zeit": "AF"}, "Uhrzeit"), ({"zeit": "NI"}, "Uhrzeit"),
                         ({"zeit": "13:00", "datum": "2027-W10-WE"}, "Tag"), ({"zeit": "13:00", "datum": "2027-03"}, "Tag"),
                         ({"datum": "2027-03-07"}, "Uhrzeit")]:
        a = _lauf("RouteFrage", k, {"ziel": "x", **slots})
        assert frage in a["sprache"] and a["ende"] is False
    assert k.aufrufe == []  # nie still für „jetzt“ gefragt, auch nicht gesucht


def test_ankunft_ueber_kanonwert_an():
    k = _kern(ortssuche=[MITTE], frage_route=(None, None))
    _lauf("RouteFrage", k, {"ziel": "x", "zeit": "13:00", "zeitbezug": befehle.ANKUNFT})
    assert _letzte_route(k)["ankunft"] is True
    _lauf("RouteFrage", k, {"ziel": "x", "zeit": "13:00"})
    assert _letzte_route(k)["ankunft"] is False


def _lauf_um(intent, kern, minuten, slots=None):
    from datetime import timedelta
    b = {"typ": "befehl", "id": "syn_1", "anfrage_typ": "IntentRequest", "intent": intent, "slots": slots or {}}
    return asyncio.run(befehle.verarbeite(b, kern, JETZT + timedelta(minutes=minuten)))


def test_auswahl_verfaellt_nach_10_minuten():
    k = _kern(ortssuche=[MITTE, SUED])
    _lauf("RouteFrage", k, {"ziel": "Musterhausen"})
    a = _lauf_um("Auswahl", k, 11, {"nummer": "1"})
    assert a["sprache"].startswith("Es gibt") and "frage_route" not in _namen(k)
    k = _kern(ortssuche=[MITTE, SUED], frage_route=(None, None))
    _lauf("RouteFrage", k, {"ziel": "Musterhausen"})
    _lauf_um("Auswahl", k, 9, {"nummer": "1"})
    assert "frage_route" in _namen(k)


def test_warnfrage_verfaellt_nach_10_minuten():
    r = {"ortssuche": [MITTE], "frage_route": (_verb(_t(12, 17), echtzeit=False), None), "starte_route": True}
    k = _kern(**r)
    _lauf("RouteFrage", k, {"ziel": "x"})
    a = _lauf_um("AMAZON.YesIntent", k, 11)
    assert "starte_route" not in _namen(k) and "keine Frage" in a["sprache"]
    k = _kern(**r)
    _lauf("RouteFrage", k, {"ziel": "x"})
    _lauf_um("AMAZON.YesIntent", k, 9)
    assert "starte_route" in _namen(k)


def test_verfall_ueber_utc_in_der_zeitumstellung():
    # 2027-03-28: 01:55 CET -> +10 Min. = 03:05 CEST; Wandzeit-Differenz wäre 70 Min., UTC-Differenz 10 -> noch gültig
    from datetime import timedelta
    k = _kern(ortssuche=[MITTE, SUED], frage_route=(None, None))
    t0 = datetime(2027, 3, 28, 1, 55, tzinfo=BERLIN)
    asyncio.run(befehle.verarbeite({"typ": "befehl", "id": "1", "anfrage_typ": "IntentRequest",
                                    "intent": "RouteFrage", "slots": {"ziel": "x"}}, k, t0))
    t1 = (t0.astimezone(UTC) + timedelta(minutes=10)).astimezone(BERLIN)
    asyncio.run(befehle.verarbeite({"typ": "befehl", "id": "2", "anfrage_typ": "IntentRequest",
                                    "intent": "Auswahl", "slots": {"nummer": "1"}}, k, t1))
    assert "frage_route" in _namen(k)


def test_hilfe_ohne_ortsnamen_und_fehlende_favoritennamen():
    k = _kern()
    assert "Musterhausen" not in _lauf("AMAZON.HelpIntent", k)["sprache"]
    assert "heißen" in _lauf("FavoritSpeichern", k)["sprache"]
    assert "Welchen Favoriten" in _lauf("FavoritStarten", k)["sprache"]
    assert k.aufrufe == []


# --- A4.4: Korrekturen (I3, I8, I9, F1, F2, M4, M5) ----------------------------------
def _echt(tmp_path, *itins, geocode=None, **kw):
    """Echter Kern mit FakeSitzung (statt FakeKern): ein Ziel, optional Verbindungen."""
    from test_kern import GEOCODE, PLAN, Aufbau, plan_antwort
    a = Aufbau(tmp_path, **kw)
    a.sitz.antworte(GEOCODE, **(geocode or dict(json=[{"type": "STOP", "name": "Musterhausen Nord", "id": "syn_stop_n",
                                                      "lat": 50.1, "lon": 10.1, "areas": []}])))
    if itins:
        a.sitz.antworte(PLAN, json=plan_antwort(*itins))
    return a


def _echt_lauf(intent, a, slots=None, jetzt=None):
    b = {"typ": "befehl", "id": "syn_1", "anfrage_typ": "IntentRequest", "intent": intent, "slots": slots or {}}
    return asyncio.run(befehle.verarbeite(b, a.kern, jetzt or datetime(2027, 3, 1, 11, 30, tzinfo=BERLIN)))


def test_ja_auf_warnfrage_startet_die_route_mit_plan_a(tmp_path):  # I3
    from test_kern import itin
    a = _echt(tmp_path, itin("12:17", echt=False))
    s = _echt_lauf("RouteFrage", a, {"ziel": "Musterhausen"})["sprache"]
    assert s.endswith("Soll ich dich warnen?")
    antwort = _echt_lauf("AMAZON.YesIntent", a)["sprache"]
    assert [f.art for f in a.kern.fahrten] == ["route"] and "warne" in antwort.lower()
    assert "nicht" not in antwort


def test_ja_ohne_route_im_kern_sagt_es(tmp_path):  # I3: Merker da, Route aber weg
    k = _kern(ortssuche=[MITTE], frage_route=(_verb(_t(12, 17), echtzeit=False), None), starte_route=False)
    _lauf("RouteFrage", k, {"ziel": "x"})
    a = _lauf("AMAZON.YesIntent", k)
    assert _namen(k)[-1] == "starte_route" and "warne_fuer" not in _namen(k) and "keine Route" in a["sprache"]


def test_alexa_nennt_veraltete_abfahrtsdaten(tmp_path, lade_fixture):  # I8a
    from test_kern import OB, hm
    a = _echt(tmp_path)
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    asyncio.run(a.kern.zeige_abfahrten(None, datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN)))
    a.sitz.antworte(OB, status=500)
    s = _echt_lauf("ZuegeZeigen", a, jetzt=datetime(2027, 3, 1, 7, 4, tzinfo=BERLIN))["sprache"]
    assert s == "Die Abfahrtsdaten sind von 07:00, gerade keine aktuelle Verbindung."


def test_alexa_ohne_cache_bei_toter_abfahrtsquelle_sagt_nicht_gerade_faehrt_nichts(tmp_path):  # I8a
    from test_kern import OB, hm
    a = _echt(tmp_path)
    a.sitz.antworte(OB, status=500)
    s = _echt_lauf("ZuegeZeigen", a)["sprache"]
    assert s == "Gerade keine aktuelle Verbindung zu den Abfahrtsdaten."  # Minor 1: ganzer Satz, nie „sind gerade keine“


def _abfahrten_dann_ausfall(tmp_path, lade_fixture):
    """07:00 OpenBoards gesund, danach Status 500 (I8a, R11)."""
    from test_kern import OB, hm
    a = _echt(tmp_path, itin_a("07:25"))
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    asyncio.run(a.kern.zeige_abfahrten(None, datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN)))
    a.sitz.antworte(OB, status=500)
    return a


def itin_a(ab):
    from test_kern import itin
    return itin(ab)


def test_alexa_nennt_ausfall_auch_bei_offener_route(tmp_path, lade_fixture):  # I8a (i), R11
    a = _abfahrten_dann_ausfall(tmp_path, lade_fixture)
    _echt_lauf("RouteFrage", a, {"ziel": "Musterhausen"}, datetime(2027, 3, 1, 7, 5, tzinfo=BERLIN))
    s = _echt_lauf("ZuegeZeigen", a, jetzt=datetime(2027, 3, 1, 7, 6, tzinfo=BERLIN))["sprache"]
    assert s == "Die Abfahrtsdaten sind von 07:00, gerade keine aktuelle Verbindung." and "pünktlich" not in s


def test_alexa_nennt_ausfall_auch_bei_laufender_warnung(tmp_path, lade_fixture):  # I8a (ii), R11
    a = _abfahrten_dann_ausfall(tmp_path, lade_fixture)
    t5, t6 = datetime(2027, 3, 1, 7, 5, tzinfo=BERLIN), datetime(2027, 3, 1, 7, 6, tzinfo=BERLIN)
    _echt_lauf("RouteFrage", a, {"ziel": "Musterhausen"}, t5)
    _echt_lauf("RouteStarten", a, jetzt=t5)
    asyncio.run(a.kern.takt(t5))  # meldet WARNUNG_START (20 Min. vor Abfahrt)
    assert a.kern.anzeige_daten(t6)["ansicht"] == "WARNUNG"  # Voraussetzung des Falls
    s = _echt_lauf("ZuegeZeigen", a, jetzt=t6)["sprache"]
    assert s == "Die Abfahrtsdaten sind von 07:00, gerade keine aktuelle Verbindung." and "pünktlich" not in s


def test_alexa_gesunde_quelle_bei_offener_route_nennt_abfahrten(tmp_path, lade_fixture):  # I8a (iii), R11
    from test_kern import OB, hm
    a = _echt(tmp_path, itin_a("07:25"))
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    _echt_lauf("RouteFrage", a, {"ziel": "Musterhausen"}, datetime(2027, 3, 1, 7, 5, tzinfo=BERLIN))
    s = _echt_lauf("ZuegeZeigen", a, jetzt=datetime(2027, 3, 1, 7, 6, tzinfo=BERLIN))["sprache"]
    assert "keine aktuelle Verbindung" not in s and "Abfahrten" in s


def _status(*quellen):
    return {"quellen": [{"name": n, "ok": ok, "letzter_erfolg": t} for n, ok, t in quellen]}


def test_veraltet_nur_wenn_keine_abfahrtsquelle_frisch():  # I8a, R11 (Startwert), mit FakeKern
    frisch = JETZT.astimezone(UTC).isoformat()
    alt = datetime(2027, 3, 1, 11, 0, tzinfo=BERLIN).astimezone(UTC).isoformat()
    for st, sagt_ausfall in [(_status(("openboards", True, frisch), ("transitous", False, alt)), False),
                             (_status(("openboards", False, alt), ("transitous", True, frisch)), False),
                             (_status(("openboards", True, alt), ("transitous", True, alt)), True),  # zu alt
                             (_status(("openboards", False, alt), ("transitous", False, None)), True)]:
        s = _lauf("ZuegeZeigen", _kern(status=st))["sprache"]
        assert ("keine aktuelle Verbindung" in s) is sagt_ausfall, st
    s = _lauf("ZuegeZeigen", _kern(status=_status(("openboards", False, alt), ("transitous", False, alt))))["sprache"]
    assert s == "Die Abfahrtsdaten sind von 11:00, gerade keine aktuelle Verbindung."  # Berlin-Zeit, nicht UTC


def test_alexa_nennt_tote_verbindungsabfrage_und_tageslimit(tmp_path):  # I8b
    from test_kern import PLAN
    a = _echt(tmp_path)
    a.sitz.antworte(PLAN, status=500)
    s = _echt_lauf("RouteFrage", a, {"ziel": "Musterhausen"})["sprache"]
    assert s == "Die Verbindungsabfrage geht gerade nicht."
    k = a.kern.kontingente["transitous"]
    while k.stand(JETZT) < k.stopp_bei - 1:  # die Ortssuche zählt die letzte Anfrage, der Plan scheitert am Limit
        k.zaehle(JETZT)
    s = _echt_lauf("RouteFrage", a, {"ziel": "Musterhausen"})["sprache"]
    assert s == "Tageslimit erreicht, Verbindungen erst ab Mitternacht."


def test_echt_keine_verbindung_bleibt_keine_verbindung(tmp_path):  # I8b: nur bei gesunder Quelle
    from test_kern import PLAN
    a = _echt(tmp_path)
    a.sitz.antworte(PLAN, json={"itineraries": [], "direct": []})
    assert _echt_lauf("RouteFrage", a, {"ziel": "Musterhausen"})["sprache"].startswith("Ich habe keine Verbindung")


def test_ortssuche_ausfall_wird_gesagt(tmp_path):  # I8c
    a = _echt(tmp_path, geocode=dict(status=500))
    assert _echt_lauf("RouteFrage", a, {"ziel": "Musterhausen"})["sprache"] == "Die Ortssuche geht gerade nicht."


def test_launch_ohne_sprache_oeffnet_das_mikrofon_nicht():  # F1
    assert _lauf(None, _kern(), typ="LaunchRequest")["ende"] is True


def test_pause_beenden_hebt_die_pause_auf():  # F2
    k = _kern()
    a = _lauf("PauseBeenden", k)
    assert k.aufrufe == [("pausiere", {"bis": None, "nur_am": None})] and a["sprache"] == "Die Pause ist aufgehoben."


def test_favorit_starten_mit_echtem_kern_nennt_losgehzeit(tmp_path):  # M4
    from test_kern import itin
    a = _echt(tmp_path, itin("12:17"))
    a.kern.einstellungen["favoriten"] = {"Arbeit": {"name": "Musterhausen Nord", "lat": 50.1, "lon": 10.1,
                                                     "stop_id": "syn_stop_n"}}
    s = _echt_lauf("FavoritStarten", a, {"name": "Arbeit"})["sprache"]
    assert s.startswith("Okay, Arbeit. ") and "Geh um 12:09 los, die S9 fährt in 47 Minuten, um 12:17" in s


def test_kein_beispielsatz_der_warnung_ohne_linie():  # M5
    w = next(i for i in _modell()["intents"] if i["name"] == "Warnung")
    assert all("{linie}" in s for s in w["samples"])


def _passt(satz, intent):
    import re
    m = _modell()
    werte = {t["name"]: [w["name"]["value"] for w in t["values"]] + [y for w in t["values"] for y in w["name"].get("synonyms", [])]
             for t in m["types"]}
    for i in m["intents"]:
        if i["name"] != intent:
            continue
        slots = {s["name"]: s["type"] for s in i.get("slots", [])}
        for muster in i["samples"]:
            rx = re.sub(r"\\\{(\w+)\\\}", lambda x: "(?:" + "|".join(map(re.escape, werte[slots[x.group(1)]])) + ")"
                        if slots[x.group(1)] in werte else r".+", re.escape(muster))
            if re.fullmatch(rx, re.sub(r"[,.?!]", "", satz), re.I):
                return True
    return False


# Alle Nutzersätze aus Design §8–§10 wörtlich, nur mit erfundenen Werten (Design: X -> Testdorf, erste Linie -> S9, Bus -> 999).
# §8 „nur <Linie>“, „nur Busse“, „nur Bus <Nummer>“ sind Bruchstücke hinter „zeig die Züge“: nur mit Trägersatz „zeig …“ geprüft,
# kein eigenes Muster aus dem Slot allein (Startwert A4.4).
DESIGN_SAETZE = [
    ("zeig nur S9", "ZuegeZeigen"), ("zeig nur Busse", "ZuegeZeigen"), ("zeig nur Bus 999", "ZuegeZeigen"),
    ("Wann muss ich los, um 13 Uhr in Testdorf zu sein?", "RouteFrage"),
    ("Wann fährt die nächste nach Testdorf?", "RouteFrage"),
    ("Wie komme ich von Testdorf nach Hause?", "RouteFrage"),
    ("speichere das als Arbeit", "FavoritSpeichern"),
    ("Route starten", "RouteStarten"),
    ("warne mich für die S9 um 7:27", "Warnung"),
    ("Urlaub bis Sonntag", "Pause"), ("morgen keine Fahrt", "Pause"),
    ("zeig nur S-Bahn", "ZuegeZeigen"), ("zeig nur S 9", "ZuegeZeigen"),  # D-52
    ("Ich muss um 13 Uhr bei Testdorf sein, wann muss ich los?", "RouteFrage"), ("Plan starten", "RouteStarten"),  # D-53
    ("Route bis Testdorf, Ankunft bis 14 Uhr", "RouteFrage"),  # D-129
    ("Einstellungs-Passwort zurücksetzen", "PasswortZuruecksetzen"),  # §9
]
EIGENE_SAETZE = [
    ("wie komme ich von Testdorf nach zuhause", "RouteFrage"),
    ("Verbindung von Testdorf nach zuhause", "RouteFrage"),
    ("ich bin in Testdorf wie komme ich nach zuhause", "RouteFrage"),
    ("wie komme ich nach Testdorf", "RouteFrage"),
    ("ich muss morgen um 13 Uhr bei Testdorf sein", "RouteFrage"), ("Route bis Testdorf", "RouteFrage"),
    ("wann fährt der nächste Bus", "ZuegeZeigen"), ("wann fährt der nächste Zug", "ZuegeZeigen"),
    ("wann fährt die nächste S-Bahn", "ZuegeZeigen"), ("zeig die S9", "ZuegeZeigen"),
    ("warne mich vor dem Bus 999 um 7:27", "Warnung"), ("starte den Plan", "RouteStarten"),
    ("wie komme ich von zuhause nach Testdorf", "RouteFrage"),
    ("Montag keine Fahrt", "Pause"), ("Montag fahre ich nicht", "Pause"),
    ("Urlaub bis Freitag", "Pause"), ("Pause beenden", "PauseBeenden"),
    ("Urlaub ist vorbei", "PauseBeenden"), ("keine Pause mehr", "PauseBeenden"),
]


@pytest.mark.parametrize("satz,intent", DESIGN_SAETZE + EIGENE_SAETZE)
def test_design_beispielsaetze_haben_ein_muster(satz, intent):  # I9
    assert _passt(satz, intent), satz



def test_unbekannter_filter_steht_nicht_in_der_antwort(tmp_path, lade_fixture):
    from test_kern import OB, hm
    a = _echt(tmp_path)
    a.sitz.antworte(OB, json=lade_fixture("openboards/syn_normal.json"))
    s = _echt_lauf("ZuegeZeigen", a, {"filter": "Regionalzug"}, hm(7, 0))["sprache"]
    assert s.startswith("Die nächsten Abfahrten: ") and "999" in s
    assert _echt_lauf("ZuegeZeigen", a, {"filter": "nur Busse"}, hm(7, 0))["sprache"].startswith("Nur Busse: ")


def test_naechster_bus_zeigt_nur_busse_und_die_zuege_alles():
    z = next(i for i in _modell()["intents"] if i["name"] == "ZuegeZeigen")
    # ein Mustersatz ohne Platzhalter zeigt alle Linien: „der nächste Bus“ darf keiner sein, „die Züge“ muss einer sein
    assert {"zeig die Züge", "zeig mir die Züge", "zeig alle Züge", "zeig die Abfahrten"} <= set(z["samples"])
    assert not [s for s in z["samples"] if "nächste" in s and "{filter}" not in s]
    f = {v["name"]["value"]: v["name"].get("synonyms", []) for t in _modell()["types"] if t["name"] == "FILTER_TEXT"
         for v in t["values"]}
    assert "Bus" in f["nur Busse"] and "Zug" in f["nur Züge"] and "S-Bahn" in f["nur S-Bahn"]
    assert not {"Züge", "die Züge"} & {s for syn in f.values() for s in syn}


def test_werte_je_slot_typ_sind_eindeutig():
    for t in _modell()["types"]:
        w = [x.lower() for v in t["values"] for x in [v["name"]["value"], *v["name"].get("synonyms", [])]]
        assert len(w) == len(set(w)), t["name"]


def test_zurueck_dreht_die_richtung_nicht_um():  # I9
    t = {t["name"]: t for t in _modell()["types"]}["RICHTUNG"]
    nach = next(v for v in t["values"] if v["name"]["value"] == befehle.NACH_HAUSE)["name"]["synonyms"]
    assert "zurück" not in nach


def test_nein_loescht_die_warnfrage():  # Minor 2
    k = _kern(ortssuche=[MITTE], frage_route=(_verb(_t(12, 17), echtzeit=False), None), starte_route=True)
    _lauf("RouteFrage", k, {"ziel": "x"})
    _lauf("AMAZON.NoIntent", k)
    a = _lauf("AMAZON.YesIntent", k)
    assert "starte_route" not in _namen(k) and "keine Frage" in a["sprache"]


def test_ortssuche_tageslimit_wird_gesagt():  # Minor 5a
    from wandanzeige.modelle import KontingentErschoepft
    a = _lauf("RouteFrage", _kern(ortssuche=KontingentErschoepft()), {"ziel": "x"})
    assert a["sprache"] == "Tageslimit erreicht, Verbindungen erst ab Mitternacht."
