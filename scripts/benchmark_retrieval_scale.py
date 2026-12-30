"""Measure local retrieval over increasing synthetic corpus sizes."""

import argparse
import json
import math
import random
import sys
import tracemalloc
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.retrieval.documents import KnowledgeChunk
from backend.app.retrieval.hybrid import DenseVectorIndex
from backend.app.retrieval.search import BM25Index


def benchmark(size: int, samples: int, dimensions: int) -> dict:
    rng = random.Random(271828)
    chunks = [
        KnowledgeChunk(
            chunk_id=f"chunk-{index}",
            source_id=f"case-{index}",
            title="Synthetic pet visit",
            source_type="fixture",
            source_url=None,
            topic="visit",
            species="cat",
            trust_level="synthetic_fixture",
            verified_at=None,
            heading_path=("Visit",),
            text=f"Record sector{index:06d}. Synthetic wellness observation.",
        )
        for index in range(size)
    ]
    vectors = [[rng.uniform(-1, 1) for _ in range(dimensions)] for _ in chunks]
    queries = rng.sample(range(size), min(samples, size))
    results = {}
    for name, factory in (
        ("bm25", lambda: BM25Index(chunks)),
        ("exact_cosine", lambda: DenseVectorIndex(chunks, vectors)),
    ):
        tracemalloc.start()
        start = perf_counter()
        index = factory()
        build_ms = (perf_counter() - start) * 1000
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        durations = []
        found = 0
        for position in queries:
            query = f"sector{position:06d}" if name == "bm25" else vectors[position]
            start = perf_counter()
            hits = index.search(query, limit=3)
            durations.append((perf_counter() - start) * 1000)
            found += any(
                hit.chunk.chunk_id == chunks[position].chunk_id for hit in hits
            )
        results[name] = {
            "build_ms": round(build_ms, 2),
            "index_peak_bytes": peak_bytes,
            "queries": len(queries),
            "target_hit_at_3": found / len(queries),
            "query_p95_ms": round(
                sorted(durations)[math.ceil(0.95 * len(durations)) - 1], 3
            ),
        }
    return {"chunks": size, "vector_dimensions": dimensions, "results": results}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, default=[100, 1000, 5000])
    parser.add_argument("--queries", type=int, default=24)
    parser.add_argument("--dimensions", type=int, default=48)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if min(*args.sizes, args.queries, args.dimensions) < 1:
        parser.error("Corpus sizes, sample count, and dimensions must be positive.")
    report = {
        "scope": "synthetic_text_and_vectors_local_memory",
        "results": [
            benchmark(size, args.queries, args.dimensions) for size in args.sizes
        ],
    }
    rendered = json.dumps(report, indent=2)
    if args.report:
        args.report.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
