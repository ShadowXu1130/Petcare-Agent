"""Measure local knowledge retrieval against synthetic relevance judgments."""

import argparse
from time import perf_counter, process_time
import json
import math
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.retrieval import (
    BM25Index,
    EmbeddingError,
    GeminiEmbeddingClient,
    HybridIndex,
    SparseHybridIndex,
    chunk_document,
    embedding_text,
    load_markdown_documents,
)

from backend.app.retrieval.hybrid import DenseVectorIndex
from backend.app.retrieval import embedding_client
from backend.app.retrieval.reranker import LexicalReranker, LocalCrossEncoderReranker

DEFAULT_DATASET = PROJECT_ROOT / "evals" / "datasets" / "retrieval_v1.jsonl"
DEFAULT_SOURCES = PROJECT_ROOT / "evals" / "fixtures" / "retrieval_sources"


def _load_cases(path: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), 1
    ):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_number}: invalid JSON") from exc
        if not isinstance(case, dict):
            raise ValueError(f"{path}:{line_number}: each case must be an object")
        case_id = case.get("id")
        query = case.get("query")
        relevant = case.get("relevant_source_ids")
        graded = case.get("relevance")
        filters = case.get("filters", {})
        if not isinstance(case_id, str) or not case_id.strip():
            raise ValueError(f"{path}:{line_number}: id must be a non-empty string")
        if case_id in seen_ids:
            raise ValueError(f"{path}:{line_number}: duplicate id {case_id!r}")
        if not isinstance(query, str) or not query.strip():
            raise ValueError(f"{path}:{line_number}: query must be non-empty")
        if graded is not None:
            if not isinstance(graded, dict) or any(
                not isinstance(key, str) or not isinstance(value, int) or value < 0
                for key, value in graded.items()
            ):
                raise ValueError(
                    f"{path}:{line_number}: relevance must map IDs to grades"
                )
            relevant = [key for key, value in graded.items() if value > 0]
            case["relevant_source_ids"] = relevant
        if not isinstance(relevant, list) or any(
            not isinstance(item, str) for item in relevant
        ):
            raise ValueError(
                f"{path}:{line_number}: relevant_source_ids must be a list of strings"
            )
        if len(relevant) != len(set(relevant)):
            raise ValueError(
                f"{path}:{line_number}: relevance labels contain duplicates"
            )
        if not isinstance(filters, dict) or any(
            key not in {"species", "topic", "source_id", "trust_level"}
            or not isinstance(value, str)
            for key, value in filters.items()
        ):
            raise ValueError(f"{path}:{line_number}: invalid filters")
        case["filters"] = filters
        seen_ids.add(case_id)
        cases.append(case)
    if not cases:
        raise ValueError(f"{path}: dataset contains no cases")
    return cases


