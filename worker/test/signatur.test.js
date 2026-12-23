// Tests für signatur.js: Prüfregeln aus der Amazon-Doku „Host a Custom Skill as a Web Service“.
// Ohne Netz: Zertifikate kommen aus testca.mjs, die Kette aus einem eingesetzten `holeKette`.
import { test, before } from "node:test";
import assert from "node:assert/strict";
import { kettenCache, pruefeAlexaAnfrage, wurzelnVorbereiten, x509 } from "../src/signatur.js";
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
  ablage,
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
  const ergebnis = await pruefeAlexaAnfrage({ kopfzeilen, rohtext, jetzt, holeKette, wurzeln, skillId, ablage });
  return { ...ergebnis, geholt };
}

const abgelehnt = (r) => [r.ok, r.grund];

test("gültige Anfrage wird akzeptiert und die Kette von der geprüften URL geholt", async () => {
  const r = await pruefe();
  assert.deepEqual([r.ok, r.geholt], [true, [URL_OK]]);
});

test("kette meldet die Herkunft der Prüfung: voll, isolate oder ablage; abgelehnte Anfragen melden keine", async () => {
  const mit = await erzeugeTestCa();
  const ablage = fakeAblage();
  const quelle = async (args) => (await pruefe({ mit, ablage, ...args })).kette;
  kettenCache.clear();
  assert.equal(await quelle(), "voll", "weder Merker noch Ablage");
  assert.equal(await quelle(), "isolate", "Merker im Isolate");
  kettenCache.clear(); // wie ein frisches Isolate, die Ablage ist gefüllt
  assert.equal(await quelle(), "ablage", "aus dem Speicher des Durable Objects gelesen");
  assert.equal(await quelle(), "isolate", "danach steht sie wieder im Merker");
  kettenCache.clear();
  const kaputt = { async lies() { throw new Error("weg"); }, async merke() {} };
  assert.equal(await quelle({ ablage: kaputt }), "voll", "Lesefehler fällt still auf die volle Prüfung zurück");
  const falsch = await pruefe({ mit, ablage, signatur: "%%%" });
  assert.deepEqual([falsch.ok, falsch.kette], [false, undefined]);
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
    const r = await pruefe({ url });
    assert.deepEqual([r.ok, r.geholt], [true, [URL_OK]], url);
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

// --- Zwischenspeicher (Ruling A1.12-R1): je Anfrage bleiben URL, Signatur, Zeitstempel und Zeitfenster Pflicht ---

// Zählt, wie oft x509 PEM-Text parst (PemConverter.decode) und Ketten baut (buildToAnchor), per Attrappe.
async function zaehleX509(schritt) {
  const { PemConverter, X509ChainBuilder } = await x509;
  const echt = { decode: PemConverter.decode, bauen: X509ChainBuilder.prototype.buildToAnchor };
  const zahl = { decode: 0, bauen: 0 };
  PemConverter.decode = function (...a) { zahl.decode++; return echt.decode.apply(this, a); };
  X509ChainBuilder.prototype.buildToAnchor = function (...a) { zahl.bauen++; return echt.bauen.apply(this, a); };
  try {
    zahl.ergebnis = await schritt();
  } finally {
    PemConverter.decode = echt.decode;
    X509ChainBuilder.prototype.buildToAnchor = echt.bauen;
  }
  return zahl;
}

// Attrappe für den Speicher des Durable Objects (in index.js: Postfach.ketteLesen / ketteMerken).
function fakeAblage() {
  return { daten: new Map(), gemerkt: [],
    async lies(k) { return this.daten.get(k); },
    async merke(k, w) { this.gemerkt.push(k); this.daten.set(k, w); } };
}

const STUNDE = 3_600_000;
const spaeter = (ms) => new Date(JETZT.getTime() + ms);

test("zweiter Aufruf mit derselben Kette parst kein x509, Signatur und Zeitstempel werden trotzdem geprüft", async () => {
  const mit = await erzeugeTestCa();
  const erst = await zaehleX509(() => pruefe({ mit }));
  assert.equal(erst.ergebnis.ok, true);
  assert.ok(erst.decode > 0 && erst.bauen === 1, "erster Aufruf prüft voll");
  const zweit = await zaehleX509(() => pruefe({ mit }));
  assert.deepEqual(zweit, { decode: 0, bauen: 0, ergebnis: { ok: true, kette: "isolate", geholt: [URL_OK] } });
  const fremd = await (await erzeugeTestCa()).signiere(anfrage());
  const falsch = await zaehleX509(() => pruefe({ mit, signatur: fremd }));
  assert.deepEqual([falsch.decode, ...abgelehnt(falsch.ergebnis)], [0, false, "Signatur falsch"]);
  const alt = await zaehleX509(() => pruefe({ mit, rohtext: anfrage({ zeit: vor(151) }) }));
  assert.deepEqual(abgelehnt(alt.ergebnis), [false, "Zeitstempel außerhalb 150 s"]);
  const url = await zaehleX509(() => pruefe({ mit, url: "https://s3.amazonaws.com/boese/echo-api-cert.pem" }));
  assert.deepEqual(abgelehnt(url.ergebnis), [false, "Ketten-URL ungültig"]);
});

test("kaltes Isolate: Prüfergebnis aus dem Speicher des Postfachs, ohne x509", async () => {
  const mit = await erzeugeTestCa();
  const ablage = fakeAblage();
  assert.equal((await pruefe({ mit, ablage })).ok, true);
  assert.equal(ablage.gemerkt.length, 1);
  const [wert] = ablage.daten.values();
  assert.deepEqual(Object.keys(wert).sort(), ["bis", "spki", "von"]);
  assert.ok(wert.spki instanceof ArrayBuffer);
  kettenCache.clear(); // wie ein frisches Isolate
  const kalt = await zaehleX509(() => pruefe({ mit, ablage }));
  assert.deepEqual([kalt.decode, kalt.bauen, kalt.ergebnis.ok], [0, 0, true]);
  assert.equal(ablage.gemerkt.length, 1, "Treffer aus dem Speicher wird nicht erneut geschrieben");
  kettenCache.clear();
  const ohneAblage = await zaehleX509(() => pruefe({ mit }));
  assert.ok(ohneAblage.bauen === 1 && ohneAblage.ergebnis.ok, "ohne Speicher wieder voll geprüft");
});

test("Schlüssel ist nie die URL allein: eine andere Kette unter derselben URL wird neu geprüft", async () => {
  const mit = await erzeugeTestCa();
  const ablage = fakeAblage();
  assert.equal((await pruefe({ mit, ablage })).ok, true);
  const fremd = await erzeugeTestCa(); // gleiche URL, gleiche Wurzeln, aber andere Kette
  const r = await zaehleX509(() => pruefe({ mit: fremd, wurzeln: [mit.wurzelPem], ablage }));
  assert.deepEqual([r.bauen, ...abgelehnt(r.ergebnis), r.ergebnis.geholt], [1, false, "Kette nicht vertrauenswürdig", [URL_OK]]);
  // dieselbe Kette mit anderer Wurzelmenge ist ebenfalls ein neuer Schlüssel
  const andere = await zaehleX509(() => pruefe({ mit, wurzeln: [fremd.wurzelPem], ablage }));
  assert.deepEqual([andere.bauen, ...abgelehnt(andere.ergebnis)], [1, false, "Kette nicht vertrauenswürdig"]);
});

test("abgelaufenes Zeitfenster wird abgelehnt, auch aus dem Zwischenspeicher und aus dem Postfach", async () => {
  // Das Zwischenzertifikat läuft vor dem Blatt ab: das Fenster ist die Schnittmenge über die ganze Kette.
  const mit = await mitZwischen([{ ca: true, nichtNach: spaeter(STUNDE) }]);
  const ablage = fakeAblage();
  assert.equal((await pruefe({ mit, ablage })).ok, true);
  const nachher = spaeter(2 * STUNDE);
  const args = { mit, ablage, jetzt: nachher, rohtext: anfrage({ zeit: nachher }) };
  const warm = await zaehleX509(() => pruefe(args));
  assert.deepEqual([warm.decode, ...abgelehnt(warm.ergebnis)], [0, false, "Zertifikat zeitlich ungültig"]);
  kettenCache.clear();
  const kalt = await zaehleX509(() => pruefe(args));
  assert.deepEqual([kalt.decode, ...abgelehnt(kalt.ergebnis)], [0, false, "Zertifikat zeitlich ungültig"]);
  // vor dem Beginn ebenso (Blatt erst ab JETZT - 1 h gültig)
  const jung = await erzeugeTestCa({ nichtVor: vor(3600) });
  assert.equal((await pruefe({ mit: jung })).ok, true);
  const frueher = vor(7200);
  const r = await pruefe({ mit: jung, jetzt: frueher, rohtext: anfrage({ zeit: frueher }) });
  assert.deepEqual(abgelehnt(r), [false, "Zertifikat zeitlich ungültig"]);
});

test("nur Erfolge werden gemerkt, höchstens 4 Ketten im Isolate", async () => {
  const ablage = fakeAblage();
  kettenCache.clear();
  const fremd = await erzeugeTestCa();
  assert.equal((await pruefe({ wurzeln: [fremd.wurzelPem], ablage })).ok, false);
  assert.equal((await pruefe({ mit: await erzeugeTestCa({ nichtNach: vor(1) }), ablage })).ok, false);
  assert.equal((await pruefe({ signatur: "%%%", ablage })).ok, false); // Kette gut, Signatur kaputt
  assert.deepEqual(ablage.gemerkt.length, 1, "nur die gute Kette aus dem letzten Fall");
  assert.equal(kettenCache.size, 1);
  for (let i = 0; i < 5; i++) assert.equal((await pruefe({ mit: await erzeugeTestCa() })).ok, true);
  assert.equal(kettenCache.size, 4);
});

test("Wurzeln werden je Isolate nur einmal geparst, auch vorab beim Modulstart", async () => {
  const wurzel = await erzeugeZertifikat({ name: "W1", ca: true });
  const blatt = (n) => erzeugeZertifikat({ name: n, aussteller: wurzel, san: SAN });
  const mit = (b) => ({ wurzelPem: wurzel.pem, blattPem: b.pem, signiere: b.signiere });
  const [b1, b2] = [await blatt("B1"), await blatt("B2")];
  const erst = await zaehleX509(() => pruefe({ mit: mit(b1) }));
  assert.deepEqual([erst.decode, erst.ergebnis.ok], [2, true], "Kette und Wurzel");
  const zweit = await zaehleX509(() => pruefe({ mit: mit(b2) }));
  assert.deepEqual([zweit.decode, zweit.ergebnis.ok], [1, true], "nur die neue Kette");
  const vorab = await erzeugeZertifikat({ name: "W2", ca: true });
  await wurzelnVorbereiten([vorab.pem]);
  const b3 = await erzeugeZertifikat({ name: "B3", aussteller: vorab, san: SAN });
  const dritt = await zaehleX509(() => pruefe({ mit: { wurzelPem: vorab.pem, blattPem: b3.pem, signiere: b3.signiere } }));
  assert.deepEqual([dritt.decode, dritt.ergebnis.ok], [1, true], "Wurzel schon vorab geparst");
  await wurzelnVorbereiten(["kein pem"]); // wirft nicht
  assert.deepEqual(abgelehnt(await pruefe({ wurzeln: ["kein pem"] })), [false, "Wurzeln unlesbar"]);
});

test("kaputter oder unerreichbarer Speicher des Postfachs führt zur vollen Prüfung, nie zur Annahme", async () => {
  const mit = await erzeugeTestCa();
  kettenCache.clear();
  const kaputt = { async lies() { return { spki: new ArrayBuffer(3), von: 0, bis: Infinity }; }, async merke() {} };
  const r1 = await zaehleX509(() => pruefe({ mit, ablage: kaputt }));
  assert.deepEqual([r1.bauen, r1.ergebnis.ok], [1, true]);
  kettenCache.clear();
  const weg = { async lies() { throw new Error("weg"); }, async merke() { throw new Error("weg"); } };
  const r2 = await zaehleX509(() => pruefe({ mit, ablage: weg }));
  assert.deepEqual([r2.bauen, r2.ergebnis.ok], [1, true]);
  // ein fremder Schlüssel im Speicher macht eine Signatur nicht gültig
  kettenCache.clear();
  const andere = await erzeugeTestCa();
  const { X509Certificate } = await x509;
  const spki = new X509Certificate(andere.blattPem).publicKey.rawData;
  const falsch = { async lies() { return { spki, von: 0, bis: Infinity }; }, async merke() {} };
  assert.deepEqual(abgelehnt(await pruefe({ mit, ablage: falsch })), [false, "Signatur falsch"]);
});
