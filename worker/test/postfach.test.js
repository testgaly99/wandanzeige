// Tests für Postfach und Route /pi (A1.13), nur mit node --test: ohne workerd, ohne Netz.
// `cloudflare:workers` gibt es unter Node nicht; ein Lade-Hook setzt eine kleine Attrappe ein.
import { test } from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";

const ATTRAPPE = "data:text/javascript," + encodeURIComponent(
  "export class DurableObject { constructor(ctx, env) { this.ctx = ctx; this.env = env; } }",
);
registerHooks({
  resolve: (spezifizierer, kontext, weiter) =>
    spezifizierer === "cloudflare:workers" ? { url: ATTRAPPE, shortCircuit: true } : weiter(spezifizierer, kontext),
});
globalThis.WebSocketRequestResponsePair = class { constructor(anfrage, antwort) { this.paar = [anfrage, antwort]; } };

const { MAX_KETTEN, Postfach, PostfachKern, gleichKonstant, zugangErlaubt } = await import("../src/postfach.js");
const worker = (await import("../src/index.js")).default;

const SCHLUESSEL = "test-token-123-test-token-123-test-token-123"; // erkennbar erfunden, 44 Zeichen
const BEFEHL = { typ: "befehl", id: "syn_b1", anfrage_typ: "IntentRequest", intent: "ZuegeZeigen", slots: { filter: "nur Busse" } };
const ANTWORT = { typ: "antwort", id: "syn_b1", sprache: "Die S9 fährt um 12:17.", ende: false };

function anfrage(pfad = "/pi", kopf = {}) {
  return new Request(`https://wandanzeige.beispiel.invalid${pfad}`, { headers: kopf });
}

function fakeEnv(schluessel = SCHLUESSEL) {
  const weitergaben = [];
  return {
    PI_SCHLUESSEL: schluessel,
    weitergaben,
    POSTFACH: {
      getByName(name) {
        return { fetch: async (req) => { weitergaben.push({ name, req }); return new Response("weitergegeben"); } };
      },
    },
  };
}

function fakeSocket() {
  return { readyState: 1, gesendet: [], geschlossen: null,
    send(t) { this.gesendet.push(t); }, close(code, grund) { this.geschlossen = [code, grund]; this.readyState = 3; } };
}

function fakeCtx(sockets = []) {
  return { sockets, autoAntwort: null, angenommen: [],
    setWebSocketAutoResponse(p) { this.autoAntwort = p; },
    getWebSockets() { return this.sockets; },
    acceptWebSocket(ws) { this.angenommen.push(ws); this.sockets.push(ws); } };
}

const kurz = (ms) => new Promise((r) => setTimeout(r, ms));

// --- Schlüsselvergleich -------------------------------------------------------

test("gleichKonstant vergleicht genau", () => {
  assert.equal(gleichKonstant("Bearer abc", "Bearer abc"), true);
  assert.equal(gleichKonstant("Bearer abd", "Bearer abc"), false);
  assert.equal(gleichKonstant("Bearer ab", "Bearer abc"), false);
  assert.equal(gleichKonstant("Bearer abcd", "Bearer abc"), false);
  assert.equal(gleichKonstant("", "Bearer abc"), false);
  assert.equal(gleichKonstant("Bearer äbc", "Bearer äbc"), true);
});

test("ohne oder mit zu kurzem PI_SCHLUESSEL ist der Zugang immer gesperrt", () => {
  const kopf = { Authorization: "Bearer undefined" };
  assert.equal(zugangErlaubt(anfrage("/pi", kopf), {}), false);
  assert.equal(zugangErlaubt(anfrage("/pi", { Authorization: "Bearer " }), { PI_SCHLUESSEL: "" }), false);
  assert.equal(zugangErlaubt(anfrage("/pi", { Authorization: "Bearer kurz" }), { PI_SCHLUESSEL: "kurz" }), false);
});

// --- Route /pi ----------------------------------------------------------------

test("Pi ohne Schlüssel ergibt 401 und erreicht das Postfach nicht", async () => {
  const env = fakeEnv();
  const antwort = await worker.fetch(anfrage("/pi", { Upgrade: "websocket" }), env);
  assert.equal(antwort.status, 401);
  assert.equal(env.weitergaben.length, 0);
});

test("Pi mit falschem Schlüssel ergibt 401", async () => {
  const env = fakeEnv();
  for (const kopf of [`Bearer ${SCHLUESSEL}x`, `Bearer ${SCHLUESSEL.slice(1)}`, SCHLUESSEL, `Basic ${SCHLUESSEL}`, `bearer  ${SCHLUESSEL}`]) {
    const antwort = await worker.fetch(anfrage("/pi", { Authorization: kopf, Upgrade: "websocket" }), env);
    assert.equal(antwort.status, 401, kopf);
  }
  assert.equal(env.weitergaben.length, 0);
});

