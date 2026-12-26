// Does the drone film keep up with the walker, and how much does it seek? Headless, in real time
// (the page's own clock: the film plays continuously, so the tour must move continuously too): Walk held at 1x for WALK_S, then Shift-run for
// RUN_S, then let go and a minimap jump (to s JUMP_S) and stand for STAND_S. Every 0.5 s it logs the
// sync error (the film time the place wants minus the film's currentTime, seconds), the film's
// playbackRate, readyState and the seeks so far. Under scripts/headless-guard.mjs (cpu.lock and
// gpu.lock, 1 GB free, below-normal priority, a hard limit).
//
//   node scripts/drone-check.mjs <outDir> [url] [--walk 30] [--run 30] [--stand 12] [--jump 900]
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { guard, killTree, trackEdge } from './headless-guard.mjs';

const pos = process.argv.slice(2).filter((a, i, all) => !a.startsWith('--') && !(all[i - 1] || '').startsWith('--'));
const opt = (k, d) => { const i = process.argv.indexOf(`--${k}`); return i > 0 ? +process.argv[i + 1] : d; };
const OUT = pos[0] || 'drone-out';
const BASE = pos[1] || 'http://127.0.0.1:4177/';
const WALK_S = opt('walk', 30);
const RUN_S = opt('run', 30);
const STAND_S = opt('stand', 12);
const JUMP_S = opt('jump', 900);
const RIDE_S = opt('ride', 0);
const PORT = 9365;
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(OUT, { recursive: true });
const lock = await guard({ purpose: 'v-tour drone-check', gpu: true, minFreeGb: 2, limitS: 300 });
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'vtour-'));
const edge = spawn(EDGE, ['--headless=new', `--user-data-dir=${PROFILE}`, '--window-size=960,540', '--use-angle=d3d11', '--disable-sync',
  '--autoplay-policy=no-user-gesture-required', `--remote-debugging-port=${PORT}`, '--no-first-run',
  '--disable-background-timer-throttling', '--disable-renderer-backgrounding', 'about:blank'], { stdio: 'ignore' });
trackEdge(edge, { port: PORT, profile: PROFILE, purpose: 'drone-check' });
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
const KEYS = { Enter: 13, ArrowUp: 38, Shift: 16, m: 77, ' ': 32 };
const key = (type, k, mod = 0) => send('Input.dispatchKeyEvent', { type, key: k, code: k === 'Shift' ? 'ShiftLeft' : k, windowsVirtualKeyCode: KEYS[k], modifiers: mod });
const SAMPLE = `(() => { const V = window.__vtour; const d = document.getElementById('dvideo'); const t = V.tour;
  const want = V.sync.droneTime(t.s, t.dwell ? t.dwell.stop : null, t.dwell ? t.dwell.t : 0);
  const b = d.buffered; let inBuf = false; for (let i = 0; i < b.length; i += 1) if (want >= b.start(i) && want <= b.end(i)) inBuf = true;
  return { s: +t.s.toFixed(1), sp: +(t.speed || 0).toFixed(2), err: +(want - d.currentTime).toFixed(2), rate: +d.playbackRate.toFixed(2), rs: d.readyState,
    paused: d.paused, seeking: d.seeking, seeks: V.stats.drone.seeks, inBuf, src: !!d.getAttribute('src'), dwell: !!t.dwell, drone: V.droneStats ? V.droneStats() : null }; })()`;

