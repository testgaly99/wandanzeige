"""Lokaler Ende-zu-Ende-Test (A3.2, Marker `e2e`): Alexa-Worker unter wrangler, Pi-Programm mit Demo-Daten, Anzeige im Browser.

Alles läuft auf diesem PC; erlaubt sind nur Verbindungen zu 127.0.0.1 und ::1 (D-78). Darum gilt:
- wrangler startet nur über `Wrangler.starte`: immer mit `--env test` und mit den drei Variablen
  (CLOUDFLARE_CF_FETCH_ENABLED=false, WRANGLER_SEND_METRICS=false, WRANGLER_HIDE_BANNER=true), höchstens einmal gleichzeitig.
- Der Netz-Wächter (`Waechter`) prüft jede Sekunde die TCP-Verbindungen des ganzen Prozessbaums. Eine fremde Gegenstelle
  beendet den Baum sofort; der Test scheitert dann mit „BLOCKED“. Er wird vor dem ersten wrangler-Start an harmlosen eigenen
  Prozessen geprüft (Fixture `waechter_geprueft`).
- Aufräumen mit `taskkill /PID <node> /T /F`, auch bei Fehlschlag; jeder Überlebende aus dem bekannten Baum wird einzeln
  beendet, auch wenn die Wurzel schon tot ist. Danach: Port frei, kein Prozess dieses Laufs übrig, keine cf.json;
  sonst Fehlschlag mit „BLOCKED“.
- Nach einem Treffer des Wächters oder einer cf.json startet wrangler nicht mehr und der ganze Lauf bricht ab (`pytest.exit`).
Die Szenarien bauen aufeinander auf (die Route aus 3 und 4 braucht 5, der Neustart in 6 braucht den Lauf davor) und laufen nur
gemeinsam: ein einzelnes Szenario mit `-k` scheitert.
Aufruf: .venv/Scripts/python -m pytest tests/test_e2e_lokal.py -m e2e
"""
import asyncio
import base64
import ctypes
import json
import logging
import os
import re
import socket
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from ctypes import wintypes
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import pytest

from wandanzeige import __main__ as haupt
from wandanzeige import ausgaenge, bruecke, demo
from wandanzeige import einstellungen as ein
from wandanzeige.modelle import BERLIN, UTC, Ort

pytestmark = pytest.mark.e2e

MODUL = sys.modules[__name__]  # Ersatz für Selbsttests per patch.object(MODUL, ...): setzt nur einen Namen, leert nie das Modul-Dict
PI = Path(__file__).resolve().parent.parent
CODE = PI.parent
WORKER = CODE / "worker"
WRANGLER_JS = WORKER / "node_modules" / "wrangler" / "bin" / "wrangler.js"
SIMULATOR = WORKER / "werkzeuge" / "alexa_sim.mjs"
TEST_CA_ORDNER = CODE / ".test-ca"  # steht in code/.gitignore
CA_DATEI = TEST_CA_ORDNER / "ca.json"
SKILL_ID = "amzn1.ask.skill.test-123"
PI_SCHLUESSEL = "test-pi-schluessel-0123456789abcdef"  # erfunden; der Worker verlangt mindestens 32 Zeichen
LOKAL = {"127.0.0.1", "::1"}
# D-78: ohne diese drei Variablen startet wrangler nie
WRANGLER_UMGEBUNG = {"CLOUDFLARE_CF_FETCH_ENABLED": "false", "WRANGLER_SEND_METRICS": "false", "WRANGLER_HIDE_BANNER": "true"}
NICHT_ERREICHBAR = "Die Anzeige ist gerade nicht erreichbar."
MARKE_SIGNATUR = '"ergebnis":"Signatur falsch"'  # Zeile im Worker-Log bei abgelehnter Signatur
START = datetime(2027, 3, 1, 7, 0, tzinfo=BERLIN)  # ein Montag
FEHLER_MAX = 3  # Startwert (D-67): so viele Fehlschläge der Wächter-Prüfung in Folge gelten als „blind“ (BLOCKED)


# =============================== Prozesse, Netz, Aufräumen (nur Windows) ===============================
class _Eintrag(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_wchar * 260)]


def alle_prozesse() -> dict:
    """{pid: (eltern_pid, exe-Name)} aller Prozesse (Toolhelp-Schnappschuss; schnell, ohne Unterprozess)."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Eintrag)]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if h in (None, ctypes.c_void_p(-1).value):
        raise OSError("Prozessliste nicht lesbar")
    e, aus = _Eintrag(), {}
    e.dwSize = ctypes.sizeof(_Eintrag)
    try:
        ok = k.Process32FirstW(h, ctypes.byref(e))
        while ok:
            aus[e.th32ProcessID] = (e.th32ParentProcessID, e.szExeFile)
            ok = k.Process32NextW(h, ctypes.byref(e))
    finally:
        k.CloseHandle(h)
    return aus


def prozess_start(pid: int):
    """Startzeit (FILETIME als Zahl) oder None, wenn sie sich nicht lesen lässt (Zugriff verweigert, Prozess schon weg)."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = ctypes.c_void_p
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        t = [wintypes.FILETIME() for _ in range(4)]
        if not k.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
            return None
        return (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime
    finally:
        k.CloseHandle(h)


def prozessbaum(wurzel: int, prozesse=None, start=None, unlesbar=None) -> dict:
    """{pid: exe} der Wurzel und aller Nachkommen. Gibt es die Wurzel nicht (mehr), ist der Baum leer.
    Ein Prozess zählt nur als Kind, wenn er nicht älter ist als sein Elternprozess: Windows vergibt PIDs wieder, und die
    Eltern-PID eines längst toten Elternprozesses würde sonst fremde Prozesse in den Baum ziehen (und beenden).
    Ist eine Startzeit nicht lesbar, zählt der Prozess nicht als Kind; er steht dann in `unlesbar` [(pid, exe)]."""
    prozesse = alle_prozesse() if prozesse is None else prozesse
    start = prozess_start if start is None else start
    if wurzel not in prozesse:
        return {}
    baum, neu = {wurzel: prozesse[wurzel][1]}, [wurzel]
    while neu:
        eltern = neu.pop()
        for pid, (ppid, exe) in prozesse.items():
            if ppid == eltern and pid not in baum:
                s_kind, s_eltern = start(pid), start(eltern)
                if s_kind is None or s_eltern is None:
                    if unlesbar is not None:
                        unlesbar.append((pid, exe))
                    continue
                if s_kind < s_eltern:
                    continue
                baum[pid] = exe
                neu.append(pid)
    return baum


def _adresse(text: str):
    host, _, port = text.rpartition(":")
    return host.strip("[]"), int(port) if port.isdigit() else 0


def tcp_verbindungen() -> list:
    """[(pid, lokal, fremd, zustand)] aus `netstat -ano`, ohne lauschende Sockets (die haben keine Gegenstelle)."""
    ausgabe = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, timeout=30).stdout
    liste = []
    for zeile in ausgabe.splitlines():
        t = zeile.split()
        if len(t) == 5 and t[0] == "TCP" and t[3] != "LISTENING" and t[4].isdigit():
            liste.append((int(t[4]), _adresse(t[1]), _adresse(t[2]), t[3]))
    return liste


BLOCKED_EXIT_CODE = 7  # pytest belegt 0 bis 5 selbst; 7 heißt hier: BLOCKED (D-78)


def blockiert(text: str):
    """Bricht den ganzen Lauf ab (D-78): kein weiteres Szenario, kein weiterer wrangler-Start."""
    pytest.exit(f"BLOCKED: {text}", returncode=BLOCKED_EXIT_CODE)


_ABBAU_GEMELDET: list = []


def blockiere_im_abbau(text: str):
    """BLOCKED aus einem Teardown: nur die erste Meldung wird zum `Exit` (7). Eine zweite im selben Abbau ergäbe eine
    BaseExceptionGroup und Exit 1; sie wird nur ausgegeben (und steht in MESSUNG)."""
    if _ABBAU_GEMELDET:
        print(f"weitere BLOCKED-Meldung im Abbau: {text}")
        return
    _ABBAU_GEMELDET.append(text)
    blockiert(text)


def _taskkill(*args):
    """Ein `taskkill`-Aufruf; Zeitüberschreitung oder Fehler beim Start dürfen das Beenden der übrigen Prozesse nicht stoppen."""
    try:
        subprocess.run(["taskkill", *args, "/F"], capture_output=True, timeout=60)
    except (subprocess.TimeoutExpired, OSError):
        pass


def beende_baum(pid: int, gesehen: dict | None = None) -> list:
    """`taskkill /PID <pid> /T /F` (Windows beendet Kinder wie workerd sonst nicht mit), in jedem Fall, auch wenn Toolhelp
    wirft (dann gilt nur der bisher gesehene Baum). Ist die Wurzel schon tot, erreicht `/T` die Enkel nicht mehr: darum wird
    jeder Überlebende aus dem bekannten Baum (`gesehen` und der Baum vor dem Beenden) einzeln beendet. Liefert die Prozesse,
    die danach noch leben; leer heißt: alles weg. Lässt sich das nicht prüfen (Toolhelp wirft), gilt der ganze bekannte Baum als übrig."""
    try:
        bekannt = prozessbaum(pid)
    except OSError:
        bekannt = {}
    baum = {**(gesehen or {}), **bekannt}

    def lebende():
        try:
            jetzt = alle_prozesse()
        except OSError:
            return list(baum.items()) or [(pid, "unbekannt")]  # nicht prüfbar: nie „alles weg“ melden, auch ohne bekannten Baum
        return [(p, e) for p, e in baum.items() if p in jetzt and jetzt[p][1] == e]  # gleiche pid UND gleicher Name

    _taskkill("/PID", str(pid), "/T")
    for p, _ in lebende():
        _taskkill("/PID", str(p))
    for _ in range(100):
        uebrig = lebende()
        if not uebrig:
            return []
        time.sleep(0.1)
    return uebrig


