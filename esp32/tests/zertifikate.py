"""Eigene Test-Zertifikate mit openssl (liegt jedem Git für Windows bei); nichts davon wird eingecheckt."""
import shutil
import subprocess
import sys
from pathlib import Path

OHNE_FENSTER = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
NAMEN = ("gut.test", "zwei.test", "drei.test", "vier.test", "fuenf.test", "sechs.test")
# für den Dauerlauf: der Test-Server spielt diese Dienste, die PPP-Brücke lenkt ihre Namen auf diesen Rechner
DIENSTE = ("apis.deutschebahn.com", "api.transitous.org", "api.todoist.com", "api.brightsky.dev", "ntfy.sh",
           "api-v3.voicemonkey.io", "worker.test", "kalender.test")


def openssl():
    fest = Path(r"C:\Program Files\Git\usr\bin\openssl.exe")
    return str(fest) if fest.is_file() else shutil.which("openssl")


def erzeuge(ordner):
    """ca.pem (vertraut) und je Fall <fall>.pem mit Zertifikat und Schlüssel: gut, falscher_name, abgelaufen, falsche_ca."""
    def lauf(*args):
        subprocess.run([openssl(), *args], cwd=ordner, check=True, capture_output=True, creationflags=OHNE_FENSTER)

    def schluessel(name):
        lauf("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", name + ".key")

    for ca in ("ca", "fremde_ca"):
        schluessel(ca)
        lauf("req", "-x509", "-new", "-key", ca + ".key", "-subj", "/CN=Test " + ca, "-days", "3650", "-out", ca + ".pem")
    for fall, ca, namen, von, bis in (
            ("gut", "ca", NAMEN + DIENSTE, "20260101", "20400101"), ("falscher_name", "ca", ("anders.test",), "20260101", "20400101"),
            ("abgelaufen", "ca", NAMEN, "20200101", "20210101"), ("falsche_ca", "fremde_ca", NAMEN, "20260101", "20400101")):
        schluessel(fall)
        (ordner / "san.txt").write_text("subjectAltName=" + ",".join("DNS:" + n for n in namen), "ascii")
        lauf("req", "-new", "-key", fall + ".key", "-subj", "/CN=" + namen[0], "-out", fall + ".csr")
        lauf("x509", "-req", "-in", fall + ".csr", "-CA", ca + ".pem", "-CAkey", ca + ".key", "-CAcreateserial",
             "-extfile", "san.txt", "-not_before", von + "000000Z", "-not_after", bis + "000000Z", "-out", fall + ".crt")
        (ordner / (fall + ".pem")).write_bytes((ordner / (fall + ".crt")).read_bytes() + (ordner / (fall + ".key")).read_bytes())
    return ordner
