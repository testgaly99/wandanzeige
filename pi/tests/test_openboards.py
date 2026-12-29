import asyncio
import dataclasses
from datetime import datetime

import pytest

from wandanzeige.modelle import BERLIN, Status, status_text
from wandanzeige.quellen import QuelleFehler
from wandanzeige.quellen import openboards
from wandanzeige.quellen.openboards import filtere, hole_abfahrten, parse_abfahrten

ZUGANG = {"db_client_id": "test-id-123", "db_api_key": "test-key-456"}
JETZT = datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN)


def fx(name, lade_fixture):
    return parse_abfahrten(lade_fixture(f"openboards/{name}.json"))


def test_preview_puenktlich_und_verspaetet(lade_fixture):
    a = fx("syn_normal", lade_fixture)
    s9 = [x for x in a if x.linie == "S9"]
    assert [x.status for x in s9] == [Status.PUENKTLICH, Status.VERSPAETET]
    assert status_text(s9[1].status, s9[1].soll, s9[1].ist) == "+5"
    assert s9[0].gleis == "2" and s9[0].art == "zug" and s9[0].fahrt_id == "syn-1"


def test_schedule_ist_keine_prognose(lade_fixture):
    (a,) = fx("syn_ohne_preview", lade_fixture)
    assert a.status is Status.KEINE_PROGNOSE and a.ist is None


def test_cancelled_ist_ausfall(lade_fixture):
    (a,) = fx("syn_ausfall", lade_fixture)
    assert a.status is Status.AUSFALL


def test_leer_bleibt_leer(lade_fixture):
    assert fx("syn_leer", lade_fixture) == []


def test_ueber_mitternacht_und_zeitumstellung(lade_fixture):
    a, b, c = fx("syn_ueber_mitternacht", lade_fixture)
    assert status_text(a.status, a.soll, a.ist) == "+15"
    # 01:55+01:00 -> 03:05+02:00 sind 10 Min., nicht 70 (Nacht 2027-03-28)
    assert status_text(b.status, b.soll, b.ist) == "+10"
    # 02:55+02:00 -> 02:05+01:00 sind 10 Min. später (Nacht 2027-10-31), in Wandzeit wirkte es 50 Min. zu früh
    assert c.status is Status.VERSPAETET and status_text(c.status, c.soll, c.ist) == "+10"


def test_bus_art(lade_fixture):
    a, b, c = fx("syn_bus", lade_fixture)
    assert c.status is Status.VERSPAETET and c.art == "zug"  # timeType REAL zählt als Echtzeit
    assert a.art == "bus" and a.gleis is None and a.status is Status.VERSPAETET
    assert b.status is Status.KEINE_PROGNOSE


def test_kaputte_eintraege_ergeben_quellefehler():
    with pytest.raises(QuelleFehler):  # nur Unbrauchbares: nicht als "keine Abfahrten" ausgeben
        parse_abfahrten({"departures": [{"unsinn": 1}]})
    with pytest.raises(QuelleFehler):
        parse_abfahrten({"anders": []})


def _hole(sitzung):
    return asyncio.run(hole_abfahrten(sitzung, ZUGANG, "000000", JETZT))


def test_hole_ok_und_kopfzeilen(fake_sitzung, lade_fixture):
    fake_sitzung.antworte(openboards.URL, json=lade_fixture("openboards/syn_normal.json"))
    assert len(_hole(fake_sitzung)) == 3
    (aufruf,) = fake_sitzung.aufrufe
    assert aufruf["methode"] == "POST" and aufruf["url"].endswith("/departures")
    k = aufruf["kopfzeilen"]
    assert k["DB-Client-ID"] == "test-id-123" and k["DB-Api-Key"] == "test-key-456"
    assert set(k) <= {"DB-Client-ID", "DB-Api-Key", "Accept", "Content-Type", "User-Agent"}
    assert "@" not in str(k)
    b = aufruf["body"]
    assert b["stopPlaceOrStation"] == {"evaNumbers": ["000000"]}
    assert b["timeWindow"] == {"timeStart": "2027-03-01T06:00:00+00:00", "timeEnd": "2027-03-01T08:00:00+00:00"}


