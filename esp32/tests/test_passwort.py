"""PBKDF2 des ESP32 gegen hashlib, die Umlaute dazu, und dass die Pausen darin keine Lücke lassen."""
import asyncio
import hashlib
import json
import unicodedata

import pytest

import uebersetzt
from test_webserver_pi import MODULE, chip, u  # noqa: F401 (Fixtures)

passwort = uebersetzt._eigene["geraet.passwort"]
PW = MODULE[0].PW
PASSWOERTER = ["test-passwort", "", "x" * 64, "x" * 65, "ü" * 200, "Mu\u0308ll-\U0001F600", "Müll-\U0001F601", "\U0001F600" * 40]


def soll(pw, salz, runden):
    return hashlib.pbkdf2_hmac("sha256", unicodedata.normalize("NFC", pw).encode(), salz, runden)


@pytest.mark.parametrize("runden", [1, 99, 100, 101])
def test_wie_hashlib(monkeypatch, runden):
    monkeypatch.setattr(passwort, "RUNDEN", runden)
    for pw in PASSWOERTER:
        for salz in (bytes(16), bytes(range(16))):
            assert passwort.rechne(pw, salz) == soll(pw, salz, runden) == asyncio.run(passwort.rechne_geteilt(pw, salz)), pw


def test_im_chip_gleich(mpy):
    assert mpy("kleines", "passwort_hashes", [json.dumps(pw) for pw in PASSWOERTER], 30) == [soll(pw, bytes(range(16)), 30).hex() for pw in PASSWOERTER]


def test_hmac_wie_die_bibliothek():
    import hmac
    eigenes = uebersetzt._eigene["wandanzeige.einstellungen_api"].hmac
    for schluessel in (b"", b"k" * 32, b"k" * 64, b"k" * 65):
        assert eigenes.new(schluessel, b"text", hashlib.sha256).hexdigest() == hmac.new(schluessel, b"text", "sha256").hexdigest()


def test_dazwischen_laeuft_anderes_weiter(monkeypatch):
    monkeypatch.setattr(passwort, "RUNDEN", 1000)

    async def ablauf():
        n = 0
        a = asyncio.create_task(passwort.rechne_geteilt("x", bytes(16)))
        while not a.done():
            n += 1
            await asyncio.sleep(0)
        assert n >= 10
    asyncio.run(ablauf())


def test_gleichzeitige_fehlversuche_umgehen_die_sperre_nicht(u):  # noqa: F811
    """Während eine Prüfung rechnet, kommen weitere: jede zählt schon beim Anfang."""
    async def t(c):
        await c.mit_passwort()
        gerechnet, echt = [], passwort.rechne_geteilt

        async def rechne(pw, salz):
            gerechnet.append(pw)
            await asyncio.sleep(0.2)
            return await echt(pw, salz)
        passwort.rechne_geteilt = rechne
        try:
            async def versuche(n):
                return [(await c.post("/api/anmelden", {"passwort": f"falsch-{n}-{i}"}))[0] for i in range(4)]
            alle = sum(await asyncio.gather(*[versuche(n) for n in range(4)]), [])
        finally:
            passwort.rechne_geteilt = echt
        assert len(gerechnet) == 5 and alle.count(403) == 5 and alle.count(429) == 11
        assert (await c.post("/api/anmelden", {"passwort": PW}))[0] == 429
        u.uhr.vor(sekunden=61)
        for _ in range(7):  # richtige Anmeldungen zählen nicht
            await c.anmelden()
    u.lauf(t)


def test_nur_einer_setzt_das_erste_passwort(u):  # noqa: F811
    async def t(c):
        antworten = await asyncio.gather(*[c.post("/api/passwort-setzen", {"passwort": f"passwort-{n}"}) for n in range(4)])
        assert sorted(a[0] for a in antworten) == [204, 403, 403, 403]
        n = next(i for i, a in enumerate(antworten) if a[0] == 204)
        await c.anmelden(f"passwort-{n}")
    u.lauf(t)


def test_waehrend_der_pruefung_geaendertes_passwort_gilt(u, monkeypatch):  # noqa: F811
    async def t(c):
        await c.mit_passwort()
        code, echt = u.kern.einmal_code.neu(u.uhr.jetzt()), passwort.rechne_geteilt

        async def rechne(pw, salz):
            if pw == PW:
                assert (await c.post("/api/passwort-neu", {"code": code, "passwort": "neues-passwort"}))[0] == 204
            return await echt(pw, salz)
        monkeypatch.setattr(passwort, "rechne_geteilt", rechne)
        assert (await c.post("/api/anmelden", {"passwort": PW}))[0] == 403
    u.lauf(t)
