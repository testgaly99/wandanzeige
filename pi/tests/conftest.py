"""Gemeinsame Testhilfen (Vertrag V7). Kein Playwright auf Modulebene."""
import copy
import inspect
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest
from multidict import CIMultiDict
from yarl import URL

FIXTURES = Path(__file__).parent / "fixtures"


class FakeUhr:
    """Steuerbare Uhr: jetzt() liefert die Zeit, vor() stellt sie vor und liefert sie."""

    def __init__(self, start: datetime):
        if start.tzinfo is None:
            raise ValueError("FakeUhr braucht eine Zeit mit Zeitzone (tzinfo)")
        self._jetzt = start

    def jetzt(self) -> datetime:
        return self._jetzt

    def vor(self, minuten: int = 0, sekunden: int = 0) -> datetime:
        # über UTC rechnen: gleiche tzinfo rechnet sonst in Wandzeit (Zeitumstellung falsch)
        delta = timedelta(minutes=minuten, seconds=sekunden)
        self._jetzt = (self._jetzt.astimezone(timezone.utc) + delta).astimezone(self._jetzt.tzinfo)
        return self._jetzt


class _Antwort:
    def __init__(self, status, json_, daten, kopfzeilen, url, methode):
        self.status, self._json, self._daten = status, json_, daten
        self.headers = CIMultiDict(kopfzeilen or {})  # wie aiohttp: ohne Groß/Klein
        self._url, self._methode = url, methode

    @property
    def ok(self):
        return self.status < 400

    @property
    def content_type(self):
        return self.headers.get("Content-Type", "application/json" if self._json is not None else "")

    async def json(self, **_):
        if self._json is None and self._daten is not None:
            return json.loads(self._daten)
        return self._json

    async def read(self):
        if self._daten is not None:
            return self._daten
        return b"" if self._json is None else json.dumps(self._json).encode()

    async def text(self, **_):
        return (await self.read()).decode()

    def raise_for_status(self):
        if self.status >= 400:
            # wie aiohttp: ClientResponseError, damit `except aiohttp.ClientError` im Code greift
            from aiohttp import ClientResponseError, RequestInfo
            from multidict import CIMultiDictProxy
            info = RequestInfo(URL(self._url), self._methode, CIMultiDictProxy(CIMultiDict()), URL(self._url))
            raise ClientResponseError(info, (), status=self.status, headers=CIMultiDict(self.headers))


class _Kontext:
    def __init__(self, antwort, fehler):
        self._antwort, self._fehler = antwort, fehler

    async def __aenter__(self):
        if self._fehler is not None:
            raise copy.copy(self._fehler)  # frische Instanz je Aufruf
        return self._antwort

    async def __aexit__(self, *_):
        return False


class FakeSitzung:
    """Gleiche Form wie aiohttp.ClientSession für get/post als async-Kontext.
    Läuft in asyncio.run: bindet keine Ereignisschleife beim Anlegen."""

    def __init__(self):
        self._regeln = []  # (url_anfang, status, json, daten, fehler, kopfzeilen)
        self.aufrufe = []

    def antworte(self, url_anfang, status=200, json=None, daten=None, fehler=None, kopfzeilen=None):
        """Hinterlegt eine Antwort je URL-Anfang (der längste passende gewinnt).
        Eine zweite Regel mit demselben URL-Anfang ersetzt die erste (erst Erfolg, dann Ausfall).
        kopfzeilen: Antwort-Kopfzeilen, z. B. {"Retry-After": "30"}."""
        self._regeln = [r for r in self._regeln if r[0] != url_anfang]
        self._regeln.append((url_anfang, status, json, daten, fehler, kopfzeilen))

    def _anfrage(self, methode, url, kopfzeilen=None, body=None, params=None):
        voll = url
        if params:  # wie aiohttp: params= wird an die URL gehängt; aufgezeichnet wird die volle URL
            voll = str(URL(url).extend_query(params))  # gleiche Kodierung wie aiohttp (yarl)
        self.aufrufe.append({"methode": methode, "url": voll, "kopfzeilen": kopfzeilen,
                             "body": body, "params": params})
        passend = [r for r in self._regeln if url.startswith(r[0])]
        if not passend:
            raise AssertionError(f"FakeSitzung: keine Antwort hinterlegt für {url}")
        _, status, json_, daten, fehler, kopf = max(passend, key=lambda r: len(r[0]))
        return _Kontext(_Antwort(status, json_, daten, kopf, voll, methode), fehler)

    def get(self, url, headers=None, params=None, **_):
        return self._anfrage("GET", url, headers, params=params)

    def post(self, url, headers=None, json=None, data=None, params=None, **_):
        return self._anfrage("POST", url, headers, json if json is not None else data, params)

    async def close(self):
        pass


