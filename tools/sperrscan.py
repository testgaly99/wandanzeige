"""Sperrscan: findet Sperrbegriffe aus einer Liste in Dateien oder im Git-Diff.

Aufruf: sperrscan.py --liste <pfad> <dateien|ordner ...>
        sperrscan.py --liste <pfad> --git-diff [bereich]
Exit 0 sauber, 1 Fund, 2 falscher Aufruf.
"""
import re
import subprocess
import sys
from pathlib import Path

AUSGESCHLOSSEN = {".git", "node_modules", ".venv", "__pycache__", ".wrangler", ".pytest_cache", "test-results"}
KURZ = 4  # Begriffe bis zu dieser Länge zählen nur als ganzes Wort
UMLAUTE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def norm(text):
    return text.lower().translate(UMLAUTE).casefold()


def lade_begriffe(pfad):
    zeilen = Path(pfad).read_text(encoding="utf-8").splitlines()
    return [z.strip() for z in zeilen if z.strip() and not z.lstrip().startswith("#")]


def muster(begriffe):
    paare = []
    for b in begriffe:
        n = re.escape(norm(b))
        if len(n) <= KURZ:
            n = rf"(?<![a-z0-9]){n}(?![a-z0-9])"
        paare.append((b, re.compile(n)))
    return paare


def scanne_zeilen(zeilen, paare, name_von):
    funde = []
    for nr, zeile in enumerate(zeilen, 1):
        name = name_von(zeile)  # pro Zeile aufrufen: der Git-Diff wechselt die Datei mittendrin
        n = norm(zeile)
        for b, m in paare:
            if m.search(n):
                funde.append(f"{name}:{nr}: {b}")
    return funde


def dateien(pfad):
    """Ordner: rekursiv, ohne Ausschlüsse. Gibt (datei, ausdrücklich) zurück."""
    if pfad.is_dir():
        for f in sorted(pfad.rglob("*")):
            if f.is_file() and not AUSGESCHLOSSEN & set(f.relative_to(pfad).parts):
                yield f, False
    else:
        yield pfad, True


def main(argv):
    sys.stdout.reconfigure(encoding="utf-8")  # Windows-Konsole ist sonst cp1252
    if len(argv) < 3 or argv[0] != "--liste":
        print(__doc__, file=sys.stderr)
        return 2
    try:
        paare = muster(lade_begriffe(argv[1]))
    except OSError as e:
        print(f"Liste nicht lesbar: {e}", file=sys.stderr)
        return 2
    ziel = argv[2:]
    funde = []
    if ziel[0] == "--git-diff":
        cmd = ["git", "log", "-p", ziel[1]] if len(ziel) > 1 else ["git", "diff", "--cached"]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode:
            print(r.stderr, file=sys.stderr)
            return 2
        aktuell = ["(diff)"]  # Datei des zuletzt gesehenen Diff-Kopfs

        def name_von(zeile):
            if zeile.startswith("+++ b/"):
                aktuell[0] = zeile[6:]
            return aktuell[0]

        zeilen = r.stdout.splitlines()
        funde = scanne_zeilen(zeilen, paare, name_von)
    else:
        for p in map(Path, ziel):
            if not p.exists():
                print(f"Pfad fehlt: {p}", file=sys.stderr)
                return 2
            for f, ausdruecklich in dateien(p):
                try:
                    text = f.read_text(encoding="utf-8")
                except (UnicodeDecodeError, OSError) as e:
                    if ausdruecklich:  # sonst wäre das Gate still "sauber"
                        print(f"Nicht lesbar: {f}: {e}", file=sys.stderr)
                        return 2
                    continue  # Binärdatei im Ordnerlauf
                funde += scanne_zeilen(text.splitlines(), paare, lambda _z, f=f: str(f))
    print("\n".join(funde))
    return 1 if funde else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
