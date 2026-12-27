"""Übersetzt code/pi/wandanzeige in MicroPython-taugliches Python: python uebersetze.py --ziel build

Arbeitet auf dem Syntaxbaum. Was in MicroPython anders liefe und hier nicht gezielt ersetzt wird, bricht
mit Datei und Zeile ab. Nicht erkennbar ist die Reihenfolge von dicts (dort ungeordnet): darauf darf sich
der Code in code/pi nicht verlassen.
"""
import argparse
import ast
import builtins
import shutil
import sys
from pathlib import Path

HIER = Path(__file__).resolve().parent
QUELLE = HIER.parent / "pi" / "wandanzeige"
ERSATZ = HIER / "ersatz"
GERAET = HIER / "geraet"
MARKE = "# übersetzt von uebersetze.py, nicht ändern\n"

NUR_PI = {"__main__.py", "server.py", "sicherung.py"}
NUR = {"einstellungen_api.py": {"EinmalCode"}}  # der Rest ist die Einstellungsseite
# Funktionen mit anderem Rumpf: LittleFS schreibt ohne tempfile, fsync und Dateirechte
RUEMPFE = {"einstellungen.py": {"_atomar_schreiben": "from geraet.speicher import schreibe\nschreibe(pfad, daten)"}}
# ganze Dateien, die es für das Gerät neu gibt
GANZ = {"quellen/kalender.py": "from geraet.kalender import MAX_BYTES, Termin, ausgelassen, hole_ics, termine, termine_async\n"}
ZUSATZ = {"einstellungen_api.py": "def qr_svg(url):\n    return ''\n"}

# Eingebaute Module der Firmware ESP32_GENERIC_S3-SPIRAM_OCT und ihre Namen (soweit hier brauchbar).
# asyncio, re, hashlib, binascii: an der Firmware gemessen; der Rest aus der pyscript-Laufzeit derselben Version.
FIRMWARE = {modul: set(namen.split()) for modul, namen in {
    "asyncio": "Event Lock Task ThreadSafeFlag TimeoutError CancelledError create_task current_task gather "
               "get_event_loop new_event_loop open_connection run run_until_complete sleep sleep_ms start_server "
               "wait_for wait_for_ms",
    "binascii": "a2b_base64 b2a_base64 crc32 hexlify unhexlify",
    "collections": "OrderedDict deque namedtuple",
    "errno": "EACCES EADDRINUSE EAGAIN EALREADY EBADF ECONNABORTED ECONNREFUSED ECONNRESET EEXIST EHOSTUNREACH "
             "EINPROGRESS EINVAL EIO EISDIR ENOBUFS ENODEV ENOENT ENOMEM ENOTCONN EOPNOTSUPP EPERM ETIMEDOUT errorcode",
    "hashlib": "md5 sha1 sha256",
    "heapq": "heapify heappop heappush",
    "io": "open BytesIO IOBase StringIO",
    "json": "dump dumps load loads",
    "math": "acos acosh asin asinh atan atan2 atanh ceil copysign cos cosh degrees e erf erfc exp expm1 fabs factorial "
            "floor fmod frexp gamma inf isclose isfinite isinf isnan ldexp lgamma log log10 log2 modf nan pi pow "
            "radians sin sinh sqrt tan tanh tau trunc",
    "micropython": "const",
    "os": "chdir getcwd ilistdir listdir mkdir mount remove rename rmdir sep stat statvfs umount unlink urandom "
          "replace",  # ersetzt der Übersetzer
    "random": "choice getrandbits randint random randrange seed uniform",
    "re": "compile match search sub",
    "ssl": "CERT_NONE CERT_REQUIRED PROTOCOL_TLS_CLIENT SSLContext",
    "struct": "calcsize pack pack_into unpack unpack_from",
    "sys": "argv byteorder exit implementation maxsize modules path platform print_exception stderr stdin stdout "
           "version version_info",
    "time": "gmtime localtime mktime sleep sleep_ms sleep_us ticks_add ticks_cpu ticks_diff ticks_ms ticks_us time "
            "time_ns monotonic",  # monotonic ersetzt der Übersetzer
}.items()}
# Bildschirm des Pi über Subprozess: gibt es am ESP32 nicht, dort scheitert es laut
AUSNAHMEN = {("ausgaenge.py", "asyncio.create_subprocess_exec"), ("ausgaenge.py", "asyncio.subprocess"),
             ("ausgaenge.py", ".isspace")}
