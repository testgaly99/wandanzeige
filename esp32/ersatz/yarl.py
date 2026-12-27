"""Nur URL(…).host; ValueError bei ungültigem Port."""
from urllib.parse import urlsplit


class URL:
    def __init__(self, url):
        t = urlsplit(url)
        t.port  # CPython prüft ihn erst hier
        self.host = t.hostname
