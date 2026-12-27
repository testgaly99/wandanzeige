# Läuft im Chip nach jedem Start: meldet, was der Stromausfall übrig ließ, und speichert dann ohne Pause weiter.
import json

from geraet import speicher

PFAD = "/daten/zustand.json"
d = speicher.lies(PFAD)
print("@@" + json.dumps({"n": d["n"], "ganz": len(d["text"]) == d["n"] * 397 % 9000 and d["ende"] == d["n"]}))
n = d["n"]
while True:
    n += 1
    speicher.schreibe(PFAD, {"n": n, "text": "x" * (n * 397 % 9000), "ende": n})
    print("gespeichert", n)
