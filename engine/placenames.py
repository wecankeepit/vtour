"""Place names in the viewer's language (worker3, 2026-11-19).

the owner, after the first drone-led tour (Kardamyli to Thalames, whose stops read "Πύργος Μούρτζινου"): "we need all
the place names written in a script or language other than the user's preferred default (in my case, English) to be
translated." A request carries `lang` (BCP 47, "en" when absent). A place whose name is not in that language's script
gets, in this order:
  1. OpenStreetMap's name:<lang>, then int_name;
  2. the Wikidata label in that language;
  3. the title of the Wikipedia article in that language (langlinks), and that article's introduction as the blurb;
  4. a name written by the grader's model in the call that writes the place's "what" (graderank), checked here:
     not empty, in the target script, every Latin-script proper noun of the original kept;
  5. otherwise (the free ranker, no model call): a transliteration (Greek and Cyrillic to Latin) with the place's
     kind words translated from our own list ("Πύργος Μούρτζινου" -> "Mourtzinou Tower").
The original is kept beside it (titleOriginal, titleLang), so the app can show "Mourtzinos Tower (Πύργος Μούρτζινου)".
Script, not language, decides whether a name needs translating: a Latin-script name without name:<lang> is kept.
"""
from __future__ import annotations

import re
import unicodedata

LANG_NAMES = {"en": "English", "fr": "French", "de": "German", "es": "Spanish", "it": "Italian", "pt": "Portuguese",
              "nl": "Dutch", "el": "Greek", "ru": "Russian", "uk": "Ukrainian", "bg": "Bulgarian", "sr": "Serbian",
              "pl": "Polish", "cs": "Czech", "sv": "Swedish", "da": "Danish", "no": "Norwegian", "fi": "Finnish",
              "tr": "Turkish", "ar": "Arabic", "he": "Hebrew", "zh": "Chinese", "ja": "Japanese", "ko": "Korean",
              "hi": "Hindi", "th": "Thai", "hy": "Armenian", "ka": "Georgian"}
SCRIPT_OF_LANG = {"el": "GREEK", "ru": "CYRILLIC", "uk": "CYRILLIC", "bg": "CYRILLIC", "sr": "CYRILLIC", "mk": "CYRILLIC",
                  "be": "CYRILLIC", "kk": "CYRILLIC", "ar": "ARABIC", "fa": "ARABIC", "ur": "ARABIC", "he": "HEBREW",
                  "zh": "CJK", "ja": "CJK", "ko": "HANGUL", "hi": "DEVANAGARI", "mr": "DEVANAGARI", "ne": "DEVANAGARI",
                  "th": "THAI", "hy": "ARMENIAN", "ka": "GEORGIAN"}
LANG_OF_SCRIPT = {"GREEK": "el", "CYRILLIC": "ru", "ARABIC": "ar", "HEBREW": "he", "CJK": "zh", "HANGUL": "ko",
                  "HIRAGANA": "ja", "KATAKANA": "ja", "DEVANAGARI": "hi", "THAI": "th", "ARMENIAN": "hy", "GEORGIAN": "ka"}


def norm_lang(code) -> str:
    """The primary subtag of a BCP 47 code, lower case; "en" when absent or not a code."""
    m = re.match(r"^\s*([A-Za-z]{2,3})(?:[-_][A-Za-z0-9]{1,8})*\s*$", str(code or ""))
    return m.group(1).lower() if m else "en"


def lang_name(lang: str) -> str:
    return LANG_NAMES.get(norm_lang(lang), norm_lang(lang))


def _script_of_char(ch: str) -> str | None:
    if not ch.isalpha():
        return None
    name = unicodedata.name(ch, "")
    for s in ("LATIN", "GREEK", "CYRILLIC", "ARABIC", "HEBREW", "HANGUL", "HIRAGANA", "KATAKANA", "DEVANAGARI", "THAI",
              "ARMENIAN", "GEORGIAN"):
        if name.startswith(s):
            return s
    if name.startswith("CJK"):
        return "CJK"
    return "OTHER"


def scripts(text: str) -> set[str]:
    return {s for s in (_script_of_char(ch) for ch in text or "") if s}


def target_script(lang: str) -> str:
    return SCRIPT_OF_LANG.get(norm_lang(lang), "LATIN")


def in_script(text: str, lang: str) -> bool:
    """Every letter of text is in the viewer's script (Japanese also takes kana; Korean also CJK). For a viewer
    whose script is not Latin, Latin-script proper nouns may stand beside it ("Οικία Patrick Leigh Fermor"), as long
    as some of the name is in the viewer's script."""
    t = target_script(lang)
    ok = {t} | ({"HIRAGANA", "KATAKANA"} if norm_lang(lang) == "ja" else set()) | ({"CJK"} if t == "HANGUL" else set())
    have = scripts(text)
    if t != "LATIN":
        return bool(have & ok) and have <= ok | {"LATIN"}
    return have <= ok


