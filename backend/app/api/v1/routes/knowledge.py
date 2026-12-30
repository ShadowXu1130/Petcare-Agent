"""Household-scoped knowledge search endpoints."""

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status

from backend.app.core.security import get_household_id
from backend.app.schemas.knowledge import (
    KnowledgeDocumentCreate,
    KnowledgeDocumentCreated,
    KnowledgeDocumentRead,
    KnowledgeDocumentReview,
    KnowledgeFileCreate,
    KnowledgeSearchHit,
)
from backend.app.services.knowledge_service import KnowledgeService
from backend.app.retrieval.file_parser import DocumentParseError, extract_document_text

router = APIRouter()
service = KnowledgeService()


@router.get("/documents", response_model=list[KnowledgeDocumentRead])
def list_knowledge_documents(
    household_id: str = Depends(get_household_id),
) -> list[KnowledgeDocumentRead]:
    """List source metadata for the authenticated household's knowledge base."""

    return [
        KnowledgeDocumentRead(**document)
        for document in service.list_documents(household_id=household_id)
    ]


@router.post(
    "/documents",
    response_model=KnowledgeDocumentCreated,
    status_code=status.HTTP_201_CREATED,
)
def ingest_knowledge_document(
    payload: KnowledgeDocumentCreate,
    household_id: str = Depends(get_household_id),
) -> KnowledgeDocumentCreated:
    """Import one bounded Markdown/plain-text document into this household's KB."""

    chunk_count = service.ingest_document(
        household_id=household_id,
        source_id=payload.source_id,
        title=payload.title,
        source_type=payload.source_type,
        source_url=str(payload.source_url) if payload.source_url else None,
        topic=payload.topic,
        species=payload.species,
        trust_level=payload.trust_level,
        verified_at=payload.verified_at,
        content=payload.content,
    )
    stored = next(
        document
        for document in service.list_documents(household_id=household_id)
        if document["source_id"] == payload.source_id
    )
    return KnowledgeDocumentCreated(
        source_id=payload.source_id,
        title=payload.title,
        chunk_count=chunk_count,
        ingestion_status=str(stored["ingestion_status"]),
        security_flags=list(stored["security_flags"]),
    )


@router.post(
    "/files",
    response_model=KnowledgeDocumentCreated,
    status_code=status.HTTP_201_CREATED,
)
def ingest_knowledge_file(
    payload: KnowledgeFileCreate,
    household_id: str = Depends(get_household_id),
) -> KnowledgeDocumentCreated:
    """Extract a bounded PDF/Markdown/text upload supplied as base64."""

    try:
        raw = payload.decoded_content()
        if len(raw) > 10 * 1024 * 1024:
            raise DocumentParseError("Knowledge file exceeds the 10 MiB limit")
        content = extract_document_text(payload.filename, raw)
        if len(content) > 100_000:
            raise DocumentParseError(
                "Extracted knowledge text exceeds the 100,000-character limit"
            )
    except (DocumentParseError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    chunk_count = service.ingest_document(
        household_id=household_id,
        source_id=payload.source_id,
        title=payload.title,
        source_type="uploaded_file",
        source_url=str(payload.source_url) if payload.source_url else None,
        topic=payload.topic,
        species=payload.species,
        trust_level=payload.trust_level,
        verified_at=payload.verified_at,
        content=content,
    )
    stored = next(
        document
        for document in service.list_documents(household_id=household_id)
        if document["source_id"] == payload.source_id
    )
    return KnowledgeDocumentCreated(
        source_id=payload.source_id,
        title=payload.title,
        chunk_count=chunk_count,
        ingestion_status=str(stored["ingestion_status"]),
        security_flags=list(stored["security_flags"]),
    )


@router.post("/documents/{source_id}/review")
def review_knowledge_document(
    payload: KnowledgeDocumentReview,
    source_id: str = Path(min_length=1, max_length=200),
    household_id: str = Depends(get_household_id),
) -> dict[str, object]:
    """Explicitly approve or reject a quarantined external document."""

    try:
        return service.review_document(
            household_id=household_id,
            source_id=source_id,
            approve=payload.decision == "approve",
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete(
    "/documents/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_knowledge_document(
    source_id: str = Path(min_length=1, max_length=200),
    household_id: str = Depends(get_household_id),
) -> None:
    """Delete a source and its chunks from only the authenticated household."""

    if not service.delete_document(household_id=household_id, source_id=source_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Knowledge document not found.",
        )


@router.get("/search", response_model=list[KnowledgeSearchHit])
def search_knowledge(
    q: str = Query(min_length=1, max_length=500),
    limit: int = Query(default=5, ge=1, le=20),
    species: str | None = Query(default=None, min_length=1, max_length=50),
    topic: str | None = Query(default=None, min_length=1, max_length=100),
    source_id: str | None = Query(default=None, min_length=1, max_length=200),
    trust_level: str | None = Query(default=None, min_length=1, max_length=100),
    household_id: str = Depends(get_household_id),
) -> list[KnowledgeSearchHit]:
    """Find relevant passages in the authenticated household's knowledge base."""

    return service.search(
        household_id=household_id,
        query=q,
        limit=limit,
        species=species,
        topic=topic,
        source_id=source_id,
        trust_level=trust_level,
    )