def freier_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def port_frei(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _startzeit(pid: int) -> str:
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", f"(Get-Process -Id {int(pid)}).StartTime.ToString('s')"],
                           capture_output=True, text=True, timeout=30)
        return r.stdout.strip() or "unbekannt"
    except (subprocess.TimeoutExpired, OSError):
        return "unbekannt"


def pruefe_fremde_workerd(prozesse=None):
    """Lebt vor dem Start schon ein `workerd.exe`, ist er nicht von diesem Lauf: BLOCKED mit PID und Startzeit, er wird nicht beendet."""
    try:
        prozesse = alle_prozesse() if prozesse is None else prozesse
    except OSError as x:
        blockiert(f"Prozessliste nicht lesbar, die Vorprüfung auf fremde workerd.exe geht nicht: {x}")
    fremd = [pid for pid, (_, exe) in prozesse.items() if exe.lower() == "workerd.exe"]
    if fremd:
        blockiert("vor dem Lauf lebt schon workerd.exe (nicht von diesem Lauf, nichts beendet): "
                  + ", ".join(f"PID {pid} seit {_startzeit(pid)}" for pid in fremd))


def lan_ip():
    """Eigene Adresse im Heimnetz, ohne Paket (UDP-connect wählt nur die Route); None ohne Netz."""
    try:
        return haupt.heim_ip()
    except OSError:
        return None


class Waechter:
    """Prüft etwa jede Sekunde, mit wem der Prozessbaum von `wurzel` verbunden ist. Erlaubt sind nur 127.0.0.1 und ::1.
    Bei einer fremden Gegenstelle: Eintrag in `fremd` (Adresse, Port, Zeitpunkt), dann `bei_alarm()`.
    shortcut: nur TCP und nur Momentaufnahmen im Sekundentakt; eine Verbindung, die kürzer als eine Sekunde lebt,
    und UDP (DNS) sieht er nicht. Genügt als Sicherung zu D-78, ersetzt aber keine Firewall."""

    def __init__(self, wurzel: int, bei_alarm=None, takt_s: float = 1.0):
        self.wurzel, self._alarm, self._takt = wurzel, bei_alarm, takt_s
        self.pruefungen, self.gegenstellen, self.fremd, self.baum, self.unlesbar = 0, set(), [], {}, set()
        self.fehler, self.fehler_folge, self.blind, self._blind_text = None, 0, False, None
        self._stop = threading.Event()
        self._faden = threading.Thread(target=self._lauf, daemon=True)

    def starte(self):
        self.pruefe()  # die erste Prüfung sofort
        self._faden.start()
        return self

    def _lauf(self):
        while not self._stop.wait(self._takt):
            try:
                self.pruefe()
                self.fehler_folge = 0
            except Exception as x:  # ein kaputter Aufruf darf den Wächter nicht still beenden
                self.fehler, self.fehler_folge = repr(x), self.fehler_folge + 1
                if self.fehler_folge == FEHLER_MAX:  # Ruling A3.2-R3: ein blinder Wächter ist kein Schutz, also BLOCKED
                    self.blind = True  # Zahl, Fehler und Zeit werden jetzt eingefroren: der Text bleibt für Alarm und Bericht gleich
                    self._blind_text = (f"Wächter blind, {self.fehler_folge} Prüfungen in Folge fehlgeschlagen: {self.fehler} "
                                        f"(um {datetime.now().astimezone().isoformat(timespec='seconds')})")
                    if self._alarm is not None:
                        self._alarm(self)

    def problem(self):
        """Text für BLOCKED (Adresse, Port, Zeit) bei einem Treffer oder einem blinden Wächter, sonst None."""
        if self.fremd:
            a, port, zeit, prozess, zustand = self.fremd[0]
            return f"fremde Gegenstelle {a}:{port} um {zeit} ({prozess}, {zustand})"
        return self._blind_text if self.blind else None

    def pruefe(self):
        unlesbar = []
        baum = prozessbaum(self.wurzel, unlesbar=unlesbar)
        self.unlesbar.update(unlesbar)  # sichtbar machen: diese Prozesse wurden nicht überwacht (und nie beendet)
        self.baum.update(baum)
        for pid, lokal, fremd, zustand in tcp_verbindungen():
            if pid in baum:
                self.gegenstellen.add(fremd)
                if fremd[0] not in LOKAL:
                    self.fremd.append((fremd[0], fremd[1], datetime.now().astimezone().isoformat(timespec="seconds"),
                                       baum[pid], zustand))
                    if self._alarm is not None:
                        self._alarm(self)
        self.pruefungen += 1

    def stoppe(self):
        self._stop.set()
        if self._faden.is_alive():
            self._faden.join(10)


# =============================== Selbsttest des Wächters an harmlosen eigenen Prozessen ===============================
_ELTERN = """import socket, subprocess, sys, time
bind_host, port, ziel = sys.argv[1], int(sys.argv[2]), sys.argv[3]
srv = socket.socket(); srv.bind((bind_host, port)); srv.listen()
kind = subprocess.Popen([sys.executable, "-c",
    "import socket, sys, time; s = socket.create_connection((sys.argv[1], int(sys.argv[2]))); time.sleep(120)", ziel, str(port)])
conn, _ = srv.accept()
print("bereit", flush=True)
time.sleep(120)
"""


def _harmloser_prozess(ordner: Path, bind_host: str, ziel: str):
    """Elternprozess mit lauschendem Port und einem Kind, das sich mit `ziel` verbindet. Liefert (Popen, Port)."""
    skript = ordner / "harmlos.py"
    skript.write_text(_ELTERN, encoding="utf-8", newline="\n")
    port = freier_port()
    p = subprocess.Popen([sys.executable, str(skript), bind_host, str(port), ziel], stdout=subprocess.PIPE, text=True)
    t = threading.Timer(30, p.kill)
    t.start()
    try:
        if p.stdout.readline().strip() != "bereit":
            raise RuntimeError("harmloser Testprozess meldet sich nicht")
    finally:
        t.cancel()
    return p, port


def _warte_auf_pruefungen(w: Waechter, wie_viele=3, frist_s=30):
    ende = time.monotonic() + frist_s
    ziel = w.pruefungen + wie_viele
    while w.pruefungen < ziel and time.monotonic() < ende:
        time.sleep(0.2)
    assert w.pruefungen >= ziel, f"Wächter prüft nicht (Fehler: {w.fehler})"


def meldung_vollstaendig(meldung: str, ip: str, port: int) -> bool:
    """Adresse, Port und Zeit müssen im selben Satzteil stehen (nicht irgendeine Ziffer irgendwo)."""
    return bool(re.match(rf"BLOCKED: fremde Gegenstelle {re.escape(ip)}:{port} um \d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\d", meldung))


def selbsttest_waechter(ordner: Path) -> dict:
    """Prüft Wächter und Aufräumen, bevor wrangler zum ersten Mal startet. Liefert die Zahlen für den Bericht."""
    erg = {}
    # 1. Eine Verbindung zu 127.0.0.1 muss er sehen und darf nicht anschlagen.
    p, port = _harmloser_prozess(ordner, "127.0.0.1", "127.0.0.1")
    w = Waechter(p.pid).starte()
    try:
        _warte_auf_pruefungen(w)
        erg["lokal"] = {"pruefungen": w.pruefungen, "gegenstellen": sorted(w.gegenstellen), "fremd": list(w.fremd),
                        "baum": sorted(set(w.baum.values()))}
        assert ("127.0.0.1", port) in w.gegenstellen or any(g[0] == "127.0.0.1" for g in w.gegenstellen)
        assert w.fremd == []
        # 2. Aufräumen: Baum weg, Port frei
        rest = beende_baum(p.pid, w.baum)
        erg["beenden"] = {"uebrig": rest, "port_frei": port_frei(port), "baum_groesse": len(w.baum)}
        assert rest == [] and port_frei(port)
    finally:
        w.stoppe()
        beende_baum(p.pid)
        p.stdout.close()
    # 3. Eine fremde Gegenstelle (die eigene Heimnetz-Adresse, es geht kein Paket ins Internet) muss anschlagen.
    ip = lan_ip()
    erg["lan_ip_vorhanden"] = ip is not None
    if ip is None:
        return erg
    p, port = _harmloser_prozess(ordner, "0.0.0.0", ip)
    alarme = []

    def alarm(x):  # wie `Wrangler._alarm`: der Alarm beendet den Baum sofort
        beende_baum(p.pid, x.baum)
        alarme.append(len(x.fremd))
    w = Waechter(p.pid, bei_alarm=alarm).starte()
    try:
        _warte_auf_pruefungen(w)
        erg["fremd"] = {"pruefungen": w.pruefungen, "treffer": len(w.fremd), "alarme": len(alarme),
                        "gegenstelle_ist_lan": bool(w.fremd) and w.fremd[0][0] == ip}  # die Adresse selbst nie in den Bericht
        assert w.fremd and alarme
        erg["fremd"]["baum_nach_alarm"] = prozessbaum(p.pid)
        assert erg["fremd"]["baum_nach_alarm"] == {}, "der Alarm hat den Baum nicht beendet"
    finally:
        w.stoppe()
        erg.setdefault("fremd", {})["uebrig"] = beende_baum(p.pid, w.baum)
        p.stdout.close()
    return erg


