import json
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import delete, or_, select, update

from backend.app.db.models import AgentMemory
from backend.app.services.memory_privacy import (
    contains_credential,
    forget_filter,
    lock_memory_household,
    memory_connection,
    remember_forgotten,
)
from backend.app.services.memory_rules import MemoryMeaning, classify_memory


def memory_terms(value: str) -> set[str]:
    terms = set(re.findall(r"[a-z0-9_]+", value.casefold()))
    for segment in re.findall(r"[\u3400-\u9fff]+", value):
        terms.update(
            segment[index : index + 2] for index in range(max(1, len(segment) - 1))
        )
    return terms


def _timestamp(value: datetime | str) -> float:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.timestamp()


class MemoryPrivacyError(ValueError):
    pass


class MemoryConflict(ValueError):
    pass


def memory_meaning(row: dict) -> MemoryMeaning:
    if row["namespace"] == "episode":
        return MemoryMeaning()
    inferred = classify_memory(row["content"])
    tags = row.get("tags") or json.loads(row.get("tags_json") or "[]")
    return MemoryMeaning(
        row.get("topic") or inferred.topic,
        row.get("preference_value") or inferred.value,
        row.get("dependency")
        or inferred.dependency
        or ("employment" if "depends:employment" in tags else None),
    )


class MemoryRepository:
    def upsert(
        self,
        *,
        household_id: str,
        namespace: str,
        memory_key: str,
        content: str,
        tags: list[str],
        source: str = "user_explicit",
        expires_at: datetime | None = None,
        expected_version: int | None = None,
        expected_id: str | None = None,
    ) -> dict:
        if any(contains_credential(part) for part in [memory_key, content, *tags]):
            raise MemoryPrivacyError("记忆包含疑似凭据或敏感标识，请移除后再保存。")
        now = datetime.now(timezone.utc)
        values = {
            "household_id": household_id,
            "namespace": namespace,
            "memory_key": memory_key,
            "content": content,
            "tags_json": json.dumps(sorted(set(tags)), ensure_ascii=False),
            "source": source,
            "updated_at": now,
            "expires_at": expires_at,
            "state": "active",
        }
        meaning = memory_meaning(values)
        values.update(
            topic=meaning.topic,
            preference_value=meaning.value,
            dependency=meaning.dependency,
        )
        with memory_connection(household_id) as connection:
            # Serialize competing writes for this household, including writes to different keys.
            lock_memory_household(connection, household_id)
            if source in {
                "user_confirmed_suggestion",
                "user_saved_turn",
            } and forget_filter(household_id, include_expired=True).matches(content):
                raise MemoryConflict("此内容已被遗忘，不能从历史会话再次保存。")
            records = [
                dict(row)
                for row in connection.execute(
                    select(AgentMemory.__table__).where(
                        AgentMemory.household_id == household_id
                    )
                ).mappings()
            ]
            previous = next(
                (
                    row
                    for row in records
                    if row["namespace"] == namespace and row["memory_key"] == memory_key
                ),
                None,
            )
            if expected_id is not None and (
                previous is None or previous["id"] != expected_id
            ):
                raise MemoryConflict("该键已经关联另一条记忆，请刷新后重试。")
            if previous is None and expected_version is not None:
                raise MemoryConflict("原记忆已被删除，请刷新后重试。")
            if previous is not None:
                if (
                    expected_version is not None
                    and previous["version"] != expected_version
                ):
                    raise MemoryConflict("记忆已更新，请刷新后再编辑。")
                comparable = ("content", "tags_json", "state")
                old_expiry = previous["expires_at"]
                if isinstance(old_expiry, str):
                    old_expiry = datetime.fromisoformat(old_expiry)
                if (
                    all(previous[key] == values[key] for key in comparable)
                    and old_expiry == expires_at
                ):
                    return self._public(previous)
                if expected_version is None:
                    raise MemoryConflict("这条记忆已存在。请先读取当前版本再编辑。")
            active = [
                (row, memory_meaning(row))
                for row in records
                if row is not previous
                and row["state"] == "active"
                and (
                    row["expires_at"] is None
                    or _timestamp(row["expires_at"]) > now.timestamp()
                )
            ]
            if meaning.topic and any(
                other.topic == meaning.topic and other.value != meaning.value
                for _, other in active
            ):
                raise MemoryConflict("与现有记忆冲突。请先核对并编辑原有记忆。")
            if meaning.dependency == "employment" and any(
                other.topic == "employment" and other.value == "left"
                for _, other in active
            ):
                raise MemoryConflict(
                    "当前就业状态已变更，请先核对这条依赖工作地点的记忆。"
                )
            if previous is None:
                memory_id = str(uuid4())
                connection.execute(
                    AgentMemory.__table__.insert().values(
                        id=memory_id, created_at=now, **values
                    )
                )
            else:
                memory_id = previous["id"]
                self._revise(connection, previous, values)
            if meaning.topic == "employment" and meaning.value == "left":
                for row, other in active:
                    if other.dependency == "employment":
                        self._revise(
                            connection, row, {"state": "inactive", "updated_at": now}
                        )
            saved = (
                connection.execute(
                    select(AgentMemory.__table__).where(AgentMemory.id == memory_id)
                )
                .mappings()
                .one()
            )
        return self._public(dict(saved))

    @staticmethod
    def _revise(connection, row: dict, values: dict) -> None:
        history = json.loads(row["revisions_json"])
        history.append(
            {
                "version": row["version"],
                "content": row["content"],
                "source": row["source"],
                "state": row["state"],
                "updated_at": str(row["updated_at"]),
                "effective_from": str(row["updated_at"]),
                "effective_until": str(
                    values.get("updated_at") or datetime.now(timezone.utc)
                ),
                "expires_at": str(row["expires_at"])
                if row["expires_at"] is not None
                else None,
                "tags": json.loads(row["tags_json"]),
            }
        )
        connection.execute(
            update(AgentMemory)
            .where(AgentMemory.id == row["id"])
            .values(
                **values,
                version=row["version"] + 1,
                revisions_json=json.dumps(history[-20:], ensure_ascii=False),
            )
        )

    def revisions(self, *, household_id: str, memory_id: str) -> list[dict] | None:
        with memory_connection(household_id) as connection:
            value = connection.execute(
                select(AgentMemory.revisions_json).where(
                    AgentMemory.household_id == household_id,
                    AgentMemory.id == memory_id,
                )
            ).scalar_one_or_none()
        return json.loads(value) if value is not None else None

    def restore_revision(
        self, *, household_id: str, memory_id: str, revision: int, expected_version: int
    ) -> dict | None:
        with memory_connection(household_id) as connection:
            current = (
                connection.execute(
                    select(AgentMemory.__table__).where(
                        AgentMemory.household_id == household_id,
                        AgentMemory.id == memory_id,
                    )
                )
                .mappings()
                .one_or_none()
            )
        if current is None:
            return None
        previous = next(
            (
                item
                for item in json.loads(current["revisions_json"])
                if item["version"] == revision
            ),
            None,
        )
        if previous is None:
            return None
        expiry = current["expires_at"]
        if isinstance(expiry, str):
            expiry = datetime.fromisoformat(expiry)
        if expiry and expiry <= datetime.now(timezone.utc):
            raise MemoryConflict("当前记忆已到期，请编辑并明确设置新的保留期限。")
        return self.upsert(
            household_id=household_id,
            namespace=current["namespace"],
            memory_key=current["memory_key"],
            content=previous["content"],
            tags=previous.get("tags", json.loads(current["tags_json"])),
            source="user_restored_revision",
            expires_at=expiry,
            expected_version=expected_version,
            expected_id=memory_id,
        )

    def candidates(
        self,
        *,
        household_id: str,
        namespace: str | None = None,
        limit: int | None = None,
        keys: tuple[str, ...] | None = None,
        include_inactive: bool = False,
    ) -> list[dict]:
        statement = select(
            *(
                column
                for column in AgentMemory.__table__.c
                if column.name != "revisions_json"
            )
        ).where(
            AgentMemory.household_id == household_id,
        )
        if not include_inactive:
            statement = statement.where(
                AgentMemory.state == "active",
                or_(
                    AgentMemory.expires_at.is_(None),
                    AgentMemory.expires_at > datetime.now(timezone.utc),
                ),
            )
        if namespace is not None:
            statement = statement.where(AgentMemory.namespace == namespace)
        if keys is not None:
            statement = statement.where(AgentMemory.memory_key.in_(keys))
        statement = statement.order_by(AgentMemory.updated_at.desc(), AgentMemory.id)
        if limit is not None:
            statement = statement.limit(limit)
        with memory_connection(household_id) as connection:
            return [
                self._public(dict(row))
                for row in connection.execute(statement).mappings()
            ]

    def search(
        self,
        *,
        household_id: str,
        query: str,
        namespace: str | None = None,
        limit: int = 5,
        excluded_ids: set[str] | None = None,
    ) -> list[dict]:
        query_terms = memory_terms(query)
        if query.strip() and not query_terms:
            return []
        rows = self.candidates(
            household_id=household_id,
            namespace=namespace,
            limit=limit if not query.strip() and not excluded_ids else None,
        )
        ranked = sorted(
            (row for row in rows if row["id"] not in (excluded_ids or set())),
            key=lambda row: (
                -len(
                    query_terms
                    & memory_terms(
                        " ".join(
                            (
                                row["memory_key"],
                                row["content"],
                                " ".join(row["tags"]),
                            )
                        )
                    )
                ),
                -_timestamp(row["updated_at"]),
            ),
        )
        if query_terms:
            ranked = [
                row
                for row in ranked
                if query_terms
                & memory_terms(
                    " ".join((row["memory_key"], row["content"], " ".join(row["tags"])))
                )
            ]
        return ranked[:limit]

    def delete(self, *, household_id: str, namespace: str, memory_key: str) -> bool:
        with memory_connection(household_id) as connection:
            lock_memory_household(connection, household_id)
            rows = (
                connection.execute(
                    delete(AgentMemory)
                    .where(
                        AgentMemory.household_id == household_id,
                        AgentMemory.namespace == namespace,
                        AgentMemory.memory_key == memory_key,
                    )
                    .returning(AgentMemory.content, AgentMemory.revisions_json)
                )
                .mappings()
                .all()
            )
            remember_forgotten(connection, household_id, rows)
            return bool(rows)

    def delete_by_id(
        self, *, household_id: str, memory_id: str, expected_version: int | None = None
    ) -> bool:
        filters = (
            AgentMemory.household_id == household_id,
            AgentMemory.id == memory_id,
        )
        statement = delete(AgentMemory).where(*filters)
        if expected_version is not None:
            statement = statement.where(AgentMemory.version == expected_version)
        with memory_connection(household_id) as connection:
            lock_memory_household(connection, household_id)
            rows = (
                connection.execute(
                    statement.returning(AgentMemory.content, AgentMemory.revisions_json)
                )
                .mappings()
                .all()
            )
            if not rows and expected_version is not None:
                current = connection.execute(
                    select(AgentMemory.version).where(*filters)
                ).scalar_one_or_none()
                if current is not None:
                    raise MemoryConflict("记忆已更新，请刷新后再删除。")
            remember_forgotten(connection, household_id, rows)
            return bool(rows)

    def purge_expired(
        self, *, household_id: str, grace_days: int = 30, limit: int = 50
    ) -> int:
        cutoff = datetime.now(timezone.utc) - timedelta(days=grace_days)
        with memory_connection(household_id) as connection:
            lock_memory_household(connection, household_id)
            expired = (
                select(AgentMemory.id)
                .where(
                    AgentMemory.household_id == household_id,
                    AgentMemory.expires_at <= cutoff,
                )
                .order_by(AgentMemory.expires_at)
                .limit(limit)
            )
            rows = (
                connection.execute(
                    delete(AgentMemory)
                    .where(
                        AgentMemory.household_id == household_id,
                        AgentMemory.id.in_(expired),
                    )
                    .returning(AgentMemory.content, AgentMemory.revisions_json)
                )
                .mappings()
                .all()
            )
            remember_forgotten(connection, household_id, rows)
            return len(rows)

    @staticmethod
    def _public(row: dict) -> dict:
        row["tags"] = json.loads(row.pop("tags_json"))
        row.pop("household_id", None)
        row.pop("revisions_json", None)
        return row
