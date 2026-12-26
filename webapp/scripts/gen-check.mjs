// Headless check of the tour generation flow against the dev server's mock runner (?mockRunner=fast),
// by touch at a tablet size (landscape, then portrait): New tour filled in (From and To from Photon's
// suggestions, the prompt, the stop count), Suggest stops, the candidates (one unticked), Review tour
// (the plan: the stops with their remove buttons, the cost lines, clips an unticked opt-in; at 1280 and
// at phone width; clips ticked and unticked; a stop removed and the plan updating; Back to stops and
// Review again), Go (everything approved up front: nothing asks again), done,
// the library with its two tours, and the panoramas-only tour in the player (no drone panel).
// Saves stills and gen-check.json in outDir. Under scripts/headless-guard.mjs (cpu.lock and gpu.lock,
// 2 GB free, below-normal priority, a hard limit).
//
// --real: against the PC's real runner through the dev server's Firestore proxy (?devFirestore=1;
// the request id is worker1-test-<time>), up to the candidates only: Go is never pressed.
//
// --case=hold: the drone held past its stop, then Go again; --case=exceed: the first Go comes back to the
// review over the approved total, then Go again (the mock runner's &mockCase=).
//
//   node scripts/gen-check.mjs [outDir] [url] [--swiftshader] [--real] [--case=hold|exceed]
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { guard, killTree, trackEdge } from './headless-guard.mjs';

const pos = process.argv.slice(2).filter((a) => !a.startsWith('--'));
const OUT = pos[0] || 'gen-out';
const BASE = pos[1] || 'http://127.0.0.1:4177/';
const GPU = !process.argv.includes('--swiftshader');
const LIB_ONLY = process.argv.includes('--library-only');
const REAL = process.argv.includes('--real') || LIB_ONLY;
const CASE = (process.argv.find((a) => a.startsWith('--case=')) || '').slice(7);
const PORT = 9363;
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(OUT, { recursive: true });
const lock = await guard({ purpose: `v-tour gen-check${REAL ? ' --real' : ''}`, gpu: GPU, minFreeGb: 2, limitS: REAL ? 420 : 300 });
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'vtour-'));
const edge = spawn(EDGE, ['--headless=new', `--user-data-dir=${PROFILE}`, '--window-size=1024,768',
  ...(GPU ? ['--use-angle=d3d11'] : ['--use-angle=swiftshader', '--enable-unsafe-swiftshader']),
  '--disable-sync', '--autoplay-policy=no-user-gesture-required', `--remote-debugging-port=${PORT}`, '--no-first-run', 'about:blank'], { stdio: 'ignore' });
trackEdge(edge, { port: PORT, profile: PROFILE, purpose: 'gen-check' });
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
const touch = (type, pts) => send('Input.dispatchTouchEvent', { type, touchPoints: pts.map(([x, y], id) => ({ x, y, id, radiusX: 6, radiusY: 6, force: 1 })) });
const tapAt = async (x, y) => { await touch('touchStart', [[x, y]]); await sleep(50); await touch('touchEnd', []); };
const centre = (sel) => ev(`(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) return null; e.scrollIntoView({ block: 'center' }); const r = e.getBoundingClientRect(); return r.width ? [r.x + r.width / 2, r.y + r.height / 2] : null; })()`);
const tap = async (sel) => {
  const c = await centre(sel);
  if (!c) throw new Error(`nothing to tap: ${sel}`);
  await sleep(120);
  const c2 = await centre(sel);
  await tapAt(c2[0], c2[1]);
};
const type = async (sel, text) => {
  await tap(sel);
  await ev(`document.querySelector(${JSON.stringify(sel)}).focus()`);
  await send('Input.insertText', { text });
};
const until = async (expr, ms = 15000, what = expr) => {
  const t0 = Date.now();
  for (;;) {
    if (await ev(expr).catch(() => false)) return true;
    if (Date.now() - t0 > ms) throw new Error(`timed out: ${what}`);
    await sleep(250);
  }
};
const shot = async (name) => {
  const m = await send('Page.captureScreenshot', { format: 'jpeg', quality: 80 });
  fs.writeFileSync(path.join(OUT, `${name}.jpg`), Buffer.from(m.result.data, 'base64'));
};
const viewport = (w, h) => send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: true,
  screenOrientation: { type: w > h ? 'landscapePrimary' : 'portraitPrimary', angle: w > h ? 90 : 0 } });
