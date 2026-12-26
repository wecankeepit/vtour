// A stop's video window: a 16:9 picture over a control bar, placed in the drone panel (or the street
// view) over the place it shows, with a leader to that point (view/videoPlace.js decides where).
// Before Play it shows the packaged thumbnail (through the fetcher; a neutral poster when there is
// none) with the title, channel, length, rank and the why line; nothing is loaded from YouTube. Play
// puts the youtube-nocookie player in the same window; Close takes it out (and its connections).
// Full screen is the window itself (our controls come along), and YouTube's own button works too.
// No pointer or touch event on the window reaches the panel underneath. Every string is set as text.

import { fmtLen, playS } from '../tour/stopVideos.js';
import { setTitle, videoLangBadge, getLang } from '../lang.js';
import { captionEntry, captionView, cuesOf, cueAt, bandLines, bandHeight } from '../tour/captions.js';
import { createYtBridge } from './ytBridge.js';

const MODE_LABEL = { translated: 'Translated', original: 'Original', both: 'Both' };

const NS = 'http://www.w3.org/2000/svg';
const HINT = { left: '◀', right: '▶', up: '▲', down: '▼', behind: '↶' };

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
function button(cls, text, title) {
  const b = el('button', `vw-btn ${cls}`, text);
  b.type = 'button';
  if (title) {
    b.title = title;
    b.setAttribute('aria-label', title);
  }
  return b;
}

/**
 * opts: thumbUrl(path) -> Promise<url|null>; captionsFile(path) -> Promise<object|null> (a package file:
 * vid2lang's captions); embedOrigin: the embed's origin (its time reports come from there);
 * on: {play, next, prev, read, close, hide, full, resize (the band appeared, changed or went)}.
 */
