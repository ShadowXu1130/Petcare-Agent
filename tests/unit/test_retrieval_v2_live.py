from types import SimpleNamespace

from scripts.evaluate_retrieval_v2_live import score


def test_live_score_distinguishes_quote_from_citation():
    case = {"relevant_source_ids": ["target"], "query_type": "en_fact"}
    fact = "The latest portion was 11 g."
    documents = {"target": SimpleNamespace(content=fact)}
    response = {"answer": fact, "source_ids": ["other"]}
    assert score(case, documents, {"target", "other"}, response) == {
        "correct_citations": False,
        "correct_evidence_quote": True,
    }


def test_live_score_requires_refusal_without_citations():
    case = {"relevant_source_ids": []}
    answer = {"answer": "UNSUPPORTED", "source_ids": []}
    assert score(case, {}, {"target"}, answer) == {"correct_refusal": True}
    assert score(case, {}, {"target"}, {**answer, "source_ids": ["target"]}) == {
        "correct_refusal": False,
    }
