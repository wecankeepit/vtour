// Headless check of a drone-led tour (manifest layout "drone-led") on the fixture made by
// scripts/make-droneled-fixture.mjs from the Canton tour: the drone panel is the main view (the street
// view a small inset, the HUD and minimap on the drone panel, Ride only); mid far step the street inset
// shows the street-level panorama nearest s (the fixture's inset.json) with its credit, the next stop,
// its distance and time in the status line, and no between-stops card or map; riding at speed across the
// far step moves continuously with the drone film following, the inset switching at most 3 times a second;
// with no panorama within 50 m the inset fades out; riding on into The Pagoda arrives and holds its stop. Then the Canton street
// tour, untouched (side by side, Walk offered). Under scripts/headless-guard.mjs (cpu.lock and gpu.lock,
// 1 GB free, below-normal, a hard limit).
//
//   node scripts/droneled-check.mjs <outDir> [base url] [--slug canton-drone-led-fixture]
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { guard, killTree, trackEdge } from './headless-guard.mjs';

const argv = process.argv.slice(2);
const opt = (k, d) => { const i = argv.indexOf(`--${k}`); return i >= 0 ? argv[i + 1] : d; };
const pos = argv.filter((a, i) => !a.startsWith('--') && !(i > 0 && argv[i - 1].startsWith('--')));
const OUT = pos[0] || 'droneled-out';
const BASE = pos[1] || 'http://127.0.0.1:4177/';
const SLUG = opt('slug', 'canton-drone-led-fixture');
const STREET = '100-example-street-baltimore-maryland-united-states-to-corner-dycmpapm';
const PORT = 9368;
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(OUT, { recursive: true });
const lock = await guard({ purpose: 'v-tour droneled-check', gpu: true, minFreeGb: 2, limitS: 360 });
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'vtour-'));
const edge = spawn(EDGE, ['--headless=new', `--user-data-dir=${PROFILE}`, '--window-size=1280,720', '--use-angle=d3d11', '--disable-sync',
  '--autoplay-policy=no-user-gesture-required', `--remote-debugging-port=${PORT}`, '--no-first-run', 'about:blank'], { stdio: 'ignore' });
trackEdge(edge, { port: PORT, profile: PROFILE, purpose: 'droneled-check' });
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
const KEYS = { Enter: 13, ArrowUp: 38, ' ': 32, m: 77, Escape: 27 };
const key = (type, k) => send('Input.dispatchKeyEvent', { type, key: k, code: k === ' ' ? 'Space' : k.length === 1 ? `Key${k.toUpperCase()}` : k,
  windowsVirtualKeyCode: KEYS[k], text: type === 'keyDown' && k.length === 1 ? k : undefined });
const tap = async (k) => { await key('keyDown', k); await sleep(40); await key('keyUp', k); };
const shot = async (name) => {
  const m = await send('Page.captureScreenshot', { format: 'jpeg', quality: 80 });
  fs.writeFileSync(path.join(OUT, `${name}.jpg`), Buffer.from(m.result.data, 'base64'));
};
const state = () => ev(`(() => { const V = window.__vtour; const t = V.tour; const r = (id) => { const b = document.getElementById(id).getBoundingClientRect(); return [Math.round(b.width), Math.round(b.height)]; };
  const b = V.inset ? V.inset() : null; const view = V.view();
  return { vw: innerWidth, s: +t.s.toFixed(1), v: +t.v.toFixed(2), mode: t.mode, paused: t.paused, dwell: t.dwell ? t.dwell.stop : null, droneLed: V.droneLed,
    layout: document.getElementById('views').dataset.layout, dstage: r('dstage'), stage: r('stage'),
    hudOn: document.getElementById('hud').parentElement.id, minimapOn: document.getElementById('minimap').parentElement.id,
    tMode: document.getElementById('t-mode').hidden, tLayout: document.getElementById('t-layout').hidden,
    view: view && { kind: view.kind, near: view.near ?? null, i: view.i ?? null }, inset: b, fig: V.figure ? { kind: V.figure.kind, yaw: V.figure.yaw ?? null, x: Math.round(V.figure.x), y: Math.round(V.figure.y), span: V.figure.span ?? null, seams: V.figure.seams ?? null, bandAlpha: V.figure.bandAlpha ?? null, text: V.figure.text ?? null, clamped: V.figure.clamped ?? null, hx: V.figure.hx ?? null, hy: V.figure.hy ?? null, trusted: V.figure.trusted ?? null } : null,
    lookYaw: V.view()?.yaw ?? null, stageOff: document.getElementById('street').classList.contains('inset-off'), betweenEl: !!document.getElementById('between'), credit: document.getElementById('credit').textContent,
    hud: document.getElementById('hud').textContent.slice(0, 120), drone: V.droneStats() }; })()`);
