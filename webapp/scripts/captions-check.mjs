// Headless check of the captions band under a stop's video (vid2lang's captions, 2026-11-19), on the dev
// stop-video fixture (?fixture=stop-videos: Fuller's three videos carry captions ready / pending /
// untranslated, dev/fixtures/captions-fuller-*.json) with ?fakeyt=1 (dev/fake-yt.html stands in for the
// YouTube embed and reports its time by the IFrame API's postMessage protocol, so no YouTube is needed).
// Ready: the band between the picture and the bar (never over the embed), the window grown by it, the
// Translated / Original / Both choice (Translated by default) and the machine-translated mark; after Play
// the cue for the player's time; Both grows the window; Original shows the Greek. Pending: "Translating…"
// and no band. Untranslated: the original only with its note. Under scripts/headless-guard.mjs.
//
//   node scripts/captions-check.mjs <outDir> [base url]
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { guard, killTree, trackEdge } from './headless-guard.mjs';

const pos = process.argv.slice(2).filter((a) => !a.startsWith('--'));
const OUT = pos[0] || 'captions-out';
const BASE = pos[1] || 'http://127.0.0.1:4177/';
const CANTON = '100-example-street-baltimore-maryland-united-states-to-corner-dycmpapm';
const PORT = 9370;
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(OUT, { recursive: true });
const lock = await guard({ purpose: 'v-tour captions-check', gpu: true, minFreeGb: 2, limitS: 300 });
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'vtour-'));
const edge = spawn(EDGE, ['--headless=new', `--user-data-dir=${PROFILE}`, '--window-size=1280,720', '--use-angle=d3d11', '--disable-sync', '--lang=en-US',
  '--autoplay-policy=no-user-gesture-required', `--remote-debugging-port=${PORT}`, '--no-first-run', 'about:blank'], { stdio: 'ignore' });
trackEdge(edge, { port: PORT, profile: PROFILE, purpose: 'captions-check' });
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
const KEYS = { y: 89, Escape: 27, ']': 221 };
const key = (type, k) => send('Input.dispatchKeyEvent', { type, key: k, code: k === ']' ? 'BracketRight' : k.length === 1 ? `Key${k.toUpperCase()}` : k,
  windowsVirtualKeyCode: KEYS[k], text: type === 'keyDown' && k.length === 1 ? k : undefined });
const tap = async (k) => { await key('keyDown', k); await sleep(40); await key('keyUp', k); };
const shot = async (name) => {
  const m = await send('Page.captureScreenshot', { format: 'jpeg', quality: 80 });
  fs.writeFileSync(path.join(OUT, `${name}.jpg`), Buffer.from(m.result.data, 'base64'));
};
const state = () => ev(`(() => { const w = document.getElementById('vwin'); const q = (s) => w.querySelector(s); const r = (e) => { if (!e || e.hidden) return null; const b = e.getBoundingClientRect(); return { top: Math.round(b.top), bottom: Math.round(b.bottom), h: Math.round(b.height) }; };
  const host = w.parentElement.getBoundingClientRect(); const wr = w.getBoundingClientRect(); const sv = window.__vtour.stopVideos();
  return { win: !w.hidden, title: q('.vw-title .tt-main')?.textContent, winH: Math.round(wr.height), inPanel: wr.top >= host.top - 0.5 && wr.bottom <= host.bottom + 0.5,
    media: r(q('.vw-media')), band: r(q('.vw-band')), bar: r(q('.vw-bar')), frame: r(q('.vw-frame iframe')),
    bandText: q('.vw-band-text')?.textContent || '', cues: [...w.querySelectorAll('.vw-cue')].map((c) => [c.className.replace('vw-cue ', ''), c.textContent]),
    modes: [...w.querySelectorAll('.vw-mode')].map((b) => (b.classList.contains('on') ? '*' : '') + b.textContent),
    note: q('.vw-band-note')?.hidden ? '' : q('.vw-band-note')?.textContent, machine: !q('.vw-machine')?.hidden,
    badge: q('.vw-langbox')?.hidden ? '' : q('.vw-lang')?.textContent, playing: sv.videoOpen, iframe: q('.vw-frame iframe')?.src?.slice(0, 80) || null }; })()`);
