"""Store source offsets and chunking provenance for new knowledge chunks."""

import sqlalchemy as sa
from alembic import op

revision: str = "0012_knowledge_chunk_metadata"
down_revision: str = "0011_memory_privacy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("knowledge_chunks", sa.Column("chunk_metadata_json", sa.Text()))


def downgrade() -> None:
    op.drop_column("knowledge_chunks", "chunk_metadata_json")
