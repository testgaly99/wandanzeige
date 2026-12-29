"""Die ganze Alexa-Kette mit dem fertigen Abbild: signierte Anfrage -> echter Worker (wrangler, nur lokal) -> verschlüsselte
Verbindung -> Chip -> Antwortsatz und Pixoo-Attrappe; danach die Warnung über Handy, Lampen und Ansage.

    python -m pytest -m emulator tests/emulator/test_kette.py -s     (Ports 5700 bis 5731)
"""
import asyncio
import os
import ssl
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(str(Path(__file__).resolve().parents[3] / "pi" / "tests"))
import emu
import test_e2e_lokal as e2e
from test_dauerlauf import Leser, Welt, abbild
from test_e2e_lokal import netz_waechter_meldet_nichts, waechter_geprueft  # noqa: F401 (Fixtures)
from test_emulator import PORT, emu_zerts  # noqa: F401 (Fixture)
from wandanzeige.modelle import BERLIN

pytestmark = pytest.mark.emulator
ZU_LANGSAM = "Ich zeige es dir auf dem Bildschirm."  # sagt der Worker, wenn der Chip nicht in 6 s antwortet
START = datetime(2027, 3, 1, 11, 54, tzinfo=BERLIN)  # die Beispielverbindung fährt live um 12:19, gewarnt wird 20 Min. vorher


class Kette(Welt):
    """Wie `Welt`, aber hinter worker.test steckt der echte Worker statt des nachgebauten Postfachs."""

    def __init__(self, zerts, worker_port):
        self.worker_port = worker_port
        super().__init__(zerts)
        self.bruecke.ziele["worker.test"] = PORT + 31
        self.bruecke.versatz = START.timestamp() - time.time()

    async def _server(self, zerts):
        await super()._server(zerts)
        k = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        k.load_cert_chain(zerts / "gut.pem")
        self.vorschalter = await asyncio.start_server(self._durch, "127.0.0.1", PORT + 31, ssl=k)

    async def _durch(self, r, w):
        """Nimmt die Verschlüsselung ab und reicht die Bytes unverändert an wrangler weiter (der kann hier nur http)."""
        r2, w2 = await asyncio.open_connection("127.0.0.1", self.worker_port)

        async def pumpe(von, nach):
            try:
                while d := await von.read(65536):
                    nach.write(d)
                    await nach.drain()
            except OSError:
                pass
            finally:
                nach.close()
        await asyncio.gather(pumpe(r, w2), pumpe(r2, w))


def warte_auf(was, frist_s):
    ende = time.time() + frist_s
    while time.time() < ende:
        if ergebnis := was():
            return ergebnis
        time.sleep(0.1)
    return None


