"""Dependency-free TF-IDF vector retrieval over the shared token stream."""

import math
from collections import Counter
from typing import Iterable

from backend.app.retrieval.documents import KnowledgeChunk
from backend.app.retrieval.search import SearchHit, tokenize


class SparseTfidfIndex:
    """Cosine search over sparse TF-IDF vectors.

    This local lexical vector baseline needs no embedding service or model. It is
    useful as a second ranking signal beside BM25, but does not understand
    semantic similarity between unrelated words.
    """

    def __init__(self, chunks: Iterable[KnowledgeChunk]) -> None:
        self._chunks = list(chunks)
        seen_ids: set[str] = set()
        term_counts: list[Counter[str]] = []
        document_frequency: Counter[str] = Counter()
        for chunk in self._chunks:
            if chunk.chunk_id in seen_ids:
                raise ValueError(f"Duplicate chunk_id: {chunk.chunk_id}")
            seen_ids.add(chunk.chunk_id)
            terms = Counter(tokenize(f"{' '.join(chunk.heading_path)} {chunk.text}"))
            term_counts.append(terms)
            document_frequency.update(terms.keys())

        document_count = len(self._chunks)
        self._vectors: list[dict[str, float]] = []
        for terms in term_counts:
            vector = {
                term: (1 + math.log(frequency))
                * math.log1p(document_count / (1 + document_frequency[term]))
                for term, frequency in terms.items()
            }
            norm = math.sqrt(sum(weight * weight for weight in vector.values()))
            self._vectors.append(
                {term: weight / norm for term, weight in vector.items()} if norm else {}
            )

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
        terms = Counter(tokenize(query))
        if not terms or not self._chunks:
            return []

        document_count = len(self._chunks)
        query_vector = {
            term: (1 + math.log(frequency))
            * math.log1p(
                document_count / (1 + sum(term in vector for vector in self._vectors))
            )
            for term, frequency in terms.items()
        }
        query_norm = math.sqrt(sum(weight * weight for weight in query_vector.values()))
        if not query_norm:
            return []
        query_vector = {
            term: weight / query_norm for term, weight in query_vector.items()
        }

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
            score = sum(
                weight * vector.get(term, 0.0) for term, weight in query_vector.items()
            )
            if score > 0:
                hits.append(SearchHit(chunk=chunk, score=score))
        hits.sort(key=lambda hit: (-hit.score, hit.chunk.chunk_id))
        return hits[:limit]
