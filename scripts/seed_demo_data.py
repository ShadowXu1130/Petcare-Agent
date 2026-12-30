"""Create repeatable fictional records in an isolated demo database."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEMO_DATA_DIRECTORY = PROJECT_ROOT / "data" / "demo"
DEMO_DATABASE_PATH = DEMO_DATA_DIRECTORY / "petcare.db"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reset",
        action="store_true",
        help="recreate only data/demo/petcare.db; stop the demo container first",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    os.environ["PETCARE_DATA_DIRECTORY"] = str(DEMO_DATA_DIRECTORY)
    os.environ["PETCARE_DATABASE_PATH"] = str(DEMO_DATABASE_PATH)

    if args.reset:
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{DEMO_DATABASE_PATH}{suffix}")
            if candidate.exists():
                candidate.unlink()

    from backend.app.db.database import connect, initialize_database
    from backend.app.db.repositories.care_event_repository import CareEventRepository
    from backend.app.db.repositories.pet_repository import PetRepository
    from backend.app.services.knowledge_service import KnowledgeService

    initialize_database()
    household_id = "default"
    pet_repository = PetRepository()
    pets = {}
    for name, species in (("Mochi", "cat"), ("Milo", "dog")):
        pet = pet_repository.get_by_name(household_id=household_id, name=name)
        pets[name] = pet or pet_repository.create(
            household_id=household_id,
            name=name,
            species=species,
        )

    local_zone = ZoneInfo("Asia/Shanghai")
    now_local = datetime.now(local_zone)
    demo_events = [
        (
            "Mochi",
            "feeding",
            now_local - timedelta(days=3),
            "Demo record: ate half a pouch of wet food.",
            "half a pouch",
            "mochi-feeding",
        ),
        (
            "Mochi",
            "appointment",
            now_local - timedelta(days=2),
            "Demo record: routine wellness visit.",
            None,
            "mochi-visit",
        ),
        (
            "Milo",
            "weight",
            now_local - timedelta(days=1),
            "Demo record: weight recorded at home.",
            "12.4 kg",
            "milo-weight",
        ),
    ]
    event_repository = CareEventRepository()
    for pet_name, event_type, occurred_at, description, quantity, key in demo_events:
        event_repository.create(
            household_id=household_id,
            pet_id=pets[pet_name]["id"],
            pet_name=pet_name,
            event_type=event_type,
            occurred_at=occurred_at,
            description=description,
            quantity=quantity,
            # Keep seed keys in the same household-scoped format used by
            # CareEventService and the database migration.
            idempotency_key=f"{household_id}:demo:{key}",
        )

    KnowledgeService().ingest_document(
        household_id=household_id,
        source_id="demo-mochi-visit-note",
        title="Mochi sample clinic note (fictional)",
        source_type="owner_document",
        source_url=None,
        topic="visit",
        species="cat",
        trust_level="owner_document",
        verified_at=None,
        content=(
            "# Sample clinic note\n\n"
            "## Visit\n\n"
            "Fictional demo record only. Routine wellness visit. "
            "The owner recorded a weight of 4.2 kg.\n\n"
            "演示资料记录 Mochi 的体重为 4.2 kg。"
        ),
    )

    due_local = datetime.combine(
        now_local.date() + timedelta(days=1),
        time(hour=19, minute=0),
        tzinfo=local_zone,
    )
    if due_local <= now_local:
        due_local += timedelta(days=1)
    reminder_id = "demo-reminder-mochi-brushing"
    created_at = datetime.now(timezone.utc).isoformat()
    with connect() as connection:
        connection.execute(
            """
            INSERT INTO reminders (
                id, household_id, pet_id, pet_name, title, due_at, recurrence,
                timezone, status, created_at, cancelled_at, completed_at,
                delivery_status, delivery_attempts
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?, NULL, NULL, 'pending', 0)
            ON CONFLICT(id) DO UPDATE SET
                household_id = excluded.household_id,
                pet_id = excluded.pet_id,
                pet_name = excluded.pet_name,
                title = excluded.title,
                due_at = excluded.due_at,
                recurrence = excluded.recurrence,
                timezone = excluded.timezone,
                status = 'scheduled',
                cancelled_at = NULL,
                completed_at = NULL,
                delivery_status = 'pending',
                delivery_attempts = 0,
                next_attempt_at = NULL,
                delivery_claimed_at = NULL,
                delivered_at = NULL,
                last_delivered_at = NULL,
                last_delivery_error = NULL
            """,
            (
                reminder_id,
                household_id,
                pets["Mochi"]["id"],
                "Mochi",
                "Demo: brush Mochi",
                due_local.astimezone(timezone.utc).isoformat(),
                "weekly",
                "Asia/Shanghai",
                created_at,
            ),
        )

    print(f"Demo database ready: {DEMO_DATABASE_PATH}")
    print(
        "Fictional records added for Mochi and Milo; your main data/petcare.db was not changed."
    )
    print(
        "Start the isolated demo app with: docker compose --profile demo up --build -d pet-care-demo"
    )
    print("Open: http://127.0.0.1:8001/app/")


if __name__ == "__main__":
    main()
