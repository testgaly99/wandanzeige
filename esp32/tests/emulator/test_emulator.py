"""geraet/netz.py und die übersetzte Brücke auf der echten Firmware: python -m pytest -m emulator -s

Ein Emulator für alle Tests, der Reihe nach. Alle Server laufen auf diesem Rechner; -s zeigt die Messwerte.
"""
import asyncio
import json
import ssl
import threading
from pathlib import Path

import pytest
from aiohttp import WSMsgType, web

import emu
import netzbruecke
import zertifikate

pytestmark = pytest.mark.emulator
HIER = Path(__file__).resolve().parent
PORT = 5700  # 5700/5701 Emulator, ab 5710 die Server
# Name -> Zertifikat des Servers; jeder Name bekommt einen eigenen Port
FAELLE = {"gut.test": "gut", "zwei.test": "falscher_name", "drei.test": "abgelaufen", "vier.test": "falsche_ca",
          "fuenf.test": "gut", "sechs.test": "gut"}
SCHLUESSEL = "test-token-123"


class Gegenstelle:
    """Läuft in einem eigenen Faden: Testserver mit TLS, Pixoo-Antwort, Worker-Postfach und die PPP-Brücke."""

    def __init__(self, zerts, ziele=None):
        self.schleife = asyncio.new_event_loop()
        threading.Thread(target=self.schleife.run_forever, daemon=True).start()
        self.anfragen, self.antworten, self.pings, self.ws, self.ws_zahl = [], [], 0, None, 0
        self.schluss = False
        self.bruecke = netzbruecke.Bruecke(PORT + 1, ziele or {n: PORT + 10 + i for i, n in enumerate(FAELLE)})
        self.warte(self._server(zerts))

    def warte(self, koroutine, t=60):
        return asyncio.run_coroutine_threadsafe(koroutine, self.schleife).result(t)

    def ende(self):
        """Gibt die Anschlüsse frei: der nächste Test legt seine eigene Gegenstelle auf dieselben."""
        async def zu():
            self.pixoo.close()
            await self.runner.cleanup()
        self.warte(zu())
        self.schleife.call_soon_threadsafe(self.schleife.stop)

    async def _server(self, zerts):
        from test_netz import PIXOO
        app = web.Application()
        app.router.add_get("/pi", self._postfach)
        app.router.add_route("*", "/{rest:.*}", self._abruf)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=0.1)
        await self.runner.setup()
        for i, fall in enumerate(FAELLE.values()):
            k = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            k.load_cert_chain(zerts / (fall + ".pem"))
            await web.TCPSite(self.runner, "127.0.0.1", PORT + 10 + i, ssl_context=k).start()

        async def pixoo(r, w):
            try:
                kopf = await r.readuntil(b"\r\n\r\n")
                await r.readexactly(int(kopf.lower().split(b"content-length: ")[1].split(b"\r")[0]))
            except (asyncio.IncompleteReadError, OSError):  # vom Chip abgebrochen
                w.close()
                return
            w.write(PIXOO)
            await w.drain()
            w.close()
        self.pixoo = await asyncio.start_server(pixoo, "127.0.0.1", PORT + 20)

    async def _abruf(self, request):
        self.anfragen.append((request.host, request.path_qs, request.transport.get_extra_info("peername")[1]))
        self.schluss = self.schluss or request.path == "/schluss"
        if request.path == "/schliesst_gleich":
            asyncio.get_running_loop().call_later(0.3, request.transport.close)
        if request.path == "/reisst_ab":
            request.transport.close()
        n = int(request.query.get("n", 0))
        return web.json_response({"q": request.query.get("q"), "x": "y" * n})

    async def _postfach(self, request):
        if request.headers.get("Authorization") != "Bearer " + SCHLUESSEL:
            return web.Response(status=401)
        ws = web.WebSocketResponse(autoping=False)
        await ws.prepare(request)
        self.ws, self.ws_zahl = ws, self.ws_zahl + 1
        async for n in ws:
            if n.type == WSMsgType.TEXT and n.data == "ping":
                self.pings += 1
                await ws.send_str("pong")
            elif n.type == WSMsgType.TEXT:
                self.antworten.append(json.loads(n.data))
        return ws

    async def befehl(self, nummer):
        await self.ws.send_str(json.dumps({"typ": "befehl", "id": "syn%d" % nummer, "intent": "Syn", "text": "Zug für S9"}))


