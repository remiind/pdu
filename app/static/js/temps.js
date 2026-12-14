// Temperatur: Papouch-TME-Thermometer (aktueller Wert, Grenzwerte, Verlauf bis 7 Tage – Verlauf speichert der Server)
import { ago, fmt, h, svgEl } from './util.js';
import { api } from './api.js';
import { I, every, page } from './shell.js';

const PREF = 'pdu.temp';
const RANGES = [[1, '1 h'], [24, '24 h'], [168, '7 Tage']];
const deg = (v, d = 1) => (v === null || v === undefined ? '–' : `${fmt(v, d)} °C`);

function loadPrefs() {
  try { return { hours: 24, ...JSON.parse(localStorage.getItem(PREF) || '{}') }; } catch { return { hours: 24 }; }
}
function savePrefs(p) { try { localStorage.setItem(PREF, JSON.stringify(p)); } catch { /* ignore */ } }

/** Zustand eines Fühlers → [Text, Badge-Klasse, Kachel-Klasse]. */
function status(s) {
  if (!s.ok) return ['offline', 'revoked', 'bad'];
  if (!s.valid) return [s.statusText || 'Fehler', 'revoked', 'bad'];
  if (s.hi) return ['Über Grenzwert', 'revoked', 'bad'];
  if (s.lo) return ['Unter Grenzwert', 'expiring', 'warn'];
  return ['OK', 'valid', 'ok'];
}

/** Lage des Werts zwischen den Grenzwerten der TME (min … max). */
function scale(s) {
  if (s.min === null || s.max === null || s.max <= s.min) return null;
  const pos = s.temp === null || s.temp === undefined ? null : Math.min(1, Math.max(0, (s.temp - s.min) / (s.max - s.min)));
  const mark = h('span', { class: 'tmark', hidden: pos === null });
  if (pos !== null) mark.style.left = `${pos * 100}%`;
  return h('div', { class: 'tscale', title: `Grenzwerte an der TME: ${deg(s.min)} … ${deg(s.max)}` },
    h('span', { class: 'ttrack' }, mark),
    h('span', { class: 'tlim num' }, h('span', null, deg(s.min)), h('span', null, 'Grenzwerte'), h('span', null, deg(s.max))));
}

function sensorCard(s, idx) {
  const [txt, badge, cls] = status(s);
  const day = s.day;
  return h('div', { class: `card tcard ${cls}` },
    h('div', { class: 'thead' },
      h('span', { class: `sdot ts${idx % 4}`, 'aria-hidden': 'true' }),
      h('b', null, s.name),
      h('span', { class: `badge ${badge}` }, txt)),
    s.temp === null || s.temp === undefined ? h('div', { class: 'tval num none' }, '–') : h('div', { class: 'tval num' }, fmt(s.temp, 1), h('small', null, ' °C')),
    s.ok ? scale(s) : h('p', { class: 'terr small' }, s.error || 'keine Verbindung'),
    h('div', { class: 'tfoot small' },
      day ? h('span', { class: 'num' }, `24 h: min ${deg(day.min)} · max ${deg(day.max)} · Ø ${deg(day.avg)}`) : h('span', { class: 'muted' }, 'Noch kein Verlauf'),
      h('span', { class: 'muted mono', title: s.attrs ? `Rohwerte der TME: ${Object.entries(s.attrs).map(([k, v]) => `${k}=${v}`).join(' ')}` : '' }, [s.location, s.host, s.mac].filter(Boolean).join(' · '))),
    s.ok && s.min === null && s.max === null && h('p', { class: 'muted small tnolim' }, 'Keine Grenzwerte gesetzt (an der TME: Settings › Sensor).'));
}