test("ohne gesetztes PI_SCHLUESSEL ergibt auch 'Bearer undefined' 401", async () => {
  const env = fakeEnv(undefined);
  const antwort = await worker.fetch(anfrage("/pi", { Authorization: "Bearer undefined", Upgrade: "websocket" }), env);
  assert.equal(antwort.status, 401);
  assert.equal(env.weitergaben.length, 0);
});

test("richtiger Schlüssel ohne WebSocket ergibt 426", async () => {
  const env = fakeEnv();
  const antwort = await worker.fetch(anfrage("/pi", { Authorization: `Bearer ${SCHLUESSEL}` }), env);
  assert.equal(antwort.status, 426);
  assert.equal(env.weitergaben.length, 0);
});

test("richtiger Schlüssel mit WebSocket wird an das eine Postfach weitergegeben", async () => {
  const env = fakeEnv();
  const antwort = await worker.fetch(anfrage("/pi", { Authorization: `Bearer ${SCHLUESSEL}`, Upgrade: "websocket" }), env);
  assert.equal(await antwort.text(), "weitergegeben");
  assert.equal(env.weitergaben.length, 1);
  assert.equal(env.weitergaben[0].name, "pi");
});

test("andere Pfade ergeben 404", async () => {
  const env = fakeEnv();
  const antwort = await worker.fetch(anfrage("/pi/x", { Authorization: `Bearer ${SCHLUESSEL}`, Upgrade: "websocket" }), env);
  assert.equal(antwort.status, 404);
  assert.equal(env.weitergaben.length, 0);
});

// --- Postfach-Logik (reines JS) -------------------------------------------------

test("ohne verbundenen Pi ergibt befehl sofort kein_pi", async () => {
  const kern = new PostfachKern();
  const start = Date.now();
  assert.deepEqual(await kern.befehl(BEFEHL, 5000, null), { ok: false, grund: "kein_pi" });
  assert.ok(Date.now() - start < 100);
  assert.equal(kern.offen.size, 0);
});

test("befehl schickt JSON an den Pi und liefert die Antwort mit derselben id", async () => {
  const kern = new PostfachKern();
  const gesendet = [];
  const laeuft = kern.befehl(BEFEHL, 5000, (t) => gesendet.push(t));
  assert.deepEqual(gesendet.map((t) => JSON.parse(t)), [BEFEHL]);
  kern.nimmAntwort(JSON.stringify({ ...ANTWORT, id: "andere" })); // fremde id: wartet weiter
  kern.nimmAntwort(JSON.stringify(ANTWORT));
  assert.deepEqual(await laeuft, { ok: true, antwort: ANTWORT });
  assert.equal(kern.offen.size, 0);
});

test("ohne Antwort in der Wartezeit ergibt befehl zeit, späte Antwort wird ignoriert", async () => {
  const kern = new PostfachKern();
  assert.deepEqual(await kern.befehl(BEFEHL, 20, () => {}), { ok: false, grund: "zeit" });
  assert.equal(kern.offen.size, 0);
  kern.nimmAntwort(JSON.stringify(ANTWORT)); // wirft nicht
});

test("kaputte Nachrichten vom Pi werden ignoriert", async () => {
  const kern = new PostfachKern();
  const laeuft = kern.befehl(BEFEHL, 5000, () => {});
  for (const kaputt of ["kein json", "null", "[1,2]", "{}", new ArrayBuffer(4),
    JSON.stringify({ ...ANTWORT, typ: "befehl" }), JSON.stringify({ ...ANTWORT, sprache: 5 }),
    JSON.stringify({ ...ANTWORT, ende: "nein" }), JSON.stringify({ typ: "antwort", id: "syn_b1" })]) {
    kern.nimmAntwort(kaputt);
  }
  assert.equal(kern.offen.size, 1); // wartet noch
  kern.nimmAntwort(JSON.stringify(ANTWORT));
  assert.deepEqual(await laeuft, { ok: true, antwort: ANTWORT });
});

test("gleiche id zweimal: einmal gesendet, beide bekommen die Antwort", async () => {
  const kern = new PostfachKern();
  const gesendet = [];
  const a = kern.befehl(BEFEHL, 5000, (t) => gesendet.push(t));
  const b = kern.befehl(BEFEHL, 5000, (t) => gesendet.push(t));
  assert.equal(gesendet.length, 1);
  kern.nimmAntwort(JSON.stringify(ANTWORT));
  assert.deepEqual(await a, { ok: true, antwort: ANTWORT });
  assert.deepEqual(await b, { ok: true, antwort: ANTWORT });
  assert.equal(kern.offen.size, 0);
});

test("gleiche id: Zeitablauf des ersten lässt den zweiten weiter warten", async () => {
  const kern = new PostfachKern();
  const a = kern.befehl(BEFEHL, 10, () => {});
  const b = kern.befehl(BEFEHL, 5000, () => {});
  assert.deepEqual(await a, { ok: false, grund: "zeit" });
  kern.nimmAntwort(JSON.stringify(ANTWORT));
  assert.deepEqual(await b, { ok: true, antwort: ANTWORT });
});

