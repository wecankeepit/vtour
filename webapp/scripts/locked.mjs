// Run a command under the shared PC's CPU lock (scripts/headless-guard.mjs), at below-normal priority:
//   node scripts/locked.mjs [--min-free <GB>] [--limit <s>] -- <command> [args...]
// e.g. node scripts/locked.mjs --min-free 1 -- npm run build
import { spawn } from 'node:child_process';
import { guard, killTree } from './headless-guard.mjs';

const argv = process.argv.slice(2);
const sep = argv.indexOf('--');
const opts = sep >= 0 ? argv.slice(0, sep) : [];
const cmd = sep >= 0 ? argv.slice(sep + 1) : argv;
const opt = (k, d) => { const i = opts.indexOf(`--${k}`); return i >= 0 ? +opts[i + 1] : d; };
const lock = await guard({ purpose: `v-tour: ${cmd.join(' ').slice(0, 80)}`, minFreeGb: opt('min-free', 2), limitS: opt('limit', 600) });
const child = spawn(cmd[0], cmd.slice(1), { stdio: 'inherit', shell: true });
lock.onTimeout(() => killTree(child.pid));
child.on('exit', (code) => {
  lock.release();
  process.exit(code ?? 1);
});