KOPF = """
import sys, gc, time, json, asyncio, esp32
sys.path[:] = ['/app', '/', '.frozen']
def speicher():
    gc.collect(); gc.collect()
    h = esp32.idf_heap_info(esp32.HEAP_DATA)  # (gesamt, frei, groesster Block, Tiefststand)
    i = [x for x in h if x[0] < 1000000]
    return {'gc_frei': gc.mem_free(), 'gc_belegt': gc.mem_alloc(), 'idf_intern_frei': sum(x[1] for x in i),
            'idf_intern_block': max(x[2] for x in i), 'idf_intern_tiefst': sum(x[3] for x in i), 'idf_frei': sum(x[1] for x in h)}
def zeige(**k):
    print('@@' + json.dumps(k))
seit = lambda t: time.ticks_diff(time.ticks_ms(), t)
"""


class Chip:
    def __init__(self, e):
        self.e = e

    def __call__(self, code, t=120):
        """Führt Code im Chip aus; liefert, was er mit zeige(…) meldet, zusammengelegt."""
        aus = {}
        for zeile in self.e.lauf(code, t).splitlines():
            if zeile.startswith("@@"):
                aus.update(json.loads(zeile[2:]))
            elif zeile.strip():
                print("   chip:", zeile)
        print("\n  ", aus)
        return aus


@pytest.fixture(scope="module")
def emu_zerts(tmp_path_factory):
    """Der Ordner mit den Test-Zertifikaten; überspringt, wenn für den Emulator etwas fehlt."""
    if emu.fehlt():
        pytest.skip("Emulator fehlt (ESP32_EMU): " + ", ".join(emu.fehlt()))
    if not zertifikate.openssl():
        pytest.skip("openssl fehlt: keine Test-Zertifikate möglich")
    return zertifikate.erzeuge(tmp_path_factory.mktemp("zerts"))


@pytest.fixture(scope="module")
def pc(emu_zerts):
    g = Gegenstelle(emu_zerts)
    g.zerts = emu_zerts
    yield g
    g.ende()


@pytest.fixture(scope="module")
def chip(pc, gebaut, tmp_path_factory):
    dateien = {"app/" + p.relative_to(gebaut).as_posix(): p.read_bytes() for p in gebaut.rglob("*") if p.is_file()}
    dateien["app/geraet/wurzeln.pem"] += (pc.zerts / "ca.pem").read_bytes()  # die echten Wurzeln und dazu die Test-CA
    dateien["chip_netz.py"] = (HIER / "chip_netz.py").read_bytes()
    flash = tmp_path_factory.mktemp("flash") / "flash.bin"
    emu.baue_flash(flash, dateien)
    e = emu.Emu(flash, PORT, PORT + 1)
    try:
        pc.warte(pc.bruecke.start())
        e.bereit()
        e.lauf(KOPF)
        c = Chip(e)
        r = c("""import chip_netz
ppp = chip_netz.an()
from geraet import netz
netz.netz_steht = lambda: ppp.ifconfig()[0] != '0.0.0.0'
zeige(jahr_vorher=time.gmtime()[0]); t = time.ticks_ms(); asyncio.run(netz.stelle_uhr())
zeige(jahr=time.gmtime()[0], uhr_und_wurzeln_ms=seit(t), kontext=netz._kontext is not None, start=speicher())""")
        assert r["jahr_vorher"] == 2000 and r["jahr"] >= 2026 and r["kontext"]
        c.start = r["start"]
        yield c
    finally:
        e.ende()
        pc.schleife.call_soon_threadsafe(pc.bruecke.ende)
        print("\n   Leitung:", pc.bruecke.log[-12:], flash.with_suffix(".log").read_text(errors="replace")[-300:])


