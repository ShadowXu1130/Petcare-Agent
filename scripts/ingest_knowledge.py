"""Import Markdown knowledge sources into the household-scoped SQLite store."""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.db.database import initialize_database
from backend.app.retrieval import load_markdown_documents
from backend.app.services.knowledge_service import KnowledgeService


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=PROJECT_ROOT / "knowledge" / "sources",
        help="Directory containing Markdown sources (default: knowledge/sources).",
    )
    parser.add_argument(
        "--household-id",
        default="default",
        help="Household that owns these sources (default: default).",
    )
    args = parser.parse_args()

    documents = load_markdown_documents(args.source_dir)
    initialize_database()
    service = KnowledgeService()
    total_chunks = 0
    for document in documents:
        count = service.ingest_source(household_id=args.household_id, document=document)
        total_chunks += count
        print(f"Imported {document.source_id}: {count} searchable chunks")

    print(
        f"Done: {len(documents)} documents, {total_chunks} chunks, "
        f"household={args.household_id}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
