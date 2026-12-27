"""PPP-Gegenstelle für den Emulator: verbindet dessen zweite serielle Leitung mit Testservern auf diesem Rechner.

Nur 127.0.0.1 ist erreichbar: die Adresse 10.64.64.64 (gleicher Port) und Namen aus `ziele`. DNS und Uhrzeit (NTP)
beantwortet die Brücke selbst. `horche(lokal, port)` öffnet den umgekehrten Weg: 127.0.0.1:lokal führt zum Anschluss
`port` des Chips, der als Gegenstelle 10.64.64.64 sieht. `sperre = True` legt die Leitung still, wie ein ausgefallenes WLAN.
"""
import asyncio
import struct
import time

PC, CHIP = bytes([10, 64, 64, 64]), bytes([10, 64, 64, 2])
LCP, IPCP, IP = 0xC021, 0x8021, 0x0021
FIN, SYN, RST, PSH, ACK = 1, 2, 4, 8, 16

FCS = []
for _b in range(256):
    for _ in range(8):
        _b = (_b >> 1) ^ 0x8408 if _b & 1 else _b >> 1
    FCS.append(_b)


def fcs(daten):
    f = 0xFFFF
    for x in daten:
        f = (f >> 8) ^ FCS[(f ^ x) & 255]
    return f ^ 0xFFFF


def summe(daten):
    if len(daten) & 1:
        daten += b"\0"
    s = sum(struct.unpack(f">{len(daten) // 2}H", daten))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


class Fluss:
    """Eine TCP-Verbindung mit dem Chip."""

    def __init__(self, ip, sp, dp, ack, fenster):
        self.ip, self.sp, self.dp, self.ack, self.fenster = ip, sp, dp, ack, fenster
        self.seq, self.bestaetigt, self.unterwegs = 1000, 1001, bytearray()
        self.gesendet, self.w, self.aufgabe, self.neu, self.offen = time.time(), None, None, asyncio.Event(), asyncio.Event()


