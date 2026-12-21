"""Tests für die Brücke zum Worker (A1.13), gegen einen lokalen aiohttp-WebSocket-Server auf Port 0."""
import asyncio
import contextlib
import json
import logging

import pytest
from aiohttp import WSMsgType, web

from wandanzeige import bruecke

SCHLUESSEL = "test-token-123"


class FakeWorker:
    """Spielt das Postfach: prüft den Schlüssel, beantwortet "ping" (abschaltbar), schickt Befehle.
    halten_s: Verbindung nach so vielen Sekunden selbst schließen (None = offen lassen)."""

    def __init__(self, schluessel=SCHLUESSEL, pong=True, halten_s=None):
        self.schluessel, self.pong, self.halten_s = schluessel, pong, halten_s
        self.kopfzeilen, self.verbindungen, self.pings = [], 0, 0
        self.ws = None

    async def start(self):
        self.verbunden = asyncio.Event()
        self.empfangen = asyncio.Queue()
        app = web.Application()
        app.router.add_get("/pi", self._handler)
        self.runner = web.AppRunner(app, shutdown_timeout=0.1)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", 0).start()
        self.url = f"ws://127.0.0.1:{self.runner.addresses[0][1]}/pi"

    async def stop(self):
        await self.runner.cleanup()

    async def _handler(self, request):
        self.kopfzeilen.append(request.headers.get("Authorization"))
        if request.headers.get("Authorization") != f"Bearer {self.schluessel}":
            return web.Response(status=401)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.verbindungen += 1
        self.ws = ws
        self.verbunden.set()
        if self.halten_s is not None:
            asyncio.get_running_loop().call_later(self.halten_s, lambda: asyncio.ensure_future(ws.close()))
        async for nachricht in ws:
            if nachricht.type != WSMsgType.TEXT:
                continue
            if nachricht.data == "ping":
                self.pings += 1
                if self.pong:
                    await ws.send_str("pong")
            else:
                await self.empfangen.put(json.loads(nachricht.data))
        return ws


async def _bis(bedingung, frist=5.0):
    async def warte():
        while not bedingung():
            await asyncio.sleep(0.005)
    await asyncio.wait_for(warte(), frist)


def _laufe(worker, verarbeite, ablauf, **zeiten):
    """Startet FakeWorker und Brücke, führt `ablauf(worker)` aus und räumt danach auf."""
    async def haupt():
        await worker.start()
        aufgabe = asyncio.create_task(bruecke.verbinde(worker.url, SCHLUESSEL, verarbeite, **zeiten))
        try:
            return await asyncio.wait_for(ablauf(worker), 5)
        finally:
            aufgabe.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await aufgabe
            await worker.stop()
    return asyncio.run(haupt())


async def _nie(befehl):
    raise AssertionError(f"verarbeite unerwartet aufgerufen: {befehl}")


@pytest.fixture
def wartezeiten(monkeypatch):
    """Zeichnet die Versuchszähler auf und wartet nur 10 ms statt 1, 2, 4 … Sekunden."""
    versuche = []

    def schnell(versuch, hoechstens=60.0):
        versuche.append(versuch)
        return 0.01
    monkeypatch.setattr(bruecke, "wartezeit", schnell)
    return versuche


def test_wartezeit_waechst_und_deckelt_bei_60():
    assert [bruecke.wartezeit(v) for v in range(8)] == [1, 2, 4, 8, 16, 32, 60, 60]
    assert bruecke.wartezeit(1_000_000) == 60  # kein Überlauf nach langem Ausfall
    assert bruecke.wartezeit(3, hoechstens=5) == 5


