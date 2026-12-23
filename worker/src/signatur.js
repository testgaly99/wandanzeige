// Prüft, ob eine Anfrage wirklich von Alexa kommt. Regeln aus der Amazon-Doku
// „Host a Custom Skill as a Web Service“, Abschnitt „Manually verify that the request was sent by Alexa“.
// Im Zweifel wird abgelehnt: Jede Ausnahme endet als {ok: false}.

// shortcut: @peculiar/x509 lädt tsyringe, das beim Import Reflect.getMetadata verlangt; ohne Decorator-Metadaten
// reicht ein leerer Stub. Darum wird x509 dynamisch geladen (nach dem Stub) und nirgends sonst statisch importiert.
// Sauberer wäre das Paket reflect-metadata, falls einmal ein weiteres Paket erlaubt wird.
Reflect.getMetadata ??= () => undefined;
Reflect.getOwnMetadata ??= () => undefined;
export const x509 = import("@peculiar/x509");

const SAN = "echo-api.amazon.com";
const TOLERANZ_MS = 150_000;
const RSA_SHA256 = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };
const MAX_KETTEN = 4; // gemerkte Prüfergebnisse je Isolate (Gleiches gilt im Postfach)

// Zwischenspeicher (Ruling A1.12-R1), damit die x509-Prüfung nicht bei jeder Anfrage die 10 ms CPU reißt.
// Gemerkt wird nur, was zeitunabhängig aus (Ketten-PEM, Wurzeln) folgt, und nur bei Erfolg.
// Je Anfrage bleiben Pflicht: URL, Signature-256, JSON, Zeitstempel, Skill-ID, Wurzeln, Abruf, Zeitfenster, Signatur.
const geparsteWurzeln = new Map(); // Wurzel-PEM -> Promise<X509Certificate>
export const kettenCache = new Map(); // SHA-256(Kette + Wurzeln) -> {schluessel: CryptoKey, von, bis}

/** Parst Wurzeln einmal je Isolate; index.js ruft das beim Modulstart für WURZELN auf. Wirft nie. */
export const wurzelnVorbereiten = (pems) => wurzelZerts(pems).catch(() => {});

function wurzelZerts(pems) {
  return Promise.all(pems.map((pem) => {
    if (!geparsteWurzeln.has(pem)) {
      const zert = x509.then(({ X509Certificate }) => new X509Certificate(pem));
      zert.catch(() => {}); // ausgewertet wird beim Warten darauf
      geparsteWurzeln.set(pem, zert);
    }
    return geparsteWurzeln.get(pem);
  }));
}

function merke(speicher, schluessel, wert) {
  speicher.delete(schluessel);
  speicher.set(schluessel, wert);
  while (speicher.size > MAX_KETTEN) speicher.delete(speicher.keys().next().value);
}

const spkiSchluessel = (spki) => crypto.subtle.importKey("spki", spki, RSA_SHA256, false, ["verify"]);

async function sha256Hex(text) {
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
  return Array.from(hash, (b) => b.toString(16).padStart(2, "0")).join("");
}

/**
 * @param {{kopfzeilen: Headers, rohtext: string, jetzt: Date, holeKette: (url: string) => Promise<string>,
 *          wurzeln: string[], skillId: string,
 *          ablage?: {lies: (k: string) => Promise<object|undefined>, merke: (k: string, w: object) => Promise<void>}}} teile
 *        rohtext = Body genau wie empfangen; wurzeln = PEM-Texte; ablage = dauerhafter Speicher (Durable Object)
 * @returns {Promise<{ok: boolean, grund?: string, kette?: "isolate"|"ablage"|"voll"}>}
 *          kette (nur bei ok): woher die geprüfte Kette kam, Merker im Isolate, Speicher des Durable Objects oder volle Prüfung
 */
export async function pruefeAlexaAnfrage(teile) {
  try {
    const r = await findeFehler(teile);
    return typeof r === "string" ? { ok: false, grund: r } : { ok: true, kette: r.kette };
  } catch {
    return { ok: false, grund: "Prüfung fehlgeschlagen" };
  }
}

// Normalisiert die Ketten-URL und prüft das Amazon-Format; liefert die URL zum Abrufen oder null.
function kettenUrl(roh) {
  let url;
  try {
    url = new URL(roh); // entfernt Punkt-Segmente, macht Schema und Host klein, lässt :443 weg
  } catch {
    return null;
  }
  url.hash = "";
  url.pathname = url.pathname.replace(/\/{2,}/g, "/");
  const ok =
    url.protocol === "https:" &&
    url.hostname === "s3.amazonaws.com" &&
    url.port === "" &&
    url.pathname.startsWith("/echo.api/") &&
    !url.username &&
    !url.password;
  return ok ? url.href : null;
}

