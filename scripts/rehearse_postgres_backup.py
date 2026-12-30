"""Back up the Compose PostgreSQL database and verify a temporary restore."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.engine import URL

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_DATABASE = "pet_care_agent_main"
POSTGRES_USER = "petcare"
TABLES_TO_COMPARE = (
    "alembic_version",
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


def _database_url():
    password = os.getenv("POSTGRES_PASSWORD", "petcare-local-dev")
    try:
        port = int(os.getenv("POSTGRES_PORT", "5433"))
    except ValueError as exc:
        raise ValueError("POSTGRES_PORT must be an integer") from exc
    return URL.create(
        "postgresql+psycopg",
        username=POSTGRES_USER,
        password=password,
        host="127.0.0.1",
        port=port,
        database=SOURCE_DATABASE,
    )


def _counts(url: URL, database_name: str) -> dict[str, int]:
    engine = create_engine(url.set(database=database_name), pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            available = set(inspect(connection).get_table_names())
            missing = set(TABLES_TO_COMPARE) - available
            if missing:
                raise RuntimeError(
                    f"Database {database_name!r} is missing tables: "
                    f"{', '.join(sorted(missing))}"
                )
            return {
                table: int(
                    connection.execute(
                        text(f'SELECT count(*) FROM "{table}"')
                    ).scalar_one()
                )
                for table in TABLES_TO_COMPARE
            }
    finally:
        engine.dispose()


def _compose(*args: str, stdout=None, stdin=None) -> None:
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", "postgres", *args],
        stdout=stdout,
        stdin=stdin,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"Docker Compose command failed ({' '.join(args[:2])}): {detail}"
        )


def rehearse(backup_dir: Path) -> dict[str, object]:
    url = _database_url()
    source_counts = _counts(url, SOURCE_DATABASE)
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = backup_dir / f"pet-care-postgres-{timestamp}.dump"
    restore_database = f"petcare_restore_{uuid4().hex[:12]}"

    file_descriptor = os.open(backup_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(file_descriptor, "wb") as archive:
            _compose(
                "pg_dump",
                "--username",
                POSTGRES_USER,
                "--format=custom",
                "--no-owner",
                "--no-acl",
                f"--dbname={SOURCE_DATABASE}",
                stdout=archive,
            )
    except Exception:
        backup_path.unlink(missing_ok=True)
        raise

    restore_database_created = False
    try:
        _compose(
            "createdb",
            "--username",
            POSTGRES_USER,
            f"--owner={POSTGRES_USER}",
            restore_database,
        )
        restore_database_created = True
        with backup_path.open("rb") as archive:
            _compose(
                "pg_restore",
                "--username",
                POSTGRES_USER,
                "--exit-on-error",
                "--single-transaction",
                "--no-owner",
                "--no-acl",
                f"--dbname={restore_database}",
                stdin=archive,
            )
        restored_counts = _counts(url, restore_database)
    finally:
        if restore_database_created:
            _compose(
                "dropdb",
                "--username",
                POSTGRES_USER,
                "--force",
                restore_database,
            )

    return {
        "mode": "postgres_backup_restore_rehearsal",
        "source_database": SOURCE_DATABASE,
        "restore_database": restore_database,
        "backup_path": str(backup_path),
        "backup_bytes": backup_path.stat().st_size,
        "source_counts": source_counts,
        "restored_counts": restored_counts,
        "counts_match": source_counts == restored_counts,
    }


def main() -> int:
    load_dotenv(PROJECT_ROOT / ".env")
    parser = argparse.ArgumentParser(
        description=(
            "Create a custom-format backup of the Compose PostgreSQL database, "
            "restore it into a temporary database, and compare table row counts."
        )
    )
    parser.add_argument(
        "--backup-dir",
        type=Path,
        default=PROJECT_ROOT / "data" / "backups",
        help="Directory for the retained backup file (default: data/backups).",
    )
    args = parser.parse_args()
    backup_dir = args.backup_dir
    if not backup_dir.is_absolute():
        backup_dir = PROJECT_ROOT / backup_dir

    try:
        report = rehearse(backup_dir)
    except (OSError, RuntimeError, ValueError, SQLAlchemyError) as exc:
        print(f"Backup/restore rehearsal failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["counts_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