def test_alexa_bis_pixoo_und_warnung(waechter_geprueft, emu_zerts, tmp_path):  # noqa: F811
    e2e.pruefe_aufraeumen(waechter_geprueft["aufraeumen"])  # ohne geprüften Wächter kein wrangler
    assert waechter_geprueft["fremd"]["alarme"] >= 1
    u = e2e.Umgebung()
    u.wrangler = e2e.Wrangler(tmp_path, e2e.erzeuge_test_ca_falls_noetig(), e2e.freier_port(), e2e.freier_port())
    welt = chip = leser = None
    bericht, probleme, marken = {}, [], []
    try:
        u.wrangler.starte()
        ohne_chip = u.alexa("ZuegeZeigen")
        assert ohne_chip["http"] == 200 and ohne_chip["antwort"] == e2e.NICHT_ERREICHBAR, ohne_chip
        welt = Kette(emu_zerts, u.wrangler.port)
        flash = tmp_path / "flash.bin"
        abbild(flash, emu_zerts, pi_schluessel=e2e.PI_SCHLUESSEL)
        chip = emu.Emu(flash, PORT, PORT + 1)
        leser = Leser(chip)
        welt.warte(welt.bruecke.start())
        leser.warte("Brücke verbunden", 180)

        def frage(intent, *slots, erwartet="", bilder=None, langsam=False):
            """Stellt die Frage; `bilder`: so viele Einzelbilder hat die Ansicht, die danach auf der Tafel erscheinen muss (1: das
            Ruhebild). Ohne Wetterdaten kommt die neue Ansicht zuerst als ein einziges, stehendes Bild."""
            t = time.time()
            marken.append((t, "Alexa: " + intent))
            a = u.alexa(intent, *slots)
            print(f"\n{intent} {slots}: {a['server_ms']} ms, {a['antwort']!r}")
            assert a["http"] == 200 and a["antwort"] and a["antwort"] != e2e.NICHT_ERREICHBAR, a
            if not (langsam and a["antwort"] == ZU_LANGSAM):  # sonst muss der Satz vom Chip selbst kommen
                assert erwartet in a["antwort"] and a["antwort"] != ZU_LANGSAM, a
            if bilder:
                art = "Ruhebild" if bilder == 1 else "Ansicht"

                def ganz():
                    return [p for p in welt.bilder_seit(t, art) if p[2:4] == (bilder - 1, bilder)]
                assert warte_auf(ganz, 90), "die Ansicht erscheint nicht auf der Tafel"
                erstes = welt.bilder_seit(t, art)[0]
                print(f"   erstes Bild der neuen Ansicht nach {erstes[0] - t:.1f} s (Folge aus {erstes[3]}), "
                      f"alle {bilder} Bilder nach {ganz()[0][0] - t:.1f} s")

        # gleich nach dem Start baut der Chip noch Verbindungen auf: der Worker darf seinen Ersatzsatz sagen, die Tafel muss folgen
        frage("ZuegeZeigen", langsam=True)
        # gleich noch einmal, auch mitten im ersten Abruf: Daten unter 60 s alt (kern._hole_quelle), der Satz kommt vom Chip selbst
        frage("ZuegeZeigen", erwartet="Die nächsten Abfahrten", bilder=8)
        frage("Ausblenden", bilder=1)
        # inzwischen meist über 60 s: neuer Abruf über zwei neue Verbindungen, im Emulator 5,6 bis 7,9 s
        frage("ZuegeZeigen", bilder=8, langsam=True)
        frage("Ausblenden", bilder=1)
        frage("RouteFrage", "ziel=Musterhausen", erwartet="Geh um")
        frage("RouteStarten", erwartet="warne dich")
        assert not [a for a in welt.anfragen if a[1] in ("ntfy.sh", "api-v3.voicemonkey.io")], "Warnung kam zu früh"

        def gewarnt():
            pfade = [(a[1], a[2]) for a in list(welt.anfragen)]
            handy = any(h == "ntfy.sh" for h, _ in pfade)
            lampen, ansage = (("api-v3.voicemonkey.io", p) in pfade for p in ("/trigger", "/announce"))
            return handy and lampen and ansage
        assert warte_auf(gewarnt, 480), [a[1:] for a in welt.anfragen[-20:]]
        um = welt.jetzt().astimezone(BERLIN)
        print(f"Warnung über Handy, Lampen und Ansage, Uhr im Chip {um:%H:%M:%S}")
        assert datetime(2027, 3, 1, 11, 58, 50, tzinfo=BERLIN) <= um <= datetime(2027, 3, 1, 12, 1, tzinfo=BERLIN)
        frage("RouteBeenden")
        text = [z for _, z in leser.zeilen]
        assert sum("Start (Grund" in z for z in text) == 1 and not any("Traceback" in z or "Guru" in z for z in text)
        assert not any(e2e.PI_SCHLUESSEL in z for z in text)
    finally:
        try:
            bericht = u.wrangler.stoppe()
        except Exception as x:
            probleme.append(f"wrangler beenden warf {type(x).__name__}: {x}")
        if leser:
            leser.ende = True
            leser.faden.join(5)
            if ablage := os.environ.get("ESP32_PROTOKOLL"):
                alles = marken + leser.zeilen + [(p[0], f"   Pixoo {p[1:]}") for p in welt.pixoo_log] \
                    + [(a[0], f"   Dienst {a[1]} {a[2]}") for a in welt.anfragen]
                Path(ablage).write_text("\n".join(f"{x[0] - leser.zeilen[0][0]:7.1f} {x[1]}" for x in sorted(alles, key=lambda x: x[0])),
                                        encoding="utf-8", newline="\n")
        if chip:
            chip.ende()
        if welt:
            welt.ende()
        e2e._schlussbericht(SimpleNamespace(wrangler=u.wrangler), bericht, probleme)