async function findeFehler({ kopfzeilen, rohtext, jetzt, holeKette, wurzeln, skillId, ablage }) {
  const url = kettenUrl(kopfzeilen.get("SignatureCertChainUrl"));
  if (!url) return "Ketten-URL ungültig";
  const signatur = kopfzeilen.get("Signature-256");
  if (!signatur) return "Signature-256 fehlt";

  let body;
  try {
    body = JSON.parse(rohtext);
  } catch {
    return "Body ist kein JSON";
  }
  // Vergleiche positiv formuliert und negiert, damit NaN (kaputte Zeit) zur Ablehnung führt.
  const ms = jetzt.getTime();
  const zeit = body?.request?.timestamp;
  if (typeof zeit !== "string" || !(Math.abs(ms - Date.parse(zeit)) <= TOLERANZ_MS)) {
    return "Zeitstempel außerhalb 150 s";
  }
  const ids = [body.context?.System?.application?.applicationId];
  if (body.session) ids.push(body.session.application?.applicationId);
  if (!skillId || ids.some((id) => id !== skillId)) return "fremde Skill-ID";
  if (!wurzeln?.length) return "keine Wurzeln";

  let pem;
  try {
    pem = await holeKette(url);
  } catch {
    return "Kette nicht ladbar";
  }
  if (typeof pem !== "string") return "Kette unlesbar";

  // Schlüssel: genauer Ketten-Text plus Wurzelmenge, nie die URL allein (Doku: „resilient to different URLs
  // with different content“). JSON trennt die Teile eindeutig.
  const schluessel = await sha256Hex(JSON.stringify([pem, wurzeln]));
  let herkunft = "isolate";
  let kette = kettenCache.get(schluessel);
  if (!kette) {
    herkunft = "ablage";
    kette = await ausAblage(ablage, schluessel);
  }
  if (!kette) {
    herkunft = "voll";
    const ergebnis = await pruefeKette(pem, wurzeln, ms);
    if (typeof ergebnis === "string") return ergebnis;
    kette = ergebnis.kette;
    try {
      await ablage?.merke(schluessel, ergebnis.ablage);
    } catch { /* nicht gemerkt: das nächste kalte Isolate prüft eben voll */ }
  }
  merke(kettenCache, schluessel, kette);
  if (!(kette.von <= ms && ms <= kette.bis)) return "Zertifikat zeitlich ungültig";

  try {
    const bytes = Uint8Array.from(atob(signatur), (c) => c.charCodeAt(0));
    if (await crypto.subtle.verify(RSA_SHA256, kette.schluessel, bytes, new TextEncoder().encode(rohtext))) return { kette: herkunft };
  } catch {
    // kaputtes Base64
  }
  return "Signatur falsch";
}

// Gemerktes Prüfergebnis aus dem Durable Object; alles Kaputte zählt als nicht gemerkt (volle Prüfung).
async function ausAblage(ablage, schluessel) {
  try {
    const w = await ablage?.lies(schluessel);
    if (!w || typeof w.von !== "number" || typeof w.bis !== "number") return null;
    return { schluessel: await spkiSchluessel(w.spki), von: w.von, bis: w.bis };
  } catch {
    return null;
  }
}

// Volle Prüfung mit x509. Liefert einen Ablehnungsgrund oder den Blatt-Schlüssel mit der Schnittmenge
// der Zeitfenster aller Zertifikate im Pfad (Blatt bis Anker).
async function pruefeKette(pem, wurzeln, ms) {
  const {
    PemConverter,
    X509Certificate,
    X509ChainBuilder,
    SubjectAlternativeNameExtension,
    BasicConstraintsExtension,
    KeyUsagesExtension,
    KeyUsageFlags,
  } = await x509;
  let kette;
  try {
    kette = PemConverter.decode(pem).map((der) => new X509Certificate(der));
  } catch {
    return "Kette unlesbar";
  }
  if (!kette.length) return "Kette unlesbar";

  const gueltig = (z) => z.notBefore.getTime() <= ms && ms <= z.notAfter.getTime();
  const [blatt, ...rest] = kette; // laut Doku steht das Amazon-Signaturzertifikat zuerst
  if (!gueltig(blatt)) return "Zertifikat zeitlich ungültig";
  const san = blatt.getExtension(SubjectAlternativeNameExtension);
  if (!san?.names.items.some((n) => n.type === "dns" && n.value.toLowerCase() === SAN)) {
    return "SAN echo-api.amazon.com fehlt";
  }

  let anker;
  try {
    anker = await wurzelZerts(wurzeln);
  } catch {
    return "Wurzeln unlesbar";
  }
  // buildToAnchor prüft nur Namen und Signaturen; Zeiten und CA-Rechte prüft die Schleife danach.
  // shortcut: keine Prüfung von Name Constraints, Policies, Sperrlisten und unbekannten kritischen Erweiterungen;
  // nachrüsten, falls die Kette einmal nicht mehr nur aus Amazons festem Bucket (/echo.api/) kommt.
  let pfad;
  try {
    pfad = await new X509ChainBuilder({ certificates: rest }).buildToAnchor(blatt, { trustAnchors: anker });
  } catch {
    return "Kette nicht vertrauenswürdig";
  }
  for (const [i, z] of pfad.entries()) {
    if (i === 0) continue; // das Blatt ist oben schon geprüft
    if (!gueltig(z)) return "Kette: Zertifikat zeitlich ungültig";
    const bc = z.getExtension(BasicConstraintsExtension);
    const ku = z.getExtension(KeyUsagesExtension);
    // pathLength zählt die Zwischenzertifikate unterhalb von z ohne das Blatt, also i - 1.
    const darf =
      bc?.ca === true &&
      (bc.pathLength === undefined || i - 1 <= bc.pathLength) &&
      (!ku || (ku.usages & KeyUsageFlags.keyCertSign) !== 0);
    if (!darf) return "Kette: Aussteller darf nicht signieren";
  }

  const spki = blatt.publicKey.rawData;
  let schluessel;
  try {
    schluessel = await spkiSchluessel(spki);
  } catch {
    return "Signatur falsch"; // kein RSA-Schlüssel
  }
  const von = Math.max(...pfad.map((z) => z.notBefore.getTime()));
  const bis = Math.min(...pfad.map((z) => z.notAfter.getTime()));
  return { kette: { schluessel, von, bis }, ablage: { spki, von, bis } };
}
