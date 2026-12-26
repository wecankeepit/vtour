// Phase 9 mesh capture driver: headless Edge (DevTools port 9343) opens
// player/mesh.html on a dev server (JE_PLAYER_URL, default
// http://localhost:4175, browser key by referrer) and, for each view in a job
// file, sets the camera, waits until the Google 3D Tiles for that view have
// loaded (window.__mesh.settle) and screenshots the canvas as JPEG.
//
//   node player/scripts/mesh_capture.mjs frames <job.json> <out-dir>
//   node player/scripts/mesh_capture.mjs ground <job.json> <out.json>
//   node player/scripts/mesh_capture.mjs depth  <job.json> <out.json>
//   node player/scripts/mesh_capture.mjs serve  <session.json> <out-dir>
//
// Every page load requests Google's Photorealistic 3D Tiles root, a billed session (1,000 a month are free per
// billing account). So the root request is DEBITED from the monthly ledger first (engine/tiles3d.py, run as
// `python -m engine.tiles3d debit`; python is JE_PYTHON or `python`), and nothing is launched when the ledger refuses
// or cannot be run. Every mode goes through here, so every caller is counted.
//
// frames job: { "w": 1920, "h": 1080, "sse": 8, "quality": 92,
//               "views": [{ "name": "000123-f", "lon", "lat", "h", "heading", "pitch", "roll", "fov" }, ...] }
//   Writes <out-dir>/<name>.jpg (views already on disk are skipped, so a killed
//   run resumes) and <out-dir>/capture-log.json with settle times and credits.
// ground job: { "points": [{ "lat", "lon" }, ...] } -> heights of the most detailed mesh.
// serve: ONE Edge and ONE loaded tileset (one root request) for many frames jobs. session.json carries w, h, sse
//   (and page); after "ready" the driver reads one job.json path per line on stdin, runs it like `frames` into
//   <out-dir>, trims the tile cache (no new root request) and answers one line "@@{json}" per job. "quit" or the
//   end of stdin closes it. The caller renews the session (closes it and opens another) before Google's three hours
//   run out; this driver refuses a job after SESSION_HARD_S and says so ("renew").
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import readline from 'node:readline';
import { fileURLToPath } from 'node:url';

const MODES = ['frames', 'ground', 'depth', 'serve'];
const [mode, arg, out] = process.argv.slice(2);
if (!MODES.includes(mode) || !arg || !out) {
  console.error('usage: mesh_capture.mjs frames <job.json> <out-dir> | ground <job.json> <out.json> | depth <job.json> <out.json> | serve <session.json> <out-dir>');
  process.exit(2);
}
const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(HERE, '..', '..');
const PORT = Number(process.env.JE_MESH_CDP_PORT || 9343);
const APP = process.env.JE_PLAYER_URL || 'http://localhost:4175';
const SESSION_HARD_S = Number(process.env.JE_TILES_SESSION_HARD_S || 10200); // 2 h 50 min of Google's 3 h
// Edge's memory must not depend on how many frames one job holds (the encode unit: 900): the tile cache is trimmed (no new root
// request) every TRIM_EVERY views INSIDE a job too, 300 at 30 fps = every 10 s of film. A 900-frame chunk over new ground reached
// 4.0 GB private without it (the excursion check, 2026-11-30; Baltimore's own overnight render peaked at 4.2 GB); with a trim
// every 300 views the tree stays near 3 GB. 0 turns it off.
const TRIM_EVERY = Number(process.env.JE_MESH_TRIM_EVERY ?? 300);
const job = JSON.parse(fs.readFileSync(arg, 'utf8'));
const W = job.w || 1024;
const H = job.h || 1024;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Debit one root request from the monthly ledger before anything is launched; throws (nothing loaded) if refused. */
function debitRootRequest() {
  // A cloud worker (engine/cloudrender.py) has no ledger: the PC debited its session from data/pools/tiles3d.json BEFORE it
  // created the VM, and names the job here (the same path would bill a root request nobody counted if this were set by hand,
  // so it is only honoured with a job id the worker bundle carries).
  if (process.env.JE_TILES_DEBITED_BY && /^cloudrender:[a-z0-9-]{6,40}$/.test(process.env.JE_TILES_DEBITED_BY)) {
    console.log(`ledger: this session was debited by ${process.env.JE_TILES_DEBITED_BY}`);
    return;
  }
  const py = process.env.JE_PYTHON || 'python';
  const purpose = `${mode} ${path.basename(arg)} ${job.views ? job.views.length : (job.points ? job.points.length : 0)} items`;
  const r = spawnSync(py, ['-m', 'engine.tiles3d', 'debit', '--who', process.env.JE_TILES_WHO || `mesh_capture:${mode}`, '--purpose', purpose],
    { cwd: REPO, encoding: 'utf8', env: process.env, timeout: 60000 });
  if (r.error || r.status !== 0) {
    const why = r.error ? String(r.error.message || r.error) : `${r.stdout || ''}${r.stderr || ''}`.trim();
    throw new Error(`3D Tiles root request not made: the monthly ledger ${r.status === 3 ? 'refused' : 'could not be used'} (${why.slice(0, 300)})`);
  }
  console.log(`ledger ${String(r.stdout).trim().slice(0, 200)}`);
}

