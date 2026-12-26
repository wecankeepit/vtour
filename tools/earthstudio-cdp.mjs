// Local Chrome/Edge CDP worker for Google Earth Studio Cloud Render (personal, non-commercial use).
// Connects to a local Chrome/Edge instance running with --remote-debugging-port (default 9222), or
// launches one with a persistent profile under data/earthstudio-profile (--launch). Never touches or
// bypasses credentials: if Earth Studio redirects to accounts.google.com, exits cleanly with code 10
// so you can sign in once in that profile window.
//
// Usage:
//   node tools/earthstudio-cdp.mjs check  [--port 9222] [--launch]
//   node tools/earthstudio-cdp.mjs submit <esp_or_manifest> [--port 9222] [--launch] [--ignore-quota] [--no-submit]
//       (--no-submit imports and checks the Render dialog, then Cancels: sends nothing, counts nothing)
//   node tools/earthstudio-cdp.mjs poll   <out_dir_or_manifest> [--port 9222] [--download-dir DIR]
//   node tools/earthstudio-cdp.mjs run    <esp_or_manifest> [--slug SLUG] [--port 9222] [--launch]
//                                         [--poll-s 30] [--max-wait-min 45]
//
// Pure helpers are exported at the bottom for unit tests (node --test tools/earthstudio-cdp.test.mjs).
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const ROOT = path.resolve(HERE, '..');
export const DEFAULT_PORT = 9222;
export const DAILY_QUOTA_FRAMES = 18000; // Earth Studio Cloud Render daily limit (10 min @ 30 fps)
export const STUDIO_URL = 'https://earth.google.com/studio/';
export const DEFAULT_QUOTA_FILE = path.join(ROOT, 'data', 'cache', 'earthstudio-quota.json');
export const DEFAULT_PROFILE_DIR = path.join(ROOT, 'data', 'earthstudio-profile');

const CHROME_CANDIDATES = [
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
export const utcDay = (now = new Date()) => now.toISOString().slice(0, 10);

// --- CLI parsing & pure state helpers -------------------------------------------------------------

export function parseArgs(argv) {
  const args = [...argv];
  const mode = args.shift() || 'check';
  const positional = [];
  const opts = {
    mode,
    port: DEFAULT_PORT,
    launch: false,
    profile: DEFAULT_PROFILE_DIR,
    browser: null,
    quotaFile: DEFAULT_QUOTA_FILE,
    ignoreQuota: false,
    downloadDir: null,
    slug: null,
    pollS: 30,
    maxWaitMin: 45,
    dryRun: false,
    close: false,
    retryFailed: false,
    noSubmit: false,
  };
  for (let i = 0; i < args.length; i += 1) {
    const a = args[i];
    if (a === '--port') opts.port = Number(args[++i]);
    else if (a === '--launch') opts.launch = true;
    else if (a === '--profile') opts.profile = path.resolve(args[++i]);
    else if (a === '--browser') opts.browser = args[++i];
    else if (a === '--quota-file') opts.quotaFile = path.resolve(args[++i]);
    else if (a === '--ignore-quota') opts.ignoreQuota = true;
    else if (a === '--download-dir') opts.downloadDir = path.resolve(args[++i]);
    else if (a === '--slug') opts.slug = args[++i];
    else if (a === '--poll-s') opts.pollS = Math.max(5, Number(args[++i]));
    else if (a === '--max-wait-min') opts.maxWaitMin = Math.max(1, Number(args[++i]));
    else if (a === '--dry-run') opts.dryRun = true;
    else if (a === '--close') opts.close = true; // close the browser when done (not while it waits for his sign-in)
    else if (a === '--no-submit') opts.noSubmit = true; // import and open the Render dialog, check it, Cancel: sends nothing, counts nothing
    else if (a === '--retry-failed') opts.retryFailed = true; // resubmit parts Cloud Render failed (spends the day's frames again)
    else if (!a.startsWith('-')) positional.push(a);
    else throw new Error(`Unknown option: ${a}`);
  }
  opts.target = positional[0] ? path.resolve(positional[0]) : null;
  return opts;
}

export function readJsonSafe(file, fallback) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch {
    return fallback;
  }
}

export function writeJsonAtomic(file, obj) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(obj, null, 2), 'utf8');
  fs.renameSync(tmp, file);
}

export function readQuota(quotaFile, now = new Date()) {
  const day = utcDay(now);
  const ledger = readJsonSafe(quotaFile, {});
  const entry = ledger[day] || { frames: 0, jobs: [] };
  const used = Number(entry.frames || 0);
  return { day, used, remaining: Math.max(0, DAILY_QUOTA_FRAMES - used), limit: DAILY_QUOTA_FRAMES, ledger };
}

