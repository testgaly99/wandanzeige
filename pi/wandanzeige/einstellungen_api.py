"""Einstellungs-Backend (Vertrag V5): nur aus dem Heimnetz, mit Passwort, Sitzung und Origin-Prüfung.

Sitzung = signiertes Cookie „<32 Zufallsbytes hex>.<Ablauf Unix-Sekunden>.<HMAC>“, Schlüssel ist der
Passwort-Hash aus geheimnisse.json. Darum überlebt sie jeden Neustart ohne eigene Datei, und ein neues
Passwort macht alle alten Sitzungen ungültig. Geheimnisse stehen nie in Antworten oder Logs.
"""
import dataclasses
import hashlib
import hmac
import ipaddress
import json
import secrets
import unicodedata
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

from aiohttp import web
from yarl import URL

from . import einstellungen
from .modelle import UTC, KontingentErschoepft
from .quellen import QuelleFehler

SITZUNG_S = 30 * 24 * 3600
SPERRE_VERSUCHE, SPERRE_S = 5, 60  # global: ein Nutzer (Startwert)
CODE_GILT = timedelta(minutes=10)
PASSWORT_MIN, PASSWORT_MAX = 8, 200
WERT_MAX = 4096
_PASSWORT_FELDER = ("passwort_hash", "passwort_salz")
# Link-lokal (169.254/16, fe80::/10) und Loopback kommen nie aus dem Internet; kein is_private (zu weit, z. B. 2001::/23)
_HEIMNETZE = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16",
    "::1/128", "fc00::/7", "fe80::/10"))
_DATEIEN = {"/einstellungen": "einstellungen.html", "/einstellungen.css": "einstellungen.css",
            "/einstellungen.js": "einstellungen.js", "/einstellungen.webmanifest": "einstellungen.webmanifest"}
# kein Einbetten in fremde Seiten (Clickjacking), kein Raten des Inhaltstyps
_SCHUTZ_KOPF = {"X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'",
                "X-Content-Type-Options": "nosniff"}


def ist_heimnetz(ip) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except (TypeError, ValueError):
        return False
    a = getattr(a, "ipv4_mapped", None) or a  # ::ffff:192.168.1.5 wie 192.168.1.5
    return any(a in n for n in _HEIMNETZE)


def passwort_hash(pw: str, salz: bytes) -> bytes:
    # NFC: Handy und Laptop schreiben „ä“ sonst verschieden
    return hashlib.scrypt(unicodedata.normalize("NFC", pw).encode(), salt=salz, n=2 ** 14, r=8, p=1)


async def _hash(pw: str, salz: bytes) -> bytes:
    """Am Pi ohne Unterbrechung; der ESP32 rechnet hier in Schritten, dazwischen laufen andere Anfragen."""
    return passwort_hash(pw, salz)


def qr_svg(url: str) -> str:
    import qrcode.image.svg  # erst hier: der ESP32 hat das Paket nicht und ersetzt diese Funktion
    # weißer Grund: auf der dunklen Anzeige sonst nicht lesbar
    return qrcode.make(url, image_factory=qrcode.image.svg.SvgPathFillImage).to_string(encoding="unicode")


class EinmalCode:
    """Code fürs Passwort-Zurücksetzen: 6 Ziffern, 10 Min. gültig, nur einmal. Ein neuer ersetzt den alten."""

    def __init__(self):
        self._code, self._bis = None, None

    def neu(self, jetzt) -> str:
        self._code = f"{secrets.randbelow(10 ** 6):06d}"
        self._bis = jetzt.astimezone(UTC) + CODE_GILT
        return self._code

    def einloesen(self, code, jetzt) -> bool:
        if self._code is None or not isinstance(code, str):
            return False
        ok = hmac.compare_digest(code.encode(), self._code.encode()) and jetzt.astimezone(UTC) < self._bis
        if ok:
            self._code = None
        return ok


def _nein(klasse, text):
    return klasse(text=json.dumps({"fehler": text}, ensure_ascii=False), content_type="application/json")


def _signatur(schluessel: bytes, teil: str) -> str:
    return hmac.new(schluessel, teil.encode(), hashlib.sha256).hexdigest()


def _neue_sitzung(schluessel: bytes, jetzt) -> str:
    teil = f"{secrets.token_hex(32)}.{int(jetzt.timestamp()) + SITZUNG_S}"
    return f"{teil}.{_signatur(schluessel, teil)}"