def test_zertifikate(chip, pc):
    r = chip("""async def f():
    async with netz.ClientSession() as s:
        for name in ('gut', 'zwei', 'drei', 'vier'):
            t = time.ticks_ms()
            try:
                async with s.get('https://%s.test/x' % name, headers={'Authorization': 'geheim'}, params={'q': 'Müll & Co'}) as r:
                    zeige(**{name: (await r.json())['q']})
            except netz.ClientError as e:
                zeige(**{name: str(e)})
            zeige(**{name + '_ms': seit(t)})
asyncio.run(f())""", 300)
    assert r["gut"] == "Müll & Co"
    for name in ("zwei", "drei", "vier"):
        assert r[name].startswith("Verbindung gescheitert (ValueError")  # abgelehnt, nicht nur unerreichbar
    assert [a[0] for a in pc.anfragen] == ["gut.test"]  # die falschen Server sehen keine Anfrage


def test_pixoo(chip):
    r = chip("""async def f():
    async with netz.ClientSession() as s:
        t = time.ticks_ms()
        for i in range(5):
            # Zeitgrenze groß: die nachgebildete serielle Leitung schafft nur rund 9 KB/s
            async with s.post('http://10.64.64.64:%d/divoom_api', json={'Command': 'x', 'PicData': 'A' * 16384}, timeout=60) as r:
                d = await r.json(content_type=None)
        zeige(antwort=d, typ=r.headers.get('content-type'), ms=seit(t) // 5)
asyncio.run(f())""" % (PORT + 20))
    assert r["antwort"] == {"Command": "Draw/ResetHttpGifId", "DeviceId": 1, "ReturnCode": 0}


def test_vom_server_geschlossene_verbindung(chip, pc):
    """Eine beendete ruhende Verbindung wird erkannt, bevor ein POST rausgeht; ein POST geht nie doppelt raus."""
    pc.anfragen.clear()
    r = chip("""async def f():
    aus = []
    async with netz.ClientSession() as s:
        async def ruf(art, pfad):
            try:
                async with getattr(s, art)('https://gut.test/' + pfad) as r: await r.json(); aus.append(r.status)
            except netz.ClientError as e: aus.append(str(e))
        await ruf('get', 'schliesst_gleich'); await asyncio.sleep(2)
        await ruf('post', 'danach'); await ruf('post', 'reisst_ab'); await ruf('get', 'neu'); await ruf('get', 'reisst_ab')
    zeige(aus=aus)
asyncio.run(f())""", 300)
    assert [a if a == 200 else a[:22] for a in r["aus"]] == [200, 200, "Verbindung gescheitert", 200, "Verbindung gescheitert"]
    assert [a[1] for a in pc.anfragen] == ["/schliesst_gleich", "/danach", "/reisst_ab", "/neu", "/reisst_ab", "/reisst_ab"]


