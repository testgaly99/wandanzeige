"""Der Ausschnitt des Pakets qrcode, den pixoo_bild benutzt; gerechnet wird in geraet/qr.py (immer Fehlerkorrektur L)."""
from geraet import qr


class constants:
    ERROR_CORRECT_L = 1


class QRCode:
    def __init__(self, border, error_correction):
        pass

    def add_data(self, daten):
        self._daten = daten

    def get_matrix(self):
        return qr.matrix(self._daten)
