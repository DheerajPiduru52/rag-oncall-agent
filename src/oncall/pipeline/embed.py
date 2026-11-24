"""Embedders. The pipeline uses a sentence-transformers model on CPU; tests use HashEmbedder."""

from __future__ import annotations

import hashlib
import os
import re
from typing import Protocol

import numpy as np

from oncall.pipeline import cache

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")  # harmless on Windows without symlinks


class Embedder(Protocol):
    name: str

    def encode(self, texts: list[str]) -> np.ndarray: ...


class SentenceTransformerEmbedder:
    """Loads the model lazily, once per process, on CPU."""

    _cache: dict[str, object] = {}

    def __init__(self, model: str, *, batch_size: int = 64, normalize: bool = True):
        self.name = model
        self.batch_size = batch_size
        self.normalize = normalize

    def _model(self):
        slot = (self.name, os.environ.get("HF_HOME", ""), os.environ.get("HF_HUB_OFFLINE", ""))
        if slot not in self._cache:
            from sentence_transformers import SentenceTransformer  # slow import, only when needed

            self._cache[slot] = SentenceTransformer(self.name, device="cpu")
        return self._cache[slot]

    def encode(self, texts: list[str]) -> np.ndarray:
        if not cache.enabled():
            return self._encode(texts)
        code = cache.source_digest(__file__)  # any edit to this module invalidates its cached vectors
        keys = [cache.key("embed-v1", code, self.name, str(self.normalize), t) for t in texts]
        found = {i: cache.get("embed", k) for i, k in enumerate(keys)}
        missing = [i for i, v in found.items() if v is None]
        if missing:
            # The model is loaded only for cache misses, so an outage still surfaces on new inputs.
            fresh = self._encode([texts[i] for i in missing])
            for i, vec in zip(missing, fresh, strict=True):
                found[i] = vec.astype(np.float32).tobytes()
                cache.put("embed", keys[i], found[i])
        return np.stack([np.frombuffer(found[i], dtype=np.float32) for i in range(len(texts))])

    def _encode(self, texts: list[str]) -> np.ndarray:
        vectors = self._model().encode(texts, batch_size=self.batch_size, normalize_embeddings=self.normalize,
                                       convert_to_numpy=True, show_progress_bar=False)
        return np.asarray(vectors, dtype=np.float32)


class HashEmbedder:
    """Deterministic bag-of-words hashing vectors. For tests only: no model download needed."""

    def __init__(self, dim: int = 384):
        self.dim = dim
        self.name = f"hash-{dim}"

    def encode(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            for token in re.findall(r"[a-z0-9_]+", text.lower()):
                h = int.from_bytes(hashlib.blake2b(token.encode(), digest_size=8).digest(), "little")
                out[i, h % self.dim] += 1.0
            norm = np.linalg.norm(out[i])
            if norm:
                out[i] /= norm
        return out
