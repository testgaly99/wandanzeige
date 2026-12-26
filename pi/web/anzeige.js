'use strict';
// Wandanzeige: fragt jede Sekunde /api/zustand ab und stellt das fertige JSON (Vertrag V3) dar.
// Die Seite rechnet nichts; alle Inhalte kommen fertig vom Programm.

const ABFRAGE_MS = 1000;
const STILL_MS = 10_000;           // so lange ohne Antwort, dann „Anzeige-Programm antwortet nicht“
const AUSBLENDEN_MS = 10 * 60_000; // danach nichts Veraltetes mehr auf der Wand (nie dauerhaft sichtbar)
const NEU_LADEN_UM = '03:00';
const VERFALLEN = new Set(['ABFAHRTEN', 'ROUTE', 'WARNUNG', 'AUSWAHL', 'EINSTELLUNGEN_QR', 'PASSWORT_CODE']);
const STATUS = {
  PUENKTLICH: 's-puenktlich', VERSPAETET: 's-verspaetet', AUSFALL: 's-ausfall', KEINE_PROGNOSE: 's-keine-prognose',
};
const ART = { zug: 'Zug', bus: 'Bus', tram: 'Tram', ubahn: 'U-Bahn', fuss: 'Fuß', sonst: 'Fahrt' };
const SPALTEN = { gross: 12, mittel: 6, klein: 4 };

let letzte = null;          // letzter gültiger Zustand
let letzterText = '';       // dieselbe Antwort wird nicht neu gezeichnet
let letzteAntwort = performance.now(); // monoton: Uhrstellen nach dem Start stört nicht
let ausgeblendet = false;

function el(tag, klasse, text) {
  const e = document.createElement(tag);
  if (klasse) e.className = klasse;
  if (text != null) e.textContent = text;
  return e;
}

function mit(e, ...kinder) {
  e.append(...kinder.filter(k => k != null));
  return e;
}

// Veraltet sind Daten, die das Programm so meldet, und alles, solange das Programm schweigt.
function veraltet(d) {
  return d.frische.veraltet || document.body.classList.contains('getrennt');
}

// Prüft die Form, bevor etwas ersetzt wird: eine kaputte Antwort zählt wie keine Antwort.
function gueltig(d) {
  return typeof d?.ansicht === 'string' && typeof d.uhr?.zeit === 'string'
    && typeof d.frische?.veraltet === 'boolean' && Array.isArray(d.widgets);
}

function stand(d) {
  return mit(el('p', 'stand', 'Stand ' + (d.frische.stand ?? d.uhr.zeit) + ' · '),
    veraltet(d) ? el('span', 'alt', '● veraltet') : el('span', 'live', '● live'));
}

function linie(name, art) {
  return el('span', 'linie art-' + art, name || ART[art] || art);
}

// ---------- Ansichten ----------
function dashboard(m, d) {
  const raster = el('div', 'widgets');
  const reihen = [];
  let frei = 0;
  for (const w of d.widgets) {
    const bau = WIDGETS[w.art];
    if (!bau) continue;
    const breite = SPALTEN[w.groesse] || SPALTEN.mittel;
    if (breite > frei) { reihen.push('auto'); frei = 12; }
    frei -= breite;
    if (w.art !== 'uhr') reihen[reihen.length - 1] = 'minmax(0, 1fr)'; // Listen füllen die Höhe
    const kasten = el('section', `widget w-${w.art} groesse-${w.groesse}`);
    kasten.dataset.art = w.art;
    raster.append(mit(kasten, ...bau(w.daten || {}, d)));
  }
  raster.style.gridTemplateRows = reihen.join(' ');
  m.append(raster);
}

