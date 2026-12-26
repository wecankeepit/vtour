// Headless check that a stop's video card is not swallowed (real CDP key input, Mount Vernon with
// worker3's real videos): Start then the walk key held at once (the first stop is at the start); the
// walk key held into Preston Gardens; walking back into a stop one has left; Ride into Preston Gardens
// (held past its narration until Space); the card in a small side-by-side panel (794 px window); and
// a tour without videos (Fell's Point) narrated as before. Under scripts/headless-guard.mjs.
//
//   node scripts/stophold-check.mjs <outDir> [base url]
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { guard, killTree, trackEdge } from './headless-guard.mjs';

const pos = process.argv.slice(2).filter((a) => !a.startsWith('--'));
const OUT = pos[0] || 'stophold-out';
const BASE = pos[1] || 'http://127.0.0.1:4177/';
const FELL = 'fell-s-point-baltimore-to-patterson-park-pagoda-baltimore-scenic-walk';
const PORT = 9369;
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(OUT, { recursive: true });
const lock = await guard({ purpose: 'v-tour stophold-check', gpu: true, minFreeGb: 2, limitS: 420 });
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'vtour-'));
const edge = spawn(EDGE, ['--headless=new', `--user-data-dir=${PROFILE}`, '--window-size=1280,720', '--use-angle=d3d11', '--disable-sync',
  '--autoplay-policy=no-user-gesture-required', `--remote-debugging-port=${PORT}`, '--no-first-run', 'about:blank'], { stdio: 'ignore' });
trackEdge(edge, { port: PORT, profile: PROFILE, purpose: 'stophold-check' });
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
const KEYS = { Enter: 13, ArrowUp: 38, ArrowDown: 40, m: 77, ' ': 32 };
const code = (k) => ({ ' ': 'Space', m: 'KeyM' }[k] || k);
const down = (k) => send('Input.dispatchKeyEvent', { type: 'keyDown', key: k, code: code(k), windowsVirtualKeyCode: KEYS[k], text: k.length === 1 ? k : undefined });
const up = (k) => send('Input.dispatchKeyEvent', { type: 'keyUp', key: k, code: code(k), windowsVirtualKeyCode: KEYS[k] });
const tap = async (k) => { await down(k); await sleep(60); await up(k); };
const shot = async (name) => {
  const m = await send('Page.captureScreenshot', { format: 'jpeg', quality: 80 });
  fs.writeFileSync(path.join(OUT, `${name}.jpg`), Buffer.from(m.result.data, 'base64'));
};
const state = () => ev(`(() => { const V = window.__vtour; const t = V.tour; const sv = V.stopVideos();
  // The stop's video window (#vwin) in whichever panel holds it: card = a default (held) stop's window,
  // offered = a narrated stop's window.
  const c = document.getElementById('vwin'); const shown = !!c && !c.hidden; const host = c?.parentElement || document.getElementById('stage');
  const st = host.getBoundingClientRect(); const cr = c ? c.getBoundingClientRect() : null;
  return { s: +t.s.toFixed(2), mode: t.mode, v: +t.v.toFixed(2), dwell: t.dwell ? { stop: t.dwell.stop, t: +t.dwell.t.toFixed(1) } : null, hold: t.holdDwell,
    card: shown && sv.held, offered: shown && sv.offered, cardStop: sv.stop, title: (c?.querySelector('.vw-title')?.textContent || '').slice(0, 60),
    narrStop: document.getElementById('narr').dataset.stop ?? null, narrPaused: document.getElementById('narr').paused, host: host.id, side: sv.place?.side,
    stage: [Math.round(st.width), Math.round(st.height)], cardRect: !shown ? null : [Math.round(cr.left - st.left), Math.round(cr.top - st.top), Math.round(cr.width), Math.round(cr.height)],
    cardFits: !shown ? null : cr.top >= st.top - 0.5 && cr.bottom <= st.bottom + 0.5 && cr.left >= st.left - 0.5 && cr.right <= st.right + 0.5,
    cardScroll: false }; })()`);
