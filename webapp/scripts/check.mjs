// Headless check of the v-tour player against the dev server (local package, no sign-in): drives
// the real keys and mouse through Edge's DevTools protocol on the CPU (SwiftShader) and saves a
// screenshot of each mode plus a JSON log of the state, the drone sync error and page errors.
//
//   node scripts/check.mjs [outDir] [url]        (dev server on 4177: npm run dev)

import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { guard, trackEdge } from './headless-guard.mjs';

const OUT = process.argv[2] || 'check-out';
const URL_ = process.argv[3] || 'http://127.0.0.1:4177/';
const PORT = 9351;
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(OUT, { recursive: true });
// The shared PC's rules (scripts/headless-guard.mjs): cpu.lock and gpu.lock, 2 GB free, below-normal, a hard limit.
const lock = await guard({ purpose: 'v-tour check', gpu: true, limitS: 420 });
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'vtour-')); // removed at the end (they reached 10 GB once)
const edge = spawn(EDGE, ['--headless=new', `--user-data-dir=${PROFILE}`,
  '--window-size=1600,760', '--use-angle=d3d11', '--autoplay-policy=no-user-gesture-required',
  `--remote-debugging-port=${PORT}`, '--no-first-run', '--disable-sync', 'about:blank'], { stdio: 'ignore' });
