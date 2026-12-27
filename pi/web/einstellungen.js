"use strict";
// Einstellungsseite: eine Seite je Thema, "Speichern" schickt nur geänderte Schlüssel (V5).
// Geheimnisse werden nie angezeigt, nur "gesetzt"/"leer"; die Eingabefelder bleiben immer leer.

const inhalt = document.getElementById("inhalt");
const zurueck = document.getElementById("zurueck");
const EIGENE = ["value", "checked", "hidden", "disabled", "className"];
let zustand = null;       // {einstellungen, geheimnisse}
let naechsteMeldung = ""; // Text für die nächste gezeichnete Seite
let zaehler = 0;

function h(tag, attr = {}, ...kinder) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attr)) {
    if (v === false || v == null) continue;
    if (k === "on") for (const [ev, f] of Object.entries(v)) e.addEventListener(ev, f);
    else if (k === "text") e.textContent = v;
    else if (k === "type" || EIGENE.includes(k)) e[k] = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  e.append(...kinder.flat().filter(k => k != null && k !== false));
  return e;
}
const neueId = p => `${p}-${++zaehler}`;
const kopie = x => JSON.parse(JSON.stringify(x));
// die Reihenfolge der Schlüssel zählt nicht: der ESP32 liefert sie beliebig
const geordnet = (_, v) => (v && typeof v === "object" && !Array.isArray(v) ? Object.fromEntries(Object.entries(v).sort()) : v);
const gleich = (a, b) => JSON.stringify(a, geordnet) === JSON.stringify(b, geordnet);
const AM_ESP32 = document.documentElement.dataset.geraet === "esp32"; // so kennzeichnet aufspielen.py die Seite; gilt auch vor der Anmeldung
const PORT = location.port ? `:${location.port}` : "";
const zahlOderNull = t => (t.trim() === "" ? null : Number(t));

async function api(pfad, methode = "GET", body) {
  let r;
  try {
    r = await fetch(pfad, {
      method: methode, headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw { status: 0, text: "Keine Verbindung zur Wandanzeige. Bist du im Heim-WLAN?" };
  }
  let daten = null;
  if (r.status !== 204) { try { daten = await r.json(); } catch { /* keine JSON-Antwort */ } }
  if (!r.ok) throw { status: r.status, text: (daten && daten.fehler) || "Das hat nicht geklappt. Bitte noch einmal versuchen." };
  return daten;
}

function zeitText(x) {
  if (!x) return "noch nie";
  const d = new Date(x);
  return isNaN(d) ? String(x) : d.toLocaleString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

// ---------- Bausteine ----------
function feld(key, beschriftung, eingabe, hinweis) {
  const id = eingabe.id || (eingabe.id = neueId("f"));
  const fehlerId = neueId("fehler");
  const hinweisId = hinweis ? neueId("hinweis") : null;
  eingabe.setAttribute("data-key", key);
  eingabe.name = key;
  eingabe.setAttribute("aria-describedby", hinweisId ? `${hinweisId} ${fehlerId}` : fehlerId);
  return h("div", { className: "feld", "data-feld": key },
    h("label", { for: id, text: beschriftung }),
    hinweis ? h("div", { className: "hinweis", id: hinweisId, text: hinweis }) : null,
    eingabe,
    h("div", { className: "fehler", id: fehlerId, role: "alert" }));
}

function schalter(beschriftung, an, aria) {
  const id = neueId("s");
  const eingabe = h("input", { type: "checkbox", id, className: "schalter", role: "switch", checked: !!an, "aria-label": aria });
  return { knoten: h("div", { className: "zeile" }, h("label", { for: id, text: beschriftung }), eingabe), eingabe };
}

function geheimFeld(name, beschriftung, z, hinweis) {
  const gesetzt = z.geheimnisse[name] === "gesetzt";
  const id = neueId("g");
  const fehlerId = neueId("fehler");
  const hinweisId = hinweis ? neueId("hinweis") : null;
  const eingabe = h("input", {
    type: "password", id, name, autocomplete: "new-password", value: "", hidden: gesetzt, "data-geheimnis": name,
    "data-key": name, "aria-describedby": hinweisId ? `${hinweisId} ${fehlerId}` : fehlerId,
  });
  const knopf = gesetzt ? h("button", {
    type: "button", text: "Ersetzen", "data-ersetzen": name, "aria-label": `${beschriftung} ersetzen`,
    on: { click: () => { eingabe.hidden = false; knopf.hidden = true; eingabe.focus(); } },
  }) : null;
  return h("div", { className: "feld", "data-feld": name },
    h("label", { for: id, text: beschriftung }),
    hinweis ? h("div", { className: "hinweis", id: hinweisId, text: hinweis }) : null,
    h("div", { className: "reihe" },
      h("span", { className: "geheim-status", "data-geheimnis-status": name, text: gesetzt ? "gesetzt" : "leer" }), knopf),
    eingabe,
    h("div", { className: "fehler", id: fehlerId, role: "alert" }));
}

function ortsuche(beschriftung, wahl) {
  const id = neueId("ort");
  const eingabe = h("input", { type: "search", id, autocomplete: "off", enterkeyhint: "search" });
  const meldung = h("p", { className: "suchmeldung", "aria-live": "polite" });
  const liste = h("ul", { className: "treffer" });
  async function suche() {
    liste.replaceChildren(); meldung.textContent = "";
    const q = eingabe.value.trim();
    if (q.length < 2) { meldung.textContent = "Bitte mindestens 2 Buchstaben eintippen."; return; }
    try {
      const orte = await api("/api/ortssuche?q=" + encodeURIComponent(q));
      if (!orte.length) { meldung.textContent = "Nichts gefunden."; return; }
      for (const o of orte) {
        liste.append(h("li", {}, h("button", {
          type: "button", text: o.name,
          on: { click: () => { if (wahl(o) !== false) { liste.replaceChildren(); eingabe.value = ""; meldung.textContent = ""; } } },
        })));
      }
    } catch (x) { meldung.textContent = x.text; }
  }
  eingabe.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); suche(); } });
  return h("div", { className: "feld" },
    h("label", { for: id, text: beschriftung }),
    h("div", { className: "reihe" }, eingabe, h("button", { type: "button", text: "Suchen", on: { click: suche } })),
    meldung, liste);
}

