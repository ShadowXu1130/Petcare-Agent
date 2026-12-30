"""Allow prefixed MCP conversation IDs in tool-call audit rows.

Revision ID: 0003_widen_tool_conversation_id
Revises: 0002_supporting_tables
Create Date: 2026-12-14
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0003_widen_tool_conversation_id"
down_revision: Union[str, None] = "0002_supporting_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "tool_call_records",
        "conversation_id",
        existing_type=sa.String(length=36),
        type_=sa.String(length=128),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "tool_call_records",
        "conversation_id",
        existing_type=sa.String(length=128),
        type_=sa.String(length=36),
        existing_nullable=False,
    )
