"""Search persisted knowledge chunks for one household using local BM25."""

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.db.database import initialize_database
from backend.app.db.repositories.knowledge_repository import KnowledgeRepository
from backend.app.retrieval import BM25Index


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", help="Question or keywords to search for.")
    parser.add_argument("--household-id", default="default")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--species")
    parser.add_argument("--topic")
    parser.add_argument("--trust-level")
    args = parser.parse_args()

    initialize_database()
    chunks = KnowledgeRepository().list_chunks(household_id=args.household_id)
    hits = BM25Index(chunks).search(
        args.query,
        limit=args.limit,
        species=args.species,
        topic=args.topic,
        trust_level=args.trust_level,
    )
    print(
        json.dumps(
            [
                {
                    "citation": hit.citation,
                    "source_id": hit.chunk.source_id,
                    "source_url": hit.chunk.source_url,
                    "trust_level": hit.chunk.trust_level,
                    "score": round(hit.score, 4),
                    "text": hit.chunk.text,
                }
                for hit in hits
            ],
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
