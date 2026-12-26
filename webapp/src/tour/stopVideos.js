// A stop's videos (docs/VTOUR-GENERATE.md, worker3's stop videos): manifest stops may carry
//   videos: [{provider: "youtube", id, url, title, channel, durationS, startS, endS|null, score,
//             aboutShare, why, rank, thumb?}]   (up to 3, best first)
//   videoDefault: 0 | null
// A stop with videos and a videoDefault opens on its default video's card instead of the narration.
// A stop with videos but videoDefault null is narrated as before and its videos are only offered (a
// small "N videos" button opens the card). Without videos (every tour made before: the fields are
// missing, read as [] and null) it is narrated exactly as before. Pure: what to offer, the
// embed URL (youtube-nocookie, only built when the person presses Play), the card's state.

export const MAX_VIDEOS = 3;
export const EMBED_HOST = 'https://www.youtube-nocookie.com';
const YT_ID = /^[A-Za-z0-9_-]{11}$/;

const num = (x) => (Number.isFinite(+x) && x !== null && x !== '' ? +x : null);

/** The stop's playable videos: YouTube ids that look right, best (lowest rank) first, at most 3. */
export function videosFor(stop) {
  const list = Array.isArray(stop?.videos) ? stop.videos : [];
  return list
    .filter((v) => v && v.provider === 'youtube' && YT_ID.test(String(v.id || '')))
    .map((v, j) => ({
      id: String(v.id),
      title: String(v.title || 'Video'),
      titleOriginal: typeof v.titleOriginal === 'string' ? v.titleOriginal : null, // the PC's (2026-11-19): the title as published
      lang: typeof v.lang === 'string' ? v.lang : null, // the spoken language, when known
      captions: v.captions && typeof v.captions === 'object' ? { ...v.captions } : null, // vid2lang's (tour/captions.js)
      channel: String(v.channel || ''),
      durationS: num(v.durationS),
      startS: Math.max(0, num(v.startS) ?? 0),
      endS: num(v.endS),
      why: String(v.why || ''),
      rank: num(v.rank) ?? j,
      thumb: typeof v.thumb === 'string' && v.thumb && !/^[a-z]+:/i.test(v.thumb) ? v.thumb : null, // a package path only
    }))
    .sort((a, b) => a.rank - b.rank)
    .slice(0, MAX_VIDEOS);
}

/** Which video the stop opens on, or null (no videos, or videoDefault null: narration as before). */
export function defaultIndex(stop) {
  const vs = videosFor(stop);
  if (!vs.length || stop?.videoDefault == null) return null;
  const k = num(stop.videoDefault);
  return k != null && k >= 0 && k < vs.length ? Math.floor(k) : 0;
}

/**
 * The embed URL, built only when Play is pressed: privacy-enhanced host, from startS (to endS). origin
 * (the app's): the IFrame API's postMessage reports (enablejsapi), for the captions band's time; no
 * script from YouTube is loaded either way.
 */
export function embedUrl(v, { origin = null } = {}) {
  const q = new URLSearchParams({ autoplay: '1', rel: '0', playsinline: '1', modestbranding: '1', start: String(Math.floor(v.startS || 0)) });
  if (origin) {
    q.set('enablejsapi', '1');
    q.set('origin', origin);
  }
  if (v.endS != null && v.endS > (v.startS || 0)) q.set('end', String(Math.ceil(v.endS)));
  return `${EMBED_HOST}/embed/${encodeURIComponent(v.id)}?${q}`;
}

