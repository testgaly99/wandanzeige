"""Tagessimulation (A3.1): der ganze Kern über je 24 Stunden in 5-Sekunden-Schritten mit FakeUhr, gefälschten
Quellen (demo.DemoQuellen, nur syn_-Daten) und Attrappen. Drei Tage: Werktag 2027-03-01 und die Umstellungstage
2027-03-28 (23 h) und 2027-10-31 (25 h). Dazu Wecker, Neustart (auch vor gestellter Uhr) und die doppelte Stunde der
Herbstnacht. Kein Netz, kein Browser, kein Server. Der Verbrauch je Dienst geht nach proben/verbrauch-simulation.json."""
import asyncio
import copy
import inspect
import itertools
import json
import time
from collections import namedtuple
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from conftest import FakeSitzung, FakeUhr
from wandanzeige import ausgaenge, demo, einstellungen as ein
from wandanzeige.kern import HINWEIS_TRANSITOUS, Kern
from wandanzeige.modelle import BERLIN, UTC, Ansicht, Ort
from wandanzeige.warnungen import HINWEIS_VOICE_MONKEY

PROBEN = Path(__file__).resolve().parents[2] / "proben" / "verbrauch-simulation.json"
WERKTAG, FRUEHJAHR, HERBST = date(2027, 3, 1), date(2027, 3, 28), date(2027, 10, 31)
WARN, DASH, SCHLAF, ROUTE = Ansicht.WARNUNG, Ansicht.DASHBOARD, Ansicht.SCHLAF, Ansicht.ROUTE
VORLAUF = timedelta(minutes=20)
TITEL_WARNUNG = "Zeit zum Losgehen"

HEIM = {"name": "Musterhausen", "lat": 50.0, "lon": 10.0, "stop_id": "syn_stop_a"}


def ziel(name, kennung):
    return {"name": name, "lat": 50.1, "lon": 10.1, "stop_id": f"syn_stop_{kennung}"}


# Die Züge der Demo-Quellen fahren zu den Minuten :07, :27 und :47, die festen Fahrten liegen darauf.
FESTE = [{"name": "Werktag", "wochentage": [0, 1, 2, 3, 4], "zeit": "07:27", "ankunft": False,
          "ziel": ziel("Musterhausen Nord", "n")},
         {"name": "Nacht", "wochentage": [6], "zeit": "02:27", "ankunft": False, "ziel": ziel("Musterhausen Ost", "o")},
         {"name": "Sonntag frueh", "wochentage": [6], "zeit": "07:27", "ankunft": False,
          "ziel": ziel("Musterhausen Sued", "s")}]
EINST = {"heimat": HEIM, "openboards_station": "8000000", "fussweg_min": 8, "repo_url": "https://example.invalid/repo",
         "todoist_projekt": "Aufgaben", "feste_fahrten": FESTE,
         "bildschirm_methode": "wlr-randr",
         "voice_monkey_geraete": {"lampen": "g-lampen", "ansage": "g-ansage"}}
GEHEIM = {"db_client_id": "test-id", "db_api_key": "test-key", "ntfy_thema": "test-thema",
          "voice_monkey_token": "test-token-123", "todoist_token": "test-todoist",
          "ics_1": "https://example.invalid/k1.ics"}
Probe = namedtuple("Probe", "u ansicht offen route frische")  # frische nur in WARNUNG und ROUTE, sonst None


def u(tag, h, m, s=0, fold=0):
    """Wandzeit Berlin -> UTC. fold=1 wählt in der Herbstnacht die zweite Stunde (CET)."""
    return datetime(tag.year, tag.month, tag.day, h, m, s, tzinfo=BERLIN, fold=fold).astimezone(UTC)


def warnblock(tag, h, m):
    ab = u(tag, h, m)
    return ab - VORLAUF, ab


