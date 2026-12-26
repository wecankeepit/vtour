// Ride (or walk) the route headless and check that the street view follows s. The page runs on a
// simulated clock (?check=1: the harness advances it 0.5 s at a time, SIM_RATIO times faster than real
// time, frames at most 10 a second), so a whole-route ride takes a minute or two; after each step it
// logs s, the step or pano the street view shows (a clip and its readyState / currentTime, or a pano)
// and the loads in flight. A run fails if what is shown lags s by more than one pano gap for more
// than 1 s (simulated), or the picture stops changing while s moves on.
// Rules for the shared PC (scripts/headless-guard.mjs): cpu.lock (and gpu.lock: the real GPU, d3d11,
// unless --swiftshader), skipped under 2 GB free, below-normal priority, 960x540, a hard time limit.
//
//   node scripts/ride-sync.mjs <outDir> <speed m/s: 6|10|15|25> <net: none|20mbit|5mbit> [url] [maxSimSeconds]
//     [--ratio <sim/real, default 3>] [--limit <wall seconds, default 420>] [--swiftshader]
//     [--offline-at <s> --offline-for <seconds>] [--urldelay <ms>] [--urlfail <0..1>]
//     [--walk] [--ride-to <s>] [--run] [--min-s <s>] [--stop-at <s>]
// --walk holds the up arrow in Walk (stride mode, default pace) from the start (at a stop's dwell it is
// pressed again); --ride-to <s> rides at <speed> to s first, pauses, M to Walk, then holds it (the owner's
// sequence); --run holds Shift with it.
// Besides the step lag it checks the picture itself: a shown clip's frame (its currentTime on the step)
// against s, and a picture that does not change while s moves on by more than a gap (frozen).
// Writes <outDir>/<ride|walk|ridewalk>-<speed>-<net>.json (samples, lag runs, clip share) and prints a summary line.
import { spawn } from 'node:child_process';
import { guard, killTree, trackEdge } from './headless-guard.mjs';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const [OUT = 'ride-out', SPEED = '6', NET = 'none', URL0 = 'http://127.0.0.1:4177/', MAXS = '900'] = process.argv.slice(2).filter((a, i, all) => !a.startsWith('--') && !(all[i - 1] || '').startsWith('--'));
const opt = (name, d) => { const i = process.argv.indexOf(`--${name}`); return i > 0 ? process.argv[i + 1] : d; };
const OFFLINE_AT = +opt('offline-at', -1);
const OFFLINE_FOR = +opt('offline-for', 3);
const qs = [opt('urldelay', null) && `urldelay=${opt('urldelay')}`, opt('urlfail', null) && `urlfail=${opt('urlfail')}`].filter(Boolean).join('&');
const WALK = process.argv.includes('--walk') || opt('ride-to', null) != null;
const RIDE_TO = +opt('ride-to', -1);
const RUN = process.argv.includes('--run');
const STOP_AT = +opt('stop-at', -1); // end the run once s gets here
const MIN_S = +opt('min-s', -1); // a run passes once it gets this far (default: the route's end)
const RATIO = +opt('ratio', 3);
const LIMIT_S = +opt('limit', 420);
const GPU = !process.argv.includes('--swiftshader');
const STEP_S = 0.5; // simulated seconds a sample
const qs2 = ['check=1', qs].filter(Boolean).join('&');
const URL_ = `${URL0}${URL0.includes('?') ? '&' : '?'}${qs2}`;
const NETS = {
  none: null,
  '20mbit': { offline: false, latency: 150, downloadThroughput: (20e6 / 8), uploadThroughput: (5e6 / 8) },
  '5mbit': { offline: false, latency: 150, downloadThroughput: (5e6 / 8), uploadThroughput: (2e6 / 8) },
};
const PORT = +opt('cdp', 9359);
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(OUT, { recursive: true });
const lock = await guard({ purpose: `v-tour ride-sync ${process.argv.slice(3).join(' ')}`, gpu: GPU, minFreeGb: 2, limitS: LIMIT_S });
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'vtour-')); // removed at the end
const edge = spawn(EDGE, ['--headless=new', `--user-data-dir=${PROFILE}`, '--window-size=960,540',
  ...(GPU ? ['--use-angle=d3d11'] : ['--use-angle=swiftshader', '--enable-unsafe-swiftshader']),
  '--disable-sync', '--autoplay-policy=no-user-gesture-required', `--remote-debugging-port=${PORT}`, '--no-first-run',
  '--disable-background-timer-throttling', '--disable-renderer-backgrounding', 'about:blank'], { stdio: 'ignore' });