@pytest.mark.parametrize("status", [500, 429, 403])
def test_http_fehler(fake_sitzung, status):
    fake_sitzung.antworte(openboards.URL, status=status, json={})
    with pytest.raises(QuelleFehler):
        _hole(fake_sitzung)


def test_zeitueberschreitung(fake_sitzung):
    fake_sitzung.antworte(openboards.URL, fehler=asyncio.TimeoutError())
    with pytest.raises(QuelleFehler):
        _hole(fake_sitzung)


def test_kaputtes_json(fake_sitzung):
    fake_sitzung.antworte(openboards.URL, daten=b"{kaputt")
    with pytest.raises(QuelleFehler):
        _hole(fake_sitzung)


def test_filter(lade_fixture):
    a = fx("syn_normal", lade_fixture)
    assert {x.art for x in filtere(a, [], "bus")} == {"bus"}
    assert {x.linie for x in filtere(a, [], "999")} == {"999"}
    assert {x.art for x in filtere(a, [], "zug")} == {"zug"}
    regio = [dataclasses.replace(x, linie="RE 1") for x in a if x.art == "zug"][:1]
    assert {x.linie for x in filtere(a + regio, [], "sbahn")} == {"S9"}  # ein Regionalzug ist keine S-Bahn (D-52)
    assert filtere(a + regio, ["999"], "sbahn") == []  # nur gewählte Linien, wie bei „zug“
    assert [x.linie for x in filtere(a + regio, [], "RE1")] == ["RE 1"]
    assert len(filtere(a, [], None)) == 3
    assert {x.linie for x in filtere(a, ["S9"], None)} == {"S9"}  # nur gewählte Linien
    assert [x.soll for x in filtere(a, [], None)] == sorted(x.soll for x in a)


def test_accept_und_user_agent_wie_spezifikation(fake_sitzung, lade_fixture):
    fake_sitzung.antworte(openboards.URL, json=lade_fixture("openboards/syn_normal.json"))
    _hole(fake_sitzung)
    k = fake_sitzung.aufrufe[0]["kopfzeilen"]
    assert k["Accept"] == "application/vnd.de.db.ris+json"
    assert k["User-Agent"].startswith("wandanzeige/") and "@" not in k["User-Agent"]


def test_linie_fehlt_nimmt_fahrtbezeichnung(lade_fixture):
    antwort = lade_fixture("openboards/syn_normal.json")
    del antwort["departures"][0]["transport"]["line"]
    assert parse_abfahrten(antwort)[0].linie == "S9"  # journeyDescription


def test_kaputter_eintrag_wird_uebersprungen_und_geloggt(lade_fixture, caplog):
    antwort = lade_fixture("openboards/syn_normal.json")
    antwort["departures"].insert(1, {"unsinn": 1})
    with caplog.at_level("WARNING"):
        a = parse_abfahrten(antwort)
    assert [x.fahrt_id for x in a] == ["syn-1", "syn-2", "syn-3"]
    assert "unbrauchbarer Eintrag" in caplog.text


def test_anfrage_ist_genau_das_was_hole_abfahrten_sendet(fake_sitzung, lade_fixture):
    kopf, body = openboards.anfrage(ZUGANG, "000000", JETZT)
    assert kopf == {"DB-Client-ID": "test-id-123", "DB-Api-Key": "test-key-456",
                    "Accept": "application/vnd.de.db.ris+json", "User-Agent": f"wandanzeige/{openboards.VERSION}"}
    assert body == {"stopPlaceOrStation": {"evaNumbers": ["000000"]},
                    "timeWindow": {"timeStart": "2027-03-01T06:00:00+00:00", "timeEnd": "2027-03-01T08:00:00+00:00"},
                    "maxEntriesPerTransportType": 50}
    fake_sitzung.antworte(openboards.URL, json=lade_fixture("openboards/syn_normal.json"))
    _hole(fake_sitzung)
    (aufruf,) = fake_sitzung.aufrufe
    assert aufruf["body"] == body and all(aufruf["kopfzeilen"][k] == v for k, v in kopf.items())