class Sim:
    """Ein Kern mit FakeUhr, Demo-Quellen und Attrappe; `lauf` takt in 5-s-Schritten bis `bis` (ausschließlich)."""

    def __init__(self, wurzel, name, start, uhr_gestellt=True):
        self.ordner = wurzel / name
        self.ordner.mkdir()
        ein.speichere(self.ordner / "einstellungen.json", copy.deepcopy(EINST))
        ein.speichere_geheimnisse(self.ordner / "geheimnisse.json", dict(GEHEIM))
        self.uhr = FakeUhr(start)
        self.q, self.aus = demo.DemoQuellen(self.uhr.jetzt), ausgaenge.Attrappe()
        self.proben, self.verstoesse, self.notizen, self.letzte = [], [], {}, start
        self.sekunden = 0.0
        self.kern = self._kern(uhr_gestellt)

    def _kern(self, uhr_gestellt):
        return Kern.laden(self.ordner, self.q, self.aus, uhr_gestellt, sitzung=FakeSitzung())

    def neustart(self, uhr_gestellt=True):
        self.kern = self._kern(uhr_gestellt)

    def lauf(self, bis, aktionen=None):
        """aktionen: {UTC-Zeit: f(sim, jetzt)}, läuft vor dem Takt zur ersten Probe ab dieser Zeit."""
        async def schleife():
            offen = dict(aktionen or {})
            while self.uhr.jetzt().astimezone(UTC) < bis:
                jetzt = self.uhr.jetzt()
                zeit = jetzt.astimezone(UTC)
                for t in sorted(t for t in offen if t <= zeit):
                    ergebnis = offen.pop(t)(self, jetzt)
                    if inspect.isawaitable(ergebnis):
                        await ergebnis
                vor, abrufe = self.kern._ansicht(jetzt), self.q.aufrufe["openboards"]
                await self.kern.takt(jetzt)
                if self.q.aufrufe["openboards"] != abrufe and vor in (DASH, SCHLAF):
                    self.verstoesse.append((zeit, vor))  # Abfahrten abgerufen, ohne dass sie jemand sehen wollte
                a = self.kern._ansicht(jetzt)
                frische = self.kern.anzeige_daten(jetzt)["frische"] if a in (WARN, ROUTE) else None
                self.proben.append(Probe(zeit, a, self.kern.abfahrten_offen, self.kern.route is not None, frische))
                self.letzte = jetzt
                self.uhr.vor(sekunden=5)
        t0 = time.perf_counter()
        asyncio.run(schleife())
        self.sekunden += time.perf_counter() - t0
        return self

    def protokoll(self, art):
        return [e for e in self.aus.protokoll if e[0] == art]

    def bildschirm(self):
        return [e[1] for e in self.protokoll("bildschirm")]


def bloecke(proben, art):
    """Zusammenhängende Strecken einer Ansicht als [(erste Probe, erste Probe danach)]."""
    aus, start = [], None
    for p in proben:
        if p.ansicht is art and start is None:
            start = p.u
        elif p.ansicht is not art and start is not None:
            aus.append((start, p.u))
            start = None
    if start is not None:
        aus.append((start, None))
    return aus


def tageslauf(wurzel, tag, name=None, bis=None, aktionen=None, start=None):
    start = start or datetime(tag.year, tag.month, tag.day, 0, 0, tzinfo=BERLIN)
    ende = bis or u(tag + timedelta(days=1), 0, 0)
    return Sim(wurzel, name or tag.isoformat(), start).lauf(ende, aktionen)


# Erwartung je Tag: Warnstrecken (Beginn = Abfahrt minus 20 Min.), Stunden des Tages, Zahl der Fahrten
ERWARTUNG = {
    WERKTAG: {"stunden": 24, "warnungen": [warnblock(WERKTAG, 7, 27)]},
    FRUEHJAHR: {"stunden": 23, "warnungen": [warnblock(FRUEHJAHR, 2, 27), warnblock(FRUEHJAHR, 7, 27)]},
    HERBST: {"stunden": 25, "warnungen": [warnblock(HERBST, 2, 27), warnblock(HERBST, 7, 27)]},
}


def erwartete_ansicht(tag, strecken, zeit, wecker=None):
    if any(a <= zeit < b for a, b in strecken):
        return WARN
    schlaf = u(tag, 1, 0) <= zeit < u(tag, 10, 0) and not (wecker is not None and wecker <= zeit)
    return SCHLAF if schlaf else DASH


