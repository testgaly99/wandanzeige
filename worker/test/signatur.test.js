// Tests für signatur.js: Prüfregeln aus der Amazon-Doku „Host a Custom Skill as a Web Service“.
// Ohne Netz: Zertifikate kommen aus testca.mjs, die Kette aus einem eingesetzten `holeKette`.
import { test, before } from "node:test";
import assert from "node:assert/strict";
import { pruefeAlexaAnfrage, x509 } from "../src/signatur.js";
import { erzeugeTestCa, erzeugeZertifikat } from "./testca.mjs";

const JETZT = new Date("2027-01-15T10:00:00Z");
const SKILL = "amzn1.ask.skill.test-123";
const URL_OK = "https://s3.amazonaws.com/echo.api/echo-api-cert.pem";
const SAN = "echo-api.amazon.com";

// Format laut Doku: "2019-05-13T12:34:56Z" (ohne Millisekunden).
const iso = (d) => d.toISOString().replace(/\.\d{3}Z$/, "Z");
const vor = (sekunden) => new Date(JETZT.getTime() - sekunden * 1000);

function anfrage({ zeit = JETZT, kontextSkill = SKILL, sitzungSkill = SKILL } = {}) {
  return JSON.stringify({
    version: "1.0",
    session: { new: true, sessionId: "syn-sitzung", application: { applicationId: sitzungSkill } },
    context: { System: { application: { applicationId: kontextSkill } } },
    request: { type: "LaunchRequest", requestId: "syn-anfrage", timestamp: iso(zeit), locale: "de-DE" },
  });
}

let ca;
before(async () => {
  ca = await erzeugeTestCa();
});

// Eine Prüfung, standardmäßig mit gültiger Anfrage. `null` lässt eine Kopfzeile weg.
// `geholt` zeigt, welche URLs `holeKette` bekommen hat.
async function pruefe({
  rohtext = anfrage(),
  url = URL_OK,
  signatur,
  mit = ca,
  kette = mit.blattPem,
  wurzeln = [mit.wurzelPem],
  skillId = SKILL,
  jetzt = JETZT,
} = {}) {
  const kopfzeilen = new Headers();
  if (url !== null) kopfzeilen.set("SignatureCertChainUrl", url);
  if (signatur !== null) kopfzeilen.set("Signature-256", signatur ?? (await mit.signiere(rohtext)));
  const geholt = [];
  const holeKette = async (u) => {
    geholt.push(u);
    if (kette instanceof Error) throw kette;
    return kette;
  };
  const ergebnis = await pruefeAlexaAnfrage({ kopfzeilen, rohtext, jetzt, holeKette, wurzeln, skillId });
  return { ...ergebnis, geholt };
}

const abgelehnt = (r) => [r.ok, r.grund];

test("gültige Anfrage wird akzeptiert und die Kette von der geprüften URL geholt", async () => {
  assert.deepEqual(await pruefe(), { ok: true, geholt: [URL_OK] });
});

// Doku: "The following are examples of correctly formatted URLs:"
const GUELTIGE_URLS = [
  "https://s3.amazonaws.com/echo.api/echo-api-cert.pem",
  "https://s3.amazonaws.com:443/echo.api/echo-api-cert.pem",
  "https://s3.amazonaws.com/echo.api/../echo.api/echo-api-cert.pem",
  // aus den Regeln: Protokoll und Host "not case sensitive"; doppelte Schrägstriche und Fragment werden entfernt
  "HTTPS://S3.AmazonAWS.com/echo.api/echo-api-cert.pem",
  "https://s3.amazonaws.com//echo.api//echo-api-cert.pem#teil",
];

// Doku: "The following are examples of invalid URLs:" (die ersten fünf), danach eigene Fälle.
const UNGUELTIGE_URLS = [
  "http://s3.amazonaws.com/echo.api/echo-api-cert.pem",
  "https://notamazon.com/echo.api/echo-api-cert.pem",
  "https://s3.amazonaws.com/EcHo.aPi/echo-api-cert.pem",
  "https://s3.amazonaws.com/invalid.path/echo-api-cert.pem",
  "https://s3.amazonaws.com:563/echo.api/echo-api-cert.pem",
  "https://s3.amazonaws.com/echo.api/../boese/echo-api-cert.pem",
  "https://s3.amazonaws.com/echo.api/%2e%2e/boese/echo-api-cert.pem",
  "https://s3.amazonaws.com.boese.example/echo.api/echo-api-cert.pem",
  "https://jemand@s3.amazonaws.com/echo.api/echo-api-cert.pem",
  "s3.amazonaws.com/echo.api/echo-api-cert.pem",
  "",
  null,
];