trackEdge(edge, { port: PORT, profile: PROFILE, purpose: 'ride-sync' });
const cleanup = () => {
  killTree(edge.pid);
  try { fs.rmSync(PROFILE, { recursive: true, force: true, maxRetries: 10, retryDelay: 500 }); } catch { /* busy */ }
};
lock.onTimeout(cleanup);
let ws;
let n = 1;
const pending = new Map();
const errors = [];
// Every CDP call answers within 60 s or fails the run (a closed or hung page never stalls it).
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
const KEYS = { ' ': 32, Enter: 13, '+': 187, m: 77, d: 68, ArrowUp: 38, Shift: 16 };
const keyDown = (k) => send('Input.dispatchKeyEvent', { type: 'keyDown', key: k, code: k === 'Shift' ? 'ShiftLeft' : k, windowsVirtualKeyCode: KEYS[k], modifiers: RUN ? 8 : 0 });
const keyUp = (k) => send('Input.dispatchKeyEvent', { type: 'keyUp', key: k, code: k === 'Shift' ? 'ShiftLeft' : k, windowsVirtualKeyCode: KEYS[k], modifiers: RUN && k !== 'Shift' ? 8 : 0 });
const DRONE_OFF = process.argv.includes('--drone-off');
const tap = async (k) => {
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key: k, code: k === ' ' ? 'Space' : k.length === 1 ? `Key${k.toUpperCase()}` : k, windowsVirtualKeyCode: KEYS[k], text: k.length === 1 ? k : undefined });
  await sleep(40);
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key: k, windowsVirtualKeyCode: KEYS[k] });
};

// In the page: a sampler, called after each simulated step (its t is the simulated clock). The shown
// street position: the shown clip's step (its s range) or the shown pano's s.
const SAMPLER = `(() => {
  const V = window.__vtour;
  const stepOf = (u) => { if (!u) return null; for (const [p, e] of V.urls) { const val = e && typeof e === 'object' ? e.u : e; if (val === u) { const m = /steps\\/(\\d+)(r?)\\.mp4/.exec(p); if (m) return { i: +m[1], rev: !!m[2] }; } } return null; };
  window.__rideLog = [];
  performance.setResourceTimingBufferSize(20000);
  performance.clearResourceTimings();
  window.__rideSample = () => {
    const t = V.tour; const v = V.view(); const tr = V.track;
    const on = document.querySelector('.clip.on');
    const clip = on ? { step: stepOf(on.dataset.url), rs: on.readyState, ct: +on.currentTime.toFixed(2), err: on.error ? on.error.code : null } : null;
    const sp = V.shownPano ? V.shownPano() : null;
    const pk = sp ? sp.k : (typeof V.pano.shownKey() === 'number' ? V.pano.shownKey() : null);
    const psize = sp ? sp.size : null;
    const near = tr.nearestPano(t.s);
    const vids = [...document.querySelectorAll('.clip')].map((e) => ({ step: stepOf(e.dataset.url), rs: e.readyState, net: e.networkState, err: e.error ? e.error.code : null }));
    const urlsPending = [...V.urls.values()].filter((e) => !(e && typeof e === 'object' ? e.u : e)).length;
    let shownS = null; let shownWhat = null;
    let picS = null;
    if (clip && clip.step) { const st = tr.steps[clip.step.i]; shownWhat = 'clip' + clip.step.i; shownS = [st.s0, st.s1];
      const fr = Math.max(0, Math.min(1, clip.ct / tr.clipT)); picS = st.s0 + (clip.step.rev ? 1 - fr : fr) * (st.s1 - st.s0); }
    else if (pk != null) { shownWhat = 'pano' + pk + (psize ? ':' + psize : ''); shownS = [tr.panos[pk].s, tr.panos[pk].s]; picS = tr.panos[pk].s; }
    const lag = shownS == null ? 1e9 : t.s < shownS[0] ? shownS[0] - t.s : t.s > shownS[1] ? t.s - shownS[1] : 0;
    const { i } = tr.locate(t.s);
    const gap = Math.max(1, (tr.steps[i].s1 - tr.steps[i].s0));
    window.__rideLog.push({ t: +V.check.simT.toFixed(2), s: +t.s.toFixed(2), v: +t.v.toFixed(2), sp: +(t.speed || 0).toFixed(2), mode: t.mode,
      picS: picS == null ? null : +picS.toFixed(2), picLag: picS == null ? 1e9 : +Math.abs(t.s - picS).toFixed(2), vtime: v.time == null ? null : +v.time.toFixed(2),
      rate: v.rate == null ? null : +v.rate.toFixed(2), kind: v.kind, i: v.i ?? null,
      k: v.k ?? null, near, pano: pk, clip, shownWhat, lag: +lag.toFixed(2), gap: +gap.toFixed(1), paused: t.paused, dwell: !!t.dwell,
      vids, urlsPending, drone: (() => { const d = document.getElementById('dvideo'); return d ? { rs: d.readyState, net: d.networkState, paused: d.paused, seeking: d.seeking } : null; })(),
      narrNet: document.getElementById('narr')?.networkState ?? null, net: V.net ? (({ active, queued }) => ({ active: active.length, queued, labels: active.map((a) => a.label + '@' + a.ageS) }))(V.net.snapshot()) : null, plan: V.plan ? (({ clips, panos, reach }) => ({ clips: clips.map((c) => c.i), panos, reach }))(V.plan()) : null,
      loadS: V.clips.stats ? +(V.clips.stats.loadS || 0).toFixed(2) : null, panoInflight: V.pano.inflight ? V.pano.inflight() : null });
  };
  return true;
})()`;

