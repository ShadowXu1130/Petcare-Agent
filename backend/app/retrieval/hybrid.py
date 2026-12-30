"""Dense semantic and BM25 retrieval fused with reciprocal-rank fusion."""

import math
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

from backend.app.retrieval.documents import KnowledgeChunk
from backend.app.retrieval.search import BM25Index, SearchHit, exact_identifiers
from backend.app.retrieval.sparse_vector import SparseTfidfIndex
from backend.app.observability.tracing import trace_span
from backend.app.observability.events import log_event
import logging

logger = logging.getLogger(__name__)


class DenseVectorIndex:
    """Cosine search over caller-supplied dense embeddings."""

    def __init__(
        self, chunks: Iterable[KnowledgeChunk], vectors: list[list[float]]
    ) -> None:
        self._chunks = list(chunks)
        if len(self._chunks) != len(vectors):
            raise ValueError("Each knowledge chunk must have one embedding")
        if not vectors:
            self._dimensions = 0
            self._vectors: list[list[float]] = []
            return

        self._dimensions = len(vectors[0])
        if self._dimensions < 1 or any(
            len(vector) != self._dimensions
            or any(not math.isfinite(value) for value in vector)
            for vector in vectors
        ):
            raise ValueError("Embeddings must have consistent finite dimensions")
        self._vectors = [self._normalize(vector) for vector in vectors]

    def search(
        self,
        query_vector: list[float],
        *,
        limit: int = 5,
        species: str | None = None,
        topic: str | None = None,
        source_id: str | None = None,
        trust_level: str | None = None,
    ) -> list[SearchHit]:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        if not self._vectors:
            return []
        if len(query_vector) != self._dimensions or any(
            not math.isfinite(value) for value in query_vector
        ):
            raise ValueError("Query embedding dimension does not match indexed vectors")
        query = self._normalize(query_vector)

        hits: list[SearchHit] = []
        for chunk, vector in zip(self._chunks, self._vectors, strict=True):
            if species and chunk.species != species:
                continue
            if topic and chunk.topic != topic:
                continue
            if source_id and chunk.source_id != source_id:
                continue
            if trust_level and chunk.trust_level != trust_level:
                continue
            score = sum(left * right for left, right in zip(query, vector, strict=True))
            hits.append(SearchHit(chunk=chunk, score=score))
        hits.sort(key=lambda hit: (-hit.score, hit.chunk.chunk_id))
        return hits[:limit]

    @staticmethod
    def _normalize(vector: list[float]) -> list[float]:
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0:
            raise ValueError("Embedding vectors must not be zero vectors")
        return [value / norm for value in vector]


class HybridIndex:
    """Fuse BM25 and dense cosine rankings using reciprocal-rank fusion."""

    def __init__(
        self,
        chunks: Iterable[KnowledgeChunk],
        document_embeddings: list[list[float]],
        *,
        rrf_k: int = 60,
        bm25_candidates: int | None = None,
        vector_candidates: int | None = None,
        chinese: str = "bigram",
        synonyms: bool = False,
        diagnostics: bool = False,
    ) -> None:
        if rrf_k < 0:
            raise ValueError("rrf_k must be nonnegative")
        if any(
            value is not None and value < 1
            for value in (bm25_candidates, vector_candidates)
        ):
            raise ValueError("Candidate limits must be positive")
        self._chunks = list(chunks)
        self._bm25 = BM25Index(self._chunks, chinese=chinese, synonyms=synonyms)
        self._dense = DenseVectorIndex(self._chunks, document_embeddings)
        self._rrf_k = rrf_k
        self._diagnostics = diagnostics
        self._bm25_candidates = bm25_candidates or max(len(self._chunks), 1)
        self._vector_candidates = vector_candidates or max(len(self._chunks), 1)

    def search_dense(
        self, query_embedding: list[float], *, limit: int, **filters
    ) -> list[SearchHit]:
        return self._dense.search(
            query_embedding, limit=min(limit, self._vector_candidates), **filters
        )

    def search(
        self,
        query: str,
        *,
        query_embedding: list[float],
        limit: int = 5,
        species: str | None = None,
        topic: str | None = None,
        source_id: str | None = None,
        trust_level: str | None = None,
    ) -> list[SearchHit]:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        filters = {
            "species": species,
            "topic": topic,
            "source_id": source_id,
            "trust_level": trust_level,
        }

        if exact_identifiers(query):
            return self._bm25.search(query, limit=limit, **filters)

        def search_bm25() -> list[SearchHit]:
            with trace_span("rag.bm25", candidate_limit=self._bm25_candidates):
                return self._bm25.search(
                    query,
                    limit=self._bm25_candidates,
                    **filters,
                )

        def search_dense() -> list[SearchHit]:
            with trace_span("rag.embedding", candidate_limit=self._vector_candidates):
                return self._dense.search(
                    query_embedding,
                    limit=self._vector_candidates,
                    **filters,
                )

        with ThreadPoolExecutor(max_workers=2) as executor:
            bm25_future = executor.submit(
                copy_context().run,
                search_bm25,
            )
            dense_future = executor.submit(
                copy_context().run,
                search_dense,
            )
            bm25_hits = bm25_future.result()
            dense_hits = dense_future.result()

        with trace_span(
            "rag.rrf",
            bm25_count=len(bm25_hits),
            embedding_count=len(dense_hits),
            rrf_k=self._rrf_k,
        ):
            fused = fuse_rankings((bm25_hits, dense_hits), self._rrf_k, limit)
            if self._diagnostics:
                log_event(
                    logger,
                    "knowledge_hybrid_ranked",
                    bm25=ranking_snapshot(bm25_hits),
                    dense=ranking_snapshot(dense_hits),
                    fused=ranking_snapshot(fused),
                )
            return fused