test("URL-Tabelle aus der Doku: gültige Ketten-URLs werden normalisiert abgerufen", async () => {
  for (const url of GUELTIGE_URLS) {
    assert.deepEqual(await pruefe({ url }), { ok: true, geholt: [URL_OK] }, url);
  }
});

test("URL-Tabelle aus der Doku: ungültige Ketten-URLs werden abgelehnt, ohne etwas abzurufen", async () => {
  for (const url of UNGUELTIGE_URLS) {
    assert.deepEqual(await pruefe({ url }), { ok: false, grund: "Ketten-URL ungültig", geholt: [] }, String(url));
  }
});

test("Zeitstempel älter als 150 s wird abgelehnt, genau 150 s noch angenommen", async () => {
  assert.equal((await pruefe({ rohtext: anfrage({ zeit: vor(150) }) })).ok, true);
  assert.equal((await pruefe({ rohtext: anfrage({ zeit: vor(-150) }) })).ok, true);
  for (const s of [151, -151, 3600]) {
    const r = await pruefe({ rohtext: anfrage({ zeit: vor(s) }) });
    assert.deepEqual([...abgelehnt(r), r.geholt], [false, "Zeitstempel außerhalb 150 s", []], `${s} s`);
  }
});

test("fehlender oder unlesbarer Zeitstempel und ungültiges `jetzt` werden abgelehnt", async () => {
  const ohne = anfrage().replace(/"timestamp":"[^"]+",/, "");
  const unsinn = anfrage().replace(/"timestamp":"[^"]+"/, '"timestamp":"gestern"');
  for (const [fall, args] of [
    ["ohne", { rohtext: ohne }],
    ["unsinn", { rohtext: unsinn }],
    ["jetzt ungültig", { jetzt: new Date(Number.NaN) }],
  ]) {
    assert.deepEqual(abgelehnt(await pruefe(args)), [false, "Zeitstempel außerhalb 150 s"], fall);
  }
  assert.deepEqual(abgelehnt(await pruefe({ rohtext: "kein json" })), [false, "Body ist kein JSON"]);
});

test("falsche Signatur wird abgelehnt, gültige akzeptiert", async () => {
  const rohtext = anfrage();
  const echt = await ca.signiere(rohtext);
  assert.equal((await pruefe({ rohtext, signatur: echt })).ok, true);
  const veraendert = rohtext.replace("LaunchRequest", "IntentRequest");
  const fremd = await (await erzeugeTestCa()).signiere(rohtext);
  for (const [fall, args] of [
    ["Body nach dem Signieren verändert", { rohtext: veraendert, signatur: echt }],
    ["Signatur mit fremdem Schlüssel", { rohtext, signatur: fremd }],
    ["kein Base64", { rohtext, signatur: "%%%" }],
  ]) {
    assert.deepEqual(abgelehnt(await pruefe(args)), [false, "Signatur falsch"], fall);
  }
  assert.deepEqual(abgelehnt(await pruefe({ signatur: null })), [false, "Signature-256 fehlt"]);
});

test("Zertifikat ohne passenden SAN wird abgelehnt", async () => {
  for (const san of ["", "anderer.example", "echo-api.amazon.com.boese.example"]) {
    const r = await pruefe({ mit: await erzeugeTestCa({ san }) });
    assert.deepEqual(abgelehnt(r), [false, "SAN echo-api.amazon.com fehlt"], san || "ohne SAN");
  }
});

test("abgelaufenes oder noch nicht gültiges Zertifikat wird abgelehnt, Grenze zählt als gültig", async () => {
  for (const [fall, zeiten] of [
    ["abgelaufen", { nichtNach: vor(1) }],
    ["noch nicht gültig", { nichtVor: vor(-1) }],
  ]) {
    assert.deepEqual(abgelehnt(await pruefe({ mit: await erzeugeTestCa(zeiten) })), [false, "Zertifikat zeitlich ungültig"], fall);
  }
  assert.equal((await pruefe({ mit: await erzeugeTestCa({ nichtNach: JETZT }) })).ok, true);
});

