// Ride for 20 s forward then 10 s backward in headless Edge and report fps and per-section frame cost.
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs'; import os from 'node:os'; import path from 'node:path';
const PORT = 9352; const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const PROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-')); // removed at the end
const edge = spawn('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', ['--headless=new', `--user-data-dir=${PROFILE}`,
  '--window-size=1600,760', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--autoplay-policy=no-user-gesture-required', `--remote-debugging-port=${PORT}`, 'about:blank'], { stdio: 'ignore' });
let ws, n = 1; const pending = new Map();
const send = (m, p = {}) => new Promise((r) => { const i = n++; pending.set(i, r); ws.send(JSON.stringify({ id: i, method: m, params: p })); });
const ev = async (e) => (await send('Runtime.evaluate', { expression: e, returnByValue: true, awaitPromise: true })).result?.result?.value;
const tap = async (k, code, vk) => { await send('Input.dispatchKeyEvent', { type: 'keyDown', key: k, code, windowsVirtualKeyCode: vk, text: k.length === 1 ? k : undefined }); await send('Input.dispatchKeyEvent', { type: 'keyUp', key: k, code, windowsVirtualKeyCode: vk }); };
try {
  for (let i = 0; i < 60 && !ws; i += 1) { try { const pg = (await (await fetch(`http://127.0.0.1:${PORT}/json`)).json()).find((t) => t.type === 'page'); if (pg) { ws = new WebSocket(pg.webSocketDebuggerUrl); await new Promise((r) => ws.addEventListener('open', r)); } } catch {} if (!ws) await sleep(500); }
  ws.addEventListener('message', (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } });
  await send('Page.navigate', { url: `http://127.0.0.1:4177/${process.argv[2] || ''}` });
  for (let i = 0; i < 120 && !(await ev('!!window.__vtour')); i += 1) await sleep(500);
  await sleep(2000);
  await tap('Enter', 'Enter', 13); await sleep(500);
  await tap('m', 'KeyM', 77); await tap('ArrowUp', 'ArrowUp', 38); await tap('ArrowUp', 'ArrowUp', 38);
  const reset = "(() => { for (const k in window.__vtour.profile) delete window.__vtour.profile[k]; return 1; })()";
  const snap = "(() => { const V = window.__vtour; return { s: +V.tour.s.toFixed(1), v: +V.tour.v.toFixed(2), fps: +V.fps.value.toFixed(1), dwell: V.tour.dwell && V.tour.dwell.stop, prof: Object.fromEntries(Object.entries(V.profile).map(([k, e]) => [k, { avg: +(e.ms / e.n).toFixed(1), max: +e.max.toFixed(0), n: e.n }])) }; })()";
  await ev(reset);
  for (let j = 0; j < 4; j += 1) { await sleep(5000); console.log('fwd', JSON.stringify(await ev(snap))); }
  await tap(' ', 'Space', 32); await sleep(3000); await ev(reset);
  await tap('ArrowDown', 'ArrowDown', 40);
  for (let j = 0; j < 2; j += 1) { await sleep(5000); console.log('back', JSON.stringify(await ev(snap))); }
} finally { try { ws?.close(); } catch {} spawnSync('taskkill', ['/PID', String(edge.pid), '/T', '/F'], { stdio: 'ignore' });
  await new Promise((r) => setTimeout(r, 1000)); fs.rmSync(PROFILE, { recursive: true, force: true, maxRetries: 40, retryDelay: 750 }); }
