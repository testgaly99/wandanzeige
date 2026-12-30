// Alexa-Seite des Workers: Auszug aus der Anfrage (ohne IDs), Antwortformat, Abruf der Zertifikatskette.
// Feldnamen laut Amazon-Doku „Request Types Reference“ und „Request and Response JSON Reference“.

// Slots mit Amazon-Typ (AMAZON.TIME, .DATE, .NUMBER, .SearchQuery) liefern immer das gesprochene slot.value.
// Ein Test gleicht die Liste mit skill/interaktionsmodell.de-DE.json ab.
export const AMAZON_SLOTS = new Set([
  "RouteFrage.zeit", "RouteFrage.datum", "RouteFrageSuche.suche", "Warnung.zeit", "Pause.bis", "Pause.nur_am", "Auswahl.nummer",
]);

// Kanonwert eines eigenen Slot-Typs: der beste Treffer der Autorität mit ER_SUCCESS_MATCH.
const kanon = (slot) =>
  slot.resolutions?.resolutionsPerAuthority?.find((a) => a?.status?.code === "ER_SUCCESS_MATCH")?.values?.[0]?.value?.name;

/**
 * Nur das, was der Pi braucht (Vertrag V4); userId, deviceId, Sitzung und requestId bleiben draußen.
 * Slots ohne Wert fehlen im Ergebnis.
 * @returns {{anfrage_typ: string, intent: string | null, slots: Record<string, string>}}
 */
export function auszug(anfrage) {
  const r = anfrage?.request ?? {};
  const intent = r.intent?.name ?? null;
  const slots = {};
  for (const [name, slot] of Object.entries(r.intent?.slots ?? {})) {
    const gesagt = slot?.value;
    if (typeof gesagt !== "string" || gesagt === "") continue; // Slot ohne Wert
    const k = AMAZON_SLOTS.has(`${intent}.${name}`) ? undefined : kanon(slot);
    slots[name] = typeof k === "string" && k !== "" ? k : gesagt;
  }
  return { anfrage_typ: r.type, intent, slots };
}

/** Antwort an Alexa. Ohne Text keine Sprachausgabe: outputSpeech ist laut Doku nicht Pflicht, leerer Text schon fraglich. */
export function baueAntwort(text, { ende }) {
  const response = text ? { outputSpeech: { type: "PlainText", text } } : {};
  return { version: "1.0", response: { ...response, shouldEndSession: ende } };
}

/** Holt die Zertifikatskette von der schon geprüften URL; folgt keiner Weiterleitung (Prüfer A1.12, M6). */
export async function holeKette(url) {
  const antwort = await fetch(url, { redirect: "manual" });
  if (!antwort.ok) throw new Error(`Kette: HTTP ${antwort.status}`);
  return antwort.text();
}
