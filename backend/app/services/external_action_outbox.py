"""Persist external approvals, execution leases and receipts with the business draft."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from backend.app.db.repositories.conversation_repository import ConversationRepository


class ExternalActionOutbox:
    LEASE_SECONDS = 90
    MAX_ATTEMPTS = 5

    def __init__(self, conversations: ConversationRepository) -> None:
        self.conversations = conversations

    def claim(self, state: dict, *, updates: dict) -> dict | None:
        draft = state["draft"]
        now = datetime.now(timezone.utc)
        due = state.get("external_work_at")
        if isinstance(due, str):
            due = datetime.fromisoformat(due)
        if draft.get("_external_claim") and (due is None or due > now):
            return None
        claimed = {
            **draft,
            **updates,
            "_external_claim": uuid4().hex,
            "_external_attempts": draft.get("_external_attempts", 0) + 1,
        }
        return (
            claimed
            if self._transition(
                state, draft=claimed, due=now + timedelta(seconds=self.LEASE_SECONDS)
            )
            else None
        )

    def _transition(
        self,
        state: dict,
        *,
        draft: dict,
        due: datetime | None,
        status: str | None = None,
    ) -> bool:
        return self.conversations.transition_pending(
            state["conversation_id"],
            household_id=state["household_id"],
            expected_status=state["status"],
            status=status or state["status"],
            expected_draft=state["draft"],
            draft=draft,
            external_work_at=due,
        )

    def record(self, state: dict, *, status: str, values: dict) -> None:
        """Commit the receipt before updating the user-facing operation state."""
        recorded = {
            **state["draft"],
            "_external_receipt": {"status": status, "values": values},
        }
        if self._transition(state, draft=recorded, due=datetime.now(timezone.utc)):
            self.apply({**state, "draft": recorded})

    def apply(self, state: dict) -> None:
        receipt = state["draft"]["_external_receipt"]
        finalized = {
            name: value
            for name, value in state["draft"].items()
            if name
            not in {"_external_claim", "_external_attempts", "_external_receipt"}
        }
        self._transition(
            state,
            draft={**finalized, **receipt["values"]},
            due=None,
            status=receipt["status"],
        )

    def release(
        self, state: dict, *, draft: dict, retry_delay: int | None = None
    ) -> None:
        draft = dict(draft)
        draft.pop("_external_claim", None)
        due = (
            datetime.now(timezone.utc) + timedelta(seconds=retry_delay)
            if retry_delay is not None
            else None
        )
        self._transition(state, draft=draft, due=due)

    @staticmethod
    def retry_delay(draft: dict) -> int:
        return min(15 * 2 ** min(draft["_external_attempts"] - 1, 4), 120)