let edge = null;
let profile = null;
let ws;
let n = 1;
const pending = new Map();
const errors = [];
const send = (method, params = {}) => new Promise((r) => { const i = n++; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
const evaluate = async (expression) => {
  const m = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (m.result?.exceptionDetails) throw new Error(m.result.exceptionDetails.exception?.description || 'evaluate failed');
  return m.result?.result?.value;
};

const newLog = () => ({ startedAt: new Date().toISOString(), w: W, h: H, views: 0, skipped: 0, settleMs: 0, shotMs: 0, slow: [], unloaded: [], credits: {}, networkErrors: [] });
const log = newLog();
const t0 = Date.now();
let sessionStart = 0; // when the root request was made (Date.now())

/** Edge's working set and private bytes (MB) over its whole process tree, by this run's profile folder; JE_MESH_MEM=1. */
function edgeMB() {
  if (process.env.JE_MESH_MEM !== '1' || process.platform !== 'win32') return null;
  // one line a process: "<type> <working set> <private>", the type from the command line (--type=gpu-process, renderer, ...)
  const r = spawnSync('powershell', ['-NoProfile', '-Command',
    `Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" | Where-Object { $_.CommandLine -like '*${path.basename(profile)}*' } | ForEach-Object { ` +
    "$t = if ($_.CommandLine -match '--type=([a-z-]+)') { $matches[1] } else { 'browser' }; \"$t $($_.WorkingSetSize) $($_.PrivatePageCount)\" }"], { encoding: 'utf8' });
  let ws = 0;
  let priv = 0;
  let procs = 0;
  const byType = {};
  for (const line of String(r.stdout || '').split(/\r?\n/)) {
    const [t, w, pr] = line.trim().split(/\s+/);
    if (!t || !Number.isFinite(Number(pr))) continue;
    ws += Number(w);
    priv += Number(pr);
    procs += 1;
    byType[t] = Math.round(((byType[t] || 0) + Number(pr) / 1048576));
  }
  return procs ? { workingSetMB: Math.round(ws / 1048576), privateMB: Math.round(priv / 1048576), procs, privateByTypeMB: byType } : null;
}

async function launch() {
  debitRootRequest(); // before Edge exists and before any page asks Google for the root
  profile = fs.mkdtempSync(path.join(os.tmpdir(), 'je-meshcap-'));
  const linux = process.platform !== 'win32';
  const angle = process.env.JE_ANGLE === 'swiftshader' ? ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--disable-gpu']
    : linux ? ['--enable-features=Vulkan', '--use-angle=vulkan', '--enable-gpu'] : ['--use-angle=d3d11']; // (JE_ANGLE=swiftshader: gate 16c)
  edge = spawn(linux ? (process.env.JE_CHROME || '/usr/bin/google-chrome') : 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    ['--headless=new', ...(linux ? ['--no-sandbox'] : []), `--user-data-dir=${profile}`,
    `--window-size=${W},${H}`, '--ignore-gpu-blocklist', ...angle,
    `--remote-debugging-port=${PORT}`, '--disable-extensions',
    '--disable-background-timer-throttling', '--disable-renderer-backgrounding', '--no-first-run', 'about:blank'],
    { stdio: 'ignore', detached: linux });
  edge.on('error', (e) => console.error(e.message));
  for (let i = 0; i < 60 && !ws; i += 1) {
    try {
      const page = (await (await fetch(`http://127.0.0.1:${PORT}/json`)).json()).find((t) => t.type === 'page');
      if (page) {
        ws = new WebSocket(page.webSocketDebuggerUrl);
        await new Promise((r) => ws.addEventListener('open', r));
      }
    } catch { /* starting */ }
    if (!ws) await sleep(500);
  }
  ws.addEventListener('message', (e) => {
    const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) return pending.get(m.id)(m), pending.delete(m.id);
    if (m.method === 'Network.responseReceived' && m.params.response.status >= 400 && log.networkErrors.length < 20) {
      const response = m.params.response;
      try {
        const url = new URL(response.url);
        log.networkErrors.push({ host: url.hostname, path: url.pathname, status: response.status });
      } catch { /* omit malformed URLs */ }
    }
    if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails?.exception?.description?.slice(0, 200));
  });
  for (const m of ['Runtime.enable', 'Page.enable', 'Network.enable']) await send(m);
  await send('Emulation.setDeviceMetricsOverride', { width: W, height: H, deviceScaleFactor: 1, mobile: false });
  sessionStart = Date.now();
  // job.page picks another capture page with the same window.__mesh interface (splat.html for gate 11).
  await send('Page.navigate', { url: `${APP}/${job.page || 'mesh.html'}?w=${W}&h=${H}` });
  for (let i = 0; i < 120 && !(await evaluate('!!window.__mesh').catch(() => false)); i += 1) await sleep(500);
  log.gl = await evaluate(`(() => { const g = document.createElement('canvas').getContext('webgl2'); const x = g && g.getExtension('WEBGL_debug_renderer_info');
    return g ? (x ? g.getParameter(x.UNMASKED_RENDERER_WEBGL) : g.getParameter(g.RENDERER)) : 'no webgl2'; })()`).catch((e) => String(e));
  try {
    log.init = await evaluate(`window.__mesh.init(${JSON.stringify({ w: W, h: H, sse: job.sse || 8, splat: job.splat })})`);
  } catch (e) {
    // a Cesium RuntimeError's description carries no message: the page keeps it in __mesh.st.error
    const why = await evaluate('window.__mesh.st.error').catch(() => null);
    throw new Error(`mesh init failed: ${why || e.message} (webgl2: ${log.gl}; page errors: ${errors.slice(-3).join(' | ')})`);
  }
  console.log(`init ${JSON.stringify(log.init)} after ${Date.now() - t0} ms`);
}

