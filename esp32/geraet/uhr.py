"""Die Uhr des ESP32: läuft ohne Batterie, darum nach jedem Start und danach alle 6 Stunden per NTP stellen."""
import asyncio
import logging
from datetime import datetime

from geraet import netz
from wandanzeige.modelle import BERLIN

log = logging.getLogger(__name__)
ALLE_S = 6 * 3600
VORRANG_S = 60


def jetzt():
    return datetime.now(BERLIN)


async def halte(kern):
    geht_noch = jetzt().year > 2025  # nur ein Stromausfall löscht die Uhr
    while True:
        try:
            await asyncio.wait_for(netz.stelle_uhr(), VORRANG_S if geht_noch and not kern.uhr_gestellt else None)
        except asyncio.TimeoutError:  # kein Zeitserver: lieber mit der vorhandenen Uhr warnen als gar nicht
            kern.uhr_gestellt = True
            log.warning("Uhr geht weiter, kein Zeitserver")
            continue
        if not kern.uhr_gestellt:
            kern.uhr_gestellt = True
            log.warning("Uhr gestellt")
        await asyncio.sleep(ALLE_S)
