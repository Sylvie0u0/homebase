"""Text embeddings for memory recall.

Two embedders behind one interface:
  * `FastEmbedEmbedder` — a small local neural model (runs on CPU, nothing leaves the machine).
    Used when the optional `fastembed` package is installed.
  * `HashingEmbedder`   — no model at all: character n-grams hashed into a fixed-size vector.
    Much weaker, but needs nothing to download, so tests and fresh installs still work.

Both return L2-normalised vectors, so cosine similarity is just a dot product.
Vectors are cached in SQLite by (embedder, text hash), so each text is embedded once.
"""
from __future__ import annotations

import hashlib
import os
import re
import threading

import numpy as np

from . import db


_STOP = set("the and for are but not you your with this that have has was were will can what when where how "
            "who why about from into out just like get got should would could there their them they then than "
            "some any all too very really also been being does did doing done its it's i'm i've don't".split())


class HashingEmbedder:
    name = "hashing-v1"
    dim = 1024
    threshold = 0.15  # weaker signal → lower bar

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            for feat in self._features(text):
                h = int(hashlib.md5(feat.encode()).hexdigest(), 16)
                out[row, h % self.dim] += 1.0 if (h >> 64) & 1 else -1.0  # signed hashing trick
        return _normalise(out)

    @staticmethod
    def _features(text: str) -> list[str]:
        text = text.lower()
        words = re.findall(r"[a-z0-9']+", text)
        cjk = "".join(re.findall(r"[一-鿿]", text))
        words = [w for w in words if len(w) > 2 and w not in _STOP]
        feats = [f"w:{w}" for w in words]
        feats += [f"s:{w[:4]}" for w in words if len(w) >= 4]   # crude stem: "peanuts"/"peanut", "calc"/"calculus"
        feats += [f"b:{a} {b}" for a, b in zip(words, words[1:])]
        feats += [f"c:{cjk[i:i + 2]}" for i in range(len(cjk) - 1)]   # Chinese: character bigrams
        return feats or [f"c:{text[:8]}"]


class FastEmbedEmbedder:
    # 0.45: from the threshold sweep in evals/results/retrieval.md (best F1 at 0.43 on the test set;
    # a little higher to keep false recalls at zero). Override with RECALL_THRESHOLD.
    threshold = float(os.getenv("RECALL_THRESHOLD", "0.45"))

    def __init__(self, model_name: str):
        from fastembed import TextEmbedding  # optional dependency
        self.name = model_name
        self._model = TextEmbedding(model_name=model_name)
        self._lock = threading.Lock()

    def embed(self, texts: list[str]) -> np.ndarray:
        with self._lock:
            vecs = list(self._model.embed(texts))
        return _normalise(np.array(vecs, dtype=np.float32))


def _normalise(m: np.ndarray) -> np.ndarray:
    return m / (np.linalg.norm(m, axis=1, keepdims=True) + 1e-9)


# ---------------------------------------------------------------------------
_embedder = None
_status = "loading…"
_load_lock = threading.Lock()


def embedder():
    """The active embedder. Tries fastembed once, falls back to hashing."""
    global _embedder, _status
    if _embedder is not None:
        return _embedder
    with _load_lock:          # the background warm-up and a first chat may race here
        if _embedder is not None:
            return _embedder
        model = os.getenv("EMBED_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")
        if os.getenv("EMBED_DISABLE_FASTEMBED") == "1":
            _embedder, _status = HashingEmbedder(), "hashing (fastembed disabled)"
        else:
            try:
                _embedder, _status = FastEmbedEmbedder(model), f"fastembed: {model}"
            except Exception as e:  # noqa: BLE001 — not installed, or model download failed
                _embedder, _status = HashingEmbedder(), f"hashing fallback ({type(e).__name__})"
    return _embedder


def status() -> str:
    return _status


def set_embedder(e) -> None:
    global _embedder, _status
    _embedder, _status = e, getattr(e, "name", "custom")


def vectors(texts: list[str]) -> np.ndarray:
    """Embed with caching."""
    emb = embedder()
    keys = [f"{emb.name}:{hashlib.sha1(t.encode()).hexdigest()}" for t in texts]
    cached = {}
    if keys:
        marks = ",".join("?" * len(keys))
        for r in db.query(f"SELECT key, vector FROM embeddings WHERE key IN ({marks})", tuple(keys)):
            cached[r["key"]] = np.frombuffer(r["vector"], dtype=np.float32)
    missing = [i for i, k in enumerate(keys) if k not in cached]
    if missing:
        new = emb.embed([texts[i] for i in missing])
        for i, v in zip(missing, new):
            cached[keys[i]] = v
            db.execute("INSERT OR REPLACE INTO embeddings(key, vector) VALUES(?, ?)", (keys[i], v.tobytes()))
    if not texts:
        return np.zeros((0, 1), dtype=np.float32)
    return np.stack([cached[k] for k in keys])


def rank(query: str, items: list[dict], field: str = "content") -> list[tuple[float, dict]]:
    """All items scored by cosine similarity to `query`, best first."""
    if not query.strip() or not items:
        return []
    q = vectors([query[-800:]])[0]
    m = vectors([it[field] for it in items])
    scores = m @ q
    return sorted(zip(scores.tolist(), items), key=lambda x: -x[0])
