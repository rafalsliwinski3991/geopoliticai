"""Drop the uploaded documents' chunk table: the feature is archived.

Revision ID: 0006_drop_document_chunks
Revises: 0005_chunk_pages
"""

from __future__ import annotations

from alembic import op

revision = "0006_drop_document_chunks"
down_revision = "0005_chunk_pages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Delete the stored documents with their table; no private text without a use."""
    op.execute("DROP TABLE IF EXISTS agentic.document_chunks")


def downgrade() -> None:
    """Recreate the empty table. The documents themselves come back only from a backup."""
    op.execute(
        """
        CREATE TABLE agentic.document_chunks (
            id bigserial PRIMARY KEY,
            thread_id text NOT NULL,
            user_id integer NOT NULL,
            filename text NOT NULL,
            chunk_index integer NOT NULL,
            content text NOT NULL,
            embedding public.vector(1536) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            page_start integer,
            page_end integer
        )
        """
    )
    op.execute(
        "CREATE INDEX document_chunks_thread_id_idx"
        " ON agentic.document_chunks (thread_id)"
    )