export function createVideoWindow({ thumbUrl, captionsFile = null, embedOrigin = 'https://www.youtube-nocookie.com', on }) {
  const win = el('div', 'vwin');
  win.id = 'vwin';
  win.hidden = true;
  win.setAttribute('role', 'region');
  win.setAttribute('aria-label', 'A video about this stop');
  const media = el('div', 'vw-media');
  const poster = el('div', 'vw-poster');
  const cap = el('div', 'vw-cap');
  const capStop = el('div', 'vw-stop');
  const capTitle = el('div', 'vw-title');
  const capMeta = el('div', 'vw-meta');
  // The video's spoken language when it is not the viewer's; the slot beside it is kept for the
  // "Translate" control that comes with the vid2lang work.
  const langBox = el('div', 'vw-langbox');
  const langBadge = el('span', 'vw-lang');
  langBox.append(langBadge, el('span', 'vw-translate-slot'));
  langBox.hidden = true;
  const capWhy = el('div', 'vw-why');
  cap.append(capStop, capTitle, langBox, capMeta, capWhy);
  const big = button('vw-big', '▶', 'Play (Y)');
  const hint = el('div', 'vw-hint');
  hint.hidden = true;
  const frame = el('div', 'vw-frame');
  media.append(poster, cap, big, frame, hint);
  // The captions band: under the picture and above the bar, never over the embed (YouTube's terms).
  // The cue for the player's time; a choice of Translated / Original / Both when it is translated.
  const band = el('div', 'vw-band');
  band.hidden = true;
  const bandText = el('div', 'vw-band-text');
  bandText.setAttribute('aria-live', 'off');
  const bandSide = el('div', 'vw-band-side');
  const modeBox = el('div', 'vw-modes');
  modeBox.setAttribute('role', 'radiogroup');
  modeBox.setAttribute('aria-label', 'Captions');
  const bandNote = el('span', 'vw-band-note');
  const machineMark = el('span', 'vw-machine', 'machine translated');
  bandSide.append(modeBox, bandNote, machineMark);
  band.append(bandText, bandSide);
  const bar = el('div', 'vw-bar');
  const bPlay = button('vw-play', '▶ Play', 'Play (Y)');
  const bPrev = button('vw-prev', '‹', 'Previous video ([)');
  const bNext = button('vw-next', '›', 'Next video (])');
  const bRead = button('vw-read', null, 'Read it instead (E)');
  bRead.append(el('span', 'vw-long', 'Read it instead'), el('span', 'vw-short', 'Read'));
  const bFull = button('vw-full', '⤢', 'Full screen (F)');
  const bClose = button('vw-close', '✕', 'Close (Esc)');
  bar.append(bPlay, bPrev, bNext, bRead, el('span', 'vw-sp'), bFull, bClose);
  win.append(media, band, bar);
  // The leader: a line from the window to the place, and a dot on it.
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('class', 'vw-leader');
  const line = document.createElementNS(NS, 'line');
  const dot = document.createElementNS(NS, 'circle');
  dot.setAttribute('r', '5');
  svg.append(line, dot);
  svg.style.display = 'none';

  big.onclick = () => on.play();
  bPlay.onclick = () => on.play();
  bPrev.onclick = () => on.prev();
  bNext.onclick = () => on.next();
  bRead.onclick = () => on.read();
  bFull.onclick = () => on.full();
  bClose.onclick = () => (playing ? on.close() : on.hide());
  // Nothing on the window reaches the panel's gestures (strides, look-around, the PiP drag).
  for (const type of ['pointerdown', 'pointerup', 'pointermove', 'pointercancel', 'click', 'dblclick', 'wheel', 'contextmenu', 'touchstart', 'touchmove']) {
    win.addEventListener(type, (e) => e.stopPropagation(), { passive: type !== 'wheel' && type !== 'contextmenu' });
  }

  let host = null;
  let playing = false;
  let thumbFor = null;
  let shownThumb = null; // the object URL of the thumbnail shown (revoked when another replaces it)
  // Captions: the video they are for, its entry, the file's cues (when loaded), the view, the mode the
  // viewer chose (kept across videos), the embed's time bridge and the band's 4-a-second poll.
  let capFor = null;
  let capEntry = null;
  let capFile = null;
  let cues = [];
  let capView = captionView(null);
  let wantMode = null;
  let bridge = null;
  let poll = null;
  let shownCue = undefined;

  function renderBand() {
    const h = bandHeight(capView);
    band.hidden = !h;
    band.style.height = h ? `${h}px` : '';
    band.classList.toggle('both', capView.mode === 'both');
    modeBox.replaceChildren(...capView.modes.map((m) => {
      const b = button(`vw-mode${m === capView.mode ? ' on' : ''}`, MODE_LABEL[m], `Captions: ${MODE_LABEL[m]}`);
      b.setAttribute('role', 'radio');
      b.setAttribute('aria-checked', String(m === capView.mode));
      b.onclick = () => {
        // A narrow window shows only the current mode's button: pressing it goes on to the next mode.
        const narrow = getComputedStyle(b).getPropertyValue('--vw-cycle').trim() === '1';
        wantMode = narrow && m === capView.mode ? capView.modes[(capView.modes.indexOf(m) + 1) % capView.modes.length] : m;
        capView = captionView(capEntry, capFile, getLang(), wantMode);
        shownCue = undefined;
        renderBand();
        tick();
        on.resize?.();
      };
      return b;
    }));
    bandNote.textContent = capView.note;
    bandNote.hidden = !capView.note;
    machineMark.hidden = !capView.machine;
    if (!playing && h) bandText.replaceChildren(el('span', 'vw-band-idle', capFile ? 'Captions show here as the video plays' : 'Loading captions…'));
  }
  /** The cue for the player's time now, in the band (only when it changed). */
  function tick() {
    if (!playing || band.hidden) return;
    const t = bridge ? bridge.time() : null;
    const cue = cueAt(cues, t);
    if (cue === shownCue) return;
    shownCue = cue;
    bandText.replaceChildren(...bandLines(cue, capView.mode).map((l) => el('div', `vw-cue ${l.kind}`, l.text)));
  }
  function showCaptions(v) {
    if (capFor === v.id) return;
    capFor = v.id;
    capEntry = captionEntry(v);
    capFile = null;
    cues = [];
    shownCue = undefined;
    capView = captionView(capEntry, null, getLang(), wantMode);
    const before = bandHeight(capView);
    renderBand();
    if (before) on.resize?.();
    if (capEntry?.path && captionsFile) {
      const want = v.id;
      captionsFile(capEntry.path).then((f) => {
        if (capFor !== want || !f) return;
        const h0 = bandHeight(capView);
        capFile = f;
        cues = cuesOf(f);
        capView = captionView(capEntry, capFile, getLang(), wantMode);
        renderBand();
        tick();
        if (bandHeight(capView) !== h0) on.resize?.();
      }, () => {});
    }
  }

  function showThumb(v) {
    if (thumbFor === v.id) return;
    thumbFor = v.id;
    poster.replaceChildren();
    poster.classList.remove('has');
    if (!v.thumb || !thumbUrl) return;
    const want = v.id;
    thumbUrl(v.thumb).then((u) => {
      if (!u) return;
      const drop = (x) => { if (String(x).startsWith('blob:')) URL.revokeObjectURL(x); };
      if (thumbFor !== want) {
        drop(u); // asked for another meanwhile: never shown
        return;
      }
      const im = new Image();
      im.alt = '';
      im.onload = () => {
        if (thumbFor !== want) {
          drop(u);
          return;
        }
        poster.replaceChildren(im);
        poster.classList.add('has');
        // The thumbnail it replaces: its object URL let go (one a stop, kept for ever before).
        if (shownThumb && shownThumb !== u) drop(shownThumb);
        shownThumb = u;
      };
      im.src = u;
    }, () => {});
  }

  const api = {
    el: win,
    /** Put the window (and its leader) in this panel. */
    attach(next) {
      if (!next || host === next) return;
      host = next;
      host.append(svg, win);
    },
    get host() { return host; },
    /** Fill it for state (createStopVideos().state), or hide it. */
    /** stop: the stop (its title and titleOriginal), or a title string (older callers). */
    render(st, stop = '') {
      win.hidden = !st.open;
      svg.style.display = st.open ? '' : 'none';
      if (!st.open || !st.current) {
        thumbFor = null;
        return;
      }
      const v = st.current;
      setTitle(capStop, typeof stop === 'string' ? { title: stop } : stop);
      setTitle(capTitle, v, 'Video', { wrap: true }); // clamped to two lines: the original is cut first
      const lang = videoLangBadge(v, getLang());
      showCaptions(v);
      // The spoken language's badge, or "Translating…" while vid2lang works on its captions.
      const text = capView.badge || lang;
      langBadge.textContent = text;
      langBadge.title = capView.badge ? 'Captions in your language are being made' : lang ? `Spoken in ${lang}` : '';
      langBadge.classList.toggle('pending', !!capView.badge);
      langBox.hidden = !text;
      const len = fmtLen(playS(v));
      capMeta.textContent = [v.channel, len, st.list.length > 1 ? `${st.i + 1} of ${st.list.length}` : null].filter(Boolean).join(' · ');
      capWhy.textContent = v.why;
      capWhy.title = v.why; // clamped in a small window: the whole line on hover
      capWhy.hidden = !v.why;
      bPrev.hidden = st.list.length < 2;
      bNext.hidden = st.list.length < 2;
      bRead.hidden = !st.held; // an offered stop is narrated already
      bPlay.hidden = playing;
      win.classList.toggle('playing', playing);
      showThumb(v);
    },
    /** Position it: p from placeWindow (panel pixels). */
    place(p) {
      if (document.fullscreenElement === win) return;
      win.style.left = `${p.x}px`;
      win.style.top = `${p.y}px`;
      win.style.width = `${p.w}px`;
      win.style.height = `${p.h}px`;
      win.classList.toggle('compact', !!p.compact);
      if (p.leader) {
        line.setAttribute('x1', p.leader.x1);
        line.setAttribute('y1', p.leader.y1);
        line.setAttribute('x2', p.leader.x2);
        line.setAttribute('y2', p.leader.y2);
        dot.setAttribute('cx', p.leader.x2);
        dot.setAttribute('cy', p.leader.y2);
        svg.style.display = '';
      } else svg.style.display = 'none';
      hint.hidden = !p.hint;
      if (p.hint) {
        hint.textContent = p.hint === 'behind' ? `${HINT.behind} behind you` : `${HINT[p.hint]} this way`;
        hint.dataset.dir = p.hint;
      }
    },
    /** The embed, in place (built only now, on the press). */
    openVideo(url, title) {
      const f = document.createElement('iframe');
      f.src = url;
      f.title = title || 'Video';
      f.allow = 'autoplay; encrypted-media; picture-in-picture; fullscreen';
      f.allowFullscreen = true;
      // YouTube refuses an embed with no referrer; the site's policy is same-origin, so this frame
      // sends its origin only.
      f.referrerPolicy = 'strict-origin-when-cross-origin';
      frame.replaceChildren(f);
      playing = true;
      win.classList.add('playing');
      bPlay.hidden = true;
      // The player's time for the captions band (its own postMessage reports; the embed asked for them).
      bridge?.stop();
      bridge = null;
      clearInterval(poll);
      shownCue = undefined;
      if (!band.hidden) {
        bandText.replaceChildren();
        bridge = createYtBridge(f, { origin: embedOrigin });
        poll = setInterval(tick, 250);
      }
    },
    /** The band's height (0 without captions): the window grows by it. */
    get bandH() { return bandHeight(capView); },
    /** For checks: the captions now. */
    get captions() { return { status: capEntry?.status || null, view: capView, cues: cues.length, time: bridge ? bridge.time() : null, shown: bandText.textContent }; },
    closeVideo() {
      if (document.fullscreenElement === win) document.exitFullscreen?.().catch(() => {});
      frame.replaceChildren(); // the embed goes, and its connections with it
      bridge?.stop();
      bridge = null;
      clearInterval(poll);
      poll = null;
      playing = false;
      shownCue = undefined;
      renderBand();
      win.classList.remove('playing');
      bPlay.hidden = false;
    },
    get videoOpen() { return playing; },
    get fullscreen() { return document.fullscreenElement === win; },
    /** Full screen on the window itself (our controls come along); again: back. */
    toggleFullscreen() {
      if (document.fullscreenElement === win) return document.exitFullscreen?.().catch(() => {});
      return win.requestFullscreen?.({ navigationUI: 'hide' }).catch(() => {});
    },
  };
  return api;
}