const nurOrt = o => ({ name: o.name, lat: o.lat, lon: o.lon, stop_id: o.stop_id });

// ---------- Seiten: jede liefert {knoten, werte()} (werte = Einstellungs-Schlüssel dieser Seite) ----------
const WIDGET_NAMEN = { uhr: "Uhr", kalender: "Kalender", todos: "To-dos" };
const GROESSEN = [["klein", "Klein"], ["mittel", "Mittel"], ["gross", "Groß"]];
const TAGE = [["Mo", "Montag"], ["Di", "Dienstag"], ["Mi", "Mittwoch"], ["Do", "Donnerstag"], ["Fr", "Freitag"], ["Sa", "Samstag"], ["So", "Sonntag"]];

function seiteAnzeige(z) {
  const ws = kopie(z.einstellungen.widgets);
  const liste = h("div");
  function zeichne(fokus) {
    liste.replaceChildren(...ws.map((w, i) => {
      const n = WIDGET_NAMEN[w.art] || w.art;
      const { knoten, eingabe } = schalter(n, w.an, `${n} anzeigen`);
      eingabe.addEventListener("change", () => { w.an = eingabe.checked; });
      const groesse = h("select", { "aria-label": `Größe von ${n}`, on: { change: e => { w.groesse = e.target.value; } } },
        GROESSEN.map(([v, t]) => h("option", { value: v, text: t, selected: v === w.groesse })));
      const tausch = d => () => { [ws[i], ws[i + d]] = [ws[i + d], ws[i]]; zeichne(`${i + d}${d < 0 ? "o" : "u"}`); };
      return h("div", { className: "karte" }, knoten, h("div", { className: "reihe" }, groesse,
        h("button", { type: "button", className: "klein", text: "↑", "aria-label": `${n} nach oben`, disabled: i === 0, "data-pf": `${i}o`, on: { click: tausch(-1) } }),
        h("button", { type: "button", className: "klein", text: "↓", "aria-label": `${n} nach unten`, disabled: i === ws.length - 1, "data-pf": `${i}u`, on: { click: tausch(1) } })));
    }));
    if (fokus) (liste.querySelector(`[data-pf="${fokus}"]:not(:disabled)`) || liste.querySelector("select")).focus();
  }
  zeichne();
  return {
    knoten: h("div", { className: "feld", "data-feld": "widgets" },
      h("p", { text: "Was soll die Wandanzeige tagsüber zeigen? Mit den Pfeilen änderst du die Reihenfolge." }),
      liste, h("div", { className: "fehler", role: "alert" })),
    werte: () => ({ widgets: ws.map(w => ({ art: w.art, an: w.an, groesse: w.groesse })) }),
  };
}

function seiteLinien(z) {
  const e = h("input", { type: "text", value: z.einstellungen.linien.join(", "), autocomplete: "off" });
  return {
    knoten: feld("linien", "Linien (mit Komma getrennt)", e, "Diese Linien zeigt die Abfahrtsansicht, zum Beispiel: S9, 999"),
    werte: () => ({ linien: e.value.split(",").map(t => t.trim()).filter(Boolean) }),
  };
}

function seiteWege(z) {
  const e = z.einstellungen;
  const fuss = h("input", { type: "number", inputMode: "numeric", autocomplete: "off", value: String(e.fussweg_min) });
  const vor = h("input", { type: "number", inputMode: "numeric", autocomplete: "off", value: String(e.warnvorlauf_min) });
  const dauern = [
    ["ansicht_abfahrten_min", "Abfahrten auf Zuruf sichtbar (Minuten)", "So lange bleiben die Abfahrten nach deiner Frage stehen."],
    ["ansicht_route_min", "Route ohne neuen Befehl sichtbar (Minuten)", "So lange bleibt eine Route stehen, wenn du nichts mehr dazu sagst."],
    ["route_nach_abfahrt_min", "Route nach der Abfahrt noch sichtbar (Minuten)", "So viele Minuten nach der Abfahrt verschwindet die Route."],
  ].map(([k, text, hinweis]) => [k, text, hinweis, h("input", { type: "number", inputMode: "numeric", autocomplete: "off", value: String(e[k]) })]);
  return {
    knoten: h("div", {},
      feld("fussweg_min", "Minuten zu Fuß bis zum Bahnsteig", fuss, "So früh vor der Abfahrt musst du losgehen."),
      feld("warnvorlauf_min", "Wie viele Minuten vorher warnen?", vor, "Die Warnung kommt, wenn der Zug live so viele Minuten entfernt ist."),
      dauern.map(([k, text, hinweis, eingabe]) => feld(k, text, eingabe, hinweis))),
    werte: () => ({ fussweg_min: zahlOderNull(fuss.value), warnvorlauf_min: zahlOderNull(vor.value),
      ...Object.fromEntries(dauern.map(([k, , , eingabe]) => [k, zahlOderNull(eingabe.value)])) }),
  };
}