const out = { steps: [] };
const step = async (name, extra = {}) => {
  const st = { name, ...(await state()), ...extra };
  out.steps.push(st);
  await shot(name);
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
  await send('Page.navigate', { url: `${BASE}?tour=${CANTON}&fixture=stop-videos&fakeyt=1` });
  for (let i = 0; i < 120 && !(await ev('!!window.__vtour').catch(() => false)); i += 1) await sleep(500);
  await sleep(1500);
  await ev("localStorage.setItem('vtour.lang', 'en')");
  await ev("document.getElementById('begin').click()");
  await sleep(800);
  await ev('window.__vtour.jump(window.__vtour.track.stops[0].panoS)');
  await sleep(2500);
  const ready = await step('01-ready-before-play');
  await tap('y');
  await sleep(3500);
  const playing = await step('02-playing-translated');
  // The window here is narrow (under 420 px): one button, the current mode, cycling on a press.
  const narrowBtns = await ev("[...document.querySelectorAll('#vwin .vw-mode')].filter((b) => getComputedStyle(b).display !== 'none').map((b) => b.textContent)");
  await ev("document.querySelector('#vwin .vw-mode.on').click()"); // Translated -> Original
  await sleep(300);
  await ev("document.querySelector('#vwin .vw-mode.on').click()"); // Original -> Both
  await sleep(1200);
  const both = await step('03-both');
  await ev("document.querySelector('#vwin .vw-mode.on').click()"); // Both -> Translated
  await sleep(300);
  await ev("document.querySelector('#vwin .vw-mode.on').click()"); // Translated -> Original
  await sleep(800);
  const orig = await step('04-original');
  await tap('Escape');
  await sleep(500);
  await tap(']');
  await sleep(800);
  const pend = await step('05-pending');
  await tap(']');
  await sleep(1200);
  const un = await step('06-untranslated');
  await tap('y');
  await sleep(3000);
  const unPlay = await step('07-untranslated-playing');
  const below = (x) => x.band && x.media && x.bar && x.band.top >= x.media.bottom - 1 && x.band.bottom <= x.bar.top + 1;
  const notOverEmbed = (x) => !x.frame || x.frame.bottom <= x.band.top + 1;
  const checks = {
    readyBand: ready.win && below(ready) && ready.band.h === 54 && ready.modes.join(',') === '*Translated,Original,Both' && ready.machine && /Captions show here|Loading/.test(ready.bandText),
    windowGrew: ready.winH - (ready.media.h + ready.bar.h) >= 54 - 2,
    cueAtTime: playing.playing && /fake-yt/.test(playing.iframe || '') && playing.cues.length === 1 && playing.cues[0][0] === 'translated'
      && /Welcome|built beside|mill/.test(playing.cues[0][1]) && notOverEmbed(playing) && below(playing),
    bothGrows: both.band.h === 86 && both.cues.length === 2 && both.cues[1][0] === 'original' && both.winH >= playing.winH + 30 && both.inPanel,
    narrowOneButton: narrowBtns.length === 1 && narrowBtns[0] === 'Translated',
    originalGreek: orig.cues.length === 1 && /[α-ωΑ-Ω]/.test(orig.cues[0][1]) && orig.modes.includes('*Original'),
    pending: pend.badge === 'Translating…' && !pend.band,
    untranslated: un.band && un.modes.length === 0 && un.note === 'translation not available yet' && !un.machine,
    untranslatedPlays: unPlay.cues.length === 1 && unPlay.cues[0][0] === 'original' && /[α-ωΑ-Ω]/.test(unPlay.cues[0][1]),
    noErrors: errors.length === 0,
  };
  out.checks = checks;
  out.ok = Object.values(checks).every(Boolean);
  out.errors = errors;
  fs.writeFileSync(path.join(OUT, 'captions-check.json'), JSON.stringify(out, null, 1));
  console.log(JSON.stringify({ ok: out.ok, checks, errors: errors.slice(0, 5),
    steps: out.steps.map((x) => ({ n: x.name, title: x.title, winH: x.winH, media: x.media?.h, band: x.band, bar: x.bar?.h, frame: x.frame, cues: x.cues, modes: x.modes,
      note: x.note, machine: x.machine, badge: x.badge, playing: x.playing, inPanel: x.inPanel })), wallS: Math.round(process.uptime()) }, null, 1));
} catch (e) {
  console.log(JSON.stringify({ error: String(e?.stack || e).slice(0, 600), errors: errors.slice(0, 5), steps: out.steps.map((x) => x.name) }));
  try { await shot('zz-failure'); } catch { /* gone */ }
} finally {
  try { ws?.close(); } catch { /* closed */ }
  cleanup();
  lock.release();
  process.exit(0);
}
