// Tests für alexa.js: Auszug aus der Alexa-Anfrage (ohne IDs), Antwortformat, Abruf der Kette.
// Feldnamen laut Amazon-Doku „Request Types Reference“ und „Entity Resolution“ (rohtext/A2.2).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { AMAZON_SLOTS, auszug, baueAntwort, holeKette } from "../src/alexa.js";

const lies = (pfad) => JSON.parse(readFileSync(new URL(pfad, import.meta.url), "utf8"));
const VERTRAG_ROUTE = lies("../../pi/tests/fixtures/vertrag/befehl_route.json");
const MODELL = lies("../../skill/interaktionsmodell.de-DE.json");

const GEHEIM = ["amzn1.ask.account.syn-nutzer", "syn-geraet", "amzn1.echo-api.request.syn-1", "syn-sitzung", "syn-zugang"];

function anfrage(request) {
  const app = { applicationId: "amzn1.ask.skill.test-123" };
  const nutzer = { userId: "amzn1.ask.account.syn-nutzer", accessToken: "syn-zugang" };
  return {
    version: "1.0",
    session: { new: false, sessionId: "syn-sitzung", application: app, user: nutzer },
    context: { System: { application: app, user: nutzer, device: { deviceId: "syn-geraet", supportedInterfaces: {} } } },
    request: { requestId: "amzn1.echo-api.request.syn-1", timestamp: "2027-03-01T11:00:00Z", locale: "de-DE", ...request },
  };
}

// Slot wie in der Doku; `kanon` ergibt eine Auflösung mit dem Status `code` (Standard ER_SUCCESS_MATCH).
function slot(name, value, { kanon, code = "ER_SUCCESS_MATCH", typ = "TYP" } = {}) {
  const s = { name, confirmationStatus: "NONE", source: "USER" };
  if (value !== undefined) s.value = value;
  if (kanon !== undefined) {
    s.resolutions = {
      resolutionsPerAuthority: [{
        authority: `amzn1.er-authority.echo-sdk.amzn1.ask.skill.test-123.${typ}`,
        status: { code },
        values: code === "ER_SUCCESS_MATCH" ? [{ value: { name: kanon, id: "ID1" } }, { value: { name: "zweiter", id: "ID2" } }] : [],
      }],
    };
  }
  return s;
}

const intent = (name, ...slots) =>
  anfrage({ type: "IntentRequest", intent: { name, confirmationStatus: "NONE", slots: Object.fromEntries(slots.map((s) => [s.name, s])) } });

test("auszug entfernt die IDs und liefert nur anfrage_typ, intent und slots", () => {
  const a = auszug(intent("ZuegeZeigen", slot("filter", "nur Busse", { kanon: "nur Busse" })));
  assert.deepEqual(a, { anfrage_typ: "IntentRequest", intent: "ZuegeZeigen", slots: { filter: "nur Busse" } });
  const text = JSON.stringify(a);
  for (const g of GEHEIM) assert.ok(!text.includes(g), g);
});

test("auszug erfüllt den Vertrag befehl_route.json (Kanonwert bei eigenen Typen, Amazon-Typen gesprochen)", () => {
  const a = auszug(intent(
    "RouteFrage",
    slot("ziel", "testdorf", { kanon: "Testdorf", typ: "ZIEL_ORT" }),
    slot("zeit", "13:00"),
    slot("datum", "2027-03-01"),
    slot("richtung", "ab hier", { kanon: "von zuhause", typ: "RICHTUNG" }),
    slot("zeitbezug", "da sein", { kanon: "an", typ: "ZEITBEZUG" }),
  ));
  assert.deepEqual({ typ: "befehl", id: "syn_b2", ...a }, VERTRAG_ROUTE);
});

