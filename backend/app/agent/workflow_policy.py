"""Version and expiry guards shared by durable approval workflows."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone


APPROVAL_WORKFLOW_VERSION = "approval-v2"


def new_approval_expiry() -> str:
    ttl_seconds = int(os.getenv("AGENT_APPROVAL_TTL_SECONDS", "86400"))
    if ttl_seconds < 60:
        raise ValueError("AGENT_APPROVAL_TTL_SECONDS must be at least 60")
    return (datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)).isoformat()


def validate_resumable_workflow(state: dict) -> None:
    version = state.get("workflow_version")
    if version != APPROVAL_WORKFLOW_VERSION:
        raise RuntimeError(
            "This pending approval uses an incompatible workflow version. "
            "Recreate the action before approving it."
        )
    expires_at = state.get("approval_expires_at")
    if not isinstance(expires_at, str):
        raise RuntimeError("This pending approval has no valid expiration time.")
    try:
        expiry = datetime.fromisoformat(expires_at)
    except ValueError as exc:
        raise RuntimeError(
            "This pending approval has an invalid expiration time."
        ) from exc
    if expiry.tzinfo is None or expiry.utcoffset() is None:
        raise RuntimeError("This pending approval expiration has no timezone.")
    if datetime.now(timezone.utc) >= expiry.astimezone(timezone.utc):
        raise RuntimeError(
            "This approval has expired. Recreate the action to continue."
        )