export function recordQuota(quotaFile, { name, frames }, now = new Date()) {
  const { day, ledger } = readQuota(quotaFile, now);
  const entry = ledger[day] || { frames: 0, jobs: [] };
  entry.frames = Number(entry.frames || 0) + Number(frames || 0);
  entry.jobs = [...(entry.jobs || []), { name, frames: Number(frames || 0), at: now.toISOString() }];
  ledger[day] = entry;
  writeJsonAtomic(quotaFile, ledger);
  return readQuota(quotaFile, now);
}

/** Resolve a single .esp file, an esp-manifest.json, or a directory containing esp-manifest.json. */
export function resolveTargets(targetPath) {
  if (!targetPath) throw new Error('target path (.esp, esp-manifest.json, or folder) is required');
  const st = fs.statSync(targetPath);
  if (st.isDirectory()) {
    const mfPath = path.join(targetPath, 'esp-manifest.json');
    if (fs.existsSync(mfPath)) return resolveTargets(mfPath);
    const esps = fs.readdirSync(targetPath).filter((f) => f.endsWith('.esp')).sort();
    if (!esps.length) throw new Error(`no esp-manifest.json or .esp files in ${targetPath}`);
    return {
      outDir: targetPath,
      manifest: null,
      parts: esps.map((f) => espSummary(path.join(targetPath, f))),
    };
  }
  if (targetPath.endsWith('.json')) {
    const mf = JSON.parse(fs.readFileSync(targetPath, 'utf8'));
    const outDir = path.dirname(targetPath);
    const parts = (mf.parts || []).map((p) => ({
      file: p.file,
      absPath: path.join(outDir, p.file),
      name: path.basename(p.file, '.esp'),
      frames: Number(p.frames || (Number(p.durationFrames || 0) + 1)),
      durationFrames: Number(p.durationFrames ?? Math.max(1, Number(p.frames || 1) - 1)),
      width: Number(mf.width || 1920),
      height: Number(mf.height || 1080),
    }));
    return { outDir, manifest: mf, parts };
  }
  if (targetPath.endsWith('.esp')) {
    return { outDir: path.dirname(targetPath), manifest: null, parts: [espSummary(targetPath)] };
  }
  throw new Error(`unsupported target: ${targetPath}`);
}

export function espSummary(espPath) {
  const raw = JSON.parse(fs.readFileSync(espPath, 'utf8'));
  const dur = Number(raw?.settings?.duration || 0);
  const name = raw?.settings?.name || path.basename(espPath, '.esp');
  return {
    file: path.basename(espPath),
    absPath: espPath,
    name,
    frames: dur + 1,
    durationFrames: dur,
    width: Number(raw?.settings?.dimensions?.width || 1920),
    height: Number(raw?.settings?.dimensions?.height || 1080),
  };
}

export function loadJobs(outDir) {
  return readJsonSafe(path.join(outDir, 'esp-jobs.json'), { format: 'vtour-esp-jobs/1', jobs: {} });
}

export function saveJobs(outDir, state) {
  writeJsonAtomic(path.join(outDir, 'esp-jobs.json'), state);
}

// Job states in esp-jobs.json: 'submitting' (Submit is about to be clicked), 'unconfirmed' (it was clicked but the
// confirmation did not come: Google may or may not have the render), 'submitted', 'downloaded', 'failed'.
// Frames are counted against the day's limit once per job, when Google is known to have it (quotaCounted).
const PLACED = ['submitted', 'downloaded', 'failed', 'submitting', 'unconfirmed'];

/**
 * A submit that did not end cleanly is checked against Google's Cloud Renders list before anything is counted or sent
 * again: a name on the list means Google has the render (it counts, once); a name not on it means nothing was sent.
 * listed: the lower-cased text of each row of the list.
 */
export function reconcileJobs(jobsState, listed) {
  const confirm = [];
  const resubmit = [];
  for (const [name, job] of Object.entries(jobsState.jobs || {})) {
    if (!['submitting', 'unconfirmed'].includes(job.state)) continue;
    if ((listed || []).some((t) => t.includes(name.toLowerCase()))) confirm.push(name);
    else resubmit.push(name);
  }
  return { confirm, resubmit };
}

/** Count a job's frames against the day once, whichever way it became known to Google. */
export function countJobOnce(quotaFile, jobsState, name, frames, now = new Date()) {
  const job = jobsState.jobs[name];
  if (job.quotaCounted) return false;
  recordQuota(quotaFile, { name, frames }, now);
  job.quotaCounted = true;
  return true;
}

/** Decide which pending parts fit inside today's remaining 18,000-frame Cloud Render quota. */
export function planSubmissions(parts, jobsState, quotaRemaining, { ignoreQuota = false, retryFailed = false } = {}) {
  const submit = [];
  const deferred = [];
  let rem = quotaRemaining;
  for (const p of parts) {
    const cur = jobsState.jobs?.[p.name];
    if (cur && PLACED.includes(cur.state) && !(retryFailed && cur.state === 'failed')) continue;
    if (ignoreQuota || p.frames <= rem) {
      submit.push(p);
      rem = Math.max(0, rem - p.frames);
    } else {
      deferred.push({ ...p, reason: `needs ${p.frames} frames; ${rem} left of ${DAILY_QUOTA_FRAMES} today` });
    }
  }
  return { submit, deferred, remainingAfter: rem };
}

