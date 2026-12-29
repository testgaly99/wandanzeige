"""CPython liefert die Sollwerte, MicroPython muss dasselbe ergeben."""
import ast
import asyncio
import json
from pathlib import Path

import pytest

import alexa
import drehbuch
import kleines
import netz
import objekte
import szenen
import zone
from wandanzeige.einstellungen_api import ist_heimnetz

FIXTURES = Path(__file__).resolve().parents[2] / "pi" / "tests" / "fixtures"


def soll(x):
    return json.loads(json.dumps(x))


def test_module_kommen_aus_dem_gebauten_ordner(mpy, gebaut):
    """Nichts darf aus der Testumgebung kommen, was der Firmware fehlt: jedes Modul einmal laden."""
    import uebersetze
    ersatz = [p.relative_to(uebersetze.ERSATZ).with_suffix("").as_posix().replace("/", ".")
              for p in uebersetze.ERSATZ.rglob("*.py") if p.stem != "__init__"]
    paket = [p.relative_to(gebaut).with_suffix("").as_posix().replace("/", ".").removesuffix(".__init__")
             for p in (gebaut / "wandanzeige").rglob("*.py")]
    orte = mpy("kleines", "herkunft", ersatz + paket)
    assert len(orte) == len(ersatz) + len(paket) > 35
    assert {n: o for n, o in orte.items() if not str(o).startswith("/w/")} == {}


def test_alle_zeichenketten_methoden_gibt_es(mpy, gebaut):
    """Jede Methode der Übersetzung, die so heißt wie eine von str, muss str in der Laufzeit auch haben."""
    namen = set()
    for p in (gebaut / "wandanzeige").rglob("*.py"):
        for k in ast.walk(ast.parse(p.read_text("utf-8"))):
            if isinstance(k, ast.Call) and isinstance(k.func, ast.Attribute) and ast.unparse(k.func.value) != "_h":
                if k.func.attr in dir(str) and not k.func.attr.startswith("__"):
                    namen.add(k.func.attr)
    assert {"split", "format", "startswith"} <= namen
    assert mpy("kleines", "fehlende_str_methoden", sorted(namen)) == []


@pytest.mark.parametrize("teil", [0, 1])  # zwei Läufe, damit jeder kurz bleibt
def test_szenen(mpy, teil):
    assert len(szenen.SZENEN) == 13
    namen = list(szenen.SZENEN)[teil::2]
    erwartet = soll(szenen.viele(namen))
    ist = mpy("szenen", "viele", namen)
    for name, (daten, bilder) in erwartet.items():
        assert ist[name][0] == daten, name
        assert ist[name][1] == bilder, name


def test_drehbuch(mpy):
    erwartet = soll(drehbuch.spur(300))
    assert {s[0] for s in erwartet} >= {"DASHBOARD", "ABFAHRTEN", "ROUTE", "AUSWAHL", "EINSTELLUNGEN_QR", "WARNUNG"}
    ist = mpy("drehbuch", "spur", 300)
    assert len(ist) == 300
    for i, (a, b) in enumerate(zip(ist, erwartet)):
        assert a == b, "Schritt %d" % i


def test_alexa(mpy):
    erwartet = soll(alexa.faelle())
    assert len(erwartet) >= 50
    assert len(alexa.intents()) == 21 and set(alexa.intents()) <= {f[1] for f in alexa.FAELLE}
    ist = mpy("alexa", "faelle")
    assert len(ist) == len(erwartet)
    for a, b in zip(ist, erwartet):
        if a[0] == "Datum unlesbar":  # erlaubt: MicroPython liest keine Kalenderwoche „2027-W10“
            assert (a[1], b[1]) == ("Für welchen Tag?", "Für welche Uhrzeit?")
            a[1] = b[1]
        assert a == b, a[0]


def test_zeitzone(mpy):
    erwartet = zone.zeilen()
    assert len(erwartet) == 3135
    assert mpy("zone", "zeilen") == erwartet


def beispiele():
    return {p.relative_to(FIXTURES).as_posix(): p.read_text("utf-8")
            for art in ("openboards", "transitous", "todoist", "wetter")
            for p in sorted((FIXTURES / art).glob("*.json"))}


def test_netzwege(mpy):
    erwartet = soll(asyncio.run(netz.abrufe(beispiele())))
    assert len(erwartet) == 20
    for name, wert in erwartet.items():
        fehler = isinstance(wert, list) and wert[:1] == ["QuelleFehler"]
        assert fehler != name.endswith("erfolg"), (name, wert)
    ist = mpy("netz", "abrufe", beispiele())
    # erlaubt: den Namen JSONDecodeError gibt es dort nicht
    erwartet = {n: [w[0], w[1].replace("JSONDecodeError", "ValueError")] if n.endswith("kaputt") else w
                for n, w in erwartet.items()}
    assert ist == erwartet


def test_objekte(mpy):
    dateien = beispiele()
    erwartet = soll(objekte.lies(dateien))
    assert len(erwartet) >= 11
    assert mpy("objekte", "lies", dateien) == erwartet


