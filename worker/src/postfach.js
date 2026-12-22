// Postfach: das eine Durable Object, an dem der Pi per WebSocket hängt (Vertrag V4).
// Die Logik steht in PostfachKern (reines JS, läuft unter node --test); Postfach ist die dünne Hülle.
import { DurableObject } from "cloudflare:workers";

export const MIN_SCHLUESSEL = 32; // kürzere PI_SCHLUESSEL gelten als nicht gesetzt
export const MAX_KETTEN = 4; // gemerkte Prüfergebnisse der Alexa-Signatur (signatur.js), das älteste fällt heraus
const OFFEN = 1; // WebSocket.readyState OPEN

/** Vergleicht zwei Texte in konstanter Zeit; die Laufzeit hängt nur von der Länge von `soll` ab. */
export function gleichKonstant(ist, soll) {
  const a = new TextEncoder().encode(ist);
  const b = new TextEncoder().encode(soll);
  let unterschied = a.length ^ b.length;
  for (let i = 0; i < b.length; i++) unterschied |= (a[i] ?? 0) ^ b[i];
  return unterschied === 0;
}

/** true nur bei genau "Authorization: Bearer <PI_SCHLUESSEL>". Fehlt der Schlüssel im env, ist alles gesperrt. */
export function zugangErlaubt(request, env) {
  const soll = env.PI_SCHLUESSEL;
  if (typeof soll !== "string" || soll.length < MIN_SCHLUESSEL) {
    console.error(`PI_SCHLUESSEL fehlt oder ist kürzer als ${MIN_SCHLUESSEL} Zeichen: Pi-Zugang gesperrt`);
    return false;
  }
  return gleichKonstant(request.headers.get("Authorization") ?? "", `Bearer ${soll}`);
}

/** Das eine Postfach (für die Route /pi und später für Alexa). */
export const postfachVon = (env) => env.POSTFACH.getByName("pi");

export class PostfachKern {
  offen = new Map(); // id -> Set der Wartenden

  /**
   * Schickt `nachricht` an den Pi und wartet auf die Antwort mit derselben id.
   * @param {(text: string) => void | null} senden  null, wenn kein Pi verbunden ist
   * @returns {Promise<{ok: true, antwort: object} | {ok: false, grund: "kein_pi" | "zeit"}>}
   */
  async befehl(nachricht, wartezeitMs, senden) {
    const id = nachricht?.id;
    if (typeof id !== "string" || id === "") throw new TypeError("befehl braucht eine id (Text)");
    if (!senden) return { ok: false, grund: "kein_pi" };
    if (!this.offen.has(id)) { // gleiche id läuft schon: nicht doppelt an den Pi schicken
      try {
        senden(JSON.stringify(nachricht));
      } catch {
        return { ok: false, grund: "kein_pi" };
      }
      this.offen.set(id, new Set());
    }
    const wartende = this.offen.get(id);
    return new Promise((aufloesen) => {
      const fertig = (ergebnis) => {
        clearTimeout(uhr);
        wartende.delete(fertig);
        if (wartende.size === 0 && this.offen.get(id) === wartende) this.offen.delete(id);
        aufloesen(ergebnis);
      };
      const uhr = setTimeout(() => fertig({ ok: false, grund: "zeit" }), wartezeitMs);
      wartende.add(fertig);
    });
  }

  /** Nimmt eine Nachricht vom Pi an; alles, was keine gültige V4-Antwort ist, wird ignoriert. */
  nimmAntwort(text) {
    if (typeof text !== "string") return;
    let a;
    try {
      a = JSON.parse(text);
    } catch {
      return;
    }
    if (a?.typ !== "antwort" || typeof a.id !== "string" || typeof a.sprache !== "string" || typeof a.ende !== "boolean") return;
    for (const fertig of this.offen.get(a.id) ?? []) fertig({ ok: true, antwort: a });
  }
}

export class Postfach extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    // Offene Befehle leben nur im Speicher. Ihr setTimeout verhindert den Ruhezustand (Hibernation),
    // solange gewartet wird; danach darf der Speicher verloren gehen.
    this.kern = new PostfachKern();
    ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair("ping", "pong"));
  }

  // Nur über die Route /pi erreichbar, nach der Schlüsselprüfung in index.js.
  async fetch() {
    for (const alt of this.ctx.getWebSockets()) { // immer nur ein Pi: die neueste Verbindung gewinnt
      try {
        alt.close(1000, "neue Verbindung");
      } catch { /* schon geschlossen */ }
    }
    const [client, server] = Object.values(new WebSocketPair());
    this.ctx.acceptWebSocket(server);
    return new Response(null, { status: 101, webSocket: client });
  }

  webSocketMessage(ws, nachricht) {
    this.kern.nimmAntwort(nachricht);
  }

  // Den Abschluss beim Schließen erledigt die Laufzeit selbst (web_socket_auto_reply_to_close ab 2026-04-07).

  befehl(nachricht, wartezeitMs) {
    const pi = this.ctx.getWebSockets().findLast((ws) => ws.readyState === OFFEN);
    return this.kern.befehl(nachricht, wartezeitMs, pi ? (text) => pi.send(text) : null);
  }

  // Dauerhafter Speicher für geprüfte Alexa-Zertifikatsketten (Ruling A1.12-R1): kalte Isolates brauchen
  // dann kein x509. Nur index.js schreibt hierher, und nur nach einer erfolgreichen vollen Prüfung.
  async ketteLesen(schluessel) {
    return (await this.ctx.storage.get("ketten"))?.get(schluessel);
  }

  async ketteMerken(schluessel, wert) {
    const ketten = (await this.ctx.storage.get("ketten")) ?? new Map();
    ketten.delete(schluessel);
    ketten.set(schluessel, wert);
    while (ketten.size > MAX_KETTEN) ketten.delete(ketten.keys().next().value);
    await this.ctx.storage.put("ketten", ketten);
  }
}
