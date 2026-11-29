"""Hybrid retrieval: BM25 + dense vectors, fused with Reciprocal Rank Fusion.

The corpora are a few hundred chunks, so both indexes are plain in-memory
structures: an inverted BM25 table and one matrix product for cosine scores.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

import numpy as np

from .chunking import Chunk
from .embeddings import Embedder

MODES = ("hybrid", "bm25", "dense")
RRF_K = 60
CANDIDATES = 30
# Weight of the dense ranking in the fusion (BM25 counts as 1.0). On the
# evaluation sets an equal-weight fusion retrieved the answer-bearing chunk
# less often than BM25 alone; a light dense signal matched BM25 while keeping
# coverage for paraphrased and cross-language questions. See README, Evaluation.
DENSE_WEIGHT = 0.25

_STOPWORDS = frozenset(
    """
    a an and are as at be by do does for from how in is it of on or that the this to was
    what when where which who why with can i you your our its if
    al como con cual cuando de del donde el en es esta este la las lo los para por que
    quien se si su sus un una y o no hay
    """.split()
)


def tokenize(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", text.lower())
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return [t for t in re.findall(r"[a-z0-9]+", folded) if len(t) > 1 and t not in _STOPWORDS]


class BM25:
    def __init__(self, documents: list[str], k1: float = 1.5, b: float = 0.75) -> None:
        self._k1, self._b = k1, b
        self._lengths = np.zeros(len(documents), dtype=np.float32)
        self._postings: dict[str, list[tuple[int, int]]] = {}
        for index, document in enumerate(documents):
            tokens = tokenize(document)
            self._lengths[index] = len(tokens)
            for term, count in Counter(tokens).items():
                self._postings.setdefault(term, []).append((index, count))
        self._average = float(self._lengths.mean()) if len(documents) else 0.0
        self._count = len(documents)

    def scores(self, query: str) -> np.ndarray:
        scores = np.zeros(self._count, dtype=np.float32)
        for term in set(tokenize(query)):
            postings = self._postings.get(term)
            if not postings:
                continue
            idf = math.log(1 + (self._count - len(postings) + 0.5) / (len(postings) + 0.5))
            for index, count in postings:
                norm = 1 - self._b + self._b * self._lengths[index] / (self._average or 1.0)
                scores[index] += idf * count * (self._k1 + 1) / (count + self._k1 * norm)
        return scores


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float
    bm25_rank: int | None
    dense_rank: int | None


def _ranking(scores: np.ndarray, limit: int) -> list[int]:
    order = np.argsort(-scores, kind="stable")[:limit]
    return [int(i) for i in order if scores[i] > 0]


class Retriever:
    def __init__(
        self,
        chunks: list[Chunk],
        embeddings: np.ndarray | None = None,
        embedder: Embedder | None = None,
    ) -> None:
        self._chunks = chunks
        self._bm25 = BM25([c.search_text for c in chunks])
        self._embeddings = embeddings
        self._embedder = embedder
        self.has_dense = embeddings is not None and embedder is not None

    def search(
        self, query: str, k: int = 10, mode: str = "hybrid", dense_weight: float = DENSE_WEIGHT
    ) -> list[Hit]:
        if mode not in MODES:
            raise ValueError(f"unknown retrieval mode {mode!r}")
        if mode != "bm25" and not self.has_dense:
            if mode == "dense":
                raise ValueError("this snapshot was indexed without embeddings")
            mode = "bm25"

        bm25_order = _ranking(self._bm25.scores(query), CANDIDATES) if mode != "dense" else []
        dense_order: list[int] = []
        if mode != "bm25":
            assert self._embeddings is not None and self._embedder is not None
            dense_order = _ranking(self._embeddings @ self._embedder.embed_query(query), CANDIDATES)

        bm25_rank = {index: rank for rank, index in enumerate(bm25_order, start=1)}
        dense_rank = {index: rank for rank, index in enumerate(dense_order, start=1)}
        fused: dict[int, float] = {}
        weights = (1.0, dense_weight if mode == "hybrid" else 1.0)
        for ranks, weight in zip((bm25_rank, dense_rank), weights):
            for index, rank in ranks.items():
                fused[index] = fused.get(index, 0.0) + weight / (RRF_K + rank)
        best = sorted(fused, key=lambda index: (-fused[index], index))[:k]
        return [
            Hit(self._chunks[i], fused[i], bm25_rank.get(i), dense_rank.get(i)) for i in best
        ]
