"""Kalender aus geheimen ICS-Adressen, für MicroPython ohne icalendar und recurring-ical-events.

Gleiche Namen und gleiches Verhalten wie wandanzeige/quellen/kalender.py. Unterschied: Was hier nicht sicher
lesbar ist, wird ausgelassen und in `ausgelassen` gezählt, nie geraten.
Gerechnet wird mit ganzen Zahlen: Wandzeit = Tagesnummer * 86400 + Sekunden, dazu die Art der Zeit
(B Berlin, U UTC, F ohne Zone, D ganzer Tag). Die geheime Adresse steht nie in einer Fehlermeldung.
"""
import asyncio
from datetime import date, datetime

import aiohttp

from wandanzeige.modelle import BERLIN
from wandanzeige.quellen import QuelleFehler

try:
    from wandanzeige import __version__ as VERSION
except ImportError:
    VERSION = "0.1.0"

MAX_BYTES = 5_000_000
LANG = 32_768  # längste Zeile, die gebraucht wird; längere DESCRIPTION u. ä. werden nie ganz gehalten
NAMEN = (b"BEGIN", b"END", b"DTSTART", b"DTEND", b"DURATION", b"SUMMARY", b"RRULE", b"RDATE", b"EXRULE", b"EXDATE",
         b"RECURRENCE-ID", b"UID", b"SEQUENCE", b"STATUS", b"X-WR-TIMEZONE", b"CALSCALE", b"X-KAPUTT")
WOCHE = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
STAEDTE = ("Berlin", "Paris", "Vienna", "Zurich", "Rome", "Madrid", "Amsterdam", "Brussels", "Prague", "Warsaw", "Budapest",
           "Copenhagen", "Stockholm", "Oslo", "Luxembourg", "Ljubljana", "Zagreb", "Belgrade", "Bratislava")
ausgelassen = {}  # Kalendername -> Zahl der Termine, die termine() zuletzt auslassen musste


class Termin:
    _felder = ("kalender", "titel", "beginn", "ende", "ganztags")

    def __init__(self, kalender, titel, beginn, ende, ganztags):
        self.kalender, self.titel, self.beginn, self.ende, self.ganztags = kalender, titel, beginn, ende, ganztags

    def _werte(self):
        return (self.kalender, self.titel, self.beginn, self.ende, self.ganztags)

    def __eq__(self, o):
        return type(o) is Termin and self._werte() == o._werte()


# --- Zeilen ------------------------------------------------------------------------------------------

def _name(zeile):
    return zeile[:40].split(b":")[0].split(b";")[0].upper()


class _Leser:
    """Nimmt die Datei stückweise und gibt je VEVENT die Liste der gebrauchten, entfalteten Zeilen zurück."""

    def __init__(self):
        self.kopf, self.tiefe, self.ev, self.fertig = {}, [], None, []
        self.rest, self.abgeschnitten = b"", False
        self.teile, self.laenge, self.zuviel = [], 0, False
        self.begonnen = False

    def fuettere(self, stueck):
        zeilen = stueck.split(b"\n")
        for i, z in enumerate(zeilen):
            if not self.abgeschnitten:
                self.rest += z
                if len(self.rest) > LANG:
                    self.rest, self.abgeschnitten = self.rest[:LANG], True
            if i < len(zeilen) - 1:
                self._zeile(self.rest, self.abgeschnitten)
                self.rest, self.abgeschnitten = b"", False
        fertig, self.fertig = self.fertig, []
        return fertig

    def ende(self):
        self._zeile(self.rest, self.abgeschnitten)
        self._logisch()
        if not self.begonnen or self.tiefe:
            raise ValueError("keine vollständige ICS")
        return self.fertig

    def _zeile(self, z, abgeschnitten):
        z = z.rstrip(b"\r")
        if not self.begonnen and z.strip():
            if not z.lstrip().startswith(b"BEGIN:VCALENDAR"):
                raise ValueError("kein VCALENDAR")
            z, self.begonnen = z.lstrip(), True
        if z[:1] in (b" ", b"\t"):
            z = z[1:]
        else:
            self._logisch()
        if self.laenge < 40 or _name(self.teile[0]) in NAMEN or len(self.teile[0]) < 40:
            if self.laenge + len(z) > LANG or abgeschnitten:
                z, self.zuviel = z[:max(0, LANG - self.laenge)], True
            if z:
                self.teile.append(z)
                self.laenge += len(z)

    def _logisch(self):
        if not self.teile:
            return
        z, zuviel = b"".join(self.teile), self.zuviel
        self.teile, self.laenge, self.zuviel = [], 0, False
        name = _name(z)
        if name not in NAMEN:
            return
        if name == b"BEGIN":
            art = z[6:].strip().upper()
            if art == b"VEVENT" and self.tiefe == [b"VCALENDAR"]:
                self.ev = []
            self.tiefe.append(art)
        elif name == b"END":
            if not self.tiefe or self.tiefe.pop() != z[4:].strip().upper():
                raise ValueError("BEGIN und END passen nicht")
            if self.ev is not None and self.tiefe == [b"VCALENDAR"]:
                self.fertig.append(self.ev)
                self.ev = None
        elif self.ev is not None:
            if self.tiefe[-1] == b"VEVENT":
                self.ev.append(b"X-KAPUTT:1" if zuviel else z)
        elif self.tiefe == [b"VCALENDAR"]:
            self.kopf[name] = z


