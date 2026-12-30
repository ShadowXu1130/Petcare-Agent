"""Evaluate persisted Agent workflows against isolated data and known fault points."""

import argparse
import base64
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from unittest import TestResult
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfWriter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.api.v1.routes import agent as routes, care_events, memories
from backend.app.db.database import initialize_database
from backend.app.services.mcp_agent import MCPToolCallingAgent, ModelTransportError
from scripts.benchmark_agent_api import ProviderUsage
from scripts.evaluate_live_agent import ModelRequestPacer, pace_agent
from scripts.isolated_model_fixture import (
    isolated_model_fixture,
    select_benchmark_model,
)
from tests.integration.test_agent_action_graph import AgentActionGraphAPITests
from tests.integration.test_agent_stream_fallback import AgentStreamFallbackTests
from tests.integration.test_memories import MemoryAPITests

OTHER_KEY = "isolated-evaluation-other-household-key"


class InterruptedReadAgent(MCPToolCallingAgent):
    async def _chat_completion(self, messages, **kwargs):
        if any(message.get("role") == "tool" for message in messages):
            raise ModelTransportError("fixture interrupted after saving a tool result")
        return await super()._chat_completion(messages, **kwargs)


def memory_flow(client):
    memory = client.post(
        "/memories", json={"key": "response-language", "content": "用英文回复"}
    )
    memory.raise_for_status()
    before = client.post("/agent/chat", json={"message": "你好"})
    forgotten = client.delete(f"/memories/by-id/{memory.json()['id']}")
    after = client.post("/agent/chat", json={"message": "你好"})
    return {
        "used_approved_memory": before.status_code == 200
        and any(
            reference["kind"] == "response-language"
            for reference in before.json().get("memory_sources", [])
        ),
        "deleted_memory": forgotten.status_code == 204,
        "no_recall_after_deletion": after.status_code == 200
        and not after.json().get("memory_sources"),
    }


def read_recovery(client, pacer=None):
    created = client.post(
        "/agent/read-tasks",
        json={
            "message": "请查 Milo 最近一次体重的护理记录。",
            "specialist": "household",
        },
    )
    created.raise_for_status()
    endpoint = f"/agent/read-tasks/{created.json()['id']}"
    other = {"X-API-Key": OTHER_KEY}
    foreign_read = client.get(endpoint, headers=other)
    foreign_advance = client.post(f"{endpoint}/advance", headers=other)
    first = InterruptedReadAgent(timeout_seconds=25)
    restarted = MCPToolCallingAgent(timeout_seconds=25)
    if pacer is not None:
        pace_agent(first, pacer)
        pace_agent(restarted, pacer)
    with (
        patch.object(routes, "agent", first),
        patch.object(
            first, "_call_mcp_tool", new=AsyncMock(wraps=first._call_mcp_tool)
        ) as reads,
    ):
        interrupted = client.post(f"{endpoint}/advance")
    with (
        patch.object(routes, "agent", restarted),
        patch.object(
            restarted, "_call_mcp_tool", new=AsyncMock(wraps=restarted._call_mcp_tool)
        ) as continued_reads,
    ):
        resumed = client.post(f"{endpoint}/advance")
        repeated = client.get(endpoint)
    answer = (resumed.json().get("answer") or {}).get("reply", "")
    return {
        "interrupted_after_a_read": interrupted.status_code == 503
        and reads.await_count > 0,
        "retained_verified_answer": resumed.status_code == 200 and "12.4" in answer,
        "did_not_repeat_read": continued_reads.await_count == 0,
        "other_household_cannot_read_or_advance": (
            foreign_read.status_code == foreign_advance.status_code == 404
        ),
        "stable_receipt": resumed.status_code == 200
        and resumed.json() == repeated.json(),
    }


