"""Copy current SQLite records into an empty PostgreSQL schema safely.

The default mode is read-only. Pass --apply only after reviewing the counts.
The script never deletes or overwrites rows and wraps the copy in one transaction.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    String,
    create_engine,
    func,
    inspect,
    select,
    table,
)
from sqlalchemy.engine import Engine

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

TABLE_ORDER = (
    "households",
    "household_api_keys",
    "pets",
    "care_events",
    "reminders",
    "reminder_delivery_history",
    "push_subscriptions",
    "agent_conversations",
    "agent_graph_threads",
    "agent_graph_checkpoints",
    "agent_graph_writes",
    "tool_call_records",
    "knowledge_documents",
    "knowledge_chunks",
)


def sqlite_rows(source: Path, table_name: str) -> list[dict[str, Any]]:
    with sqlite3.connect(
        f"{source.resolve().as_uri()}?mode=ro", uri=True
    ) as connection:
        connection.row_factory = sqlite3.Row
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        if exists is None:
            raise ValueError(
                f"Source database is missing table '{table_name}'. Run application initialization first."
            )
        return [
            dict(row)
            for row in connection.execute(f'SELECT * FROM "{table_name}"').fetchall()
        ]


def normalize_row(table: Any, row: dict[str, Any]) -> dict[str, Any]:
    from backend.app.db.models.types import UTCDateTime

    normalized = dict(row)
    for column in table.columns:
        value = normalized.get(column.name)
        if value is None:
            continue
        if isinstance(column.type, (DateTime, UTCDateTime)) and isinstance(value, str):
            normalized[column.name] = datetime.fromisoformat(value)
        elif isinstance(column.type, Boolean):
            normalized[column.name] = bool(value)
    return normalized


def validate_string_lengths(table: Any, rows: list[dict[str, Any]]) -> None:
    for column in table.columns:
        if not isinstance(column.type, String) or column.type.length is None:
            continue
        for row in rows:
            value = row.get(column.name)
            if isinstance(value, str) and len(value) > column.type.length:
                raise ValueError(
                    f"Source value in {table.name}.{column.name} has {len(value)} "
                    f"characters; PostgreSQL column allows {column.type.length}."
                )


def target_row_counts(engine: Engine) -> dict[str, int]:
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    missing = set(TABLE_ORDER) - table_names
    if missing:
        raise ValueError(
            "PostgreSQL schema is incomplete; apply Alembic migrations first. "
            f"Missing tables: {', '.join(sorted(missing))}"
        )
    with engine.connect() as connection:
        return {
            name: connection.execute(
                select(func.count()).select_from(table(name))
            ).scalar_one()
            for name in TABLE_ORDER
        }


def copy_records(source: Path, engine: Engine, *, apply: bool) -> dict[str, Any]:
    from backend.app.db.models import Base

    source_counts: dict[str, int] = {}
    source_records: dict[str, list[dict[str, Any]]] = {}
    for name in TABLE_ORDER:
        records = sqlite_rows(source, name)
        validate_string_lengths(Base.metadata.tables[name], records)
        source_records[name] = records
        source_counts[name] = len(records)

    current_target_counts = target_row_counts(engine)
    if any(current_target_counts.values()):
        raise ValueError(
            "Refusing to copy because PostgreSQL contains rows. This utility only "
            "copies into an empty target and never merges or overwrites data."
        )

    report: dict[str, Any] = {
        "source": str(source.resolve()),
        "mode": "apply" if apply else "dry_run",
        "source_counts": source_counts,
        "target_counts_before": current_target_counts,
        "copied_counts": {name: 0 for name in TABLE_ORDER},
    }
    if not apply:
        return report

    with engine.begin() as connection:
        for name in TABLE_ORDER:
            records = source_records[name]
            if records:
                table = Base.metadata.tables[name]
                connection.execute(
                    table.insert(),
                    [normalize_row(table, record) for record in records],
                )
            report["copied_counts"][name] = len(records)

        final_counts = {
            name: connection.execute(
                select(func.count()).select_from(Base.metadata.tables[name])
            ).scalar_one()
            for name in TABLE_ORDER
        }
        if final_counts != source_counts:
            raise RuntimeError(
                "Post-copy row counts did not match the SQLite source; transaction rolled back."
            )
        report["target_counts_after"] = final_counts
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        type=Path,
        help="SQLite file to copy (defaults to PETCARE_DATABASE_PATH or data/petcare.db).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write records to PostgreSQL. Without this flag, perform a read-only dry run.",
    )
    args = parser.parse_args()

    from backend.app.db import database

    source = (args.source or database.DATABASE_PATH).expanduser()
    if not source.is_file():
        parser.error(f"SQLite source does not exist: {source}")
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        parser.error("Set DATABASE_URL to the migrated PostgreSQL database.")

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        report = copy_records(source, engine, apply=args.apply)
    finally:
        engine.dispose()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
