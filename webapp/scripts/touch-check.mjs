// Headless touch check of the v-tour player against the dev server (local package, no sign-in), in
// emulated tablet and phone viewports with real touch input (CDP Input.dispatchTouchEvent): start,
// three taps, a hold-walk, the back button, drag look, pinch, double tap, Ride with − / pause / +, the
// layout button and the settings panel by touch. Checks page errors, horizontal overflow, controls of
// at least 44 px and the controls' idle fade; saves stills and a JSON log per viewport.
//
//   node scripts/touch-check.mjs [outDir] [url] [WxH,WxH,...]
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { guard, trackEdge } from './headless-guard.mjs';

const OUT = process.argv[2] || 'touch-out';
const URL_ = process.argv[3] || 'http://127.0.0.1:4177/';
const SIZES = (process.argv[4] || '1180x820,820x1180,1024x768,844x390').split(',').map((v) => v.split('x').map(Number));
const PORT = 9357;
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(OUT, { recursive: true });
// The shared PC's rules (scripts/headless-guard.mjs): cpu.lock and gpu.lock, 2 GB free, below-normal, a hard limit.
const lock = await guard({ purpose: 'v-tour touch-check', gpu: true, limitS: 420 });
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'vtour-')); // removed at the end
const edge = spawn(EDGE, ['--headless=new', `--user-data-dir=${PROFILE}`, '--window-size=1400,1300', '--use-angle=d3d11',
  '--autoplay-policy=no-user-gesture-required', `--remote-debugging-port=${PORT}`, '--no-first-run', '--disable-sync',
  'about:blank'], { stdio: 'ignore' });