const WIDGETS = {
  uhr: (_, d) => [el('p', 'uhr-zeit', d.uhr.zeit), el('p', 'uhr-datum', d.uhr.datum)],
  kalender(daten) {
    const liste = el('ol', 'liste');
    let tag = null;
    for (const t of daten.termine || []) {
      if (t.tag !== tag) { tag = t.tag; liste.append(el('li', 'tag t', tag)); }
      const punkt = el('span', 'punkt');
      punkt.style.background = t.farbe;
      liste.append(mit(el('li', 'eintrag'), punkt, el('span', 'wann', t.zeit || ''), el('span', 'titel', t.titel)));
    }
    if (!liste.children.length) liste.append(el('li', 'leer', 'Keine Termine'));
    if (!daten.legende?.length) return [liste];
    return [liste, mit(el('ul', 'legende'), ...daten.legende.map(k => {
      const punkt = el('span', 'punkt');
      punkt.style.background = k.farbe;
      return mit(el('li'), punkt, el('span', 'titel', k.name || 'Kalender')); // W4: nie ein Punkt ohne Namen
    }))];
  },
  todos(daten) {
    const liste = mit(el('ol', 'liste'), el('li', 'tag t', 'To-dos')); // Kopf wie beim Kalender, damit die Zeilen fluchten
    for (const a of daten.aufgaben || []) {
      const faellig = a.faellig ? el('span', 'faellig ' + ({ heute: 'heute', 'überfällig': 'ueberfaellig' }[a.faellig] || ''), a.faellig) : null;
      liste.append(mit(el('li', 'eintrag'), el('span', 'haken'), el('span', 'titel', a.titel), faellig));
    }
    if (!daten.aufgaben?.length) liste.append(el('li', 'leer', 'Keine offenen To-dos'));
    return [liste];
  },
};

function abfahrten(m, d) {
  const a = d.abfahrten || { filter_text: null, zeilen: [] };
  const titel = el('h1', 'titel', 'Abfahrten');
  if (a.filter_text) titel.append(' ', el('span', 'chip', a.filter_text));
  m.append(mit(el('header', 'kopf'), titel, stand(d)));
  const zuege = a.zeilen.filter(z => z.art !== 'bus');
  const busse = a.zeilen.filter(z => z.art === 'bus');
  if (zuege.length) m.append(gruppe('Züge', 'zuege', zuege));
  if (busse.length) m.append(gruppe('Busse', 'busse', busse));
  if (!a.zeilen.length) m.append(el('p', 'leer', 'Keine Abfahrten'));
  if (d.wetter) m.append(el('p', 'quelle', 'Wetter: Deutscher Wetterdienst über Bright Sky, vereinfacht dargestellt'));
}

function gruppe(name, klasse, zeilen) {
  return mit(el('section', 'gruppe ' + klasse), el('h2', 't', name),
    mit(el('ol', 'liste'), ...zeilen.map(abfahrt)));
}

function abfahrt(z) {
  return mit(el('li', 'abfahrt ' + (STATUS[z.status] || '')),
    el('span', 'zeit', z.zeit),
    el('span', 'in', z.in_min > 0 ? z.in_min + ' Min' : 'jetzt'),
    linie(z.linie, z.art),
    el('span', 'ziel', z.ziel),
    el('span', 'gleis', z.gleis ? 'Gl. ' + z.gleis : ''),
    el('span', 'status', z.status_text));
}

function abschnitt(a) {
  return mit(el('li', 'abschnitt ' + (STATUS[a.status] || '')),
    el('span', 'ab', a.ab),
    linie(a.linie, a.art),
    el('span', 'strecke', a.von + ' → ' + a.nach),
    el('span', 'an', 'an ' + a.an),
    el('span', 'status', a.status_text));
}

function plan(name, p, klasse) {
  const kopf = mit(el('p', 'los'), el('span', 't', name), el('span', null, 'Los um ' + p.losgehen));
  return mit(el('section', 'plan ' + klasse), kopf, mit(el('ol', 'liste'), ...p.abschnitte.map(abschnitt)));
}

// Quellenangabe antippbar (D-108)
function quelle(text) {
  const link = el('a', null, text);
  link.href = 'https://transitous.org/sources/';
  link.target = '_blank';
  link.rel = 'noopener noreferrer'; // noreferrer: die Heimnetz-Adresse geht nicht an transitous.org (Review W6)
  return mit(el('p', 'quelle'), link);
}