test("eigene Slot-Typen: ohne ER_SUCCESS_MATCH zählt das gesprochene Wort", () => {
  for (const code of ["ER_SUCCESS_NO_MATCH", "ER_ERROR_TIMEOUT", "ER_ERROR_EXCEPTION"]) {
    const a = auszug(intent("RouteFrage", slot("ziel", "Irgendwo Unbekannt", { kanon: "x", code })));
    assert.deepEqual(a.slots, { ziel: "Irgendwo Unbekannt" }, code);
  }
  assert.deepEqual(auszug(intent("FavoritStarten", slot("name", "Arbeit"))).slots, { name: "Arbeit" }, "ohne resolutions");
  // mehrere Autoritäten: der Eintrag mit ER_SUCCESS_MATCH zählt, nicht der erste
  const s = slot("richtung", "heim", { kanon: "nach zuhause" });
  s.resolutions.resolutionsPerAuthority.unshift({ authority: "andere", status: { code: "ER_SUCCESS_NO_MATCH" }, values: [] });
  assert.deepEqual(auszug(intent("RouteFrage", s)).slots, { richtung: "nach zuhause" });
});

test("Amazon-Typen liefern immer slot.value, auch wenn eine Auflösung dabei ist", () => {
  const a = auszug(intent("Warnung", slot("linie", "Bus 999", { kanon: "999" }), slot("zeit", "07:27", { kanon: "falsch" })));
  assert.deepEqual(a.slots, { linie: "999", zeit: "07:27" });
  const suche = auszug(intent("RouteFrageSuche", slot("suche", "musterhausen mitte", { kanon: "Musterhausen Mitte" })));
  assert.deepEqual(suche.slots, { suche: "musterhausen mitte" });
  assert.deepEqual(auszug(intent("Auswahl", slot("nummer", "2", { kanon: "7" }))).slots, { nummer: "2" });
});

test("Slots ohne Wert fehlen im slots-Objekt", () => {
  const a = auszug(intent("RouteFrage", slot("ziel", "Testdorf"), slot("zeit"), slot("datum", ""), slot("richtung", undefined, { kanon: "von zuhause" })));
  assert.deepEqual(a.slots, { ziel: "Testdorf" });
  assert.deepEqual(auszug(anfrage({ type: "IntentRequest", intent: { name: "Ausblenden" } })).slots, {});
});

test("LaunchRequest: intent null, slots leer", () => {
  assert.deepEqual(auszug(anfrage({ type: "LaunchRequest" })), { anfrage_typ: "LaunchRequest", intent: null, slots: {} });
});

test("AMAZON_SLOTS passt genau zu den Amazon-Typen im Interaktionsmodell", () => {
  const ausModell = MODELL.interactionModel.languageModel.intents.flatMap((i) =>
    (i.slots ?? []).filter((s) => s.type.startsWith("AMAZON.")).map((s) => `${i.name}.${s.name}`));
  assert.deepEqual([...AMAZON_SLOTS].sort(), ausModell.sort());
});

test("baueAntwort: version 1.0, PlainText und shouldEndSession", () => {
  assert.deepEqual(baueAntwort("Okay, ausgeblendet.", { ende: true }), {
    version: "1.0",
    response: { outputSpeech: { type: "PlainText", text: "Okay, ausgeblendet." }, shouldEndSession: true },
  });
  assert.equal(baueAntwort("Wohin willst du?", { ende: false }).response.shouldEndSession, false);
});

test("baueAntwort ohne Text: keine Sprachausgabe (outputSpeech ist laut Doku nicht Pflicht)", () => {
  assert.deepEqual(baueAntwort("", { ende: false }), { version: "1.0", response: { shouldEndSession: false } });
});

test("holeKette folgt keiner Weiterleitung und lehnt Fehler ab", async () => {
  const vorher = globalThis.fetch;
  const aufrufe = [];
  let antwort;
  globalThis.fetch = async (url, init) => { aufrufe.push([url, init?.redirect]); return antwort; };
  try {
    antwort = new Response("-----BEGIN CERTIFICATE-----");
    assert.equal(await holeKette("https://s3.amazonaws.com/echo.api/echo-api-cert.pem"), "-----BEGIN CERTIFICATE-----");
    assert.deepEqual(aufrufe, [["https://s3.amazonaws.com/echo.api/echo-api-cert.pem", "manual"]]);
    for (const status of [301, 302, 404, 500]) {
      antwort = new Response(null, { status, headers: status < 400 ? { Location: "https://boese.example/" } : {} });
      await assert.rejects(holeKette("https://s3.amazonaws.com/echo.api/echo-api-cert.pem"), String(status));
    }
  } finally {
    globalThis.fetch = vorher;
  }
});
