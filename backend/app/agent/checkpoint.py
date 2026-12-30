"""Household-scoped LangGraph checkpoint saver backed by application SQLAlchemy."""

import asyncio
from collections.abc import AsyncIterator, Iterator, Sequence
from datetime import datetime, timezone
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
    get_checkpoint_metadata,
)
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from backend.app.db.database import repository_connect
from backend.app.db.models import (
    AgentGraphCheckpoint,
    AgentGraphThread,
    AgentGraphWrite,
)


def mark_checkpoint_thread(
    checkpointer: BaseCheckpointSaver | None, thread_id: str, status: str
) -> None:
    marker = getattr(checkpointer, "mark_thread", None)
    if marker is not None:
        marker(thread_id, status)


async def amark_checkpoint_thread(
    checkpointer: BaseCheckpointSaver | None, thread_id: str, status: str
) -> None:
    marker = getattr(checkpointer, "amark_thread", None)
    if marker is not None:
        await marker(thread_id, status)
    else:
        mark_checkpoint_thread(checkpointer, thread_id, status)


class SQLAlchemyCheckpointSaver(BaseCheckpointSaver[int]):
    """Persist full checkpoints and pending writes within one household boundary."""

    def __init__(self, *, household_id: str) -> None:
        super().__init__()
        self.household_id = household_id

    @staticmethod
    def _coordinates(config: RunnableConfig) -> tuple[str, str, str | None]:
        configurable = config.get("configurable") or {}
        thread_id = configurable.get("thread_id")
        if not isinstance(thread_id, str) or not thread_id:
            raise ValueError("LangGraph checkpoint config requires a thread_id")
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        return thread_id, checkpoint_ns, get_checkpoint_id(config)

    @staticmethod
    def _saved_config(
        thread_id: str, checkpoint_ns: str, checkpoint_id: str
    ) -> RunnableConfig:
        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint_id,
            }
        }

    def _upsert_thread(self, connection, thread_id: str, status: str) -> None:
        now = datetime.now(timezone.utc)
        insert = (
            pg_insert(AgentGraphThread)
            if connection.dialect.name == "postgresql"
            else sqlite_insert(AgentGraphThread)
        )
        connection.execute(
            insert.values(
                household_id=self.household_id,
                thread_id=thread_id,
                status=status,
                updated_at=now,
                completed_at=now if status == "completed" else None,
            ).on_conflict_do_update(
                index_elements=[
                    AgentGraphThread.household_id,
                    AgentGraphThread.thread_id,
                ],
                set_={
                    "status": status,
                    "updated_at": now,
                    "completed_at": now if status == "completed" else None,
                },
            )
        )

    def mark_thread(self, thread_id: str, status: str) -> None:
        """Record lifecycle without placing thread contents in the registry."""
        if status not in {"active", "paused", "completed"}:
            raise ValueError("Graph thread status must be active, paused, or completed")
        with repository_connect() as connection:
            self._upsert_thread(connection, thread_id, status)

    def thread_status(self, thread_id: str) -> str | None:
        with repository_connect() as connection:
            return connection.execute(
                select(AgentGraphThread.status).where(
                    AgentGraphThread.household_id == self.household_id,
                    AgentGraphThread.thread_id == thread_id,
                )
            ).scalar_one_or_none()

    def prune_completed(self, *, before: datetime, limit: int = 1000) -> list[str]:
        """Delete only completed threads older than ``before`` for this household."""
        thread_ids = self.list_completed(before=before, limit=limit)
        if not thread_ids:
            return []
        with repository_connect() as connection:
            # Claim only threads that are still eligible. Concurrent checkpoint
            # writers update this lifecycle row in the same transaction as put().
            claimed = list(
                connection.execute(
                    delete(AgentGraphThread)
                    .where(
                        AgentGraphThread.household_id == self.household_id,
                        AgentGraphThread.thread_id.in_(thread_ids),
                        AgentGraphThread.status == "completed",
                        AgentGraphThread.completed_at < before,
                    )
                    .returning(AgentGraphThread.thread_id)
                ).scalars()
            )
            if not claimed:
                return []
            scope = (
                AgentGraphWrite.household_id == self.household_id,
                AgentGraphWrite.thread_id.in_(claimed),
            )
            connection.execute(delete(AgentGraphWrite).where(*scope))
            connection.execute(
                delete(AgentGraphCheckpoint).where(
                    AgentGraphCheckpoint.household_id == self.household_id,
                    AgentGraphCheckpoint.thread_id.in_(claimed),
                )
            )
        claimed_set = set(claimed)
        return [thread_id for thread_id in thread_ids if thread_id in claimed_set]

    def list_completed(self, *, before: datetime, limit: int = 1000) -> list[str]:
        """Preview completed threads eligible for retention cleanup."""
        if before.tzinfo is None or before.utcoffset() is None:
            raise ValueError("Checkpoint retention cutoff must include a timezone")
        if limit < 1:
            raise ValueError("Checkpoint retention limit must be positive")
        with repository_connect() as connection:
            return list(
                connection.execute(
                    select(AgentGraphThread.thread_id)
                    .where(
                        AgentGraphThread.household_id == self.household_id,
                        AgentGraphThread.status == "completed",
                        AgentGraphThread.completed_at < before,
                    )
                    .order_by(AgentGraphThread.completed_at)
                    .limit(limit)
                ).scalars()
            )

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        thread_id, checkpoint_ns, checkpoint_id = self._coordinates(config)
        checkpoint_table = AgentGraphCheckpoint.__table__
        query = select(checkpoint_table).where(
            checkpoint_table.c.household_id == self.household_id,
            checkpoint_table.c.thread_id == thread_id,
            checkpoint_table.c.checkpoint_ns == checkpoint_ns,
        )
        if checkpoint_id:
            query = query.where(checkpoint_table.c.checkpoint_id == checkpoint_id)
        else:
            query = query.order_by(checkpoint_table.c.checkpoint_id.desc()).limit(1)

        with repository_connect() as connection:
            row = connection.execute(query).mappings().first()
            if row is None:
                return None
            write_table = AgentGraphWrite.__table__
            writes = (
                connection.execute(
                    select(write_table)
                    .where(
                        write_table.c.household_id == self.household_id,
                        write_table.c.thread_id == thread_id,
                        write_table.c.checkpoint_ns == checkpoint_ns,
                        write_table.c.checkpoint_id == row["checkpoint_id"],
                    )
                    .order_by(
                        write_table.c.task_path,
                        write_table.c.task_id,
                        write_table.c.idx,
                    )
                )
                .mappings()
                .all()
            )

        saved_config = self._saved_config(
            thread_id, checkpoint_ns, row["checkpoint_id"]
        )
        parent_config = (
            self._saved_config(thread_id, checkpoint_ns, row["parent_checkpoint_id"])
            if row["parent_checkpoint_id"]
            else None
        )
        return CheckpointTuple(
            config=saved_config,
            checkpoint=self.serde.loads_typed(
                (row["checkpoint_type"], row["checkpoint_blob"])
            ),
            metadata=self.serde.loads_typed(
                (row["metadata_type"], row["metadata_blob"])
            ),
            parent_config=parent_config,
            pending_writes=[
                (
                    write["task_id"],
                    write["channel"],
                    self.serde.loads_typed((write["value_type"], write["value_blob"])),
                )
                for write in writes
            ],
        )

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        table = AgentGraphCheckpoint.__table__
        query = select(table).where(table.c.household_id == self.household_id)
        if config is not None:
            thread_id, checkpoint_ns, checkpoint_id = self._coordinates(config)
            query = query.where(
                table.c.thread_id == thread_id,
                table.c.checkpoint_ns == checkpoint_ns,
            )
            if checkpoint_id:
                query = query.where(table.c.checkpoint_id == checkpoint_id)
        if before is not None:
            before_id = get_checkpoint_id(before)
            if before_id:
                query = query.where(table.c.checkpoint_id < before_id)
        query = query.order_by(table.c.checkpoint_id.desc())
        with repository_connect() as connection:
            rows = connection.execute(query).mappings().all()
        yielded = 0
        for row in rows:
            metadata = self.serde.loads_typed(
                (row["metadata_type"], row["metadata_blob"])
            )
            if filter and any(
                metadata.get(key) != value for key, value in filter.items()
            ):
                continue
            item = self.get_tuple(
                self._saved_config(
                    row["thread_id"], row["checkpoint_ns"], row["checkpoint_id"]
                )
            )
            if item is not None:
                yield item
                yielded += 1
                if limit is not None and yielded >= limit:
                    return

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        del new_versions
        thread_id, checkpoint_ns, parent_checkpoint_id = self._coordinates(config)
        checkpoint_type, checkpoint_blob = self.serde.dumps_typed(checkpoint)
        metadata_type, metadata_blob = self.serde.dumps_typed(
            get_checkpoint_metadata(config, metadata)
        )
        with repository_connect() as connection:
            self._upsert_thread(connection, thread_id, "active")
            insert = (
                pg_insert(AgentGraphCheckpoint)
                if connection.dialect.name == "postgresql"
                else sqlite_insert(AgentGraphCheckpoint)
            )
            connection.execute(
                insert.values(
                    household_id=self.household_id,
                    thread_id=thread_id,
                    checkpoint_ns=checkpoint_ns,
                    checkpoint_id=checkpoint["id"],
                    parent_checkpoint_id=parent_checkpoint_id,
                    checkpoint_type=checkpoint_type,
                    checkpoint_blob=checkpoint_blob,
                    metadata_type=metadata_type,
                    metadata_blob=metadata_blob,
                    created_at=datetime.now(timezone.utc),
                ).on_conflict_do_update(
                    index_elements=[
                        AgentGraphCheckpoint.household_id,
                        AgentGraphCheckpoint.thread_id,
                        AgentGraphCheckpoint.checkpoint_ns,
                        AgentGraphCheckpoint.checkpoint_id,
                    ],
                    set_={
                        "parent_checkpoint_id": parent_checkpoint_id,
                        "checkpoint_type": checkpoint_type,
                        "checkpoint_blob": checkpoint_blob,
                        "metadata_type": metadata_type,
                        "metadata_blob": metadata_blob,
                    },
                )
            )
        return self._saved_config(thread_id, checkpoint_ns, checkpoint["id"])

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        thread_id, checkpoint_ns, checkpoint_id = self._coordinates(config)
        if checkpoint_id is None:
            raise ValueError("LangGraph pending writes require a checkpoint_id")
        with repository_connect() as connection:
            for position, (channel, value) in enumerate(writes):
                idx = WRITES_IDX_MAP.get(channel, position)
                value_type, value_blob = self.serde.dumps_typed(value)
                insert = (
                    pg_insert(AgentGraphWrite)
                    if connection.dialect.name == "postgresql"
                    else sqlite_insert(AgentGraphWrite)
                )
                statement = insert.values(
                    household_id=self.household_id,
                    thread_id=thread_id,
                    checkpoint_ns=checkpoint_ns,
                    checkpoint_id=checkpoint_id,
                    task_id=task_id,
                    idx=idx,
                    task_path=task_path,
                    channel=channel,
                    value_type=value_type,
                    value_blob=value_blob,
                )
                index_elements = [
                    AgentGraphWrite.household_id,
                    AgentGraphWrite.thread_id,
                    AgentGraphWrite.checkpoint_ns,
                    AgentGraphWrite.checkpoint_id,
                    AgentGraphWrite.task_id,
                    AgentGraphWrite.idx,
                ]
                if channel in WRITES_IDX_MAP:
                    statement = statement.on_conflict_do_update(
                        index_elements=index_elements,
                        set_={
                            "task_path": task_path,
                            "channel": channel,
                            "value_type": value_type,
                            "value_blob": value_blob,
                        },
                    )
                else:
                    statement = statement.on_conflict_do_nothing(
                        index_elements=index_elements
                    )
                connection.execute(statement)

    def delete_thread(self, thread_id: str) -> None:
        with repository_connect() as connection:
            connection.execute(
                delete(AgentGraphWrite).where(
                    AgentGraphWrite.household_id == self.household_id,
                    AgentGraphWrite.thread_id == thread_id,
                )
            )
            connection.execute(
                delete(AgentGraphCheckpoint).where(
                    AgentGraphCheckpoint.household_id == self.household_id,
                    AgentGraphCheckpoint.thread_id == thread_id,
                )
            )
            connection.execute(
                delete(AgentGraphThread).where(
                    AgentGraphThread.household_id == self.household_id,
                    AgentGraphThread.thread_id == thread_id,
                )
            )

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        items = await asyncio.to_thread(
            lambda: list(self.list(config, filter=filter, before=before, limit=limit))
        )
        for item in items:
            yield item

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return await asyncio.to_thread(
            self.put, config, checkpoint, metadata, new_versions
        )

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)

    async def amark_thread(self, thread_id: str, status: str) -> None:
        await asyncio.to_thread(self.mark_thread, thread_id, status)
