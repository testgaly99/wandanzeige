def normalize(form, s):
    """Nur, was die Anzeige braucht: zerlegte deutsche Umlaute (a + Trema) zusammensetzen."""
    if form != "NFC":
        raise ValueError("nur NFC")
    if "\u0308" in s:
        for a, b in (("A", "Ä"), ("O", "Ö"), ("U", "Ü"), ("a", "ä"), ("o", "ö"), ("u", "ü")):
            s = s.replace(a + "\u0308", b)
    # MicroPythons json lässt Ersatzzeichenpaare (Emoji) getrennt: die zweite Hälfte weg, sonst „??“
    return "".join(z for z in s if not "\udc00" <= z <= "\udfff")
