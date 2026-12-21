// Test-CA für die Signaturprüfung: erzeugt Wurzel, Blatt und Signaturen wie Alexa, ganz ohne Netz.
// Genutzt von signatur.test.js, A2.2 und dem Simulator. Nur für Tests, nie im Betrieb.
import { x509 } from "../src/signatur.js";

const RSA = {
  name: "RSASSA-PKCS1-v1_5",
  hash: "SHA-256",
  publicExponent: new Uint8Array([1, 0, 1]),
  modulusLength: 2048,
};
// Feste Laufzeit, damit Tests mit festem `jetzt` nicht mit dem Kalender veralten.
const VON = new Date("2025-01-01T00:00:00Z");
const BIS = new Date("2045-01-01T00:00:00Z");

/**
 * Erzeugt ein Test-Zertifikat mit frischem RSA-Schlüssel. Ohne `aussteller` selbstsigniert.
 * `nutzung` ist ein KeyUsageFlags-Wert (ohne Angabe keine KeyUsage-Erweiterung).
 * Liefert {zert, pem, schluessel, signiere(rohtext) -> Promise<Base64>}.
 */
export async function erzeugeZertifikat({
  name,
  aussteller,
  ca = false,
  pfadLaenge,
  nutzung,
  san,
  nichtVor = VON,
  nichtNach = BIS,
}) {
  const { X509CertificateGenerator, BasicConstraintsExtension, KeyUsagesExtension, SubjectAlternativeNameExtension } =
    await x509;
  const schluessel = await crypto.subtle.generateKey(RSA, true, ["sign", "verify"]);
  const extensions = [new BasicConstraintsExtension(ca, pfadLaenge, true)];
  if (nutzung !== undefined) extensions.push(new KeyUsagesExtension(nutzung, true));
  if (san) extensions.push(new SubjectAlternativeNameExtension([{ type: "dns", value: san }]));
  const zert = await X509CertificateGenerator.create({
    subject: `CN=${name}`,
    issuer: aussteller ? aussteller.zert.subject : `CN=${name}`,
    publicKey: schluessel.publicKey,
    signingKey: aussteller ? aussteller.schluessel.privateKey : schluessel.privateKey,
    notBefore: nichtVor,
    notAfter: nichtNach,
    signingAlgorithm: RSA,
    extensions,
  });
  const signiere = async (rohtext) => {
    const sig = await crypto.subtle.sign(RSA, schluessel.privateKey, new TextEncoder().encode(rohtext));
    return btoa(String.fromCharCode(...new Uint8Array(sig)));
  };
  return { zert, pem: zert.toString("pem"), schluessel, signiere };
}

/**
 * Wurzel plus Blatt (direkt von der Wurzel signiert, SAN `echo-api.amazon.com`).
 * `holeKette` liefert im Test `blattPem`, `wurzeln` ist `[wurzelPem]`.
 * `signiere(rohtext)` liefert den Wert für die Kopfzeile `Signature-256` (Promise).
 * Optionen nur für Fehlerfälle: anderer SAN (leer = keiner) und Laufzeit des Blatts.
 */
export async function erzeugeTestCa({ san = "echo-api.amazon.com", nichtVor, nichtNach } = {}) {
  const wurzel = await erzeugeZertifikat({ name: "Test-Wurzel", ca: true });
  const blatt = await erzeugeZertifikat({ name: "Test-Blatt", aussteller: wurzel, san, nichtVor, nichtNach });
  return { wurzelPem: wurzel.pem, blattPem: blatt.pem, signiere: blatt.signiere, wurzel, blatt };
}
