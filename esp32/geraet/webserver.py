"""Kleiner Webserver: genau der Ausschnitt von aiohttp.web, den einstellungen_api.py und server.py benutzen.

Läuft unverändert in CPython und MicroPython. Hier kommen fremde Daten an: Was nicht eindeutig ist, wird abgelehnt, und jede
Verbindung ist begrenzt (Größe, Zeit, Anzahl). Nach jeder Antwort ist Schluss. Im Protokoll steht nur der Typ eines Fehlers.
"""
import asyncio
import binascii
import json
import logging
import os

from geraet import netz

log = logging.getLogger(__name__)
MAX_KOPF, MAX_ZEILEN = 8 * 1024, 50
MAX_INHALT = 64 * 1024
MAX_SICHERUNG = 300 * 1024  # nur für diese eine Adresse: JSON zu lesen hält den Chip an
FRIST_S = 15  # bis die Anfrage ganz da ist
NACHLESEN_MS = 1000  # abgelehnte Anfragen zu Ende lesen; ist alles belegt, nur 200, der Chip hat zehn Sockets
GESAMT_S = 60  # samt Antwort: auch ein langsames Handy soll die Schriftdatei bekommen
MAX_OFFEN = 4  # der Chip hat zehn Sockets: Horchen, Alexa, Pixoo und drei Abrufe brauchen die übrigen sechs
STUECK = 4096
_NAME = netz._BUCHSTABEN
_HOST = netz._BUCHSTABEN + ":[]"
_ZIFFERN = "0123456789"
_ARTEN = {"html": "text/html; charset=utf-8", "css": "text/css; charset=utf-8", "js": "text/javascript; charset=utf-8",
          "webmanifest": "application/manifest+json", "ttf": "font/ttf"}


# --- Antworten ---------------------------------------------------------------------------------------
class Response:
    def __init__(self, status=200, text=None, headers=None, content_type="text/plain"):
        self.status, self.headers, self._cookies = status, dict(headers or {}), []
        self._inhalt = (text or "").encode()
        self._laenge = len(self._inhalt)
        if text is not None:
            self.headers["Content-Type"] = content_type + "; charset=utf-8"

    def set_cookie(self, name, wert, max_age, path, httponly, samesite):
        self._cookies.append("%s=%s; Max-Age=%d; Path=%s%s; SameSite=%s" % (
            name, wert, max_age, path, "; HttpOnly" if httponly else "", samesite))

    def _kopf(self):
        zeilen = list(self.headers.items()) + [("Set-Cookie", c) for c in self._cookies] + [("Connection", "close")]
        if self.status != 204:
            zeilen.append(("Content-Length", str(self._laenge)))
        for name, wert in zeilen:
            if any(z in name + wert for z in "\r\n\0"):
                raise ValueError("Zeilenumbruch in einer Kopfzeile")
        return ("HTTP/1.1 %d \r\n" % self.status + "".join("%s: %s\r\n" % z for z in zeilen) + "\r\n").encode()

    async def _sende(self, v, kopf):
        await v.sende(kopf + self._inhalt)


class FileResponse(Response):
    """Stück für Stück vom Flash, nie ganz im Speicher."""

    def __init__(self, pfad, headers=None):
        super().__init__(200, None, headers)
        self._pfad = str(pfad)
        self._laenge = os.stat(self._pfad)[6]
        self.headers["Content-Type"] = _ARTEN[self._pfad.rsplit(".", 1)[-1]]

    async def _sende(self, v, kopf):
        with open(self._pfad, "rb") as f:
            while kopf:
                await v.sende(kopf)
                kopf = f.read(STUECK)


def json_response(daten, headers=None):
    return Response(200, json.dumps(daten), headers, "application/json")


class HTTPException(Exception):
    """Trägt ihre Antwort bei sich: von Response und Exception zugleich erben kann MicroPython nicht richtig."""
    status = 500

    def __init__(self, text=None, content_type="text/plain"):
        super().__init__()
        self.antwort = Response(self.status, text or "Fehler %d" % self.status, None, content_type)
        self.headers = self.antwort.headers


class HTTPFound(HTTPException):
    status = 302

    def __init__(self, ziel):
        super().__init__()
        self.headers["Location"] = ziel


class HTTPBadRequest(HTTPException):
    status = 400


class HTTPForbidden(HTTPException):
    status = 403


class HTTPNotFound(HTTPException):
    status = 404


class HTTPMethodNotAllowed(HTTPException):
    status = 405


class HTTPRequestEntityTooLarge(HTTPException):
    status = 413


class HTTPTooManyRequests(HTTPException):
    status = 429


class HTTPServiceUnavailable(HTTPException):
    status = 503


# --- Anfragen ----------------------------------------------------------------------------------------
def _entziffere(text):
    """%-Schreibweise einer Abfrage; ValueError, wenn sie nicht stimmt."""
    teile = text.replace("+", " ").encode().split(b"%")
    return (teile[0] + b"".join([binascii.unhexlify(t[:2]) + t[2:] for t in teile[1:]])).decode()


