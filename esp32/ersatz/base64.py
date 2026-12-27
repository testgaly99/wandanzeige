"""Dünne Hülle um binascii (die Bibliotheksfassung ist quadratisch langsam)."""
from binascii import a2b_base64, b2a_base64


def b64encode(b):
    return b2a_base64(b)[:-1]  # ohne den angehängten Zeilenumbruch


def b64decode(s):
    return a2b_base64(s)
