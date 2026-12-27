"""Netz für den ESP32: Abrufe (HTTP/1.1) und WebSocket über geprüfte Verschlüsselung, ohne fremde Bibliothek.

Bildet genau den Ausschnitt von aiohttp nach, den wandanzeige benutzt. Läuft unverändert in CPython und MicroPython,
damit die Tests am PC gegen lokale Server laufen. Fehlertexte nennen nie Adresse, Kopfzeilen oder Inhalte: Kalender-
Adresse, ntfy-Thema und Tokens sind geheim.
"""
import asyncio
import binascii
import gc
import hashlib
import json as _json
import os
import struct
import sys
import time
from ipaddress import ip_address
from urllib.parse import urlsplit

MP = sys.implementation.name == "micropython"
WURZELN = __file__[:-len("netz.py")] + "wurzeln.pem"
FRIST_S = 60  # ohne eigene Angabe des Aufrufers
SENDEFRIST_S = 10  # WebSocket: so lange darf eine Nachricht im Sendepuffer hängen
MAX_LEITUNGEN = 3  # verschlüsselte je Sitzung: jede kostet knappen internen Speicher
RUHE_MS = 240000  # länger ungenutzte Verbindungen verwirft der Router oft still, ein Abruf liefe in die Zeitgrenze
NAMEN_MS = 600000
FEHLSCHLAG_MS = 60000  # so lange wird ein Name nach einer erfolglosen Abfrage nicht wieder gefragt
MAX_KOPF = 16 * 1024
MAX_KOERPER = 2 * 1024 * 1024
MAX_NACHRICHT = 64 * 1024
MAX_WEITER = 5
_BUCHSTABEN = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~"
_IN_ADRESSE = _BUCHSTABEN + "%/?:@!$&'()*+,;=[]"

netz_steht = None  # Funktion ohne Argument: steht das WLAN? Setzt der Start; None = nicht prüfen
_kontext = None  # ein SSL-Kontext für alles: die Wurzeln zu laden dauert über eine Sekunde
_namen = {}  # Name -> (IP oder None, Zeitpunkt); getaddrinfo hält auf dem ESP32 das ganze Programm an


class ClientError(Exception):
    pass


class WSServerHandshakeError(ClientError):
    def __init__(self, status):
        super().__init__("HTTP %d" % status)
        self.status = status


class WSMsgType:
    TEXT = 1
    BINARY = 2


def ClientTimeout(total):
    return total


# --- Uhr ---------------------------------------------------------------------------------------------
def _ms():
    return time.ticks_ms() if MP else time.monotonic_ns() // 1000000


def _seit(ms):
    return time.ticks_diff(time.ticks_ms(), ms) if MP else _ms() - ms


async def stelle_uhr():
    """Vor dem ersten Abruf: ohne richtige Uhrzeit gilt kein Zertifikat. Kehrt erst zurück, wenn die Uhr
    stimmt, und lädt dann schon die Wurzeln, damit der erste Alexa-Befehl nicht darauf wartet."""
    import ntptime
    ntptime.timeout = 2  # settime hält das Programm an
    warte = 1
    while True:
        if netz_steht is None or netz_steht():
            try:
                ntptime.settime()
                break
            except (OSError, ValueError):  # ValueError: verstümmelte Antwort
                pass
        await asyncio.sleep(warte)
        warte = min(warte * 2, 60)
    _ssl_kontext()


# --- Verbindung --------------------------------------------------------------------------------------
async def _frist(aufgabe, ms):
    """Wartet höchstens `ms`. Aus jedem Netzfehler wird ein ClientError ohne Einzelheiten; geworfen wird außerhalb
    des except, sonst hinge der ursprüngliche Fehler samt Adresse daran."""
    try:
        return await asyncio.wait_for(aufgabe, max(ms, 0) / 1000)
    except asyncio.TimeoutError:
        fehler = asyncio.TimeoutError()
    except (OSError, ValueError, EOFError) as e:  # ValueError: auch „Zertifikat abgelehnt“ in MicroPython
        nummer = e.args[0] if e.args and isinstance(e.args[0], int) else ""
        fehler = ClientError("Verbindung gescheitert (%s %s)" % (type(e).__name__, nummer))
    raise fehler