class SparseHybridIndex:
    """Experimental lexical fusion retained for offline comparison only."""

    def __init__(
        self,
        chunks: Iterable[KnowledgeChunk],
        *,
        rrf_k: int = 60,
        bm25_candidates: int | None = None,
        vector_candidates: int | None = None,
        chinese: str = "bigram",
        synonyms: bool = False,
    ) -> None:
        if rrf_k < 0:
            raise ValueError("rrf_k must be nonnegative")
        if any(
            value is not None and value < 1
            for value in (bm25_candidates, vector_candidates)
        ):
            raise ValueError("Candidate limits must be positive")
        chunk_rows = list(chunks)
        self._bm25 = BM25Index(chunk_rows, chinese=chinese, synonyms=synonyms)
        self._tfidf = SparseTfidfIndex(chunk_rows)
        self._rrf_k = rrf_k
        self._bm25_candidates = bm25_candidates or max(len(chunk_rows), 1)
        self._vector_candidates = vector_candidates or max(len(chunk_rows), 1)

    def search(
        self,
        query: str,
        *,
        limit: int = 5,
        species: str | None = None,
        topic: str | None = None,
        source_id: str | None = None,
        trust_level: str | None = None,
    ) -> list[SearchHit]:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        filters = {
            "species": species,
            "topic": topic,
            "source_id": source_id,
            "trust_level": trust_level,
        }
        if exact_identifiers(query):
            return self._bm25.search(query, limit=limit, **filters)
        bm25_hits = self._bm25.search(query, limit=self._bm25_candidates, **filters)
        tfidf_hits = self._tfidf.search(query, limit=self._vector_candidates, **filters)
        return fuse_rankings((bm25_hits, tfidf_hits), self._rrf_k, limit)


def fuse_rankings(
    rankings: tuple[list[SearchHit], ...], k: int, limit: int
) -> list[SearchHit]:
    fused: dict[str, tuple[KnowledgeChunk, float]] = {}
    for hits in rankings:
        unique = {hit.chunk.chunk_id: hit.chunk for hit in hits}
        for rank, (chunk_id, chunk) in enumerate(unique.items(), start=1):
            _, score = fused.get(chunk_id, (chunk, 0.0))
            fused[chunk_id] = (chunk, score + 1 / (k + rank))
    results = [SearchHit(chunk, score) for chunk, score in fused.values()]
    results.sort(key=lambda hit: (-hit.score, hit.chunk.chunk_id))
    return results[:limit]


def ranking_snapshot(hits: list[SearchHit]) -> list[dict]:
    return [
        {"chunk_id": hit.chunk.chunk_id, "rank": rank, "score": round(hit.score, 6)}
        for rank, hit in enumerate(hits[:20], start=1)
    ]
