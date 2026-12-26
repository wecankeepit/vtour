// Phase 7 capture driver: headless Edge (DevTools port 9341) opens
// player/capture.html on the dev server (4174, browser key by referrer) and,
// for each pano id in a job file, shows the pano once and screenshots square
// 90° views: the six cube faces, one pitched up 45° (under the up face's strip)
// and four pitched down 45° between the side faces.
// The Maps JS view is at most 90° across its longer side (zoom 1; lower zooms
// clamp, measured by calibrate mode), so a face cannot be cropped out of a
// wider view. Instead the stitcher (engine/stitch.py) masks the bottom strip
// where Google's logo and copyright are drawn and fills it from the
// overlapping pitched views. Requests to Google are
// counted by kind and the run is rate-limited (MIN_PANO_MS per pano).
//
//   node player/scripts/sv_capture.mjs capture <job.json> <out-dir> [log-dir]
// The run's log goes to log-dir when given (engine/package.py: data/passes/<slug>),
// else to out-dir.
//   node player/scripts/sv_capture.mjs calibrate <panoId> <out-dir>
//   node player/scripts/sv_capture.mjs probe <job.json> <out-dir>
//   node player/scripts/sv_capture.mjs graph <job.json> <out-dir>
// graph: no panorama object at all (StreetViewService metadata only, not a
// billed load): walk links and other-date panos from job.seeds, keeping the
// walk within job.maxDistM of job.rail ([[lat, lon], ...]); job.known holds
// records of an earlier walk to reuse. Writes graph-log.json.
// probe: show each pano once, record its status, location, description and
// linked panos, and save one view at the job's heading (indoor checks).
//
// job.json: { "face": 1024, "panos": [{ "panoId": "...", "heading": 0 }, ...] }
// Writes <out-dir>/<panoId>/h<heading>p<pitch>.png and <out-dir>/capture-log.json.
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const [mode, arg, outDir, logArg] = process.argv.slice(2);
// A pano is captured when its stitched jpg is in any package (raw views are disposable once stitched,
// HANDBOOK): capture mode never shows (bills) it again, whatever the job lists.
const PACKAGES = process.env.SV_PACKAGES_DIR || path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'data', 'packages');
const stitchedIn = (id) => {
  try {
    return fs.readdirSync(PACKAGES).find((d) => fs.existsSync(path.join(PACKAGES, d, 'panos', `${id}.jpg`))) || null;
  } catch { return null; }
};
const logDir = logArg || outDir;
if (!mode || !arg || !outDir) {
  console.error('usage: sv_capture.mjs capture <job.json> <out-dir> | calibrate <panoId> <out-dir>');
  process.exit(2);
}
// SV_APP and SV_DEBUG_PORT let a second worker capture against its own server.
const PORT = Number(process.env.SV_DEBUG_PORT) || 9341;
const APP = process.env.SV_APP || 'http://localhost:4174';
const MIN_PANO_MS = 1500;
const SETTLE_MS = 500;
const MAX_SETTLE_MS = 10000;
// Zoom 1 = exactly 90° across the width (calibrate mode fits it: 90.00°).
const ZOOM = 1;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const job = mode === 'capture' || mode === 'probe' || mode === 'graph' ? JSON.parse(fs.readFileSync(arg, 'utf8')) : { face: 1024, panos: [{ panoId: arg, heading: 0 }] };
const FACE = job.face || 1024;
const W = FACE;
const H = FACE;
fs.mkdirSync(outDir, { recursive: true });
fs.mkdirSync(logDir, { recursive: true });

// A throwaway profile, deleted when the run ends (below). Each one used to stay in %TEMP% at 0.4-0.65 GB: the disk
// cache (the panoramas' imagery tiles, 0.2-0.36 GB) and Edge's component downloads (component_crx_cache,
// ProvenanceData: about 0.35 GB a fresh profile); LA's dense inset runs, 2026-11-23, took C: under its floor. The cache
// is capped (DISK_CACHE_BYTES) and component updates are off; a capture needs neither.
const DISK_CACHE_BYTES = 64 * 2 ** 20;
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'je-svcap-'));
const edge = spawn('C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe', ['--headless=new', `--user-data-dir=${profile}`,
  `--window-size=${W},${H}`, '--ignore-gpu-blocklist', '--use-angle=d3d11', `--remote-debugging-port=${PORT}`, '--disable-extensions',
  `--disk-cache-size=${DISK_CACHE_BYTES}`, `--media-cache-size=${DISK_CACHE_BYTES}`, '--disable-component-update',
  '--disable-background-networking', '--no-first-run', 'about:blank'], { stdio: 'ignore' });
