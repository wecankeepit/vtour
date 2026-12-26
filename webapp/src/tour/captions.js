// Translated captions under a stop's video (2026-11-19: the owner's vid2lang project serves them; worker3
// copies them into each tour's package). Pure: the caption entry and file as the app reads them, which
// cue is on at a time, which modes the viewer can choose and what the band shows, and the player's time
// between the embed's reports.
//
// manifest video: captions: {lang, path, version, spokenLanguage, status: "ready" | "pending" |
//                            "untranslated" | "none"}   (the video's own `lang` is the spoken language)
// file at path:   {videoId, lang, spokenLanguage, source, machineTranslated, version,
//                  title: {original, translated}, description: {...},
//                  cues: [{start, end, original, translated}]}   (seconds on the video's own timeline)

import { primary } from '../lang.js';

export const STATUSES = ['ready', 'pending', 'untranslated', 'none'];
export const MODES = ['translated', 'original', 'both'];
export const BAND_H = { one: 54, both: 86 }; // the band's height under the picture (two lines; four in Both)

const num = (x) => (x != null && x !== '' && Number.isFinite(+x) ? +x : null);

/** A video's caption entry, checked: {status, path, lang, spokenLanguage, version} or null (none). */
export function captionEntry(v) {
  const c = v?.captions;
  if (!c || typeof c !== 'object') return null;
  const status = STATUSES.includes(c.status) ? c.status : 'none';
  if (status === 'none') return null;
  const path = typeof c.path === 'string' && c.path && !/^[a-z]+:/i.test(c.path) && !c.path.includes('..') ? c.path : null;
  if ((status === 'ready' || status === 'untranslated') && !path) return null;
  return { status, path, lang: c.lang || null, spokenLanguage: c.spokenLanguage || v.lang || null, version: c.version ?? null };
}

/** The cues of a caption file, checked and sorted by start: [{start, end, original, translated}]. */
export function cuesOf(file) {
  const list = Array.isArray(file?.cues) ? file.cues : [];
  return list
    .map((c) => ({ start: num(c?.start), end: num(c?.end), original: String(c?.original ?? ''), translated: String(c?.translated ?? '') }))
    .filter((c) => c.start != null && c.end != null && c.end > c.start)
    .sort((a, b) => a.start - b.start);
}

/** The cue on at time t (binary search over cues sorted by start; the latest one that started), or null. */
export function cueAt(cues, t) {
  if (!cues?.length || t == null || !Number.isFinite(t)) return null;
  let lo = 0;
  let hi = cues.length - 1;
  if (t < cues[0].start) return null;
  while (lo < hi) {
    const m = (lo + hi + 1) >> 1;
    if (cues[m].start <= t) lo = m;
    else hi = m - 1;
  }
  const c = cues[lo];
  return t < c.end ? c : null;
}

/**
 * What the viewer can choose for a video: {band, modes, mode, note, badge, machine}.
 *   ready: the band; Translated / Original / Both, Translated by default, unless the video is spoken in
 *          the viewer's language (then no choice: the original);
 *   untranslated: the band with the original only, and "translation not available yet";
 *   pending: no band, the badge "Translating…";
 *   none (or no entry): nothing, as before.
 * want: the mode the viewer chose before (kept when it is offered).
 */
export function captionView(entry, file, viewer, want = null) {
  if (!entry) return { band: false, modes: [], mode: null, note: '', badge: '', machine: false };
  if (entry.status === 'pending') return { band: false, modes: [], mode: null, note: '', badge: 'Translating…', machine: false };
  const machine = !!file?.machineTranslated;
  if (entry.status === 'untranslated') return { band: true, modes: [], mode: 'original', note: 'translation not available yet', badge: '', machine: false };
  const spoken = primary(file?.spokenLanguage || entry.spokenLanguage);
  const same = !!spoken && spoken === primary(viewer);
  if (same) return { band: true, modes: [], mode: 'original', note: '', badge: '', machine: false };
  const mode = MODES.includes(want) ? want : 'translated';
  return { band: true, modes: MODES, mode, note: '', badge: '', machine };
}

/** The band's lines for a cue in a mode: [{text, kind: 'translated' | 'original'}]. */
export function bandLines(cue, mode) {
  if (!cue) return [];
  const tr = cue.translated || cue.original;
  if (mode === 'original') return cue.original ? [{ text: cue.original, kind: 'original' }] : [];
  if (mode === 'both') return [{ text: tr, kind: 'translated' }, ...(cue.original && cue.original !== tr ? [{ text: cue.original, kind: 'original' }] : [])];
  return tr ? [{ text: tr, kind: 'translated' }] : [];
}

/** The band's height for a view (0 without a band). */
export const bandHeight = (view) => (view?.band ? (view.mode === 'both' ? BAND_H.both : BAND_H.one) : 0);

/**
 * The player's time now from its last report {t, at (ms), playing, rate}: t, plus the time since while it
 * plays (at most 2 s on, so a stalled player does not run away), or null before any report.
 */
export function playerTime(last, nowMs) {
  if (!last || last.t == null) return null;
  if (!last.playing) return last.t;
  const dt = Math.min(2, Math.max(0, (nowMs - last.at) / 1000));
  return last.t + dt * (last.rate || 1);
}
