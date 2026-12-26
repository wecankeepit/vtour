// The rules every headless check here follows on the shared PC (the manager's, 2026-11-12):
//   - one heavy CPU job at a time across the workers: data/locks/cpu.lock in the main checkout, the
//     engine/locks.py protocol (JSON owner, pid, purpose, started; created O_EXCL; stale when its pid
//     is gone); with the real GPU also data/locks/gpu.lock;
//   - skip when available RAM is under 2 GB;
//   - below-normal priority (Edge, started from here, inherits it);
//   - a hard wall-clock limit that kills the browser tree and cleans its profile.
// guard() takes the locks (waiting up to waitS for them) and returns { release, onTimeout }.
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const SHARED = process.env.JE_SHARED_ROOT || path.resolve(import.meta.dirname, '..', '..');
const LOCKS = path.join(SHARED, 'data', 'locks');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const alive = (pid) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return e.code === 'EPERM';
  }
};

function take(file, purpose) {
  fs.mkdirSync(LOCKS, { recursive: true });
  const p = path.join(LOCKS, file);
  try {
    const h = JSON.parse(fs.readFileSync(p, 'utf8'));
    if (h && alive(+h.pid)) return h; // held
    fs.rmSync(p, { force: true }); // stale
    console.error(`[guard] took over stale ${file} from ${h.owner} (pid ${h.pid})`);
  } catch { /* none */ }
  try {
    const fd = fs.openSync(p, 'wx');
    fs.writeSync(fd, JSON.stringify({ owner: 'worker1 (v-tour)', pid: process.pid, purpose, started: new Date().toISOString() }));
    fs.closeSync(fd);
    return null;
  } catch {
    return { owner: '?', pid: '?', purpose: 'raced' };
  }
}

/** Available RAM in GB (Windows: the OS's free physical memory). */
export function freeGb() {
  return os.freemem() / 2 ** 30;
}

export async function guard({ purpose, gpu = false, minFreeGb = 2, waitS = 600, limitS = 600 }) {
  if (freeGb() < minFreeGb) {
    console.log(JSON.stringify({ skipped: `only ${freeGb().toFixed(2)} GB free (need ${minFreeGb})` }));
    process.exit(3);
  }
  const files = ['cpu.lock', ...(gpu ? ['gpu.lock'] : [])];
  const held = [];
  const t0 = Date.now();
  for (const f of files) {
    for (;;) {
      const h = take(f, purpose);
      if (!h) {
        held.push(f);
        break;
      }
      if ((Date.now() - t0) / 1000 > waitS) {
        for (const g of held) fs.rmSync(path.join(LOCKS, g), { force: true });
        console.log(JSON.stringify({ skipped: `${f} held by ${h.owner} (pid ${h.pid}, ${h.purpose})` }));
        process.exit(4);
      }
      await sleep(5000);
    }
  }
  try {
    os.setPriority(process.pid, os.constants.priority.PRIORITY_BELOW_NORMAL);
  } catch { /* not allowed */ }
  let released = false;
  const release = () => {
    if (released) return;
    released = true;
    for (const f of held) {
      try {
        const h = JSON.parse(fs.readFileSync(path.join(LOCKS, f), 'utf8'));
        if (+h.pid === process.pid) fs.rmSync(path.join(LOCKS, f), { force: true });
      } catch { /* gone */ }
    }
  };
  process.on('exit', release);
  let killer = null;
  const onTimeout = (kill) => {
    killer = setTimeout(() => {
      console.log(JSON.stringify({ error: `hard limit ${limitS} s reached` }));
      try { kill(); } catch { /* gone */ }
      release();
      process.exit(5);
    }, limitS * 1000);
    killer.unref();
  };
  return { release, onTimeout };
}

/** Kill a process tree (Windows). */
export function killTree(pid) {
  spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { stdio: 'ignore' });
}

/**
 * Record a headless Edge this script started (data/vtour-check/edge-pids.jsonl): pid, port, profile,
 * purpose, start time. scripts/edge-cleanup.mjs stops only browsers recorded here, never by pattern
 * (2026-11-17: a pattern match on the debugging port stopped another session's Edges).
 */
export function trackEdge(edge, { port, profile, purpose }) {
  try {
    const dir = path.join(SHARED, 'data', 'vtour-check');
    fs.mkdirSync(dir, { recursive: true });
    fs.appendFileSync(path.join(dir, 'edge-pids.jsonl'), `${JSON.stringify({ pid: edge.pid, port, profile, purpose, owner: 'worker1 (v-tour)', script: path.basename(process.argv[1] || ''), started: new Date().toISOString() })}\n`);
  } catch { /* the record is a convenience */ }
}