def _ssl_kontext():
    global _kontext
    if _kontext is None:
        import ssl
        with open(WURZELN, "rb") as f:
            pem = f.read()
        k = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # prüft auch den Rechnernamen
        k.verify_mode = ssl.CERT_REQUIRED
        k.load_verify_locations(cadata=pem + b"\0" if MP else pem.decode())
        _kontext = k
    return _kontext


def _ip(name):
    import socket
    ip, wann = _namen.get(name, (None, None))
    if wann is None or not 0 <= _seit(wann) < (NAMEN_MS if ip else FEHLSCHLAG_MS):
        try:
            ip = socket.getaddrinfo(name, 443, socket.AF_INET, socket.SOCK_STREAM)[0][-1][0]
        except OSError:
            pass  # Internet weg: die alte Adresse gilt weiter, sonst hielte jeder Versuch wieder das Programm an
        _namen[name] = ip, _ms()
    if not ip:
        raise ClientError("Name nicht gefunden")
    return ip


class _Leitung:
    """Eine Verbindung zu `ziel` (verschlüsselt, Name, Port) mit eigenem Lesepuffer."""

    def __init__(self, ziel):
        self.ziel, self.belegt, self.seit = ziel, True, 0
        self.r = self.w = None
        self.puffer = b""

    async def oeffne(self):
        tls, name, port = self.ziel
        if netz_steht is not None and not netz_steht():
            raise ClientError("kein Netz")
        self.puffer = b""
        self.r, self.w = await asyncio.open_connection(_ip(name), port, ssl=_ssl_kontext() if tls else None,
                                                       server_hostname=name if tls else None)

    def lebt(self):
        """Kann die ruhende Verbindung noch benutzt werden? Hat der Server sie beendet, gibt es etwas zu lesen.
        Ohne Warten: mit wait_for liefe die Frist ab, während eine andere Aufgabe rechnet, und das Ende bliebe unbemerkt."""
        if not self.w:
            return False
        if not self.puffer and 0 <= _seit(self.seit) < RUHE_MS:
            try:
                if (self.r.s.read(1) is None) if MP else not (self.r.at_eof() or self.r.exception()):
                    return True
            except (OSError, ValueError):
                pass
        self.zu()
        return False

    def zu(self):
        w, self.w = self.w, None
        if w:
            w.close()
            if MP:  # dort tut close() nichts
                w.s.close()
        elif MP:
            gc.collect()  # Aufbau abgebrochen: den Socket von open_connection schließt nur der Sammler, es gibt zehn

    async def sende(self, daten):
        if not self.w:  # inzwischen getrennt
            raise ClientError("Verbindung geschlossen")
        self.w.write(daten)
        await self.w.drain()

    async def stueck(self, n):
        """Was da ist, höchstens n Bytes; b"" am Ende der Verbindung."""
        if not self.puffer:
            return await self.r.read(min(n, 4096))
        d, self.puffer = self.puffer[:n], self.puffer[n:]
        return d

    async def genau(self, n):
        teile = []
        while n:
            d = await self.stueck(n)
            if not d:
                raise EOFError
            teile.append(d)
            n -= len(d)
        return b"".join(teile)

    async def bis(self, ende, hoechstens):
        """Alles vor `ende`, höchstens so viele Bytes."""
        while True:
            i = self.puffer.find(ende)
            if (len(self.puffer) if i < 0 else i) > hoechstens:
                raise ClientError("Antwort fehlerhaft: Kopf zu lang")
            if i >= 0:
                d, self.puffer = self.puffer[:i], self.puffer[i + len(ende):]
                return d
            d = await self.r.read(1024)
            if not d:
                raise EOFError
            self.puffer += d


# --- Anfrage und Kopfzeilen --------------------------------------------------------------------------
class _Kopfzeilen(dict):
    """Schlüssel klein geschrieben, get() ohne Groß/Klein."""

    def get(self, name, sonst=None):
        name = name.lower()
        return self[name] if name in self else sonst


def _prozent(text, frei):
    return "".join(chr(b) if chr(b) in frei else "%%%02X" % b for b in str(text).encode())


