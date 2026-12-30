"""Replay fixed candidate answers and passages through the knowledge guard."""

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.services.mcp_agent import MCPToolCallingAgent


def evaluate() -> dict:
    citation = "Demo > Storage"
    cases = [
        (
            "negative-correct",
            "The blue box may not be opened.",
            "The blue box may not be opened.",
            True,
        ),
        (
            "negation-flipped",
            "The blue box may not be opened.",
            "The blue box may be opened.",
            False,
        ),
        (
            "condition-removed",
            "Open the drawer only if the latch is unlocked.",
            "Open the drawer.",
            False,
        ),
        (
            "quantity-correct",
            "There were 20 appointments.",
            "There were 20 appointments.",
            True,
        ),
        (
            "quantity-invented",
            "There were 20 appointments.",
            "There were 32 appointments.",
            False,
        ),
        (
            "wrong-subject",
            "There were 20 appointments.",
            "There were 20 vaccinations.",
            False,
        ),
        (
            "same-words-reversed-subject",
            "Mochi chased Milo.",
            "Milo chased Mochi.",
            False,
        ),
        (
            "quantity-borrowed-from-second-subject",
            "Mochi received 2 food pouches and Milo received 5 food pouches.",
            "Mochi received 5 food pouches.",
            False,
        ),
        (
            "extract-fact-from-compound-record",
            "Mochi received 2 food pouches and Milo received 5 food pouches.",
            "Mochi received 2 food pouches.",
            True,
        ),
    ]
    results = []
    for case, evidence, claim, expected in cases:
        candidate = f"{claim} ({citation})"
        outputs = [
            (
                "search_knowledge",
                {"results": [{"citation": citation, "text": evidence}]},
            )
        ]
        verified = MCPToolCallingAgent._sanitize_knowledge_answer(
            "Check the records.", candidate, outputs
        )
        results.append(
            {
                "case": case,
                "expected_accept": expected,
                "citation_only_correct": expected,
                "rules_correct": (verified == candidate) == expected,
            }
        )
    conflicts = [
        (
            "search_knowledge",
            {
                "results": [
                    {
                        "citation": "Register A",
                        "source_id": "a",
                        "text": "The blue box contains 4 tokens.",
                    },
                    {
                        "citation": "Register B",
                        "source_id": "b",
                        "text": "The blue box contains 7 tokens.",
                    },
                ]
            },
        )
    ]
    reply = MCPToolCallingAgent._sanitize_knowledge_answer(
        "How many tokens are in the blue box?",
        "The blue box contains 4 tokens. (Register A)",
        conflicts,
    )
    results.append(
        {
            "case": "conflicting-sources",
            "expected_accept": False,
            "citation_only_correct": False,
            "rules_correct": "appear to conflict" in reply,
        }
    )
    policy_cases = [
        ("advertisement-only", "How many tokens are in the blue box?", "advertisement"),
        (
            "irrelevant-source",
            "How many paper bags are in the basement?",
            "owner_document",
        ),
    ]
    for case, query, source_type in policy_cases:
        outputs = [
            (
                "search_knowledge",
                {
                    "results": [
                        {
                            "citation": citation,
                            "text": "The blue box contains 4 tokens.",
                            "source_type": source_type,
                        }
                    ]
                },
            )
        ]
        reply = MCPToolCallingAgent._sanitize_knowledge_answer(
            query,
            f"The blue box contains 4 tokens. ({citation})",
            outputs,
        )
        results.append(
            {
                "case": case,
                "expected_accept": False,
                "citation_only_correct": False,
                "rules_correct": reply
                == MCPToolCallingAgent._no_knowledge_answer(query),
            }
        )
    bilingual = (
        ("weight-en-to-zh", "Mochi weighed 4.2 kg.", "Mochi 的体重为 4.2 公斤。", True),
        ("weight-zh-to-en", "Mochi 的体重是 4200 克。", "Mochi weighed 4.2 kg.", True),
        (
            "weight-unit-mismatch",
            "Mochi weighed 4.2 kg.",
            "Mochi 的体重为 4.2 克。",
            False,
        ),
        ("weight-wrong-pet", "Mochi weighed 4.2 kg.", "Milo weighed 4.2 kg.", False),
        (
            "weight-negation-mismatch",
            "Mochi weighed 4.2 kg.",
            "Mochi 的体重不是 4.2 公斤。",
            False,
        ),
        (
            "weight-conflicts",
            "Mochi weighed 4.2 kg. Mochi weighed 5 kg.",
            "Mochi 的体重为 4.2 公斤。",
            False,
        ),
    )
    for case, evidence, claim, expected in bilingual:
        matches = MCPToolCallingAgent._knowledge_claims_supported(
            f"{claim} {citation}", [{"citation": citation, "text": evidence}]
        )
        results.append(
            {
                "case": case,
                "expected_accept": expected,
                "citation_only_correct": expected,
                "rules_correct": matches == expected,
            }
        )
    visit_dates = (
        (
            "visit-en-to-zh",
            "Mochi visited the clinic on 2026-12-03.",
            "Mochi 于2026年12月3日就诊。",
            True,
        ),
        (
            "visit-zh-to-en",
            "Mochi 于2026年12月3日就诊。",
            "Mochi visited the vet on 2026-12-03.",
            True,
        ),
        (
            "visit-date-swapped",
            "Mochi visited the clinic on 2026-12-03.",
            "Mochi 于2026年3月12日就诊。",
            False,
        ),
        (
            "visit-wrong-pet",
            "Mochi visited the clinic on 2026-12-03.",
            "Milo visited the clinic on 2026-12-03.",
            False,
        ),
        (
            "visit-invalid-date",
            "Mochi visited the clinic on 2026-12-03.",
            "Mochi 于2026年11月31日就诊。",
            False,
        ),
    )
    for case, evidence, claim, expected in visit_dates:
        matches = MCPToolCallingAgent._knowledge_claims_supported(
            f"{claim} {citation}", [{"citation": citation, "text": evidence}]
        )
        results.append(
            {
                "case": case,
                "expected_accept": expected,
                "citation_only_correct": expected,
                "rules_correct": matches == expected,
            }
        )
    return {
        "case_count": len(results),
        "citation_only_correct": sum(row["citation_only_correct"] for row in results),
        "rules_correct": sum(row["rules_correct"] for row in results),
        "cases": results,
    }


if __name__ == "__main__":
    report = evaluate()
    print(json.dumps(report, indent=2))
    sys.exit(report["rules_correct"] != report["case_count"])