trackEdge(edge, { port: PORT, profile: PROFILE, purpose: 'touch-check' });
lock.onTimeout(() => { spawnSync('taskkill', ['/PID', String(edge.pid), '/T', '/F'], { stdio: 'ignore' }); });
let ws;
let n = 1;
const pending = new Map();
let errors = [];
const send = (method, params = {}) => new Promise((r) => { const i = n++; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
const ev = async (e) => {
  const m = await send('Runtime.evaluate', { expression: e, returnByValue: true, awaitPromise: true });
  if (m.result?.exceptionDetails) throw new Error(m.result.exceptionDetails.exception?.description || e);
  return m.result?.result?.value;
};
const touch = (type, pts) => send('Input.dispatchTouchEvent', { type, touchPoints: pts.map(([x, y], id) => ({ x, y, id, radiusX: 8, radiusY: 8, force: 1 })) });
async function tapAt(x, y, holdMs = 60) {
  await touch('touchStart', [[x, y]]);
  await sleep(holdMs);
  await touch('touchEnd', []);
}
async function dragFrom(x, y, dx, dy, steps = 12, ms = 300) {
  await touch('touchStart', [[x, y]]);
  for (let j = 1; j <= steps; j += 1) {
    await touch('touchMove', [[x + (dx * j) / steps, y + (dy * j) / steps]]);
    await sleep(ms / steps);
  }
  await touch('touchEnd', []);
}
async function pinch(x, y, d0, d1, steps = 10) {
  await touch('touchStart', [[x - d0 / 2, y], [x + d0 / 2, y]]);
  for (let j = 1; j <= steps; j += 1) {
    const d = d0 + ((d1 - d0) * j) / steps;
    await touch('touchMove', [[x - d / 2, y], [x + d / 2, y]]);
    await sleep(30);
  }
  await touch('touchEnd', []);
}
const centre = (sel) => ev(`(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) return null; const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()`);
const tapEl = async (sel, ms) => { const c = await centre(sel); if (!c) throw new Error(`no ${sel}`); await tapAt(c[0], c[1], ms); };
const state = () => ev(`(() => { const V = window.__vtour; const t = V.tour;
  return { s: +t.s.toFixed(3), mode: t.mode, k: t.k, stride: t.stride ? t.stride.kind : null, paused: t.paused, rideIdx: t.rideIdx,
    v: +t.v.toFixed(2), look: { yaw: +t.look.yaw.toFixed(1), pitch: +t.look.pitch.toFixed(1), fov: +t.look.fov.toFixed(1) },
    layout: V.settings.layout, minimap: V.settings.minimap, panel: !document.getElementById('panel').hidden,
    touch: document.body.classList.contains('touch'), idle: document.getElementById('touchui').classList.contains('idle'),
    coarse: matchMedia('(pointer: coarse)').matches, gestures: V.gestures.slice(-8), figure: !!V.figure,
    speedLabel: document.getElementById('r-speed').textContent }; })()`);
// Layout checks: horizontal overflow, controls under 44 px, controls outside the viewport.
const audit = () => ev(`(() => {
  const W = innerWidth, H = innerHeight;
  const overflow = Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - W;
  const vis = (e) => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e); return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && !e.closest('[hidden]'); };
  const sel = '.tbtn, #begin, #panel-close, #panel button, #panel select, #panel input[type=range], #panel label';
  const small = [], outside = [];
  for (const e of document.querySelectorAll(sel)) {
    if (!vis(e)) continue;
    const r = e.getBoundingClientRect();
    const name = e.id || e.getAttribute('aria-label') || e.dataset.mode || e.textContent.trim().slice(0, 24);
    if (r.width < 44 || r.height < 44) small.push(name + ' ' + Math.round(r.width) + 'x' + Math.round(r.height));
    if (!e.closest('#panel') && (r.left < 0 || r.top < 0 || r.right > W + 0.5 || r.bottom > H + 0.5)) outside.push(name);
  }
  const ctl = [...document.querySelectorAll('#touchui .tbtn, #r-speed')].filter(vis).map((e) => [e.id || e.dataset.mode || e.textContent.trim(), e.getBoundingClientRect()]);
  const overlaps = [];
  for (let i = 0; i < ctl.length; i += 1) for (let j = i + 1; j < ctl.length; j += 1) {
    const a = ctl[i][1], b = ctl[j][1];
    if (a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1) overlaps.push(ctl[i][0] + '/' + ctl[j][0]);
  }
  const views = document.getElementById('views').getBoundingClientRect();
  const st = document.getElementById('stage').getBoundingClientRect(), ds = document.getElementById('dstage').getBoundingClientRect();
  return { W, H, overflow, small, outside, overlaps, stage: [Math.round(st.width), Math.round(st.height)], dstage: [Math.round(ds.width), Math.round(ds.height)],
    stacked: ds.top >= st.bottom - 1, views: [Math.round(views.width), Math.round(views.height)] };
})()`);

const log = { url: URL_, viewports: [] };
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
  for (const [W, H] of SIZES) {
    const tag = `${W}x${H}`;
    errors = [];
    const vp = { tag, steps: [] };
    log.viewports.push(vp);
    const shot = async (name) => {
      const m = await send('Page.captureScreenshot', { format: 'jpeg', quality: 82 });
      fs.writeFileSync(path.join(OUT, `${tag}-${name}.jpg`), Buffer.from(m.result.data, 'base64'));
    };
    const step = async (name, extra = {}, still = false) => {
      const st = await state();
      vp.steps.push({ name, ...st, ...extra });
      if (still) await shot(name);
      return st;
    };
    await send('Emulation.setDeviceMetricsOverride', { width: W, height: H, deviceScaleFactor: 1, mobile: true,
      screenOrientation: { type: W > H ? 'landscapePrimary' : 'portraitPrimary', angle: W > H ? 90 : 0 } });
    await send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await send('Storage.clearDataForOrigin', { origin: new URL(URL_).origin, storageTypes: 'local_storage' });
    await send('Page.navigate', { url: URL_ });
    for (let i = 0; i < 120 && !(await ev('!!window.__vtour').catch(() => false)); i += 1) await sleep(500);
    await sleep(2500);
    vp.auditStart = await audit();
    await step('00-start', {}, true);
    await tapEl('#begin');
    await sleep(3000);
    await step('01-started');
    // Three taps on the street view: one stride each.
    const sc = await centre('#stage');
    const taps = [];
    for (let j = 0; j < 3; j += 1) {
      await tapAt(sc[0], sc[1]);
      await sleep(900);
      taps.push((await state()).s);
    }
    await step('02-three-taps', { taps }, true);
    // Hold to walk on, then let go.
    await touch('touchStart', [[sc[0], sc[1]]]);
    await sleep(1800);
    const holding = await state();
    await touch('touchEnd', []);
    await sleep(2200);
    await step('03-hold-walk', { holding: { s: holding.s, stride: holding.stride } }, true);
    // A second finger during a hold: run while it stays down.
    const speed = () => ev('window.__vtour.tour.speed');
    await touch('touchStart', [[sc[0], sc[1]]]);
    await sleep(1300);
    const walkV = await speed();
    await touch('touchStart', [[sc[0], sc[1]], [sc[0] + 120, sc[1] + 40]]);
    await sleep(1500);
    const runV = await speed();
    const runHud = await ev("document.getElementById('hud').textContent");
    await touch('touchEnd', [[sc[0], sc[1]]]);
    await sleep(1500);
    const backV = await speed();
    await touch('touchEnd', []);
    for (let j = 0; j < 40 && (await state()).stride != null; j += 1) await sleep(250);
    await step('03b-two-finger-run', { run: { walkV: +walkV.toFixed(2), runV: +runV.toFixed(2), backV: +backV.toFixed(2), runHud } });
    // A tap on the minimap's route: a jump there (stopped), not a stride.
    const mp = await ev('window.__vtour.minimap.clientAt(250)');
    const strides0 = await ev('window.__vtour.tour.strides');
    await tapAt(mp.x, mp.y);
    await sleep(1500);
    await step('03c-minimap-jump', { jump: { to: 250, strides0, strides: await ev('window.__vtour.tour.strides') } }, true);
    // Back: a tap is a stride back.
    const before = (await state()).s;
    await tapEl('#t-back');
    await sleep(1000);
    await step('04-back', { before });
    // Drag to look around (glides to the nearer pano first), pinch to zoom, double tap to face ahead.
    for (let j = 0; j < 20 && (await ev("document.getElementById('stage').classList.contains('lookable')")) === false; j += 1) {
      await dragFrom(sc[0], sc[1], 30, 0, 4, 120);
      await sleep(400);
    }
    await dragFrom(sc[0], sc[1], -180, 40);
    await sleep(300);
    const looked = await step('05-drag-look', {}, true);
    await pinch(sc[0], sc[1], 80, 240);
    await sleep(300);
    await step('06-pinch', { fovBefore: looked.look.fov });
    await tapAt(sc[0], sc[1], 50);
    await sleep(60);
    await tapAt(sc[0] + 4, sc[1] + 3, 50);
    await sleep(1500);
    await step('07-double-tap-face-ahead');
    // Ride: the switch, go, faster, slower, pause.
    await tapEl('#t-mode .tbtn[data-mode="ride"]');
    await sleep(300);
    await tapEl('#r-pause');
    await sleep(2500);
    const go = await step('08-ride-go');
    await tapEl('#r-faster');
    await sleep(1500);
    const faster = await step('09-ride-faster', {}, true);
    vp.auditRide = await audit();
    await tapEl('#r-slower');
    await sleep(800);
    await step('10-ride-slower', { idxFaster: faster.rideIdx, idxGo: go.rideIdx });
    await tapEl('#r-pause');
    await sleep(2500);
    await step('11-ride-paused', {}, true);
    // Tap on the street in Ride: go again, tap again: pause.
    await tapAt(sc[0], sc[1]);
    await sleep(600);
    const tapGo = await state();
    await tapAt(sc[0], sc[1]);
    await sleep(600);
    await step('12-ride-tap-pause', { tapGoPaused: tapGo.paused });
    // Layout button: picture in picture, off, side by side; a still of picture in picture.
    const layouts = [];
    await tapEl('#t-layout');
    await sleep(600);
    layouts.push((await state()).layout);
    vp.auditPip = await audit();
    await shot('13-pip');
    await tapEl('#t-layout');
    await sleep(400);
    layouts.push((await state()).layout);
    await tapEl('#t-layout');
    await sleep(600);
    layouts.push((await state()).layout);
    await step('14-layouts', { layouts });
    // Settings by touch: open, toggle the minimap, scroll the panel by dragging, close.
    await tapEl('#t-settings');
    await sleep(400);
    const mm0 = (await state()).minimap;
    await ev("document.getElementById('opt-minimap').scrollIntoView({ block: 'center' })");
    await sleep(200);
    await tapEl('#opt-minimap');
    await sleep(300);
    const mm1 = (await state()).minimap;
    vp.auditPanel = await audit();
    const pc = await centre('#panel');
    const scroll0 = await ev("document.getElementById('panel').scrollTop");
    await dragFrom(pc[0], pc[1] + 80, 0, -160, 10, 300);
    await sleep(500);
    const scroll1 = await ev("document.getElementById('panel').scrollTop");
    const scrollable = await ev("(() => { const p = document.getElementById('panel'); return p.scrollHeight > p.clientHeight + 2; })()");
    await shot('15-settings');
    await ev("document.getElementById('opt-minimap').scrollIntoView({ block: 'center' })");
    await sleep(200);
    await tapEl('#opt-minimap'); // back on
    await tapEl('#panel-close');
    await sleep(300);
    await step('16-settings', { minimapToggle: [mm0, mm1], scroll: [scroll0, scroll1], scrollable });
    // Idle fade after 4 s without input; back on a touch.
    await sleep(4600);
    const idle = (await state()).idle;
    await tapAt(5, H / 2);
    await sleep(200);
    await step('17-idle', { idleAfter4s: idle });
    vp.auditEnd = await audit();
    vp.errors = errors.slice();
  }
  fs.writeFileSync(path.join(OUT, 'touch-check.json'), JSON.stringify(log, null, 1));
  console.log(JSON.stringify(log.viewports.map((v) => ({ tag: v.tag, errors: v.errors, audit: [v.auditStart, v.auditRide, v.auditPip, v.auditPanel, v.auditEnd].map((a) => ({ overflow: a.overflow, small: a.small, outside: a.outside, overlaps: a.overlaps, stacked: a.stacked, stage: a.stage, dstage: a.dstage })) })), null, 1));
} finally {
  try { ws?.close(); } catch { /* closed */ }
  spawnSync('taskkill', ['/PID', String(edge.pid), '/T', '/F'], { stdio: 'ignore' });
  await sleep(1000);
  fs.rmSync(PROFILE, { recursive: true, force: true, maxRetries: 40, retryDelay: 750 });
  lock.release();
}