def _zerlege(url, schema, params=None):
    """(ziel, Pfad mit Abfrage). Unverschlüsselt nur zu privaten Adressen."""
    try:
        t = urlsplit(url)
        name, port = t.hostname, t.port
        klar = t.scheme == schema
        if t.scheme not in (schema, schema + "s") or not name or "@" in t.netloc \
                or any(z not in _BUCHSTABEN for z in name) or (klar and not ip_address(name).is_private):
            name = None
    except ValueError:
        name = None
    if not name:
        raise ClientError("Adresse nicht erlaubt")
    abfrage = [_prozent(t.query, _IN_ADRESSE)] if t.query else []
    abfrage += [_prozent(k, _BUCHSTABEN) + "=" + _prozent(w, _BUCHSTABEN) for k, w in (params or {}).items()]
    pfad = (_prozent(t.path, _IN_ADRESSE) or "/") + ("?" + "&".join(abfrage) if abfrage else "")
    return (not klar, name, port or (80 if klar else 443)), pfad


def _kopf(methode, ziel, pfad, vorgabe, eigene):
    """Der Kopf der Anfrage; eigene Kopfzeilen ersetzen die Vorgabe."""
    tls, name, port = ziel
    eigen = [n.lower() for n in eigene]
    zeilen = [("Host", name if port == (443 if tls else 80) else "%s:%d" % (name, port)), ("User-Agent", "wandanzeige")]
    zeilen = [z for z in zeilen + vorgabe if z[0].lower() not in eigen] + list(eigene.items())
    if any(ord(z) < 32 or ord(z) == 127 for n, w in zeilen for z in n + w):
        raise ClientError("Steuerzeichen in einer Kopfzeile")
    return ("%s %s HTTP/1.1\r\n" % (methode, pfad) + "".join("%s: %s\r\n" % z for z in zeilen) + "\r\n").encode()


async def _lies_kopf(v):
    """(HTTP-Fassung, Status, Kopfzeilen) der nächsten Antwort; Zwischenmeldungen (1xx) werden überlesen."""
    while True:
        kopf = await v.bis(b"\r\n\r\n", MAX_KOPF)
        try:
            kopf = kopf.decode()
        except ValueError:  # Umlaute im alten Zeichensatz: braucht hier niemand
            kopf = bytes(b if b < 128 else 63 for b in kopf).decode()
        zeilen = kopf.split("\r\n")
        teile = zeilen[0].split(" ")
        if not teile[0].startswith("HTTP/1.") or len(teile) < 2 or len(teile[1]) != 3 or not teile[1].isdigit():
            raise ValueError
        status = int(teile[1])
        if status >= 200 or status == 101:
            break
    kopfzeilen = _Kopfzeilen()
    for z in zeilen[1:]:
        name, _, wert = z.partition(":")
        name, wert = name.lower(), wert.strip()
        kopfzeilen[name] = kopfzeilen[name] + ", " + wert if name in kopfzeilen else wert
    return teile[0], status, kopfzeilen


def _ein_zeichen(x):
    """MicroPython lässt die zwei Hälften eines Emoji (\\ud83d\\ude00) getrennt: zu einem Zeichen zusammensetzen."""
    if isinstance(x, list):
        return [_ein_zeichen(y) for y in x]
    if isinstance(x, dict):
        return {_ein_zeichen(k): _ein_zeichen(y) for k, y in x.items()}
    if not isinstance(x, str):
        return x
    aus, hoch = [], 0
    for z in x:
        n = ord(z)
        if hoch and 0xDC00 <= n < 0xE000:
            aus[-1] = chr(0x10000 + ((hoch - 0xD800) << 10) + n - 0xDC00)
        else:
            aus.append(z)
        hoch = n if 0xD800 <= n < 0xDC00 else 0
    return "".join(aus)


def _lies_json(roh):
    d = _json.loads(roh)
    return _ein_zeichen(d) if MP and (b"\\ud" in roh or b"\\uD" in roh) else d