def selbsttest_aufraeumen(ordner: Path) -> dict:
    """Die Aufräumwege von `Wrangler` an harmlosen eigenen Prozessen (nicht an wrangler)."""
    erg = {}
    assert not Wrangler.laeuft
    # Fall 1: Der Start des Wächters wirft. Der Baum wird sofort beendet, `laeuft` ist wieder False.
    p, _ = _harmloser_prozess(ordner, "127.0.0.1", "127.0.0.1")
    w = Wrangler(ordner, {}, 0, 0)
    w.proc, Wrangler.laeuft = p, True
    vorher = len(ALLE_WAECHTER)
    try:
        with mock.patch.object(Waechter, "starte", side_effect=OSError("netstat nicht lesbar")):
            with pytest.raises(OSError):
                w.bewache()
        erg["waechter_start_wirft"] = {"baum_danach": prozessbaum(p.pid), "laeuft": Wrangler.laeuft, "proc": w.proc,
                                       "neue_waechter": len(ALLE_WAECHTER) - vorher}
    finally:
        Wrangler.laeuft = False
        beende_baum(p.pid)
        p.stdout.close()
    # Fall 2: Die Wurzel ist schon tot, ein Enkel lebt. Er wird einzeln beendet.
    p, _ = _harmloser_prozess(ordner, "127.0.0.1", "127.0.0.1")
    gesehen = prozessbaum(p.pid)
    p.kill()  # nur die Wurzel: `taskkill /T` fände die Kinder danach nicht mehr
    p.wait(10)
    enkel = {pid: e for pid, e in gesehen.items() if pid != p.pid}
    lebt_vorher = [pid for pid in enkel if pid in alle_prozesse()]
    try:
        rest = beende_baum(p.pid, gesehen)
        erg["wurzel_tot"] = {"enkel": len(enkel), "enkel_lebten_vorher": len(lebt_vorher), "uebrig": rest,
                             "enkel_danach": [pid for pid in enkel if pid in alle_prozesse()]}
    finally:
        p.stdout.close()
        beende_baum(p.pid, gesehen)
    # Fall 3: `stoppe` verträgt einen fehlenden Wächter und setzt `laeuft` immer zurück.
    p, _ = _harmloser_prozess(ordner, "127.0.0.1", "127.0.0.1")
    w = Wrangler(ordner, {}, 0, 0)
    w.proc, w.waechter, Wrangler.laeuft = p, None, True
    try:
        bericht = w.stoppe()
        if bericht["cf_json"]:  # jeder Aufruf, der cf.json sucht oder löscht, wertet das Ergebnis aus (D-78)
            blockiert(f"cf.json gefunden und gelöscht: {bericht['cf_json']}")
        erg["stoppe_ohne_waechter"] = {"baum_danach": prozessbaum(p.pid), "laeuft": Wrangler.laeuft, "proc": w.proc,
                                       "uebrig": bericht.get("uebrig")}
    finally:
        Wrangler.laeuft = False
        beende_baum(p.pid)
        p.stdout.close()
    # Fall 4: Toolhelp wirft beim Beenden. `taskkill /T` läuft trotzdem, der Baum ist danach weg.
    p, _ = _harmloser_prozess(ordner, "127.0.0.1", "127.0.0.1")

    def toolhelp_kaputt():
        raise OSError("Prozessliste nicht lesbar")
    try:
        warf = None
        try:
            with mock.patch.object(MODUL, "alle_prozesse", toolhelp_kaputt):
                beende_baum(p.pid)
        except Exception as x:
            warf = repr(x)
        erg["toolhelp_wirft"] = {"warf": warf, "baum_danach": prozessbaum(p.pid)}
    finally:
        beende_baum(p.pid)
        p.stdout.close()
    # Fall 5: `taskkill /T` läuft in eine Zeitüberschreitung. Die übrigen bekannten Prozesse werden trotzdem einzeln beendet.
    p, _ = _harmloser_prozess(ordner, "127.0.0.1", "127.0.0.1")
    gesehen, echt = prozessbaum(p.pid), subprocess.run

    def run_mit_timeout_bei_baum(args, *a, **k):
        if "/T" in args:
            raise subprocess.TimeoutExpired(args, 1)
        return echt(args, *a, **k)
    try:
        warf = None
        try:
            with mock.patch.object(subprocess, "run", side_effect=run_mit_timeout_bei_baum):
                rest = beende_baum(p.pid, gesehen)
        except Exception as x:
            rest, warf = None, repr(x)
        erg["taskkill_timeout"] = {"warf": warf, "uebrig": rest, "baum_danach": prozessbaum(p.pid)}
    finally:
        beende_baum(p.pid, gesehen)
        p.stdout.close()
    # Fall 6: Blinder Wächter (ruling A3.2-R3). Scheitern seine Prüfungen FEHLER_MAX-mal in Folge, wird der Baum beendet
    # und `problem()` meldet es (der Lauf bricht dann ab).
    p, _ = _harmloser_prozess(ordner, "127.0.0.1", "127.0.0.1")
    alarme = []

    def alarm_blind(x):
        beende_baum(p.pid, x.baum)
        alarme.append(x.problem())

    def netstat_kaputt():
        raise OSError("netstat nicht lesbar")
    w = Waechter(p.pid, bei_alarm=alarm_blind, takt_s=0.2).starte()
    try:
        with mock.patch.object(MODUL, "tcp_verbindungen", netstat_kaputt):
            ende = time.monotonic() + 20
            while not alarme and time.monotonic() < ende:
                time.sleep(0.1)
            erste = w.problem()
            time.sleep(0.8)  # der Wächter-Faden scheitert weiter: Zahl und Zeit im Text dürfen sich nicht mehr ändern
            eingefroren = bool(erste) and w.problem() == erste
        erg["blinder_waechter"] = {"alarme": len(alarme), "problem": w.problem(), "folge": w.fehler_folge,
                                   "baum_danach": prozessbaum(p.pid), "eingefroren": eingefroren}
    finally:
        w.stoppe()
        beende_baum(p.pid, w.baum)
        p.stdout.close()
    # Fall 7: Treffer beim Start ergibt BLOCKED mit Adresse, Port und Zeit, über dieselbe Startlogik (`warte_bereit`) wie bei wrangler.
    ip = lan_ip()
    if ip is not None:
        p, _ = _harmloser_prozess(ordner, "0.0.0.0", ip)
        w = Wrangler(ordner, {}, 0, 0)
        w.proc, Wrangler.laeuft = p, True
        n = len(ALLE_WAECHTER)
        try:
            w.bewache()  # die erste Prüfung trifft und beendet den Baum schon hier
            with pytest.raises(pytest.exit.Exception) as ex:
                w.warte_bereit(5)
            meldung = ex.value.msg
            erg["treffer_beim_start"] = {"blocked": meldung.startswith("BLOCKED: fremde Gegenstelle"), "adresse": ip in meldung,
                                         "meldung_vollstaendig": meldung_vollstaendig(meldung, ip, w.waechter.fremd[0][1]),
                                         "baum_danach": prozessbaum(p.pid)}
        finally:
            del ALLE_WAECHTER[n:]  # der absichtliche Treffer darf spätere Starts und Tests nicht blockieren
            Wrangler.laeuft = False
            if w.waechter:
                w.waechter.stoppe()
            beende_baum(p.pid)
            p.stdout.close()
    # Fall 8: Eine cf.json vor dem Lauf ergibt BLOCKED (wird gelöscht, aber nicht still), auch vor jedem wrangler-Start.
    erg.update(_fall_cf(ordner))
    # Fall 9: Ein Abbruch (KeyboardInterrupt) mitten in `stoppe`: `proc` und `laeuft` bleiben, der Baum gilt als unbeendet.
    p, _ = _harmloser_prozess(ordner, "127.0.0.1", "127.0.0.1")
    w = Wrangler(ordner, {}, 0, 0)
    w.proc, w.waechter, Wrangler.laeuft = p, None, True
    try:
        abgebrochen = False
        with mock.patch.object(MODUL, "beende_baum", side_effect=KeyboardInterrupt):
            try:
                w.stoppe()
            except KeyboardInterrupt:
                abgebrochen = True
        erg["stoppe_abbruch"] = {"abgebrochen": abgebrochen, "proc_gesetzt": w.proc is not None, "laeuft": Wrangler.laeuft}
    finally:
        Wrangler.laeuft = False
        beende_baum(p.pid)
        p.stdout.close()
    return erg


def _fall_cf(ordner: Path) -> dict:
    """Fall 8. Nur der eigene Ordner wird durchsucht (`finde_cf_json` ersetzt): eine echte cf.json an einem echten Ort
    würde sonst das Ergebnis verfälschen und ungewollt gelöscht (der echte Lauf prüft die echten Orte selbst)."""
    erg = {}
    cf_ordner = ordner / "cf-vorab"
    cf_ordner.mkdir()
    cf = cf_ordner / "cf.json"
    cf.write_text("{}", encoding="utf-8")
    with mock.patch.object(MODUL, "finde_cf_json", return_value=[]):
        with pytest.raises(pytest.exit.Exception) as ex:
            pruefe_vor_dem_lauf(extra=[cf_ordner])
        erg["cf_vor_dem_lauf"] = {"blocked": ex.value.msg.startswith("BLOCKED"), "geloescht": not cf.exists()}
        cf.write_text("{}", encoding="utf-8")
        w = Wrangler(cf_ordner, {}, 0, 0)  # `starte` prüft den eigenen Ordner, bevor ein Prozess entsteht
        with pytest.raises(pytest.exit.Exception) as ex:
            w.starte()
    erg["cf_vor_start"] = {"blocked": ex.value.msg.startswith("BLOCKED"), "geloescht": not cf.exists(), "proc": w.proc,
                           "laeuft": Wrangler.laeuft}
    return erg


