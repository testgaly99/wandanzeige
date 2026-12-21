import asyncio
from datetime import datetime, timedelta

import pytest

from wandanzeige.kontingente import Kontingent, standard_kontingente
from wandanzeige.modelle import (BERLIN, UTC, KontingentErschoepft, Ort, Status, Verbindung,
                                 Abschnitt, losgehzeit)
from wandanzeige.quellen import QuelleFehler
from wandanzeige.quellen import transitous as t

REPO = "https://example.invalid/musterrepo"
JETZT = datetime(2027, 3, 1, 12, 0, tzinfo=BERLIN)
VON = Ort("Musterhausen Start", 50.0, 10.0, "")
NACH = Ort("Musterhausen Nord", 50.1, 10.1, "syn_stop_n")
BASIS = "https://api.transitous.org/api/"


def b(*a):
    return datetime(*a, tzinfo=BERLIN)


def lauf(coro):
    return asyncio.run(coro)


def kont():
    return standard_kontingente()["transitous"]


def plan_sitzung(fake_sitzung, lade_fixture):
    fake_sitzung.antworte(BASIS + "v6/plan", json=lade_fixture("transitous/syn_plan.json"))
    return fake_sitzung


# --- user_agent ------------------------------------------------------------
def test_user_agent_enthaelt_repo_url_und_version():
    ua = t.user_agent("0.1.0", REPO)
    assert REPO in ua and "wandanzeige/0.1.0" in ua


@pytest.mark.parametrize("leer", ["", "   ", None])
def test_user_agent_ohne_repo_url_wirft(leer):
    with pytest.raises(ValueError):
        t.user_agent("0.1.0", leer)


# --- parse_plan ------------------------------------------------------------
def test_parse_plan_echtzeit_und_ohne_echtzeit(lade_fixture):
    vs = t.parse_plan(lade_fixture("transitous/syn_plan.json"))
    assert len(vs) == 3  # "direct" (nur Fußweg) wird nicht übernommen
    fuss, s9, bus = vs[0].abschnitte
    assert (fuss.art, fuss.linie, fuss.echtzeit) == ("fuss", None, False)
    assert (s9.art, s9.linie, s9.echtzeit, s9.fahrt_id) == ("zug", "S9", True, "syn_trip_1")
    assert (s9.von, s9.nach) == ("Musterhausen Mitte", "Musterhausen Umstieg")
    assert s9.ab_soll == b(2027, 3, 1, 12, 17) and s9.ab_ist == b(2027, 3, 1, 12, 19)
    assert s9.an_soll == b(2027, 3, 1, 12, 40) and s9.an_ist == b(2027, 3, 1, 12, 42)
    # Abschnitt ohne Echtzeit: echtzeit=False und KEINE Ist-Zeit (nie "pünktlich")
    assert (bus.art, bus.linie, bus.echtzeit, bus.ab_ist, bus.an_ist) == ("bus", "999", False, None, None)
    assert bus.ab_soll == b(2027, 3, 1, 12, 47)


def test_parse_plan_zeiten_sind_berlin_zeiten(lade_fixture):
    s9 = t.parse_plan(lade_fixture("transitous/syn_plan.json"))[0].abschnitte[1]
    assert s9.ab_ist.tzinfo is BERLIN  # Eingabe war "Z", Ergebnis Berlin
    assert s9.ab_ist.utcoffset() == timedelta(hours=1)


def test_parse_plan_ausfall(lade_fixture):
    vs = t.parse_plan(lade_fixture("transitous/syn_plan.json"))
    assert vs[1].abschnitte[1].ausfall is True
    assert vs[0].abschnitte[1].ausfall is False and vs[2].abschnitte[0].ausfall is False


def test_parse_plan_leere_liste_ist_keine_verbindung(lade_fixture):
    d = lade_fixture("transitous/syn_plan.json")
    d["itineraries"] = []
    assert t.parse_plan(d) == []


def test_parse_plan_echtzeit_flag_ohne_zeitstempel_grund_ist_keine_ist_zeit(lade_fixture):
    # Leg.realTime gilt für Abfahrt ODER Ankunft; ein Ist für die Abfahrt gibt es nur, wenn
    # departureTimestampReason echt ist (nicht NO_RT_DATA / INCONSISTENT_RT).
    d = lade_fixture("transitous/syn_plan.json")
    leg = d["itineraries"][0]["legs"][1]
    leg["from"]["departureTimestampReason"] = "INCONSISTENT_RT"
    s9 = t.parse_plan(d)[0].abschnitte[1]
    assert s9.ab_ist is None and s9.an_ist == b(2027, 3, 1, 12, 42)