const until = async (expr, ms) => {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    if (await ev(expr).catch(() => false)) return true;
    await sleep(250);
  }
  return false;
};
const load = async (url) => {
  await send('Page.navigate', { url });
  await until('!!window.__vtour', 60000);
  await sleep(1500);
};
const out = { steps: [] };
const step = async (name, extra = {}, still = false) => {
  const st = { name, ...(await state()), ...extra };
  out.steps.push(st);
  if (still) await shot(name);
  return st;
};
try {
  for (let i = 0; i < 60 && !ws; i += 1) {
    try {
      const pg = await (await fetch(`http://127.0.0.1:${PORT}/json/new?about:blank`, { method: 'PUT' })).json();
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
  // A) Mount Vernon: Start, then the walk key held at once (the first stop is at the start).
  await load(BASE);
  await tap('Enter');
  await sleep(300);
  await down('ArrowUp');
  await sleep(3000);
  const a1 = await step('A1-start-key-held', {}, true);
  await up('ArrowUp');
  await sleep(300);
  await tap('ArrowUp'); // a fresh press: the person acts
  await sleep(2500);
  const a2 = await step('A2-fresh-press');
  // B) The walk key held into Preston Gardens.
  const pg = await ev('window.__vtour.track.stops[1].panoS');
  await ev(`window.__vtour.jump(${pg - 20})`);
  await sleep(1500);
  await down('ArrowUp');
  await until('!!window.__vtour.tour.dwell', 40000);
  await sleep(5000);
  const b1 = await step('B1-held-into-preston', {}, true);
  await up('ArrowUp');
  // C) Walk on a few strides, then back into the stop: offered again.
  await sleep(300);
  for (let k = 0; k < 3; k += 1) { await tap('ArrowUp'); await sleep(900); }
  const c1 = await step('C1-walked-on');
  for (let k = 0; k < 3; k += 1) { await tap('ArrowDown'); await sleep(900); }
  await sleep(800);
  const c2 = await step('C2-walked-back', {}, true);
  // D) Ride into Preston Gardens: held past its narration (28.8 s + 1.5 s) until Space.
  await ev(`window.__vtour.jump(${pg - 60})`);
  await sleep(1000);
  await tap('m');
  await sleep(300);
  await tap(' ');
  await until('!!window.__vtour.tour.dwell', 40000);
  const narrS = await ev('window.__vtour.track.stops[1].narrationS || 4');
  await sleep((narrS + 1.5 + 4) * 1000);
  const d1 = await step('D1-ride-held', { narrS });
  // E) The card in a small side-by-side panel (a 794 px wide window).
  await send('Emulation.setDeviceMetricsOverride', { width: 794, height: 560, deviceScaleFactor: 1, mobile: false });
  await sleep(1200);
  const e1 = await step('E1-small-panel', {}, true);
  await send('Emulation.clearDeviceMetricsOverride');
  await sleep(800);
  await tap(' ');
  await sleep(2500);
  const d2 = await step('D2-ride-space-goes-on');
  // F) A tour without videos: narrated as before, no card.
  await load(`${BASE}?tour=${FELL}`);
  await tap('Enter');
  await sleep(1500);
  const f0 = await ev('window.__vtour.track.stops[0].panoS');
  await ev(`window.__vtour.jump(${f0})`);
  await sleep(2500);
  const f1 = await step('F1-no-videos');
  const checks = {
    startKeyHeld: a1.card && a1.dwell?.stop === 0 && a1.s < 1,
    freshPressWalksOn: !a2.card && !a2.dwell && a2.s > a1.s + 0.5,
    heldIntoStop: b1.card && b1.dwell?.stop === 1 && Math.abs(b1.s - pg) < 0.1,
    walkedOn: !c1.card && c1.s > pg + 1,
    backIntoStopOffered: (c2.card || c2.offered) && Math.abs(c2.s - pg) < 0.06,
    rideHeldPastNarration: d1.card && d1.dwell?.stop === 1 && d1.dwell.t > narrS + 1.5,
    smallPanelFits: e1.card && e1.cardFits === true,
    rideSpaceGoesOn: !d2.dwell && Math.abs(d2.v) > 0,
    noVideosNarrated: !f1.card && !f1.offered && f1.narrStop === '0',
    noErrors: errors.length === 0,
  };
  out.checks = checks;
  out.ok = Object.values(checks).every(Boolean);
  out.errors = errors;
  fs.writeFileSync(path.join(OUT, 'stophold-check.json'), JSON.stringify(out, null, 1));
  console.log(JSON.stringify({ ok: out.ok, checks, errors: errors.slice(0, 5), steps: out.steps.map((x) => ({ n: x.name, s: x.s, mode: x.mode, v: x.v, dwell: x.dwell,
    hold: x.hold, card: x.card, offered: x.offered, narrStop: x.narrStop, host: x.host, side: x.side, stage: x.stage, cardRect: x.cardRect, fits: x.cardFits, scroll: x.cardScroll })), wallS: Math.round(process.uptime()) }, null, 1));
} catch (e) {
  console.log(JSON.stringify({ error: String(e?.stack || e).slice(0, 600), errors: errors.slice(0, 5), steps: out.steps.map((x) => x.name) }));
  try { await shot('zz-failure'); } catch { /* gone */ }
} finally {
  try { ws?.close(); } catch { /* closed */ }
  cleanup();
  lock.release();
  process.exit(0);
}