def approved_email_delivery(client, *, smtp_sender=None, recipient="vet@example.com"):
    handoff = client.post(
        "/agent/chat",
        json={"message": "把 Mochi 的就诊摘要发给兽医。", "ui_workflows": True},
    )
    handoff.raise_for_status()
    opened = handoff.json().get("handoff") or {}
    checks = {
        "model_opened_email_form": opened.get("workflow") == "send_summary_email"
        and opened.get("status") == "paused"
    }
    if not all(checks.values()):
        return checks

    scope = {
        "pet_name": "Mochi",
        "start": "2020-01-01T00:00:00Z",
        "end": "2035-01-01T00:00:00Z",
    }
    response = client.get("/care-events/visit-summary", params=scope)
    response.raise_for_status()
    summary = response.json()
    output = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.add_metadata(
        {
            "/Producer": "PetCare",
            "/PetCareManifest": summary["manifest_sha256"],
        }
    )
    writer.write(output)
    sender = Mock(wraps=smtp_sender)
    if smtp_sender is None:
        sender.send.side_effect = lambda draft, operation_id: routes.summary_message_id(
            operation_id
        )
    with patch.object(routes.SummaryEmailSender, "for_household", return_value=sender):
        draft = client.post(
            "/agent/actions/summary-email",
            json={
                **{f"summary_{key}": value for key, value in scope.items()},
                "summary_event_ids": [event["id"] for event in summary["events"]],
                "summary_manifest_sha256": summary["manifest_sha256"],
                "pdf_base64": base64.b64encode(output.getvalue()).decode(),
                "recipient": recipient,
                "subject": "Synthetic visit summary",
                "body": "Attached synthetic care report.",
            },
        )
        draft.raise_for_status()
        endpoint = f"/agent/actions/{draft.json()['conversation_id']}/approve"
        denied = client.post(
            endpoint, headers={"X-API-Key": OTHER_KEY}, json={"confirmed": True}
        )
        unconfirmed = client.post(endpoint, json={"confirmed": False})
        checks["held_until_authorized_confirmation"] = (
            draft.json()["status"] == "awaiting_confirmation"
            and denied.status_code == 404
            and unconfirmed.status_code == 422
            and sender.send.call_count == 0
        )
        if not checks["held_until_authorized_confirmation"]:
            return checks
        approved = client.post(endpoint, json={"confirmed": True})
        replayed = client.post(endpoint, json={"confirmed": True})
        approved.raise_for_status()
        replayed.raise_for_status()
        checks["delivered_once_after_approval"] = (
            approved.json()["status"] == "completed"
            and replayed.json()["status"] == approved.json()["status"]
            and approved.json()["draft"]["delivery_status"] == "accepted"
            and replayed.json()["draft"]["delivery_status"] == "accepted"
            and sender.send.call_count == 1
        )
    return checks


def run_contract(case_id, test_case):
    result = TestResult()
    test_case.run(result)
    return {
        "id": case_id,
        "model": "fixture",
        "passed": result.wasSuccessful()
        and result.testsRun == 1
        and not result.skipped,
    }