@pytest.mark.parametrize("kaputt", [{}, [], None, "x", {"itineraries": "x"}, {"itineraries": [{"legs": [{}]}]},
                                    {"itineraries": [{"legs": [{"mode": "BUS", "startTime": "kein-datum"}]}]}])
def test_parse_plan_unsinn_ist_quellefehler(kaputt):
    with pytest.raises(QuelleFehler):
        t.parse_plan(kaputt)


# --- plane -----------------------------------------------------------------
def test_plane_ergebnis_und_anfrage(fake_sitzung, lade_fixture):
    s = plan_sitzung(fake_sitzung, lade_fixture)
    k = kont()
    vs = lauf(t.plane(s, VON, NACH, b(2027, 3, 1, 13, 10), True, k, REPO, JETZT))
    assert len(vs) == 3
    (a,) = s.aufrufe
    assert a["url"].startswith(BASIS + "v6/plan?")
    p = a["params"]
    assert p["fromPlace"] == "50.0,10.0" and p["toPlace"] == "syn_stop_n"  # Koordinaten bzw. Haltestellen-ID
    assert p["arriveBy"] == "true"
    assert p["time"] == "2027-03-01T12:10:00Z"  # immer UTC
    assert "refresh-itinerary" not in a["url"]
    assert k.stand(JETZT) == 1  # /plan zählt


def test_plane_sendet_user_agent_mit_repo_url(fake_sitzung, lade_fixture):
    s = plan_sitzung(fake_sitzung, lade_fixture)
    lauf(t.plane(s, VON, NACH, b(2027, 3, 1, 12, 0), False, kont(), REPO, JETZT))
    ua = s.aufrufe[0]["kopfzeilen"]["User-Agent"]
    assert REPO in ua and ua.startswith("wandanzeige/")
    assert s.aufrufe[0]["params"]["arriveBy"] == "false"


@pytest.mark.parametrize("repo", ["", "  "])
def test_plane_ohne_repo_url_kein_aufruf(fake_sitzung, lade_fixture, repo):
    s = plan_sitzung(fake_sitzung, lade_fixture)
    k = kont()
    with pytest.raises(ValueError):
        lauf(t.plane(s, VON, NACH, JETZT, False, k, repo, JETZT))
    assert s.aufrufe == [] and k.stand(JETZT) == 0


def test_plane_kontingent_erschoepft_kein_http_aufruf(fake_sitzung, lade_fixture):
    s = plan_sitzung(fake_sitzung, lade_fixture)
    k = Kontingent("transitous", 720, 650, "tag")
    k._periode, k._anzahl = "2027-03-01", 650
    with pytest.raises(KontingentErschoepft):
        lauf(t.plane(s, VON, NACH, JETZT, False, k, REPO, JETZT))
    assert s.aufrufe == []
    assert k.stand(JETZT) == 650


def test_plane_naive_zeit_wirft(fake_sitzung, lade_fixture):
    s = plan_sitzung(fake_sitzung, lade_fixture)
    with pytest.raises(ValueError):
        lauf(t.plane(s, VON, NACH, datetime(2027, 3, 1, 12, 0), False, kont(), REPO, JETZT))
    assert s.aufrufe == []


@pytest.mark.parametrize("antwort", [
    dict(status=429, json={"error": "zu viele"}, kopfzeilen={"Retry-After": "30"}),
    dict(status=500, json={"error": "kaputt"}),
    dict(status=503, daten=b""),
    dict(fehler=asyncio.TimeoutError()),
    dict(status=200, daten=b"{kaputt"),
    dict(status=200, daten=b""),
    dict(status=200, json={}),
    dict(status=200, json=[]),
    dict(status=200, json={"itineraries": [{"legs": [{"mode": "BUS"}]}]}),
])
def test_plane_fehlerfaelle_sind_quellefehler(fake_sitzung, antwort):
    fake_sitzung.antworte(BASIS + "v6/plan", **antwort)
    k = kont()
    with pytest.raises(QuelleFehler):
        lauf(t.plane(fake_sitzung, VON, NACH, JETZT, False, k, REPO, JETZT))
    assert k.stand(JETZT) == 1  # die Anfrage ging raus und zählt