# --- Abrufe ------------------------------------------------------------------------------------------
class ClientSession:
    """Hält Verbindungen offen, weil der Aufbau einer verschlüsselten Verbindung den ESP32 Sekunden kostet."""

    def __init__(self):
        self._leitungen = []  # am längsten ungenutzte zuerst
        self._wechsel = asyncio.Event()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.close()

    async def close(self):
        for v in list(self._leitungen):
            self._gib(v, False)

    def get(self, url, headers=None, params=None, timeout=None):
        return Antwort(self, "GET", url, headers, params, [], b"", timeout, True)

    def post(self, url, headers=None, json=None, data=None, timeout=None, allow_redirects=True):
        art = "application/json"
        if json is not None:
            data = _json.dumps(json)
        elif isinstance(data, str):
            art = "text/plain; charset=utf-8"
        else:
            art = "application/octet-stream"
        data = data.encode() if isinstance(data, str) else data or b""
        vorgabe = [("Content-Type", art), ("Content-Length", str(len(data)))]
        return Antwort(self, "POST", url, headers, None, vorgabe, data, timeout, allow_redirects)

    def ws_connect(self, url, headers=None):
        return WebSocket(url, headers)

    async def _nimm(self, ziel):
        """Je Ziel höchstens eine Verbindung, verschlüsselte höchstens MAX_LEITUNGEN; sonst warten, bis eine frei wird."""
        while True:
            gleiche = [v for v in self._leitungen if v.ziel == ziel]
            if gleiche:
                if not gleiche[0].belegt:
                    gleiche[0].belegt = True
                    return gleiche[0]
            else:
                tls = [v for v in self._leitungen if v.ziel[0]] if ziel[0] else []
                frei = [v for v in tls if not v.belegt]
                if len(tls) < MAX_LEITUNGEN or frei:
                    if len(tls) >= MAX_LEITUNGEN:
                        self._gib(frei[0], False)
                    v = _Leitung(ziel)
                    self._leitungen.append(v)
                    return v
            await self._wechsel.wait()

    def _gib(self, v, weiter):
        """Zurück in den Vorrat oder schließen."""
        weiter = weiter and v in self._leitungen  # sonst wurde die Sitzung inzwischen geschlossen
        if v in self._leitungen:
            self._leitungen.remove(v)
        if weiter:
            self._leitungen.append(v)
            v.belegt, v.seit = False, _ms()
        else:
            v.zu()
        alt, self._wechsel = self._wechsel, asyncio.Event()
        alt.set()


