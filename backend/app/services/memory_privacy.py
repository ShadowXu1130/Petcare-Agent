"""Household-scoped privacy controls shared by memory reads, writes, and workers."""

from collections import defaultdict
from contextlib import contextmanager
from hashlib import sha256
import json
import re
from unicodedata import normalize

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from backend.app.db.database import repository_connect
from backend.app.db.models.supporting import (
    AgentConversation,
    AgentMemory,
    MemorySettings,
    MemorySuggestion,
    MemoryTombstone,
)
from backend.app.db.models import Household


@contextmanager
def memory_connection(household_id: str):
    with repository_connect() as connection:
        if connection.dialect.name == "postgresql":
            connection.execute(
                text(
                    "SELECT set_config('petcare.memory_household_id', :household, true)"
                ),
                {"household": household_id},
            )
        yield connection


def lock_memory_household(connection, household_id: str) -> None:
    connection.execute(
        update(Household)
        .where(Household.id == household_id)
        .values(name=Household.name)
    )


def memory_households() -> list[str]:
    with repository_connect() as connection:
        return list(connection.execute(select(Household.id)).scalars())


def memory_settings(household_id: str) -> dict[str, bool]:
    with memory_connection(household_id) as connection:
        row = (
            connection.execute(
                select(
                    MemorySettings.recall_enabled, MemorySettings.suggestions_enabled
                ).where(MemorySettings.household_id == household_id)
            )
            .mappings()
            .one_or_none()
        )
    return (
        dict(row)
        if row is not None
        else {"recall_enabled": True, "suggestions_enabled": True}
    )


def save_memory_settings(household_id: str, values: dict[str, bool]) -> dict[str, bool]:
    with memory_connection(household_id) as connection:
        lock_memory_household(connection, household_id)
        insert = pg_insert if connection.dialect.name == "postgresql" else sqlite_insert
        connection.execute(
            insert(MemorySettings)
            .values(household_id=household_id, **values)
            .on_conflict_do_update(
                index_elements=[MemorySettings.household_id], set_=values
            )
        )
        if not values["suggestions_enabled"]:
            connection.execute(
                update(MemorySuggestion)
                .where(
                    MemorySuggestion.household_id == household_id,
                    MemorySuggestion.status.in_(["pending", "ready"]),
                )
                .values(status="dismissed", result_json=None)
            )
    return values


def contains_credential(value: str) -> bool:
    return bool(
        re.search(
            r"(?:password|passphrase|api[ _-]?key|access[ _-]?token|secret|密码|验证码|密钥|身份证)\s*(?:[:=：]|\b(?:is)\b)\s*\S+"
            r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk-[A-Za-z0-9_-]{12,}|\bBearer\s+[\w.-]{12,}",
            value,
            re.I,
        )
    )


def _normalize(value: str) -> str:
    return " ".join(re.findall(r"[\w]+", normalize("NFKC", value).casefold()))


def _digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


class ForgetFilter:
    def __init__(self, markers: list[tuple[str, int]]) -> None:
        self.markers = defaultdict(set)
        for digest, size in markers:
            self.markers[size].add(digest)

    def matches(self, text: str) -> bool:
        if not self.markers:
            return False
        value = _normalize(text)
        for size, digests in self.markers.items():
            if size < 4:
                if _digest(value) in digests or any(
                    _digest(word) in digests for word in value.split()
                ):
                    return True
                continue
            if any(
                _digest(value[start : start + size]) in digests
                for start in range(len(value) - size + 1)
            ):
                return True
        return False

    def matches_payload(self, value) -> bool:
        if isinstance(value, str):
            return self.matches(value)
        if isinstance(value, dict):
            return any(self.matches_payload(item) for item in value.values())
        if isinstance(value, (list, tuple)):
            return any(self.matches_payload(item) for item in value)
        return False


def forget_filter(household_id: str, *, include_expired: bool = False) -> ForgetFilter:
    with memory_connection(household_id) as connection:
        markers = list(
            connection.execute(
                select(MemoryTombstone.digest, MemoryTombstone.content_length).where(
                    MemoryTombstone.household_id == household_id
                )
            ).all()
        )
        if include_expired:
            from datetime import datetime, timezone

            expired = connection.execute(
                select(AgentMemory.content, AgentMemory.revisions_json).where(
                    AgentMemory.household_id == household_id,
                    AgentMemory.expires_at <= datetime.now(timezone.utc),
                )
            ).mappings()
            for row in expired:
                for content in _memory_contents(row):
                    if canonical := _normalize(content):
                        markers.append((_digest(canonical), len(canonical)))
    return ForgetFilter(markers)


def has_forgotten_content(household_id: str, payload) -> bool:
    return forget_filter(household_id, include_expired=True).matches_payload(payload)


def _memory_contents(row):
    return [
        row["content"],
        *(item["content"] for item in json.loads(row["revisions_json"])),
    ]


def remember_forgotten(connection, household_id: str, rows) -> None:
    if not rows:
        return
    insert = pg_insert if connection.dialect.name == "postgresql" else sqlite_insert
    markers = set()
    for row in rows:
        for content in _memory_contents(row):
            if canonical := _normalize(content):
                markers.add((_digest(canonical), len(canonical)))
                connection.execute(
                    insert(MemoryTombstone)
                    .values(
                        household_id=household_id,
                        digest=_digest(canonical),
                        content_length=len(canonical),
                    )
                    .on_conflict_do_nothing()
                )
    forgotten = ForgetFilter(list(markers))
    queue = MemorySuggestion.__table__
    turns = AgentConversation.__table__
    pending = connection.execute(
        select(queue.c.turn_id, queue.c.result_json, turns.c.original_message)
        .join(
            turns,
            (turns.c.conversation_id == queue.c.turn_id)
            & (turns.c.household_id == queue.c.household_id),
        )
        .where(
            queue.c.household_id == household_id,
            queue.c.status.in_(["pending", "ready"]),
        )
    ).mappings()
    dismiss = []
    for item in pending:
        result = json.loads(item["result_json"]) if item["result_json"] else {}
        if forgotten.matches(item["original_message"]) or forgotten.matches(
            result.get("content", "")
        ):
            dismiss.append(item["turn_id"])
    for offset in range(0, len(dismiss), 200):
        connection.execute(
            update(queue)
            .where(
                queue.c.household_id == household_id,
                queue.c.turn_id.in_(dismiss[offset : offset + 200]),
            )
            .values(status="dismissed", result_json=None)
        )