def test_plane_leere_antwort_ist_leere_liste(fake_sitzung, lade_fixture):
    d = lade_fixture("transitous/syn_plan.json")
    d["itineraries"] = []
    fake_sitzung.antworte(BASIS + "v6/plan", json=d)
    assert lauf(t.plane(fake_sitzung, VON, NACH, JETZT, False, kont(), REPO, JETZT)) == []


def test_plane_zeitueberschreitung_nach_10_s(monkeypatch):
    class Haenger:
        def get(self, *a, **k):
            class K:
                async def __aenter__(self_):
                    await asyncio.sleep(30)

                async def __aexit__(self_, *e):
                    return False
            return K()

    monkeypatch.setattr(t, "TIMEOUT_S", 0.05)
    assert t.TIMEOUT_S != 10  # nur der Test verkürzt; der Standard steht unten
    with pytest.raises(QuelleFehler):
        lauf(t.plane(Haenger(), VON, NACH, JETZT, False, kont(), REPO, JETZT))


def test_timeout_standard_ist_10_s():
    assert t.TIMEOUT_S == 10


# --- suche_ort -------------------------------------------------------------
def test_suche_ort_parst_und_sendet_user_agent(fake_sitzung, lade_fixture):
    fake_sitzung.antworte(BASIS + "v1/geocode", json=lade_fixture("transitous/syn_geocode.json"))
    orte = lauf(t.suche_ort(fake_sitzung, "Muster", REPO))
    assert [o.name for o in orte] == ["Musterhausen Mitte, Musterhausen", "Beispielweg 1, Musterhausen",
                                      "Musterhausen Rathaus"]
    # nur echte Haltestellen haben eine stop_id; Adressen/Orte werden über Koordinaten geroutet
    assert [o.stop_id for o in orte] == ["syn_stop_a", "", ""]
    assert (orte[1].lat, orte[1].lon) == (50.02, 10.02)
    a = fake_sitzung.aufrufe[0]
    assert a["params"]["text"] == "Muster" and REPO in a["kopfzeilen"]["User-Agent"]


def test_suche_ort_ohne_repo_url_kein_aufruf(fake_sitzung):
    with pytest.raises(ValueError):
        lauf(t.suche_ort(fake_sitzung, "Muster", ""))
    assert fake_sitzung.aufrufe == []


def test_suche_ort_leerer_text_kein_aufruf(fake_sitzung):
    assert lauf(t.suche_ort(fake_sitzung, "  ", REPO)) == []
    assert fake_sitzung.aufrufe == []


def test_suche_ort_keine_treffer(fake_sitzung):
    fake_sitzung.antworte(BASIS + "v1/geocode", json=[])
    assert lauf(t.suche_ort(fake_sitzung, "Nirgendwo", REPO)) == []


@pytest.mark.parametrize("antwort", [
    dict(status=429, json={}), dict(status=500, json={}), dict(fehler=asyncio.TimeoutError()),
    dict(daten=b"{kaputt"), dict(json={"a": 1}), dict(json=[{"name": "ohne id"}]),
])
def test_suche_ort_fehlerfaelle(fake_sitzung, antwort):
    fake_sitzung.antworte(BASIS + "v1/geocode", **antwort)
    with pytest.raises(QuelleFehler):
        lauf(t.suche_ort(fake_sitzung, "Muster", REPO))


# --- hole_abfahrten --------------------------------------------------------
HALT = Ort("Musterhausen Mitte", 50.01, 10.01, "syn_stop_a")


def test_hole_abfahrten_status_und_felder(fake_sitzung, lade_fixture):
    fake_sitzung.antworte(BASIS + "v6/stoptimes", json=lade_fixture("transitous/syn_stoptimes.json"))
    ab = lauf(t.hole_abfahrten(fake_sitzung, HALT, JETZT, REPO))
    s9, bus, ausfall, s9b = ab
    assert (s9.linie, s9.ziel, s9.art, s9.gleis, s9.fahrt_id) == ("S9", "Musterhausen Nord", "zug", "2", "syn_trip_1")
    assert s9.soll == b(2027, 3, 1, 12, 17) and s9.ist == b(2027, 3, 1, 12, 19)
    assert s9.status is Status.VERSPAETET
    # ohne Echtzeit: nie PUENKTLICH, keine Ist-Zeit
    assert (bus.art, bus.ist, bus.status, bus.gleis) == ("bus", None, Status.KEINE_PROGNOSE, None)
    assert ausfall.status is Status.AUSFALL
    assert s9b.status is Status.PUENKTLICH
    a = fake_sitzung.aufrufe[0]
    assert a["params"]["stopId"] == "syn_stop_a" and REPO in a["kopfzeilen"]["User-Agent"]
    assert a["params"]["time"] == "2027-03-01T11:00:00Z"


