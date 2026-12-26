// Headless check of the viewer's language (2026-11-19): the New tour screen's Language selector (the
// browser's language by default, remembered after a change), a request sent with lang, candidates shown
// with their originals (the dev mock runner gives them in another language); in the player, a stop's
// title with its original (the stop label, the video window's stop line and video title, and the
// language badge for a video in another language), the HUD with the translated name only, and the
// drone-led fixture's between card with the original. The originals are added to the local tours here
// (no tour has them yet). Under scripts/headless-guard.mjs (cpu.lock and gpu.lock, 1 GB free,
// below-normal, a hard limit).
//
//   node scripts/lang-check.mjs <outDir> [base url]
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { guard, killTree, trackEdge } from './headless-guard.mjs';

const pos = process.argv.slice(2).filter((a) => !a.startsWith('--'));
const OUT = pos[0] || 'lang-out';
const BASE = pos[1] || 'http://127.0.0.1:4177/';
const CANTON = '100-example-street-baltimore-maryland-united-states-to-corner-dycmpapm';
const FIXTURE = 'canton-drone-led-fixture';
const PORT = 9369;
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(OUT, { recursive: true });
const lock = await guard({ purpose: 'v-tour lang-check', gpu: true, minFreeGb: 2, limitS: 360 });
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'vtour-'));
const edge = spawn(EDGE, ['--headless=new', `--user-data-dir=${PROFILE}`, '--window-size=1280,720', '--use-angle=d3d11', '--disable-sync', '--lang=en-US',
  '--autoplay-policy=no-user-gesture-required', `--remote-debugging-port=${PORT}`, '--no-first-run', 'about:blank'], { stdio: 'ignore' });
trackEdge(edge, { port: PORT, profile: PROFILE, purpose: 'lang-check' });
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
const shot = async (name) => {
  const m = await send('Page.captureScreenshot', { format: 'jpeg', quality: 80 });
  fs.writeFileSync(path.join(OUT, `${name}.jpg`), Buffer.from(m.result.data, 'base64'));
};
const until = async (expr, ms, what) => {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    if (await ev(expr).catch(() => false)) return;
    await sleep(250);
  }
  throw new Error(`timed out waiting for ${what || expr}`);
};
const load = async (url, ready = '!!window.__vtour') => {
  await send('Page.navigate', { url });
  await until(ready, 60000, url);
  await sleep(1500);
};
const tt = (sel) => `(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) return null;
  const m = e.querySelector('.tt-main'); const o = e.querySelector('.tt-orig'); const r = o && o.getBoundingClientRect();
  return { main: m ? m.textContent : e.textContent, orig: o ? o.textContent : null, origOpacity: o ? getComputedStyle(o).opacity : null, origW: r ? Math.round(r.width) : null }; })()`;
