import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

// The seedlab side panel rendered for every case and every route choice, from the dev fixtures and from the
// real dry run (data/seed-dryrun, when this checkout can see it): no bare "null" or "undefined" text, and no
// "NaN" (2026-11-25: the route panel printed "null" twice, live, from children it left as null).

// A small DOM with the browser's own rule that a non-node child is inserted as its String(): null → "null".
class Node0 {
  constructor() { this.childNodes = []; this.parent = null; }
  get textContent() { return this.childNodes.map((c) => c.textContent).join(''); }
}
class Text0 extends Node0 {
  constructor(t) { super(); this.data = t; }
  get textContent() { return this.data; }
}
class El0 extends Node0 {
  constructor(tag) { super(); this.tag = tag; this.attrs = {}; this.className = ''; this.hidden = false; this.style = {}; this.value = '';
    this.classList = { toggle: (c, on) => { const s = new Set(this.className.split(' ').filter(Boolean)); if (on ?? !s.has(c)) s.add(c); else s.delete(c); this.className = [...s].join(' '); } }; }
  set textContent(t) { this.childNodes = [new Text0(String(t))]; }
  get textContent() { return super.textContent; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  addEventListener() {}
  append(...kids) { for (const k of kids) this.childNodes.push(k instanceof Node0 ? k : new Text0(String(k))); }
  replaceChildren(...kids) { this.childNodes = []; this.append(...kids); }
}
const byId = new Map();
globalThis.document = {
  getElementById: (id) => { if (!byId.has(id)) byId.set(id, new El0('div')); return byId.get(id); },
  createElement: (tag) => new El0(tag),
};
globalThis.window ??= {};
const { renderForTest } = await import('../src/seed/lab.js');
const { caseOf, indexOf } = await import('../src/seed/model.js');
const { seedIndex } = await import('../dev/seedindex.mjs');

const PANELS = ['sl-info', 'sl-plan', 'sl-run', 'sl-choices', 'sl-compare', 'sl-detail'];
function texts(node, out = []) {
  for (const c of node.childNodes) {
    if (c instanceof Text0) out.push(c.data);
    else texts(c, out);
  }
  return out;
}
/** The bad bits of text in the rendered panels: a bare null/undefined node, or undefined/NaN inside text. */
function badText() {
  const bad = [];
  for (const id of PANELS) {
    for (const t of texts(document.getElementById(id))) {
      const s = t.trim();
      if (s === 'null' || s === 'undefined' || /\bundefined\b|\bNaN\b|\[object Object\]/.test(t)) bad.push(`${id}: ${JSON.stringify(t.slice(0, 80))}`);
    }
  }
  return bad;
}

function renderAll(dir, label) {
  const idx = indexOf(seedIndex(dir));
  assert.ok(idx.length > 0, `${label}: cases in ${dir}`);
  let panels = 0;
  for (const e of idx) {
    const read = (f) => { try { return JSON.parse(fs.readFileSync(path.join(dir, e.case, f), 'utf8')); } catch { return null; } };
    const c = caseOf(read('candidates.json'), read('routes.json'));
    for (const ch of c.choices.length ? c.choices : [{ key: null }]) {
      renderForTest(c, { id: e.case, shown: ch.key, list: idx });
      assert.deepEqual(badText(), [], `${label} ${e.case} ${ch.key}`);
      assert.ok(document.getElementById('sl-detail').textContent.length > 0, `${label} ${e.case} ${ch.key}: the panel drew`);
      panels += 1;
    }
  }
  return panels;
}

const here = path.dirname(fileURLToPath(import.meta.url));
const FIXTURES = path.resolve(here, '..', 'dev', 'seedlab-fixtures');
// The real run: VTOUR_SEED, else data/seed-dryrun beside this checkout or (from a worktree) the main checkout's.
const REAL = [process.env.VTOUR_SEED, path.resolve(here, '..', '..', 'data', 'seed-dryrun'), path.resolve(here, '..', '..', '..', '..', '..', 'data', 'seed-dryrun')]
  .find((d) => d && fs.existsSync(d));

test('the null-safe panels: a child left null is not printed (the live fault)', () => {
  const c = caseOf({ from: { lat: 1, lon: 1 }, to: { lat: 2, lon: 2 }, candidates: [{ id: 'a', name: 'A', lat: 1.5, lon: 1.5, score: 1 }] },
    { directS: 100, alternatives: [{ key: 'interesting', label: 'Most interesting', rule: 'r', stops: [{ id: 'a' }], line: [[1, 1], [2, 2]] }],
      current: { stops: [{ id: 'a' }], line: [[1, 1], [2, 2]] } });
  for (const ch of c.choices) {
    renderForTest(c, { shown: ch.key });
    assert.deepEqual(badText(), [], ch.key);
  }
});

test('every panel of the dev fixtures renders without null, undefined or NaN', () => {
  assert.ok(renderAll(FIXTURES, 'fixtures') >= 16);
});

test('every panel of the real dry run (data/seed-dryrun) renders without null, undefined or NaN', { skip: !REAL && 'no data/seed-dryrun here' }, () => {
  assert.ok(renderAll(REAL, 'real') > 0);
});
