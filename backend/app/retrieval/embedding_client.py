"""Small OpenAI-compatible client for Gemini text embeddings."""

import json
import math
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request

import httpx

from backend.app.core.outbound import bounded_json, endpoint_url
from backend.app.observability.traffic import dependency_attempt
from backend.app.retrieval.documents import KnowledgeChunk


def embedding_text(chunk: KnowledgeChunk) -> str:
    """Build the same citation-aware input for indexing and evaluation."""

    return "\n".join((chunk.title, " > ".join(chunk.heading_path), chunk.text))


class EmbeddingError(RuntimeError):
    """Raised when the configured embedding provider cannot return vectors."""


class GeminiEmbeddingClient:
    """Generate text vectors through Gemini's OpenAI-compatible embeddings API."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai",
        model: str = "gemini-embedding-001",
        timeout_seconds: float = 30,
        batch_size: int = 32,
    ) -> None:
        if not api_key.strip():
            raise EmbeddingError("Set GEMINI_API_KEY to enable semantic retrieval.")
        if not model.strip():
            raise ValueError("Embedding model must not be empty")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than 0")
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self.api_key = api_key
        try:
            self.base_url = endpoint_url(base_url.rstrip("/"), loopback_http=True)
        except URLError as exc:
            raise EmbeddingError("Invalid configured embedding endpoint.") from exc
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.batch_size = batch_size

    @classmethod
    def from_environment(cls) -> "GeminiEmbeddingClient":
        return cls(
            api_key=os.getenv("MODEL_API_KEY") or os.getenv("GEMINI_API_KEY", ""),
            base_url=os.getenv(
                "KNOWLEDGE_EMBEDDING_BASE_URL",
                "https://generativelanguage.googleapis.com/v1beta/openai",
            ),
            model=os.getenv("KNOWLEDGE_EMBEDDING_MODEL", "gemini-embedding-001"),
            timeout_seconds=float(
                os.getenv("KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS", "30")
            ),
            batch_size=int(os.getenv("KNOWLEDGE_EMBEDDING_BATCH_SIZE", "32")),
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one finite, non-empty vector for each input, preserving order."""

        if not texts:
            return []
        vectors: list[list[float]] = []
        for offset in range(0, len(texts), self.batch_size):
            batch = texts[offset : offset + self.batch_size]
            vectors.extend(self._embed_batch(batch))
        return vectors

    async def aembed(
        self, texts: list[str], *, timeout_seconds: float
    ) -> list[list[float]]:
        if not texts:
            return []
        vectors = []
        try:
            async with httpx.AsyncClient(timeout=timeout_seconds) as client:
                for offset in range(0, len(texts), self.batch_size):
                    batch = texts[offset : offset + self.batch_size]
                    with dependency_attempt("embedding"):
                        response = await client.post(
                            f"{self.base_url}/embeddings",
                            headers={"Authorization": f"Bearer {self.api_key}"},
                            json={"model": self.model, "input": batch},
                        )
                        response.raise_for_status()
                    vectors.extend(self._vectors(response.json(), count=len(batch)))
        except (httpx.HTTPError, ValueError) as exc:
            raise EmbeddingError(
                "Could not obtain embeddings from the provider."
            ) from exc
        return vectors

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        request_body = json.dumps(
            {"model": self.model, "input": texts}, ensure_ascii=False
        ).encode("utf-8")
        request = Request(
            f"{self.base_url}/embeddings",
            data=request_body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with dependency_attempt("embedding"):
                # A batch of 3,072-dimensional vectors can exceed the default
                # JSON limit. Scale with batch size while keeping a hard cap.
                max_bytes = max(2_000_000, min(8_000_000, len(texts) * 96_000))
                payload = bounded_json(
                    request, timeout=self.timeout_seconds, max_bytes=max_bytes
                )
        except HTTPError as exc:
            raise EmbeddingError(
                f"Embedding provider returned HTTP {exc.code}."
            ) from exc
        except (URLError, TimeoutError) as exc:
            raise EmbeddingError("Could not reach the embedding provider.") from exc
        except (UnicodeDecodeError, ValueError) as exc:
            raise EmbeddingError("Embedding provider returned invalid JSON.") from exc

        return self._vectors(payload, count=len(texts))

    @staticmethod
    def _vectors(payload, *, count: int) -> list[list[float]]:
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list) or len(data) != count:
            raise EmbeddingError(
                "Embedding provider returned an unexpected result count."
            )
        if any(not isinstance(item, dict) for item in data):
            raise EmbeddingError("Embedding provider returned malformed vectors.")
        # Gemini's OpenAI-compatible endpoint may omit OpenAI's optional `index`
        # field. In that response form, preserve the provider's input order.
        has_indexes = ["index" in item for item in data]
        try:
            if all(has_indexes):
                indexes = [item["index"] for item in data]
                if any(not isinstance(index, int) for index in indexes) or sorted(
                    indexes
                ) != list(range(count)):
                    raise EmbeddingError("Embedding provider returned invalid indexes.")
                ordered = sorted(data, key=lambda item: item["index"])
            elif any(has_indexes):
                # The compatibility response can omit index 0 while retaining
                # indexes on later items. Preserve array order and validate each
                # index that is present.
                if any(
                    "index" in item and item["index"] != position
                    for position, item in enumerate(data)
                ):
                    raise EmbeddingError(
                        "Embedding provider returned inconsistent indexes."
                    )
                ordered = data
            else:
                ordered = data
            vectors = [item["embedding"] for item in ordered]
        except (KeyError, TypeError) as exc:
            raise EmbeddingError(
                "Embedding provider returned malformed vectors."
            ) from exc
        if any(
            not isinstance(vector, list)
            or not vector
            or any(
                not isinstance(value, (int, float)) or not math.isfinite(value)
                for value in vector
            )
            for vector in vectors
        ):
            raise EmbeddingError("Embedding provider returned invalid vector values.")
        dimensions = {len(vector) for vector in vectors}
        if len(dimensions) != 1:
            raise EmbeddingError("Embedding provider returned inconsistent dimensions.")
        return [[float(value) for value in vector] for vector in vectors]