class Antwort:
    """Ein Abruf: `async with` schickt ihn los, danach status, headers, json() oder content.iter_chunked(n)."""

    def __init__(self, sitzung, methode, url, headers, params, vorgabe, koerper, timeout, folgen):
        self._sitzung, self._methode, self._url, self._params = sitzung, methode, url, params
        self._eigene, self._vorgabe, self._koerper, self._folgen = headers or {}, vorgabe, koerper, folgen
        self._ms = int((FRIST_S if timeout is None else timeout) * 1000)
        self._v = None
        self.content = self

    async def __aenter__(self):
        self._start = _ms()
        try:
            await _frist(self._los(), self._rest_ms())
        except BaseException:
            self._ende(False)
            raise
        return self

    async def __aexit__(self, *_):
        self._ende(self._fertig and self._weiter)

    def _rest_ms(self):
        return self._ms - _seit(self._start)

    def _ende(self, weiter):
        v, self._v = self._v, None
        if v:
            self._sitzung._gib(v, weiter)

    async def _los(self):
        for _ in range(MAX_WEITER + 1):
            await self._abruf()
            ort = self.headers.get("Location")
            if self.status not in (301, 302, 303, 307, 308) or not ort or not self._folgen:
                return
            # Nur ein GET ohne Schlüssel darf weiter; ein POST ginge womöglich doppelt raus
            if self._methode != "GET" or any(n.lower() not in ("user-agent", "accept") for n in self._eigene):
                break
            self._ende(False)
            tls, name, port = self._ziel
            if ort.startswith("/") and not ort.startswith("//"):
                ort = "%s://%s:%d%s" % ("https" if tls else "http", name, port, ort)
            if tls and not ort.lower().startswith("https://"):
                break
            self._url, self._params = ort, None
        raise ClientError("Weiterleitung abgelehnt")

    async def _abruf(self):
        self._ziel, pfad = _zerlege(self._url, "http", self._params)
        roh = _kopf(self._methode, self._ziel, pfad, [("Accept", "*/*"), ("Accept-Encoding", "identity")] + self._vorgabe,
                    self._eigene) + self._koerper
        v = self._v = await self._sitzung._nimm(self._ziel)
        alt = v.lebt()
        while True:
            try:
                if not alt:
                    await v.oeffne()
                await v.sende(roh)
                fassung, self.status, self.headers = await _lies_kopf(v)
                break
            except (OSError, ValueError, EOFError):
                # Nur ein GET auf einer wiederverwendeten Verbindung darf noch einmal, und nur einmal;
                # nicht im Vorrat: die Sitzung wurde inzwischen geschlossen
                if not alt or self._methode != "GET" or v.puffer or v not in self._sitzung._leitungen:
                    raise
            v.zu()
            alt = False
        self._lies_laenge(fassung)

    def _lies_laenge(self, fassung):
        """Wie endet der Inhalt? Zerstückelt, nach Content-Length oder wenn der Server schließt."""
        laenge = self.headers.get("Content-Length")
        self._stueckweise = "chunked" in self.headers.get("Transfer-Encoding", "").lower()
        self._weiter = fassung == "HTTP/1.1" and "close" not in self.headers.get("Connection", "").lower()
        self._rest = 0
        if self.status == 101:
            raise ValueError
        if self.status in (204, 304):
            self._stueckweise, laenge = False, "0"
        if not self._stueckweise:
            if laenge is None:
                self._rest = None
            elif laenge.isdigit():
                self._rest = int(laenge)
            else:
                raise ValueError
        self._fertig = self._rest == 0 and not self._stueckweise

    async def _stueck(self, n):
        """Das nächste Stück des Inhalts, höchstens n Bytes; b"" am Ende."""
        v = self._v
        if self._fertig:
            return b""
        if self._stueckweise and not self._rest:
            groesse = (await v.bis(b"\r\n", 1024)).split(b";")[0].strip().decode()
            if not 0 < len(groesse) < 9 or any(z not in "0123456789abcdefABCDEF" for z in groesse):
                raise ValueError
            self._rest = int(groesse, 16)
            if not self._rest:
                self._weiter = not await v.bis(b"\r\n", 1024) and self._weiter  # mit Nachspann: lieber schließen
                self._fertig = True
                return b""
        d = await v.stueck(n if self._rest is None else min(n, self._rest))
        if self._rest is None:
            self._fertig = not d
            return d
        if not d:
            raise EOFError
        self._rest -= len(d)
        if not self._rest:
            if self._stueckweise:
                if await v.bis(b"\r\n", 1):
                    raise ValueError
            else:
                self._fertig = True
        return d

    async def _alles(self):
        teile, summe = [], self._rest or 0
        if summe <= MAX_KOERPER:
            summe = 0
            while summe <= MAX_KOERPER:
                d = await self._stueck(4096)
                if not d:
                    return b"".join(teile)
                teile.append(d)
                summe += len(d)
        raise ClientError("Antwort zu groß")

    async def json(self, content_type=None):
        return _lies_json(await _frist(self._alles(), self._rest_ms()))

    def raise_for_status(self):
        if self.status >= 400:
            raise ClientError("HTTP %d" % self.status)

    def iter_chunked(self, n):
        return _Strom(self, n)


class _Strom:  # MicroPython kennt kein yield in async def
    def __init__(self, antwort, n):
        self.antwort, self.n = antwort, n

    def __aiter__(self):
        return self

    async def __anext__(self):
        a = self.antwort
        d = await _frist(a._stueck(self.n), a._rest_ms())
        if not d:
            raise StopAsyncIteration
        return d


# --- WebSocket (RFC 6455) ----------------------------------------------------------------------------
class Nachricht:
    def __init__(self, type, data):
        self.type, self.data = type, data