def test_hole_abfahrten_zeitumstellung_herbst_nicht_puenktlich(fake_sitzung, lade_fixture):
    # 2027-10-31: Soll 02:50 CEST (00:50Z), Prognose 02:05 CET (01:05Z) = +15 Min. In Wandzeit
    # sähe es nach "früher" aus und würde als pünktlich gelten.
    d = lade_fixture("transitous/syn_stoptimes.json")
    p = d["stopTimes"][0]["place"]
    p["scheduledDeparture"], p["departure"] = "2027-10-31T02:50:00+02:00", "2027-10-31T02:05:00+01:00"
    fake_sitzung.antworte(BASIS + "v6/stoptimes", json=d)
    ab = lauf(t.hole_abfahrten(fake_sitzung, HALT, b(2027, 10, 31, 2, 0), REPO))[0]
    assert ab.status is Status.VERSPAETET


def test_hole_abfahrten_zeitumstellung_fruehjahr(fake_sitzung, lade_fixture):
    # 2027-03-28: 01:55 CET (00:55Z) -> Prognose 03:10 CEST (01:10Z) = +15 Min. (Wandzeit: +75)
    d = lade_fixture("transitous/syn_stoptimes.json")
    p = d["stopTimes"][0]["place"]
    p["scheduledDeparture"], p["departure"] = "2027-03-28T01:55:00+01:00", "2027-03-28T03:10:00+02:00"
    fake_sitzung.antworte(BASIS + "v6/stoptimes", json=d)
    from wandanzeige.modelle import status_text
    ab = lauf(t.hole_abfahrten(fake_sitzung, HALT, b(2027, 3, 28, 1, 0), REPO))[0]
    assert status_text(ab.status, ab.soll, ab.ist) == "+15"


def test_hole_abfahrten_ohne_repo_url_kein_aufruf(fake_sitzung):
    with pytest.raises(ValueError):
        lauf(t.hole_abfahrten(fake_sitzung, HALT, JETZT, ""))
    assert fake_sitzung.aufrufe == []


def test_hole_abfahrten_zaehlt_kein_plan_kontingent(fake_sitzung, lade_fixture):
    fake_sitzung.antworte(BASIS + "v6/stoptimes", json=lade_fixture("transitous/syn_stoptimes.json"))
    lauf(t.hole_abfahrten(fake_sitzung, HALT, JETZT, REPO))
    assert "plan" not in fake_sitzung.aufrufe[0]["url"]


def test_hole_abfahrten_ort_ohne_stop_id_wirft(fake_sitzung):
    with pytest.raises(ValueError):
        lauf(t.hole_abfahrten(fake_sitzung, Ort("Adresse", 1.0, 2.0, ""), JETZT, REPO))
    assert fake_sitzung.aufrufe == []


@pytest.mark.parametrize("antwort", [
    dict(status=429, json={}), dict(status=500, json={}), dict(fehler=asyncio.TimeoutError()),
    dict(daten=b"{kaputt"), dict(json={}), dict(json={"stopTimes": "x"}),
    dict(json={"stopTimes": [{"place": {}}]}),
])
def test_hole_abfahrten_fehlerfaelle(fake_sitzung, antwort):
    fake_sitzung.antworte(BASIS + "v6/stoptimes", **antwort)
    with pytest.raises(QuelleFehler):
        lauf(t.hole_abfahrten(fake_sitzung, HALT, JETZT, REPO))


def test_hole_abfahrten_leer_ist_leere_liste(fake_sitzung):
    fake_sitzung.antworte(BASIS + "v6/stoptimes", json={"stopTimes": [], "place": {}})
    assert lauf(t.hole_abfahrten(fake_sitzung, HALT, JETZT, REPO)) == []


# --- plan_a_b --------------------------------------------------------------
def test_plan_a_b_abfahrt(lade_fixture):
    vs = t.parse_plan(lade_fixture("transitous/syn_plan.json"))
    # umgekehrt gegeben: Ergebnis hängt von der Zeit ab, nicht von der Reihenfolge
    a, bb = t.plan_a_b(list(reversed(vs)), b(2027, 3, 1, 12, 0), False)
    assert a is vs[0] and bb is vs[1]  # Abfahrt live 12:19 (soll 12:17), dann 12:37