@pytest.fixture(scope="module")
def tage(tmp_path_factory):
    wurzel = tmp_path_factory.mktemp("sim")
    laeufe = {tag: tageslauf(wurzel, tag) for tag in ERWARTUNG}
    verbrauch = {"hinweis": "Simulation mit syn_-Daten und Takt 5 s, kein echter Dienst. Je Zeile ein Tag "
                            "(Berlin), gezählt wurden die Aufrufe der Demo-Quellen und die Meldungen der Attrappe.",
                 "tage": {}, "messung_laufzeit_s": {}}
    for tag, sim in laeufe.items():
        z = sim.q.aufrufe
        verbrauch["tage"][tag.isoformat()] = {
            "stunden": ERWARTUNG[tag]["stunden"], "warnungen": len(bloecke(sim.proben, WARN)),
            "transitous_plan": z["transitous_plan"], "transitous_abfahrten": z["transitous_stoptimes"],
            "openboards": z["openboards"], "todoist": z["todoist"], "kalender": z["kalender"],
            "ntfy": len(sim.protokoll("handy")), "voice_monkey": len(sim.protokoll("voice_monkey"))}
        verbrauch["messung_laufzeit_s"][tag.isoformat()] = round(sim.sekunden, 1)
    PROBEN.parent.mkdir(exist_ok=True)
    with open(PROBEN, "w", encoding="utf-8", newline="") as f:  # LF auch unter Windows
        f.write(json.dumps(verbrauch, indent=2, ensure_ascii=False) + "\n")
    return laeufe


# --- die drei Tage -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("tag", list(ERWARTUNG))
def test_tag_hat_die_richtige_laenge_in_utc_schritten(tage, tag):
    assert len(tage[tag].proben) == ERWARTUNG[tag]["stunden"] * 720  # 23 h, 24 h bzw. 25 h Echtzeit


@pytest.mark.parametrize("tag", list(ERWARTUNG))
def test_dashboard_und_schlaf_rufen_nie_abfahrten_ab(tage, tag):
    sim = tage[tag]
    assert sim.verstoesse == []
    assert sim.q.aufrufe["openboards"] > 0  # die Zählung greift: in der Warnung wird abgerufen


@pytest.mark.parametrize("tag", list(ERWARTUNG))
def test_schlaf_von_01_bis_10_ohne_wecker_und_warnung_nur_in_ihrer_strecke(tage, tag):
    sim, strecken = tage[tag], ERWARTUNG[tag]["warnungen"]
    falsch = [(p.u, p.ansicht) for p in sim.proben if p.ansicht is not erwartete_ansicht(tag, strecken, p.u)]
    assert falsch[:3] == []
    assert [(a, b) for a, b in bloecke(sim.proben, WARN)] == strecken  # genau eine Strecke je Fahrt


@pytest.mark.parametrize("tag", list(ERWARTUNG))
def test_warnung_start_genau_einmal_je_kanal(tage, tag):
    sim, n = tage[tag], len(ERWARTUNG[tag]["warnungen"])
    # Handy: eine Meldung je Fahrt (kein ENDE, keine Verspätung, kein Ausfallhinweis)
    assert [e[1] for e in sim.protokoll("handy")] == [TITEL_WARNUNG] * n
    # Lampen und Ansage: je Warnung genau einmal jedes Gerät, also höchstens 2 Voice-Monkey-Aufrufe
    geraete = sorted(e[1] for e in sim.protokoll("voice_monkey"))
    assert geraete == sorted(["g-ansage", "g-lampen"] * n)
    # Bildschirm: nur der Wechsel Schlaf/Wach, so wie die Ansicht ihn verlangt (kein doppeltes An oder Aus)
    erwartet = [a is not SCHLAF for a, _ in itertools.groupby(
        erwartete_ansicht(tag, ERWARTUNG[tag]["warnungen"], p.u) for p in sim.proben)]
    assert sim.bildschirm() == erwartet


