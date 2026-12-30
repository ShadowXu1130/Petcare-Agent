import unittest
from unittest.mock import AsyncMock, patch

from backend.app.agent.tool_retrieval import ToolRetriever
from backend.app.retrieval.embedding_client import EmbeddingError


def tool(name: str, description: str = "") -> dict:
    return {
        "name": name,
        "description": description,
        "inputSchema": {"type": "object", "properties": {}},
    }


class ToolRetrievalTests(unittest.TestCase):
    def test_permission_filter_runs_before_relevance_ranking(self) -> None:
        discovered = [
            tool("list_pets"),
            tool("list_care_events", "care history"),
            tool("search_knowledge"),
            tool("confirm_care_event", "write care record"),
            *[tool(f"untrusted_{index}") for index in range(100)],
        ]

        result = ToolRetriever(top_k=1).retrieve(
            discovered,
            message="DouDou 最近的护理记录",
            specialist="household",
            allowed_names={
                "list_pets",
                "list_care_events",
                "search_knowledge",
                "confirm_care_event",
            },
        )

        self.assertIn("list_care_events", result.selected_names)
        self.assertIn("list_pets", result.selected_names)  # core entity resolver
        self.assertNotIn("search_knowledge", result.selected_names)
        self.assertNotIn("confirm_care_event", result.selected_names)

    def test_dependency_expansion_never_bypasses_allowlist(self) -> None:
        result = ToolRetriever(top_k=1).retrieve(
            [tool("summarize_care_events"), tool("list_pets")],
            message="生成就诊摘要",
            specialist="household",
            allowed_names={"summarize_care_events", "list_pets"},
        )

        self.assertEqual(
            set(result.selected_names), {"summarize_care_events", "list_pets"}
        )


class HybridToolRetrievalTests(unittest.IsolatedAsyncioTestCase):
    async def test_hybrid_ranking_uses_only_authorized_tools_and_falls_back(self):
        tools = [
            tool("list_pets", "pets"),
            tool("list_care_events", "care history"),
            tool("summarize_care_events", "visit summary"),
            tool("confirm_care_event", "private write"),
        ]
        args = {
            "message": "care history",
            "specialist": "household",
            "allowed_names": {item["name"] for item in tools},
        }
        with patch.dict("os.environ", {"AGENT_TOOL_RETRIEVAL_MODE": "hybrid"}):
            retriever = ToolRetriever(top_k=1)
        base = retriever.retrieve(tools, **args)
        embeddings = AsyncMock(return_value=[[1, 0], [0, 1], [0, 1], [1, 0]])
        with patch(
            "backend.app.agent.tool_retrieval.GeminiEmbeddingClient.from_environment"
        ) as factory:
            factory.return_value.aembed = embeddings
            result = await retriever.retrieve_for_request(tools, **args)
            self.assertIn("list_pets", result.selected_names)
            self.assertNotIn("confirm_care_event", result.selected_names)
            sent = embeddings.await_args.args[0]
            self.assertEqual(len(sent), 4)
            self.assertNotIn("private write", " ".join(sent))
            embeddings.side_effect = EmbeddingError("fixture failure")
            self.assertEqual(await retriever.retrieve_for_request(tools, **args), base)


if __name__ == "__main__":
    unittest.main()
