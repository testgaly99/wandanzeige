"""ip_address() und ip_network() nur für IPv4. shortcut: IPv6 gilt als ungültig und in keinem Netz enthalten; nachrüsten,
wenn der Webserver oder der Pixoo so eine Adresse bekommt."""

# wie CPython „is_private“ für IPv4: (Adresse, Länge des Netzanteils)
_PRIVAT = (("0.0.0.0", 8), ("10.0.0.0", 8), ("127.0.0.0", 8), ("169.254.0.0", 16), ("172.16.0.0", 12),
           ("192.0.0.0", 29), ("192.0.0.170", 31), ("192.0.2.0", 24), ("192.168.0.0", 16), ("198.18.0.0", 15),
           ("198.51.100.0", 24), ("203.0.113.0", 24), ("240.0.0.0", 4), ("255.255.255.255", 32))


def _zahl(text):
    teile = text.split(".")
    if len(teile) != 4 or not all(t.isdigit() and int(t) < 256 and (t == "0" or t[0] != "0") for t in teile):
        raise ValueError("keine IPv4-Adresse: " + text)
    n = 0
    for t in teile:
        n = n << 8 | int(t)
    return n


class IPv4Address:
    def __init__(self, text):
        n = self._n = _zahl(text)
        self.is_private = any(n >> (32 - l) == _zahl(netz) >> (32 - l) for netz, l in _PRIVAT)
        self.is_loopback = n >> 24 == 127
        self.is_link_local = n >> 16 == 169 << 8 | 254


class IPv4Network:
    def __init__(self, text):
        netz, _, laenge = text.partition("/")
        self._rest = 32 - int(laenge)
        self._netz = None if ":" in netz else _zahl(netz) >> self._rest

    def __contains__(self, adresse):
        return self._netz is not None and adresse._n >> self._rest == self._netz


def ip_address(text):
    if not isinstance(text, str):
        raise ValueError("keine Adresse")
    return IPv4Address(text)


ip_network = IPv4Network