@pytest.mark.parametrize("tag", list(ERWARTUNG))
def test_routenabfragen_und_kontingente_bleiben_unter_den_grenzen(tage, tag):
    sim = tage[tag]
    je_ziel = sim.q.plan_je_ziel
    assert len(je_ziel) == len(ERWARTUNG[tag]["warnungen"]) and je_ziel  # nur die Fahrten dieses Tages
    assert max(je_ziel.values()) <= 40  # je Fahrt
    kont = sim.kern.kontingente["transitous"]
    assert kont.stand(sim.letzte) == sim.q.aufrufe["transitous_plan"] < 650  # Tageslimit der Programmgrenze
    assert len(sim.protokoll("voice_monkey")) <= 2 * len(ERWARTUNG[tag]["warnungen"])


def falsch_veraltet(proben):
    """I5: ohne Störung nie „veraltet“ in WARNUNG oder ROUTE."""
    return [(p.u, p.ansicht, p.frische) for p in proben if p.frische and p.frische["veraltet"]]


@pytest.mark.parametrize("tag", list(ERWARTUNG))
def test_ohne_stoerung_nie_veraltet_in_warnung_oder_route(tage, tag):  # A4.4 I5
    assert [p for p in tage[tag].proben if p.ansicht is WARN] and falsch_veraltet(tage[tag].proben) == []


def test_route_nie_laenger_als_5_min_nach_abfahrt_und_abfahrten_nie_laenger_als_25_min(tmp_path):  # D-102, D-107
    route_ziel = Ort(**ziel("Musterhausen West", "w"))

    async def befehle(s, j):
        s.kern.einstellungen["ansicht_route_min"] = 90  # hier zählt nur die Abfahrt
        await s.kern.zeige_abfahrten(None, j)
        await s.kern.frage_route(route_ziel, None, False, True, j)

    sim = tageslauf(tmp_path, WERKTAG, "route", bis=u(WERKTAG, 12, 0), start=datetime(2027, 3, 1, 11, 0, tzinfo=BERLIN),
                    aktionen={u(WERKTAG, 11, 0): befehle})
    route = [p.u for p in sim.proben if p.route]
    assert max(route) < u(WERKTAG, 11, 32) and max(route) >= u(WERKTAG, 11, 31)  # Plan A 11:27 + 5 Min.
    offen = [p.u for p in sim.proben if p.offen]
    assert max(offen) < u(WERKTAG, 11, 25) and max(offen) >= u(WERKTAG, 11, 24, 50)
    assert falsch_veraltet(sim.proben) == []
    assert sim.q.plan_je_ziel["Musterhausen West"] == 7  # 11:00 bis 11:30 alle 5 Min., danach nicht mehr


def test_drehbuch_der_demo_zeigt_abfahrten_und_route(tmp_path):  # D-107: ein Befehl setzt die Uhr neu
    start = datetime(2027, 3, 1, 12, 0, tzinfo=BERLIN)
    demo.bereite_datenordner(tmp_path, start)
    uhr = FakeUhr(start)
    kern = demo.DrehbuchKern.laden(tmp_path, demo.DemoQuellen(uhr.jetzt), ausgaenge.Attrappe(), True,
                                   sitzung=FakeSitzung())
    gesehen = []

    async def lauf():
        while uhr.jetzt() < start + timedelta(minutes=160):
            await kern.takt(uhr.jetzt())
            gesehen.append(kern._ansicht(uhr.jetzt()))
            uhr.vor(sekunden=30)
    asyncio.run(lauf())
    assert gesehen.count(Ansicht.ABFAHRTEN) >= 10 and gesehen.count(ROUTE) >= 15  # die Warnung hat Vorrang


