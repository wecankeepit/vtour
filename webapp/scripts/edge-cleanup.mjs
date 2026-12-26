// Stop headless Edge browsers that worker1's check scripts started and left behind, and nothing else.
// Only pids recorded in data/vtour-check/edge-pids.jsonl (headless-guard.mjs trackEdge) are touched, and
// only when that pid is still an msedge.exe whose command line carries the recorded profile and which
// started within a minute of the record (a reused pid is left alone). Each one is logged (pid, parent,
// start time, command line) before it is stopped; its tree goes with it. Never matches by pattern
// (2026-11-17: a match on "remote-debugging-port=93" stopped another session's Edges).
//
//   node scripts/edge-cleanup.mjs            stop what is left, logging each
//   node scripts/edge-cleanup.mjs --dry-run  only list
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const SHARED = process.env.JE_SHARED_ROOT || path.resolve(import.meta.dirname, '..', '..');
const FILE = path.join(SHARED, 'data', 'vtour-check', 'edge-pids.jsonl');
const DRY = process.argv.includes('--dry-run');

const recs = fs.existsSync(FILE) ? fs.readFileSync(FILE, 'utf8').split(/\r?\n/).filter(Boolean).map((l) => { try { return JSON.parse(l); } catch { return null; } }).filter(Boolean) : [];
if (!recs.length) {
  console.log('nothing recorded');
  process.exit(0);
}
const ids = [...new Set(recs.map((r) => r.pid))].join(',');
const ps = spawnSync('powershell', ['-NoProfile', '-Command',
  `Get-CimInstance Win32_Process | Where-Object { @(${ids}) -contains $_.ProcessId } | ForEach-Object { [pscustomobject]@{ pid = $_.ProcessId; ppid = $_.ParentProcessId; name = $_.Name; created = $_.CreationDate.ToUniversalTime().ToString('o'); cmd = $_.CommandLine } } | ConvertTo-Json -Compress`],
{ encoding: 'utf8' });
let live = [];
try { live = JSON.parse(ps.stdout || '[]'); } catch { live = []; }
if (!Array.isArray(live)) live = [live];
const byPid = new Map(live.map((p) => [p.pid, p]));
const keep = [];
for (const r of recs) {
  const p = byPid.get(r.pid);
  if (!p) continue; // gone: the record is dropped
  const ok = /msedge\.exe/i.test(p.name) && r.profile && (p.cmd || '').includes(r.profile)
    && Math.abs(Date.parse(p.created) - Date.parse(r.started)) < 60000;
  const line = { pid: p.pid, ppid: p.ppid, created: p.created, port: r.port, purpose: r.purpose, script: r.script, cmd: (p.cmd || '').slice(0, 300) };
  if (!ok) {
    console.log(JSON.stringify({ left: 'not the recorded browser (pid reused?)', ...line }));
    continue;
  }
  console.log(JSON.stringify({ [DRY ? 'would stop' : 'stopping']: true, ...line }));
  if (DRY) keep.push(r);
  else spawnSync('taskkill', ['/PID', String(p.pid), '/T', '/F'], { stdio: 'ignore' });
}
fs.writeFileSync(FILE, keep.map((r) => JSON.stringify(r)).join('\n') + (keep.length ? '\n' : ''));