def test_gleichstand(mpy):
    erwartet = ["S0", ["S1", "S2", "S3"]]
    assert soll(kleines.gleichstand()) == erwartet
    assert mpy("kleines", "gleichstand") == erwartet


def test_umlaut(mpy):
    erwartet = ["MUELL", "MUELL", True]
    assert kleines.umlaut() == erwartet
    assert mpy("kleines", "umlaut") == erwartet


def test_gross_und_klein(mpy):
    liste = ["Müll", "ÄÖÜäöü", "Straße", "é Ç ñ × ÷", "Bus 999"]
    assert mpy("kleines", "texte", liste) == [[s.upper(), s.lower(), s.casefold()] for s in liste]


def test_druckbar_und_heimnetz(mpy):
    texte = ["", "abc ä €", "Müll-\U0001F600", "a\tb", "a\nb", "a\rb", "\0", "\x1f", "~", "\x7f", "\x85", "\xa0", "\xa1", "\xad", "\u1680",
             "\u2000", "\u200b", "\u2010", "\u2028", "\u202e", "\u2030", "\u205f", "\u2064", "\u2070", "\u3000", "\u3001", "\ue000", "\ufeff"]
    ips = ["192.168.1.5", "192.169.0.1", "10.0.0.2", "11.0.0.1", "172.15.255.255", "172.16.0.0", "172.31.255.255", "172.32.0.0",
           "127.0.0.1", "169.254.1.1", "169.255.0.1", "8.8.8.8", "100.64.0.1", "0.0.0.0", "", "kein-ip", "192.168.1.5, 8.8.8.8", None]
    assert mpy("kleines", "druckbar_und_heimnetz", texte, ips) == [[t.isprintable() for t in texte], [ist_heimnetz(ip) for ip in ips]]


def test_speichern_nur_bei_aenderung(mpy):
    ist = mpy("kleines", "speichern")
    assert ist[0] >= 1 and ist[1:] == [ist[0], ist[0]]


def test_dumps_sortiert(mpy):
    a, b = mpy("kleines", "dumps_sortiert")
    assert a == b == json.dumps({"a": "ä", "b": {"z": 1, "a": [2, {"y": 1, "x": None}]}},
                                sort_keys=True, ensure_ascii=False)


def test_einmalcode(mpy):
    erwartet = [6, True, False, True, False, False, True]
    assert kleines.einmalcode() == erwartet
    assert mpy("kleines", "einmalcode") == erwartet


def test_einstellungen_pruefen(mpy):
    kal = lambda farbe: [{"name": "K", "farbe": farbe}]
    pixoo = lambda ip="", k="A": {"ip": ip, "port": 80, "pfad": "/post", "helligkeit_tag": 1, "helligkeit_nacht": 1,
                                  "summer": True, "kuerzel": {"Ort": k}}
    liste = [["schlaf_ab", w] for w in ("00:00", "23:59", "19:00", "24:00", "7:00", "12:30x", "12:30\n", "ab")]
    liste += [["kalender", kal(f)] for f in ("#4a90d9", "#ABCDEF", "#abc", "#4a90d9f", "4a90d9", "#4a90dg", None)]
    liste += [["pixoo", pixoo(k=k)] for k in ("ab", "A1B", "ABCD", "", "Ä", "A B")]
    liste += [["pixoo", pixoo(ip)] for ip in (
        "192.168.1.5", "10.0.0.1", "172.16.0.1", "172.32.0.1", "127.0.0.1", "169.254.1.1", "8.8.8.8", "100.64.0.1",
        "0.0.0.0", "198.18.0.1", "240.0.0.1", "224.0.0.1", "192.168.001.5", "1.2.3", "a.b.c.d", "1.2.3.256")]
    erwartet = kleines.pruefungen(liste)
    assert True in erwartet and False in erwartet
    assert mpy("kleines", "pruefungen", liste) == erwartet


def test_sprachfilter(mpy):
    liste = [None, "", " ", "nur Busse", "NUR ZÜGE", "nur S9", "nur Bus 999", "Bus 999", "bus", "Zug S9",
             "x-bus Musterhausen Nord", "Bus/Bus Musterhausen Nord", "Omnibus 999 Musterhausen", "Linie 999", "nur linie S9", "Busse", "nurbus 9", "nur Bus Bahnhof", "Buslinie 9",
             "nur Bus 999 Musterhausen", "nur Zug S9 Musterhausen", "nur  zug   9",
             "die Züge", "alle Züge", "S-Bahn S9", "S-Bahn 9", "Buslinie 999", "Bahn", "Regionalzug", "U7", "X 90", "nur S-Bahn", "s. bahn", "S-Bahnen", "nur die Busse", "nur S 9", "s. 9", "die s9", "nur Linie S 9", "bus x 99", "S-Bahn Musterhausen"]
    assert mpy("kleines", "filter_formen", liste) == soll(kleines.filter_formen(liste))


def test_zeitstempel_ganzzahlig(mpy):
    assert mpy("kleines", "zeitstempel") == [1803884401, True, 3601, True, 0.5]


def test_einstellungen_speichern(mpy):
    erwartet = soll(kleines.einstellungen_speichern())
    assert mpy("kleines", "einstellungen_speichern") == erwartet