let ws;
let n = 1;
const pending = new Map();
const inflight = new Map();
let lastNet = Date.now();
const counts = {};
const errors = [];
const kind = (u) => {
  if (/GetMetadata|photometa/i.test(u)) return 'pano metadata (Maps JS)';
  if (/streetviewpixels|\/cbk\?|tile\?/.test(u)) return 'pano imagery tiles';
  if (/maps\.googleapis\.com\/maps\/api\/js\b/.test(u)) return 'Maps JS bootstrap';
  if (/maps\.googleapis\.com\/maps\/api\/mapsjs\/gen_204|csi\.gstatic|gen_204/.test(u)) return 'telemetry';
  if (/AuthenticationService|QuotaService/.test(u)) return 'auth/quota (Maps JS)';
  return null;
};
const send = (method, params = {}) => new Promise((r) => { const i = n++; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
const evaluate = async (expression) => {
  const m = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (m.result?.exceptionDetails) throw new Error(m.result.exceptionDetails.exception?.description || 'evaluate failed');
  return m.result?.result?.value;
};
async function settle() {
  const t0 = Date.now();
  await sleep(150);
  while (Date.now() - t0 < MAX_SETTLE_MS && (inflight.size > 0 || Date.now() - lastNet < SETTLE_MS)) await sleep(50);
  // Two frames after the last tile so it is drawn.
  await evaluate('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))');
  return Date.now() - t0;
}
async function shot(file) {
  const m = await send('Page.captureScreenshot', { format: 'png', clip: { x: 0, y: 0, width: W, height: H, scale: 1 } });
  fs.writeFileSync(`${file}.part`, Buffer.from(m.result.data, 'base64'));
  fs.renameSync(`${file}.part`, file); // atomic: resumable runs trust finished files only
}
// Compass headings and pitches: cube faces, then the fillers for the masked strips.
const VIEWS = [[0, 0], [90, 0], [180, 0], [270, 0], [0, 90], [0, -90], [0, 45], [45, -45], [135, -45], [225, -45], [315, -45]];
const viewName = (h, p) => `h${h}p${p}`;

const log = { startedAt: new Date().toISOString(), face: FACE, viewPx: [W, H], zoom: ZOOM, panos: [] };
const t0 = Date.now();
try {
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
    if (m.method === 'Network.requestWillBeSent') {
      const u = m.params.request.url;
      if (u.startsWith(APP) || u.startsWith('data:')) return;
      inflight.set(m.params.requestId, u);
      lastNet = Date.now();
      const k = kind(u);
      if (k) counts[k] = (counts[k] || 0) + 1;
    } else if (m.method === 'Network.loadingFinished' || m.method === 'Network.loadingFailed') {
      if (inflight.delete(m.params.requestId)) lastNet = Date.now();
    } else if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails?.exception?.description?.slice(0, 200));
  });
  for (const m of ['Runtime.enable', 'Page.enable', 'Network.enable']) await send(m);
  await send('Emulation.setDeviceMetricsOverride', { width: W, height: H, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: `${APP}/capture.html?w=${W}&h=${H}` });
  for (let i = 0; i < 60 && !(await evaluate('!!window.__cap').catch(() => false)); i += 1) await sleep(500);
  await evaluate(mode === 'graph' ? 'window.__cap.initService()' : 'window.__cap.init()');

  if (mode === 'calibrate') {
    // Same pano at two zooms and with the heading turned by 30°: fit the FOV offline.
    const id = job.panos[0].panoId;
    const r = await evaluate(`window.__cap.show(${JSON.stringify(id)})`);
    log.panos.push(r);
    log.zooms = [];
    for (const z of [0.5, 1, 1.5]) {
      for (const h of [0, 30]) {
        const got = await evaluate(`window.__cap.view(${h}, 0, ${z})`);
        await settle();
        await shot(path.join(outDir, `cal-z${z}-h${h}.png`));
        log.zooms.push({ set: z, got, h });
      }
    }
  } else if (mode === 'graph') {
    const R = 6371008.8;
    const rad = (d) => (d * Math.PI) / 180;
    const rail = job.rail;
    const distToRail = (lat, lon) => {
      // Nearest sample is enough at 5 m spacing for a 20 m corridor.
      let best = Infinity;
      for (const [a, b] of rail) {
        const x = rad(lon - b) * Math.cos(rad((lat + a) / 2)) * R;
        const y = rad(lat - a) * R;
        best = Math.min(best, Math.hypot(x, y));
      }
      return best;
    };
    const known = job.known || {};
    const recs = {};
    const queue = [...job.seeds];
    const seen = new Set(queue);
    let calls = 0;
    while (queue.length && Object.keys(recs).length < (job.maxPanos || 5000)) {
      const id = queue.shift();
      let r = known[id];
      if (!r) {
        r = await evaluate(`window.__cap.meta(${JSON.stringify(id)})`);
        calls += 1;
        await sleep(60);
      }
      r.distM = r.status === 'OK' && r.lat != null ? Math.round(distToRail(r.lat, r.lon) * 10) / 10 : null;
      recs[id] = r;
      if (r.status !== 'OK' || r.distM == null || r.distM > job.maxDistM) continue;
      for (const n of [...(r.links || []).map((l) => l.pano), ...(r.time || []).map((t) => t.pano)]) {
        if (n && !seen.has(n)) { seen.add(n); queue.push(n); }
      }
      if (calls && calls % 100 === 0) console.log(`${calls} metadata calls, ${Object.keys(recs).length} panos, queue ${queue.length}`);
    }
    log.graph = recs;
    log.metadataCalls = calls;
    console.log(`graph: ${Object.keys(recs).length} panos, ${calls} new metadata calls`);
  } else if (mode === 'probe') {
    let last = 0;
    for (const p of job.panos) {
      await sleep(Math.max(0, MIN_PANO_MS - (Date.now() - last)));
      last = Date.now();
      const r = await evaluate(`window.__cap.show(${JSON.stringify(p.panoId)})`);
      const rec = { ...p, status: r.status, shownId: r.panoId, lat: r.lat, lon: r.lon, description: r.description, copyright: r.copyright };
      if (r.status === 'OK') {
        rec.links = await evaluate('window.__cap.links()');
        await evaluate(`window.__cap.view(${Number(p.heading) || 0}, 0, ${ZOOM})`);
        await settle();
        await shot(path.join(outDir, `${p.panoId.replace(/[^\w-]/g, '_')}.png`));
      }
      log.panos.push(rec);
      console.log(`${p.panoId} ${r.status} links=${rec.links?.length ?? 0}`);
    }
  } else {
    let last = 0;
    for (const [k, p] of job.panos.entries()) {
      const dir = path.join(outDir, p.panoId);
      if (fs.existsSync(path.join(dir, `${viewName(...VIEWS.at(-1))}.png`))) {
        log.panos.push({ panoId: p.panoId, skipped: 'already captured' });
        continue;
      }
      const pkg = stitchedIn(p.panoId);
      if (pkg) {
        log.panos.push({ panoId: p.panoId, skipped: `stitched in ${pkg}` });
        console.log(`${k + 1}/${job.panos.length} ${p.panoId} skipped: stitched in ${pkg}`);
        continue;
      }
      await sleep(Math.max(0, MIN_PANO_MS - (Date.now() - last)));
      last = Date.now();
      const r = await evaluate(`window.__cap.show(${JSON.stringify(p.panoId)})`);
      const rec = { panoId: p.panoId, status: r.status, shownId: r.panoId, loadMs: r.ms, lat: r.lat, lon: r.lon, description: r.description, copyright: r.copyright, settleMs: [] };
      if (r.status === 'OK') {
        fs.mkdirSync(dir, { recursive: true });
        for (const [h, pitch] of VIEWS) {
          await evaluate(`window.__cap.view(${h}, ${pitch}, ${ZOOM})`);
          rec.settleMs.push(await settle());
          await shot(path.join(dir, `${viewName(h, pitch)}.png`));
        }
      }
      log.panos.push(rec);
      console.log(`${k + 1}/${job.panos.length} ${p.panoId} ${r.status} ${rec.settleMs.reduce((a, b) => a + b, 0)} ms`);
    }
  }
  log.state = await evaluate('window.__cap.st');
} finally {
  log.wallS = Math.round((Date.now() - t0) / 100) / 10;
  log.requests = counts;
  log.errors = errors;
  fs.writeFileSync(path.join(logDir, `${mode === 'capture' ? 'capture' : mode}-log.json`), JSON.stringify(log, null, 1));
  console.log(JSON.stringify({ wallS: log.wallS, panos: log.panos.length, requests: counts, state: log.state, errors: errors.slice(0, 5) }));
  try { ws?.close(); } catch { /* closed */ }
  spawnSync('taskkill', ['/PID', String(edge.pid), '/T', '/F'], { stdio: 'ignore' });
  spawnSync('powershell', ['-NoProfile', '-Command', `Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" | Where-Object { $_.CommandLine -like '*${path.basename(profile)}*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }`], { stdio: 'ignore' });
  // The profile goes with the run (Edge's files can stay locked for a moment after the kill: retried).
  try {
    fs.rmSync(profile, { recursive: true, force: true, maxRetries: 20, retryDelay: 500 });
  } catch (e) {
    console.error(`profile ${profile} not removed: ${e.code || e.message}`);
  }
}