/** Verlauf aller Fühler: eine Linie je Fühler, Lücken bei fehlenden Messungen, Fadenkreuz mit allen Werten. */
function tempChart(sensors, series, hours, step0 = 60) {
  const W = 1200, H = 320, L = 58, R = 14, T = 12, B = 26;
  const wrap = h('div', { class: 'chart' });
  const lines = sensors.map((s, i) => ({ s, i, pts: series[s.key] || [] }));
  const all = lines.flatMap((l) => l.pts.filter((p) => p[1] !== null));
  if (all.length < 2) {
    wrap.append(h('p', { class: 'muted small chartempty' }, 'Der Verlauf füllt sich – der Server speichert jede Minute einen Messpunkt (bis 7 Tage).'));
    return wrap;
  }
  const now = Date.now() / 1000;
  const t1 = now, t0 = now - hours * 3600;
  let lo = Math.min(...all.map((p) => p[1])), hi = Math.max(...all.map((p) => p[1]));
  if (hi - lo < 2) { const m = (hi + lo) / 2; lo = m - 1; hi = m + 1; }
  const step = [0.5, 1, 2, 5, 10, 20].find((st) => (hi - lo) / st <= 5) || 50;
  lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
  const x = (t) => L + ((t - t0) / (t1 - t0)) * (W - L - R);
  const y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
  const svg = svgEl('svg', { viewBox: `0 0 ${W} ${H}`, class: 'pchart tchart', role: 'img', 'aria-label': 'Temperaturverlauf' });
  for (let v = lo; v <= hi + 1e-9; v += step) {
    svg.append(svgEl('line', { x1: L, x2: W - R, y1: y(v), y2: y(v), class: Math.abs(v - lo) < 1e-9 ? 'base' : 'grid' }));
    const tx = svgEl('text', { x: L - 8, y: y(v) + 3.5, class: 'ax', 'text-anchor': 'end' });
    tx.textContent = `${fmt(v, step < 1 ? 1 : 0)} °C`;
    svg.append(tx);
  }
  const tfmt = (t) => new Date(t * 1000).toLocaleString('de-DE', hours > 24 ? { weekday: 'short', day: '2-digit', month: '2-digit' } : { hour: '2-digit', minute: '2-digit' });
  const ticks = hours > 24 ? 7 : hours > 1 ? 6 : 4;
  for (let k = 0; k <= ticks; k++) {
    const t = t0 + ((t1 - t0) * k) / ticks;
    const tx = svgEl('text', { x: x(t), y: H - 6, class: 'ax', 'text-anchor': k === 0 ? 'start' : k === ticks ? 'end' : 'middle' });
    tx.textContent = tfmt(t);
    svg.append(tx);
  }
  for (const l of lines) {
    let d = '', pen = false, prev = null;
    for (const [t, v] of l.pts) {
      const gap = prev !== null && t - prev > step0 * 2.5;   // Punkte fehlen → Lücke
      if (v === null || gap) pen = false;
      if (v !== null) { d += `${pen ? 'L' : 'M'}${x(t).toFixed(1)},${y(v).toFixed(1)}`; pen = true; }
      prev = t;
    }
    if (d) svg.append(svgEl('path', { d, class: `tline ts${l.i % 4}` }));
    const last = [...l.pts].reverse().find((p) => p[1] !== null);
    if (last && now - last[0] < 180) svg.append(svgEl('circle', { cx: x(last[0]), cy: y(last[1]), r: 4, class: `tdot ts${l.i % 4}` }));
  }
  // Hover: nächster Minutenpunkt, alle Fühler im Tooltip
  const cross = svgEl('line', { y1: T, y2: H - B, class: 'cross', visibility: 'hidden' });
  const marks = lines.map((l) => svgEl('circle', { r: 4.5, class: `tdot ts${l.i % 4}`, visibility: 'hidden' }));
  svg.append(cross, ...marks);
  const tip = h('div', { class: 'ctip ttip', hidden: true });
  const hit = svgEl('rect', { x: L, y: T, width: W - L - R, height: H - T - B, class: 'hit' });
  svg.append(hit);
  const near = (pts, t) => {
    let best = null;
    for (const p of pts) if (!best || Math.abs(p[0] - t) < Math.abs(best[0] - t)) best = p;
    return best && Math.abs(best[0] - t) <= Math.max(step0 * 1.5, (t1 - t0) / 300) ? best : null;
  };
  hit.addEventListener('pointermove', (ev) => {
    const r = svg.getBoundingClientRect();
    const t = t0 + ((((ev.clientX - r.left) / r.width) * W - L) / (W - L - R)) * (t1 - t0);
    const hits = lines.map((l) => near(l.pts, t));
    const ref = hits.find((p) => p) || null;
    if (!ref) { tip.hidden = true; return; }
    cross.setAttribute('x1', x(ref[0])); cross.setAttribute('x2', x(ref[0])); cross.setAttribute('visibility', 'visible');
    let top = H;
    hits.forEach((p, k) => {
      const ok = p && p[1] !== null;
      marks[k].setAttribute('visibility', ok ? 'visible' : 'hidden');
      if (ok) { marks[k].setAttribute('cx', x(p[0])); marks[k].setAttribute('cy', y(p[1])); top = Math.min(top, y(p[1])); }
    });
    tip.replaceChildren(h('span', null, new Date(ref[0] * 1000).toLocaleString('de-DE', { weekday: hours > 24 ? 'short' : undefined, hour: '2-digit', minute: '2-digit' })),
      ...lines.map((l, k) => h('div', { class: 'trow' }, h('span', { class: `sdot ts${l.i % 4}` }), h('span', null, l.s.name), h('b', { class: 'num' }, hits[k] ? deg(hits[k][1]) : '–'))));
    tip.hidden = false;
    const px = (x(ref[0]) / W) * r.width;
    tip.style.left = `${Math.min(Math.max(px, 110), r.width - 110)}px`;
    tip.style.top = `${(Math.max(top, T + 40) / H) * r.height}px`;
  });
  hit.addEventListener('pointerleave', () => { tip.hidden = true; cross.setAttribute('visibility', 'hidden'); marks.forEach((m) => m.setAttribute('visibility', 'hidden')); });
  wrap.append(svg, tip);
  return wrap;
}

