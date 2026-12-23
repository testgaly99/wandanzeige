// Tests für die Route /alexa (A2.2), nur mit node --test: ohne workerd, ohne Netz.
// Signiert wird mit der Test-CA (testca.mjs); der Worker läuft dafür mit UMGEBUNG "test" und TEST_*-PEMs.
import { test } from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { execFile } from "node:child_process";
import { createServer } from "node:http";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

// `cloudflare:workers` gibt es unter Node nicht: dieselbe Attrappe wie in postfach.test.js.
const ATTRAPPE = "data:text/javascript," + encodeURIComponent(
  "export class DurableObject { constructor(ctx, env) { this.ctx = ctx; this.env = env; } }",
);
registerHooks({
  resolve: (spezifizierer, kontext, weiter) =>
    spezifizierer === "cloudflare:workers" ? { url: ATTRAPPE, shortCircuit: true } : weiter(spezifizierer, kontext),
});

const worker = (await import("../src/index.js")).default;
const { PostfachKern } = await import("../src/postfach.js");
const { baueAntwort } = await import("../src/alexa.js");
const { kettenCache } = await import("../src/signatur.js");
const { erzeugeTestCa } = await import("./testca.mjs");

const SKILL = "amzn1.ask.skill.test-123";
const KETTEN_URL = "https://s3.amazonaws.com/echo.api/echo-api-cert.pem";
const SIM = fileURLToPath(new URL("../werkzeuge/alexa_sim.mjs", import.meta.url));
const ca = await erzeugeTestCa();
const iso = (d) => d.toISOString().replace(/\.\d{3}Z$/, "Z");
const kurz = (ms) => new Promise((r) => setTimeout(r, ms));
let zaehler = 0;

// Alexa-Anfrage wie in der Doku, mit erkennbar erfundenen IDs, die nie im Log stehen dürfen.
function body(request, { skill = SKILL } = {}) {
  const app = { applicationId: skill };
  const nutzer = { userId: "amzn1.ask.account.syn-nutzer-geheim" };
  return {
    version: "1.0",
    session: { new: true, sessionId: "amzn1.echo-api.session.syn-sitzung-geheim", application: app, user: nutzer },
    context: { System: { application: app, user: nutzer, device: { deviceId: "amzn1.ask.device.syn-geraet-geheim" } } },
    request: { requestId: `amzn1.echo-api.request.syn-${++zaehler}`, timestamp: iso(new Date()), locale: "de-DE", ...request },
  };
}

const intent = (name, slots = {}, optionen) => body({
  type: "IntentRequest",
  intent: {
    name,
    confirmationStatus: "NONE",
    slots: Object.fromEntries(Object.entries(slots).map(([n, v]) => [n, { name: n, value: v, confirmationStatus: "NONE" }])),
  },
}, optionen);

async function alexaAnfrage(inhalt, { signatur, mit = ca, rohtext = JSON.stringify(inhalt), methode = "POST" } = {}) {
  return new Request("https://wandanzeige.beispiel.invalid/alexa", {
    method: methode,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      SignatureCertChainUrl: KETTEN_URL,
      "Signature-256": signatur ?? (await mit.signiere(rohtext)),
    },
    body: methode === "POST" ? rohtext : undefined,
  });
}

// Attrappe für env: Testbetrieb, Test-CA und ein Postfach, das Befehle aufzeichnet.
function fakeEnv({ befehl, ...mehr } = {}) {
  const aufrufe = [];
  const ketten = new Map();
  return {
    aufrufe,
    UMGEBUNG: "test",
    SKILL_ID: SKILL,
    WARTEZEIT_MS: "6000",
    TEST_WURZEL_PEM: ca.wurzelPem,
    TEST_KETTE_PEM: ca.blattPem,
    POSTFACH: {
      getByName: (name) => ({
        async befehl(n, ms) {
          aufrufe.push({ name, n, ms });
          return befehl ? befehl(n, ms) : { ok: true, antwort: { typ: "antwort", id: n.id, sprache: "Okay.", ende: false } };
        },
        async ketteLesen(k) { return ketten.get(k); },
        async ketteMerken(k, w) { ketten.set(k, w); },
      }),
    },
    ...mehr,
  };
}

// Fängt alles ab, was über console ausgegeben wird.
async function mitLog(schritt) {
  const zeilen = [];
  const namen = ["log", "info", "warn", "error", "debug"];
  const echt = Object.fromEntries(namen.map((n) => [n, console[n]]));
  for (const n of namen) console[n] = (...a) => zeilen.push(a.map(String).join(" "));
  try {
    return { zeilen, ergebnis: await schritt() };
  } finally {
    Object.assign(console, echt);
  }
}