function seiteWarnungen(z) {
  const e = z.einstellungen;
  const K = [["bildschirm", "Bildschirm"], ["handy", "Handy"], ["lampen", "Lampen"], ["ansage", "Ansage per Alexa"]];
  const sw = K.map(([k, t]) => [k, schalter(t, e.kanaele[k])]);
  const lampen = h("input", { type: "text", value: e.voice_monkey_geraete.lampen, autocomplete: "off" });
  const sprecher = h("input", { type: "text", value: e.voice_monkey_geraete.ansage, autocomplete: "off" });
  return {
    knoten: h("div", {},
      h("p", { text: "Wo soll dich die Warnung erreichen?" }),
      h("div", { className: "feld", "data-feld": "kanaele" }, sw.map(([, s]) => s.knoten), h("div", { className: "fehler", role: "alert" })),
      geheimFeld("ntfy_thema", "Thema für Handy-Meldungen", z),
      geheimFeld("voice_monkey_token", "Zugangsschlüssel für Lampen und Ansage", z),
      feld("voice_monkey_geraete.lampen", "Geräte-ID der Lampen (Routine Trigger bei Voice Monkey)", lampen),
      feld("voice_monkey_geraete.ansage", "Geräte-ID des Lautsprechers (Speaker bei Voice Monkey)", sprecher)),
    werte: () => ({
      kanaele: Object.fromEntries(sw.map(([k, s]) => [k, s.eingabe.checked])),
      voice_monkey_geraete: { lampen: lampen.value.trim(), ansage: sprecher.value.trim() },
    }),
  };
}

function seiteFahrten(z) {
  const fa = kopie(z.einstellungen.feste_fahrten);
  const liste = h("div");
  function zeichne() {
    liste.replaceChildren(...fa.map((f, i) => {
      const name = h("input", { type: "text", id: neueId("fn"), value: f.name, autocomplete: "off", on: { input: e => { f.name = e.target.value; } } });
      const zeit = h("input", { type: "time", id: neueId("fz"), value: f.zeit, on: { input: e => { f.zeit = e.target.value; } } });
      const art = h("select", { id: neueId("fa"), on: { change: e => { f.ankunft = e.target.value === "an"; } } },
        h("option", { value: "ab", text: "Abfahrt um", selected: !f.ankunft }), h("option", { value: "an", text: "Ankunft um", selected: f.ankunft }));
      const tage = h("div", { className: "reihe", role: "group", "aria-label": "Wochentage" }, TAGE.map(([kurz, lang], t) => h("button", {
        type: "button", text: kurz, "aria-label": lang, "aria-pressed": String(f.wochentage.includes(t)), className: "klein",
        on: { click: e => {
          f.wochentage = f.wochentage.includes(t) ? f.wochentage.filter(x => x !== t) : [...f.wochentage, t].sort();
          e.currentTarget.setAttribute("aria-pressed", String(f.wochentage.includes(t)));
        } },
      })));
      return h("div", { className: "karte" },
        h("div", { className: "feld" }, h("label", { for: name.id, text: "Name der Fahrt" }), name),
        tage,
        h("div", { className: "feld" }, h("label", { for: art.id, text: "Zeit gilt für" }), art),
        h("div", { className: "feld" }, h("label", { for: zeit.id, text: "Uhrzeit der Fahrt" }), zeit),
        h("p", { text: f.ziel ? `Ziel: ${f.ziel.name}` : "Noch kein Ziel gewählt." }),
        ortsuche("Ziel suchen", o => { f.ziel = nurOrt(o); zeichne(); }),
        h("button", { type: "button", text: "Entfernen", "aria-label": `Fahrt ${f.name || i + 1} entfernen`, on: { click: () => { fa.splice(i, 1); zeichne(); } } }));
    }));
  }
  zeichne();
  return {
    knoten: h("div", { className: "feld", "data-feld": "feste_fahrten" },
      h("p", { text: "Fahrten, die du regelmäßig machst. Die Wandanzeige warnt dich dafür von selbst." }),
      liste,
      h("button", { type: "button", text: "Fahrt hinzufügen", on: { click: () => { fa.push({ name: "", wochentage: [0, 1, 2, 3, 4], zeit: "07:30", ankunft: false, ziel: null }); zeichne(); } } }),
      h("div", { className: "fehler", role: "alert" })),
    werte: () => {
      if (fa.some(f => !f.ziel)) throw { key: "feste_fahrten", text: "Bitte wähle bei jeder Fahrt ein Ziel aus." };
      return { feste_fahrten: kopie(fa) };
    },
  };
}

function seiteFavoriten(z) {
  const fav = Object.entries(kopie(z.einstellungen.favoriten));
  const liste = h("div");
  const fehler = h("div", { className: "fehler", role: "alert" });
  const name = h("input", { type: "text", id: neueId("fv"), autocomplete: "off" });
  function zeichne() {
    liste.replaceChildren(...fav.map(([n, o], i) => h("div", { className: "karte" },
      h("strong", { text: n }), h("p", { text: o.name }),
      h("button", { type: "button", text: "Entfernen", "aria-label": `${n} entfernen`, on: { click: () => { fav.splice(i, 1); zeichne(); } } }))));
  }
  zeichne();
  const suche = ortsuche("Ziel suchen", o => {
    const n = name.value.trim();
    if (!n) { fehler.textContent = "Bitte gib zuerst einen Namen für den Favoriten ein."; name.focus(); return false; }
    fehler.textContent = "";
    const i = fav.findIndex(([x]) => x === n);
    if (i >= 0) fav[i] = [n, nurOrt(o)]; else fav.push([n, nurOrt(o)]);
    name.value = ""; zeichne();
  });
  return {
    knoten: h("div", { className: "feld", "data-feld": "favoriten" },
      h("p", { text: "Ziele mit Namen, die du per Sprache starten kannst, zum Beispiel „Arbeit“." }),
      liste,
      h("div", { className: "karte" }, h("h3", { text: "Neuer Favorit" }),
        h("div", { className: "feld" }, h("label", { for: name.id, text: "Name des Favoriten" }), name), suche),
      fehler),
    werte: () => ({ favoriten: Object.fromEntries(fav) }),
  };
}

