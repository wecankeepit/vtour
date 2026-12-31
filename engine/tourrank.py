"""Rank candidate stops against the tour prompt with a local, free scorer.

The ranker is a function behind `get_ranker()`: it takes the topic text and a list of candidate
texts and returns a relevance in [0, 1] per candidate. Two are built in:

- `embed`: all-MiniLM-L6-v2 (sentence-transformers, Apache 2.0), its official ONNX export run by
  onnxruntime on the CPU, from data/models/all-MiniLM-L6-v2/ (model.onnx, vocab.txt). The BERT
  WordPiece tokenizer is below in plain Python, so nothing is installed. Relevance is the cosine of
  the mean-pooled, normalised embeddings, stretched from MiniLM's usual 0.0 to 0.7 range to [0, 1].
- `keyword`: share of the prompt's content words (crudely stemmed) found in the candidate text,
  used when the model files or onnxruntime are missing.

A Claude-based ranker can be added later as another entry in RANKERS; nothing here calls a paid
or account-metered model.
"""
from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SHARED = Path(os.environ.get("JE_SHARED_ROOT") or ROOT)
MODEL_DIR = SHARED / "data" / "models" / "all-MiniLM-L6-v2"
MAX_TOKENS = 128

STOPWORDS = set("""a an and are as at be but by for from has have i in into is it its me my of on or our so
that the their them then there these this to up us was we were what when where which who will with you your
about some any more most very just also please want like see show tour stop stops place places walk ride
route along way trip day visit""".split())