class Bruecke:
    def __init__(self, port, ziele):
        self.port, self.ziele = port, ziele  # Name -> Port auf 127.0.0.1
        self.namen, self.fluesse, self.log = {}, {}, []
        self.gefragt = self.sperre = False
        self.horcher, self.naechster = [], 40000
        self.bytes = self.versatz = 0  # versatz: Sekunden, um die die gemeldete Uhrzeit vorgeht

    async def start(self):
        for _ in range(100):
            try:
                self.r, self.w = await asyncio.open_connection("127.0.0.1", self.port)
                break
            except OSError:
                await asyncio.sleep(0.2)
        self.aufgaben = [asyncio.create_task(self._lesen()), asyncio.create_task(self._wiederholen())]

    def ende(self):
        for a in self.aufgaben:
            a.cancel()
        for h in self.horcher:
            h.close()
        for k in list(self.fluesse):
            self._weg(k)
        self.w.close()

    # --- PPP -----------------------------------------------------------------------------------------
    def _senden(self, protokoll, daten):
        if self.sperre:
            return
        p = b"\xff\x03" + struct.pack(">H", protokoll) + daten
        p += struct.pack("<H", fcs(p))
        aus = bytearray(b"\x7e")
        for x in p:
            if x < 0x20 or x in (0x7D, 0x7E):
                aus += bytes([0x7D, x ^ 0x20])
            else:
                aus.append(x)
        self.bytes += len(aus)
        self.w.write(bytes(aus) + b"\x7e")

    async def _lesen(self):
        rahmen, maskiert = bytearray(), False
        while daten := await self.r.read(65536):
            for x in daten:
                if x == 0x7E:
                    if len(rahmen) > 4 and fcs(rahmen[:-2]) == struct.unpack("<H", rahmen[-2:])[0]:
                        try:
                            self._rahmen(bytes(rahmen[:-2]))
                        except Exception as e:
                            self.log.append(f"Rahmen: {type(e).__name__} {e}")
                    rahmen.clear()
                    maskiert = False
                elif x == 0x7D:
                    maskiert = True
                else:
                    rahmen.append(x ^ 0x20 if maskiert else x)
                    maskiert = False

    def _steuern(self, protokoll, code, i, daten=b""):
        self._senden(protokoll, struct.pack(">BBH", code, i, 4 + len(daten)) + daten)

    def _rahmen(self, p):
        if p[:2] == b"\xff\x03":
            p = p[2:]
        protokoll, d = (p[0], p[1:]) if p[0] & 1 else (struct.unpack(">H", p[:2])[0], p[2:])
        if protokoll == IP:
            if not self.sperre:
                self._ip(d)
            return
        if protokoll not in (LCP, IPCP):
            self._steuern(LCP, 8, 1, struct.pack(">H", protokoll) + d[:100])
            return
        code, i, laenge = struct.unpack(">BBH", d[:4])
        d = d[4:laenge]
        if code == 9:  # Echo
            self._steuern(protokoll, 10, i, d)
        elif code == 5:  # Ende
            self._steuern(protokoll, 6, i)
        elif code == 1 and protokoll == LCP:
            self._steuern(protokoll, 2, i, d)
            self.gefragt = False
            self._steuern(protokoll, 1, 1)
        elif code == 1:
            falsch = fremd = b""
            wuensche = d
            while wuensche:
                art, n = wuensche[0], wuensche[1]
                wert = wuensche[2:n]
                if art == 3 and wert != CHIP:
                    falsch += bytes([3, 6]) + CHIP
                elif art in (129, 131) and wert != PC:  # Namensserver
                    falsch += bytes([art, 6]) + PC
                elif art not in (3, 129, 131):
                    fremd += wuensche[:n]
                wuensche = wuensche[n:]
            self._steuern(protokoll, 4 if fremd else 3 if falsch else 2, i, fremd or falsch or d)
            if not self.gefragt:  # nur einmal, sonst beginnt die Aushandlung neu
                self.gefragt = True
                self._steuern(protokoll, 1, 1, bytes([3, 6]) + PC)

    # --- IP, DNS, NTP --------------------------------------------------------------------------------
    def _ip_raus(self, art, von, daten):
        k = struct.pack(">BBHHHBBH", 0x45, 0, 20 + len(daten), 0, 0, 64, art, 0) + von + CHIP
        self._senden(IP, k[:10] + struct.pack(">H", summe(k)) + k[12:] + daten)

    def _udp(self, von, sp, dp, daten):
        u = struct.pack(">HHHH", sp, dp, 8 + len(daten), 0) + daten
        s = summe(von + CHIP + struct.pack(">BBH", 0, 17, len(u)) + u) or 0xFFFF
        self._ip_raus(17, von, u[:6] + struct.pack(">H", s) + daten)

    def _ip(self, p):
        kopf, gesamt = (p[0] & 15) * 4, struct.unpack(">H", p[2:4])[0]
        art, nach, d = p[9], p[16:20], p[kopf:gesamt]
        if art == 6:
            self._tcp(nach, d)
        elif art == 17:
            sp, dp = struct.unpack(">HH", d[:4])
            if dp == 53:
                self._dns(sp, d[8:])
            elif dp == 123:
                t = int((time.time() + self.versatz + 2208988800) * 2 ** 32)
                self._udp(nach, 123, sp, bytes([0x24, 1, 0, 0]) + bytes(8) + b"PC\0\0" + bytes(8) + d[48:56]
                          + struct.pack(">QQ", t, t))

    def _dns(self, sp, frage):
        i, teile = 12, []
        while frage[i]:
            teile.append(frage[i + 1:i + 1 + frage[i]].decode())
            i += frage[i] + 1
        name, art, ip = ".".join(teile).lower(), struct.unpack(">H", frage[i + 1:i + 3])[0], None
        self.log.append("DNS " + name)
        if art == 1 and (name in self.ziele or name.endswith("ntp.org")):
            ip = self.namen.setdefault(name, bytes([10, 64, 65, 2 + len(self.namen)]))
        antwort = frage[:2] + (b"\x81\x80" if ip or art != 1 else b"\x81\x83") + b"\0\1" + (b"\0\1" if ip else b"\0\0") \
            + bytes(4) + frage[12:i + 5]
        if ip:
            antwort += b"\xc0\x0c\0\1\0\1" + struct.pack(">IH", 30, 4) + ip
        self._udp(PC, 53, sp, antwort)

    # --- TCP: die Leitung ist geordnet, wiederholt wird nur nach Zeitablauf --------------------------
    def _segment(self, f, flaggen, daten=b"", seq=None, optionen=b""):
        k = struct.pack(">HHIIBBHHH", f.dp, f.sp, (f.seq if seq is None else seq) & 0xFFFFFFFF, f.ack & 0xFFFFFFFF,
                        (5 + len(optionen) // 4) << 4, flaggen, 0xFFFF, 0, 0) + optionen + daten
        s = summe(f.ip + CHIP + struct.pack(">BBH", 0, 6, len(k)) + k)
        self._ip_raus(6, f.ip, k[:16] + struct.pack(">H", s) + k[18:])

    def _tcp(self, ip, d):
        sp, dp, seq, ack, versatz, flaggen, fenster = struct.unpack(">HHIIBBH", d[:16])
        d = d[(versatz >> 4) * 4:]
        key = ip, sp, dp
        f = self.fluesse.get(key)
        if flaggen & RST:
            self._weg(key)
        elif flaggen & SYN:
            if f is not None and flaggen & ACK and not f.offen.is_set():  # der Chip nimmt eine Verbindung vom PC an
                f.ack, f.fenster, f.bestaetigt = seq + 1, fenster, ack
                self._segment(f, ACK)
                f.offen.set()
            elif f is None:
                f = self.fluesse[key] = Fluss(ip, sp, dp, seq + 1, fenster)
                f.aufgabe = asyncio.ensure_future(self._verbinde(key, f))
        elif f is None:
            f = Fluss(ip, sp, dp, seq + len(d), fenster)
            self._segment(f, RST | ACK, seq=ack)
        else:
            f.fenster = fenster
            neu = (ack - f.bestaetigt) & 0xFFFFFFFF
            if flaggen & ACK and 0 < neu < 1 << 31:
                del f.unterwegs[:neu]
                f.bestaetigt, f.gesendet = ack, time.time()
            if d or flaggen & FIN:
                if seq == f.ack & 0xFFFFFFFF and f.w:
                    f.ack += len(d)
                    if d:
                        f.w.write(d)
                    if flaggen & FIN:
                        f.ack += 1
                        f.w.write_eof()
                self._segment(f, ACK)
            f.neu.set()

    async def _verbinde(self, key, f):
        name = next((n for n, ip in self.namen.items() if ip == f.ip), None)
        port = f.dp if f.ip == PC else self.ziele.get(name)
        try:
            if port is None:
                raise OSError
            r, f.w = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            self.log.append(f"abgelehnt {name}:{f.dp}")
            self._segment(f, RST | ACK)
            self.fluesse.pop(key, None)
            return
        self.log.append(f"verbunden {name}:{f.dp}")
        self._segment(f, SYN | ACK, optionen=struct.pack(">BBH", 2, 4, 1400))
        f.seq += 1
        await self._pumpe(key, f, r, name)

    async def horche(self, lokal, port):
        async def kunde(r, w):
            self.naechster += 1
            key = PC, port, self.naechster
            f = self.fluesse[key] = Fluss(PC, port, self.naechster, 0, 5000)
            f.w, f.aufgabe = w, asyncio.current_task()
            self._segment(f, SYN, optionen=struct.pack(">BBH", 2, 4, 1400))
            f.seq += 1
            try:
                await asyncio.wait_for(f.offen.wait(), 30)
                await self._pumpe(key, f, r, "Handy")
                await asyncio.sleep(1)
            except asyncio.TimeoutError:
                self.log.append(f"Chip nimmt nicht an: {port}")
            except asyncio.CancelledError:  # vom Chip abgelehnt oder Ende des Tests
                pass
            finally:
                self._weg(key)
        self.horcher.append(await asyncio.start_server(kunde, "127.0.0.1", lokal))

    async def _pumpe(self, key, f, r, name):
        """Alles, was vom PC kommt, zum Chip."""
        try:
            while d := await r.read(1360):
                while len(f.unterwegs) + len(d) > min(f.fenster, 5000):
                    f.neu.clear()
                    await asyncio.wait_for(f.neu.wait(), 120)
                f.gesendet = time.time()
                f.unterwegs += d
                self._segment(f, PSH | ACK, d)
                f.seq += len(d)
            self._segment(f, FIN | ACK)
            f.seq += 1
        except (OSError, asyncio.TimeoutError) as e:
            self.log.append(f"Abriss {name}: {type(e).__name__}")
            self._segment(f, RST | ACK)
            self._weg(key)

    def _weg(self, key):
        f = self.fluesse.pop(key, None)
        if f:
            if f.aufgabe and f.aufgabe is not asyncio.current_task():
                f.aufgabe.cancel()
            if f.w:
                f.w.close()

    async def _wiederholen(self):
        while True:
            await asyncio.sleep(1)
            for f in list(self.fluesse.values()):
                if f.unterwegs and time.time() - f.gesendet > 3:
                    f.gesendet = time.time()
                    self._segment(f, PSH | ACK, bytes(f.unterwegs[:1360]), seq=f.bestaetigt)