function seiteSchlaf(z) {
  const e = z.einstellungen;
  const ab = h("input", { type: "time", value: e.schlaf_ab });
  const wach = h("input", { type: "time", value: e.spaetestens_wach });
  const feier = schalter("Bayerische Feiertage beachten", e.feiertage_bayern);
  const maria = schalter("Mariä Himmelfahrt (15. August) als Feiertag", e.mariae_himmelfahrt);
  return {
    knoten: h("div", {},
      feld("schlaf_ab", "Schlafen ab", ab, "Ab dieser Uhrzeit bleibt der Bildschirm aus."),
      feld("spaetestens_wach", "Spätestens wach ab", wach, "Spätestens dann geht der Bildschirm wieder an."),
      feier.knoten, maria.knoten),
    werte: () => ({ schlaf_ab: ab.value, spaetestens_wach: wach.value, feiertage_bayern: feier.eingabe.checked, mariae_himmelfahrt: maria.eingabe.checked }),
  };
}

function seiteKalender(z) {
  const kal = kopie(z.einstellungen.kalender);
  const felder = kal.map((k, i) => ({
    name: h("input", { type: "text", value: k.name, autocomplete: "off" }),
    farbe: h("input", { type: "color", value: k.farbe }),
  }));
  return {
    knoten: h("div", {}, ...kal.map((k, i) => h("div", { className: "karte" },
      feld(`kalender[${i}].name`, `Name von Kalender ${i + 1}`, felder[i].name),
      feld(`kalender[${i}].farbe`, `Farbe von Kalender ${i + 1}`, felder[i].farbe),
      i < 2 ? geheimFeld(`ics_${i + 1}`, `Link von Kalender ${i + 1}`, z) : null))),
    werte: () => ({ kalender: kal.map((k, i) => ({ name: felder[i].name.value.trim(), farbe: felder[i].farbe.value })) }),
  };
}

function seiteTodos(z) {
  const p = h("input", { type: "text", value: z.einstellungen.todoist_projekt, autocomplete: "off" });
  return {
    knoten: h("div", {},
      feld("todoist_projekt", "Name der Aufgabenliste", p, "So heißt das Projekt in deiner Aufgaben-App."),
      geheimFeld("todoist_token", "Schlüssel für die Aufgaben-App", z)),
    werte: () => ({ todoist_projekt: p.value.trim() }),
  };
}

const QUELLEN = [["openboards", "OpenBoards"], ["transitous", "Transitous"]];

function seiteVerbindungen(z) {
  const e = z.einstellungen;
  let heimat = e.heimat ? nurOrt(e.heimat) : null;
  const heimatText = h("p", { text: heimat ? `Heimatstation: ${heimat.name}` : "Noch keine Heimatstation gewählt." });
  const station = h("input", { type: "text", value: e.openboards_station, autocomplete: "off" });
  const quelle = art => h("select", {}, QUELLEN.map(([v, t]) => h("option", { value: v, text: t, selected: v === e.abfahrten_quellen[art] })));
  const zug = quelle("zug"), bus = quelle("bus");
  const wetter = schalter("Wetter anzeigen", e.wetter);
  // gesehene Ziele und die schon ausgeblendeten, auch wenn sie gerade nicht fahren; Namen aus der Quelle nur als Text
  const ziele = [...new Set([...z.ziele_gesehen, ...e.ziele_ausblenden])].sort()
    .map(n => [n, schalter(n, e.ziele_ausblenden.includes(n))]);
  const zieleTitel = neueId("ziele");
  const worker = h("input", { type: "text", inputMode: "url", value: e.worker_url, autocomplete: "off", spellcheck: "false" });
  const workerPw = h("input", { type: "password", autocomplete: "new-password" }); // nie vorbelegt, nach dem Speichern neu gezeichnet
  const workerNeu = () => worker.value.trim() !== e.worker_url.trim();
  const workerPwFeld = feld("worker_passwort", "Dein Passwort für diese Seite", workerPw, "Nur zum Ändern dieser Adresse, zur Sicherheit: Es ist das Passwort, mit dem du dich hier anmeldest.");
  workerPwFeld.hidden = true;
  worker.addEventListener("input", () => { workerPwFeld.hidden = !workerNeu(); });
  return {
    knoten: h("div", {},
      h("div", { className: "feld", "data-feld": "heimat" },
        h("div", { className: "hinweis", text: "Von dieser Station aus rechnet die Wandanzeige alle Wege." }),
        heimatText,
        ortsuche("Heimatstation suchen", o => { heimat = nurOrt(o); heimatText.textContent = `Heimatstation: ${heimat.name}`; }),
        h("div", { className: "fehler", role: "alert" })),
      feld("openboards_station", "Name der Station bei OpenBoards", station, "So heißt deine Station in den Zug-Abfahrten von OpenBoards."),
      feld("abfahrten_quellen.zug", "Quelle für Zug-Abfahrten", zug, "Woher die Zug-Abfahrten kommen. Normal: OpenBoards."),
      feld("abfahrten_quellen.bus", "Quelle für Bus-Abfahrten", bus, "Woher die Bus-Abfahrten kommen. Normal: Transitous."),
      h("div", { className: "feld", "data-feld": "wetter" }, wetter.knoten,
        h("div", { className: "hinweis", text: "Quelle ist der Deutsche Wetterdienst über Bright Sky. Dein Standort geht dafür nur auf etwa 10 km gerundet hinaus." }),
        h("div", { className: "fehler", role: "alert" })),
      h("div", { className: "feld", "data-feld": "ziele_ausblenden", role: "group", "aria-labelledby": zieleTitel },
        h("h3", { id: zieleTitel, text: "Diese Ziele nicht anzeigen" }),
        h("div", { className: "hinweis", text: "Gilt nur für den Pixoo. Neue Ziele erscheinen immer." }),
        ziele.length ? ziele.map(([, s]) => s.knoten) : h("p", { text: "Hier stehen Ziele, sobald einmal Abfahrten angezeigt wurden." }),
        h("div", { className: "fehler", role: "alert" })),
      geheimFeld("db_client_id", "Kennung für die Zug-Abfahrten (Client-ID)", z, "Die Client-ID ist wie ein Benutzername, den dir die Bahn für den Abruf der Zug-Abfahrten gibt. Du bekommst sie im DB API Marketplace (die Anmeldeseite der Bahn für Entwickler)."),
      geheimFeld("db_api_key", "Schlüssel für die Zug-Abfahrten (API-Key)", z, "Der API-Key ist wie ein Passwort zur Client-ID und kommt aus derselben Anmeldeseite der Bahn für Entwickler."),
      feld("worker_url", "Adresse der Alexa-Verbindung (Worker)", worker, "Diese Internet-Adresse verbindet deine Wandanzeige mit Alexa. Du bekommst sie beim Einrichten der Alexa-Verbindung; sie beginnt mit wss://."),
      workerPwFeld,
      geheimFeld("pi_schluessel", "Schlüssel für die Alexa-Verbindung", z, "Der Schlüssel ist ein Geheimwort, mit dem sich deine Wandanzeige bei Alexa ausweist. Es muss im Cloudflare-Worker (ein kostenloser Vermittler im Internet zwischen Alexa und der Wandanzeige) genauso eingetragen sein.")),
    werte: () => {
      if (workerNeu() && !workerPw.value) throw { key: "worker_passwort", text: "Bitte gib hier dein Passwort ein, um die Adresse zu ändern." };
      return {
        heimat, openboards_station: station.value.trim(),
        abfahrten_quellen: { zug: zug.value, bus: bus.value },
        wetter: wetter.eingabe.checked, ziele_ausblenden: ziele.filter(([, s]) => s.eingabe.checked).map(([n]) => n),
        ...(workerNeu() ? { worker_url: worker.value.trim(), passwort: workerPw.value } : {}),
      };
    },
  };
}