const log = [];
const phase = async (name, seconds) => {
  for (let x = 0; x < seconds; x += 0.5) {
    await sleep(500);
    log.push({ phase: name, ...(await ev(SAMPLE)) });
  }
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
  });
  await send('Runtime.enable');
  await send('Page.navigate', { url: BASE });
  for (let i = 0; i < 120 && !(await ev('!!window.__vtour').catch(() => false)); i += 1) await sleep(500);
  await sleep(1500);
  await key('keyDown', 'Enter');
  await key('keyUp', 'Enter');
  await phase('start', 2);
  // Off the first stop's dwell: hold the arrow (a press leaves the dwell).
  await key('keyDown', 'ArrowUp');
  await phase('walk', WALK_S);
  await key('keyDown', 'Shift', 8);
  await key('keyDown', 'ArrowUp', 8);
  await phase('run', RUN_S);
  await key('keyUp', 'ArrowUp', 8);
  await key('keyUp', 'Shift');
  await phase('stop', 3);
  if (RIDE_S > 0) {
    // Ride at its default 6 m/s.
    for (const k of ['m', ' ']) {
      await send('Input.dispatchKeyEvent', { type: 'keyDown', key: k, code: k === ' ' ? 'Space' : 'KeyM', windowsVirtualKeyCode: KEYS[k], text: k });
      await send('Input.dispatchKeyEvent', { type: 'keyUp', key: k, code: k === ' ' ? 'Space' : 'KeyM', windowsVirtualKeyCode: KEYS[k] });
      await sleep(200);
    }
    await phase('ride', RIDE_S);
    await send('Input.dispatchKeyEvent', { type: 'keyDown', key: ' ', code: 'Space', windowsVirtualKeyCode: 32, text: ' ' });
    await send('Input.dispatchKeyEvent', { type: 'keyUp', key: ' ', code: 'Space', windowsVirtualKeyCode: 32 });
    await phase('stop2', 3);
  }
  const mp = await ev(`window.__vtour.minimap.clientAt(${JUMP_S})`);
  if (mp) {
    await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: mp.x, y: mp.y, button: 'left', clickCount: 1 });
    await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: mp.x, y: mp.y, button: 'left', clickCount: 1 });
  } else await ev(`window.__vtour.jump(${JUMP_S})`); // no minimap on this tour: what a click would do
  await phase('jump', STAND_S);
  const sum = {};
  for (const ph of ['walk', 'run', 'ride', 'jump']) {
    if (!log.some((x) => x.phase === ph)) continue;
    const L = log.filter((x) => x.phase === ph && !x.dwell);
    const errs = L.map((x) => Math.abs(x.err)).sort((a, b) => a - b);
    const first = log.find((x) => x.phase === ph);
    const last = L[L.length - 1] || first;
    sum[ph] = { samples: L.length, medianErrS: errs[errs.length >> 1] ?? null, p90ErrS: errs[Math.floor(errs.length * 0.9)] ?? null,
      maxErrS: errs[errs.length - 1] ?? null, seeks: last && first ? last.seeks - first.seeks : null,
      meanRate: L.length ? +(L.reduce((a, x) => a + (x.paused ? 0 : x.rate), 0) / L.length).toFixed(2) : null,
      rsBelow3: L.filter((x) => x.rs < 3).length, sFrom: first?.s, sTo: last?.s,
      pausedWhileMoving: L.filter((x) => x.paused && x.sp > 0.3).length, rateSwing: L.length ? +(Math.max(...L.map((x) => x.rate)) - Math.min(...L.filter((x) => !x.paused).map((x) => x.rate).concat([0]))).toFixed(2) : null };
  }
  // After the jump: how long until the film is within 1 s of the place.
  const j = log.filter((x) => x.phase === 'jump');
  const k = j.findIndex((x) => Math.abs(x.err) < 1);
  sum.jump.settleS = k >= 0 ? k * 0.5 : null;
  sum.film = await ev(`({ src: document.getElementById('dvideo').src.slice(0, 5), stats: window.__vtour.droneStats ? window.__vtour.droneStats() : null,
    storageOnVideo: [...document.querySelectorAll('video')].filter((v) => /^https?:/.test(v.currentSrc || v.src)).map((v) => v.id) })`);
  const out = { base: BASE, sum, errors, log };
  fs.writeFileSync(path.join(OUT, 'drone-check.json'), JSON.stringify(out));
  console.log(JSON.stringify({ sum, errors: errors.slice(0, 5), wallS: Math.round(process.uptime()) }, null, 1));
} catch (e) {
  console.log(JSON.stringify({ error: String(e?.stack || e).slice(0, 600), errors: errors.slice(0, 5) }));
} finally {
  try { ws?.close(); } catch { /* closed */ }
  cleanup();
  lock.release();
  process.exit(0);
}
