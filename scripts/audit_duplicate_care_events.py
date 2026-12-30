"""Print likely duplicate care-event groups without changing the database."""

import argparse
import json
import os
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.services.chat_service import ChatService


def _event_time_key(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return f"invalid:{value}"
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return f"naive:{parsed.isoformat()}"
    return parsed.astimezone(timezone.utc).isoformat()


def _connect_read_only(database_path: Path) -> sqlite3.Connection:
    encoded_path = quote(str(database_path.resolve()), safe="/")
    return sqlite3.connect(f"file:{encoded_path}?mode=ro", uri=True)


def find_duplicate_groups(
    database_path: Path,
    *,
    household_id: str | None,
) -> list[dict]:
    if not database_path.is_file():
        raise FileNotFoundError(f"Database file does not exist: {database_path}")

    with _connect_read_only(database_path) as connection:
        connection.row_factory = sqlite3.Row
        if household_id is None:
            rows = connection.execute(
                """
                SELECT id, household_id, pet_id, pet_name, event_type,
                       occurred_at, description, quantity, created_at
                FROM care_events
                ORDER BY household_id, pet_id, occurred_at, created_at
                """
            ).fetchall()
        else:
            rows = connection.execute(
                """
                SELECT id, household_id, pet_id, pet_name, event_type,
                       occurred_at, description, quantity, created_at
                FROM care_events
                WHERE household_id = ?
                ORDER BY pet_id, occurred_at, created_at
                """,
                (household_id,),
            ).fetchall()

    by_pet_and_time: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for row in rows:
        event = dict(row)
        key = (
            event["household_id"],
            event["pet_id"],
            _event_time_key(event["occurred_at"]),
        )
        by_pet_and_time[key].append(event)

    duplicate_groups = []
    for (current_household, pet_id, _), events in by_pet_and_time.items():
        if len(events) < 2:
            continue

        parents = list(range(len(events)))

        def find(index: int) -> int:
            while parents[index] != index:
                parents[index] = parents[parents[index]]
                index = parents[index]
            return index

        def union(left: int, right: int) -> None:
            parents[find(right)] = find(left)

        normalized = [
            {
                "description": ChatService._normalize_event_text(
                    ChatService._clean_description(event["description"] or "")
                ),
                "quantity": ChatService._normalize_event_text(event["quantity"]),
                "event_type": ChatService._effective_event_type(
                    event["event_type"], event["description"] or ""
                ),
            }
            for event in events
        ]

        for left in range(len(events)):
            for right in range(left + 1, len(events)):
                left_fields = normalized[left]
                right_fields = normalized[right]
                same_description = bool(left_fields["description"]) and (
                    left_fields["description"] == right_fields["description"]
                )
                same_type_and_quantity = (
                    left_fields["event_type"] == right_fields["event_type"]
                    and bool(left_fields["quantity"])
                    and left_fields["quantity"] == right_fields["quantity"]
                )
                if same_description or same_type_and_quantity:
                    union(left, right)

        components: dict[int, list[dict]] = defaultdict(list)
        for index, event in enumerate(events):
            components[find(index)].append(event)

        for component in components.values():
            if len(component) < 2:
                continue
            duplicate_groups.append(
                {
                    "household_id": current_household,
                    "pet_id": pet_id,
                    "pet_name": component[0]["pet_name"],
                    "occurred_at": component[0]["occurred_at"],
                    "candidate_count": len(component),
                    "records": [
                        {
                            "id": event["id"],
                            "event_type": event["event_type"],
                            "occurred_at": event["occurred_at"],
                            "description": event["description"],
                            "quantity": event["quantity"],
                            "created_at": event["created_at"],
                        }
                        for event in component
                    ],
                }
            )

    return sorted(
        duplicate_groups,
        key=lambda group: (
            group["household_id"],
            group["pet_name"].casefold(),
            group["occurred_at"],
        ),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    default_database = Path(
        os.getenv("PETCARE_DATABASE_PATH", PROJECT_ROOT / "data" / "petcare.db")
    )
    parser.add_argument(
        "--database-path",
        type=Path,
        default=default_database,
        help="SQLite database file (default: PETCARE_DATABASE_PATH or data/petcare.db).",
    )
    household_scope = parser.add_mutually_exclusive_group()
    household_scope.add_argument(
        "--household-id",
        default="default",
        help="Only inspect one household (default: default).",
    )
    household_scope.add_argument(
        "--all-households",
        action="store_true",
        help="Inspect all households in the database.",
    )
    args = parser.parse_args()

    try:
        groups = find_duplicate_groups(
            args.database_path,
            household_id=None if args.all_households else args.household_id,
        )
    except (FileNotFoundError, sqlite3.Error) as exc:
        parser.error(str(exc))

    print(
        json.dumps(
            {
                "database": str(args.database_path),
                "read_only": True,
                "candidate_groups": len(groups),
                "groups": groups,
                "note": (
                    "Candidates are heuristic matches. Review each record; "
                    "this command never edits or deletes data."
                ),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