const ruf = async (inhalt, env, optionen) => (await mitLog(async () => worker.fetch(await alexaAnfrage(inhalt, optionen), env))).ergebnis;

test("gültige Anfrage geht als Befehl an das eine Postfach, id ist die requestId, Antwort des Pi unverändert", async () => {
  const env = fakeEnv();
  const inhalt = intent("ZuegeZeigen", { filter: "nur Busse" });
  const antwort = await ruf(inhalt, env);
  assert.equal(antwort.status, 200);
  assert.deepEqual(await antwort.json(), baueAntwort("Okay.", { ende: false }));
  assert.deepEqual(env.aufrufe, [{
    name: "pi",
    n: { typ: "befehl", id: inhalt.request.requestId, anfrage_typ: "IntentRequest", intent: "ZuegeZeigen", slots: { filter: "nur Busse" } },
    ms: 6000,
  }]);
});

test("Satz bei einem Absturz auf dem Pi wird unverändert weitergegeben", async () => {
  const sprache = "Das hat gerade nicht geklappt. Versuch es bitte noch einmal.";
  const env = fakeEnv({ befehl: (n) => ({ ok: true, antwort: { typ: "antwort", id: n.id, sprache, ende: true } }) });
  assert.deepEqual(await (await ruf(intent("Ausblenden"), env)).json(), baueAntwort(sprache, { ende: true }));
});

test("kein Pi, Pi zu langsam oder Fehler im Postfach ergeben die festen Sätze", async () => {
  for (const [fall, befehl, satz] of [
    ["kein_pi", () => ({ ok: false, grund: "kein_pi" }), "Die Anzeige ist gerade nicht erreichbar."],
    ["zeit", () => ({ ok: false, grund: "zeit" }), "Ich zeige es dir auf dem Bildschirm."],
    ["Postfach wirft", () => { throw new Error("Durable Object weg"); }, "Die Anzeige ist gerade nicht erreichbar."],
  ]) {
    const antwort = await ruf(intent("ZuegeZeigen"), fakeEnv({ befehl }));
    assert.equal(antwort.status, 200, fall);
    assert.deepEqual(await antwort.json(), baueAntwort(satz, { ende: true }), fall);
  }
});

test("LaunchRequest geht mit anfrage_typ an den Pi", async () => {
  const env = fakeEnv();
  const inhalt = body({ type: "LaunchRequest" });
  assert.equal((await ruf(inhalt, env)).status, 200);
  assert.deepEqual(env.aufrufe.map((a) => a.n), [
    { typ: "befehl", id: inhalt.request.requestId, anfrage_typ: "LaunchRequest", intent: null, slots: {} },
  ]);
});

test("SessionEndedRequest erreicht den Pi nicht und bekommt keine Sprachausgabe", async () => {
  const env = fakeEnv();
  const antwort = await ruf(body({ type: "SessionEndedRequest", reason: "USER_INITIATED" }), env);
  assert.equal(antwort.status, 200);
  assert.deepEqual(await antwort.json(), { version: "1.0", response: {} });
  assert.equal(env.aufrufe.length, 0);
});

test("eine falsche Signatur ergibt 400, und nichts erreicht das Postfach", async () => {
  const env = fakeEnv();
  const inhalt = intent("Ausblenden");
  const rohtext = JSON.stringify(inhalt);
  const fremd = await erzeugeTestCa();
  for (const [fall, optionen] of [
    ["fremder Schlüssel", { mit: fremd }],
    ["Body nach dem Signieren verändert", { signatur: await ca.signiere(rohtext), rohtext: rohtext.replace("Ausblenden", "PasswortZuruecksetzen") }],
    ["kaputtes Base64", { signatur: "%%%" }],
  ]) {
    const antwort = await ruf(inhalt, env, optionen);
    assert.equal(antwort.status, 400, fall);
    assert.equal(await antwort.text(), "Ungültige Anfrage", "kein Prüfgrund nach außen");
  }
  const fremdeSkill = await ruf(intent("Ausblenden", {}, { skill: "amzn1.ask.skill.fremd" }), env);
  assert.equal(fremdeSkill.status, 400);
  assert.equal(env.aufrufe.length, 0);
});

test("nur POST: andere Methoden erreichen weder Prüfung noch Postfach", async () => {
  const env = fakeEnv();
  const antwort = await ruf(intent("Ausblenden"), env, { methode: "GET" });
  assert.equal(antwort.status, 404);
  assert.equal(env.aufrufe.length, 0);
});

