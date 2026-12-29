# Läuft im Chip statt der Zeile in /main.py: dasselbe Programm, aber PPP statt WLAN, dazu Messwerte auf der seriellen Leitung.
import asyncio
import gc
import json
import time

import chip_netz
import esp32

from geraet import main, speicher


class Leitung:
    ppp = None

    def active(self, an):
        pass

    def isconnected(self):
        return self.ppp is not None and self.ppp.isconnected()

    def ifconfig(self):
        return self.ppp.ifconfig()

    def disconnect(self):
        if self.ppp:
            self.ppp.disconnect()

    def connect(self, name, passwort):
        assert (name, passwort) == ("test-netz", "test-pass")
        if self.ppp:
            self.ppp.connect()
        else:
            self.ppp = chip_netz.an()


seit = lambda t: time.ticks_diff(time.ticks_ms(), t)
strecken = {}  # je Aufgabe die Strecken über 200 ms ohne Abgabe


class Gestoppt:
    """Misst jede Strecke, die eine Aufgabe am Stück rechnet."""

    def __init__(self, coro):
        self.coro, self.name = coro, str(coro).split("'")[1] if "'" in str(coro) else str(coro)

    def _miss(self, tu, x):
        t = time.ticks_ms()
        try:
            return tu(x)
        finally:
            d = seit(t)
            if d > 200:
                strecken.setdefault(self.name, []).append(d)

    def send(self, x):
        return self._miss(self.coro.send, x)

    def throw(self, x):
        return self._miss(self.coro.throw, x)

    def close(self):
        self.coro.close()


from asyncio import core

neue_aufgabe = core.create_task
core.create_task = asyncio.create_task = lambda c: neue_aufgabe(Gestoppt(c))


async def messen():
    """Einmal je Minute: freier Speicher und längste Strecken ohne Abgabe je Aufgabe."""
    while True:
        await asyncio.sleep(60)
        t = time.ticks_ms()
        for i in range(10000):  # Maß dafür, wie schnell der Emulator gerade ist
            i % 7
        rechnen = seit(t)
        gc.collect()
        intern = [x for x in esp32.idf_heap_info(esp32.HEAP_DATA) if x[0] < 1000000]
        print("@@" + json.dumps({"gc_frei": gc.mem_free(), "intern": sum(x[1] for x in intern), "block": max(x[2] for x in intern),
                                 "strecken": strecken, "rechnen": rechnen, "gespeichert": speicher.geschrieben}))
        strecken.clear()


echt = main.melde_speicher


async def melden():
    await asyncio.gather(echt(), messen())


main.melde_speicher = melden
from wandanzeige.quellen import kalender

rechne, hole = kalender.termine_async, kalender.hole_ics


async def geholt(sitzung, url):
    t, wie = time.ticks_ms(), "ok"
    try:
        return await hole(sitzung, url)
    except Exception as x:
        wie = str(x)  # im Protokoll des Programms steht nur die Art; die Texte von hole_ics sind ohne Adresse
        raise
    finally:
        print("@H" + json.dumps({"ms": seit(t), "wie": wie}))


async def gemessen(ics, von, tage):
    t = time.ticks_ms()
    ts = await rechne(ics, von, tage)
    print("@K" + json.dumps({"termine": len(ts), "ms": seit(t), "ausgelassen": kalender.ausgelassen}))
    return ts


kalender.termine_async, kalender.hole_ics = gemessen, geholt
main.los(Leitung())
