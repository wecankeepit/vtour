// Probe official Google Street View panos along a list of points with the Maps JS
// StreetViewService (not billed: no StreetViewPanorama is created). Headless Edge on CDP port
// 9342 opens player/capture.html on 4174 (browser key) and calls window.__cap.probe.
//
//   node player/scripts/sv_probe.mjs <points.json> <out.json> [radius]
// points.json: [[lat, lng], ...], or ["panoId", ...] for those panos' links (linkInfo).
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const [IN, OUT, RADIUS = '15'] = process.argv.slice(2);
const PORT = 9342;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'je-svprobe-'));
const edge = spawn('C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe', ['--headless=new', `--user-data-dir=${profile}`,
  `--remote-debugging-port=${PORT}`, '--disable-extensions', '--no-first-run', 'about:blank'], { stdio: 'ignore' });
let ws, n = 1;
const pending = new Map();
const send = (method, params = {}) => new Promise((r) => { const i = n++; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
const ev = async (expression) => {
  const m = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (m.result?.exceptionDetails) throw new Error(m.result.exceptionDetails.exception?.description || 'evaluate failed');
  return m.result?.result?.value;
};
try {
  for (let i = 0; i < 60 && !ws; i += 1) {
    try {
      const page = (await (await fetch(`http://127.0.0.1:${PORT}/json`)).json()).find((t) => t.type === 'page');
      if (page) { ws = new WebSocket(page.webSocketDebuggerUrl); await new Promise((r) => ws.addEventListener('open', r)); }
    } catch { /* starting */ }
    if (!ws) await sleep(500);
  }
  ws.addEventListener('message', (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } });
  await send('Page.enable');
  await send('Page.navigate', { url: 'http://localhost:4174/capture.html' });
  for (let i = 0; i < 60 && !(await ev('!!window.__cap').catch(() => false)); i += 1) await sleep(500);
  const pts = JSON.parse(fs.readFileSync(IN, 'utf8'));
  if (typeof pts[0] === 'string') {
    // A list of pano ids: their links (the road's own arrows) and centre headings.
    const r = await ev(`window.__cap.linkInfo(${JSON.stringify(pts)})`);
    fs.writeFileSync(OUT, JSON.stringify(r, null, 1));
    console.log(JSON.stringify({ ids: pts.length, ok: r.out.filter((x) => x.links).length, withLinks: r.out.filter((x) => x.links?.length).length }));
    process.exit(0);
  }
  const r = await ev(`window.__cap.probe(${JSON.stringify(pts)}, ${Number(RADIUS)})`);
  fs.writeFileSync(OUT, JSON.stringify(r, null, 1));
  const ids = new Set(r.out.filter((x) => x.panoId).map((x) => x.panoId));
  console.log(JSON.stringify({ points: pts.length, found: r.out.filter((x) => x.panoId).length, distinct: ids.size,
    googleSourceFilter: r.googleSourceFilter }));
} finally {
  try { ws?.close(); } catch { /* closed */ }
  spawnSync('taskkill', ['/PID', String(edge.pid), '/T', '/F'], { stdio: 'ignore' });
}