def _sitzung_gueltig(wert, schluessel, jetzt) -> bool:
    if not wert or not schluessel:
        return False
    try:
        zufall, ablauf, sig = wert.split(".")
        return (hmac.compare_digest(sig.encode(), _signatur(schluessel, f"{zufall}.{ablauf}").encode())
                and int(ablauf) > jetzt.timestamp())
    except ValueError:  # falsche Form, Nicht-ASCII (UnicodeEncodeError), keine Zahl
        return False


async def _json(request) -> dict:
    try:
        d = await request.json()
    except ValueError:
        d = None
    if not isinstance(d, dict):
        raise _nein(web.HTTPBadRequest, "Die Anfrage ist kein gültiges JSON-Objekt.")
    return d


def _gueltiges_passwort(pw) -> str:
    if not isinstance(pw, str) or not PASSWORT_MIN <= len(pw) <= PASSWORT_MAX:
        raise _nein(web.HTTPBadRequest, f"Das Passwort braucht {PASSWORT_MIN} bis {PASSWORT_MAX} Zeichen.")
    return pw


def _brauchbare_worker_url(url):
    """Leer oder eine Adresse, mit der die Brücke etwas anfangen kann. Steht nicht in `einstellungen.pruefe`: dort würde
    ein alter Wert beim Laden alle Einstellungen auf den Anfang setzen."""
    from .bruecke import pruefe_url  # erst hier: bruecke baut auf diesem Modul auf
    if url == "":
        return
    try:
        pruefe_url(url)
        gut = URL(url).host and url.isprintable() and " " not in url and "@" not in url
    except (ValueError, TypeError, AttributeError):  # auch kein Text
        gut = False
    if not gut:
        raise _nein(web.HTTPBadRequest, "worker_url: Die Adresse muss mit wss:// beginnen, zum Beispiel wss://name.beispiel.workers.dev/pi")


def sitzungspruefer(geheim_pfad, uhr) -> Callable[[web.Request], bool]:
    """Sitzungsprüfung für die Anzeige (server.erstelle_app). Liest den Passwort-Hash bei jedem Aufruf neu, damit ein
    neues Passwort sofort gilt. Jeder Fehler heißt „nicht angemeldet“: wirft nie und loggt nichts."""
    def gueltig(request) -> bool:
        try:
            h = einstellungen.lade_geheimnisse(geheim_pfad).get("passwort_hash")
            return _sitzung_gueltig(request.cookies.get("sitzung"), bytes.fromhex(h) if h else None, uhr())
        except Exception:
            return False
    return gueltig


