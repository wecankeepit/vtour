// The viewer's language (2026-11-19, the owner: place names in another script or language translated):
// the preference (the browser's primary language subtag by default, English when there is none),
// remembered per browser; the language names; and a title in the viewer's language with its original.
// Requests carry `lang` (BCP 47); the PC writes `title` in it and, when it differs, `titleOriginal`
// (and `titleLang`). Pure but for the storage and the DOM helper at the end.

export const LANGS = ['en', 'el', 'es', 'fr', 'de', 'it', 'pt', 'tr', 'ja', 'zh']; // the selector's list (extend here)
const NAMES = { en: 'English', el: 'Greek', es: 'Spanish', fr: 'French', de: 'German', it: 'Italian', pt: 'Portuguese', tr: 'Turkish',
  ja: 'Japanese', zh: 'Chinese', nl: 'Dutch', ru: 'Russian', ar: 'Arabic', he: 'Hebrew', ko: 'Korean', pl: 'Polish', sv: 'Swedish' };
const NATIVE = { en: 'English', el: 'Ελληνικά', es: 'Español', fr: 'Français', de: 'Deutsch', it: 'Italiano', pt: 'Português', tr: 'Türkçe',
  ja: '日本語', zh: '中文' };
export const LANG_KEY = 'vtour.lang';
const LANG_RE = /^[A-Za-z]+(-[A-Za-z]+)*$/;

/** A BCP 47 tag the request may carry: letters and hyphens, 2 to 12 characters (the rules' check). */
export const validLang = (x) => typeof x === 'string' && x.length >= 2 && x.length <= 12 && LANG_RE.test(x);
/** The primary subtag, lower case ("en-GB" -> "en"), or null. */
export const primary = (x) => (typeof x === 'string' && /^[A-Za-z]{2,3}/.test(x) ? x.split('-')[0].toLowerCase() : null);

/** The default: the browser's language's primary subtag, English when there is none. */
export function browserLang(nav = globalThis.navigator) {
  const cands = [...(nav?.languages || []), nav?.language].filter(Boolean);
  for (const c of cands) {
    const p = primary(c);
    if (p && validLang(p)) return p;
  }
  return 'en';
}

/** The viewer's language: the one chosen in this browser, else the browser's. */
export function getLang(store = globalThis.localStorage, nav = globalThis.navigator) {
  try {
    const v = store?.getItem(LANG_KEY);
    if (validLang(v)) return v;
  } catch { /* private mode */ }
  return browserLang(nav);
}
export function setLang(code, store = globalThis.localStorage) {
  if (!validLang(code)) return;
  try { store?.setItem(LANG_KEY, code); } catch { /* private mode */ }
}

/** A language's name in English ("el" -> "Greek"), from the table, else Intl, else the code. */
export function langName(code) {
  const p = primary(code);
  if (p && NAMES[p]) return NAMES[p];
  try {
    const n = new Intl.DisplayNames(['en'], { type: 'language' }).of(code);
    if (n && n !== code) return n;
  } catch { /* old browser */ }
  return String(code || '');
}
/** The selector's options: the list (with the viewer's own language added when it is not on it). */
export function langOptions(current) {
  const list = [...LANGS];
  if (validLang(current) && !list.includes(current)) list.push(current);
  return list.map((c) => ({ code: c, label: NATIVE[c] && NATIVE[c] !== langName(c) ? `${langName(c)} (${NATIVE[c]})` : langName(c) }));
}

const norm = (s) => String(s ?? '').normalize('NFKC').replace(/\s+/g, ' ').trim().toLowerCase();
/**
 * A title in the viewer's language and its original: {main, original} with original '' when absent or
 * the same. obj: anything with `title` and maybe `titleOriginal` (stops, candidates, videos, tours).
 */
export function titleParts(obj, fallback = '') {
  const main = String(obj?.title || fallback || '');
  const o = obj?.titleOriginal;
  const original = typeof o === 'string' && o.trim() && norm(o) !== norm(main) ? o.trim() : '';
  return { main, original };
}
/** The same as one line: "Mourtzinos Tower · Πύργος Μούρτζινου" (or the title alone). */
export function titleLine(obj, fallback = '') {
  const { main, original } = titleParts(obj, fallback);
  return original ? `${main} · ${original}` : main;
}
/** A video's spoken language to badge: its name when known and not the viewer's, else ''. */
export function videoLangBadge(v, viewer) {
  const a = primary(v?.lang);
  if (!a || a === primary(viewer)) return '';
  return langName(a);
}

/**
 * The DOM for a title: <span class="tt"><span class="tt-main">main</span><span class="tt-orig"> · original
 * </span></span>, the original lighter; the full line as its tooltip. Text only, never HTML. On one line
 * (the default: a stop label, a card) the original gives way first when space is short, the title only
 * once it alone is too wide; wrap: true (a title that wraps or is clamped to two lines) puts the original
 * inline after it, so a clamp cuts the original first.
 */
export function titleNode(obj, { fallback = '', cls = '', wrap = false } = {}) {
  const { main, original } = titleParts(obj, fallback);
  const box = document.createElement('span');
  box.className = `tt${wrap ? ' wrap' : ''}${cls ? ` ${cls}` : ''}`;
  const m = document.createElement('span');
  m.className = 'tt-main';
  m.textContent = main;
  box.append(m);
  if (original) {
    const o = document.createElement('span');
    o.className = 'tt-orig';
    o.textContent = ` · ${original}`;
    o.lang = obj?.titleLang || '';
    box.append(o);
    box.title = `${main} · ${original}`;
  }
  return box;
}
/** Put a title into an existing element (replacing what it held). */
export function setTitle(el, obj, fallback = '', opts = {}) {
  el.replaceChildren(titleNode(obj, { fallback, ...opts }));
}
