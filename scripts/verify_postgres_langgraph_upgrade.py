"""Seed and verify a synthetic PostgreSQL 0003-to-head upgrade fixture."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text


OLD_REVISION = "0003_widen_tool_conversation_id"
MIGRATIONS = Path(__file__).resolve().parents[1] / "backend" / "migrations"
HOUSEHOLD_ID = "ci-langgraph-upgrade-fixture"
PET_ID = "00000000-0000-4000-8000-000000000501"
EVENT_ID = "00000000-0000-4000-8000-000000000502"
CONVERSATION_ID = "00000000-0000-4000-8000-000000000503"
IDEMPOTENCY_KEY = "ci-langgraph-upgrade-event"
GRAPH_TABLES = {
    "agent_graph_checkpoints",
    "agent_graph_threads",
    "agent_graph_writes",
}


def _engine():
    if os.getenv("PETCARE_RUN_POSTGRES_TESTS") != "1":
        raise RuntimeError(
            "Set PETCARE_RUN_POSTGRES_TESTS=1 only for an isolated PostgreSQL test database."
        )
    database_url = os.getenv("DATABASE_URL")
    if not database_url or not database_url.startswith("postgresql+"):
        raise RuntimeError("DATABASE_URL must select an isolated PostgreSQL database.")
    engine = create_engine(database_url, pool_pre_ping=True)
    if engine.dialect.name != "postgresql":
        raise RuntimeError("This upgrade fixture requires PostgreSQL.")
    return engine


def _revision(connection) -> str | None:
    return connection.execute(
        text("SELECT version_num FROM alembic_version")
    ).scalar_one_or_none()


def seed() -> None:
    engine = _engine()
    now = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
    draft = {
        "pet_name": "Migration Mochi",
        "event_type": "feeding",
        "occurred_at": "2026-12-18T09:00:00+00:00",
        "description": "Synthetic pre-LangGraph migration fixture.",
        "quantity": "one pouch",
    }
    with engine.begin() as connection:
        revision = _revision(connection)
        if revision != OLD_REVISION:
            raise RuntimeError(
                f"Expected {OLD_REVISION} before seeding, found {revision!r}."
            )
        existing = connection.execute(
            text("SELECT 1 FROM households WHERE id = :household_id"),
            {"household_id": HOUSEHOLD_ID},
        ).first()
        if existing:
            raise RuntimeError("The synthetic upgrade fixture already exists.")
        connection.execute(
            text(
                "INSERT INTO households (id, name, created_at) "
                "VALUES (:id, :name, :created_at)"
            ),
            {
                "id": HOUSEHOLD_ID,
                "name": "LangGraph upgrade fixture",
                "created_at": now,
            },
        )
        connection.execute(
            text(
                "INSERT INTO pets (id, household_id, name, species, created_at) "
                "VALUES (:id, :household_id, :name, :species, :created_at)"
            ),
            {
                "id": PET_ID,
                "household_id": HOUSEHOLD_ID,
                "name": "Migration Mochi",
                "species": "cat",
                "created_at": now,
            },
        )
        connection.execute(
            text(
                "INSERT INTO care_events "
                "(id, household_id, pet_id, pet_name, event_type, occurred_at, "
                "description, quantity, idempotency_key, created_at) "
                "VALUES (:id, :household_id, :pet_id, :pet_name, :event_type, "
                ":occurred_at, :description, :quantity, :idempotency_key, :created_at)"
            ),
            {
                "id": EVENT_ID,
                "household_id": HOUSEHOLD_ID,
                "pet_id": PET_ID,
                "pet_name": "Migration Mochi",
                "event_type": "feeding",
                "occurred_at": now,
                "description": "Synthetic pre-LangGraph migration fixture.",
                "quantity": "one pouch",
                "idempotency_key": IDEMPOTENCY_KEY,
                "created_at": now,
            },
        )
        connection.execute(
            text(
                "INSERT INTO agent_conversations "
                "(conversation_id, household_id, status, draft_json, "
                "original_message, care_event_id, updated_at) "
                "VALUES (:conversation_id, :household_id, :status, :draft_json, "
                ":original_message, NULL, :updated_at)"
            ),
            {
                "conversation_id": CONVERSATION_ID,
                "household_id": HOUSEHOLD_ID,
                "status": "awaiting_confirmation",
                "draft_json": json.dumps(draft, separators=(",", ":")),
                "original_message": "Synthetic migration fixture.",
                "updated_at": now,
            },
        )
    engine.dispose()
    print("Seeded synthetic PostgreSQL fixture at revision 0003.")


def verify() -> None:
    engine = _engine()
    tables = set(inspect(engine).get_table_names())
    missing_tables = GRAPH_TABLES - tables
    if missing_tables:
        raise RuntimeError(
            "LangGraph migration tables are missing: "
            + ", ".join(sorted(missing_tables))
        )
    with engine.begin() as connection:
        revision = _revision(connection)
        expected_revision = ScriptDirectory(str(MIGRATIONS)).get_current_head()
        if revision != expected_revision:
            raise RuntimeError(
                f"Expected {expected_revision} after upgrade, found {revision!r}."
            )
        pet = (
            connection.execute(
                text(
                    "SELECT name, species FROM pets "
                    "WHERE id = :id AND household_id = :household_id"
                ),
                {"id": PET_ID, "household_id": HOUSEHOLD_ID},
            )
            .mappings()
            .one_or_none()
        )
        event = (
            connection.execute(
                text(
                    "SELECT pet_name, event_type, description, quantity "
                    "FROM care_events WHERE id = :id AND household_id = :household_id"
                ),
                {"id": EVENT_ID, "household_id": HOUSEHOLD_ID},
            )
            .mappings()
            .one_or_none()
        )
        conversation = (
            connection.execute(
                text(
                    "SELECT status, draft_json FROM agent_conversations "
                    "WHERE conversation_id = :id AND household_id = :household_id"
                ),
                {"id": CONVERSATION_ID, "household_id": HOUSEHOLD_ID},
            )
            .mappings()
            .one_or_none()
        )
        if pet != {"name": "Migration Mochi", "species": "cat"}:
            raise RuntimeError("Pet fixture changed during the LangGraph migration.")
        if event != {
            "pet_name": "Migration Mochi",
            "event_type": "feeding",
            "description": "Synthetic pre-LangGraph migration fixture.",
            "quantity": "one pouch",
        }:
            raise RuntimeError(
                "Care-event fixture changed during the LangGraph migration."
            )
        if conversation is None or conversation["status"] != "awaiting_confirmation":
            raise RuntimeError(
                "Pending conversation was not preserved during migration."
            )
        if json.loads(conversation["draft_json"])["pet_name"] != "Migration Mochi":
            raise RuntimeError("Pending conversation draft changed during migration.")

        connection.execute(
            text("DELETE FROM agent_conversations WHERE household_id = :household_id"),
            {"household_id": HOUSEHOLD_ID},
        )
        connection.execute(
            text("DELETE FROM care_events WHERE household_id = :household_id"),
            {"household_id": HOUSEHOLD_ID},
        )
        connection.execute(
            text("DELETE FROM pets WHERE household_id = :household_id"),
            {"household_id": HOUSEHOLD_ID},
        )
        connection.execute(
            text("DELETE FROM households WHERE id = :household_id"),
            {"household_id": HOUSEHOLD_ID},
        )
    engine.dispose()
    print("Verified 0003-to-head PostgreSQL upgrade and removed the synthetic fixture.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("seed", "verify"), required=True)
    args = parser.parse_args()
    try:
        seed() if args.mode == "seed" else verify()
    except RuntimeError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