/** The frames of one job, into dir; views already on disk are skipped (a killed run resumes). Fills lg. */
async function captureFrames(j, dir, lg) {
  fs.mkdirSync(dir, { recursive: true });
  const quality = j.quality || 92;
  // Frames under this checkout's data/ are saved by the page through the dev server; elsewhere by screenshot.
  const dataRoot = path.resolve(REPO, 'data');
  const rel = path.relative(dataRoot, path.resolve(dir));
  const inData = rel && !rel.startsWith('..') && !path.isAbsolute(rel) && !process.env.JE_MESH_SCREENSHOT ? rel.split(path.sep).join('/') : null;
  lg.saveVia = inData ? 'page' : 'screenshot';
  // Pre-warm: a cold tileset needs tens of seconds for its first view, so load it once without the per-view limit.
  const first = j.views.find((v) => !fs.existsSync(path.join(dir, `${v.name}.jpg`)));
  if (first) {
    await evaluate(`window.__mesh.pose(${JSON.stringify(first)})`);
    lg.prewarm = await evaluate(`window.__mesh.settle(${JSON.stringify({ maxMs: 180000 })})`);
    console.log(`prewarm ${JSON.stringify(lg.prewarm)}`);
  }
  for (const [k, v] of j.views.entries()) {
    const file = path.join(dir, `${v.name}.jpg`);
    if (fs.existsSync(file)) {
      lg.skipped += 1;
      continue;
    }
    let s;
    if (inData) {
      // One round trip: the page poses, settles, encodes and POSTs the frame to the dev server.
      s = await evaluate(`window.__mesh.shoot(${JSON.stringify(v)}, ${JSON.stringify({ dir: inData, quality: quality / 100, maxMs: j.maxSettleMs || 20000 })})`);
      lg.shotMs += s.shotMs;
    } else {
      await evaluate(`window.__mesh.pose(${JSON.stringify(v)})`);
      s = await evaluate(`window.__mesh.settle(${JSON.stringify({ maxMs: j.maxSettleMs || 20000 })})`);
      const ts = Date.now();
      const m = await send('Page.captureScreenshot', { format: 'jpeg', quality, optimizeForSpeed: true, clip: { x: 0, y: 0, width: W, height: H, scale: 1 } });
      fs.writeFileSync(`${file}.part`, Buffer.from(m.result.data, 'base64'));
      fs.renameSync(`${file}.part`, file); // atomic: resumable runs trust finished files only
      lg.shotMs += Date.now() - ts;
    }
    lg.settleMs += s.ms;
    if (s.ms > 3000) lg.slow.push([v.name, s.ms]);
    if (!s.loaded) lg.unloaded.push(v.name);
    lg.views += 1;
    if (TRIM_EVERY > 0 && lg.views % TRIM_EVERY === 0) {
      const t = await evaluate('window.__mesh.trim ? window.__mesh.trim() : null');
      if (t) (lg.trims ||= []).push({ at: v.name, ...t, edge: edgeMB() });
    }
    if (k % 30 === 0) {
      const c = await evaluate('window.__mesh.credits()');
      lg.credits[c.text] = (lg.credits[c.text] || 0) + 1;
      console.log(`${k + 1}/${j.views.length} ${v.name} settle ${s.ms} ms (${s.draws} draws)`);
    }
  }
}

