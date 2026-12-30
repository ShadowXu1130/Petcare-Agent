"""Dependency-free BM25 keyword search over knowledge chunks."""

import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Iterable

from backend.app.retrieval.documents import KnowledgeChunk

_TOKEN_PATTERN = re.compile(r"[a-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff]+")


_IDENTIFIER = re.compile(
    r"(?<![a-z0-9_-])[a-z][a-z0-9]*(?:[-_]+[a-z0-9]+)+(?=$|[^a-z0-9_-])"
)


def exact_identifiers(text: str) -> set[str]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return {
        match
        for match in _IDENTIFIER.findall(normalized)
        if any(char.isdigit() for char in match)
    }


_SYNONYMS = (
    ("appetite", "不想吃", "没胃口", "食欲", "not eating"),
    ("checkup", "wellness exam", "体检", "健康检查"),
    ("veterinarian", "vet", "兽医", "宠物医生"),
    ("vaccination", "vaccine", "接种", "疫苗"),
)


def expand_synonyms(query: str) -> str:
    normalized = unicodedata.normalize("NFKC", query).casefold()
    additions = []
    for group in _SYNONYMS:
        if any(
            re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", normalized)
            for term in group
        ):
            additions.extend(term for term in group if term not in normalized)
    return " ".join((query, *dict.fromkeys(additions)))


CHINESE_TOKENIZERS = ("unigram", "bigram", "trigram", "jieba")


def tokenize(text: str, *, chinese: str = "bigram") -> list[str]:
    """Tokenize English words and Chinese character bigrams without dependencies."""

    if chinese not in CHINESE_TOKENIZERS:
        raise ValueError(f"Unknown Chinese tokenizer: {chinese}")
    if chinese == "jieba":
        try:
            import jieba
        except ImportError as exc:
            raise ValueError(
                "The Jieba tokenizer requires the optional jieba package"
            ) from exc
    else:
        width = CHINESE_TOKENIZERS.index(chinese) + 1
    normalized = unicodedata.normalize("NFKC", text).lower()
    tokens: list[str] = []
    for match in _TOKEN_PATTERN.findall(normalized):
        if "\u3400" <= match[0] <= "\u9fff":
            if chinese == "jieba":
                tokens.extend(jieba.lcut(match, HMM=False))
            elif len(match) < width:
                tokens.append(match)
            else:
                tokens.extend(
                    match[index : index + width]
                    for index in range(len(match) - width + 1)
                )
        else:
            tokens.append(match)
    return tokens


@dataclass(frozen=True, slots=True)
class SearchHit:
    """A ranked passage and enough provenance to render a source citation."""

    chunk: KnowledgeChunk
    score: float

    @property
    def citation(self) -> str:
        section = " > ".join(self.chunk.heading_path)
        return f"{self.chunk.title} > {section}" if section else self.chunk.title


class BM25Index:
    """Small in-memory BM25 index for local development and offline evaluation.

    This index is rebuilt from the supplied chunks and is not durable. Use one
    index per authorized document set; apply tenant/household access control before
    constructing it or searching it.
    """

    def __init__(
        self,
        chunks: Iterable[KnowledgeChunk],
        *,
        k1: float = 1.5,
        b: float = 0.75,
        chinese: str = "bigram",
        synonyms: bool = False,
    ) -> None:
        if k1 <= 0:
            raise ValueError("k1 must be greater than 0")
        if not 0 <= b <= 1:
            raise ValueError("b must be between 0 and 1")

        tokenize("", chinese=chinese)
        self._chinese = chinese
        self._synonyms = synonyms
        self._chunks: list[KnowledgeChunk] = []
        self._terms: list[Counter[str]] = []
        self._postings: dict[str, set[int]] = defaultdict(set)
        self._lengths: list[int] = []
        self._identifiers: dict[str, set[int]] = defaultdict(set)
        seen_ids: set[str] = set()

        for chunk in chunks:
            if chunk.chunk_id in seen_ids:
                raise ValueError(f"Duplicate chunk_id: {chunk.chunk_id}")
            seen_ids.add(chunk.chunk_id)
            content = f"{chunk.title} {' '.join(chunk.heading_path)} {chunk.text}"
            counts = Counter(tokenize(content, chinese=self._chinese))
            index = len(self._chunks)
            for identifier in exact_identifiers(f"{chunk.source_id} {content}"):
                self._identifiers[identifier].add(index)
            self._chunks.append(chunk)
            self._terms.append(counts)
            self._lengths.append(sum(counts.values()))
            for term in counts:
                self._postings[term].add(index)

        self._k1 = k1
        self._b = b
        self._average_length = (
            sum(self._lengths) / len(self._lengths) if self._lengths else 0.0
        )

    def search(
        self,
        query: str,
        *,
        limit: int = 5,
        species: str | None = None,
        topic: str | None = None,
        source_id: str | None = None,
        trust_level: str | None = None,
    ) -> list[SearchHit]:
        """Return best matching chunks, with optional metadata filters."""

        if limit < 1:
            raise ValueError("limit must be at least 1")
        lexical_query = expand_synonyms(query) if self._synonyms else query
        query_terms = sorted(set(tokenize(lexical_query, chinese=self._chinese)))
        if not query_terms or not self._chunks:
            return []

        eligible_indices = {
            index
            for index, chunk in enumerate(self._chunks)
            if (not species or chunk.species == species)
            and (not topic or chunk.topic == topic)
            and (not source_id or chunk.source_id == source_id)
            and (not trust_level or chunk.trust_level == trust_level)
        }
        identifiers = exact_identifiers(query)
        if identifiers:
            matches = set().union(
                *(
                    self._identifiers[identifier]
                    for identifier in identifiers
                    if identifier in self._identifiers
                )
            )
            eligible_indices &= matches
        if not eligible_indices:
            return []

        scores: dict[int, float] = defaultdict(float)
        total = len(eligible_indices)
        average_length = sum(self._lengths[index] for index in eligible_indices) / total
        for term in query_terms:
            matching = self._postings.get(term, set()) & eligible_indices
            if not matching:
                continue
            document_frequency = len(matching)
            inverse_frequency = math.log1p(
                (total - document_frequency + 0.5) / (document_frequency + 0.5)
            )
            for index in matching:
                frequency = self._terms[index][term]
                length = self._lengths[index]
                denominator = frequency + self._k1 * (
                    1 - self._b + self._b * length / average_length
                )
                scores[index] += inverse_frequency * (
                    frequency * (self._k1 + 1) / denominator
                )

        if identifiers:
            for index in eligible_indices:
                scores.setdefault(index, 0.0)
        hits: list[SearchHit] = []
        for index, score in scores.items():
            chunk = self._chunks[index]
            hits.append(SearchHit(chunk=chunk, score=score))

        hits.sort(key=lambda hit: (-hit.score, hit.chunk.chunk_id))
        return hits[:limit]