# eingebaute Namen von CPython, die MicroPython nicht hat (TimeoutError wird ersetzt)
MP_BUILTINS = set("""ArithmeticError AssertionError AttributeError BaseException EOFError Ellipsis Exception
GeneratorExit ImportError IndentationError IndexError KeyError KeyboardInterrupt LookupError MemoryError NameError
NotImplementedError OSError OverflowError RuntimeError StopIteration SyntaxError SystemExit TypeError ValueError
ZeroDivisionError abs all any bool bytearray bytes callable chr classmethod dict dir divmod eval exec getattr globals
hasattr hash id int isinstance issubclass iter len list locals map next object open ord pow print range repr round set
setattr sorted staticmethod str sum super tuple type zip NotImplemented StopAsyncIteration UnicodeError bin compile
delattr enumerate filter float frozenset help hex input max memoryview min oct property reversed slice __name__
__build_class__ __import__""".split())
FEHLEN = set(dir(builtins)) - MP_BUILTINS - {"TimeoutError", "__file__", "__doc__", "__spec__"}
RE_ARGUMENTE = {"compile": 1, "match": 2, "search": 2, "sub": 3}
# Zeichenketten-Methoden, die _h nachbaut, und Methoden, die es dort nicht oder anders gibt
ERSETZT = {"upper", "lower", "casefold", "ljust", "rjust", "zfill", "translate", "removeprefix", "removesuffix",
           "strftime", "isdecimal"}
VERBOTEN = {"sort", "title", "capitalize", "swapcase", "isalnum", "isupper", "islower", "isprintable",
            "isnumeric", "isidentifier", "istitle", "isalpha", "isspace", "groups", "start", "format_map", "expandtabs", "bit_length", "fullmatch",
            "is_relative_to", "end", "span", "add_done_callback"}
KNOTEN = set("""Module FunctionDef AsyncFunctionDef ClassDef Return Delete Assign AugAssign AnnAssign For AsyncFor
While If With AsyncWith Raise Try Assert Import ImportFrom Nonlocal Global Expr Pass Break Continue BoolOp NamedExpr
BinOp UnaryOp Lambda IfExp Dict Set ListComp SetComp DictComp GeneratorExp Await Yield YieldFrom Compare Call
FormattedValue JoinedStr Constant Attribute Subscript Starred Name List Tuple Slice keyword arguments arg alias
comprehension ExceptHandler withitem Load Store Del And Or Add Sub Mult Div Mod Pow LShift RShift BitOr BitXor BitAnd
FloorDiv Invert Not UAdd USub Eq NotEq Lt LtE Gt GtE Is IsNot In NotIn""".split())


class Fehler(Exception):
    pass


def _h(name, *args):
    return ast.Call(ast.Attribute(ast.Name("_h", ast.Load()), name, ast.Load()), list(args), [])


def _ist_treffer(x):
    """Aufruf, der einen Treffer von re liefert (auch über ein vorkompiliertes Muster oder „:=“)."""
    if isinstance(x, ast.NamedExpr):
        x = x.value
    return isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute) and x.func.attr in ("match", "search")


def _ist_sicht(x):
    """d.keys() oder d.items(): dort ohne Mengen-Verhalten."""
    return isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute) and x.func.attr in ("keys", "items") \
        and not x.args


def _muster_ok(muster):
    """Was MicroPythons re kann. Vieles davon fände dort still nichts, statt einen Fehler zu melden."""
    if not muster.isascii():  # es arbeitet byteweise: [äö] fände auch „ü“
        return False
    i, klasse, verneint = 0, False, False
    while i < len(muster):
        z = muster[i]
        if z == "\\":
            n = muster[i + 1:i + 2]
            if n in "bBAZwWxuUN" or n.isdigit() or (klasse and verneint and n in "dDsS"):
                return False
            i += 2
            continue
        if klasse:
            klasse = z != "]"
        elif z == "[":
            klasse, verneint = True, muster[i + 1:i + 2] == "^"
        elif z == "{" or (muster[i:i + 2] == "(?" and muster[i:i + 3] != "(?:"):
            return False
        i += 1
    return True


