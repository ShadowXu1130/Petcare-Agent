"""Load Markdown knowledge sources with a small dependency-free front matter parser."""

import json
from pathlib import Path

from backend.app.retrieval.documents import KnowledgeDocument

_REQUIRED_FIELDS = ("source_id", "title", "source_type", "topic", "trust_level")
_OPTIONAL_FIELDS = ("source_url", "species", "verified_at")


def _parse_front_matter(text: str, path: Path) -> tuple[dict[str, str | None], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"{path}: expected YAML-style front matter starting with ---")

    try:
        end = next(
            index for index in range(1, len(lines)) if lines[index].strip() == "---"
        )
    except StopIteration as exc:
        raise ValueError(f"{path}: front matter is missing its closing ---") from exc

    metadata: dict[str, str | None] = {}
    for line_number, line in enumerate(lines[1:end], start=2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, separator, raw_value = line.partition(":")
        if not separator or not key.strip():
            raise ValueError(f"{path}:{line_number}: expected a key: value entry")
        key = key.strip()
        if key in metadata:
            raise ValueError(f"{path}:{line_number}: duplicate metadata field {key!r}")
        raw_value = raw_value.strip()
        if raw_value in ("", "null", "~"):
            value = None
        elif raw_value.startswith(('"', "'")):
            try:
                value = (
                    json.loads(raw_value)
                    if raw_value.startswith('"')
                    else raw_value[1:-1]
                )
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"{path}:{line_number}: malformed quoted value"
                ) from exc
        else:
            value = raw_value
        metadata[key] = value

    missing = [field for field in _REQUIRED_FIELDS if not metadata.get(field)]
    if missing:
        raise ValueError(f"{path}: missing required metadata: {', '.join(missing)}")

    allowed = set(_REQUIRED_FIELDS) | set(_OPTIONAL_FIELDS)
    unknown = sorted(set(metadata) - allowed)
    if unknown:
        raise ValueError(f"{path}: unsupported metadata fields: {', '.join(unknown)}")

    body = "\n".join(lines[end + 1 :]).strip()
    if not body:
        raise ValueError(f"{path}: document body is empty")
    return metadata, body


def load_markdown_documents(root: str | Path) -> list[KnowledgeDocument]:
    """Load every ``*.md`` below *root*, sorted by path for deterministic results.

    Sources use flat YAML-style front matter with scalar values only. Unknown or
    malformed metadata fails fast so provenance errors do not silently propagate.
    """

    source_root = Path(root)
    if not source_root.exists():
        raise FileNotFoundError(
            f"Knowledge source directory does not exist: {source_root}"
        )
    if not source_root.is_dir():
        raise NotADirectoryError(
            f"Knowledge source path is not a directory: {source_root}"
        )

    documents: list[KnowledgeDocument] = []
    seen_ids: set[str] = set()
    for path in sorted(source_root.rglob("*.md")):
        metadata, content = _parse_front_matter(path.read_text(encoding="utf-8"), path)
        source_id = str(metadata["source_id"])
        if source_id in seen_ids:
            raise ValueError(f"Duplicate knowledge source_id: {source_id}")
        seen_ids.add(source_id)
        documents.append(
            KnowledgeDocument(
                source_id=source_id,
                title=str(metadata["title"]),
                source_type=str(metadata["source_type"]),
                source_url=metadata.get("source_url"),
                topic=str(metadata["topic"]),
                species=metadata.get("species"),
                trust_level=str(metadata["trust_level"]),
                verified_at=metadata.get("verified_at"),
                content=content,
                path=path,
            )
        )
    return documents