function route(m, d) {
  const r = d.route;
  if (!r) return;
  m.append(mit(el('header', 'kopf'), el('h1', 'titel', 'Nach ' + r.ziel),
    r.ankunft_bis ? el('span', 'unter', 'an bis ' + r.ankunft_bis) : null, stand(d)));
  m.append(plan('Plan A', r.plan_a, 'plan-a'));
  if (r.plan_b) m.append(plan('Plan B', r.plan_b, 'plan-b'));
  m.append(quelle(r.quelle));
}

function warnung(m, d) {
  const w = d.warnung;
  if (!w) return;
  m.classList.add('warnung');
  const kv = w.keine_verbindung; // Plan A geplatzt, kein Plan B: kein Countdown, nie „geh los“ (A4.4-R28)
  m.append(mit(el('header', 'kopf'), el('p', 'band ' + (w.plan_b_aktiv || kv ? 'bad' : 'warn'), w.text), stand(d)));
  const problem = { ausfall: 'Fällt aus', anschluss: 'Anschluss weg' }[w.grund] || 'Keine Verbindung'; // D-115
  const los = kv ? problem : w.los_in_min > 0 ? `Los in ${w.los_in_min} Min` : 'Jetzt los';
  m.append(mit(el('div', 'countdown'),
    el('p', 'gross', (w.plan_b_aktiv ? 'Plan B · ' : '') + los),
    el('p', 'tuer', kv ? 'Alternative selbst prüfen' : `um ${w.losgehen} aus der Tür`)));
  m.append(mit(el('ol', 'liste'), ...w.plan.abschnitte.map(abschnitt)));
  if (w.danach.length) m.append(mit(el('ul', 'danach'), ...w.danach.map(t => el('li', null, t))));
  m.append(quelle(w.quelle));
}

function auswahl(m, d) {
  const a = d.auswahl;
  if (!a) return;
  const optionen = a.optionen.slice(0, 3).map(text => {
    const teile = /^(\d+)\s+(.+)$/s.exec(text); // „1  Ort, Stadt“: Nummer als Kreis
    return teile ? mit(el('li', 'option'), el('span', 'nr', teile[1]), el('span', 'ort', teile[2]))
      : mit(el('li', 'option'), el('span', 'ort', text));
  });
  m.append(el('h1', 'frage', a.frage), mit(el('ol', 'optionen'), ...optionen));
}

function qr(m, d) {
  if (!d.qr) return;
  const bild = el('img', 'qr');
  bild.alt = 'QR-Code zur Einstellungsseite';
  bild.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(d.qr.svg); // als Bild: SVG kann nichts ausführen
  m.append(mit(el('div', 'mitte'), el('h1', 'titel', 'Einstellungen'), bild,
    el('p', 'url', d.qr.url), el('p', 'hilfe', 'Mit der Handy-Kamera scannen')));
}

function code(m, d) {
  if (!d.code) return;
  m.append(mit(el('div', 'mitte'), el('h1', 'titel', 'Einmal-Code'), el('p', 'code', d.code),
    el('p', 'hilfe', 'Auf der Einstellungsseite eingeben')));
}

function uhrWirdGestellt(m, d) {
  m.append(mit(el('div', 'mitte'), el('p', 'uhr-zeit', d.uhr.zeit), el('p', 'hilfe', d.frische.text)));
}

const ANSICHTEN = {
  DASHBOARD: dashboard, ABFAHRTEN: abfahrten, ROUTE: route, WARNUNG: warnung, AUSWAHL: auswahl,
  EINSTELLUNGEN_QR: qr, PASSWORT_CODE: code, SCHLAF() {}, UHR_WIRD_GESTELLT: uhrWirdGestellt,
};

// ---------- Zeichnen ----------
// Blendet Zeilen aus, die nicht ganz in die Liste passen, und zeigt stattdessen „+ N weitere“.
function passeEin(liste, hoehe) {
  const zeilen = [...liste.children];
  const grenze = hoehe + 1;
  const passt = li => li.offsetTop + li.offsetHeight <= grenze;
  const sichtbar = zeilen.filter(passt);
  if (sichtbar.length === zeilen.length) return;
  for (const li of zeilen) li.hidden = !sichtbar.includes(li);
  const mehr = el('li', 'mehr');
  liste.append(mehr);
  for (;;) {
    while (sichtbar.at(-1)?.classList.contains('tag')) sichtbar.pop().hidden = true; // Kopf ohne Einträge
    const versteckt = zeilen.filter(li => li.hidden && !li.classList.contains('tag')).length;
    mehr.textContent = `+ ${versteckt} weitere`;
    if (passt(mehr) || !sichtbar.length) break;
    sichtbar.pop().hidden = true;
  }
}