/** How long the part played is: endS - startS, else the video's length from startS. */
export function playS(v) {
  if (v.endS != null && v.endS > v.startS) return v.endS - v.startS;
  if (v.durationS != null && v.durationS > v.startS) return v.durationS - v.startS;
  return null;
}
export function fmtLen(s) {
  if (s == null) return '';
  const t = Math.round(s);
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  const sec = String(t % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${sec}` : `${m}:${sec}`;
}

/**
 * The stop's video window state: {stop, list, i, playing, mode} with mode 'card' (a default video: the
 * window is the primary thing and the stop holds; the narration waits for "Read it instead"),
 * 'offer' (videos but no default: narrated as today, the window sits there playable) or null. The
 * top-ranking video (rank 1) comes first, always; next / prev cycle; play / close the embed.
 */
export function createStopVideos() {
  const s = { stop: null, list: [], i: 0, playing: false, mode: null };
  return {
    get state() {
      return { ...s, current: s.list[s.i] || null, open: s.mode != null, held: s.mode === 'card', offered: s.mode === 'offer' };
    },
    /** A stop reached: true when it holds for its video (the narration waits for "Read it instead"). */
    arrive(stop) {
      const list = videosFor(stop);
      if (!list.length) {
        Object.assign(s, { stop: null, list: [], i: 0, playing: false, mode: null });
        return false;
      }
      const held = defaultIndex(stop) != null;
      Object.assign(s, { stop: stop.i, list, i: 0, playing: false, mode: held ? 'card' : 'offer' });
      return held;
    },
    /** Kept for older callers: an offer is already shown. */
    expand() {},
    next() { if (s.list.length) { s.i = (s.i + 1) % s.list.length; s.playing = false; } },
    prev() { if (s.list.length) { s.i = (s.i - 1 + s.list.length) % s.list.length; s.playing = false; } },
    play(opts = {}) { if (s.mode && s.list.length) s.playing = true; return s.playing ? embedUrl(s.list[s.i], opts) : null; },
    close() { s.playing = false; },
    /** Left the stop (or chose to read it instead): the window and any video go. */
    leave() { Object.assign(s, { stop: null, list: [], i: 0, playing: false, mode: null }); },
  };
}

/**
 * The narration around an offered stop's video (pure): play(state, narr) when Play is pressed, with
 * narr {playing, stop} (the narration element's state) -> {pause, hold}: pause the narration; hold
 * the stop (an offered stop only: a default stop holds already). close({resume}) when the video
 * closes -> {play, release}: carry the narration on (only when it was playing for this stop when
 * Play was pressed, and not when the stop is being left), release the hold it set.
 */
export function createNarrationDuck() {
  let ducked = null;
  return {
    play(state, narr) {
      if (state?.offered) {
        // A second Play (another video) keeps what the first one found.
        if (!ducked) ducked = { stop: state.stop, narrPlaying: !!narr?.playing && narr.stop === String(state.stop) };
        return { pause: true, hold: true };
      }
      return { pause: true, hold: false };
    },
    close({ resume = true, narrStop = null } = {}) {
      if (!ducked) return { play: false, release: false };
      const d = ducked;
      ducked = null;
      return { play: resume && d.narrPlaying && narrStop === String(d.stop), release: true };
    },
    get ducked() { return ducked; },
  };
}

/**
 * What a key does to a stop's video window (pure): 'play', 'playFull', 'full', 'exitFull', 'next',
 * 'prev', 'read', 'close', 'swallow' (a video playing: nothing moves the tour) or null (not ours).
 * F is full screen (before Play: play in full screen); Esc leaves full screen first, then closes.
 */
export function stopVideoKey(state, key, { fullscreen = false } = {}) {
  if (!state?.open) return null;
  const k = key.length === 1 ? key.toLowerCase() : key;
  if (fullscreen && k === 'Escape') return 'exitFull';
  if (state.playing) {
    if (k === 'Escape') return 'close';
    if (k === '[') return 'prev';
    if (k === ']') return 'next';
    if (k === 'f') return 'full';
    return 'swallow';
  }
  if (k === 'y') return 'play';
  if (k === 'f') return 'playFull';
  if (k === ']') return 'next';
  if (k === '[') return 'prev';
  if (k === 'e' && state.held) return 'read';
  return null;
}