def test_reihenfolge_von_terminen_und_hinweisen(mpy):
    erwartet = soll(kleines.reihenfolge())
    namen = ["Zora", "Anna", "Müll", "b", "Kurs", "Xaver", "Dora"]
    assert erwartet == [["#00000%d" % i for i in range(7)], ["Hinweis " + n for n in namen]]
    assert mpy("kleines", "reihenfolge") == erwartet


def test_ohne_prognose(mpy):
    erwartet = [False, False, False, True, True, False, False, True, False, False, False, False, True, True]
    assert kleines.ohne_prognose() == erwartet
    assert mpy("kleines", "ohne_prognose") == erwartet


def test_favorit_gross_und_klein(mpy):
    erwartet = {"Sport": "B", "büro": "C"}
    assert kleines.favorit_gross_klein() == erwartet
    assert mpy("kleines", "favorit_gross_klein") == erwartet


def test_datum_ohne_zeit(mpy):
    erwartet = ["2027-03-01", None, None, None]
    assert kleines.datum_mit_zeit() == erwartet
    assert mpy("kleines", "datum_mit_zeit") == erwartet


def test_zeit_ausserhalb_der_jahre(mpy):
    assert mpy("kleines", "zeit_grenzen") == ["9999-12-31T23:59:59", "Fehler", "0001-01-01T00:00:00", "Fehler"]


def test_pfad_als_schluessel(mpy):
    assert mpy("kleines", "pfad_als_schluessel") == 2


def test_emoji_ist_ein_zeichen(mpy):
    """JSON schreibt Emoji als zwei Ersatzzeichen, die MicroPython nicht zusammensetzt; `netz` tut es."""
    titel = ["a \U0001F600 b", "\U0001F5D1\ufe0f Müll", "\ud83d", "\ude00\ud83dx", "kein \\ud83d\\ude00", "\U0010FFFF\U00010000"]
    texte = [json.dumps({"titel": t, "liste": [t]}) for t in titel]
    erwartet = kleines.emoji(texte)
    assert erwartet[0][0] == [97, 32, 0x1F600, 32, 98]
    assert mpy("kleines", "emoji", texte) == erwartet


def test_normalisieren_laesst_jedes_andere_zeichen_stehen(mpy):
    assert mpy("kleines", "passwort") == [97, 0xDE00, 98]  # sonst änderte es auch Passwörter


def test_protokoll_nennt_den_fehlertyp(mpy):
    zeilen = mpy("kleines", "protokoll")
    assert zeilen == ["Brücke: Befehl Syn fehlgeschlagen (KeyError)"]


@pytest.mark.parametrize("anfang, versatz", [((1970, 1, 1), 0), ((2000, 1, 1), 946684800)])
def test_unix_zeit_bei_jedem_nullpunkt(mpy, anfang, versatz):
    assert mpy("kleines", "zeit_ab", anfang) == [versatz, 1803884401, "2027-03-01T07:00:01+00:00", "2027-03-01", True]


def test_adressen(mpy):
    liste = ["https://gut.test", "https://Gut.Test:8443/a/b?c=d&e=http://x/#f", "wss://gut.test/pi", "ws://[::1]:8787/pi",
             "wss:///pi", "gut.test/pi", "http://127.0.0.1:80?a", "https://n:w@gut.test/x", "https://gut.test#a?b"]
    erwartet = kleines.adressen(liste)
    assert erwartet[1] == ["https", "Gut.Test:8443", "gut.test", 8443, "/a/b", "c=d&e=http://x/", "f"]
    assert mpy("kleines", "adressen", liste) == erwartet


def test_netz_hilfen(mpy):
    # die Reihenfolge in dicts ist dort beliebig: höchstens ein Parameter je Adresse
    liste = [["https://gut.test/kälte tag?a=1", {"text": "Müll & Co=+%"}], ["https://gut.test:8443", {"lat": 48.1}],
             ["http://192.168.1.5:9000/divoom_api", None], ["http://93.184.215.14/", None], ["http://gut.test/", None],
             ["https://gut.test:abc/", None], ["https://a b/", None], ["https://n:w@gut.test/", None]]
    liste += [[u, None] for u in (  # die eigene Fassung von urlsplit und ip_address darf hier nichts durchlassen
        "http://10.0.0.1.example.com/", "http://134744072/", "http://0x08080808/", "http://0x7f.1/", "http://010.0.0.1/",
        "http://10.0.0.1./", "http://[::1]/", "https://[::1]/", "http://[::ffff:8.8.8.8]/", "http://93.184.215.14\\@10.0.0.1/",
        "http://10.0.0.1\\@93.184.215.14/", "http://10.0.0.1@93.184.215.14/", "HTTP://93.184.215.14/", "HTTP://GUT.TEST/")]
    erwartet = kleines.netz_hilfen(liste)
    assert erwartet[0][1] == "/k%C3%A4lte%20tag?a=1&text=M%C3%BCll%20%26%20Co%3D%2B%25"
    assert [isinstance(x, str) for x in erwartet[:-3]] == [False] * 3 + [True] * 19
    assert mpy("kleines", "netz_hilfen", liste) == erwartet