function zeichne(d) {
  const alt = document.querySelector('main');
  const m = el('main', 'a-' + d.ansicht.toLowerCase());
  (ANSICHTEN[d.ansicht] || dashboard)(m, d);
  if (alt.dataset.ansicht !== d.ansicht) m.classList.add('neu');
  m.dataset.ansicht = d.ansicht;
  alt.replaceWith(m);
  document.body.classList.toggle('veraltet', veraltet(d));
  document.body.classList.toggle('schlaf', d.ansicht === 'SCHLAF');
  fuss(d); // vor dem Messen: die Fußzeile nimmt Höhe weg
  // Erst alle Listen messen, dann ausblenden: sonst verteilt Flexbox die Höhen danach neu.
  const listen = [...m.querySelectorAll('.liste')];
  const hoehen = listen.map(l => l.clientHeight);
  listen.forEach((l, i) => passeEin(l, hoehen[i]));
  document.body.dataset.ansicht = d.ansicht;
}

function fuss(d) {
  const f = document.getElementById('fuss');
  let meldung = null;
  if (document.body.classList.contains('getrennt')) meldung = 'Anzeige-Programm antwortet nicht';
  else if (d?.frische.veraltet && d.ansicht !== 'UHR_WIRD_GESTELLT') meldung = d.frische.text;
  f.replaceChildren();
  if (meldung) f.append(el('p', 'meldung', meldung));
  if (d?.hinweis) f.append(el('p', 'hinweis', d.hinweis));
  f.hidden = !f.children.length;
}

// ---------- Abfragen ----------
async function hole() {
  try {
    const antwort = await fetch('/api/zustand', { cache: 'no-store', signal: AbortSignal.timeout(5000) });
    if (antwort.status === 403) { location.replace('/einstellungen?weiter=anzeige'); return; } // Sitzung abgelaufen
    if (!antwort.ok) return;
    const text = await antwort.text();
    const d = JSON.parse(text);
    if (!gueltig(d)) return; // alter Stand bleibt, pruefe() meldet es nach 10 s
    if (d.uhr.zeit === NEU_LADEN_UM && sessionStorage.getItem('neu-geladen') !== d.uhr.datum) {
      sessionStorage.setItem('neu-geladen', d.uhr.datum); // einmal am Tag, keine Schleife
      location.reload();
      return;
    }
    if (text !== letzterText || ausgeblendet) {
      ausgeblendet = false;
      zeichne(d); // wirft bei kaputten Daten: dann zählt die Antwort nicht
      letzte = d;
      letzterText = text;
    }
    letzteAntwort = performance.now();
  } catch {
    // Kein Programm oder kaputte Antwort: der alte Stand bleibt, pruefe() meldet es nach 10 s.
  }
}

function zeigeLetzte() {
  if (letzte) zeichne(ausgeblendet ? { ...letzte, ansicht: 'DASHBOARD' } : letzte);
  else fuss(null);
}

function pruefe() {
  const still = performance.now() - letzteAntwort;
  const getrennt = still > STILL_MS;
  const ausblenden = still > AUSBLENDEN_MS && letzte && VERFALLEN.has(letzte.ansicht);
  if (getrennt !== document.body.classList.contains('getrennt') || (ausblenden && !ausgeblendet)) {
    document.body.classList.toggle('getrennt', getrennt);
    if (ausblenden) ausgeblendet = true;
    zeigeLetzte(); // neu zeichnen: die Fußzeile ändert die Höhe der Listen
  }
}

async function schleife() {
  await hole();
  setTimeout(schleife, ABFRAGE_MS);
}

addEventListener('resize', zeigeLetzte);
document.fonts.ready.then(() => {
  schleife();
  setInterval(pruefe, 1000);
});