// --- CDP connection & browser launcher ------------------------------------------------------------

function findBrowser(explicit) {
  if (explicit && fs.existsSync(explicit)) return explicit;
  for (const c of CHROME_CANDIDATES) if (fs.existsSync(c)) return c;
  throw new Error('Could not find Chrome or Edge; pass --browser <path>');
}

async function listTargets(port) {
  const r = await fetch(`http://127.0.0.1:${port}/json`);
  if (!r.ok) throw new Error(`CDP HTTP ${r.status}`);
  return r.json();
}

async function ensureBrowser({ port, launch, profile, browser }) {
  try {
    return { targets: await listTargets(port), spawned: null };
  } catch (e) {
    if (!launch) {
      throw new Error(
        `No browser listening on 127.0.0.1:${port} (${e.message}). ` +
        `Start Chrome/Edge with --remote-debugging-port=${port} or pass --launch.`,
      );
    }
  }
  const exe = findBrowser(browser);
  fs.mkdirSync(profile, { recursive: true });
  const child = spawn(exe, [
    `--remote-debugging-port=${port}`,
    `--user-data-dir=${profile}`,
    '--no-first-run',
    '--no-default-browser-check',
    STUDIO_URL,
  ], { detached: true, stdio: 'ignore' });
  child.unref();
  for (let i = 0; i < 40; i += 1) {
    await sleep(500);
    try {
      const targets = await listTargets(port);
      if (targets.length) return { targets, spawned: child };
    } catch { /* booting */ }
  }
  throw new Error(`Launched ${exe} but CDP on port ${port} did not answer in 20 s`);
}

class CDPClient {
  constructor(ws) {
    this.ws = ws;
    this.nextId = 1;
    this.pending = new Map();
    ws.addEventListener('message', (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject, timer } = this.pending.get(msg.id);
        clearTimeout(timer);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(`CDP ${msg.error.message || JSON.stringify(msg.error)}`));
        else resolve(msg.result);
      }
    });
  }

  send(method, params = {}, timeoutMs = 45000) {
    return new Promise((resolve, reject) => {
      const id = this.nextId++;
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`CDP timeout on ${method} (${timeoutMs} ms)`));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async eval(expression) {
    const r = await this.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (r?.exceptionDetails) {
      throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text || 'JS exception');
    }
    return r?.result?.value;
  }

  async waitFor(expression, { timeoutMs = 30000, intervalMs = 300, label = expression } = {}) {
    const t0 = Date.now();
    for (;;) {
      const v = await this.eval(expression).catch(() => false);
      if (v) return v;
      if (Date.now() - t0 > timeoutMs) throw new Error(`Timed out waiting for: ${label}`);
      await sleep(intervalMs);
    }
  }

  close() {
    try { this.ws.close(); } catch { /* closed */ }
  }
}

