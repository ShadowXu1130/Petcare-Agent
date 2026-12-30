"""Add knowledge quarantine state and persistent embedding cache.

Revision ID: 0007_retrieval_hardening
Revises: 0006_agent_memories
"""

from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_retrieval_hardening"
down_revision: Union[str, None] = "0006_agent_memories"
branch_labels: Union[str, tuple[str, ...], None] = None
depends_on: Union[str, tuple[str, ...], None] = None


def upgrade() -> None:
    op.add_column(
        "knowledge_documents",
        sa.Column(
            "ingestion_status", sa.String(16), nullable=False, server_default="active"
        ),
    )
    op.add_column(
        "knowledge_documents",
        sa.Column(
            "security_flags_json", sa.Text(), nullable=False, server_default="[]"
        ),
    )
    op.add_column(
        "knowledge_chunks", sa.Column("embedding_model", sa.String(255), nullable=True)
    )
    op.add_column(
        "knowledge_chunks", sa.Column("embedding_sha256", sa.String(64), nullable=True)
    )
    op.add_column(
        "knowledge_chunks", sa.Column("embedding_json", sa.Text(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("knowledge_chunks", "embedding_json")
    op.drop_column("knowledge_chunks", "embedding_sha256")
    op.drop_column("knowledge_chunks", "embedding_model")
    op.drop_column("knowledge_documents", "security_flags_json")
    op.drop_column("knowledge_documents", "ingestion_status")