const METHODEN = [["pixoo", "Pixoo-64"], ["wlr-randr", "Display per wlr-randr"], ["bl_power", "Display per bl_power"], ["schwarz", "Nur schwarz"]];

function seitePixoo(z) {
  const p = z.einstellungen.pixoo;
  const methode = h("select", {}, METHODEN.map(([v, t]) => h("option", { value: v, text: t, selected: v === z.einstellungen.bildschirm_methode })));
  const text = wert => h("input", { type: "text", value: wert, autocomplete: "off" });
  const zahl = wert => h("input", { type: "number", inputMode: "numeric", autocomplete: "off", value: String(wert) });
  const ip = text(p.ip), port = zahl(p.port), pfad = text(p.pfad);
  const tag = zahl(p.helligkeit_tag), nacht = zahl(p.helligkeit_nacht);
  const summer = schalter("Piepton bei der Warnung", p.summer);
  const zeilen = Object.entries(p.kuerzel);
  const liste = h("div");
  function zeichne() {
    liste.replaceChildren(...zeilen.map((zeile, i) => {
      const spalte = (j, name) => {
        const e = h("input", { type: "text", id: neueId("kz"), value: zeile[j], autocomplete: "off", on: { input: () => { zeile[j] = e.value; } } });
        return h("div", { className: "feld" }, h("label", { for: e.id, text: `${name} ${i + 1}` }), e);
      };
      return h("div", { className: "karte" }, spalte(0, "Ziel"), spalte(1, "Kürzel"),
        h("button", { type: "button", text: "Entfernen", "aria-label": `Kürzel-Zeile ${i + 1} entfernen`, on: { click: () => { zeilen.splice(i, 1); zeichne(); } } }));
    }));
  }
  zeichne();
  return {
    knoten: h("div", {},
      feld("bildschirm_methode", "Welche Anzeige hängt an der Wandanzeige?", methode),
      feld("pixoo.ip", "IP-Adresse des Pixoo", ip, "IP-Adresse aus der Divoom-App, Gerät → Einstellungen; im Router am besten fest vergeben"),
      h("p", { text: "Hardware 90/92: Port 80, Pfad /post, Token nötig · Hardware 96: Port 9000, Pfad /divoom_api, kein Token" }),
      feld("pixoo.port", "Port", port),
      feld("pixoo.pfad", "Pfad", pfad),
      geheimFeld("pixoo_token", "Token des Pixoo", z, "Nur falls das Gerät einen Token verlangt (Hardware 90/92, Port 80); er steht in der Divoom-App beim Gerät. Wird nie angezeigt und nie gesichert, nach einer Wiederherstellung neu eintragen."),
      feld("pixoo.helligkeit_tag", "Helligkeit am Tag (0 bis 100)", tag, "höchstens 90 empfohlen; bei 100 sind Abstürze gemeldet"),
      feld("pixoo.helligkeit_nacht", "Helligkeit nachts (0 bis 100)", nacht),
      h("div", { className: "feld", "data-feld": "pixoo.summer" }, summer.knoten, h("div", { className: "fehler", role: "alert" })),
      h("div", { className: "feld", "data-feld": "pixoo.kuerzel" },
        h("p", { text: "Kürzel für Ziele, höchstens 3 Buchstaben oder Ziffern. Ohne Eintrag zeigt der Pixoo die ersten 3 Zeichen des Ziels. Schreibe das Ziel genau so, wie es in der Abfahrtsliste steht (Groß-/Kleinschreibung zählt)." }),
        liste,
        h("button", { type: "button", text: "Zeile hinzufügen", on: { click: () => { zeilen.push(["", ""]); zeichne(); } } }),
        h("div", { className: "fehler", role: "alert" }))),
    werte: () => {
      const voll = zeilen.map(([ziel, k]) => [ziel.trim(), k.trim()]).filter(([ziel, k]) => ziel || k);
      if (voll.some(([ziel, k]) => !ziel || !k)) throw { key: "pixoo.kuerzel", text: "Bitte fülle in jeder Zeile Ziel und Kürzel aus." };
      if (new Set(voll.map(([ziel]) => ziel)).size < voll.length) throw { key: "pixoo.kuerzel", text: "Jedes Ziel darf nur einmal vorkommen." };
      return {
        bildschirm_methode: methode.value,
        pixoo: {
          ip: ip.value.trim(), port: zahlOderNull(port.value), pfad: pfad.value.trim(),
          helligkeit_tag: zahlOderNull(tag.value), helligkeit_nacht: zahlOderNull(nacht.value),
          summer: summer.eingabe.checked, kuerzel: Object.fromEntries(voll),
        },
      };
    },
  };
}

