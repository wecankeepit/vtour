// The headless browser of the capture drivers (sv_capture, sv_probe, mesh_capture), on each system.
// Windows: Edge with Direct3D 11. Linux: Chrome (or Chromium, Edge) with Vulkan for the film. macOS: the same browsers with Metal.
// JE_CHROME names another browser's program file; JE_ANGLE=swiftshader draws without a graphics card (slow).
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const PLACES = {
  win32: ['C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe', 'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'],
  darwin: ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
    '/Applications/Chromium.app/Contents/MacOS/Chromium'],
  linux: ['/usr/bin/google-chrome', '/usr/bin/google-chrome-stable', '/usr/bin/chromium', '/usr/bin/chromium-browser', '/usr/bin/microsoft-edge',
    '/snap/bin/chromium'],
};

/** The browser's program file: JE_CHROME, else the first that is installed, else the usual place (its error names it). */
export function browserPath(platform = process.platform, env = process.env, exists = fs.existsSync) {
  const places = PLACES[platform] || PLACES.linux;
  return env.JE_CHROME || places.find((p) => exists(p)) || places[0];
}

/** Chrome's flags for drawing. The film (heavy) asks Linux for Vulkan; a panorama page leaves the choice to Chrome there. */
export function drawFlags({ heavy = false } = {}, platform = process.platform, env = process.env) {
  if (env.JE_ANGLE === 'swiftshader') return ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', ...(heavy ? ['--disable-gpu'] : [])];
  if (platform === 'win32') return ['--use-angle=d3d11'];
  if (platform === 'darwin') return ['--use-angle=metal', ...(heavy ? ['--enable-gpu'] : [])];
  return heavy ? ['--enable-features=Vulkan', '--use-angle=vulkan', '--enable-gpu'] : [];
}

/** Chrome refuses its sandbox to root on Linux (a rented machine, a container); everybody else keeps it. */
export function sandboxFlags(platform = process.platform, uid = process.getuid?.()) {
  return platform === 'linux' && uid === 0 ? ['--no-sandbox'] : [];
}

/** Start the browser. Off Windows it leads its own process group, so that its helpers end with it, and it never outlives this
 *  program (its end, Ctrl+C, a stop from outside). */
export function startBrowser(args, platform = process.platform) {
  const posix = platform !== 'win32';
  const child = spawn(browserPath(platform), ['--headless=new', ...sandboxFlags(platform), ...args], { stdio: 'ignore', detached: posix });
  child.on('error', (e) => { console.error(`the browser did not start: ${e.message} (JE_CHROME names another)`); process.exit(1); });
  if (posix) {
    process.once('exit', () => { try { process.kill(-child.pid, 'SIGKILL'); } catch { /* already gone */ } });
    for (const s of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.once(s, () => process.exit(1));
  }
  return child;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** End the browser and every process it started; `profile` (its own folder) finds Edge's leftovers on Windows. */
export async function stopBrowser(child, profile = null, platform = process.platform) {
  if (!child?.pid) return;
  if (platform === 'win32') {
    spawnSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], { stdio: 'ignore' });
    if (profile) spawnSync('powershell', ['-NoProfile', '-Command', `Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" | Where-Object { $_.CommandLine -like '*${path.basename(profile)}*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }`], { stdio: 'ignore' });
    return;
  }
  const group = (signal) => { try { process.kill(-child.pid, signal); return true; } catch { return false; } };
  group('SIGTERM');
  for (let i = 0; i < 50 && group(0); i += 1) await sleep(100);
  group('SIGKILL');
}