@pytest.fixture(scope="session")
def waechter_geprueft(tmp_path_factory):
    pruefe_vor_dem_lauf()  # zuerst: eine cf.json vor dem Lauf ergibt BLOCKED, bevor irgendetwas sie löschen kann
    pruefe_fremde_workerd()  # ebenso ein fremder workerd.exe (nichts davon wird beendet)
    ordner = tmp_path_factory.mktemp("waechter")
    return {**selbsttest_waechter(ordner), "aufraeumen": selbsttest_aufraeumen(ordner)}


def test_waechter_sieht_lokale_verbindung_und_raeumt_auf(waechter_geprueft):
    e = waechter_geprueft
    assert e["lokal"]["fremd"] == [] and e["lokal"]["gegenstellen"], e
    assert e["beenden"] == {**e["beenden"], "uebrig": [], "port_frei": True}


def test_waechter_schlaegt_bei_fremder_gegenstelle_an(waechter_geprueft):
    e = waechter_geprueft
    if not e["lan_ip_vorhanden"]:
        pytest.skip("keine Heimnetz-Adresse: Alarm nicht prüfbar (dann kein wrangler-Lauf, BLOCKED)")
    assert e["fremd"]["treffer"] >= 1 and e["fremd"]["alarme"] >= 1 and e["fremd"]["gegenstelle_ist_lan"]
    assert e["fremd"]["uebrig"] == []
    assert e["fremd"]["baum_nach_alarm"] == {}, "der Alarm muss den Baum über den Rückruf beenden"


def pruefe_aufraeumen(a: dict):
    """Die Zusicherungen zu den Aufräum-Selbsttests. Auch `umgebung` ruft sie vor dem wrangler-Start auf (A4.4 (a))."""
    assert a["waechter_start_wirft"] == {"baum_danach": {}, "laeuft": False, "proc": None, "neue_waechter": 0}, a
    w = a["wurzel_tot"]
    assert w["enkel"] >= 1 and w["enkel_lebten_vorher"] >= 1, "der Test braucht einen lebenden Enkel bei toter Wurzel"
    assert w["uebrig"] == [] and w["enkel_danach"] == [], a
    assert a["stoppe_ohne_waechter"] == {"baum_danach": {}, "laeuft": False, "proc": None, "uebrig": []}, a
    assert a["toolhelp_wirft"] == {"warf": None, "baum_danach": {}}, a  # Toolhelp kaputt: `taskkill /T` läuft trotzdem
    assert a["taskkill_timeout"] == {"warf": None, "uebrig": [], "baum_danach": {}}, a
    b = a["blinder_waechter"]
    assert b["alarme"] == 1 and "blind" in b["problem"] and b["folge"] >= 3 and b["baum_danach"] == {}, a
    assert b["eingefroren"], a
    if "treffer_beim_start" in a:  # ohne Heimnetz-Adresse nicht prüfbar (wie der Alarm-Test)
        assert all(v for k, v in a["treffer_beim_start"].items() if k != "baum_danach"), a
        assert a["treffer_beim_start"]["baum_danach"] == {}, a
    assert a["cf_vor_dem_lauf"] == {"blocked": True, "geloescht": True}, a
    assert a["cf_vor_start"] == {"blocked": True, "geloescht": True, "proc": None, "laeuft": False}, a
    assert a["stoppe_abbruch"] == {"abgebrochen": True, "proc_gesetzt": True, "laeuft": True}, a


def test_aufraeumen_bei_fehlschlag_an_harmlosen_prozessen(waechter_geprueft):
    pruefe_aufraeumen(waechter_geprueft["aufraeumen"])


# =============================== Selbsttests zu den Nacharbeiten A4.4 (harmlose Prozesse, kein wrangler) ===============================
def test_beende_baum_meldet_bei_kaputtem_toolhelp_nicht_alles_weg(tmp_path):  # NP2-M1
    p, _ = _harmloser_prozess(tmp_path, "127.0.0.1", "127.0.0.1")
    try:
        with mock.patch.object(MODUL, "alle_prozesse", side_effect=OSError("kaputt")), mock.patch.object(MODUL, "_taskkill"):
            rest = beende_baum(p.pid)  # kein Baum bekannt, nichts prüfbar, der Prozess lebt absichtlich weiter
        assert rest == [(p.pid, "unbekannt")], rest
    finally:
        beende_baum(p.pid)
        p.stdout.close()


def test_prozessbaum_zaehlt_nur_echte_kinder():  # R29: PID-Wiederverwendung
    prozesse = {1: (0, "wurzel.exe"), 2: (1, "kind.exe"), 3: (1, "aelter.exe"), 4: (1, "unlesbar.exe"), 5: (2, "enkel.exe")}
    zeiten = {1: 100, 2: 200, 3: 50, 4: None, 5: 300}  # 3 ist älter als sein „Elternprozess“: nur die Nummer wurde wiederverwendet
    unlesbar = []
    baum = prozessbaum(1, prozesse, start=zeiten.get, unlesbar=unlesbar)
    assert baum == {1: "wurzel.exe", 2: "kind.exe", 5: "enkel.exe"}, baum
    assert unlesbar == [(4, "unlesbar.exe")], unlesbar


