"""Attrappe: ohne QR-Bibliothek zeigt die Tafel die Adresse als Text (die Matrix ist zu groß zum Zeichnen)."""


class constants:
    ERROR_CORRECT_L = 1


class QRCode:
    def __init__(self, **k):
        pass

    def add_data(self, daten):
        pass

    def get_matrix(self):
        return [[False] * 64] * 64