def evaluate(
    cases: list[dict[str, Any]],
    *,
    index: Any,
    k: int,
    retriever_name: str,
    query_embeddings: dict[str, list[float]] | None = None,
    reranker: LexicalReranker | LocalCrossEncoderReranker | None = None,
    candidate_depth: int | None = None,
) -> dict[str, Any]:
    if k < 1:
        raise ValueError("k must be at least 1")

    depth = candidate_depth or k
    if depth < k:
        raise ValueError("Candidate depth must be at least the final top-k")
    totals = {"precision": 0.0, "recall": 0.0, "mrr": 0.0, "ndcg": 0.0, "hit_rate": 0.0}
    answerable_totals = dict.fromkeys(totals, 0.0)
    answerable_count = 0
    unanswerable_count = 0
    correct_abstentions = 0
    results: list[dict[str, Any]] = []
    rerank_seconds = 0.0
    rerank_cpu_seconds = 0.0
    for case in cases:
        relevant = set(case["relevant_source_ids"])
        filters = case["filters"]
        if query_embeddings is None:
            hits = index.search(case["query"], limit=depth, **filters)
        elif isinstance(index, DenseVectorIndex):
            hits = index.search(query_embeddings[case["id"]], limit=depth, **filters)
        else:
            hits = index.search(
                case["query"],
                query_embedding=query_embeddings[case["id"]],
                limit=depth,
                **filters,
            )
        candidate_sources = list(dict.fromkeys(hit.chunk.source_id for hit in hits))
        if reranker:
            wall_started = perf_counter()
            cpu_started = process_time()
            hits = reranker.rerank(case["query"], hits, limit=k)
            rerank_cpu_seconds += process_time() - cpu_started
            rerank_seconds += perf_counter() - wall_started
        else:
            hits = hits[:k]
        # Relevance is labeled per source, so count each source only at its first
        # ranked passage even when a document contributes several chunks.
        ranked_sources = list(dict.fromkeys(hit.chunk.source_id for hit in hits))
        relevant_ranks = [
            rank
            for rank, source_id in enumerate(ranked_sources, 1)
            if source_id in relevant
        ]
        found = len(set(ranked_sources) & relevant)
        precision = found / k
        recall = (
            found / len(relevant) if relevant else 1.0 if not ranked_sources else 0.0
        )
        reciprocal_rank = 1 / relevant_ranks[0] if relevant_ranks else 0.0
        grades = case.get("relevance") or {source_id: 1 for source_id in relevant}
        dcg = sum(
            (2 ** grades.get(source_id, 0) - 1) / math.log2(rank + 1)
            for rank, source_id in enumerate(ranked_sources[:k], start=1)
        )
        ideal_grades = sorted(grades.values(), reverse=True)[:k]
        ideal_dcg = sum(
            (2**grade - 1) / math.log2(rank + 1)
            for rank, grade in enumerate(ideal_grades, start=1)
        )
        ndcg = dcg / ideal_dcg if ideal_dcg else 1.0 if not ranked_sources else 0.0
        hit_rate = float(bool(relevant_ranks))
        metrics = {
            "precision_at_k": precision,
            "recall_at_k": recall,
            "reciprocal_rank": reciprocal_rank,
            "ndcg_at_k": ndcg,
            "hit_at_k": hit_rate,
        }
        for key, value in zip(
            totals, (precision, recall, reciprocal_rank, ndcg, hit_rate), strict=True
        ):
            totals[key] += value
            if relevant:
                answerable_totals[key] += value
        if relevant:
            answerable_count += 1
        else:
            unanswerable_count += 1
            correct_abstentions += int(not ranked_sources)
        results.append(
            {
                "id": case["id"],
                "query_type": case.get("query_type"),
                "relevant_source_ids": sorted(relevant),
                "retrieved_source_ids": ranked_sources,
                "candidate_recall": len(set(candidate_sources) & relevant)
                / len(relevant)
                if relevant
                else None,
                **metrics,
            }
        )

    count = len(cases)
    answerable_divisor = answerable_count or 1
    return {
        "retriever": retriever_name,
        "rerank_wall_ms": round(rerank_seconds * 1000, 3),
        "rerank_cpu_ms": round(rerank_cpu_seconds * 1000, 3),
        "candidate_depth": depth,
        "candidate_recall": sum(item["candidate_recall"] or 0 for item in results)
        / answerable_divisor,
        "k": k,
        "case_count": count,
        "metrics": {
            "precision_at_k": totals["precision"] / count,
            "recall_at_k": totals["recall"] / count,
            "mrr": totals["mrr"] / count,
            "ndcg_at_k": totals["ndcg"] / count,
            "hit_rate_at_k": totals["hit_rate"] / count,
        },
        "answerable": {
            "case_count": answerable_count,
            "metrics": {
                "precision_at_k": answerable_totals["precision"] / answerable_divisor,
                "recall_at_k": answerable_totals["recall"] / answerable_divisor,
                "mrr": answerable_totals["mrr"] / answerable_divisor,
                "ndcg_at_k": answerable_totals["ndcg"] / answerable_divisor,
                "hit_rate_at_k": answerable_totals["hit_rate"] / answerable_divisor,
            },
        },
        "unanswerable": {
            "case_count": unanswerable_count,
            "correct_abstentions": correct_abstentions,
            "correct_abstention_rate": (
                correct_abstentions / unanswerable_count if unanswerable_count else None
            ),
            "false_evidence_rate": (
                1 - (correct_abstentions / unanswerable_count)
                if unanswerable_count
                else None
            ),
        },
        "cases": results,
    }


from backend.app.retrieval.chunker import CHUNK_STRATEGIES
from backend.app.retrieval.search import CHINESE_TOKENIZERS


