"""Request and response models for household knowledge documents."""

import base64

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class KnowledgeDocumentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_id: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=300)
    source_type: str = Field(min_length=1, max_length=100)
    source_url: HttpUrl | None = None
    topic: str = Field(min_length=1, max_length=100)
    species: str | None = Field(default=None, min_length=1, max_length=50)
    trust_level: str = Field(min_length=1, max_length=100)
    verified_at: str | None = Field(default=None, max_length=50)
    content: str = Field(min_length=1, max_length=100_000)


class KnowledgeDocumentCreated(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str
    title: str
    chunk_count: int
    ingestion_status: str = "active"
    security_flags: list[str] = Field(default_factory=list)


class KnowledgeDocumentRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str
    title: str
    source_type: str
    source_url: str | None
    topic: str
    species: str | None
    trust_level: str
    verified_at: str | None
    ingested_at: str
    chunk_count: int
    ingestion_status: str
    security_flags: list[str]


class KnowledgeDocumentReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: str = Field(pattern=r"^(approve|reject)$")


class KnowledgeFileCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_id: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=300)
    filename: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=1, max_length=14_000_000)
    source_url: HttpUrl | None = None
    topic: str = Field(min_length=1, max_length=100)
    species: str | None = Field(default=None, min_length=1, max_length=50)
    trust_level: str = Field(min_length=1, max_length=100)
    verified_at: str | None = Field(default=None, max_length=50)

    def decoded_content(self) -> bytes:
        try:
            return base64.b64decode(self.content_base64, validate=True)
        except ValueError as exc:
            raise ValueError("content_base64 is not valid base64") from exc


class KnowledgeSearchHit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str | None = None
    chunk_metadata: dict[str, str | int | None] = Field(default_factory=dict)
    citation: str
    source_id: str
    source_url: str | None
    source_type: str
    trust_level: str
    verified_at: str | None
    topic: str
    species: str | None
    heading_path: list[str]
    score: float
    text: str
