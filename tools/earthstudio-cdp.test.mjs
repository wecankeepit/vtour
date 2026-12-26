import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';

import {
  DAILY_QUOTA_FRAMES,
  DEFAULT_PROFILE_DIR,
  DEFAULT_QUOTA_FILE,
  countJobOnce,
  parseArgs,
  reconcileJobs,
  planSubmissions,
  readQuota,
  recordQuota,
  resolveTargets,
} from './earthstudio-cdp.mjs';

test('parseArgs handles modes, flags, and defaults', () => {
  const o = parseArgs(['run', 'data/journeys/demo/earth-studio', '--slug', 'demo', '--port', '9229', '--launch', '--poll-s', '15', '--dry-run']);
  assert.equal(o.mode, 'run');
  assert.equal(o.slug, 'demo');
  assert.equal(o.port, 9229);
  assert.equal(o.launch, true);
  assert.equal(o.pollS, 15);
  assert.equal(o.dryRun, true);
  assert.ok(o.target.endsWith(path.join('demo', 'earth-studio')));
});

test('daily 18,000-frame quota ledger tracks per-UTC-day usage and defers overflow cleanly', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'es-cdp-'));
  try {
    const qf = path.join(tmp, 'quota.json');
    const day1 = new Date('2026-11-26T10:00:00Z');
    const day2 = new Date('2026-11-27T01:00:00Z');
    assert.equal(readQuota(qf, day1).remaining, DAILY_QUOTA_FRAMES);

    recordQuota(qf, { name: 'tour-part01', frames: 12000 }, day1);
    const q1 = readQuota(qf, day1);
    assert.equal(q1.used, 12000);
    assert.equal(q1.remaining, 6000);

    // Next UTC day resets automatically.
    assert.equal(readQuota(qf, day2).remaining, DAILY_QUOTA_FRAMES);

    const parts = [
      { name: 'tour-part01', file: 'tour-part01.esp', frames: 12000 },
      { name: 'tour-part02', file: 'tour-part02.esp', frames: 5000 },
      { name: 'tour-part03', file: 'tour-part03.esp', frames: 4000 },
    ];
    const jobs = { jobs: { 'tour-part01': { state: 'submitted' } } };
    const plan = planSubmissions(parts, jobs, q1.remaining);
    assert.deepEqual(plan.submit.map((p) => p.name), ['tour-part02']);
    assert.deepEqual(plan.deferred.map((p) => p.name), ['tour-part03']);
    assert.equal(plan.remainingAfter, 1000);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('resolveTargets reads esp-manifest.json or standalone .esp', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'es-cdp-t-'));
  try {
    const esp = { settings: { name: 'clip1', duration: 450, dimensions: { width: 1920, height: 1080 } } };
    fs.writeFileSync(path.join(tmp, 'clip1.esp'), JSON.stringify(esp));
    const single = resolveTargets(path.join(tmp, 'clip1.esp'));
    assert.equal(single.parts.length, 1);
    assert.equal(single.parts[0].frames, 451);
    assert.equal(single.parts[0].name, 'clip1');

    fs.writeFileSync(path.join(tmp, 'esp-manifest.json'), JSON.stringify({
      width: 1920, height: 1080,
      parts: [{ file: 'clip1.esp', frames: 451, durationFrames: 450 }],
    }));
    const fromDir = resolveTargets(tmp);
    assert.equal(fromDir.parts.length, 1);
    assert.equal(fromDir.parts[0].name, 'clip1');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('a submit that did not end cleanly is settled from the Cloud Renders list, and counted once', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'es-cdp-r-'));
  try {
    const qf = path.join(tmp, 'quota.json');
    const now = new Date('2026-12-03T10:00:00Z');
    const jobs = {
      jobs: {
        'tour-part01': { state: 'unconfirmed', frames: 18000 },
        'tour-part02': { state: 'submitting', frames: 9000 },
        'tour-part03': { state: 'downloaded', frames: 5000, quotaCounted: true },
      },
    };
    const listed = ['tour-part01 18000 frames rendering', 'older-tour-part01 ready'];
    const { confirm, resubmit } = reconcileJobs(jobs, listed);
    assert.deepEqual(confirm, ['tour-part01']);
    assert.deepEqual(resubmit, ['tour-part02']);
    // on the list: counted, and only once however often it is settled again
    assert.equal(countJobOnce(qf, jobs, 'tour-part01', 18000, now), true);
    assert.equal(countJobOnce(qf, jobs, 'tour-part01', 18000, now), false);
    assert.equal(readQuota(qf, now).used, 18000);
    // a part Cloud Render failed is not planned again unless asked: it would spend the day's frames a second time
    const parts = [{ name: 'tour-part04', frames: 100 }, { name: 'tour-part05', frames: 100 }];
    const failed = { jobs: { 'tour-part04': { state: 'failed' } } };
    assert.deepEqual(planSubmissions(parts, failed, 1000).submit.map((p) => p.name), ['tour-part05']);
    assert.deepEqual(planSubmissions(parts, failed, 1000, { retryFailed: true }).submit.map((p) => p.name), ['tour-part04', 'tour-part05']);
    // a job waiting to be settled is not submitted again meanwhile
    assert.deepEqual(planSubmissions([{ name: 'tour-part02', frames: 9000 }], jobs, 18000).submit, []);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('the worker takes --close and keeps its real quota file and profile as defaults only', () => {
  const o = parseArgs(['submit', 'x', '--close', '--quota-file', 'q.json', '--profile', 'prof', '--retry-failed']);
  assert.equal(o.close, true);
  assert.equal(o.retryFailed, true);
  assert.ok(o.quotaFile.endsWith('q.json') && o.quotaFile !== DEFAULT_QUOTA_FILE);
  assert.ok(o.profile.endsWith('prof') && o.profile !== DEFAULT_PROFILE_DIR);
});

test('--no-submit is a flag of its own and the submit modes still default to sending', () => {
  assert.equal(parseArgs(['submit', 'x']).noSubmit, false);
  assert.equal(parseArgs(['submit', 'x', '--no-submit']).noSubmit, true);
});