def test_prozessbaum_erkennt_echten_baum_vollstaendig(tmp_path):  # R29, harmlose echte Prozesse
    p = subprocess.Popen(["cmd", "/c", "ping -n 30 127.0.0.1 > nul"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        unlesbar, ende = [], time.monotonic() + 10
        baum = {}
        while "PING.EXE" not in {e.upper() for e in baum.values()} and time.monotonic() < ende:
            unlesbar.clear()
            baum = prozessbaum(p.pid, unlesbar=unlesbar)
            time.sleep(0.2)
        assert "PING.EXE" in {e.upper() for e in baum.values()} and p.pid in baum, (baum, unlesbar)
        assert unlesbar == [], unlesbar
    finally:
        beende_baum(p.pid)


def test_zwei_blockiert_im_selben_abbau_geben_exit_7(tmp_path):  # NP2-M2
    """Echter pytest-Lauf in einem Unterprozess: Wächter mit Treffer, dann Abbau der Fixture `netz_waechter_meldet_nichts`
    und `_schlussbericht` im selben Teardown. Erwartet: Exit 7, genau eine BLOCKED-Meldung, keine ExceptionGroup."""
    (tmp_path / "test_zwei.py").write_text(f"""
import sys, types
sys.path.insert(0, {str(Path(__file__).parent)!r})
import pytest
import test_e2e_lokal as e
from test_e2e_lokal import netz_waechter_meldet_nichts
e.TEST_CA_ORDNER = __import__("pathlib").Path({str(tmp_path)!r})
e.finde_cf_json = lambda: []  # nie echte cf.json-Orte durchsuchen oder löschen (wie in `_fall_cf`)

@pytest.fixture(scope="module")
def umg():
    w = e.Waechter(0)
    w.fremd = [("203.0.113.9", 443, "2027-03-01T07:00:00+01:00", "node.exe", "ESTABLISHED")]
    e.ALLE_WAECHTER.append(w)
    yield types.SimpleNamespace(wrangler=types.SimpleNamespace(ordner=__import__("pathlib").Path({str(tmp_path / "arbeit")!r}), proc=None))
    e._schlussbericht(types.SimpleNamespace(wrangler=types.SimpleNamespace(ordner=__import__("pathlib").Path({str(tmp_path / "arbeit")!r}), proc=None)), {{}}, [])

def test_x(umg):
    pass
""", encoding="utf-8", newline="\n")
    (tmp_path / "leer.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "arbeit").mkdir()  # eigener Arbeitsordner des Unterprozesses, getrennt vom Platzhalter
    echt = tmp_path / "echter-ort"  # Platzhalter für einen echten cf.json-Ort: `finde_cf_json` liest MINIFLARE_CACHE_DIR
    echt.mkdir()
    (echt / "cf.json").write_text("{}", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(PI), "PYTEST_ADDOPTS": "", "MINIFLARE_CACHE_DIR": str(echt)}
    r = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-c", str(tmp_path / "leer.ini"), "test_zwei.py", "-q"],
                       cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    text = r.stdout + r.stderr
    assert (echt / "cf.json").exists(), "der Unterprozess hat einen echten cf.json-Ort durchsucht und still gelöscht (D-78 Punkt 4)"
    assert r.returncode == BLOCKED_EXIT_CODE and "ExceptionGroup" not in text and text.count("BLOCKED: fremde Gegenstelle") == 1, (r.returncode, text[-1500:])


def test_blinder_waechter_friert_text_ein():  # NP2-M3
    w = Waechter(os.getpid(), takt_s=0.05)
    with mock.patch.object(Waechter, "pruefe", side_effect=OSError("netstat nicht lesbar")):
        w._faden.start()
        try:
            ende = time.monotonic() + 10
            while not w.problem() and time.monotonic() < ende:
                time.sleep(0.02)
            erste = w.problem()
            time.sleep(0.6)
            assert erste and "blind" in erste and w.problem() == erste, (erste, w.problem())
        finally:
            w.stoppe()


def test_meldung_vollstaendig_ist_nicht_immer_wahr():  # NP2-M4
    ok = "BLOCKED: fremde Gegenstelle 192.0.2.5:5555 um 2027-03-01T07:00:00+01:00 (python.exe, ESTABLISHED)"
    assert meldung_vollstaendig(ok, "192.0.2.5", 5555)
    assert not meldung_vollstaendig(ok.replace(":5555", ":9999"), "192.0.2.5", 5555), "falscher Port"
    assert not meldung_vollstaendig(ok.replace("192.0.2.5:5555", "192.0.2.5"), "192.0.2.5", 5555), "kein Port"
    assert not meldung_vollstaendig(ok.replace("2027-03-01T07:00:00+01:00", "gleich"), "192.0.2.5", 5555), "keine Zeit"
    assert not meldung_vollstaendig(ok.replace("192.0.2.5", "192.0.2.6"), "192.0.2.5", 5555), "falsche Adresse"


def test_cf_selbsttest_beruehrt_keine_echten_orte(tmp_path):  # NP2-M4
    echt = tmp_path / "echt"
    echt.mkdir()
    (echt / "cf.json").write_text("{}", encoding="utf-8")
    with mock.patch.object(MODUL, "finde_cf_json", return_value=[echt / "cf.json"]):
        erg = _fall_cf(tmp_path)
    assert (echt / "cf.json").exists(), "Fall 8 hat einen echten Ort durchsucht und gelöscht"
    assert erg["cf_vor_dem_lauf"] == {"blocked": True, "geloescht": True}


_GUTER_AUFRAEUMEN = {
    "waechter_start_wirft": {"baum_danach": {}, "laeuft": False, "proc": None, "neue_waechter": 0},
    "wurzel_tot": {"enkel": 1, "enkel_lebten_vorher": 1, "uebrig": [], "enkel_danach": []},
    "stoppe_ohne_waechter": {"baum_danach": {}, "laeuft": False, "proc": None, "uebrig": []},
    "toolhelp_wirft": {"warf": None, "baum_danach": {}}, "taskkill_timeout": {"warf": None, "uebrig": [], "baum_danach": {}},
    "blinder_waechter": {"alarme": 1, "problem": "Wächter blind", "folge": 3, "baum_danach": {}, "eingefroren": True},
    "cf_vor_dem_lauf": {"blocked": True, "geloescht": True},
    "cf_vor_start": {"blocked": True, "geloescht": True, "proc": None, "laeuft": False},
    "stoppe_abbruch": {"abgebrochen": True, "proc_gesetzt": True, "laeuft": True}}


def test_umgebung_startet_wrangler_nicht_bei_fehlwerten(tmp_path_factory, tmp_path):  # (a)
    pruefe_aufraeumen(_GUTER_AUFRAEUMEN)
    kaputt = {**_GUTER_AUFRAEUMEN, "toolhelp_wirft": {"warf": None, "baum_danach": {1: "x.exe"}}}
    with pytest.raises(AssertionError):
        pruefe_aufraeumen(kaputt)
    geprueft = {"lokal": {"fremd": []}, "fremd": {"alarme": 1, "baum_nach_alarm": {}}, "aufraeumen": kaputt}
    erzeuger = umgebung._get_wrapped_function()
    with mock.patch.object(Wrangler, "starte", side_effect=RuntimeError("wrangler wäre gestartet")), \
            mock.patch.object(MODUL, "TEST_CA_ORDNER", tmp_path):
        with pytest.raises(AssertionError):
            next(erzeuger(geprueft, tmp_path_factory))


def test_fremder_workerd_ergibt_blocked_ohne_ihn_zu_beenden():  # (c)
    fremd = {5: (1, "python.exe"), 4242: (1, "workerd.exe")}
    with mock.patch.object(MODUL, "_taskkill") as tk, mock.patch.object(MODUL, "_startzeit", return_value="2027-03-01T07:00:00"):
        with pytest.raises(pytest.exit.Exception) as ex:
            pruefe_fremde_workerd(fremd)
        pruefe_fremde_workerd({5: (1, "python.exe")})  # kein workerd: kein Abbruch
    assert ex.value.msg.startswith("BLOCKED") and "4242" in ex.value.msg and "2027-03-01T07:00:00" in ex.value.msg, ex.value.msg
    tk.assert_not_called()


# =============================== Test-CA, wrangler, Pi-Programm, Browser ===============================
def erzeuge_test_ca_falls_noetig() -> dict:
    """Legt `.test-ca/ca.json` mit dem Simulator an (er erzeugt die CA beim ersten Lauf). Dazu bekommt er einen
    eigenen kleinen Server auf 127.0.0.1, der nur „200“ sagt; so entsteht die Datei im Format des Simulators."""
    if not CA_DATEI.exists():
        TEST_CA_ORDNER.mkdir(parents=True, exist_ok=True)

        class Stumm(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                antwort = b'{"version":"1.0","response":{}}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(antwort)))
                self.end_headers()
                self.wfile.write(antwort)

            def log_message(self, *a):
                pass
        srv = HTTPServer(("127.0.0.1", 0), Stumm)
        faden = threading.Thread(target=srv.serve_forever, daemon=True)
        faden.start()
        try:
            r = subprocess.run(["node", str(SIMULATOR), "--url", f"http://127.0.0.1:{srv.server_address[1]}/alexa",
                                "--intent", "ZuegeZeigen", "--ca", str(CA_DATEI)], capture_output=True, text=True, timeout=60)
        finally:
            srv.shutdown()
            srv.server_close()
        assert r.returncode == 0 and CA_DATEI.exists(), r.stdout + r.stderr
    ca = json.loads(CA_DATEI.read_text(encoding="utf-8"))
    assert "BEGIN CERTIFICATE" in ca["wurzelPem"] and "BEGIN CERTIFICATE" in ca["kettePem"]
    return ca


def finde_cf_json() -> list:
    """Alle `cf.json` an den Orten, an denen wrangler/Miniflare sie ablegen würde (Entscheidung 4)."""
    orte = [WORKER / "node_modules" / ".mf", WORKER / "node_modules" / ".cache", WORKER / ".wrangler",
            CODE / ".wrangler", PI / ".wrangler"]
    if os.environ.get("MINIFLARE_CACHE_DIR"):
        orte.append(Path(os.environ["MINIFLARE_CACHE_DIR"]))
    return [d for o in orte if o.exists() for d in o.rglob("cf.json")]


def loesche_cf_json_und_melde(extra=()) -> list:
    """Findet cf.json, löscht sie ungeöffnet und gibt die Pfade zurück (der Aufrufer macht daraus BLOCKED)."""
    gefunden = finde_cf_json() + [d for o in extra if Path(o).exists() for d in Path(o).rglob("cf.json")]
    for d in gefunden:
        d.unlink(missing_ok=True)
    return gefunden


def pruefe_vor_dem_lauf(extra=()):
    """Eine cf.json vor dem Lauf ergibt BLOCKED (sie wird dabei ungeöffnet gelöscht, aber nicht still)."""
    vorher = loesche_cf_json_und_melde(extra=extra)
    if vorher:
        blockiert(f"cf.json schon vor dem Lauf vorhanden und gelöscht: {vorher}")


ALLE_WAECHTER: list = []  # jeder Wächter jedes wrangler-Starts, für den Bericht und die Prüfung nach jedem Test
MESSUNG: dict = {"befehle": [], "waechter": [], "demo_sichtbar": {}, "p46": {}, "bruecke": {}}


class Wrangler:
    """`wrangler dev --env test` auf 127.0.0.1 mit Test-CA per `--var`; höchstens ein Prozess gleichzeitig."""
    laeuft = False

    def __init__(self, ordner: Path, ca: dict, port: int, inspector: int):
        self.ordner, self.ca, self.port, self.inspector = ordner, ca, port, inspector
        self.persist = ordner / "wrangler-zustand"
        self.proc, self.waechter, self.nr, self.logpfad, self.letzter = None, None, 0, None, {}

    def starte(self, frist_s: float = 180.0):
        assert not Wrangler.laeuft, "es läuft nie mehr als ein wrangler gleichzeitig"
        # D-78: nach einem Treffer des Wächters oder einer cf.json startet wrangler nie wieder (gilt vor jedem Start)
        for w in ALLE_WAECHTER:
            if w.problem():
                blockiert(f"ein Wächter hatte einen Treffer, wrangler startet nicht mehr: {w.problem()}")
        pruefe_vor_dem_lauf(extra=[self.ordner])
        pruefe_fremde_workerd()
        assert port_frei(self.port) and port_frei(self.inspector)
        Wrangler.laeuft = True
        self.nr += 1
        self.logpfad = self.ordner / f"wrangler-{self.nr}.log"
        env = {**os.environ, **WRANGLER_UMGEBUNG, "NO_UPDATE_NOTIFIER": "1"}
        assert all(env[k] == v for k, v in WRANGLER_UMGEBUNG.items())  # D-78: nie ohne die drei Variablen
        args = ["node", str(WRANGLER_JS), "dev", "--env", "test", "--ip", "127.0.0.1", "--port", str(self.port),
                "--inspector-port", str(self.inspector), "--persist-to", str(self.persist),
                "--var", f"TEST_WURZEL_PEM:{self.ca['wurzelPem']}", "--var", f"TEST_KETTE_PEM:{self.ca['kettePem']}",
                "--var", f"SKILL_ID:{SKILL_ID}", "--var", f"PI_SCHLUESSEL:{PI_SCHLUESSEL}"]
        assert "--env" in args and args[args.index("--env") + 1] == "test"
        log = open(self.logpfad, "wb")
        try:
            self.proc = subprocess.Popen(args, cwd=WORKER, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                         stderr=subprocess.STDOUT)
        finally:
            log.close()
        self.bewache()
        self.warte_bereit(frist_s)

    def warte_bereit(self, frist_s: float):
        """Wartet, bis der Worker antwortet. Ein Treffer des Wächters geht vor allem anderen (auch vor einem toten Prozess,
        den der Alarm selbst verursacht hat) und ergibt immer BLOCKED mit Adresse, Port und Zeit."""
        ende = time.monotonic() + frist_s
        while time.monotonic() < ende:
            if self.waechter.problem():
                blockiert(self.waechter.problem())
            if self.proc.poll() is not None:
                raise RuntimeError(f"wrangler beendet sich (Exit {self.proc.returncode}): {self.log_ende()}")
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=2)
                return  # eine 2xx-Antwort heißt: bereit
            except urllib.error.HTTPError:
                return  # 404 vom Worker = er antwortet
            except OSError:
                time.sleep(0.5)
        raise RuntimeError(f"wrangler wurde nicht bereit: {self.log_ende()}")

    def bewache(self):
        """Startet den Wächter für `self.proc`. Scheitert das, wird der Baum sofort beendet: kein unbewachter wrangler."""
        try:
            self.waechter = Waechter(self.proc.pid, bei_alarm=self._alarm).starte()
        except BaseException:
            rest = beende_baum(self.proc.pid)
            self.proc, self.waechter = None, None
            Wrangler.laeuft = False
            if rest:
                blockiert(f"Wächter nicht gestartet und der wrangler-Baum lebt noch: {rest}")
            raise
        ALLE_WAECHTER.append(self.waechter)

    def log_ende(self, n=1500) -> str:
        try:
            return self.logpfad.read_text(encoding="utf-8", errors="replace")[-n:]
        except OSError:
            return ""

    def log_text(self) -> str:
        try:
            return self.logpfad.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def _alarm(self, w):
        beende_baum(self.proc.pid, w.baum)  # sofort, aus dem Wächter-Faden

    def stoppe(self) -> dict:
        """Beendet den ganzen Baum und prüft: Ports frei, nichts aus diesem Lauf übrig, keine cf.json.
        Verträgt einen fehlenden Wächter und setzt `laeuft` immer zurück. Ein zweiter Aufruf liefert den letzten Bericht."""
        if self.proc is None:
            return self.letzter
        w = self.waechter
        # Bricht etwas ab (auch KeyboardInterrupt), bleiben `proc` und `laeuft` gesetzt: der Baum kann noch leben, der nächste
        # `stoppe`-Aufruf (Teardown) beendet ihn, und `_schlussbericht` meldet sonst BLOCKED.
        if w:
            w.stoppe()
        uebrig = beende_baum(self.proc.pid, w.baum if w else {})
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            pass
        self.proc = None
        Wrangler.laeuft = False
        self.letzter = {"nr": self.nr, "pruefungen": w.pruefungen if w else 0, "gegenstellen": sorted(w.gegenstellen) if w else [],
                        "fremd": w.fremd if w else [], "baum": sorted(set(w.baum.values())) if w else [], "unlesbar": sorted(w.unlesbar) if w else [], "uebrig": uebrig,
                        "port_frei": port_frei(self.port), "inspector_frei": port_frei(self.inspector),
                        "cf_json": [str(p) for p in loesche_cf_json_und_melde(extra=[self.ordner])]}
        MESSUNG["waechter"].append(self.letzter)
        return self.letzter


class SteuerUhr:
    """Die Uhr des Pi-Programms im Test: steht still, bis der Test sie stellt (Szenario 5)."""

    def __init__(self, start):
        self.t = start

    def __call__(self):
        return self.t

    def setze(self, t):
        self.t = t


class Schleife:
    """Eine Ereignisschleife im eigenen Faden: Playwright (sync) und die Aufrufe des Tests bleiben im Hauptfaden."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.faden = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.faden.start()

    def lauf(self, coro, frist=60):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(frist)

    def schliesse(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.faden.join(10)
        self.loop.close()


MEHRDEUTIG = "syn_mehrdeutig"


def mehrdeutige_suche(original):
    """Ersetzt `transitous.suche_ort` im eigenen DemoQuellen-Objekt: für ein Wort vier Orte, sonst die Demo-Antwort."""
    async def suche(sitzung, text, repo_url):
        if text == MEHRDEUTIG:
            return [Ort(f"Musterhausen {n}", 50.0 + i / 10, 10.0 + i / 10, f"syn_stop_m{i}")
                    for i, n in enumerate(("Markt", "Nord", "Ost", "West"), 1)]
        return await original(sitzung, text, repo_url)
    return suche


class Umgebung:
    """Alles, was die Szenarien brauchen: Worker, Pi-Programm, Browser, Alexa-Aufruf."""

    def __init__(self):
        self.wrangler = self.lauf = self.schleife = self.page = self.pw = self.browser = None
        self.uhr, self.attrappe, self.quellen, self.ordner = None, None, None, None
        self.seiten_hosts: set = set()
        self.js_fehler: list = []

    @property
    def kern(self):
        return self.lauf.kern

    @property
    def basis(self):
        return f"http://127.0.0.1:{self.lauf.port}"

    def alexa(self, intent=None, *slots, typ=None, szenario="", kalt=False) -> dict:
        """Schickt einen signierten Befehl wie Alexa (Simulator). Liefert http, antwort, ende, server_ms, wand_ms."""
        args = ["node", str(SIMULATOR), "--url", f"http://127.0.0.1:{self.wrangler.port}/alexa", "--ca", str(CA_DATEI),
                "--skill", SKILL_ID]
        if intent:
            args += ["--intent", intent]
        if typ:
            args += ["--typ", typ]
        for s in slots:
            args += ["--slot", s]
        t0 = time.perf_counter()
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=90)
        wand = round((time.perf_counter() - t0) * 1000)
        zeilen = {z.split(":", 1)[0]: z.split(":", 1)[1].strip() for z in r.stdout.splitlines() if ":" in z}
        erg = {"http": int(r.stdout.split()[1]) if r.stdout.startswith("HTTP") else None,
               "antwort": zeilen.get("Antwort", ""), "ende": zeilen.get("shouldEndSession"),
               "server_ms": int(zeilen.get("Dauer", "0").split()[0] or 0), "wand_ms": wand, "exit": r.returncode,
               "stderr": r.stderr[-300:]}
        MESSUNG["befehle"].append({"szenario": szenario, "intent": intent or typ, "kalt": kalt, "server_ms": erg["server_ms"],
                                   "wand_ms": wand, "http": erg["http"]})
        return erg

    def zustand(self) -> dict:
        with urllib.request.urlopen(f"{self.basis}/api/zustand", timeout=5) as a:
            return json.loads(a.read())

    def warte_ansicht(self, name: str, frist_ms: int = 2000) -> int:
        """Wartet, bis die Seite `name` zeigt; liefert die Wartezeit in ms (TimeoutError, wenn nicht binnen `frist_ms`)."""
        t0 = time.perf_counter()
        self.page.wait_for_selector(f'body[data-ansicht="{name}"]', state="attached", timeout=frist_ms)
        return round((time.perf_counter() - t0) * 1000)

    def demo_sichtbar(self, ansicht: str) -> dict:
        """Entscheidung 12: Ist „Demo“ (Fußzeile rechts unten) sichtbar und nicht abgeschnitten?"""
        el = self.page.locator("#fuss .hinweis").first
        text = el.inner_text()
        box = el.bounding_box()
        voll = el.evaluate("e => e.scrollWidth <= e.clientWidth + 1 && e.scrollHeight <= e.clientHeight + 1")
        im_bild = bool(box) and box["x"] >= 0 and box["y"] >= 0 and box["x"] + box["width"] <= 1920 and box["y"] + box["height"] <= 1200
        erg = {"sichtbar": el.is_visible(), "enthaelt_demo": "Demo" in text, "nicht_abgeschnitten": voll, "im_bild": im_bild,
               "rechts_unten": bool(box) and box["x"] + box["width"] / 2 > 960 and box["y"] > 600, "text": text}
        MESSUNG["demo_sichtbar"][ansicht] = erg
        # alle vier Werte gelten, nicht nur der Text; scheitert das, ist es ein Befund für den Bericht (`web/` bleibt unverändert)
        assert all(erg[k] for k in ("sichtbar", "enthaelt_demo", "nicht_abgeschnitten", "im_bild")), (ansicht, erg)
        return erg


def baue_pi(umg: Umgebung, ordner: Path, worker_port: int):
    """Pi-Programm im selben Prozess (Entscheidung 11): Datenordner mit Demo-Daten, Brücke zum lokalen Worker."""
    daten = ordner / "pi-daten"
    daten.mkdir()
    demo.bereite_datenordner(daten, START)
    e = ein.lade(daten / "einstellungen.json")
    e["worker_url"], e["feste_fahrten"] = f"ws://127.0.0.1:{worker_port}/pi", []  # keine tägliche Demo-Warnung dazwischen
    ein.speichere(daten / "einstellungen.json", e)
    g = ein.lade_geheimnisse(daten / "geheimnisse.json")
    g["pi_schluessel"] = PI_SCHLUESSEL
    ein.speichere_geheimnisse(daten / "geheimnisse.json", g)
    umg.uhr = SteuerUhr(START)
    umg.quellen = demo.DemoQuellen(umg.uhr)
    umg.quellen.transitous.suche_ort = mehrdeutige_suche(umg.quellen.transitous.suche_ort)
    umg.attrappe = ausgaenge.Attrappe()
    umg.ordner = daten
    umg.lauf = umg.schleife.lauf(haupt.starte(
        daten, quellen=umg.quellen, ausgaenge=umg.attrappe, uhr=umg.uhr, uhr_gestellt=True, kern_klasse=demo.DemoKern,
        host="127.0.0.1", port=0, takt_s=0.5))


@pytest.fixture(scope="module")
def umgebung(waechter_geprueft, tmp_path_factory):
    """Startet in dieser Reihenfolge: Test-CA, wrangler (mit Wächter), Pi-Programm, Browser. Räumt in jedem Fall alles auf."""
    assert waechter_geprueft["lokal"]["fremd"] == [] and waechter_geprueft["fremd"]["alarme"] >= 1  # Wächter vorher geprüft
    assert waechter_geprueft["fremd"]["baum_nach_alarm"] == {} and waechter_geprueft["aufraeumen"]  # ebenso das Aufräumen
    pruefe_aufraeumen(waechter_geprueft["aufraeumen"])  # Fehlwerte halten wrangler auf, nicht nur werfende Fälle
    umg = Umgebung()
    ordner = tmp_path_factory.mktemp("e2e")
    vorher = loesche_cf_json_und_melde()
    if vorher:
        blockiert(f"cf.json schon vor dem Lauf vorhanden und gelöscht: {vorher}")
    ca = erzeuge_test_ca_falls_noetig()
    umg.wrangler = Wrangler(ordner, ca, freier_port(), freier_port())
    umg.schleife = Schleife()
    try:
        umg.wrangler.starte()
        baue_pi(umg, ordner, umg.wrangler.port)
        from playwright.sync_api import sync_playwright
        umg.pw = sync_playwright().start()
        umg.browser = umg.pw.chromium.launch()
        umg.page = umg.browser.new_context(viewport={"width": 1920, "height": 1200}).new_page()
        umg.page.on("pageerror", lambda e: umg.js_fehler.append(str(e)))
        umg.page.on("console", lambda m: m.type == "error" and umg.js_fehler.append(m.text))
        umg.page.on("request", lambda r: umg.seiten_hosts.add(r.url.split("/")[2] if "://" in r.url else r.url[:20]))
        umg.page.goto(umg.basis + "/anzeige")
        umg.warte_ansicht("DASHBOARD", 10000)
        yield umg
    finally:
        probleme, bericht = [], {}
        try:
            try:
                bericht = umg.wrangler.stoppe()  # zuerst wrangler: nichts hängt davon ab, und ein Abbruch darf ihn nicht übrig lassen
            except Exception as x:
                probleme.append(f"wrangler beenden warf {type(x).__name__}: {x}")
        finally:  # auch bei KeyboardInterrupt in `stoppe` laufen Browser und Programm noch zu Ende
            try:
                for schritt in (lambda: umg.browser and umg.browser.close(), lambda: umg.pw and umg.pw.stop(),
                                lambda: umg.lauf and umg.schleife.lauf(umg.lauf.beende(), 30), lambda: umg.schleife.schliesse()):
                    try:
                        schritt()
                    except Exception as x:  # aufräumen so weit wie möglich
                        print(f"Aufräumen: {type(x).__name__}: {x}")
            finally:
                _schlussbericht(umg, bericht, probleme)


def _schlussbericht(umg, bericht: dict, probleme: list):
    """Letztes Aufräumen: Treffer, Reste, belegte Ports oder cf.json ergeben BLOCKED, nicht nur einen Eintrag in messung.json."""
    cf = [str(p) for p in loesche_cf_json_und_melde(extra=[umg.wrangler.ordner])]
    MESSUNG["cf_json_gefunden"] = cf
    for w in ALLE_WAECHTER:
        if w.problem():
            probleme.append(w.problem())  # Treffer (Adresse, Port, Zeit) oder blinder Wächter, auch beim ersten Start
    if bericht.get("fremd") and not any(w.fremd for w in ALLE_WAECHTER):
        probleme.append(f"fremde Gegenstelle im Stopp-Bericht: {bericht['fremd'][0]}")
    if bericht.get("uebrig"):
        probleme.append(f"Prozesse übrig: {bericht['uebrig']}")
    if bericht and not (bericht["port_frei"] and bericht["inspector_frei"]):
        probleme.append("Port von wrangler noch belegt")
    if Wrangler.laeuft or umg.wrangler.proc is not None:
        probleme.append("wrangler gilt noch als laufend")
    if cf or bericht.get("cf_json"):
        probleme.append(f"cf.json gefunden und gelöscht: {cf or bericht['cf_json']}")
    MESSUNG["aufraeumen_probleme"] = probleme
    try:
        TEST_CA_ORDNER.mkdir(parents=True, exist_ok=True)
        (TEST_CA_ORDNER / "messung.json").write_text(json.dumps(MESSUNG, indent=1, default=str), encoding="utf-8")
    except OSError:
        pass
    if probleme:
        blockiere_im_abbau("; ".join(probleme))


@pytest.fixture(autouse=True)
def netz_waechter_meldet_nichts():
    """Nach jedem Test: hat ein Wächter eine fremde Gegenstelle gesehen oder ist er blind, bricht der ganze Lauf ab (BLOCKED, D-78)."""
    yield
    for w in ALLE_WAECHTER:
        if w.problem():
            blockiere_im_abbau(w.problem())
            return
        assert w.fehler is None, f"Wächter-Fehler: {w.fehler}"


# =============================== Szenarien 1 bis 7 ===============================
def test_szenario_1_zuege_zeigen_zeigt_abfahrten_binnen_2_s(umgebung):
    u = umgebung
    assert u.zustand()["ansicht"] == "DASHBOARD"
    a = u.alexa("ZuegeZeigen", szenario=1, kalt=True)  # allererster Befehl dieses wrangler-Laufs
    assert a["http"] == 200 and a["antwort"], a
    MESSUNG["bruecke"]["sprache_1"] = a["antwort"]
    wartezeit = u.warte_ansicht("ABFAHRTEN", 2000)
    MESSUNG["bruecke"]["ansicht_nach_befehl_ms_1"] = wartezeit
    u.demo_sichtbar("ABFAHRTEN")


def test_szenario_2_ausblenden_zeigt_dashboard(umgebung):
    u = umgebung
    a = u.alexa("Ausblenden", szenario=2)
    assert a["http"] == 200 and a["antwort"], a
    MESSUNG["bruecke"]["ansicht_nach_befehl_ms_2"] = u.warte_ansicht("DASHBOARD", 2000)
    u.demo_sichtbar("DASHBOARD")


def test_szenario_3_route_frage_nennt_geh_um_und_zeigt_plan_a_und_b(umgebung):
    u = umgebung
    a = u.alexa("RouteFrage", "ziel=syn_ziel", "zeit=09:30", szenario=3)
    assert a["http"] == 200 and "Geh um" in a["antwort"], a
    MESSUNG["bruecke"]["sprache_3"] = a["antwort"]
    u.warte_ansicht("ROUTE", 2000)
    assert u.page.locator(".plan-a").is_visible() and u.page.locator(".plan-b").is_visible()
    z = u.zustand()
    assert z["route"]["plan_a"] and z["route"]["plan_b"]


def test_szenario_4_mehrdeutiges_ziel_zeigt_auswahl_und_startet_nichts(umgebung):
    u = umgebung
    a = u.alexa("RouteFrage", f"ziel={MEHRDEUTIG}", "zeit=09:30", szenario=4)
    assert a["http"] == 200 and "mehrere Orte" in a["antwort"], a
    u.warte_ansicht("AUSWAHL", 2000)
    optionen = u.page.locator(".option")
    assert 1 <= optionen.count() <= 3, optionen.count()
    assert u.kern.fahrten == [], "nichts darf gestartet sein, solange das Ziel nicht bestätigt ist"
    assert "Nummer" in a["antwort"] and a["antwort"].count(":") <= 3 + 1
    b = u.alexa("Auswahl", "nummer=2", szenario=4)
    assert b["http"] == 200 and "Geh um" in b["antwort"], b
    u.warte_ansicht("ROUTE", 2000)
    assert "Musterhausen Nord" in u.page.locator("h1.titel").inner_text()  # Option 2 der Liste
    assert u.kern.fahrten == []  # gestartet wird erst mit RouteStarten


def test_szenario_5_route_starten_und_warnung_ueber_alle_kanaele(umgebung):
    u = umgebung
    a = u.alexa("RouteStarten", szenario=5)
    assert a["http"] == 200 and "warne dich" in a["antwort"], a
    assert len(u.kern.fahrten) == 1
    a0 = u.kern.fahrten[0].verbindung.abschnitte[0]
    ab = a0.ab_ist or a0.ab_soll
    # Warnzeit laut Plan: Abfahrt minus `warnvorlauf_min`, gerechnet über UTC (Regel 17)
    warnzeit = (ab.astimezone(UTC) - timedelta(minutes=u.kern.einstellungen["warnvorlauf_min"])).astimezone(BERLIN)
    u.uhr.setze((warnzeit.astimezone(UTC) - timedelta(minutes=1)).astimezone(BERLIN))  # Regel 17: über UTC
    time.sleep(2.5)  # mehrere Takte (0,5 s): eine Minute vor der Warnzeit darf noch keine WARNUNG kommen
    assert u.zustand()["ansicht"] != "WARNUNG", "Warnung kam schon eine Minute vor der Warnzeit"
    u.uhr.setze(warnzeit)
    ende = time.monotonic() + 20
    while time.monotonic() < ende and u.zustand()["ansicht"] != "WARNUNG":
        time.sleep(0.25)
    u.warte_ansicht("WARNUNG", 4000)
    prot = u.attrappe.protokoll
    assert any(p[0] == "handy" and p[1] == "Zeit zum Losgehen" for p in prot), prot
    text = next(p[2] for p in prot if p[0] == "handy" and p[1] == "Zeit zum Losgehen")
    assert ("voice_monkey", "demo-lampen") in prot and ("voice_monkey", "demo-ansage", text) in prot, prot  # D-136
    u.demo_sichtbar("WARNUNG")
    MESSUNG["bruecke"]["attrappe_protokoll_5"] = [p[:2] for p in prot]


def test_szenario_6_bruecke_beenden_und_neu_verbinden(umgebung, monkeypatch):
    u = umgebung
    u.kern.beende_route(u.uhr())  # Aufräumen der Anzeige nach Szenario 5 (Warnung, Route)
    u.kern.ausblenden(u.uhr())
    # a) Brücke beenden (Adresse leeren; der Takt bricht die Aufgabe ab)
    u.schleife.lauf(u.kern.speichere_einstellungen({"worker_url": ""}))
    versuche = []
    for _ in range(10):
        a = u.alexa("ZuegeZeigen", szenario="6a")
        versuche.append(a["antwort"])
        if a["antwort"] == NICHT_ERREICHBAR:
            break
        time.sleep(0.5)
    assert versuche[-1] == NICHT_ERREICHBAR, versuche
    assert a["http"] == 200
    MESSUNG["bruecke"]["6a_versuche"] = len(versuche)
    assert u.kern.bruecke_verbunden is False
    # b) neu verbinden (Adresse zurück): der erste Versuch läuft sofort, ohne Wartezeit
    u.schleife.lauf(u.kern.speichere_einstellungen({"worker_url": f"ws://127.0.0.1:{u.wrangler.port}/pi"}))
    ende = time.monotonic() + 20
    while time.monotonic() < ende and not u.kern.bruecke_verbunden:
        time.sleep(0.25)
    assert u.kern.bruecke_verbunden
    b = u.alexa("ZuegeZeigen", szenario="6b")
    assert b["http"] == 200 and b["antwort"] and b["antwort"] != NICHT_ERREICHBAR, b
    MESSUNG["bruecke"]["6b_wartezeit_durchlaufen"] = False
    u.alexa("Ausblenden", szenario="6b")
    # c) Worker neu starten (leerer Ketten-Merker, Speicher bleibt): die Brücke wartet nach Plan und verbindet sich wieder
    aufrufe = []
    echt = bruecke.wartezeit
    monkeypatch.setattr(bruecke, "wartezeit", lambda versuch, hoechstens=60.0: aufrufe.append(versuch) or echt(versuch, hoechstens))
    stopp = MESSUNG["bruecke"]["6c_stopp"] = u.wrangler.stoppe()
    # Stopp-Bericht von Lauf 1: nichts übrig, Ports frei, keine fremde Gegenstelle; eine cf.json bricht den Lauf ab
    if stopp["cf_json"]:
        blockiert(f"cf.json nach Lauf 1 gefunden und gelöscht: {stopp['cf_json']}")
    assert stopp["uebrig"] == [] and stopp["port_frei"] and stopp["inspector_frei"] and stopp["fremd"] == [], stopp
    ende = time.monotonic() + 15
    while time.monotonic() < ende and u.kern.bruecke_verbunden:
        time.sleep(0.25)
    assert not u.kern.bruecke_verbunden
    time.sleep(3)  # mindestens ein erfolgloser Versuch mit echter Wartezeit
    t0 = time.monotonic()
    u.wrangler.starte()
    bereit = time.monotonic() - t0
    ende = time.monotonic() + 150
    while time.monotonic() < ende and not u.kern.bruecke_verbunden:
        time.sleep(0.25)
    assert u.kern.bruecke_verbunden, "die Brücke hat sich nicht wieder verbunden"
    MESSUNG["bruecke"].update({"6c_wrangler_bereit_s": round(bereit, 1), "6c_bis_verbunden_s": round(time.monotonic() - t0, 1),
                               "6c_wartezeit_aufrufe": list(aufrufe), "6c_wartezeit_durchlaufen": bool(aufrufe)})
    assert aufrufe, "bruecke.wartezeit wurde nicht durchlaufen"
    kalt = u.alexa("ZuegeZeigen", szenario="6c", kalt=True)  # erster Befehl nach dem Neustart: leerer Ketten-Merker
    assert kalt["http"] == 200 and kalt["antwort"] and kalt["antwort"] != NICHT_ERREICHBAR, kalt
    u.alexa("Ausblenden", szenario="6c")


def test_szenario_7_falsche_signatur_ergibt_400_und_die_anzeige_bleibt(umgebung):
    u = umgebung
    u.alexa("Ausblenden", szenario=7)
    u.warte_ansicht("DASHBOARD", 2000)
    vorher = u.zustand()
    falsch_vorher = u.wrangler.log_text().count(MARKE_SIGNATUR)
    zeit = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    app = {"applicationId": SKILL_ID}
    nutzer = {"userId": "amzn1.ask.account.syn-fremd"}
    body = json.dumps({"version": "1.0", "session": {"new": True, "sessionId": "amzn1.echo-api.session.syn-x",
                                                      "application": app, "user": nutzer},
                       "context": {"System": {"application": app, "user": nutzer, "device": {"deviceId": "syn-x"}}},
                       "request": {"type": "IntentRequest", "requestId": "amzn1.echo-api.request.syn-falsch", "timestamp": zeit,
                                   "locale": "de-DE", "intent": {"name": "ZuegeZeigen", "confirmationStatus": "NONE", "slots": {}}}})
    anfrage = urllib.request.Request(
        f"http://127.0.0.1:{u.wrangler.port}/alexa", data=body.encode(), method="POST",
        headers={"Content-Type": "application/json; charset=utf-8",
                 "SignatureCertChainUrl": "https://s3.amazonaws.com/echo.api/echo-api-cert.pem",
                 "Signature-256": base64.b64encode(bytes(256)).decode()})
    with pytest.raises(urllib.error.HTTPError) as fehler:
        urllib.request.urlopen(anfrage, timeout=30)
    assert fehler.value.code == 400
    assert fehler.value.read().decode() == "Ungültige Anfrage"  # kein Grund in der Antwort
    time.sleep(2.5)  # mehr als zwei Abfragen der Anzeige und ein Takt
    nachher = u.zustand()
    assert nachher == vorher and nachher["ansicht"] == "DASHBOARD"
    assert u.kern.abfahrten_offen is False
    # Grund der Ablehnung: die Signatur (laut Worker-Log), nicht Zeit, Skill-ID oder Kette
    ende = time.monotonic() + 15
    while time.monotonic() < ende and u.wrangler.log_text().count(MARKE_SIGNATUR) <= falsch_vorher:
        time.sleep(0.5)
    assert u.wrangler.log_text().count(MARKE_SIGNATUR) == falsch_vorher + 1, u.wrangler.log_ende()


# =============================== Messung, P46, Aufräumen ===============================
def test_messung_warm_je_befehl_und_nachweise(umgebung):
    u = umgebung
    for i in range(5):
        for intent in ("ZuegeZeigen", "Ausblenden"):
            a = u.alexa(intent, szenario="warm")
            assert a["http"] == 200 and a["antwort"], a
    assert u.js_fehler == [], u.js_fehler
    assert u.seiten_hosts == {f"127.0.0.1:{u.lauf.port}"}, u.seiten_hosts  # der Browser sprach nur mit dem Pi-Programm
    # P46 (b): Prüfergebnis der Kette liegt im SQLite-Speicher des Durable Object (nach dem Stopp lesbar)
    bericht = u.wrangler.stoppe()
    if bericht["cf_json"]:
        blockiert(f"cf.json gefunden und gelöscht: {bericht['cf_json']}")
    assert bericht["uebrig"] == [] and bericht["port_frei"] and bericht["inspector_frei"], bericht
    schluessel, kopie_ordner = [], u.wrangler.ordner / "kv-kopie"
    kopie_ordner.mkdir(exist_ok=True)
    for nr, db in enumerate(u.wrangler.persist.rglob("*.sqlite")):
        kopie = kopie_ordner / f"k{nr}.db"
        kopie.write_bytes(db.read_bytes())
        wal = db.with_name(db.name + "-wal")  # nach dem Beenden mit /F noch nicht im Hauptteil: mitkopieren
        if wal.exists():
            kopie.with_name(kopie.name + "-wal").write_bytes(wal.read_bytes())
        try:
            con = sqlite3.connect(kopie)
            try:
                if "_cf_KV" in [r[0] for r in con.execute("select name from sqlite_master where type='table'")]:
                    schluessel += [(r[0], len(r[1]), b"spki" in r[1]) for r in con.execute("select key, value from _cf_KV")]
            finally:
                con.close()
        except sqlite3.Error as x:
            MESSUNG["p46"]["sqlite_fehler"] = str(x)
    MESSUNG["p46"]["kv_schluessel"] = schluessel
    logs = "".join(p.read_text(encoding="utf-8", errors="replace") for p in sorted(u.wrangler.ordner.glob("wrangler-*.log")))
    MESSUNG["p46"]["log_ergebnisse"] = {e: logs.count(f'"ergebnis":"{e}"') for e in ("ok", "kein_pi", "zeit", "fehler")}
    MESSUNG["p46"]["log_ablehnungen"] = logs.count('"intent":"-"')
    # P46 (b), Ruling A3.2-R1: Herkunft der geprüften Kette je Alexa-Befehl laut Worker-Log, je wrangler-Start
    decoder, ketten = json.JSONDecoder(), []
    for pfad in sorted(u.wrangler.ordner.glob("wrangler-*.log")):
        werte = []
        for zeile in pfad.read_text(encoding="utf-8", errors="replace").splitlines():
            if '{"intent"' in zeile:
                try:
                    eintrag, _ = decoder.raw_decode(zeile[zeile.index('{"intent"'):])
                except ValueError:
                    continue
                if "kette" in eintrag:
                    werte.append(eintrag["kette"])
        ketten.append(werte)
    MESSUNG["p46"]["kette_je_start"] = ketten
    assert any(k == "ketten" and spki for k, _, spki in schluessel), (schluessel, MESSUNG["p46"])
    gefunden = loesche_cf_json_und_melde(extra=[u.wrangler.ordner])
    if gefunden:
        blockiert(f"cf.json gefunden und gelöscht: {gefunden}")
    warm = [b["wand_ms"] for b in MESSUNG["befehle"] if b["szenario"] == "warm"]
    MESSUNG["warm_wand_ms_median"] = statistics.median(warm)
    # erster Befehl nach dem ersten Start: voll; danach isolate; erster Befehl nach dem Neustart (6c): ablage, danach isolate
    assert len(ketten) == 2 and all(len(k) >= 2 for k in ketten), ketten
    assert ketten[0][0] == "voll" and set(ketten[0][1:]) == {"isolate"}, ketten
    assert ketten[1][0] == "ablage" and set(ketten[1][1:]) == {"isolate"}, ketten
