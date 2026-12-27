from pathlib import Path


def copy2(von, nach):
    """Nur für die kleinen Dateien der Einstellungen, ohne Zeitstempel."""
    Path(nach).write_bytes(Path(von).read_bytes())