class Uebersetzer(ast.NodeTransformer):
    def __init__(self, datei, module):
        self.datei, self.module = datei, module
        self.enums, self.treffer = set(), set()
        self.eingebunden = {}  # Name im Code -> Modul, per „import x“ (nicht „from datetime import time“)

    def fehler(self, knoten, text):
        raise Fehler(f"{self.datei}:{getattr(knoten, 'lineno', 1)}: {text}")

    # --- Prüfen am unveränderten Baum ---------------------------------------------------------
    def pruefe(self, baum):
        for k in ast.walk(baum):
            if type(k).__name__ not in KNOTEN:
                self.fehler(k, f"unbekanntes Sprachmittel {type(k).__name__}")
            if isinstance(k, (ast.Import, ast.ImportFrom)):
                self._pruefe_import(k)
                if isinstance(k, ast.Import):
                    for a in k.names:
                        self.eingebunden[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
            elif isinstance(k, ast.ClassDef) and any(ast.unparse(b) == "Enum" for b in k.bases):
                self.enums.add(k.name)
            elif isinstance(k, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and _ist_treffer(k.value):
                ziele = k.targets if isinstance(k, ast.Assign) else [k.target]
                self.treffer |= {t.id for t in ziele if isinstance(t, ast.Name)}
        aufgerufen = {id(k.func) for k in ast.walk(baum) if isinstance(k, ast.Call)}
        basis = {id(k.value) for k in ast.walk(baum) if isinstance(k, ast.Attribute)}
        for k in ast.walk(baum):
            if isinstance(k, ast.Name):
                if k.id in FEHLEN:
                    self.fehler(k, f"{k.id} gibt es in MicroPython nicht")
                if k.id == "sorted" and id(k) not in aufgerufen:
                    self.fehler(k, "sorted nur als direkter Aufruf (sonst nicht stabil)")
                if k.id == "re" and "re" in self.eingebunden and id(k) not in basis:
                    self.fehler(k, "re nur als re.name(…): sonst bleibt das Suchmuster ungeprüft")
            elif isinstance(k, ast.Attribute) and ast.unparse(k.value) == "re" and k.attr in RE_ARGUMENTE \
                    and id(k) not in aufgerufen:
                self.fehler(k, f"re.{k.attr} nur als direkter Aufruf")
            elif isinstance(k, ast.Subscript) and (_ist_treffer(k.value) or (
                    isinstance(k.value, ast.Name) and k.value.id in self.treffer)):
                self.fehler(k, "Treffer sind dort nicht indizierbar: .group(n) verwenden")
            elif isinstance(k, ast.Attribute) and isinstance(k.value, ast.Name) and k.value.id in self.eingebunden:
                self._pruefe_name(k, self.eingebunden[k.value.id], k.attr)
            elif isinstance(k, (ast.BinOp, ast.AugAssign)) and isinstance(k.op, ast.BitOr) and any(
                    isinstance(x, (ast.Dict, ast.DictComp)) for x in ast.iter_child_nodes(k)):
                self.fehler(k, "dict | dict gibt es dort nicht: {**a, **b} verwenden")
            elif isinstance(k, (ast.BinOp, ast.AugAssign, ast.Compare)) and self._mit_sicht(k):
                self.fehler(k, "keys()/items() sind dort keine Mengen: set(…) verwenden")
            elif isinstance(k, ast.Call):
                self._pruefe_aufruf(k)

    def _mit_sicht(self, k):
        if isinstance(k, ast.Compare):
            return not all(isinstance(o, (ast.In, ast.NotIn)) for o in k.ops) \
                and any(map(_ist_sicht, (k.left, *k.comparators)))
        return isinstance(k.op, (ast.BitAnd, ast.BitOr, ast.BitXor, ast.Sub)) \
            and any(map(_ist_sicht, ast.iter_child_nodes(k)))

    def _pruefe_import(self, k):
        if isinstance(k, ast.ImportFrom) and k.module == "re" or \
                isinstance(k, ast.Import) and any(a.name == "re" and a.asname for a in k.names):
            self.fehler(k, "re nur als „import re“: sonst bleibt das Suchmuster ungeprüft")
        if isinstance(k, ast.Import):
            namen = [a.name for a in k.names]
        elif k.level:  # innerhalb des Pakets
            return
        else:
            namen = [k.module]
        for n in namen:
            if n.split(".")[0] in ("wandanzeige", "typing", "__future__") or n == "collections.abc":
                continue
            if n.split(".")[0] not in self.module:
                self.fehler(k, f"Modul {n} fehlt in der Firmware und in ersatz/")
            if isinstance(k, ast.ImportFrom):
                for a in k.names:
                    if not (n == "collections" and a.name == "Counter"):  # kommt aus _h
                        self._pruefe_name(k, n, a.name)

    def _pruefe_name(self, knoten, modul, name):
        """Gibt es `name` in diesem eingebauten Modul oder Ersatzmodul?"""
        if name not in _namen_in(modul) and (self.datei, f"{modul}.{name}") not in AUSNAHMEN:
            self.fehler(knoten, f"{modul}.{name} gibt es in MicroPython nicht")

    def _pruefe_aufruf(self, k):
        f, name = k.func, ast.unparse(k.func)
        if name.startswith("re.") and "re" in self.eingebunden and name[3:] in RE_ARGUMENTE:
            if k.keywords or len(k.args) != RE_ARGUMENTE[name[3:]]:
                self.fehler(k, f"{name}: Flags und weitere Argumente gehen dort nicht")
            muster = k.args[0]
            if not (isinstance(muster, ast.Constant) and isinstance(muster.value, str)):
                self.fehler(k, f"{name}: das Suchmuster muss fest im Aufruf stehen")
            if not _muster_ok(muster.value):
                self.fehler(k, f"{name}: Suchmuster {muster.value!r} kann MicroPython nicht")
        elif name == "json.dumps" and any(w.arg != "sort_keys" for w in k.keywords):
            self.fehler(k, "json.dumps kennt dort nur sort_keys (nachgebaut)")
        elif name in self.enums:
            self.fehler(k, f"{name}(Wert) geht mit dem Ersatz für Enum nicht")
        elif name == "isinstance" and isinstance(k.args[1], ast.BinOp):
            self.fehler(k, "isinstance mit „|“ geht dort nicht: Tupel verwenden")
        elif isinstance(f, ast.Attribute) and not (isinstance(f.value, ast.Name) and f.value.id in self.eingebunden):
            if f.attr in VERBOTEN and (self.datei, "." + f.attr) not in AUSNAHMEN:
                self.fehler(k, f".{f.attr}() gibt es in MicroPython nicht oder es wirkt anders")
            if f.attr == "union" and (len(k.args) != 1 or isinstance(k.args[0], ast.Starred)):
                self.fehler(k, ".union() nimmt dort genau ein Argument")
            if f.attr == "to_bytes" and len(k.args) < 2:
                self.fehler(k, ".to_bytes() braucht dort Länge und Byte-Reihenfolge")

    # --- Umbauen ------------------------------------------------------------------------------
    def _ohne_doc(self, rumpf):
        if rumpf and isinstance(rumpf[0], ast.Expr) and isinstance(rumpf[0].value, ast.Constant) \
                and isinstance(rumpf[0].value.value, str):
            return rumpf[1:] or [ast.Pass()]
        return rumpf

    def visit_Module(self, n):
        n.body = self._ohne_doc(n.body)
        self.generic_visit(n)
        return n

    def visit_FunctionDef(self, n):
        for d in n.decorator_list:
            if ast.unparse(d) not in ("classmethod", "staticmethod", "property"):
                self.fehler(d, f"unbekannter Dekorator {ast.unparse(d)}")
        n.returns = None
        a = n.args
        for p in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg):
            if p:
                p.annotation = None
        n.body = self._ohne_doc(n.body)
        self.generic_visit(n)
        return n

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, n):
        if n.keywords:
            self.fehler(n, "Metaklassen gehen nicht")
        n.body = self._ohne_doc(n.body)
        daten = [d for d in n.decorator_list if ast.unparse(d).split("(")[0] == "dataclass"]
        if len(daten) != len(n.decorator_list):
            self.fehler(n, "unbekannter Klassen-Dekorator")
        if daten:
            return self._dataclass(n, daten[0])
        if n.name in self.enums:
            if not all(isinstance(b, ast.Assign) for b in n.body if not isinstance(b, ast.Pass)):
                self.fehler(n, "Enum darf nur Werte enthalten")
            namen = tuple(b.targets[0].id for b in n.body if isinstance(b, ast.Assign))
            return [n, ast.parse(f"_h.enum({n.name}, {namen!r})").body[0]]
        self.generic_visit(n)
        return n

    def _dataclass(self, n, dekorator):
        """@dataclass wird zu __init__, __eq__ und (nur eingefroren) __hash__."""
        if n.bases:
            self.fehler(n, "@dataclass mit Basisklasse: geerbte Felder werden nicht nachgebaut")
        wahl = [w.arg for w in getattr(dekorator, "keywords", [])]
        if wahl not in ([], ["frozen"]):
            self.fehler(n, "@dataclass: nur frozen wird nachgebaut")
        felder = [b for b in n.body if isinstance(b, ast.AnnAssign)]
        rest = [b for b in n.body if not isinstance(b, ast.AnnAssign)]
        if any(getattr(b, "name", "") == "__post_init__" for b in rest):
            self.fehler(n, "__post_init__ wird nicht nachgebaut")
        kopf, rumpf = [], []
        for b in felder:
            name, wert = b.target.id, b.value
            if isinstance(wert, ast.Call) and ast.unparse(wert.func) == "field":
                w = {k.arg: k.value for k in wert.keywords}
                if set(w) - {"default", "default_factory", "repr"}:
                    self.fehler(b, "field(): nur default, default_factory und repr")
                if "default_factory" in w:
                    kopf.append(f"{name}=_h.FEHLT")
                    rumpf.append(f"self.{name} = ({ast.unparse(w['default_factory'])})() "
                                 f"if {name} is _h.FEHLT else {name}")
                    continue
                wert = w.get("default")
            kopf.append(name if wert is None else f"{name}={ast.unparse(wert)}")
            rumpf.append(f"self.{name} = {name}")
        namen = tuple(b.target.id for b in felder)
        neu = [f"_felder = {namen!r}",
               f"def __init__(self, {', '.join(kopf)}):\n    " + "\n    ".join(rumpf or ["pass"]),
               "def __eq__(self, o):\n    return type(o) is type(self) and all("
               "getattr(self, a) == getattr(o, a) for a in self._felder)"]
        if wahl:
            neu.append("def __hash__(self):\n    return hash(tuple(getattr(self, a) for a in self._felder))")
        eigene = {getattr(b, "name", None) for b in rest}
        n.decorator_list = []
        n.body = rest
        self.generic_visit(n)
        n.body = [b for b in ast.parse("\n".join(neu)).body if getattr(b, "name", "") not in eigene] + n.body
        return n

    def visit_AnnAssign(self, n):
        self.generic_visit(n)
        return ast.Assign([n.target], n.value) if n.value else ast.Pass()

    def visit_Assign(self, n):
        v = n.value  # reine Typ-Kürzel wie Farbe = tuple[int, int, int]
        if isinstance(v, ast.Subscript) and isinstance(v.value, ast.Name) and v.value.id in ("tuple", "list", "dict", "set"):
            return ast.Pass()
        self.generic_visit(n)
        return n

    def visit_ImportFrom(self, n):
        if n.module in ("typing", "__future__", "collections.abc"):
            return ast.Pass()
        if n.module == "collections" and [a.name for a in n.names] == ["Counter"]:
            n.module = "_h"
        elif n.module == "collections" and any(a.name != "OrderedDict" for a in n.names):
            self.fehler(n, "aus collections gibt es nur OrderedDict (Counter einzeln importieren)")
        return n

    def visit_ExceptHandler(self, n):
        """log.exception nennt dort keine Ursache (kein sys.exc_info): den Fehlertyp anhängen, nie den Fehlertext."""
        self.generic_visit(n)
        if n.type is None:
            return n
        name = n.name or "_fehler"
        for k in ast.walk(n):
            if isinstance(k, ast.Call) and ast.unparse(k.func) == "log.exception":
                if k.keywords or not (isinstance(k.args[0], ast.Constant) and isinstance(k.args[0].value, str)):
                    self.fehler(k, "log.exception: nur fester Text und Werte")
                text = k.args[0].value if len(k.args) > 1 else k.args[0].value.replace("%", "%%")
                k.func.attr = "error"
                k.args[0] = ast.Constant(text + " (%s)")
                k.args.append(ast.parse(f"type({name}).__name__", mode="eval").body)
                n.name = name
        return n

    def visit_Raise(self, n):
        n.cause = None  # Ketten kennt MicroPython nicht und warnt beim Übersetzen
        self.generic_visit(n)
        return n

    def visit_Name(self, n):
        if n.id == "TimeoutError":
            return ast.Attribute(ast.Name("_h", ast.Load()), "TimeoutError", n.ctx)
        return n

    def visit_Attribute(self, n):
        if n.attr == "monotonic":  # auch bei „import time as …“
            return ast.Attribute(ast.Name("_h", ast.Load()), "monotonic", n.ctx)
        self.generic_visit(n)
        return n

    def visit_Dict(self, n):
        self.generic_visit(n)
        if None not in n.keys:
            return n
        teile, k, v = [], [], []
        for schluessel, wert in zip(n.keys, n.values):
            if schluessel is None:
                if k:
                    teile.append(ast.Dict(k, v))
                    k, v = [], []
                teile.append(wert)
            else:
                k.append(schluessel)
                v.append(wert)
        if k:
            teile.append(ast.Dict(k, v))
        return _h("dicts", *teile)

    def _stern(self, n, art):
        self.generic_visit(n)
        if isinstance(getattr(n, "ctx", ast.Load()), ast.Load) and any(isinstance(e, ast.Starred) for e in n.elts):
            return _h(art, *[e.value if isinstance(e, ast.Starred) else ast.Tuple([e], ast.Load()) for e in n.elts])
        return n

    def visit_List(self, n):
        return self._stern(n, "liste")

    def visit_Tuple(self, n):
        return self._stern(n, "tupel")

    def visit_Set(self, n):
        return self._stern(n, "menge")

    def visit_JoinedStr(self, n):
        """f-Strings werden zu "…".format(…): Formatangaben mit % (Datum) kennt dort niemand."""
        text, werte = "", []
        for w in n.values:
            if isinstance(w, ast.Constant):
                text += w.value.replace("{", "{{").replace("}", "}}")
                continue
            teile = w.format_spec.values if w.format_spec else []
            if not all(isinstance(t, ast.Constant) for t in teile) or w.conversion == ord("a"):
                self.fehler(n, "f-String: nur feste Formatangaben, !r und !s")
            angabe, wert = "".join(t.value for t in teile), self.visit(w.value)
            if "%" in angabe:
                wert, angabe = _h("strftime", wert, ast.Constant(angabe)), ""
            if w.conversion == ord("s"):
                wert = ast.Call(ast.Name("str", ast.Load()), [wert], [])
            werte.append(wert)
            text += "{" + ("!r" if w.conversion == ord("r") else "") + (":" + angabe if angabe else "") + "}"
        return ast.Call(ast.Attribute(ast.Constant(text), "format", ast.Load()), werte, [])

    def visit_Call(self, n):
        name = ast.unparse(n.func)
        self.generic_visit(n)
        if name == "sorted":
            n.func = _h("sortiert").func
        elif name == "json.dumps" and n.keywords:
            n.func = _h("dumps").func
        elif name == "os.replace":
            n.func = _h("ersetze").func
        elif name == "str.maketrans":
            return n.args[0]
        elif isinstance(n.func, ast.Attribute) and n.func.attr in ERSETZT:
            return ast.Call(_h(n.func.attr).func, [n.func.value, *n.args], n.keywords)
        return n


