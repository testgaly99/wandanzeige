"""Nur urlsplit() für vollständige Adressen, mit den Feldern, die hier gebraucht werden."""


class SplitResult:
    pass


def urlsplit(url):
    t = SplitResult()
    rest, _, t.fragment = url.partition("#")
    rest, _, t.query = rest.partition("?")
    schema, trenner, dahinter = rest.partition("://")
    t.scheme, rest = (schema.lower(), dahinter) if trenner else ("", "/" + rest)
    t.netloc, strich, pfad = rest.partition("/")
    t.path = strich + pfad if trenner else pfad
    name = t.netloc.split("@")[-1]
    port = ""
    if name.startswith("["):
        name, _, port = name[1:].partition("]")
        port = port[1:]
    elif ":" in name:
        name, _, port = name.partition(":")
    if port and not (port.isdigit() and int(port) < 65536):
        raise ValueError("Port ungültig")
    t.hostname, t.port = name.lower() or None, int(port) if port else None
    return t