// Status und Sicherung: nur Anzeige, laden beim Öffnen
const KONTINGENT_NAMEN = { transitous: "Verbindungssuche", voice_monkey: "Lampen und Ansage", ntfy: "Handy-Meldungen" };

function statusZeile(ok, text, ruht) {
  // ruht: weder grün noch rot (data-ok ohne Farbregel); ein Ausfall bleibt trotzdem „Gestört“
  const marke = ok && ruht ? "Gerade nicht benötigt" : ok ? "In Ordnung" : "Gestört";
  return h("li", { "data-ok": ok && ruht ? "ruht" : String(ok) }, h("span", { className: "ok-aus", text: marke }), " – ", text);
}

const SICHERT = "Passwörter und Zugangsschlüssel werden nie gesichert, die gibst du nach einer Wiederherstellung neu ein.";

function sicherungAlsDatei() {
  const id = neueId("datei");
  const datei = h("input", { type: "file", id, accept: ".json,application/json" });
  const fehler = h("div", { className: "fehler", role: "alert" });
  const meldung = h("div", { className: "meldung", role: "status" });
  async function einspielen() {
    fehler.textContent = meldung.textContent = "";
    if (!datei.files.length) { fehler.textContent = "Bitte wähle zuerst eine Datei aus."; return; }
    let inhalt;
    try { inhalt = JSON.parse(await datei.files[0].text()); } catch { fehler.textContent = "Das ist keine Sicherung der Wandanzeige."; return; }
    if (!confirm("Alle Einstellungen werden durch die aus der Datei ersetzt. Einspielen?")) return;
    try {
      const antwort = await api("/api/sicherung", "POST", inhalt);
      zustand = await api("/api/einstellungen");
      meldung.textContent = ["Eingespielt.", ...antwort.hinweise].join(" ");
    } catch (x) { if (!sitzungAbgelaufen(x)) fehler.textContent = x.text; }
  }
  return [
    h("p", { text: `Gesichert werden deine Einstellungen und der aktuelle Stand, in einer Datei auf deinem Gerät. ${SICHERT}` }),
    h("p", {}, h("a", { className: "knopf", href: "/api/sicherung", download: "wandanzeige-sicherung.json", text: "Sicherung herunterladen" })),
    h("h3", { text: "Sicherung einspielen" }),
    h("div", { className: "feld" }, h("label", { for: id, text: "Sicherungsdatei" }), datei),
    h("button", { type: "button", text: "Einspielen", on: { click: einspielen } }), fehler, meldung];
}

async function fuelleStatus(box, teil) {
  let s;
  try { s = await api("/api/status"); } catch (x) { if (sitzungAbgelaufen(x)) return; box.replaceChildren(h("p", { className: "fehler", role: "alert", text: x.text })); return; }
  if (teil === "sicherung" && s.sicherung_als_datei) { box.replaceChildren(...sicherungAlsDatei()); return; }
  if (teil === "sicherung") {
    box.replaceChildren(
      h("p", { "data-sicherung": "" }, `Letzte Sicherung: ${zeitText(s.sicherung && s.sicherung.letzte)}`),
      h("ul", { className: "treffer" }, statusZeile(!!(s.sicherung && s.sicherung.ok), s.sicherung && s.sicherung.ok ? "Die letzte Sicherung hat geklappt." : "Die letzte Sicherung hat nicht geklappt.")),
      h("p", { text: `Gesichert werden deine Einstellungen. ${SICHERT}` }));
    return;
  }
  const pause = s.pausen || {};
  const datum = iso => iso.split("-").reverse().join(".");
  box.replaceChildren(
    ...(s.hinweise || []).map(t => h("p", { className: "fehler", role: "alert", text: t })),
    ...[pause.urlaub_bis && `Pause: Urlaub bis ${datum(pause.urlaub_bis)}`,
      pause.keine_fahrt_am && `Pause: keine Fahrt am ${datum(pause.keine_fahrt_am)}`]
      .filter(Boolean).map(t => h("p", { "data-pause": "", text: t })), // replaceChildren würde null als Text „null“ einsetzen
    h("h3", { text: "Datenquellen" }),
    h("ul", { className: "treffer" }, s.quellen.map(q => statusZeile(q.ok, `${q.titel || q.name}, letzter Erfolg: ${zeitText(q.letzter_erfolg)}`, q.benoetigt === false))),
    h("h3", { text: "Kontingente" }),
    h("p", { text: "So viel hast du in diesem Zeitraum schon von den Gratis-Diensten genutzt." }),
    h("ul", { className: "treffer" }, s.kontingente.map(k => statusZeile(k.stand < k.stopp_bei,
      `${KONTINGENT_NAMEN[k.name] || k.name}: ${k.stand} von ${k.grenze} (Pause ab ${k.stopp_bei})`))),
    h("h3", { text: "Alexa-Verbindung" }),
    h("ul", { className: "treffer" }, statusZeile(!!s.bruecke.verbunden,
      s.bruecke.verbunden ? `verbunden seit ${zeitText(s.bruecke.seit)}` : "nicht verbunden")),
    ...(s.protokoll ? [h("h3", { text: "Protokoll" }), h("pre", { text: s.protokoll.join("\n") })] : []));
}

function seiteStatus(teil) {
  const box = h("div", {}, h("p", { text: "Wird geladen …" }));
  fuelleStatus(box, teil);
  return { knoten: box, werte: null };
}