def test_antwort_traegt_dieselbe_id(lade_fixture):
    befehl = lade_fixture("vertrag/befehl_route.json")
    erhalten = []

    async def verarbeite(b):
        erhalten.append(b)
        return {"typ": "antwort", "id": "falsche-id", "sprache": "Geh um 12:09 los.", "ende": False}

    async def ablauf(w):
        await w.verbunden.wait()
        await w.ws.send_str(json.dumps(befehl))
        return await w.empfangen.get()

    w = FakeWorker()
    antwort = _laufe(w, verarbeite, ablauf)
    assert antwort == {"typ": "antwort", "id": "syn_b2", "sprache": "Geh um 12:09 los.", "ende": False}
    assert erhalten == [befehl]
    assert w.kopfzeilen == [f"Bearer {SCHLUESSEL}"]


def test_kaputte_nachricht_wird_ignoriert(lade_fixture):
    befehl = lade_fixture("vertrag/befehl_abfahrten.json")
    erhalten = []

    async def verarbeite(b):
        erhalten.append(b)
        return {"typ": "antwort", "id": b["id"], "sprache": "Keine Busse.", "ende": True}

    async def ablauf(w):
        await w.verbunden.wait()
        for kaputt in ["kein json", "null", "[1, 2]", "{}", '{"typ": "befehl"}', '{"typ": "befehl", "id": 7}',
                       '{"typ": "antwort", "id": "syn_b1", "sprache": "x", "ende": true}', "pong-nicht"]:
            await w.ws.send_str(kaputt)
        await w.ws.send_bytes(b"\x00\x01")
        await w.ws.send_str(json.dumps(befehl))
        antwort = await w.empfangen.get()
        await asyncio.sleep(0.05)  # Zeit für etwaige falsche Antworten
        return antwort, w.empfangen.qsize()

    w = FakeWorker()
    antwort, weitere = _laufe(w, verarbeite, ablauf)
    assert antwort["id"] == "syn_b1"
    assert weitere == 0
    assert erhalten == [befehl]
    assert w.verbindungen == 1  # Verbindung blieb bestehen


@pytest.mark.parametrize("ergebnis", [RuntimeError("kaputt"), None, {"sprache": 5, "ende": True},
                                      {"sprache": "ok"}])
def test_fehler_in_verarbeite_gibt_ersatzantwort(lade_fixture, ergebnis):
    befehl = lade_fixture("vertrag/befehl_abfahrten.json")

    async def verarbeite(b):
        if isinstance(ergebnis, Exception):
            raise ergebnis
        return ergebnis

    async def ablauf(w):
        await w.verbunden.wait()
        await w.ws.send_str(json.dumps(befehl))
        return await w.empfangen.get()

    antwort = _laufe(FakeWorker(), verarbeite, ablauf)
    assert antwort == {"typ": "antwort", "id": "syn_b1", "sprache": bruecke.FEHLER_TEXT, "ende": True}


def test_ping_ohne_pong_verbindet_neu(wartezeiten):
    async def ablauf(w):
        await _bis(lambda: w.verbindungen >= 2)
        return w.pings

    w = FakeWorker(pong=False)
    pings = _laufe(w, _nie, ablauf, ping_s=0.05, pong_frist_s=0.1)
    assert pings >= 1
    assert w.verbindungen >= 2


def test_pong_haelt_verbindung(wartezeiten):
    async def ablauf(w):
        await _bis(lambda: w.pings >= 10)  # dauert länger als die Pong-Frist

    w = FakeWorker(pong=True)
    _laufe(w, _nie, ablauf, ping_s=0.02, pong_frist_s=0.1)
    assert w.verbindungen == 1
    assert wartezeiten == []


def test_abbruch_verbindet_neu_mit_wachsender_wartezeit(wartezeiten):
    async def ablauf(w):
        await _bis(lambda: len(wartezeiten) >= 4)

    w = FakeWorker(halten_s=0)  # schließt sofort
    _laufe(w, _nie, ablauf)
    assert wartezeiten[:4] == [0, 1, 2, 3]  # 1 → 2 → 4 → 8 s
    assert w.verbindungen >= 4