trackEdge(edge, { port: PORT, profile: PROFILE, purpose: 'check' });
lock.onTimeout(() => { spawnSync('taskkill', ['/PID', String(edge.pid), '/T', '/F'], { stdio: 'ignore' }); });
let ws;
let n = 1;
const pending = new Map();
const errors = [];
const send = (method, params = {}) => new Promise((r) => { const i = n++; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
const ev = async (e) => {
  const m = await send('Runtime.evaluate', { expression: e, returnByValue: true, awaitPromise: true });
  if (m.result?.exceptionDetails) throw new Error(m.result.exceptionDetails.exception?.description || e);
  return m.result?.result?.value;
};
const KEYS = { Shift: 16, ArrowUp: 38, ArrowDown: 40, ' ': 32, Enter: 13, '+': 187, '-': 189, m: 77, r: 82, d: 68, c: 67, t: 84, '?': 191 };
const key = async (k, type) => send('Input.dispatchKeyEvent', { type, key: k, code: k === 'Shift' ? 'ShiftLeft' : k.length === 1 ? `Key${k.toUpperCase()}` : k,
  windowsVirtualKeyCode: KEYS[k], text: type === 'keyDown' && k.length === 1 ? k : undefined });
const tap = async (k) => { await key(k, 'keyDown'); await sleep(40); await key(k, 'keyUp'); };
const shot = async (name) => {
  const m = await send('Page.captureScreenshot', { format: 'jpeg', quality: 85 });
  fs.writeFileSync(path.join(OUT, `${name}.jpg`), Buffer.from(m.result.data, 'base64'));
  return name;
};
const state = () => ev(`(() => { const V = window.__vtour; const t = V.tour; const d = document.getElementById('dvideo');
  const st = { s: +t.s.toFixed(3), mode: t.mode, v: +t.v.toFixed(2), k: t.k, step: t.step ? t.step.i : null, dwell: t.dwell ? t.dwell.stop : null,
    stride: t.stride ? t.stride.kind : null, holdV: t.stride?.v ?? null, gaitHz: V.gaitHz ?? null, glide: !!t.step?.glide, stepMode: t.stepMode, strideM: t.strideM, strides: t.strides,
    clipTime: +(document.querySelector('.clip.on')?.currentTime ?? -1).toFixed(3), lookable: document.getElementById('stage').classList.contains('lookable'),
    paused: t.paused, look: t.look, view: V.view(), droneT: +d.currentTime.toFixed(2), dronePaused: d.paused,
    droneTarget: +V.sync.droneTime(t.s, t.dwell ? t.dwell.stop : null, t.dwell ? t.dwell.t : 0).toFixed(2),
    clipOn: [...document.querySelectorAll('.clip.on')].map((e) => e.id), shake: document.getElementById('shake').style.transform, fps: +V.fps.value.toFixed(1),
    clipLoads: V.stats.clips.loads, droneSeeks: V.stats.drone.seeks,
    figure: V.figure ? { x: Math.round(V.figure.x), y: Math.round(V.figure.y), ppm: +V.figure.ppm.toFixed(2), fwd: V.figure.fwd.map((x) => +x.toFixed(3)) } : null, trail: V.settings.trail };
  const ll = V.track.latLonAt(t.s); const pose = V.sync.poseAt(d.currentTime);
  st.pose = { lat: +pose.lat.toFixed(6), lon: +pose.lon.toFixed(6), alt: pose.alt, heading: pose.heading, pitch: pose.pitch };
  st.here = ll;
  return st; })()`);

const log = { url: URL_, steps: [] };
try {
  for (let i = 0; i < 60 && !ws; i += 1) {
    try {
      const pg = await (await fetch(`http://127.0.0.1:${PORT}/json/new?about:blank`, { method: 'PUT' })).json(); // its own tab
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
  await send('Page.navigate', { url: URL_ });
  for (let i = 0; i < 120 && !(await ev('!!window.__vtour').catch(() => false)); i += 1) await sleep(500);
  await sleep(2500);
  const step = async (name, extra = {}) => { const st = await state(); log.steps.push({ name, file: await shot(name), ...st, ...extra }); return st; };
  await step('00-start-screen');
  await tap('Enter'); // start: the first stop's dwell and narration
  await sleep(3500);
  await step('01-stopped-at-first-stop');
  // Look around: drag left 300 px, then wheel zoom in.
  const box = await ev(`(() => { const r = document.getElementById('stage').getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()`);
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: box[0], y: box[1], button: 'left', clickCount: 1 });
  for (let j = 1; j <= 10; j += 1) { await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: box[0] - j * 30, y: box[1] + j * 3, button: 'left', buttons: 1 }); await sleep(30); }
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: box[0] - 300, y: box[1] + 30, button: 'left', clickCount: 1 });
  await send('Input.dispatchMouseEvent', { type: 'mouseWheel', x: box[0], y: box[1], deltaX: 0, deltaY: -300 });
  await sleep(800);
  await step('02-look-around');
  await tap('r');
  await sleep(1200);
  // Stride mode (the default): leave the stop with three taps, one stride each, then stand mid-step.
  const s0 = (await state()).s;
  const strides = [];
  for (let j = 0; j < 3; j += 1) {
    await tap('ArrowUp');
    await sleep(900);
    const st = await state();
    strides.push({ s: st.s, d: +(st.s - s0).toFixed(3), view: st.view.kind, still: st.view.still, time: st.view.time, clipTime: st.clipTime });
  }
  await step('02b-stride-x3-mid-step', { strides });
  // A drag between panos glides to the nearer pano first, then looks around.
  // (A still press is a hold, which walks on: the drag moves at once, then waits to arrive.)
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: box[0], y: box[1], button: 'left', clickCount: 1 });
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: box[0] + 15, y: box[1], button: 'left', buttons: 1 });
  const glide = await state();
  for (let j = 0; j < 30 && !(await state()).lookable; j += 1) {
    await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: box[0] + 15 + (j % 2), y: box[1], button: 'left', buttons: 1 });
    await sleep(100);
  }
  for (let j = 1; j <= 10; j += 1) { await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: box[0] + 15 + j * 25, y: box[1], button: 'left', buttons: 1 }); await sleep(30); }
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: box[0] + 265, y: box[1], button: 'left', clickCount: 1 });
  await sleep(500);
  await step('02c-drag-glided-to-pano', { glideStart: { s: glide.s, glide: glide.glide, step: glide.step } });
  await tap('r');
  await sleep(1200);
  // Walk: hold up for 4 s.
  await key('ArrowUp', 'keyDown');
  await sleep(1300);
  await step('03-walk-moving');
  await sleep(700);
  await step('04-walk-moving-2');
  await sleep(2000);
  await key('ArrowUp', 'keyUp');
  await sleep(2500);
  await step('05-walk-standing');
  await tap('c'); // the walker, centred 2x
  await sleep(2000);
  await step('05b-walk-figure-centred');
  await tap('c');
  await tap('ArrowDown');
  await sleep(500);
  await step('06-walk-back');
  for (let j = 0; j < 40 && ((await state()).step != null || (await state()).stride != null); j += 1) await sleep(250);
  // Shift with the held arrow: run at 3x the pace (the HUD says run), easing back to the walk on release.
  const hud = () => ev("document.getElementById('hud').textContent");
  const speed = () => ev('window.__vtour.tour.speed');
  await key('ArrowUp', 'keyDown');
  await sleep(1200);
  const walkV = await speed();
  await key('Shift', 'keyDown');
  await sleep(1500);
  const runV = await speed();
  const runHud = await hud();
  await key('Shift', 'keyUp');
  await sleep(1500);
  const backV = await speed();
  const backHud = await hud();
  await key('ArrowUp', 'keyUp');
  for (let j = 0; j < 40 && (await state()).stride != null; j += 1) await sleep(250);
  await step('06b-shift-run', { run: { walkV: +walkV.toFixed(2), runV: +runV.toFixed(2), backV: +backV.toFixed(2), runHud, backHud } });
  // A click on the minimap's route: the nearest pano there, stopped, facing ahead; nothing narrated.
  const mp = await ev('window.__vtour.minimap.clientAt(300)');
  const narr0 = await ev('window.__vtour.narr.paused');
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: mp.x, y: mp.y, button: 'left', clickCount: 1 });
  await sleep(60);
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: mp.x, y: mp.y, button: 'left', clickCount: 1 });
  await sleep(2500);
  await step('06c-minimap-jump', { jump: { to: 300, narrPausedBefore: narr0, narrPaused: await ev('window.__vtour.narr.paused') } });
  // Ride.
  await tap('m');
  await tap(' ');
  await sleep(5000);
  await step('07-ride-6mps');
  await tap('+');
  await tap('+');
  await sleep(4000);
  await step('08-ride-15mps');
  await tap('c');
  await sleep(2500);
  await step('08b-ride-centred');
  await tap('t'); // the route trail on (off by default)
  await sleep(800);
  await step('08c-ride-centred-trail-on');
  await tap('t');
  await tap('c');
  await tap('d'); // picture in picture
  await sleep(2500);
  await step('09-ride-pip');
  await tap('d'); // off
  await sleep(1000);
  await step('10-ride-drone-off');
  await tap('d'); // back to side by side
  await tap(' ');
  await sleep(6000);
  await step('11-ride-paused');
  // Ride on to the Preston Gardens stop (s ~ 550).
  await tap(' ');
  await tap('+');
  for (let j = 0; j < 90; j += 1) {
    const st = await state();
    if (st.dwell === 1) break;
    await sleep(1000);
  }
  await sleep(2500);
  await step('12-ride-at-stop-2');
  log.errors = errors;
  fs.writeFileSync(path.join(OUT, 'check.json'), JSON.stringify(log, null, 1));
  console.log(JSON.stringify({ steps: log.steps.map((s) => ({ n: s.name, s: s.s, mode: s.mode, v: s.v, view: s.view.kind, dwell: s.dwell,
    droneT: s.droneT, target: s.droneTarget, clipOn: s.clipOn, run: s.run, jump: s.jump })), errors }, null, 1));
} finally {
  try { ws?.close(); } catch { /* closed */ }
  spawnSync('taskkill', ['/PID', String(edge.pid), '/T', '/F'], { stdio: 'ignore' });
  await sleep(1000);
  fs.rmSync(PROFILE, { recursive: true, force: true, maxRetries: 40, retryDelay: 750 });
  lock.release();
}