def lade_fixture(name: str):
    """Lädt tests/fixtures/<name>: .json als dict/list, sonst als bytes."""
    pfad = FIXTURES / name
    if pfad.suffix == ".json":
        return json.loads(pfad.read_text(encoding="utf-8"))
    return pfad.read_bytes()


class _KernVertrag:
    """Genaue V6-Signaturen (nur zum Binden der Argumente, kein Verhalten)."""

    def anzeige_daten(self, jetzt): ...
    def status(self, jetzt): ...
    async def speichere_einstellungen(self, teil): ...
    async def setze_geheimnis(self, name, wert): ...
    async def ortssuche(self, text): ...
    async def zeige_abfahrten(self, filter, jetzt): ...
    def ausblenden(self, jetzt): ...
    async def frage_route(self, ziel, zeit, ankunft, heim, jetzt): ...
    def zeige_auswahl(self, orte, jetzt): ...
    def starte_route(self, jetzt): ...
    def beende_route(self, jetzt): ...
    async def warne_fuer(self, linie, zeit, jetzt): ...
    def speichere_favorit(self, name, jetzt): ...
    async def starte_favorit(self, name, jetzt): ...
    def pausiere(self, bis, nur_am): ...
    def bildschirm_an(self, jetzt): ...
    def zeige_einstellungen_qr(self, jetzt): ...
    def neuer_einmal_code(self, jetzt): ...
    def geweckt(self, jetzt): ...


_STANDARD_RUECKGABE = {
    "ortssuche": [], "zeige_abfahrten": [], "frage_route": (None, None),
    "starte_route": False, "beende_route": False, "warne_fuer": False,
    "speichere_favorit": False, "starte_favorit": False, "neuer_einmal_code": "000000",
    "anzeige_daten": {}, "status": {}, "speichere_einstellungen": {},
}


class FakeKern:
    """Zeichnet Aufrufe der V6-Methoden als (name, {argname: wert}) in `aufrufe` auf, egal ob
    positionell oder per Name aufgerufen. Falsche Signatur -> TypeError (der Vertrag wird erzwungen).
    Rückgaben über rueckgaben={"name": wert}; ein Wert, der Exception ist, wird geworfen."""

    def __init__(self, rueckgaben=None, einstellungen=None):
        from wandanzeige.einstellungen import STANDARD
        self.aufrufe = []
        self.rueckgaben = {**copy.deepcopy(_STANDARD_RUECKGABE), **(rueckgaben or {})}
        self.einstellungen = einstellungen if einstellungen is not None else copy.deepcopy(STANDARD)

    def _ruf(self, name, args, kwargs):
        sig = inspect.signature(getattr(_KernVertrag, name))
        gebunden = sig.bind(None, *args, **kwargs).arguments
        gebunden.pop("self")
        self.aufrufe.append((name, dict(gebunden)))
        wert = self.rueckgaben.get(name)
        if isinstance(wert, BaseException):
            raise wert
        return wert

    def __getattr__(self, name):
        stub = getattr(_KernVertrag, name, None)
        if name.startswith("_") or stub is None:
            raise AttributeError(name)
        if inspect.iscoroutinefunction(stub):
            async def lauf(a, k):
                return self._ruf(name, a, k)

            def f(*a, **k):
                inspect.signature(stub).bind(None, *a, **k)  # TypeError sofort, wie bei echten async-Methoden
                return lauf(a, k)
            return inspect.markcoroutinefunction(f)
        return lambda *a, **k: self._ruf(name, a, k)


# --- Vertragsprüfung V3 ---------------------------------------------------
_V3_SCHLUESSEL = {"ansicht", "uhr", "frische", "hinweis", "widgets", "abfahrten",
                  "route", "warnung", "auswahl", "qr", "code"}