// Layout audit: horizontal overflow and touch targets under 44 px on the visible screen.
const audit = () => ev(`(() => { const out = { overflowX: document.scrollingElement.scrollWidth > innerWidth + 1, small: [] };
  const page = [...document.querySelectorAll('.page')].find((p) => !p.hidden);
  if (page) out.pageOverflowX = page.scrollWidth > page.clientWidth + 1;
  for (const e of document.querySelectorAll('button, input, select, textarea, a')) {
    const r = e.getBoundingClientRect(); if (!r.width || e.closest('[hidden]') || e.closest('.maplibregl-ctrl-attrib')) continue;
    if (e.type === 'checkbox') continue;
    if (r.height < 43.5 && !e.closest('.cmeta') && !e.closest('.maplibregl-ctrl')) out.small.push((e.id || e.className || e.tagName) + ':' + Math.round(r.width) + 'x' + Math.round(r.height));
  } return out; })()`);
const reqDoc = () => ev(`(async () => { const id = location.hash.split('/')[1]; if (!id) return null;
  if (id.startsWith('worker1-test-')) return (await fetch('/dev-firestore/doc/tourRequests/' + id)).json();
  const s = JSON.parse(sessionStorage.getItem('vtour.devstore.v1') || '{}'); return s.tourRequests?.[id] || null; })()`);

