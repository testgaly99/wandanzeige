// Einstieg des Workers. Route /pi: der Pi verbindet sich per WebSocket mit dem Postfach (V4).
// Route /alexa: Anfrage prüfen, als Befehl an den Pi, dessen Antwort an Alexa.
import { auszug, baueAntwort, holeKette } from "./alexa.js";
import { postfachVon, zugangErlaubt } from "./postfach.js";
import { pruefeAlexaAnfrage, wurzelnVorbereiten } from "./signatur.js";
import { WURZELN } from "./wurzeln.js";

export { Postfach } from "./postfach.js";

wurzelnVorbereiten(WURZELN); // einmal je Isolate beim Modulstart statt in jeder Anfrage (Ruling A1.12-R1)

const KEIN_PI = "Die Anzeige ist gerade nicht erreichbar.";
const ZU_LANGSAM = "Ich zeige es dir auf dem Bildschirm."; // Design §9

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    if (pathname === "/pi") return piVerbindung(request, env);
    if (pathname === "/alexa" && request.method === "POST") return alexa(request, env);
    return new Response("Nicht gefunden", { status: 404 });
  },
};

// Erst den Schlüssel prüfen, dann weitergeben: ungültige Anfragen erreichen das Durable Object nie.
function piVerbindung(request, env) {
  if (!zugangErlaubt(request, env)) return new Response("Nicht erlaubt", { status: 401 });
  if (request.method !== "GET" || request.headers.get("Upgrade")?.toLowerCase() !== "websocket") {
    return new Response("WebSocket erwartet", { status: 426 });
  }
  return postfachVon(env).fetch(request);
}

async function alexa(request, env) {
  const start = Date.now();
  const rohtext = await request.text();
  const postfach = postfachVon(env);
  // Testbetrieb nur mit UMGEBUNG "test", die nur unter [env.test] in wrangler.toml steht: Test-CA statt Amazon.
  const test = env.UMGEBUNG === "test";
  const pruefung = await pruefeAlexaAnfrage({
    kopfzeilen: request.headers,
    rohtext,
    jetzt: new Date(),
    holeKette: test ? async () => env.TEST_KETTE_PEM : holeKette,
    wurzeln: test ? [env.TEST_WURZEL_PEM] : WURZELN,
    skillId: env.SKILL_ID,
    ablage: { lies: (k) => postfach.ketteLesen(k), merke: (k, w) => postfach.ketteMerken(k, w) },
  });
  if (!pruefung.ok) {
    protokolliere("-", pruefung.grund, start); // der Grund steht nur im Log, nie in der Antwort (Prüfer A1.12, M6)
    return new Response("Ungültige Anfrage", { status: 400 });
  }

  const anfrage = JSON.parse(rohtext);
  const befehl = { typ: "befehl", id: anfrage.request?.requestId, ...auszug(anfrage) };
  const name = befehl.intent ?? befehl.anfrage_typ;
  if (befehl.anfrage_typ !== "LaunchRequest" && befehl.anfrage_typ !== "IntentRequest") {
    // SessionEndedRequest (und Unbekanntes): nicht an den Pi; laut Doku keine Antwort mit Sprachausgabe.
    protokolliere(name, "ok", start, pruefung.kette);
    return Response.json({ version: "1.0", response: {} });
  }
  let ergebnis;
  try {
    ergebnis = await postfach.befehl(befehl, Number(env.WARTEZEIT_MS));
  } catch {
    ergebnis = { ok: false, grund: "fehler" };
  }
  protokolliere(name, ergebnis.ok ? "ok" : ergebnis.grund, start, pruefung.kette);
  if (ergebnis.ok) return Response.json(baueAntwort(ergebnis.antwort.sprache, { ende: ergebnis.antwort.ende }));
  return Response.json(baueAntwort(ergebnis.grund === "zeit" ? ZU_LANGSAM : KEIN_PI, { ende: true }));
}

// Datenschutz: nur Intent-Name, Ergebnis und Dauer; nie userId, deviceId, requestId oder Slot-Werte.
// `kette` (isolate, ablage, voll) nur bei gültiger Prüfung: woher die geprüfte Kette kam (Ruling A3.2-R1).
function protokolliere(intent, ergebnis, start, kette) {
  console.log(JSON.stringify({ intent, ergebnis, dauer_ms: Date.now() - start, ...(kette && { kette }) }));
}