def measured_embeddings(
    client: GeminiEmbeddingClient, texts: list[str]
) -> tuple[list, dict]:
    request = embedding_client.bounded_json
    reported = []
    attempts = 0

    def capture(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        response = request(*args, **kwargs)
        usage = response.get("usage") if isinstance(response, dict) else None
        if isinstance(usage, dict):
            tokens = usage.get("prompt_tokens", usage.get("total_tokens"))
            if type(tokens) is int and tokens >= 0:
                reported.append(tokens)
        return response

    started = perf_counter()
    with patch.object(embedding_client, "bounded_json", capture):
        vectors = client.embed(texts)
    return vectors, {
        "batch_requests": attempts,
        "batches_with_reported_input_tokens": len(reported),
        "reported_input_tokens": sum(reported) if reported else None,
        "text_count": len(texts),
        "latency_ms": round((perf_counter() - started) * 1000, 3),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCES)
    parser.add_argument("--chunk-strategy", choices=CHUNK_STRATEGIES, default="header")
    parser.add_argument(
        "--chinese-tokenizer", choices=CHINESE_TOKENIZERS, default="bigram"
    )
    parser.add_argument("--chunk-chars", type=int, default=900)
    parser.add_argument("--overlap-chars", type=int, default=120)
    parser.add_argument(
        "-k",
        "--k",
        type=int,
        default=3,
        help="Cutoff for ranking metrics (default: 3).",
    )
    parser.add_argument(
        "--retriever",
        choices=("bm25", "bm25-synonyms", "dense", "sparse-hybrid", "hybrid"),
        default="bm25",
        help=(
            "Use dense or hybrid to embed the evaluation text with Gemini. "
            "BM25, BM25 with synonyms, and sparse fusion run locally."
        ),
    )
    parser.add_argument(
        "--report", type=Path, help="Optional path to write the JSON report."
    )
    parser.add_argument("--rrf-k", type=int, default=60)
    parser.add_argument("--bm25-candidates", type=int)
    parser.add_argument("--vector-candidates", type=int)
    parser.add_argument(
        "--reranker", choices=("none", "lexical", "cross-encoder"), default="none"
    )
    parser.add_argument("--rerank-model-path", default="")
    parser.add_argument("--candidate-depth", type=int)
    parser.add_argument("--query-type", help="Evaluate only cases with this label")
    parser.add_argument("--split", choices=("development", "holdout"))
    parser.add_argument("--compare-variants", action="store_true")
    parser.add_argument(
        "--embedding-price", type=float, help="USD per million reported input tokens"
    )
    args = parser.parse_args()
    if args.compare_variants and args.retriever != "hybrid":
        parser.error("--compare-variants requires --retriever hybrid")
    if args.embedding_price is not None and (
        not math.isfinite(args.embedding_price)
        or args.embedding_price < 0
        or args.retriever not in {"dense", "hybrid"}
    ):
        parser.error(
            "--embedding-price requires a nonnegative rate and dense or hybrid retrieval"
        )
    if args.candidate_depth is not None and args.candidate_depth < args.k:
        parser.error("Candidate depth must be at least the final top-k")
    reranker = None
    if args.reranker == "lexical":
        reranker = LexicalReranker()
    elif args.reranker == "cross-encoder":
        try:
            reranker = LocalCrossEncoderReranker(args.rerank_model_path)
        except ValueError as exc:
            parser.error(str(exc))
    if args.rrf_k < 0 or any(
        value is not None and value < 1
        for value in (args.bm25_candidates, args.vector_candidates)
    ):
        parser.error("RRF k must be nonnegative and candidate limits must be positive")
    fusion = dict(
        rrf_k=args.rrf_k,
        bm25_candidates=args.bm25_candidates,
        vector_candidates=args.vector_candidates,
    )

    cases = _load_cases(args.dataset)
    if args.split:
        cases = [case for case in cases if case.get("split") == args.split]
        if not cases:
            parser.error(f"No cases in split {args.split!r}")
    if args.query_type:
        cases = [case for case in cases if case.get("query_type") == args.query_type]
        if not cases:
            parser.error(f"No cases labeled {args.query_type!r}")
    documents = load_markdown_documents(args.source_dir)
    chunk_started = perf_counter()
    chunks = [
        chunk
        for document in documents
        for chunk in chunk_document(
            document,
            max_chars=args.chunk_chars,
            overlap_chars=args.overlap_chars,
            strategy=args.chunk_strategy,
        )
    ]
    chunk_seconds = perf_counter() - chunk_started
    source_ids = {document.source_id for document in documents}
    unknown = sorted(
        {
            source_id
            for case in cases
            for source_id in case["relevant_source_ids"]
            if source_id not in source_ids
        }
    )
    if unknown:
        raise ValueError(
            f"Relevance labels reference unknown source IDs: {', '.join(unknown)}"
        )

    indexing_started = perf_counter()
    query_embeddings = None
    embedding_usage = None
    if args.retriever in {"bm25", "bm25-synonyms"}:
        index = BM25Index(
            chunks,
            chinese=args.chinese_tokenizer,
            synonyms=args.retriever == "bm25-synonyms",
        )
        retriever_name = (
            "BM25Index+synonyms" if args.retriever == "bm25-synonyms" else "BM25Index"
        )
    elif args.retriever == "sparse-hybrid":
        index = SparseHybridIndex(chunks, chinese=args.chinese_tokenizer, **fusion)
        retriever_name = "SparseHybridIndex(BM25+TF-IDF)"
    else:
        try:
            client = GeminiEmbeddingClient.from_environment()
            document_vectors, indexing_usage = measured_embeddings(
                client, [embedding_text(chunk) for chunk in chunks]
            )
            case_vectors, query_usage = measured_embeddings(
                client, [case["query"] for case in cases]
            )
            embedding_usage = {
                "model": client.model,
                "indexing": indexing_usage,
                "queries": query_usage,
            }
            token_totals = [
                stage["reported_input_tokens"]
                for stage in (indexing_usage, query_usage)
                if stage["reported_input_tokens"] is not None
            ]
            embedding_usage["reported_token_estimate_usd"] = (
                sum(token_totals) * args.embedding_price / 1_000_000
                if token_totals and args.embedding_price is not None
                else None
            )
        except EmbeddingError as exc:
            parser.error(str(exc))
        if args.retriever == "dense":
            index = DenseVectorIndex(chunks, document_vectors)
            retriever_name = f"DenseVectorIndex({client.model})"
        else:
            index = HybridIndex(
                chunks, document_vectors, chinese=args.chinese_tokenizer, **fusion
            )
            retriever_name = f"HybridIndex(BM25+{client.model})"
        query_embeddings = {
            case["id"]: vector for case, vector in zip(cases, case_vectors, strict=True)
        }

    indexing_seconds = perf_counter() - indexing_started
    retrieval_started = perf_counter()
    report = evaluate(
        cases,
        index=index,
        k=args.k,
        retriever_name=retriever_name,
        query_embeddings=query_embeddings,
        reranker=reranker,
        candidate_depth=args.candidate_depth
        or (max(args.k, 20) if reranker else args.k),
    )
    report["dataset"] = (
        str(args.dataset.relative_to(PROJECT_ROOT))
        if args.dataset.is_relative_to(PROJECT_ROOT)
        else str(args.dataset)
    )
    report["reranker"] = args.reranker
    report["embedding_usage"] = embedding_usage
    report["rrf"] = fusion if args.retriever in {"hybrid", "sparse-hybrid"} else None
    report["query_type"] = args.query_type
    report["split"] = args.split
    if args.compare_variants:
        report["variants"] = {
            label: evaluate(
                cases,
                index=variant_index,
                k=args.k,
                retriever_name=label,
                query_embeddings=vectors,
                reranker=variant_reranker,
                candidate_depth=args.candidate_depth or max(args.k, 20),
            )
            for label, variant_index, vectors, variant_reranker in (
                ("bm25", BM25Index(chunks, chinese=args.chinese_tokenizer), None, None),
                (
                    "dense",
                    DenseVectorIndex(chunks, document_vectors),
                    query_embeddings,
                    None,
                ),
                ("rrf", index, query_embeddings, None),
                ("rrf_lexical", index, query_embeddings, LexicalReranker()),
            )
        }
    report["source_count"] = len(documents)
    report["chunk_count"] = len(chunks)
    report["chunk_strategy"] = args.chunk_strategy
    report["semantic_vectors"] = (
        "local_word_counts" if args.chunk_strategy == "semantic" else None
    )
    report["chinese_tokenizer"] = args.chinese_tokenizer
    report["chunk_ms"] = round(chunk_seconds * 1000, 3)
    report["index_ms"] = round(indexing_seconds * 1000, 3)
    report["retrieval_ms"] = round((perf_counter() - retrieval_started) * 1000, 3)
    report["chunk_chars"] = args.chunk_chars
    report["overlap_chars"] = args.overlap_chars
    report["mean_chunk_chars"] = sum(len(chunk.text) for chunk in chunks) / max(
        1, len(chunks)
    )
    report["evaluated_at_utc"] = datetime.now(UTC).isoformat()
    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(serialized + "\n", encoding="utf-8")
    print(serialized)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
