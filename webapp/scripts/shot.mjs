// Screenshot of a URL in headless Edge after a wait: node scripts/shot.mjs <url> <out.jpg> [waitMs]
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs'; import os from 'node:os'; import path from 'node:path';
const [URL_, OUT, WAIT = '6000'] = process.argv.slice(2); const PORT = 9354; const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'vs-')); // removed at the end
const edge = spawn('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', ['--headless=new', `--user-data-dir=${PROFILE}`,
  '--window-size=1280,720', `--remote-debugging-port=${PORT}`, 'about:blank'], { stdio: 'ignore' });
let ws, n = 1; const pending = new Map();
const send = (m, p = {}) => new Promise((r) => { const i = n++; pending.set(i, r); ws.send(JSON.stringify({ id: i, method: m, params: p })); });
try {
  for (let i = 0; i < 60 && !ws; i += 1) { try { const pg = (await (await fetch(`http://127.0.0.1:${PORT}/json`)).json()).find((t) => t.type === 'page'); if (pg) { ws = new WebSocket(pg.webSocketDebuggerUrl); await new Promise((r) => ws.addEventListener('open', r)); } } catch {} if (!ws) await sleep(500); }
  const logs = [];
  ws.addEventListener('message', (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); return; }
    if (m.method === 'Runtime.exceptionThrown') logs.push(m.params.exceptionDetails?.exception?.description?.slice(0, 300));
    if (m.method === 'Runtime.consoleAPICalled') logs.push(m.params.type + ': ' + m.params.args.map((a) => a.value ?? a.description).join(' ').slice(0, 300));
    if (m.method === 'Network.loadingFailed') logs.push('netfail: ' + m.params.errorText); });
  await send('Runtime.enable'); await send('Network.enable');
  await send('Page.navigate', { url: URL_ });
  await sleep(+WAIT);
  const m = await send('Page.captureScreenshot', { format: 'jpeg', quality: 85 });
  fs.writeFileSync(OUT, Buffer.from(m.result.data, 'base64'));
  const t = await send('Runtime.evaluate', { expression: "document.querySelector('.screen:not([hidden]) .card')?.innerText", returnByValue: true });
  console.log(JSON.stringify(t.result?.result?.value), JSON.stringify(logs, null, 1));
} finally { try { ws?.close(); } catch {} spawnSync('taskkill', ['/PID', String(edge.pid), '/T', '/F'], { stdio: 'ignore' });
  await new Promise((r) => setTimeout(r, 1000)); fs.rmSync(PROFILE, { recursive: true, force: true, maxRetries: 40, retryDelay: 750 }); }
