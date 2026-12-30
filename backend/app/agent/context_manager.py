"""Deterministic context budgeting that preserves safety and task state."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from backend.app.agent.decision_summary import (
    CONSTRAINT,
    DECISION_PREFIX,
    MEMORY_PREFIX,
    task_excerpts,
)
from backend.app.agent.tool_observation import tool_feedback_observation, tool_outcome


TokenCounter = Callable[[str], int]
_SUMMARY_PREFIX = "Past context. "
_TASK_PREFIX = "Prior user: "
_ACTIVE_PREFIX = "Current turn execution history. Use only available data for facts. "


def conservative_token_count(text: str) -> int:
    """Conservative tokenizer-independent estimate for mixed Chinese/English.

    Callers can inject the provider tokenizer. The fallback deliberately
    overestimates Han characters and JSON punctuation instead of using raw
    character count as if it were an exact token count.
    """

    han = len(re.findall(r"[\u3400-\u9fff]", text))
    other = len(text) - han
    return han + max(1, (other + 2) // 3)


@dataclass(frozen=True)
class ContextBuildResult:
    messages: list[dict[str, Any]]
    estimated_tokens: int
    compressed: bool
    evicted_messages: int


class ContextManager:
    """Keep system/current input, compact older history, and preserve tool pairs."""

    def __init__(
        self,
        *,
        max_input_tokens: int = 12000,
        response_reserve_tokens: int = 2000,
        counter: TokenCounter = conservative_token_count,
        history_token_limit: int | None = None,
        memory_token_limit: int | None = None,
    ) -> None:
        if max_input_tokens <= response_reserve_tokens:
            raise ValueError("input token budget must exceed the response reserve")
        self.max_input_tokens = max_input_tokens
        self.response_reserve_tokens = response_reserve_tokens
        self.counter = counter
        self.history_token_limit = history_token_limit
        self.memory_token_limit = memory_token_limit

    def build(
        self,
        *,
        system: dict[str, Any],
        history: list[dict[str, Any]],
        current_user: dict[str, Any],
        current_turn: list[dict[str, Any]] | None = None,
        active_receipts: list[dict[str, Any]] | None = None,
    ) -> ContextBuildResult:
        budget = self.max_input_tokens - self.response_reserve_tokens
        active_turn = list(current_turn or [current_user])
        if active_turn[0] is not current_user:
            raise ValueError("current turn must start with the current user message")
        fixed = [system, *(active_receipts or [])]
        if self._cost([*fixed, current_user]) > budget:
            raise ValueError(
                "system prompt and current request exceed the input budget"
            )
        original_turn = active_turn.copy()
        active_note = self._compact_active_turn(fixed, active_turn, budget)
        required_cost = self._cost([*fixed, *active_note, *active_turn])
        history_budget = budget - required_cost
        if self.history_token_limit is not None:
            history_budget = min(history_budget, self.history_token_limit)

        groups = self._message_groups(history)
        kept: list[list[dict[str, Any]]] = []
        used = 0
        memory_used = 0
        for group in reversed(groups):
            cost = self._cost(group)
            if used + cost > history_budget:
                continue
            content = group[0].get("content")
            if (
                group[0].get("role") == "system"
                and isinstance(content, str)
                and content.startswith(MEMORY_PREFIX)
                and self.memory_token_limit is not None
            ):
                if memory_used + cost > self.memory_token_limit:
                    continue
                memory_used += cost
            kept.append(group)
            used += cost
        kept.reverse()
        kept_ids = {id(message) for group in kept for message in group}
        compacted: list[dict[str, Any]] = []
        evicted = [message for message in history if id(message) not in kept_ids]
        uncompressed_history = kept.copy(), evicted, used
        while evicted:
            summary = self._history_summary(
                evicted, history_budget - used, allow_partial=not kept
            )
            if summary:
                compacted.append(summary)
                used += self._cost([summary])
                break
            if not kept:
                kept, evicted, used = uncompressed_history
                break
            removed = kept.pop(0)
            kept_ids.difference_update(map(id, removed))
            used -= self._cost(removed)
            evicted = [message for message in history if id(message) not in kept_ids]

        messages = [*fixed, *active_note, *compacted]
        messages.extend(message for group in kept for message in group)
        messages.extend(active_turn)
        return ContextBuildResult(
            messages=messages,
            estimated_tokens=required_cost + used,
            compressed=bool(evicted or active_turn != original_turn),
            evicted_messages=len(evicted),
        )

    def rebuild(self, messages: list[dict[str, Any]]) -> ContextBuildResult:
        """Re-budget a complete model request, including the active tool trajectory."""

        if not messages or messages[0].get("role") != "system":
            raise ValueError("model context must start with a system message")
        current_user_index = next(
            (
                index
                for index in range(len(messages) - 1, 0, -1)
                if messages[index].get("role") == "user"
            ),
            None,
        )
        if current_user_index is None:
            raise ValueError("model context must contain a current user message")
        current_user = messages[current_user_index]
        history = []
        active_receipts = []
        for message in messages[1:current_user_index]:
            content = message.get("content")
            if (
                message.get("role") == "system"
                and isinstance(content, str)
                and content.startswith(_ACTIVE_PREFIX)
            ):
                active_receipts.append(message)
            else:
                history.append(message)
        return self.build(
            system=messages[0],
            history=history,
            current_user=current_user,
            current_turn=messages[current_user_index:],
            active_receipts=active_receipts,
        )

    def _cost(self, messages: list[dict[str, Any]]) -> int:
        return sum(
            self.counter(json.dumps(message, ensure_ascii=False, sort_keys=True)) + 4
            for message in messages
        )

    def estimate_tokens(self, messages: list[dict[str, Any]]) -> int:
        return self._cost(messages)

    def _compact_active_turn(
        self, fixed: list[dict[str, Any]], turn: list[dict[str, Any]], budget: int
    ) -> list[dict[str, str]]:
        if self._cost([*fixed, *turn]) <= budget:
            return []
        original_results = {
            message["tool_call_id"]: message
            for message in turn
            if message.get("role") == "tool" and "tool_call_id" in message
        }
        observations = sorted(
            (
                index
                for index, message in enumerate(turn)
                if message.get("role") == "tool"
            ),
            key=lambda index: self._cost([turn[index]]),
            reverse=True,
        )
        minimal_results = []
        for index in observations:
            message = turn[index]
            observation = tool_feedback_observation(message.get("content"))
            outcome = tool_outcome(observation)
            data = observation.get("data")
            compact: dict[str, Any] = {
                "status": outcome["status"],
                "context_truncated": True,
            }
            if "error_code" in outcome:
                compact["error"] = {"error": outcome["error_code"]}
                if "retryable" in outcome:
                    compact["error"]["retryable"] = outcome["retryable"]
            if "artifact_id" in outcome:
                compact["data"] = {"artifact_id": outcome["artifact_id"]}
            minimal_results.append(
                (index, json.dumps(compact, ensure_ascii=False, separators=(",", ":")))
            )
            # Keep small, verified aggregates and exact scopes when available.
            if isinstance(data, dict) and outcome["status"] == "ok":
                for key in (
                    "pet_name",
                    "start",
                    "end",
                    "total_events",
                    "counts_by_type",
                    "feeding_quantity_totals",
                    "has_more",
                ):
                    if (
                        key in data
                        and self.counter(json.dumps(data[key], ensure_ascii=False))
                        <= 80
                    ):
                        compact.setdefault("data", {})[key] = data[key]
            replacement = {
                **message,
                "content": json.dumps(
                    compact, ensure_ascii=False, separators=(",", ":")
                ),
            }
            if self._cost([replacement]) < self._cost([message]):
                turn[index] = replacement
            if self._cost([*fixed, *turn]) <= budget:
                return []
        for index, content in minimal_results:
            replacement = {**turn[index], "content": content}
            if self._cost([replacement]) < self._cost([turn[index]]):
                turn[index] = replacement
            if self._cost([*fixed, *turn]) <= budget:
                return []

        # Keep the newest batch in provider format. Older completed batches may
        # move into an execution summary only when every outcome fits.
        batches = [
            group
            for group in self._message_groups(turn[1:])
            if group[0].get("tool_calls") and self._complete_batch(group)
        ]
        outcomes = []
        for group in batches[:-1]:
            outcomes.extend(self._tool_receipts(group))
            removed = set(map(id, group))
            turn[:] = [message for message in turn if id(message) not in removed]
            note = {
                "role": "system",
                "content": _ACTIVE_PREFIX
                + json.dumps(outcomes, ensure_ascii=False, separators=(",", ":")),
            }
            if self._cost([*fixed, note, *turn]) <= budget:
                for index in reversed(range(len(turn))):
                    message = turn[index]
                    if message.get("role") != "tool":
                        continue
                    original = original_results.get(message.get("tool_call_id"))
                    if original is not None:
                        turn[index] = original
                        if self._cost([*fixed, note, *turn]) > budget:
                            turn[index] = message
                return [note]
        raise ValueError("current tool trajectory exceeds the input budget")

    @staticmethod
    def _complete_batch(group: list[dict[str, Any]]) -> bool:
        calls = [call.get("id") for call in group[0]["tool_calls"]]
        responses = [message.get("tool_call_id") for message in group[1:]]
        return (
            all(isinstance(call, str) and call for call in calls)
            and all(isinstance(response, str) for response in responses)
            and len(set(calls)) == len(calls) == len(responses)
            and set(calls) == set(responses)
        )

    @staticmethod
    def _tool_receipts(group: list[dict[str, Any]]) -> list[dict[str, Any]]:
        names = {
            call["id"]: (call.get("function") or {}).get("name", "")
            for call in group[0]["tool_calls"]
        }
        receipts = []
        for message in group[1:]:
            call_id = message["tool_call_id"]
            name = names[call_id]
            receipt = tool_outcome(tool_feedback_observation(message.get("content")))
            if re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", call_id):
                receipt["call_id"] = call_id
            if isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", name):
                receipt["tool"] = name
            receipts.append(receipt)
        return receipts

    @staticmethod
    def _message_groups(history: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
        groups: list[list[dict[str, Any]]] = []
        index = 0
        while index < len(history):
            message = history[index]
            if message.get("role") == "assistant" and message.get("tool_calls"):
                group = [message]
                index += 1
                while index < len(history) and history[index].get("role") == "tool":
                    group.append(history[index])
                    index += 1
                if ContextManager._complete_batch(group):
                    groups.append(group)
                continue
            # A tool result must never be retained without its assistant call.
            if message.get("role") != "tool":
                groups.append([message])
            index += 1
        return groups

    def _history_summary(
        self, messages: list[dict[str, Any]], budget: int, *, allow_partial: bool
    ) -> dict[str, str] | None:
        decisions: list[dict] = []

        def render(receipts: list, excerpts: list) -> dict[str, str]:
            if (
                not receipts
                and not decisions
                and excerpts
                and all("user" in item for item in excerpts)
            ):
                return {
                    "role": "system",
                    "content": _TASK_PREFIX
                    + "\n".join(item["user"] for item in excerpts),
                }
            payload = {}
            if receipts:
                payload["tools"] = receipts
            if excerpts:
                payload["excerpts"] = excerpts
            if decisions:
                payload["decisions"] = decisions
            return {
                "role": "system",
                "content": _SUMMARY_PREFIX
                + json.dumps(
                    payload,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            }

        receipts = []
        excerpts = []
        # Reserve space for the newest omitted task and its complete constraints.
        for message in reversed(messages):
            content = message.get("content")
            if not isinstance(content, str):
                continue
            if message.get("role") == "user":
                candidates = task_excerpts(content)
            elif message.get("role") == "system" and content.startswith(_TASK_PREFIX):
                candidates = content[len(_TASK_PREFIX) :].splitlines()
            elif message.get("role") == "system" and content.startswith(
                _SUMMARY_PREFIX
            ):
                candidates = [
                    item["user"]
                    for item in self._summary_payload(content, _SUMMARY_PREFIX).get(
                        "excerpts", []
                    )
                    if "user" in item
                ]
            else:
                continue
            if candidates:
                newest_task = [{"user": part} for part in candidates]
                if self._cost([render(receipts, newest_task)]) <= budget:
                    excerpts = newest_task
                elif not allow_partial:
                    return None
                else:
                    # A smaller budget can still hold complete user constraints.
                    for excerpt in newest_task:
                        if CONSTRAINT.search(excerpt["user"]):
                            updated = [*excerpts, excerpt]
                            if self._cost([render(receipts, updated)]) <= budget:
                                excerpts = updated
                break
        groups = self._message_groups(messages)
        for group in reversed(groups):
            if not group[0].get("tool_calls"):
                continue
            updated = self._tool_receipts(group) + receipts
            if self._cost([render(updated, excerpts)]) <= budget:
                receipts = updated
            elif not allow_partial:
                return None
        for message in reversed(messages[-16:]):
            content = message.get("content")
            if message.get("role") != "user" or not isinstance(content, str):
                continue
            for part in task_excerpts(content):
                excerpt = {"user": part}
                if CONSTRAINT.search(part) and excerpt not in excerpts:
                    updated = [excerpt, *excerpts]
                    if self._cost([render(receipts, updated)]) <= budget:
                        excerpts = updated
        for message in reversed(messages):
            content = message.get("content")
            if message.get("role") != "system" or not isinstance(content, str):
                continue
            if content.startswith(DECISION_PREFIX):
                payload = self._summary_payload(content, DECISION_PREFIX)
                previous_decisions = [payload] if payload else []
            elif content.startswith(_SUMMARY_PREFIX):
                payload = self._summary_payload(content, _SUMMARY_PREFIX)
                previous_decisions = payload.get("decisions", [])
                updated = payload.get("tools", []) + receipts
                if self._cost([render(updated, excerpts)]) <= budget:
                    receipts = updated
            else:
                continue
            for decision in reversed(previous_decisions):
                decisions.insert(0, decision)
                if self._cost([render(receipts, excerpts)]) > budget:
                    decisions.pop(0)
        for message in reversed(messages[-16:]):
            content = message.get("content")
            if message.get("role") not in {"user", "assistant"} or not isinstance(
                content, str
            ):
                continue
            if not content.strip():
                continue
            # Whole messages avoid clipping negations, quantities or dates.
            excerpt = {message["role"]: content}
            if excerpt in excerpts:
                continue
            updated = [excerpt, *excerpts]
            if self._cost([render(receipts, updated)]) <= budget:
                excerpts = updated
        return render(receipts, excerpts) if receipts or excerpts or decisions else None

    @staticmethod
    def _summary_payload(content: str, prefix: str) -> dict[str, Any]:
        try:
            value = json.loads(content[len(prefix) :])
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}