def test_stabile_verbindung_beginnt_wieder_bei_1_s(wartezeiten):
    async def ablauf(w):
        await _bis(lambda: len(wartezeiten) >= 3)

    w = FakeWorker(halten_s=0.12)  # hält länger als ein Ping-Abstand
    _laufe(w, _nie, ablauf, ping_s=0.05, pong_frist_s=1.0)
    assert wartezeiten[:3] == [0, 0, 0]


def test_falscher_schluessel_wartet_und_loggt_keinen_schluessel(wartezeiten, caplog):
    async def ablauf(w):
        await _bis(lambda: len(wartezeiten) >= 3)

    w = FakeWorker(schluessel="anderer-test-token")
    with caplog.at_level(logging.DEBUG):
        _laufe(w, _nie, ablauf)
    assert wartezeiten[:3] == [0, 1, 2]
    assert w.verbindungen == 0
    assert "401" in caplog.text
    assert SCHLUESSEL not in caplog.text


def test_bei_wechsel_meldet_verbunden_getrennt_verbunden(wartezeiten):
    wechsel = []

    async def ablauf(w):
        await _bis(lambda: len(wechsel) >= 3)

    w = FakeWorker(halten_s=0)  # schließt sofort, die Brücke verbindet neu
    _laufe(w, _nie, ablauf, bei_wechsel=wechsel.append)
    assert wechsel[:3] == [True, False, True]
    assert all(a != b for a, b in zip(wechsel, wechsel[1:]))  # nie zweimal derselbe Zustand


def test_bei_wechsel_meldet_fehlversuche_nur_einmal(wartezeiten):
    wechsel = []

    async def ablauf(w):
        await _bis(lambda: len(wartezeiten) >= 3)

    w = FakeWorker(schluessel="anderer-test-token")  # 401: nie verbunden
    _laufe(w, _nie, ablauf, bei_wechsel=wechsel.append)
    assert wechsel == [False]


def test_werfender_rueckruf_stoppt_bruecke_nicht(wartezeiten, lade_fixture):
    befehl = lade_fixture("vertrag/befehl_abfahrten.json")
    aufrufe = []

    def wirft(verbunden):
        aufrufe.append(verbunden)
        raise RuntimeError("Rückruf kaputt")

    async def verarbeite(b):
        return {"typ": "antwort", "id": b["id"], "sprache": "ok", "ende": True}

    async def mit_befehl(w):
        await w.verbunden.wait()
        await w.ws.send_str(json.dumps(befehl))
        return await w.empfangen.get()

    offen = FakeWorker()
    assert _laufe(offen, verarbeite, mit_befehl, bei_wechsel=wirft)["id"] == "syn_b1"
    assert offen.verbindungen == 1  # die Ausnahme beim True-Aufruf trennt nicht

    async def drei_verbindungen(w):
        await _bis(lambda: w.verbindungen >= 3)

    _laufe(FakeWorker(halten_s=0), _nie, drei_verbindungen, bei_wechsel=wirft)
    assert False in aufrufe  # auch die Ausnahme beim False-Aufruf hält das Neuverbinden nicht auf


@pytest.mark.parametrize("url", ["ws://beispiel.invalid/pi", "http://127.0.0.1/pi", "https://beispiel.invalid/pi",
                                 "wss:///pi", "beispiel.invalid/pi"])
def test_unsichere_url_wird_abgelehnt(url):
    with pytest.raises(ValueError):
        asyncio.run(bruecke.verbinde(url, SCHLUESSEL, _nie))


def test_leerer_schluessel_wird_abgelehnt():
    with pytest.raises(ValueError):
        asyncio.run(bruecke.verbinde("ws://127.0.0.1:9/pi", "", _nie))


@pytest.mark.parametrize("url", ["wss://beispiel.invalid/pi", "ws://127.0.0.1:8787/pi", "ws://[::1]:8787/pi",
                                 "ws://localhost:8787/pi"])
def test_sichere_oder_lokale_url_ist_erlaubt(url):
    bruecke.pruefe_url(url)  # wirft nicht