def test_kontingente_nahe_der_grenze_bildschirm_und_handy_laufen_weiter(tmp_path):  # A3.1 M5, Review-Fokus 5
    """Transitous bei 640/650, Voice Monkey bei 180 (Stopp), ntfy bei 195/200: Die Warnung kommt trotzdem (Wand und
    Handy, nach Fahrplan), Lampen und Ansage pausieren, jeder Hinweis genau einmal."""
    def fuelle(s, j):
        for name, n in (("transitous", 640), ("voice_monkey", 180), ("ntfy", 195)):
            for _ in range(n):
                s.kern.kontingente[name].zaehle(j)
    sim = tageslauf(tmp_path, WERKTAG, "grenze", bis=u(WERKTAG, 8, 0), start=datetime(2027, 3, 1, 6, 0, tzinfo=BERLIN),
                    aktionen={u(WERKTAG, 6, 0): fuelle})
    assert bloecke(sim.proben, WARN) == ERWARTUNG[WERKTAG]["warnungen"]  # die Wand warnt wie sonst
    assert any(p.frische["veraltet"] for p in sim.proben if p.ansicht is WARN)  # aber grau: keine frischen Daten
    texte = [(e[1], e[2]) for e in sim.protokoll("handy")]
    assert [t for t, _ in texte].count(TITEL_WARNUNG) == 1
    assert ("Zeit zum Losgehen", "Ohne aktuelle Daten: Geh um 07:19 los (letzter Stand).") in texte
    assert [x for _, x in texte].count(HINWEIS_TRANSITOUS) == 1 and [x for _, x in texte].count(HINWEIS_VOICE_MONKEY) == 1
    assert sim.protokoll("voice_monkey") == []
    assert sim.kern.kontingente["transitous"].stand(sim.letzte) == 650 == sim.q.aufrufe["transitous_plan"] + 640
    stand = {k["name"]: k for k in sim.kern.status(sim.letzte)["kontingente"]}  # Einstellungsseite (V5)
    assert stand["voice_monkey"]["stand"] >= stand["voice_monkey"]["stopp_bei"]
    assert "Transitous" in sim.kern.anzeige_daten(sim.letzte)["hinweis"]


def test_werktagsfahrt_fuhr_nur_am_werktag(tage):
    assert set(tage[WERKTAG].q.plan_je_ziel) == {"Musterhausen Nord"}
    for tag in (FRUEHJAHR, HERBST):
        assert set(tage[tag].q.plan_je_ziel) == {"Musterhausen Ost", "Musterhausen Sued"}


def test_zustand_und_text_der_fruehjahrsnacht_stimmen(tage):
    """Die Fahrt 02:27 gibt es am 28.3. nicht (Lücke 02:00-03:00); sie gilt als 03:27 Sommerzeit, Warnung 03:07."""
    sim = tage[FRUEHJAHR]
    assert bloecke(sim.proben, WARN)[0] == (datetime(2027, 3, 28, 1, 7, tzinfo=UTC), datetime(2027, 3, 28, 1, 27, tzinfo=UTC))


def test_verbrauchsdatei_wurde_geschrieben(tage):
    d = json.loads(PROBEN.read_text(encoding="utf-8"))
    assert set(d["tage"]) == {"2027-03-01", "2027-03-28", "2027-10-31"}
    wt = d["tage"]["2027-03-01"]
    assert wt["warnungen"] == 1 and wt["ntfy"] == 1 and wt["voice_monkey"] == 2 and 0 < wt["transitous_plan"] <= 40
    assert wt["todoist"] > 0 and wt["kalender"] > 0 and wt["openboards"] > 0
    assert d["tage"]["2027-10-31"]["stunden"] == 25 and d["tage"]["2027-03-28"]["stunden"] == 23
    assert "echt_" not in json.dumps(d)  # nur syn_-Daten


