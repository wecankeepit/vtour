import assert from 'node:assert/strict';
import test from 'node:test';

import { captionEntry, cuesOf, cueAt, captionView, bandLines, bandHeight, playerTime, BAND_H, MODES } from '../src/tour/captions.js';
import { parseInfo, createYtBridge } from '../src/view/ytBridge.js';
import { windowSize, placeWindow, BAR_H } from '../src/view/videoPlace.js';
import { embedUrl, videosFor } from '../src/tour/stopVideos.js';

const CUES = cuesOf({ cues: [
  { start: 12, end: 15.6, original: 'Καλώς ήρθατε', translated: 'Welcome' },
  { start: 16, end: 19.6, original: 'Ο μύλος', translated: 'The mill' },
  { start: 30, end: 31, original: 'Τέλος', translated: 'The end' },
  { start: 5, end: 4, original: 'bad', translated: 'bad' }, // end before start: dropped
  { start: 'x', end: 9, original: 'bad' },
] });

test('cue lookup: the cue on at a time (binary search), none in the gaps, before the first or after the last', () => {
  assert.equal(CUES.length, 3, 'bad cues dropped');
  assert.equal(cueAt(CUES, 11.9), null);
  assert.equal(cueAt(CUES, 12).translated, 'Welcome');
  assert.equal(cueAt(CUES, 15.5).translated, 'Welcome');
  assert.equal(cueAt(CUES, 15.8), null, 'the gap between two cues');
  assert.equal(cueAt(CUES, 16).translated, 'The mill');
  assert.equal(cueAt(CUES, 30.5).translated, 'The end');
  assert.equal(cueAt(CUES, 31), null, 'end is exclusive');
  assert.equal(cueAt(CUES, 500), null);
  assert.equal(cueAt([], 3), null);
  assert.equal(cueAt(CUES, null), null);
  // Unsorted input is sorted; a long list is searched the same way.
  const many = cuesOf({ cues: Array.from({ length: 2000 }, (_, i) => ({ start: (1999 - i) * 2, end: (1999 - i) * 2 + 1.5, original: `o${1999 - i}`, translated: `t${1999 - i}` })) });
  assert.equal(cueAt(many, 1234.4).translated, 't617');
  assert.equal(cueAt(many, 1235.6), null);
});

test('caption entries: ready and untranslated need a package path; pending does not; none or missing is nothing', () => {
  assert.deepEqual(captionEntry({ lang: 'el', captions: { status: 'ready', path: 'stops/0/cap-v0.json', lang: 'en', spokenLanguage: 'el', version: 3 } }),
    { status: 'ready', path: 'stops/0/cap-v0.json', lang: 'en', spokenLanguage: 'el', version: 3 });
  assert.equal(captionEntry({ captions: { status: 'ready', path: 'https://evil.example/x.json' } }), null, 'a package path only');
  assert.equal(captionEntry({ captions: { status: 'ready', path: '../x.json' } }), null);
  assert.equal(captionEntry({ captions: { status: 'ready' } }), null);
  assert.equal(captionEntry({ captions: { status: 'pending' } }).status, 'pending');
  assert.equal(captionEntry({ captions: { status: 'none' } }), null);
  assert.equal(captionEntry({ captions: { status: 'weird', path: 'a.json' } }), null);
  assert.equal(captionEntry({}), null, 'old videos: nothing');
  assert.equal(captionEntry({ lang: 'el', captions: { status: 'pending' } }).spokenLanguage, 'el', 'spoken language from the video');
});

test('modes for each status: ready (Translated by default, or the viewer\'s choice), same language, untranslated, pending, none', () => {
  const ready = captionEntry({ lang: 'el', captions: { status: 'ready', path: 'c.json', spokenLanguage: 'el' } });
  const file = { spokenLanguage: 'el', machineTranslated: true, cues: [] };
  assert.deepEqual(captionView(ready, file, 'en'), { band: true, modes: MODES, mode: 'translated', note: '', badge: '', machine: true });
  assert.equal(captionView(ready, file, 'en', 'both').mode, 'both', 'the viewer\'s choice kept');
  assert.equal(captionView(ready, file, 'en', 'nonsense').mode, 'translated');
  assert.equal(captionView(ready, { ...file, machineTranslated: false }, 'en').machine, false);
  // Spoken in the viewer's language: no choice, the original.
  assert.deepEqual(captionView(ready, file, 'el-GR'), { band: true, modes: [], mode: 'original', note: '', badge: '', machine: false });
  const un = captionEntry({ captions: { status: 'untranslated', path: 'c.json' } });
  assert.deepEqual(captionView(un, file, 'en'), { band: true, modes: [], mode: 'original', note: 'translation not available yet', badge: '', machine: false });
  const pend = captionEntry({ captions: { status: 'pending' } });
  assert.deepEqual(captionView(pend, null, 'en'), { band: false, modes: [], mode: null, note: '', badge: 'Translating…', machine: false });
  assert.deepEqual(captionView(null, null, 'en'), { band: false, modes: [], mode: null, note: '', badge: '', machine: false });
});