async function connectStudioPage(port, targets) {
  let page = targets.find((t) => t.type === 'page' && (t.url || '').includes('earth.google.com/studio'));
  if (!page) page = targets.find((t) => t.type === 'page');
  if (!page) {
    const r = await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(STUDIO_URL)}`, { method: 'PUT' });
    page = await r.json();
  }
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => {
    ws.addEventListener('open', res, { once: true });
    ws.addEventListener('error', rej, { once: true });
  });
  const cdp = new CDPClient(ws);
  for (const domain of ['Page', 'Runtime', 'DOM']) await cdp.send(`${domain}.enable`);
  const curUrl = await cdp.eval('location.href');
  if (!String(curUrl).includes('earth.google.com/studio')) {
    await cdp.send('Page.navigate', { url: STUDIO_URL });
    await sleep(3000);
  }
  return cdp;
}

async function assertSignedIn(cdp) {
  const info = await cdp.eval('({ href: location.href, host: location.hostname, title: document.title })');
  if (String(info.host).includes('accounts.google.com')) {
    const err = new Error('AUTH_REQUIRED: Google Earth Studio redirected to accounts.google.com. Sign in directly in the Chrome/Edge window and re-run.');
    err.exitCode = 10;
    throw err;
  }
  if (!String(info.href).includes('earth.google.com/studio')) {
    throw new Error(`Unexpected page URL: ${info.href}`);
  }
  return info;
}

// --- Earth Studio UI actions over CDP -------------------------------------------------------------

/**
 * Force one frame of a page that may be hidden or covered (its visibilityState was "hidden" on the live run, and a hidden page
 * draws nothing, so a menu does not react to the next click): a 2x2-pixel screenshot makes the browser render once.
 */
async function poke(cdp) {
  try {
    await cdp.send('Page.captureScreenshot', { format: 'jpeg', quality: 10, clip: { x: 0, y: 0, width: 2, height: 2, scale: 1 } }, 15000);
  } catch { /* a missed poke only costs the next click */ }
}

/** Real mouse move, press and release at a point: Earth Studio's menus ignore a synthetic element.click(). */
async function mouseClick(cdp, x, y) {
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
  await poke(cdp);
  await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 });
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 });
  await poke(cdp);
}

/**
 * Centre of the visible element whose text matches (searching the light DOM and every shadow root). An exact match wins, the
 * smallest one first; a button also matches when only its label ends the text (Material icons put a ligature word before it,
 * as in "cloud_queue Cloud Renders"); a button or menu item also matches when its text only starts with the wanted words.
 */
async function findByText(cdp, texts, { selector = 'button, [role="menuitem"], [role="button"], a, div, span, li, paper-item, mwc-button' } = {}) {
  const wanted = (Array.isArray(texts) ? texts : [texts]).map((t) => t.toLowerCase());
  return cdp.eval(`(() => {
    const wanted = ${JSON.stringify(wanted)};
    const found = [];
    const walk = (n) => {
      if (!n || !n.querySelectorAll) return;
      for (const el of n.querySelectorAll(${JSON.stringify(selector)})) {
        const r = el.getBoundingClientRect();
        if (!r.width || !r.height || r.bottom < 0 || r.right < 0) continue;
        const t = (el.innerText || el.textContent || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').replace(/\\s*[►▶▸›]$/, '').trim().toLowerCase(); // a submenu item reads "Import►"
        if (!t) continue;
        const button = el.tagName === 'BUTTON' || el.getAttribute('role') === 'button' || el.getAttribute('role') === 'menuitem';
        let rank = null;
        if (wanted.includes(t)) rank = 0;
        else if (button && wanted.some((w) => t.endsWith(' ' + w))) rank = 1;
        else if (button && wanted.some((w) => t.startsWith(w))) rank = 2;
        if (rank !== null) found.push({ rank, area: r.width * r.height, x: r.x + r.width / 2, y: r.y + r.height / 2, left: r.x, t });
      }
      for (const el of n.querySelectorAll('*')) if (el.shadowRoot) walk(el.shadowRoot);
    };
    walk(document);
    found.sort((a, b) => a.rank - b.rank || a.area - b.area);
    return found[0] || null;
  })()`);
}

/** Click the element whose text matches; returns its text, or null if nothing matched. */
async function clickByText(cdp, texts, opts) {
  const hit = await findByText(cdp, texts, opts);
  if (!hit) return null;
  await mouseClick(cdp, hit.x, hit.y);
  return hit.t;
}

/**
 * Earth Studio makes its file input only when "Earth Studio Project" is chosen, then clicks it, so there is nothing to find in
 * the DOM beforehand and no native dialog to drive. The page's input click is stubbed with a File built from the project's own
 * bytes (as read on the live page 2026-12-02), and File > Import > Earth Studio Project is clicked with real mouse events.
 */
/** Put the page back to its plain state: Cloud Renders panel closed, Render dialog cancelled, any open menu closed. */
async function resetUi(cdp) {
  for (let i = 0; i < 3; i += 1) {
    const panel = await cdp.eval(`[...document.querySelectorAll('button')].some((b) => /clean up/i.test(b.innerText || '') && b.getBoundingClientRect().width > 0)`);
    if (panel) {
      await clickByText(cdp, ['close'], { selector: 'button' });
      await sleep(500);
      continue;
    }
    const dialog = await cdp.eval(`(document.body.innerText || '').includes('Renders in the Cloud')`);
    if (dialog) {
      await clickByText(cdp, ['cancel'], { selector: 'button' });
      await sleep(500);
      continue;
    }
    break;
  }
  await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await sleep(300);
}

async function importEsp(cdp, part) {
  await resetUi(cdp);
  const bytes = fs.readFileSync(part.absPath).toString('base64');
  const picked = await cdp.eval(`(() => {
    const bin = Uint8Array.from(atob(${JSON.stringify(bytes)}), (c) => c.charCodeAt(0));
    window.__gevPicks = [];
    if (!window.__gevPickHooked) {
      const orig = HTMLInputElement.prototype.click;
      HTMLInputElement.prototype.click = function () {
        if (this.type === 'file') {
          window.__gevPicks.push(this.accept || 'file');
          const dt = new DataTransfer();
          dt.items.add(new File([window.__gevBin], ${JSON.stringify(path.basename(part.absPath))}, { type: 'application/json' }));
          this.files = dt.files;
          this.dispatchEvent(new Event('input', { bubbles: true }));
          this.dispatchEvent(new Event('change', { bubbles: true }));
          return undefined;
        }
        return orig.apply(this, arguments);
      };
      window.__gevPickHooked = true;
    }
    window.__gevBin = bin;
    return true;
  })()`);
  if (!picked) throw new Error('Could not hook the Earth Studio file input');
  const file = await findByText(cdp, ['file'], { selector: 'div, span, button' });
  if (!file) throw new Error('Could not find the File menu in Earth Studio');
  await mouseClick(cdp, file.x, file.y);
  await sleep(1500); // the menu slides open; measure it once it has stopped
  const imp = await findByText(cdp, ['import'], { selector: '[role="menuitem"], .goog-menuitem' });
  if (!imp) throw new Error('Could not find File > Import in Earth Studio');
  // A click on the label (as read on the live page) opens the submenu; a click in the middle of the wide row did not.
  await mouseClick(cdp, imp.left + 40, imp.y);
  await sleep(1200);
  const item = await findByText(cdp, ['earth studio project'], { selector: '[role="menuitem"], .goog-menuitem' });
  if (!item) {
    const seen = await cdp.eval(`[...document.querySelectorAll('.goog-menuitem')].filter((e) => e.getBoundingClientRect().width).map((e) => (e.innerText || '').replace(/\\s+/g, ' ').trim()).filter((t) => !/^log out/i.test(t)).slice(0, 14)`);
    throw new Error(`Could not find Import > Earth Studio Project in Earth Studio (menu shows: ${JSON.stringify(seen)}; File at ${Math.round(file.x)},${Math.round(file.y)}, Import at ${Math.round(imp.left)},${Math.round(imp.y)} ${imp.t})`);
  }
  // slide across to the submenu so it stays open
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: (imp.x + item.x) / 2, y: imp.y });
  await sleep(200);
  await mouseClick(cdp, item.x, item.y);
  await cdp.waitFor('(window.__gevPicks || []).length > 0', { timeoutMs: 10000, label: 'the file input of Import > Earth Studio Project' });
  await sleep(1000);
  // Dismiss unsaved-changes confirmation if shown.
  await clickByText(cdp, ['discard', 'ok', 'continue', 'don\'t save']);
  await cdp.waitFor(
    `document.title.toLowerCase().includes(${JSON.stringify(part.name.toLowerCase().slice(0, 24))})`,
    { timeoutMs: 25000, label: `project title "${part.name}"` },
  );
  await sleep(2500);
}

/** Text of the visible form fields and the dialog's words, to check the Render dialog before anything is sent. */
async function renderDialogState(cdp) {
  return cdp.eval(`(() => {
    const inputs = [];
    const walk = (n) => {
      if (!n || !n.querySelectorAll) return;
      for (const el of n.querySelectorAll('input')) {
        const r = el.getBoundingClientRect();
        if (r.width && r.height) inputs.push({ type: el.type, value: el.value, checked: el.checked });
      }
      for (const el of n.querySelectorAll('*')) if (el.shadowRoot) walk(el.shadowRoot);
    };
    walk(document);
    const text = (document.body.innerText || '').replace(/\\s+/g, ' ');
    return { inputs, text };
  })()`);
}

/**
 * Open the Render dialog and check it says Cloud Renders / Video (.mp4) and the part's own frame range; with noSubmit stop there
 * and Cancel (a selector test that sends nothing and spends no frames).
 */
async function submitCloudRender(cdp, part, { noSubmit = false } = {}) {
  const clickedRender = await clickByText(cdp, ['render'], { selector: 'button' });
  if (!clickedRender) throw new Error('Could not find Render button in Earth Studio toolbar');
  await cdp.waitFor(`(document.body.innerText || '').includes('Renders in the Cloud')`, { timeoutMs: 10000, label: 'Render dialog' });
  await sleep(800);
  const state = await renderDialogState(cdp);
  // Video (.mp4) "Renders in the Cloud" is the dialog's default; if it is not the chosen one, choose it (the second radio).
  const radios = state.inputs.filter((i) => i.type === 'radio');
  if (radios.length >= 2 && !radios[1].checked) {
    await clickByText(cdp, ['video (.mp4)', 'video'], { selector: 'label, [role="radio"], div, span' });
    await sleep(500);
  }
  if (!/Cloud Renders/i.test(state.text)) throw new Error('The Render dialog does not show the Cloud Renders destination');
  const nums = state.inputs.filter((i) => i.type !== 'radio' && /^\d+$/.test(String(i.value)));
  const last = nums.find((i) => Number(i.value) === part.frames - 1);
  if (part.frames && !last) {
    await clickByText(cdp, ['cancel'], { selector: 'button' });
    throw new Error(`The Render dialog's frame range does not end at frame ${part.frames - 1} (it shows ${nums.map((i) => i.value).join(', ') || 'no numbers'})`);
  }
  if (noSubmit) {
    await clickByText(cdp, ['cancel'], { selector: 'button' });
    await sleep(500);
    return 'checked';
  }
  const submitted = await clickByText(cdp, ['submit'], { selector: 'button' });
  if (!submitted) throw new Error('Could not find Submit button in Earth Studio Render dialog');
  await cdp.waitFor(
    `(() => {
      const t = (document.body.innerText || '').toLowerCase();
      return t.includes('successfully sent') && t.includes('cloud renderer');
    })()`,
    { timeoutMs: 30000, label: `Cloud renderer confirmation toast for ${part.name}` },
  );
  return 'sent';
}