export async function renderTemps(root) {
  const main = page(root, 'temp');
  const prefs = loadPrefs();
  const stamp = h('span', { class: 'muted small num' });
  const refreshBtn = h('button', { type: 'button', class: 'btn', title: 'Jetzt aktualisieren', onclick: () => loop.now() }, I('refresh'), 'Aktualisieren');
  const cards = h('div', { class: 'tgroups' }, h('p', { class: 'muted' }, 'Lade Messwerte …'));
  const rangeSeg = h('div', { class: 'seg', role: 'group', 'aria-label': 'Zeitraum' });
  const legend = h('div', { class: 'tlegend' });
  const chartBox = h('div');
  const chartCard = h('div', { class: 'card' },
    h('div', { class: 'cardhead0 thhead' }, h('h2', null, 'Verlauf'), legend, rangeSeg), chartBox);
  main.replaceChildren(
    h('header', { class: 'page phead' }, h('div', null, h('h1', null, 'Temperatur'), h('p', { class: 'sub' }, 'Papouch TME · aktualisiert alle 10 Sekunden')), h('div', { class: 'phead-r' }, stamp, refreshBtn)),
    cards, chartCard);

  let sensors = null, series = {}, histT = 0, histStep = 60;

  function drawRange() {
    rangeSeg.replaceChildren(...RANGES.map(([hrs, l]) => h('button', {
      type: 'button', class: prefs.hours === hrs ? 'on' : '', 'aria-pressed': prefs.hours === hrs ? 'true' : 'false',
      onclick: () => { prefs.hours = hrs; savePrefs(prefs); drawRange(); loadHist(); },
    }, l)));
  }

  function draw() {
    if (!sensors.length) {
      cards.replaceChildren(h('div', { class: 'card' }, h('p', null, 'Es sind keine Thermometer eingerichtet. Trage sie in der .env unter TEMP_LIST ein (siehe README).')));
      chartCard.hidden = true;
      return;
    }
    const groups = [];
    sensors.forEach((s, i) => {
      let g = groups.find((x) => x.name === s.group);
      if (!g) groups.push(g = { name: s.group, items: [] });
      g.items.push(sensorCard(s, i));
    });
    cards.replaceChildren(...groups.map((g) => h('section', { class: 'tgroup' }, g.name && h('div', { class: 'pgname' }, g.name), h('div', { class: 'tgrid' }, g.items))));
    legend.replaceChildren(...sensors.map((s, i) => h('span', { class: 'tleg' }, h('span', { class: `sdot ts${i % 4}` }), s.name)));
    chartBox.replaceChildren(tempChart(sensors, series, prefs.hours, histStep));
  }

  async function loadHist() {
    try { const r = await api.tempHistory(prefs.hours); series = r.series; histStep = r.step; histT = Date.now(); } catch (e) { console.error(e); }
    if (sensors) draw();
  }

  async function load() {
    try {
      sensors = (await api.temps()).sensors;
      if (Date.now() - histT > 60000) await loadHist();
      else draw();
      const off = sensors.filter((s) => !s.ok).length;
      stamp.textContent = off ? `${off} nicht erreichbar · Stand ${new Date().toLocaleTimeString('de-DE')}` : `Stand ${new Date().toLocaleTimeString('de-DE')}`;
      stamp.classList.toggle('bad-t', !!off);
    } catch (e) {
      if (!sensors) cards.replaceChildren(h('div', { class: 'card err-card' }, h('h2', null, 'Fehler'), h('p', null, e.message)));
      else { stamp.textContent = `Keine Verbindung (${e.message}) · letzter Stand ${ago(histT / 1000)}`; stamp.classList.add('bad-t'); }
    }
  }
  drawRange();
  const loop = every(10000, () => load());
  return { destroy() { loop.stop(); } };
}
