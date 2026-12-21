import subprocess
import sys
from pathlib import Path

SKRIPT = Path(__file__).parent / "sperrscan.py"


def scan(*args, cwd=None):
    return subprocess.run([sys.executable, str(SKRIPT), *args], capture_output=True, text=True, cwd=cwd)


def liste(tmp_path, *begriffe):
    pfad = tmp_path / "liste.txt"
    pfad.write_text("# Kommentar\n\n" + "\n".join(begriffe) + "\n", encoding="utf-8", newline="")
    return str(pfad)


def test_findet_begriff_mit_und_ohne_umlaut(tmp_path):
    l = liste(tmp_path, "Müllerhausen")
    for text in ("Ich wohne in MÜLLERHAUSEN.", "ich wohne in muellerhausen."):
        datei = tmp_path / "a.txt"
        datei.write_text(text, encoding="utf-8")
        r = scan("--liste", l, str(datei))
        assert r.returncode == 1
        assert "a.txt:1:" in r.stdout


def test_sauberer_text_exit_0(tmp_path):
    datei = tmp_path / "a.txt"
    datei.write_text("Nichts Privates hier.", encoding="utf-8")
    assert scan("--liste", liste(tmp_path, "Müllerhausen"), str(datei)).returncode == 0


def test_kurzbegriff_nur_als_ganzes_wort(tmp_path):
    l = liste(tmp_path, "X123", "Ortsteilchen")
    datei = tmp_path / "a.txt"
    datei.write_text("Wert 1X1234 und Offx123 aber Ortsteilchenweg", encoding="utf-8")
    r = scan("--liste", l, str(datei))
    assert r.returncode == 1
    assert r.stdout.count("\n") == 1 and "ortsteilchen" in r.stdout.lower()
    datei.write_text("Linie X123 fährt", encoding="utf-8")
    assert scan("--liste", l, str(datei)).returncode == 1


def test_ordner_rekursiv_und_ausschluss(tmp_path):
    l = liste(tmp_path, "Müllerhausen")
    (tmp_path / "d" / "tief").mkdir(parents=True)
    (tmp_path / "d" / "node_modules").mkdir()
    (tmp_path / "d" / "node_modules" / "x.txt").write_text("Müllerhausen", encoding="utf-8")
    (tmp_path / "d" / "bin.dat").write_bytes(b"\xff\xfe\x00Muellerhausen")
    assert scan("--liste", l, str(tmp_path / "d")).returncode == 0
    (tmp_path / "d" / "tief" / "b.txt").write_text("x\nMuellerhausen", encoding="utf-8")
    r = scan("--liste", l, str(tmp_path / "d"))
    assert r.returncode == 1 and "b.txt:2:" in r.stdout


def test_falscher_aufruf_exit_2(tmp_path):
    assert scan("--liste", str(tmp_path / "fehlt.txt"), str(tmp_path)).returncode == 2
    assert scan().returncode == 2


def test_fehlender_pfad_und_nicht_utf8_datei_exit_2(tmp_path):
    l = liste(tmp_path, "Müllerhausen")
    assert scan("--liste", l, str(tmp_path / "gibtsnicht.txt")).returncode == 2
    b = tmp_path / "bin.dat"
    b.write_bytes(b"\xff\xfe\x00")
    assert scan("--liste", l, str(b)).returncode == 2


def test_git_diff_cached_und_bereich(tmp_path):
    l = liste(tmp_path, "Müllerhausen")
    repo = tmp_path / "r"
    repo.mkdir()
    g = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    run = lambda *a: subprocess.run([*g, *a], cwd=repo, check=True, capture_output=True)
    run("init")
    (repo / "a.txt").write_text("sauber\n", encoding="utf-8")
    run("add", "a.txt")
    assert scan("--liste", l, "--git-diff", cwd=repo).returncode == 0
    run("commit", "-m", "eins")
    (repo / "a.txt").write_text("Muellerhausen\n", encoding="utf-8")
    run("add", "a.txt")
    r = scan("--liste", l, "--git-diff", cwd=repo)
    assert r.returncode == 1 and "a.txt" in r.stdout
    run("commit", "-m", "zwei")
    assert scan("--liste", l, "--git-diff", "HEAD~1..HEAD", cwd=repo).returncode == 1
    assert scan("--liste", l, "--git-diff", "HEAD..HEAD", cwd=repo).returncode == 0