/** Open the Cloud Renders panel (the Render dialog's Destination button) and return the lower-cased text of each of its rows. */
async function listCloudRenders(cdp) {
  const open = await cdp.eval(`[...document.querySelectorAll('button')].some((b) => /clean up/i.test(b.innerText || '') && b.getBoundingClientRect().width > 0)`);
  if (!open) {
    const inDialog = await cdp.eval(`(document.body.innerText || '').includes('Renders in the Cloud')`);
    if (!inDialog) {
      await clickByText(cdp, ['render'], { selector: 'button' });
      await sleep(1000);
    }
    const opened = await clickByText(cdp, ['cloud renders'], { selector: 'button' });
    if (!opened) throw new Error('Could not find the Cloud Renders button in the Render dialog');
    await sleep(1500);
  }
  const rows = await cdp.eval(`[...document.querySelectorAll('.queue-row')].map((el) => (el.innerText || '').replace(/\\s+/g, ' ').toLowerCase())`);
  return Array.isArray(rows) ? rows : [];
}

/**
 * Settle every submit that did not end cleanly (state 'submitting' or 'unconfirmed') from Google's own list before anything is
 * sent again: on the list = Google has it (counted once, state 'submitted'); not on it = nothing was sent (the job is dropped,
 * so it is planned again). Returns what it did.
 */
