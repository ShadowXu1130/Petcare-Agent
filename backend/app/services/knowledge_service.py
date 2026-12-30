"""Household-scoped knowledge search orchestration."""

import hashlib
import hmac
import secrets
import json
import logging
import os
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path
from threading import RLock
from time import perf_counter

from sqlalchemy.exc import SQLAlchemyError

from backend.app.db.database import restricted_mcp_read
from backend.app.db.repositories.knowledge_repository import KnowledgeRepository
from backend.app.retrieval import (
    BM25Index,
    EmbeddingError,
    GeminiEmbeddingClient,
    HybridIndex,
    chunk_document,
    embedding_text,
)
from backend.app.retrieval.chunker import CHUNK_STRATEGIES
from backend.app.retrieval.documents import KnowledgeChunk, KnowledgeDocument
from backend.app.retrieval.content_security import inspect_external_content
from backend.app.retrieval.evidence_policy import approved_reviews, evidence_status
from backend.app.retrieval.search import SearchHit, exact_identifiers, tokenize
from backend.app.retrieval.hybrid import fuse_rankings, ranking_snapshot
from backend.app.retrieval.reranker import LexicalReranker, LocalCrossEncoderReranker
from backend.app.schemas.knowledge import KnowledgeSearchHit
from backend.app.observability.events import log_event
from backend.app.observability.tracing import trace_span

logger = logging.getLogger(__name__)
_TRACE_KEY = secrets.token_bytes(32)


