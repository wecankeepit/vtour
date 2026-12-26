import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

import { browserLang, getLang, setLang, validLang, langName, langOptions, titleParts, titleLine, videoLangBadge, LANG_KEY, LANGS } from '../src/lang.js';
import * as Req from '../src/gen/request.js';
import { videosFor } from '../src/tour/stopVideos.js';

const memStore = () => {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), m };
};
const throwing = { getItem() { throw new Error('private'); }, setItem() { throw new Error('private'); } };

test('the viewer\'s language: the browser\'s primary subtag by default, English when unknown; a choice is remembered per browser', () => {
  assert.equal(browserLang({ languages: ['el-GR', 'en'], language: 'el-GR' }), 'el');
  assert.equal(browserLang({ language: 'en-GB' }), 'en');
  assert.equal(browserLang({ languages: [], language: '' }), 'en');
  assert.equal(browserLang(undefined), 'en');
  const st = memStore();
  assert.equal(getLang(st, { language: 'fr-CA' }), 'fr', 'nothing chosen: the browser\'s');
  setLang('el', st);
  assert.equal(st.m.get(LANG_KEY), 'el');
  assert.equal(getLang(st, { language: 'fr-CA' }), 'el', 'the choice wins');
  setLang('not a tag!', st);
  assert.equal(getLang(st, { language: 'fr' }), 'el', 'an invalid tag is not stored');
  assert.equal(getLang(throwing, { language: 'de' }), 'de', 'private mode: the browser\'s');
  assert.doesNotThrow(() => setLang('el', throwing));
});

test('language tags and names; the selector\'s short list (with the viewer\'s own added)', () => {
  for (const ok of ['en', 'el', 'zh-Hant', 'pt-BR', 'sr-Latn-RS']) assert.equal(validLang(ok), true, ok);
  for (const bad of ['e', 'x'.repeat(13), 'en_GB', 'en-', '-en', 'en-1', 'é', '', null, 5]) assert.equal(validLang(bad), false, String(bad));
  assert.equal(langName('el'), 'Greek');
  assert.equal(langName('el-GR'), 'Greek');
  assert.deepEqual(LANGS, ['en', 'el', 'es', 'fr', 'de', 'it', 'pt', 'tr', 'ja', 'zh']);
  const opts = langOptions('en');
  assert.equal(opts[0].label, 'English');
  assert.equal(opts.find((o) => o.code === 'el').label, 'Greek (Ελληνικά)');
  assert.equal(opts.length, 10);
  assert.equal(langOptions('nl').at(-1).code, 'nl', 'a language not on the list, chosen by the browser: added');
});

test('titles: the viewer\'s language first, the original after it when present and different; old tours as today', () => {
  const st = { title: 'Mourtzinos Tower', titleOriginal: 'Πύργος Μούρτζινου', titleLang: 'el' };
  assert.deepEqual(titleParts(st), { main: 'Mourtzinos Tower', original: 'Πύργος Μούρτζινου' });
  assert.equal(titleLine(st), 'Mourtzinos Tower · Πύργος Μούρτζινου');
  assert.equal(titleLine({ title: 'Kardamyli', titleOriginal: 'kardamyli ' }), 'Kardamyli', 'the same name (case, spaces): no original');
  assert.equal(titleLine({ title: 'The Pagoda (Baltimore)' }), 'The Pagoda (Baltimore)', 'an old tour: exactly as today');
  assert.equal(titleLine({ title: 'X', titleOriginal: '   ' }), 'X');
  assert.equal(titleLine({}, '(untitled)'), '(untitled)');
});

test('a stop video\'s language badge: only when known and not the viewer\'s', () => {
  assert.equal(videoLangBadge({ lang: 'el' }, 'en'), 'Greek');
  assert.equal(videoLangBadge({ lang: 'en-US' }, 'en'), '', 'the viewer\'s own');
  assert.equal(videoLangBadge({ lang: 'el' }, 'el-GR'), '');
  assert.equal(videoLangBadge({}, 'en'), '', 'unknown: no badge');
  // The fields pass through the stop's video list.
  const [v] = videosFor({ videos: [{ provider: 'youtube', id: 'aqz-KE-bpKQ', title: 'The tower of Mourtzinos', titleOriginal: 'Ο πύργος του Μούρτζινου', lang: 'el', rank: 1 }] });
  assert.equal(v.titleOriginal, 'Ο πύργος του Μούρτζινου');
  assert.equal(v.lang, 'el');
  const [old] = videosFor({ videos: [{ provider: 'youtube', id: 'aqz-KE-bpKQ', title: 'Old', rank: 1 }] });
  assert.equal(old.titleOriginal, null);
  assert.equal(old.lang, null);
});

test('requests carry lang (new and Ask again); the rules allow it as letters and hyphens, 2 to 12 characters', () => {
  const form = { from: { text: 'Kardamyli' }, to: { text: 'Thalames' }, mode: 'ride', prompt: 'towers', stopCount: 4 };
  assert.equal(Req.newRequest({ ...form, lang: 'el' }).lang, 'el');
  assert.equal(Req.newRequest(form).lang, 'en', 'none given: English');
  assert.equal(Req.newRequest({ ...form, lang: 'bad tag' }).lang, 'en');
  assert.equal(Req.askAgain({ ...form, lang: 'pt-BR' }).lang, 'pt-BR');
  const rules = fs.readFileSync(new URL('../firestore.rules', import.meta.url), 'utf8');
  assert.match(rules, /'cancel', 'ranker', 'lang'\]\)/, 'create');
  assert.match(rules, /'ranker', 'options', 'lang'\]\)/, 'update');
  assert.match(rules, /d\.lang is string && d\.lang\.size\(\) >= 2 && d\.lang\.size\(\) <= 12 && d\.lang\.matches\('\^\[A-Za-z\]\+\(-\[A-Za-z\]\+\)\*\$'\)/);
});

test('the minimap labels a stop with the viewer\'s-language title (the inlay keeps the place\'s own)', async () => {
  const { createMinimap } = await import('../src/view/minimap.js');
  const texts = [];
  const ctx = new Proxy({}, { get: (o, k) => (k === 'fillText' ? (t) => texts.push(t) : k === 'measureText' ? () => ({ width: 50 }) : k in o ? o[k] : () => {}), set: (o, k, v) => { o[k] = v; return true; } });
  const canvas = { getContext: () => ctx, width: 384, height: 384, style: {} };
  const inlay = { map: { w: 384, h: 384, lat0: 36.9, lon0: 22.2, m_per_px: 5, cx_m: 0, cy_m: 0 }, route: [[36.9, 22.2, 0], [36.91, 22.2, 1000]],
    stops: [{ title: 'Πύργος Μούρτζινου', lat: 36.9, lon: 22.2, s: 10 }, { title: 'Leuktron Castle', lat: 36.905, lon: 22.2, s: 500 }] };
  const m = createMinimap(canvas, inlay, {}, 1, { titles: ['Mourtzinos Tower', 'Leuktron Castle'] });
  m.draw(10, { lat: 36.9, lon: 22.2 }, new Map(), 0, 0);
  assert.deepEqual(texts, ['Mourtzinos Tower']);
  // Counts that do not match (an older package): the inlay's own titles.
  texts.length = 0;
  createMinimap(canvas, inlay, {}, 1, { titles: ['only one'] }).draw(10, { lat: 36.9, lon: 22.2 }, new Map(), 0, 0);
  assert.deepEqual(texts, ['Πύργος Μούρτζινου']);
});
