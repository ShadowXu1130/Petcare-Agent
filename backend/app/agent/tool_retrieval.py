"""Policy-first retrieval over dynamically discovered MCP tool schemas."""

from __future__ import annotations

import asyncio
import os
import re
from math import sqrt
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal

from backend.app.retrieval.documents import KnowledgeChunk
from backend.app.retrieval.embedding_client import EmbeddingError, GeminiEmbeddingClient
from backend.app.retrieval.search import BM25Index, SearchHit
from backend.app.retrieval.reranker import LexicalReranker


RiskLevel = Literal["read", "write", "external_side_effect"]


@dataclass(frozen=True)
class ToolPolicy:
    """Application-owned metadata that an MCP description cannot override."""

    risk: RiskLevel = "read"
    specialists: frozenset[str] = frozenset({"knowledge", "household"})
    keywords: frozenset[str] = frozenset()
    dependencies: frozenset[str] = frozenset()
    core_for: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ToolRetrievalResult:
    tools: list[dict[str, Any]]
    selected_names: list[str]
    rejected_names: list[str] = field(default_factory=list)


DEFAULT_TOOL_POLICIES: dict[str, ToolPolicy] = {
    "list_pets": ToolPolicy(
        specialists=frozenset({"knowledge", "household", "workflow"}),
        keywords=frozenset(
            {"pet", "pets", "species", "宠物", "品种", "物种", "名字", "登记"}
        ),
        core_for=frozenset({"knowledge", "household"}),
    ),
    "list_care_events": ToolPolicy(
        specialists=frozenset({"household", "workflow"}),
        keywords=frozenset(
            {
                "record",
                "history",
                "feeding",
                "medication",
                "symptom",
                "weight",
                "护理",
                "记录",
                "喂食",
                "用药",
                "症状",
                "体重",
            }
        ),
    ),
    "summarize_care_events": ToolPolicy(
        specialists=frozenset({"household", "workflow"}),
        keywords=frozenset(
            {"summary", "visit", "timeline", "就诊", "摘要", "汇总", "时间线"}
        ),
        dependencies=frozenset({"list_pets"}),
    ),
    "search_knowledge": ToolPolicy(
        specialists=frozenset({"knowledge", "workflow"}),
        keywords=frozenset(
            {
                "knowledge",
                "source",
                "reference",
                "guidance",
                "资料",
                "来源",
                "知识",
                "建议",
                "正常",
            }
        ),
    ),
    "get_knowledge_source": ToolPolicy(
        specialists=frozenset({"knowledge", "workflow"}),
        keywords=frozenset(
            {"source", "document", "citation", "那份", "原文", "资料", "引用"}
        ),
    ),
    "search_vet_clinics": ToolPolicy(
        specialists=frozenset({"workflow"}),
        keywords=frozenset(
            {"map", "clinic", "shop", "nearby", "地图", "诊所", "宠物店", "附近"}
        ),
    ),
    "prepare_care_event": ToolPolicy(risk="write", specialists=frozenset({"workflow"})),
    "confirm_care_event": ToolPolicy(risk="write", specialists=frozenset({"workflow"})),
    "cancel_care_event": ToolPolicy(risk="write", specialists=frozenset({"workflow"})),
}


def _terms(value: str) -> set[str]:
    latin = set(re.findall(r"[a-z0-9_]+", value.casefold()))
    # Chinese queries do not have spaces. Policy phrases are matched separately;
    # individual Han characters give a small recall-oriented fallback signal.
    han = set(re.findall(r"[\u3400-\u9fff]", value))
    return latin | han