test("Senden scheitert: kein_pi und nichts bleibt offen", async () => {
  const kern = new PostfachKern();
  const ergebnis = await kern.befehl(BEFEHL, 5000, () => { throw new Error("geschlossen"); });
  assert.deepEqual(ergebnis, { ok: false, grund: "kein_pi" });
  assert.equal(kern.offen.size, 0);
});

test("befehl ohne id ist ein Programmfehler", async () => {
  const kern = new PostfachKern();
  await assert.rejects(kern.befehl({ typ: "befehl" }, 10, () => {}), TypeError);
  await assert.rejects(kern.befehl({ typ: "befehl", id: "" }, 10, () => {}), TypeError);
});

// --- Durable-Object-Hülle --------------------------------------------------------

test("Postfach setzt die automatische Antwort ping -> pong", () => {
  const ctx = fakeCtx();
  new Postfach(ctx, {});
  assert.deepEqual(ctx.autoAntwort.paar, ["ping", "pong"]);
});

test("Postfach ohne verbundenen Pi ergibt sofort kein_pi", async () => {
  const pf = new Postfach(fakeCtx([]), {});
  assert.deepEqual(await pf.befehl(BEFEHL, 5000), { ok: false, grund: "kein_pi" });
  const nurSchliessend = fakeSocket();
  nurSchliessend.readyState = 2; // CLOSING zählt nicht als verbunden
  assert.deepEqual(await new Postfach(fakeCtx([nurSchliessend]), {}).befehl(BEFEHL, 5000), { ok: false, grund: "kein_pi" });
});

test("Postfach schickt an den offenen Pi und nimmt dessen Antwort an", async () => {
  const pi = fakeSocket();
  const pf = new Postfach(fakeCtx([pi]), {});
  const laeuft = pf.befehl(BEFEHL, 5000);
  assert.deepEqual(JSON.parse(pi.gesendet[0]), BEFEHL);
  await pf.webSocketMessage(pi, JSON.stringify(ANTWORT));
  assert.deepEqual(await laeuft, { ok: true, antwort: ANTWORT });
});

test("neue Pi-Verbindung schließt die alte (immer nur ein Pi)", async () => {
  const alt = fakeSocket();
  const ctx = fakeCtx([alt]);
  const pf = new Postfach(ctx, {});
  const neuClient = { seite: "client" }, neuServer = fakeSocket();
  const vorher = { Paar: globalThis.WebSocketPair, Response: globalThis.Response };
  globalThis.WebSocketPair = class { constructor() { this[0] = neuClient; this[1] = neuServer; } };
  globalThis.Response = class { constructor(body, init) { this.body = body; Object.assign(this, init); } }; // Node kennt kein 101
  try {
    const antwort = await pf.fetch(anfrage("/pi"));
    assert.equal(antwort.status, 101);
    assert.equal(antwort.webSocket, neuClient);
  } finally {
    Object.assign(globalThis, { WebSocketPair: vorher.Paar, Response: vorher.Response });
  }
  assert.ok(alt.geschlossen, "alte Verbindung geschlossen");
  assert.deepEqual(ctx.angenommen, [neuServer]);
  pf.befehl(BEFEHL, 10);
  assert.equal(neuServer.gesendet.length, 1);
  assert.equal(alt.gesendet.length, 0);
});

// --- Gemerkte Prüfergebnisse der Alexa-Signatur (Ruling A1.12-R1) ---------------

function fakeSpeicher() {
  return { daten: new Map(), schreiben: 0,
    async get(k) { return this.daten.get(k); },
    async put(k, w) { this.schreiben++; this.daten.set(k, w); } };
}

test("Postfach merkt sich Prüfergebnisse dauerhaft, höchstens MAX_KETTEN, das älteste fällt heraus", async () => {
  assert.equal(MAX_KETTEN, 4);
  const ctx = fakeCtx();
  ctx.storage = fakeSpeicher();
  const pf = new Postfach(ctx, {});
  assert.equal(await pf.ketteLesen("k0"), undefined, "leerer Speicher");
  const wert = (i) => ({ spki: new Uint8Array([i]).buffer, von: i, bis: i + 1 });
  for (let i = 0; i <= MAX_KETTEN; i++) await pf.ketteMerken(`k${i}`, wert(i));
  assert.equal(await pf.ketteLesen("k0"), undefined);
  for (let i = 1; i <= MAX_KETTEN; i++) assert.deepEqual(await pf.ketteLesen(`k${i}`), wert(i));
  await pf.ketteMerken("k1", wert(1)); // erneut gemerkt: rückt nach hinten
  await pf.ketteMerken("k9", wert(9));
  assert.deepEqual([...ctx.storage.daten.get("ketten").keys()], ["k3", "k4", "k1", "k9"]);
  // ein neues Objekt (Neustart nach Ruhezustand) liest denselben Speicher
  assert.deepEqual(await new Postfach(ctx, {}).ketteLesen("k9"), wert(9));
});
