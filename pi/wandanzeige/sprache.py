"""Sätze für die Alexa-Antworten (A1.8). Reine Textfunktionen, keine Uhr, keine Netzzugriffe."""
from .modelle import BERLIN, UTC, Abfahrt, Abschnitt, Status, Verbindung, losgehzeit, status_aus, verspaetung_min


def uhrzeit(dt) -> str:
    return dt.astimezone(BERLIN).strftime("%H:%M")


def erste_fahrt(v: Verbindung) -> Abschnitt:
    return next(a for a in v.abschnitte if a.art != "fuss")


def hat_prognose(v: Verbindung) -> bool:
    a = erste_fahrt(v)
    return status_aus(a.ab_soll, a.ab_ist, a.echtzeit, a.ausfall) is not Status.KEINE_PROGNOSE


def _name(a: Abschnitt) -> str:
    return a.linie or a.art


def routen_satz(a, b, fussweg_min: int, ort_name: str) -> str:
    """a = Plan A, b = Plan B (oder None). Die Losgehzeit kommt aus modelle.losgehzeit."""
    if a is None:
        return f"Ich habe keine Verbindung nach {ort_name} gefunden."
    f = erste_fahrt(a)
    zeit = uhrzeit(f.ab_ist or f.ab_soll)
    if f.ausfall:  # nie "fährt um" sagen, wenn der Zug ausfällt
        satz = f"Nach {ort_name}: Die {_name(f)} um {zeit} fällt aus."
    else:
        satz = f"Nach {ort_name}: Geh um {uhrzeit(losgehzeit(a, fussweg_min))} los, die {_name(f)} fährt um {zeit}."
    if b is not None:
        satz += f" Plan B: Geh um {uhrzeit(losgehzeit(b, fussweg_min))} los{'' if hat_prognose(b) else ', ohne Prognose'}."
    if not f.ausfall and not hat_prognose(a):
        satz += " Noch keine Prognose. Soll ich dich warnen?"
    return satz


def verspaetung_text(soll, ist) -> str:
    """Zum Vorlesen; „+4“ steht nur auf dem Bildschirm."""
    n = verspaetung_min(soll, ist)
    return "eine Minute Verspätung" if n == 1 else f"{n} Minuten Verspätung"


def _abfahrt_satz(x: Abfahrt) -> str:
    wer, zeit = f"{x.linie} nach {x.ziel}", uhrzeit(x.ist or x.soll)
    if x.status is Status.AUSFALL:
        return f"{wer} um {zeit} fällt aus."
    if x.status is Status.VERSPAETET:
        return f"{wer} hat {verspaetung_text(x.soll, x.ist)} und fährt um {zeit}."
    if x.status is Status.KEINE_PROGNOSE:
        return f"{wer} fährt laut Fahrplan um {zeit}, noch keine Prognose."
    return f"{wer} fährt pünktlich um {zeit}."


def abfahrten_satz(abfahrten: list[Abfahrt], filter_text) -> str:
    vor = f"{filter_text[0].upper()}{filter_text[1:]}: " if filter_text else ""
    if not abfahrten:
        return f"{vor}Gerade fährt nichts."
    naechste = sorted(abfahrten, key=lambda x: (x.ist or x.soll).astimezone(UTC))[:3]
    return f"{vor}Die nächsten Abfahrten: " + " ".join(_abfahrt_satz(x) for x in naechste)
