import json
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import update

from backend.app.db.database import repository_connect
from backend.app.db.models import ToolCallRecord


class ToolCallRepository:
    def start(
        self,
        *,
        household_id: str,
        conversation_id: str,
        tool_name: str,
        input_fields: list[str],
    ) -> str:
        call_id = str(uuid4())
        with repository_connect() as connection:
            connection.execute(
                ToolCallRecord.__table__.insert().values(
                    id=call_id,
                    household_id=household_id,
                    conversation_id=conversation_id,
                    tool_name=tool_name,
                    status="started",
                    input_fields_json=json.dumps(input_fields),
                    started_at=datetime.now(timezone.utc),
                )
            )
        return call_id

    def finish(
        self,
        call_id: str,
        *,
        status: str,
        output: dict | None = None,
        error_code: str | None = None,
    ) -> None:
        with repository_connect() as connection:
            connection.execute(
                update(ToolCallRecord)
                .where(ToolCallRecord.id == call_id)
                .values(
                    status=status,
                    output_json=json.dumps(output) if output is not None else None,
                    error_code=error_code,
                    finished_at=datetime.now(timezone.utc),
                )
            )
