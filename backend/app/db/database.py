import os
import sqlite3
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from sqlalchemy import (
    create_engine,
    event as sqlalchemy_event,
    inspect,
    select,
    text,
    update,
)
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.dialects.postgresql import insert as pg_insert

from backend.app.core.tenancy import load_households
from backend.app.observability.traffic import dependency_attempt, measuring_remote_call

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DATA_DIRECTORY = Path(os.getenv("PETCARE_DATA_DIRECTORY", PROJECT_ROOT / "data"))
DATABASE_PATH = Path(os.getenv("PETCARE_DATABASE_PATH", DATA_DIRECTORY / "petcare.db"))
_INITIAL_DATABASE_PATH = DATABASE_PATH

_repository_engine: Engine | None = None
_repository_engine_target: str | None = None


def repository_engine() -> Engine:
    """Return the SQLAlchemy engine used by repositories.

    PostgreSQL is selected when DATABASE_URL is set, unless an explicit SQLite
    file path or PETCARE_DATABASE_BACKEND overrides it. Legacy SQLite schema
    changes remain in ``initialize_database``; PostgreSQL schema changes are
    managed by Alembic.
    """

    global _repository_engine, _repository_engine_target
    backend = _selected_backend()
    database_url = os.getenv("DATABASE_URL")
    if backend == "postgresql" and not database_url:
        raise RuntimeError("DATABASE_URL is required for the PostgreSQL backend")
    target = f"{backend}:{database_url if backend == 'postgresql' else DATABASE_PATH.resolve()}"
    if _repository_engine is not None and _repository_engine_target != target:
        _repository_engine.dispose()
        _repository_engine = None
    if _repository_engine is None:
        if backend == "postgresql":
            _repository_engine = create_engine(database_url, pool_pre_ping=True)
        else:
            DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
            _repository_engine = create_engine(
                f"sqlite+pysqlite:///{DATABASE_PATH.resolve()}",
                connect_args={"check_same_thread": False},
            )
            sqlalchemy_event.listen(
                _repository_engine, "connect", _enable_sqlite_foreign_keys
            )
        _repository_engine_target = target
    return _repository_engine


def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def _selected_backend() -> str:
    explicit_backend = os.getenv("PETCARE_DATABASE_BACKEND")
    if explicit_backend:
        backend = explicit_backend.strip().lower()
    elif DATABASE_PATH != _INITIAL_DATABASE_PATH or os.getenv("PETCARE_DATABASE_PATH"):
        # Explicit file paths are used for isolated demos and test databases.
        backend = "sqlite"
    else:
        backend = "postgresql" if os.getenv("DATABASE_URL") else "sqlite"
    if backend not in {"sqlite", "postgresql"}:
        raise RuntimeError("PETCARE_DATABASE_BACKEND must be sqlite or postgresql")
    return backend


_mcp_read_household: ContextVar[str | None] = ContextVar(
    "mcp_read_household", default=None
)


@contextmanager
def mcp_tenant_read_scope(household_id: str, *, enabled: bool):
    if not enabled or os.getenv("PETCARE_MCP_POSTGRES_RLS") != "1":
        yield
        return
    if _selected_backend() != "postgresql":
        raise RuntimeError("MCP row-level security requires PostgreSQL.")
    token = _mcp_read_household.set(household_id)
    try:
        yield
    finally:
        _mcp_read_household.reset(token)


def restricted_mcp_read() -> bool:
    return _mcp_read_household.get() is not None


def _apply_mcp_read_role(connection: Connection, household_id: str) -> None:
    connection.execute(text("SET LOCAL ROLE petcare_mcp_reader"))
    connection.execute(
        text("SELECT set_config('petcare.mcp_household_id', :household_id, true)"),
        {"household_id": household_id},
    )
    # Fail closed on incomplete provisioning, owner accounts or BYPASSRLS.
    configured = connection.execute(
        text("""
        SELECT bool_and(row_security_active(relation))
        FROM unnest(ARRAY[
            'public.pets'::regclass, 'public.care_events'::regclass,
            'public.knowledge_documents'::regclass, 'public.knowledge_chunks'::regclass
        ]) AS relations(relation)
    """)
    ).scalar_one()
    if configured is not True:
        raise RuntimeError("MCP PostgreSQL row-level security is not fully enabled.")


