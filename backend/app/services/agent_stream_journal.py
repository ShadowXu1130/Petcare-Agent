"""Replay the public delivery of an existing run without invoking the agent."""

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, insert, select

from backend.app.db.database import repository_connect
from backend.app.db.models.supporting import AgentStreamEvent

TERMINAL_EVENTS = frozenset({"done", "error"})
EVENT_RETENTION = timedelta(minutes=15)


def frame(name: str, data: dict, sequence: int | None = None) -> str:
    cursor = f"id: {sequence}\n" if sequence is not None else ""
    return f"{cursor}event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class AgentStreamJournal:
    def __init__(self, household_id: str, run_id: str):
        self.household_id = household_id
        self.run_id = run_id
        self.sequence = 0
        self.finished = False
        self.expires_at = datetime.now(timezone.utc) + EVENT_RETENTION

    def append(self, name: str, data: dict) -> str:
        if self.finished:
            raise ValueError("The stream already sent its terminal event.")
        row = AgentStreamEvent.__table__
        sequence = self.sequence + 1
        with repository_connect() as connection:
            connection.execute(
                insert(row).values(
                    household_id=self.household_id,
                    run_id=self.run_id,
                    sequence=sequence,
                    name=name,
                    data_json=json.dumps(data, ensure_ascii=False),
                    expires_at=self.expires_at,
                )
            )
        self.sequence = sequence
        self.finished = name in TERMINAL_EVENTS
        return frame(name, data, sequence)

    @staticmethod
    def purge_expired() -> None:
        with repository_connect() as connection:
            connection.execute(
                delete(AgentStreamEvent).where(
                    AgentStreamEvent.expires_at <= datetime.now(timezone.utc)
                )
            )

    def events(self) -> list[tuple[int, str, dict]]:
        with repository_connect() as connection:
            rows = connection.execute(
                select(
                    AgentStreamEvent.sequence,
                    AgentStreamEvent.name,
                    AgentStreamEvent.data_json,
                )
                .where(
                    AgentStreamEvent.household_id == self.household_id,
                    AgentStreamEvent.run_id == self.run_id,
                    AgentStreamEvent.expires_at > datetime.now(timezone.utc),
                )
                .order_by(AgentStreamEvent.sequence)
            ).all()
        return [(sequence, name, json.loads(data)) for sequence, name, data in rows]