const summary = (lg, extra = {}) => ({ wallS: lg.wallS, views: lg.views, skipped: lg.skipped, settleMs: lg.settleMs, shotMs: lg.shotMs, unloaded: lg.unloaded.length, stats: lg.stats, errors: errors.slice(0, 5), ...extra });

let code = 0;
try {
  await launch();

  if (mode === 'ground') {
    const heights = [];
    const B = 40;
    for (let i = 0; i < job.points.length; i += B) {
      heights.push(...(await evaluate(`window.__mesh.groundAt(${JSON.stringify(job.points.slice(i, i + B))})`)));
      if ((i / B) % 5 === 0) console.log(`ground ${Math.min(i + B, job.points.length)}/${job.points.length}`);
    }
    fs.writeFileSync(out, JSON.stringify({ heights, stats: await evaluate('window.__mesh.stats()') }));
  } else if (mode === 'depth') {
    // Gate 11: the mesh surface each view sees, on a grid of pixels ([lon, lat, h] or null), after its tiles load.
    const grids = {};
    for (const [k, v] of job.views.entries()) {
      await evaluate(`window.__mesh.pose(${JSON.stringify(v)})`);
      const s = await evaluate(`window.__mesh.settle(${JSON.stringify({ maxMs: k === 0 ? 180000 : 30000 })})`);
      const ts = Date.now();
      grids[v.name] = await evaluate(`window.__mesh.depthGrid(${v.nx || 64}, ${v.ny || 64})`);
      console.log(`${k + 1}/${job.views.length} ${v.name} settle ${s.ms} ms, grid ${Date.now() - ts} ms`);
    }
    fs.writeFileSync(out, JSON.stringify({ grids, stats: await evaluate('window.__mesh.stats()') }));
  } else if (mode === 'frames') {
    await captureFrames(job, out, log);
    log.edge = edgeMB(); // JE_MESH_MEM=1: Edge's memory at the end of this one-chunk launch
  } else {
    // serve: many jobs, one root request. Each stdin line is a job.json path; each answer one "@@{json}" line.
    fs.mkdirSync(out, { recursive: true });
    console.log(`@@${JSON.stringify({ ready: true, init: log.init, edge: edgeMB() })}`);
    for await (const raw of readline.createInterface({ input: process.stdin })) {
      const line = raw.trim();
      if (!line) continue;
      if (line === 'quit') break;
      const ageS = Math.round((Date.now() - sessionStart) / 1000);
      if (ageS > SESSION_HARD_S) {
        console.log(`@@${JSON.stringify({ job: line, ok: false, renew: true, ageS })}`);
        break; // the session is too old to start another job: the caller opens a new one
      }
      const lg = newLog();
      const tj = Date.now();
      try {
        const j = JSON.parse(fs.readFileSync(line, 'utf8'));
        if ((j.w || W) !== W || (j.h || H) !== H || (j.sse || job.sse || 8) !== (job.sse || 8)) throw new Error('job size or sse differs from the session');
        await captureFrames(j, out, lg);
        lg.stats = await evaluate('window.__mesh.stats()');
        const memBefore = edgeMB();
        const trim = await evaluate('window.__mesh.trim ? window.__mesh.trim() : null');
        const memAfter = edgeMB();
        lg.wallS = Math.round((Date.now() - tj) / 100) / 10;
        lg.errors = errors.splice(0);
        fs.writeFileSync(path.join(out, 'capture-log.json'), JSON.stringify(lg, null, 1));
        console.log(`@@${JSON.stringify(summary(lg, { job: line, ok: true, ageS, trim, trims: lg.trims || [], edgeBeforeTrim: memBefore, edgeAfterTrim: memAfter }))}`);
      } catch (e) {
        console.log(`@@${JSON.stringify({ job: line, ok: false, error: String(e?.stack || e).slice(0, 400), ageS })}`);
        throw e;
      }
    }
  }
  if (mode !== 'serve') log.stats = await evaluate('window.__mesh.stats()');
} catch (e) {
  code = 1;
  errors.push(String(e?.stack || e).slice(0, 400));
} finally {
  log.wallS = Math.round((Date.now() - t0) / 100) / 10;
  log.errors = errors;
  if (mode === 'frames') {
    fs.mkdirSync(out, { recursive: true });
    fs.writeFileSync(path.join(out, 'capture-log.json'), JSON.stringify(log, null, 1));
  }
  console.log(JSON.stringify(summary(log)));
  try { ws?.close(); } catch { /* closed */ }
  if (edge && process.platform !== 'win32') {
    try { process.kill(-edge.pid, 'SIGTERM'); } catch { /* already gone */ }
  } else if (edge) {
    spawnSync('taskkill', ['/PID', String(edge.pid), '/T', '/F'], { stdio: 'ignore' });
    spawnSync('powershell', ['-NoProfile', '-Command', `Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" | Where-Object { $_.CommandLine -like '*${path.basename(profile)}*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }`], { stdio: 'ignore' });
  }
  process.exit(code);
}
