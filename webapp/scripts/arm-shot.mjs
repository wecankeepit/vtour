// One screenshot mid-walk (arm and sway), street view only, for checking the arm's look.
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs'; import os from 'node:os'; import path from 'node:path';
const OUT = process.argv[2]; const PORT = 9353; const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'va-')); // removed at the end
const edge = spawn('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', ['--headless=new', `--user-data-dir=${PROFILE}`,
  '--window-size=1400,820', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--autoplay-policy=no-user-gesture-required', `--remote-debugging-port=${PORT}`, 'about:blank'], { stdio: 'ignore' });
let ws, n = 1; const pending = new Map();
const send = (m, p = {}) => new Promise((r) => { const i = n++; pending.set(i, r); ws.send(JSON.stringify({ id: i, method: m, params: p })); });
const ev = async (e) => (await send('Runtime.evaluate', { expression: e, returnByValue: true, awaitPromise: true })).result?.result?.value;
try {
  for (let i = 0; i < 60 && !ws; i += 1) { try { const pg = (await (await fetch(`http://127.0.0.1:${PORT}/json`)).json()).find((t) => t.type === 'page'); if (pg) { ws = new WebSocket(pg.webSocketDebuggerUrl); await new Promise((r) => ws.addEventListener('open', r)); } } catch {} if (!ws) await sleep(500); }
  ws.addEventListener('message', (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } });
  await send('Page.navigate', { url: 'http://127.0.0.1:4177/' });
  for (let i = 0; i < 120 && !(await ev('!!window.__vtour')); i += 1) await sleep(500);
  await ev("(() => { window.__vtour.settings.layout = 'off'; window.dispatchEvent(new Event('resize')); return 1; })()");
  await sleep(1500);
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'ArrowUp', code: 'ArrowUp', windowsVirtualKeyCode: 38 });
  for (const [ms, name] of [[2400, 'a'], [140, 'b'], [140, 'c'], [140, 'd']]) {
    await sleep(ms);
    const m = await send('Page.captureScreenshot', { format: 'jpeg', quality: 88 });
    fs.writeFileSync(`${OUT}-${name}.jpg`, Buffer.from(m.result.data, 'base64'));
  }
} finally { try { ws?.close(); } catch {} spawnSync('taskkill', ['/PID', String(edge.pid), '/T', '/F'], { stdio: 'ignore' });
  await new Promise((r) => setTimeout(r, 1000)); fs.rmSync(PROFILE, { recursive: true, force: true, maxRetries: 40, retryDelay: 750 }); }
