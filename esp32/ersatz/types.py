class SimpleNamespace:
    def __init__(self, **werte):
        for name in werte:
            setattr(self, name, werte[name])