_GROESSEN = {"klein", "mittel", "gross"}
_ABSCHNITT = {"art", "linie", "von", "nach", "ab", "an", "status", "status_text"}
_ZEILE = {"linie", "ziel", "art", "zeit", "in_min", "status", "status_text", "gleis"}


def _gleich(was, hat, soll):
    assert set(hat) == set(soll), f"{was}: Schlüssel {sorted(hat)} statt {sorted(soll)}"


def _status(was, wert):
    from wandanzeige.modelle import Status
    assert wert in Status.__members__, f"{was}: status {wert!r} ist kein Status-Name"


def _plan(was, plan):
    _gleich(was, plan, {"losgehen", "abschnitte"})
    for i, a in enumerate(plan["abschnitte"]):
        _gleich(f"{was}.abschnitte[{i}]", a, _ABSCHNITT)
        _status(f"{was}.abschnitte[{i}]", a["status"])


_LAGEN = (None, "sonne", "heiter", "wolken", "regen", "gewitter", "schnee", "hagel", "nebel")


def _zahl(was, wert, von, bis):
    assert isinstance(wert, (int, float)) and not isinstance(wert, bool) and von <= wert <= bis, f"{was}: {wert!r}"


def _himmel_und_wetter(daten):
    # EB5: ab dann Pflicht
    if "himmel" in daten:
        h = daten["himmel"]
        _gleich("himmel", h, {"hoehe", "vormittag", "mond", "finsternis"})
        _zahl("himmel.hoehe", h["hoehe"], -90, 90)
        assert isinstance(h["vormittag"], bool), "himmel.vormittag muss bool sein"
        _zahl("himmel.mond", h["mond"], 0, 1)
        if h["finsternis"] is not None:
            _zahl("himmel.finsternis", h["finsternis"], 0, 1)
    w = daten.get("wetter")
    if w is not None:
        _gleich("wetter", w, {"lage", "temp"})
        assert w["lage"] in _LAGEN, f"wetter.lage {w['lage']!r}"
        if w["temp"] is not None:
            _zahl("wetter.temp", w["temp"], -90, 60)