class WebSocket:
    """Verbindung außerhalb des Vorrats; endet mit `async with`. Nachrichten kommen per `async for`."""

    def __init__(self, url, headers):
        self._url, self._eigene = url, headers or {}
        self._v = None
        self._sperre = asyncio.Lock()  # Stream verliert dort Daten, wenn zwei Aufgaben zugleich schreiben

    async def __aenter__(self):
        try:
            await _frist(self._handschlag(), FRIST_S * 1000)
        except BaseException:
            self._trenne()
            raise
        return self

    async def __aexit__(self, *_):
        await self.close()

    def _trenne(self):
        v, self._v = self._v, None
        if v:
            v.zu()

    async def _handschlag(self):
        ziel, pfad = _zerlege(self._url, "ws")
        schluessel = binascii.b2a_base64(os.urandom(16)).strip().decode()
        roh = _kopf("GET", ziel, pfad, [("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Sec-WebSocket-Version", "13"),
                                        ("Sec-WebSocket-Key", schluessel)], self._eigene)
        v = self._v = _Leitung(ziel)
        await v.oeffne()
        await v.sende(roh)
        _, status, kopf = await _lies_kopf(v)
        if status != 101:
            raise WSServerHandshakeError(status)
        soll = hashlib.sha1((schluessel + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        if kopf.get("Upgrade", "").lower() != "websocket" or "upgrade" not in kopf.get("Connection", "").lower() \
                or kopf.get("Sec-WebSocket-Accept") != binascii.b2a_base64(soll).strip().decode():
            raise ClientError("WebSocket-Handschlag ungültig")

    async def _rahmen(self, art, daten):
        v = self._v
        if v is None:
            raise ClientError("Verbindung geschlossen")
        n, maske = len(daten), os.urandom(4)
        laenge = bytes([128 | n]) if n < 126 else b"\xfe" + struct.pack(">H", n) if n < 65536 else b"\xff" + struct.pack(">Q", n)
        roh = bytes([128 | art]) + laenge + maske + bytes(b ^ maske[i & 3] for i, b in enumerate(daten))

        async def senden():
            async with self._sperre:
                await v.sende(roh)
        try:
            await _frist(senden(), SENDEFRIST_S * 1000)
        except BaseException:  # ein halber Rahmen macht die Verbindung unbrauchbar
            self._trenne()
            raise

    async def send_str(self, text):
        await self._rahmen(1, text.encode())

    async def send_json(self, daten):
        await self.send_str(_json.dumps(daten))

    async def close(self, grund=1000):
        v = self._v
        if v:
            try:
                await _frist(self._rahmen(8, struct.pack(">H", grund)), 1000)
            except (ClientError, asyncio.TimeoutError):
                pass
            finally:
                self._trenne()

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            nachricht = await self._naechste()
        except (OSError, ValueError, EOFError, ClientError, asyncio.TimeoutError) as e:
            nachricht, fehler = None, type(e).__name__
        else:
            fehler = None
        if fehler and self._v:
            await self.close(1002)
            raise ClientError("WebSocket abgerissen (%s)" % fehler)
        if nachricht is None:  # Ende, oder close() während des Lesens
            raise StopAsyncIteration
        return nachricht

    async def _naechste(self):
        """Die nächste Text- oder Binärnachricht, None nach dem Abschied des Servers."""
        art, daten, v = 0, b"", self._v
        if v is None:
            return None
        while True:
            a, b = await v.genau(2)
            op, n = a & 15, b & 127
            if a & 0x70 or b & 128 or op not in (0, 1, 2, 8, 9, 10) or (op > 7 and (n > 125 or a < 128)) \
                    or (op < 3 and (op == 0) != (art > 0)):
                raise ValueError
            if n > 125:
                n = struct.unpack(">H" if n == 126 else ">Q", await v.genau(2 if n == 126 else 8))[0]
            if n + len(daten) > MAX_NACHRICHT:
                raise ClientError
            inhalt = await v.genau(n)
            if op == 8:
                await self._rahmen(8, inhalt[:2])
                self._trenne()
                return None
            if op == 9:
                await self._rahmen(10, inhalt)
            elif op < 3:
                art, daten = art or op, daten + inhalt
                if a & 128:
                    return Nachricht(art, daten.decode() if art == 1 else daten)