test('the band: the lines for each mode, and its height (the window grows by it)', () => {
  const c = CUES[0];
  assert.deepEqual(bandLines(c, 'translated'), [{ text: 'Welcome', kind: 'translated' }]);
  assert.deepEqual(bandLines(c, 'original'), [{ text: 'Καλώς ήρθατε', kind: 'original' }]);
  assert.deepEqual(bandLines(c, 'both'), [{ text: 'Welcome', kind: 'translated' }, { text: 'Καλώς ήρθατε', kind: 'original' }]);
  assert.deepEqual(bandLines({ original: 'x', translated: '' }, 'translated'), [{ text: 'x', kind: 'translated' }], 'no translation: the original');
  assert.deepEqual(bandLines(null, 'both'), []);
  assert.equal(bandHeight({ band: true, mode: 'translated' }), BAND_H.one);
  assert.equal(bandHeight({ band: true, mode: 'both' }), BAND_H.both);
  assert.equal(bandHeight({ band: false }), 0);
  const plain = windowSize(1200, 680);
  const banded = windowSize(1200, 680, BAND_H.one);
  assert.equal(banded.w, plain.w, 'room for it: the picture keeps its width');
  assert.equal(banded.h, plain.h + BAND_H.one);
  const tight = windowSize(760, 300, BAND_H.both);
  assert.ok(tight.h <= 300 - 16, `a short panel: narrower so it still fits (${JSON.stringify(tight)})`);
  assert.equal(tight.h, Math.round((tight.w * 9) / 16) + BAR_H + BAND_H.both);
  const p = placeWindow({ panelW: 960, panelH: 540, anchor: { x: 480, y: 500 }, extraH: BAND_H.one });
  assert.equal(p.h, windowSize(960, 540, BAND_H.one).h);
  assert.ok(p.y + p.h <= 540 - 8);
});

test('the player\'s time between its reports: on while playing (at most 2 s on), held while paused', () => {
  assert.equal(playerTime(null, 1000), null);
  assert.equal(playerTime({ t: 20, at: 1000, playing: true, rate: 1 }, 1500), 20.5);
  assert.equal(playerTime({ t: 20, at: 1000, playing: true, rate: 2 }, 1500), 21);
  assert.equal(playerTime({ t: 20, at: 1000, playing: true, rate: 1 }, 9000), 22, 'a stalled player does not run away');
  assert.equal(playerTime({ t: 20, at: 1000, playing: false }, 9000), 20);
});

test('the embed bridge: the IFrame API\'s messages from the embed only; it says it is listening', () => {
  assert.deepEqual(parseInfo('{"event":"infoDelivery","info":{"currentTime":12.5,"playerState":1,"playbackRate":1}}'), { t: 12.5, state: 1, rate: 1 });
  assert.equal(parseInfo('not json'), null);
  assert.equal(parseInfo({ event: 'onReady' }), null);
  assert.equal(parseInfo('{"event":"infoDelivery","info":{"currentTime":"evil"}}').t, null);
  const listeners = [];
  const posted = [];
  const frameWin = { postMessage: (m, o) => posted.push([JSON.parse(m), o]) };
  const iframe = { contentWindow: frameWin, addEventListener: () => {} };
  const win = { addEventListener: (type, f) => listeners.push(f), removeEventListener: () => {} };
  let t = 1000;
  const ORIGIN = 'https://www.youtube-nocookie.com';
  const b = createYtBridge(iframe, { origin: ORIGIN, now: () => t, win });
  const send = (data, source = frameWin, origin = ORIGIN) => listeners.forEach((f) => f({ data, source, origin }));
  assert.equal(b.time(), null);
  send(JSON.stringify({ event: 'infoDelivery', info: { currentTime: 40, playerState: 1 } }), {}, ORIGIN);
  assert.equal(b.time(), null, 'another window: ignored');
  send(JSON.stringify({ event: 'infoDelivery', info: { currentTime: 40, playerState: 1 } }), frameWin, 'https://evil.example');
  assert.equal(b.time(), null, 'another origin: ignored');
  send(JSON.stringify({ event: 'infoDelivery', info: { currentTime: 40, playerState: 1, playbackRate: 1 } }));
  assert.equal(b.time(), 40);
  t += 250;
  assert.equal(b.time(), 40.25, 'between reports: on');
  send(JSON.stringify({ event: 'infoDelivery', info: { playerState: 2 } })); // paused
  t += 1000;
  assert.equal(b.time(), 40.25, 'paused: held');
  b.stop();
  // The handshake: "listening" to the embed's origin (sent again while no report has come).
  const iframe2 = { contentWindow: frameWin, addEventListener: (type, f) => { if (type === 'load') f(); } };
  const b2 = createYtBridge(iframe2, { origin: ORIGIN, now: () => t, win });
  assert.deepEqual(posted[0], [{ event: 'listening', id: 'vtour', channel: 'widget' }, ORIGIN]);
  b2.stop();
});

test('the embed asks for the time reports (enablejsapi, our origin); captions pass through the video list', () => {
  const [v] = videosFor({ videos: [{ provider: 'youtube', id: 'aqz-KE-bpKQ', title: 'T', rank: 1, startS: 12,
    captions: { status: 'ready', path: 'stops/0/c.json', lang: 'en', spokenLanguage: 'el', version: 2 } }] });
  assert.equal(v.captions.status, 'ready');
  const u = new URL(embedUrl(v, { origin: 'https://your-project-id.web.app' }));
  assert.equal(u.searchParams.get('enablejsapi'), '1');
  assert.equal(u.searchParams.get('origin'), 'https://your-project-id.web.app');
  assert.equal(new URL(embedUrl(v)).searchParams.get('enablejsapi'), null, 'no origin: as before');
});
