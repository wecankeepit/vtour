// Headless check of the seedlab review page (?seedlab=<case>) against the dev server's /seed-data (the dev
// fixtures unless the server runs with VTOUR_SEED): the map with the area, A and B, the candidates and the
// shown route; each route choice and the live tour; a candidate's card on hover and on tap; the LA pair
// flipped on the same view; Kardamyli; the phone layout. Stills and seedlab-check.json in outDir. Under
// scripts/headless-guard.mjs (cpu.lock and gpu.lock, 2 GB free, below-normal priority, a hard limit).
//   node scripts/seedlab-check.mjs [outDir] [baseUrl] [--quick] [--case=<case>]   (--quick: views and a card only, e.g. on real data)
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { guard, killTree, trackEdge } from './headless-guard.mjs';

const pos = process.argv.slice(2).filter((a) => !a.startsWith('--'));
const OUT = pos[0] || 'seedlab-out';
const BASE = pos[1] || 'http://127.0.0.1:4177/';
const CASE0 = (process.argv.find((a) => a.startsWith('--case=')) || '--case=la-default').slice(7);
const PORT = 9364;
const QUICK = process.argv.includes('--quick');
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(OUT, { recursive: true });
const lock = await guard({ purpose: 'v-tour seedlab-check', gpu: true, minFreeGb: 2, limitS: 300 });
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'vtour-'));
const edge = spawn(EDGE, ['--headless=new', `--user-data-dir=${PROFILE}`, '--window-size=1280,800', '--use-angle=d3d11',
  '--disable-sync', `--remote-debugging-port=${PORT}`, '--no-first-run', 'about:blank'], { stdio: 'ignore' });
trackEdge(edge, { port: PORT, profile: PROFILE, purpose: 'seedlab-check' });
const cleanup = () => {
  killTree(edge.pid);
  try { fs.rmSync(PROFILE, { recursive: true, force: true, maxRetries: 10, retryDelay: 500 }); } catch { /* busy */ }
};
lock.onTimeout(cleanup);

let ws;
let n = 1;
const pending = new Map();
const errors = [];
const send = (method, params = {}) => new Promise((r, j) => {
  const i = n++;
  const timer = setTimeout(() => { pending.delete(i); j(new Error(`CDP ${method}: no answer in 60 s`)); }, 60000);
  pending.set(i, (m) => { clearTimeout(timer); r(m); });
  ws.send(JSON.stringify({ id: i, method, params }));
});
const ev = async (e) => {
  const m = await send('Runtime.evaluate', { expression: e, returnByValue: true, awaitPromise: true });
  if (m.result?.exceptionDetails) throw new Error(m.result.exceptionDetails.exception?.description || e);
  return m.result?.result?.value;
};
const until = async (expr, ms = 20000, what = expr) => {
  const t0 = Date.now();
  for (;;) {
    if (await ev(expr).catch(() => false)) return true;
    if (Date.now() - t0 > ms) throw new Error(`timed out: ${what}`);
    await sleep(250);
  }
};
const shot = async (name) => {
  const m = await send('Page.captureScreenshot', { format: 'jpeg', quality: 82 });
  fs.writeFileSync(path.join(OUT, `${name}.jpg`), Buffer.from(m.result.data, 'base64'));
};
const viewport = (w, h, mobile = false) => send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile });
const mouse = (type, x, y) => send('Input.dispatchMouseEvent', { type, x, y, button: type === 'mouseMoved' ? 'none' : 'left', clickCount: 1 });
// A real tap gesture (touch down and up, then the browser's own click), as a finger gives.
const touchTap = (x, y) => send('Input.synthesizeTapGesture', { x: Math.round(x), y: Math.round(y), duration: 60, gestureSourceType: 'touch' });
// The page's state for the log: the case, the shown choice, the map's drawing, the side list.
const pageState = () => ev(`(() => { const S = window.__seedlab; const m = S.map(); const st = m?.stats();
  return { loaded: S.state.loaded, error: S.state.error, case: S.case?.id, shown: S.shown, map: st,
    center: m ? [+m.map.getCenter().lng.toFixed(5), +m.map.getCenter().lat.toFixed(5), +m.map.getZoom().toFixed(2)] : null,
    choices: [...document.querySelectorAll('.sl-choice')].map((b) => b.textContent + (b.classList.contains('on') ? ' *' : '')),
    compare: [...document.querySelectorAll('#sl-compare tbody tr')].map((r) => [...r.cells].map((c) => c.textContent).join(' | ')),
    stops: [...document.querySelectorAll('.sl-stops li')].map((l) => l.textContent),
    totals: [...document.querySelectorAll('.sl-tot dt')].map((d) => d.textContent + ': ' + d.nextElementSibling.textContent),
    info: document.getElementById('sl-info').innerText, flip: document.getElementById('sl-flip').hidden ? [] : [...document.querySelectorAll('.sl-fl')].map((b) => b.textContent + (b.classList.contains('on') ? ' *' : '')),
    criteria: [...document.querySelectorAll('.sl-crit li')].map((l) => (l.classList.contains('unjudged') ? '! ' : '') + l.innerText.replace(/\\n/g, ' — ')),
    plan: [...document.querySelectorAll('.sl-plandl dt')].map((d) => d.textContent + ': ' + d.nextElementSibling.textContent),
    popup: document.querySelector('.sl-pop')?.innerText || '', msg: document.getElementById('sl-msg').textContent,
    overflowX: document.scrollingElement.scrollWidth > innerWidth + 1 }; })()`);