def stem(w: str) -> str:
    w = w.lower()
    for suf in ("ies", "es", "s", "al", "ary", "ic", "ical", "ing", "ed", "ism", "ist", "y"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", strip_accents(text.lower())) if w not in STOPWORDS and len(w) > 2]


def strip_accents(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")


# --- WordPiece (BERT uncased) -------------------------------------------------------------------

class WordPiece:
    def __init__(self, vocab_file: Path):
        self.vocab = {t: i for i, t in enumerate(vocab_file.read_text(encoding="utf-8").split("\n")) if t}
        self.unk, self.cls, self.sep = self.vocab["[UNK]"], self.vocab["[CLS]"], self.vocab["[SEP]"]

    @staticmethod
    def basic(text: str) -> list[str]:
        text = strip_accents(text.lower())
        out, cur = [], []
        for ch in text:
            cat = unicodedata.category(ch)
            if ch.isspace() or cat.startswith("C"):
                if cur:
                    out.append("".join(cur))
                    cur = []
            elif cat.startswith("P") or (ch.isascii() and not ch.isalnum()) or 0x4E00 <= ord(ch) <= 0x9FFF:
                if cur:
                    out.append("".join(cur))
                    cur = []
                out.append(ch)
            else:
                cur.append(ch)
        if cur:
            out.append("".join(cur))
        return out

    def piece(self, word: str) -> list[int]:
        if len(word) > 100:
            return [self.unk]
        ids, start = [], 0
        while start < len(word):
            end, hit = len(word), None
            while start < end:
                sub = word[start:end] if start == 0 else "##" + word[start:end]
                if sub in self.vocab:
                    hit = self.vocab[sub]
                    break
                end -= 1
            if hit is None:
                return [self.unk]
            ids.append(hit)
            start = end
        return ids

    def encode(self, text: str, max_len: int = MAX_TOKENS) -> list[int]:
        ids = [i for w in self.basic(text) for i in self.piece(w)]
        return [self.cls] + ids[: max_len - 2] + [self.sep]


class Embedder:
    def __init__(self, model_dir: Path = MODEL_DIR):
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = 2  # leave the CPU to the rest of the PC
        self.sess = ort.InferenceSession(str(model_dir / "model.onnx"), so, providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.sess.get_inputs()}
        self.tok = WordPiece(model_dir / "vocab.txt")

    def embed(self, texts: list[str], batch: int = 32) -> np.ndarray:
        out = []
        for i in range(0, len(texts), batch):
            enc = [self.tok.encode(t) for t in texts[i:i + batch]]
            n = max(len(e) for e in enc)
            ids = np.zeros((len(enc), n), np.int64)
            mask = np.zeros((len(enc), n), np.int64)
            for j, e in enumerate(enc):
                ids[j, :len(e)] = e
                mask[j, :len(e)] = 1
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self.inputs:
                feed["token_type_ids"] = np.zeros_like(ids)
            h = self.sess.run(None, feed)[0]  # last_hidden_state (b, n, 384)
            m = mask[..., None].astype(np.float32)
            v = (h * m).sum(1) / np.maximum(m.sum(1), 1e-9)
            out.append(v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9))
        return np.concatenate(out) if out else np.zeros((0, 384), np.float32)


_EMB: Embedder | None = None


def _embedder() -> Embedder:
    """Loaded on first use, kept for one ranking, dropped by release()."""
    global _EMB
    if _EMB is None:
        _EMB = Embedder()
    return _EMB


def release() -> None:
    global _EMB
    _EMB = None
    import gc
    gc.collect()


def model_available() -> str | None:
    """None when the model can load; else why not (checked without loading it)."""
    try:
        import onnxruntime  # noqa: F401
    except ImportError as e:
        return f"ImportError: {e}"
    missing = [f for f in ("model.onnx", "vocab.txt") if not (MODEL_DIR / f).exists()]
    return f"missing {', '.join(missing)} in {MODEL_DIR}" if missing else None


def embed_relevance(topic: str, texts: list[str]) -> list[float]:
    e = _embedder()
    v = e.embed([topic] + list(texts))
    cos = v[1:] @ v[0]
    return [float(np.clip((c - 0.05) / 0.6, 0.0, 1.0)) for c in cos]


def embed_similarity(a: str, texts: list[str]) -> list[float]:
    """Raw cosine (for the avoid/only rules)."""
    v = _embedder().embed([a] + list(texts))
    return [float(c) for c in v[1:] @ v[0]]


def keyword_relevance(topic: str, texts: list[str]) -> list[float]:
    q = {stem(w) for w in words(topic)}
    if not q:
        return [0.5] * len(texts)
    out = []
    for t in texts:
        have = {stem(w) for w in words(t)}
        out.append(len(q & have) / len(q))
    return out


def _safe_embed(topic: str, texts: list[str]) -> list[float]:
    """The embedding ranker, falling back to keywords if the model fails to load or run."""
    try:
        return embed_relevance(topic, texts)
    except Exception as e:
        print(f"[tourrank] embedding failed ({type(e).__name__}: {e}); keyword match instead", flush=True)
        return keyword_relevance(topic, texts)


RANKERS = {"embed": embed_relevance, "keyword": keyword_relevance}  # decisions: get_ranker("decisions")


def decisions_relevance(topic, cands, no_spend=False):
    """The Gemini Decisions API ranker (engine/decisionrank.py). Unlike the text rankers it takes the candidates
    themselves (it reads each one's own source text) and returns (relevance list, cost info), or raises
    decisionrank.Fallback."""
    from .decisionrank import relevance
    return relevance(topic, cands, no_spend=no_spend)


def grades_relevance(topic, cands, no_spend=False):
    """Letter grades with a reason from the AI set up (engine/graderank.py, engine/ai.py, googlong's grader adapted to
    places). Like the Decisions ranker it takes the candidates themselves and returns (relevance list, cost info),
    or raises decisionrank.Fallback."""
    from .graderank import relevance
    return relevance(topic, cands, no_spend=no_spend)


def get_ranker(prefer: str | None = None):
    """(name, function, note). JE_STOP_RANKER=decisions or =grades picks a paid ranker; otherwise MiniLM, falling
    back to the keyword ranker when the model can't load. This library default stays free: only the runner
    (tourd.Runner.default_ranker) makes grades its default, so qa scripts, tests and other callers never spend
    unless they ask."""
    prefer = prefer or os.environ.get("JE_STOP_RANKER") or "embed"
    prefer = {"minilm": "embed"}.get(prefer, prefer)
    if prefer == "decisions":
        return "decisions", decisions_relevance, "the Gemini Decisions API (gemini-decision-1) on each place's own text"
    if prefer == "grades":
        from .graderank import asker_model
        return "grades", grades_relevance, f"letter grades with reasons from {asker_model()} on each place's own text"
    if prefer == "embed":
        why = model_available()
        if why is None:
            return "embed", _safe_embed, "MiniLM-L6-v2 sentence embeddings (local, ONNX)"
        return "keyword", keyword_relevance, f"keyword match (the embedding model is unavailable: {why[:150]})"
    return prefer, RANKERS[prefer], f"{prefer} ranker"


def matched_terms(topic: str, text: str) -> list[str]:
    """Prompt words (as he wrote them) whose stems appear in the candidate text."""
    have = {stem(w) for w in words(text)}
    seen, out = set(), []
    for w in words(topic):
        s = stem(w)
        if s in have and s not in seen:
            seen.add(s)
            out.append(w)
    return out
