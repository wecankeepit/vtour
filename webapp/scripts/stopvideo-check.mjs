// Headless check of the stop video window against the dev fixture (?fixture=stop-videos on the
// Canton tour): a minimap jump to the first stop (a default video) shows the window in the drone
// panel over the place (inside the panel, not over the point, a leader to it; nothing from YouTube
// yet, no narration); ] and [ cycle the candidates; Y plays the youtube-nocookie embed in the same
// window while the tour, its dwell and the drone hold still; F asks for full screen (recorded, not
// required: headless may refuse it); Esc closes; with the drone panel off the window moves to the
// street view and follows a look around; E reads it instead (narration) and the player walks on.
// The Pagoda (videoDefault null): narrated with the window offered; Y pauses the narration and holds
// the stop, Esc resumes it. Then a tour without videos: narrated as before, no window.
// Under scripts/headless-guard.mjs (cpu.lock and gpu.lock, 1 GB free, below-normal, a hard limit).
//
//   node scripts/stopvideo-check.mjs <outDir> [base url]
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { guard, killTree, trackEdge } from './headless-guard.mjs';

const pos = process.argv.slice(2).filter((a) => !a.startsWith('--'));
const OUT = pos[0] || 'stopvideo-out';
const BASE = pos[1] || 'http://127.0.0.1:4177/';
const CANTON = '100-example-street-baltimore-maryland-united-states-to-corner-dycmpapm';
const PORT = 9367;
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(OUT, { recursive: true });
const lock = await guard({ purpose: 'v-tour stopvideo-check', gpu: true, minFreeGb: 2, limitS: 300 });
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'vtour-'));
const edge = spawn(EDGE, ['--headless=new', `--user-data-dir=${PROFILE}`, '--window-size=1024,768', '--use-angle=d3d11', '--disable-sync',
  '--autoplay-policy=no-user-gesture-required', `--remote-debugging-port=${PORT}`, '--no-first-run', 'about:blank'], { stdio: 'ignore' });
trackEdge(edge, { port: PORT, profile: PROFILE, purpose: 'stopvideo-check' });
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
const KEYS = { Enter: 13, ArrowUp: 38, Escape: 27, y: 89, e: 69, f: 70, ']': 221, '[': 219 };
const key = (type, k) => send('Input.dispatchKeyEvent', { type, key: k, code: k.length === 1 ? (k === ']' ? 'BracketRight' : k === '[' ? 'BracketLeft' : `Key${k.toUpperCase()}`) : k,
  windowsVirtualKeyCode: KEYS[k], text: type === 'keyDown' && k.length === 1 ? k : undefined });
const tap = async (k) => { await key('keyDown', k); await sleep(40); await key('keyUp', k); };
const shot = async (name) => {
  const m = await send('Page.captureScreenshot', { format: 'jpeg', quality: 80 });
  fs.writeFileSync(path.join(OUT, `${name}.jpg`), Buffer.from(m.result.data, 'base64'));
};
const youtubeLoads = () => ev(`performance.getEntriesByType('resource').filter((e) => /youtube|ytimg|googlevideo/.test(e.name)).length`);
const state = () => ev(`(() => { const V = window.__vtour; const t = V.tour; const sv = V.stopVideos();
  const w = document.getElementById('vwin'); const shown = !!w && !w.hidden; const host = w?.parentElement;
  const hr = host?.getBoundingClientRect(); const wr = w?.getBoundingClientRect(); const f = w?.querySelector('.vw-frame iframe');
  // The point the window was placed for: in the drone panel the place at rest (the film may still be
  // orbiting it, and the place may pass under the window on its way, by design); in the street view the
  // place now. A compact panel (under 520 x 320) may be filled by the window: nothing there can clear it.
  const pt = sv.place?.rest || sv.place?.anchor; const inPanel = shown && wr.left >= hr.left - 0.5 && wr.top >= hr.top - 0.5 && wr.right <= hr.right + 0.5 && wr.bottom <= hr.bottom + 0.5;
  const compact = !!sv.place?.panel && (sv.place.panel.w < 520 || sv.place.panel.h < 320);
  const overPoint = shown && pt ? pt.x >= wr.left - hr.left && pt.x <= wr.right - hr.left && pt.y >= wr.top - hr.top && pt.y <= wr.bottom - hr.top : null;
  const leader = host?.querySelector('.vw-leader'); const ln = leader?.querySelector('line');
  return { s: +t.s.toFixed(2), dwell: t.dwell ? { stop: t.dwell.stop, t: +t.dwell.t.toFixed(2) } : null, hold: t.holdDwell, win: shown, held: sv.held, offered: sv.offered,
    title: w?.querySelector('.vw-title')?.textContent || '', meta: w?.querySelector('.vw-meta')?.textContent || '', why: w?.querySelector('.vw-why')?.textContent || '',
    poster: !!w?.querySelector('.vw-poster img'), host: host?.id || null, place: sv.place, inPanel, overPoint, compact,
    leaderShown: !!leader && leader.style.display !== 'none', leaderEnd: ln ? [+ln.getAttribute('x2'), +ln.getAttribute('y2')] : null,
    rect: shown ? [Math.round(wr.left - hr.left), Math.round(wr.top - hr.top), Math.round(wr.width), Math.round(wr.height)] : null,
    videoOpen: sv.videoOpen, fullscreen: sv.fullscreen, iframe: f?.src || null, iframeAllow: f?.allow || null, iframeRef: f?.referrerPolicy || null,
    narrPaused: document.getElementById('narr').paused, narrStop: document.getElementById('narr').dataset.stop ?? null,
    droneT: +document.getElementById('dvideo').currentTime.toFixed(2), dronePaused: document.getElementById('dvideo').paused, net: V.net.snapshot() }; })()`);