def test_plan_a_b_ankunft_spaetestens_rechtzeitig(lade_fixture):
    vs = t.parse_plan(lade_fixture("transitous/syn_plan.json"))  # Ankünfte 13:05, 13:00, 13:20
    a, bb = t.plan_a_b(vs, b(2027, 3, 1, 13, 10), True)
    assert a is vs[0] and bb is vs[1]  # späteste vor 13:10 ist 13:05, davor 13:00
    a, bb = t.plan_a_b(vs, b(2027, 3, 1, 13, 30), True)
    assert a is vs[2] and bb is vs[0]
    a, bb = t.plan_a_b(vs, b(2027, 3, 1, 13, 0), True)  # genau pünktlich zählt
    assert a is vs[1] and bb is None
    assert t.plan_a_b(vs, b(2027, 3, 1, 12, 30), True) == (None, None)  # keine kommt rechtzeitig


def test_plan_a_b_leer_und_eine():
    assert t.plan_a_b([], JETZT, False) == (None, None)
    assert t.plan_a_b([], JETZT, True) == (None, None)


def _v(ab, an):
    """Eine Verbindung mit einer Fahrt, Zeiten als ISO mit Versatz (live = soll)."""
    from wandanzeige.modelle import zu_berlin
    ab, an = zu_berlin(ab), zu_berlin(an)
    return Verbindung((Abschnitt("zug", "S9", "A", "B", ab, ab, an, an, True, False, "x"),))


def test_plan_a_b_zeitumstellung_herbst_sortiert_ueber_utc():
    # 2027-10-31: 02:50+02:00 (=00:50Z) liegt VOR 02:10+01:00 (=01:10Z), obwohl die Wanduhr 02:50 > 02:10 zeigt.
    frueh = _v("2027-10-31T02:50:00+02:00", "2027-10-31T03:20:00+01:00")
    spaet = _v("2027-10-31T02:10:00+01:00", "2027-10-31T02:40:00+01:00")
    a, bb = t.plan_a_b([spaet, frueh], b(2027, 10, 31, 0, 0), False)
    assert a is frueh and bb is spaet
    # Ankunft: frueh 03:20+01:00 (=02:20Z) kommt nach spaet 02:40+01:00 (=01:40Z)
    a, bb = t.plan_a_b([spaet, frueh], b(2027, 10, 31, 4, 0), True)
    assert a is frueh and bb is spaet


def test_plan_a_b_zeitumstellung_fruehjahr():
    # 2027-03-28: 01:50+01:00 (=00:50Z) vor 03:05+02:00 (=01:05Z); Ankunftsgrenze 03:10+02:00 (=01:10Z)
    v1 = _v("2027-03-28T01:50:00+01:00", "2027-03-28T02:20:00+01:00")  # An 01:20Z
    v2 = _v("2027-03-28T03:05:00+02:00", "2027-03-28T03:35:00+02:00")  # An 01:35Z
    a, bb = t.plan_a_b([v2, v1], b(2027, 3, 28, 0, 0), False)
    assert a is v1 and bb is v2
    a, bb = t.plan_a_b([v1, v2], b(2027, 3, 28, 3, 40), True)
    assert a is v2 and bb is v1
    a, bb = t.plan_a_b([v1, v2], b(2027, 3, 28, 3, 30), True)  # 03:30+02:00 = 01:30Z: v2 (01:35Z) zu spät
    assert a is v1 and bb is None


def test_fahrt_ueber_mitternacht():
    d = {"itineraries": [{"legs": [{
        "mode": "SUBURBAN", "startTime": "2027-03-01T23:50:00+01:00", "endTime": "2027-03-02T00:20:00+01:00",
        "scheduledStartTime": "2027-03-01T23:50:00+01:00", "scheduledEndTime": "2027-03-02T00:20:00+01:00",
        "realTime": True, "displayName": "S9", "tripId": "syn_n",
        "from": {"name": "A", "departureTimestampReason": "PREDICTED"},
        "to": {"name": "B", "arrivalTimestampReason": "PREDICTED"}}]}]}
    (v,) = t.parse_plan(d)
    s = v.abschnitte[0]
    assert s.an_ist - s.ab_ist == timedelta(minutes=30) and s.an_ist.date() > s.ab_ist.date()
    assert losgehzeit(v, 8) == b(2027, 3, 1, 23, 42)
    nach = b(2027, 3, 2, 0, 30)
    assert t.plan_a_b([v], nach, True) == (v, None)
    assert t.plan_a_b([v], b(2027, 3, 2, 0, 10), True) == (None, None)
