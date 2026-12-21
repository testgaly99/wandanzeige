// Einstieg des Workers. Route /pi: der Pi verbindet sich per WebSocket mit dem Postfach (V4).
import { postfachVon, zugangErlaubt } from "./postfach.js";

export { Postfach } from "./postfach.js";

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    if (pathname === "/pi") return piVerbindung(request, env);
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