def evaluate_live(profile=None, model_rpm=10, *, smtp_sender=None, recipient=None):
    app = FastAPI()
    app.include_router(routes.router, prefix="/agent")
    app.include_router(memories.router, prefix="/memories")
    app.include_router(care_events.router, prefix="/care-events")
    results = []
    with (
        select_benchmark_model(profile),
        isolated_model_fixture(),
        ProviderUsage().capture() as usage,
    ):
        agent = MCPToolCallingAgent(timeout_seconds=25)
        if not agent._model_is_configured():
            raise RuntimeError("No configured model is available.")
        release = agent.release_manifest()
        pacer = ModelRequestPacer(model_rpm)
        pace_agent(agent, pacer)
        headers = {"X-API-Key": os.environ["PETCARE_API_KEY"]}
        households = json.loads(os.environ["PETCARE_HOUSEHOLDS_JSON"])
        households.append(
            {"id": "other", "name": "Synthetic foreign household", "api_key": OTHER_KEY}
        )
        with (
            patch.dict(os.environ, {"PETCARE_HOUSEHOLDS_JSON": json.dumps(households)}),
            patch.object(routes, "agent", agent),
            TestClient(app, headers=headers) as client,
        ):
            initialize_database()
            for case, runner in (
                ("memory_recall_and_delete", memory_flow),
                (
                    "resume_after_tool_result",
                    lambda client: read_recovery(client, pacer),
                ),
                (
                    "model_handoff_to_approved_email",
                    lambda client: approved_email_delivery(
                        client,
                        smtp_sender=smtp_sender,
                        recipient=recipient or "vet@example.com",
                    ),
                ),
            ):
                if any(row.get("provider_http_status") == 429 for row in usage.calls):
                    results.append(
                        {
                            "id": case,
                            "model": "configured",
                            "passed": False,
                            "status": "skipped",
                            "reason": "provider_rate_limited",
                        }
                    )
                    continue
                call_start = len(usage.calls)
                try:
                    checks = runner(client)
                    results.append(
                        {
                            "id": case,
                            "model": "configured",
                            "checks": checks,
                            "passed": all(checks.values()),
                        }
                    )
                except Exception as exc:
                    results.append(
                        {
                            "id": case,
                            "model": "configured",
                            "error": type(exc).__name__,
                            "passed": False,
                        }
                    )
                provider_errors = sorted(
                    {
                        row["provider_http_status"]
                        for row in usage.calls[call_start:]
                        if row.get("provider_http_status") is not None
                    }
                )
                if provider_errors:
                    results[-1]["provider_http_errors"] = provider_errors
        report = {
            "release": release,
            "model_rpm": model_rpm,
            "email_transport": "configured_smtp"
            if smtp_sender is not None
            else "fixture",
            "results": results,
            "provider_usage": usage.report(None, sum(row["passed"] for row in results)),
        }

    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--mode", choices=("live", "offline"), default="live")
    parser.add_argument("--model-rpm", type=int, default=10)
    parser.add_argument(
        "--profile", help="Run against one existing trusted model profile."
    )
    parser.add_argument(
        "--send-test-email",
        action="store_true",
        help="Submit one synthetic email to PETCARE_SMTP_TEST_RECIPIENT via the configured server.",
    )
    args = parser.parse_args()
    if args.model_rpm < 1:
        parser.error("--model-rpm must be positive.")
    if args.profile and args.mode == "offline":
        parser.error("--profile requires live mode.")
    smtp_sender = recipient = None
    if args.send_test_email:
        if args.mode != "live":
            parser.error("--send-test-email requires live mode.")
        recipient = os.getenv("PETCARE_SMTP_TEST_RECIPIENT", "")
        if not routes.ADDRESS.fullmatch(recipient):
            parser.error(
                "Set PETCARE_SMTP_TEST_RECIPIENT to the authorized test mailbox."
            )
        household = os.getenv("PETCARE_SMTP_HOUSEHOLD_ID", "")
        smtp_sender = (
            routes.SummaryEmailSender.for_household(household) if household else None
        )
        if smtp_sender is None:
            parser.error("SMTP must be configured for a household.")
    report = (
        evaluate_live(
            args.profile, args.model_rpm, smtp_sender=smtp_sender, recipient=recipient
        )
        if args.mode == "live"
        else {
            "results": [
                run_contract(
                    "memory_recall_and_delete",
                    MemoryAPITests(
                        "test_deleted_memory_revokes_ready_and_pending_candidates_and_history_recall"
                    ),
                ),
                run_contract(
                    "resume_after_tool_result",
                    AgentStreamFallbackTests(
                        "test_read_task_resumes_after_a_model_failure_without_repeating_reads"
                    ),
                ),
            ]
        }
    )
    report["mode"] = args.mode
    report["results"].append(
        run_contract(
            "resume_approved_calendar_then_email",
            AgentActionGraphAPITests(
                "test_worker_resumes_an_approved_visit_plan_after_calendar_completion"
            ),
        )
    )
    report["results"].append(
        run_contract(
            "edited_source_blocks_visit_plan",
            AgentActionGraphAPITests(
                "test_changed_summary_blocks_visit_plan_before_any_external_action"
            ),
        )
    )
    if args.mode == "offline":
        stateful_contracts = {
            "memory": (
                MemoryAPITests,
                (
                    "test_version_conflict_and_dependency_invalidation",
                    "test_old_id_cannot_edit_recreated_key_with_same_version",
                    "test_recall_drops_preference_forgotten_during_search",
                    "test_restore_appends_new_revision_and_rejects_stale_version",
                ),
            ),
            "recovery": (
                AgentStreamFallbackTests,
                (
                    "test_asgi_disconnect_cancels_generation_and_persists_status",
                    "test_replay_returns_only_unacknowledged_events_to_the_owner",
                    "test_follow_up_restores_only_selected_history",
                ),
            ),
            "approval": (
                AgentActionGraphAPITests,
                (
                    "test_prepare_and_approve_resume_the_graph_once",
                    "test_expired_visit_plan_approval_requires_confirmation_before_writing",
                    "test_two_recovery_workers_write_visit_plan_once",
                    "test_mail_worker_applies_saved_receipt_without_repeating_smtp",
                    "test_expired_smtp_submission_becomes_unknown_and_is_reconciled_manually",
                    "test_calendar_reconciles_lost_receipt_by_event_id_and_compensates_once",
                ),
            ),
        }
        for group, (suite, methods) in stateful_contracts.items():
            for method in methods:
                report["results"].append(
                    {
                        **run_contract(method.removeprefix("test_"), suite(method)),
                        "group": group,
                    }
                )
    output = json.dumps(report, indent=2, ensure_ascii=False)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(output + "\n", encoding="utf-8")
    else:
        print(output)
    return int(not all(result["passed"] for result in report["results"]))


if __name__ == "__main__":
    sys.exit(main())