def pruefe_anzeige_vertrag(daten: dict) -> None:
    """Prüft ein V3-Anzeige-JSON; wirft AssertionError mit klarer Meldung.

    Vertragsnotiz V3: `zeit`, `in_min` (Abfahrten) sowie `ab`, `an` (Pläne) sind Live-Zeiten:
    Ist-Zeit, sonst Soll-Zeit (Echtzeit zuerst, D-06). Der Status steht daneben.
    `losgehen` (Plan und warnung) = losgehzeit(Verbindung, fussweg_min) aus modelle.py. `warnung.plan`
    ist der gerade gültige Plan (bei plan_b_aktiv Plan B ohne den ausgefallenen Abschnitt, der Ausfall
    steht nur im text); warnung.losgehen == plan.losgehen, los_in_min = losgehen minus uhr.zeit.
    warnung.keine_verbindung (A4.4-R25, R28): Plan A ist bekannt geplatzt (Ausfall, Anschluss weg, nicht mehr
    angeboten) und es gibt keinen Plan B; dann sind los_in_min und losgehen null."""
    from wandanzeige.modelle import Ansicht
    _gleich("anzeige", set(daten) - {"himmel", "wetter"}, _V3_SCHLUESSEL)  # EB5: ab dann Pflicht
    _himmel_und_wetter(daten)
    assert daten["ansicht"] in Ansicht.__members__, f"ansicht {daten['ansicht']!r} ist keine Ansicht"
    _gleich("uhr", daten["uhr"], {"zeit", "datum"})
    fr = daten["frische"]
    _gleich("frische", fr, {"stand", "veraltet", "text"})
    assert isinstance(fr["veraltet"], bool), "frische.veraltet muss bool sein"
    assert not fr["veraltet"] or fr["text"], "frische: veraltet ohne text"
    assert daten["hinweis"] is None or isinstance(daten["hinweis"], str), "hinweis"
    for i, w in enumerate(daten["widgets"]):
        _gleich(f"widgets[{i}]", w, {"art", "groesse", "daten"})
        assert w["art"] in ("uhr", "kalender", "todos"), f"widgets[{i}].art {w['art']!r}"
        assert w["groesse"] in _GROESSEN, f"widgets[{i}].groesse {w['groesse']!r}"
        if w["art"] == "kalender":
            _gleich("kalender.daten", w["daten"], {"termine", "legende"})  # legende: D-110 (HA-Q11c), nur Browser
            for t in w["daten"]["termine"]:
                _gleich("kalender.termin", t, {"farbe", "titel", "tag", "zeit"})
            for t in w["daten"]["legende"]:
                _gleich("kalender.legende", t, {"name", "farbe"})
        if w["art"] == "todos":
            for t in w["daten"]["aufgaben"]:
                _gleich("todos.aufgabe", t, {"titel", "faellig"})
    if daten["abfahrten"] is not None:
        _gleich("abfahrten", set(daten["abfahrten"]) - {"los"}, {"filter_text", "zeilen"})  # EB5: los ab dann Pflicht
        los = daten["abfahrten"].get("los")
        if los is not None:
            _gleich("abfahrten.los", los, {"min", "prognose"})
            assert type(los["min"]) is int and isinstance(los["prognose"], bool), f"abfahrten.los {los!r}"
        for i, z in enumerate(daten["abfahrten"]["zeilen"]):
            _gleich(f"abfahrten.zeilen[{i}]", set(z) - {"position"}, _ZEILE)  # EB5: position ab dann Pflicht
            p = z.get("position")
            assert p is None or type(p) is int and 0 <= p <= 4, f"abfahrten.zeilen[{i}].position {p!r}"
            _status(f"abfahrten.zeilen[{i}]", z["status"])
            assert z["art"] in ("zug", "bus"), f"abfahrten.zeilen[{i}].art"
    if daten["route"] is not None:
        r = daten["route"]
        _gleich("route", r, {"ziel", "ankunft_bis", "plan_a", "plan_b", "quelle"})
        _plan("route.plan_a", r["plan_a"])
        if r["plan_b"] is not None:
            _plan("route.plan_b", r["plan_b"])
    if daten["warnung"] is not None:
        w = daten["warnung"]
        _gleich("warnung", w, {"los_in_min", "losgehen", "plan", "plan_b_aktiv", "keine_verbindung", "grund", "text",
                               "danach", "quelle"})
        _plan("warnung.plan", w["plan"])
        kv = w["keine_verbindung"]
        assert isinstance(kv, bool), "warnung.keine_verbindung muss bool sein"
        # grund (D-115, HA-Q21b): genau bei keine_verbindung gesetzt. "ausfall" = Fahrt fällt aus, "anschluss" = Umstieg
        # nicht mehr erreichbar, "weg" = Fahrt nicht mehr angeboten oder nie Verbindungsdaten. Texte: Browser/Pixoo.
        assert w["grund"] in (None, "ausfall", "anschluss", "weg"), f"warnung.grund {w['grund']!r}"
        assert (w["grund"] is not None) == kv, "warnung.grund genau bei keine_verbindung"
        assert not (kv and w["plan_b_aktiv"]), "warnung: keine_verbindung und plan_b_aktiv schließen sich aus"
        assert (w["los_in_min"] is None) == (w["losgehen"] is None) == kv, \
            "warnung: los_in_min und losgehen sind genau bei keine_verbindung null"
        assert isinstance(w["danach"], list), "warnung.danach muss eine Liste sein"
    if daten["auswahl"] is not None:
        _gleich("auswahl", daten["auswahl"], {"frage", "optionen"})
        assert len(daten["auswahl"]["optionen"]) <= 3, "auswahl: höchstens 3 Optionen"
    if daten["qr"] is not None:
        _gleich("qr", daten["qr"], {"url", "svg"})
    assert daten["code"] is None or isinstance(daten["code"], str), "code"


@pytest.fixture
def anzeige_vertrag():
    return pruefe_anzeige_vertrag


@pytest.fixture(name="lade_fixture")
def _lade_fixture_fixture():
    return lade_fixture


@pytest.fixture
def fake_uhr():
    from wandanzeige.modelle import BERLIN
    return FakeUhr(datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN))


@pytest.fixture
def fake_sitzung():
    return FakeSitzung()


@pytest.fixture
def fake_kern():
    return FakeKern()
