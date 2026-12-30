"""Character-bounded chunking with exact offsets in the stored document text."""

import hashlib
import math
import re
from collections import Counter
from collections.abc import Callable

from backend.app.retrieval.documents import KnowledgeChunk, KnowledgeDocument
from backend.app.retrieval.search import tokenize

CHUNK_STRATEGIES = ("fixed", "recursive", "header", "semantic")
_HEADING = re.compile(r"^[ \t]*(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*\r?$", re.MULTILINE)
_PAGE = re.compile(r"Page (\d+)( \(OCR\))?$")
_BOUNDARIES = (
    re.compile(r"\n[ \t]*\n"),
    re.compile(r"[。！？；!?;]|\.(?=\s|$)"),
    re.compile(r"\n"),
    re.compile(r"[ \t]+"),
)


def _sections(content: str) -> list[tuple[int, int, tuple[str, ...]]]:
    headings: list[tuple[int, str]] = []
    sections = []
    start = 0
    for match in _HEADING.finditer(content):
        sections.append((start, match.start(), tuple(title for _, title in headings)))
        level = len(match[1])
        headings = [(depth, title) for depth, title in headings if depth < level]
        headings.append((level, match[2].strip()))
        start = match.end()
    sections.append((start, len(content), tuple(title for _, title in headings)))
    return sections


def _semantic_breaks(
    text: str, embed: Callable[[list[str]], list[list[float]]] | None
) -> list[int]:
    boundaries = sorted(
        {
            0,
            len(text),
            *(match.end() for rule in _BOUNDARIES[:2] for match in rule.finditer(text)),
        }
    )
    sentences = [
        (end, text[start:end].strip()) for start, end in zip(boundaries, boundaries[1:])
    ]
    sentences = [(end, sentence) for end, sentence in sentences if sentence]
    if len(sentences) < 2:
        return []
    if embed is None:
        counts = [Counter(tokenize(sentence)) for _, sentence in sentences]
        similarities = []
        for left, right in zip(counts, counts[1:]):
            norm = math.hypot(*left.values()) * math.hypot(*right.values())
            similarities.append(
                sum(value * right[term] for term, value in left.items()) / norm
                if norm
                else 1.0
            )
    else:
        vectors = embed([sentence for _, sentence in sentences])
        if len(vectors) != len(sentences):
            raise ValueError("Semantic chunking needs one embedding per sentence")
        similarities = []
        for left, right in zip(vectors, vectors[1:]):
            norm = math.hypot(*left) * math.hypot(*right)
            similarities.append(
                sum(x * y for x, y in zip(left, right, strict=True)) / norm
                if norm
                else 1.0
            )
    breaks = [
        end
        for (end, _), similarity in zip(sentences, similarities)
        if similarity < 0.35
    ]
    return breaks


def _windows(
    text: str,
    max_chars: int,
    overlap_chars: int,
    strategy: str,
    semantic_breaks: list[int],
):
    start = 0
    while start < len(text):
        hard_end = min(start + max_chars, len(text))
        end = hard_end
        minimum = start + max(max_chars // 2, overlap_chars + 1)
        semantic_end = next(
            (point for point in semantic_breaks if minimum <= point <= hard_end), None
        )
        if semantic_end is not None:
            end = semantic_end
        elif strategy != "fixed" and hard_end < len(text):
            for boundary in _BOUNDARIES:
                candidates = list(boundary.finditer(text, minimum, hard_end))
                if candidates:
                    end = candidates[-1].end()
                    break
        raw = text[start:end]
        if raw.strip():
            yield start + len(raw) - len(raw.lstrip()), start + len(raw.rstrip())
        if end == len(text):
            break
        start = end - min(overlap_chars, end - start - 1)


def chunk_document(
    document: KnowledgeDocument,
    *,
    max_chars: int = 900,
    overlap_chars: int = 120,
    strategy: str = "header",
    embed: Callable[[list[str]], list[list[float]]] | None = None,
) -> list[KnowledgeChunk]:
    """Split content and record half-open offsets into the persisted text."""
    if not 0 <= overlap_chars < max_chars:
        raise ValueError(
            "overlap_chars must be non-negative and smaller than max_chars"
        )
    if strategy not in CHUNK_STRATEGIES:
        raise ValueError(f"Unknown chunk strategy: {strategy}")

    content = document.content
    revision = hashlib.sha256(content.encode()).hexdigest()
    sections = (
        _sections(content)
        if strategy in {"header", "semantic"}
        else [(0, len(content), ())]
    )
    chunks = []
    for start, stop, heading_path in sections:
        section = content[start:stop]
        parent_id = hashlib.sha256(
            f"{document.source_id}\0{revision}\0{start}".encode()
        ).hexdigest()
        page = next(
            (
                match
                for title in reversed(heading_path)
                if (match := _PAGE.fullmatch(title))
            ),
            None,
        )
        semantic_breaks = (
            _semantic_breaks(section, embed) if strategy == "semantic" else []
        )
        for local_start, local_end in _windows(
            section, max_chars, overlap_chars, strategy, semantic_breaks
        ):
            text = section[local_start:local_end]
            index = len(chunks)
            stable_input = "\0".join(
                (document.source_id, str(index), "/".join(heading_path), text)
            )
            chunks.append(
                KnowledgeChunk(
                    chunk_id=hashlib.sha256(stable_input.encode()).hexdigest(),
                    source_id=document.source_id,
                    title=document.title,
                    source_type=document.source_type,
                    source_url=document.source_url,
                    topic=document.topic,
                    species=document.species,
                    trust_level=document.trust_level,
                    verified_at=document.verified_at,
                    heading_path=heading_path,
                    text=text,
                    metadata={
                        "ordinal": index,
                        "parent_id": parent_id,
                        "start_offset": start + local_start,
                        "end_offset": start + local_end,
                        "page": int(page[1]) if page else None,
                        "extraction_method": ("ocr" if page[2] else "pdf_text")
                        if page
                        else None,
                        "document_sha256": revision,
                        "strategy": strategy,
                        "max_chars": max_chars,
                        "overlap_chars": overlap_chars,
                        "search_token_count": len(tokenize(text)),
                        "section_start": start,
                        "section_end": stop,
                    },
                )
            )
    for index, chunk in enumerate(chunks):
        for key, neighbor in (
            ("previous_chunk_id", index - 1),
            ("next_chunk_id", index + 1),
        ):
            if (
                0 <= neighbor < len(chunks)
                and chunks[neighbor].metadata["parent_id"]
                == chunk.metadata["parent_id"]
            ):
                chunk.metadata[key] = chunks[neighbor].chunk_id
    return chunks
