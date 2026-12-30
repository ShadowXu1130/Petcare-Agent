"""Optional deterministic second-stage reranking for small local corpora."""

from __future__ import annotations

import math
from pathlib import Path
from threading import Lock

from backend.app.retrieval.search import SearchHit, tokenize


class LexicalReranker:
    """Rerank a fused candidate set with query coverage and original rank.

    This is deliberately a local baseline, not a cross-encoder. It provides a
    real second-stage boundary that can later be replaced by a model reranker.
    """

    def rerank(
        self, query: str, hits: list[SearchHit], *, limit: int
    ) -> list[SearchHit]:
        terms = set(tokenize(query))
        scored: list[tuple[float, SearchHit]] = []
        for rank, hit in enumerate(hits, start=1):
            passage_terms = set(
                tokenize(
                    " ".join(
                        (
                            hit.chunk.title,
                            " ".join(hit.chunk.heading_path),
                            hit.chunk.text,
                        )
                    )
                )
            )
            coverage = len(terms & passage_terms) / max(len(terms), 1)
            score = (0.65 * coverage) + (0.35 / rank)
            scored.append((score, hit))
        scored.sort(key=lambda item: (-item[0], item[1].chunk.chunk_id))
        return [hit for _, hit in scored[:limit]]


class LocalCrossEncoderReranker:
    """Score each query/passage pair with a locally installed cross-encoder."""

    def __init__(self, model_path: str) -> None:
        if not model_path or not Path(model_path).is_dir():
            raise ValueError("Cross-encoder reranking requires a local model directory")
        self.model_path = model_path
        self._model = None
        self._lock = Lock()

    def rerank(
        self, query: str, hits: list[SearchHit], *, limit: int
    ) -> list[SearchHit]:
        if not hits:
            return []
        try:
            from sentence_transformers import CrossEncoder

            pairs = [(query, f"{hit.chunk.title}\n{hit.chunk.text}") for hit in hits]
            with self._lock:
                if self._model is None:
                    self._model = CrossEncoder(
                        self.model_path, max_length=512, local_files_only=True
                    )
                scores = [
                    float(score)
                    for score in self._model.predict(
                        pairs, batch_size=8, show_progress_bar=False
                    )
                ]
        except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
            raise RuntimeError(
                "Local cross-encoder could not score the candidates"
            ) from exc
        if len(scores) != len(hits) or any(
            not math.isfinite(score) for score in scores
        ):
            raise RuntimeError("Local cross-encoder returned invalid scores")
        indices = sorted(range(len(hits)), key=lambda index: (-scores[index], index))
        return [hits[index] for index in indices[:limit]]