# --- Wecker, Neustart -------------------------------------------------------------------------------------------
def test_mit_wecker_um_06_30_ist_bis_dahin_schlaf_danach_wach(tmp_path):
    wecker = u(WERKTAG, 6, 30)
    sim = tageslauf(tmp_path, WERKTAG, "wecker", bis=u(WERKTAG, 10, 0),
                    aktionen={wecker: lambda s, j: s.kern.geweckt(j)})
    strecken = ERWARTUNG[WERKTAG]["warnungen"]
    falsch = [(p.u, p.ansicht) for p in sim.proben if p.ansicht is not erwartete_ansicht(WERKTAG, strecken, p.u, wecker)]
    assert falsch[:3] == []
    bis_wecker = [p.ansicht for p in sim.proben if u(WERKTAG, 1, 0) <= p.u < wecker]
    assert len(bis_wecker) == 5.5 * 720 and set(bis_wecker) == {SCHLAF}  # 01:00 bis 06:30 durchgehend Schlaf
    assert sim.bildschirm() == [True, False, True]  # an, Schlaf ab 01:00, Wecker um 06:30
    assert [e[1] for e in sim.protokoll("handy")] == [TITEL_WARNUNG]


def _neustart_um_07_15(tmp_path, name, uhr_gestellt, stellen_um=None):
    aktionen = {u(WERKTAG, 7, 15): lambda s, j: s.neustart(uhr_gestellt)}
    if stellen_um:
        aktionen[stellen_um] = lambda s, j: setattr(s.kern, "uhr_gestellt", True)
        aktionen[u(WERKTAG, 7, 17)] = lambda s, j: s.notizen.update(anzeige=s.kern.anzeige_daten(j))
    return tageslauf(tmp_path, WERKTAG, name, bis=u(WERKTAG, 9, 0), aktionen=aktionen,
                     start=datetime(2027, 3, 1, 6, 0, tzinfo=BERLIN))


def test_neustart_um_07_15_fuehrt_zu_keiner_doppelten_warnung(tmp_path):
    sim = _neustart_um_07_15(tmp_path, "neustart", True)
    assert [e[1] for e in sim.protokoll("handy")] == [TITEL_WARNUNG]
    assert sorted(e[1] for e in sim.protokoll("voice_monkey")) == ["g-ansage", "g-lampen"]
    assert bloecke(sim.proben, WARN) == ERWARTUNG[WERKTAG]["warnungen"]  # die Warnung läuft über den Neustart weiter
    assert max(sim.q.plan_je_ziel.values()) <= 40
    assert sim.kern.kontingente["transitous"].stand(sim.letzte) == sim.q.aufrufe["transitous_plan"]  # Zähler überlebte


def test_neustart_vor_gestellter_uhr_zeigt_uhr_wird_gestellt_und_warnt_nicht_doppelt(tmp_path):
    sim = _neustart_um_07_15(tmp_path, "neustart-uhr", False, stellen_um=u(WERKTAG, 7, 20))
    luecke = [p.ansicht for p in sim.proben if u(WERKTAG, 7, 15) <= p.u < u(WERKTAG, 7, 20)]
    assert luecke and set(luecke) == {Ansicht.UHR_WIRD_GESTELLT}
    d = sim.notizen["anzeige"]
    assert d["ansicht"] == "UHR_WIRD_GESTELLT" and d["uhr"]["zeit"] == "--:--" and d["warnung"] is None
    assert [e[1] for e in sim.protokoll("handy")] == [TITEL_WARNUNG]  # nur die Warnung von 07:07
    assert len(sim.protokoll("voice_monkey")) == 2
    nach = [p.ansicht for p in sim.proben if u(WERKTAG, 7, 20) <= p.u < u(WERKTAG, 7, 27)]
    assert set(nach) == {WARN}  # mit gestellter Uhr geht die Fahrt weiter, ohne neue Meldung