test("wiederholte Anfrage mit derselben requestId geht nur einmal an den Pi", async () => {
  const kern = new PostfachKern();
  const gesendet = [];
  let eingang = 0;
  const env = fakeEnv({ befehl: (n, ms) => { eingang++; return kern.befehl(n, ms, (t) => gesendet.push(JSON.parse(t))); } });
  const inhalt = intent("Ausblenden");
  const signatur = await ca.signiere(JSON.stringify(inhalt));
  const beide = [ruf(inhalt, env, { signatur }), ruf(inhalt, env, { signatur })];
  for (let i = 0; eingang < 2 && i < 400; i++) await kurz(5);
  assert.equal(eingang, 2);
  assert.equal(gesendet.length, 1);
  kern.nimmAntwort(JSON.stringify({ typ: "antwort", id: inhalt.request.requestId, sprache: "Okay, ausgeblendet.", ende: true }));
  for (const antwort of await Promise.all(beide)) {
    assert.deepEqual(await antwort.json(), baueAntwort("Okay, ausgeblendet.", { ende: true }));
  }
});

test("produktion_ignoriert_testwurzel: ohne UMGEBUNG \"test\" wird TEST_* nie benutzt", async () => {
  const vorher = globalThis.fetch;
  const abrufe = [];
  // Holte der Worker die Kette übers Netz, bekäme er die Test-Kette; vertrauen darf er ihr nur mit der Test-Wurzel.
  globalThis.fetch = async (url) => { abrufe.push(String(url)); return new Response(ca.blattPem); };
  try {
    for (const umgebung of [undefined, "", "produktion", "Test", "test "]) {
      const env = fakeEnv({ UMGEBUNG: umgebung });
      const { zeilen, ergebnis } = await mitLog(async () => worker.fetch(await alexaAnfrage(intent("Ausblenden")), env));
      assert.equal(ergebnis.status, 400, String(umgebung));
      assert.equal(env.aufrufe.length, 0);
      // heute: WURZELN ist leer (bis N2); danach: die Test-Kette passt zu keiner echten Wurzel
      assert.ok(["keine Wurzeln", "Kette nicht vertrauenswürdig"].includes(JSON.parse(zeilen[0]).ergebnis), zeilen[0]);
    }
    assert.ok(abrufe.every((u) => u === KETTEN_URL), "abgerufen wird nur die geprüfte Amazon-URL");
  } finally {
    globalThis.fetch = vorher;
  }
});

test("wrangler_toml_ohne_test_im_hauptteil", () => {
  const toml = readFileSync(new URL("../wrangler.toml", import.meta.url), "utf8");
  let abschnitt = "";
  const fundstellen = [];
  for (const roh of toml.split(/\r?\n/)) {
    const zeile = roh.replace(/#.*/, "").trim();
    const kopf = zeile.match(/^\[\[?\s*([^\]]+?)\s*\]\]?$/);
    if (kopf) abschnitt = kopf[1];
    else if (/UMGEBUNG|TEST_/.test(zeile)) fundstellen.push([abschnitt, zeile]);
  }
  assert.ok(fundstellen.length > 0);
  for (const [a, zeile] of fundstellen) {
    assert.ok(a === "env.test" || a.startsWith("env.test."), `${zeile} steht in [${a || "Hauptteil"}]`);
  }
  assert.ok(fundstellen.some(([a, z]) => a === "env.test.vars" && /^UMGEBUNG\s*=\s*"test"$/.test(z)));
});

test("Log: nur Intent, Ergebnis und Dauer; keine userId, deviceId, requestId und keine Slot-Werte", async () => {
  const env = fakeEnv({ befehl: (n) => ({ ok: true, antwort: { typ: "antwort", id: n.id, sprache: "Geh um 12:09 los.", ende: false } }) });
  const route = intent("RouteFrage", { ziel: "Testdorf-Geheimziel", zeit: "13:00" });
  const { zeilen } = await mitLog(async () => {
    await worker.fetch(await alexaAnfrage(route), env);
    await worker.fetch(await alexaAnfrage(route, { signatur: "%%%" }), env);
    await worker.fetch(await alexaAnfrage(body({ type: "LaunchRequest" })), env);
    await worker.fetch(await alexaAnfrage(body({ type: "SessionEndedRequest", reason: "USER_INITIATED" })), env);
  });
  const eintraege = zeilen.map((z) => JSON.parse(z));
  for (const e of eintraege) {
    // `kette` (Herkunft der Prüfung) steht nur bei Anfragen mit gültiger Prüfung im Log, sonst nichts dazu
    assert.deepEqual(Object.keys(e), e.intent === "-" ? ["intent", "ergebnis", "dauer_ms"] : ["intent", "ergebnis", "dauer_ms", "kette"]);
    assert.ok(Number.isInteger(e.dauer_ms) && e.dauer_ms >= 0);
    if (e.intent !== "-") assert.ok(["voll", "isolate", "ablage"].includes(e.kette), e.kette);
  }
  assert.deepEqual(eintraege.map((e) => [e.intent, e.ergebnis]), [
    ["RouteFrage", "ok"],
    ["-", "Signatur falsch"],
    ["LaunchRequest", "ok"],
    ["SessionEndedRequest", "ok"],
  ]);
  const alles = zeilen.join("\n");
  for (const g of ["syn-nutzer-geheim", "syn-geraet-geheim", "syn-sitzung-geheim", "amzn1.echo-api.request", "Testdorf", "13:00", "12:09"]) {
    assert.ok(!alles.includes(g), g);
  }
});