async function settleUnconfirmed(cdp, outDir, jobsState, quotaFile) {
  const pending = Object.values(jobsState.jobs || {}).some((j) => ['submitting', 'unconfirmed'].includes(j.state));
  if (!pending) return { confirmed: [], dropped: [] };
  const listed = await listCloudRenders(cdp);
  const { confirm, resubmit } = reconcileJobs(jobsState, listed);
  for (const name of confirm) {
    const job = jobsState.jobs[name];
    job.state = 'submitted';
    job.confirmedFromList = new Date().toISOString();
    countJobOnce(quotaFile, jobsState, name, job.frames);
  }
  for (const name of resubmit) delete jobsState.jobs[name];
  saveJobs(outDir, jobsState);
  return { confirmed: confirm, dropped: resubmit };
}

/** Ask the browser to close itself over CDP (its profile keeps the sign-in). */
async function closeBrowser(port) {
  try {
    const v = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
    const ws = new WebSocket(v.webSocketDebuggerUrl);
    await new Promise((res, rej) => {
      ws.addEventListener('open', res, { once: true });
      ws.addEventListener('error', rej, { once: true });
    });
    ws.send(JSON.stringify({ id: 1, method: 'Browser.close' }));
    await sleep(500);
  } catch { /* already gone */ }
}

/** Let the browser itself save downloads into one folder (Browser.setDownloadBehavior, on the browser's own socket, which must stay open). */
async function setDownloadFolder(port, dir) {
  const v = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
  const ws = new WebSocket(v.webSocketDebuggerUrl);
  await new Promise((res, rej) => {
    ws.addEventListener('open', res, { once: true });
    ws.addEventListener('error', rej, { once: true });
  });
  ws.send(JSON.stringify({ id: 1, method: 'Browser.setDownloadBehavior', params: { behavior: 'allow', downloadPath: dir, eventsEnabled: true } }));
  await sleep(500);
  return ws; // the setting lasts only while this socket stays open: the caller closes it after the downloads
}

/** State of the Cloud Renders row whose name is `name`: queued | rendering | delivered | failed | not_found (from its row classes). */
async function renderRowState(cdp, name) {
  return cdp.eval(`(() => {
    const target = ${JSON.stringify(name.toLowerCase())};
    const row = [...document.querySelectorAll('.queue-row')].find((el) => ((el.querySelector('.name-column') || el).innerText || '').trim().toLowerCase() === target);
    if (!row) return 'not_found';
    const cls = row.className || '';
    const txt = (row.innerText || '').toLowerCase();
    if (/\\bdelivered\\b/.test(cls) || txt.includes('delivered')) return 'delivered';
    if (/\\b(failed|error)\\b/.test(cls) || txt.includes('failed') || txt.includes('error')) return 'failed';
    if (/\\bqueued\\b/.test(cls) || txt.includes('queued')) return 'queued';
    return 'rendering';
  })()`);
}

async function pollAndDownload(cdp, outDir, jobsState, downloadDir, port = DEFAULT_PORT) {
  fs.mkdirSync(downloadDir, { recursive: true });
  const dlSocket = await setDownloadFolder(port, downloadDir);
  try {
    return await pollAndDownloadOpen(cdp, outDir, jobsState, downloadDir);
  } finally {
    try { dlSocket.close(); } catch { /* closed */ }
  }
}