const out = { url: URL_, speed: +SPEED, net: NET, offline: OFFLINE_AT >= 0 ? [OFFLINE_AT, OFFLINE_FOR] : null, ratio: RATIO, gpu: GPU };
// One simulated step: advance the page's clock STEP_S, give it STEP_S / RATIO of real time, sample.
let sampling = false;
const tick = async (sec = STEP_S) => {
  await ev(`window.__vtour.check.advance(${sec})`);
  await sleep((sec * 1000) / RATIO);
  if (sampling) await ev('window.__rideSample()');
};
const ticks = async (sec) => { for (let x = 0; x < sec - 1e-9; x += STEP_S) await tick(); };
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
  await send('Network.enable');
  await send('Network.setCacheDisabled', { cacheDisabled: true });
  if (NETS[NET]) await send('Network.emulateNetworkConditions', NETS[NET]);
  await send('Page.navigate', { url: URL_ });
  for (let i = 0; i < 240 && !(await ev('!!window.__vtour').catch(() => false)); i += 1) await sleep(500);
  await sleep(2000);
  await tap('Enter');
  await ticks(1.5);
  if (DRONE_OFF) { await tap('d'); await tap('d'); } // side by side -> picture in picture -> off
  await ev(SAMPLER);
  sampling = true;
  const holdUp = async () => { if (RUN) await keyDown('Shift'); await keyDown('ArrowUp'); };
  if (!WALK || RIDE_TO >= 0) {
    await tap('m');
    await tap(' ');
    const presses = { 6: 0, 10: 1, 15: 2, 25: 3 }[SPEED] ?? 0;
    for (let j = 0; j < presses; j += 1) await tap('+');
  }
  if (RIDE_TO >= 0) {
    // Ride to RIDE_TO (going on after stops), pause, wait for the brake onto a pano, M, hold the arrow.
    for (let j = 0; j < 4000; j += 1) {
      await tick();
      const st = await ev('({ s: window.__vtour.tour.s, v: window.__vtour.tour.v, paused: window.__vtour.tour.paused, dwell: !!window.__vtour.tour.dwell })');
      if (st.s >= RIDE_TO) break;
      if (st.paused && Math.abs(st.v) < 1e-6 && !st.dwell) await tap(' ');
    }
    await tap(' ');
    for (let j = 0; j < 40 && Math.abs(await ev('window.__vtour.tour.v')) > 1e-6; j += 1) await tick();
    await ticks(0.5);
    await tap('m');
    await ticks(1);
    out.walkFrom = await ev('window.__vtour.tour.s');
  }
  if (WALK) await holdUp();
  let offlineDone = OFFLINE_AT < 0;
  let lastS = 0;
  for (let simT = 0; simT < +MAXS; simT += 2 * STEP_S) {
    await tick();
    await tick();
    const st = await ev('({ s: window.__vtour.tour.s, end: window.__vtour.track.sMax, v: window.__vtour.tour.v, paused: window.__vtour.tour.paused })');
    lastS = st.s;
    if (!offlineDone && st.s >= OFFLINE_AT) {
      offlineDone = true;
      await send('Network.emulateNetworkConditions', { offline: true, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
      await ticks(OFFLINE_FOR * RATIO); // OFFLINE_FOR seconds of real time
      await send('Network.emulateNetworkConditions', NETS[NET] || { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
      out.offlineDoneAt = (await ev('window.__vtour.tour.s'));
    }
    if (st.s >= st.end - 0.5 || (STOP_AT >= 0 && st.s >= STOP_AT)) break;
    if (WALK) {
      // A stop's dwell ends the held walk: let go and hold the arrow again.
      const w = await ev('({ moving: !!(window.__vtour.tour.stride || window.__vtour.tour.step || window.__vtour.tour.pending) })');
      if (!w.moving) { await keyUp('ArrowUp'); await tick(); await keyDown('ArrowUp'); }
    } else if (st.paused && Math.abs(st.v) < 1e-6 && !(await ev('!!window.__vtour.tour.dwell'))) await tap(' '); // ended or paused: go on
  }
  const log = await ev('window.__rideLog');
  out.throttle = await ev("fetch('/dev-throttle-stats').then((r) => r.json()).catch(() => null)");
  out.netStats = await ev('window.__vtour.net ? window.__vtour.net.snapshot() : null');
  // Network timing of the files the street view needs: queueing before the request, and the transfer.
  out.timing = await ev(`(() => { const r = {}; for (const e of performance.getEntriesByType('resource')) {
    const k = ['panos-lo', 'panos', 'steps', 'drone'].find((d) => e.name.includes('/' + d + '/') || e.name.includes('%2F' + d + '%2F'));
    if (!k) continue; const x = r[k] || (r[k] = { n: 0, queue: 0, total: 0, max: 0, bytes: 0 });
    x.n += 1; x.queue += Math.max(0, (e.requestStart || e.startTime) - e.startTime); x.total += e.duration; x.max = Math.max(x.max, e.duration); x.bytes += e.transferSize || 0; }
    for (const x of Object.values(r)) { x.queueMs = Math.round(x.queue / x.n); x.avgMs = Math.round(x.total / x.n); x.maxMs = Math.round(x.max); x.MB = +(x.bytes / 1e6).toFixed(1); delete x.queue; delete x.total; delete x.max; delete x.bytes; }
    return r; })()`);
  // Lag runs: consecutive samples (moving or not) where the shown street position lags s by more than one gap.
  const runs = [];
  let cur = null;
  for (const x of log) {
    const bad = x.lag > x.gap;
    if (bad) {
      if (!cur) { cur = { t0: x.t, s0: x.s, maxLag: 0, what: x.shownWhat }; runs.push(cur); }
      cur.t1 = x.t; cur.s1 = x.s; cur.maxLag = Math.max(cur.maxLag, x.lag);
    } else cur = null;
  }
  for (const r of runs) r.seconds = +(r.t1 - r.t0 + STEP_S).toFixed(2);
  // The picture: the shown frame (a clip's frame on its step, or a pano) further than one gap from s
  // for over 1 s; and frozen: moving, the same picture (clip and frame, or pano) for over 1.5 s while
  // s goes on by more than a gap.
  const picRuns = [];
  cur = null;
  for (const x of log) {
    if (x.picLag > x.gap) {
      if (!cur) { cur = { t0: x.t, s0: x.s, maxLag: 0, what: x.shownWhat }; picRuns.push(cur); }
      cur.t1 = x.t; cur.s1 = x.s; cur.maxLag = Math.max(cur.maxLag, x.picLag);
    } else cur = null;
  }
  for (const r of picRuns) r.seconds = +(r.t1 - r.t0 + STEP_S).toFixed(2);
  const frozen = [];
  let fz = null;
  const closeFz = () => { if (fz && fz.t1 - fz.t0 > 1.5 && Math.abs(fz.s1 - fz.s0) > 1.5 * fz.gap) frozen.push(fz); };
  for (const x of log) {
    // A clip frame that stops while s moves on (a pano held is the frame-lag check's: on a long step
    // without a clip the nearest pano rightly stays up for half of it).
    const pic = x.clip ? `${x.shownWhat}@${x.clip.ct}` : `pano${x.t}`;
    if (fz && fz.pic === pic) { fz.t1 = x.t; fz.s1 = x.s; }
    else { closeFz(); fz = { pic, t0: x.t, t1: x.t, s0: x.s, s1: x.s, gap: x.gap }; }
  }
  closeFz();
  const moving = log.filter((x) => (x.mode === 'walk' ? x.sp > 0.3 : Math.abs(x.v) > 0.5) && !x.dwell);
  out.samples = log.length;
  out.endS = lastS;
  out.clipShare = moving.length ? +(moving.filter((x) => x.clip && x.clip.step).length / moving.length).toFixed(3) : null;
  out.panoShare = moving.length ? +(moving.filter((x) => !(x.clip && x.clip.step) && x.shownWhat).length / moving.length).toFixed(3) : null;
  out.blankShare = moving.length ? +(moving.filter((x) => !x.shownWhat).length / moving.length).toFixed(3) : null;
  out.lagRuns = runs;
  out.longLag = runs.filter((r) => r.seconds > 1);
  out.picLag = picRuns.filter((r) => r.seconds > 1);
  out.frozen = frozen;
  out.errors = errors;
  out.minS = MIN_S >= 0 ? MIN_S : (await ev('window.__vtour.track.sMax')) - 1;
  out.ok = out.longLag.length === 0 && out.picLag.length === 0 && frozen.length === 0 && errors.length === 0 && lastS >= out.minS;
  out.sMax = await ev('window.__vtour.track.sMax');
  out.log = log;
  const file = path.join(OUT, `${WALK ? (RIDE_TO >= 0 ? `ridewalk${RIDE_TO}-` : 'walk-') + (RUN ? 'run-' : '') : 'ride-'}${SPEED}-${NET}${OFFLINE_AT >= 0 ? '-offline' : ''}${DRONE_OFF ? '-droneoff' : ''}${qs ? '-' + qs.replace(/[=&]/g, '') : ''}.json`);
  fs.writeFileSync(file, JSON.stringify(out));
  console.log(JSON.stringify({ file, throttle: out.throttle, netStats: out.netStats, speed: out.speed, net: NET, ratio: RATIO, gpu: GPU, wallS: Math.round(process.uptime()), ok: out.ok, timing: out.timing, endS: +lastS.toFixed(1), clipShare: out.clipShare, panoShare: out.panoShare, blankShare: out.blankShare, longLag: out.longLag.map((r) => ({ s: [r.s0, r.s1], sec: r.seconds, maxLag: +r.maxLag.toFixed(1), what: r.what })),
    nPicLag: out.picLag.length, picLag: out.picLag.slice(0, 6).map((r) => ({ s: [r.s0, r.s1], sec: r.seconds, maxLag: +r.maxLag.toFixed(1), what: r.what })),
    nFrozen: frozen.length, frozen: frozen.slice(0, 6).map((f) => ({ pic: f.pic, s: [f.s0, f.s1], sec: +(f.t1 - f.t0).toFixed(2) })), errors: errors.slice(0, 5) }));
} catch (e) {
  console.log(JSON.stringify({ error: String(e?.stack || e).slice(0, 600) }));
} finally {
  try { ws?.close(); } catch { /* closed */ }
  cleanup();
  lock.release();
  process.exit(0);
}
