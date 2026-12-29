"""Nächte und Tage mit Störungen (tests/mp/tag.py): erst stimmt der Ablauf, dann ist er in MicroPython Schritt für Schritt gleich."""
import json

import pytest

import tag


@pytest.fixture(scope="module")
def ablauf():
    return json.loads(json.dumps(tag.spur(0, len(tag.zeiten()))))


def test_ablauf_enthaelt_was_er_pruefen_soll(ablauf):
    """Sonst wären zwei leere Tage „gleich“. Zeiten in Berlin; Fußweg 5 Min., Vorlauf 20 Min."""
    ansichten, alt = [], None
    for zeit, ansicht, _ in ablauf:
        if ansicht != alt:
            ansichten.append((zeit[5:16], ansicht))
            alt = ansicht
    assert ansichten == [
        ("03-28T00:45", "DASHBOARD"), ("03-28T00:50", "ABFAHRTEN"), ("03-28T00:52", "ROUTE"), ("03-28T01:00", "SCHLAF"),
        ("03-28T03:07", "WARNUNG"), ("03-28T03:33", "SCHLAF"),  # 02:27 gibt es in dieser Nacht nicht
        ("03-28T06:30", "DASHBOARD"), ("03-28T07:07", "WARNUNG"), ("03-28T07:31", "DASHBOARD"), ("03-28T08:20", "ABFAHRTEN"),
        ("03-28T08:45", "DASHBOARD"), ("03-28T09:27", "WARNUNG"), ("03-28T10:10", "ABFAHRTEN"), ("03-28T10:20", "DASHBOARD"),
        ("03-28T11:10", "ABFAHRTEN"), ("03-28T11:35", "DASHBOARD"),
        ("03-29T06:55", "SCHLAF"),  # Ostermontag: keine Fahrt, keine Warnung um 07:07
        ("03-30T07:07", "WARNUNG"), ("03-30T07:27", "SCHLAF"),  # Pause um 06:52, wieder beendet um 06:56
        ("03-31T07:07", "WARNUNG"), ("03-31T07:15", "UHR_WIRD_GESTELLT"), ("03-31T07:17", "WARNUNG"), ("03-31T07:27", "SCHLAF"),
        ("10-31T02:07", "WARNUNG"), ("10-31T02:27", "SCHLAF")]
    handy = [(zeit[5:16], a[1], a[2]) for zeit, _, neu in ablauf for a in neu.get("ausgaenge", []) if a[0] == "handy"]
    anfang = lambda t: [text for zeit, _, text in handy if zeit == t]
    assert [(z, t) for z, t, _ in handy if t not in ("Wandanzeige", "Hinweis")] == [
        ("03-28T03:07", "Zeit zum Losgehen"), ("03-28T03:12", "Änderung"), ("03-28T07:07", "Zeit zum Losgehen"),
        ("03-28T07:12", "Keine Verbindung"), ("03-28T07:20", "Verbindung klappt wieder"), ("03-28T07:22", "Änderung"),
        ("03-28T07:36", "Plan B"), ("03-28T09:27", "Plan B"), ("03-28T09:34", "Plan B"), ("03-28T11:25", "Keine Verbindung"),
        ("03-30T07:07", "Zeit zum Losgehen"), ("03-31T07:07", "Zeit zum Losgehen"),  # nach dem Neustart keine zweite
        ("10-31T02:07", "Zeit zum Losgehen")]  # und keine in der zweiten Stunde ab 02:00
    assert anfang("03-28T03:07") == ["Ohne aktuelle Daten: Geh um 03:22 los (letzter Stand)."]
    assert anfang("03-28T07:12") == ["Der Anschluss in Musterhausen Umstieg ist weg. Alternative selbst prüfen."]
    assert anfang("03-28T07:36") == ["Der Bus 999 um 07:52 fällt aus. Plan B: In Musterhausen Umstieg nimm den Bus 999 "
                                     "um 08:12 nach Umsteigeziel."]
    assert anfang("10-31T02:07") == ["Geh um 02:22 los, die S9 fährt um 02:27 (ohne Prognose, es gilt die Fahrplanzeit)."]
    assert [(z, t[:t.index(" ")]) for z, titel, t in handy if titel == "Wandanzeige"] == [
        ("03-28T09:06", "Pixoo-Anzeige"), ("03-28T10:46", "Verbindungen"), ("03-28T10:51", "Aufgaben"),
        ("03-28T11:01", "Kalender"), ("03-31T07:20", "Transitous:")]
    assert [z for z, titel, _ in handy if titel == "Hinweis"] == ["03-28T09:27"]  # Voice Monkey fast aufgebraucht
    lampen = [zeit[5:16] for zeit, _, neu in ablauf for a in neu.get("ausgaenge", []) if a == ["voice_monkey", "demo-lampen"]]
    assert lampen == ["03-28T03:07", "03-28T07:07", "03-28T07:12", "03-28T07:20", "10-31T02:07"]


def test_tag_in_micropython(mpy, ablauf):
    ist = mpy("tag", "spur", 0, len(ablauf), frist=900)  # über zehn Stunden Uhrzeit: dauert Minuten
    assert len(ist) == len(ablauf) == 819
    for a, b in zip(ist, ablauf):
        assert a == b, b[0]
