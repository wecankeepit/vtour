import assert from 'node:assert/strict';
import test from 'node:test';

import { videosFor, defaultIndex, embedUrl, playS, fmtLen, createStopVideos, stopVideoKey, createNarrationDuck, EMBED_HOST } from '../src/tour/stopVideos.js';

// Two placeholder videos (FIXTURE: Blender open films, not about the stops) and one bad entry.
const V = [
  { provider: 'youtube', id: 'eRsGyueVLvQ', title: 'FIXTURE second', channel: 'Blender', durationS: 888, startS: 30, endS: null, why: 'second why', rank: 1 },
  { provider: 'youtube', id: 'aqz-KE-bpKQ', title: 'FIXTURE first', channel: 'Blender', durationS: 635, startS: 12.4, endS: 200, why: 'first why', rank: 0 },
  { provider: 'vimeo', id: '123', title: 'not youtube', rank: 2 },
  { provider: 'youtube', id: 'bad id!', title: 'bad id', rank: 3 },
];

test('stop videos: valid YouTube entries only, best first, at most three; thumbs only from the package', () => {
  const l = videosFor({ videos: [...V, { provider: 'youtube', id: 'WhWc3b3KhnY', rank: 5, thumb: 'https://i.ytimg.com/x.jpg' }, { provider: 'youtube', id: 'WhWc3b3KhnZ', rank: 6 }] });
  assert.deepEqual(l.map((v) => v.id), ['aqz-KE-bpKQ', 'eRsGyueVLvQ', 'WhWc3b3KhnY']);
  assert.equal(l[2].thumb, null, 'nothing loads from YouTube before Play: a remote thumb is dropped');
  assert.equal(videosFor({ videos: [{ ...V[1], thumb: 'stops/0/v0.jpg' }] })[0].thumb, 'stops/0/v0.jpg');
  assert.deepEqual(videosFor({}), []);
  assert.deepEqual(videosFor({ videos: 'nope' }), []);
});

test('stop videos: the default, or null for a narrated stop (every tour made before has no videos)', () => {
  assert.equal(defaultIndex({ videos: V, videoDefault: 0 }), 0);
  assert.equal(defaultIndex({ videos: V, videoDefault: 1 }), 1);
  assert.equal(defaultIndex({ videos: V, videoDefault: 9 }), 0, 'out of range: the best one');
  assert.equal(defaultIndex({ videos: V, videoDefault: null }), null, 'videos but no default: narration');
  assert.equal(defaultIndex({ videos: V }), null);
  assert.equal(defaultIndex({ videos: [], videoDefault: 0 }), null);
  assert.equal(defaultIndex({ title: 'old stop' }), null);
});

test('stop videos: the embed is youtube-nocookie from startS to endS, built only on Play', () => {
  const [first, second] = videosFor({ videos: V });
  const u = new URL(embedUrl(first));
  assert.equal(u.origin, EMBED_HOST);
  assert.equal(u.pathname, '/embed/aqz-KE-bpKQ');
  assert.equal(u.searchParams.get('start'), '12');
  assert.equal(u.searchParams.get('end'), '200');
  assert.equal(u.searchParams.get('autoplay'), '1', 'autoplay only because the press itself opened it');
  assert.equal(new URL(embedUrl(second)).searchParams.get('end'), null);
  assert.equal(fmtLen(playS(first)), '3:08');
  assert.equal(fmtLen(playS(second)), '14:18');
  assert.equal(fmtLen(3725), '1:02:05');
  assert.equal(fmtLen(null), '');
});

test('stop card: arrive on the default, cycle through the others, play and close, leave', () => {
  const c = createStopVideos();
  assert.equal(c.arrive({ i: 4, title: 'narrated stop' }), false);
  assert.equal(c.state.open, false);
  assert.equal(c.arrive({ i: 0, videos: V, videoDefault: 0 }), true);
  assert.equal(c.state.current.id, 'aqz-KE-bpKQ');
  assert.equal(c.state.playing, false, 'nothing plays before the press');
  c.next();
  assert.equal(c.state.current.why, 'second why');
  c.next();
  assert.equal(c.state.current.id, 'aqz-KE-bpKQ', 'round again (two videos)');
  c.prev();
  assert.equal(c.state.current.id, 'eRsGyueVLvQ');
  const url = c.play();
  assert.ok(url.startsWith(`${EMBED_HOST}/embed/eRsGyueVLvQ`));
  assert.equal(c.state.playing, true);
  c.next();
  assert.equal(c.state.playing, false, 'another candidate stops the one playing');
  c.play();
  c.close();
  assert.equal(c.state.playing, false);
  assert.equal(c.state.open, true, 'the card stays after closing the video');
  c.leave();
  assert.equal(c.state.open, false);
});