# --- Werte -------------------------------------------------------------------------------------------

def _teile(zeile):
    """b'NAME;P=V;Q="a:b":wert' -> (NAME, {P: V}, wert). Doppelpunkte in Anführungszeichen zählen nicht."""
    text = zeile.decode("utf-8")
    if '"' in text:
        offen, stuecke, anfang = False, [], 0
        for i, c in enumerate(text):
            if c == '"':
                offen = not offen
            elif not offen and c in ";:":
                stuecke.append(text[anfang:i])
                anfang = i + 1
                if c == ":":
                    break
        else:
            raise ValueError("Zeile ohne Wert")
        wert = text[anfang:]
    else:  # der häufige Fall, ohne Schleife je Zeichen (in MicroPython teuer)
        kopf, doppelpunkt, wert = text.partition(":")
        if not doppelpunkt:
            raise ValueError("Zeile ohne Wert")
        stuecke = kopf.split(";")
    par = {}
    for s in stuecke[1:]:
        k, _, v = s.partition("=")
        par[k.upper()] = v.strip('"')
    return stuecke[0].upper(), par, wert


def _zahl(s):
    if not s.isdigit():
        raise ValueError("keine Zahl")
    return int(s)


def _utc_name(name):
    return name in ("UTC", "Etc/UTC", "Etc/GMT", "GMT")


def _berlin_name(name):
    """Zonen mit Berliner Uhrzeit: andere Namen, gleiche Regeln."""
    teile = name.split("/")
    return (len(teile) > 1 and teile[-2] == "Europe" and teile[-1] in STAEDTE
            or name in ("W. Europe Standard Time", "Romance Standard Time", "Central Europe Standard Time",
                        "Central European Standard Time")
            or (name.startswith("(UTC+01:00)") and "Berlin" in name))


_jahre = {}  # Jahr -> Sommerzeit-Beginn und -Ende (letzter Sonntag 0:00 als Wandzeit)


