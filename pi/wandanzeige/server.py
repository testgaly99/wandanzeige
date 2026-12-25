"""Server der Wandanzeige (A1.9, PX4): /anzeige, /api/zustand und genau vier statische Dateien.

Von localhost frei (Kiosk), aus dem Heimnetz nur mit der Passwort-Sitzung der Einstellungsseite, sonst gar nicht.
"""
import ipaddress
from pathlib import Path

from aiohttp import web

from .einstellungen_api import ist_heimnetz

# kein Einbetten in fremde Seiten, kein Raten des Inhaltstyps; keine weitere CSP (die Anzeige nutzt data:-Bilder)
_SCHUTZ_KOPF = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                "Content-Security-Policy": "frame-ancestors 'none'"}
# URL-Pfad -> Datei im web-Ordner; nur diese werden ausgeliefert, nie der ganze Ordner
_DATEIEN = {"/anzeige": "anzeige.html", "/anzeige.css": "anzeige.css", "/anzeige.js": "anzeige.js",
            "/schriften/Inter.ttf": "schriften/Inter.ttf"}


def nur_lokal(remote) -> bool:
    """True nur für Loopback (auch ::ffff:127.0.0.1). Maßgeblich ist die echte Gegenstelle, nie X-Forwarded-For."""
    try:
        ip = ipaddress.ip_address(remote)
    except (ValueError, TypeError):
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


async def _schutz_kopfzeilen(request, antwort):
    # on_response_prepare läuft für jede Antwort, auch die 404/405/500, die aiohttp selbst baut; update setzt, hängt nicht an
    antwort.headers.update(_SCHUTZ_KOPF)


def erstelle_app(kern, web_ordner, uhr, einstellungen_routen=None, sitzung_ok=None) -> web.Application:
    """uhr() liefert die Berlin-Zeit. einstellungen_routen (A1.10) bringen ihre eigene Heimnetz-Prüfung mit.
    sitzung_ok(request) prüft die Sitzung (einstellungen_api.sitzungspruefer); ohne sie kommt nur Loopback durch."""
    web_ordner = Path(web_ordner)

    def geschuetzt(handler, seite):
        async def pruefen(request):
            if not nur_lokal(request.remote):
                if sitzung_ok is None or not ist_heimnetz(request.remote):
                    raise web.HTTPForbidden(text="Nur im Heimnetz erreichbar.")
                if not sitzung_ok(request):
                    if seite:
                        raise web.HTTPFound("/einstellungen?weiter=anzeige")
                    raise web.HTTPForbidden(text="Bitte anmelden.")
            return await handler(request)
        return pruefen

    async def zustand(request):
        return web.json_response(kern.anzeige_daten(uhr()), headers={"Cache-Control": "no-store"})

    def datei(name):
        async def liefern(request):
            return web.FileResponse(web_ordner / name, headers={"Cache-Control": "no-store"})
        return liefern

    app = web.Application()
    app.on_response_prepare.append(_schutz_kopfzeilen)
    app.add_routes([web.get("/api/zustand", geschuetzt(zustand, seite=False)),
                    *(web.get(pfad, geschuetzt(datei(name), seite=pfad == "/anzeige")) for pfad, name in _DATEIEN.items())])
    if einstellungen_routen:
        app.add_routes(einstellungen_routen)
    return app
