// Alexa-Simulator für den Testbetrieb: baut eine Alexa-Anfrage, signiert sie mit der Test-CA (testca.mjs),
// schickt sie an /alexa und gibt Sprachantwort und Dauer aus. Wirkt nur gegen einen Worker mit UMGEBUNG "test";
// der echte Worker vertraut der Test-CA nicht.
//
// Aufruf: node werkzeuge/alexa_sim.mjs --url <…/alexa> --intent <Name> [--slot name=wert]… [--typ LaunchRequest]
//         [--ca <datei>] [--skill <Skill-ID>]
// Die Test-CA steht in --ca (Standard: <Temp-Ordner>/wandanzeige-test-ca.json) und entsteht beim ersten Lauf.
// Der Worker braucht daraus TEST_WURZEL_PEM (= wurzelPem) und TEST_KETTE_PEM (= kettePem), dazu SKILL_ID = --skill.
// Slot-Werte gehen als gesprochenes Wort ohne Auflösung hinaus: für eigene Slot-Typen den Kanonwert angeben.
// Exit: 0 bei HTTP 200, 1 bei anderem Status, 2 bei falschem Aufruf.
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { parseArgs } from "node:util";
import { erzeugeTestCa } from "../test/testca.mjs";

const RSA = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };
const KETTEN_URL = "https://s3.amazonaws.com/echo.api/echo-api-cert.pem";
const iso = (d) => d.toISOString().replace(/\.\d{3}Z$/, "Z"); // Format der Doku, ohne Millisekunden

const { values: a } = parseArgs({
  options: {
    url: { type: "string" },
    intent: { type: "string" },
    slot: { type: "string", multiple: true, default: [] },
    typ: { type: "string", default: "IntentRequest" },
    ca: { type: "string", default: join(tmpdir(), "wandanzeige-test-ca.json") },
    skill: { type: "string", default: "amzn1.ask.skill.test-123" },
  },
});
if (!a.url || (a.typ === "IntentRequest" && !a.intent) || a.slot.some((s) => s.indexOf("=") < 1)) {
  console.error("Aufruf: node werkzeuge/alexa_sim.mjs --url <…/alexa> --intent <Name> [--slot name=wert] [--typ LaunchRequest]");
  process.exit(2);
}

// Lädt den privaten Test-Schlüssel; legt die Test-CA beim ersten Lauf an.
async function testSchluessel(pfad) {
  if (!existsSync(pfad)) {
    const ca = await erzeugeTestCa();
    const schluessel = await crypto.subtle.exportKey("jwk", ca.blatt.schluessel.privateKey);
    writeFileSync(pfad, JSON.stringify({ wurzelPem: ca.wurzelPem, kettePem: ca.blattPem, schluessel }, null, 2), { mode: 0o600 });
    console.log(`Neue Test-CA: ${pfad}`);
  }
  return crypto.subtle.importKey("jwk", JSON.parse(readFileSync(pfad, "utf8")).schluessel, RSA, false, ["sign"]);
}

const slots = Object.fromEntries(a.slot.map((s) => {
  const name = s.slice(0, s.indexOf("="));
  return [name, { name, value: s.slice(s.indexOf("=") + 1), confirmationStatus: "NONE", source: "USER" }];
}));
const request = { type: a.typ, requestId: `amzn1.echo-api.request.syn-${crypto.randomUUID()}`, timestamp: iso(new Date()), locale: "de-DE" };
if (a.typ === "IntentRequest") request.intent = { name: a.intent, confirmationStatus: "NONE", slots };
if (a.typ === "SessionEndedRequest") request.reason = "USER_INITIATED";
const app = { applicationId: a.skill };
const nutzer = { userId: "amzn1.ask.account.syn-sim" };
const rohtext = JSON.stringify({
  version: "1.0",
  session: { new: true, sessionId: `amzn1.echo-api.session.syn-${crypto.randomUUID()}`, application: app, user: nutzer },
  context: { System: { application: app, user: nutzer, device: { deviceId: "syn-sim-geraet", supportedInterfaces: {} } } },
  request,
});

const schluessel = await testSchluessel(a.ca);
const signatur = new Uint8Array(await crypto.subtle.sign(RSA, schluessel, new TextEncoder().encode(rohtext)));
const start = performance.now();
const antwort = await fetch(a.url, {
  method: "POST",
  headers: {
    "Content-Type": "application/json; charset=utf-8",
    SignatureCertChainUrl: KETTEN_URL,
    "Signature-256": btoa(String.fromCharCode(...signatur)),
  },
  body: rohtext,
});
const text = await antwort.text();
const dauer = Math.round(performance.now() - start);

console.log(`HTTP ${antwort.status}`);
if (antwort.ok) {
  const r = JSON.parse(text).response ?? {};
  console.log(`Antwort: ${r.outputSpeech?.text ?? "(keine Sprachausgabe)"}`);
  console.log(`shouldEndSession: ${r.shouldEndSession}`);
} else {
  console.log(`Antwort: ${text}`);
}
console.log(`Dauer: ${dauer} ms`);
process.exitCode = antwort.ok ? 0 : 1;