def _corpus_digest(chunks: list[KnowledgeChunk]) -> str:
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(
            json.dumps(
                (
                    chunk.chunk_id,
                    chunk.source_id,
                    chunk.title,
                    chunk.source_type,
                    chunk.source_url,
                    chunk.topic,
                    chunk.species,
                    chunk.trust_level,
                    chunk.verified_at,
                    chunk.heading_path,
                    chunk.text,
                ),
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )
        digest.update(b"\0")
    return digest.hexdigest()


class KnowledgeService:
    def __init__(self, repository: KnowledgeRepository | None = None) -> None:
        self.repository = repository or KnowledgeRepository()
        mode = os.getenv("KNOWLEDGE_RETRIEVER", "bm25").strip().lower()
        if mode not in {"bm25", "hybrid"}:
            raise ValueError("KNOWLEDGE_RETRIEVER must be 'bm25' or 'hybrid'")
        self.retriever_mode = mode
        self.vector_backend = os.getenv("KNOWLEDGE_VECTOR_BACKEND", "memory")
        if self.vector_backend not in {"memory", "pgvector"}:
            raise ValueError("KNOWLEDGE_VECTOR_BACKEND must be memory or pgvector")
        self.rrf_k = int(os.getenv("KNOWLEDGE_RRF_K", "60"))
        self.bm25_candidates = int(os.getenv("KNOWLEDGE_BM25_CANDIDATES", "0"))
        self.vector_candidates = int(os.getenv("KNOWLEDGE_VECTOR_CANDIDATES", "0"))
        if min(self.rrf_k, self.bm25_candidates, self.vector_candidates) < 0:
            raise ValueError("RRF constant and candidate limits must be nonnegative")
        self.synonyms = os.getenv("KNOWLEDGE_SYNONYM_EXPANSION") == "1"
        self.trusted_domains = tuple(
            domain.strip().lower().rstrip(".")
            for domain in os.getenv("KNOWLEDGE_TRUSTED_DOMAINS", "").split(",")
            if domain.strip()
        )
        self.trusted_reviews = approved_reviews(
            os.getenv("KNOWLEDGE_TRUSTED_DOCUMENT_REVIEWS", "")
        )
        self.max_source_age = int(os.getenv("KNOWLEDGE_MAX_SOURCE_AGE_DAYS", "730"))
        if self.max_source_age < 1:
            raise ValueError("Source age limit must be positive")
        self.retrieval_diagnostics = os.getenv("KNOWLEDGE_RETRIEVAL_DIAGNOSTICS") == "1"
        self.query_expansion = os.getenv("KNOWLEDGE_QUERY_EXPANSION", "1") == "1"
        self.hyde_enabled = os.getenv("KNOWLEDGE_HYDE") == "1"
        self.reranker_mode = os.getenv("KNOWLEDGE_RERANKER", "none").strip().lower()
        if self.reranker_mode not in {"none", "lexical", "cross-encoder"}:
            raise ValueError(
                "KNOWLEDGE_RERANKER must be none, lexical or cross-encoder"
            )
        self.reranker = None
        if self.reranker_mode == "lexical":
            self.reranker = LexicalReranker()
        elif self.reranker_mode == "cross-encoder":
            self.reranker = LocalCrossEncoderReranker(
                os.getenv("KNOWLEDGE_RERANK_MODEL_PATH", "")
            )
        self.rerank_candidates = int(os.getenv("KNOWLEDGE_RERANK_CANDIDATES", "20"))
        if not 1 <= self.rerank_candidates <= 80:
            raise ValueError("Rerank candidate limit must be between 1 and 80")
        self.chunk_strategy = os.getenv("KNOWLEDGE_CHUNK_STRATEGY", "header")
        if self.chunk_strategy not in CHUNK_STRATEGIES:
            raise ValueError(f"Unknown chunk strategy: {self.chunk_strategy}")
        self.chinese_tokenizer = os.getenv("KNOWLEDGE_CHINESE_TOKENIZER", "bigram")
        tokenize("", chinese=self.chinese_tokenizer)
        mmr = os.getenv("KNOWLEDGE_MMR_LAMBDA")
        self.mmr_lambda = float(mmr) if mmr else None
        if self.mmr_lambda is not None and not 0 < self.mmr_lambda <= 1:
            raise ValueError("KNOWLEDGE_MMR_LAMBDA must be within (0, 1]")
        self.semantic_embeddings = os.getenv("KNOWLEDGE_SEMANTIC_EMBEDDINGS", "local")
        if self.semantic_embeddings not in {"local", "gemini"}:
            raise ValueError("KNOWLEDGE_SEMANTIC_EMBEDDINGS must be local or gemini")
        self.chunk_chars = int(os.getenv("KNOWLEDGE_CHUNK_CHARS", "900"))
        self.overlap_chars = int(os.getenv("KNOWLEDGE_OVERLAP_CHARS", "120"))
        if not 0 <= self.overlap_chars < self.chunk_chars <= 4000:
            raise ValueError("Invalid knowledge chunk or overlap size")
        self._embedding_client: GeminiEmbeddingClient | None = None
        self._embedding_cache: OrderedDict[str, list[float]] = OrderedDict()
        self._query_embedding_cache: OrderedDict[str, list[float]] = OrderedDict()
        self._bm25_index_cache: OrderedDict[tuple[str, str], BM25Index] = OrderedDict()
        self._hybrid_index_cache: OrderedDict[tuple[str, str, str], HybridIndex] = (
            OrderedDict()
        )
        self._cache_lock = RLock()
        self._embedding_cache_size = 4096
        self._query_embedding_cache_size = 256
        self._bm25_index_cache_size = 8
        self._hybrid_index_cache_size = 8

    def ingest_document(
        self,
        *,
        household_id: str,
        source_id: str,
        title: str,
        source_type: str,
        source_url: str | None,
        topic: str,
        species: str | None,
        trust_level: str,
        verified_at: str | None,
        content: str,
    ) -> int:
        """Chunk and atomically upsert one household-owned text document."""

        normalized_content = content.strip()
        if not normalized_content:
            raise ValueError("Document content must not be blank")
        document = KnowledgeDocument(
            source_id=source_id,
            title=title,
            source_type=source_type,
            source_url=source_url,
            topic=topic,
            species=species,
            trust_level=trust_level,
            verified_at=verified_at,
            content=normalized_content,
            path=Path("<api-upload>"),
        )
        return self.ingest_source(household_id=household_id, document=document)

    def ingest_source(self, *, household_id: str, document: KnowledgeDocument) -> int:
        content = document.content.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not content:
            raise ValueError("Document content must not be blank")
        document = replace(document, content=content)
        inspection = inspect_external_content(document.content)
        chunks = [] if inspection.suspicious else self._chunk(document)
        self.repository.replace_document(
            household_id=household_id,
            document=document,
            chunks=chunks,
            ingestion_status=("quarantined" if inspection.suspicious else "active"),
            security_flags=inspection.flags,
        )
        self._evict_household_retrieval_indexes(household_id)
        self._evict_stale_document_embeddings(household_id, set())
        return len(chunks)

    def _chunk(self, document: KnowledgeDocument) -> list[KnowledgeChunk]:
        embed = None
        if self.chunk_strategy == "semantic" and self.semantic_embeddings == "gemini":
            embed = GeminiEmbeddingClient.from_environment().embed
        return chunk_document(
            document,
            max_chars=self.chunk_chars,
            overlap_chars=self.overlap_chars,
            strategy=self.chunk_strategy,
            embed=embed,
        )

    def review_document(
        self, *, household_id: str, source_id: str, approve: bool
    ) -> dict[str, object]:
        stored = self.repository.get_document(
            household_id=household_id, source_id=source_id
        )
        if stored is None or stored["ingestion_status"] != "quarantined":
            raise ValueError("Quarantined knowledge document not found")
        document = KnowledgeDocument(
            source_id=str(stored["source_id"]),
            title=str(stored["title"]),
            source_type=str(stored["source_type"]),
            source_url=(str(stored["source_url"]) if stored["source_url"] else None),
            topic=str(stored["topic"]),
            species=(str(stored["species"]) if stored["species"] else None),
            trust_level=str(stored["trust_level"]),
            verified_at=(str(stored["verified_at"]) if stored["verified_at"] else None),
            content=str(stored["content"]),
            path=Path("<reviewed-upload>"),
        )
        chunks = self._chunk(document) if approve else []
        status = "active" if approve else "rejected"
        if not self.repository.review_document(
            household_id=household_id,
            source_id=source_id,
            status=status,
            chunks=chunks,
        ):
            raise ValueError("Quarantined knowledge document not found")
        self._evict_household_retrieval_indexes(household_id)
        return {"source_id": source_id, "status": status, "chunk_count": len(chunks)}

    def list_documents(self, *, household_id: str) -> list[dict[str, object]]:
        """Return source metadata for one household, without document contents."""

        return self.repository.list_documents(household_id=household_id)

    def delete_document(self, *, household_id: str, source_id: str) -> bool:
        """Delete one household source and clear its cached retrieval material."""

        deleted = self.repository.delete_document(
            household_id=household_id,
            source_id=source_id,
        )
        if deleted:
            self._evict_household_retrieval_indexes(household_id)
            self._evict_stale_document_embeddings(household_id, set())
        return deleted

    def search(
        self,
        *,
        household_id: str,
        query: str,
        limit: int = 5,
        species: str | None = None,
        topic: str | None = None,
        source_id: str | None = None,
        trust_level: str | None = None,
        bm25_only: bool = False,
        query_variants: list[str] | None = None,
        hypothetical_passage: str | None = None,
    ) -> list[KnowledgeSearchHit]:
        search_started_at = perf_counter()
        chunks = self.repository.list_chunks(household_id=household_id)
        corpus_count = len(chunks)
        source_quality = {}
        exclusions: dict[str, int] = {}
        eligible_chunks = []
        for chunk in chunks:
            reason, authority, freshness = self._source_status(query, chunk)
            if reason:
                exclusions[reason] = exclusions.get(reason, 0) + 1
            else:
                eligible_chunks.append(chunk)
                source_quality[chunk.chunk_id] = (authority, freshness)
        chunks = eligible_chunks
        use_hybrid = (
            self.retriever_mode == "hybrid"
            and not bm25_only
            and not exact_identifiers(query)
        )
        if use_hybrid and not corpus_count:
            self._evict_stale_document_embeddings(household_id, set())
            self._evict_household_hybrid_indexes(household_id)
        retrieval_mode = "bm25"
        filters = {
            "limit": min(80, limit * 4),
            "species": species,
            "topic": topic,
            "source_id": source_id,
            "trust_level": trust_level,
        }
        active_filters = {
            field: value
            for field, value in filters.items()
            if value and field != "limit"
        }
        queries = [query]
        if self.query_expansion and not exact_identifiers(query):
            seen = {" ".join(query.casefold().split())}
            for variant in (query_variants or [])[:2]:
                normalized = " ".join(variant.casefold().split())
                if (
                    normalized
                    and normalized not in seen
                    and not exact_identifiers(variant)
                ):
                    queries.append(variant[:500])
                    seen.add(normalized)

        stages = {}

        with trace_span(
            "rag.retrieval",
            configured_mode=self.retriever_mode,
            chunk_count=len(chunks),
            query_count=len(queries),
        ):
            rankings = []
            for search_query in queries:
                if use_hybrid and chunks:
                    try:
                        rankings.append(
                            self._hybrid_search(
                                chunks,
                                household_id=household_id,
                                query=search_query,
                                filters=filters,
                            )
                        )
                        retrieval_mode = "hybrid"
                        continue
                    except EmbeddingError:
                        logger.warning(
                            "Semantic retrieval failed; using BM25 for this request."
                        )
                        use_hybrid = False
                        retrieval_mode = "bm25_fallback"
                rankings.append(
                    self._bm25_search(
                        chunks,
                        household_id=household_id,
                        query=search_query,
                        filters=filters,
                    )
                )
            if (
                use_hybrid
                and chunks
                and self.hyde_enabled
                and hypothetical_passage
                and hypothetical_passage.strip()
            ):
                try:
                    rankings.append(
                        self._hybrid_search(
                            chunks,
                            household_id=household_id,
                            query=query,
                            filters=filters,
                            hypothetical_passage=hypothetical_passage[:600],
                        )
                    )
                except EmbeddingError:
                    logger.warning(
                        "Hypothetical passage embedding failed; keeping query results."
                    )

            hits = (
                rankings[0]
                if len(rankings) == 1
                else fuse_rankings(tuple(rankings), self.rrf_k, filters["limit"])
            )
            candidate_count = len(hits)
            if self.retrieval_diagnostics:
                stages["query_rankings"] = [
                    ranking_snapshot(ranking) for ranking in rankings
                ]
                stages["fused"] = ranking_snapshot(hits)
            hits = self._unique_hits(hits, len(hits))
            if self.reranker and hits:
                rerank_count = min(len(hits), self.rerank_candidates)
                with trace_span("rag.rerank", candidate_count=rerank_count):
                    try:
                        reranked = self.reranker.rerank(
                            query, hits[:rerank_count], limit=rerank_count
                        )
                    except (ValueError, RuntimeError):
                        logger.warning("Reranking failed; keeping retrieval order.")
                    else:
                        hits = reranked + hits[rerank_count:]
                        retrieval_mode += f"+{self.reranker_mode}_rerank"
        if any(source_quality[hit.chunk.chunk_id][0] for hit in hits):
            positions = {
                hit.chunk.chunk_id: rank for rank, hit in enumerate(hits, start=1)
            }
            hits.sort(
                key=lambda hit: (
                    -1 / positions[hit.chunk.chunk_id]
                    - 0.03 * source_quality[hit.chunk.chunk_id][0]
                    - 0.02 * source_quality[hit.chunk.chunk_id][1],
                    positions[hit.chunk.chunk_id],
                )
            )
        hits = (
            self._diverse_hits(hits, limit, self.mmr_lambda)
            if self.mmr_lambda is not None
            else hits[:limit]
        )
        if self.retrieval_diagnostics:
            stages["final"] = ranking_snapshot(hits)
            log_event(
                logger,
                "knowledge_retrieval_diagnostics",
                query_fingerprints=[
                    hmac.new(_TRACE_KEY, part.encode(), "sha256").hexdigest()
                    for part in queries
                ],
                active_filters=sorted(active_filters),
                metadata_eligible_count=sum(
                    all(
                        getattr(chunk, field) == value
                        for field, value in active_filters.items()
                    )
                    for chunk in chunks
                ),
                exclusions=exclusions,
                eligible_corpus_sha256=_corpus_digest(
                    sorted(chunks, key=lambda chunk: chunk.chunk_id)
                ),
                stages=stages,
            )
        log_event(
            logger,
            "knowledge_retrieval",
            mode=retrieval_mode,
            chunk_count=len(chunks),
            corpus_count=corpus_count,
            exclusions=exclusions,
            candidate_count=candidate_count,
            query_count=len(queries),
            result_count=len(hits),
            source_ids=[hit.chunk.source_id for hit in hits],
            duration_ms=round((perf_counter() - search_started_at) * 1000, 2),
        )
        return self._format_hits(hits)

    def _source_status(
        self, query: str, chunk: KnowledgeChunk
    ) -> tuple[str | None, int, float]:
        return evidence_status(
            query=query,
            source_type=chunk.source_type,
            title=chunk.title,
            text=chunk.text,
            source_url=chunk.source_url,
            trust_level=chunk.trust_level,
            verified_at=chunk.verified_at,
            trusted_domains=self.trusted_domains,
            max_age_days=self.max_source_age,
            document_digest=chunk.metadata.get("document_sha256"),
            trusted_reviews=self.trusted_reviews,
        )

    @staticmethod
    def _unique_hits(hits: list[SearchHit], limit: int) -> list[SearchHit]:
        selected = []
        seen = set()
        for hit in hits:
            chunk = hit.chunk
            key = (chunk.source_id, chunk.heading_path, " ".join(chunk.text.split()))
            if key in seen or any(
                chunk.source_id == existing.chunk.source_id
                and chunk.heading_path == existing.chunk.heading_path
                and key[2] in " ".join(existing.chunk.text.split())
                for existing in selected
            ):
                continue
            seen.add(key)
            selected.append(hit)
            if len(selected) == limit:
                break
        return selected

    @staticmethod
    def _diverse_hits(
        hits: list[SearchHit], limit: int, weight: float
    ) -> list[SearchHit]:
        terms = [set(tokenize(hit.chunk.text)) for hit in hits]
        penalties = [0.0] * len(hits)
        remaining = list(range(len(hits)))
        selected = []
        while remaining and len(selected) < limit:
            best = max(
                remaining,
                key=lambda index: (
                    weight / (index + 1) - (1 - weight) * penalties[index]
                ),
            )
            selected.append(hits[best])
            remaining.remove(best)
            for index in remaining:
                union = terms[best] | terms[index]
                similarity = (
                    len(terms[best] & terms[index]) / len(union) if union else 0.0
                )
                penalties[index] = max(penalties[index], similarity)
        return selected

    def get_source(
        self, *, household_id: str, source_id: str, query: str | None = None
    ) -> dict[str, object]:
        limit = 20
        chunks = self.repository.list_chunks(
            household_id=household_id, source_id=source_id
        )
        chunks = [
            chunk
            for chunk in chunks
            if self._source_status(query or "", chunk)[0] is None
        ]
        chunks.sort(
            key=lambda chunk: (chunk.metadata.get("ordinal", 0), chunk.chunk_id)
        )
        if query and (
            len(chunks) > 6 or sum(len(chunk.text) for chunk in chunks) > 3600
        ):
            hits = self.search(
                household_id=household_id,
                source_id=source_id,
                query=query,
                limit=4,
                bm25_only=True,
            )
            if hits and hits[0].chunk_metadata:
                matched = {hit.chunk_id for hit in hits}
                neighbors = {
                    hits[0].chunk_metadata.get("previous_chunk_id"),
                    hits[0].chunk_metadata.get("next_chunk_id"),
                } - {None}
                if companion := next(
                    (
                        chunk
                        for chunk in chunks
                        if chunk.chunk_id in neighbors
                        and chunk.metadata.get("document_sha256")
                        == hits[0].chunk_metadata.get("document_sha256")
                        and chunk.chunk_id not in matched
                        and len(chunk.text) <= 900
                    ),
                    None,
                ):
                    metadata = companion.metadata
                    anchor = hits[0].chunk_metadata
                    start, end = metadata["start_offset"], metadata["end_offset"]
                    if end > anchor["start_offset"] and start < anchor["end_offset"]:
                        if start < anchor["start_offset"]:
                            end = anchor["start_offset"]
                        else:
                            start = anchor["end_offset"]
                        companion = replace(
                            companion,
                            text=companion.text[
                                start - metadata["start_offset"] : end
                                - metadata["start_offset"]
                            ],
                            metadata={
                                **metadata,
                                "excerpt_start_offset": start,
                                "excerpt_end_offset": end,
                            },
                        )
                    if companion.text.strip():
                        hits.extend(
                            self._format_hits([SearchHit(chunk=companion, score=0.0)])
                        )
            return {
                "results": [hit.model_dump(mode="json") for hit in hits],
                "truncated": True,
            }
        hits = self._format_hits(
            [SearchHit(chunk=chunk, score=0.0) for chunk in chunks[:limit]]
        )
        return {
            "results": [hit.model_dump(mode="json") for hit in hits],
            "truncated": len(chunks) > limit,
        }

    def _format_hits(self, hits: list[SearchHit]) -> list[KnowledgeSearchHit]:
        return [
            KnowledgeSearchHit(
                chunk_id=hit.chunk.chunk_id,
                chunk_metadata=hit.chunk.metadata,
                citation=hit.citation,
                source_id=hit.chunk.source_id,
                source_url=hit.chunk.source_url,
                source_type=hit.chunk.source_type,
                trust_level=hit.chunk.trust_level,
                verified_at=(
                    review.isoformat()
                    if (
                        review := self.trusted_reviews.get(
                            hit.chunk.metadata.get("document_sha256")
                        )
                    )
                    else hit.chunk.verified_at
                ),
                topic=hit.chunk.topic,
                species=hit.chunk.species,
                heading_path=list(hit.chunk.heading_path),
                score=round(hit.score, 6),
                text=hit.chunk.text,
            )
            for hit in hits
        ]

    def _bm25_search(
        self,
        chunks: list[KnowledgeChunk],
        *,
        household_id: str,
        query: str,
        filters: dict[str, str | int | None],
    ) -> list[SearchHit]:
        cache_key = (household_id, _corpus_digest(chunks))
        with self._cache_lock:
            index = self._bm25_index_cache.get(cache_key)
            cache_hit = index is not None
            if index is None:
                stale_keys = [
                    key for key in self._bm25_index_cache if key[0] == household_id
                ]
                for stale_key in stale_keys:
                    del self._bm25_index_cache[stale_key]
                index = BM25Index(
                    chunks, chinese=self.chinese_tokenizer, synonyms=self.synonyms
                )
                self._bm25_index_cache[cache_key] = index
                while len(self._bm25_index_cache) > self._bm25_index_cache_size:
                    self._bm25_index_cache.popitem(last=False)
            else:
                self._bm25_index_cache.move_to_end(cache_key)

        logger.info("BM25 index cache status hit=%s chunks=%d", cache_hit, len(chunks))
        return index.search(query, **filters)

    def _evict_stale_document_embeddings(
        self, household_id: str, active_keys: set[str]
    ) -> int:
        household_prefix = f"{household_id}|"
        with self._cache_lock:
            stale_keys = [
                key
                for key in self._embedding_cache
                if key.startswith(household_prefix) and key not in active_keys
            ]
            for key in stale_keys:
                del self._embedding_cache[key]
        if stale_keys:
            logger.info(
                "Stale knowledge document embeddings evicted count=%d",
                len(stale_keys),
            )
        return len(stale_keys)

    def _evict_household_hybrid_indexes(self, household_id: str) -> int:
        with self._cache_lock:
            stale_keys = [
                key for key in self._hybrid_index_cache if key[0] == household_id
            ]
            for key in stale_keys:
                del self._hybrid_index_cache[key]
        if stale_keys:
            logger.info("Household hybrid indexes evicted count=%d", len(stale_keys))
        return len(stale_keys)

    def _evict_household_retrieval_indexes(self, household_id: str) -> int:
        with self._cache_lock:
            stale_keys = [
                key for key in self._bm25_index_cache if key[0] == household_id
            ]
            for key in stale_keys:
                del self._bm25_index_cache[key]
        self._evict_household_hybrid_indexes(household_id)
        if stale_keys:
            logger.info("Household BM25 indexes evicted count=%d", len(stale_keys))
        return len(stale_keys)

    def _hybrid_search(
        self,
        chunks: list[KnowledgeChunk],
        *,
        household_id: str,
        query: str,
        filters: dict[str, str | int | None],
        hypothetical_passage: str | None = None,
    ) -> list[SearchHit]:
        client = self._embedding_client
        if client is None:
            client = GeminiEmbeddingClient.from_environment()
            self._embedding_client = client

        keys_and_texts: list[tuple[str, str]] = []
        digests_by_chunk: dict[str, str] = {}
        for chunk in chunks:
            text = embedding_text(chunk)
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            digests_by_chunk[chunk.chunk_id] = digest
            cache_key = "|".join((household_id, client.model, chunk.chunk_id, digest))
            keys_and_texts.append((cache_key, text))

        self._evict_stale_document_embeddings(
            household_id, {key for key, _ in keys_and_texts}
        )

        with self._cache_lock:
            persisted = self.repository.load_embeddings(
                household_id=household_id,
                model=client.model,
                digests=digests_by_chunk,
            )
            for chunk, (key, _) in zip(chunks, keys_and_texts, strict=True):
                if key not in self._embedding_cache and chunk.chunk_id in persisted:
                    self._embedding_cache[key] = persisted[chunk.chunk_id]
            missing = [
                (key, text)
                for key, text in keys_and_texts
                if key not in self._embedding_cache
            ]
            if missing:
                embedding_started_at = perf_counter()
                vectors = client.embed([text for _, text in missing])
                logger.info(
                    "Knowledge document embedding completed items=%d elapsed_ms=%.1f",
                    len(missing),
                    (perf_counter() - embedding_started_at) * 1000,
                )
                for (key, _), vector in zip(missing, vectors, strict=True):
                    self._embedding_cache[key] = vector
                    self._embedding_cache.move_to_end(key)
                if not restricted_mcp_read():
                    missing_by_key = dict(missing)
                    chunk_by_key = {
                        key: chunk
                        for chunk, (key, _) in zip(chunks, keys_and_texts, strict=True)
                    }
                    self.repository.store_embeddings(
                        household_id=household_id,
                        model=client.model,
                        rows=[
                            (
                                chunk_by_key[key].chunk_id,
                                hashlib.sha256(
                                    missing_by_key[key].encode("utf-8")
                                ).hexdigest(),
                                vector,
                            )
                            for (key, _), vector in zip(missing, vectors, strict=True)
                        ],
                    )
            document_vectors = []
            for key, _ in keys_and_texts:
                vector = self._embedding_cache[key]
                self._embedding_cache.move_to_end(key)
                document_vectors.append(vector)

            while len(self._embedding_cache) > self._embedding_cache_size:
                self._embedding_cache.popitem(last=False)

        embedding_input = hypothetical_passage or query
        query_digest = hashlib.sha256(embedding_input.encode("utf-8")).hexdigest()
        query_cache_key = "|".join((household_id, client.model, query_digest))
        with self._cache_lock:
            query_vector = self._query_embedding_cache.get(query_cache_key)
            query_cache_hit = query_vector is not None
            if query_vector is None:
                embedding_started_at = perf_counter()
                query_vector = client.embed([embedding_input])[0]
                logger.info(
                    "Knowledge query embedding completed elapsed_ms=%.1f",
                    (perf_counter() - embedding_started_at) * 1000,
                )
                self._query_embedding_cache[query_cache_key] = query_vector
                while (
                    len(self._query_embedding_cache) > self._query_embedding_cache_size
                ):
                    self._query_embedding_cache.popitem(last=False)
            else:
                self._query_embedding_cache.move_to_end(query_cache_key)

        logger.info(
            "Knowledge embedding cache status document_hits=%d document_misses=%d query_hit=%s",
            len(keys_and_texts) - len(missing),
            len(missing),
            query_cache_hit,
        )

        if self.vector_backend == "pgvector":
            eligible = {
                chunk.chunk_id: chunk
                for chunk in chunks
                if all(
                    filters.get(field) is None
                    or filters[field] == getattr(chunk, field)
                    for field in ("species", "topic", "source_id", "trust_level")
                )
            }
            depth = self.vector_candidates or len(chunks)
            if hypothetical_passage:
                depth = min(depth, filters["limit"])
            try:
                neighbors = self.repository.pgvector_neighbors(
                    household_id=household_id,
                    model=client.model,
                    digests={key: digests_by_chunk[key] for key in eligible},
                    query_vector=query_vector,
                    limit=depth,
                )
            except (SQLAlchemyError, ValueError):
                neighbors = None
            if neighbors is not None:
                dense_hits = [
                    SearchHit(eligible[key], score) for key, score in neighbors
                ]
                if self.retrieval_diagnostics:
                    log_event(
                        logger,
                        "knowledge_vector_ranked",
                        backend="pgvector",
                        hits=ranking_snapshot(dense_hits),
                    )
                if hypothetical_passage:
                    return dense_hits
                lexical = self._bm25_search(
                    chunks,
                    household_id=household_id,
                    query=query,
                    filters={**filters, "limit": self.bm25_candidates or len(chunks)},
                )
                return fuse_rankings(
                    (lexical, dense_hits), self.rrf_k, filters["limit"]
                )
            logger.info(
                "pgvector unavailable for this search; using in-process cosine ranking."
            )

        with self._cache_lock:
            index_cache_key = (household_id, client.model, _corpus_digest(chunks))
            index = self._hybrid_index_cache.get(index_cache_key)
            if index is None:
                stale_keys = [
                    key
                    for key in self._hybrid_index_cache
                    if key[:2] == (household_id, client.model)
                ]
                for stale_key in stale_keys:
                    del self._hybrid_index_cache[stale_key]
                index = HybridIndex(
                    chunks,
                    document_vectors,
                    chinese=self.chinese_tokenizer,
                    synonyms=self.synonyms,
                    rrf_k=self.rrf_k,
                    bm25_candidates=self.bm25_candidates or None,
                    vector_candidates=self.vector_candidates or None,
                    diagnostics=self.retrieval_diagnostics,
                )
                self._hybrid_index_cache[index_cache_key] = index
                while len(self._hybrid_index_cache) > self._hybrid_index_cache_size:
                    self._hybrid_index_cache.popitem(last=False)
            else:
                self._hybrid_index_cache.move_to_end(index_cache_key)

        if hypothetical_passage:
            return index.search_dense(query_vector, **filters)
        return index.search(query, query_embedding=query_vector, **filters)