def routen(kern, pfade, uhr, geraet=None) -> list[web.RouteDef]:
    """pfade: {"geheimnisse": Pfad zu geheimnisse.json, "web": Ordner mit einstellungen.*}; uhr() -> Berlin-Zeit.
    geraet (nur ESP32): .status() ergänzt /api/status, .routen(schutz) bringt eigene Adressen mit, .gespeichert() läuft
    nach dem Speichern von Einstellungen."""
    web_ordner, geheim_pfad = Path(pfade["web"]), pfade["geheimnisse"]
    fehlversuche = []  # Unix-Sekunden der Fehlversuche (Anmelden und Einmal-Code zusammen)

    def geheim() -> dict:
        try:
            return einstellungen.lade_geheimnisse(geheim_pfad)
        except ValueError:  # nie als „kein Passwort“ behandeln, sonst könnte jeder eins setzen
            raise _nein(web.HTTPServiceUnavailable, "Die Datei mit Passwort und Zugangsdaten ist beschädigt. "
                                                    "Bitte neu einrichten, Anleitung in der Hilfe.")

    def schluessel():
        h = geheim().get("passwort_hash")
        return bytes.fromhex(h) if h else None

    def schutz(handler, sitzung=True):
        async def pruefen(request):
            if not ist_heimnetz(request.remote):
                raise _nein(web.HTTPForbidden, "Nur im Heimnetz erreichbar.")
            if request.method == "POST" and (request.headers.get("Origin") or "").lower() != \
                    f"{request.scheme}://{request.host}".lower():
                raise _nein(web.HTTPForbidden, "Anfrage von fremder Seite abgelehnt.")
            if sitzung and not _sitzung_gueltig(request.cookies.get("sitzung"), schluessel(), uhr()):
                raise _nein(web.HTTPForbidden, "Bitte anmelden.")
            return await handler(request)

        async def mit_schutz_kopf(request):  # auch Fehlerantworten bekommen die Kopfzeilen
            try:
                antwort = await pruefen(request)
            except web.HTTPException as x:
                x.headers.update(_SCHUTZ_KOPF)
                raise
            antwort.headers.update(_SCHUTZ_KOPF)
            return antwort
        return mit_schutz_kopf

    def angemeldet(schl: bytes, jetzt):
        # kein Secure: die Seite läuft im Heimnetz über http (bewusstes Restrisiko)
        r = web.Response(status=204)
        r.set_cookie("sitzung", _neue_sitzung(schl, jetzt), max_age=SITZUNG_S, path="/",
                     httponly=True, samesite="Strict")
        return r

    def setze_passwort(h: bytes, salz: bytes) -> bytes:
        g = geheim()
        g.update(passwort_hash=h.hex(), passwort_salz=salz.hex())
        einstellungen.speichere_geheimnisse(geheim_pfad, g)
        return h

    def pruefe_sperre(t: float):
        fehlversuche[:] = [x for x in fehlversuche if t - x < SPERRE_S]
        if len(fehlversuche) >= SPERRE_VERSUCHE:
            raise _nein(web.HTTPTooManyRequests, "Zu viele Fehlversuche. Bitte eine Minute warten.")

    # Ab hier kein await zwischen Prüfen und Schreiben: Sperre und Passwort-Datei bleiben ohne Wettlauf.
    # `_hash` darf unterbrechen (ESP32): Darum steht der Versuch schon vorher in `fehlversuche`, und was davor geprüft
    # wurde, wird danach noch einmal geprüft. scrypt am Pi läuft im Ereignis-Takt (kurz, nach 5 Fehlversuchen gar nicht).

    async def passwort_setzen(request):
        # DNS-Rebinding: Ein fremder Name, der auf den Pi zeigt, besteht Origin == Host. Er kann aber
        # weder ein IP-Literal noch einen .local-Namen erzeugen. Router-Namen bleiben fürs Anmelden erlaubt.
        try:
            h = URL(f"http://{request.host}").host or ""  # ohne Port, IPv6 ohne Klammern, klein geschrieben
        except ValueError:  # z. B. Port ist keine Zahl
            h = ""
        if not (h.endswith(".local") or ist_heimnetz(h)):
            raise _nein(web.HTTPForbidden, "Zum Einrichten bitte die Adresse wandanzeige.local oder die IP-Adresse der Wandanzeige verwenden (sie steht in der Geräteliste deines Routers).")
        pw = (await _json(request)).get("passwort")

        def noch_keins():
            if geheim().get("passwort_hash"):
                raise _nein(web.HTTPForbidden, "Das Passwort ist schon gesetzt.")

        noch_keins()
        salz = secrets.token_bytes(16)
        h = await _hash(_gueltiges_passwort(pw), salz)
        noch_keins()
        return angemeldet(setze_passwort(h, salz), uhr())

    async def pruefe_passwort(pw, jetzt) -> bytes:
        """Gemeinsame Prüfung für Anmelden und worker_url: Sperre, Vergleich, Fehlversuch zählen."""
        pruefe_sperre(jetzt.timestamp())
        g = geheim()
        if not g.get("passwort_hash"):
            raise _nein(web.HTTPForbidden, "Es ist noch kein Passwort gesetzt.")
        soll = bytes.fromhex(g["passwort_hash"])
        versuch = jetzt.timestamp()
        fehlversuche.append(versuch)
        if not (isinstance(pw, str) and len(pw) <= PASSWORT_MAX and
                hmac.compare_digest(await _hash(pw, bytes.fromhex(g["passwort_salz"])), soll)
                and geheim().get("passwort_hash") == g["passwort_hash"]):  # inzwischen geändert: das alte gilt nicht mehr
            raise _nein(web.HTTPForbidden, "Falsches Passwort.")
        if versuch in fehlversuche:
            fehlversuche.remove(versuch)
        return soll

    async def anmelden(request):
        pw = (await _json(request)).get("passwort")
        jetzt = uhr()
        return angemeldet(await pruefe_passwort(pw, jetzt), jetzt)

    async def passwort_neu(request):
        daten = await _json(request)
        jetzt = uhr()
        pruefe_sperre(jetzt.timestamp())
        pw = _gueltiges_passwort(daten.get("passwort"))  # vor dem Einlösen: ein Tippfehler verbraucht den Code nicht
        if not kern.einmal_code.einloesen(daten.get("code"), jetzt):
            fehlversuche.append(jetzt.timestamp())
            raise _nein(web.HTTPForbidden, "Der Code stimmt nicht oder ist abgelaufen.")
        salz = secrets.token_bytes(16)
        return angemeldet(setze_passwort(await _hash(pw, salz), salz), jetzt)

    async def einstellungen_lesen(request):
        g = geheim()
        return web.json_response({
            "einstellungen": kern.einstellungen,
            "geheimnisse": {n: "gesetzt" if g.get(n) else "leer"
                            for n in einstellungen.GEHEIMNISSE if n not in _PASSWORT_FELDER},
            "ziele_gesehen": kern.ziele_gesehen()})

    async def einstellungen_speichern(request):
        teil = await _json(request)
        pw = teil.pop("passwort", None)
        if "worker_url" in teil:  # sonst ließe sich mit einer gestohlenen Sitzung der Pi-Schlüssel umleiten
            if pw is None:
                raise _nein(web.HTTPForbidden, "Für die Worker-Adresse bitte das Passwort mitschicken.")
            _brauchbare_worker_url(teil["worker_url"])
            await pruefe_passwort(pw, uhr())
        try:
            einstellungen.pruefe(teil)
            neu = await kern.speichere_einstellungen(teil)
        except ValueError as x:
            raise _nein(web.HTTPBadRequest, str(x))
        if geraet:
            await geraet.gespeichert()
        return web.json_response(neu)

    async def geheimnis(request):
        name = request.match_info["name"]
        if name not in einstellungen.GEHEIMNISSE or name in _PASSWORT_FELDER:
            raise _nein(web.HTTPBadRequest, "Dieses Geheimnis gibt es nicht.")
        wert = (await _json(request)).get("wert")
        wert = wert.strip() if isinstance(wert, str) else None
        if wert is None or len(wert) > WERT_MAX or not wert.isprintable():
            raise _nein(web.HTTPBadRequest, f"Bitte einen Text mit höchstens {WERT_MAX} Zeichen eingeben.")
        await kern.setze_geheimnis(name, wert)
        return web.Response(status=204)

    async def ortssuche(request):
        q = request.query.get("q", "").strip()
        if not 2 <= len(q) <= 100:
            return web.json_response([])
        try:
            orte = await kern.ortssuche(q)
        except (QuelleFehler, KontingentErschoepft):
            raise _nein(web.HTTPServiceUnavailable,
                        "Die Ortssuche geht gerade nicht. Bitte später noch einmal versuchen.")
        return web.json_response([dataclasses.asdict(o) for o in orte])

    async def status(request):
        # pausen: nur heutige und künftige (der Kern räumt Abgelaufenes nie ab); laufende Pause (V6-Zustand des Kerns); hinweise: sichtbarer Rückfall beim Laden der Einstellungen
        return web.json_response({**kern.status(uhr()), "pausen": {k: v for k, v in getattr(kern, "pausen", {}).items() if v >= uhr().date().isoformat()},
                                  "hinweise": [einstellungen.rueckfall_hinweis] if einstellungen.rueckfall_hinweis else [],
                                  **(geraet.status() if geraet else {})})

    def datei(name):
        async def liefern(request):
            return web.FileResponse(web_ordner / name)
        return liefern

    return [
        *(web.get(pfad, schutz(datei(name), sitzung=False)) for pfad, name in _DATEIEN.items()),
        web.post("/api/passwort-setzen", schutz(passwort_setzen, sitzung=False)),
        web.post("/api/anmelden", schutz(anmelden, sitzung=False)),
        web.post("/api/passwort-neu", schutz(passwort_neu, sitzung=False)),
        web.get("/api/einstellungen", schutz(einstellungen_lesen)),
        web.post("/api/einstellungen", schutz(einstellungen_speichern)),
        web.post("/api/geheimnis/{name}", schutz(geheimnis)),
        web.get("/api/ortssuche", schutz(ortssuche)),
        web.get("/api/status", schutz(status)),
        *(geraet.routen(schutz) if geraet else []),
    ]