test('stop video window: shown at every stop with videos; a default holds the stop, an offer is narrated; rank 1 first', () => {
  const c = createStopVideos();
  // worker3's shape: ranks 1..3, durationS may be null, videoDefault null when no candidate clears the bar.
  const stop = { i: 1, videoDefault: null, videos: [
    { provider: 'youtube', id: 'WhWc3b3KhnY', title: 'B', rank: 2, startS: 0, endS: null, durationS: null, why: 'b' },
    { provider: 'youtube', id: 'eRsGyueVLvQ', title: 'A', rank: 1, startS: 37, endS: 241, durationS: 612, why: 'a' }] };
  assert.equal(c.arrive(stop), false, 'no default: narrated as today (the stop does not hold)');
  assert.equal(c.state.open, true, 'the window is there all the same');
  assert.equal(c.state.offered, true);
  assert.equal(c.state.current.title, 'A', 'rank 1 first');
  assert.equal(fmtLen(playS(c.state.list[1])), '', 'no length known (durationS null, no endS)');
  assert.ok(c.play().includes('start=37'), 'playable from the offer');
  // A default pointing at the second still opens on rank 1 (the top-ranking one first, always).
  const d = { i: 2, videoDefault: 1, videos: stop.videos };
  assert.equal(c.arrive(d), true, 'a default: the stop holds');
  assert.equal(c.state.held, true);
  assert.equal(c.state.current.title, 'A');
  // An old manifest (no fields) and an empty list: nothing at all.
  assert.equal(c.arrive({ i: 2, title: 'old' }), false);
  assert.equal(c.state.open, false);
  assert.equal(c.arrive({ i: 3, videos: [], videoDefault: null }), false);
  assert.equal(c.state.open, false);
});

test('stop video keys: Y play, F full screen (before Play: play in full screen), Esc leaves full screen first then closes', () => {
  const c = createStopVideos();
  assert.equal(stopVideoKey(c.state, 'y'), null, 'no window: not ours');
  c.arrive({ i: 0, videoDefault: 0, videos: V });
  assert.equal(stopVideoKey(c.state, 'y'), 'play');
  assert.equal(stopVideoKey(c.state, 'Y'), 'play');
  assert.equal(stopVideoKey(c.state, 'f'), 'playFull');
  assert.equal(stopVideoKey(c.state, ']'), 'next');
  assert.equal(stopVideoKey(c.state, '['), 'prev');
  assert.equal(stopVideoKey(c.state, 'e'), 'read', 'a default stop: read it instead');
  assert.equal(stopVideoKey(c.state, 'ArrowUp'), null, 'the walk keys pass (the stop hold handles them)');
  c.play();
  assert.equal(stopVideoKey(c.state, 'F'), 'full');
  assert.equal(stopVideoKey(c.state, 'Escape', { fullscreen: true }), 'exitFull', 'Esc: full screen first');
  assert.equal(stopVideoKey(c.state, 'Escape'), 'close', 'then it closes');
  assert.equal(stopVideoKey(c.state, 'ArrowUp'), 'swallow', 'nothing moves the tour while it plays');
  c.arrive({ i: 1, videoDefault: null, videos: V });
  assert.equal(stopVideoKey(c.state, 'e'), null, 'an offer is narrated already');
});

test('an offered stop: Play pauses the narration and holds the stop; closing carries it on and lets the stop go', () => {
  const c = createStopVideos();
  const duck = createNarrationDuck();
  c.arrive({ i: 1, videoDefault: null, videos: V }); // The Pagoda: narrated, the window offered
  assert.deepEqual(duck.play(c.state, { playing: true, stop: '1' }), { pause: true, hold: true });
  assert.deepEqual(duck.close({ narrStop: '1' }), { play: true, release: true }, 'the narration carries on, the hold goes');
  assert.deepEqual(duck.close({ narrStop: '1' }), { play: false, release: false }, 'once');
  // The narration had already ended (or not begun): closing does not start it; the hold still goes.
  duck.play(c.state, { playing: false, stop: '1' });
  assert.deepEqual(duck.close({ narrStop: '1' }), { play: false, release: true });
  // Leaving the stop with the video open: no narration back, the hold goes.
  duck.play(c.state, { playing: true, stop: '1' });
  assert.deepEqual(duck.close({ resume: false, narrStop: '1' }), { play: false, release: true });
  // Another stop's narration on the element by then: not ours to resume.
  duck.play(c.state, { playing: true, stop: '1' });
  assert.deepEqual(duck.close({ narrStop: '2' }), { play: false, release: true });
  // A default stop: it holds already and its narration waits for "Read it instead".
  c.arrive({ i: 0, videoDefault: 0, videos: V });
  assert.deepEqual(duck.play(c.state, { playing: false, stop: null }), { pause: true, hold: false });
  assert.deepEqual(duck.close({ narrStop: null }), { play: false, release: false }, 'closing a default video leaves the hold');
});
