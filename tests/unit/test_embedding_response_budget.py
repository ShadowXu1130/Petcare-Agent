from unittest import TestCase
from unittest.mock import patch

from backend.app.retrieval.embedding_client import GeminiEmbeddingClient


class EmbeddingResponseBudgetTests(TestCase):
    def test_default_batch_retains_finite_response_bound_with_vector_headroom(self):
        client = GeminiEmbeddingClient(api_key="fixture")
        payload = {"data": [{"embedding": [0.5]}] * 32}
        with patch(
            "backend.app.retrieval.embedding_client.bounded_json", return_value=payload
        ) as read:
            self.assertEqual(len(client.embed(["fictional text"] * 32)), 32)
        self.assertGreater(read.call_args.kwargs["max_bytes"], 2_000_000)
        self.assertLessEqual(read.call_args.kwargs["max_bytes"], 8_000_000)