def _namen(knoten):
    return {k.id for k in ast.walk(knoten) if isinstance(k, ast.Name)}


def _auswahl(baum, behalten):
    """Nur die genannten Definitionen samt den Konstanten und Importen, die sie brauchen."""
    koerper, gebraucht = [], set()
    for k in reversed(baum.body):
        if isinstance(k, (ast.Import, ast.ImportFrom)):
            namen = {(a.asname or a.name).split(".")[0] for a in k.names}
        elif isinstance(k, ast.Assign):
            namen = {n for t in k.targets for n in _namen(t)}
        else:
            namen = {getattr(k, "name", None)}
        if namen & (behalten | gebraucht):
            koerper.insert(0, k)
            gebraucht |= _namen(k)
    baum.body = koerper
    return baum


def _module():
    """Alles, was außer dem Paket selbst importiert werden darf."""
    return set(FIRMWARE) | {GERAET.name} | {p.stem for p in ERSATZ.iterdir() if p.suffix == ".py" or p.is_dir()}


def _namen_in(modul):
    """Namen eines eingebauten Moduls (feste Liste) oder eines Ersatzmoduls (aus seiner Datei gelesen)."""
    pfad = (HIER if modul.startswith(GERAET.name + ".") else ERSATZ).joinpath(*modul.split("."))
    datei = pfad / "__init__.py" if pfad.is_dir() else pfad.with_name(pfad.name + ".py")
    if not datei.is_file():
        return FIRMWARE.get(modul, set())
    namen = {p.stem for p in pfad.glob("*.py")} if pfad.is_dir() else set()
    for k in ast.parse(datei.read_text("utf-8")).body:
        if isinstance(k, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            namen.add(k.name)
        elif isinstance(k, ast.Assign):
            namen |= {n for t in k.targets for n in _namen(t)}
        elif isinstance(k, (ast.Import, ast.ImportFrom)):
            namen |= {a.asname or a.name.split(".")[0] for a in k.names}
    return namen


def uebersetze_text(quelltext, datei):
    baum = ast.parse(quelltext, datei)
    u = Uebersetzer(datei, _module())
    if datei in NUR:
        baum = _auswahl(baum, NUR[datei])
    for k in ast.walk(baum):  # vor dem Prüfen: was ersetzt wird, muss nicht übersetzbar sein
        if isinstance(k, (ast.FunctionDef, ast.AsyncFunctionDef)) and k.name in RUEMPFE.get(datei, {}):
            k.body = ast.parse(RUEMPFE[datei][k.name]).body
    u.pruefe(baum)
    baum = ast.fix_missing_locations(u.visit(baum))
    return MARKE + "import _h\n" + ast.unparse(baum) + "\n" + ZUSATZ.get(datei, "")


def uebersetze(ziel):
    """Schreibt ziel/wandanzeige/, ziel/geraet/ und die Ersatzbibliotheken. Erst alles übersetzen, dann schreiben."""
    ziel = Path(ziel)
    paket = ziel / "wandanzeige"
    for alt in paket.rglob("*.py"):
        if not alt.read_text("utf-8").startswith(MARKE):
            raise Fehler(f"{alt}: keine übersetzte Datei, hier wird nichts überschrieben")
    fertig = {}
    for p in sorted(QUELLE.rglob("*.py")):
        rel = p.relative_to(QUELLE).as_posix()
        if rel not in NUR_PI:
            fertig[rel] = MARKE + GANZ[rel] if rel in GANZ else uebersetze_text(p.read_text("utf-8"), rel)
    if paket.exists():
        shutil.rmtree(paket)
    for rel, text in fertig.items():
        (paket / rel).parent.mkdir(parents=True, exist_ok=True)
        (paket / rel).write_text(text, encoding="utf-8", newline="\n")
    for von, nach in ((ERSATZ, ziel), (GERAET, ziel / GERAET.name)):
        shutil.copytree(von, nach, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--ziel", type=Path, default=HIER / "build")
    try:
        uebersetze(p.parse_args().ziel)
    except Fehler as x:
        sys.exit(str(x))


if __name__ == "__main__":
    main()
