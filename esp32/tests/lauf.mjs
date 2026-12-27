// node lauf.mjs <build> <hilfsmodule> <ein.json> <aus.json>
import { loadMicroPython } from "@micropython/micropython-webassembly-pyscript/micropython.mjs";
import fs from "fs";
import path from "path";

const [build, hilfen, ein, aus] = process.argv.slice(2);
const mp = await loadMicroPython({ heapsize: 32 * 1048576, pystack: 64 * 1024, linebuffer: true,
  stdout: (s) => console.log(s), stderr: (s) => console.error(s) });
const kopiere = (von, nach) => {
  for (const name of fs.readdirSync(von)) {
    const q = path.join(von, name), z = nach + "/" + name;
    if (name === "__pycache__") continue;
    if (fs.statSync(q).isDirectory()) { mp.FS.mkdir(z); kopiere(q, z); } else mp.FS.writeFile(z, fs.readFileSync(q));
  }
};
mp.FS.mkdir("/w");
kopiere(build, "/w");
kopiere(hilfen, "/w");
mp.FS.writeFile("/ein.json", fs.readFileSync(ein));
try {
  // Wie die Firmware: asyncio ist dort eingebaut, alles Weitere muss aus /w kommen (nichts aus .frozen).
  mp.runPython(`
import sys, asyncio, json
sys.path.clear()
sys.path.append('/w')
with open('/ein.json') as f:
    modul, funktion, args = json.load(f)
ergebnis = fehler = None
r = getattr(__import__(modul), funktion)(*args)
if hasattr(r, 'send'):  # async: die Testumgebung hat kein asyncio.run, ihre Schleife gehört zu Node
    async def lauf():
        global ergebnis, fehler
        try:
            ergebnis = json.dumps(await r)
        except BaseException as e:
            fehler = repr(e)
    asyncio.create_task(lauf())
else:
    ergebnis = json.dumps(r)
`);
  let ergebnis;
  while ((ergebnis = mp.globals.get("ergebnis")) == null) {
    if (mp.globals.get("fehler") != null) throw new Error(mp.globals.get("fehler"));
    await new Promise((weiter) => setTimeout(weiter, 20));
  }
  fs.writeFileSync(aus, ergebnis);
} catch (e) {
  console.error(String(e.message || e));
  process.exit(1);
}
