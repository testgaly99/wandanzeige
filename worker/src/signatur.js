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

/**
 * @param {{kopfzeilen: Headers, rohtext: string, jetzt: Date, holeKette: (url: string) => Promise<string>,
 *          wurzeln: string[], skillId: string}} teile  rohtext = Body genau wie empfangen; wurzeln = PEM-Texte
 * @returns {Promise<{ok: boolean, grund?: string}>}
 */
export async function pruefeAlexaAnfrage(teile) {
  try {
    const grund = await findeFehler(teile);
    return grund ? { ok: false, grund } : { ok: true };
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

async function findeFehler({ kopfzeilen, rohtext, jetzt, holeKette, wurzeln, skillId }) {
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

  const {
    PemConverter,
    X509Certificate,
    X509ChainBuilder,
    SubjectAlternativeNameExtension,
    BasicConstraintsExtension,
    KeyUsagesExtension,
    KeyUsageFlags,
  } = await x509;
  let pem;
  try {
    pem = await holeKette(url);
  } catch {
    return "Kette nicht ladbar";
  }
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

  // buildToAnchor prüft nur Namen und Signaturen; Zeiten und CA-Rechte prüft die Schleife danach.
  // shortcut: keine Prüfung von Name Constraints, Policies, Sperrlisten und unbekannten kritischen Erweiterungen;
  // nachrüsten, falls die Kette einmal nicht mehr nur aus Amazons festem Bucket (/echo.api/) kommt.
  let pfad;
  try {
    const anker = wurzeln.map((p) => new X509Certificate(p));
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

  try {
    const schluessel = await blatt.publicKey.export(RSA_SHA256, ["verify"]);
    const bytes = Uint8Array.from(atob(signatur), (c) => c.charCodeAt(0));
    if (await crypto.subtle.verify(RSA_SHA256, schluessel, bytes, new TextEncoder().encode(rohtext))) return null;
  } catch {
    // kaputtes Base64 oder kein RSA-Schlüssel
  }
  return "Signatur falsch";
}