function seiteHilfe() {
  return { werte: null, knoten: h("div", {},
    h("h3", { text: "Datei mit Passwort und Zugangsdaten beschädigt" }),
    h("p", { text: "Wenn die Seite meldet, dass die Datei mit Passwort und Zugangsdaten beschädigt ist, kannst du dich nicht mehr anmelden. Deine Einstellungen sind davon nicht betroffen. Lässt sich die Datei noch lesen, legt die Wandanzeige zur Sicherheit eine Kopie daneben ab; die Datei selbst bleibt unverändert. Ein neues Passwort kannst du erst festlegen, wenn sie beiseitegeräumt ist." }),
    h("ol", {},
      ...(AM_ESP32 ? [h("li", { text: "Schließe das Gerät an den Laptop an und lass Claude es neu aufspielen. Deine Einstellungen bleiben erhalten. Du brauchst danach ein neues Passwort:" })] : [
      h("li", { text: "Die beschädigte Datei muss einmal beiseitegeräumt werden. Das geht nur am Pi selbst: per SSH (Fernzugriff auf die Befehlszeile des Pi) oder mit einer Tastatur am Pi; der Befehl steht in der Anleitung WIEDERHERSTELLEN." }),
      h("li", { text: "Starte die Wandanzeige neu (Strom kurz trennen). Der Hinweis verschwindet." })]),
      h("li", { text: `Finde zuerst die IP-Adresse (Netzwerk-Adresse) der Wandanzeige heraus: Sie steht in der Geräteliste deines Routers. Öffne dann am Handy oder PC im Browser http://<IP-Adresse>${PORT}/einstellungen, tippe auf „Zum ersten Mal hier? Passwort festlegen“ und lege ein neues Passwort fest. Ist der Pixoo eingerichtet und braucht er keinen Token, zeigt er zusätzlich einen QR-Code, der zur selben Seite führt.` }),
      h("li", { text: "Trage danach die Schlüssel neu ein: auf der Seite „Verbindungen“ den Schlüssel für die Alexa-Verbindung (hast du ihn nicht mehr, einen neuen erzeugen und denselben Wert im Worker hinterlegen, siehe Anleitung WIEDERHERSTELLEN) und die Zugangsdaten für die Zug-Abfahrten, dazu die Zugangsdaten auf den Seiten Warnungen, Kalender und To-dos und, falls nötig, den Token des Pixoo. Ohne den Schlüssel für die Alexa-Verbindung bleibt Alexa stumm." }))) };
}

const SEITEN = [
  ["anzeige", "Anzeige und Widgets", seiteAnzeige], ["pixoo", "Pixoo-Anzeige", seitePixoo], ["linien", "Linien", seiteLinien], ["wege", "Wege", seiteWege],
  ["warnungen", "Warnungen", seiteWarnungen], ["fahrten", "Feste Fahrten", seiteFahrten], ["favoriten", "Favoriten", seiteFavoriten],
  ["schlaf", "Schlaf", seiteSchlaf], ["kalender", "Kalender", seiteKalender], ["todos", "To-dos", seiteTodos],
  ["verbindungen", "Verbindungen", seiteVerbindungen], ["status", "Status", () => seiteStatus("status")], ["sicherung", "Sicherung", () => seiteStatus("sicherung")],
  ["hilfe", "Hilfe", seiteHilfe],
];

// ---------- Speichern ----------
function fehlerZeigen(form, text, key) {
  form.querySelectorAll(".feld .fehler").forEach(e => { e.textContent = ""; });
  form.querySelectorAll("[aria-invalid]").forEach(e => e.removeAttribute("aria-invalid"));
  let rest = text, ziel = null;
  // Schlüssel = alles bis zum ersten ": " (auch Umlaute und Punkte in Namen wie favoriten.Café.lat)
  if (!key) { const m = /^(\S[^:]*?): ([\s\S]*)$/.exec(text); if (m) { key = m[1]; rest = m[2]; } }
  for (let k = key; k && !ziel;) {
    ziel = [...form.querySelectorAll("[data-feld]")].find(f => f.dataset.feld === k);
    const n = k.replace(/(\[\d+\]|\.[^.[\]]*)$/, "");
    if (n === k) break;
    k = n;
  }
  const meld = form.querySelector(".meldung");
  meld.textContent = "";
  if (ziel) {
    ziel.querySelector(".fehler").textContent = rest;
    ziel.querySelectorAll("[data-key]").forEach(e => e.setAttribute("aria-invalid", "true"));
    ziel.scrollIntoView({ block: "center" });
    const f = [...ziel.querySelectorAll("[data-key]")].find(e => !e.hidden);
    if (f) f.focus({ preventScroll: true });
  } else {
    form.querySelector(".seitenfehler").textContent = text;
  }
}

function sitzungAbgelaufen(x) {
  if (x.status === 403 && x.text === "Bitte anmelden.") { zeigeLogin("Die Sitzung ist abgelaufen. Bitte melde dich neu an."); return true; }
  return false;
}

async function speichern(form, seite) {
  form.querySelector(".seitenfehler").textContent = "";
  let neu;
  try { neu = seite.werte(); } catch (x) { fehlerZeigen(form, x.text, x.key); return; }
  const teil = {};
  for (const [k, v] of Object.entries(neu)) if (!gleich(v, zustand.einstellungen[k])) teil[k] = v;
  const geheim = [...form.querySelectorAll("input[data-geheimnis]")].filter(i => i.value.trim() !== "");
  if (!Object.keys(teil).length && !geheim.length) {
    form.querySelector(".meldung").textContent = "Nichts geändert.";
    return;
  }
  let aktuell = null; // Geheimnis, bei dem es gerade klemmt: der Fehler gehört an sein Feld
  try {
    if (Object.keys(teil).length) zustand.einstellungen = await api("/api/einstellungen", "POST", teil);
    for (const i of geheim) {
      aktuell = i.dataset.geheimnis;
      await api(`/api/geheimnis/${aktuell}`, "POST", { wert: i.value });
      zustand.geheimnisse[aktuell] = "gesetzt";
      i.value = "";
    }
  } catch (x) {
    const amPasswort = !aktuell && "passwort" in teil && (x.status === 403 || x.status === 429);
    if (!sitzungAbgelaufen(x)) fehlerZeigen(form, x.text, amPasswort ? "worker_passwort" : aktuell);
    return;
  }
  naechsteMeldung = "Gespeichert.";
  zeigeSeite();
}

