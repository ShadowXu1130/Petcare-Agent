"""Household-scoped persistence for knowledge documents and their chunks."""

import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from backend.app.db.database import repository_connect
from backend.app.db.models import (
    Household,
    KnowledgeChunk as KnowledgeChunkRow,
    KnowledgeDocument as KnowledgeDocumentRow,
)
from backend.app.retrieval.documents import KnowledgeChunk, KnowledgeDocument


class KnowledgeRepository:
    def evidence_is_current(self, *, household_id: str, passages: list[dict]) -> bool:
        if not isinstance(passages, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("source_id"), str)
            for item in passages
        ):
            return False
        versions = self.active_source_versions(
            household_id=household_id,
            source_ids={item["source_id"] for item in passages},
        )
        for item in passages:
            source_id = item["source_id"]
            metadata = item.get("chunk_metadata")
            known_digest = (
                metadata.get("document_sha256") if isinstance(metadata, dict) else None
            )
            if known_digest is None or versions.get(source_id) != known_digest:
                return False
        return True

    def active_source_versions(
        self, *, household_id: str, source_ids: set[str]
    ) -> dict[str, str]:
        if not source_ids:
            return {}
        doc = KnowledgeDocumentRow
        with repository_connect() as connection:
            return dict(
                connection.execute(
                    select(doc.source_id, doc.content_sha256).where(
                        doc.household_id == household_id,
                        doc.source_id.in_(source_ids),
                        doc.ingestion_status == "active",
                    )
                ).all()
            )

    def list_documents(self, *, household_id: str) -> list[dict[str, object]]:
        """List source metadata and chunk counts without returning document text."""

        doc = KnowledgeDocumentRow
        chunk = KnowledgeChunkRow
        statement = (
            select(
                doc.source_id,
                doc.title,
                doc.source_type,
                doc.source_url,
                doc.topic,
                doc.species,
                doc.trust_level,
                doc.verified_at,
                doc.ingested_at,
                doc.ingestion_status,
                doc.security_flags_json,
                func.count(chunk.chunk_id).label("chunk_count"),
            )
            .select_from(doc.__table__)
            .outerjoin(
                chunk.__table__,
                (chunk.household_id == doc.household_id)
                & (chunk.source_id == doc.source_id),
            )
            .where(doc.household_id == household_id)
            .group_by(
                doc.household_id,
                doc.source_id,
                doc.title,
                doc.source_type,
                doc.source_url,
                doc.topic,
                doc.species,
                doc.trust_level,
                doc.verified_at,
                doc.ingested_at,
                doc.ingestion_status,
                doc.security_flags_json,
            )
            .order_by(doc.ingested_at.desc(), doc.source_id)
        )
        with repository_connect() as connection:
            rows = connection.execute(statement).mappings().all()
        documents = []
        for row in rows:
            document = dict(row)
            document["security_flags"] = json.loads(document.pop("security_flags_json"))
            documents.append(document)
        return documents

    def get_document(
        self, *, household_id: str, source_id: str
    ) -> dict[str, object] | None:
        statement = select(KnowledgeDocumentRow.__table__).where(
            KnowledgeDocumentRow.household_id == household_id,
            KnowledgeDocumentRow.source_id == source_id,
        )
        with repository_connect() as connection:
            row = connection.execute(statement).mappings().one_or_none()
        if row is None:
            return None
        result = dict(row)
        result["security_flags"] = json.loads(result.pop("security_flags_json"))
        return result

    def delete_document(self, *, household_id: str, source_id: str) -> bool:
        """Delete only the selected source owned by the given household."""

        with repository_connect() as connection:
            result = connection.execute(
                delete(KnowledgeDocumentRow).where(
                    KnowledgeDocumentRow.household_id == household_id,
                    KnowledgeDocumentRow.source_id == source_id,
                )
            )
        return result.rowcount > 0

    def replace_document(
        self,
        *,
        household_id: str,
        document: KnowledgeDocument,
        chunks: list[KnowledgeChunk],
        ingestion_status: str = "active",
        security_flags: tuple[str, ...] = (),
    ) -> None:
        """Atomically replace one household's copy of a source and all its chunks."""

        content_hash = hashlib.sha256(document.content.encode("utf-8")).hexdigest()
        ingested_at = datetime.now(timezone.utc).isoformat()
        doc_values = {
            "household_id": household_id,
            "source_id": document.source_id,
            "title": document.title,
            "source_type": document.source_type,
            "source_url": document.source_url,
            "topic": document.topic,
            "species": document.species,
            "trust_level": document.trust_level,
            "verified_at": document.verified_at,
            "content": document.content,
            "content_sha256": content_hash,
            "ingested_at": ingested_at,
            "ingestion_status": ingestion_status,
            "security_flags_json": json.dumps(security_flags),
        }
        with repository_connect() as connection:
            if (
                connection.execute(
                    select(Household.id).where(Household.id == household_id)
                ).first()
                is None
            ):
                raise ValueError(f"Unknown household_id: {household_id}")

            insert_statement = (
                pg_insert(KnowledgeDocumentRow)
                if connection.dialect.name == "postgresql"
                else sqlite_insert(KnowledgeDocumentRow)
            )
            connection.execute(
                insert_statement.values(**doc_values).on_conflict_do_update(
                    index_elements=[
                        KnowledgeDocumentRow.household_id,
                        KnowledgeDocumentRow.source_id,
                    ],
                    set_={
                        column: getattr(insert_statement.excluded, column)
                        for column in (
                            "title",
                            "source_type",
                            "source_url",
                            "topic",
                            "species",
                            "trust_level",
                            "verified_at",
                            "content",
                            "content_sha256",
                            "ingested_at",
                            "ingestion_status",
                            "security_flags_json",
                        )
                    },
                )
            )
            connection.execute(
                delete(KnowledgeChunkRow).where(
                    KnowledgeChunkRow.household_id == household_id,
                    KnowledgeChunkRow.source_id == document.source_id,
                )
            )
            if chunks:
                connection.execute(
                    KnowledgeChunkRow.__table__.insert(),
                    [
                        {
                            "household_id": household_id,
                            "chunk_id": chunk.chunk_id,
                            "source_id": document.source_id,
                            "heading_path_json": json.dumps(
                                chunk.heading_path, ensure_ascii=False
                            ),
                            "text": chunk.text,
                            "chunk_metadata_json": json.dumps(chunk.metadata),
                            "embedding_model": None,
                            "embedding_sha256": None,
                            "embedding_json": None,
                        }
                        for chunk in chunks
                    ],
                )

    def list_chunks(
        self,
        *,
        household_id: str,
        source_id: str | None = None,
        limit: int | None = None,
    ) -> list[KnowledgeChunk]:
        """Load only chunks owned by the requested household."""

        chunk = KnowledgeChunkRow
        doc = KnowledgeDocumentRow
        statement = (
            select(
                chunk.chunk_id,
                doc.source_id,
                doc.title,
                doc.source_type,
                doc.source_url,
                doc.topic,
                doc.species,
                doc.trust_level,
                doc.verified_at,
                chunk.heading_path_json,
                chunk.text,
                chunk.chunk_metadata_json,
            )
            .select_from(chunk.__table__)
            .join(
                doc.__table__,
                (doc.household_id == chunk.household_id)
                & (doc.source_id == chunk.source_id),
            )
            .where(chunk.household_id == household_id)
            .where(doc.ingestion_status == "active")
            .order_by(doc.source_id, chunk.chunk_id)
        )
        if source_id is not None:
            statement = statement.where(chunk.source_id == source_id)
        if limit is not None:
            statement = statement.limit(limit)
        with repository_connect() as connection:
            rows = connection.execute(statement).mappings().all()

        return [
            KnowledgeChunk(
                chunk_id=row["chunk_id"],
                source_id=row["source_id"],
                title=row["title"],
                source_type=row["source_type"],
                source_url=row["source_url"],
                topic=row["topic"],
                species=row["species"],
                trust_level=row["trust_level"],
                verified_at=row["verified_at"],
                heading_path=tuple(json.loads(row["heading_path_json"])),
                text=row["text"],
                metadata=json.loads(row["chunk_metadata_json"] or "{}"),
            )
            for row in rows
        ]

    def review_document(
        self,
        *,
        household_id: str,
        source_id: str,
        status: str,
        chunks: list[KnowledgeChunk],
    ) -> bool:
        if status not in {"active", "rejected"}:
            raise ValueError("Review status must be active or rejected")
        with repository_connect() as connection:
            result = connection.execute(
                KnowledgeDocumentRow.__table__.update()
                .where(
                    KnowledgeDocumentRow.household_id == household_id,
                    KnowledgeDocumentRow.source_id == source_id,
                    KnowledgeDocumentRow.ingestion_status == "quarantined",
                )
                .values(ingestion_status=status)
            )
            if not result.rowcount:
                return False
            connection.execute(
                delete(KnowledgeChunkRow).where(
                    KnowledgeChunkRow.household_id == household_id,
                    KnowledgeChunkRow.source_id == source_id,
                )
            )
            if status == "active" and chunks:
                connection.execute(
                    KnowledgeChunkRow.__table__.insert(),
                    [
                        {
                            "household_id": household_id,
                            "chunk_id": chunk.chunk_id,
                            "source_id": source_id,
                            "heading_path_json": json.dumps(
                                chunk.heading_path, ensure_ascii=False
                            ),
                            "text": chunk.text,
                            "chunk_metadata_json": json.dumps(chunk.metadata),
                        }
                        for chunk in chunks
                    ],
                )
        return True

    def load_embeddings(
        self,
        *,
        household_id: str,
        model: str,
        digests: dict[str, str],
    ) -> dict[str, list[float]]:
        if not digests:
            return {}
        row = KnowledgeChunkRow
        statement = select(
            row.chunk_id, row.embedding_sha256, row.embedding_json
        ).where(
            row.household_id == household_id,
            row.chunk_id.in_(digests),
            row.embedding_model == model,
            row.embedding_json.is_not(None),
        )
        with repository_connect() as connection:
            rows = connection.execute(statement).mappings().all()
        return {
            item["chunk_id"]: json.loads(item["embedding_json"])
            for item in rows
            if item["embedding_sha256"] == digests[item["chunk_id"]]
        }

    def pgvector_neighbors(
        self,
        *,
        household_id: str,
        model: str,
        digests: dict[str, str],
        query_vector: list[float],
        limit: int,
    ) -> list[tuple[str, float]] | None:
        """Run exact, household-scoped cosine ranking when pgvector is available."""
        if not digests:
            return []
        statement = text("""
            SELECT chunk.chunk_id,
                   CAST(chunk.embedding_json AS vector) <=> CAST(:query_vector AS vector) AS distance
            FROM knowledge_chunks AS chunk
            JOIN knowledge_documents AS doc
              ON doc.household_id = chunk.household_id AND doc.source_id = chunk.source_id
            JOIN jsonb_to_recordset(CAST(:expected AS jsonb))
                 AS candidate(chunk_id text, digest text)
              ON candidate.chunk_id = chunk.chunk_id AND candidate.digest = chunk.embedding_sha256
            WHERE chunk.household_id = :household_id
              AND doc.ingestion_status = 'active'
              AND chunk.embedding_model = :model
              AND chunk.embedding_json IS NOT NULL
            ORDER BY distance ASC NULLS LAST, chunk.chunk_id
            LIMIT :limit
        """)
        with repository_connect() as connection:
            if connection.dialect.name != "postgresql":
                return None
            with connection.begin_nested():
                rows = (
                    connection.execute(
                        statement,
                        {
                            "household_id": household_id,
                            "model": model,
                            "limit": limit,
                            "query_vector": json.dumps(query_vector, allow_nan=False),
                            "expected": json.dumps(
                                [
                                    {"chunk_id": chunk_id, "digest": digest}
                                    for chunk_id, digest in digests.items()
                                ]
                            ),
                        },
                    )
                    .mappings()
                    .all()
                )
        if len(rows) < min(limit, len(digests)) or any(
            row["distance"] is None for row in rows
        ):
            return None
        return [(row["chunk_id"], 1 - float(row["distance"])) for row in rows]

    def store_embeddings(
        self,
        *,
        household_id: str,
        model: str,
        rows: list[tuple[str, str, list[float]]],
    ) -> None:
        with repository_connect() as connection:
            for chunk_id, digest, vector in rows:
                connection.execute(
                    KnowledgeChunkRow.__table__.update()
                    .where(
                        KnowledgeChunkRow.household_id == household_id,
                        KnowledgeChunkRow.chunk_id == chunk_id,
                    )
                    .values(
                        embedding_model=model,
                        embedding_sha256=digest,
                        embedding_json=json.dumps(vector, separators=(",", ":")),
                    )
                )
