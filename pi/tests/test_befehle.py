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


def _namen(kern):
    return [n for n, _ in kern.aufrufe]


def test_antwort_hat_v4_form():
    a = _lauf("AMAZON.HelpIntent", _kern())
    assert set(a) == {"typ", "id", "sprache", "ende"} and a["typ"] == "antwort" and a["id"] == "syn_1"
    assert isinstance(a["ende"], bool) and a["sprache"]


def test_route_ein_treffer_nennt_satz_und_ort():
    k = _kern(ortssuche=[MITTE], frage_route=(_verb(_t(12, 17)), _verb(_t(12, 37))))
    a = _lauf("RouteFrage", k, {"ziel": "Musterhausen"})
    assert a["sprache"] == "Nach Musterhausen Mitte: Geh um 12:09 los, die S9 fährt um 12:17. Plan B: Geh um 12:29 los."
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
    assert k.aufrufe[-1][1]["zeit"] == datetime(2027, 3, 1, 13, 0, tzinfo=BERLIN)
    _lauf("RouteFrage", k, {"ziel": "x", "zeit": "09:00"})  # schon vorbei: morgen
    assert k.aufrufe[-1][1]["zeit"] == datetime(2027, 3, 2, 9, 0, tzinfo=BERLIN)


def test_route_ohne_prognose_fragt_und_ja_warnt():
    k = _kern(ortssuche=[MITTE], frage_route=(_verb(_t(12, 17), echtzeit=False), None), warne_fuer=True)
    a = _lauf("RouteFrage", k, {"ziel": "Musterhausen"})
    assert a["sprache"].endswith("Noch keine Prognose. Soll ich dich warnen?")
    a = _lauf("AMAZON.YesIntent", k)
    assert k.aufrufe[-1] == ("warne_fuer", {"linie": "S9", "zeit": time(12, 17), "jetzt": JETZT})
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
    k = _kern(zeige_abfahrten=[abf])
    a = _lauf("ZuegeZeigen", k, {"filter": "nur Bus 999"})
    assert k.aufrufe[0] == ("zeige_abfahrten", {"filter": "nur Bus 999", "jetzt": JETZT})
    assert a["sprache"].startswith("Nur Bus 999: ") and "999 nach Testdorf um 12:20" in a["sprache"]
    assert "speichere_einstellungen" not in _namen(k)
    _lauf("ZuegeZeigen", k)  # ohne Filter: kein Rest vom letzten Mal
    assert k.aufrufe[-1][1]["filter"] is None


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
    assert a["sprache"] == "" and a["ende"] is False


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
                "AMAZON.StopIntent", "AMAZON.CancelIntent", "AMAZON.FallbackIntent"}
    assert erwartet <= namen
    assert namen - set(befehle.ZWEIGE) == set(), "Intent ohne Zweig in befehle.py"
    typen = {t["name"] for t in m["types"]}
    slots = {s["name"]: s["type"] for i in m["intents"] for s in i.get("slots", [])}
    assert {"filter", "ziel", "zeit", "datum", "richtung", "zeitbezug", "linie", "bis", "nur_am", "nummer"} <= set(slots)
    for t in slots.values():
        assert t.startswith("AMAZON.") or t in typen, t
    # zwei Fassungen des Ziels (N3): eigener Typ und SearchQuery
    ziele = {s["type"] for i in m["intents"] for s in i.get("slots", []) if s["name"] == "ziel"}
    assert "AMAZON.SearchQuery" in ziele and len(ziele) == 2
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
                assert namen == ["ziel"] and "{ziel}" in satz, satz  # SearchQuery allein im Satz
    sein = [s for i in m["intents"] if i["name"] == "RouteFrage" for s in i["samples"] if "in {ziel} {zeitbezug}" in s]
    assert sein and all("um {zeit}" in s for s in sein)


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
    assert k.aufrufe[-1][1]["ankunft"] is True
    _lauf("RouteFrage", k, {"ziel": "x", "zeit": "13:00"})
    assert k.aufrufe[-1][1]["ankunft"] is False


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
    r = {"ortssuche": [MITTE], "frage_route": (_verb(_t(12, 17), echtzeit=False), None), "warne_fuer": True}
    k = _kern(**r)
    _lauf("RouteFrage", k, {"ziel": "x"})
    a = _lauf_um("AMAZON.YesIntent", k, 11)
    assert "warne_fuer" not in _namen(k) and "keine Frage" in a["sprache"]
    k = _kern(**r)
    _lauf("RouteFrage", k, {"ziel": "x"})
    _lauf_um("AMAZON.YesIntent", k, 9)
    assert "warne_fuer" in _namen(k)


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