def test_geschlossene_verbindung_trotz_nebenarbeit(chip, pc):
    """Der Server beendet die ruhende Verbindung, während ein Handschlag läuft und eine andere Aufgabe rechnet."""
    pc.anfragen.clear()
    r = chip("""async def f():
    async def rechne():
        while True:
            t = time.ticks_ms()
            while seit(t) < 15: pass
            await asyncio.sleep_ms(0)
    async def ruf(s, art, adresse, aus):
        try:
            async with getattr(s, art)(adresse) as r: await r.json(); aus.append(r.status)
        except (netz.ClientError, asyncio.TimeoutError) as e: aus.append(str(e))
    handschlag = []; last = []; lebend = []
    async with netz.ClientSession() as s:
        for liste, mit_last in ((handschlag, False), (last, True)):
            for i in range(6):
                await ruf(s, 'get', 'https://gut.test/schliesst_gleich', [])
                a = asyncio.create_task(rechne()) if mit_last else None
                if mit_last: await asyncio.sleep(1)
                else:
                    await asyncio.sleep_ms(600)
                    async with netz.ClientSession() as neben:
                        h = asyncio.create_task(ruf(neben, 'get', 'https://fuenf.test/neben', []))
                        await asyncio.sleep_ms(100)
                        await ruf(s, 'post', 'https://gut.test/handschlag', liste); await h
                if a: await ruf(s, 'post', 'https://gut.test/last', liste); a.cancel()
        a = asyncio.create_task(rechne())
        for i in range(6): await ruf(s, 'post', 'https://gut.test/lebend', lebend); await asyncio.sleep_ms(100)
        a.cancel()
    zeige(handschlag=handschlag, last=last, lebend=lebend)
asyncio.run(f())""", 500)
    assert r == {"handschlag": [200] * 6, "last": [200] * 6, "lebend": [200] * 6}
    wege = [a[1] for a in pc.anfragen]
    assert [wege.count(w) for w in ("/handschlag", "/last", "/lebend")] == [6, 6, 6]
    assert len({a[2] for a in pc.anfragen if a[1] == "/lebend"}) == 1  # lebende Verbindungen bleiben in Gebrauch


def test_unerreichbar_und_abbruch(chip, pc):
    """Viele Fehlversuche hintereinander dürfen keine Sockets verbrauchen (die Firmware hat nur wenige)."""
    pc.bruecke.sperre = True
    try:
        r = chip("""async def f():
    import socket
    def nummer(): a = socket.socket(); n = a.fileno(); a.close(); return n
    texte = {}; vorher = nummer()
    async with netz.ClientSession() as s:
        for i in range(25):
            try:
                async with s.get('http://10.64.64.64:%d/', timeout=0.3): pass
            except (netz.ClientError, asyncio.TimeoutError) as e:
                n = type(e).__name__ + ' ' + str(e); texte[n] = texte.get(n, 0) + 1
    zeige(fehler=texte, sockets=nummer() - vorher)
asyncio.run(f())""" % (PORT + 20))
    finally:
        pc.bruecke.sperre = False
    assert r["fehler"] == {"TimeoutError ": 25} and r["sockets"] <= 1  # der letzte hängt bis zum nächsten Aufräumen


BRUECKE = """
import logging
from wandanzeige import bruecke
class Horcher(logging.Handler):
    def emit(self, r): print('   ', time.ticks_ms() // 1000, r.message)
bruecke.log.addHandler(Horcher()); bruecke.log.setLevel(logging.INFO)
wechsel = []; befehle = []
async def verarbeite(b):
    befehle.append(b['id']); await asyncio.sleep(0.05); return {'sprache': b['text'], 'ende': True}
async def wachen(p):  # misst, wie lange das Programm am Stück steht (Handschlag rechnen, Namen abfragen)
    while True:
        t = time.ticks_ms(); await asyncio.sleep_ms(20); p[0] = max(p[0], seit(t) - 20)
async def mit_bruecke(ablauf, **k):
    p = [0]; w = asyncio.create_task(wachen(p))
    a = asyncio.create_task(bruecke.verbinde('wss://gut.test/pi', '%s', verarbeite, bei_wechsel=wechsel.append, **k))
    try:
        while True not in wechsel: await asyncio.sleep(0.1)
        async with netz.ClientSession() as s: await ablauf(s)
    finally:
        a.cancel()
        try: await a
        except asyncio.CancelledError: pass
        w.cancel(); zeige(laengster_stillstand_ms=p[0])
""" % SCHLUESSEL