class Request:
    scheme = "http"

    def __init__(self, method, pfad, headers, remote=None, inhalt=b""):
        """`remote` ist immer die echte Gegenstelle, nie eine Angabe aus dem Kopf."""
        self.method, self.headers, self.remote, self._inhalt = method, headers, remote, inhalt
        self.path, _, abfrage = pfad.partition("?")
        self.host, self.match_info, self.query, self.cookies = headers.get("Host", ""), {}, {}, {}
        for teil in abfrage.split("&"):
            name, _, wert = teil.partition("=")
            self.query[_entziffere(name)] = _entziffere(wert)
        for teil in headers.get("Cookie", "").split(";"):
            name, _, wert = teil.strip().partition("=")
            self.cookies[name] = wert

    async def json(self):
        try:
            return netz._lies_json(self._inhalt)
        except RuntimeError:  # zu tief verschachtelt
            pass
        raise ValueError


async def _lies(v, remote):
    """Die ganze Anfrage. ValueError und ClientError heißen: fehlerhaft."""
    zeilen = (await v.bis(b"\r\n\r\n", MAX_KOPF)).decode().split("\r\n")
    teile = zeilen[0].split(" ")
    if len(zeilen) > MAX_ZEILEN or any(z in zeile for zeile in zeilen for z in "\r\n\0") or len(teile) != 3 \
            or teile[2] not in ("HTTP/1.1", "HTTP/1.0") or not teile[1].startswith("/"):
        raise ValueError
    kopf = netz._Kopfzeilen()
    for zeile in zeilen[1:]:
        name, trenner, wert = zeile.partition(":")
        name, wert = name.lower(), wert.strip()
        if not trenner or not name or any(z not in _NAME for z in name) or name == "transfer-encoding":
            raise ValueError
        # doppelte Zeilen werden mit Komma verbunden; bei Host und Content-Length fällt das unten durch
        kopf[name] = kopf[name] + ", " + wert if name in kopf else wert
    host, laenge = kopf.get("Host"), kopf.get("Content-Length", "0")
    if not host or any(z not in _HOST for z in host) or not 0 < len(laenge) < 10 or any(z not in _ZIFFERN for z in laenge):
        raise ValueError
    anfrage = Request(teile[0], teile[1], kopf, remote)
    if int(laenge) > (MAX_SICHERUNG if anfrage.path == "/api/sicherung" else MAX_INHALT):
        raise HTTPRequestEntityTooLarge("Die Anfrage ist zu groß.")
    anfrage._inhalt = await v.genau(int(laenge))
    return anfrage


# --- Server ------------------------------------------------------------------------------------------
def get(pfad, handler):
    return "GET", pfad, handler


def post(pfad, handler):
    return "POST", pfad, handler


class Application:
    def __init__(self):
        self.on_response_prepare, self._routen, self._offen = [], [], 0

    def add_routes(self, routen):
        self._routen.extend(routen)

    def _finde(self, anfrage):
        """Adressen gelten Zeichen für Zeichen: „..“ und „%2e“ treffen nie etwas. Nur der letzte Teil darf „{name}“ sein."""
        pfad_gibt_es = False
        for methode, muster, handler in self._routen:
            vorn, _, name = muster.partition("{")
            rest = anfrage.path[len(vorn):]
            if anfrage.path != muster and not (name and anfrage.path.startswith(vorn) and rest and "/" not in rest):
                continue
            pfad_gibt_es = True
            if methode == anfrage.method:
                if name:
                    anfrage.match_info = {name[:-1]: rest}
                return handler
        raise (HTTPMethodNotAllowed if pfad_gibt_es else HTTPNotFound)()

    async def _antwort(self, anfrage):
        try:
            antwort = await self._finde(anfrage)(anfrage)
            return antwort, await self._kopf(anfrage, antwort)
        except HTTPException as x:
            antwort = x.antwort
        except Exception as x:
            log.error("Anfrage: %s", type(x).__name__)
            antwort = HTTPException().antwort
        return antwort, await self._kopf(anfrage, antwort)

    async def _kopf(self, anfrage, antwort):
        for f in self.on_response_prepare:
            await f(anfrage, antwort)
        return antwort._kopf()

    async def _bediene(self, v, remote, voll):
        anfrage = None
        try:
            if voll:
                raise HTTPServiceUnavailable("Gerade zu viele Anfragen. Bitte gleich noch einmal versuchen.")
            anfrage = await netz._frist(_lies(v, remote), FRIST_S * 1000)
        except HTTPException as x:
            antwort = x.antwort
        except netz.ClientError:
            antwort = HTTPBadRequest("Die Anfrage ist fehlerhaft.").antwort
        if anfrage:
            antwort, kopf = await self._antwort(anfrage)
        else:
            kopf = await self._kopf(None, antwort)
        await antwort._sende(v, kopf)
        if not anfrage:  # Ungelesenes beim Schließen verwirft beim Gegenüber auch die Antwort: kurz weiterlesen
            await netz._frist(self._verwirf(v), 200 if voll else NACHLESEN_MS)

    async def _verwirf(self, v):
        while await v.r.read(STUECK):
            pass

    async def bediene(self, r, w):
        """Eine Verbindung, für asyncio.start_server. Wirft nie."""
        v = netz._Leitung(None)
        v.r, v.w, voll = r, w, self._offen >= MAX_OFFEN
        self._offen += not voll
        try:
            await netz._frist(self._bediene(v, w.get_extra_info("peername")[0], voll), GESAMT_S * 1000)
        except (netz.ClientError, asyncio.TimeoutError):  # weg oder zu langsam
            pass
        except Exception as x:
            log.error("Verbindung: %s", type(x).__name__)
        finally:
            self._offen -= not voll
            v.zu()


async def halte(app, host, port):
    server = await asyncio.start_server(app.bediene, host, port)
    try:
        await server.wait_closed()
    finally:
        server.close()