class ToolRetriever:
    """Filter by authority first, then rank relevant capabilities.

    MCP discovery is intentionally treated as untrusted capability data. Risk,
    specialist access, core tools, and dependencies come from application code.
    """

    def __init__(
        self,
        policies: dict[str, ToolPolicy] | None = None,
        *,
        top_k: int = 4,
    ) -> None:
        if top_k < 1:
            raise ValueError("top_k must be positive")
        self.policies = policies or DEFAULT_TOOL_POLICIES
        self.top_k = top_k
        self.rerank = os.getenv("AGENT_TOOL_RERANKER", "off") == "lexical"
        self.mode = os.getenv("AGENT_TOOL_RETRIEVAL_MODE", "lexical")
        if self.mode not in {"hybrid", "lexical"}:
            raise ValueError("Agent tool retrieval mode must be lexical or hybrid.")

    async def retrieve_for_request(
        self,
        discovered: list[dict[str, Any]],
        *,
        message: str,
        specialist: str,
        allowed_names: set[str],
    ) -> ToolRetrievalResult:
        args = {
            "message": message,
            "specialist": specialist,
            "allowed_names": allowed_names,
        }
        if self.mode != "hybrid":
            return self.retrieve(discovered, **args)
        candidates = self.retrieve(
            discovered, **args, candidate_limit=max(1, len(discovered))
        )
        if len(candidates.tools) <= self.top_k:
            return candidates
        try:
            async with asyncio.timeout(2):
                scores = await self._hybrid_scores(message, candidates.tools)
        except (EmbeddingError, TimeoutError, ValueError):
            return self.retrieve(discovered, **args)
        return self.retrieve(discovered, **args, relevance_scores=scores)

    async def _hybrid_scores(self, message: str, tools: list[dict]) -> dict[str, float]:
        chunks = [
            KnowledgeChunk(
                chunk_id=tool["name"],
                source_id="tool_catalog",
                title=tool["name"],
                source_type="tool_catalog",
                source_url=None,
                topic=None,
                species=None,
                trust_level="application",
                verified_at=None,
                heading_path=(),
                text=f"{' '.join(sorted(self.policies[tool['name']].keywords))} {tool.get('description', '')}"[
                    :2000
                ],
            )
            for tool in tools
        ]
        bm25 = BM25Index(chunks).search(message, limit=len(chunks))
        scores = {
            hit.chunk.chunk_id: 1 / (60 + rank) for rank, hit in enumerate(bm25, 1)
        }
        client = GeminiEmbeddingClient.from_environment()
        query, *vectors = await client.aembed(
            [message, *(f"{chunk.title} {chunk.text}" for chunk in chunks)],
            timeout_seconds=2,
        )
        query_norm = sqrt(sum(value * value for value in query))
        if not query_norm:
            return scores
        dense = []
        for chunk, vector in zip(chunks, vectors, strict=True):
            if len(vector) != len(query):
                raise EmbeddingError("Tool embedding coverage is inconsistent.")
            norm = sqrt(sum(value * value for value in vector))
            if norm:
                cosine = sum(a * b for a, b in zip(query, vector, strict=True)) / (
                    query_norm * norm
                )
                dense.append((cosine, chunk.chunk_id))
        for rank, (_, name) in enumerate(
            sorted(dense, key=lambda item: (-item[0], item[1])), 1
        ):
            scores[name] = scores.get(name, 0) + 1 / (60 + rank)
        if self.rerank:
            by_name = {chunk.chunk_id: chunk for chunk in chunks}
            shortlist = sorted(scores, key=lambda name: (-scores[name], name))[
                : 2 * self.top_k
            ]
            hits = [SearchHit(by_name[name], scores[name]) for name in shortlist]
            ranked = LexicalReranker().rerank(message, hits, limit=max(1, len(hits)))
            for rank, hit in enumerate(ranked, 1):
                scores[hit.chunk.chunk_id] = 1 + 1 / rank
        return scores

    def retrieve(
        self,
        discovered: Iterable[dict[str, Any]],
        *,
        message: str,
        specialist: str,
        allowed_names: set[str],
        allow_side_effects: bool = False,
        candidate_limit: int | None = None,
        relevance_scores: dict[str, float] | None = None,
    ) -> ToolRetrievalResult:
        available: dict[str, dict[str, Any]] = {}
        rejected: list[str] = []
        for tool in discovered:
            name = tool.get("name")
            if not isinstance(name, str) or name not in allowed_names:
                if isinstance(name, str):
                    rejected.append(name)
                continue
            policy = self.policies.get(name)
            if policy is None or specialist not in policy.specialists:
                rejected.append(name)
                continue
            if policy.risk != "read" and not allow_side_effects:
                rejected.append(name)
                continue
            available[name] = tool

        if not available:
            return ToolRetrievalResult([], [], sorted(set(rejected)))

        query_terms = _terms(message)
        scored: list[tuple[int, str]] = []
        for name, tool in available.items():
            policy = self.policies[name]
            description = str(tool.get("description", ""))
            schema = str(tool.get("inputSchema", tool.get("parameters", "")))
            lexical_overlap = len(
                query_terms & _terms(f"{name} {description} {schema}")
            )
            phrase_matches = sum(
                1
                for keyword in policy.keywords
                if keyword.casefold() in message.casefold()
            )
            core_bonus = 1 if specialist in policy.core_for else 0
            scored.append((phrase_matches * 10 + lexical_overlap + core_bonus, name))

        relevance_scores = relevance_scores or {}
        ranked = [
            name
            for _, name in sorted(
                scored,
                key=lambda item: (-relevance_scores.get(item[1], 0), -item[0], item[1]),
            )
        ]
        selected = ranked[: candidate_limit or self.top_k]
        # Core tools preserve recall for entity resolution. Dependency expansion
        # happens after ranking and never bypasses the permission filter.
        for name in sorted(available):
            if specialist in self.policies[name].core_for and name not in selected:
                selected.append(name)
        index = 0
        while index < len(selected):
            for dependency in sorted(self.policies[selected[index]].dependencies):
                if dependency in available and dependency not in selected:
                    selected.append(dependency)
            index += 1

        return ToolRetrievalResult(
            tools=[available[name] for name in selected],
            selected_names=selected,
            rejected_names=sorted(set(rejected)),
        )
