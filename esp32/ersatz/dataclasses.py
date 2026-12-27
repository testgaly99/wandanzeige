"""Die Klassen selbst baut der Übersetzer um; hier bleiben replace() und asdict()."""


def dataclass(*a, **k):
    raise NotImplementedError("@dataclass ersetzt der Übersetzer")


field = dataclass


def replace(o, **neu):
    werte = {f: getattr(o, f) for f in o._felder}
    werte.update(neu)
    return type(o)(**werte)


def asdict(x):
    if hasattr(x, "_felder"):
        return {f: asdict(getattr(x, f)) for f in x._felder}
    if isinstance(x, (list, tuple)):
        return type(x)(asdict(v) for v in x)
    if isinstance(x, dict):
        return {k: asdict(v) for k, v in x.items()}
    return x