// ---------- Anzeigen ----------
function zeigeMenue() {
  zurueck.hidden = true;
  inhalt.replaceChildren(h("nav", { className: "menue", "aria-label": "Einstellungen" },
    SEITEN.map(([id, titel]) => h("a", { className: "menuepunkt", href: `#/${id}`, text: titel })),
    h("a", { className: "menuepunkt", href: "/anzeige", text: "Anzeige öffnen" })));
}

let ohneZustand = null; // zeichnet Anmeldung oder Fehlersatz neu, solange `zustand` fehlt

function zeigeSeite() {
  const id = location.hash.replace(/^#\//, "");
  // Ohne Daten (Anmeldung fehlt oder Datei beschädigt) geht nur die Hilfe: sie ist fester Text und braucht keine API
  if (!zustand && id !== "hilfe") { if (ohneZustand) ohneZustand(); return; }
  const def = SEITEN.find(s => s[0] === id);
  if (!def) { zeigeMenue(); return; }
  zurueck.hidden = false;
  const seite = def[2](zustand);
  const section = h("section", { "data-seite": id }, h("h2", { text: def[1] }), seite.knoten);
  if (seite.werte) {
    const form = h("form", { novalidate: true },
      seite.knoten,
      h("div", { className: "seitenfehler fehler", role: "alert" }),
      h("button", { type: "submit", className: "haupt", text: "Speichern" }),
      h("div", { className: "meldung", role: "status", text: naechsteMeldung }));
    form.addEventListener("submit", e => { e.preventDefault(); speichern(form, seite); });
    section.replaceChildren(h("h2", { text: def[1] }), form);
  }
  naechsteMeldung = "";
  inhalt.replaceChildren(section);
  const meldung = section.querySelector(".meldung");
  if (meldung && meldung.textContent) meldung.scrollIntoView({ block: "nearest" }); // Rückmeldung bleibt im Bild
  else window.scrollTo(0, 0);
}

function zeigeLogin(hinweis) {
  zustand = null;
  ohneZustand = () => zeigeLogin(hinweis);
  zurueck.hidden = true;
  const fehler = h("div", { id: "login-fehler", className: "fehler", role: "alert", text: hinweis && hinweis !== "Bitte anmelden." ? hinweis : "" });
  const pw = h("input", { type: "password", id: "pw", autocomplete: "current-password" });
  const neuPw = h("input", { type: "password", id: "neu-pw", autocomplete: "new-password" });
  const code = h("input", { type: "text", id: "code", inputMode: "numeric", autocomplete: "one-time-code" });
  const codePw = h("input", { type: "password", id: "code-pw", autocomplete: "new-password" });
  const los = async (pfad, body) => {
    fehler.textContent = "";
    try { await api(pfad, "POST", body); } catch (x) { fehler.textContent = x.text; return; }
    pw.value = neuPw.value = code.value = codePw.value = "";
    // nur dieser eine Wert, nie eine Adresse aus dem Parameter (sonst offene Weiterleitung)
    if (new URLSearchParams(location.search).get("weiter") === "anzeige") { location.replace("/anzeige"); return; }
    laden();
  };
  const zeile = (id, text, eingabe) => h("div", { className: "feld" }, h("label", { for: id, text }), eingabe);
  inhalt.replaceChildren(
    h("section", { "data-seite": "login" },
      h("h2", { text: "Anmelden" }),
      h("form", { novalidate: true, on: { submit: e => { e.preventDefault(); los("/api/anmelden", { passwort: pw.value }); } } },
        zeile("pw", "Passwort", pw), h("button", { type: "submit", className: "haupt", text: "Anmelden" })),
      h("details", {}, h("summary", { text: "Zum ersten Mal hier? Passwort festlegen" }),
        h("form", { novalidate: true, on: { submit: e => { e.preventDefault(); los("/api/passwort-setzen", { passwort: neuPw.value }); } } },
          h("p", { text: `Mindestens 8 Zeichen. Öffne diese Seite dafür über http://wandanzeige.local${PORT}/einstellungen, über die IP-Adresse der Wandanzeige (sie steht in der Geräteliste deines Routers) oder über den QR-Code auf der Anzeige, falls einer erscheint.` }),
          zeile("neu-pw", "Neues Passwort", neuPw), h("button", { type: "submit", text: "Passwort festlegen" }))),
      h("details", {}, h("summary", { text: "Passwort vergessen? Mit Code vom Bildschirm" }),
        h("form", { novalidate: true, on: { submit: e => { e.preventDefault(); los("/api/passwort-neu", { code: code.value.trim(), passwort: codePw.value }); } } },
          h("p", { text: "Sag „Alexa, Einstellungs-Passwort zurücksetzen“. Der Code erscheint auf dem Bildschirm." }),
          zeile("code", "Code vom Bildschirm", code), zeile("code-pw", "Neues Passwort nach Code", codePw),
          h("button", { type: "submit", text: "Neues Passwort speichern" }))),
      fehler));
}

async function laden() {
  try {
    zustand = await api("/api/einstellungen");
  } catch (x) {
    if (x.status === 403) zeigeLogin(x.text);
    else {
      zurueck.hidden = true;
      ohneZustand = () => { zurueck.hidden = true; inhalt.replaceChildren(h("p", { className: "fehler", role: "alert", text: x.text }), h("a", { className: "knopf", href: "#/hilfe", text: "Hilfe öffnen" })); };
      ohneZustand();
    }
    if (location.hash === "#/hilfe") zeigeSeite();
    return;
  }
  zeigeSeite();
}

window.addEventListener("hashchange", zeigeSeite);
laden();