_active_transaction: ContextVar[Connection | None] = ContextVar(
    "petcare_repository_transaction", default=None
)


@contextmanager
def repository_transaction() -> Iterator[Connection]:
    """Group repository writes for a local business operation."""
    with repository_connect() as connection:
        token = _active_transaction.set(connection)
        try:
            yield connection
        finally:
            _active_transaction.reset(token)


@contextmanager
def repository_connect() -> Iterator[Connection]:
    """Open a transactional SQLAlchemy connection for repository operations."""

    if (active := _active_transaction.get()) is not None:
        yield active
        return

    measurement = (
        dependency_attempt("database.transaction")
        if measuring_remote_call()
        else nullcontext()
    )
    with measurement, repository_engine().begin() as connection:
        if (household_id := _mcp_read_household.get()) is not None:
            _apply_mcp_read_role(connection, household_id)
        yield connection


@contextmanager
def connect(*, foreign_keys: bool = True) -> Iterator[sqlite3.Connection]:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute(f"PRAGMA foreign_keys = {'ON' if foreign_keys else 'OFF'}")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_database() -> None:
    if _selected_backend() == "postgresql":
        _initialize_postgresql_database()
        return

    with connect(foreign_keys=False) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS households (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS household_api_keys (
                id TEXT PRIMARY KEY,
                household_id TEXT NOT NULL REFERENCES households(id),
                key_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                revoked_at TEXT
            )
            """
        )
        configured_households = load_households()
        for household in configured_households:
            connection.execute(
                """
                INSERT INTO households (id, name, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET name = excluded.name
                """,
                (household.id, household.name, datetime.now(timezone.utc).isoformat()),
            )
            connection.execute(
                "DELETE FROM household_api_keys WHERE household_id = ?",
                (household.id,),
            )
            connection.execute(
                """
                INSERT INTO household_api_keys (id, household_id, key_hash, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    str(uuid4()),
                    household.id,
                    household.api_key_hash,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS pets (
                id TEXT PRIMARY KEY,
                household_id TEXT NOT NULL REFERENCES households(id),
                name TEXT NOT NULL,
                species TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        pet_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(pets)")
        }
        if "household_id" not in pet_columns:
            connection.execute(
                "ALTER TABLE pets ADD COLUMN household_id TEXT REFERENCES households(id)"
            )
        connection.execute(
            "UPDATE pets SET household_id = 'default' WHERE household_id IS NULL"
        )

        has_global_name_constraint = False
        for index in connection.execute("PRAGMA index_list(pets)").fetchall():
            if index["unique"]:
                indexed_columns = [
                    row["name"]
                    for row in connection.execute(
                        f"PRAGMA index_info('{index['name']}')"
                    ).fetchall()
                ]
                if indexed_columns == ["name"]:
                    has_global_name_constraint = True
                    break
        if has_global_name_constraint:
            connection.execute(
                """
                CREATE TABLE pets_new (
                    id TEXT PRIMARY KEY,
                    household_id TEXT NOT NULL REFERENCES households(id),
                    name TEXT NOT NULL,
                    species TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                INSERT INTO pets_new (id, household_id, name, species, created_at)
                SELECT id, household_id, name, species, created_at FROM pets
                """
            )
            connection.execute("DROP TABLE pets")
            connection.execute("ALTER TABLE pets_new RENAME TO pets")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_pets_household_name "
            "ON pets (household_id, name COLLATE NOCASE)"
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS care_events (
                id TEXT PRIMARY KEY,
                household_id TEXT NOT NULL REFERENCES households(id),
                pet_id TEXT NOT NULL REFERENCES pets(id),
                pet_name TEXT NOT NULL,
                event_type TEXT NOT NULL CHECK (
                    event_type IN ('feeding', 'medication', 'symptom', 'weight', 'appointment', 'other')
                ),
                occurred_at TEXT NOT NULL,
                description TEXT NOT NULL,
                quantity TEXT,
                idempotency_key TEXT UNIQUE,
                creation_snapshot TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        event_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(care_events)")
        }
        if "creation_snapshot" not in event_columns:
            connection.execute(
                "ALTER TABLE care_events ADD COLUMN creation_snapshot TEXT"
            )
        if "pet_id" not in event_columns:
            connection.execute(
                "ALTER TABLE care_events ADD COLUMN pet_id TEXT REFERENCES pets(id)"
            )

        unlinked_events = connection.execute(
            "SELECT DISTINCT pet_name FROM care_events WHERE pet_id IS NULL"
        ).fetchall()
        for event in unlinked_events:
            pet_name = event["pet_name"].strip()
            existing_pet = connection.execute(
                "SELECT id FROM pets WHERE name = ? COLLATE NOCASE", (pet_name,)
            ).fetchone()
            pet_id = existing_pet["id"] if existing_pet else str(uuid4())
            if existing_pet is None:
                connection.execute(
                    """
                    INSERT INTO pets (id, household_id, name, species, created_at)
                    VALUES (?, 'default', ?, NULL, ?)
                    """,
                    (pet_id, pet_name, datetime.now(timezone.utc).isoformat()),
                )
            connection.execute(
                "UPDATE care_events SET pet_id = ? WHERE pet_id IS NULL AND pet_name = ?",
                (pet_id, event["pet_name"]),
            )

        event_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(care_events)")
        }
        if "household_id" not in event_columns:
            connection.execute(
                "ALTER TABLE care_events ADD COLUMN household_id TEXT REFERENCES households(id)"
            )
        connection.execute(
            """
            UPDATE care_events
            SET household_id = COALESCE(
                (SELECT household_id FROM pets WHERE pets.id = care_events.pet_id),
                'default'
            )
            WHERE household_id IS NULL
            """
        )
        connection.execute(
            """
            UPDATE care_events
            SET idempotency_key = household_id || ':' || idempotency_key
            WHERE idempotency_key IS NOT NULL
              AND substr(idempotency_key, 1, length(household_id) + 1)
                  != (household_id || ':')
            """
        )

        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_care_events_household_pet_occurred "
            "ON care_events (household_id, pet_id, occurred_at DESC)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_care_events_pet_occurred "
            "ON care_events (pet_name, occurred_at DESC)"
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS reminders (
                id TEXT PRIMARY KEY,
                household_id TEXT NOT NULL REFERENCES households(id),
                pet_id TEXT NOT NULL REFERENCES pets(id),
                pet_name TEXT NOT NULL,
                title TEXT NOT NULL,
                due_at TEXT NOT NULL,
                recurrence TEXT NOT NULL DEFAULT 'none'
                    CHECK (recurrence IN ('none', 'daily', 'weekly')),
                timezone TEXT NOT NULL DEFAULT 'UTC',
                status TEXT NOT NULL CHECK (status IN ('scheduled', 'cancelled', 'completed')),
                created_at TEXT NOT NULL,
                cancelled_at TEXT,
                completed_at TEXT,
                delivery_status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (delivery_status IN ('pending', 'sending', 'delivered', 'failed')),
                delivery_attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT,
                delivery_claimed_at TEXT,
                delivered_at TEXT,
                last_delivered_at TEXT,
                last_delivery_error TEXT
            )
            """
        )
        reminder_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(reminders)")
        }
        reminder_migrations = {
            "delivery_status": "TEXT NOT NULL DEFAULT 'pending' CHECK (delivery_status IN ('pending', 'sending', 'delivered', 'failed'))",
            "delivery_attempts": "INTEGER NOT NULL DEFAULT 0",
            "next_attempt_at": "TEXT",
            "delivery_claimed_at": "TEXT",
            "delivered_at": "TEXT",
            "last_delivered_at": "TEXT",
            "last_delivery_error": "TEXT",
            "completed_at": "TEXT",
            "recurrence": "TEXT NOT NULL DEFAULT 'none' CHECK (recurrence IN ('none', 'daily', 'weekly'))",
            "timezone": "TEXT NOT NULL DEFAULT 'UTC'",
        }
        for column_name, column_type in reminder_migrations.items():
            if column_name not in reminder_columns:
                connection.execute(
                    f"ALTER TABLE reminders ADD COLUMN {column_name} {column_type}"
                )
        reminder_table = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'reminders'"
        ).fetchone()
        reminder_schema = (reminder_table["sql"] or "").casefold()
        if "'completed'" not in reminder_schema:
            connection.execute(
                """
                CREATE TABLE reminders_new (
                    id TEXT PRIMARY KEY,
                    household_id TEXT NOT NULL REFERENCES households(id),
                    pet_id TEXT NOT NULL REFERENCES pets(id),
                    pet_name TEXT NOT NULL,
                    title TEXT NOT NULL,
                    due_at TEXT NOT NULL,
                    recurrence TEXT NOT NULL DEFAULT 'none'
                        CHECK (recurrence IN ('none', 'daily', 'weekly')),
                    timezone TEXT NOT NULL DEFAULT 'UTC',
                    status TEXT NOT NULL CHECK (status IN ('scheduled', 'cancelled', 'completed')),
                    created_at TEXT NOT NULL,
                    cancelled_at TEXT,
                    completed_at TEXT,
                    delivery_status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (delivery_status IN ('pending', 'sending', 'delivered', 'failed')),
                    delivery_attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at TEXT,
                    delivery_claimed_at TEXT,
                    delivered_at TEXT,
                    last_delivered_at TEXT,
                    last_delivery_error TEXT
                )
                """
            )
            connection.execute(
                """INSERT INTO reminders_new (
                       id, household_id, pet_id, pet_name, title, due_at, recurrence,
                       timezone, status,
                       created_at, cancelled_at, completed_at, delivery_status,
                       delivery_attempts, next_attempt_at, delivery_claimed_at,
                       delivered_at, last_delivered_at, last_delivery_error
                   )
                   SELECT id, household_id, pet_id, pet_name, title, due_at, recurrence,
                          timezone, status,
                          created_at, cancelled_at, completed_at, delivery_status,
                          delivery_attempts, next_attempt_at, delivery_claimed_at,
                          delivered_at, last_delivered_at, last_delivery_error
                   FROM reminders"""
            )
            connection.execute("DROP TABLE reminders")
            connection.execute("ALTER TABLE reminders_new RENAME TO reminders")
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_reminders_household_due "
            "ON reminders (household_id, status, due_at)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_reminders_delivery_due "
            "ON reminders (status, delivery_status, due_at, next_attempt_at)"
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS reminder_delivery_history (
                id TEXT PRIMARY KEY,
                reminder_id TEXT NOT NULL REFERENCES reminders(id) ON DELETE CASCADE,
                occurrence_due_at TEXT NOT NULL,
                attempted_at TEXT NOT NULL,
                channel TEXT NOT NULL CHECK (channel IN ('web_push', 'browser')),
                outcome TEXT NOT NULL CHECK (outcome IN ('success', 'failure')),
                attempt INTEGER NOT NULL CHECK (attempt >= 0),
                detail TEXT NOT NULL,
                UNIQUE (reminder_id, occurrence_due_at, channel, attempt)
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_reminder_delivery_history_reminder "
            "ON reminder_delivery_history (reminder_id, attempted_at DESC)"
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS push_subscriptions (
                id TEXT PRIMARY KEY,
                household_id TEXT NOT NULL REFERENCES households(id),
                endpoint TEXT NOT NULL UNIQUE,
                subscription_json TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_error TEXT
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_push_subscriptions_household_active "
            "ON push_subscriptions (household_id, active)"
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_stream_events (
                household_id TEXT NOT NULL REFERENCES households(id),
                run_id TEXT NOT NULL,
                sequence INTEGER NOT NULL,
                name TEXT NOT NULL,
                data_json TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                PRIMARY KEY (household_id, run_id, sequence)
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_stream_expires ON agent_stream_events(expires_at)"
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_read_tasks (
                household_id TEXT NOT NULL REFERENCES households(id),
                id TEXT NOT NULL,
                specialist TEXT NOT NULL,
                message TEXT NOT NULL,
                result_json TEXT,
                stop_reason TEXT,
                lease_id TEXT,
                approving_key_id TEXT,
                lease_until TEXT,
                expires_at TEXT NOT NULL,
                attempts INTEGER NOT NULL,
                PRIMARY KEY (household_id, id)
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_read_task_expiry ON agent_read_tasks(expires_at)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_read_task_lease ON agent_read_tasks(lease_until)"
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_conversations (
                conversation_id TEXT PRIMARY KEY,
                household_id TEXT NOT NULL REFERENCES households(id),
                status TEXT NOT NULL CHECK (
                    status IN (
                        'collecting', 'awaiting_confirmation', 'duplicate_warning',
                        'completed', 'cancelled'
                    )
                ),
                draft_json TEXT NOT NULL,
                original_message TEXT NOT NULL,
                care_event_id TEXT,
                updated_at TEXT NOT NULL
            )
            """
        )
        conversation_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(agent_conversations)")
        }
        if "household_id" not in conversation_columns:
            connection.execute(
                "ALTER TABLE agent_conversations ADD COLUMN household_id TEXT REFERENCES households(id)"
            )
        connection.execute(
            "UPDATE agent_conversations SET household_id = 'default' WHERE household_id IS NULL"
        )

        conversation_table = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'agent_conversations'"
        ).fetchone()
        conversation_schema = (conversation_table["sql"] or "").casefold()
        if "duplicate_warning" not in conversation_schema:
            connection.execute(
                """
                CREATE TABLE agent_conversations_new (
                    conversation_id TEXT PRIMARY KEY,
                    household_id TEXT NOT NULL REFERENCES households(id),
                    status TEXT NOT NULL CHECK (
                        status IN (
                            'collecting', 'awaiting_confirmation', 'duplicate_warning',
                            'completed', 'cancelled'
                        )
                    ),
                    draft_json TEXT NOT NULL,
                    original_message TEXT NOT NULL,
                    care_event_id TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                INSERT INTO agent_conversations_new (
                    conversation_id, household_id, status, draft_json, original_message,
                    care_event_id, updated_at
                )
                SELECT conversation_id, household_id, status, draft_json, original_message,
                       care_event_id, updated_at
                FROM agent_conversations
                """
            )
            connection.execute("DROP TABLE agent_conversations")
            connection.execute(
                "ALTER TABLE agent_conversations_new RENAME TO agent_conversations"
            )

        conversation_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(agent_conversations)")
        }
        if "external_work_at" not in conversation_columns:
            connection.execute(
                "ALTER TABLE agent_conversations ADD COLUMN external_work_at TEXT"
            )
            connection.execute("""
                UPDATE agent_conversations
                SET external_work_at = strftime('%Y-%m-%dT%H:%M:%S', updated_at, '+90 seconds') || '+00:00'
                WHERE status = 'awaiting_confirmation' AND json_valid(draft_json) AND (
                    json_extract(draft_json, '$.delivery_status') = 'submitting'
                    OR json_extract(draft_json, '$.google_approval_started') = 1
                )
            """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_external_work_due "
            "ON agent_conversations (external_work_at)"
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS tool_call_records (
                id TEXT PRIMARY KEY,
                household_id TEXT NOT NULL REFERENCES households(id),
                conversation_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('started', 'succeeded', 'failed')),
                input_fields_json TEXT NOT NULL,
                output_json TEXT,
                error_code TEXT,
                started_at TEXT NOT NULL,
                finished_at TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_graph_threads (
                household_id TEXT NOT NULL REFERENCES households(id),
                thread_id TEXT NOT NULL,
                status TEXT NOT NULL
                    CHECK (status IN ('active', 'paused', 'completed')),
                updated_at TEXT NOT NULL,
                completed_at TEXT,
                PRIMARY KEY (household_id, thread_id)
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_agent_graph_threads_retention
            ON agent_graph_threads (household_id, status, completed_at)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_graph_checkpoints (
                household_id TEXT NOT NULL REFERENCES households(id),
                thread_id TEXT NOT NULL,
                checkpoint_ns TEXT NOT NULL DEFAULT '',
                checkpoint_id TEXT NOT NULL,
                parent_checkpoint_id TEXT,
                checkpoint_type TEXT NOT NULL,
                checkpoint_blob BLOB NOT NULL,
                metadata_type TEXT NOT NULL,
                metadata_blob BLOB NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (household_id, thread_id, checkpoint_ns, checkpoint_id)
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_agent_graph_checkpoints_household_thread
            ON agent_graph_checkpoints (
                household_id, thread_id, checkpoint_ns, checkpoint_id
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_graph_writes (
                household_id TEXT NOT NULL REFERENCES households(id),
                thread_id TEXT NOT NULL,
                checkpoint_ns TEXT NOT NULL DEFAULT '',
                checkpoint_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                idx INTEGER NOT NULL,
                task_path TEXT NOT NULL DEFAULT '',
                channel TEXT NOT NULL,
                value_type TEXT NOT NULL,
                value_blob BLOB NOT NULL,
                PRIMARY KEY (
                    household_id, thread_id, checkpoint_ns,
                    checkpoint_id, task_id, idx
                )
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_memories (
                id TEXT PRIMARY KEY,
                household_id TEXT NOT NULL REFERENCES households(id),
                namespace TEXT NOT NULL,
                memory_key TEXT NOT NULL,
                content TEXT NOT NULL,
                tags_json TEXT NOT NULL,
                source TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (household_id, namespace, memory_key)
            )
            """
        )
        memory_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(agent_memories)")
        }
        if "expires_at" not in memory_columns:
            connection.execute("ALTER TABLE agent_memories ADD COLUMN expires_at TEXT")
        for column, definition in (
            ("version", "INTEGER NOT NULL DEFAULT 1"),
            ("state", "TEXT NOT NULL DEFAULT 'active'"),
            ("revisions_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("topic", "TEXT"),
            ("preference_value", "TEXT"),
            ("dependency", "TEXT"),
        ):
            if column not in memory_columns:
                connection.execute(
                    f"ALTER TABLE agent_memories ADD COLUMN {column} {definition}"
                )
        connection.execute("""
            CREATE TABLE IF NOT EXISTS memory_suggestions (
                turn_id TEXT PRIMARY KEY REFERENCES agent_conversations(conversation_id) ON DELETE CASCADE,
                household_id TEXT NOT NULL REFERENCES households(id),
                status TEXT NOT NULL,
                result_json TEXT
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS memory_settings (
                household_id TEXT PRIMARY KEY REFERENCES households(id),
                recall_enabled BOOLEAN NOT NULL, suggestions_enabled BOOLEAN NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS memory_tombstones (
                household_id TEXT REFERENCES households(id) NOT NULL,
                digest TEXT NOT NULL, content_length INTEGER NOT NULL,
                PRIMARY KEY (household_id, digest)
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS ix_memory_suggestions_status ON memory_suggestions (status)"
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_agent_memories_household_namespace_updated
            ON agent_memories (household_id, namespace, updated_at DESC)
            """
        )
        tool_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(tool_call_records)")
        }
        if "household_id" not in tool_columns:
            connection.execute(
                "ALTER TABLE tool_call_records ADD COLUMN household_id TEXT REFERENCES households(id)"
            )
        connection.execute(
            "UPDATE tool_call_records SET household_id = 'default' WHERE household_id IS NULL"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_tool_calls_household_conversation_started "
            "ON tool_call_records (household_id, conversation_id, started_at DESC)"
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS knowledge_documents (
                household_id TEXT NOT NULL REFERENCES households(id),
                source_id TEXT NOT NULL,
                title TEXT NOT NULL,
                source_type TEXT NOT NULL,
                source_url TEXT,
                topic TEXT NOT NULL,
                species TEXT,
                trust_level TEXT NOT NULL,
                verified_at TEXT,
                content TEXT NOT NULL,
                content_sha256 TEXT NOT NULL,
                ingested_at TEXT NOT NULL,
                ingestion_status TEXT NOT NULL DEFAULT 'active',
                security_flags_json TEXT NOT NULL DEFAULT '[]',
                PRIMARY KEY (household_id, source_id)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS knowledge_chunks (
                household_id TEXT NOT NULL,
                chunk_id TEXT NOT NULL,
                source_id TEXT NOT NULL,
                heading_path_json TEXT NOT NULL,
                text TEXT NOT NULL,
                embedding_model TEXT,
                embedding_sha256 TEXT,
                embedding_json TEXT,
                PRIMARY KEY (household_id, chunk_id),
                FOREIGN KEY (household_id, source_id)
                    REFERENCES knowledge_documents(household_id, source_id)
                    ON DELETE CASCADE
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_household_source "
            "ON knowledge_chunks (household_id, source_id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_knowledge_documents_household_topic "
            "ON knowledge_documents (household_id, topic, species)"
        )

        document_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(knowledge_documents)")
        }
        if "ingestion_status" not in document_columns:
            connection.execute(
                "ALTER TABLE knowledge_documents ADD COLUMN ingestion_status "
                "TEXT NOT NULL DEFAULT 'active'"
            )
        if "security_flags_json" not in document_columns:
            connection.execute(
                "ALTER TABLE knowledge_documents ADD COLUMN security_flags_json "
                "TEXT NOT NULL DEFAULT '[]'"
            )
        chunk_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(knowledge_chunks)")
        }
        for column, declaration in (
            ("chunk_metadata_json", "TEXT"),
            ("embedding_model", "TEXT"),
            ("embedding_sha256", "TEXT"),
            ("embedding_json", "TEXT"),
        ):
            if column not in chunk_columns:
                connection.execute(
                    f"ALTER TABLE knowledge_chunks ADD COLUMN {column} {declaration}"
                )


def _initialize_postgresql_database() -> None:
    """Verify Alembic schema and synchronize configured households/API keys."""

    from backend.app.db.models import Household, HouseholdAPIKey

    engine = repository_engine()
    required_tables = set(Household.metadata.tables) | {"alembic_version"}
    missing_tables = required_tables - set(inspect(engine).get_table_names())
    if missing_tables:
        raise RuntimeError(
            "PostgreSQL schema is incomplete. Run `alembic upgrade head` first; "
            f"missing tables: {', '.join(sorted(missing_tables))}."
        )

    now = datetime.now(timezone.utc)
    with engine.begin() as connection:
        # API and standalone worker replicas can start at the same time. Serialize
        # household/API-key synchronization so they cannot insert the same key
        # between the existence check and the insert.
        connection.execute(text("SELECT pg_advisory_xact_lock(731265, 2)"))
        revision = connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one_or_none()
        if revision != "0014_resumable_read_tasks":
            raise RuntimeError(
                "PostgreSQL schema is not at the expected Alembic head "
                "0014_resumable_read_tasks; run `alembic upgrade head`."
            )
        for household in load_households():
            household_insert = pg_insert(Household).values(
                id=household.id,
                name=household.name,
                created_at=now,
            )
            connection.execute(
                household_insert.on_conflict_do_update(
                    index_elements=[Household.id],
                    set_={"name": household_insert.excluded.name},
                )
            )

            existing_key = connection.execute(
                select(HouseholdAPIKey.id, HouseholdAPIKey.revoked_at).where(
                    HouseholdAPIKey.household_id == household.id,
                    HouseholdAPIKey.key_hash == household.api_key_hash,
                )
            ).one_or_none()
            if existing_key:
                if existing_key.revoked_at is not None:
                    connection.execute(
                        update(HouseholdAPIKey)
                        .where(
                            HouseholdAPIKey.household_id == household.id,
                            HouseholdAPIKey.revoked_at.is_(None),
                        )
                        .values(revoked_at=now)
                    )
                    connection.execute(
                        update(HouseholdAPIKey)
                        .where(HouseholdAPIKey.id == existing_key.id)
                        .values(revoked_at=None)
                    )
                continue

            connection.execute(
                update(HouseholdAPIKey)
                .where(
                    HouseholdAPIKey.household_id == household.id,
                    HouseholdAPIKey.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            connection.execute(
                HouseholdAPIKey.__table__.insert().values(
                    id=str(uuid4()),
                    household_id=household.id,
                    key_hash=household.api_key_hash,
                    created_at=now,
                )
            )
