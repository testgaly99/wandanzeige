def deepcopy(x):
    """Nur JSON-artige Werte; alles andere bricht ab, statt unbemerkt geteilt zu bleiben."""
    if isinstance(x, dict):
        return {k: deepcopy(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return type(x)([deepcopy(v) for v in x])
    if x is None or isinstance(x, (bool, int, float, str, bytes)):
        return x
    raise TypeError("deepcopy: " + type(x).__name__)
