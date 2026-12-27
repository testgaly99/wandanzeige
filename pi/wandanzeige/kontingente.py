"""Zähler für Gratis-Kontingente. Zeiträume wechseln um 00:00 Berlin (Tag) bzw. am Monatsersten."""
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime

from .modelle import BERLIN, KontingentErschoepft


def _periode(zeitraum: str, jetzt: datetime) -> str:
    if jetzt.tzinfo is None:
        raise ValueError("jetzt muss zeitzonenbewusst sein")
    d = jetzt.astimezone(BERLIN)
    return d.strftime("%Y-%m-%d" if zeitraum == "tag" else "%Y-%m")


@dataclass
class Kontingent:
    name: str
    grenze: int
    stopp_bei: int
    zeitraum: str  # "tag" | "monat"
    _periode: str = field(default="", repr=False)
    _anzahl: int = field(default=0, repr=False)

    def stand(self, jetzt: datetime) -> int:
        return self._anzahl if self._periode == _periode(self.zeitraum, jetzt) else 0

    def darf(self, jetzt: datetime) -> bool:
        return self.stand(jetzt) < self.stopp_bei

    def zaehle(self, jetzt: datetime) -> int:
        """Zählt einen Abruf; wirft KontingentErschoepft ab stopp_bei (ohne zu zählen)."""
        if not self.darf(jetzt):
            raise KontingentErschoepft(self.name)
        p = _periode(self.zeitraum, jetzt)
        if p != self._periode:
            self._periode, self._anzahl = p, 0
        self._anzahl += 1
        return self._anzahl

    def als_dict(self) -> dict:
        return {"name": self.name, "grenze": self.grenze, "stopp_bei": self.stopp_bei,
                "zeitraum": self.zeitraum, "periode": self._periode, "anzahl": self._anzahl}

    @classmethod
    def aus_dict(cls, d: dict) -> "Kontingent":
        k = cls(d["name"], d["grenze"], d["stopp_bei"], d["zeitraum"])
        k._periode, k._anzahl = d.get("periode", ""), d.get("anzahl", 0)
        return k


def standard_kontingente() -> dict[str, Kontingent]:
    """Bei jedem Aufruf neue, voneinander unabhaengige Zaehler, in der Reihenfolge der Statusseite."""
    return OrderedDict([  # dicts sind in MicroPython ungeordnet
        ("transitous", Kontingent("transitous", 720, 650, "tag")),
        ("voice_monkey", Kontingent("voice_monkey", 200, 180, "monat")),
        ("ntfy", Kontingent("ntfy", 250, 200, "tag")),
    ])