const log = { base: BASE, steps: [] };
const step = async (name, extra = {}) => {
  log.steps.push({ name, status: (await reqDoc())?.status ?? null, audit: await audit(), ...extra });
  await shot(name);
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
  await viewport(1024, 768);
  await send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
  if (LIB_ONLY) {
    // The library against Firestore and real Storage download URLs (the hosted form): every card's thumb shown.
    await send('Page.navigate', { url: `${BASE}?devFirestore=1#library` });
    await until("!!document.getElementById('lib-grid') && document.querySelectorAll('.tcard').length >= 3", 60000, 'the library cards');
    const t0 = Date.now();
    while (Date.now() - t0 < 15000 && (await ev("document.querySelectorAll('.thumb img').length")) < (await ev("document.querySelectorAll('.tcard').length"))) await sleep(500);
    const cards = await ev(`[...document.querySelectorAll('.tcard')].map((c) => { const im = c.querySelector('.thumb img');
      return { title: c.querySelector('.ttitle').textContent, shown: !!im, w: im ? im.naturalWidth : 0, enc: im ? (im.src.includes('%252F') ? 'double-encoded' : 'as given') : null }; })`);
    await step('lib-thumbs', { cards, afterS: Math.round((Date.now() - t0) / 1000) });
    log.ok = errors.length === 0 && cards.length >= 3 && cards.every((c) => c.shown && c.w > 0);
    log.errors = errors;
    fs.writeFileSync(path.join(OUT, 'gen-check-library.json'), JSON.stringify(log, null, 1));
    console.log(JSON.stringify({ ok: log.ok, cards, errors: errors.slice(0, 5), wallS: Math.round(process.uptime()) }, null, 1));
    throw Object.assign(new Error('done'), { done: true });
  }
  const url = `${BASE}?${REAL ? 'devFirestore=1' : `mockRunner=fast${CASE ? `&mockCase=${CASE}` : ''}`}#new`;
  await send('Page.navigate', { url });
  await until("!!document.getElementById('nt-from') && !document.getElementById('newtour').hidden", 60000, 'the New tour screen');
  await ev("sessionStorage.clear(); localStorage.removeItem('vtour.lastRequest')");
  await until("document.getElementById('nt-pc').classList.contains('on')", 20000, REAL ? 'the PC online (runners/pc)' : 'the mock PC online');
  await until("!!document.querySelector('#nt-map canvas')", 20000, 'the map').catch((e) => log.steps.push({ name: 'map', error: e.message }));
  // From and To: typed, then a Photon suggestion when one comes (else the plain text stands).
  const pickSuggestion = async (end) => {
    try {
      await until(`!document.getElementById('nt-${end}-sugg').hidden && document.querySelectorAll('#nt-${end}-sugg li').length > 0`, 6000);
      const c = await centre(`#nt-${end}-sugg li`);
      await touch('touchStart', [c]);
      await sleep(40);
      await touch('touchEnd', []);
      return true;
    } catch {
      return false;
    }
  };
  await type('#nt-from', 'Broadway Market Baltimore');
  const fromPicked = await pickSuggestion('from');
  await type('#nt-to', 'Patterson Park Pagoda Baltimore');
  const toPicked = await pickSuggestion('to');
  await type('#nt-prompt', 'Maritime and Black history, a market, end at the pagoda');
  await tap('#nt-stops-dec');
  // Ride: the review then offers drone speeds.
  await tap('#newtour .seg button[data-mode="ride"]');
  await sleep(400);
  await step('01-new-tour-filled', { fromPicked, toPicked, stops: await ev("document.getElementById('nt-stops').value") });
  // Suggest stops: "sent, waiting for the PC", then the candidates.
  await tap('#nt-suggest');
  await until("location.hash.startsWith('#new/')", 5000, 'the request id in the URL');
  const waitingNote = await ev("document.getElementById('nt-note').textContent");
  const notes = [];
  const tCand = Date.now();
  for (;;) {
    const note = await ev("document.getElementById('nt-note').textContent");
    if (note && notes[notes.length - 1] !== note) notes.push(note);
    if (await ev("!document.getElementById('nt-cands').hidden && document.querySelectorAll('#nt-list li').length > 0")) break;
    if (await ev("!document.getElementById('nt-work').hidden")) throw new Error(`the request went to ${(await reqDoc())?.status}: ${JSON.stringify((await reqDoc())?.error || null)}`);
    if (Date.now() - tCand > (REAL ? 240000 : 20000)) throw new Error(`no candidates after ${(Date.now() - tCand) / 1000} s; notes: ${notes.join(' | ')}`);
    await sleep(1000);
  }
  const candS = Math.round((Date.now() - tCand) / 1000);
  await sleep(1200); // the map's fit
  const nCands = await ev("document.querySelectorAll('#nt-list li').length");
  const markers = await ev("document.querySelectorAll('.mcand').length");
  // Untick the first ticked one.
  await tap('#nt-list li.on input[type=checkbox]');
  await sleep(300);
  const summary = await ev("document.getElementById('nt-summary').textContent");
  await step('02-candidates', { waitingNote, notes, candS, id: await ev("location.hash"), nCands, markers, ticked: await ev("document.querySelectorAll('#nt-list li.on').length"),
    markersOn: await ev("document.querySelectorAll('.mcand.on').length"), summary });
  if (REAL) {
    // Against the real runner: stop here (Go is the manager's to test).
    await ev("location.hash = '#library'");
    await until("!document.getElementById('library').hidden && document.querySelectorAll('.tcard').length >= 2", 30000, 'the library');
    await sleep(1500);
    await step('06-library', { cards: await ev("[...document.querySelectorAll('.tcard')].map((c) => c.querySelector('.ttitle').textContent + ' | ' + c.querySelector('.tmeta').textContent + ' | ' + [...c.querySelectorAll('.badge')].map((b) => b.textContent).join(','))") });
    log.errors = errors;
    const c = log.steps.find((x) => x.name === '02-candidates');
    log.ok = errors.length === 0 && c?.nCands > 0 && c.markers === c.nCands && c.status === 'candidates_ready';
    fs.writeFileSync(path.join(OUT, 'gen-check-real.json'), JSON.stringify(log, null, 1));
    console.log(JSON.stringify({ ok: log.ok, wallS: Math.round(process.uptime()), errors: errors.slice(0, 6),
      steps: log.steps.map((x) => ({ n: x.name, st: x.status, small: x.audit?.small?.slice(0, 6), ox: x.audit?.overflowX || x.audit?.pageOverflowX,
        ...Object.fromEntries(Object.entries(x).filter(([k]) => !['name', 'status', 'audit'].includes(k))) })) }, null, 1));
    throw Object.assign(new Error('done'), { done: true });
  }
  // Review tour: the plan (drone-first), every question up front, one Go (2026-11-23). Nothing runs until Go.
  const pl = () => ev(`({ stops: [...document.querySelectorAll('#nt-pl-stops li[data-id]')].map((l) => ({ id: l.dataset.id, title: l.querySelector('.pl-title')?.textContent,
      kind: l.querySelector('.pl-kind')?.textContent || '', why: l.querySelector('.pl-why')?.textContent || '', where: l.querySelector('.pl-where')?.textContent || '', x: !!l.querySelector('.pl-x') })),
    exceeded: document.getElementById('nt-pl-exceeded').hidden ? '' : document.getElementById('nt-pl-exceeded').textContent,
    cost: [...document.querySelectorAll('#nt-pl-cost .pc-label')].map((e) => e.textContent + ' = ' + e.nextElementSibling.textContent),
    clipsBox: document.getElementById('pl-clips') ? { on: document.getElementById('pl-clips').checked } : null,
    total: document.getElementById('nt-pl-total').textContent, after: document.getElementById('nt-pl-after').textContent,
    start: document.getElementById('nt-start').textContent, startDisabled: document.getElementById('nt-start').disabled,
    updating: document.getElementById('nt-rv-body').classList.contains('updating'), wait: document.getElementById('nt-rv-wait').hidden ? '' : document.getElementById('nt-rv-wait').textContent,
    candsHidden: document.getElementById('nt-cands').hidden,
    route: (() => { const b = document.getElementById('nt-rv-route'); return b.hidden ? null : b.querySelector('.rv-route-sum')?.textContent; })() })`);
  // The review, from its heading, then down to the Go button (the panel scrolls on its own).
  const fullShot = async (name) => {
    await ev("document.getElementById('nt-review').scrollIntoView({ block: 'start' })");
    await sleep(400);
    await shot(name);
    await ev("document.getElementById('nt-start').scrollIntoView({ block: 'end' })");
    await sleep(400);
    await shot(`${name}-go`);
  };
  await tap('#nt-go');
  await until("!document.getElementById('nt-rv-body').hidden && !document.getElementById('nt-rv-body').classList.contains('updating')", 30000, 'the plan');
  await sleep(600);
  const planDefault = { ...(await pl()), status: (await reqDoc())?.status, stages: ((await reqDoc())?.stages || []).length };
  await step('03a-plan', { plan: planDefault });
  // The review screen at 1280 and at phone width (the screenshots the manager asked for).
  const layouts = {};
  for (const [name, w, h] of [['03a-plan-1280', 1280, 800], ['03a-plan-phone', 390, 844]]) {
    await viewport(w, h);
    await sleep(800);
    layouts[name] = await audit();
    await fullShot(name);
  }
  await viewport(1024, 768);
  await sleep(500);
  // Clips: an opt-in, unticked; ticking adds its price to the Go.
  await tap('#pl-clips');
  await sleep(200);
  const planClips = await pl();
  await tap('#pl-clips');
  await sleep(200);
  const planUnticked = await pl();
  await step('03b-plan-clips', { planClips, planUnticked, layouts });
  // Remove a stop: the runner re-routes and re-estimates (free); the plan shows "updating", then the new one.
  const removed = planDefault.stops[0]?.id;
  await tap(`#nt-pl-stops li[data-id="${removed}"] .pl-x`);
  await until("document.getElementById('nt-rv-body').classList.contains('updating')", 5000, 'the plan updating');
  const planUpdating = await pl();
  const docUpdating = await reqDoc();
  await step('03c-plan-updating', { planUpdating, sent: { status: docUpdating?.status, ids: docUpdating?.selectedStopIds } });
  await until("!document.getElementById('nt-rv-body').classList.contains('updating') && !document.getElementById('nt-rv-body').hidden", 30000, 'the plan after the removal');
  await sleep(300);
  const planAfter = await pl();
  await step('03d-plan-after-removal', { planAfter, removed });
  // Back to stops and Review again: the plan again.
  await tap('#nt-back');
  await sleep(300);
  const back = await ev("({ cands: !document.getElementById('nt-cands').hidden, review: !document.getElementById('nt-review').hidden, go: document.getElementById('nt-go').textContent })");
  await tap('#nt-go');
  await until("!document.getElementById('nt-rv-body').hidden && !document.getElementById('nt-rv-body').classList.contains('updating') && document.getElementById('nt-rv-wait').hidden", 30000, 'the plan again');
  await sleep(300);
  const planAgain = await pl();
  // Go: everything approved up front; it builds on its own, and nothing asks again.
  await tap('#nt-start');
  if (CASE === 'exceed') {
    // Back at the review: the stops changed and the total is over the one approved. Approve again.
    await until("!document.getElementById('nt-review').hidden && !document.getElementById('nt-pl-exceeded').hidden", 30000, 'over the approved total');
    await sleep(400);
    const firstApproval = (await reqDoc())?.approval || null;
    await step('04x-exceeded', { plan: await pl(), firstApproval });
    await ev("document.getElementById('nt-review').scrollIntoView({ block: 'start' })");
    await sleep(300);
    await shot('04x-exceeded-review');
    await tap('#nt-start');
  }
  await until("!document.getElementById('nt-work').hidden && !document.getElementById('nt-goinfo').hidden", 30000, 'the after-Go note');
  await sleep(400);
  const goDoc = await reqDoc();
  const goInfo = await ev("document.getElementById('nt-goinfo').textContent");
  await step('04-after-go', { back, planAgain, goInfo, approval: goDoc?.approval || null, approvals: goDoc?.approvals || null, options: goDoc?.options || null, skipStages: goDoc?.skipStages || null });
  const asked = [];
  let flightSeen = '';
  let released = false;
  let placesSeen = null;
  const rows = "[...document.querySelectorAll('#nt-stages li')].map((li) => li.className.replace('stage ', '') + ' ' + li.querySelector('.slabel').textContent + ' ' + (li.querySelector('.sdetail')?.textContent || ''))";
  const tRun = Date.now();
  while (!(await ev("!document.getElementById('nt-open').hidden"))) {
    const a = await ev("[...document.querySelectorAll('#nt-approve button')].map((b) => b.textContent)");
    const hold = await ev("document.getElementById('nt-holdbox').hidden ? '' : document.getElementById('nt-hold').textContent");
    const flight = await ev("document.getElementById('nt-flight').hidden ? '' : document.getElementById('nt-flight').textContent");
    if (flight && !flightSeen) {
      // The after-Go view while the drone flight is queued (the screenshot the manager asked for).
      await ev("document.getElementById('nt-work').scrollIntoView({ block: 'start' })");
      await shot('04f-waiting-for-flight');
    }
    if (flight) flightSeen = flight;
    // In the library while the place labels finish (they run after the library entry).
    const ntNote = await ev("document.getElementById('nt-note').textContent");
    if (!placesSeen && /^In your library · adding place labels/.test(ntNote)) {
      placesSeen = { note: ntNote, rows: await ev(rows), goInfo: await ev("document.getElementById('nt-goinfo').textContent") };
      await ev("document.getElementById('nt-stages').scrollIntoView({ block: 'end' })");
      await shot('04p-adding-place-labels');
    }
    if (a.length || hold) asked.push({ a, hold });
    if (hold && CASE === 'hold' && !released) {
      // Held: shown plainly, with a new Go that approves the new amount.
      await sleep(300);
      const rel = await ev("document.getElementById('nt-release').textContent");
      await step('04h-held', { hold, release: rel, goInfoHidden: await ev("document.getElementById('nt-goinfo').hidden"), approvalBefore: (await reqDoc())?.approval || null, status: (await reqDoc())?.status });
      await tap('#nt-release');
      released = true;
    }
    if (Date.now() - tRun > 40000) throw new Error(`not done: ${JSON.stringify(asked.slice(-2))}`);
    await sleep(500);
  }
  const doc = await reqDoc();
  await sleep(300);
  const doneNote = await ev("document.getElementById('nt-note').textContent");
  const doneRows = await ev(rows);
  await ev("document.getElementById('nt-stages').scrollIntoView({ block: 'end' })");
  await step('05-done', { placesSeen, doneNote, doneRows, asked: asked.slice(0, 3), flightSeen, approval: doc?.approval || null, notes: await ev("document.getElementById('nt-notes').hidden ? '' : document.getElementById('nt-notes').textContent"), approvals: doc?.approvals || null, skipStages: doc?.skipStages || null, result: doc?.result || null,
    stageStates: (doc?.stages || []).map((s) => `${s.key}:${s.state}`) });
  // The street inset finishing after done (the mock's notes: half, then complete).
  await until("!/adding the street inset/.test(document.getElementById('nt-note').textContent)", 20000, 'the street inset done');
  await sleep(300);
  await step('05i-inset-done', { note: await ev("document.getElementById('nt-note').textContent"), rows: await ev(rows) });
  // Keys: L to the library.
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'l', code: 'KeyL', windowsVirtualKeyCode: 76, text: 'l' });
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'l', code: 'KeyL', windowsVirtualKeyCode: 76 });
  await until("!document.getElementById('library').hidden && document.querySelectorAll('.tcard').length >= 2", 10000, 'the library');
  await sleep(1500); // thumbnails
  await step('06-library', { cards: await ev("[...document.querySelectorAll('.tcard')].map((c) => c.querySelector('.ttitle').textContent + ' | ' + c.querySelector('.tmeta').textContent + ' | ' + [...c.querySelectorAll('.badge')].map((b) => b.textContent).join(',') + ' | ' + (c.querySelector('.tnotes')?.textContent || ''))") });
  // Portrait: the New tour screen and the library.
  await viewport(768, 1024);
  await sleep(800);
  await step('07-library-portrait');
  await ev("location.hash = '#new'");
  await until("!document.getElementById('newtour').hidden", 5000);
  await sleep(1500);
  await step('08-new-tour-portrait');
  await viewport(1024, 768);
  // The panoramas-only tour in the player: no drone panel, no layout button.
  await ev("location.hash = '#library'");
  await until("document.querySelectorAll('.tcard').length >= 2", 5000);
  await tap('.tcard[data-slug^="fell"]');
  await until("!!window.__vtour && !document.getElementById('app').hidden", 60000, 'the player');
  await sleep(2500);
  await tap('#begin').catch(() => {});
  await sleep(1500);
  const player = await ev(`({ drone: getComputedStyle(document.getElementById('drone')).display, layoutBtn: document.getElementById('t-layout').hidden,
    nodrone: document.body.classList.contains('nodrone'), hasClips: window.__vtour.man.hasClips, title: document.title, nav: !document.getElementById('nav').hidden })`);
  await step('09-player-panoramas-only', { player });
  log.errors = errors;
  const s = Object.fromEntries(log.steps.map((x) => [x.name, x]));
  const P = s['03a-plan']?.plan;
  const usd = (t) => +(String(t).match(/\$([\d,]+\.\d\d)/)?.[1] || 'NaN').replace(/,/g, '');
  const line = (p, k) => (p?.cost || []).find((c) => c.startsWith(k)) || '';
  log.checks = {
    candidates: s['02-candidates']?.nCands > 0 && s['02-candidates'].markers === s['02-candidates'].nCands,
    planReady: s['03a-plan']?.status === 'review_ready' && P.stages === 0 && !P.startDisabled && P.candsHidden,
    stops: P?.stops?.length === s['02-candidates']?.ticked && P.stops.every((x) => x.title && x.kind && x.why && x.where && x.x),
    costLines: /^Drone flight = \$\d+\.\d\d.*flown on AirGPU; hard stop at \$/.test(line(P, 'Drone flight')) && /^Street View = [\d,]+ loads from the free pool.*left this month/.test(line(P, 'Street View'))
      && /^Stop videos judged = up to \$2\.00/.test(line(P, 'Stop videos')) && /^Stop grading = \$\d+\.\d\dalready spent/.test(line(P, 'Stop grading'))
      && /^Generated clips = \$/.test(line(P, 'Generated clips')),
    insetPlan: /^Street inset = about [\d,]+ panoramas over [\d.]+ km: freefrom Map Tiles [\d,]+, today; free pools only/.test(line(P, 'Street inset'))
      && !line(s['03b-plan-clips']?.planClips, 'Street inset'),
    placesAfterLibrary: /^In your library · adding place labels/.test(s['05-done']?.placesSeen?.note || '')
      && /It is in your library now/.test(s['05-done'].placesSeen.goInfo)
      && /^running Place labels gathering/.test((s['05-done'].placesSeen.rows || []).at(-2) || '') && /Library/.test((s['05-done'].placesSeen.rows || []).at(-3) || ''),
    insetRow: /is in your library · adding the street inset \(0 of about \d+ panoramas, more daily\)/.test(s['05-done']?.doneNote || '')
      && /^running Street inset 0 of about/.test((s['05-done'].doneRows || []).at(-1) || '') && /^done Place labels 37 places/.test((s['05-done'].doneRows || []).at(-2) || '')
      && !/street inset/.test(s['05-done'].notes || ''),
    insetDone: /^Done: .* is in the library\.$/.test(s['05i-inset-done']?.note || '') && /^done Street inset in the tour/.test((s['05i-inset-done']?.rows || []).at(-1) || ''),
    clipsUnticked: P?.clipsBox?.on === false,
    goText: /^Go: approve \$[\d,]+\.\d\d and build$/.test(P?.start || '') && usd(P.start) === usd(P.total),
    clipsAdd: s['03b-plan-clips']?.planClips?.clipsBox?.on === true && usd(s['03b-plan-clips'].planClips.start) > usd(P.start)
      && usd(s['03b-plan-clips'].planUnticked.start) === usd(P.start),
    layouts: Object.values(s['03b-plan-clips']?.layouts || {}).every((a) => !a.overflowX && !a.pageOverflowX),
    removal: s['03c-plan-updating']?.planUpdating?.updating === true && s['03c-plan-updating'].planUpdating.startDisabled
      && /Updating the route and costs/.test(s['03c-plan-updating'].planUpdating.wait) && s['03c-plan-updating'].sent.status === 'review_requested'
      && !s['03c-plan-updating'].sent.ids.includes(s['03d-plan-after-removal']?.removed)
      && s['03d-plan-after-removal'].planAfter.stops.length === P.stops.length - 1 && !s['03d-plan-after-removal'].planAfter.updating,
    back: s['04-after-go']?.back?.cands === true && s['04-after-go'].back.review === false,
    go: s['04-after-go']?.approval?.v === 1 && s['04-after-go'].approval.totalUsd === usd(CASE === 'exceed' ? s['04x-exceeded']?.plan?.start : s['04-after-go'].planAgain.start)
      && s['04-after-go'].approval.clipsUsd === 0 && s['04-after-go'].approval.removedStopIds.includes(s['03d-plan-after-removal']?.removed)
      && s['04-after-go'].options?.streetview === 'stops' && s['04-after-go'].options.drone === true && s['04-after-go'].options.clips === false
      && /appear in the library when done/.test(s['04-after-go'].goInfo) && !s['04-after-go'].approvals && !s['04-after-go'].skipStages,
    noAskAfterGo: (CASE === 'hold' ? (s['05-done']?.asked || []).every((x) => !x.a.length) : (s['05-done']?.asked || []).length === 0)
      && (s['05-done']?.stageStates || []).includes('drone:done') && (s['05-done'].stageStates || []).includes('clips:skipped'),
    flightQueued: /the tour finishes by itself/.test(s['05-done']?.flightSeen || ''),
    notes: /videos not judged/.test(s['05-done']?.notes || ''),
    library: s['06-library']?.cards?.length >= 2 && (s['06-library'].cards || []).some((c) => /clips: not chosen · videos not judged/.test(c)),
    ...(CASE === 'hold' ? { held: /^On hold: the drone estimate/.test(s['04h-held']?.hold || '') && /^Go again: approve \$/.test(s['04h-held'].release)
      && s['04h-held'].status === 'held' && s['04h-held'].goInfoHidden === true && s['05-done']?.approval?.droneStopUsd > s['04h-held'].approvalBefore.droneStopUsd } : {}),
    ...(CASE === 'exceed' ? { exceeded: /^The new plan costs \$[\d,]+\.\d\d, more than the \$/.test(s['04x-exceeded']?.plan?.exceeded || '')
      && s['04x-exceeded'].status === 'review_ready' && !s['04x-exceeded'].plan.startDisabled
      && usd(s['04x-exceeded'].plan.start) === usd(s['04x-exceeded'].plan.exceeded) && s['05-done']?.approval?.totalUsd === usd(s['04x-exceeded'].plan.start) } : {}),
    player: s['09-player-panoramas-only']?.player?.drone === 'none',
  };
  log.ok = errors.length === 0 && Object.values(log.checks).every(Boolean);
  fs.writeFileSync(path.join(OUT, 'gen-check.json'), JSON.stringify(log, null, 1));
  console.log(JSON.stringify({ ok: log.ok, checks: log.checks, wallS: Math.round(process.uptime()), errors: errors.slice(0, 6),
    steps: log.steps.map((x) => ({ n: x.name, st: x.status, small: x.audit?.small?.slice(0, 6), ox: x.audit?.overflowX || x.audit?.pageOverflowX,
      ...Object.fromEntries(Object.entries(x).filter(([k]) => !['name', 'status', 'audit'].includes(k))) })) }, null, 1));
} catch (e) {
  if (e?.done) { /* the --real run ends after the candidates */ } else {
  console.log(JSON.stringify({ error: String(e?.stack || e).slice(0, 600), errors: errors.slice(0, 6), steps: log.steps.map((x) => x.name) }));
  try { fs.writeFileSync(path.join(OUT, 'gen-check.json'), JSON.stringify({ ...log, error: String(e?.stack || e).slice(0, 600), errors }, null, 1)); } catch { /* the stills stand */ }
  try { await shot('zz-failure'); } catch { /* gone */ }
  }
} finally {
  try { ws?.close(); } catch { /* closed */ }
  cleanup();
  lock.release();
  process.exit(0);
}