const load = async (url) => {
  await send('Page.navigate', { url });
  for (let i = 0; i < 120 && !(await ev('!!window.__vtour').catch(() => false)); i += 1) await sleep(500);
  await sleep(1500);
};
const setLayout = (v) => ev(`(() => { const el = document.getElementById('opt-layout'); el.value = '${v}'; el.dispatchEvent(new Event('input')); return el.value; })()`);
const turnLook = (d) => ev(`(() => { const t = window.__vtour.tour; t.lookTarget = null; t.look.yaw = ((t.look.yaw + ${d} + 540) % 360) - 180; return t.look.yaw; })()`);
const out = { steps: [] };
const step = async (name, extra = {}, still = true) => {
  const st = { name, ...(await state()), youtube: await youtubeLoads(), ...extra };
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
    if (m.method === 'Log.entryAdded' && /Content Security Policy|Refused to frame|Permissions policy/i.test(m.params.entry.text)) errors.push(`policy: ${m.params.entry.text.slice(0, 200)}`);
  });
  await send('Runtime.enable');
  await send('Page.enable');
  await send('Log.enable');
  await load(`${BASE}?tour=${CANTON}&fixture=stop-videos`);
  await tap('Enter');
  await sleep(1500);
  const stopS = await ev('window.__vtour.track.stops[0].panoS');
  const stopLL = await ev('(() => { const st = window.__vtour.track.stops[0]; return [st.lat, st.lon]; })()');
  await ev(`window.__vtour.jump(${stopS})`); // what a minimap click does
  await sleep(3000);
  const arrive = await step('01-window-in-drone-panel', { stopLL });
  // Tablet portrait (touch): the window there.
  await send('Emulation.setDeviceMetricsOverride', { width: 768, height: 1024, deviceScaleFactor: 1, mobile: true, screenOrientation: { type: 'portraitPrimary', angle: 0 } });
  await sleep(1000);
  const tablet = await step('01b-tablet-portrait');
  await send('Emulation.clearDeviceMetricsOverride');
  await sleep(800);
  await tap(']');
  await sleep(300);
  const next = await step('02-next-candidate', {}, false);
  await tap('[');
  await sleep(300);
  await tap('y');
  await sleep(1200);
  const p1 = await step('03-playing-in-place');
  await sleep(4000);
  const p2 = await step('04-still-playing', {}, false);
  await tap('f');
  await sleep(1200);
  const full = await step('05-full-screen-asked');
  await tap('Escape');
  await sleep(800);
  if ((await state()).videoOpen) await tap('Escape'); // the first Esc left full screen
  await sleep(800);
  const closed = await step('06-closed', {}, false);
  // Drone panel off: the window goes to the street view, anchored by the bearing, and follows a look.
  await setLayout('off');
  await sleep(1200);
  const street = await step('07-street-view');
  await turnLook(35);
  await sleep(800);
  const looked = await step('07b-looked-right');
  await turnLook(145);
  await sleep(800);
  const turned = await step('07c-turned-away');
  await turnLook(-180);
  await setLayout('sbs');
  await sleep(1200);
  await tap('e');
  await sleep(2500);
  const read = await step('08-read-instead', {}, false);
  const done0 = (await state()).net.done;
  await key('keyDown', 'ArrowUp');
  await sleep(6000);
  await key('keyUp', 'ArrowUp');
  await sleep(1500);
  const walked = await step('09-walked-on', {}, false);
  // The Pagoda: videoDefault null: narrated, the window offered; Y pauses the narration and holds.
  const s1 = await ev('window.__vtour.track.stops[1].panoS');
  await ev(`window.__vtour.jump(${s1})`);
  await sleep(3000);
  const offer = await step('10-offer');
  await tap('y');
  await sleep(1500);
  const offerPlay = await step('11-offer-playing');
  await tap('Escape');
  await sleep(1000);
  const offerClosed = await step('12-offer-closed', {}, false);
  // A tour without videos: narrated as before, no window.
  await load(`${BASE}?tour=fell-s-point-baltimore-to-patterson-park-pagoda-baltimore-scenic-walk`);
  await tap('Enter');
  await sleep(1500);
  await ev(`window.__vtour.jump(${await ev('window.__vtour.track.stops[0].panoS')})`);
  await sleep(2500);
  const mv = await step('13-no-videos-tour', {}, false);
  const placed = (x) => x.win && x.inPanel && (x.overPoint !== true || x.compact);
  const checks = {
    windowInDrone: arrive.win && arrive.held && arrive.host === 'dstage' && placed(arrive) && /FIXTURE/.test(arrive.title) && arrive.youtube === 0 && arrive.narrPaused,
    anchoredWithLeader: arrive.place?.side === 'pinned' ? !!arrive.place?.hint : (arrive.leaderShown && !!arrive.leaderEnd) || (arrive.compact && arrive.overPoint === true),
    tabletFits: tablet.win && tablet.inPanel,
    cycles: next.title !== arrive.title && /FIXTURE/.test(next.why),
    embedInPlace: !!p1.iframe && p1.iframe.startsWith('https://www.youtube-nocookie.com/embed/aqz-KE-bpKQ') && /start=12/.test(p1.iframe) && /end=140/.test(p1.iframe)
      && p1.host === 'dstage' && p1.inPanel && /fullscreen/.test(p1.iframeAllow || '') && p1.iframeRef === 'strict-origin-when-cross-origin',
    tourHeld: p1.s === p2.s && p1.dwell?.t === p2.dwell?.t && p2.dronePaused,
    closedRemovesEmbed: !closed.videoOpen && !closed.iframe && closed.win && !closed.fullscreen,
    streetFallback: street.host === 'stage' && placed(street),
    followsLook: street.place?.anchor && looked.place?.anchor ? looked.place.anchor.x < street.place.anchor.x - 50 : looked.place?.side === 'pinned' && !!looked.place?.hint,
    pinnedWhenAway: turned.host === 'stage' && turned.place?.side === 'pinned' && !!turned.place?.hint && turned.inPanel,
    readInstead: !read.win && read.narrStop === String(arrive.dwell?.stop ?? 0),
    walksOn: walked.s > read.s + 2 && walked.net.done > done0 && walked.net.timeouts === 0,
    offerNarrated: offer.win && offer.offered && offer.narrStop === '1' && !offer.narrPaused && /Spring/.test(offer.title) && placed(offer),
    offerPlayPausesAndHolds: offerPlay.videoOpen && offerPlay.narrPaused && offerPlay.hold === true,
    offerCloseResumes: !offerClosed.videoOpen && !offerClosed.narrPaused && offerClosed.narrStop === '1' && offerClosed.hold === false,
    oldTourNarrated: !mv.win && mv.narrStop === '0',
    noErrors: errors.length === 0,
  };
  out.fullscreenHeadless = full.fullscreen;
  out.checks = checks;
  out.ok = Object.values(checks).every(Boolean);
  out.errors = errors;
  fs.writeFileSync(path.join(OUT, 'stopvideo-check.json'), JSON.stringify(out, null, 1));
  console.log(JSON.stringify({ ok: out.ok, checks, fullscreenHeadless: full.fullscreen, errors: errors.slice(0, 5),
    summary: out.steps.map((x) => ({ n: x.name, s: x.s, dwell: x.dwell, hold: x.hold, win: x.win, host: x.host, side: x.place?.side, hint: x.place?.hint, anchor: x.place?.anchor,
      rect: x.rect, inPanel: x.inPanel, overPoint: x.overPoint, compact: x.compact, rest: x.place?.rest, title: x.title.slice(0, 40), videoOpen: x.videoOpen, full: x.fullscreen,
      iframe: x.iframe && x.iframe.slice(0, 90), narrPaused: x.narrPaused, narrStop: x.narrStop, dronePaused: x.dronePaused, youtube: x.youtube,
      net: { done: x.net.done, timeouts: x.net.timeouts } })), wallS: Math.round(process.uptime()) }, null, 1));
} catch (e) {
  console.log(JSON.stringify({ error: String(e?.stack || e).slice(0, 600), errors: errors.slice(0, 5) }));
  try { await shot('zz-failure'); } catch { /* gone */ }
} finally {
  try { ws?.close(); } catch { /* closed */ }
  cleanup();
  lock.release();
  process.exit(0);
}
