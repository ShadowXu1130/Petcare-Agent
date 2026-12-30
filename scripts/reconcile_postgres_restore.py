"""Apply current revocations and discard stale execution state in a staged restore."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

from sqlalchemy import create_engine, delete, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.db.models import Household
from backend.app.db.models.supporting import (
    AgentConversation,
    AgentGraphCheckpoint,
    AgentGraphThread,
    AgentGraphWrite,
    AgentMemory,
    AgentReadTask,
    AgentStreamEvent,
    HouseholdAPIKey,
    KnowledgeDocument,
    MemorySettings,
    MemorySuggestion,
    MemoryTombstone,
    Reminder,
)
from backend.app.services.memory_privacy import ForgetFilter, _memory_contents


def _scope(connection, household):
    connection.execute(
        text("SELECT set_config('petcare.memory_household_id', :household, true)"),
        {"household": household},
    )


def reconcile(source_url, staged_url, *, apply=False):
    source_url, staged_url = make_url(source_url), make_url(staged_url)
    if (
        source_url.get_backend_name() != "postgresql"
        or staged_url.get_backend_name() != "postgresql"
        or not (staged_url.database or "").startswith("petcare_restore_")
        or source_url.database == staged_url.database
    ):
        raise ValueError(
            "Use distinct PostgreSQL databases and a petcare_restore_ target."
        )

    source_engine = create_engine(source_url, isolation_level="REPEATABLE READ")
    staged_engine = create_engine(staged_url)
    counts = Counter()
    try:
        with source_engine.begin() as source, staged_engine.connect() as staged:
            source.execute(text("SET TRANSACTION READ ONLY"))
            source_households = set(source.scalars(select(Household.id)))
            current_keys = {
                tuple(row)
                for row in source.execute(
                    select(
                        HouseholdAPIKey.id,
                        HouseholdAPIKey.household_id,
                        HouseholdAPIKey.key_hash,
                    ).where(HouseholdAPIKey.revoked_at.is_(None))
                )
            }
            with staged.begin() as transaction:
                for row in staged.execute(
                    select(
                        HouseholdAPIKey.id,
                        HouseholdAPIKey.household_id,
                        HouseholdAPIKey.key_hash,
                    ).where(HouseholdAPIKey.revoked_at.is_(None))
                ).all():
                    if tuple(row) not in current_keys:
                        counts["keys_revoked"] += staged.execute(
                            update(HouseholdAPIKey)
                            .where(HouseholdAPIKey.id == row.id)
                            .values(revoked_at=datetime.now(timezone.utc))
                        ).rowcount

                for household in staged.scalars(select(Household.id)).all():
                    _scope(source, household)
                    _scope(staged, household)
                    _reconcile_memory(
                        source,
                        staged,
                        household,
                        household in source_households,
                        counts,
                    )
                    counts["knowledge_sources_removed"] += _remove_superseded_sources(
                        source, staged, household
                    )
                for model in (
                    AgentStreamEvent,
                    AgentReadTask,
                    AgentGraphWrite,
                    AgentGraphCheckpoint,
                    AgentGraphThread,
                ):
                    counts[model.__tablename__] += staged.execute(
                        delete(model)
                    ).rowcount
                counts["actions_cancelled"] += staged.execute(
                    update(AgentConversation)
                    .where(
                        AgentConversation.status.in_(
                            ("collecting", "awaiting_confirmation", "duplicate_warning")
                        )
                    )
                    .values(status="cancelled", external_work_at=None)
                ).rowcount
                counts["timers_cleared"] += staged.execute(
                    update(AgentConversation)
                    .where(AgentConversation.external_work_at.is_not(None))
                    .values(external_work_at=None)
                ).rowcount
                counts["reminders_cancelled"] += staged.execute(
                    update(Reminder)
                    .where(Reminder.status == "scheduled")
                    .values(status="cancelled")
                ).rowcount
                if not apply:
                    transaction.rollback()
    finally:
        source_engine.dispose()
        staged_engine.dispose()
    return {"applied": apply, "counts": dict(sorted(counts.items()))}


def _remove_superseded_sources(source, staged, household):
    documents = select(
        KnowledgeDocument.source_id, KnowledgeDocument.content_sha256
    ).where(KnowledgeDocument.household_id == household)
    allowed = dict(
        source.execute(
            documents.where(KnowledgeDocument.ingestion_status == "active")
        ).all()
    )
    stale = [
        row.source_id
        for row in staged.execute(documents)
        if allowed.get(row.source_id) != row.content_sha256
    ]
    if not stale:
        return 0
    return staged.execute(
        delete(KnowledgeDocument).where(
            KnowledgeDocument.household_id == household,
            KnowledgeDocument.source_id.in_(stale),
        )
    ).rowcount


def _reconcile_memory(source, staged, household, known_household, counts):
    tombstones = select(MemoryTombstone.digest, MemoryTombstone.content_length).where(
        MemoryTombstone.household_id == household
    )
    for digest, size in source.execute(tombstones):
        added = staged.execute(
            insert(MemoryTombstone)
            .values(household_id=household, digest=digest, content_length=size)
            .on_conflict_do_nothing()
            .returning(MemoryTombstone.digest)
        ).scalar_one_or_none()
        counts["tombstones_added"] += int(added is not None)
    forgotten = ForgetFilter(staged.execute(tombstones).all())
    current_settings = (
        source.execute(
            select(
                MemorySettings.recall_enabled, MemorySettings.suggestions_enabled
            ).where(MemorySettings.household_id == household)
        )
        .mappings()
        .one_or_none()
    )
    settings = (
        dict(current_settings)
        if current_settings is not None
        else {
            "recall_enabled": known_household,
            "suggestions_enabled": known_household,
        }
    )
    staged.execute(
        insert(MemorySettings)
        .values(household_id=household, **settings)
        .on_conflict_do_update(index_elements=["household_id"], set_=settings)
    )
    current_versions = dict(
        source.execute(
            select(AgentMemory.id, AgentMemory.version).where(
                AgentMemory.household_id == household,
                AgentMemory.state == "active",
            )
        ).all()
    )
    for row in (
        staged.execute(
            select(
                AgentMemory.id,
                AgentMemory.version,
                AgentMemory.content,
                AgentMemory.revisions_json,
            ).where(AgentMemory.household_id == household)
        )
        .mappings()
        .all()
    ):
        if current_versions.get(row["id"]) != row["version"] or any(
            forgotten.matches(item) for item in _memory_contents(row)
        ):
            counts["memories_removed"] += staged.execute(
                delete(AgentMemory).where(
                    AgentMemory.household_id == household, AgentMemory.id == row["id"]
                )
            ).rowcount
    counts["suggestions_dismissed"] += staged.execute(
        update(MemorySuggestion)
        .where(
            MemorySuggestion.household_id == household,
            MemorySuggestion.status.in_(("pending", "ready")),
        )
        .values(status="dismissed", result_json=None)
    ).rowcount


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            reconcile(
                os.environ["PETCARE_RESTORE_SECURITY_SOURCE_URL"],
                os.environ["PETCARE_RESTORE_STAGED_URL"],
                apply=args.apply,
            )
        )
    )


if __name__ == "__main__":
    main()
