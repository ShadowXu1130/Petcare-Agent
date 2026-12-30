"""Typed document and chunk records used by the retrieval pipeline."""

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True, slots=True)
class KnowledgeDocument:
    """A Markdown source and the metadata needed to cite it later."""

    source_id: str
    title: str
    source_type: str
    source_url: str | None
    topic: str
    species: str | None
    trust_level: str
    verified_at: str | None
    content: str
    path: Path


@dataclass(frozen=True, slots=True)
class KnowledgeChunk:
    """A retrieval-sized passage with source and section provenance."""

    chunk_id: str
    source_id: str
    title: str
    source_type: str
    source_url: str | None
    topic: str
    species: str | None
    trust_level: str
    verified_at: str | None
    heading_path: tuple[str, ...]
    text: str
    metadata: dict[str, str | int | None] = field(default_factory=dict)