test("fremde applicationId wird abgelehnt, Anfrage ohne Sitzung mit eigener ID angenommen", async () => {
  for (const [fall, args] of [
    ["Kontext fremd", { rohtext: anfrage({ kontextSkill: "amzn1.ask.skill.fremd" }) }],
    ["Sitzung fremd", { rohtext: anfrage({ sitzungSkill: "amzn1.ask.skill.fremd" }) }],
    ["Kontext ohne ID", { rohtext: anfrage({ kontextSkill: null }) }],
    ["eigene Skill-ID leer", { skillId: "" }],
    ["eigene Skill-ID fehlt", { skillId: null }],
  ]) {
    const r = await pruefe(args);
    assert.deepEqual([...abgelehnt(r), r.geholt], [false, "fremde Skill-ID", []], fall);
  }
  const ohneSitzung = JSON.parse(anfrage());
  delete ohneSitzung.session;
  assert.equal((await pruefe({ rohtext: JSON.stringify(ohneSitzung) })).ok, true);
});

test("Kette zu fremder Wurzel, ohne Wurzeln oder nicht ladbar wird abgelehnt", async () => {
  const fremd = await erzeugeTestCa();
  assert.deepEqual(abgelehnt(await pruefe({ wurzeln: [fremd.wurzelPem] })), [false, "Kette nicht vertrauenswürdig"]);
  const ohne = await pruefe({ wurzeln: [] });
  assert.deepEqual([...abgelehnt(ohne), ohne.geholt], [false, "keine Wurzeln", []]);
  assert.deepEqual(abgelehnt(await pruefe({ kette: new Error("Netz weg") })), [false, "Kette nicht ladbar"]);
  for (const kaputt of ["", "kein pem", null, "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----"]) {
    assert.deepEqual(abgelehnt(await pruefe({ kette: kaputt })), [false, "Kette unlesbar"], String(kaputt));
  }
});

// Wurzel → Zwischenzertifikate (je Eintrag eins, mit diesen Optionen) → Blatt mit SAN, wie die echte Amazon-Kette.
async function mitZwischen(zwischen) {
  const wurzel = await erzeugeZertifikat({ name: "W", ca: true });
  let aussteller = wurzel;
  const pems = [];
  for (const [i, optionen] of zwischen.entries()) {
    aussteller = await erzeugeZertifikat({ name: `Z${i}`, aussteller, ...optionen });
    pems.unshift(aussteller.pem);
  }
  const blatt = await erzeugeZertifikat({ name: "B", aussteller, san: SAN });
  return { wurzelPem: wurzel.pem, blattPem: [blatt.pem, ...pems].join("\n"), signiere: blatt.signiere };
}

test("Kette über ein Zwischenzertifikat wird akzeptiert, Aussteller ohne CA-Rechte abgelehnt", async () => {
  const { KeyUsageFlags } = await x509;
  const ok = await mitZwischen([{ ca: true, pfadLaenge: 0, nutzung: KeyUsageFlags.keyCertSign | KeyUsageFlags.cRLSign }]);
  assert.equal((await pruefe({ mit: ok })).ok, true);
  for (const [fall, zwischen] of [
    // Angriff: ein gewöhnliches Zertifikat einer vertrauten Wurzel signiert ein eigenes echo-api-Zertifikat
    ["kein CA", [{ ca: false }]],
    ["Pfadlänge überschritten", [{ ca: true, pfadLaenge: 0 }, { ca: true }]],
    ["KeyUsage ohne keyCertSign", [{ ca: true, nutzung: KeyUsageFlags.digitalSignature }]],
  ]) {
    const r = await pruefe({ mit: await mitZwischen(zwischen) });
    assert.deepEqual(abgelehnt(r), [false, "Kette: Aussteller darf nicht signieren"], fall);
  }
  const abgelaufen = await mitZwischen([{ ca: true, nichtNach: vor(1) }]);
  assert.deepEqual(abgelehnt(await pruefe({ mit: abgelaufen })), [false, "Kette: Zertifikat zeitlich ungültig"]);
});

test("fehlende oder kaputte Argumente führen zur Ablehnung, nie zu einem Fehler", async () => {
  for (const args of [undefined, null, {}, { kopfzeilen: new Headers() }]) {
    assert.equal((await pruefeAlexaAnfrage(args)).ok, false);
  }
});