const load = async (url) => {
  await send('Page.navigate', { url });
  for (let i = 0; i < 120 && !(await ev('!!window.__vtour').catch(() => false)); i += 1) await sleep(500);
  await sleep(1500);
};
const out = { steps: [] };
const step = async (name, extra = {}, still = true) => {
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
  await load(`${BASE}?tour=${SLUG}`);
  await tap('Enter');
  await sleep(3000);
  const a = await step('01-drone-led-start');
  await tap('m'); // M: Walk is not offered on a drone-led tour
  await sleep(300);
  const m = await state();
  // Mid far step: the inset shows the nearest street-level panorama (the fixture's inset.json), never a map.
  await ev('window.__vtour.jump(500)');
  await sleep(2500);
  const mid = await step('02-inset-between');
  // Ambient place labels (tour/ambient.js) on made-up places beside the route (the fixture has none): every
  // 100 m from s 300 to 1500, 60 m east of it, 8 m up, visible all the time; the inset's rows from each inset
  // panorama within 300 m.
  const ambN = await ev(`(() => { const V = window.__vtour; const rt = V.droneTrack.route; const R = 6371008.8;
    const at = (s) => { let j = 0; while (j < rt.length - 2 && rt[j + 1][0] < s) j += 1; return rt[j]; };
    const places = []; const ids = []; const dot = []; const visible = [];
    for (let s = 300, k = 0; s <= 1500; s += 100, k += 1) {
      const r = at(s); const lat = r[1]; const lon = r[2] + 60 / (R * Math.cos(lat * Math.PI / 180)) * 180 / Math.PI;
      const id = 'test-' + k; ids.push(id); dot.push([lat, lon, r[3] + 8]); visible.push([k, 0, 1e9]);
      places.push({ id, kind: k % 3 ? 'church' : 'settlement', kindLabel: k % 3 ? 'chapel' : 'village', title: 'Place ' + k, titleOriginal: 'Τόπος ' + k,
        importance: 0.3 + (k % 5) / 10, description: 'a made-up place for the check', wikipedia: { url: 'https://en.wikipedia.org/wiki/Canton,_Baltimore', extract: 'Test extract ' + k } });
    }
    const inset = {};
    V.insetList().forEach((p) => { const rows = [];
      dot.forEach((d, k) => { const dn = (d[0] - p.lat) * Math.PI / 180 * R; const de = (d[1] - p.lon) * Math.PI / 180 * R * Math.cos(p.lat * Math.PI / 180);
        const dist = Math.hypot(dn, de); if (dist > 300) return; rows.push([k, (Math.atan2(de, dn) * 180 / Math.PI + 360) % 360, Math.atan2(8 - 2.5, dist) * 180 / Math.PI, dist]); });
      if (rows.length) inset[p.id] = rows; });
    return V.setAmbient({ places }, { places: ids, dot, drone: { visible }, panos: { inset, stops: {} } }); })()`);
  await ev('window.__vtour.jump(600)');
  await sleep(2000);
  const lab0 = await ev('window.__vtour.labels()');
  await shot('02b-labels');
  // Riding, a click on a drone label's dot opens its card and pauses; Escape closes it and the ride goes on.
  await ev("window.__vtour.setSpeed('slowDrive')");
  await tap('ArrowUp');
  await sleep(1500);
  const lab1 = await ev('window.__vtour.labels()');
  const dr = await ev("(() => { const r = document.getElementById('doverlay').getBoundingClientRect(); return [r.left, r.top]; })()");
  let clicked = null;
  if (lab1.drone.length) {
    const L = lab1.drone[0];
    clicked = L.id;
    const mouseAt = (type) => send('Input.dispatchMouseEvent', { type, x: dr[0] + L.x, y: dr[1] + L.y, button: 'left', buttons: type === 'mouseReleased' ? 0 : 1, clickCount: 1 });
    await mouseAt('mousePressed');
    await mouseAt('mouseReleased');
  }
  await sleep(500);
  const cardOpen = { ...(await ev('window.__vtour.labels()')).card, paused: await ev('window.__vtour.tour.paused'), shown: await ev("!document.getElementById('ambcard').hidden") };
  await shot('02c-place-card');
  await key('keyDown', 'Escape');
  await key('keyUp', 'Escape');
  await sleep(600);
  const cardClosed = { card: (await ev('window.__vtour.labels()')).card, paused: await ev('window.__vtour.tour.paused'), shown: await ev("!document.getElementById('ambcard').hidden") };
  // The toggle: none while off.
  await ev('window.__vtour.settings.labels = false');
  await sleep(400);
  const labOff = await ev('window.__vtour.labels()');
  await ev('window.__vtour.settings.labels = true');
  await ev('window.__vtour.tour.paused = true');
  // A drag on the inset while paused between stops (the owner at Stoupa, 2026-11-22): the tourer is put where
  // the photo shown was taken (the drone film there), the look turns on it, and riding on goes on from it.
  await ev('window.__vtour.settings.labels = false');
  await ev('window.__vtour.jump(520)');
  await sleep(2500);
  const holdPre = await ev(`(() => { const V = window.__vtour; const i = V.inset(); return { s: V.tour.s, id: i.id, j: i.j, photoS: i.j != null ? V.insetList()[i.j].s : null }; })()`);
  const sr = await ev("(() => { const b = document.getElementById('stage').getBoundingClientRect(); return [b.left, b.top, b.width, b.height]; })()");
  const mouseS = (type, x, y) => send('Input.dispatchMouseEvent', { type, x, y, button: 'left', buttons: type === 'mouseReleased' ? 0 : 1, clickCount: 1, pointerType: 'mouse' });
  await mouseS('mousePressed', sr[0] + sr[2] * 0.7, sr[1] + sr[3] * 0.6);
  for (let j = 1; j <= 8; j += 1) { await mouseS('mouseMoved', sr[0] + sr[2] * 0.7 - j * 15, sr[1] + sr[3] * 0.6); await sleep(30); }
  await mouseS('mouseReleased', sr[0] + sr[2] * 0.7 - 120, sr[1] + sr[3] * 0.6);
  await sleep(800);
  const holdPost = await ev(`(() => { const V = window.__vtour; return { s: V.tour.s, yaw: V.tour.look.yaw, paused: V.tour.paused, hold: V.tour.insetHold, inset: V.inset().id, figYaw: V.figure?.yaw ?? null, figKind: V.figure?.kind ?? null }; })()`);
  await shot('02d-photo-hold');
  await tap(' ');
  await sleep(4000);
  const holdAfter = await ev('({ s: window.__vtour.tour.s, hold: window.__vtour.tour.insetHold, yaw: window.__vtour.tour.look.yaw })');
  await ev('window.__vtour.tour.paused = true');
  await ev('window.__vtour.settings.labels = true');
  // A press on an inset label that moves drags (no card); one lifted in place opens the label's card.
  await ev('window.__vtour.jump(600)');
  await sleep(2500);
  // (The triptych's labels are in strip coordinates: take one on the centre screen.)
  const ldPre = await ev(`(() => { const V = window.__vtour; const A = V.labels(); const W = A.triW || 0;
    const L = A.inset.find((x) => !W || (x.x >= W && x.x < 2 * W)) || null; return { label: L && { ...L, x: L.x - W }, yaw: V.tour.look.yaw, s: V.tour.s, tri: A.tri }; })()`);
  let ldPost = null;
  let ldClick = null;
  if (ldPre.label) {
    const sr2 = await ev("(() => { const b = document.getElementById('slabels').getBoundingClientRect(); return [b.left, b.top]; })()");
    const x0 = sr2[0] + ldPre.label.x;
    const y0 = sr2[1] + ldPre.label.y;
    await mouseS('mousePressed', x0, y0);
    for (let j = 1; j <= 8; j += 1) { await mouseS('mouseMoved', x0 - j * 12, y0); await sleep(30); }
    await mouseS('mouseReleased', x0 - 96, y0);
    await sleep(600);
    ldPost = await ev(`(() => { const V = window.__vtour; return { card: V.labels().card, yaw: V.tour.look.yaw, hold: !!V.tour.insetHold, s: V.tour.s }; })()`);
    const L2 = await ev(`(() => { const A = window.__vtour.labels(); const W = A.triW || 0; const L = A.inset.find((x) => !W || (x.x >= W && x.x < 2 * W)); return L ? { ...L, x: L.x - W } : null; })()`);
    if (L2) {
      await mouseS('mousePressed', sr2[0] + L2.x, sr2[1] + L2.y);
      await mouseS('mouseReleased', sr2[0] + L2.x + 2, sr2[1] + L2.y);
      await sleep(500);
      ldClick = { card: (await ev('window.__vtour.labels()')).card, id: L2.id };
      await ev("document.querySelector('#ambcard .ac-close').click()");
    }
    await ev('window.__vtour.tour.paused = true');
  }
  // Ride on at Fast driving (100 km/h) across the far step: its own film is switched in at the place.
  await ev("window.__vtour.setSpeed('fastDrive')");
  await tap('ArrowUp');
  const track = [];
  for (let k = 0; k < 20; k += 1) {
    await sleep(500);
    const s = await state();
    track.push({ s: s.s, v: s.v, film: s.drone.film, kind: s.view?.kind, fig: s.fig?.kind, inset: s.inset?.id, d: s.inset?.d, switches: s.inset?.stats?.switches, rate: s.drone.rate, err: s.drone.errS });
  }
  const riding = await step('03-riding-far-step', { track });
  // Fast airplane (900 km/h) along the far step: its own film, the inset at most about 3 panoramas a
  // second, the pyramid following it.
  await ev('window.__vtour.jump(300)');
  await sleep(1500);
  await ev("window.__vtour.setSpeed('fastPlane')");
  await tap('ArrowUp');
  const plane = [];
  const sw0 = (await state()).inset?.stats?.switches ?? 0;
  const planeT0 = Date.now();
  for (let k = 0; k < 28; k += 1) {
    await sleep(250);
    const s = await state();
    plane.push({ s: s.s, v: s.v, film: s.drone.film, flashes: s.drone.flashes, labels: (await ev('window.__vtour.labels()')).drone.length, fig: s.fig?.kind, inset: s.inset?.on, sw: (s.inset?.stats?.switches ?? 0) - sw0, err: s.drone.errS, hud: s.hud.slice(0, 50) });
    if (k === 18) await shot('03c-fast-airplane');
  }
  const planeDurS = (Date.now() - planeT0) / 1000; // the samples' own time (each 250 ms plus the round trip)
  const planeEnd = await step('03d-fast-airplane-end', { plane, planeDurS }, false);
  // Near the far step's end pano (1678.3): within 40 m the card gives way to the pano.
  await ev('window.__vtour.jump(1600)'); // mid far step (78 m from the pano), then 28 m from it
  await ev('window.__vtour.tour.s = 1650');
  await sleep(2500);
  const near = await step('04-near-pano');
  // A stretch with no panorama within 50 m (taken out of the list here): the inset fades out, no credit.
  await ev(`(() => { const V = window.__vtour; window.__insetKeep = V.insetList(); V.setInsetList(window.__insetKeep.filter((p) => p.s < 800 || p.s > 1400)); })()`);
  await ev('window.__vtour.jump(1100)');
  await sleep(1500);
  const gap = await step('04b-inset-gap');
  await ev('window.__vtour.setInsetList(window.__insetKeep)');
  await ev('window.__vtour.jump(1100)');
  await sleep(1500);
  const gapBack = await state();
  // Ride on into The Pagoda: it arrives and holds.
  await tap('ArrowUp');
  let arrived = null;
  for (let k = 0; k < 60 && !arrived; k += 1) {
    await sleep(500);
    const s = await state();
    if (s.dwell === 1) arrived = s;
  }
  await sleep(1500);
  const stop = await step('05-pagoda-stop', { arrived: !!arrived });
  // Drag the inset 90 degrees left at the stop (mouse drags on it): the drone view's pyramid turns with it.
  await ev('window.__vtour.tour.paused = true');
  await sleep(400);
  const before = await state();
  const rect = await ev("(() => { const b = document.getElementById('stage').getBoundingClientRect(); return [b.left, b.top, b.width, b.height]; })()");
  const fov0 = await ev('window.__vtour.tour.look.fov');
  const total = (rect[2] * 90) / fov0; // pixels for 90 degrees at this zoom
  const mouse = (type, x, y) => send('Input.dispatchMouseEvent', { type, x, y, button: 'left', buttons: type === 'mouseReleased' ? 0 : 1, clickCount: 1, pointerType: 'mouse' });
  for (let k = 0; k < 3; k += 1) {
    const x0 = rect[0] + rect[2] * 0.15;
    const y0 = rect[1] + rect[3] * 0.5;
    await mouse('mousePressed', x0, y0);
    for (let j = 1; j <= 8; j += 1) {
      await mouse('mouseMoved', x0 + (total / 3) * (j / 8), y0);
      await sleep(30);
    }
    await mouse('mouseReleased', x0 + total / 3, y0);
    await sleep(150);
  }
  await sleep(600);
  const dragged = await step('05d-inset-dragged-left', { yaw0: before.fig?.yaw ?? null, fov0, total: Math.round(total) });
  // A foot spur (added here: the fixture has none) out to The Pagoda's standing point and back: ridden at
  // walking pace, the HUD on foot to it, the dwell at its far end.
  const spurAdded = await ev(`(() => { const tr = window.__vtour.track; const st = tr.stops[1];
    tr.spurs.push({ s0: st.panoS - 60, s1: st.panoS + 60, mode: 'foot', stop: st }); return [st.panoS - 60, st.panoS + 60, st.panoS]; })()`);
  await ev(`window.__vtour.jump(${spurAdded[0] - 250})`);
  await sleep(1500);
  await ev("window.__vtour.setSpeed('fastDrive')");
  await tap('ArrowUp');
  const spurTrack = [];
  for (let k = 0; k < 280; k += 1) {
    await sleep(250);
    const x = await ev(`(() => { const V = window.__vtour; const t = V.tour; return { s: +t.s.toFixed(1), v: +Math.abs(t.v).toFixed(2), dwell: t.dwell ? t.dwell.stop : null,
      inSpur: !!V.track.spurAt(t.s), hud: document.getElementById('hud').textContent.slice(0, 80) }; })()`);
    spurTrack.push(x);
    if (x.dwell === 1) break;
  }
  const spurEnd = await step('05b-spur', { spurTrack: spurTrack.filter((x) => x.inSpur || x.dwell != null).slice(-8) });
  // Held at the spur's far end: the side card (when shown) names the held stop, not the next one.
  await sleep(1000);
  const heldCard = await state();
  // A jump back (2026-11-19, Kardamyli: the film froze on the old frame): the film plays again at the
  // new place within a few seconds, whether or not the seek landed on a buffered frame.
  await ev('window.__vtour.jump(500)');
  await ev("window.__vtour.setSpeed('fastDrive')");
  if (await ev('window.__vtour.tour.paused')) await tap(' ');
  const back = [];
  for (let k = 0; k < 16; k += 1) {
    await sleep(500);
    const s = await state();
    back.push({ s: s.s, rs: s.drone.rs, err: s.drone.errS, rate: s.drone.rate });
  }
  await step('05c-jump-back', { back });
  // The street tour: untouched.
  await load(`${BASE}?tour=${STREET}`);
  await tap('Enter');
  await sleep(2500);
  const old = await step('06-street-tour-untouched');
  const area = (r) => r[0] * r[1];
  const sMoves = track.map((x) => x.s);
  const steady = sMoves.every((s, i) => i === 0 || s >= sMoves[i - 1]);
  const checks = {
    ledLayout: a.droneLed === true && a.layout === 'led' && area(a.dstage) > 3 * area(a.stage),
    hudMinimapOnDrone: a.hudOn === 'dstage' && a.minimapOn === 'dstage',
    rideOnly: a.mode === 'ride' && a.tMode === true && a.tLayout === true && m.mode === 'ride',
    insetBetween: mid.view?.kind === 'far' && mid.inset?.on === true && mid.inset.source === 'inset.json' && mid.inset.d <= 50 && !mid.stageOff
      && /Google/.test(mid.credit) && /next stop The Pagoda \(Baltimore\) · [\d.]+ k?m/.test(mid.hud) && mid.betweenEl === false,
    insetGapFades: gap.inset?.on === false && gap.stageOff === true && gap.credit === '' && gapBack.inset?.on === true && gapBack.stageOff === false,
    insetSwitchRate: (() => { const a = track.find((x) => x.v > 20); const z = track[track.length - 1];
      return !!a && z.switches - a.switches >= 5 && (z.switches - a.switches) <= 3 * ((track.length - track.indexOf(a)) * 0.5) + 2; })(),
    continuousRide: steady && sMoves[sMoves.length - 1] - sMoves[0] > 100 && track.every((x) => x.kind === 'far') && track.some((x) => x.v > 20),
    droneFollows: track.slice(-5).some((x) => x.rate > 0) && Math.abs(track[track.length - 1].err) < 10,
    speedHud: /Ride · Fast driving 100 km\/h/.test(riding.hud) && /Ride · Fast airplane 900 km\/h/.test(planeEnd.plane?.[10]?.hud || ''),
    filmSwitch: riding.drone.film === 'fastDrive' && Math.abs(riding.drone.lastSwitch?.offBaseS ?? 99) <= 9.26 / 30 + 0.05,
    airplaneReadable: (() => { const p = planeEnd.plane || []; const dur = planeEnd.planeDurS || p.length * 0.25;
      return p.some((x) => x.v > 150) && p.at(-1).film === 'fastPlane' && p.every((x) => ['dot'].includes(x.fig))
        && p.at(-1).sw <= 3 * dur + 2 && p.at(-1).sw >= 4; })(),
    photoHold: holdPre.photoS != null && Math.abs(holdPost.s - holdPre.photoS) < 0.01 && Math.abs(holdPost.s - 520) > 0.01 && holdPost.paused === true
      && !!holdPost.hold && holdPost.inset === holdPre.id && Math.abs(holdPost.yaw) > 10 && holdPost.figKind === 'dot'
      && holdAfter.hold === null && holdAfter.s > holdPost.s + 1 && Math.abs(holdAfter.yaw) < 1,
    labelDragVsClick: !!ldPre.label && !!ldPost && ldPost.card === null && ldPost.hold === true && Math.abs(ldPost.yaw - ldPre.yaw) > 10
      && !!ldClick && ldClick.card?.id === ldClick.id,
    labelsShown: ambN === 13 && lab0.drone.length >= 1 && lab0.drone.length <= 10 && lab0.inset.length >= 1 && lab0.inset.length <= 5
      && lab0.drone.every((a, i) => lab0.drone.every((b, j) => i >= j || !(a.box.x < b.box.x + b.box.w && b.box.x < a.box.x + a.box.w && a.box.y < b.box.y + b.box.h && b.box.y < a.box.y + a.box.h))),
    labelCard: !!clicked && cardOpen.id === clicked && cardOpen.shown && cardOpen.paused === true && /Τόπος/.test(cardOpen.title || '')
      && (cardOpen.links || []).some((l) => /wikipedia\.org/.test(l.href)) && (cardOpen.links || []).some((l) => l.label === 'Google Maps' && /google\.com\/maps\/search/.test(l.href))
      && (cardOpen.links || []).every((l) => l.target === '_blank' && /noopener/.test(l.rel)) && cardClosed.card === null && !cardClosed.shown && cardClosed.paused === false,
    labelsToggle: labOff.drone.length === 0 && labOff.inset.length === 0,
    labelsAtSpeed: (planeEnd.plane || []).filter((x) => x.v > 60).every((x) => x.labels <= 3),
    // The ground compass at the shutter point: a constant size, its band over the inset's view, the bearing beside it.
    compassBetween: mid.fig?.kind === 'compass' && mid.fig.bandAlpha > 0.9 && mid.fig.span > 0 && /^\d+° [NESW]{1,2}$/.test(mid.fig.text || '')
      && Math.abs(Math.max(mid.fig.hx, mid.fig.hy) - (mid.vw < 900 ? 24 : 35)) < 1
      && track.filter((x) => x.fig === 'compass').length >= track.length - 2,
    compassGap: gap.fig?.kind === 'compass' && gap.fig.bandAlpha < 0.2 && gap.fig.text === null && gapBack.fig?.kind === 'compass' && gapBack.fig.bandAlpha > 0.9,
    captureFlash: (() => { const p = planeEnd.plane || []; const n = p.at(-1).flashes - p[0].flashes; return n >= 4 && n <= 4 * p.length * 0.25 + 1; })(),
    compassDrag: before.fig?.kind === 'compass' && dragged.fig?.kind === 'compass'
      && Math.abs((((dragged.fig.yaw - before.fig.yaw + 90) % 360) + 540) % 360 - 180) < 10
      && Math.abs((((dragged.fig.yaw - dragged.lookYaw) % 360) + 540) % 360 - 180) < 0.5,
    nearPano: near.view?.kind === 'far' && near.inset?.on === true && near.inset.d <= 50 && /Google/.test(near.credit),
    stopHolds: !!arrived && stop.dwell === 1,
    spurWalked: spurTrack.filter((x) => x.inSpur).every((x) => x.v <= 3.05) && spurTrack.some((x) => x.inSpur && /on foot to The Pagoda/.test(x.hud))
      && spurTrack.at(-1)?.dwell === 1 && Math.abs(spurTrack.at(-1).s - spurAdded[2]) < 0.1,
    heldStop: spurEnd.dwell === 1 && heldCard.dwell === 1 && /at The Pagoda/.test(heldCard.hud),
    jumpBackPlays: back.slice(-4).every((x) => x.rs >= 2 && Math.abs(x.err) < 3),
    streetUntouched: old.droneLed === false && old.layout !== 'led' && old.tMode === false && old.hudOn === 'stage',
    noErrors: errors.length === 0,
  };
  out.checks = checks;
  out.ok = Object.values(checks).every(Boolean);
  out.errors = errors;
  fs.writeFileSync(path.join(OUT, 'droneled-check.json'), JSON.stringify(out, null, 1));
  console.log(JSON.stringify({ ok: out.ok, checks, errors: errors.slice(0, 5),
    summary: out.steps.map((x) => ({ n: x.name, s: x.s, v: x.v, mode: x.mode, dwell: x.dwell, layout: x.layout, dstage: x.dstage, stage: x.stage,
      view: x.view, inset: x.inset, stageOff: x.stageOff, credit: x.credit, hud: x.hud, drone: { rate: x.drone.rate, err: x.drone.errS, rs: x.drone.rs } })),
    track, wallS: Math.round(process.uptime()) }, null, 1));
} catch (e) {
  console.log(JSON.stringify({ error: String(e?.stack || e).slice(0, 600), errors: errors.slice(0, 5) }));
  try { await shot('zz-failure'); } catch { /* gone */ }
} finally {
  try { ws?.close(); } catch { /* closed */ }
  cleanup();
  lock.release();
  process.exit(0);
}