def test_bruecke_und_abrufe_gleichzeitig(chip, pc):
    pc.anfragen.clear()

    async def befehle():
        n = 0
        while pc.ws is None:
            await asyncio.sleep(0.1)
        while not pc.schluss:
            await pc.befehl(n)
            n += 1
            await asyncio.sleep(1)
        return n
    laufend = asyncio.run_coroutine_threadsafe(befehle(), pc.schleife)
    chip(BRUECKE)
    r = chip("""async def f(s):
    zeige(vorher=speicher()); fehler = []; dauer = []
    async def hole(i):
        t = time.ticks_ms()
        try:
            async with s.get('https://gut.test/a', params={'q': i, 'n': 3000}) as r:
                assert (await r.json())['q'] == str(i)
        except Exception as e: fehler.append(type(e).__name__ + ' ' + str(e))
        dauer.append(seit(t))
    for i in range(0, 100, 10): await asyncio.gather(*[hole(i + j) for j in range(10)])
    zeige(fehler=fehler, abrufe=len(dauer), laengster_ms=max(dauer), nachher=speicher())
    for name in ('fuenf', 'sechs'):  # drei Abruf-Verbindungen und die Brücke zugleich
        async with s.get('https://%s.test/voll' % name) as r: await r.json()
    zeige(offen=len(s._leitungen), voll=speicher())
    async with s.get('https://gut.test/schluss') as r: await r.json()  # ab hier schickt der PC keine Befehle mehr
    await asyncio.sleep(5)
asyncio.run(mit_bruecke(f, ping_s=2, pong_frist_s=60))
zeige(wechsel=wechsel, befehle=len(befehle), ende=speicher())""", 900)
    gesendet = laufend.result(30)
    assert r["fehler"] == [] and r["abrufe"] == 100
    assert r["offen"] == 3 and r["voll"]["idf_intern_block"] > 30000  # ein Handschlag braucht zusammenhängenden Speicher
    assert r["wechsel"] == [True] and pc.pings >= 2
    assert len({a[2] for a in pc.anfragen if a[1].startswith("/a?")}) == 1  # alle 100 über dieselbe Verbindung
    assert len(pc.antworten) == r["befehle"] == gesendet >= 3
    assert all(a["sprache"] == "Zug für S9" and a["id"] == "syn%d" % i for i, a in enumerate(pc.antworten))
    assert r["nachher"]["gc_belegt"] - r["vorher"]["gc_belegt"] < 20000


def test_leitung_tot_und_erholung(chip, pc):
    async def ausfall():
        while pc.ws is None or pc.ws.closed:
            await asyncio.sleep(0.1)
        await asyncio.sleep(3)
        pc.bruecke.sperre = True
        await asyncio.sleep(30)
        pc.bruecke.sperre = False
    laufend = asyncio.run_coroutine_threadsafe(ausfall(), pc.schleife)
    r = chip("""wechsel.clear()
async def f(s):
    folge = []; t0 = time.ticks_ms(); gut_danach = 0; laengster = 0
    while seit(t0) < 400000 and gut_danach < 3:
        t = time.ticks_ms()
        try:
            async with s.get('https://gut.test/b', timeout=20 if False in folge else 5) as r: await r.json()
            ok = True
        except (netz.ClientError, asyncio.TimeoutError) as e: ok = False
        laengster = max(laengster, seit(t))
        if not folge or folge[-1] != ok: folge.append(ok); print('Abruf', ok, seit(t0))
        if ok and False in folge and wechsel[-1:] == [True] and False in wechsel: gut_danach += 1
        await asyncio.sleep(0.5)
    zeige(folge=folge, laengster_ms=laengster, dauer_ms=seit(t0), nachher=speicher())
asyncio.run(mit_bruecke(f, ping_s=3, pong_frist_s=10))
zeige(wechsel=wechsel, ende=speicher())""", 600)
    laufend.result(5)
    assert r["wechsel"][:3] == [True, False, True] and r["wechsel"][-1]
    assert False in r["folge"] and r["folge"][-1]
    assert r["laengster_stillstand_ms"] < 10000  # keine Namensabfrage bei toter Leitung


def test_speicher_am_ende(chip):
    ende = chip("wechsel = befehle = None\nzeige(ende=speicher())")["ende"]
    print("   Start", chip.start)
    assert chip.start["idf_intern_frei"] - ende["idf_intern_frei"] < 20000
    assert ende["gc_belegt"] - chip.start["gc_belegt"] < 200000  # die geladene Brücke bleibt