def _umstellungen(w):
    j = date.fromordinal(w // 86400).year
    u = _jahre.get(j)
    if u is None:
        maerz, okt = date(j, 3, 31).toordinal(), date(j, 10, 31).toordinal()
        u = _jahre[j] = ((maerz - maerz % 7) * 86400, (okt - okt % 7) * 86400)
    return u


def _instant(w, art):
    """Wandzeit -> UTC. In der doppelten Stunde gilt Sommer-, in der fehlenden Winterzeit (wie fold=0)."""
    if art == "U":
        return w
    maerz, okt = _umstellungen(w)
    return w - (7200 if maerz + 3 * 3600 <= w < okt + 3 * 3600 else 3600)


def _datetime(w, art):
    fold = 0
    if art == "U":
        maerz, okt = _umstellungen(w)
        von, bis = maerz + 3600, okt + 3600
        sommer = von <= w < bis
        fold = 1 if bis <= w < bis + 3600 else 0
        w += 7200 if sommer else 3600
    d, s = date.fromordinal(w // 86400), w % 86400
    return datetime(d.year, d.month, d.day, s // 3600, s // 60 % 60, s % 60, tzinfo=BERLIN, fold=fold)


def _zeit(wert, par, xwr):
    """Ein Zeitwert -> (Wandzeit, Art). `xwr`: X-WR-TIMEZONE, gilt nur für Zeiten ohne Zone."""
    wert = wert.strip()
    if len(wert) not in (8, 15, 16) or (len(wert) > 8 and wert[8] != "T") or (len(wert) == 16 and wert[15] != "Z"):
        raise ValueError("Zeitangabe")
    w = date(_zahl(wert[:4]), _zahl(wert[4:6]), _zahl(wert[6:8])).toordinal() * 86400
    if len(wert) == 8:
        return w, "D"
    h, m, s = _zahl(wert[9:11]), _zahl(wert[11:13]), _zahl(wert[13:15])
    if h > 23 or m > 59 or s > 59:
        raise ValueError("Uhrzeit")
    w += h * 3600 + m * 60 + s
    tzid = par.get("TZID")
    if len(wert) == 16 or (tzid and _utc_name(tzid)):
        art = "U"
    elif tzid:
        if not _berlin_name(tzid):
            raise ValueError("fremde Zeitzone")
        return w, "B"
    elif xwr is None:
        return w, "F"
    elif _utc_name(xwr):
        art = "U"
    elif _berlin_name(xwr):
        return w, "B"
    else:
        raise ValueError("fremde Zeitzone")
    return w, art


def _dauer(s):
    """DURATION (RFC 5545 3.3.6) in Sekunden. Negatives ergibt Ende vor Beginn und fällt damit aus."""
    if not s.startswith("P"):
        raise ValueError("DURATION")
    summe, zahl, uhr, etwas = 0, "", False, False
    for c in s[1:]:
        if c.isdigit():
            zahl += c
        elif c == "T" and not zahl:
            uhr = True
        else:
            f = {"H": 3600, "M": 60, "S": 1} if uhr else {"W": 604800, "D": 86400}
            summe += _zahl(zahl) * f[c]
            zahl, etwas = "", True
    if zahl or not etwas:
        raise ValueError("DURATION")
    return summe


def _felder(zeilen):
    """Zeilen eines VEVENT -> {NAME: [(Parameter, Wert), ...]}"""
    f = {}
    for z in zeilen:
        name, par, wert = _teile(z)
        if name not in f:
            f[name] = []
        f[name].append((par, wert))
    return f


def _einer(f, name, xwr):
    if len(f[name]) != 1:
        raise ValueError(name + " doppelt")
    par, wert = f[name][0]
    return _zeit(wert, par, xwr)


def _zeiten(f, xwr):
    """-> (Beginn, Ende) als (Wandzeit, Art)."""
    beginn = _einer(f, "DTSTART", xwr)
    w, art = beginn
    if "DTEND" in f:
        ende = _einer(f, "DTEND", xwr)
    elif "DURATION" in f:
        d = _dauer(f["DURATION"][0][1])
        if art == "D" and d % 86400:
            raise ValueError("Stunden bei ganzem Tag")
        ende = (w + d, art)
    else:
        ende = (w + 86400 if art == "D" else w, art)
    if (art == "D") != (ende[1] == "D"):
        raise ValueError("Datum und Uhrzeit gemischt")
    if (ende[0] < w) if ende[1] == art else (_instant(*ende) < _instant(*beginn)):
        raise ValueError("Ende vor Beginn")
    return beginn, ende


def _titel(f):
    if "SUMMARY" not in f:
        return ""
    s, aus, i = f["SUMMARY"][0][1], "", 0
    while i < len(s):
        j = s.find("\\", i)
        if j < 0 or j + 1 == len(s):
            aus += s[i:]
            break
        c = s[j + 1]
        aus += s[i:j] + (" " if c in "nN" else c if c in ",;\\" else "\\" + c)
        i = j + 2
    return aus.replace("\r", " ").replace("\n", " ")


# --- Serien ------------------------------------------------------------------------------------------

def _regel(text, d0):
    """RRULE -> dict, mit den Vorgaben aus dem Beginn (Tagesnummer d0). Unbekanntes: ValueError."""
    teile = {}
    for t in text.upper().split(";"):
        if t:
            k, _, v = t.partition("=")
            if k in teile or k not in ("FREQ", "INTERVAL", "COUNT", "UNTIL", "WKST", "BYDAY", "BYMONTHDAY", "BYMONTH",
                                     "BYSETPOS"):
                raise ValueError("RRULE: " + k)
            teile[k] = v
    f = teile.get("FREQ")
    if f not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY") or ("COUNT" in teile and "UNTIL" in teile):
        raise ValueError("RRULE")
    r = {"f": f, "iv": _zahl(teile.get("INTERVAL", "1")), "count": None, "until": teile.get("UNTIL"),
         "wkst": WOCHE.index(teile.get("WKST", "MO")), "tage": set(), "nte": [], "monatstage": set(), "monate": set(), "stellen": []}
    if "COUNT" in teile:
        r["count"] = _zahl(teile["COUNT"])
    if r["iv"] < 1 or r["count"] == 0:
        raise ValueError("RRULE")
    if "BYDAY" in teile:
        for t in teile["BYDAY"].split(","):
            wt, n = WOCHE.index(t[-2:]), t[:-2]
            if n:
                v = _zahl(n.lstrip("+-"))
                if not 1 <= v <= 53 or len(n.lstrip("+-")) < len(n) - 1 or f in ("DAILY", "WEEKLY"):
                    raise ValueError("BYDAY")
                r["nte"].append((-v if n[0] == "-" else v, wt))
            else:
                r["tage"].add(wt)
        if r["tage"] and r["nte"]:
            raise ValueError("BYDAY gemischt")
    for name, ziel, hoechstens in (("BYMONTHDAY", "monatstage", 31), ("BYMONTH", "monate", 12)):
        if name in teile:
            for t in teile[name].split(","):
                v = _zahl(t.lstrip("+-"))
                if not 1 <= v <= hoechstens or (t[0] == "-" and name == "BYMONTH"):
                    raise ValueError(name)
                r[ziel].add(-v if t[0] == "-" else v)
    if "BYSETPOS" in teile:
        if f not in ("MONTHLY", "YEARLY"):
            raise ValueError("BYSETPOS")
        for t in teile["BYSETPOS"].split(","):
            v = _zahl(t.lstrip("+-"))
            if not 1 <= v <= 366:
                raise ValueError("BYSETPOS")
            r["stellen"].append(-v if t[0] == "-" else v)
    if "BYDAY" not in teile and not r["monatstage"]:
        erster = date.fromordinal(d0)
        if f == "YEARLY" and not r["monate"]:
            r["monate"] = {erster.month}
        if f in ("YEARLY", "MONTHLY"):
            r["monatstage"] = {erster.day}
        elif f == "WEEKLY":
            r["tage"] = {(d0 + 6) % 7}
    return r


def _monat(jahr, monat):
    """-> (Tagesnummer des 1., Länge)"""
    erster = date(jahr, monat, 1).toordinal()
    naechster = date(jahr + monat // 12, monat % 12 + 1, 1).toordinal()
    return erster, naechster - erster


def _passende(r, jahr, monat):
    """Tage eines Monats, die zu BYMONTH, BYMONTHDAY und BYDAY passen (für monatlich und jährlich)."""
    if r["monate"] and monat not in r["monate"]:
        return
    erster, laenge = _monat(jahr, monat)
    for tag in range(1, laenge + 1):
        if r["monatstage"] and tag not in r["monatstage"] and tag - laenge - 1 not in r["monatstage"]:
            continue
        d = erster + tag - 1
        wt = (d + 6) % 7
        if r["tage"] and wt not in r["tage"]:
            continue
        if r["nte"]:  # „zweiter Montag“: im Monat, bei jährlich ohne BYMONTH im Jahr
            if r["f"] == "YEARLY" and not r["monate"]:
                anfang = date(jahr, 1, 1).toordinal()
                i, n = d - anfang, date(jahr, 12, 31).toordinal() - anfang + 1
            else:
                i, n = tag - 1, laenge
            if (i // 7 + 1, wt) not in r["nte"] and (-((n - 1 - i) // 7 + 1), wt) not in r["nte"]:
                continue
        yield d


def _tage(r, d0, lo, hi):
    """Tagesnummern der Regel ab d0, aufsteigend, höchstens COUNT viele. Dazwischen None: hier darf gewartet werden."""
    f, iv, anzahl = r["f"], r["iv"], r["count"]
    erster = date.fromordinal(d0)
    woche0 = d0 - ((d0 + 6) % 7 - r["wkst"]) % 7
    # Ohne Filter steht fest, wie viele Termine je Zeitraum fallen: auch mit COUNT darf gesprungen werden.
    zaehlbar = f in ("DAILY", "WEEKLY") and not (r["monate"] or r["monatstage"] or (f == "DAILY" and r["tage"]))
    k = n = 0
    if (anzahl is None or zaehlbar) and lo > d0:
        ziel = date.fromordinal(lo)
        abstand = {"DAILY": lo - d0, "WEEKLY": (lo - woche0) // 7,
                   "MONTHLY": (ziel.year - erster.year) * 12 + ziel.month - erster.month,
                   "YEARLY": ziel.year - erster.year}[f]
        k = max(0, abstand // iv - 1)
        if anzahl is not None and k:
            # übersprungen: k Tage, oder die erste (angebrochene) Woche und k - 1 volle
            n = k if f == "DAILY" else sum(1 for t in r["tage"] if woche0 + (t - r["wkst"]) % 7 >= d0) \
                + (k - 1) * len(r["tage"])
            if n >= anzahl:
                return
    elif anzahl is not None and lo - d0 > 36525:
        raise ValueError("COUNT über 100 Jahre zurück")
    je_pause = {"DAILY": 200, "WEEKLY": 50, "MONTHLY": 6, "YEARLY": 1}[f]
    runde = 0
    while True:
        runde += 1
        if not runde % je_pause:
            yield None
        if f == "DAILY" or f == "WEEKLY":
            p = d0 + k * iv if f == "DAILY" else woche0 + 7 * k * iv
            if p > hi:
                return
            treffer = []
            for d in range(p, p + (1 if f == "DAILY" else 7)):
                if d < d0 or (r["tage"] and (d + 6) % 7 not in r["tage"]):
                    continue
                if r["monate"] or r["monatstage"]:
                    t = date.fromordinal(d)
                    if r["monate"] and t.month not in r["monate"]:
                        continue
                    if r["monatstage"] and t.day not in r["monatstage"] \
                            and t.day - _monat(t.year, t.month)[1] - 1 not in r["monatstage"]:
                        continue
                treffer.append(d)
        else:
            if f == "MONTHLY":
                m = erster.year * 12 + erster.month - 1 + k * iv
                jahr, monate = m // 12, (m % 12 + 1,)
            else:
                jahr, monate = erster.year + k * iv, range(1, 13)
            if jahr > 9998 or date(jahr, monate[0], 1).toordinal() > hi:
                return
            treffer = []
            for monat in monate:
                treffer.extend(_passende(r, jahr, monat))
            if r["stellen"]:  # BYSETPOS zählt im ganzen Zeitraum, auch vor dem Beginn
                laenge = len(treffer)
                treffer = sorted({treffer[i - 1 if i > 0 else i] for i in r["stellen"] if -laenge <= i <= laenge})
            treffer = [d for d in treffer if d >= d0]
        for d in treffer:
            yield d
            n += 1
            if n == anzahl:
                return
        k += 1


def _beginne(f, beginn, lo, hi):
    """Wandzeiten der Serie: der Beginn selbst und alle Treffer der Regel bis COUNT oder UNTIL. None: Pause."""
    w, art = beginn
    if "RRULE" not in f:
        yield w
        return
    if len(f["RRULE"]) != 1:
        raise ValueError("mehrere RRULE")
    d0, uhr = w // 86400, w % 86400
    r = _regel(f["RRULE"][0][1], d0)
    bis = bis_art = None
    if r["until"] is not None:
        bis, bis_art = _zeit(r["until"], {}, None)
        if art == "D":
            bis, bis_art = bis // 86400 * 86400, "D"
        elif art != "F":
            bis_art = "U"  # mit Zeitzone ist UNTIL in UTC gemeint

    def gilt(x):
        return bis is None or (x <= bis if art in "DF" else _instant(x, art) <= bis)

    if gilt(w):
        yield w
    for d in _tage(r, d0, lo, hi):
        if d is None:
            yield None
            continue
        x = d * 86400 + uhr
        if not gilt(x):
            return
        if d != d0:
            yield x


def _im_fenster(beginn, ende, fenster):
    lo, hi = fenster
    b, e = _instant(*beginn), _instant(*ende)
    if (beginn == ende) if beginn[1] == ende[1] else (b == e):
        return lo <= b < hi
    return b < hi and lo < e


def _egal(zeilen, lo, hi):
    """Ein nicht lesbarer Termin, der sicher weit außerhalb liegt, braucht keinen Hinweis."""
    tage, serie, dauer = {}, False, False
    for z in zeilen:
        name = _name(z)
        if name == b"RECURRENCE-ID" or name == b"RDATE":
            return False
        if name == b"RRULE":
            serie = True
            i = z.upper().find(b"UNTIL=")
            if i >= 0:
                tage[b"UNTIL"] = z[i + 6:i + 14]
        elif name == b"DURATION":
            dauer = True
        elif name == b"DTSTART" or name == b"DTEND":
            tage[name] = z.split(b":")[-1][:8]
    try:
        d = {}
        for name, w in tage.items():
            s = w.decode()
            d[name] = date(_zahl(s[:4]), _zahl(s[4:6]), _zahl(s[6:8])).toordinal()
    except ValueError:
        return False
    if serie:
        return d.get(b"UNTIL", hi) < lo - 3
    start = d.get(b"DTSTART", lo)
    return start > hi + 2 or d.get(b"DTEND", hi if dauer else start) < lo - 3


def _termine_einer_ics(nr_kalender, name, roh, fenster, lo, hi, alle):
    """Generator: rechnet in kleinen Schritten und hängt (Sortierschlüssel, Termin) an `alle`."""
    leser, events = _Leser(), []
    for i in range(0, len(roh), 2048):
        events += leser.fuettere(roh[i:i + 2048])
        yield
    events += leser.ende()
    xwr = skala = None
    if b"X-WR-TIMEZONE" in leser.kopf:
        xwr = _teile(leser.kopf[b"X-WR-TIMEZONE"])[2].strip()
    if b"CALSCALE" in leser.kopf:
        skala = _teile(leser.kopf[b"CALSCALE"])[2].strip().upper()
    if skala not in (None, "GREGORIAN"):
        raise ValueError("CALSCALE")

    weg, kerne, ausnahmen, ersetzt, ersetzte_tage = 0, {}, [], {}, set()
    for nr, zeilen in enumerate(events):
        if not nr % 4:
            yield
        try:
            f = _felder(zeilen)
            uid = f["UID"][0][1] if "UID" in f else nr
            folge = int(f["SEQUENCE"][0][1]) if "SEQUENCE" in f else -1
            if "RECURRENCE-ID" in f:
                alt = _einer(f, "RECURRENCE-ID", xwr)
                schluessel = (uid, _instant(*alt))
                if "RANGE" in f["RECURRENCE-ID"][0][0]:  # ändert alle folgenden: ganze Serie unbekannt
                    kerne[uid] = (1 << 30, None, zeilen)
                    continue
                # auch eine unlesbare Ausnahme verdrängt ihren alten Termin
                if schluessel not in ersetzt or folge > ersetzt[schluessel][0]:
                    ersetzt[schluessel] = (folge, alt)
                if alt[1] == "D":  # ein Datum meint den Termin dieses Tages, auch bei Serien mit Uhrzeit
                    ersetzte_tage.add((uid, alt[0] // 86400))
                ausnahmen.append((schluessel, folge, f, zeilen))
            elif uid not in kerne or folge > kerne[uid][0]:
                kerne[uid] = (folge, f, zeilen)
        except MemoryError:
            raise
        except Exception:
            if not _egal(zeilen, lo, hi):
                weg += 1

    def neu(f, beginn, ende):
        if "STATUS" in f and f["STATUS"][0][1].strip().upper() == "CANCELLED":  # D-180: nur, was stattfindet
            return
        t = Termin(name, _titel(f), _datetime(*beginn), _datetime(*ende), beginn[1] == "D")
        alle.append(((t.beginn.timestamp(), t.titel, nr_kalender, t.ende.timestamp(), t.ganztags), t))

    gesperrt = {}  # uid -> (Zeitpunkte, Tage) aus EXDATE
    for nr, (uid, (_, f, zeilen)) in enumerate(kerne.items()):
        if not nr % 4:
            yield
        vorher = len(alle)
        try:
            if f is None or "RDATE" in f or "EXRULE" in f or "X-KAPUTT" in f:
                raise ValueError("nicht unterstützt")
            beginn, ende = _zeiten(f, xwr)
            art = beginn[1]
            dauer = ende[0] - beginn[0] if ende[1] == art else _instant(*ende) - _instant(*beginn)
            punkte, tage = gesperrt[uid] = (set(), set())
            for par, werte in f.get("EXDATE", ()):
                for i, wert in enumerate(werte.split(",")):
                    if i % 50 == 49:
                        yield
                    x, a = _zeit(wert, par, xwr)
                    punkte.add(_instant(x, a))
                    if a == "D" or (art == "D" and x % 86400 == 0):  # Mitternacht in UTC meint bei ganzen Tagen den Tag
                        tage.add(x // 86400)
            for w in _beginne(f, beginn, lo - dauer // 86400 - 2, hi):
                if w is None:
                    yield
                    continue
                if w // 86400 > hi:
                    break
                if (w + dauer) // 86400 < lo - 1:  # sicher vorbei: die Zeitzone nicht erst ausrechnen
                    continue
                u = _instant(w, art)
                if u in punkte or w // 86400 in tage or (uid, u) in ersetzt or (uid, w // 86400) in ersetzte_tage:
                    continue
                if _im_fenster((w, art), (w + dauer, art), fenster):
                    neu(f, (w, art), (w + dauer, art))
        except MemoryError:
            raise
        except Exception:
            del alle[vorher:]
            if not _egal(zeilen, lo, hi):
                weg += 1
    for nr, (schluessel, folge, f, zeilen) in enumerate(ausnahmen):
        if not nr % 4:
            yield
        uid, u = schluessel
        punkte, tage = gesperrt.get(uid, ((), ()))
        alt = ersetzt.get(schluessel)
        if alt is None or u in punkte or alt[1][0] // 86400 in tage:
            continue
        if folge != alt[0]:
            continue
        del ersetzt[schluessel]  # je Termin nur eine Fassung
        try:
            if "X-KAPUTT" in f:
                raise ValueError("Zeile zu lang")
            beginn, ende = _zeiten(f, xwr)
            if _im_fenster(beginn, ende, fenster):
                neu(f, beginn, ende)
        except MemoryError:
            raise
        except Exception:
            if not _egal(zeilen, lo, hi):
                weg += 1
    ausgelassen[name] = weg


def _rechne(ics, von, tage, alle):
    lo = von.toordinal()
    fenster = (_instant(lo * 86400, "B"), _instant((lo + tage) * 86400, "B"))
    for nr, (name, roh) in enumerate(ics):
        fehler = None
        try:
            yield from _termine_einer_ics(nr, name, roh, fenster, lo, lo + tage, alle)
        except ValueError as ex:
            fehler = type(ex).__name__
        if fehler:
            raise QuelleFehler("Kalender '%s': ICS nicht lesbar (%s)" % (name, fehler))


def _sortiert(alle):
    return [t for _, t in sorted(alle, key=lambda p: p[0])]


def termine(ics, von, tage):
    """Termine ab `von` (0:00 Berlin) für `tage` Tage, nach Beginn (UTC) sortiert."""
    alle = []
    for _ in _rechne(ics, von, tage, alle):
        pass
    return _sortiert(alle)


async def termine_async(ics, von, tage):
    """Wie termine(), lässt aber zwischen den Schritten die anderen Aufgaben (Takt, Server) laufen."""
    alle = []
    for _ in _rechne(ics, von, tage, alle):
        await asyncio.sleep(0)
    return _sortiert(alle)


# --- Abruf -------------------------------------------------------------------------------------------

def _heute():
    return datetime.now(BERLIN).date()


def _vorbei(zeilen, xwr, grenze):
    """Einzelner Termin, der vor `grenze` (UTC) zu Ende war. Nicht Lesbares bleibt."""
    for z in zeilen:
        if _name(z) in (b"RRULE", b"RDATE", b"RECURRENCE-ID"):
            return False
    try:
        return _instant(*_zeiten(_felder(zeilen), xwr)[1]) < grenze
    except Exception:
        return False


ANFANG, SCHLUSS = b"\nBEGIN:VEVENT", b"\nEND:VEVENT"
KURZ = 2048  # bis dahin bleibt ein Termin beim Laden, wie er ist


def _alt(block, grenztag):
    """Ist dieser VEVENT ein Einzeltermin, der vor `grenztag` (b"JJJJMMTT") endete? Nur eingebaute Suchen, keine Schleife
    über Zeilen (in MicroPython teuer). Im Zweifel nein; die Grenze ist die aus `_egal`."""
    b = block.replace(b"\r", b"").replace(b"\n ", b"").replace(b"\n\t", b"").upper()
    if b"\nRRULE" in b or b"\nRDATE" in b or b"\nRECURRENCE-ID" in b:
        return False
    t = b.split(b"\nDTEND")
    if len(t) == 1 and b"\nDURATION" not in b:
        t = b.split(b"\nDTSTART")
    if len(t) != 2:
        return False
    tag = t[1].split(b"\n")[0].split(b":")[-1][:8]
    return len(tag) == 8 and tag.isdigit() and tag < grenztag


async def hole_ics(sitzung, url):
    """Gibt eine ausgedünnte ICS zurück: nur VEVENT, ohne lange vergangene Einzeltermine. Termin für Termin statt Zeile für
    Zeile, denn hier läuft die Frist; genau gelesen wird erst in termine_async."""
    fehler = None
    try:
        # 120 s: läuft neben dem Takt (kern.kalender_nebenher) und bekommt nur die Rechenzeit, die andere Aufgaben übrig lassen
        async with sitzung.get(url, headers={"User-Agent": "wandanzeige/" + VERSION},
                               timeout=aiohttp.ClientTimeout(total=120)) as r:
            r.raise_for_status()
            if r.status != 200:
                raise QuelleFehler("Kalender: HTTP %d" % r.status)
            if int(r.headers.get("Content-Length") or 0) > MAX_BYTES:
                raise QuelleFehler("Kalender: Antwort zu groß")
            leser, aus, summe = _Leser(), [], 0
            heute = _heute().toordinal()
            grenze, d = _instant((heute - 2) * 86400, "B"), date.fromordinal(heute - 3)
            grenztag = b"%04d%02d%02d" % (d.year, d.month, d.day)

            def nimm(events):
                kopf = leser.kopf.get(b"X-WR-TIMEZONE")
                xwr = _teile(kopf)[2].strip() if kopf else None
                for ev in events:
                    if not _vorbei(ev, xwr, grenze):
                        aus.append(b"\n".join([b"BEGIN:VEVENT"] + ev + [b"END:VEVENT", b""]))

            def siebe(p):
                """Verteilt p auf `aus` und den Leser, gibt den noch unvollständigen Rest zurück."""
                ab = 0
                while True:
                    i = p.find(ANFANG, ab)
                    if i < 0:
                        i = max(ab, len(p) - len(ANFANG) + 1)  # dort kann ein halbes ANFANG stehen
                        nimm(leser.fuettere(p[ab:i]))
                        return p[i:]
                    if leser.teile or (leser.rest + p[ab:i]).strip():  # sonst nur ein Zeilenende
                        nimm(leser.fuettere(p[ab:i] + b"\n\n"))  # nach einer Leerzeile hält der Leser nichts mehr zurück
                    j = p.find(SCHLUSS, i)
                    if j < 0:
                        if len(p) - i <= LANG:
                            return p[i:]
                        nimm(leser.fuettere(p[i:]))  # überlanger Termin: der Leser hält nie mehr als LANG
                        return b""
                    ab = j + len(SCHLUSS)
                    block = p[i:ab]
                    if len(block) > KURZ:
                        nimm(leser.fuettere(block + b"\n\n"))
                    elif not _alt(block, grenztag):
                        aus.append(block[1:] + b"\n")

            rest = b""
            async for teil in r.content.iter_chunked(4096):
                summe += len(teil)
                if summe > MAX_BYTES:
                    raise QuelleFehler("Kalender: Antwort zu groß")
                rest = siebe(rest + teil)
                await asyncio.sleep(0)  # der Takt läuft zwischen den Stücken weiter
            nimm(leser.fuettere(rest))
            nimm(leser.ende())
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, EOFError) as ex:  # ohne str(ex): enthält die Adresse
        fehler = type(ex).__name__
    except ValueError:  # keine ICS, abgebrochen, kaputte Content-Length
        fehler = "Antwort ist keine ICS-Datei"
    if fehler:  # erst hier: so hängt die Ursache mit der Adresse nicht am Fehler
        raise QuelleFehler("Kalender: " + fehler)
    kopf = [b"BEGIN:VCALENDAR"] + [leser.kopf[k] for k in (b"X-WR-TIMEZONE", b"CALSCALE") if k in leser.kopf]
    return b"\n".join(kopf + [b""]) + b"".join(aus) + b"END:VCALENDAR\n"