def needs_translation(text: str, lang: str) -> bool:
    return bool(text) and not in_script(text, lang)


def guess_lang(text: str) -> str | None:
    """The original's language from its script (Greek "el", Cyrillic "ru", ...); None for Latin or mixed."""
    other = [s for s in scripts(text) if s != "LATIN"]
    return LANG_OF_SCRIPT.get(other[0]) if len(set(other)) == 1 else None


def latin_proper_nouns(text: str) -> list[str]:
    """The capitalised Latin-script words of a name in another script ("Patrick Leigh Fermor"): a translation keeps
    them."""
    return [w for w in re.findall(r"[A-Za-z][A-Za-z'’.-]+", text or "") if w[0].isupper()]


def _letters(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", _strip_accents(text or "").lower()))


def is_transliteration(title: str, original: str) -> bool:
    """The title is only the original (in another script) spelled in Latin letters ("Pyrgos Mourtzinou Xenagisi"
    for "ΠΥΡΓΟΣ ΜΟΥΡΤΖΙΝΟΥ ΞΕΝΑΓΗΣΗ"): nearly every word the original writes in another script is in the title
    transliterated. A translation always translates some of them ("Πύργος" -> "Tower"), so it is not one."""
    if not title or not original:
        return False
    words = [w for w in re.findall(r"\w+", original) if scripts(w) - {"LATIN"} and not w.isdigit()]
    if not words:
        return False
    have = set(_letters(title).split())
    found = sum(1 for w in words if _letters(transliterate(w)) in have)
    return found / len(words) >= 0.9


def check_name(name: str, original: str, lang: str) -> bool:
    """A model's name for a place: not empty, in the viewer's script, every Latin-script proper noun of the original
    kept."""
    name = (name or "").strip()
    if not name or len(name) > 160 or not in_script(name, lang):
        return False
    if target_script(lang) != "LATIN":
        return True  # a Latin name may be written in the viewer's script ("Leuktron Castle" -> "Κάστρο Λεύκτρου")
    have = name.lower()
    return all(w.lower().rstrip(".") in have for w in latin_proper_nouns(original))


# --- transliteration and kind words (the free fallback) -----------------------------------------------------

def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


_GREEK_PAIRS = [("ου", "ou"), ("αυ", "av"), ("ευ", "ev"), ("ηυ", "iv"), ("γγ", "ng"), ("γκ", "gk"), ("γξ", "nx"),
                ("γχ", "nch"), ("μπ", "mp"), ("ντ", "nt"), ("τσ", "ts"), ("τζ", "tz"), ("αι", "ai"), ("ει", "ei"),
                ("οι", "oi")]
_GREEK = dict(zip("αβγδεζηθικλμνξοπρσςτυφχψω", ["a", "v", "g", "d", "e", "z", "i", "th", "i", "k", "l", "m", "n", "x", "o",
                                                "p", "r", "s", "s", "t", "y", "f", "ch", "ps", "o"]))
_CYR = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюяієїґ",
                ["a", "b", "v", "g", "d", "e", "yo", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u",
                 "f", "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "yu", "ya", "i", "ye", "yi", "g"]))


def transliterate(text: str) -> str:
    """Greek (ELOT 743, simplified) and Cyrillic (BGN/PCGN, simplified) to Latin; other letters unchanged."""
    out = []
    for word in re.split(r"(\s+|[-–,;:()/])", text or ""):
        if not word or not scripts(word) & {"GREEK", "CYRILLIC"}:
            out.append(word)
            continue
        low = _strip_accents(word).lower()
        for a, b in _GREEK_PAIRS:
            low = low.replace(a, b)
        low = "".join(_GREEK.get(ch, _CYR.get(ch, ch)) for ch in low)
        if low.startswith("mp"):
            low = "b" + low[2:]
        if low.startswith("nt"):
            low = "d" + low[2:]
        upper = word[:1].isupper() or word.isupper()
        out.append(low[:1].upper() + low[1:] if upper else low)
    return "".join(out)


# Place words, matched on their accent-free lower-case stem, with their English. Nouns go after the name in
# English ("Πύργος Μούρτζινου" -> "Mourtzinou Tower"); adjectives stay before it.
KIND_STEMS = [
    # Greek
    ("πυργ", "Tower", "n"), ("μουσει", "Museum", "n"), ("εκκλησ", "Church", "n"), ("ναο", "Church", "n"),
    ("ναος", "Church", "n"), ("μοναστηρ", "Monastery", "n"), ("μονη", "Monastery", "n"), ("καστρ", "Castle", "n"),
    ("φρουρι", "Fortress", "n"), ("οικια", "House", "n"), ("οικι", "House", "n"), ("σπιτ", "House", "n"),
    ("συλλογ", "Collection", "n"), ("λαογραφικ", "Folklore", "a"), ("πλατει", "Square", "n"), ("γεφυρ", "Bridge", "n"),
    ("αγαλμ", "Statue", "n"), ("μνημει", "Monument", "n"), ("βιβλιοθηκ", "Library", "n"), ("θεατρ", "Theatre", "n"),
    ("παρκ", "Park", "n"), ("λιμαν", "Harbour", "n"), ("φαρο", "Lighthouse", "n"), ("αρχαι", "Ancient", "a"),
    ("βυζαντιν", "Byzantine", "a"), ("ιστορικ", "Historical", "a"), ("αρχαιολογικ", "Archaeological", "a"),
    ("ιερ", "Holy", "a"), ("αγι", "Saint", "a"), ("παναγι", "Panagia", "a"),
    # Cyrillic
    ("церк", "Church", "n"), ("музе", "Museum", "n"), ("собор", "Cathedral", "n"), ("монастыр", "Monastery", "n"),
    ("площад", "Square", "n"), ("памятник", "Monument", "n"), ("дом", "House", "n"), ("башн", "Tower", "n"),
    ("мост", "Bridge", "n"), ("парк", "Park", "n"), ("улиц", "Street", "n"), ("театр", "Theatre", "n"),
    ("библиотек", "Library", "n"), ("крепост", "Fortress", "n"), ("замок", "Castle", "n"), ("храм", "Temple", "n"),
    ("кремл", "Kremlin", "n"), ("дворец", "Palace", "n"), ("исторически", "Historical", "a"), ("свят", "Saint", "a"),
]


def _kind_of(word: str):
    w = _strip_accents(word).lower()
    best = None
    for stem, en, pos in KIND_STEMS:
        if w.startswith(_strip_accents(stem)) and (best is None or len(stem) > len(best[0])):
            best = (stem, en, pos)
    return best


def fallback_name(original: str, lang: str = "en") -> str:
    """No source and no model: the kind words in English, the rest transliterated ("Λαογραφική Συλλογή Μάνης" ->
    "Manis Folklore Collection"). Only towards a Latin-script language; other targets keep the original."""
    if target_script(lang) != "LATIN" or not needs_translation(original, lang):
        return original
    rest, adjs, nouns = [], [], []
    for word in (original or "").split():
        k = _kind_of(word) if scripts(word) & {"GREEK", "CYRILLIC"} else None
        if k:
            (nouns if k[2] == "n" else adjs).append(k[1])
        else:
            rest.append(transliterate(word))
    name = " ".join(rest + adjs + nouns).strip()
    return name or transliterate(original)


# --- the sources, in order ----------------------------------------------------------------------------------

def from_tags(tags: dict, lang: str) -> str | None:
    """OpenStreetMap: name:<lang>, then int_name (when it is in the viewer's script)."""
    tags = tags or {}
    for k in (f"name:{norm_lang(lang)}", "int_name"):
        v = (tags.get(k) or "").strip()
        if v and in_script(v, lang):
            return v
    return None


def variants(c: dict) -> list[str]:
    """Every name a candidate is known by, for the same-place rules: its title, its original, the OSM names kept
    in its tags, and the original transliterated (kind words translated)."""
    out = []
    for v in (c.get("title"), c.get("titleOriginal"), *(c.get("names") or [])):
        if v and v not in out:
            out.append(v)
    for v in list(out):
        if scripts(v) & {"GREEK", "CYRILLIC"}:
            for t in (fallback_name(v, "en"), transliterate(v)):
                if t and t not in out:
                    out.append(t)
    return out


def core_tokens(name: str) -> list[str]:
    """The words that tell one place from another, Latin, lower case, without kind words."""
    kinds = {en.lower() for _, en, _ in KIND_STEMS} | {"tower", "house", "museum", "church", "castle", "collection",
                                                       "square", "monastery", "monument", "the", "of", "and", "at"}
    words = re.findall(r"[a-z0-9]+", _strip_accents(transliterate(name or "")).lower())
    return [w for w in words if w not in kinds and len(w) >= 3]


def _close(a: str, b: str) -> bool:
    """Two transliterated words for the same name: a shared stem of at least 5 letters covering all but the last
    two letters of each ("mourtzinou" / "mourtzinos")."""
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n >= 5 and n >= len(a) - 2 and n >= len(b) - 2


def same_across_scripts(a: str, b: str) -> bool:
    """The same name written in two scripts or two forms ("Πύργος Μούρτζινου" / "Mourtzinos"): every core word of
    the shorter matches a core word of the longer."""
    x, y = core_tokens(a), core_tokens(b)
    if not x or not y:
        return False
    small, big = (x, y) if len(x) <= len(y) else (y, x)
    return any(len(w) >= 5 for w in small) and all(any(w == v or _close(w, v) for v in big) for w in small)
