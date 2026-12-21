import asyncio
from datetime import date

import pytest
from conftest import FakeSitzung

from wandanzeige.quellen import QuelleFehler
from wandanzeige.quellen.todoist import Aufgabe, hole_aufgaben, sortiere

PROJEKTE = "https://api.todoist.com/api/v1/projects"
AUFGABEN = "https://api.todoist.com/api/v1/tasks"
TOKEN = "test-token-123"


class SeitenSitzung(FakeSitzung):
    """Zweite Seite wird über den Cursor gewählt: Regel auf url + '?c=<cursor>'."""

    def get(self, url, headers=None, params=None, **k):
        c = (params or {}).get("cursor")
        return super().get(url if c is None else f"{url}?c={c}", headers=headers, params=params, **k)


def run(c):
    return asyncio.run(c)


def sitzung(lade_fixture):
    s = SeitenSitzung()
    s.antworte(PROJEKTE, json=lade_fixture("todoist/syn_projekte_s1.json"))
    s.antworte(PROJEKTE + "?c=syn-cursor-p", json=lade_fixture("todoist/syn_projekte_s2.json"))
    s.antworte(AUFGABEN, json=lade_fixture("todoist/syn_aufgaben_s1.json"))
    s.antworte(AUFGABEN + "?c=syn-cursor-t", json=lade_fixture("todoist/syn_aufgaben_s2.json"))
    return s


def test_aufgaben_ueber_zwei_seiten_projekt_gross_klein_egal(lade_fixture):
    s = sitzung(lade_fixture)
    a = run(hole_aufgaben(s, TOKEN, "wand-AUFGABEN"))
    assert [(x.titel, x.faellig) for x in a] == [
        ("Spaeter", date(2027, 3, 10)), ("Ohne Datum", None),
        ("Heute mit Uhrzeit", date(2027, 3, 5)), ("Ueberfaellig", date(2027, 3, 1))]  # "Erledigt" (checked) fehlt
    assert all(isinstance(x, Aufgabe) for x in a)
    t = [c for c in s.aufrufe if c["url"].startswith(AUFGABEN)]
    assert t[0]["params"]["project_id"] == "syn-p3" and t[0]["params"]["limit"] == 200
    assert t[1]["params"]["cursor"] == "syn-cursor-t"


def test_token_nur_in_authorization_kopfzeile(lade_fixture):
    s = sitzung(lade_fixture)
    run(hole_aufgaben(s, TOKEN, "Wand-Aufgaben"))
    for c in s.aufrufe:
        assert c["kopfzeilen"]["Authorization"] == f"Bearer {TOKEN}"
        assert TOKEN not in c["url"] and TOKEN not in str(c["params"])
        assert all("\n" not in str(v) and "\r" not in str(v) for v in c["kopfzeilen"].values())


def test_unbekanntes_projekt(lade_fixture):
    with pytest.raises(QuelleFehler) as e:
        run(hole_aufgaben(sitzung(lade_fixture), TOKEN, "Gibt es nicht"))
    assert TOKEN not in str(e.value)


@pytest.mark.parametrize("token", ["", "abc\r\nX-Evil: 1", "a\nb"])
def test_unbrauchbarer_token_ohne_anfrage(lade_fixture, token):
    s = sitzung(lade_fixture)
    with pytest.raises(QuelleFehler):
        run(hole_aufgaben(s, token, "Wand-Aufgaben"))
    assert s.aufrufe == []


@pytest.mark.parametrize("fehler", [dict(status=401), dict(status=429), dict(status=500),
                                    dict(fehler=asyncio.TimeoutError()),
                                    dict(daten=b"kein json"), dict(json={"results": "x"}),
                                    dict(json=[1, 2]), dict(json={"results": [{"id": "p"}], "next_cursor": None})])
def test_fehler_bei_projekten_ergeben_quellenfehler(fake_sitzung, fehler):
    fake_sitzung.antworte(PROJEKTE, **fehler)
    with pytest.raises(QuelleFehler) as e:
        run(hole_aufgaben(fake_sitzung, TOKEN, "X"))
    assert TOKEN not in str(e.value)


@pytest.mark.parametrize("fehler", [dict(status=403), dict(status=503), dict(fehler=asyncio.TimeoutError()),
                                    dict(json={"results": [{"id": "t", "content": 5, "due": None}], "next_cursor": None}),
                                    dict(json={"results": [{"id": "t", "content": "x", "due": {"date": "kaputt"}}],
                                               "next_cursor": None})])
def test_fehler_bei_aufgaben_ergeben_quellenfehler(fake_sitzung, fehler):
    fake_sitzung.antworte(PROJEKTE, json={"results": [{"id": "p", "name": "X"}], "next_cursor": None})
    fake_sitzung.antworte(AUFGABEN, **fehler)
    with pytest.raises(QuelleFehler):
        run(hole_aufgaben(fake_sitzung, TOKEN, "X"))


def test_endlose_seiten_brechen_ab(fake_sitzung):
    fake_sitzung.antworte(PROJEKTE, json={"results": [], "next_cursor": "immer"})
    with pytest.raises(QuelleFehler):
        run(hole_aufgaben(fake_sitzung, TOKEN, "X"))


def test_sortiere_reihenfolge():
    heute = date(2027, 3, 5)
    a = [Aufgabe("ohne", None), Aufgabe("später2", date(2027, 3, 20)), Aufgabe("heute", heute),
         Aufgabe("alt", date(2027, 2, 1)), Aufgabe("später1", date(2027, 3, 6)),
         Aufgabe("gestern", date(2027, 3, 4)), Aufgabe("ohne2", None)]
    assert [x.titel for x in sortiere(a, heute)] == [
        "alt", "gestern", "heute", "später1", "später2", "ohne", "ohne2"]


def test_sortiere_laesst_eingabe_unveraendert():
    a = [Aufgabe("b", None), Aufgabe("a", date(2027, 1, 1))]
    sortiere(a, date(2027, 3, 5))
    assert [x.titel for x in a] == ["b", "a"]


@pytest.mark.parametrize("roh,erwartet", [
    ("2027-03-01", date(2027, 3, 1)),
    ("2027-03-01T23:30:00", date(2027, 3, 1)),  # schwebend: gilt als Berlin, Datum bleibt
    ("2027-03-01T23:30:00Z", date(2027, 3, 2)),  # UTC 23:30 = Berlin 0:30 am 2. März
    ("2027-03-01T23:30:00+01:00", date(2027, 3, 1)),
    ("2027-03-01T23:30:00-05:00", date(2027, 3, 2)),
    ("2027-10-30T22:30:00Z", date(2027, 10, 31)),  # Sommerzeit: +2
])
def test_faellig_zeitformen(fake_sitzung, roh, erwartet):
    fake_sitzung.antworte(PROJEKTE, json={"results": [{"id": "p", "name": "X"}], "next_cursor": None})
    fake_sitzung.antworte(AUFGABEN, json={"results": [{"id": "t", "content": "a", "due": {"date": roh}}],
                                          "next_cursor": None})
    assert run(hole_aufgaben(fake_sitzung, TOKEN, "X"))[0].faellig == erwartet