async function pollAndDownloadOpen(cdp, outDir, jobsState, downloadDir) {
  await listCloudRenders(cdp); // opens the panel when it is not open
  const tracked = Object.keys(jobsState.jobs || {}).filter((k) => jobsState.jobs[k]?.state === 'submitted');
  const report = { checked: tracked.length, downloaded: [], stillRendering: [], failed: [] };
  for (const name of tracked) {
    const existing = fs.readdirSync(downloadDir).find((f) => f.startsWith(name) && f.endsWith('.mp4'));
    if (existing && fs.statSync(path.join(downloadDir, existing)).size > 0) {
      jobsState.jobs[name].state = 'downloaded';
      jobsState.jobs[name].file = path.join(downloadDir, existing);
      jobsState.jobs[name].downloadedAt = new Date().toISOString();
      report.downloaded.push(name);
      continue;
    }
    const status = await renderRowState(cdp, name);
    if (status === 'delivered') {
      // select the row, then press its download icon (real clicks; only the selected row shows the full action)
      const spot = await cdp.eval(`(() => {
        const target = ${JSON.stringify(name.toLowerCase())};
        const row = [...document.querySelectorAll('.queue-row')].find((el) => ((el.querySelector('.name-column') || el).innerText || '').trim().toLowerCase() === target);
        const icon = row && row.querySelector('.icon-download');
        const r = icon && icon.getBoundingClientRect();
        return r && r.width ? { x: r.x + r.width / 2, y: r.y + r.height / 2 } : null;
      })()`);
      if (!spot) {
        report.stillRendering.push(name);
        continue;
      }
      // The first click on an unselected row only selects it: select the row, then press the icon, and press again if no download starts.
      const rowSpot = await cdp.eval(`(() => {
        const target = ${JSON.stringify(name.toLowerCase())};
        const row = [...document.querySelectorAll('.queue-row')].find((el) => ((el.querySelector('.name-column') || el).innerText || '').trim().toLowerCase() === target);
        const n = row && row.querySelector('.name-column');
        const r = n && n.getBoundingClientRect();
        return r && r.width ? { x: r.x + r.width / 2, y: r.y + r.height / 2 } : null;
      })()`);
      if (rowSpot) {
        await mouseClick(cdp, rowSpot.x, rowSpot.y);
        await sleep(800);
      }
      let landed = null;
      for (let attempt = 0; attempt < 3 && !landed; attempt += 1) {
        await mouseClick(cdp, spot.x, spot.y);
        // up to 60 s for the first bytes (a .crdownload or the .mp4), then up to 5 min for the file to finish writing
        const t0 = Date.now();
        let started = false;
        while (Date.now() - t0 < (started ? 300000 : 60000)) {
          const files = fs.readdirSync(downloadDir);
          const cr = files.some((f) => f.endsWith('.crdownload'));
          const mp4 = files.find((f) => f.toLowerCase().includes(name.toLowerCase()) && f.endsWith('.mp4'));
          if (cr || mp4) started = true;
          if (!cr && mp4 && fs.statSync(path.join(downloadDir, mp4)).size > 0) {
            landed = path.join(downloadDir, mp4);
            break;
          }
          await sleep(1000);
        }
        if (!started) await sleep(500);
        else break;
      }
      if (landed) {
        jobsState.jobs[name].state = 'downloaded';
        jobsState.jobs[name].file = landed;
        jobsState.jobs[name].downloadedAt = new Date().toISOString();
        report.downloaded.push(name);
      } else {
        report.stillRendering.push(name);
      }
    } else if (status === 'failed') {
      jobsState.jobs[name].state = 'failed';
      report.failed.push(name);
    } else {
      report.stillRendering.push(name);
    }
  }
  saveJobs(outDir, jobsState);
  return report;
}

// --- Entrypoint -----------------------------------------------------------------------------------

