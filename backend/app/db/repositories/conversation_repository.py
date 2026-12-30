import json
from datetime import datetime, timezone

from sqlalchemy import cast, func, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from backend.app.db.database import repository_connect
from backend.app.db.models import AgentConversation
from backend.app.db.repositories.memory_repository import memory_terms


_UNCHANGED = object()


class ConversationRepository:
    def get(self, conversation_id: str, *, household_id: str) -> dict | None:
        with repository_connect() as connection:
            row = (
                connection.execute(
                    select(AgentConversation.__table__).where(
                        AgentConversation.conversation_id == conversation_id,
                        AgentConversation.household_id == household_id,
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        record = dict(row)
        record["draft"] = json.loads(record.pop("draft_json"))
        return record

    def list_pending(self, *, household_id: str) -> list[dict]:
        with repository_connect() as connection:
            rows = (
                connection.execute(
                    select(
                        AgentConversation.conversation_id,
                        AgentConversation.status,
                        AgentConversation.draft_json,
                        AgentConversation.updated_at,
                    )
                    .where(
                        AgentConversation.household_id == household_id,
                        AgentConversation.status.in_(
                            ("awaiting_confirmation", "duplicate_warning")
                        ),
                    )
                    .order_by(AgentConversation.updated_at.desc())
                )
                .mappings()
                .all()
            )
        pending = []
        for row in rows:
            record = dict(row)
            record["draft"] = json.loads(record.pop("draft_json"))
            pending.append(record)
        return pending

    def list_recent(self, *, household_id: str, limit: int) -> list[dict]:
        table = AgentConversation.__table__
        query = (
            select(
                table.c.conversation_id,
                table.c.status,
                table.c.original_message,
                table.c.draft_json,
                table.c.care_event_id,
                table.c.updated_at,
            )
            .where(table.c.household_id == household_id)
            .order_by(table.c.updated_at.desc(), table.c.conversation_id.desc())
            .limit(limit)
        )
        with repository_connect() as connection:
            rows = connection.execute(query).mappings().all()
        return [
            {
                **{key: value for key, value in row.items() if key != "draft_json"},
                "draft": json.loads(row["draft_json"]),
            }
            for row in rows
        ]

    def search_chat_history(
        self,
        *,
        household_id: str,
        query: str,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 8,
    ) -> list[dict]:
        terms = set(
            sorted(memory_terms(query), key=lambda token: (-len(token), token))[:24]
        )
        if not terms:
            return []
        table = AgentConversation.__table__
        with repository_connect() as connection:
            if connection.dialect.name == "postgresql":
                answer = cast(table.c.draft_json, JSONB)["agent_answer"][
                    "reply"
                ].as_string()
            else:
                answer = func.json_extract(table.c.draft_json, "$.agent_answer.reply")
            filters = [
                table.c.household_id == household_id,
                answer.is_not(None),
                or_(
                    *(
                        field.contains(term, autoescape=True)
                        for field in (
                            func.lower(table.c.original_message),
                            func.lower(answer),
                        )
                        for term in sorted(terms)
                    )
                ),
            ]
            if since is not None:
                filters.append(table.c.updated_at >= since.astimezone(timezone.utc))
            if until is not None:
                filters.append(table.c.updated_at <= until.astimezone(timezone.utc))
            rows = (
                connection.execute(
                    select(
                        table.c.conversation_id,
                        table.c.updated_at,
                        table.c.original_message,
                        answer.label("reply"),
                    )
                    .where(*filters)
                    .order_by(table.c.updated_at.desc(), table.c.conversation_id.desc())
                    .limit(250)
                )
                .mappings()
                .all()
            )
        matches = [
            (
                len(terms & memory_terms(row["original_message"])),
                len(terms & memory_terms(row["reply"][:1200])),
                dict(row),
            )
            for row in rows
        ]
        matches.sort(key=lambda item: (item[0] + item[1], item[0]), reverse=True)
        return [row for user, reply, row in matches if user or reply][:limit]

    def transition_pending(
        self,
        conversation_id: str,
        *,
        household_id: str,
        status: str,
        expected_draft: dict,
        draft: dict,
        expected_status: str = "awaiting_confirmation",
        external_work_at: datetime | None | object = _UNCHANGED,
    ) -> bool:
        """Claim the exact pending snapshot before resolving it."""
        filters = (
            AgentConversation.conversation_id == conversation_id,
            AgentConversation.household_id == household_id,
        )
        values = {
            "status": status,
            "draft_json": json.dumps(draft, ensure_ascii=False),
            "updated_at": datetime.now(timezone.utc),
        }
        if external_work_at is not _UNCHANGED:
            values["external_work_at"] = external_work_at
        with repository_connect() as connection:
            claimed = connection.execute(
                update(AgentConversation)
                .where(
                    *filters,
                    AgentConversation.status == expected_status,
                    AgentConversation.draft_json
                    == json.dumps(expected_draft, ensure_ascii=False),
                )
                .values(**values)
            )
            return bool(claimed.rowcount)

    def due_external_actions(self, *, now: datetime, limit: int = 20) -> list[dict]:
        with repository_connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    select(
                        AgentConversation.conversation_id,
                        AgentConversation.household_id,
                    )
                    .where(AgentConversation.external_work_at <= now)
                    .order_by(AgentConversation.external_work_at)
                    .limit(limit)
                ).mappings()
            ]

    def save(
        self,
        *,
        conversation_id: str,
        household_id: str,
        status: str,
        draft: dict,
        original_message: str,
        care_event_id: str | None = None,
        preserve_existing: bool = False,
    ) -> bool:
        with repository_connect() as connection:
            insert_statement = (
                pg_insert(AgentConversation)
                if connection.dialect.name == "postgresql"
                else sqlite_insert(AgentConversation)
            )
            statement = insert_statement.values(
                conversation_id=conversation_id,
                household_id=household_id,
                status=status,
                draft_json=json.dumps(draft, ensure_ascii=False),
                original_message=original_message,
                care_event_id=care_event_id,
                updated_at=datetime.now(timezone.utc),
            )
            if preserve_existing:
                result = connection.execute(
                    statement.on_conflict_do_nothing(
                        index_elements=[AgentConversation.conversation_id],
                    )
                )
                return bool(result.rowcount)
            result = connection.execute(
                statement.on_conflict_do_update(
                    index_elements=[AgentConversation.conversation_id],
                    set_={
                        "household_id": insert_statement.excluded.household_id,
                        "status": insert_statement.excluded.status,
                        "draft_json": insert_statement.excluded.draft_json,
                        "original_message": insert_statement.excluded.original_message,
                        "care_event_id": insert_statement.excluded.care_event_id,
                        "updated_at": insert_statement.excluded.updated_at,
                    },
                    where=(
                        AgentConversation.household_id
                        == insert_statement.excluded.household_id
                    ),
                )
            )
            if result.rowcount == 0:
                raise ConversationHouseholdConflict(conversation_id)
            return True


class ConversationHouseholdConflict(Exception):
    """Raised when a conversation id belongs to a different household."""