test("Log: kette nennt voll, isolate und ablage, je nachdem woher die geprüfte Kette kam", async () => {
  const mit = await erzeugeTestCa();
  const env = fakeEnv({ TEST_WURZEL_PEM: mit.wurzelPem, TEST_KETTE_PEM: mit.blattPem });
  const quelle = async () => {
    const { zeilen } = await mitLog(async () => worker.fetch(await alexaAnfrage(intent("Ausblenden"), { mit }), env));
    return JSON.parse(zeilen[0]).kette;
  };
  kettenCache.clear();
  assert.equal(await quelle(), "voll");
  assert.equal(await quelle(), "isolate");
  kettenCache.clear(); // frisches Isolate: die Ablage des fakeEnv hält die Prüfung noch
  assert.equal(await quelle(), "ablage");
});

// Zeitgrenze: wirft der Worker im Server, käme sonst nie eine Antwort, und der Test hinge bis zum Fetch-Timeout.
test("alexa_sim.mjs signiert, schickt an /alexa und gibt Sprachantwort und Dauer aus", { timeout: 60_000 }, async () => {
  const ordner = mkdtempSync(join(tmpdir(), "alexa-sim-"));
  const caDatei = join(ordner, "test-ca.json");
  const befehle = [];
  // Node-HTTP-Server auf Port 0, der fetch aus index.js aufruft. Die CA-Datei legt der Simulator beim ersten Lauf an.
  const server = createServer(async (req, res) => {
    const teile = [];
    for await (const t of req) teile.push(t);
    const datei = JSON.parse(readFileSync(caDatei, "utf8"));
    const env = fakeEnv({
      TEST_WURZEL_PEM: datei.wurzelPem,
      TEST_KETTE_PEM: datei.kettePem,
      befehl: (n) => { befehle.push(n); return { ok: true, antwort: { typ: "antwort", id: n.id, sprache: `Okay, ${n.intent ?? n.anfrage_typ}.`, ende: false } }; },
    });
    const anfrage = new Request(`http://127.0.0.1${req.url}`, { method: req.method, headers: req.headers, body: Buffer.concat(teile) });
    const antwort = await mitLog(() => worker.fetch(anfrage, env));
    res.writeHead(antwort.ergebnis.status, { "Content-Type": antwort.ergebnis.headers.get("Content-Type") ?? "text/plain" });
    res.end(Buffer.from(await antwort.ergebnis.arrayBuffer()));
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const url = `http://127.0.0.1:${server.address().port}/alexa`;
  const sim = (...args) => promisify(execFile)(process.execPath, [SIM, "--url", url, "--ca", caDatei, ...args]);
  try {
    const erst = await sim("--intent", "ZuegeZeigen", "--slot", "filter=nur Busse");
    assert.match(erst.stdout, /^Antwort: Okay, ZuegeZeigen\.$/m);
    assert.match(erst.stdout, /^Dauer: \d+ ms$/m);
    const zweit = await sim("--typ", "LaunchRequest");
    assert.match(zweit.stdout, /^Antwort: Okay, LaunchRequest\.$/m);
    assert.deepEqual(befehle.map(({ id, ...rest }) => rest), [
      { typ: "befehl", anfrage_typ: "IntentRequest", intent: "ZuegeZeigen", slots: { filter: "nur Busse" } },
      { typ: "befehl", anfrage_typ: "LaunchRequest", intent: null, slots: {} },
    ]);
    await assert.rejects(sim("--intent", "Ausblenden", "--skill", "amzn1.ask.skill.fremd"), (e) => e.code === 1 && /HTTP 400/.test(e.stdout));
    assert.equal(befehle.length, 2);
  } finally {
    server.close();
    rmSync(ordner, { recursive: true, force: true });
  }
});