// The screen place of the best-scored candidate (or of id), through the map's own projection.
// The best-scored candidate drawn inside the map, clear of the controls and the numbered stops.
const dotPx = () => ev(`(() => { const S = window.__seedlab; const m = S.map().map; const r = m.getContainer().getBoundingClientRect();
  const stops = [...document.querySelectorAll('.sl-stop')].map((e) => e.getBoundingClientRect());
  for (const c of [...S.case.candidates].sort((a, b) => b.score - a.score)) {
    const p = m.project([c.lon, c.lat]); const x = r.x + p.x; const y = r.y + p.y;
    if (p.x < 30 || p.y < 30 || p.x > r.width - 60 || p.y > r.height - 40 || y > innerHeight - 10) continue;
    if (stops.some((b) => x > b.left - 14 && x < b.right + 14 && y > b.top - 14 && y < b.bottom + 14)) continue;
    return { id: c.id, name: c.name, x, y };
  } return null; })()`);
const mapIdle = () => ev(`new Promise((r) => { const m = window.__seedlab.map()?.map; if (!m) return r(false); if (m.loaded() && m.areTilesLoaded()) return r(true); m.once('idle', () => r(true)); setTimeout(() => r(false), 15000); })`);

const log = { base: BASE, steps: [] };
const step = async (name, extra = {}) => {
  await sleep(300);
  log.steps.push({ name, ...(await pageState()), ...extra });
  await shot(name);
};
try {
  for (let i = 0; i < 60 && !ws; i += 1) {
    try {
      const pg = (await (await fetch(`http://127.0.0.1:${PORT}/json`)).json()).find((t) => t.type === 'page');
      if (pg) { ws = new WebSocket(pg.webSocketDebuggerUrl); await new Promise((r) => ws.addEventListener('open', r)); }
    } catch { /* starting */ }
    if (!ws) await sleep(500);
  }
  ws.addEventListener('message', (e) => {
    const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); return; }
    if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails?.exception?.description?.slice(0, 300));
    if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') errors.push(m.params.args.map((a) => a.value ?? a.description).join(' ').slice(0, 300));
  });
  await send('Runtime.enable');
  await send('Page.enable');
  await viewport(1280, 800);
  await send('Page.navigate', { url: `${BASE}?seedlab=${CASE0}` });
  await until('window.__seedlab?.state.loaded && !!window.__seedlab.map()', 30000, 'the page and its map');
  await mapIdle();
  await step('01-la-default-interesting');
  // Each choice in turn (keys 2…, in the page's own order), the others faint.
  const keys = await ev('window.__seedlab.case.choices.map((c) => c.key)');
  for (const [k, key] of keys.slice(1).map((x, i) => [String(i + 2), x])) {
    await send('Input.dispatchKeyEvent', { type: 'keyDown', key: k, text: k });
    await send('Input.dispatchKeyEvent', { type: 'keyUp', key: k });
    await until(`window.__seedlab.shown === '${key}'`, 5000, key);
    await step(`02-choice-${key}`);
  }
  await ev("document.querySelector('.sl-choice').click()");
  // A candidate's card: hover (mouse), then the faint lines off.
  const d = await dotPx();
  await mouse('mouseMoved', d.x, d.y);
  await until("!!document.querySelector('.sl-pop')", 5000, 'the hover card');
  await step('03-hover-card', { dot: d });
  if (QUICK) {
    // --quick (real data): the views and a card only, for screenshots.
    await ev("document.querySelectorAll('.sl-det').forEach((x) => { x.open = true; })");
    await step('03b-run-details');
    log.errors = errors;
    fs.writeFileSync(path.join(OUT, 'seedlab-check.json'), JSON.stringify(log, null, 1));
    console.log(JSON.stringify({ quick: true, errors: errors.slice(0, 6), steps: log.steps.map((x) => ({ n: x.name, case: x.case, shown: x.shown, map: x.map, popup: x.popup.slice(0, 120) })) }, null, 1));
    throw Object.assign(new Error('quick'), { quick: true });
  }
  await mouse('mouseMoved', 5, 400);
  await sleep(300);
  const hoverGone = !(await ev("!!document.querySelector('.sl-pop')"));
  await ev("document.getElementById('sl-faint').click()");
  await step('04-others-hidden', { hoverGone });
  await ev("document.getElementById('sl-faint').click()");
  // The LA three flipped (F, in the switcher's order: la-atlas, la-default, la-dinners): same view.
  const before = (await pageState()).center;
  const key = async (k) => { await send('Input.dispatchKeyEvent', { type: 'keyDown', key: k, text: k }); await send('Input.dispatchKeyEvent', { type: 'keyUp', key: k }); };
  const t0 = Date.now();
  await key('f');
  await until("window.__seedlab.case?.id === 'la-dinners'", 20000, 'the flip to dinners');
  await mapIdle();
  const loadMs = Date.now() - t0;
  // Responsiveness at ~4,900 dots: a hover's card, and the frames drawn while the map pans for 1 s.
  const dd = await dotPx();
  const h0 = Date.now();
  await mouse('mouseMoved', dd.x, dd.y);
  await until("!!document.querySelector('.sl-pop')", 5000, 'the dinners hover card');
  const hoverMs = Date.now() - h0;
  await mouse('mouseMoved', 5, 400);
  // Frames drawn while panning for 1 s (counted to 1.5 s at most: never waits on the map's own events).
  const pan = await ev(`new Promise((r) => { const m = window.__seedlab.map().map; const c0 = m.getCenter(); let n = 0; const f = () => { n += 1; }; m.on('render', f);
    const t = performance.now(); m.panBy([300, 120], { duration: 1000 });
    setTimeout(() => { m.off('render', f); const s = (performance.now() - t) / 1000; m.stop(); m.jumpTo({ center: c0 }); r({ frames: n, s: +s.toFixed(2), fps: +(n / Math.min(s, 1)).toFixed(1) }); }, 1100); })`);
  await mapIdle();
  await step('05-flipped-la-dinners', { centerBefore: before, loadMs, hoverMs, pan, dot: dd });
  await key('f');
  await until("window.__seedlab.case?.id === 'la-atlas'", 10000, 'the flip to atlas');
  await mapIdle();
  await step('05b-flipped-la-atlas', { centerBefore: before });
  // Kardamyli from the switcher.
  await ev("(() => { const s = document.getElementById('sl-case'); s.value = 'kardamyli-default'; s.dispatchEvent(new Event('change')); })()");
  await until("window.__seedlab.case?.id === 'kardamyli-default'", 10000, 'kardamyli');
  await mapIdle();
  await step('06-kardamyli');
  // Phone: the map above the lists; a tap on a dot pins its card.
  await viewport(390, 844, true);
  await send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
  await sleep(800);
  await ev("window.__seedlab.map().map.resize()");
  await mapIdle();
  const t = await dotPx();
  log.tapProbe = await ev(`(() => { const m = window.__seedlab.map().map; const r = m.getContainer().getBoundingClientRect(); const e = document.elementFromPoint(${t.x}, ${t.y});
    window.__taps = []; for (const k of ['touchstart', 'touchend', 'click', 'pointerdown']) document.addEventListener(k, (x) => window.__taps.push(k + ':' + x.defaultPrevented), { capture: true });
    return { t: ${JSON.stringify(t)}, el: e?.className?.baseVal ?? e?.className, feats: m.queryRenderedFeatures([${t.x} - r.x, ${t.y} - r.y], { layers: ['cands'] }).map((f) => f.properties.id) }; })()`);
  await touchTap(t.x, t.y);
  await sleep(600);
  log.tapProbe.events = await ev('window.__taps');
  await until("!!document.querySelector('.sl-pop')", 5000, 'the tap card');
  await step('07-phone-tap-card', { dot: t });
  log.errors = errors;
  const s = Object.fromEntries(log.steps.map((x) => [x.name, x]));
  const one = s['01-la-default-interesting'];
  log.checks = {
    loaded: one?.loaded && !one.error && one.case === 'la-default',
    drawn: one?.map?.candidates > 100 && one.map.choices.join() === 'interesting,balanced,direct,current' && one.map.stops > 0 && one.map.faint === true,
    sideList: one?.stops?.length === one?.map?.stops && one.compare.length === 4 && one.totals.some((x) => /^Against direct: \+/.test(x)),
    choices: ['balanced', 'direct', 'current'].every((k) => s[`02-choice-${k}`]?.shown === k && s[`02-choice-${k}`].map.stops > 0),
    live: s['02-choice-current']?.stops?.length > 0 && /^Live tour now \*$/.test(s['02-choice-current'].choices.find((c) => c.endsWith('*')) || ''),
    hoverCard: s['03-hover-card']?.popup.includes(s['03-hover-card'].dot.name) && /score/.test(s['03-hover-card'].popup) && s['04-others-hidden']?.hoverGone,
    hidden: s['04-others-hidden']?.map?.faint === false,
    flipThree: one?.flip?.length === 3 && one.flip.includes('no prompt *'),
    dinners: s['05-flipped-la-dinners']?.case === 'la-dinners' && s['05-flipped-la-dinners'].map.candidates > 4900
      && JSON.stringify(s['05-flipped-la-dinners'].center) === JSON.stringify(s['05-flipped-la-dinners'].centerBefore)
      && s['05-flipped-la-dinners'].criteria.filter((c) => c.startsWith('! ')).length === 2 && s['05-flipped-la-dinners'].criteria.some((c) => /^! cheap — not judged/.test(c))
      && s['05-flipped-la-dinners'].plan.some((x) => /^Stops wanted: 6$/.test(x)) && s['05-flipped-la-dinners'].plan.some((x) => /^Fame weight: 0\.15$/.test(x)),
    responsive: s['05-flipped-la-dinners']?.hoverMs < 1000 && s['05-flipped-la-dinners'].pan.fps >= 20,
    flipSameView: s['05b-flipped-la-atlas']?.case === 'la-atlas' && JSON.stringify(s['05b-flipped-la-atlas'].center) === JSON.stringify(s['05b-flipped-la-atlas'].centerBefore)
      && /Atlas Obscura/.test(s['05b-flipped-la-atlas'].info) && s['05b-flipped-la-atlas'].shown === 'interesting',
    kardamyli: s['06-kardamyli']?.case === 'kardamyli-default' && s['06-kardamyli'].flip.length === 0 && s['06-kardamyli'].map.candidates > 100,
    phone: s['07-phone-tap-card']?.popup.includes(s['07-phone-tap-card'].dot.name) && !s['07-phone-tap-card'].overflowX,
  };
  log.ok = errors.length === 0 && Object.values(log.checks).every(Boolean);
  fs.writeFileSync(path.join(OUT, 'seedlab-check.json'), JSON.stringify(log, null, 1));
  console.log(JSON.stringify({ ok: log.ok, checks: log.checks, errors: errors.slice(0, 6), wallS: Math.round(process.uptime()) }, null, 1));
} catch (e) {
  if (!e?.quick) {
    console.log(JSON.stringify({ error: String(e?.stack || e).slice(0, 600), errors: errors.slice(0, 6), steps: log.steps.map((x) => x.name), tapProbe: log.tapProbe }));
    try { fs.writeFileSync(path.join(OUT, 'seedlab-check.json'), JSON.stringify({ ...log, error: String(e?.stack || e).slice(0, 600), errors }, null, 1)); } catch { /* stills stand */ }
    try { await shot('zz-failure'); } catch { /* gone */ }
  }
} finally {
  try { ws?.close(); } catch { /* closed */ }
  cleanup();
  lock.release();
  process.exit(0);
}