export async function runCli(argv = process.argv.slice(2)) {
  const opts = parseArgs(argv);
  const quota = readQuota(opts.quotaFile);
  if (opts.mode === 'check') {
    const { targets } = await ensureBrowser(opts);
    const cdp = await connectStudioPage(opts.port, targets);
    try {
      const info = await assertSignedIn(cdp);
      console.log(JSON.stringify({ ok: true, signedIn: true, page: info, quota: { day: quota.day, used: quota.used, remaining: quota.remaining, limit: quota.limit } }, null, 2));
    } finally {
      cdp.close();
    }
    return;
  }

  const resolved = resolveTargets(opts.target);
  const jobsState = loadJobs(resolved.outDir);
  const downloadDir = opts.downloadDir || path.join(resolved.outDir, 'renders');

  if (opts.dryRun) {
    const plan = planSubmissions(resolved.parts, jobsState, quota.remaining, { ignoreQuota: opts.ignoreQuota });
    console.log(JSON.stringify({ dryRun: true, outDir: resolved.outDir, quota: { day: quota.day, used: quota.used, remaining: quota.remaining }, plan }, null, 2));
    return;
  }

  const { targets } = await ensureBrowser(opts);
  const cdp = await connectStudioPage(opts.port, targets);
  let keepOpen = false; // while the page waits for his sign-in the window stays
  try {
    await assertSignedIn(cdp);
    if (opts.mode === 'submit' || opts.mode === 'run') {
      const settled = await settleUnconfirmed(cdp, resolved.outDir, jobsState, opts.quotaFile);
      if (settled.confirmed.length || settled.dropped.length) {
        console.log(`[earthstudio-cdp] earlier submit(s) checked against Cloud Renders: on the list ${settled.confirmed.join(', ') || '-'}; not on it ${settled.dropped.join(', ') || '-'}`);
      }
      const plan = planSubmissions(resolved.parts, jobsState, readQuota(opts.quotaFile).remaining,
        { ignoreQuota: opts.ignoreQuota, retryFailed: opts.retryFailed });
      for (const p of plan.submit) {
        console.log(`[earthstudio-cdp] importing ${p.file} (${p.frames} frames)`);
        await importEsp(cdp, p); // nothing is sent to Google yet: a failure here leaves no job behind
        if (opts.noSubmit) {
          // selector test: open and check the Render dialog, Cancel; no job, no count, nothing sent
          const checked = await submitCloudRender(cdp, p, { noSubmit: true });
          console.log(`[earthstudio-cdp] --no-submit: ${p.name} imported, Render dialog ${checked}, nothing sent`);
          continue;
        }
        // The job is written BEFORE Submit is clicked: if this process dies, or the confirmation never comes, the next run
        // finds 'submitting'/'unconfirmed' and asks Cloud Renders before it counts or sends anything again.
        jobsState.jobs[p.name] = { file: p.file, frames: p.frames, state: 'submitting', submittingAt: new Date().toISOString() };
        saveJobs(resolved.outDir, jobsState);
        console.log(`[earthstudio-cdp] submitting Cloud Render: ${p.name}`);
        try {
          await submitCloudRender(cdp, p);
        } catch (e) {
          jobsState.jobs[p.name].state = 'unconfirmed';
          jobsState.jobs[p.name].error = String(e.message || e).slice(0, 200);
          saveJobs(resolved.outDir, jobsState);
          throw e;
        }
        jobsState.jobs[p.name].state = 'submitted';
        jobsState.jobs[p.name].submittedAt = new Date().toISOString();
        countJobOnce(opts.quotaFile, jobsState, p.name, p.frames);
        saveJobs(resolved.outDir, jobsState);
      }
      if (plan.deferred.length) {
        console.log(`[earthstudio-cdp] deferred ${plan.deferred.length} part(s) for tomorrow's 18,000-frame quota`);
      }
      if (opts.mode === 'submit') {
        console.log(JSON.stringify({ ok: true, submitted: opts.noSubmit ? [] : plan.submit.map((p) => p.name), checkedOnly: opts.noSubmit ? plan.submit.map((p) => p.name) : undefined, deferred: plan.deferred.map((p) => p.name) }, null, 2));
        return;
      }
    }

    if (opts.mode === 'poll') {
      const rep = await pollAndDownload(cdp, resolved.outDir, jobsState, downloadDir, opts.port);
      console.log(JSON.stringify({ ok: true, ...rep }, null, 2));
      return;
    }

    if (opts.mode === 'run') {
      const deadline = Date.now() + opts.maxWaitMin * 60_000;
      let rep;
      for (;;) {
        rep = await pollAndDownload(cdp, resolved.outDir, jobsState, downloadDir, opts.port);
        if (rep.stillRendering.length === 0 || Date.now() >= deadline) break;
        console.log(`[earthstudio-cdp] waiting ${opts.pollS}s for ${rep.stillRendering.length} render(s): ${rep.stillRendering.join(', ')}`);
        await sleep(opts.pollS * 1000);
      }
      const allDone = resolved.parts.every((p) => jobsState.jobs[p.name]?.state === 'downloaded');
      if (allDone && opts.slug) {
        const py = path.join(ROOT, '.venv', 'Scripts', 'python.exe');
        const r = spawnSync(py, ['-m', 'engine.esp_ingest', resolved.outDir, opts.slug], { cwd: ROOT, stdio: 'inherit' });
        if (r.status !== 0) throw new Error(`esp_ingest exited ${r.status}`);
      }
      console.log(JSON.stringify({ ok: allDone, ...rep, allDownloaded: allDone }, null, 2));
      return;
    }

    throw new Error(`Unknown mode: ${opts.mode}`);
  } catch (err) {
    if (err?.exitCode === 10) keepOpen = true;
    throw err;
  } finally {
    cdp.close();
    if (opts.close && !keepOpen) await closeBrowser(opts.port);
  }
}

const isMain = process.argv[1] && pathToFileURL(path.resolve(process.argv[1])).href === import.meta.url;
if (isMain) {
  runCli().catch((err) => {
    console.error(`[earthstudio-cdp] ${err?.message || err}`);
    process.exit(err?.exitCode || 1);
  });
}