const out = { steps: [] };
const step = async (name, extra = {}) => {
  out.steps.push({ name, ...extra });
  await shot(name);
};
// Greek originals for the Canton stops (the check's own: no tour carries them yet).
const ADD = `(() => { const s = window.__vtour.track.stops;
  s[0].titleOriginal = 'Σπίτι του Ελίσα Τάισον'; s[0].titleLang = 'el';
  s[1].titleOriginal = 'Η Ροτόντα της Βαλτιμόρης'; s[1].titleLang = 'el';
  for (const v of s[0].videos || []) { v.titleOriginal = 'Ελληνικός τίτλος του βίντεο'; v.lang = 'el'; }
  return s.map((x) => x.titleOriginal); })()`;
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
  // 1. New tour: the selector, its default, a change remembered, a request with lang, candidates with originals.
  await load(`${BASE}?mockRunner=fast#new`, "!document.getElementById('newtour').hidden");
  const sel0 = await ev(`({ value: document.getElementById('nt-lang').value, n: document.getElementById('nt-lang').options.length,
    labels: [...document.getElementById('nt-lang').options].map((o) => o.textContent).slice(0, 3), nav: navigator.language })`);
  await ev(`(() => { const s = document.getElementById('nt-lang'); s.value = 'el'; s.dispatchEvent(new Event('change')); return localStorage.getItem('vtour.lang'); })()`);
  await load(`${BASE}?mockRunner=fast#new`, "!document.getElementById('newtour').hidden");
  const sel1 = await ev("({ value: document.getElementById('nt-lang').value, stored: localStorage.getItem('vtour.lang') })");
  await ev(`(() => { const set = (id, v) => { const e = document.getElementById(id); e.value = v; e.dispatchEvent(new Event('input')); };
    set('nt-from', 'Broadway Market Baltimore'); set('nt-to', 'Patterson Park Pagoda Baltimore'); set('nt-prompt', 'markets'); return true; })()`);
  await ev("document.getElementById('nt-suggest').click()");
  await until("document.querySelectorAll('#nt-list .cand').length > 0", 30000, 'candidates');
  await sleep(500);
  // The request as sent (the dev store keeps it in sessionStorage).
  const reqLang = await ev(`(() => { const id = location.hash.split('/')[1]; const st = JSON.parse(sessionStorage.getItem('vtour.devstore.v1') || '{}');
    return st.tourRequests?.[id]?.lang ?? null; })()`);
  const cands = await ev(`[...document.querySelectorAll('#nt-list .ctitle')].slice(0, 3).map((l) => ({ main: l.querySelector('.tt-main')?.textContent, orig: l.querySelector('.tt-orig')?.textContent || null }))`);
  await step('01-new-tour-greek', { sel0, sel1, cands, reqLang });
  // Back to English for the player (the viewer is English; the originals are Greek).
  await ev("localStorage.setItem('vtour.lang', 'en')");
  // 2. The player (Canton with the dev stop videos): the video window and the stop label.
  await load(`${BASE}?tour=${CANTON}&fixture=stop-videos`);
  const added = await ev(ADD);
  await ev("document.getElementById('begin').click()");
  await sleep(1000);
  await ev(`window.__vtour.jump(window.__vtour.track.stops[0].panoS)`);
  await sleep(2500);
  const win = { stop: await ev(tt('#vwin .vw-stop')), title: await ev(tt('#vwin .vw-title')),
    badge: await ev("(() => { const b = document.querySelector('#vwin .vw-langbox'); return b && !b.hidden ? b.textContent : null; })()"),
    stopMainClipped: await ev("(() => { const m = document.querySelector('#vwin .vw-stop .tt-main'); return m.scrollWidth > m.clientWidth + 1; })()"),
    titleLines: await ev("(() => { const t = document.querySelector('#vwin .vw-title'); return Math.round(t.getBoundingClientRect().height / parseFloat(getComputedStyle(t).lineHeight)); })()") };
  await step('02-video-window', { added, win });
  // Approaching the Pagoda (the stop label, the window closed there being offered): its title and original.
  await ev("window.__vtour.jump(window.__vtour.track.stops[1].panoS - 25)");
  await sleep(1500);
  const label = { ...(await ev(tt('#stoplabel'))), hidden: await ev("document.getElementById('stoplabel').hidden") };
  const hud = await ev("document.getElementById('hud').textContent");
  await step('03-stop-label', { label, hud });
  // 3. The drone-led fixture: the between card and the HUD.
  await load(`${BASE}?tour=${FIXTURE}`);
  await ev(ADD);
  await ev("document.getElementById('begin').click()");
  await sleep(1000);
  await ev('window.__vtour.jump(500)');
  await sleep(2000);
  const card = await ev(tt('#bw-next'));
  const hud2 = await ev("document.getElementById('hud').textContent");
  await step('04-between-card', { card, hud2 });
  const s = Object.fromEntries(out.steps.map((x) => [x.name, x]));
  const checks = {
    selectorDefault: s['01-new-tour-greek'].sel0.value === 'en' && s['01-new-tour-greek'].sel0.n === 10,
    remembered: s['01-new-tour-greek'].sel1.value === 'el' && s['01-new-tour-greek'].sel1.stored === 'el',
    requestLang: s['01-new-tour-greek'].reqLang === 'el',
    candidatesWithOriginals: s['01-new-tour-greek'].cands.some((c) => c.orig && / \[el\]$/.test(c.main)),
    // One line (the stop line): the title whole before the original gives way; two lines (the video title): the original inline.
    oneLineTitleWhole: !/…/.test(s['02-video-window'].win.stopFull || '') && s['02-video-window'].win.stopMainClipped === false,
    videoWindow: s['02-video-window'].win.stop?.orig === ' · Σπίτι του Ελίσα Τάισον' && s['02-video-window'].win.title?.orig === ' · Ελληνικός τίτλος του βίντεο'
      && s['02-video-window'].win.badge === 'Greek' && +s['02-video-window'].win.stop.origOpacity < 1,
    stopLabel: s['03-stop-label'].label.hidden === false && s['03-stop-label'].label.main === 'The Pagoda (Baltimore)'
      && s['03-stop-label'].label.orig === ' · Η Ροτόντα της Βαλτιμόρης',
    hudTranslatedOnly: /The Pagoda/.test(s['04-between-card'].hud2) && !/Ροτόντα/.test(s['04-between-card'].hud2),
    betweenCard: s['04-between-card'].card?.main === 'The Pagoda (Baltimore)' && s['04-between-card'].card.orig === ' · Η Ροτόντα της Βαλτιμόρης',
    noErrors: errors.length === 0,
  };
  out.checks = checks;
  out.ok = Object.values(checks).every(Boolean);
  out.errors = errors;
  fs.writeFileSync(path.join(OUT, 'lang-check.json'), JSON.stringify(out, null, 1));
  console.log(JSON.stringify({ ok: out.ok, checks, errors: errors.slice(0, 5), steps: out.steps, wallS: Math.round(process.uptime()) }, null, 1));
} catch (e) {
  console.log(JSON.stringify({ error: String(e?.stack || e).slice(0, 600), errors: errors.slice(0, 5), steps: out.steps }));
  try { await shot('zz-failure'); } catch { /* gone */ }
} finally {
  try { ws?.close(); } catch { /* closed */ }
  cleanup();
  lock.release();
  process.exit(0);
}
