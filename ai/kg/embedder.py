"""100% offline text embedder for Knowledge Graph chunks and edges.

Uses `sentence-transformers/all-MiniLM-L6-v2` from local cache when available, and falls back
automatically to a fast, deterministic 384-dim L2-normalized word/bigram/char-ngram hashed
embedding using NumPy so VaultGraph runs with zero network access in any Python environment.
"""
from __future__ import annotations

import hashlib
import os
import re
from typing import Sequence

import numpy as np

EMBED_DIM = 384
_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "that", "this", "with", "from", "are", "was", "were",
        "have", "has", "had", "what", "when", "where", "which", "who", "how", "why",
        "can", "will", "into", "about", "our", "your", "their", "its", "via",
    }
)


class LocalEmbedder:
    def __init__(self, prefer_neural: bool | None = None) -> None:
        self._st_model = None
        use_neural = prefer_neural if prefer_neural is not None else (
            os.getenv("VAULTGRAPH_DISABLE_NEURAL_EMBED", "").lower() not in {"1", "true", "yes"}
        )
        if use_neural:
            try:
                from sentence_transformers import SentenceTransformer  # type: ignore[import-not-found]

                self._st_model = SentenceTransformer("all-MiniLM-L6-v2", local_files_only=True)
            except Exception:
                self._st_model = None

    @property
    def backend_name(self) -> str:
        return "all-MiniLM-L6-v2" if self._st_model is not None else "numpy-hashed-384d"

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, EMBED_DIM), dtype=np.float32)

        if self._st_model is not None:
            vecs = self._st_model.encode(list(texts), normalize_embeddings=True, show_progress_bar=False)
            return np.asarray(vecs, dtype=np.float32)

        mat = np.zeros((len(texts), EMBED_DIM), dtype=np.float32)
        for row_idx, text in enumerate(texts):
            mat[row_idx] = self._hash_embed(text)
        return mat

    def encode_one(self, text: str) -> np.ndarray:
        return self.encode([text])[0]

    @staticmethod
    def _hash_embed(text: str) -> np.ndarray:
        vec = np.zeros(EMBED_DIM, dtype=np.float32)
        tokens = [t for t in _TOKEN_RE.findall(text.lower()) if len(t) >= 2 and t not in _STOPWORDS]
        if not tokens:
            return vec

        features: list[tuple[str, float]] = []
        for tok in tokens:
            features.append((f"w:{tok}", 2.0))
            if len(tok) >= 4:
                for i in range(len(tok) - 3):
                    features.append((f"c:{tok[i:i+4]}", 0.5))
        for i in range(len(tokens) - 1):
            features.append((f"b:{tokens[i]}_{tokens[i+1]}", 1.5))

        for feat, weight in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            h = int.from_bytes(digest, "little")
            idx = h % EMBED_DIM
            sign = 1.0 if ((h >> 32) & 1) == 0 else -1.0
            vec[idx] += sign * weight

        norm = float(np.linalg.norm(vec))
        if norm > 0.0:
            vec /= norm
        return vec
