"""Text embedders for dense retrieval.

The documents are in English and visitors also ask in Spanish, so the default
model is multilingual. It runs on ONNX Runtime through ``fastembed``; there is
no PyTorch dependency.
"""

from __future__ import annotations

import hashlib
import re
from typing import Protocol

import numpy as np

DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


class Embedder(Protocol):
    name: str

    def embed_documents(self, texts: list[str]) -> np.ndarray: ...

    def embed_query(self, text: str) -> np.ndarray: ...


def _normalize(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=-1, keepdims=True)
    return (matrix / np.maximum(norms, 1e-12)).astype(np.float32)


class FastEmbedEmbedder:
    def __init__(self, model_name: str = DEFAULT_MODEL) -> None:
        from fastembed import TextEmbedding  # imported lazily: optional extra

        self.name = f"fastembed:{model_name}"
        self._model = TextEmbedding(model_name=model_name)

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        return _normalize(np.array(list(self._model.embed(texts, batch_size=32))))

    def embed_query(self, text: str) -> np.ndarray:
        return _normalize(np.array(list(self._model.query_embed([text]))))[0]


class HashingEmbedder:
    """Deterministic bag-of-words vectors. For tests only: no semantics."""

    name = "hashing:256"

    def _vector(self, text: str) -> np.ndarray:
        vector = np.zeros(256, dtype=np.float32)
        for token in re.findall(r"[a-z0-9]+", text.lower()):
            digest = hashlib.sha256(token.encode()).digest()
            vector[int.from_bytes(digest[:2], "big") % 256] += 1.0
        return vector

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        return _normalize(np.array([self._vector(t) for t in texts]))

    def embed_query(self, text: str) -> np.ndarray:
        return _normalize(self._vector(text)[None, :])[0]


def load_embedder(name: str) -> Embedder:
    """Rebuild the embedder a snapshot was indexed with, from its recorded name."""
    kind, _, model = name.partition(":")
    if kind == "fastembed":
        return FastEmbedEmbedder(model)
    if kind == "hashing":
        return HashingEmbedder()
    raise ValueError(f"unknown embedder {name!r}")