# --- die doppelte Stunde der Herbstnacht --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def herbstnacht(tmp_path_factory):
    """00:00 bis 04:00 am 31.10.: Abfahrten um 00:40 öffnen (01:00 schließt sie), um 02:45 wieder öffnen (bleibt offen
    durch die zweite Stunde 02:00-03:00 CET), dazu eine Route mit Abfahrt 02:07 CET (zweite Stunde), deren Warnung
    in der ersten Stunde beginnt."""
    tag = HERBST
    route_ziel = Ort(**ziel("Musterhausen West", "w"))

    async def route(s, j):
        await s.kern.frage_route(route_ziel, datetime(2027, 10, 31, 2, 7, tzinfo=BERLIN, fold=1), False, True, j)
        assert s.kern.starte_route(j)

    def notiere(name):
        return lambda s, j: s.notizen.__setitem__(name, (s.kern.anzeige_daten(j), j.astimezone(UTC)))

    aktionen = {
        u(tag, 0, 40): lambda s, j: s.kern.zeige_abfahrten(None, j),
        u(tag, 2, 45): lambda s, j: s.kern.zeige_abfahrten(None, j),
        u(tag, 2, 46): route,
        u(tag, 2, 7, 5): notiere("nacht"), u(tag, 2, 47, 5): notiere("route"),
        u(tag, 2, 59, 55): notiere("vor_umstellung"), u(tag, 2, 0, 0, fold=1): notiere("zweite_stunde")}
    return tageslauf(tmp_path_factory.mktemp("herbst"), tag, "herbst", bis=u(tag, 4, 0), aktionen=aktionen)


def test_herbstnacht_schlaf_loest_einmal_um_01_00_aus_und_nicht_in_der_zweiten_stunde(herbstnacht):
    p = herbstnacht.proben
    offen_bis_01 = [x.offen for x in p if u(HERBST, 0, 40) <= x.u < u(HERBST, 1, 0)]
    zu_nacht = [x.offen for x in p if u(HERBST, 1, 0) <= x.u < u(HERBST, 2, 45)]
    ende = u(HERBST, 2, 45) + timedelta(minutes=25)  # = 02:10 CET, über 02:00 CET hinweg
    wieder_offen = [x.offen for x in p if u(HERBST, 2, 45) <= x.u < ende]
    assert offen_bis_01 and all(offen_bis_01)
    assert zu_nacht and not any(zu_nacht)  # um 01:00 (CEST) genau einmal geschlossen, nicht „gar nicht“
    assert wieder_offen and all(wieder_offen)  # nicht noch einmal geschlossen, als es um 02:00 CET wieder 02:00 wurde
    assert any(x.u == u(HERBST, 2, 0, 0, fold=1) for x in p)  # die zweite Stunde kam tatsächlich vor
    assert not any(x.route for x in p if x.u >= u(HERBST, 2, 46))  # die Route endete mit dem Start (A4.4-R1)
    assert herbstnacht.kern._schlaf_am == "2027-10-31"


def test_herbstnacht_warnungen_je_fahrt_genau_einmal_auch_ueber_die_umstellung(herbstnacht):
    assert bloecke(herbstnacht.proben, WARN) == [warnblock(HERBST, 2, 27), (u(HERBST, 2, 47), u(HERBST, 2, 7, 0, fold=1))]
    assert [e[1] for e in herbstnacht.protokoll("handy")] == [TITEL_WARNUNG] * 2
    assert sorted(e[1] for e in herbstnacht.protokoll("voice_monkey")) == sorted(["g-ansage", "g-lampen"] * 2)
    assert herbstnacht.verstoesse == []


def test_herbstnacht_minuten_bis_zum_losgehen_stimmen_ueber_die_umstellung(herbstnacht):
    d, zeit = herbstnacht.notizen["nacht"]
    assert (d["warnung"]["los_in_min"], d["warnung"]["losgehen"]) == (12, "02:19")  # Abfahrt 02:27 CEST, 8 Min. Fußweg
    d, zeit = herbstnacht.notizen["route"]
    w = d["warnung"]
    # Abfahrt 02:07 CET (= 01:07 UTC) liegt nach dem Losgehen 02:59 CEST (= 00:59 UTC): naive Wandzeit gäbe -48 statt 12
    assert (w["los_in_min"], w["losgehen"], w["plan"]["abschnitte"][0]["ab"]) == (12, "02:59", "02:07")
    d, _ = herbstnacht.notizen["vor_umstellung"]
    assert d["uhr"]["zeit"] == "02:59" and d["warnung"]["los_in_min"] == 0
    d, _ = herbstnacht.notizen["zweite_stunde"]
    assert d["uhr"]["zeit"] == "02:00" and d["ansicht"] == "WARNUNG" and d["warnung"]["los_in_min"] == 0
