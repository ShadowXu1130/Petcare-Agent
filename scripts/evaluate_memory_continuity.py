"""Evaluate history continuity and memory lifecycle in an isolated fixture."""

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.agent.context_manager import conservative_token_count
from backend.app.agent.decision_summary import MEMORY_PREFIX
from scripts.isolated_model_fixture import isolated_model_fixture


def evaluate() -> dict:
    from backend.app.api.v1.routes.agent import (
        load_chat_context,
        memories,
        save_chat_history,
    )
    from backend.app.services.memory_privacy import save_memory_settings

    household = "default"
    cases = []
    with (
        isolated_model_fixture(),
        patch.dict(os.environ, {"PETCARE_MEMORY_HYBRID": "0"}),
    ):

        def remember(key, text, version=None):
            return memories.remember(
                household_id=household,
                namespace="profile",
                memory_key=key,
                content=text,
                tags=[],
                expected_version=version,
            )

        def check(case_id, query, *, required=(), forbidden=(), parent=None):
            context, _ = load_chat_context(parent, household, query)
            text = "\n".join(item["content"] for item in context)
            missing = sum(phrase not in text for phrase in required)
            unwanted = sum(phrase in text for phrase in forbidden)
            cases.append(
                {
                    "id": case_id,
                    "passed": not missing and not unwanted,
                    "missing_memories": missing,
                    "unexpected_memories": unwanted,
                    "memory_tokens_estimated": sum(
                        conservative_token_count(item["content"])
                        for item in context
                        if item["content"].startswith(MEMORY_PREFIX)
                    ),
                }
            )

        original = remember("response-language", "用英文回复")
        remember("mochi-food", "Mochi likes wet food")
        remember("milo-food", "Milo prefers dry food")
        parent = None
        for index in range(25):
            turn = f"{index + 1:032x}"
            save_chat_history(
                turn,
                household,
                "Mochi checkup prefers a blue cat carrier."
                if index == 0
                else f"Synthetic neutral turn {index}",
                {"reply": "Recorded for the fixture."},
                parent,
            )
            parent = turn
        check(
            "recall-active-profile", "继续咨询", required=("用英文回复",), parent=parent
        )
        check(
            "isolate-pet",
            "Mochi food preferences",
            required=("Mochi likes wet food",),
            forbidden=("Milo prefers dry food",),
            parent=parent,
        )
        check(
            "omit-unrelated",
            "Annual tax report",
            forbidden=("Mochi likes wet food", "Milo prefers dry food"),
            parent=parent,
        )
        check(
            "recall-old-history",
            "之前 Mochi checkup",
            required=("blue cat carrier",),
            parent=parent,
        )
        remember("response-language", "用中文回复", original["version"])
        check(
            "latest-version-only",
            "继续咨询",
            required=("用中文回复",),
            forbidden=("用英文回复",),
            parent=parent,
        )
        memories.forget(
            household_id=household, namespace="profile", memory_key="response-language"
        )
        check(
            "forgotten-profile",
            "之前请用中文回复吗",
            forbidden=("用中文回复", "用英文回复"),
            parent=parent,
        )
        save_memory_settings(
            household, {"recall_enabled": False, "suggestions_enabled": True}
        )
        check(
            "recall-disabled",
            "Mochi food preferences",
            forbidden=("Mochi likes wet food",),
            parent=parent,
        )
    return {
        "history_turns": 25,
        "total": len(cases),
        "passed": sum(item["passed"] for item in cases),
        "cases": cases,
    }


if __name__ == "__main__":
    report = evaluate()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["passed"] == report["total"] else 1)
